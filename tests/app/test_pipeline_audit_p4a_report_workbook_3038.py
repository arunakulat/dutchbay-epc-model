"""Regression tests for Wave P4a (#3038): fixed-debt stress surface, DBPL layout/Page 1, Risk Register FX direction, and workbook MC/Cashflow formatting."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
import pymupdf

from analytics.aep_reconciliation import build_yield_reconciliation_record
from analytics.capital_risk_layer_v14 import (
    _risk_config_from_scenario,
    build_capital_risk_report_from_mc_result,
)
from analytics.contracts_v14 import MonteCarloResult
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import (
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    build_executive_workbook,
    emit_executive_workbook_from_pipeline,
)
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_identity import UNIT_EXCEL_NUMBER_FORMATS
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.dbpl.print_core import dbpl_stylesheet, render_dbpl_pdf
from app.reports.lender_report_emit import (
    DbplFurniture,
    emit_lender_report_from_pipeline,
    to_dbpl_print_html,
)
from app.reports.renderer import render_report_html
from app.reports.report_config import load_report_config
from app.reports.report_model import build_report_context
from app.reports.report_orchestration import compute_report_sensitivity
from app.reports.risk_register import resolve_risk_register, risk_facts
from app.reports.what_if_lender_risk_section import (
    WhatIfLenderRiskSettings,
    build_what_if_lender_risk_section,
)
from tests.app.test_report_model import GENERATED_AT, _case

ROOT = Path(__file__).resolve().parents[2]


def _sample_mc_with_fixed_debt(
    *, status: str = "ok", iterations: int = 40
) -> MonteCarloResult:
    rng = np.random.default_rng(11)
    n = iterations
    fixed: dict[str, Any]
    if status == "ok":
        fixed = {
            "status": "ok",
            "basis": "dscr_by_year",
            "covenant": 1.30,
            "breach_probability": 0.125,
            "n": n,
            "requested_trial_count": n,
            "effective_trial_count": n,
            "complete_coverage_count": n,
            "breach_denominator_count": n,
            "percentile_direction": "raw",
            "min_dscr_p10": 1.18,
            "min_dscr_p50": 1.34,
            "min_dscr_p90": 1.52,
            "min_dscr_min": 1.05,
            "min_dscr_max": 1.68,
            "tax_basis": "actual_trial_tax",
            "financing_basis": "committed_base_schedule",
        }
    else:
        fixed = {
            "status": "unavailable",
            "reason": "incomplete_coverage",
            "effective_trial_count": n,
            "complete_coverage_count": 32,
            "breach_denominator_count": 32,
        }
    return MonteCarloResult(
        scenario_name="P4a Fixed Stress Check",
        iterations=n,
        failed_iterations=0,
        trials={
            "dscr_min": rng.uniform(1.05, 1.65, size=n).tolist(),
            "project_irr": rng.normal(0.085, 0.012, size=n).tolist(),
            "equity_irr": rng.normal(0.095, 0.018, size=n).tolist(),
            "project_npv": rng.normal(1_200_000.0, 400_000.0, size=n).tolist(),
            "equity_npv": rng.normal(600_000.0, 300_000.0, size=n).tolist(),
            "llcr": rng.uniform(1.30, 1.75, size=n).tolist(),
            "plcr": rng.uniform(1.40, 1.95, size=n).tolist(),
        },
        metadata={
            "sampler": "lhs",
            "correlation_enabled": False,
            "seed": 11,
            "toy_fallback_count": 0,
            "fixed_debt_stress": fixed,
            "trial_population": {
                "requested_count": n,
                "effective_count": n,
                "toy_count": 0,
            },
        },
    )


def _stub_sensitivity(scenario: Any, *, profile: Any) -> Any:
    return compute_report_sensitivity(
        scenario,
        profile=profile,
        tornado_computer=lambda _s: None,
        morris_computer=lambda _s, *, n_trajectories: None,
        pawn_computer=lambda _s, *, n, s: None,
    )


def test_p4a_fixed_debt_stress_renders_in_capital_risk_and_casper(
    tmp_path: Path,
) -> None:
    """When fixed_debt_stress.status == 'ok', both Capital Risk and CASPER render its table."""
    scen_path = ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
    cfg = evaluated_scenario_config(load_scenario_config(str(scen_path)))
    run = run_v14_pipeline(config=cfg)
    mc_ok = _sample_mc_with_fixed_debt(status="ok")
    risk_cfg = _risk_config_from_scenario(str(scen_path))
    cap_risk = build_capital_risk_report_from_mc_result(
        mc_ok,
        tmp_path / "cap_ok",
        risk_config=risk_cfg,
    )
    kpis = {
        k: v
        for k, v in run["kpis"].items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    ctx_ok = build_report_context(
        _case(kpis, run_manifest={"config_sha256": config_sha256(cfg)}),
        generated_at=GENERATED_AT,
        capital_risk=cap_risk,
    )
    html_ok = render_report_html(ctx_ok)
    assert "Committed fixed-debt stress" in html_ok
    assert "12.50%" in html_ok
    assert "1.18x / 1.34x / 1.52x" in html_ok
    assert "1.05x / 1.68x" in html_ok
    assert "40 / 40" in html_ok
    assert "actual_trial_tax" in html_ok
    assert "committed_base_schedule" in html_ok

    # Unavailable status keeps warning-only disclosure and omits the metrics table.
    mc_unavail = _sample_mc_with_fixed_debt(status="unavailable")
    cap_unavail = build_capital_risk_report_from_mc_result(
        mc_unavail,
        tmp_path / "cap_unavail",
        risk_config=risk_cfg,
    )
    ctx_unavail = build_report_context(
        _case(kpis, run_manifest={"config_sha256": config_sha256(cfg)}),
        generated_at=GENERATED_AT,
        capital_risk=cap_unavail,
    )
    html_unavail = render_report_html(ctx_unavail)
    assert "Fixed-debt stress unavailable:" in html_unavail
    assert "Committed fixed-debt stress" not in html_unavail

    # End-to-end CASPER section in DBPL PDF also surfaces fixed_debt_stress.
    mc_casper = _sample_mc_with_fixed_debt(status="ok", iterations=1000)
    case_res = {
        "kpis": kpis,
        "debt_result": run["debt_result"],
        "annual_rows": run.get("annual_rows", []),
        "equity_distribution": run.get("equity_distribution", {}),
        "run_manifest": {"config_sha256": config_sha256(cfg)},
    }
    out = emit_lender_report_from_pipeline(
        case_res,
        scen_path,
        tmp_path / "out" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        sensitivity_computer=_stub_sensitivity,
        what_if_lender_risk=WhatIfLenderRiskSettings(enabled=True, what_if_dir=None),
        what_if_lender_risk_builder=lambda p, sc, st, **kw: build_what_if_lender_risk_section(
            p, sc, st, mc_result=mc_casper
        ),
    )
    assert out.pdf_path is not None
    with pymupdf.open(out.pdf_path) as doc:
        pdf_text = "\n".join(page.get_text() for page in doc)
    assert "Committed fixed-debt stress" in pdf_text
    assert "12.50%" in pdf_text
    assert "1.18x / 1.34x / 1.52x" in pdf_text
    assert "1000 / 1000" in pdf_text


def test_p4a_dbpl_yield_reconciliation_no_right_clipping(tmp_path: Path) -> None:
    """DBPL stylesheet carries fixed-layout wrapping so Yield reconciliation never clips."""
    sheet = dbpl_stylesheet()
    assert "table.dbpl.yield-reconciliation-table" in sheet
    assert "word-break: break-all" in sheet
    assert "@bottom-center" in sheet

    summary = tmp_path / "scenarios" / "aep_summary_dutchbay_iea_10mw.json"
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text(
        json.dumps(
            {"net_site_aep_gwh": 350.4, "exceedance": {"net_aep_p90_1yr_gwh": 300.0}}
        ),
        encoding="utf-8",
    )
    record = build_yield_reconciliation_record(
        {
            "project": {"capacity_mw": 100.0, "capacity_factor": 0.4},
            "expected_results": {"net_aep_p50_gwh": 351.0, "net_aep_p90_gwh": 301.5},
            "resource": {"aep_summary_path": str(summary)},
        },
        gate_applied=True,
        repo_root=tmp_path,
    )
    ctx = build_report_context(
        _case({"project_irr": 0.11, "equity_irr": 0.14, "min_dscr": 1.35}),
        generated_at=GENERATED_AT,
        run_result={"yield_reconciliation": record},
    )
    furniture = DbplFurniture(
        document_id="DBAY-YR-3038",
        version="v1",
        issue_date="2026-12-29",
        status="Draft",
        banner="Internal | No lender reliance (#1110, v15.6.1)",
        title="Lender Information Memorandum",
        caveat=EXECUTIVE_WORKBOOK_F5_CAVEAT,
        control=(("Document ID", "DBAY-YR-3038"),),
        revisions=({"rev": "P01", "date": "2026-12-29", "status": "Draft"},),
    )
    printed = to_dbpl_print_html(render_report_html(ctx), furniture)
    pdf_bytes = render_dbpl_pdf(printed).pdf
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        yr_pages = [p for p in doc if "350.40" in p.get_text()]
        assert len(yr_pages) == 1
        page = yr_pages[0]
        full_text = "\n".join(p.get_text() for p in doc)
        assert "Yield reconciliation" in full_text
        text = page.get_text()
        for expected in ("350.40", "351.00", "300.00", "301.50", "+0.50%"):
            assert expected in text
        right_edge = page.rect.width - 18 * 72 / 25.4
        for heading in ("Deviation", "Within tolerance"):
            rects = page.search_for(heading)
            assert rects, f"Missing header text: {heading}"
            assert all(r.x1 <= right_edge + 1 for r in rects)


def test_p4a_page1_single_control_hold_no_cover_spill_and_capex_spacing(
    tmp_path: Path,
) -> None:
    """Page 1 suppresses doubled control caveat & cover spill; CAPEX badge keeps a space."""
    scen_path = ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
    cfg = evaluated_scenario_config(load_scenario_config(str(scen_path)))
    run = run_v14_pipeline(config=cfg)
    case_res = {
        "kpis": run["kpis"],
        "debt_result": run["debt_result"],
        "annual_rows": run.get("annual_rows", []),
        "equity_distribution": run.get("equity_distribution", {}),
        "run_manifest": {"config_sha256": config_sha256(cfg)},
    }
    out = emit_lender_report_from_pipeline(
        case_res,
        scen_path,
        tmp_path / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        sensitivity_computer=_stub_sensitivity,
        what_if_lender_risk=WhatIfLenderRiskSettings(enabled=False),
    )
    html = out.html_path.read_text(encoding="utf-8")
    assert '/kW <span class="badge' in html
    assert '/kW<span class="badge' not in html

    assert out.pdf_path is not None
    with pymupdf.open(out.pdf_path) as doc:
        p1_text = doc[0].get_text()
        p2_head = doc[1].get_text()[:250]
        full_text = "\n".join(page.get_text() for page in doc)
    # 0. Document control does not repeat headline caveat; orphaned screen cover is stripped.
    assert "0. Document control" in p1_text
    assert "Utility-Scale Wind" not in p1_text
    assert "Scenario variant:" not in p1_text
    assert not p2_head.lstrip().startswith("Non-reliance notice:")
    assert "/kW Within band" in full_text
    assert "/kWWithin band" not in full_text


def test_p4a_risk_register_fx_direction_respects_sign() -> None:
    """Revenue / FX prose reflects positive, negative, zero, and missing fx.annual_depr."""
    cfg = load_report_config()
    assert cfg.risk_register_wording is not None
    base_scenario: dict[str, Any] = {
        "tariff": {"lkr_per_kwh": 22.0},
        "fx": {"annual_depr": 0.03},
    }
    debt = {"principal_by_tranche": {"usd": 10.0}, "balloon_pct": 0.0}

    depr_facts = risk_facts(base_scenario, debt)
    assert depr_facts.fx_direction == "depreciation"
    depr_reg = resolve_risk_register(
        cfg.risk_register, cfg.risk_register_wording, base_scenario, debt
    )
    depr_text = next(r.risk for r in depr_reg.items if r.category == "Revenue / FX")
    assert "LKR depreciation erodes" in depr_text

    appr_scenario = {**base_scenario, "fx": {"annual_depr": -0.02}}
    appr_facts = risk_facts(appr_scenario, debt)
    assert appr_facts.fx_direction == "appreciation"
    appr_reg = resolve_risk_register(
        cfg.risk_register, cfg.risk_register_wording, appr_scenario, debt
    )
    appr_text = next(r.risk for r in appr_reg.items if r.category == "Revenue / FX")
    assert "LKR appreciation" in appr_text
    assert "LKR depreciation erodes" not in appr_text

    flat_scenario = {**base_scenario, "fx": {"annual_depr": 0.0}}
    flat_facts = risk_facts(flat_scenario, debt)
    assert flat_facts.fx_direction == "flat"
    flat_reg = resolve_risk_register(
        cfg.risk_register, cfg.risk_register_wording, flat_scenario, debt
    )
    flat_text = next(r.risk for r in flat_reg.items if r.category == "Revenue / FX")
    assert "exchange rate flat" in flat_text
    assert "LKR depreciation erodes" not in flat_text

    for bad_fx in (
        {},
        {"fx": "invalid"},
        {"fx": {"annual_depr": True}},
        {"fx": {"annual_depr": float("nan")}},
    ):
        unk_scenario = {"tariff": {"lkr_per_kwh": 22.0}, **bad_fx}
        unk_facts = risk_facts(unk_scenario, debt)
        assert unk_facts.fx_direction == "unknown"


def test_p4a_executive_workbook_mc_formats_and_cashflow_ao_zero(
    tmp_path: Path,
) -> None:
    """MC_Risk, MC_Population, and inactive Cashflow senior_fee_deferred_usd receive canonical formats."""
    import pandas as pd

    mc = _sample_mc_with_fixed_debt(status="ok")
    annual_none = [
        {"year": 1, "cfads_usd": 5_000_000.0, "senior_fee_deferred_usd": None},
        {"year": 2, "cfads_usd": 5_100_000.0, "senior_fee_deferred_usd": None},
    ]
    out_none = emit_executive_workbook_from_pipeline(
        {
            "kpis": {
                "project_irr": 0.11,
                "equity_irr": 0.14,
                "project_npv": 1_000_000.0,
                "equity_npv": 800_000.0,
                "min_dscr": 1.35,
                "llcr": 1.50,
                "plcr": 1.70,
                "max_debt_usd": 50_000_000.0,
                "total_idc_usd": 2_000_000.0,
            },
            "debt_result": {"dscr_threshold": 1.30},
            "debt_covenants": {"dscr_threshold": 1.30},
            "annual_rows": annual_none,
        },
        tmp_path / "wb_mc.xlsx",
        mc_result=mc,
        mc_dscr_floor=1.30,
    )
    wb = openpyxl.load_workbook(out_none)

    # Cashflow!senior_fee_deferred_usd turns uniformly None into $0 with USD format.
    cf_ws = wb["Cashflow"]
    cf_headers = {cf_ws.cell(1, c).value: c for c in range(1, cf_ws.max_column + 1)}
    ao_col = cf_headers["senior_fee_deferred_usd"]
    for row_idx in range(2, cf_ws.max_row + 1):
        assert cf_ws.cell(row_idx, ao_col).value == 0.0
        assert (
            cf_ws.cell(row_idx, ao_col).number_format
            == UNIT_EXCEL_NUMBER_FORMATS["usd"]
        )

    # MC_Risk applies multiple/pct/usd/count formats per metric & column.
    mc_ws = wb["MC_Risk"]
    mc_headers = {mc_ws.cell(4, c).value: c for c in range(1, mc_ws.max_column + 1)}
    by_metric = {
        mc_ws.cell(r, mc_headers["metric"]).value: r
        for r in range(5, mc_ws.max_row + 1)
    }
    assert (
        mc_ws.cell(by_metric["DSCR (min)"], mc_headers["P50"]).number_format
        == UNIT_EXCEL_NUMBER_FORMATS["multiple"]
    )
    assert (
        mc_ws.cell(by_metric["Project IRR"], mc_headers["P50"]).number_format
        == UNIT_EXCEL_NUMBER_FORMATS["pct"]
    )
    assert (
        mc_ws.cell(by_metric["Project NPV"], mc_headers["mean"]).number_format
        == UNIT_EXCEL_NUMBER_FORMATS["usd"]
    )
    assert (
        mc_ws.cell(by_metric["Prob(DSCR < 1.30)"], mc_headers["mean"]).number_format
        == UNIT_EXCEL_NUMBER_FORMATS["pct"]
    )
    assert (
        mc_ws.cell(by_metric["DSCR (min)"], mc_headers["defined_trials"]).number_format
        == UNIT_EXCEL_NUMBER_FORMATS["count"]
    )

    # MC_Population applies count / pct / multiple formats on finite numeric Value cells only.
    pop_ws = wb["MC_Population"]
    pop_rows = {
        pop_ws.cell(r, 2).value: pop_ws.cell(r, 3) for r in range(5, pop_ws.max_row + 1)
    }
    assert (
        pop_rows["trial_population.effective_count"].number_format
        == UNIT_EXCEL_NUMBER_FORMATS["count"]
    )
    assert (
        pop_rows["fixed_debt_stress.breach_probability"].number_format
        == UNIT_EXCEL_NUMBER_FORMATS["pct"]
    )
    assert (
        pop_rows["fixed_debt_stress.min_dscr_p50"].number_format
        == UNIT_EXCEL_NUMBER_FORMATS["multiple"]
    )
    wb.close()

    # Absent MC sentinel "=not run" must remain unformatted literal string.
    out_not_run = build_executive_workbook(
        pd.DataFrame([("min_dscr", 1.3)], columns=["Metric", "Value"]),
        pd.DataFrame(annual_none),
        pd.DataFrame([{"period": 0, "debt_service_total": 1.0}]),
        pd.DataFrame([("min_dscr", 1.3)], columns=["Metric", "Value"]),
        pd.DataFrame([{"min_dscr": 1.3}]),
        tmp_path / "wb_absent.xlsx",
        mc_not_run_reason="=not run",
    )
    wb_absent = openpyxl.load_workbook(out_not_run)
    assert wb_absent["MC_Risk"]["B5"].value == "=not run"
    assert wb_absent["MC_Risk"]["B5"].data_type == "s"
    wb_absent.close()

    # Active balloon fee deferral preserves None in ungoverned periods alongside numeric balance.
    out_active = emit_executive_workbook_from_pipeline(
        {
            "kpis": {"min_dscr": 1.35},
            "debt_result": {},
            "debt_covenants": {},
            "annual_rows": [
                {"year": 1, "cfads_usd": 5_000_000.0, "senior_fee_deferred_usd": None},
                {
                    "year": 2,
                    "cfads_usd": 5_100_000.0,
                    "senior_fee_deferred_usd": 25_000.0,
                },
            ],
        },
        tmp_path / "wb_active.xlsx",
    )
    wb_active = openpyxl.load_workbook(out_active)
    act_cf = wb_active["Cashflow"]
    act_headers = {act_cf.cell(1, c).value: c for c in range(1, act_cf.max_column + 1)}
    act_col = act_headers["senior_fee_deferred_usd"]
    assert act_cf.cell(2, act_col).value is None
    assert act_cf.cell(3, act_col).value == 25_000.0
    assert act_cf.cell(3, act_col).number_format == UNIT_EXCEL_NUMBER_FORMATS["usd"]
    wb_active.close()


def test_p4a_mc_format_helpers_handle_degenerate_sheets() -> None:
    """MC formatter helpers safely ignore short sheets, wrong headers, and non-string keys."""
    from analytics.executive_workbook import (
        _apply_mc_population_formats,
        _apply_mc_risk_formats,
        _mc_population_field_format,
        _mc_risk_stat_format,
    )

    assert _mc_risk_stat_format(123) is None
    assert _mc_risk_stat_format("max_debt_usd") == UNIT_EXCEL_NUMBER_FORMATS["usd"]
    assert _mc_population_field_format(None) is None

    wb = openpyxl.Workbook()
    ws_short = wb.active
    assert ws_short is not None
    ws_short.cell(1, 1, "only_banner")
    _apply_mc_risk_formats(ws_short)
    _apply_mc_population_formats(ws_short)

    ws_bad_pop = wb.create_sheet("bad_pop")
    ws_bad_pop.cell(4, 1, "Section")
    ws_bad_pop.cell(4, 2, "WrongCol")
    ws_bad_pop.cell(4, 3, "Value")
    ws_bad_pop.cell(5, 2, "foo")
    ws_bad_pop.cell(5, 3, 1.0)
    _apply_mc_population_formats(ws_bad_pop)
    assert ws_bad_pop.cell(5, 3).number_format == "General"
    wb.close()
