"""Tests for read-only contract-projection and yield-certificate API routes (#2635)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.api.jobs_router as jr
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.yield_consistency import build_yield_consistency_certificate
from app.api.auth import get_current_subject
from app.api.localization import (
    LocalizationSpec,
    load_default_localization_spec,
)
from app.api.main import API_V1_PREFIX, app
from app.jobs.models import JobProgress, JobRecord, JobState, utc_now_iso
from app.jobs.store import InMemoryJobStore
from app.reports.feasibility_contract_projection_emit import (
    build_feasibility_contract_projection,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _build_real_artifacts() -> tuple[dict[str, Any], dict[str, Any]]:
    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    eff_cfg = lender_res["scenario_result"]["config"]
    cert = build_yield_consistency_certificate(
        eff_cfg, config_path=LENDER_SCENARIO, pipeline_result=lender_res
    )
    proj = build_feasibility_contract_projection(
        lender_res, eff_cfg, yield_certificate=cert
    )
    return proj.model_dump(mode="json"), cert.model_dump(mode="json")


@pytest.fixture(scope="module")
def artifacts() -> tuple[dict[str, Any], dict[str, Any]]:
    return _build_real_artifacts()


def _store_with_job(
    job_id: str,
    owner: str,
    state: JobState,
    result: dict[str, Any] | None = None,
) -> InMemoryJobStore:
    store = InMemoryJobStore()
    now = utc_now_iso()
    store.create(
        JobRecord(
            job_id=job_id,
            owner=owner,
            state=state,
            progress=JobProgress(step=1, total_steps=1, message="done"),
            result=result,
            error=None,
            created_at=now,
            updated_at=now,
        )
    )
    return store


def test_localization_defaults_and_strict_validation(tmp_path: Path) -> None:
    spec = load_default_localization_spec()
    assert spec.fiscal_year_start_month == 1
    assert spec.reporting_currency == "USD"
    assert spec.accounting_standard_label == "IFRS"
    assert spec.market_tariff_regime == "PPA"
    assert spec.unit_conversion_applied is False

    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=0,
            reporting_currency="USD",
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
        )
    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=13,
            reporting_currency="USD",
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
        )
    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=True,  # type: ignore[arg-type]
            reporting_currency="USD",
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
        )
    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=1,
            reporting_currency="USD",
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
            unit_conversion_applied=True,  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=1,
            reporting_currency="JPY",  # type: ignore[arg-type]
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
        )
    with pytest.raises(ValidationError):
        LocalizationSpec(
            fiscal_year_start_month=1,
            reporting_currency="USD",
            accounting_standard_label="IFRS",
            market_tariff_regime="PPA",
            extra_field="nope",  # type: ignore[call-arg]
        )

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "schema_id: dutchbay.serving.localization_defaults.v1\n"
        "fiscal_year_start_month: 1\n"
        "fiscal_year_start_month: 4\n"
        "reporting_currency: USD\n"
        "accounting_standard_label: IFRS\n"
        "market_tariff_regime: PPA\n"
        "unit_conversion_applied: false\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_default_localization_spec(dup_yaml)

    bad_schema = tmp_path / "bad_schema.yaml"
    bad_schema.write_text(
        "schema_id: wrong.v1\nfiscal_year_start_month: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="schema_id"):
        load_default_localization_spec(bad_schema)

    link = tmp_path / "link.yaml"
    link.symlink_to(bad_schema)
    with pytest.raises(ValueError, match="regular non-symlink"):
        load_default_localization_spec(link)


def test_http_endpoints_serve_verified_artifacts_with_isolation(
    artifacts: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    proj_dict, cert_dict = artifacts
    store = _store_with_job(
        "job-ok",
        owner="alice",
        state=JobState.SUCCEEDED,
        result={
            "contract_projection": proj_dict,
            "yield_consistency": cert_dict,
        },
    )
    active_subject = {"val": "alice"}

    app.dependency_overrides[jr.get_store] = lambda: store
    app.dependency_overrides[get_current_subject] = lambda: active_subject["val"]
    try:
        client = TestClient(app)

        # Contract projection with display-only localization overrides.
        resp = client.get(
            f"{API_V1_PREFIX}/jobs/job-ok/contract-projection",
            params={
                "fiscal_year_start_month": 4,
                "reporting_currency": "LKR",
                "accounting_standard_label": "SLFRS",
                "market_tariff_regime": "FiT",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["schema_id"] == "dutchbay.serving.contract_projection_response.v1"
        assert body["job_id"] == "job-ok"
        assert body["release_authorized"] is False
        assert tuple(body["hold_union"]) == HOLD_UNION
        assert body["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
        assert body["localization"] == {
            "fiscal_year_start_month": 4,
            "reporting_currency": "LKR",
            "accounting_standard_label": "SLFRS",
            "market_tariff_regime": "FiT",
            "unit_conversion_applied": False,
        }
        # KPIs remain unmodified (no silent FX conversion).
        assert body["projection"]["kpi_headline"] == proj_dict["kpi_headline"]

        # Yield certificate endpoint.
        cert_resp = client.get(f"{API_V1_PREFIX}/jobs/job-ok/yield-certificate")
        assert cert_resp.status_code == 200
        cert_body = cert_resp.json()
        assert (
            cert_body["schema_id"] == "dutchbay.serving.yield_certificate_response.v1"
        )
        assert cert_body["release_authorized"] is False
        assert tuple(cert_body["hold_union"]) == HOLD_UNION
        assert (
            cert_body["certificate"]["certificate_sha256"]
            == cert_dict["certificate_sha256"]
        )

        # Per-owner isolation: identical non-leaking 404.
        active_subject["val"] = "bob"
        for suffix in ("contract-projection", "yield-certificate"):
            r_other = client.get(f"{API_V1_PREFIX}/jobs/job-ok/{suffix}")
            r_missing = client.get(f"{API_V1_PREFIX}/jobs/job-missing/{suffix}")
            assert r_other.status_code == 404
            assert r_missing.status_code == 404
            assert r_other.json()["detail"] == "unknown job: job-ok"
    finally:
        app.dependency_overrides.clear()


def test_http_endpoints_409_and_422_and_alt_keys(
    artifacts: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    proj_dict, cert_dict = artifacts

    # Running job -> 409.
    store_run = _store_with_job("j-run", owner="alice", state=JobState.RUNNING)
    app.dependency_overrides[jr.get_store] = lambda: store_run
    app.dependency_overrides[get_current_subject] = lambda: "alice"
    try:
        client = TestClient(app)
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-run/contract-projection").status_code
            == 409
        )
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-run/yield-certificate").status_code
            == 409
        )

        # Succeeded without result -> 409.
        store_no_res = _store_with_job(
            "j-empty", owner="alice", state=JobState.SUCCEEDED, result=None
        )
        app.dependency_overrides[jr.get_store] = lambda: store_no_res
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-empty/contract-projection").status_code
            == 409
        )

        # Succeeded with result lacking artifacts -> 409.
        store_missing_art = _store_with_job(
            "j-no-art", owner="alice", state=JobState.SUCCEEDED, result={"kpis": {}}
        )
        app.dependency_overrides[jr.get_store] = lambda: store_missing_art
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-no-art/contract-projection").status_code
            == 409
        )
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-no-art/yield-certificate").status_code
            == 409
        )

        # Alternate keys accepted.
        store_alt = _store_with_job(
            "j-alt",
            owner="alice",
            state=JobState.SUCCEEDED,
            result={
                "feasibility_contract_projection": proj_dict,
                "yield_certificate": cert_dict,
            },
        )
        app.dependency_overrides[jr.get_store] = lambda: store_alt
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-alt/contract-projection").status_code
            == 200
        )
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-alt/yield-certificate").status_code
            == 200
        )

        # Tampered payloads fail strictly with 422.
        bad_proj = copy.deepcopy(proj_dict)
        bad_proj["kpi_headline"]["min_dscr"] = 999.0
        bad_cert = copy.deepcopy(cert_dict)
        bad_cert["overall_status"] = "FAILED"
        store_bad = _store_with_job(
            "j-bad",
            owner="alice",
            state=JobState.SUCCEEDED,
            result={
                "contract_projection": bad_proj,
                "yield_consistency": bad_cert,
            },
        )
        app.dependency_overrides[jr.get_store] = lambda: store_bad
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-bad/contract-projection").status_code
            == 422
        )
        assert (
            client.get(f"{API_V1_PREFIX}/jobs/j-bad/yield-certificate").status_code
            == 422
        )
    finally:
        app.dependency_overrides.clear()
