"""Tests for dynamic Wave SA-1 jurisdiction pack binding in /wizard and /v1/cases (#3029)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.api.main as api_main
from analytics.run_identity import HOLD_UNION
from app.api.auth import create_access_token, hash_password
from app.api.main import API_V1_PREFIX, app, build_case_surface, run_case
from app.models import (
    ProjectInputs,
    WindFarmInputs,
    resolve_jurisdiction_pack_metadata,
)
from app.models.inputs import SouthAsiaJurisdiction, south_asia_countries
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    compute_report_sensitivity,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_TEST_USER = "sa1-analyst"
_TEST_PASSWORD = "sa1-password-3029"
_TEST_SECRET = "wizard-live-sa1-packs-signing-secret-0123456789"


def _empty_bounded_sensitivity(scenario: Dict[str, Any]) -> ReportSensitivityBundle:
    return compute_report_sensitivity(
        scenario,
        profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
        tornado_computer=lambda _scenario: None,
        morris_computer=lambda _scenario, **_kwargs: None,
        pawn_computer=lambda _scenario, **_kwargs: None,
    )


@pytest.fixture()
def api_headers(monkeypatch: pytest.MonkeyPatch) -> Dict[str, str]:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _TEST_SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS", f"{_TEST_USER}:{hash_password(_TEST_PASSWORD)}"
    )
    token = create_access_token(_TEST_USER, secret=_TEST_SECRET)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def web_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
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


@pytest.mark.parametrize(
    ("code", "expected_currency", "expected_pack_id", "expected_cit"),
    [
        ("LK", "LKR", "dutchbay.jurisdiction.lk", 0.30),
        ("IN", "INR", "dutchbay.jurisdiction.in", 0.25168),
        ("BD", "BDT", "dutchbay.jurisdiction.bd", 0.275),
        ("NP", "NPR", "dutchbay.jurisdiction.np", 0.20),
        ("PK", "PKR", "dutchbay.jurisdiction.pk", 0.29),
        ("BT", "BTN", "dutchbay.jurisdiction.bt", 0.22),
        ("MV", "MVR", "dutchbay.jurisdiction.mv", 0.15),
    ],
)
def test_live_sa1_packs_bound_and_candid_proxy_fallback(
    code: SouthAsiaJurisdiction,
    expected_currency: str,
    expected_pack_id: str,
    expected_cit: float,
) -> None:
    countries = south_asia_countries(REPO_ROOT)
    meta = countries[code]
    assert meta["pack_bound"] is True
    assert meta["proxy_tax_regime_active"] is False
    assert meta["pack_status"] == "live_jurisdiction_pack"
    assert meta["pack_id"] == expected_pack_id
    assert meta["pack_version"] == "1.0.0"
    assert meta["functional_currency"] == expected_currency
    assert meta["bankable"] is False
    assert meta["release_authorized"] is False
    assert meta["direct_tax_corporate_rate"] == pytest.approx(expected_cit)
    assert meta["statute_summary"]
    assert expected_currency in meta["status_badge"]
    assert "Non-Bankable" in meta["status_badge"]

    if code in ("NP", "BT"):
        # No hybrid scenario of its own: refused, never answered with another country's.
        with pytest.raises(ValidationError, match="no hybrid scenario of its own"):
            ProjectInputs(technology="hybrid", jurisdiction=code)
        return
    ctx = ProjectInputs(technology="hybrid", jurisdiction=code).screening_context(
        REPO_ROOT
    )
    assert ctx["pack_bound"] is True
    assert ctx["pack_id"] == expected_pack_id
    assert ctx["functional_currency"] == expected_currency
    assert ctx["bankable"] is False


def test_dynamic_registry_auto_graduates_wave_sa2_and_fails_closed_on_unsupported(
    tmp_path: Path,
) -> None:
    # Copy presets YAML + base LK/PK test layout with a newly added PK pack in tmp_path.
    (tmp_path / "config" / "web").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "config" / "web" / "south_asia_presets.yaml",
        tmp_path / "config" / "web" / "south_asia_presets.yaml",
    )
    (tmp_path / "conf" / "jurisdiction_packs" / "pk").mkdir(parents=True)
    (tmp_path / "conf" / "jurisdiction_packs" / "bt").mkdir(parents=True)

    # Without bindings file -> fails closed to unbound proxy.
    unbound_meta = resolve_jurisdiction_pack_metadata(
        "PK", fallback_currency="PKR", repo_root=tmp_path
    )
    assert unbound_meta["pack_bound"] is False
    assert unbound_meta["proxy_tax_regime_active"] is True

    # Corrupt/missing pack file referenced by bindings -> fails closed to unbound proxy.
    (tmp_path / "conf" / "jurisdiction_scenario_bindings.yaml").write_text(
        "schema_id: dutchbay.jurisdiction_scenario_bindings.v1\n"
        "jurisdictions:\n"
        "  - jurisdiction_code: MV\n"
        "    names:\n"
        "      - Maldives\n"
        "    pack_id: dutchbay.jurisdiction.mv\n"
        "    pack_version: 1.0.0\n",
        encoding="utf-8",
    )
    missing_pack_meta = resolve_jurisdiction_pack_metadata(
        "MV", fallback_currency="MVR", repo_root=tmp_path
    )
    assert missing_pack_meta["pack_bound"] is False
    assert missing_pack_meta["proxy_tax_regime_active"] is True

    # Copy PK from IN template adapted to PK, plus an unsupported BT pack.
    in_pack_text = (
        REPO_ROOT / "conf" / "jurisdiction_packs" / "in" / "1.0.0.yaml"
    ).read_text(encoding="utf-8")
    pk_pack_text = (
        in_pack_text.replace("dutchbay.jurisdiction.in", "dutchbay.jurisdiction.pk")
        .replace("jurisdiction_code: IN", "jurisdiction_code: PK")
        .replace("jurisdiction_name: India", "jurisdiction_name: Pakistan")
        .replace("functional_currency: INR", "functional_currency: PKR")
        .replace("value: 0.25168", "value: 0.29")
    )
    (tmp_path / "conf" / "jurisdiction_packs" / "pk" / "1.0.0.yaml").write_text(
        pk_pack_text, encoding="utf-8"
    )
    bt_pack_text = (
        in_pack_text.replace("dutchbay.jurisdiction.in", "dutchbay.jurisdiction.bt")
        .replace("jurisdiction_code: IN", "jurisdiction_code: BT")
        .replace("jurisdiction_name: India", "jurisdiction_name: Bhutan")
        .replace("functional_currency: INR", "functional_currency: BTN")
        .replace("status: supported", "status: unsupported")
    )
    (tmp_path / "conf" / "jurisdiction_packs" / "bt" / "1.0.0.yaml").write_text(
        bt_pack_text, encoding="utf-8"
    )
    (tmp_path / "conf" / "jurisdiction_scenario_bindings.yaml").write_text(
        "schema_id: dutchbay.jurisdiction_scenario_bindings.v1\n"
        "jurisdictions:\n"
        "  - jurisdiction_code: PK\n"
        "    names:\n"
        "      - Pakistan\n"
        "    pack_id: dutchbay.jurisdiction.pk\n"
        "    pack_version: 1.0.0\n"
        "  - jurisdiction_code: BT\n"
        "    names:\n"
        "      - Bhutan\n"
        "    pack_id: dutchbay.jurisdiction.bt\n"
        "    pack_version: 1.0.0\n",
        encoding="utf-8",
    )

    countries = south_asia_countries(tmp_path)
    assert countries["PK"]["pack_bound"] is True
    assert countries["PK"]["functional_currency"] == "PKR"
    assert countries["PK"]["direct_tax_corporate_rate"] == pytest.approx(0.29)
    # Unsupported status pack degrades cleanly to unbound proxy rather than binding.
    assert countries["BT"]["pack_bound"] is False
    assert countries["BT"]["proxy_tax_regime_active"] is True


def test_each_country_uses_its_own_pack_on_its_own_scenario(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO_ROOT)

    own = ProjectInputs(technology="hybrid", jurisdiction="IN")
    assert own.scenario_variant == "india_wind_solar_hybrid_screening"
    overrides = own.to_overrides()
    assert overrides["project"]["jurisdiction"] == "IN"
    assert overrides["jurisdiction_pack"]["pack_id"] == "dutchbay.jurisdiction.in"
    assert overrides["jurisdiction_pack"]["functional_currency"] == "INR"
    assert overrides["jurisdiction_pack"]["bankable"] is False
    own_npv = run_case(own).kpis["project_npv"]

    # The scenario alone names the country.
    named = ProjectInputs(scenario_variant=own.scenario_variant, technology="hybrid")
    assert named.jurisdiction == "IN"

    # One country's scenario is refused for another.
    for variant in ("blue_whale_hybrid_lot5b_2026", "lendercase"):
        with pytest.raises(ValidationError, match="belongs to LK, not to IN"):
            ProjectInputs(
                scenario_variant=variant, technology="hybrid", jurisdiction="IN"
            )

    # An explicit tax rate attaches audited pack_overrides provenance and moves the result.
    custom = ProjectInputs(
        technology="hybrid", jurisdiction="IN", corporate_tax_rate=0.20
    )
    assert "pack_overrides" in custom.to_overrides()["tax"]
    assert "corporate_tax_rate" in custom.edited_fields()
    assert run_case(custom).kpis["project_npv"] != pytest.approx(own_npv)

    # The pack's own rate is no edit.
    exact = ProjectInputs(
        technology="hybrid", jurisdiction="IN", corporate_tax_rate=0.25168
    )
    assert "corporate_tax_rate" not in exact.edited_fields()
    assert run_case(exact).kpis["project_npv"] == pytest.approx(own_npv)


def test_a_country_without_a_bound_pack_keeps_the_scenarios_own_tax_block(
    tmp_path: Path,
) -> None:
    (tmp_path / "config" / "web").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "config" / "web" / "south_asia_presets.yaml",
        tmp_path / "config" / "web" / "south_asia_presets.yaml",
    )
    (tmp_path / "conf").mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "conf" / "web_base_scenarios.yaml",
        tmp_path / "conf" / "web_base_scenarios.yaml",
    )
    shutil.copytree(REPO_ROOT / "scenarios", tmp_path / "scenarios")
    unbound = ProjectInputs(
        technology="hybrid", jurisdiction="PK", corporate_tax_rate=0.29
    ).to_overrides(repo_root=tmp_path)
    assert "jurisdiction" not in unbound["project"]
    assert "jurisdiction_pack" not in unbound
    assert unbound["tax"] == {"corporate_tax_rate": 0.29}


def test_wizard_and_api_live_sa1_xss_and_backwards_compat(
    web_client: TestClient,
    api_headers: Dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        api_main, "compute_report_sensitivity", _empty_bounded_sensitivity
    )

    # /wizard GET shows bound statutory status across all 7 South Asian packs (including Wave SA-2 PK/BT/MV).
    np_page = web_client.get(
        "/wizard", params={"jurisdiction": "NP", "technology": "mini_hydro"}
    )
    assert np_page.status_code == 200
    assert "Statutory Screening Pack (NP v1.0.0 — NPR, Non-Bankable)" in np_page.text
    assert "dutchbay.jurisdiction.np" in np_page.text

    pk_page = web_client.get(
        "/wizard", params={"jurisdiction": "PK", "technology": "hybrid"}
    )
    assert pk_page.status_code == 200
    assert "Statutory Screening Pack (PK v1.0.0 — PKR, Non-Bankable)" in pk_page.text
    assert "dutchbay.jurisdiction.pk" in pk_page.text

    # /wizard/run escapes XSS in site_name & location while showing live pack metadata.
    xss_run = web_client.post(
        "/wizard/run",
        data={
            "technology": "hybrid",
            "jurisdiction": "IN",
            "site_name": '<script>alert("xss")</script>',
            "location": '<img src=x onerror="bad()">',
        },
    )
    assert xss_run.status_code == 200
    assert "<script>alert" not in xss_run.text
    assert "&lt;script&gt;alert" in xss_run.text
    assert "dutchbay.jurisdiction.in" in xss_run.text
    for hold in HOLD_UNION:
        assert hold in xss_run.text

    # /v1/cases/surface with WindFarmInputs remains 100% backwards-compatible.
    legacy_resp = web_client.post(
        f"{API_V1_PREFIX}/cases/surface",
        json={
            "scenario_variant": "lendercase",
            "site_name": "Legacy Compat Check",
            "capacity_mw": 147.0,
            "capacity_factor": 0.324,
            "project_life_years": 20,
            "ppa_price_lkr_per_kwh": 20.30,
            "ppa_term_years": 20,
            "capex_total_usd": 151_407_200.0,
            "opex_annual_usd": 2_846_667.0,
            "fx_start_lkr_per_usd": 333.79,
        },
        headers=api_headers,
    )
    assert legacy_resp.status_code == 200
    assert legacy_resp.json()["scenario_variant"] == "lendercase"
    assert WindFarmInputs.__name__ == "WindFarmInputs"
    surface = build_case_surface(ProjectInputs(technology="hybrid", jurisdiction="BD"))
    assert surface.status == "success"
