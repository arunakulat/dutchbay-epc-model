"""D-11 (#2916) independent verification suite:
1. Bounded concurrency semaphore (503) & wall-clock timeout (504) on HTMX wizard
   routes (/wizard/run, /wizard/report.{html,pdf,xlsx}) and POST /v1/run-pipeline.
2. Config-sourced physical upper bounds (num_turbines, hub_height_m, bool/np.bool_/inf
   rejection) across WindFarmInputs & WindJobRequest, plus per-subject active job quota
   across InMemoryJobStore, AuditingJobStore, and RedisJobStore.
3. CWE-307 sliding-window (ip, username) failed-login rate limiter returning HTTP 429 +
   Retry-After on POST /v1/token and POST /login, with bounded LRU memory eviction,
   window expiry, and server-500 exclusion.
4. Local intake server & wizard JS hardening: empty/missing/duplicate Host & Origin
   refusal, /api/health Host check, POST & GET error sanitization (zero filesystem path
   or raw OSError/YAMLError/ImportError leakage), and flushCurrentStep() in download().
"""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterator

import numpy as np
import pytest
import yaml
from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import HTMLResponse, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError

import api.pipeline_api as pipeline_api
import app.api.jobs_router as jobs_router
import app.api.main as api_main
from analytics.run_intake_server import (
    CSRF_HEADER,
    _is_loopback_host,
    _is_loopback_origin,
    _sanitize_client_error,
    make_handler,
)
from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT
from app.api.auth import (
    SlidingWindowLoginRateLimiter,
    create_access_token,
    hash_password,
    rate_limited_login_for_access_token,
)
from app.api.config import (
    SERVING_SECURITY_LIMITS_PATH,
    SERVING_SECURITY_LIMITS_SCHEMA,
    load_serving_security_limits,
)
from app.jobs.audit_ledger import with_audit_ledger
from app.jobs.models import AnalysisJobRequest, JobState, WindJobRequest
from app.jobs.redis_store import RedisJobStore
from app.jobs.store import InMemoryJobStore
from app.models.inputs import WindFarmInputs

_SECRET = "d11-test-signing-secret-0123456789abcdef"
_USER = "analyst"
_PASS = "correct-horse-battery-staple"


def _valid_wind_farm_kwargs(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "scenario_variant": "lendercase",
        "site_name": "Dutch Bay",
        "capacity_mw": 147.0,
        "capacity_factor": 0.324,
        "project_life_years": 25,
        "ppa_price_lkr_per_kwh": 22.0,
        "ppa_term_years": 20,
        "capex_total_usd": 159_120_000.0,
        "opex_annual_usd": 6_000_000.0,
        "fx_start_lkr_per_usd": 333.79,
    }
    base.update(overrides)
    return base


def _valid_wizard_form(**overrides: str) -> Dict[str, str]:
    form: Dict[str, str] = {
        "scenario_variant": "lendercase",
        "site_name": "Dutch Bay",
        "capacity_mw": "147.0",
        "capacity_factor": "0.324",
        "project_life_years": "25",
        "num_turbines": "14",
        "hub_height_m": "150.0",
        "ppa_price_lkr_per_kwh": "22.0",
        "ppa_term_years": "20",
        "capex_total_usd": "159120000",
        "opex_annual_usd": "6000000",
        "fx_start_lkr_per_usd": "333.79",
    }
    form.update(overrides)
    return form


def _valid_wind_job_request(
    *, num_turbines: Any = 14, hub_height_m: Any = 150.0
) -> WindJobRequest:
    return WindJobRequest(
        inputs=WindFarmInputs(**_valid_wind_farm_kwargs()),
        site_lat=8.33,
        site_lon=79.76,
        turbine_model="iea_reference_10mw",
        num_turbines=num_turbines,
        hub_height_m=hub_height_m,
        resource_mode="weibull",
        weibull_a=8.199,
        weibull_k=2.665,
    )


class _FakeRequest:
    async def is_disconnected(self) -> bool:
        return False


