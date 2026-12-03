"""
End-to-end integrity tests for analytics.core.sensitivity_runner.

CESSPIT pre-flight rationale
----------------------------
The public path-based sensitivity entry point (wired to the sensitivity CLIs)
previously imported and type-checked cleanly but crashed at *call time* on a
non-existent ``StandardShockLibrary`` factory API and on ``ShockSpec`` fields
that do not exist. It had only an import smoke test, never a functional one,
so the defect survived undetected.

These tests exercise the repaired entry point against the canonical scenario
and guard the two failure modes that matter for a lender-facing tornado:
  1. a call-time crash (the original bug), and
  2. a *silent no-op* — a tornado whose shocks do not actually move the metric
     (the class of bug fixed in PR #150).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.contracts_v14 import ParameterRangeConfig, SensitivitySuite
from analytics.core.sensitivity_runner import run_sensitivity_analysis
from analytics.sensitivity.adapters import parameter_to_engine_spec

BASECASE = Path("scenarios/dutchbay_basecase_2025Q4.yaml")
LENDER = Path("scenarios/dutchbay_lendercase_2025Q4.yaml")


def test_default_run_returns_suite_with_live_tornados() -> None:
    """Default driver library runs end-to-end and actually moves the metric."""
    suite = run_sensitivity_analysis(str(BASECASE), metric="project_irr")

    assert isinstance(suite, SensitivitySuite)
    assert suite.metric == "project_irr"
    assert len(suite.tornado_results) >= 1
    # Anti-silent-no-op guard: at least one driver must register real impact.
    assert any(t.impact_abs > 0 for t in suite.tornado_results), (
        "all tornado bars are flat — shocks are not reaching the model "
        "(silent no-op regression)"
    )

    # Same canonical run also proves the baseline pin and flat-metric metadata.
    base = suite.base_kpis.get("project_irr")
    assert base is not None
    # Basecase project IRR ~5.7% after the 5.9% FX-drift re-baseline (fx.annual_depr
    # 3% -> 5.89%, data-derived BIS 2005-2026); was ~7.9% at the old 3% drift.
    assert 0.04 < base < 0.07
    assert suite.metadata.get("flat_metric") is False
    assert "flat_metric_reason" not in suite.metadata


def test_explicit_parameters_override_defaults() -> None:
    """Caller-supplied parameters bypass the default driver library."""
    param = ParameterRangeConfig(
        variable_name="capex.usd_total",
        base_value=150_000_000.0,
        low_pct=-10.0,
        high_pct=10.0,
        label="CAPEX",
    )
    suite = run_sensitivity_analysis(
        str(BASECASE), metric="project_irr", parameters=[param]
    )
    assert len(suite.tornado_results) == 1
    assert suite.tornado_results[0].impact_abs > 0


def test_adapter_supports_absolute_value_mode() -> None:
    """Absolute (low_value/high_value) mode must not crash — regression guard
    for the float(None) defect in parameter_to_engine_spec."""
    param = ParameterRangeConfig(
        variable_name="capex.usd_total",
        base_value=150_000_000.0,
        low_value=135_000_000.0,
        high_value=165_000_000.0,
        label="CAPEX",
    )
    spec = parameter_to_engine_spec(param)
    assert spec["low"] == pytest.approx(135_000_000.0)
    assert spec["high"] == pytest.approx(165_000_000.0)


def test_adapter_percentage_mode() -> None:
    """Percentage mode derives absolute bounds from base_value."""
    param = ParameterRangeConfig(
        variable_name="capex.usd_total",
        base_value=1000.0,
        low_pct=-10.0,
        high_pct=10.0,
    )
    spec = parameter_to_engine_spec(param)
    assert spec["low"] == pytest.approx(900.0)
    assert spec["high"] == pytest.approx(1100.0)


# ---------------------------------------------------------------------------
# Wave-2 #23: degenerate (structurally flat) metric flag. A covenant-pinned
# DSCR tornado under dual_dscr sizing returns all-zero bars; the suite must say
# so loudly instead of silently presenting a chart of zeros as "no risk".
# ---------------------------------------------------------------------------


def test_covenant_pinned_dscr_period_tornado_is_flagged_flat() -> None:
    """min_dscr_period is pinned by dual_dscr debt sizing: every bar is ~0, so the
    suite is flagged flat with a covenant-pinned reason rather than misrepresenting it.

    Uses the LENDER case (which actually uses debt_sizing: dual_dscr): after the 5.9%
    FX-drift re-baseline the weaker BASECASE min_dscr is no longer perfectly covenant-flat
    (the basecase uses FIXED debt + a DSCR sculpt; large CF/tariff shocks drop per-year CFADS
    below what the sculpt needs to hold 1.30, so it deviates ~0.17 — see
    test_basecase_min_dscr_no_longer_covenant_flat). The lender case stays DSCR-bound with
    headroom, so its PER-PERIOD sculpt floor remains structurally invariant. Since #790
    that covenant-pinned quantity is min_dscr_period; the min_dscr HEADLINE is the
    fold-corrected covenant minimum, which genuinely MOVES under CFADS shocks (the
    year-1 fold is not covenant-pinned) — asserted non-flat below."""
    suite = run_sensitivity_analysis(str(LENDER), metric="min_dscr_period")
    assert max(abs(t.impact_abs) for t in suite.tornado_results) < 1e-9
    assert suite.metadata.get("flat_metric") is True
    assert "covenant" in suite.metadata.get("flat_metric_reason", "").lower()


def _lender_on_the_period_basis(tmp_path: Path) -> Path:
    """The lender case with ``sizing_dscr_basis: period`` (the pre-#1845 sizing basis)."""
    text = LENDER.read_text(encoding="utf-8")
    old = "  sizing_dscr_basis: annual_covenant"
    assert text.count(old) == 1, "the lender case must declare the annual basis once"
    out = tmp_path / LENDER.name
    out.write_text(text.replace(old, "  sizing_dscr_basis: period"), encoding="utf-8")
    return out


def test_fold_headline_min_dscr_tornado_is_not_flat(tmp_path: Path) -> None:
    """#790: the min_dscr HEADLINE (fold-corrected) responds to real shocks when the
    sizing does not bind the fold.

    #1397 shrank the response without removing it, and the threshold moves with the
    measurement rather than the measurement being argued away. Largest bar: 0.0051,
    against 0.01 before. The headline sits on the year-1 fold, which combines the
    stub/bridge period with the first operating period; the bridge service in that fold
    is fixed, so a CFADS shock moves the folded ratio less than it moved the previously
    binding year (#1353, issuecomment-6433557550).

    #1845 sizes the committed lender case to the annual covenant, which pins the fold too
    (see the next test), so this runs the lender case on the per-period basis, where the
    fold is not sized. Largest bar there: 0.0047."""
    suite = run_sensitivity_analysis(
        str(_lender_on_the_period_basis(tmp_path)), metric="min_dscr"
    )
    assert max(abs(t.impact_abs) for t in suite.tornado_results) > 0.001
    assert suite.metadata.get("flat_metric") is False


def test_annual_covenant_sizing_pins_the_headline_min_dscr() -> None:
    """#1845: on the annual-covenant basis the solve also binds the year-1 fold, so the
    lender case's min_dscr HEADLINE is covenant-pinned like min_dscr_period and the
    tornado says so rather than drawing an all-zero chart."""
    suite = run_sensitivity_analysis(str(LENDER), metric="min_dscr")
    assert max(abs(t.impact_abs) for t in suite.tornado_results) < 1e-9
    assert suite.metadata.get("flat_metric") is True
    assert "covenant" in suite.metadata.get("flat_metric_reason", "").lower()


def test_basecase_min_dscr_no_longer_covenant_flat() -> None:
    """Documents the 5.9% FX-drift consequence: the weaker basecase can no longer hold
    min_dscr at the 1.30 covenant under large Capacity-Factor / Tariff shocks (the
    dual_dscr re-sizing hits a structural bound), so the tornado has real bars and the
    suite correctly reports flat_metric=False. (At the old 3% drift this was flat.)"""
    suite = run_sensitivity_analysis(str(BASECASE), metric="min_dscr")
    assert max(abs(t.impact_abs) for t in suite.tornado_results) > 0.01
    assert suite.metadata.get("flat_metric") is False


def test_lender_debt_tenor_moves_project_irr_via_senior_fee_cfads() -> None:
    """#1487 Finding 2 (Path A): pin why Debt Tenor moves project_irr on the lender case.

    Longer debt tenor leaves total_idc_usd and max_debt_usd unchanged on the committed
    lender case, but keeps senior debt outstanding longer in later operating years,
    increasing senior_fee_lkr (deducted inside ebitda_lkr -> cfads_usd) and reducing
    both total_cfads_usd and project_irr.
    """
    import copy

    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.scenario_loader import load_scenario_config

    base_cfg = load_scenario_config(LENDER)
    short_cfg = copy.deepcopy(base_cfg)
    short_cfg["Financing_Terms"]["tenor_years"] = 12.0
    long_cfg = copy.deepcopy(base_cfg)
    long_cfg["Financing_Terms"]["tenor_years"] = 18.0

    short_res = run_v14_pipeline(config=short_cfg, validation_mode="strict")
    long_res = run_v14_pipeline(config=long_cfg, validation_mode="strict")

    short_kpis = short_res["kpis"]
    long_kpis = long_res["kpis"]
    assert long_kpis["total_idc_usd"] == pytest.approx(short_kpis["total_idc_usd"])
    assert long_kpis["max_debt_usd"] == pytest.approx(short_kpis["max_debt_usd"])

    short_fees = sum(
        float(r.get("senior_fee_lkr", 0.0)) for r in short_res["annual_rows"]
    )
    long_fees = sum(
        float(r.get("senior_fee_lkr", 0.0)) for r in long_res["annual_rows"]
    )
    assert long_fees > short_fees
    assert long_kpis["total_cfads_usd"] < short_kpis["total_cfads_usd"]
    assert long_kpis["project_irr"] < short_kpis["project_irr"]
