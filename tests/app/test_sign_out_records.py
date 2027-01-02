"""A sign-out counts in every process and after a restart, and doubt lets nobody in."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app.api import auth, workspaces_router
from app.api.auth import (
    AuthError,
    SignOutRecordsUnavailable,
    create_access_token,
    decode_token,
    decode_token_claims,
    ensure_revocation_store_ready,
    hash_password,
    login_for_access_token,
)
from app.api.main import app
from app.web.auth_cookie import COOKIE_NAME
from app.workspace.store import WorkspaceError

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
def test_a_signed_out_login_is_refused_at_once_and_after_a_restart(
    sign_out: Callable[[str], int],
) -> None:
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
    # Initialize the SQLite database epoch first so an integer-second clock tick
    # between time.time() and first DB open can never postdate the minted token.
    recorded = ensure_revocation_store_ready()
    token = create_access_token(
        "alice", secret=SECRET, now=max(int(time.time()), int(recorded)) + 1
    )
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
    """A whole-second token from the second the active store began is refused."""
    second = int(time.time()) - 30
    if database:
        monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", second - 30.0)
        store = workspaces_router.get_workspace_store()
        store._recorded_since = second + 0.9  # type: ignore[attr-defined]
    else:
        monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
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


def test_fresh_empty_durable_db_refuses_pre_db_tokens_and_accepts_post_db_logins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (S-D5-02): a newly created empty durable DB never falls back to _PROCESS_STARTED_AT."""
    monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", time.time() - 120.0)
    pre_db_token = create_access_token("alice", secret=SECRET)
    assert _api(pre_db_token) == 200

    fresh_db = tmp_path / "fresh_replacement.sqlite"
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", str(fresh_db))
    workspaces_router.reset_workspace_store()

    with TestClient(app, follow_redirects=False) as live_client:
        assert fresh_db.exists()
        # (a) Token issued before the freshly initialized empty DB is refused (401 / 303).
        assert (
            live_client.get(
                API, headers={"Authorization": f"Bearer {pre_db_token}"}
            ).status_code
            == 401
        )
        assert (
            live_client.get("/wizard", cookies={COOKIE_NAME: pre_db_token}).status_code
            == 303
        )

        # (b) API and web login tokens minted after the durable DB is initialized are accepted (200).
        tok_resp = live_client.post(
            "/v1/token", json={"username": "alice", "password": "pw"}
        )
        assert tok_resp.status_code == 200
        post_db_token = tok_resp.json()["access_token"]
        assert (
            live_client.get(
                API, headers={"Authorization": f"Bearer {post_db_token}"}
            ).status_code
            == 200
        )
        assert (
            live_client.get("/wizard", cookies={COOKIE_NAME: post_db_token}).status_code
            == 200
        )

        web_login = live_client.post(
            "/login",
            content="username=alice&password=pw",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert web_login.status_code == 303
        web_cookie = web_login.cookies[COOKIE_NAME]
        assert (
            live_client.get("/wizard", cookies={COOKIE_NAME: web_cookie}).status_code
            == 200
        )


def test_login_fails_closed_503_when_durable_store_is_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "not_a_dir"
    blocked.write_text("file", encoding="utf-8")
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", str(blocked / "ws.sqlite"))
    workspaces_router.reset_workspace_store()

    with TestClient(app, follow_redirects=False) as live_client:
        assert live_client.get("/health").status_code == 200
        api_login = live_client.post(
            "/v1/token", json={"username": "alice", "password": "pw"}
        )
        assert api_login.status_code == 503
        web_login = live_client.post(
            "/login",
            content="username=alice&password=pw",
            headers={**PAGE, "content-type": "application/x-www-form-urlencoded"},
        )
        assert web_login.status_code == 503
        assert "set-cookie" not in web_login.headers


def _signed_token(payload: dict[str, Any]) -> str:
    header_b64 = auth._b64url_encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode()
    )
    payload_b64 = auth._b64url_encode(
        json.dumps(payload, separators=(",", ":")).encode()
    )
    sig = hmac.new(
        SECRET.encode("utf-8"),
        f"{header_b64}.{payload_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{header_b64}.{payload_b64}.{auth._b64url_encode(sig)}"


@pytest.mark.parametrize("bad_iat", [True, False, None, "1700000000"])
def test_boolean_and_non_numeric_iat_claims_are_refused(
    monkeypatch: pytest.MonkeyPatch, bad_iat: Any
) -> None:
    """Boolean iat (True == 1 > 0) must never satisfy recorded_since age checks."""
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
    monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", 0.0)
    forged = _signed_token(
        {
            "sub": "alice",
            "jti": "jti-bool-check",
            "iat": bad_iat,
            "exp": int(time.time()) + 3600,
        }
    )
    with pytest.raises(
        AuthError, match="malformed iat claim|older than the sign-out records"
    ):
        decode_token(forged, secret=SECRET)
    assert _api(forged) == 401


def test_empty_schema_migrations_fails_closed_503() -> None:
    token = create_access_token("alice", secret=SECRET)
    store = workspaces_router.get_workspace_store()
    with store._transaction() as cur:  # type: ignore[attr-defined]
        cur.execute("DELETE FROM schema_migrations")
    store._recorded_since = None  # type: ignore[attr-defined]
    with pytest.raises(WorkspaceError, match="schema_migrations is empty"):
        store.recorded_since()
    with pytest.raises(SignOutRecordsUnavailable):
        login_for_access_token("alice", "pw")
    assert _api(token) == 503


def test_store_timestamp_edge_guards_and_same_tick_issuance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="finite numeric timestamp"):
        create_access_token("alice", secret=SECRET, now=True)

    # Broken durable store does not crash pure create_access_token(now=None), while API fails 503.
    blocked = tmp_path / "blocked_file"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", str(blocked / "ws.sqlite"))
    workspaces_router.reset_workspace_store()
    unbacked_tok = create_access_token("alice", secret=SECRET)
    assert _api(unbacked_tok) == 503

    # Same-tick clock tie advances issued by 1 ULP past recorded_since.
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH")
    workspaces_router.reset_workspace_store()
    fixed_ts = 1_750_000_000.5
    monkeypatch.setattr(auth, "_PROCESS_STARTED_AT", fixed_ts)
    monkeypatch.setattr(auth.time, "time", lambda: fixed_ts)
    tie_tok = create_access_token("alice", secret=SECRET)
    claims = decode_token_claims(tie_tok, secret=SECRET)
    assert claims["iat"] > fixed_ts

    # Non-finite recorded_since from a custom store fails closed with 503.
    class _NanSinceStore:
        def revoke_token(self, token: Any) -> Any:
            return token

        def is_token_revoked(self, jti: str) -> bool:
            del jti
            return False

        def recorded_since(self) -> float:
            return float("nan")

    nan_store = _NanSinceStore()
    auth.configure_revocation_store(nan_store)
    with pytest.raises(SignOutRecordsUnavailable):
        ensure_revocation_store_ready()
    with pytest.raises(SignOutRecordsUnavailable):
        decode_token_claims(tie_tok, secret=SECRET, revocation_store=nan_store)
