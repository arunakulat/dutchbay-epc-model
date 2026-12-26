"""
Debt v14 construction tests - refactored for v14 tranche-based API.

Purpose: Validate that plan_debt() produces well-formed output with correct
construction timeline and tranche structure.

v14 API now returns aggregates by tranche instead of flat time-series.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from finance.cashflow_v14 import build_annual_rows
from finance.debt_v14 import plan_debt

# ============================================================================
# Test helpers
# ============================================================================


def _make_simple_financing_config() -> Dict[str, Any]:
    """Minimal financing config for construction debt testing."""
    return {
        "constraints": {"max_balloon_pct": 0.10},  # no code default since #1429
        "Financing_Terms": {
            "construction_periods": 2,
            "dsra_months": 6,  # no code default since #1429; the engine used to fill in 6
            "construction_schedule": [50.0, 50.0],
            "debt_drawdown_pct": [0.5, 0.5],
            "grace_years": 0,
            "debt_ratio": 0.70,
            "tenor_years": 15,
            "interest_only_years": 2,
            "amortization_style": "sculpted",
            "target_dscr": 1.30,
            "mix": {
                "lkr_max": 0.25,
                "dfi_max": 0.50,
                "usd_commercial_min": 0.25,
            },
            "rates": {
                "lkr_nominal": 0.16,
                "usd_nominal": 0.08,
                "dfi_nominal": 0.06,
            },
        },
        "project": {
            "name": "Test Project",
            "capacity_mw": 150.0,
            "capacity_factor_pct": 45.0,
            "degradation_pct": 0.5,
            "grid_loss_pct": 2.0,
            "life_years": 20,
        },
        "tariff": {
            "lkr_per_kwh": 20.30,
        },
        "opex": {
            "usd_per_year": 12_000_000.0,
        },
        "statutory": {
            "success_fee_pct": 2.0,
            "env_surcharge_pct": 0.25,
            "social_levy_pct": 0.25,
        },
        "tax": {
            "corporate_tax_rate": 0.24,
            "depreciation_method": "straight_line",
            "depreciation_start_year": 1,
            "depreciation_years": 20,
            "enhanced_allowance_applies": False,
            "enhanced_capital_allowance_multiple": 1.5,  # multiplier (150%), not percent
            "loss_carryforward_years": 25,
            "tax_holiday_start_year": 1,
            "tax_holiday_years": 10,
            "wht_on_interest_to_nonresidents": 0.0,
            "wht_on_interest_enabled": False,
            "wht_gross_up": False,
        },
        "risk": {
            "haircut_pct": 10.0,
        },
        "fx": {
            "start_lkr_per_usd": 375.0,
            "annual_depr": 0.0,
        },
        "capex": {
            "usd_total": 150_000_000.0,
        },
    }  # <-- Dictionary closes here cleanly


def _make_simple_annual_rows() -> list:
    """Create synthetic annual CFADS rows for testing."""
    cfg = _make_simple_financing_config()
    return build_annual_rows(cfg)


def _make_short_debt_config() -> Dict[str, Any]:
    cfg = _make_simple_financing_config()
    cfg["Financing_Terms"]["construction_periods"] = 1
    cfg["Financing_Terms"]["construction_schedule"] = [100.0]
    cfg["Financing_Terms"]["debt_drawdown_pct"] = [1.0]
    cfg["Financing_Terms"]["tenor_years"] = 8
    cfg["Financing_Terms"]["interest_only_years"] = 1
    return cfg


def _make_short_annual_rows() -> list[Dict[str, float]]:
    return [
        {"year": year, "cfads_usd": 10_000_000.0 + year * 100_000.0}
        for year in range(1, 6)
    ]


# ============================================================================
# Tests
# ============================================================================


def test_plan_debt_construction_timeline_and_idc():
    """
    v14 API: Verify plan_debt returns correct construction timeline and aggregates.

    The v14 API returns aggregated tranche data instead of flat time-series.
    We verify the timeline shape and that tranche aggregates are internally
    consistent.
    """
    cfg = _make_simple_financing_config()
    annual_rows = _make_simple_annual_rows()

    result = plan_debt(annual_rows=annual_rows, config=cfg)

    # High-level timeline shape
    assert result["construction_years"] == 2
    assert result["timeline_periods"] == max(
        17,
        result["annual_row_debt_period_map"][-1]["debt_period"] + 1,
    )
    assert result["tenor_years"] == 15

    # v14 plan_debt no longer exposes a flat `debt_outstanding` series.
    # Instead we expose per-tranche aggregates plus a total IDC.
    # Verify that tranche aggregates are internally consistent with total_idc.
    principal_by = result["principal_by_tranche"]
    idc_by = result["idc_by_tranche"]

    # Three tranches and non-empty books
    assert set(principal_by.keys()) == {"lkr", "usd", "dfi"}
    assert all(v > 0.0 for v in principal_by.values()), "All tranches should be drawn"

    # total_idc must reconcile with the tranche IDC breakdown
    assert result["total_idc"] == pytest.approx(sum(idc_by.values()))


def test_plan_debt_uses_dynamic_timeline_and_preserves_year_mapping():
    """Debt timeline should derive from tenor/CFADS, not from hardcoded 23."""
    cfg = _make_short_debt_config()
    annual_rows = _make_short_annual_rows()

    result = plan_debt(annual_rows=annual_rows, config=cfg)

    expected_timeline = max(1 + 8, 1 + 1 + len(annual_rows))
    assert expected_timeline != 23
    assert result["timeline_periods"] == expected_timeline
    assert len(result["debt_service_total"]) == expected_timeline
    assert len(result["debt_outstanding"]) == expected_timeline
    assert len(result["raw_dscr_series"]) == expected_timeline

    mapping = result["annual_row_debt_period_map"]
    assert len(mapping) == len(annual_rows)
    assert result["cfads_bridge_debt_period"] == 1
    assert mapping[0]["annual_row_index"] == 0
    assert mapping[0]["year"] == 1
    assert mapping[0]["debt_period"] == 2
    assert set(result["dscr_by_year"].keys()) == {1, 2, 3, 4, 5}


def test_missing_capex_is_fatal_unless_toy_fallback_is_explicit():
    """Production debt planning must not silently size debt on toy CAPEX."""
    cfg = _make_short_debt_config()
    annual_rows = _make_short_annual_rows()
    cfg.pop("capex")

    with pytest.raises(ValueError, match="no recognized CAPEX key"):
        plan_debt(annual_rows=annual_rows, config=cfg)

    cfg["allow_toy_fallback"] = True
    result = plan_debt(annual_rows=annual_rows, config=cfg)
    assert result["debt_total"] == pytest.approx(70.0)


def test_plan_debt_dscr_and_audit_status():
    """
    v14 API: Verify min_dscr and audit_status are present and numerically sane.
    """
    cfg = _make_simple_financing_config()
    annual_rows = _make_simple_annual_rows()

    result = plan_debt(annual_rows=annual_rows, config=cfg)

    # Min DSCR must be finite (not NaN/inf)
    import math

    min_dscr = float(result["min_dscr"])
    assert math.isfinite(min_dscr), "min_dscr must be finite"

    # Sanity band: allow negative for synthetic cases, but guard against explosions
    assert -50.0 < min_dscr < 50.0, f"min_dscr out of sensible range: {min_dscr}"

    # audit_status should be PASS or REVIEW
    audit_status = str(result.get("audit_status", "")).upper()
    assert audit_status in (
        "PASS",
        "REVIEW",
    ), f"Unexpected audit_status: {audit_status}"

    # Compare against the configured target DSCR using the exact audit_dscr_min
    # basis from finance.debt.layer (non-None dscr_series at/after
    # construction_periods folded with non-None dscr_by_year values) and
    # _DSCR_LOCKUP_EPS rather than an unguarded min_dscr check (which excludes
    # unmapped bridge periods).
    from finance.debt.layer import _DSCR_LOCKUP_EPS

    construction_periods = int(result.get("construction_years", 0) or 0)
    dscr_op = [
        float(d)
        for i, d in enumerate(result.get("dscr_series") or ())
        if i >= construction_periods and d is not None
    ]
    folded_dscr_op = [
        float(v) for v in (result.get("dscr_by_year") or {}).values() if v is not None
    ]
    if dscr_op and folded_dscr_op:
        computed_audit_dscr_min = min(min(dscr_op), min(folded_dscr_op))
    elif folded_dscr_op:
        computed_audit_dscr_min = min(folded_dscr_op)
    elif dscr_op:
        computed_audit_dscr_min = min(dscr_op)
    else:
        computed_audit_dscr_min = min_dscr

    audit_dscr_min = float(result.get("audit_dscr_min", computed_audit_dscr_min))
    target_dscr = float(cfg["Financing_Terms"]["target_dscr"])
    if audit_dscr_min >= target_dscr - _DSCR_LOCKUP_EPS:
        assert audit_status == "PASS", (
            f"audit_dscr_min={audit_dscr_min!r} within {_DSCR_LOCKUP_EPS:g} of target "
            f"{target_dscr!r} should be PASS"
        )
    else:
        assert audit_status == "REVIEW", (
            f"audit_dscr_min={audit_dscr_min!r} below target {target_dscr!r} - "
            f"{_DSCR_LOCKUP_EPS:g} should be REVIEW"
        )
