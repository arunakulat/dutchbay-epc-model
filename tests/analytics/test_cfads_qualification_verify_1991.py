"""Positive and hostile negative controls for CFADS qualification verification (#1991)."""

from __future__ import annotations

from typing import Any

import pytest

from analytics.cfads_qualification_verify import (
    CfadsQualificationError,
    verify_fixed_debt_cfads_qualification,
    verify_monte_carlo_trial_completeness,
)


def _base_with_bridge() -> dict[str, Any]:
    # Period 0 = construction (0 service), Period 1 = bridge (20 service),
    # Periods 2..3 = operating debt service (100 each), Period 4 = post-tenor (0 service).
    return {
        "construction_periods": 1,
        "bridge_debt_period": 1,
        "debt_service_total": [0.0, 20.0, 100.0, 100.0, 0.0],
        "senior_fee_usd": [0.0, 0.0, 5.0, 5.0, 0.0],
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "debt_period": 2, "cfads_usd": 161.0},
            {"annual_row_index": 1, "debt_period": 3, "cfads_usd": 135.0},
            {"annual_row_index": 2, "debt_period": 4, "cfads_usd": 140.0},
        ],
    }


def _trial_valid() -> dict[str, Any]:
    return {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": 149.0},
            {"annual_row_index": 1, "cfads_usd": 125.0},
        ]
    }


def test_verify_fixed_debt_cfads_qualification_with_bridge_and_zero_tail() -> None:
    base = _base_with_bridge()
    trial = _trial_valid()
    receipt = verify_fixed_debt_cfads_qualification(base, trial)

    assert receipt.covenant_row_count == 2
    assert receipt.zero_service_row_count == 1
    assert receipt.bridge_allocated_to_row_zero is True
    # Row 0: (149 - 5) / (100 + 20) = 1.20; Row 1: (125 - 5) / 100 = 1.20
    assert receipt.min_dscr == pytest.approx(1.20)
    assert receipt.mean_dscr == pytest.approx(1.20)
    assert len(receipt.qualification_sha256) == 64
    assert receipt.lender_feasibility_certified is False
    assert receipt.independent_r3_approved is False


def test_verify_rejects_missing_required_trial_row() -> None:
    base = _base_with_bridge()
    incomplete_trial = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": 149.0},
        ]
    }
    with pytest.raises(CfadsQualificationError, match="Missing required trial CFADS"):
        verify_fixed_debt_cfads_qualification(base, incomplete_trial)


def test_verify_rejects_duplicate_trial_row_and_nonfinite_cfads() -> None:
    base = _base_with_bridge()
    dup_trial = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": 149.0},
            {"annual_row_index": 0, "cfads_usd": 149.0},
            {"annual_row_index": 1, "cfads_usd": 125.0},
        ]
    }
    with pytest.raises(CfadsQualificationError, match="Duplicate annual_row_index"):
        verify_fixed_debt_cfads_qualification(base, dup_trial)

    nan_trial = {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": float("nan")},
            {"annual_row_index": 1, "cfads_usd": 125.0},
        ]
    }
    with pytest.raises(CfadsQualificationError, match="must be finite"):
        verify_fixed_debt_cfads_qualification(base, nan_trial)


def test_verify_rejects_unmapped_positive_service_and_bool_index() -> None:
    bad_base = _base_with_bridge()
    bad_base["debt_service_total"][0] = 10.0  # unmapped construction period service
    with pytest.raises(CfadsQualificationError, match="Unmapped positive"):
        verify_fixed_debt_cfads_qualification(bad_base, _trial_valid())

    bool_trial = {
        "annual_row_debt_period_map": [
            {"annual_row_index": False, "cfads_usd": 149.0},
            {"annual_row_index": 1, "cfads_usd": 125.0},
        ]
    }
    with pytest.raises(CfadsQualificationError, match="non-negative int"):
        verify_fixed_debt_cfads_qualification(_base_with_bridge(), bool_trial)


def test_verify_monte_carlo_trial_completeness_fails_closed_on_any_partial_trial() -> (
    None
):
    base = _base_with_bridge()
    ok = verify_monte_carlo_trial_completeness(base, [_trial_valid(), _trial_valid()])
    assert len(ok) == 2

    partial = {
        "annual_row_debt_period_map": [{"annual_row_index": 0, "cfads_usd": 149.0}]
    }
    with pytest.raises(CfadsQualificationError, match="Missing required trial CFADS"):
        verify_monte_carlo_trial_completeness(base, [_trial_valid(), partial])
