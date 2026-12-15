"""Positive and hostile negative controls for CFADS qualification verification (#1991)."""

from __future__ import annotations

import copy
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


# Additional tests to cover missing lines in analytics/cfads_qualification_verify.py
def test_verify_cfads_hostile_inputs() -> None:
    base = _base_with_bridge()

    # 1. base_debt_result or trial_debt_result not a mapping
    with pytest.raises(
        CfadsQualificationError, match="base_debt_result must be a mapping"
    ):
        verify_fixed_debt_cfads_qualification("not-a-mapping", _trial_valid())  # type: ignore
    with pytest.raises(
        CfadsQualificationError, match="trial_debt_result must be a mapping"
    ):
        verify_fixed_debt_cfads_qualification(base, "not-a-mapping")  # type: ignore

    # 2. Invalid tol or non-finite float / overflow / min_value in _require_finite_float
    with pytest.raises(CfadsQualificationError, match="abs_tol must be finite"):
        verify_fixed_debt_cfads_qualification(
            base, _trial_valid(), abs_tol=float("nan")
        )
    with pytest.raises(CfadsQualificationError, match="abs_tol must be >= 0"):
        verify_fixed_debt_cfads_qualification(base, _trial_valid(), abs_tol=-1.0)
    with pytest.raises(
        CfadsQualificationError, match="abs_tol must be a finite number"
    ):
        verify_fixed_debt_cfads_qualification(base, _trial_valid(), abs_tol=True)  # type: ignore

    # 3. base map / svc / fee missing or not list/tuple
    copy_base = copy.deepcopy(base)
    copy_base["annual_row_debt_period_map"] = "not-list"
    with pytest.raises(CfadsQualificationError, match="must provide list/tuple"):
        verify_fixed_debt_cfads_qualification(copy_base, _trial_valid())

    # empty annual_row_debt_period_map
    empty_map_base = copy.deepcopy(base)
    empty_map_base["annual_row_debt_period_map"] = []
    with pytest.raises(
        CfadsQualificationError, match="annual_row_debt_period_map is empty"
    ):
        verify_fixed_debt_cfads_qualification(empty_map_base, _trial_valid())

    # debt_service entry non-finite or boolean
    bad_svc_base = copy.deepcopy(base)
    bad_svc_base["debt_service_total"] = [0.0, "not-float", 100.0, 100.0, 0.0]
    with pytest.raises(CfadsQualificationError, match="must be a finite number"):
        verify_fixed_debt_cfads_qualification(bad_svc_base, _trial_valid())

    # annual_row_debt_period_map entry not a mapping
    bad_map_entry = copy.deepcopy(base)
    bad_map_entry["annual_row_debt_period_map"] = ["not-mapping"]
    with pytest.raises(CfadsQualificationError, match="must be a mapping"):
        verify_fixed_debt_cfads_qualification(bad_map_entry, _trial_valid())

    # debt_period out of range
    oor_base = copy.deepcopy(base)
    oor_base["annual_row_debt_period_map"] = [
        {"annual_row_index": 0, "debt_period": 99, "cfads_usd": 161.0}
    ]
    with pytest.raises(
        CfadsQualificationError, match="out of range for debt_service_total"
    ):
        verify_fixed_debt_cfads_qualification(oor_base, _trial_valid())

    # duplicate period in seen_periods
    dup_period_base = copy.deepcopy(base)
    dup_period_base["annual_row_debt_period_map"] = [
        {"annual_row_index": 0, "debt_period": 2, "cfads_usd": 161.0},
        {"annual_row_index": 1, "debt_period": 2, "cfads_usd": 135.0},
    ]
    with pytest.raises(CfadsQualificationError, match="Duplicate row or period"):
        verify_fixed_debt_cfads_qualification(dup_period_base, _trial_valid())

    # non-contiguous row indices
    non_contig_base = copy.deepcopy(base)
    non_contig_base["annual_row_debt_period_map"] = [
        {"annual_row_index": 0, "debt_period": 2, "cfads_usd": 161.0},
        {"annual_row_index": 2, "debt_period": 3, "cfads_usd": 135.0},
    ]
    with pytest.raises(CfadsQualificationError, match="row indices must be contiguous"):
        verify_fixed_debt_cfads_qualification(non_contig_base, _trial_valid())

    # bridge_debt_period out of range
    oor_bridge = copy.deepcopy(base)
    oor_bridge["bridge_debt_period"] = 99
    with pytest.raises(
        CfadsQualificationError, match="bridge_debt_period out of range"
    ):
        verify_fixed_debt_cfads_qualification(oor_bridge, _trial_valid())

    # trial map not list/tuple or entry not mapping
    bad_trial_type = copy.deepcopy(_trial_valid())
    bad_trial_type["annual_row_debt_period_map"] = "not-list"
    with pytest.raises(CfadsQualificationError, match="must be a list/tuple"):
        verify_fixed_debt_cfads_qualification(base, bad_trial_type)

    bad_trial_entry = copy.deepcopy(_trial_valid())
    bad_trial_entry["annual_row_debt_period_map"] = ["not-mapping"]
    with pytest.raises(CfadsQualificationError, match="must be a mapping"):
        verify_fixed_debt_cfads_qualification(base, bad_trial_entry)

    # senior_fee_usd missing period
    bad_fee_base = copy.deepcopy(base)
    bad_fee_base["senior_fee_usd"] = [0.0]  # too short
    with pytest.raises(CfadsQualificationError, match="senior_fee_usd missing period"):
        verify_fixed_debt_cfads_qualification(bad_fee_base, _trial_valid())

    # Trigger OverflowError in float conversion (lines 74-75) using a custom float subclass that raises OverflowError on float conversion
    class OverflowFloatSubclass(float):
        def __float__(self):
            raise OverflowError("overflow")

    # To bypass isinstance check if needed or if float subclass passes isinstance(val, (int, float)):
    # isinstance(OverflowFloatSubclass(1.0), float) is True!
    over_trial = copy.deepcopy(_trial_valid())
    over_trial["annual_row_debt_period_map"] = [
        {"annual_row_index": 0, "cfads_usd": OverflowFloatSubclass(1.0)},
        {"annual_row_index": 1, "cfads_usd": 125.0},
    ]
    with pytest.raises(CfadsQualificationError, match="overflows float"):
        verify_fixed_debt_cfads_qualification(base, over_trial)

    # Line 213: non-finite net CFADS or DSCR
    inf_trial = copy.deepcopy(_trial_valid())
    inf_trial["annual_row_debt_period_map"] = [
        {"annual_row_index": 0, "cfads_usd": float("inf")},
        {"annual_row_index": 1, "cfads_usd": 125.0},
    ]
    with pytest.raises(CfadsQualificationError, match="must be finite"):
        verify_fixed_debt_cfads_qualification(base, inf_trial)

    # Line 229: No positive-service covenant rows exist
    zero_rows_base = copy.deepcopy(base)
    zero_rows_base["annual_row_debt_period_map"] = []
    with pytest.raises(
        CfadsQualificationError, match="annual_row_debt_period_map is empty"
    ):
        verify_fixed_debt_cfads_qualification(zero_rows_base, _trial_valid())

    # Mismatches between expected rows and fixed_debt_coverage_by_row
    import analytics.cfads_qualification_verify as cf_mod

    orig_eval = cf_mod.fixed_debt_coverage_by_row

    cf_mod.fixed_debt_coverage_by_row = lambda b, t: [(0, 100.0, 1.0)]
    with pytest.raises(CfadsQualificationError, match="returned 1 rows; expected 2"):
        verify_fixed_debt_cfads_qualification(base, _trial_valid())

    cf_mod.fixed_debt_coverage_by_row = lambda b, t: [(99, 144.0, 1.2), (1, 120.0, 1.2)]
    with pytest.raises(CfadsQualificationError, match="Row order mismatch"):
        verify_fixed_debt_cfads_qualification(base, _trial_valid())

    cf_mod.fixed_debt_coverage_by_row = lambda b, t: [(0, 999.0, 1.2), (1, 120.0, 1.2)]
    with pytest.raises(CfadsQualificationError, match="net_cfads_usd mismatch"):
        verify_fixed_debt_cfads_qualification(base, _trial_valid())

    cf_mod.fixed_debt_coverage_by_row = lambda b, t: [(0, 144.0, 9.9), (1, 120.0, 1.2)]
    with pytest.raises(CfadsQualificationError, match="dscr mismatch"):
        verify_fixed_debt_cfads_qualification(base, _trial_valid())

    cf_mod.fixed_debt_coverage_by_row = orig_eval

    # verify_monte_carlo_trial_completeness with empty trial list
    with pytest.raises(
        CfadsQualificationError, match="trial_debt_results must not be empty"
    ):
        verify_monte_carlo_trial_completeness(base, [])
