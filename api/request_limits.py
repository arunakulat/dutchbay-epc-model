"""Limits on what one web request may carry: its size, its names and its nesting.

The limits are in ``config/defaults.yaml`` (``defaults.api.request_limits``). They are
checked while a request is read, before the scenario is run, stored or written to a log.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import Annotated, Any

import yaml  # project core dependency
from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.path_safety import REPO_ROOT


class RequestLimits(BaseModel):
    """The limits in ``defaults.api.request_limits``; each must be stated."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    max_request_bytes: int = Field(gt=0)
    max_name_length: int = Field(gt=0)
    max_names: int = Field(gt=0)
    max_values: int = Field(gt=0)
    max_nesting_depth: int = Field(gt=0)


@lru_cache(maxsize=1)
def request_limits() -> RequestLimits:
    """Return the limits from ``config/defaults.yaml``; fail when one is missing."""
    data = yaml.safe_load((REPO_ROOT / "config" / "defaults.yaml").read_text("utf-8"))
    return RequestLimits.model_validate(data["defaults"]["api"]["request_limits"])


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
    """Refuse a request body that is larger than the limit, before it is parsed."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = request_limits().max_request_bytes
        refusal = f"The request is larger than {limit} bytes."
        for name, value in scope["headers"]:
            if name == b"content-length" and value.isdigit() and int(value) > limit:
                await JSONResponse(
                    {"detail": refusal}, status.HTTP_413_CONTENT_TOO_LARGE
                )(scope, receive, send)
                return
        read = 0

        async def counted() -> Message:
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > limit:
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, refusal)
            return message

        await self.app(scope, counted, send)
