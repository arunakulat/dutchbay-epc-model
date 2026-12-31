"""Limits on what one web request may carry: its size, its names and its nesting.

The limits are in ``config/defaults.yaml`` (``defaults.api.request_limits``). They are
checked while a request is read, before the scenario is run, stored or written to a log.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Annotated, Any

import yaml  # project core dependency
from fastapi import HTTPException, status
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.path_safety import REPO_ROOT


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


class RequestSizeMiddleware:
    """Refuse a request body that is larger than the limit, before it is parsed.

    ``measurement_paths`` are the routes that take a measurement file and so have the
    larger limit. A refusal reaches the route as the error of reading the body, so a page
    can show it in its own way.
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
        refusal = HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"The request is larger than {limit} bytes.",
        )
        stated = max(
            (
                int(value)
                for name, value in scope["headers"]
                if name == b"content-length" and value.isdigit()
            ),
            default=0,
        )
        read = 0

        async def counted() -> Message:
            nonlocal read
            if stated > limit:
                raise refusal
            message = await receive()
            read += len(message.get("body", b""))
            if read > limit:
                raise refusal
            return message

        await self.app(scope, counted, send)
