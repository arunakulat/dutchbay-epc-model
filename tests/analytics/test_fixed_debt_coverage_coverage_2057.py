"""Oracle tests for the fail-closed guards of ``analytics.mc.fixed_debt_coverage`` (#2057)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from analytics.mc.fixed_debt_coverage import (
    committed_base_dscr_tolerance,
    fixed_debt_coverage_by_row,
    freeze_committed_model_schedule,
)


def base() -> dict[str, Any]:
    """Bridge period 0, operating rows 0..1 on periods 1..2."""
    return {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "debt_period": 1},
            {"annual_row_index": 1, "debt_period": 2},
        ],
        "debt_service_total": [10.0, 100.0, 200.0],
        "senior_fee_usd": [0.0, 5.0, 10.0],
        "bridge_debt_period": 0,
        "construction_periods": 0,
        "dscr_by_year": {"1": 1.0, "2": 1.0},
    }


def trial(c0: float = 300.0, c1: float = 500.0) -> dict[str, Any]:
    return {
        "annual_row_debt_period_map": [
            {"annual_row_index": 0, "cfads_usd": c0},
            {"annual_row_index": 1, "cfads_usd": c1},
        ]
    }


def test_fixed_debt_coverage_oracle_with_bridge_service_in_year_one() -> None:
    # Row 0 service = 100 + bridge 10 = 110, fee 5; row 1 service 200, fee 10.
    out = fixed_debt_coverage_by_row(base(), trial())
    assert out == [(0, 295.0, 295.0 / 110.0), (1, 490.0, 2.45)]


def test_zero_service_rows_need_no_trial_cfads() -> None:
    b = base()
    b["debt_service_total"] = [0.0, 100.0, 0.0]
    b["bridge_debt_period"] = 0
    t = {"annual_row_debt_period_map": [{"annual_row_index": 0, "cfads_usd": 205.0}]}
    assert fixed_debt_coverage_by_row(b, t) == [(0, 200.0, 2.0)]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(annual_row_debt_period_map="x"),
        lambda b: b.update(debt_service_total=[10.0, -1.0, 200.0]),
        lambda b: b.update(debt_service_total=[10.0, float("nan"), 200.0]),
        lambda b: b.update(debt_service_total=[10.0, True, 200.0]),
        lambda b: b["annual_row_debt_period_map"].__setitem__(0, "x"),
        lambda b: b["annual_row_debt_period_map"][0].update(debt_period=9),
        lambda b: b["annual_row_debt_period_map"][0].update(debt_period=1.5),
        lambda b: b["annual_row_debt_period_map"][1].update(debt_period=1),
        lambda b: b["annual_row_debt_period_map"][1].update(annual_row_index=0),
        lambda b: b["annual_row_debt_period_map"][1].update(annual_row_index=3),
        lambda b: b["annual_row_debt_period_map"][1].update(debt_period=0),
        lambda b: b.update(dscr_by_year={"1": 1.0}),
        lambda b: b.update(dscr_by_year=[1.0, 1.0]),
        lambda b: b.update(bridge_debt_period=7),
        lambda b: b.update(bridge_debt_period=-1),
        lambda b: b.update(construction_periods=1.5),
        lambda b: b.update(construction_periods=2),
        lambda b: b.update(construction_periods=3, bridge_debt_period=None),
        lambda b: b.update(bridge_debt_period=1, construction_periods=1),
        lambda b: b.update(debt_service_total=[10.0, 100.0, 200.0, 5.0]),
        lambda b: b.update(senior_fee_usd=[0.0]),
        lambda b: b.update(senior_fee_usd=[0.0, -5.0, 10.0]),
        lambda b: b.update(senior_fee_usd=[0.0, float("inf"), 10.0]),
    ],
)
def test_base_schedule_inconsistencies_fail_closed(mutate: Any) -> None:
    b = copy.deepcopy(base())
    mutate(b)
    assert fixed_debt_coverage_by_row(b, trial()) == []


def test_bridge_service_without_operating_row_zero_fails_closed() -> None:
    b = {
        "annual_row_debt_period_map": [],
        "debt_service_total": [10.0, 0.0],
        "senior_fee_usd": [0.0, 0.0],
        "bridge_debt_period": 0,
    }
    assert fixed_debt_coverage_by_row(b, trial()) == []
    # With operating row 0 mapped to a zero-service period the bridge service is
    # its coverage observation.
    b["annual_row_debt_period_map"] = [{"annual_row_index": 0, "debt_period": 1}]
    assert fixed_debt_coverage_by_row(b, trial()) == [(0, 300.0, 30.0)]
    # No covenant row carries service: an empty list, not an error.
    b["debt_service_total"] = [0.0, 0.0]
    assert fixed_debt_coverage_by_row(b, trial()) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t.update(annual_row_debt_period_map="x"),
        lambda t: t["annual_row_debt_period_map"].__setitem__(0, 5),
        lambda t: t["annual_row_debt_period_map"][0].update(annual_row_index=-1),
        lambda t: t["annual_row_debt_period_map"][0].update(cfads_usd=float("nan")),
        lambda t: t["annual_row_debt_period_map"][0].update(cfads_usd="1"),
        lambda t: t["annual_row_debt_period_map"].append(
            {"annual_row_index": 1, "cfads_usd": 1.0}
        ),
        lambda t: t["annual_row_debt_period_map"].pop(),
        lambda t: t["annual_row_debt_period_map"][0].update(cfads_usd=1e308 * 10),
    ],
)
def test_trial_cfads_inconsistencies_fail_closed(mutate: Any) -> None:
    t = copy.deepcopy(trial())
    mutate(t)
    assert fixed_debt_coverage_by_row(base(), t) == []


def test_overflowing_net_cfads_fails_closed() -> None:
    """A finite CFADS whose DSCR overflows to infinity is not a covenant observation."""
    b = base()
    b["debt_service_total"] = [0.0, 1e-308, 0.0]
    b["bridge_debt_period"] = None
    b["construction_periods"] = None
    b["annual_row_debt_period_map"] = b["annual_row_debt_period_map"][:1]
    b["dscr_by_year"] = {"1": 1.0}
    t = {"annual_row_debt_period_map": [{"annual_row_index": 0, "cfads_usd": 1e308}]}
    assert fixed_debt_coverage_by_row(b, t) == []


def test_freeze_committed_model_schedule_refusals() -> None:
    row = {"bridge_period_treatment": "historical_fold"}
    debt = {"x": 1}
    for full in (
        {},
        {"annual_rows": [], "debt_result": debt},
        {"annual_rows": "x", "debt_result": debt},
        {"annual_rows": [row], "debt_result": "x"},
    ):
        with pytest.raises(ValueError, match="missing complete model financing"):
            freeze_committed_model_schedule(full)
    with pytest.raises(ValueError, match="invalid model annual rows"):
        freeze_committed_model_schedule({"annual_rows": [row, 3], "debt_result": debt})
    with pytest.raises(ValueError, match="unsupported model bridge treatment"):
        freeze_committed_model_schedule(
            {"annual_rows": [{"bridge_period_treatment": "other"}], "debt_result": debt}
        )
    with pytest.raises(ValueError, match="inconsistent model bridge treatment"):
        freeze_committed_model_schedule(
            {
                "annual_rows": [row, {"bridge_period_treatment": "equity_cfads_match"}],
                "debt_result": debt,
            }
        )


def test_committed_base_dscr_tolerance_oracle_and_refusals() -> None:
    cfg: dict[str, Any] = {}

    def with_cfads(d: dict[str, Any]) -> dict[str, Any]:
        for entry in d["annual_row_debt_period_map"]:
            entry["cfads_usd"] = 1000.0
        return d

    # Annual tolerance 0.01 over the smallest covenant service (row 0 = 110).
    assert committed_base_dscr_tolerance(with_cfads(base()), cfg) == pytest.approx(
        0.01 / 110.0 + 1e-12
    )
    b = base()
    b["bridge_debt_period"] = None
    b["construction_periods"] = None
    b["debt_service_total"][0] = 0.0
    assert committed_base_dscr_tolerance(with_cfads(b), cfg) == pytest.approx(
        0.01 / 100.0 + 1e-12
    )
    with pytest.raises(ValueError, match="missing base debt service schedule"):
        committed_base_dscr_tolerance({"debt_service_total": 3}, cfg)
    bad_bridge = base()
    bad_bridge["debt_service_total"] = [-10.0, 100.0, 200.0]
    with pytest.raises(ValueError, match="invalid base bridge debt service"):
        committed_base_dscr_tolerance(bad_bridge, cfg)
    none = {
        "annual_row_debt_period_map": [],
        "debt_service_total": [0.0],
        "bridge_debt_period": None,
    }
    with pytest.raises(ValueError, match="no positive base covenant debt service"):
        committed_base_dscr_tolerance(none, cfg)
