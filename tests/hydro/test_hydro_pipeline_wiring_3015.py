"""Tests and independent TEST-01 physics oracles for native hydro v14 wiring (#3015)."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import yaml

from analytics.contracts_v14 import HydroConfig
from analytics.evaluation_v14 import (
    evaluate_with_overrides,
    evaluated_scenario_config,
)
from analytics.executive_workbook import emit_executive_workbook_from_pipeline
from analytics.hydro_wiring import (
    apply_hydro_resource_option,
    apply_hydro_resource_with_assessment,
    parse_hydro_config,
    validate_hydro_block_for_schema_guard,
    with_hydro_cf_override_precedence,
)
from analytics.pipeline_v14_enhanced import PipelineValidationError
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    CaseResult,
    build_report_context,
    build_three_statement_from_run,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
NEPAL_SCENARIO = REPO_ROOT / "scenarios" / "nepal_mini_hydro_screening.yaml"
PHYSICAL_DEFAULTS_PATH = REPO_ROOT / "config" / "hydro" / "physical_defaults.yaml"


def _load_defaults() -> dict[str, Any]:
    with PHYSICAL_DEFAULTS_PATH.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    assert isinstance(data, dict)
    return data


def _load_nepal_scenario() -> dict[str, Any]:
    return dict(load_scenario_config(str(NEPAL_SCENARIO)))


def test_nepal_mini_hydro_end_to_end_finance_statements_and_reports(
    tmp_path: Path,
) -> None:
    """Nepal screening scenario evaluates end-to-end into finance, 3-statement, XLSX, and HTML."""
    cfg = _load_nepal_scenario()
    result = evaluate_with_overrides(
        config_path=str(NEPAL_SCENARIO),
        return_full_result=True,
    )

    assert result["status"] == "success"
    assert tuple(result["hold_union"]) == HOLD_UNION
    assert result["report_go"] is False
    assert result["run_manifest"]["config_sha256"] == config_sha256(
        evaluated_scenario_config(cfg)
    )

    assessment = result["hydro_assessment"]
    assert assessment["data_mode"] == "synthetic_screening"
    assert assessment["bankable"] is False
    assert assessment["release_authorized"] is False
    assert tuple(assessment["hold_union"]) == HOLD_UNION
    assert assessment["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert assessment["exceedance_level"] == "P50"
    assert assessment["selected_aep_gwh"] == pytest.approx(
        assessment["net_aep_p50_gwh"], rel=1e-12
    )
    assert assessment["selected_capacity_factor"] == pytest.approx(
        assessment["capacity_factor_p50_decimal"], rel=1e-12
    )

    kpis = result["kpis"]
    assert kpis["project_irr"] > 0.05
    assert kpis["equity_irr"] > 0.05
    assert kpis["min_dscr"] >= 1.299
    assert result["debt_result"]["debt_total"] > 0.0
    assert len(result["annual_rows"]) == cfg["timeline"]["ops_years"]

    # First operating year generation matches hydro selected_aep_gwh (10 MW * CF * 8760 h).
    first_op_row = next(
        row for row in result["annual_rows"] if float(row.get("net_kwh", 0.0)) > 0.0
    )
    assert float(first_op_row["net_kwh"]) / 1e6 == pytest.approx(
        assessment["selected_aep_gwh"], rel=1e-9
    )

    # Three-statement financial reconciliation holds cleanly.
    statements = build_three_statement_from_run(result, evaluated_scenario_config(cfg))
    assert statements is not None
    assert len(statements.income_statement) == len(result["annual_rows"])
    assert max(abs(row.balance_residual) for row in statements.balance_sheet) <= 1.0

    # Executive workbook emission succeeds and persists run manifest + financial sheets.
    wb_path = emit_executive_workbook_from_pipeline(
        result, tmp_path / "nepal_hydro_exec.xlsx"
    )
    assert wb_path.is_file() and wb_path.stat().st_size > 0
    wb = openpyxl.load_workbook(wb_path, read_only=True)
    assert {"Summary", "Cashflow"} <= set(wb.sheetnames)
    assert len(wb.sheetnames) >= 5
    wb.close()

    # HTML feasibility report renders cleanly with HOLD/non-reliance notice preserved.
    case_res = CaseResult.from_pipeline_result(
        result, scenario_variant="nepal_mini_hydro_screening"
    )
    ctx = build_report_context(
        case_res,
        generated_at="2026-12-28T00:00:00Z",
        scenario_config=evaluated_scenario_config(cfg),
        debt_result=result["debt_result"],
        annual_rows=result["annual_rows"],
        run_result=result,
    )
    html_text = render_report_html(ctx)
    assert "Hydro" in html_text
    assert "nepal_mini_hydro_screening" in html_text
    assert "#1110" in html_text


def test_independent_closed_form_hydraulic_power_oracle() -> None:
    """TEST-01 oracle: independent P = rho * g * Q_eff * H_net * eta monthly integration."""
    defaults = _load_defaults()
    cfg = _load_nepal_scenario()
    hydro = cfg["hydro"]

    rho = float(defaults["water_density_kg_m3"])
    g = float(defaults["gravity_m_s2"])
    watts_per_mw = float(defaults["watts_per_mw"])
    hours_per_day = float(defaults["hours_per_day"])
    mwh_per_gwh = float(defaults["mwh_per_gwh"])
    days_per_month = [int(d) for d in defaults["days_per_month"]]

    net_head_m = float(hydro["gross_head_m"]) * (
        1.0 - float(hydro["penstock_head_loss_pct"]) / float(defaults["pct_scale"])
    )
    mech_elec_eta = (
        float(hydro["turbine_efficiency_pct"]) / float(defaults["pct_scale"])
    ) * (float(hydro["generator_efficiency_pct"]) / float(defaults["pct_scale"]))
    avail_frac = float(hydro["transformer_availability_pct"]) / float(
        defaults["pct_scale"]
    )

    oracle_p50_gwh = 0.0
    for q_in, days in zip(hydro["monthly_inflow_m3s"], days_per_month, strict=True):
        q_avail = max(0.0, float(q_in) - float(hydro["ecological_residual_flow_m3s"]))
        q_turb = (
            min(q_avail, float(hydro["design_flow_m3s"]))
            if q_avail >= float(hydro["min_turbine_flow_m3s"])
            else 0.0
        )
        power_mw = min(
            float(hydro["rated_capacity_mw"]),
            (rho * g * q_turb * net_head_m * mech_elec_eta) / watts_per_mw,
        )
        oracle_p50_gwh += (power_mw * (days * hours_per_day) * avail_frac) / mwh_per_gwh

    result = evaluate_with_overrides(raw_config=cfg, return_full_result=True)
    ha = result["hydro_assessment"]
    assert ha["net_aep_p50_gwh"] == pytest.approx(oracle_p50_gwh, rel=1e-12)
    assert ha["net_aep_p75_gwh"] == pytest.approx(
        oracle_p50_gwh * float(hydro["p75_multiplier"]), rel=1e-12
    )
    assert ha["net_aep_p90_gwh"] == pytest.approx(
        oracle_p50_gwh * float(hydro["p90_multiplier"]), rel=1e-12
    )


def test_independent_fdc_kink_split_and_pondage_conservation_oracles() -> None:
    """TEST-01 oracles: kink-split FDC quadrature & pondage mass-balance conservation."""
    defaults = _load_defaults()
    cfg = _load_nepal_scenario()

    # 1) Linear FDC Q05..Q95 -> analytical piecewise kink-split integral oracle.
    # Choose Q_in(p) such that net available flow drops linearly from 11.0 at p=0.10 to 0.0 at p=0.90:
    # Q_eco=1.0, Q_min=1.0, Q_design=6.0 -> kink points at p_cap (Q_in=7.0 -> p=0.40) and p_cut (Q_in=2.0 -> p=0.80).
    fdc_cfg = copy.deepcopy(cfg)
    fdc_cfg["hydro"].pop("monthly_inflow_m3s")
    fdc_cfg["hydro"]["series_mode"] = "fdc_quantiles_m3s"
    fdc_cfg["hydro"]["design_flow_m3s"] = 6.0
    fdc_cfg["hydro"]["min_turbine_flow_m3s"] = 1.0
    fdc_cfg["hydro"]["ecological_residual_flow_m3s"] = 1.0
    fdc_cfg["hydro"]["gross_head_m"] = 50.0
    fdc_cfg["hydro"]["penstock_head_loss_pct"] = 0.0
    fdc_cfg["hydro"]["turbine_efficiency_pct"] = 100.0
    fdc_cfg["hydro"]["generator_efficiency_pct"] = 100.0
    fdc_cfg["hydro"]["transformer_availability_pct"] = 100.0
    fdc_cfg["hydro"]["rated_capacity_mw"] = 10.0  # above max hydraulic P = 2.942 MW
    fdc_cfg["hydro"]["fdc_quantiles_m3s"] = {
        "Q10": 11.5,  # net=10.5 -> capped at 6.0
        "Q50": 5.5,  # net=4.5 -> active linear segment
        "Q90": 0.5,  # net=-0.5 -> 0.0 (below min flow)
    }
    fdc_cfg["project"]["capacity_mw"] = 10.0
    fdc_cfg["generation"]["technologies"]["hydro"]["capacity_mw"] = 10.0
    fdc_cfg["hydro"]["hydrology_sha256"] = hashlib.sha256(b"fdc-oracle").hexdigest()

    fdc_res = evaluate_with_overrides(raw_config=fdc_cfg, return_full_result=True)
    # Closed-form mean turbined flow across piecewise-linear Q10=11.5, Q50=5.5, Q90=0.5:
    # - [0, 0.10]: constant Q_in=11.5 -> Q_avail=10.5 -> capped at Q_design=6.0
    # - [0.10, 0.50]: Q_in(p) = 11.5 - 15*(p - 0.10); hits Q_in=7.0 (Q_avail=6.0) at p_cap=0.40,
    #   and Q_in(0.50)=5.5 -> Q_avail=4.5
    # - [0.50, 0.90]: Q_in(p) = 5.5 - 12.5*(p - 0.50); hits Q_in=2.0 (Q_avail=1.0) at p_cut=0.78
    # - [0.78, 1.0]: Q_avail < min_turbine_flow_m3s=1.0 -> 0.0
    p_cap = 0.10 + (11.5 - 7.0) / 15.0  # 0.40
    p_cut = 0.50 + (5.5 - 2.0) / 12.5  # 0.78
    mean_q_turb = (
        0.10 * 6.0
        + (p_cap - 0.10) * 6.0
        + 0.5 * (6.0 + 4.5) * (0.50 - p_cap)
        + 0.5 * (4.5 + 1.0) * (p_cut - 0.50)
    )
    rho = float(defaults["water_density_kg_m3"])
    g = float(defaults["gravity_m_s2"])
    oracle_fdc_gwh = (
        (rho * g * mean_q_turb * 50.0 / float(defaults["watts_per_mw"]))
        * float(defaults["hours_per_year"])
        / float(defaults["mwh_per_gwh"])
    )
    assert fdc_res["hydro_assessment"]["net_aep_p50_gwh"] == pytest.approx(
        oracle_fdc_gwh, rel=1e-9
    )

    # 2) Pondage seasonal transfer conserves mass balance and yields >= run-of-river AEP.
    ror_res = evaluate_with_overrides(raw_config=cfg, return_full_result=True)
    pondage_res = evaluate_with_overrides(
        raw_config=cfg,
        overrides={
            "hydro.scheme_type": "pondage",
            "hydro.pondage_active_storage_m3": 15_000_000.0,
            "hydro.initial_pondage_storage_m3": 2_000_000.0,
        },
        return_full_result=True,
    )
    pond_ha = pondage_res["hydro_assessment"]
    assert pond_ha["max_mass_balance_residual_m3"] <= float(
        defaults["mass_balance_tol_m3"]
    )
    assert pond_ha["net_aep_p50_gwh"] >= ror_res["hydro_assessment"]["net_aep_p50_gwh"]


def test_responsiveness_guards_via_evaluate_with_overrides() -> None:
    """Responsiveness guard: head, flow, eco residual, and exceedance overrides move AEP and IRR."""
    base = evaluate_with_overrides(
        config_path=str(NEPAL_SCENARIO), return_full_result=True
    )
    higher_head = evaluate_with_overrides(
        config_path=str(NEPAL_SCENARIO),
        overrides={"hydro.gross_head_m": 145.0},
        return_full_result=True,
    )
    higher_eco = evaluate_with_overrides(
        config_path=str(NEPAL_SCENARIO),
        overrides={"hydro.ecological_residual_flow_m3s": 2.5},
        return_full_result=True,
    )
    p90_case = evaluate_with_overrides(
        config_path=str(NEPAL_SCENARIO),
        overrides={"hydro.exceedance_level": "P90"},
        return_full_result=True,
    )

    assert (
        higher_head["hydro_assessment"]["net_aep_p50_gwh"]
        > base["hydro_assessment"]["net_aep_p50_gwh"]
    )
    assert higher_head["kpis"]["project_irr"] > base["kpis"]["project_irr"]
    assert higher_head["kpis"]["equity_irr"] > base["kpis"]["equity_irr"]
    assert higher_head["kpis"]["project_npv"] > base["kpis"]["project_npv"]

    assert (
        higher_eco["hydro_assessment"]["net_aep_p50_gwh"]
        < base["hydro_assessment"]["net_aep_p50_gwh"]
    )
    assert higher_eco["kpis"]["project_irr"] < base["kpis"]["project_irr"]

    assert p90_case["hydro_assessment"]["exceedance_level"] == "P90"
    assert (
        p90_case["hydro_assessment"]["selected_capacity_factor"]
        < base["hydro_assessment"]["selected_capacity_factor"]
    )
    assert p90_case["kpis"]["project_irr"] < base["kpis"]["project_irr"]


def test_authenticated_gauge_sha256_verification_and_non_hydro_passthrough(
    tmp_path: Path,
) -> None:
    """Authenticated gauge passes only with allow_authenticated_gauge=True and exact SHA-256."""
    cfg = _load_nepal_scenario()
    gauge_file = tmp_path / "gauge_monthly.json"
    gauge_bytes = json.dumps(cfg["hydro"]["monthly_inflow_m3s"]).encode("utf-8")
    gauge_file.write_bytes(gauge_bytes)
    gauge_sha = hashlib.sha256(gauge_bytes).hexdigest()

    auth_res = evaluate_with_overrides(
        raw_config=cfg,
        overrides={
            "hydro.data_mode": "authenticated_gauge",
            "hydro.source_locator": str(gauge_file),
            "hydro.hydrology_sha256": gauge_sha,
            "hydro.allow_authenticated_gauge": True,
        },
        return_full_result=True,
    )
    assert auth_res["hydro_assessment"]["data_mode"] == "authenticated_gauge"
    assert auth_res["hydro_assessment"]["bankable"] is False  # HOLD_UNION active

    # Refuses without allow_authenticated_gauge=True or with tampered SHA-256.
    with pytest.raises(
        (ValueError, PipelineValidationError), match="allow_authenticated_gauge"
    ):
        evaluate_with_overrides(
            raw_config=cfg,
            overrides={
                "hydro.data_mode": "authenticated_gauge",
                "hydro.source_locator": str(gauge_file),
                "hydro.hydrology_sha256": gauge_sha,
                "hydro.allow_authenticated_gauge": False,
            },
        )

    bad_sha = ("0" if gauge_sha[0] != "0" else "1") + gauge_sha[1:]
    with pytest.raises((ValueError, PipelineValidationError), match="sha256|mismatch"):
        evaluate_with_overrides(
            raw_config=cfg,
            overrides={
                "hydro.data_mode": "authenticated_gauge",
                "hydro.source_locator": str(gauge_file),
                "hydro.hydrology_sha256": bad_sha,
                "hydro.allow_authenticated_gauge": True,
            },
        )

    # Non-hydro scenarios pass through apply_hydro_resource_option and schema guard unchanged.
    non_hydro = {"project": {"name": "Wind Only", "capacity_mw": 50.0}}
    patched, assessment = apply_hydro_resource_with_assessment(non_hydro)
    assert patched == non_hydro
    assert assessment is None
    assert apply_hydro_resource_option(non_hydro) == non_hydro
    validate_hydro_block_for_schema_guard(non_hydro)
    validate_config_for_v14(cfg, str(NEPAL_SCENARIO), ["cashflow", "debt"])


@pytest.mark.parametrize(
    ("mutator", "expected_pattern"),
    [
        (lambda c: c.__setitem__("hydro", "not-a-mapping"), "must be a mapping"),
        (
            lambda c: (c.pop("hydro", None), c.__setitem__("generation_tech", "hydro")),
            "requires a non-empty 'hydro'",
        ),
        (
            lambda c: c["hydro"].__setitem__("gross_head_m", -5.0),
            "gross_head_m",
        ),
        (
            lambda c: c["hydro"].__setitem__("min_turbine_flow_m3s", 99.0),
            "min_turbine_flow_m3s",
        ),
        (
            lambda c: c["hydro"].__setitem__("unknown_extra_key", 1),
            "Extra inputs are not permitted",
        ),
        (
            lambda c: c["hydro"].__setitem__("tech_key", "   "),
            "tech_key",
        ),
        (
            lambda c: c["hydro"].__setitem__("tolerance_pct", True),
            "tolerance_pct",
        ),
        (
            lambda c: c["hydro"].__setitem__("tolerance_pct", -0.1),
            "tolerance_pct",
        ),
        (
            lambda c: c["hydro"].__setitem__("tolerance_pct", math.nan),
            "tolerance_pct",
        ),
    ],
)
def test_hostile_hydro_configs_fail_loudly(mutator: Any, expected_pattern: str) -> None:
    """Hostile/invalid hydro schemas raise actionable errors in parser, gateway, and schema guard."""
    cfg = _load_nepal_scenario()
    mutator(cfg)

    with pytest.raises(ValueError, match=expected_pattern):
        parse_hydro_config(cfg)

    with pytest.raises(ConfigValidationError, match="hydro"):
        validate_config_for_v14(cfg, "<hostile-hydro>", ["cashflow", "debt"])

    with pytest.raises((ValueError, PipelineValidationError)):
        evaluate_with_overrides(raw_config=cfg)


def test_parse_hydro_config_rejects_non_mapping_root_and_accepts_tolerance() -> None:
    """Parser fails on non-mapping roots and accepts finite non-negative tolerance_pct."""
    with pytest.raises(ValueError, match="must be a mapping"):
        parse_hydro_config(["bad"])  # type: ignore[arg-type]

    cfg = _load_nepal_scenario()
    cfg["hydro"]["tolerance_pct"] = None
    assert HydroConfig.model_validate(cfg["hydro"]).tolerance_pct is None
    cfg["hydro"]["tolerance_pct"] = 0.25
    parsed = HydroConfig.model_validate(cfg["hydro"])
    assert parsed.tolerance_pct == 0.25
    assert parse_hydro_config(cfg) == parsed

    # Coupled CF overrides without hydro.* honor explicit CF sweep; hydro.* overrides stay hydro-driven.
    assert (
        with_hydro_cf_override_precedence(cfg, {"hydro": {"gross_head_m": 130.0}})
        == cfg
    )
    coupled_res = evaluate_with_overrides(
        raw_config=cfg,
        overrides={
            "project.capacity_factor": 0.50,
            "generation.technologies.hydro.capacity_factor": 0.50,
        },
        return_full_result=True,
    )
    assert (
        coupled_res["kpis"]["total_cfads_usd"]
        < evaluate_with_overrides(raw_config=cfg, return_full_result=True)["kpis"][
            "total_cfads_usd"
        ]
    )
