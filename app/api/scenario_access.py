"""Which account a web request acts for, and whether it owns the committed scenarios (#3061).

Each user sees only their own scenarios. The scenarios that come with the program belong to
one account (:func:`committed_scenario_owner`); to every other account they do not exist.

The account of the request is held in a context variable, so that one check in
:func:`app.models.inputs.variant_scenario_paths` serves the pages, the ``/v1`` routes and the
jobs alike. :class:`ScenarioAccountMiddleware` starts every request as nobody and the two
dependencies name the signed-in user, so a route that forgets them shows too little, never
too much. Outside a web request (command line, worker, tests) nothing is limited: the worker
runs only what a request was allowed to queue.
"""

from __future__ import annotations

import os
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

import yaml
from fastapi import Depends
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.auth import _api_users, get_current_subject
from app.web.auth_cookie import require_web_user

#: Names the account that the committed scenarios belong to.
SCENARIO_OWNER_ENV = "DUTCHBAY_SCENARIO_OWNER"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _REPO_ROOT / "config" / "web" / "scenario_access.yaml"

#: ``None`` outside a web request; "" for a request without a signed-in user.
_account: ContextVar[Optional[str]] = ContextVar("scenario_account", default=None)


def committed_scenario_owner() -> Optional[str]:
    """The account that the committed scenarios belong to, or ``None`` when none is named.

    Without the setting, the only account there is owns them. With several accounts and no
    setting they belong to nobody.
    """
    named = os.environ.get(SCENARIO_OWNER_ENV, "").strip()
    if named:
        return named
    accounts = list(_api_users())
    return accounts[0] if len(accounts) == 1 else None


def may_use_committed_scenarios() -> bool:
    """Whether the committed scenarios exist for whoever is asking."""
    account = _account.get()
    return account is None or (account != "" and account == committed_scenario_owner())


async def scenario_account(subject: str = Depends(get_current_subject)) -> str:
    """The signed-in ``/v1`` user; from here on the request acts for that account.

    ``async`` on purpose: a plain function would run in a worker thread and its context
    would be lost.
    """
    _account.set(subject)
    return subject


async def web_scenario_account(subject: str = Depends(require_web_user)) -> str:
    """The signed-in user of a web page; see :func:`scenario_account`."""
    _account.set(subject)
    return subject


class ScenarioAccountMiddleware:
    """Start every HTTP request as nobody, until a dependency names the user."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = _account.set("")
        try:
            await self.app(scope, receive, send)
        finally:
            _account.reset(token)


@lru_cache(maxsize=1)
def _owner_only_folders() -> tuple[Path, ...]:
    loaded = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
    names = loaded.get("owner_only_folders") if isinstance(loaded, dict) else None
    if not isinstance(names, list) or not names:
        raise ValueError(f"{_CONFIG_PATH} must list owner_only_folders")
    return tuple(_any_case((_REPO_ROOT / str(name)).resolve()) for name in names)


def _any_case(path: Path) -> Path:
    """The path without its letter case, which a Mac's disk ignores."""
    return Path(str(path).casefold())


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def owner_only_file_named_in(value: Any) -> Optional[str]:
    """The first text in ``value`` that names a place in the owner's folders.

    ``None`` for the owner. The answer does not depend on whether the file exists.
    """
    if may_use_committed_scenarios():
        return None
    for text in _strings(value):
        if not text.strip():
            continue
        try:
            place = _any_case((_REPO_ROOT / Path(text.strip()).expanduser()).resolve())
        except (OSError, RuntimeError, ValueError):
            continue  # Not a path: too long, a null character or an unknown home.
        if any(place.is_relative_to(folder) for folder in _owner_only_folders()):
            return text
    return None