class _DictRedis:
    """Minimal duck-typed sync Redis client implementing ONLY get/set."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        return True


@pytest.fixture()
def authed_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"{_USER}:{hash_password(_PASS)}")
    with TestClient(api_main.app) as client:
        yield client


def _bearer_headers() -> dict[str, str]:
    tok = create_access_token(_USER, secret=_SECRET)
    return {"Authorization": f"Bearer {tok}"}


def _cookie_login(client: TestClient) -> None:
    resp = client.post(
        "/login",
        data={"username": _USER, "password": _PASS},
        follow_redirects=False,
    )
    assert resp.status_code == 303


# --------------------------------------------------------------------------- #
# 1. Config-first YAML validation (ARCH-01)
# --------------------------------------------------------------------------- #
def test_serving_security_limits_yaml_loads_and_validates_strictly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = load_serving_security_limits()
    assert SERVING_SECURITY_LIMITS_PATH.is_file()
    assert limits.max_num_turbines == 500
    assert limits.max_hub_height_m == pytest.approx(350.0)
    assert limits.max_active_jobs_per_subject == 4
    assert limits.login_max_failed_attempts == 5
    assert limits.login_window_seconds == pytest.approx(60.0)
    assert limits.login_max_tracked_keys == 4096

    # Malformed schema, extra keys, boolean values, or non-positive overrides fail closed.
    bad_yaml = tmp_path / "bad_limits.yaml"
    bad_yaml.write_text("schema_version: wrong\n", encoding="utf-8")
    with pytest.raises(ValueError, match="keys mismatch"):
        load_serving_security_limits(bad_yaml)

    bad_bool = yaml.safe_load(SERVING_SECURITY_LIMITS_PATH.read_text(encoding="utf-8"))
    assert bad_bool["schema_version"] == SERVING_SECURITY_LIMITS_SCHEMA
    bad_bool["physical_bounds"]["max_num_turbines"] = True
    bool_path = tmp_path / "bool_limits.yaml"
    bool_path.write_text(yaml.safe_dump(bad_bool), encoding="utf-8")
    with pytest.raises(ValueError, match="positive integer"):
        load_serving_security_limits(bool_path)

    monkeypatch.setenv("DUTCHBAY_MAX_NUM_TURBINES", "0")
    with pytest.raises(ValueError, match="DUTCHBAY_MAX_NUM_TURBINES"):
        load_serving_security_limits()

    monkeypatch.setenv("DUTCHBAY_MAX_NUM_TURBINES", "not-an-int")
    with pytest.raises(ValueError, match="DUTCHBAY_MAX_NUM_TURBINES"):
        load_serving_security_limits()

    monkeypatch.delenv("DUTCHBAY_MAX_NUM_TURBINES")
    monkeypatch.setenv("DUTCHBAY_MAX_HUB_HEIGHT_M", "nan")
    with pytest.raises(ValueError, match="DUTCHBAY_MAX_HUB_HEIGHT_M"):
        load_serving_security_limits()


# --------------------------------------------------------------------------- #
# 2. Bounded Wizard & POST /v1/run-pipeline Compute (503 shed + 504 timeout)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "wizard_path",
    [
        "/wizard/run",
        "/wizard/report.html",
        "/wizard/report.pdf",
        "/wizard/report.xlsx",
    ],
)
def test_wizard_compute_routes_shed_503_when_semaphore_locked(
    wizard_path: str,
    authed_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cookie_login(authed_client)
    locked_sem = asyncio.Semaphore(0)
    monkeypatch.setattr(api_main, "_get_compute_semaphore", lambda: locked_sem)

    resp = authed_client.post(wizard_path, data=_valid_wizard_form())
    assert resp.status_code == 503
    assert "compute capacity" in resp.text


@pytest.mark.parametrize(
    ("wizard_path", "runner_attr"),
    [
        ("/wizard/run", "build_case_surface"),
        ("/wizard/report.html", "run_case_report_html"),
        ("/wizard/report.pdf", "run_case_report_pdf"),
        ("/wizard/report.xlsx", "run_case_workbook"),
    ],
)
def test_wizard_compute_routes_enforce_504_timeout(
    wizard_path: str,
    runner_attr: str,
    authed_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cookie_login(authed_client)
    release = threading.Event()

    def _hang(_inputs: Any) -> Any:
        release.wait(2.0)
        return HTMLResponse(content="late")

    monkeypatch.setattr(api_main, runner_attr, _hang)
    monkeypatch.setattr(api_main, "SYNC_ROUTE_TIMEOUT_SECONDS", 0.04)
    try:
        resp = authed_client.post(wizard_path, data=_valid_wizard_form())
        assert resp.status_code == 504
        assert "time limit" in resp.text
        # The page shows it: a fragment, and not one that blames the inputs.
        assert resp.headers["content-type"].startswith("text/html")
        assert "The run took too long" in resp.text
        assert "correct the inputs" not in resp.text
    finally:
        release.set()


def test_wizard_report_routes_render_error_fragment_on_bad_scenario_400(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cookie_login(authed_client)

    def _bad_scenario(_inputs: Any) -> Response:
        raise HTTPException(status_code=400, detail="Invalid scenario: AEP mismatch")

    monkeypatch.setattr(api_main, "run_case_report_html", _bad_scenario)
    resp = authed_client.post("/wizard/report.html", data=_valid_wizard_form())
    assert resp.status_code == 400
    assert "AEP mismatch" in resp.text
    assert not resp.text.lstrip().startswith("{")


def test_run_pipeline_http_route_enforces_503_semaphore_and_504_timeout(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _bearer_headers()
    payload = {"config_path": "scenarios/dutchbay_lendercase_2025Q4.yaml"}

    # 1) Semaphore full -> 503 before entering run_pipeline.
    locked_sem = asyncio.Semaphore(0)
    monkeypatch.setattr(api_main, "_get_compute_semaphore", lambda: locked_sem)
    resp_503 = authed_client.post("/v1/run-pipeline", json=payload, headers=headers)
    assert resp_503.status_code == 503

    # Also applies to the /v1/sensitivity/run-tornado/ route.
    resp_sens_503 = authed_client.post(
        "/v1/sensitivity/run-tornado/",
        json={"config_path": payload["config_path"], "parameters": []},
        headers=headers,
    )
    assert resp_sens_503.status_code == 503

    # 2) Slow worker -> 504 timeout.
    monkeypatch.setattr(
        api_main, "_get_compute_semaphore", lambda: asyncio.Semaphore(2)
    )
    monkeypatch.setattr(api_main, "SYNC_ROUTE_TIMEOUT_SECONDS", 0.04)
    release = threading.Event()

    def _slow_pipeline(_req: Any) -> Any:
        release.wait(2.0)
        raise AssertionError("timed out caller already returned 504")

    monkeypatch.setattr(pipeline_api, "run_pipeline", _slow_pipeline)
    try:
        resp_504 = authed_client.post("/v1/run-pipeline", json=payload, headers=headers)
        assert resp_504.status_code == 504
        assert "time limit" in resp_504.json()["detail"]
    finally:
        release.set()


# --------------------------------------------------------------------------- #
# 3. Physical Input Caps & Per-Subject Job Concurrency Quota
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("bad_turbines", "bad_hub"),
    [
        (501, 150.0),
        (100_000, 150.0),
        (True, 150.0),
        (np.bool_(True), 150.0),
        (14, 350.1),
        (14, 1e9),
        (14, float("inf")),
        (14, float("nan")),
        (14, False),
        (14, np.bool_(False)),
    ],
)
def test_physical_upper_bounds_enforced_on_inputs_and_job_requests(
    bad_turbines: Any, bad_hub: Any
) -> None:
    with pytest.raises(ValidationError):
        WindFarmInputs(
            **_valid_wind_farm_kwargs(num_turbines=bad_turbines, hub_height_m=bad_hub)
        )
    with pytest.raises(ValidationError):
        _valid_wind_job_request(num_turbines=bad_turbines, hub_height_m=bad_hub)


def test_physical_bounds_boundary_values_accepted() -> None:
    limits = load_serving_security_limits()
    wf = WindFarmInputs(
        **_valid_wind_farm_kwargs(
            num_turbines=limits.max_num_turbines,
            hub_height_m=limits.max_hub_height_m,
        )
    )
    assert wf.num_turbines == limits.max_num_turbines
    assert wf.hub_height_m == pytest.approx(limits.max_hub_height_m)

    jr = _valid_wind_job_request(
        num_turbines=limits.max_num_turbines,
        hub_height_m=limits.max_hub_height_m,
    )
    assert jr.num_turbines == limits.max_num_turbines
    assert jr.hub_height_m == pytest.approx(limits.max_hub_height_m)


@pytest.mark.parametrize("store_kind", ["memory", "audit", "redis"])
def test_per_subject_active_job_quota_enforced_and_released_on_completion(
    store_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DUTCHBAY_MAX_ACTIVE_JOBS_PER_SUBJECT", "2")
    if store_kind == "memory":
        store: Any = InMemoryJobStore()
    elif store_kind == "audit":
        store = with_audit_ledger(InMemoryJobStore(), str(tmp_path / "audit.jsonl"))
    else:
        store = RedisJobStore(_DictRedis())

    req = _valid_wind_job_request()
    analysis_req = AnalysisJobRequest(analysis_type="tornado", n_trials=200, wind=req)

    # Subject "alice" enqueues 1 wind job + 1 analysis job -> reaches quota (2).
    j1 = jobs_router.enqueue_job(
        req, BackgroundTasks(), _FakeRequest(), store=store, subject="alice"  # type: ignore[arg-type]
    )
    j2 = jobs_router.enqueue_analysis_job(
        analysis_req, BackgroundTasks(), _FakeRequest(), store=store, subject="alice"  # type: ignore[arg-type]
    )
    assert j1.state is JobState.QUEUED and j2.state is JobState.QUEUED

    # 3rd active job for "alice" (either wind or analysis) -> 429 + Retry-After!
    with pytest.raises(HTTPException) as exc_wind:
        jobs_router.enqueue_job(
            req, BackgroundTasks(), _FakeRequest(), store=store, subject="alice"  # type: ignore[arg-type]
        )
    assert exc_wind.value.status_code == 429
    assert int((exc_wind.value.headers or {})["Retry-After"]) >= 1

    with pytest.raises(HTTPException) as exc_an:
        jobs_router.enqueue_analysis_job(
            analysis_req,
            BackgroundTasks(),
            _FakeRequest(),  # type: ignore[arg-type]
            store=store,
            subject="alice",
        )
    assert exc_an.value.status_code == 429

    # Different subject "bob" is isolated and NOT blocked by alice's active jobs.
    bob_job = jobs_router.enqueue_job(
        req, BackgroundTasks(), _FakeRequest(), store=store, subject="bob"  # type: ignore[arg-type]
    )
    assert bob_job.state is JobState.QUEUED

    # Once j1 transitions to a terminal state, alice's slot frees immediately.
    store.update(j1.job_id, state=JobState.SUCCEEDED)
    j3 = jobs_router.enqueue_job(
        req, BackgroundTasks(), _FakeRequest(), store=store, subject="alice"  # type: ignore[arg-type]
    )
    assert j3.state is JobState.QUEUED


# --------------------------------------------------------------------------- #
# 4. CWE-307 Sliding-Window (ip, username) Failed-Login Rate Limiter
# --------------------------------------------------------------------------- #
def test_login_rate_limiter_sliding_window_expiry_and_lru_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS", "3")
    monkeypatch.setenv("DUTCHBAY_LOGIN_WINDOW_SECONDS", "30")
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_TRACKED_KEYS", "4")

    now = [1000.0]
    limiter = SlidingWindowLoginRateLimiter(clock=lambda: now[0])

    for _ in range(3):
        assert limiter.check_retry_after("10.0.0.1", "Alice") is None
        limiter.record_failure("10.0.0.1", " alice ")

    # Case-insensitive + whitespace-trimmed username shares the same bucket -> throttled!
    retry = limiter.check_retry_after("10.0.0.1", "ALICE")
    assert retry == 30

    # Other username on same IP or same username on different IP is NOT throttled.
    assert limiter.check_retry_after("10.0.0.1", "bob") is None
    assert limiter.check_retry_after("10.0.0.2", "alice") is None

    # Advance clock past the 30s sliding window -> bucket expires automatically.
    now[0] = 1030.1
    assert limiter.check_retry_after("10.0.0.1", "alice") is None

    # Bounded memory: 100 unique spoofed (ip, user) keys never exceed max_tracked_keys=4.
    for idx in range(100):
        limiter.record_failure(f"192.0.2.{idx}", f"user_{idx}")
        assert limiter.tracked_key_count() <= 4


def test_token_and_web_login_endpoints_return_429_with_retry_after(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS", "3")
    monkeypatch.setenv("DUTCHBAY_LOGIN_WINDOW_SECONDS", "45")

    # 1) POST /v1/token: 3 bad attempts -> 401; 4th attempt (even with right password!) -> 429 + Retry-After.
    for _ in range(3):
        r = authed_client.post(
            "/v1/token", json={"username": _USER, "password": "wrong"}
        )
        assert r.status_code == 401

    r_429 = authed_client.post("/v1/token", json={"username": _USER, "password": _PASS})
    assert r_429.status_code == 429
    assert int(r_429.headers["Retry-After"]) >= 1

    # Reset and test POST /login (HTML form): 3 bad attempts -> 401; 4th -> 429 + Retry-After + no cookie.
    from app.api.auth import reset_login_rate_limiter

    reset_login_rate_limiter()
    for _ in range(3):
        r_web = authed_client.post(
            "/login",
            data={"username": _USER, "password": "wrong"},
            follow_redirects=False,
        )
        assert r_web.status_code == 401

    r_web_429 = authed_client.post(
        "/login",
        data={"username": _USER, "password": _PASS},
        follow_redirects=False,
    )
    assert r_web_429.status_code == 429
    assert int(r_web_429.headers["Retry-After"]) >= 1
    assert "dutchbay_session" not in r_web_429.headers.get("set-cookie", "")
    assert "Too many failed login attempts" in r_web_429.text


def test_server_500_misconfig_does_not_increment_failed_login_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_SECRET", raising=False)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"{_USER}:{hash_password(_PASS)}")
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS", "2")

    limiter = SlidingWindowLoginRateLimiter()
    for _ in range(5):
        with pytest.raises(HTTPException) as exc:
            rate_limited_login_for_access_token(
                _USER, _PASS, client_ip="127.0.0.1", limiter=limiter
            )
        assert exc.value.status_code == 500
    assert limiter.tracked_key_count() == 0


# --------------------------------------------------------------------------- #
# 5. Local Intake Server & Wizard JS Hardening
# --------------------------------------------------------------------------- #
def test_loopback_host_and_origin_helpers_refuse_empty_and_null() -> None:
    assert _is_loopback_host("") is False
    assert _is_loopback_host("   ") is False
    assert _is_loopback_host("evil.example:8765") is False
    assert _is_loopback_host("127.0.0.1:8765") is True
    assert _is_loopback_host("localhost:8765") is True

    assert _is_loopback_origin("") is False
    assert _is_loopback_origin("   ") is False
    assert _is_loopback_origin("null") is False
    assert _is_loopback_origin("file:///tmp/x.html") is False
    assert _is_loopback_origin("https://evil.example") is False
    assert _is_loopback_origin("http://127.0.0.1:8765") is True


def _raw_http_exchange(port: int, raw_request: bytes) -> tuple[int, dict[str, Any]]:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(raw_request)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
            joined = b"".join(chunks)
            if b"\r\n\r\n" in joined:
                hdr_bytes, body_bytes = joined.split(b"\r\n\r\n", 1)
                m = re.search(rb"(?i)Content-Length:\s*(\d+)", hdr_bytes)
                if m and len(body_bytes) >= int(m.group(1)):
                    break
    raw_resp = b"".join(chunks)
    header_part, body_part = raw_resp.split(b"\r\n\r\n", 1)
    status_code = int(header_part.splitlines()[0].split()[1])
    return status_code, json.loads(body_part.decode("utf-8"))


def test_intake_server_refuses_empty_missing_host_origin_and_sanitizes_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    rt_dir = tmp_path / "outputs" / "run_intake"
    token = "csrf-d11-secret-token"
    handler = make_handler(
        html="<!DOCTYPE html><html><head></head><body>ok</body></html>",
        repo_root=tmp_path,
        csrf_token=token,
        runtime_dir=rt_dir,
        scenario_dir=scen_dir,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1) /api/health refuses non-loopback Host, empty Host, and missing Host!
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/health", headers={"Host": "evil.example"})
        r_health_evil = conn.getresponse()
        assert r_health_evil.status == 403
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/health", headers={"Host": ""})
        assert conn.getresponse().status == 403
        conn.close()

        st_no_host, body_no_host = _raw_http_exchange(
            port, b"GET /api/health HTTP/1.1\r\nConnection: close\r\n\r\n"
        )
        assert st_no_host == 403
        assert body_no_host["error"] == "non-loopback Host refused"

        # 2) Mutating POST refuses empty Host, missing Host, empty Origin, and Origin: null!
        st_post_no_host, _ = _raw_http_exchange(
            port,
            (
                f"POST /api/deletion/plan HTTP/1.1\r\n"
                f"{CSRF_HEADER}: {token}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: 2\r\n"
                f"Connection: close\r\n\r\n{{}}"
            ).encode("utf-8"),
        )
        assert st_post_no_host == 403

        for bad_hdrs in (
            {CSRF_HEADER: token, "Host": ""},
            {CSRF_HEADER: token, "Origin": ""},
            {CSRF_HEADER: token, "Origin": "   "},
            {CSRF_HEADER: token, "Origin": "null"},
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/api/deletion/plan",
                body=b"{}",
                headers={"Content-Type": "application/json", **bad_hdrs},
            )
            assert conn.getresponse().status == 403
            conn.close()

        # Duplicate Host header smuggling is also refused 403.
        st_dup_host, _ = _raw_http_exchange(
            port,
            (
                f"GET /api/health HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Host: evil.example\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8"),
        )
        assert st_dup_host == 403

        # A2935-01 / N-2935-03: userinfo, path, query, fragment, malformed IPv6,
        # and non-numeric port Host/Origin headers all return 403 without crashing.
        for bad_host in (
            "evil.example:80@127.0.0.1",
            "127.0.0.1/evil",
            "127.0.0.1?x=1",
            "127.0.0.1#frag",
            "[::1",
            "127.0.0.1:notaport",
        ):
            st_bad_host, _ = _raw_http_exchange(
                port,
                (
                    f"GET /api/health HTTP/1.1\r\n"
                    f"Host: {bad_host}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("utf-8"),
            )
            assert st_bad_host == 403, f"expected 403 for Host: {bad_host!r}"

        for bad_origin in (
            "http://evil.example:80@127.0.0.1:8765",
            "http://127.0.0.1:8765/path",
            "http://127.0.0.1:8765?x=1",
            "http://[::1",
            "http://127.0.0.1:notaport",
        ):
            st_bad_origin, _ = _raw_http_exchange(
                port,
                (
                    f"POST /api/deletion/plan HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    f"{CSRF_HEADER}: {token}\r\n"
                    f"Origin: {bad_origin}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: 2\r\n"
                    f"Connection: close\r\n\r\n{{}}"
                ).encode("utf-8"),
            )
            assert st_bad_origin == 403, f"expected 403 for Origin: {bad_origin!r}"

        # 3) Sanitize POST errors: raw OSError / host paths / unexpected exceptions NEVER leak!
        import analytics.run_intake_server as ris

        secret_host_path = f"{tmp_path}/secret_internal_dir/private_key.yaml"

        def _raise_oserror(*_a: Any, **_kw: Any) -> Any:
            raise OSError(13, "Permission denied", secret_host_path)

        monkeypatch.setattr(ris, "plan_scenario_deletion", _raise_oserror)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/deletion/plan",
            body=b'{"scenario_files": ["a.yaml"]}',
            headers={CSRF_HEADER: token, "Content-Type": "application/json"},
        )
        resp_os = conn.getresponse()
        payload_os = json.loads(resp_os.read().decode("utf-8"))
        conn.close()
        assert resp_os.status == 400
        assert str(tmp_path) not in payload_os["error"]
        assert "private_key.yaml" not in payload_os["error"]
        assert payload_os["error"] == "filesystem operation failed"

        def _raise_value_error_with_path(*_a: Any, **_kw: Any) -> Any:
            raise ValueError(f"invalid scenario file at {secret_host_path}")

        monkeypatch.setattr(ris, "plan_scenario_deletion", _raise_value_error_with_path)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/deletion/plan",
            body=b'{"scenario_files": ["a.yaml"]}',
            headers={CSRF_HEADER: token, "Content-Type": "application/json"},
        )
        resp_val = conn.getresponse()
        payload_val = json.loads(resp_val.read().decode("utf-8"))
        conn.close()
        assert resp_val.status == 400
        assert str(tmp_path) not in payload_val["error"]
        assert "<redacted-path>" in payload_val["error"]

        def _raise_unexpected_runtime_error(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError(f"Crash at {secret_host_path}")

        monkeypatch.setattr(
            ris, "plan_scenario_deletion", _raise_unexpected_runtime_error
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/deletion/plan",
            body=b'{"scenario_files": ["a.yaml"]}',
            headers={CSRF_HEADER: token, "Content-Type": "application/json"},
        )
        resp_500 = conn.getresponse()
        payload_500 = json.loads(resp_500.read().decode("utf-8"))
        conn.close()
        assert resp_500.status == 500
        assert payload_500 == {"error": "internal server error"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_sanitize_client_error_covers_import_yaml_filenotfound_and_truncation() -> None:
    assert (
        _sanitize_client_error(ImportError("No module named secret_pkg"))
        == "required optional dependency unavailable"
    )
    assert (
        _sanitize_client_error(yaml.YAMLError("scanner error at /Users/admin/a.yaml"))
        == "invalid YAML payload"
    )
    assert (
        _sanitize_client_error(FileNotFoundError("/private/var/secret.yaml"))
        == "requested file or resource was not found"
    )
    long_msg = _sanitize_client_error(ValueError("x" * 500))
    assert long_msg.endswith("...")
    assert len(long_msg) == 303


def test_wizard_script_download_flushes_current_step_before_update() -> None:
    m = re.search(r"function\s+download\s*\(\)\s*\{([^}]+)\}", RUN_INTAKE_WIZARD_SCRIPT)
    assert m is not None, "download() function not found in RUN_INTAKE_WIZARD_SCRIPT"
    body = m.group(1)
    flush_pos = body.find("flushCurrentStep();")
    update_pos = body.find("update();")
    assert flush_pos != -1, "download() must call flushCurrentStep();"
    assert update_pos != -1, "download() must call update();"
    assert flush_pos < update_pos, "flushCurrentStep() must execute before update()"


def test_redis_job_store_watch_multi_exec_and_readonly_count() -> None:
    """A2935-02 / C1-D-01: atomic WATCH/MULTI/EXEC retries and read-only active count."""
    from app.jobs.models import JobProgress, JobRecord
    from app.jobs.store import JobQuotaExceededError

    class WatchError(Exception):
        pass

    class _Pipeline:
        def __init__(self, parent: "_WatchingFakeRedis") -> None:
            self._parent = parent
            self._watched: dict[str, bytes | None] = {}
            self._queued: list[tuple[str, bytes]] = []
            self._in_multi = False

        def watch(self, *keys: str) -> None:
            for key in keys:
                self._watched[key] = self._parent.data.get(key)

        def get(self, key: str) -> bytes | None:
            return self._parent.data.get(key)

        def multi(self) -> None:
            self._in_multi = True
            self._queued.clear()

        def set(self, key: str, value: str, ex: int | None = None) -> None:
            encoded = value.encode("utf-8")
            if self._in_multi:
                self._queued.append((key, encoded))
            else:
                self._parent.set(key, value, ex=ex)

        def execute(self) -> list[bool]:
            hook = self._parent.on_execute
            if hook is not None:
                self._parent.on_execute = None
                hook(self._parent)
            for key, old_val in self._watched.items():
                if self._parent.data.get(key) != old_val:
                    raise WatchError(f"concurrent modification on {key}")
            for key, encoded in self._queued:
                self._parent.data[key] = encoded
            self._queued.clear()
            self._in_multi = False
            return [True]

        def reset(self) -> None:
            self._watched.clear()
            self._queued.clear()
            self._in_multi = False

    class _WatchingFakeRedis:
        def __init__(self) -> None:
            self.data: dict[str, bytes] = {}
            self.set_calls: int = 0
            self.on_execute: Any = None

        def get(self, key: str) -> bytes | None:
            return self.data.get(key)

        def set(self, key: str, value: str, ex: int | None = None) -> None:
            self.set_calls += 1
            self.data[key] = value.encode("utf-8")

        def pipeline(self) -> _Pipeline:
            return _Pipeline(self)

    def _rec(jid: str, state: JobState = JobState.QUEUED) -> JobRecord:
        return JobRecord(
            job_id=jid,
            owner="alice",
            state=state,
            progress=JobProgress(step=0, total_steps=1, message="m"),
            created_at="t0",
            updated_at="t0",
        )

    client = _WatchingFakeRedis()
    store = RedisJobStore(client, max_watch_retries=3)

    # count_active_for_owner is strictly read-only even when stale terminal IDs exist.
    client.data["dutchbay:job:owner_active:alice"] = json.dumps(
        ["stale-done", "missing"]
    ).encode("utf-8")
    client.data["dutchbay:job:stale-done"] = (
        _rec("stale-done", JobState.SUCCEEDED).model_dump_json().encode("utf-8")
    )
    client.set_calls = 0
    assert store.count_active_for_owner("alice") == 0
    assert client.set_calls == 0

    # Concurrent writer fills the sole slot right before execute() -> WatchError retry
    # re-reads owner_active and raises JobQuotaExceededError instead of overshooting.
    client.data["dutchbay:job:owner_active:alice"] = json.dumps([]).encode("utf-8")

    def _race_fill_slot(r: _WatchingFakeRedis) -> None:
        r.data["dutchbay:job:racer"] = _rec("racer").model_dump_json().encode("utf-8")
        r.data["dutchbay:job:owner_active:alice"] = json.dumps(["racer"]).encode(
            "utf-8"
        )

    client.on_execute = _race_fill_slot
    with pytest.raises(JobQuotaExceededError):
        store.create_with_owner_quota(_rec("latecomer"), max_active=1)
    assert "dutchbay:job:latecomer" not in client.data

    # Concurrent update race: retry preserves the concurrent active job while removing racer.
    def _race_add_sibling(r: _WatchingFakeRedis) -> None:
        r.data["dutchbay:job:sib"] = _rec("sib").model_dump_json().encode("utf-8")
        r.data["dutchbay:job:owner_active:alice"] = json.dumps(["racer", "sib"]).encode(
            "utf-8"
        )

    client.on_execute = _race_add_sibling
    updated = store.update("racer", state=JobState.SUCCEEDED)
    assert updated.state is JobState.SUCCEEDED
    assert json.loads(client.data["dutchbay:job:owner_active:alice"]) == ["sib"]

    # Exhausting WATCH retries fails closed with RuntimeError.
    conflict_seq = {"n": 0}

    def _always_conflict(r: _WatchingFakeRedis) -> None:
        conflict_seq["n"] += 1
        r.data["dutchbay:job:owner_active:alice"] = json.dumps(
            ["sib", f"x-{conflict_seq['n']}"]
        ).encode("utf-8")
        r.on_execute = _always_conflict

    client.on_execute = _always_conflict
    with pytest.raises(RuntimeError, match="WATCH retries"):
        store.create_with_owner_quota(_rec("stuck"), max_active=10)


def test_login_rate_limiter_lockout_survives_spoofed_flood_and_non_str_yaml_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N-2935-01 and N-2935-06 regression checks."""
    from app.api.auth import SlidingWindowLoginRateLimiter
    from app.api.config import _require_mapping_exact_keys

    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS", "2")
    monkeypatch.setenv("DUTCHBAY_LOGIN_WINDOW_SECONDS", "60")
    monkeypatch.setenv("DUTCHBAY_LOGIN_MAX_TRACKED_KEYS", "3")
    now = 1000.0
    limiter = SlidingWindowLoginRateLimiter(clock=lambda: now)
    limiter.record_failure("10.0.0.1", "victim")
    limiter.record_failure("10.0.0.1", "victim")
    assert limiter.check_retry_after("10.0.0.1", "victim") is not None

    # Repeatedly check victim while flooding 2 new spoofed usernames; victim stays locked.
    for idx in range(5):
        limiter.record_failure("10.0.0.9", f"spoof-{idx}")
        retry = limiter.check_retry_after("10.0.0.1", "victim")
        assert retry is not None, f"lockout evicted on spoof-{idx}"

    with pytest.raises(ValueError, match="keys must be strings"):
        _require_mapping_exact_keys({1: "x"}, {"1"}, context="test_block")
