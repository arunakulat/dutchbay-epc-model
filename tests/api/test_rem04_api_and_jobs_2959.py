"""Regression and negative-control tests for REM-04 API, jobs, and guards (#2959)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api import pipeline_api, sensitivity_api
from app.api import auth as api_auth
from app.api import jobs_router
from app.api import main as api_main
from app.api.responses import CaseResult
from app.jobs import worker as jobs_worker
from app.jobs.audit_ledger import AuditingJobStore, JobAuditLedger
from app.jobs.models import (
    AnalysisJobRequest,
    JobRecord,
    JobState,
    WindJobRequest,
    utc_now_iso,
)
from app.jobs.runner import new_queued_record
from app.jobs.store import InMemoryJobStore
from app.models.inputs import WindFarmInputs
from app.ops.steward_endpoint_guard import (
    REQUIRED_STEWARD_ENDPOINT_CATEGORIES,
    StewardEndpointEvidenceSubmission,
    evaluate_steward_endpoint_qualification,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")


def _valid_wind_inputs_payload(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "scenario_variant": "lendercase",
        "site_name": "Kalpitiya",
        "capacity_mw": 150.0,
        "capacity_factor": 0.34,
        "project_life_years": 20,
        "ppa_price_lkr_per_kwh": 26.0,
        "ppa_term_years": 20,
        "capex_total_usd": 195_000_000.0,
        "opex_annual_usd": 6_000_000.0,
        "fx_start_lkr_per_usd": 333.79,
    }
    base.update(overrides)
    return base


def _valid_wind_job_payload(**overrides: Any) -> Dict[str, Any]:
    inputs = _valid_wind_inputs_payload()
    inputs.pop("capacity_mw")
    inputs.pop("capacity_factor")
    base: Dict[str, Any] = {
        "inputs": inputs,
        "site_lat": 8.23,
        "site_lon": 79.77,
        "turbine_model": "vestas_v150_5p6",
        "num_turbines": 14,
        "hub_height_m": 105.0,
        "resource_mode": "weibull",
        "weibull_a": 7.5,
        "weibull_k": 2.1,
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------- #
# B05-01: Redis/arq enqueue rollback + worker payload validation guard
# --------------------------------------------------------------------------- #
def test_b05_01_redis_enqueue_failure_rolls_back_quota_and_marks_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryJobStore()
    monkeypatch.setattr(jobs_router, "JOBS_BACKEND", "redis")

    async def _failing_arq(_job_id: str, _request: Any) -> None:
        raise ConnectionError("redis unreachable")

    monkeypatch.setattr(jobs_router, "_enqueue_to_arq", _failing_arq)
    monkeypatch.setattr(jobs_router, "_enqueue_analysis_to_arq", _failing_arq)
    monkeypatch.setenv("DUTCHBAY_SCENARIO_OWNER", "alice")

    api_main.app.dependency_overrides[jobs_router.get_store] = lambda: store
    api_main.app.dependency_overrides[api_auth.get_current_subject] = lambda: "alice"
    try:
        client = TestClient(api_main.app, raise_server_exceptions=False)
        wind_payload = _valid_wind_job_payload()
        for _ in range(5):
            resp = client.post("/v1/jobs", json=wind_payload)
            assert resp.status_code == 500
            assert store.count_active_for_owner("alice") == 0

        analysis_payload = {
            "analysis_type": "tornado",
            "metric": "project_irr",
            "wind": wind_payload,
        }
        for _ in range(5):
            resp = client.post("/v1/jobs/analysis", json=analysis_payload)
            assert resp.status_code == 500
            assert store.count_active_for_owner("alice") == 0
    finally:
        api_main.app.dependency_overrides.clear()


def test_b05_01_worker_validation_failure_marks_job_failed() -> None:
    store = InMemoryJobStore()
    job_id = "job-invalid-worker-payload"
    store.create(JobRecord(**new_queued_record(job_id, now=utc_now_iso(), owner="bob")))
    ctx = {"job_store": store}

    with pytest.raises(ValidationError):
        asyncio.run(
            jobs_worker.run_wind_assessment_task(ctx, job_id, {"bad": "payload"})
        )

    rec = store.get(job_id)
    assert rec is not None
    assert rec.state == JobState.FAILED
    assert rec.error and "ValidationError" in rec.error
    assert store.count_active_for_owner("bob") == 0

    job_id_2 = "job-invalid-analysis-payload"
    store.create(
        JobRecord(**new_queued_record(job_id_2, now=utc_now_iso(), owner="bob"))
    )
    with pytest.raises(ValidationError):
        asyncio.run(jobs_worker.run_analysis_task(ctx, job_id_2, {"bad": "payload"}))
    rec2 = store.get(job_id_2)
    assert rec2 is not None
    assert rec2.state == JobState.FAILED


# --------------------------------------------------------------------------- #
# B05-02: Non-ASCII bearer token / session cookie returns 401/redirect, not 500
# --------------------------------------------------------------------------- #
def test_b05_02_decode_token_rejects_non_ascii_as_auth_error() -> None:
    with pytest.raises(api_auth.AuthError, match="malformed token"):
        api_auth.decode_token("\xe9.a.b", secret="test-secret-0123456789")


def test_b05_02_non_ascii_bearer_header_returns_401_not_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", "test-secret-0123456789abcdef0123456789")

    async def _asgi_request(
        method: str, path: str, headers: list[tuple[bytes, bytes]], body: bytes = b""
    ) -> int:
        sent: list[dict[str, Any]] = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        body_sent = False

        async def _receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def _send(message: dict[str, Any]) -> None:
            sent.append(message)

        await api_main.app(scope, _receive, _send)
        start = next(m for m in sent if m["type"] == "http.response.start")
        return int(start["status"])

    bearer_status = asyncio.run(
        _asgi_request(
            "POST",
            "/v1/cases",
            [
                (b"authorization", b"Bearer \xe9.a.b"),
                (b"content-type", b"application/json"),
            ],
            json.dumps(_valid_wind_inputs_payload()).encode("utf-8"),
        )
    )
    assert bearer_status == 401

    wizard_status = asyncio.run(
        _asgi_request(
            "GET",
            "/wizard",
            [(b"cookie", b"dutchbay_session=\xe9.a.b")],
        )
    )
    assert wizard_status in (303, 401)


# --------------------------------------------------------------------------- #
# B05-03: _parse_form handles non-UTF-8 (400) and oversized bodies (413)
# --------------------------------------------------------------------------- #
def test_b05_03_parse_form_rejects_non_utf8_and_oversized_bodies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", "test-secret-0123456789abcdef0123456789")
    monkeypatch.setenv("DUTCHBAY_AUTH_USERNAME", "tester")
    monkeypatch.setenv("DUTCHBAY_AUTH_PASSWORD", "correct-horse-battery")

    client = TestClient(api_main.app, raise_server_exceptions=False)
    bad_utf8 = client.post(
        "/login",
        content=b"username=\xff\xfe&password=x",
        headers={
            "Origin": "http://testserver",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert bad_utf8.status_code == 400

    oversized = client.post(
        "/login",
        content=b"username=" + b"a" * (1024 * 1024 + 64),
        headers={
            "Origin": "http://testserver",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert oversized.status_code == 413

    # Negative control: valid UTF-8 body still reaches login handler (401 on wrong pw).
    valid_bad_pw = client.post(
        "/login",
        content=b"username=tester&password=wrong",
        headers={
            "Origin": "http://testserver",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    assert valid_bad_pw.status_code == 401


# --------------------------------------------------------------------------- #
# B05-04: Non-finite and boolean rejection across WindFarmInputs & job models
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("capex_total_usd", float("inf")),
        ("capex_total_usd", "inf"),
        ("opex_annual_usd", float("inf")),
        ("fx_start_lkr_per_usd", float("nan")),
        ("capacity_mw", float("inf")),
        ("capacity_factor", float("nan")),
        ("ppa_price_lkr_per_kwh", float("inf")),
        ("debt_ratio", float("nan")),
        ("target_dscr", float("inf")),
        ("project_life_years", True),
        ("capex_total_usd", True),
        ("opex_annual_usd", False),
        ("capacity_mw", True),
        ("cod_year", True),
        ("ppa_term_years", True),
    ],
)
def test_b05_04_wind_farm_inputs_rejects_non_finite_and_bool(
    field: str, bad_value: Any
) -> None:
    payload = _valid_wind_inputs_payload(**{field: bad_value})
    with pytest.raises(ValidationError):
        WindFarmInputs.model_validate(payload)


def test_b05_04_job_models_reject_non_finite_and_bool() -> None:
    for field, bad_val in (
        ("site_lat", True),
        ("site_lon", float("nan")),
        ("weibull_a", float("inf")),
        ("weibull_k", "inf"),
        ("shear_exponent", True),
        ("losses", {"wake": float("inf")}),
        ("losses", {"wake": True}),
    ):
        payload = _valid_wind_job_payload(**{field: bad_val})
        with pytest.raises(ValidationError):
            WindJobRequest.model_validate(payload)

    valid_wind = WindJobRequest.model_validate(_valid_wind_job_payload())
    with pytest.raises(ValidationError):
        AnalysisJobRequest.model_validate(
            {
                "analysis_type": "tornado",
                "wind": valid_wind.model_dump(),
                "n_trials": True,
            }
        )
    with pytest.raises(ValidationError):
        AnalysisJobRequest.model_validate(
            {
                "analysis_type": "tornado",
                "wind": valid_wind.model_dump(),
                "seed": False,
            }
        )


# --------------------------------------------------------------------------- #
# B05-05: _extract_kpis preserves 0.0 and filters NaN/Inf to None
# --------------------------------------------------------------------------- #
def test_b05_05_extract_kpis_preserves_zero_and_drops_non_finite() -> None:
    block = pipeline_api._extract_kpis(
        {
            "equity_multiple": 0.0,
            "equity_moic": 2.5,
            "project_irr": float("nan"),
            "equity_irr": float("inf"),
            "min_dscr": 1.3,
        }
    )
    assert block.equity_multiple == 0.0
    assert block.project_irr is None
    assert block.equity_irr is None
    assert block.min_dscr == 1.3
    # Strict JSON serialization with allow_nan=False succeeds.
    json.dumps(block.model_dump(), allow_nan=False)


# --------------------------------------------------------------------------- #
# B05-06: Duplicate /v1/sensitivity/run-pipeline route removed
# --------------------------------------------------------------------------- #
def test_b05_06_no_duplicate_sensitivity_run_pipeline_route() -> None:
    paths = set(api_main.app.openapi()["paths"])
    assert "/v1/run-pipeline" in paths
    assert "/v1/sensitivity/run-tornado/" in paths
    assert "/v1/sensitivity/run-pipeline" not in paths


# --------------------------------------------------------------------------- #
# B05-07: run_tornado catches malformed parameters & OS/value errors cleanly
# --------------------------------------------------------------------------- #
def test_b05_07_run_tornado_returns_422_instead_of_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = sensitivity_api.SensitivityInput(
        config_path="scenarios/dutchbay_lendercase_2025Q4.yaml",
        parameters=[{"bad_key": 1}],
        metric="project_irr",
    )
    with pytest.raises(HTTPException) as exc_info:
        sensitivity_api.run_tornado(payload)
    assert exc_info.value.status_code == 422

    def _boom_os(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("/secret/internal/path/failed.yaml")

    monkeypatch.setattr(sensitivity_api, "run_sensitivity_analysis", _boom_os)
    valid_payload = sensitivity_api.SensitivityInput(
        config_path="scenarios/dutchbay_lendercase_2025Q4.yaml",
        parameters=[],
        metric="project_irr",
    )
    with pytest.raises(HTTPException) as os_exc:
        sensitivity_api.run_tornado(valid_payload)
    assert os_exc.value.status_code == 422
    assert "/secret/internal/path" not in str(os_exc.value.detail)


# --------------------------------------------------------------------------- #
# B05-08: Propagate hold_union, report_go, non_reliance_notice
# --------------------------------------------------------------------------- #
def test_b05_08_caseresult_and_run_pipeline_carry_hold_governance_fields() -> None:
    case = CaseResult.from_pipeline_result(
        {"status": "success", "kpis": {"project_irr": 0.05}},
        scenario_variant="lendercase",
    )
    assert case.hold_union == HOLD_UNION
    assert case.report_go is False
    assert case.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    resp = pipeline_api.run_pipeline(
        pipeline_api.RunPipelineRequest(config_path=LENDER_SCENARIO)
    )
    assert resp.hold_union == HOLD_UNION
    assert resp.report_go is False
    assert resp.non_reliance_notice == F5_NON_RELIANCE_NOTICE


# --------------------------------------------------------------------------- #
# B05-09: _run_with_timeout sheds concurrent same-tick bursts with 503
# --------------------------------------------------------------------------- #
def test_b05_09_run_with_timeout_sheds_same_tick_burst(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = threading.Event()

    def _slow_compute() -> str:
        gate.wait(2.0)
        return "ok"

    async def _run_burst() -> list[Any]:
        sem = asyncio.Semaphore(2)
        monkeypatch.setattr(api_main, "_get_compute_semaphore", lambda: sem)

        async def _call() -> Any:
            try:
                return await api_main._run_with_timeout(_slow_compute, timeout=5.0)
            except HTTPException as exc:
                return exc.status_code

        async def _release_soon() -> None:
            await asyncio.sleep(0.05)
            gate.set()

        releaser = asyncio.create_task(_release_soon())
        results = await asyncio.gather(*[_call() for _ in range(6)])
        await releaser
        return list(results)

    outcomes = asyncio.run(_run_burst())
    assert outcomes.count("ok") == 2
    assert outcomes.count(503) == 4


# --------------------------------------------------------------------------- #
# B05-10: AuditingJobStore.update deduplicates concurrent terminal transitions
# --------------------------------------------------------------------------- #
def test_b05_10_auditing_job_store_concurrent_terminal_writes_append_once(
    tmp_path: Path,
) -> None:
    class _SlowInnerStore(InMemoryJobStore):
        def get(self, job_id: str) -> JobRecord | None:
            time.sleep(0.01)
            return super().get(job_id)

    ledger_path = tmp_path / "audit.jsonl"
    ledger = JobAuditLedger(ledger_path)
    store = AuditingJobStore(_SlowInnerStore(), ledger)
    job_id = "concurrent-terminal-job"
    store.create(JobRecord(**new_queued_record(job_id, now=utc_now_iso(), owner="eve")))

    barrier = threading.Barrier(4)

    def _finish() -> None:
        barrier.wait()
        store.update(job_id, state=JobState.SUCCEEDED, result={"status": "success"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_finish) for _ in range(4)]
        for fut in futures:
            fut.result()

    entries = list(ledger.entries())
    assert len(entries) == 1
    assert entries[0]["job_id"] == job_id


# --------------------------------------------------------------------------- #
# B05-11: /docs/oauth2-redirect disabled (404) in production posture
# --------------------------------------------------------------------------- #
def test_b05_11_oauth2_redirect_disabled_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(api_main.app)
    monkeypatch.setenv("DUTCHBAY_ENV", "production")
    for path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
        resp = client.get(path)
        assert resp.status_code == 404, path

    monkeypatch.setenv("DUTCHBAY_ENV", "development")
    assert client.get("/docs/oauth2-redirect").status_code == 200


# --------------------------------------------------------------------------- #
# B05-12: steward_endpoint_guard rejects non-bool truthy flags
# --------------------------------------------------------------------------- #
def test_b05_12_steward_endpoint_guard_enforces_strict_bools() -> None:
    with pytest.raises(ValueError, match="strict booleans"):
        StewardEndpointEvidenceSubmission(
            category="authenticated_recipient_identity",
            endpoint_identity="role-c",
            verification_summary="ok",
            path="a.json",
            locator="r1",
            sha256="b" * 64,
            authenticated=1,  # type: ignore[arg-type]
            owner_approved=True,
        )

    valid_subs = [
        StewardEndpointEvidenceSubmission(
            category=cat,
            endpoint_identity="role-c",
            verification_summary="ok",
            path="a.json",
            locator="r1",
            sha256="b" * 64,
            authenticated=True,
            owner_approved=True,
        )
        for cat in REQUIRED_STEWARD_ENDPOINT_CATEGORIES
    ]
    with pytest.raises(ValueError, match="strict booleans"):
        evaluate_steward_endpoint_qualification(
            valid_subs,
            enabled=1,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="strict int"):
        evaluate_steward_endpoint_qualification(
            valid_subs,
            enabled=True,
            busy_exit_code=True,  # type: ignore[arg-type]
        )
