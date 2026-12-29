"""Regression & TEST-01 completeness checks for Wave P4c (#3040)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from analytics.storage_dispatch import evaluate_chronological_dispatch
from analytics.what_if_cases import load_what_if_case, run_what_if_case
from app.reports.cost_storage_section import (
    CostStorageBlock,
    CostStorageSettings,
    build_cost_storage_section,
)
from app.reports.report_model import build_report_context
from app.reports.report_orchestration import report_case_from_pipeline_result
from app.reports.what_if_lender_risk_section import (
    WhatIfLenderRiskBlock,
    WhatIfLenderRiskSettings,
    build_what_if_lender_risk_section,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_PATH = REPO_ROOT / "scenarios" / "dutchbay_wind_bess_2026.yaml"
WHAT_IF_TARIFF = (
    REPO_ROOT
    / "scenarios"
    / "what_if"
    / "dutchbay_wind_bess_2026_tariff_reference.yaml"
)
WHAT_IF_CONN = (
    REPO_ROOT
    / "scenarios"
    / "what_if"
    / "dutchbay_wind_bess_2026_developer_funded_connection.yaml"
)


def _strip_p4c_diagnostics(cfg: dict[str, Any]) -> dict[str, Any]:
    stripped = copy.deepcopy(cfg)
    stripped.pop("bess_economics", None)
    stripped.pop("epc", None)
    stripped.pop("chronological_dispatch", None)
    stripped.get("resource", {}).pop("wind_rose", None)
    stripped["generation"]["technologies"]["bess_1"]["revenue"].pop(
        "opex_usd_per_year", None
    )
    return stripped


def test_p4c_additions_are_100pct_kpi_neutral_vs_aa3b3588_canon() -> None:
    """TEST-01 invariance & pinned oracle: diagnostic blocks leave all KPIs bit-identical."""
    cfg = load_scenario_config(SCENARIO_PATH)
    res = run_v14_pipeline(config=copy.deepcopy(cfg), validation_mode="strict")
    stripped_res = run_v14_pipeline(
        config=_strip_p4c_diagnostics(cfg), validation_mode="strict"
    )
    assert res["kpis"] == stripped_res["kpis"]

    # Responsiveness/pinned check against aa3b3588 baseline headlines.
    kpis = res["kpis"]
    assert float(kpis["project_irr"]) == pytest.approx(0.0675627680036326, abs=1e-12)
    assert float(kpis["equity_irr"]) == pytest.approx(0.04593883910652807, abs=1e-12)
    assert float(kpis["project_npv"]) == pytest.approx(-46616898.70492544, abs=1e-6)
    assert float(kpis["equity_npv"]) == pytest.approx(-67644424.87930807, abs=1e-6)
    assert float(kpis["min_dscr"]) == pytest.approx(1.3, abs=1e-12)
    assert float(kpis["avg_dscr"]) == pytest.approx(1.4728357257566134, abs=1e-12)
    assert float(kpis["llcr"]) == pytest.approx(1.9160235279153912, abs=1e-12)
    assert float(kpis["plcr"]) == pytest.approx(2.077572213543309, abs=1e-12)
    assert float(kpis["max_debt_usd"]) == pytest.approx(73183078.78939201, abs=1e-6)
    assert float(kpis["total_cfads_usd"]) == pytest.approx(376106140.9730662, abs=1e-6)


def test_wind_rose_renders_16_sectors_and_polar_image_in_report_context() -> None:
    """resource.wind_rose populates 16 Met-Mast-617725 sectors and polar plot URI."""
    cfg = load_scenario_config(SCENARIO_PATH)
    res = run_v14_pipeline(config=copy.deepcopy(cfg), validation_mode="strict")
    rc = report_case_from_pipeline_result(
        res,
        scenario_config=cfg,
        scenario_variant="dutchbay_wind_bess_2026",
        generated_at="2026-12-29T00:00:00Z",
    )
    ctx = build_report_context(
        rc.case_result,
        generated_at="2026-12-29T00:00:00Z",
        scenario_config=cfg,
        debt_result=res["debt_result"],
        annual_rows=res["annual_rows"],
    )
    assert ctx.per_tech_chapters is not None
    wind_chapter = next(
        c for c in ctx.per_tech_chapters.chapters if c.technology == "wind"
    )
    assert len(wind_chapter.wind_rose) == 16
    assert wind_chapter.prevailing_sector_deg == pytest.approx(225.0)
    assert sum(row.frequency for row in wind_chapter.wind_rose) == pytest.approx(
        1.0, abs=1e-6
    )
    assert wind_chapter.wind_rose_polar_img is not None
    assert wind_chapter.wind_rose_polar_img.startswith("data:image/png;base64,")


def test_cost_storage_parts_not_run_cleared_and_lcos_opex_attributed() -> None:
    """bess_economics, epc, chronological_dispatch, and bess_1 OPEX populate cleanly."""
    cfg = load_scenario_config(SCENARIO_PATH)
    res = run_v14_pipeline(config=copy.deepcopy(cfg), validation_mode="strict")

    ledger = evaluate_chronological_dispatch(cfg)
    assert ledger is not None
    assert len(ledger.steps) == 24
    assert sum(s.unmet_charge_mwh + s.unmet_discharge_mwh for s in ledger.steps) == 0.0
    assert ledger.steps[-1].soc_end_mwh == pytest.approx(100.0, abs=1e-6)

    # Bypass heavy 1000-trial MC with a fast deterministic stub to isolate section wiring.
    class _FakeMc:
        n_samples = 1000
        seed = 42
        sigma_pct = 12.0
        base_capex_usd = float(cfg["capex"]["usd_total"])
        capex_usd = {"p10": 160e6, "p50": 180e6, "p90": 200e6}
        project_irr = {"p10": 0.05, "p50": 0.067, "p90": 0.08}
        equity_irr = {"p10": 0.02, "p50": 0.046, "p90": 0.07}
        project_npv_usd = {"p10": -60e6, "p50": -46e6, "p90": -30e6}
        min_dscr = {"p10": 1.3, "p50": 1.3, "p90": 1.3}

    cs = build_cost_storage_section(
        SCENARIO_PATH,
        cfg,
        res,
        CostStorageSettings(enabled=True, capex_mc_trials=1000, capex_mc_seed=42),
        capex_mc=lambda *_args, **_kwargs: _FakeMc(),
        pipeline=lambda config: run_v14_pipeline(config=config),
    )
    assert isinstance(cs, CostStorageBlock)
    assert cs.parts_not_run == []
    assert cs.dispatch is not None
    assert cs.dispatch.hours == 24
    assert cs.dispatch.unmet_mwh == 0.0
    assert cs.epc_margin is not None
    assert cs.epc_margin.contract_value == pytest.approx(179555200.0)
    assert cs.epc_margin.total_cost == pytest.approx(166254815.0)
    assert cs.bess_economics
    assert cs.bess_economics[0].landed_capex_usd == pytest.approx(28148000.0)
    assert cs.lcos
    assert cs.lcos[0].technology == "bess_1"
    assert not any("opex not attributed" in note for note in cs.lcos[0].notes)


def test_what_if_cases_for_dutchbay_wind_bess_2026_run_cleanly() -> None:
    """Dedicated tariff_reference and developer_funded_connection what-if cases clear parts_not_run."""
    cfg = load_scenario_config(SCENARIO_PATH)
    tariff_case = load_what_if_case(WHAT_IF_TARIFF, repo_root=REPO_ROOT)
    conn_case = load_what_if_case(WHAT_IF_CONN, repo_root=REPO_ROOT)

    tariff_out = run_what_if_case(tariff_case, base_config=copy.deepcopy(cfg))
    assert not tariff_out["refused"]
    assert len(tariff_out["variants"]) == 1
    assert float(tariff_out["variants"][0]["kpis"]["project_irr"]) > 0.0675627680036326

    conn_out = run_what_if_case(conn_case, base_config=copy.deepcopy(cfg))
    assert not conn_out["refused"]
    assert len(conn_out["variants"]) == 3
    irrs = [float(v["kpis"]["project_irr"]) for v in conn_out["variants"]]
    assert irrs[0] == pytest.approx(0.0675627680036326, abs=1e-12)
    assert irrs[0] > irrs[1] > irrs[2]

    # Also verify WhatIfLenderRisk discovery binds both dedicated cases cleanly.
    raw = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
    base_res = run_v14_pipeline(config=copy.deepcopy(cfg), validation_mode="strict")

    class _FakeMcRes:
        iterations = 1000
        scenario_name = "DutchBay Wind + BESS"
        metadata = {"sampler": "lhs", "seed": 42, "correlation_enabled": True}

        @staticmethod
        def to_dataframe() -> Any:
            import pandas as pd

            return pd.DataFrame(
                {
                    "project_irr": [0.067] * 1000,
                    "equity_irr": [0.045] * 1000,
                    "project_npv": [-46e6] * 1000,
                    "min_dscr": [1.3] * 1000,
                }
            )

    block = build_what_if_lender_risk_section(
        SCENARIO_PATH,
        raw,
        WhatIfLenderRiskSettings(enabled=True, mc_trials=1000, mc_seed=42),
        mc_result=_FakeMcRes(),  # type: ignore[arg-type]
        what_if_runner=lambda _cfg: base_res,
    )
    assert isinstance(block, WhatIfLenderRiskBlock)
    ids = {c.case_id for c in block.what_if_cases}
    assert {
        "dutchbay_wind_bess_2026_tariff_reference",
        "dutchbay_wind_bess_2026_developer_funded_connection",
        "every_scenario_grid_connection_delay",
    } <= ids
    assert not any("tariff_reference" in item for item in block.parts_not_run)
    assert not any(
        "developer_funded_connection" in item for item in block.parts_not_run
    )
