"""Limits on what one web request may carry: its size, its names and its nesting.

The limits are in ``config/defaults.yaml`` (``defaults.api.request_limits``). They are
checked while a request is read, before the scenario is run, stored or written to a log.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Annotated, Any

import yaml  # project core dependency
from fastapi import HTTPException, status
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.path_safety import REPO_ROOT

_MAX_CONTENT_LENGTH_DIGITS = 20  # arch01: ASCII digit cap (64-bit unsigned ceiling)
_WEB_HTML_FRAGMENT_PATHS = frozenset(
    {
        "/wizard/run",
        "/wizard/report.html",
        "/wizard/report.pdf",
        "/wizard/report.xlsx",
        "/screening/badges",
        "/screening/qc",
        "/screening/create-scenario",
    }
)


class RequestLimits(BaseModel):
    """The limits in ``defaults.api.request_limits``; each must be stated."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    max_request_bytes: int = Field(gt=0)
    max_measurement_file_bytes: int = Field(gt=0)
    max_measurement_request_bytes: int = Field(gt=0)
    max_name_length: int = Field(gt=0)
    max_names: int = Field(gt=0)
    max_values: int = Field(gt=0)
    max_nesting_depth: int = Field(gt=0)
    max_years: int = Field(gt=0)
    max_months: int = Field(gt=0)
    max_periods: int = Field(gt=0)
    max_sensitivity_variables: int = Field(gt=0)


@lru_cache(maxsize=1)
def request_limits() -> RequestLimits:
    """Return the limits from ``config/defaults.yaml``; fail when one is missing."""
    data = yaml.safe_load((REPO_ROOT / "config" / "defaults.yaml").read_text("utf-8"))
    return RequestLimits.model_validate(data["defaults"]["api"]["request_limits"])


def _check_time(name: str, value: Any, limits: RequestLimits) -> None:
    """Refuse a setting such as ``life_years`` that is past the server's limit on times."""
    unit = re.split(r"[^a-z]", name.casefold())[-1]
    if unit not in {"years", "months", "periods"}:
        return
    most: int = getattr(limits, f"max_{unit}")
    try:
        too_long = float(value) > most
    except OverflowError:
        too_long = True
    except (TypeError, ValueError):
        return  # Not a number: the scenario's own checks deal with it.
    if too_long:
        raise ValueError(
            f"one setting states more than {most} {unit}, the limit of this server"
        )


def check_request_limits(settings: Any) -> Any:
    """Return ``settings`` unchanged, or refuse them when they are past a limit.

    A dotted name such as ``a.b.c`` counts as one level for each part. The
    message gives the limit and never repeats the name.

    Raises:
        ValueError: The message says which limit was passed.
    """
    limits = request_limits()
    names = values = 0
    waiting: list[tuple[Any, int]] = [(settings, 0)]
    while waiting:
        node, depth = waiting.pop()
        values += 1
        if values > limits.max_values:
            raise ValueError(f"more than {limits.max_values} values")
        if isinstance(node, Mapping):
            names += len(node)
            if names > limits.max_names:
                raise ValueError(f"more than {limits.max_names} field names")
            for name, value in node.items():
                text = str(name)
                if len(text) > limits.max_name_length:
                    raise ValueError(
                        f"a field name is longer than {limits.max_name_length} characters"
                    )
                _check_time(text, value, limits)
                waiting.append((value, depth + 1 + text.count(".")))
        elif isinstance(node, (list, tuple)):
            waiting.extend((value, depth + 1) for value in node)
        if depth > limits.max_nesting_depth:
            raise ValueError(
                f"fields are nested more than {limits.max_nesting_depth} levels deep"
            )
    return settings


def _refuse_past_a_limit(settings: Any) -> Any:
    """Check a block while a request is read.

    The refusal is an HTTP answer and not a validation error, because a validation error
    sends the whole refused block back.
    """
    try:
        return check_request_limits(settings)
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"The request is refused: {exc}."
        ) from exc


#: Checks the limits of a free-form block before anything else reads it.
WithinLimits = BeforeValidator(_refuse_past_a_limit)
LimitedSettings = Annotated[dict[str, Any], WithinLimits]


def _wants_html_fragment(scope: Scope) -> bool:
    if scope.get("path") in _WEB_HTML_FRAGMENT_PATHS:
        return True
    for name, value in scope.get("headers", ()):
        if name.lower() == b"hx-request" and value.strip():
            return True
    return False


async def _send_size_error(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
    detail: str,
) -> None:
    if _wants_html_fragment(scope):
        escaped = html.escape(detail, quote=True)
        body = (
            '<article class="results-panel results-panel--error" role="alert">'
            '<header class="results-panel__header">'
            '<h2 class="results-panel__title results-panel__title--error">'
            "Could not run the case</h2></header>"
            '<div class="banner banner--error">'
            "Please correct the inputs below and run again.</div>"
            f'<p class="error-summary">{escaped}</p></article>'
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})
        return
    resp = JSONResponse(status_code=status_code, content={"detail": detail})
    await resp(scope, receive, send)


class RequestSizeMiddleware:
    """Refuse a request body that is larger than the limit, before it is parsed.

    ``measurement_paths`` are the routes that take a measurement file and so have the
    larger limit. Oversized or malformed ``Content-Length`` headers short-circuit
    immediately before invoking the downstream ASGI app, and mid-stream overflows are
    caught cleanly when no response has started yet.
    """

    def __init__(self, app: ASGIApp, measurement_paths: frozenset[str] = frozenset()):
        self.app = app
        self.measurement_paths = measurement_paths

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limits = request_limits()
        limit = limits.max_request_bytes
        if scope["path"] in self.measurement_paths:
            limit = limits.max_measurement_request_bytes
        too_large_detail = f"The request is larger than {limit} bytes."

        stated = 0
        for raw_name, raw_value in scope.get("headers", ()):
            if raw_name.lower() != b"content-length":
                continue
            trimmed = raw_value.strip()
            if not trimmed or not trimmed.isascii() or not trimmed.isdigit():
                await _send_size_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid Content-Length header.",
                )
                return
            if len(trimmed) > _MAX_CONTENT_LENGTH_DIGITS:
                await _send_size_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=too_large_detail,
                )
                return
            parsed_len = int(trimmed)
            if parsed_len > stated:
                stated = parsed_len

        if stated > limit:
            await _send_size_error(
                scope,
                receive,
                send,
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=too_large_detail,
            )
            return

        refusal = HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            too_large_detail,
        )
        read = 0
        response_started = False

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        async def counted() -> Message:
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > limit:
                raise refusal
            return message

        try:
            await self.app(scope, counted, tracked_send)
        except HTTPException as exc:
            if exc is refusal and not response_started:
                await _send_size_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=too_large_detail,
                )
            else:
                raise
