"""Adversarial & positive-control security verification suite for PR-SEC-1A (#3061).

Covers all 8 non-overlapping security & API defense hardening items:
1. A1-B02 (`app/api/auth.py`):
   - `decode_token_claims` rejects `NaN`, `Infinity`, `-Infinity` JSON constants in BOTH JWT
     header and payload (`AuthError`), rejects non-finite/non-numeric/boolean `exp`, `nbf`,
     and `iat`, and rejects empty/non-string `jti` when present.
   - `create_access_token` requires finite non-boolean `expires_in > 0` and finite `exp`.
2. A1-B03 (`app/api/auth.py` + `app/api/config.py` + `config/serving/security_and_compute_limits.yaml`):
   - Config-first `max_failed_attempts_per_ip` (default `20`, env-overridable via
     `DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS_PER_IP`).
   - Two-tier `SlidingWindowLoginRateLimiter`: flooding thousands of bogus usernames from one
     `attacker_ip` trips the aggregate per-IP lockout ceiling and CANNOT evict or bypass
     `(attacker_ip, "admin")`, while legitimate distinct IPs remain unaffected.
3. A1-B04 & M-08 (`app/workspace/billing.py`):
   - `PostgresBillingStore._lock_org_row` issues
     `SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE` inside every mutating
     transaction (`set_plan_tier`, `grant_credits`, `debit_credits`, `create_api_key`,
     `create_webhook`, `create_batch_export`) BEFORE reading counts, balances, or `seq_no`.
   - `ScopedApiKey`, `CreatedApiKey`, and `create_api_key` explicitly document that workspace
     billing API keys are tenant-record/quota identifiers, NOT `/v1/*` bearer auth credentials.
4. H-04 (`app/api/responses.py`):
   - `CaseResult` fail-closed `@model_validator`: rejects stripped/incomplete `hold_union`,
     forged `report_go=True` while HOLDs are active, blank `non_reliance_notice`, or retired
     `F-5` HOLD-withdrawal phrasing, without altering `API_CONTRACT_VERSION` (`"4.1"`) or OpenAPI.
5. M-07 & A1-M01 (`app/web/auth_cookie.py`):
   - Malformed bracketed IPv6 `Origin` / `Referer` / `DUTCHBAY_WEB_ALLOWED_ORIGINS` (e.g.,
     `http://[::1`) fails closed with HTTP `403` (never `ValueError` -> HTTP `500`).
   - In production posture (`DUTCHBAY_ENV=production`), state-changing cookie-authenticated
     requests missing BOTH `Origin` and `Referer` (or carrying blank headers) are rejected with
     HTTP `403`, while permissive dev/test posture preserves headerless convenience.
6. W2-6-B02 (`api/request_limits.py`):
   - `RequestSizeMiddleware` rejects 5000-digit `Content-Length` (`-> 413`), non-digit
     `Content-Length` (`-> 400`), oversized `Content-Length` (`-> 413` short-circuited BEFORE
     calling downstream app), and oversized streaming bodies (`-> 413` without leaking unhandled
     `HTTPException`).
7. H-05 (`scripts/verify_deployment.py`):
   - JSON-first production deployment posture verifier fails closed (`ok=False`, exit `1`) on
     non-production `DUTCHBAY_ENV`, weak/placeholder `DUTCHBAY_JWT_SECRET`, disabled
     `DUTCHBAY_COOKIE_SECURE`, missing/wildcard/malformed `DUTCHBAY_WEB_ALLOWED_ORIGINS`,
     missing/`:memory:` workspace DB store, or empty/malformed `DUTCHBAY_API_USERS`, and passes
     (`ok=True`, exit `0`) when all controls are satisfied.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.responses import JSONResponse
from starlette.types import Message, Receive, Scope, Send

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api.request_limits import RequestSizeMiddleware, request_limits
from api.sensitivity_api import app as engine_app
from app.api.auth import (
    AuthError,
    SlidingWindowLoginRateLimiter,
    create_access_token,
    decode_token_claims,
    hash_password,
)
from app.api.config import (
    SERVING_SECURITY_LIMITS_PATH,
    load_serving_security_limits,
)
from app.api.main import app as web_app
from app.api.responses import (
    API_CONTRACT_VERSION,
    CaseResult,
    extract_hold_governance_fields,
)
from app.web.auth_cookie import (
    ALLOWED_ORIGINS_ENV,
    _allowed_origins,
    require_same_origin,
)
from app.workspace.billing import (
    CreatedApiKey,
    PostgresBillingStore,
    ScopedApiKey,
    SqliteBillingStore,
)
from app.workspace.store import WorkspaceNotFoundError
from scripts.verify_deployment import main as verify_deployment_main
from scripts.verify_deployment import verify_deployment_posture

_TEST_SECRET = "sec1a-unit-test-jwt-secret-0123456789abcdef0123456789"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sign_raw_jwt(header_raw: bytes, payload_raw: bytes, secret: str) -> str:
    h_seg = _b64url(header_raw)
    p_seg = _b64url(payload_raw)
    sig_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), sig_input, hashlib.sha256).digest()
    return f"{h_seg}.{p_seg}.{_b64url(sig)}"


# =============================================================================
# 1. A1-B02: Strict JWT Header/Payload JSON Constant & Claim Validation
# =============================================================================


def test_a1_b02_jwt_rejects_nonfinite_constants_and_malformed_claims() -> None:
    """decode_token_claims & create_access_token enforce finite non-bool claims and reject NaN/Inf."""
    # Positive control
    tok = create_access_token(
        "alice",
        secret=_TEST_SECRET,
        expires_in=600,
        now=1_700_000_000,
        issuer="dutchbay-iss",
        audience="dutchbay-aud",
    )
    claims = decode_token_claims(
        tok,
        secret=_TEST_SECRET,
        now=1_700_000_100,
        issuer="dutchbay-iss",
        audience="dutchbay-aud",
    )
    assert claims["sub"] == "alice"

    # create_access_token rejects bool, <= 0, NaN, Inf, and overflowing exp
    for bad_ttl in (True, False, 0, -10, float("nan"), float("inf"), "3600"):
        with pytest.raises(ValueError, match="expires_in"):
            create_access_token("alice", secret=_TEST_SECRET, expires_in=bad_ttl)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="exp"):
        create_access_token("alice", secret=_TEST_SECRET, now=1e308, expires_in=1e308)

    # decode_token_claims rejects invalid `now`
    for bad_now in (True, float("nan"), float("inf")):
        with pytest.raises(AuthError, match="invalid current timestamp"):
            decode_token_claims(tok, secret=_TEST_SECRET, now=bad_now)

    # Signed tokens carrying raw JSON NaN / Infinity / -Infinity in header OR payload -> AuthError
    valid_hdr = b'{"alg":"HS256","typ":"JWT"}'
    for bad_hdr in (
        b'{"alg":"HS256","typ":"JWT","x":NaN}',
        b'{"alg":"HS256","typ":"JWT","x":Infinity}',
        b'{"alg":"HS256","typ":"JWT","x":-Infinity}',
    ):
        forged = _sign_raw_jwt(
            bad_hdr, b'{"sub":"alice","exp":1700000900}', _TEST_SECRET
        )
        with pytest.raises(AuthError, match="non-finite JSON constant"):
            decode_token_claims(forged, secret=_TEST_SECRET, now=1_700_000_000)

    for bad_payload in (
        b'{"sub":"alice","exp":Infinity}',
        b'{"sub":"alice","exp":1700000900,"nbf":NaN}',
        b'{"sub":"alice","exp":1700000900,"iat":-Infinity}',
    ):
        forged = _sign_raw_jwt(valid_hdr, bad_payload, _TEST_SECRET)
        with pytest.raises(AuthError, match="non-finite JSON constant"):
            decode_token_claims(forged, secret=_TEST_SECRET, now=1_700_000_000)

    # Malformed nbf / iat / jti claims (bool, string, blank jti) -> AuthError; None is omitted/ignored
    for claim_patch, match in (
        ({"nbf": True}, "malformed nbf"),
        ({"nbf": "1700000000"}, "malformed nbf"),
        ({"nbf": 1_700_000_500}, "not yet valid"),
        ({"iat": False}, "malformed iat"),
        ({"iat": "1700000000"}, "malformed iat"),
        ({"iat": 1_700_000_500}, "issued in the future"),
        ({"jti": ""}, "malformed jti"),
        ({"jti": "   "}, "malformed jti"),
        ({"jti": 12345}, "malformed jti"),
    ):
        payload_dict: dict[str, Any] = {
            "sub": "alice",
            "exp": 1_700_000_900,
            **claim_patch,
        }
        raw_p = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
        signed = _sign_raw_jwt(valid_hdr, raw_p, _TEST_SECRET)
        with pytest.raises(AuthError, match=match):
            decode_token_claims(signed, secret=_TEST_SECRET, now=1_700_000_000)

    # Explicit null nbf / jti is tolerated when now is supplied
    null_opt = _sign_raw_jwt(
        valid_hdr,
        json.dumps(
            {"sub": "alice", "exp": 1_700_000_900, "nbf": None, "jti": None},
            separators=(",", ":"),
        ).encode("utf-8"),
        _TEST_SECRET,
    )
    assert (
        decode_token_claims(null_opt, secret=_TEST_SECRET, now=1_700_000_000)["sub"]
        == "alice"
    )


# =============================================================================
# 2. A1-B03: Two-Tier Per-(IP, User) + Aggregate Per-IP Login Rate Limiter
# =============================================================================


def test_a1_b03_two_tier_login_rate_limiter_blocks_username_spray_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flooding distinct bogus usernames from one IP trips per-IP lockout and cannot evict admin."""
    limits = load_serving_security_limits()
    assert limits.login_max_failed_attempts == 5
    assert limits.login_max_failed_attempts_per_ip == 20

    # Config-first YAML fallback (when optional max_failed_attempts_per_ip omitted) + env override
    raw_cfg = yaml.safe_load(SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8"))
    del raw_cfg["login_rate_limit"]["max_failed_attempts_per_ip"]
    legacy_path = tmp_path / "legacy_limits.yaml"
    legacy_path.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")
    legacy_limits = load_serving_security_limits(legacy_path)
    assert (
        legacy_limits.login_max_failed_attempts_per_ip
        == legacy_limits.login_max_failed_attempts
    )

    bad_login_map = tmp_path / "bad_login_map.yaml"
    bad_cfg = yaml.safe_load(SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8"))
    bad_cfg["login_rate_limit"] = ["not-a-map"]
    bad_login_map.write_text(yaml.safe_dump(bad_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="login_rate_limit must be a mapping"):
        load_serving_security_limits(bad_login_map)

    bad_login_key = tmp_path / "bad_login_key.yaml"
    bad_key_cfg = yaml.safe_load(
        SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8")
    )
    bad_key_cfg["login_rate_limit"]["extra_unknown"] = 10
    bad_login_key.write_text(yaml.safe_dump(bad_key_cfg), encoding="utf-8")
    with pytest.raises(ValueError, match="login_rate_limit keys mismatch"):
        load_serving_security_limits(bad_login_key)

    bad_non_str = tmp_path / "bad_login_nonstr.yaml"
    bad_non_str.write_text(
        SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8") + "  99: 1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="login_rate_limit keys must be strings"):
        load_serving_security_limits(bad_non_str)

    # Simulate tight LRU table (max_tracked_keys=8, max_failed_attempts=3, max_per_ip=6)
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_TRACKED_KEYS", "8")
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS", "3")
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS_PER_IP", "6")
    monkeypatch.setenv("DUTCHBAY_LOGIN_WINDOW_SECONDS", "60")

    clock_now = [1000.0]
    limiter = SlidingWindowLoginRateLimiter(clock=lambda: clock_now[0])

    # Attacker first fails twice on "admin", then sprays 25 bogus usernames to force LRU eviction
    # of ("203.0.113.9", "admin") from the 8-slot per-(IP, user) table.
    limiter.record_failure("203.0.113.9", "admin")
    limiter.record_failure("203.0.113.9", "admin")
    for idx in range(25):
        limiter.record_failure("203.0.113.9", f"bogus_{idx}")

    assert limiter.tracked_key_count() <= 8
    assert limiter.tracked_ip_count() == 1

    # Despite ("203.0.113.9", "admin") having been evicted from _failures, the aggregate per-IP
    # ceiling blocks ("203.0.113.9", "admin") immediately!
    retry = limiter.check_retry_after("203.0.113.9", "admin")
    assert retry is not None and retry >= 1

    # Honest user from a different IP is completely unaffected, and hits per-(IP, user)
    # ceiling cleanly after 3 failures (plus expired-key sweep when table fills after window).
    assert limiter.check_retry_after("198.51.100.42", "admin") is None
    for _ in range(3):
        limiter.record_failure("198.51.100.42", "admin")
    retry_user = limiter.check_retry_after("198.51.100.42", "admin")
    assert retry_user is not None and retry_user >= 1

    # After window expires, checking the expired IP key prunes it on read, and inserting
    # new keys purges remaining expired entries in _record_in_bounded_table.
    clock_now[0] += 61.0
    assert limiter.check_retry_after("203.0.113.9", "admin") is None
    for idx in range(9):
        limiter.record_failure(f"198.51.100.{idx + 1}", "fresh")
    limiter.reset()
    assert limiter.tracked_key_count() == 0 and limiter.tracked_ip_count() == 0


# =============================================================================
# 3. A1-B04 & M-08: PostgresBillingStore FOR UPDATE Row Lock & API Key Docstrings
# =============================================================================


class _FakePgCursor:
    """Deterministic DBAPI-2 cursor fake verifying `FOR UPDATE` precedes all reads/writes."""

    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        norm = " ".join(sql.split())
        self._state["queries"].append((norm, params))
        if norm == "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE":
            org_id = params[0]
            if org_id not in self._state["orgs"]:
                self._rows = []
            else:
                self._state["locked_in_tx"] = True
                self._rows = [(self._state["orgs"][org_id],)]
        elif norm == "SELECT created_at FROM organizations WHERE org_id = %s":
            org_id = params[0]
            self._rows = (
                [(self._state["orgs"][org_id],)]
                if org_id in self._state["orgs"]
                else []
            )
        elif "FROM org_billing_accounts WHERE org_id = %s" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read tier BEFORE acquiring FOR UPDATE org lock!"
            self._rows = [("enterprise", "2027-01-01T00:00:00+00:00")]
        elif (
            "FROM billing_credit_ledger WHERE org_id = %s AND idempotency_key = %s"
            in norm
        ):
            assert self._state[
                "locked_in_tx"
            ], "Checked idempotency BEFORE acquiring FOR UPDATE org lock!"
            self._rows = []
        elif "SUM(delta_credits)" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read balance BEFORE acquiring FOR UPDATE org lock!"
            self._rows = [(100,)]
        elif "MAX(seq_no)" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read seq_no BEFORE acquiring FOR UPDATE org lock!"
            self._rows = [(1,)]
        elif "SUM(-delta_credits)" in norm:
            assert self._state["locked_in_tx"]
            self._rows = [(0,)]
        elif "COUNT(*) FROM billing_batch_exports" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read export count BEFORE acquiring FOR UPDATE org lock!"
            self._rows = [(0,)]
        elif "SELECT expires_at, revoked_at FROM billing_api_keys" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read active API keys BEFORE acquiring FOR UPDATE org lock!"
            self._rows = []
        elif "COUNT(*) FROM billing_webhooks" in norm:
            assert self._state[
                "locked_in_tx"
            ], "Read active webhooks BEFORE acquiring FOR UPDATE org lock!"
            self._rows = [(0,)]
        elif (
            "FROM billing_batch_exports WHERE org_id = %s AND idempotency_key = %s"
            in norm
        ):
            assert self._state[
                "locked_in_tx"
            ], "Read batch exports BEFORE acquiring FOR UPDATE org lock!"
            self._rows = []
        elif "SELECT config_sha256 FROM case_revisions" in norm:
            assert self._state["locked_in_tx"]
            self._rows = [("a" * 64,)]
        else:
            self._rows = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def close(self) -> None:
        pass


class _FakePgConn:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "orgs": {"org-1": "2027-01-01T00:00:00+00:00"},
            "queries": [],
            "locked_in_tx": False,
        }

    def cursor(self) -> _FakePgCursor:
        self.state["locked_in_tx"] = False
        return _FakePgCursor(self.state)

    def commit(self) -> None:
        self.state["locked_in_tx"] = False

    def rollback(self) -> None:
        self.state["locked_in_tx"] = False

    def close(self) -> None:
        pass


def test_a1_b04_and_m08_postgres_for_update_locking_and_api_key_docstrings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every mutating PostgresBillingStore transaction locks organizations FOR UPDATE first."""
    monkeypatch.setenv(
        "DUTCHBAY_WEBHOOK_MASTER_KEY", "whk-master-key-0123456789abcdef0123456789"
    )
    fake_conn = _FakePgConn()
    pg_store = PostgresBillingStore(
        connection_factory=lambda: fake_conn, init_schema=False
    )

    ops: list[Callable[[], object]] = [
        lambda: pg_store.set_plan_tier("org-1", "enterprise", actor="alice"),
        lambda: pg_store.grant_credits("org-1", amount=10, actor="alice"),
        lambda: pg_store.debit_credits("org-1", amount=5, actor="alice"),
        lambda: pg_store.create_api_key(
            "org-1", label="ci-key", scopes=["cases:read"], created_by="alice"
        ),
        lambda: pg_store.create_webhook(
            "org-1",
            target_url="https://hooks.example.com/dutchbay",
            events=["batch.export.completed"],
            created_by="alice",
        ),
        lambda: pg_store.create_batch_export(
            "org-1",
            case_ids=["rev-1"],
            export_format="json",
            created_by="alice",
        ),
    ]
    for run_op in ops:
        fake_conn.state["queries"].clear()
        run_op()
        first_sql, first_params = fake_conn.state["queries"][0]
        assert (
            first_sql
            == "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE"
        )
        assert first_params == ("org-1",)

    # Missing org under FOR UPDATE raises WorkspaceNotFoundError cleanly.
    with pytest.raises(WorkspaceNotFoundError):
        pg_store.grant_credits("org-missing", amount=5, actor="alice")

    # SQLite base no-op _lock_org_row still works seamlessly via BEGIN IMMEDIATE.
    with SqliteBillingStore(":memory:") as sq:
        with sq._transaction() as cur:
            cur.execute(
                "INSERT INTO organizations (org_id, slug, name, created_at) "
                "VALUES (?, ?, ?, ?)",
                ("org-sq", "org-sq", "Org SQ", "2027-01-01T00:00:00+00:00"),
            )
        entry = sq.grant_credits("org-sq", amount=5, actor="alice")
        assert entry.balance_after == 5

    # M-08 docstring verification on ScopedApiKey, CreatedApiKey, and create_api_key.
    for doc in (
        ScopedApiKey.__doc__ or "",
        CreatedApiKey.__doc__ or "",
        PostgresBillingStore.create_api_key.__doc__ or "",
    ):
        assert "NOT" in doc and "/v1/" in doc


# =============================================================================
# 4. H-04: Fail-Closed CaseResult HOLD Governance Validator
# =============================================================================


def test_h04_case_result_enforces_active_hold_union_and_blocks_forged_report_go() -> (
    None
):
    """CaseResult rejects stripped hold_union, report_go=True under HOLDs, and blank notices."""
    assert API_CONTRACT_VERSION == "4.1"
    valid = CaseResult(status="success", scenario_variant="dutchbay_lendercase_2025Q4")
    assert valid.hold_union == HOLD_UNION
    assert valid.report_go is False
    assert valid.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    # Forged report_go=True while HOLDs are active -> ValidationError
    with pytest.raises(ValidationError, match="report_go cannot be True"):
        CaseResult(
            status="success",
            scenario_variant="dutchbay_lendercase_2025Q4",
            report_go=True,
        )

    # Emptied or partial hold_union missing active HOLD identifiers -> ValidationError
    with pytest.raises(ValidationError, match="missing active HOLD"):
        CaseResult(
            status="success",
            scenario_variant="dutchbay_lendercase_2025Q4",
            hold_union=(),
        )
    with pytest.raises(ValidationError, match="missing active HOLD"):
        CaseResult(
            status="success",
            scenario_variant="dutchbay_lendercase_2025Q4",
            hold_union=(HOLD_UNION[0],),
        )

    # Blank non_reliance_notice -> ValidationError
    with pytest.raises(ValidationError, match="non-empty disclosure"):
        CaseResult(
            status="success",
            scenario_variant="dutchbay_lendercase_2025Q4",
            non_reliance_notice="   ",
        )

    # extract_hold_governance_fields heals partial upstream dicts fail-closed
    healed_holds, healed_go, _ = extract_hold_governance_fields(
        {"hold_union": ("EXTRA-HOLD",), "report_go": True}
    )
    assert set(HOLD_UNION).issubset(set(healed_holds))
    assert healed_go is False


# =============================================================================
# 5. M-07 & A1-M01: Malformed IPv6 Origin 403 + Production Origin/Referer Gate
# =============================================================================


def _build_request(
    headers: dict[str, str],
    *,
    scheme: str = "https",
    host: str = "app.dutchbay.example",
) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()
    ]
    if not any(k == b"host" for k, _ in raw_headers):
        raw_headers.append((b"host", host.encode("latin-1")))
    scope: Scope = {
        "type": "http",
        "method": "POST",
        "scheme": scheme,
        "path": "/wizard/run",
        "headers": raw_headers,
    }
    return Request(scope)


def test_a1_m01_and_m07_malformed_ipv6_origin_and_production_missing_origin_403(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed IPv6 URLs return 403 (never 500), and production requires Origin or Referer."""
    # Malformed IPv6 in DUTCHBAY_WEB_ALLOWED_ORIGINS skipped safely without ValueError
    monkeypatch.setenv(
        ALLOWED_ORIGINS_ENV, "http://[::1, https://portal.dutchbay.example"
    )
    assert _allowed_origins() == frozenset({"https://portal.dutchbay.example"})

    # Malformed IPv6 in Origin or Referer raises clean HTTP 403 (never ValueError -> 500)
    for bad_hdr in (
        {"Origin": "http://[::1"},
        {"Origin": "https://[2001:db8::1:bad:port"},
        {"Referer": "http://[::1/wizard"},
    ):
        with pytest.raises(HTTPException) as exc:
            require_same_origin(_build_request(bad_hdr))
        assert exc.value.status_code == 403

    # Non-production posture allows headerless POST (backward-compatible local/CLI tests)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    require_same_origin(_build_request({}))

    # Production posture REJECTS headerless or blank-Origin/Referer state-changing requests with 403
    monkeypatch.setenv("DUTCHBAY_ENV", "production")
    for missing_hdrs in ({}, {"Origin": "   "}, {"Referer": "   "}):
        with pytest.raises(HTTPException) as exc_prod:
            require_same_origin(_build_request(missing_hdrs))
        assert exc_prod.value.status_code == 403

    # Production posture ALLOWS matching Origin or matching Referer
    require_same_origin(_build_request({"Origin": "https://app.dutchbay.example"}))
    require_same_origin(
        _build_request({"Referer": "https://portal.dutchbay.example/wizard"})
    )


# =============================================================================
# 6. W2-6-B02: RequestSizeMiddleware 5000-Digit Content-Length & ASGI 413 Safety
# =============================================================================


def test_w2_6_b02_request_size_middleware_handles_5000_digit_header_and_short_circuits() -> (
    None
):
    """5000-digit content-length, non-digit content-length, and streaming overflow never 500."""
    limit = request_limits().max_request_bytes
    app_called = [False]

    async def inner_app(scope: Scope, receive: Receive, send: Send) -> None:
        app_called[0] = True
        body = b""
        while True:
            msg: Message = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body", False):
                break
        resp = JSONResponse({"received": len(body)})
        await resp(scope, receive, send)

    guarded = RequestSizeMiddleware(inner_app)
    client = TestClient(guarded, raise_server_exceptions=True)

    # 1. 5,000-digit Content-Length (> Python's 4,300 int_max_str_digits) -> clean 413, inner_app NOT called!
    app_called[0] = False
    r_5000 = client.post(
        "/v1/cases",
        content=b"{}",
        headers={"Content-Length": "9" * 5000, "Content-Type": "application/json"},
    )
    assert r_5000.status_code == 413
    assert app_called[0] is False
    assert r_5000.json() == {"detail": f"The request is larger than {limit} bytes."}

    # 2. Malformed non-digit Content-Length -> clean 400, inner_app NOT called!
    app_called[0] = False
    r_bad_cl = client.post(
        "/v1/cases",
        content=b"{}",
        headers={"Content-Length": "12abc", "Content-Type": "application/json"},
    )
    assert r_bad_cl.status_code == 400
    assert app_called[0] is False

    # 3. Oversized Content-Length -> short-circuits with 413 BEFORE invoking inner_app!
    app_called[0] = False
    r_over = client.post(
        "/v1/cases",
        content=b"{}",
        headers={
            "Content-Length": str(limit + 1),
            "Content-Type": "application/json",
        },
    )
    assert r_over.status_code == 413
    assert app_called[0] is False

    # 4. Chunked streaming body exceeding limit -> caught cleanly and converted to ASGI 413!
    chunks = (b"x" * 65536 for _ in range((limit // 65536) + 2))
    r_stream = client.post(
        "/v1/cases",
        content=chunks,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r_stream.status_code == 413
    assert r_stream.json() == {"detail": f"The request is larger than {limit} bytes."}

    # 5. HX-Request header triggers HTML error fragment on 413; started response re-raises
    r_hx = client.post(
        "/v1/cases",
        content=b"{}",
        headers={
            "Content-Length": str(limit + 1),
            "HX-Request": "true",
            "Content-Type": "application/json",
        },
    )
    assert r_hx.status_code == 413
    assert r_hx.headers["content-type"].startswith("text/html")

    async def early_start_app(scope: Scope, receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        while True:
            msg: Message = await receive()
            if not msg.get("more_body", False):
                break

    started_client = TestClient(
        RequestSizeMiddleware(early_start_app), raise_server_exceptions=True
    )
    with pytest.raises(HTTPException) as exc_started:
        started_client.post(
            "/stream",
            content=(b"x" * 65536 for _ in range((limit // 65536) + 2)),
        )
    assert exc_started.value.status_code == 413

    # 6. Live engine_app and web_app both return 413 (with security headers on web_app) for 5000-digit header
    for target_app, path in ((engine_app, "/run-pipeline"), (web_app, "/v1/token")):
        resp = TestClient(target_app).post(
            path,
            content=b"{}",
            headers={"Content-Length": "9" * 5000, "Content-Type": "application/json"},
        )
        assert resp.status_code == 413


# =============================================================================
# 7. H-05: Production Deployment Posture Verifier (scripts/verify_deployment.py)
# =============================================================================


def test_h05_verify_deployment_posture_all_pass_and_fail_closed_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """verify_deployment_posture validates all 6 production gates without leaking secrets."""
    strong_secret = "prod-random-secret-key-9876543210-abcdef-0123456789"
    user_entry = f"operator:{hash_password('strong-pass', iterations=1)}"
    valid_env = {
        "DUTCHBAY_ENV": "production",
        "DUTCHBAY_JWT_SECRET": strong_secret,
        "DUTCHBAY_JWT_ISSUER": "https://auth.dutchbay.example",
        "DUTCHBAY_JWT_AUDIENCE": "dutchbay-api-prod",
        "DUTCHBAY_COOKIE_SECURE": "true",
        "DUTCHBAY_WEB_ALLOWED_ORIGINS": "https://app.dutchbay.example, https://dr.dutchbay.example",
        "DUTCHBAY_WORKSPACE_DB_PATH": str(tmp_path / "prod_workspace.sqlite"),
        "DUTCHBAY_API_USERS": user_entry,
    }
    report_ok = verify_deployment_posture(valid_env)
    assert report_ok["ok"] is True
    assert report_ok["failed_checks"] == []
    serialized = json.dumps(report_ok)
    assert strong_secret not in serialized
    assert user_entry not in serialized

    # DUTCHBAY_DATABASE_URL also satisfies durable_workspace_store (unless :memory:)
    pg_env = {k: v for k, v in valid_env.items() if k != "DUTCHBAY_WORKSPACE_DB_PATH"}
    pg_env["DUTCHBAY_DATABASE_URL"] = "postgresql://db.internal:5432/dutchbay"
    assert verify_deployment_posture(pg_env)["ok"] is True

    # Each individual control fails closed when weakened
    failure_cases: list[tuple[dict[str, str], str | None]] = [
        ({"DUTCHBAY_ENV": "development"}, "dutchbay_env_production"),
        ({"DUTCHBAY_JWT_SECRET": "changeme"}, "jwt_secret_strength"),
        ({"DUTCHBAY_JWT_SECRET": "short-secret-123"}, "jwt_secret_strength"),
        ({"DUTCHBAY_COOKIE_SECURE": "false"}, "cookie_secure_enabled"),
        ({"DUTCHBAY_COOKIE_SECURE": ""}, None),
        ({"DUTCHBAY_WEB_ALLOWED_ORIGINS": ""}, "web_allowed_origins"),
        ({"DUTCHBAY_WEB_ALLOWED_ORIGINS": " , / , "}, "web_allowed_origins"),
        ({"DUTCHBAY_WEB_ALLOWED_ORIGINS": "*"}, "web_allowed_origins"),
        ({"DUTCHBAY_WEB_ALLOWED_ORIGINS": "http://[::1"}, "web_allowed_origins"),
        (
            {"DUTCHBAY_WEB_ALLOWED_ORIGINS": "https://app.example/path"},
            "web_allowed_origins",
        ),
        ({"DUTCHBAY_WORKSPACE_DB_PATH": ":memory:"}, "durable_workspace_store"),
        ({"DUTCHBAY_WORKSPACE_DB_PATH": ""}, "durable_workspace_store"),
        ({"DUTCHBAY_DATABASE_URL": "sqlite:///:memory:"}, "durable_workspace_store"),
        ({"DUTCHBAY_API_USERS": ""}, "api_users_configured"),
        ({"DUTCHBAY_API_USERS": "malformed_no_colon"}, "api_users_configured"),
    ]
    for patch, expected_failed in failure_cases:
        candidate = {**valid_env, **patch}
        res = verify_deployment_posture(candidate)
        if expected_failed is None:
            assert res["ok"] is True
        else:
            assert res["ok"] is False
            assert expected_failed in res["failed_checks"]

    # CLI main(["verify_deployment.py", "--env", ...]) exits 0 on valid env, 1 on failed env, 2 on unknown argument, emitting valid JSON
    for k, v in valid_env.items():
        monkeypatch.setenv(k, v)
    assert verify_deployment_main(["verify_deployment.py", "--env", "--pretty"]) == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert out_ok["ok"] is True

    monkeypatch.setenv("DUTCHBAY_ENV", "development")
    assert verify_deployment_main(["verify_deployment.py", "--env"]) == 1
    out_fail = json.loads(capsys.readouterr().out)
    assert out_fail["ok"] is False

    assert verify_deployment_main(["verify_deployment.py", "--env", "--bad-flag"]) == 2
    out_arg_err = json.loads(capsys.readouterr().out)
    assert (
        out_arg_err["ok"] is False and "cli_arguments" in out_arg_err["failed_checks"]
    )
