"""Regression suite for honest None sentinels in KPI metrics (#2914, D-09).

Verifies that ``analytics.core.metrics.calculate_scenario_kpis`` never substitutes
``dscr_mean`` for missing/invalid ``llcr``/``plcr``, never substitutes ``0.0`` for
absent-waterfall ``equity_irr`` or uncomputed/failed ``project_npv``/``npv``,
preserves genuine ``0.0`` computed values, keeps all four canonical reference
vectors within cross-platform numeric parity with exact key counts (including
the 43-key primary lender KPI schema), and keeps downstream API, report,
workbook, and analytics consumers ``None``-safe without ``TypeError``.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from analytics.casper.casper_payload import build_casper_payload
from analytics.contracts_v14 import ScenarioResult
from analytics.core.metrics import (
    KPI_NOT_COMPUTED,
    KPI_UNDEFINED,
    calculate_scenario_kpis,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.executive_workbook import frames_from_pipeline_result
from analytics.fx_sensitivity_real import FXSensitivityAnalyzer
from analytics.pipeline_v14_enhanced import _update_kpis_with_equity_distribution
from api.pipeline_api import _extract_kpis
from app.api.responses import CaseResult
from app.reports.report_model import (
    _build_verdict,
    fmt_ratio_pct,
    fmt_usd,
    fmt_x,
    load_report_config,
)
from finance.irr import project_npv_from_cfads

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_JSON = REPO_ROOT / "docs" / "finance" / "f5_exit_evidence_1893.json"
_DRATE = 0.10


# ---------------------------------------------------------------------------
# Producer contracts: analytics.core.metrics
# ---------------------------------------------------------------------------
def test_unlevered_or_missing_debt_coverage_emits_none_not_dscr_mean() -> None:
    # No debt_result (unlevered): llcr/plcr must be None, never dscr_mean.
    unlevered = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[250.0] * 6,
        debt_result=None,
    )
    assert unlevered["llcr"] is None
    assert unlevered["plcr"] is None
    assert unlevered["kpi_statuses"]["llcr"] == KPI_NOT_COMPUTED
    assert unlevered["kpi_statuses"]["plcr"] == KPI_NOT_COMPUTED

    # debt_result with DSCR series present but missing llcr/plcr keys:
    # must NOT substitute undiscounted dscr_mean (1.50).
    missing_cov = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[250.0] * 6,
        debt_result={"dscr_series": [1.4, 1.6]},
    )
    assert missing_cov["dscr_mean"] == pytest.approx(1.5)
    assert missing_cov["llcr"] is None
    assert missing_cov["plcr"] is None
    assert missing_cov["kpi_statuses"]["llcr"] == KPI_NOT_COMPUTED
    assert missing_cov["kpi_statuses"]["plcr"] == KPI_NOT_COMPUTED


@pytest.mark.parametrize(
    "bad_value", ["bad", object(), True, float("nan"), float("inf"), 10**400]
)
def test_invalid_debt_coverage_emits_none_with_undefined_status(bad_value: Any) -> None:
    result = calculate_scenario_kpis(
        discount_rate=_DRATE,
        debt_result={"dscr_series": [1.4, 1.6], "llcr": bad_value, "plcr": bad_value},
    )
    assert result["llcr"] is None
    assert result["plcr"] is None
    assert result["kpi_statuses"]["llcr"] == KPI_UNDEFINED
    assert result["kpi_statuses"]["plcr"] == KPI_UNDEFINED


def test_overflow_valuation_npv_emits_none_with_undefined_status() -> None:
    result = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        valuation={"npv": 10**400},
        debt_result={"dscr_series": [1.4], "llcr": 1.3, "plcr": 1.5},
    )
    assert result["project_npv"] is None
    assert result["npv"] is None
    assert result["kpi_statuses"]["project_npv"] == KPI_UNDEFINED


def test_explicit_zero_debt_coverage_is_preserved() -> None:
    result = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[250.0] * 6,
        debt_result={"dscr_series": [0.0], "llcr": 0.0, "plcr": 0.0},
    )
    assert result["llcr"] == 0.0
    assert result["plcr"] == 0.0
    assert "llcr" not in result["kpi_statuses"]
    assert "plcr" not in result["kpi_statuses"]


def test_absent_waterfall_equity_irr_emits_none_not_zero() -> None:
    result = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[300.0] * 6,
        debt_result={"dscr_series": [1.4], "llcr": 1.3, "plcr": 1.5},
    )
    assert result["equity_irr"] is None
    assert result["kpi_statuses"] == {"equity_irr": KPI_NOT_COMPUTED}

    # Pipeline helper clears equity_irr from kpi_statuses (dropping empty dict)
    # when the waterfall succeeds, keeping the exact canonical key set.
    _update_kpis_with_equity_distribution(
        result,
        {"status": "computed", "equity_summary": {"equity_irr": 0.0}},
    )
    assert result["equity_irr"] == 0.0
    assert "kpi_statuses" not in result

    # Failed waterfall keeps equity_irr as None (never 0.0) and retains status.
    failed = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[300.0] * 6,
        debt_result={"dscr_series": [1.4], "llcr": 1.3, "plcr": 1.5},
    )
    _update_kpis_with_equity_distribution(failed, {"status": "failed"})
    assert failed["equity_irr"] is None
    assert failed["equity_distribution_status"] == "failed"
    assert failed["kpi_statuses"] == {"equity_irr": KPI_NOT_COMPUTED}


@pytest.mark.parametrize("status", ["computed", "defaulted"])
@pytest.mark.parametrize("bad_irr", [None, float("nan"), float("inf"), True, 10**400])
def test_waterfall_undefined_equity_irr_sets_undefined_status(
    status: str, bad_irr: Any
) -> None:
    kpis = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[300.0] * 6,
        debt_result={"dscr_series": [1.4], "llcr": 1.3, "plcr": 1.5},
    )
    assert kpis["kpi_statuses"] == {"equity_irr": KPI_NOT_COMPUTED}

    perf = _update_kpis_with_equity_distribution(
        kpis,
        {"status": status, "equity_summary": {"equity_irr": bad_irr}},
    )
    assert perf is not None and perf.equity_irr is None
    assert kpis["equity_irr"] is None
    assert kpis["kpi_statuses"]["equity_irr"] == KPI_UNDEFINED

    # Even when caller starts with no kpi_statuses mapping, undefined is recorded.
    plain_kpis: dict[str, Any] = {"equity_irr": 0.0}
    _update_kpis_with_equity_distribution(
        plain_kpis,
        {"status": status, "equity_summary": {"equity_irr": bad_irr}},
    )
    assert plain_kpis["equity_irr"] is None
    assert plain_kpis["kpi_statuses"]["equity_irr"] == KPI_UNDEFINED


def test_missing_capex_or_failed_npv_emits_none_while_genuine_zero_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing CAPEX -> project_npv and npv are None (never 0.0).
    no_capex = calculate_scenario_kpis(
        discount_rate=_DRATE, cfads_series_usd=[300.0] * 6
    )
    assert no_capex["project_npv"] is None
    assert no_capex["npv"] is None
    assert no_capex["kpi_statuses"]["project_npv"] == KPI_NOT_COMPUTED

    # Genuine break-even computed NPV of 0.0 stays 0.0 and is NOT flagged missing.
    oracle_zero = project_npv_from_cfads(0.0, [10.0] * 10, 100.0, construction_years=0)
    assert oracle_zero == 0.0
    breakeven = calculate_scenario_kpis(
        discount_rate=0.0,
        config={"capex_total_usd": 100.0},
        cfads_series_usd=[10.0] * 10,
        debt_result={"dscr_series": [1.3], "llcr": 1.2, "plcr": 1.25},
    )
    assert breakeven["project_npv"] == 0.0
    assert breakeven["npv"] == 0.0
    assert "project_npv" not in breakeven["kpi_statuses"]

    # Valuation-supplied genuine 0.0 stays 0.0.
    val_zero = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 0.0},
        valuation={"npv": 0.0},
        debt_result={"dscr_series": [1.3], "llcr": 1.2, "plcr": 1.25},
    )
    assert val_zero["project_npv"] == 0.0
    assert val_zero["npv"] == 0.0
    assert "project_npv" not in val_zero["kpi_statuses"]

    # Calculation failure emits None with status "undefined" (never 0.0).
    import analytics.core.metrics as metrics_mod

    def _boom(*_args: Any, **_kwargs: Any) -> float:
        raise RuntimeError("npv failure")

    monkeypatch.setattr(metrics_mod, "project_npv_from_cfads", _boom)
    failed = calculate_scenario_kpis(
        discount_rate=_DRATE,
        config={"capex_total_usd": 1_000.0},
        cfads_series_usd=[300.0] * 6,
    )
    assert failed["project_npv"] is None
    assert failed["npv"] is None
    assert failed["kpi_statuses"]["project_npv"] == KPI_UNDEFINED


# ---------------------------------------------------------------------------
# Canonical reference invariance (exact KPI key counts & cross-platform parity)
# ---------------------------------------------------------------------------
_REFERENCE_METADATA_KEYS = frozenset(
    {"kpi_count", "kpi_vector_sha256", "scenario_path", "scenario_sha256"}
)


def test_canonical_references_keep_exact_key_count_and_numeric_parity() -> None:
    pack = json.loads(EVIDENCE_JSON.read_text(encoding="utf-8"))
    refs = pack["gate_1_baseline_canon_invariance"]["references"]

    for label, entry in refs.items():
        full = evaluate_with_overrides(
            str(REPO_ROOT / entry["scenario_path"]), return_full_result=True
        )
        assert isinstance(full, dict)
        kpis = full["kpis"]
        assert isinstance(kpis, dict)
        assert "kpi_statuses" not in kpis, f"{label} leaked kpi_statuses"
        assert len(kpis) == entry["kpi_count"], f"{label} key count drifted"
        for key, expected in entry.items():
            if key in _REFERENCE_METADATA_KEYS:
                continue
            assert key in kpis, f"{label} missing KPI key {key!r}"
            actual = kpis[key]
            if expected is None:
                assert actual is None, f"{label}.{key} drifted: {actual!r} != None"
            elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
                assert isinstance(actual, (int, float)) and not isinstance(
                    actual, bool
                ), f"{label}.{key} type drifted: {type(actual)!r}"
                assert math.isclose(
                    actual, expected, rel_tol=1e-9, abs_tol=1e-9
                ), f"{label}.{key} drifted: {actual} != {expected}"
            else:
                assert (
                    actual == expected
                ), f"{label}.{key} drifted: {actual!r} != {expected!r}"
        if label == "primary":
            assert len(kpis) == 43
            assert kpis["llcr"] != kpis["dscr_mean"]
            assert math.isclose(kpis["llcr"], entry["llcr"], rel_tol=1e-9)
            assert math.isclose(kpis["dscr_mean"], entry["avg_dscr"], rel_tol=1e-9)


# ---------------------------------------------------------------------------
# Downstream consumer None-safety (API / report / workbook / CASPER / FX / MC)
# ---------------------------------------------------------------------------
def test_downstream_consumers_handle_none_kpis_without_type_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_kpis = calculate_scenario_kpis(
        discount_rate=_DRATE, cfads_series_usd=[100.0] * 5, debt_result=None
    )
    assert raw_kpis["llcr"] is None
    assert raw_kpis["plcr"] is None
    assert raw_kpis["equity_irr"] is None
    assert raw_kpis["project_npv"] is None
    assert raw_kpis["npv"] is None

    # 1. api.pipeline_api._extract_kpis
    block = _extract_kpis(raw_kpis)
    assert block.llcr is None
    assert block.plcr is None
    assert block.equity_irr is None
    assert block.project_npv_usd is None

    # 2. app.api.responses.CaseResult (omits "not_computed", keeps "undefined" as None)
    case = CaseResult.from_pipeline_result(
        {"status": "success", "kpis": raw_kpis}, scenario_variant="unlevered"
    )
    for omitted in ("llcr", "plcr", "equity_irr", "project_npv", "npv", "kpi_statuses"):
        assert omitted not in case.kpis

    mixed_case = CaseResult.from_pipeline_result(
        {
            "status": "success",
            "kpis": {
                "project_npv": None,
                "npv": None,
                "equity_irr": None,
                "llcr": None,
                "plcr": None,
                "min_dscr": 1.3,
                "kpi_statuses": {
                    "project_npv": KPI_NOT_COMPUTED,
                    "equity_irr": KPI_UNDEFINED,
                    "llcr": KPI_UNDEFINED,
                    "plcr": KPI_NOT_COMPUTED,
                },
            },
        },
        scenario_variant="mixed",
    )
    assert "project_npv" not in mixed_case.kpis
    assert "npv" not in mixed_case.kpis
    assert "plcr" not in mixed_case.kpis
    assert "kpi_statuses" not in mixed_case.kpis
    assert mixed_case.kpis["equity_irr"] is None
    assert mixed_case.kpis["llcr"] is None
    assert mixed_case.model_dump(mode="json")["kpis"] == {
        "equity_irr": None,
        "llcr": None,
        "min_dscr": 1.3,
    }

    # 3. Report formatters & verdict
    assert fmt_x(block.llcr) == "—"
    assert fmt_x(block.plcr) == "—"
    assert fmt_ratio_pct(block.equity_irr) == "—"
    assert fmt_usd(block.project_npv_usd) == "—"
    verdict = _build_verdict(raw_kpis, load_report_config().covenants)
    assert verdict.project_viable is False

    # 4. Executive workbook frames (skips dict kpi_statuses, preserves None)
    frames = frames_from_pipeline_result(
        {
            "kpis": raw_kpis,
            "annual_rows": [],
            "debt_result": {},
            "scenario_result": {},
        }
    )
    summary_metrics = dict(
        zip(frames["summary"]["Metric"], frames["summary"]["Value"], strict=True)
    )
    assert "kpi_statuses" not in summary_metrics
    assert summary_metrics["llcr"] is None
    assert summary_metrics["project_npv"] is None
    assert frames["scenario_summary"].iloc[0]["equity_irr"] is None

    # 5. ScenarioResult contract + CASPER payload
    sr = ScenarioResult(
        scenario_name="unlevered",
        config_path="<inline>",
        project_npv=None,
        project_irr=None,
        dscr_series=[],
        min_dscr=0.0,
        max_debt_usd=0.0,
        kpis=raw_kpis,
    )
    payload = build_casper_payload(scenario=sr)
    assert "llcr" not in payload["baseline_kpis"]
    assert "project_npv" not in payload["baseline_kpis"]

    # 6. analytics.fx_sensitivity_real._extract_metrics
    analyzer = FXSensitivityAnalyzer.__new__(FXSensitivityAnalyzer)
    p_irr, p_npv, e_irr, e_npv, m_dscr = analyzer._extract_metrics({"kpis": raw_kpis})
    assert p_npv is None and e_irr is None and e_npv is None
    assert m_dscr == 0.0
    assert p_irr == 0.0

    # 7. analytics.wacc_sensitivity.ke_band_npv
    import analytics.wacc_sensitivity as ws

    monkeypatch.setattr(
        ws, "evaluate_with_overrides", lambda *_a, **_k: {"discount_rate_used": 0.10}
    )
    rows = ws.ke_band_npv("unused.yaml", [0.12])
    assert rows[0]["project_npv"] is None
    assert rows[0]["equity_irr"] is None

    # 8. analytics.cost.mc_capex refuses None project_npv clearly (no TypeError)
    import analytics.cost.mc_capex as mc
    import analytics.evaluation_v14 as evaluation_v14

    monkeypatch.setattr(
        evaluation_v14,
        "evaluate_with_overrides",
        lambda **_k: {
            "kpis": {
                "project_irr": 0.05,
                "equity_irr": 0.08,
                "project_npv": None,
                "min_dscr": 1.3,
            }
        },
    )
    with pytest.raises(ValueError, match="project NPV is unavailable"):
        mc.run_capex_mc(
            {"capex": {"usd_total": 1_000.0}}, n_samples=1, sigma_pct=5.0, seed=1
        )


def test_scenario_analytics_export_to_excel_handles_kpi_statuses_dict(
    tmp_path: Path,
) -> None:
    import openpyxl
    import pandas as pd

    from analytics.scenario_analytics import ScenarioAnalytics

    out_xlsx = tmp_path / "batch.xlsx"
    sa = ScenarioAnalytics(scenarios_dir=tmp_path, output_path=out_xlsx)

    unlevered = calculate_scenario_kpis(
        discount_rate=_DRATE, cfads_series_usd=[100.0] * 3, debt_result=None
    )
    unlevered["scenario_name"] = "unlevered"
    assert isinstance(unlevered["kpi_statuses"], dict)

    levered = dict(unlevered)
    levered["scenario_name"] = "levered"
    levered["equity_irr"] = 0.09
    levered["llcr"] = 1.35
    levered.pop("kpi_statuses", None)

    summary_df = pd.DataFrame([unlevered, levered]).set_index(
        "scenario_name", drop=False
    )
    timeseries_df = pd.DataFrame(
        [
            {"scenario_name": "unlevered", "year": 1, "dscr": 0.0},
            {"scenario_name": "levered", "year": 1, "dscr": 1.35},
        ]
    )

    charts = sa._export_charts(summary_df, timeseries_df)
    sa._export_to_excel(
        summary_df,
        timeseries_df,
        chart_images=charts or None,
        dscr_conditional_threshold=1.2,
    )
    assert out_xlsx.exists()
    wb = openpyxl.load_workbook(out_xlsx)
    assert "Summary" in wb.sheetnames
    assert "Timeseries" in wb.sheetnames
