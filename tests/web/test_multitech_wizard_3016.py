"""End-to-end tests for multi-technology South Asia HTMX /wizard UI (#3016)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import app.api.main as api_main
from analytics.run_identity import HOLD_UNION
from app.api.auth import hash_password
from app.api.main import app
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    compute_report_sensitivity,
)


def _empty_bounded_sensitivity(scenario: Dict[str, Any]) -> ReportSensitivityBundle:
    return compute_report_sensitivity(
        scenario,
        profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
        tornado_computer=lambda _scenario: None,
        morris_computer=lambda _scenario, **_kwargs: None,
        pawn_computer=lambda _scenario, **_kwargs: None,
    )


REPO_ROOT = Path(__file__).resolve().parents[2]
_TEST_USER = "vc-demo"
_TEST_PASSWORD = "demo-password-3016"
_TEST_SECRET = "wizard-multitech-test-signing-secret-0123456789"


@pytest.fixture()
def authed_web_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _TEST_SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS", f"{_TEST_USER}:{hash_password(_TEST_PASSWORD)}"
    )
    client = TestClient(app)
    resp = client.post(
        "/login",
        data={"username": _TEST_USER, "password": _TEST_PASSWORD},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return client


def test_wizard_get_renders_south_asia_presets_and_rejects_unknown(
    authed_web_client: TestClient,
) -> None:
    page = authed_web_client.get(
        "/wizard", params={"jurisdiction": "IN", "technology": "hybrid"}
    )
    assert page.status_code == 200
    body = page.text
    assert "India (IN)" in body
    assert "Statutory Screening Pack (IN v1.0.0 — INR, Non-Bankable)" in body
    assert "dutchbay.jurisdiction.in" in body
    assert "Solar PV" in body
    assert 'value="india_wind_solar_hybrid_screening" selected' in body
    assert "PPA price (INR/kWh)" in body
    assert "Start FX (INR per USD)" in body
    for hold in HOLD_UNION:
        assert hold in body

    bad_tech = authed_web_client.get(
        "/wizard", params={"technology": "<script>x</script>"}
    )
    assert bad_tech.status_code == 404
    assert "<script>x</script>" not in bad_tech.text

    bad_jur = authed_web_client.get("/wizard", params={"jurisdiction": "XX"})
    assert bad_jur.status_code == 404


@pytest.mark.parametrize(
    ("form_payload", "expected_country", "expected_pack_status"),
    [
        (
            {
                "technology": "solar",
                "jurisdiction": "LK",
                "site_name": "Hambantota Utility PV",
                "solar_capacity_mw": "60",
                "solar_capacity_factor": "0.20",
                "capex_total_usd": "48000000",
                "opex_annual_usd": "700000",
            },
            "Sri Lanka (LK)",
            "live_jurisdiction_pack",
        ),
        (
            {
                "technology": "bess",
                "jurisdiction": "LK",
                "site_name": "Colombo 20MW BESS",
                "bess_power_mw": "20",
                "bess_energy_mwh": "80",
            },
            "Sri Lanka (LK)",
            "live_jurisdiction_pack",
        ),
        (
            {
                "technology": "mini_hydro",
                "jurisdiction": "BT",
                "site_name": "Trongsa Mini-Hydro",
                "hydro_gross_head_m": "75",
                "hydro_design_flow_m3s": "12",
                "hydro_efficiency": "0.86",
                "capex_total_usd": "14000000",
                "opex_annual_usd": "320000",
            },
            "Bhutan (BT)",
            "live_jurisdiction_pack",
        ),
        (
            {
                "technology": "hybrid",
                "jurisdiction": "BD",
                "site_name": "Coxs Bazar Hybrid",
                "solar_capacity_mw": "8",
                "bess_power_mw": "5",
                "bess_energy_mwh": "20",
            },
            "Bangladesh (BD)",
            "live_jurisdiction_pack",
        ),
    ],
)
def test_wizard_run_multitech_shows_hold_provenance_and_downloads(
    authed_web_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    form_payload: Dict[str, Any],
    expected_country: str,
    expected_pack_status: str,
) -> None:
    monkeypatch.setattr(
        api_main, "compute_report_sensitivity", _empty_bounded_sensitivity
    )
    resp = authed_web_client.post("/wizard/run", data=form_payload)
    assert resp.status_code == 200
    html = resp.text
    assert form_payload["site_name"] in html
    assert expected_country in html
    assert expected_pack_status in html
    assert "lender_reliance_prohibited" in html
    assert "Config SHA-256" in html
    assert "Engine version" in html
    for hold in HOLD_UNION:
        assert hold in html
    assert f'name="technology" value="{form_payload["technology"]}"' in html
    assert f'name="jurisdiction" value="{form_payload["jurisdiction"]}"' in html


def test_wizard_multitech_report_downloads_and_validation_errors(
    authed_web_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        api_main, "compute_report_sensitivity", _empty_bounded_sensitivity
    )
    solar_form = {
        "technology": "solar",
        "jurisdiction": "LK",
        "site_name": "Hambantota Solar Export",
        "solar_capacity_mw": "50",
        "solar_capacity_factor": "0.19",
    }
    html_report = authed_web_client.post("/wizard/report.html", data=solar_form)
    assert html_report.status_code == 200
    assert "Hambantota Solar Export" in html_report.text
    for hold in HOLD_UNION:
        assert hold in html_report.text

    pdf_report = authed_web_client.post("/wizard/report.pdf", data=solar_form)
    assert pdf_report.status_code in (200, 503)
    if pdf_report.status_code == 200:
        assert pdf_report.headers["content-type"] == "application/pdf"
        assert pdf_report.content.startswith(b"%PDF")

    xlsx_report = authed_web_client.post("/wizard/report.xlsx", data=solar_form)
    assert xlsx_report.status_code == 200
    assert (
        xlsx_report.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert xlsx_report.content.startswith(b"PK")

    # Mismatched technology inputs fail closed with 422 error fragment (never 500).
    bad_resp = authed_web_client.post(
        "/wizard/run",
        data={
            "technology": "solar",
            "jurisdiction": "LK",
            "bess_power_mw": "15",
        },
    )
    assert bad_resp.status_code == 422
    assert "not valid for technology" in bad_resp.text
