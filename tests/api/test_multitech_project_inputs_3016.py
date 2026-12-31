"""Tests for ProjectInputs, South Asia presets, and multi-tech /v1/cases endpoints (#3016)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.api.main as api_main
from analytics.run_identity import HOLD_UNION
from app.api.auth import create_access_token, hash_password
from app.api.main import API_V1_PREFIX, app, build_case_surface, run_case
from app.models.inputs import (
    ProjectInputs,
    WindFarmInputs,
    default_variant_for,
    infer_technology_for_variant,
    load_south_asia_presets,
    south_asia_countries,
    technology_catalog,
    variant_scenario_paths,
)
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
_TEST_SECRET = "multitech-api-test-signing-secret-0123456789abcdef"


@pytest.fixture()
def auth_headers(monkeypatch: pytest.MonkeyPatch) -> Dict[str, str]:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _TEST_SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"analyst:{hash_password('pw-secret')}")
    token = create_access_token("analyst", secret=_TEST_SECRET)
    return {"Authorization": f"Bearer {token}"}


def test_south_asia_presets_catalog_and_inference() -> None:
    presets = load_south_asia_presets()
    assert presets["schema_id"] == "dutchbay.web_south_asia_presets.v1"

    countries = south_asia_countries()
    assert set(countries) == {"LK", "IN", "BD", "PK", "NP", "BT", "MV"}
    for code in ("LK", "IN", "BD", "NP", "PK", "BT", "MV"):
        assert countries[code]["pack_status"] == "live_jurisdiction_pack"
        assert countries[code]["pack_bound"] is True
        assert countries[code]["proxy_tax_regime_active"] is False
        assert countries[code]["bankable"] is False

    techs = technology_catalog()
    assert set(techs) == {"wind", "solar", "bess", "mini_hydro", "hybrid"}

    assert default_variant_for("wind", "LK") == "lendercase"
    assert default_variant_for("wind", "IN") == "basecase"
    assert default_variant_for("solar", "BD") == "dutchbay_solar_only_2025Q4"
    assert default_variant_for("bess", "PK") == "ceb_bess_10mw_capacity_charge"
    with pytest.raises(ValueError, match="needs a mini hydro base scenario"):
        default_variant_for("mini_hydro", "NP")
    assert default_variant_for("hybrid", "BT") == "blue_whale_hybrid_lot5b_2026"

    assert infer_technology_for_variant("lendercase") == "wind"
    assert infer_technology_for_variant("dutchbay_solar_only_2025Q4") == "solar"
    assert infer_technology_for_variant("ceb_bess_10mw_capacity_charge") == "bess"
    assert infer_technology_for_variant("blue_whale_hybrid_lot5b_2026") == "hybrid"


def test_south_asia_presets_loader_fail_closed(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config" / "web"
    cfg_dir.mkdir(parents=True)
    presets_file = cfg_dir / "south_asia_presets.yaml"

    with pytest.raises(ValueError, match="regular non-symlink"):
        load_south_asia_presets(repo_root=tmp_path)

    presets_file.write_text("schema_id: wrong\n", encoding="utf-8")
    with pytest.raises(ValueError, match="schema_id"):
        load_south_asia_presets(repo_root=tmp_path)

    dup_file = tmp_path / "dup_repo"
    (dup_file / "config" / "web").mkdir(parents=True)
    (dup_file / "config" / "web" / "south_asia_presets.yaml").write_text(
        "schema_id: a\nschema_id: b\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_south_asia_presets(repo_root=dup_file)


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"technology": "solar", "solar_capacity_mw": True},
        {"technology": "solar", "solar_capacity_mw": np.bool_(True)},
        {"technology": "solar", "solar_capacity_mw": float("nan")},
        {"technology": "solar", "solar_capacity_mw": float("inf")},
        {"technology": "solar", "bess_power_mw": 10.0},
        {
            "technology": "wind",
            "hydro_gross_head_m": 40.0,
            "hydro_design_flow_m3s": 5.0,
        },
        {"technology": "bess", "solar_capacity_mw": 25.0},
        {"technology": "mini_hydro", "num_turbines": 4},
        {"technology": "mini_hydro", "hydro_gross_head_m": 50.0},
        {"technology": "mini_hydro", "hydro_design_flow_m3s": 10.0},
        {"technology": "solar", "solar_dc_ac_ratio": 5.0},
        {"technology": "bess", "bess_power_mw": 10.0, "bess_energy_mwh": 1.0},
        {"technology": "bess", "bess_power_mw": 10.0, "bess_energy_mwh": 500.0},
        {
            "technology": "mini_hydro",
            "hydro_gross_head_m": 5000.0,
            "hydro_design_flow_m3s": 5.0,
        },
        {
            "technology": "mini_hydro",
            "hydro_gross_head_m": 50.0,
            "hydro_design_flow_m3s": 5000.0,
        },
        {"technology": "wind", "corporate_tax_rate": 0.90},
        {"technology": "wind", "num_turbines": 999_999},
        {"technology": "wind", "hub_height_m": 999_999.0},
        {"technology": "wind", "scenario_variant": ""},
        {"technology": "wind", "scenario_variant": "unknown_variant"},
        {"technology": "wind", "site_name": "   "},
        {"technology": "wind", "unknown_extra_field": 123},
    ],
)
def test_project_inputs_rejects_hostile_and_mismatched_inputs(
    bad_payload: Dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ProjectInputs(**bad_payload)


def test_project_inputs_responsiveness_across_technologies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO_ROOT)

    # Solar PV capacity & CF override moves project NPV cleanly.
    solar_base = run_case(ProjectInputs(technology="solar", jurisdiction="IN"))
    solar_scaled = run_case(
        ProjectInputs(
            technology="solar",
            jurisdiction="IN",
            solar_capacity_mw=75.0,
            solar_capacity_factor=0.21,
            corporate_tax_rate=0.2517,
        )
    )
    assert solar_base.kpis["project_npv"] != pytest.approx(
        solar_scaled.kpis["project_npv"]
    )

    # Standalone BESS power/energy override moves project NPV cleanly.
    bess_base = run_case(ProjectInputs(technology="bess", jurisdiction="PK"))
    bess_scaled = run_case(
        ProjectInputs(
            technology="bess",
            jurisdiction="PK",
            bess_power_mw=25.0,
            bess_energy_mwh=100.0,
        )
    )
    assert bess_base.kpis["project_npv"] != pytest.approx(
        bess_scaled.kpis["project_npv"]
    )

    # Mini-hydro hydraulic parameters (head * flow) set the plant size, once a mini hydro
    # base scenario is offered.
    offered = {
        **variant_scenario_paths(),
        "nepal": "scenarios/nepal_mini_hydro_screening.yaml",
    }
    monkeypatch.setattr(
        "app.models.inputs.variant_scenario_paths", lambda _root=None: offered
    )
    hydro_small = ProjectInputs(
        technology="mini_hydro",
        jurisdiction="NP",
        hydro_gross_head_m=45.0,
        hydro_design_flow_m3s=8.0,
        hydro_efficiency=0.86,
        capex_total_usd=12_000_000.0,
        opex_annual_usd=300_000.0,
    )
    hydro_large = ProjectInputs(
        technology="mini_hydro",
        jurisdiction="NP",
        hydro_gross_head_m=90.0,
        hydro_design_flow_m3s=16.0,
        hydro_efficiency=0.86,
        capex_total_usd=12_000_000.0,
        opex_annual_usd=300_000.0,
    )
    assert hydro_small.capacity_mw is not None and hydro_large.capacity_mw is not None
    assert hydro_large.capacity_mw > hydro_small.capacity_mw
    # Hybrid solar + BESS sub-overrides reconcile and move project IRR/NPV.
    hybrid_base = run_case(ProjectInputs(technology="hybrid", jurisdiction="BT"))
    hybrid_tuned = ProjectInputs(
        technology="hybrid",
        jurisdiction="BT",
        solar_capacity_mw=10.0,
        bess_power_mw=6.0,
        bess_energy_mwh=28.8,
    )
    assert hybrid_tuned.capacity_mw == pytest.approx(19.5)
    res_hybrid_tuned = run_case(hybrid_tuned)
    assert res_hybrid_tuned.kpis["project_npv"] != pytest.approx(
        hybrid_base.kpis["project_npv"]
    )


def test_v1_cases_endpoints_preserve_legacy_and_support_multitech(
    auth_headers: Dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        api_main, "compute_report_sensitivity", _empty_bounded_sensitivity
    )
    client = TestClient(app)

    # Legacy WindFarmInputs JSON payload remains 100% compatible.
    legacy_payload = {
        "scenario_variant": "lendercase",
        "site_name": "DutchBay Legacy",
        "capacity_mw": 147.0,
        "capacity_factor": 0.324,
        "project_life_years": 20,
        "ppa_price_lkr_per_kwh": 20.30,
        "ppa_term_years": 20,
        "capex_total_usd": 151_407_200.0,
        "opex_annual_usd": 2_846_667.0,
        "fx_start_lkr_per_usd": 333.79,
    }
    legacy_resp = client.post(
        f"{API_V1_PREFIX}/cases", json=legacy_payload, headers=auth_headers
    )
    assert legacy_resp.status_code == 200
    assert legacy_resp.json()["scenario_variant"] == "lendercase"
    assert tuple(legacy_resp.json()["hold_union"]) == HOLD_UNION

    # Multi-tech ProjectInputs payload on /v1/cases & /v1/cases/surface.
    multitech_payload = {
        "technology": "solar",
        "jurisdiction": "BD",
        "site_name": "Chattogram Solar Screening",
        "location": "Chattogram, Bangladesh",
        "solar_capacity_mw": 50.0,
        "solar_capacity_factor": 0.19,
        "capex_total_usd": 45_000_000.0,
        "opex_annual_usd": 650_000.0,
    }
    case_resp = client.post(
        f"{API_V1_PREFIX}/cases", json=multitech_payload, headers=auth_headers
    )
    assert case_resp.status_code == 200
    case_body = case_resp.json()
    assert case_body["status"] == "success"
    assert case_body["scenario_variant"] == "dutchbay_solar_only_2025Q4"
    assert tuple(case_body["hold_union"]) == HOLD_UNION
    assert case_body["report_go"] is False

    surface_resp = client.post(
        f"{API_V1_PREFIX}/cases/surface", json=multitech_payload, headers=auth_headers
    )
    assert surface_resp.status_code == 200
    surface_body = surface_resp.json()
    assert surface_body["site_name"] == "Chattogram Solar Screening"
    assert surface_body["reliance_label"] == "lender_reliance_prohibited"
    assert surface_body["run_manifest"]["config_sha256"]

    # Hostile mismatched payload -> 422.
    bad_resp = client.post(
        f"{API_V1_PREFIX}/cases",
        json={"technology": "solar", "bess_power_mw": 10.0},
        headers=auth_headers,
    )
    assert bad_resp.status_code == 422


def test_project_inputs_surface_and_edited_fields_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(
        api_main, "compute_report_sensitivity", _empty_bounded_sensitivity
    )
    hybrid = ProjectInputs(
        technology="hybrid",
        jurisdiction="MV",
        capacity_mw=20.0,
        debt_ratio=0.35,
        target_dscr=1.40,
        location="Male Screening",
    )
    ctx = hybrid.screening_context()
    assert ctx["jurisdiction"] == "MV"
    assert ctx["pack_status"] == "live_jurisdiction_pack"
    assert ctx["pack_id"] == "dutchbay.jurisdiction.mv"
    assert ctx["functional_currency"] == "MVR"
    assert "debt_ratio" in hybrid.edited_fields()
    surface = build_case_surface(hybrid)
    assert surface.status == "success"
    assert surface.run_manifest is not None
    # Verify WindFarmInputs export remains intact.
    assert WindFarmInputs.__name__ == "WindFarmInputs"


def test_preset_loader_fail_closed_and_inference_branches(tmp_path: Path) -> None:
    """Cover fail-closed YAML validation guards and hydro/wind inference branches."""
    # Non-mapping root
    r1 = tmp_path / "r1"
    (r1 / "config" / "web").mkdir(parents=True)
    (r1 / "config" / "web" / "south_asia_presets.yaml").write_text(
        "- item\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="must decode to a mapping"):
        load_south_asia_presets(r1)

    # Empty countries
    r2 = tmp_path / "r2"
    (r2 / "config" / "web").mkdir(parents=True)
    (r2 / "config" / "web" / "south_asia_presets.yaml").write_text(
        "schema_id: dutchbay.web_south_asia_presets.v1\ncountries: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must declare 'countries'"):
        south_asia_countries(r2)

    # Empty technologies + fallback technology lookup
    r3 = tmp_path / "r3"
    (r3 / "config" / "web").mkdir(parents=True)
    (r3 / "config" / "web" / "south_asia_presets.yaml").write_text(
        "schema_id: dutchbay.web_south_asia_presets.v1\n"
        "countries:\n"
        "  LK:\n"
        "    label: Sri Lanka\n"
        "    default_scenario_by_technology: {}\n"
        "technologies: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must declare 'technologies'"):
        technology_catalog(r3)
    with pytest.raises(ValueError, match="unknown jurisdiction"):
        default_variant_for("wind", "ZZ", REPO_ROOT)
    with pytest.raises(ValueError, match="must declare 'technologies'"):
        default_variant_for("wind", "LK", r3)

    # Unknown technology fallback & missing variant from web_base_scenarios.yaml + hydro inference
    r4 = tmp_path / "r4"
    (r4 / "config" / "web").mkdir(parents=True)
    (r4 / "conf").mkdir(parents=True)
    (r4 / "scenarios").mkdir(parents=True)
    (r4 / "scenarios" / "hydro.yaml").write_text(
        "generation:\n  technologies:\n    hydro:\n      type: hydro\n",
        encoding="utf-8",
    )
    (r4 / "conf" / "web_base_scenarios.yaml").write_text(
        "variants:\n  hydro_sample: scenarios/hydro.yaml\n",
        encoding="utf-8",
    )
    (r4 / "config" / "web" / "south_asia_presets.yaml").write_text(
        "schema_id: dutchbay.web_south_asia_presets.v1\n"
        "countries:\n"
        "  LK:\n"
        "    label: Sri Lanka\n"
        "    default_scenario_by_technology:\n"
        "      bess: missing_bess_variant\n"
        "technologies:\n"
        "  wind:\n"
        "    default_scenario_variant: missing_variant\n"
        "  bess: {}\n"
        "  hybrid: {}\n"
        "  mini_hydro: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown technology"):
        default_variant_for("solar", "LK", r4)
    with pytest.raises(ValueError, match="missing from conf/web_base_scenarios.yaml"):
        default_variant_for("bess", "LK", r4)
    with pytest.raises(ValueError, match="missing from conf/web_base_scenarios.yaml"):
        default_variant_for("wind", "LK", r4)
    with pytest.raises(ValueError, match="matches technology 'hybrid'"):
        default_variant_for("hybrid", "LK", r4)
    assert default_variant_for("mini_hydro", "LK", r4) == "hydro_sample"
    assert infer_technology_for_variant("hydro_sample", r4) == "mini_hydro"
    assert (
        infer_technology_for_variant("blue_whale_wind_10mw_2032", REPO_ROOT) == "wind"
    )


def test_project_inputs_direct_field_aliases_and_pinned_aep_guard() -> None:
    """Cover direct wind/solar/bess overrides and pinned aep_summary_path guard."""
    wind = ProjectInputs(
        scenario_variant="lendercase",
        technology="wind",
        jurisdiction="LK",
        cod_year=2027,
        num_turbines=30,
        hub_height_m=115.0,
    )
    wind_ov = wind.to_overrides()
    assert wind_ov["project"]["cod_year"] == 2027
    assert wind_ov["turbine"]["n_turbines"] == 30
    assert wind_ov["turbine"]["hub_height_m"] == pytest.approx(115.0)

    solar = ProjectInputs(
        technology="solar",
        jurisdiction="LK",
        capacity_mw=30.0,
        capacity_factor=0.20,
    )
    solar_cfg = solar.to_scenario_config(REPO_ROOT)
    assert solar_cfg["generation"]["technologies"]["solar"][
        "capacity_mw"
    ] == pytest.approx(30.0)
    assert solar_cfg["generation"]["technologies"]["solar"][
        "capacity_factor"
    ] == pytest.approx(0.20)

    bess = ProjectInputs(
        technology="bess",
        jurisdiction="LK",
        capacity_mw=15.0,
    )
    bess_cfg = bess.to_scenario_config(REPO_ROOT)
    assert bess_cfg["generation"]["technologies"]["bess_unit"][
        "power_mw"
    ] == pytest.approx(15.0)

    pinned_hybrid = ProjectInputs(
        scenario_variant="dutchbay_hybrid_bess_2025Q4",
        technology="hybrid",
        jurisdiction="LK",
        capacity_mw=100.0,
    )
    pinned_cfg = pinned_hybrid.to_scenario_config(REPO_ROOT)
    assert pinned_cfg["resource"]["aep_summary_path"]
