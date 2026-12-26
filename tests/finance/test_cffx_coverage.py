"""Coverage tests for ``finance.cashflow_v14_fx._fx_curve``.

This module builds the LKR-per-USD FX curve consumed by the cashflow engine.
Every expected value below is DERIVED from first principles inside the test
(geometric depreciation compounding, list truncation/padding semantics) rather
than asserted against an opaque economic constant. The one reference rate used
(the no-``fx``-block fallback) is read from the SAME config source of truth the
module reads (``analytics.fx.fx_fetch.default_fx_lkr_per_usd``), never a literal.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List

import pytest

from analytics.fx.fx_fetch import default_fx_lkr_per_usd
from finance.cashflow_v14_fx import _fx_curve


def _geom_curve(start: float, depr: float, years: int) -> List[float]:
    """Reference geometric FX curve: start, start*(1+d), start*(1+d)^2, ..."""
    out: List[float] = []
    cur = float(start)
    for _ in range(years):
        out.append(cur)
        cur *= 1.0 + depr
    return out


def _approx_eq(a: List[float], b: List[float]) -> None:
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        assert math.isclose(x, y, rel_tol=1e-12, abs_tol=1e-12)


# ---------------------------------------------------------------------------
# Case 1a: explicit curve list (lines 45-52)
# ---------------------------------------------------------------------------


def test_explicit_curve_truncated_when_longer_than_years() -> None:
    """A curve longer than the project life is truncated to exactly `years`."""
    curve = [10.0, 20.0, 30.0, 40.0]
    result = _fx_curve({"fx": {"curve": curve}}, 2)
    assert result == [10.0, 20.0]


def test_explicit_curve_padded_with_last_rate_when_shorter() -> None:
    """A curve shorter than the project life is padded with its last value."""
    result = _fx_curve({"fx": {"curve_lkr_per_usd": [10.0, 20.0]}}, 4)
    assert result == [10.0, 20.0, 20.0, 20.0]
    # Padding holds the terminal rate flat.
    assert result[-1] == result[1]


def test_explicit_curve_exact_length_returned_unchanged() -> None:
    """A curve exactly `years` long is returned as-is (boundary len == years)."""
    curve = [11.0, 22.0, 33.0]
    result = _fx_curve({"fx": {"curve": curve}}, 3)
    assert result == [11.0, 22.0, 33.0]


def test_years_clamped_to_minimum_one() -> None:
    """years < 1 is clamped to 1 so at least one rate is returned."""
    result = _fx_curve({"fx": {"curve": [50.0]}}, 0)
    assert result == [50.0]


# ---------------------------------------------------------------------------
# Case 1b: parametric start + scalar / pct depreciation (lines 55-97)
# ---------------------------------------------------------------------------


def test_parametric_scalar_decimal_depreciation_compounds() -> None:
    """Scalar `annual_depr` (decimal) compounds geometrically off `start`."""
    start, depr, years = 100.0, 0.02, 3
    result = _fx_curve(
        {"fx": {"start": start, "annual_depr": depr}},
        years,
    )
    _approx_eq(result, _geom_curve(start, depr, years))


def test_parametric_pct_depreciation_via_depr_pct_alias() -> None:
    """`depr_pct` (a percentage) is converted to a decimal before compounding."""
    start, pct, years = 100.0, 5.0, 2
    result = _fx_curve(
        {"fx": {"base": start, "depr_pct": pct}},
        years,
    )
    _approx_eq(result, _geom_curve(start, pct / 100.0, years))


def test_parametric_start_without_depreciation_raises_unless_explicit() -> None:
    """FIN-6 (#2906): start without depreciation fails loud unless opted in or explicit 0.0."""
    start, years = 250.0, 4
    for alias in ("start_lkr_per_usd", "start", "base", "base_rate"):
        with pytest.raises(ValueError, match="FX depreciation missing"):
            _fx_curve({"fx": {alias: start}}, years)
    assert (
        _fx_curve({"fx": {"base_rate": start, "annual_depr": 0.0}}, years)
        == [start] * years
    )
    assert (
        _fx_curve({"fx": {"base_rate": start, "annual_depr_pct": 0.0}}, years)
        == [start] * years
    )
    assert (
        _fx_curve({"fx": {"base_rate": start, "depr_pct": 0.0}}, years)
        == [start] * years
    )
    assert (
        _fx_curve({"fx": {"base_rate": start}}, years, allow_flat_fx=True)
        == [start] * years
    )


def test_zero_period_offset_preserves_parametric_curve() -> None:
    """The opt-in seam is byte-identical when its offset remains zero."""
    config = {"fx": {"start_lkr_per_usd": 100.0, "annual_depr": 0.10}}
    assert _fx_curve(config, 4, period_offset=0) == _fx_curve(config, 4)


def test_scalar_period_offset_advances_parametric_curve() -> None:
    """Two skipped 10% periods move the first returned level from 100 to 121."""
    result = _fx_curve(
        {"fx": {"start_lkr_per_usd": 100.0, "annual_depr": 0.10}},
        2,
        period_offset=2,
    )
    _approx_eq(result, [121.0, 133.1])


def test_canonical_two_period_offset_starts_at_cod() -> None:
    """The canonical close spot and depreciation resolve to the designed COD rate."""
    result = _fx_curve(
        {"fx": {"start_lkr_per_usd": 333.79, "annual_depr": 0.0589}},
        1,
        period_offset=2,
    )
    assert result[0] == pytest.approx(374.2684496059)


def test_negative_period_offset_fails_loud() -> None:
    """A negative timeline offset is invalid rather than silently clamped."""
    with pytest.raises(ValueError, match="period_offset must be non-negative"):
        _fx_curve(
            {"fx": {"start_lkr_per_usd": 100.0, "annual_depr": 0.10}},
            2,
            period_offset=-1,
        )


# ---------------------------------------------------------------------------
# Case 1b: parametric per-year depreciation list (lines 71-85)
# ---------------------------------------------------------------------------


def test_parametric_peryear_depr_list_applies_distinct_rates() -> None:
    """Per-year `annual_depr` list applies each year's rate in sequence."""
    start = 100.0
    rates = [0.10, 0.20, 0.05]
    result = _fx_curve(
        {"fx": {"start_lkr_per_usd": start, "annual_depr": rates}},
        3,
    )
    # Derive: level starts at start, append then step by that year's rate.
    expected: List[float] = []
    level = start
    for r in rates:
        expected.append(level)
        level *= 1.0 + r
    _approx_eq(result, expected)


def test_parametric_peryear_depr_list_padded_with_last_rate() -> None:
    """A per-year list shorter than `years` pads with its final rate."""
    start = 100.0
    rates = [0.05]
    years = 3
    result = _fx_curve(
        {"fx": {"start_lkr_per_usd": start, "annual_depr": rates}},
        years,
    )
    # Padded rates -> uniform 0.05 compounding.
    _approx_eq(result, _geom_curve(start, 0.05, years))


def test_peryear_period_offset_consumes_skipped_rates() -> None:
    """A nonuniform path consumes construction rates before operating row zero."""
    result = _fx_curve(
        {
            "fx": {
                "start_lkr_per_usd": 100.0,
                "annual_depr": [0.10, 0.20, 0.30, 0.40],
            }
        },
        2,
        period_offset=2,
    )
    _approx_eq(result, [132.0, 171.6])


def test_peryear_period_offset_pads_short_rate_list() -> None:
    """List padding occurs before the skipped and returned periods are consumed."""
    result = _fx_curve(
        {"fx": {"start_lkr_per_usd": 100.0, "annual_depr": [0.10]}},
        2,
        period_offset=2,
    )
    _approx_eq(result, [121.0, 133.1])


def test_explicit_operating_curve_ignores_period_offset() -> None:
    """Explicit values are operating rates and must never be shifted or sliced."""
    config = {"fx": {"curve_lkr_per_usd": [300.0, 310.0, 320.0]}}
    assert _fx_curve(config, 3, period_offset=2) == [300.0, 310.0, 320.0]


def test_flat_fx_opt_in_remains_flat_with_period_offset() -> None:
    """A construction offset cannot create drift in an explicitly flat fallback."""
    result = _fx_curve({}, 3, allow_flat_fx=True, period_offset=2)
    assert result == [default_fx_lkr_per_usd()] * 3


def test_parametric_peryear_empty_depr_list_raises() -> None:
    """An empty per-year `annual_depr` list is a schema violation."""
    with pytest.raises(ValueError, match="annual_depr list must not be empty"):
        _fx_curve(
            {"fx": {"start_lkr_per_usd": 100.0, "annual_depr": []}},
            3,
        )


# ---------------------------------------------------------------------------
# Case 1c: malformed fx block (lines 100-104)
# ---------------------------------------------------------------------------


def test_malformed_fx_block_missing_curve_and_start_raises() -> None:
    """An fx dict with neither a curve nor a start value raises ValueError."""
    with pytest.raises(ValueError, match="Invalid FX configuration"):
        _fx_curve({"fx": {"unrelated_key": 1}}, 2)


def test_empty_curve_list_falls_through_to_malformed_raise() -> None:
    """An empty curve list is falsy, so it falls through to the malformed raise."""
    with pytest.raises(ValueError, match="Invalid FX configuration"):
        _fx_curve({"fx": {"curve": []}}, 2)


# ---------------------------------------------------------------------------
# Case 2: legacy nested path reached via case-insensitive key (lines 110-138)
#
# `config.get("fx")` is an EXACT lookup, so a title/upper-case "Fx" key is NOT a
# dict to it (returns None) and Case 1 is skipped. `get_nested`, however, resolves
# keys case-insensitively, so the legacy nested branch picks the block up.
# ---------------------------------------------------------------------------


def test_nested_start_with_pct_depreciation() -> None:
    """Nested path: start + annual_depr_pct compounds after pct->decimal."""
    start, pct, years = 100.0, 5.0, 2
    result = _fx_curve(
        {"Fx": {"start_lkr_per_usd": start, "annual_depr_pct": pct}},
        years,
    )
    _approx_eq(result, _geom_curve(start, pct / 100.0, years))


def test_nested_start_with_scalar_depreciation() -> None:
    """Nested path: start + scalar decimal annual_depr compounds geometrically."""
    start, depr, years = 100.0, 0.10, 3
    result = _fx_curve(
        {"Fx": {"start_lkr_per_usd": start, "annual_depr": depr}},
        years,
    )
    _approx_eq(result, _geom_curve(start, depr, years))


def test_nested_start_with_peryear_depr_list() -> None:
    """Nested path: per-year annual_depr list applies and pads distinct rates."""
    start = 100.0
    rates = [0.10, 0.20]
    years = 3
    result = _fx_curve(
        {"Fx": {"start_lkr_per_usd": start, "annual_depr": rates}},
        years,
    )
    # Padded: last rate (0.20) repeats for the final year.
    padded = rates + [rates[-1]] * (years - len(rates))
    expected: List[float] = []
    level = start
    for r in padded:
        expected.append(level)
        level *= 1.0 + r
    _approx_eq(result, expected)


def test_nested_start_without_depreciation_raises_unless_explicit() -> None:
    """Nested path (#2906): start without depreciation fails loud unless explicit 0.0 or opt-in."""
    start, years = 320.0, 3
    with pytest.raises(ValueError, match="FX depreciation missing"):
        _fx_curve({"Fx": {"start_lkr_per_usd": start}}, years)
    assert (
        _fx_curve({"Fx": {"start_lkr_per_usd": start, "annual_depr": 0.0}}, years)
        == [start] * years
    )
    assert (
        _fx_curve({"Fx": {"start_lkr_per_usd": start}}, years, allow_flat_fx=True)
        == [start] * years
    )


def test_nested_peryear_empty_depr_list_raises() -> None:
    """Nested path: an empty per-year annual_depr list raises ValueError."""
    with pytest.raises(ValueError, match="annual_depr list must not be empty"):
        _fx_curve(
            {"Fx": {"start_lkr_per_usd": 100.0, "annual_depr": []}},
            3,
        )


# ---------------------------------------------------------------------------
# Final fallback: no fx block at all (lines 140-150)
# ---------------------------------------------------------------------------


def test_no_fx_block_raises_unless_flat_fx_opt_in() -> None:
    """FIN-6: a missing fx block fails loud by default; the flat config-reference
    fallback is reachable only via the explicit ``allow_flat_fx`` opt-in.

    The expected rate is read from the SAME source of truth the module reads,
    so no FX literal is hardcoded in this test.
    """
    years = 4
    # Fail-loud by default — no silent flat curve for an unindexed-LKR model.
    with pytest.raises(ValueError, match="fx"):
        _fx_curve({}, years)
    # Opt-in restores the flat config-sourced reference rate.
    expected_rate = default_fx_lkr_per_usd()
    result = _fx_curve({}, years, allow_flat_fx=True)
    assert result == [expected_rate] * years
    # Flat curve: every year is the identical reference rate.
    assert len(set(result)) == 1


def test_non_dict_fx_block_raises_unless_flat_fx_opt_in() -> None:
    """A non-dict `fx` value resolves no curve -> fail loud (FIN-6); the flat
    fallback is reachable only with ``allow_flat_fx=True``."""
    years = 2
    # fx is a list -> not a dict (skip Case 1); get_nested can't descend a list
    # (skip Case 2) -> unresolvable -> raises by default.
    config: Dict[str, Any] = {"fx": [1, 2, 3]}
    with pytest.raises(ValueError, match="fx"):
        _fx_curve(config, years)
    expected_rate = default_fx_lkr_per_usd()
    result = _fx_curve(config, years, allow_flat_fx=True)
    assert result == [expected_rate] * years


@pytest.mark.parametrize(
    "bad_fx",
    [
        {"start_lkr_per_usd": 0.0, "annual_depr": 0.03},
        {"start_lkr_per_usd": -100.0, "annual_depr": 0.03},
        {"start_lkr_per_usd": True, "annual_depr": 0.03},
        {"start_lkr_per_usd": float("nan"), "annual_depr": 0.03},
        {"start_lkr_per_usd": 333.79, "annual_depr": True},
        {"start_lkr_per_usd": 333.79, "annual_depr": float("nan")},
        {"start_lkr_per_usd": 333.79, "annual_depr": float("inf")},
        {"start_lkr_per_usd": 333.79, "annual_depr": "not-a-number"},
        {"start_lkr_per_usd": 333.79, "annual_depr": -1.0},
        {"start_lkr_per_usd": 333.79, "annual_depr": [0.03, -1.2]},
        {"start_lkr_per_usd": 333.79, "annual_depr_pct": "not-a-number"},
        {"start_lkr_per_usd": 333.79, "annual_depr_pct": True},
        {"start_lkr_per_usd": 333.79, "annual_depr_pct": float("nan")},
        {"curve": [333.79, 0.0]},
        {"curve": [333.79, float("nan")]},
    ],
)
def test_hostile_non_finite_bool_or_non_positive_fx_inputs_raise(
    bad_fx: Dict[str, Any],
) -> None:
    """Hostile bool, non-numeric, NaN/inf, <=0 spot, or <=-100% depr values fail loud (#2906)."""
    with pytest.raises(ValueError):
        _fx_curve({"fx": bad_fx}, 3)


def test_numpy_bool_and_non_bool_allow_flat_fx_rejected_2906() -> None:
    """A2921-01 / A2921-R2 / N-2921-03: np.bool_ scalars and truthy non-bool allow_flat_fx fail loud."""
    import numpy as np

    from finance.cashflow_v14_fx import _financial_close_spot

    for bad_bool in (np.bool_(True), np.bool_(False), True, False):
        with pytest.raises(ValueError, match="bool|finite numeric"):
            _fx_curve(
                {"fx": {"start_lkr_per_usd": 333.79, "annual_depr": bad_bool}},
                3,
            )
        with pytest.raises(ValueError, match="bool|finite numeric"):
            _fx_curve(
                {"fx": {"start_lkr_per_usd": 333.79, "annual_depr_pct": bad_bool}},
                3,
            )
        with pytest.raises(ValueError, match="bool|finite numeric"):
            _fx_curve(
                {"fx": {"start_lkr_per_usd": bad_bool, "annual_depr": 0.03}},
                3,
            )
        with pytest.raises(ValueError, match="bool|finite numeric"):
            _fx_curve(
                {"fx": {"start_lkr_per_usd": 333.79, "annual_depr": [0.03, bad_bool]}},
                3,
            )
        with pytest.raises(ValueError, match="bool|finite numeric"):
            _fx_curve({"fx": {"curve": [333.79, bad_bool]}}, 3)
        with pytest.raises(ValueError, match="financial-close spot"):
            _financial_close_spot({"fx": {"start_lkr_per_usd": bad_bool}})

    for bad_flag in (1, 0, "yes", np.bool_(True)):
        with pytest.raises(ValueError, match="allow_flat_fx must be a bool"):
            _fx_curve(
                {"fx": {"start_lkr_per_usd": 333.79}},
                3,
                allow_flat_fx=bad_flag,  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="allow_flat_fx must be a bool"):
            _fx_curve({}, 3, allow_flat_fx=bad_flag)  # type: ignore[arg-type]


def test_closed_form_geometric_oracle_and_cfads_responsiveness() -> None:
    """TEST-01 independent closed-form oracle S_t = S_0 * (1 + d)^(t + offset) + 1% driver guard."""
    from pathlib import Path

    from analytics.scenario_loader import load_scenario_config
    from finance.cashflow_v14 import build_annual_rows

    s0 = 333.79
    depr = 0.0589
    offset = 2
    years = 20
    curve = _fx_curve(
        {"fx": {"start_lkr_per_usd": s0, "annual_depr": depr}},
        years,
        period_offset=offset,
    )
    closed_form = [s0 * ((1.0 + depr) ** (t + offset)) for t in range(years)]
    _approx_eq(curve, closed_form)

    lender_path = (
        Path(__file__).resolve().parents[2]
        / "scenarios"
        / "dutchbay_lendercase_2025Q4.yaml"
    )
    base_cfg = dict(load_scenario_config(str(lender_path)))
    stressed_cfg = dict(base_cfg)
    stressed_fx = dict(base_cfg["fx"])
    stressed_fx["annual_depr"] = float(base_cfg["fx"]["annual_depr"]) + 0.01
    stressed_cfg["fx"] = stressed_fx

    base_rows = build_annual_rows(base_cfg)
    stressed_rows = build_annual_rows(stressed_cfg)
    base_cfads_usd = sum(float(r["cfads_usd"]) for r in base_rows)
    stressed_cfads_usd = sum(float(r["cfads_usd"]) for r in stressed_rows)
    assert float(stressed_rows[0]["fx_rate"]) > float(base_rows[0]["fx_rate"])
    assert stressed_cfads_usd < base_cfads_usd
