"""A sign-out counts in every process and after a restart, and doubt lets nobody in."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import auth, workspaces_router
from app.api.auth import create_access_token, hash_password
from app.api.main import app
from app.web.auth_cookie import COOKIE_NAME

ROOT = Path(__file__).resolve().parents[2]
SECRET = "sign-out-records-test-secret-0123456789abcdef"
API = "/v1/workspaces/organizations"
PAGE = {"accept": "text/html"}


@pytest.fixture(autouse=True)
def _environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("DUTCHBAY_ENV", "DUTCHBAY_JWT_ISSUER", "DUTCHBAY_JWT_AUDIENCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS", f"alice:{hash_password('pw', iterations=1)}"
    )
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", str(tmp_path / "ws.sqlite"))
    workspaces_router.reset_workspace_store()
    yield
    workspaces_router.reset_workspace_store()


def _browser() -> TestClient:
    return TestClient(app, follow_redirects=False)


def _api(token: str) -> int:
    headers = {"Authorization": f"Bearer {token}"}
    return _browser().get(API, headers=headers).status_code


def _page(token: str) -> int:
    return _browser().get("/wizard", cookies={COOKIE_NAME: token}).status_code


def _sign_out_by_api(token: str) -> int:
    headers = {"Authorization": f"Bearer {token}"}
    return _browser().post("/v1/auth/revoke", headers=headers).status_code


def _sign_out_by_page(token: str) -> int:
    answer = _browser().post("/logout", cookies={COOKIE_NAME: token}, headers=PAGE)
    return answer.status_code


def _restart() -> None:
    """Forget everything the process holds in memory; the database file stays."""
    workspaces_router.reset_workspace_store()


@pytest.mark.parametrize("sign_out", [_sign_out_by_api, _sign_out_by_page])
def test_a_signed_out_login_is_refused_at_once_and_after_a_restart(sign_out) -> None:
    token = create_access_token("alice", secret=SECRET)
    other = create_access_token("alice", secret=SECRET)
    assert _api(token) == 200 and _page(token) == 200
    assert sign_out(token) in (200, 303)
    for _ in range(2):
        assert _api(token) == 401
        assert _page(token) == 303
        assert _api(other) == 200
        _restart()


def test_a_sign_out_counts_in_a_second_process(tmp_path: Path) -> None:
    # Issued in the second after the one in which this test's database begins.
    token = create_access_token("alice", secret=SECRET, now=int(time.time()) + 1)
    assert _api(token) == 200
    code = (
        "import sys; from fastapi.testclient import TestClient; "
        "from app.api.main import app; "
        "h={'Authorization': 'Bearer '+sys.argv[1]}; c=TestClient(app); "
        "assert c.post('/v1/auth/revoke', headers=h).status_code == 200"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    subprocess.run([sys.executable, "-c", code, token], check=True, env=env, cwd=ROOT)
    assert _api(token) == 401
    assert _page(token) == 303


def test_nobody_is_let_in_when_the_records_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = create_access_token("alice", secret=SECRET)
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", str(blocked / "ws.sqlite"))
    assert _api(token) == 503
    assert _page(token) == 503
    page = _browser().get("/wizard", cookies={COOKIE_NAME: token}, headers=PAGE)
    assert page.status_code == 503
    assert "sign-in records cannot be reached" in page.text
    assert "<html" in page.text
    fragment = _browser().get(
        "/wizard", cookies={COOKIE_NAME: token}, headers={"HX-Request": "true"}
    )
    assert fragment.status_code == 503 and "<html" not in fragment.text


def test_nobody_is_let_in_or_told_signed_out_when_the_records_fail_later() -> None:
    token = create_access_token("alice", secret=SECRET)
    assert _api(token) == 200
    workspaces_router.get_workspace_store().close()
    assert _api(token) == 503
    answer = _browser().post("/logout", cookies={COOKIE_NAME: token}, headers=PAGE)
    assert answer.status_code == 503
    assert "set-cookie" not in answer.headers
    assert "try again" in answer.text


def test_a_sign_out_that_cannot_be_written_is_not_reported_as_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = create_access_token("alice", secret=SECRET)
    store = workspaces_router.get_workspace_store()

    def refuse(_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "revoke_token", refuse)
    assert _sign_out_by_api(token) == 503
    assert _sign_out_by_page(token) == 503


@pytest.mark.parametrize("database", [True, False])
def test_a_login_older_than_empty_records_is_refused(
    monkeypatch: pytest.MonkeyPatch, database: bool
) -> None:
    """Empty records can't show that an older login was not signed out."""
    if not database:
        monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
    before = int(auth._PROCESS_STARTED_AT) - 5
    old = create_access_token("alice", secret=SECRET, now=before)
    assert _api(old) == 401
    assert _page(old) == 303
    assert _api(create_access_token("alice", secret=SECRET)) == 200


@pytest.mark.parametrize("database", [True, False])
@pytest.mark.parametrize(
    ("seconds_after", "api", "page"), [(-1, 401, 303), (0, 401, 303), (1, 200, 200)]
)
def test_a_login_from_the_very_second_of_the_restart_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    database: bool,
    seconds_after: int,
    api: int,
    page: int,
) -> None:
    """A token holds whole seconds, so that second may lie before the restart."""
    if not database:
        monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
    second = int(time.time()) - 30
    monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", second + 0.9)
    token = create_access_token("alice", secret=SECRET, now=second + seconds_after)
    assert _api(token) == api
    assert _page(token) == page


def test_a_login_from_the_very_second_the_older_database_began_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second = int(time.time()) - 60
    monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", second + 30.0)
    store = workspaces_router.get_workspace_store()
    store._recorded_since = second + 0.9  # type: ignore[attr-defined]
    for seconds_after, answer in ((0, 401), (1, 200)):
        token = create_access_token("alice", secret=SECRET, now=second + seconds_after)
        assert _api(token) == answer


def test_a_restart_keeps_logins_when_the_database_is_older(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = create_access_token("alice", secret=SECRET, now=int(time.time()) - 60)
    store = workspaces_router.get_workspace_store()
    store._recorded_since = time.time() - 3600  # type: ignore[attr-defined]
    assert _api(token) == 200


def test_without_a_database_a_sign_out_counts_until_the_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
    token = create_access_token("alice", secret=SECRET)
    assert _page(token) == 200
    assert _sign_out_by_page(token) == 303
    assert _api(token) == 401
    assert _page(token) == 303


def test_signing_out_without_a_valid_session_still_goes_to_the_login_page() -> None:
    for cookies in ({}, {COOKIE_NAME: "not-a-token"}):
        answer = _browser().post("/logout", cookies=cookies)
        assert answer.status_code == 303
        assert answer.headers["location"] == "/login"
