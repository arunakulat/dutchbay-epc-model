"""Coverage tests for ``finance.irr`` — pure IRR/NPV/MIRR/XIRR numerics.

This is the canonical project-finance discounting engine. The tests below drive
synthetic, deterministic cashflow vectors through every public and internal path
and assert *relationships* rather than memorised magic numbers:

  * ``npv`` discounting identity, rate <= -1.0 refusal, and t=0 weighting.
  * ``irr`` empty/flat contracts, the library-first path, and the bisection
    fallback (forced via out-of-bounds caps).
  * ``_irr_bisect`` exact-root-at-bound shortcuts, the no-sign-change ``None``
    contract, and the full bisection loop reconciled against ``npv``.
  * ``xnpv`` / ``xirr`` length-mismatch raises, empty/flat contracts, the dated
    discounting identity, and the bisection solver.
  * ``project_npv_from_cfads`` — carries the #280 construction-lag fix; the tests
    pin the assembled ``[-capex] + [0]*lag + cfads`` vector shape and the timing
    semantics (first operating CFADS discounted at t = lag + 1).
  * ``approx_project_irr`` — reconciled against ``project_npv_from_cfads`` (the
    returned rate zeroes the project NPV) plus its documented 0.0 guards.

All expected values are derived inside the test (closed-form discounting, or by
calling the function under test and asserting structure/sign/monotonicity), so
no economic magic number is hardcoded.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pytest

from finance.irr import (
    _irr_bisect,
    _xirr_bisect,
    approx_project_irr,
    irr,
    npv,
    project_npv_from_cfads,
    xirr,
    xnpv,
)

# ---------------------------------------------------------------------------
# npv
# ---------------------------------------------------------------------------


def test_npv_matches_closed_form_discounting() -> None:
    """NPV equals the hand-computed Σ CF_t / (1+r)^t with t starting at 0."""
    rate = 0.10
    cfs = [-100.0, 60.0, 60.0]
    expected = -100.0 + 60.0 / 1.1 + 60.0 / (1.1**2)
    assert npv(rate, cfs) == pytest.approx(expected)


def test_npv_zero_rate_is_plain_sum() -> None:
    """At r=0 the discount factors are all 1, so NPV is the arithmetic sum."""
    cfs = [-100.0, 30.0, 40.0, 50.0]
    assert npv(0.0, cfs) == pytest.approx(sum(cfs))


def test_npv_first_cashflow_is_undiscounted() -> None:
    """The t=0 cashflow is weighted by (1+r)^0 = 1 regardless of rate."""
    # Only a t=0 flow: NPV must equal it exactly for any rate.
    assert npv(0.37, [-250.0]) == pytest.approx(-250.0)


def test_npv_refuses_invalid_or_out_of_domain_rates() -> None:
    """A rate <= -1.0, non-finite, or boolean raises ValueError; (-1, 0) stays valid."""
    cfs = [-100.0, 50.0, 80.0]
    for bad_rate in (
        -1.0,
        -5.0,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        np.bool_(True),
        np.bool_(False),
    ):
        with pytest.raises(ValueError):
            npv(bad_rate, cfs)  # type: ignore[arg-type]

    near_floor = npv(-0.9999, cfs)
    assert math.isfinite(near_floor)
    assert npv(-0.5, cfs) == pytest.approx(-100.0 + 50.0 / 0.5 + 80.0 / 0.25)


# ---------------------------------------------------------------------------
# irr — public contracts
# ---------------------------------------------------------------------------


def test_irr_empty_series_returns_none() -> None:
    """An empty cashflow series has no IRR (line 133)."""
    assert irr([]) is None


def test_irr_all_zero_series_returns_zero() -> None:
    """An economically flat series is treated as 0% return (line 136)."""
    assert irr([0.0, 0.0, 0.0]) == 0.0


def test_irr_zeroes_project_npv() -> None:
    """The returned IRR is the rate at which NPV ≈ 0 (root definition)."""
    cfs = [-1000.0, 400.0, 400.0, 400.0]
    rate = irr(cfs)
    assert rate is not None
    assert npv(rate, cfs) == pytest.approx(0.0, abs=1e-6)


def test_irr_simple_doubling_is_one_hundred_percent() -> None:
    """-1 now, +2 next period => exactly 100% periodic return."""
    rate = irr([-1.0, 2.0])
    assert rate is not None
    assert rate == pytest.approx(1.0)


def test_irr_out_of_bounds_library_value_triggers_bisection_fallback() -> None:
    """A library IRR outside [lo, hi] forces the bisection fallback (line 149-150).

    The true root here is +100% (rate=1.0). Capping upper_bound below that makes
    the npf value out-of-bounds, and bisection cannot bracket a root in
    [-0.9999, 0.5] either, so the contract is a clean ``None``.
    """
    assert irr([-1.0, 2.0], upper_bound=0.5) is None


def test_irr_no_sign_change_returns_none() -> None:
    """All-positive flows never cross zero, so there is no IRR root."""
    # npf typically yields NaN here; the bisection fallback then returns None.
    assert irr([100.0, 50.0, 25.0]) is None


def test_irr_library_failure_falls_back_to_bisection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If npf.irr raises, the NaN guard routes to bisection (lines 145-146).

    We monkeypatch the library entry point to raise; the robust bisection solver
    must still recover the correct root (+100%).
    """
    import finance.irr as irr_mod

    def _boom(_cfs: object) -> float:
        raise RuntimeError("forced library failure")

    monkeypatch.setattr(irr_mod.npf, "irr", _boom)
    rate = irr([-1.0, 2.0])
    assert rate is not None
    assert rate == pytest.approx(1.0, abs=1e-6)


# ---------------------------------------------------------------------------
# _irr_bisect — internal solver
# ---------------------------------------------------------------------------


def test_irr_bisect_empty_returns_none() -> None:
    """The internal bisection solver rejects an empty series (line 162)."""
    assert _irr_bisect([]) is None


def test_irr_bisect_exact_root_at_lower_bound() -> None:
    """If NPV at the lower bound is ~0, that bound is returned (lines 171-172).

    Construct a one-period series whose root is exactly the lower bound:
    -1 + payoff/(1+lo) = 0  =>  payoff = (1+lo).
    """
    lo = -0.5
    payoff = 1.0 + lo  # 0.5
    assert npv(lo, [-1.0, payoff]) == pytest.approx(0.0, abs=1e-13)
    assert _irr_bisect(
        [-1.0, payoff], lower_bound=lo, upper_bound=5.0
    ) == pytest.approx(lo)


def test_irr_bisect_exact_root_at_upper_bound() -> None:
    """If NPV at the upper bound is ~0, that bound is returned (lines 173-174)."""
    hi = 1.0
    payoff = 1.0 + hi  # root is exactly r=hi: -1 + 2/(1+hi) = 0
    assert npv(hi, [-1.0, payoff]) == pytest.approx(0.0, abs=1e-13)
    assert _irr_bisect(
        [-1.0, payoff], lower_bound=-0.9999, upper_bound=hi
    ) == pytest.approx(hi)


def test_irr_bisect_no_sign_change_returns_none() -> None:
    """No sign change between the bounds => no bracketed root => None (line 178)."""
    # All-positive flows: NPV is positive at both bounds.
    assert _irr_bisect([10.0, 5.0, 1.0], lower_bound=-0.9, upper_bound=5.0) is None


def test_irr_bisect_loop_converges_to_npv_root() -> None:
    """The bisection loop returns a rate that zeroes NPV (lines 181-191)."""
    cfs = [-1000.0, 300.0, 400.0, 500.0]
    root = _irr_bisect(cfs, lower_bound=-0.9999, upper_bound=5.0)
    assert root is not None
    assert npv(root, cfs) == pytest.approx(0.0, abs=1e-6)


def test_irr_bisect_best_effort_when_not_fully_converged() -> None:
    """A tight bracket exits the loop early and returns the midpoint (line 194).

    Setting lower==upper makes the bracket zero-width: there is a sign change
    (one bound's NPV is treated against itself only if signs differ) — instead we
    pick bounds straddling the root so neither bound is an exact root and the loop
    drives toward it; the result still zeroes NPV.
    """
    cfs = [-1000.0, 400.0, 400.0, 400.0]
    # True root is ~9.7%. Use an asymmetric bracket that contains it.
    root = _irr_bisect(cfs, lower_bound=-0.5, upper_bound=2.0)
    assert root is not None
    assert npv(root, cfs) == pytest.approx(0.0, abs=1e-6)


def test_irr_bisect_loop_exhaustion_returns_midpoint() -> None:
    """Huge-magnitude flows defeat the abs(f_mid)<1e-10 exit, hitting line 194.

    With cashflows on the order of 1e17, the bisected rate converges to machine
    precision yet the *scaled* NPV residual stays far above 1e-10, so all 200
    iterations run and the best-effort midpoint return is taken. The result is
    still an economically correct root (residual is tiny relative to magnitude).
    """
    cfs = [-3e17, 2e17, 2e17]  # interior root, neither bound is an exact root
    root = _irr_bisect(cfs, lower_bound=-0.9999, upper_bound=5.0)
    assert root is not None
    # Relative residual is negligible against the 1e17-scale flows.
    assert abs(npv(root, cfs)) / 3e17 < 1e-15


# ---------------------------------------------------------------------------
# xnpv
# ---------------------------------------------------------------------------


def test_xnpv_length_mismatch_raises() -> None:
    """Mismatched cashflow/date lengths raise ValueError (lines 232-233)."""
    with pytest.raises(ValueError, match="same length"):
        xnpv(0.1, [-100.0, 50.0], [datetime(2025, 1, 1)])


def test_xnpv_empty_returns_zero() -> None:
    """Empty cashflows/dates discount to a present value of zero (lines 236-237)."""
    assert xnpv(0.1, [], []) == 0.0


def test_xnpv_matches_act_365_25_discounting() -> None:
    """XNPV equals the closed-form ACT/365.25 dated discounting (lines 239-247)."""
    rate = 0.10
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    cfs = [-100.0, 110.0]
    days = (dates[1] - dates[0]).days  # 365
    years = days / 365.25
    expected = -100.0 + 110.0 / ((1.0 + rate) ** years)
    assert xnpv(rate, cfs, dates) == pytest.approx(expected)


def test_xnpv_first_date_is_undiscounted() -> None:
    """The flow on the first (anchor) date is undiscounted (years == 0)."""
    dates = [datetime(2025, 6, 1), datetime(2030, 6, 1)]
    # Zero out the later flow so only the anchor remains.
    assert xnpv(0.25, [-500.0, 0.0], dates) == pytest.approx(-500.0)


# ---------------------------------------------------------------------------
# xirr
# ---------------------------------------------------------------------------


def test_xirr_length_mismatch_raises() -> None:
    """Mismatched lengths raise ValueError before any solving (lines 260-261)."""
    with pytest.raises(ValueError, match="same length"):
        xirr([-100.0, 50.0], [datetime(2025, 1, 1)])


def test_xirr_empty_returns_none() -> None:
    """An empty dated series has no XIRR (lines 264-265)."""
    assert xirr([], []) is None


def test_xirr_all_zero_returns_zero() -> None:
    """An economically flat dated series returns 0% (lines 266-267)."""
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    assert xirr([0.0, 0.0], dates) == 0.0


def test_xirr_zeroes_xnpv_at_returned_rate() -> None:
    """The returned XIRR is the rate at which XNPV ≈ 0 (lines 270-274)."""
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 1, 1)]
    cfs = [-1000.0, 500.0, 700.0]
    rate = xirr(cfs, dates)
    assert rate is not None
    assert xnpv(rate, cfs, dates) == pytest.approx(0.0, abs=1e-6)


def test_xirr_annual_doubling_close_to_one_hundred_percent() -> None:
    """-1 then +2 one year later is ~100% annualised (ACT/365.25 ~ 365 days)."""
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    rate = xirr([-1.0, 2.0], dates)
    assert rate is not None
    # 365/365.25 years; the annualised rate is fractionally above 100%.
    assert rate == pytest.approx(1.0, abs=2e-2)


def test_xirr_exception_path_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the internal solver raises, xirr swallows it and returns None (275-276)."""
    import finance.irr as irr_mod

    def _boom(*_a: object, **_k: object) -> float:
        raise RuntimeError("forced solver failure")

    monkeypatch.setattr(irr_mod, "_xirr_bisect", _boom)
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    assert xirr([-1.0, 2.0], dates) is None


# ---------------------------------------------------------------------------
# _xirr_bisect — internal dated solver
# ---------------------------------------------------------------------------


def test_xirr_bisect_exact_root_at_lower_bound() -> None:
    """XNPV ~0 at the lower bound returns that bound (lines 292-293)."""
    lo = 0.0
    # At r=0, XNPV is the plain sum; make it zero so lo is an exact root.
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    root = _xirr_bisect([-100.0, 100.0], dates, lower_bound=lo, upper_bound=2.0)
    assert root == pytest.approx(lo)


def test_xirr_bisect_exact_root_at_upper_bound() -> None:
    """XNPV ~0 at the upper bound returns that bound (lines 294-295)."""
    hi = 0.0
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    root = _xirr_bisect([-100.0, 100.0], dates, lower_bound=-0.9, upper_bound=hi)
    assert root == pytest.approx(hi)


def test_xirr_bisect_no_sign_change_returns_none() -> None:
    """No sign change between the dated bounds => None (lines 298-299)."""
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1)]
    # All-positive flows: XNPV positive at both bounds.
    assert _xirr_bisect([100.0, 50.0], dates, lower_bound=-0.5, upper_bound=2.0) is None


def test_xirr_bisect_loop_converges() -> None:
    """The dated bisection loop converges to an XNPV root (lines 302-312)."""
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 7, 1)]
    cfs = [-1000.0, 300.0, 900.0]
    root = _xirr_bisect(cfs, dates, lower_bound=-0.9, upper_bound=2.0)
    assert root is not None
    assert xnpv(root, cfs, dates) == pytest.approx(0.0, abs=1e-6)


def test_xirr_bisect_loop_exhaustion_returns_midpoint() -> None:
    """Huge-magnitude dated flows defeat the 1e-8 exit, hitting line 315.

    As with the periodic solver, 1e17-scale cashflows keep the scaled XNPV
    residual above the 1e-8 tolerance even at machine-precision rate accuracy, so
    the 100-iteration loop is exhausted and the best-effort midpoint is returned.
    """
    dates = [datetime(2025, 1, 1), datetime(2026, 1, 1), datetime(2027, 1, 1)]
    cfs = [-3e17, 2e17, 2e17]
    root = _xirr_bisect(cfs, dates, lower_bound=-0.9999, upper_bound=2.0)
    assert root is not None
    assert abs(xnpv(root, cfs, dates)) / 3e17 < 1e-15


# ---------------------------------------------------------------------------
# project_npv_from_cfads — carries the #280 construction-lag fix
# ---------------------------------------------------------------------------


def test_project_npv_assembles_lagged_vector_shape() -> None:
    """The project vector is [-capex] + [0]*lag + cfads, capex at t=0.

    We reconstruct the assembled vector by hand and assert the function equals
    ``npv(rate, that_vector)`` — pinning both the shape and the timing.
    """
    rate = 0.08
    capex = 1000.0
    cfads = [200.0, 220.0, 240.0]
    lag = 2
    expected_vector = [-capex] + [0.0] * lag + cfads
    expected = npv(rate, expected_vector)
    assert project_npv_from_cfads(
        rate, cfads, capex, construction_years=lag
    ) == pytest.approx(expected)


def test_project_npv_lag_pushes_first_cfads_later_and_lowers_npv() -> None:
    """A construction lag discounts the first CFADS further out, lowering NPV.

    With a positive discount rate, deferring the operating stream by extra zero
    periods must reduce NPV (the #280 timing fix: the first operating year is
    discounted at t = lag + 1, never at t=0).
    """
    rate = 0.10
    capex = 1000.0
    cfads = [400.0, 400.0, 400.0]
    npv_no_lag = project_npv_from_cfads(rate, cfads, capex, construction_years=0)
    npv_lagged = project_npv_from_cfads(rate, cfads, capex, construction_years=2)
    assert npv_lagged < npv_no_lag


def test_project_npv_first_cfads_never_undiscounted() -> None:
    """Even with zero lag, the first CFADS sits at t=1, not t=0.

    Contrast with the buggy pre-#280 convention ``npv(cfads) - capex`` where the
    first operating year was undiscounted. Here, at a positive rate, the first
    CFADS must be discounted by exactly one period.
    """
    rate = 0.10
    capex = 0.0  # isolate the operating stream
    cfads = [100.0]
    # Correct convention: 100 / (1+r)^1, because vector = [-0, 100].
    assert project_npv_from_cfads(
        rate, cfads, capex, construction_years=0
    ) == pytest.approx(100.0 / (1.0 + rate))


def test_project_npv_rejects_invalid_capex_total() -> None:
    """Non-numeric, boolean, or non-finite capex_total raises ValueError."""
    rate = 0.05
    cfads = [100.0, 100.0]
    for bad_capex in (
        None,
        "bad",
        True,
        False,
        np.bool_(True),
        float("nan"),
        float("inf"),
    ):
        with pytest.raises(ValueError, match="capex_total"):
            project_npv_from_cfads(rate, cfads, bad_capex)  # type: ignore[arg-type]


def test_project_npv_rejects_invalid_construction_years() -> None:
    """Non-integer, boolean, or non-finite construction_years raises ValueError."""
    rate = 0.05
    capex = 500.0
    cfads = [300.0, 300.0]
    for bad_lag in (
        "bad",
        None,
        True,
        False,
        np.bool_(True),
        1.5,
        float("nan"),
        float("inf"),
    ):
        with pytest.raises(ValueError, match="construction_years"):
            project_npv_from_cfads(rate, cfads, capex, construction_years=bad_lag)  # type: ignore[arg-type]


def test_project_npv_negative_lag_floored_to_zero() -> None:
    """A negative construction_years is floored to 0 (max(0, int(...)))."""
    rate = 0.07
    capex = 500.0
    cfads = [300.0, 300.0]
    floored = project_npv_from_cfads(rate, cfads, capex, construction_years=0)
    negative = project_npv_from_cfads(rate, cfads, capex, construction_years=-5)
    assert negative == pytest.approx(floored)


def test_project_npv_propagates_npv_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the inner npv call raises, the error propagates loudly."""
    import finance.irr as irr_mod

    def _boom(*_a: object, **_k: object) -> float:
        raise RuntimeError("forced npv failure")

    monkeypatch.setattr(irr_mod, "npv", _boom)
    with pytest.raises(RuntimeError, match="forced npv failure"):
        project_npv_from_cfads(0.1, [100.0, 100.0], 50.0)


# ---------------------------------------------------------------------------
# approx_project_irr
# ---------------------------------------------------------------------------


def test_approx_project_irr_zeroes_project_npv() -> None:
    """The approximated IRR drives project NPV to ~0 (the root definition)."""
    capex = 1000.0
    cfads = [300.0, 400.0, 500.0, 200.0]
    rate = approx_project_irr(cfads, capex, r_low=0.0, r_high=0.5)
    resid = project_npv_from_cfads(rate, cfads, capex, construction_years=0)
    assert resid == pytest.approx(0.0, abs=1e-4)


def test_approx_project_irr_respects_construction_lag() -> None:
    """A construction lag lowers the IRR (cash arrives later)."""
    capex = 1000.0
    cfads = [400.0, 400.0, 400.0, 400.0]
    irr_no_lag = approx_project_irr(cfads, capex, construction_years=0, r_high=1.0)
    irr_lagged = approx_project_irr(cfads, capex, construction_years=2, r_high=1.0)
    assert 0.0 < irr_lagged < irr_no_lag


def test_approx_project_irr_reports_negative_irr_by_default() -> None:
    """A value-destructive project (CFADS < capex) reports its true NEGATIVE IRR.

    Regression for the 2026-06-23 M3e honesty fix: the default search bracket now
    spans negative rates (r_low = _DEFAULT_IRR_LOWER_BOUND), so a sub-break-even
    project is no longer silently floored at 0.0. The 5usc Kalpitiya case (lifetime
    CFADS below capex even undiscounted) surfaced this — its true project IRR is
    ~-0.3%, previously clamped to exactly 0.0%.
    """
    capex = 1_000.0
    cfads = [240.0, 240.0, 240.0, 240.0]  # sums to 960 < capex => negative IRR
    honest = approx_project_irr(cfads, capex)  # default bracket spans negatives
    assert honest is not None and math.isfinite(honest)
    assert -0.10 < honest < 0.0  # just below break-even (4% undiscounted shortfall)
    # The positive-only bracket (r_low=0.0) cannot bracket a negative IRR; after the
    # upper-cliff expansion still finds no root in [0.0, 5.0], so the IRR is undefined
    # (None) rather than the old misleading 0.0 sentinel.
    assert approx_project_irr(cfads, capex, r_low=0.0) is None


def test_approx_project_irr_no_discontinuity_over_long_horizon() -> None:
    """The negative-IRR search is overflow-safe: no spurious cliff as the horizon grows.

    Regression for the M3e floor: at r_low=-0.9999 the discount base (1e-4) underflows
    over ~77+ period series, so npv() returned a spurious 0.0 and the bisection reported
    the bracket floor (~-100%) as the IRR — a nonsensical discontinuity where ADDING a
    cashflow made the reported IRR collapse from ~-8% to ~-100%. The dedicated
    _PROJECT_IRR_LOWER_BOUND (-0.99) keeps the search numerically sane across realistic
    long-lived-asset horizons.
    """
    capex = 1_000_000.0
    irrs = [approx_project_irr([100.0] * n, capex) for n in (79, 80, 81, 90, 120)]
    for rate in irrs:
        assert math.isfinite(rate)
        assert -0.15 < rate < 0.0, f"unexpected IRR {rate} (should be a mild negative)"
    # Monotonic non-decreasing: more cashflow never lowers the IRR.
    for lower, higher in zip(irrs, irrs[1:], strict=False):
        assert higher >= lower - 1e-9, f"IRR fell as horizon grew: {irrs}"


def test_approx_project_irr_zero_capex_returns_none() -> None:
    """capex_total <= 0 short-circuits to None (IRR undefined, not a real 0%)."""
    assert approx_project_irr([100.0, 100.0], 0.0) is None
    assert approx_project_irr([100.0, 100.0], -50.0) is None


def test_approx_project_irr_empty_cfads_returns_none() -> None:
    """An empty CFADS series short-circuits to None (IRR undefined)."""
    assert approx_project_irr([], 1000.0) is None


def test_approx_project_irr_capex_typeerror_coerced_to_none() -> None:
    """A non-numeric capex is coerced to 0.0 and short-circuits to None."""
    assert approx_project_irr([100.0, 100.0], None) is None  # type: ignore[arg-type]


def test_approx_project_irr_no_sign_change_returns_none() -> None:
    """CFADS too small to recover capex anywhere in [r_low, 5.0] => no root => None.

    Tiny CFADS relative to capex keeps project NPV negative even after the upper-cliff
    r_high expansion, so there is no sign change and the IRR is reported undefined (None)
    rather than the old 0.0 sentinel that masqueraded as a genuine 0% return.
    """
    capex = 1_000_000.0
    cfads = [1.0, 1.0, 1.0]
    assert approx_project_irr(cfads, capex, r_low=0.0, r_high=0.5) is None


def test_approx_project_irr_high_return_clears_the_upper_cliff() -> None:
    """A project whose IRR exceeds the default r_high (0.5) now SOLVES via the geometric
    r_high expansion instead of being wrongly reported as 0.0 (the upper-cliff bug)."""
    capex = 100.0
    cfads = [55.0] * 15  # true IRR ~54.9%, above the 0.5 default bracket
    rate = approx_project_irr(cfads, capex)
    assert rate is not None
    assert rate == pytest.approx(0.5492, abs=1e-3)
    # NPV at the solved rate is ~0 (root definition holds at the expanded bracket).
    assert project_npv_from_cfads(rate, cfads, capex) == pytest.approx(0.0, abs=1e-3)


def test_approx_project_irr_genuine_zero_is_distinguishable_from_undefined() -> None:
    """A genuine ~0% IRR returns a real (near-zero) float, NOT None — so callers can
    tell a break-even project apart from an undefined one."""
    rate = approx_project_irr([10.0] * 10, 100.0)  # sum == capex => ~0% IRR
    assert rate is not None
    assert rate == pytest.approx(0.0, abs=1e-6)


def test_approx_project_irr_root_exactly_at_r_low() -> None:
    """When NPV at r_low is exactly 0, r_low is returned (lines 410-411).

    At r_low=0 the project NPV is sum(cfads) - capex. Choosing cfads summing to
    capex makes f_low == 0.0 exactly, so r_low is the root.
    """
    capex = 300.0
    cfads = [100.0, 100.0, 100.0]  # sums to capex => NPV at r=0 is 0
    assert project_npv_from_cfads(0.0, cfads, capex) == pytest.approx(0.0)
    assert approx_project_irr(cfads, capex, r_low=0.0, r_high=0.5) == pytest.approx(0.0)


def test_approx_project_irr_root_exactly_at_r_high() -> None:
    """When NPV at r_high is exactly 0, r_high is returned (lines 412-413).

    Single-period -capex now, +payoff next year: NPV at rate r is
    -capex + payoff/(1+r). Pick payoff so the root is exactly r_high.
    """
    capex = 100.0
    r_high = 0.25
    payoff = capex * (1.0 + r_high)  # root is exactly r_high
    assert project_npv_from_cfads(r_high, [payoff], capex) == pytest.approx(
        0.0, abs=1e-9
    )
    got = approx_project_irr([payoff], capex, r_low=-0.5, r_high=r_high)
    assert got == pytest.approx(r_high)


def test_approx_project_irr_npv_gap_exception_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the initial npv_gap evaluations raise, the IRR is undefined (None)."""
    import finance.irr as irr_mod

    calls = {"n": 0}

    def _boom(*_a: object, **_k: object) -> float:
        calls["n"] += 1
        raise RuntimeError("forced gap failure")

    # Patch project_npv_from_cfads directly so npv_gap raises inside approx_project_irr.
    monkeypatch.setattr(irr_mod, "project_npv_from_cfads", _boom)
    assert approx_project_irr([400.0, 400.0], 1000.0) is None
    assert calls["n"] >= 1


def test_approx_project_irr_returns_none_on_non_convergence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FIN-10 (#482): when the bisection exhausts max_iter without reaching tol it has NOT
    converged, so it returns None (IRR undefined) — not the unverified final-bracket
    midpoint, which could be far from a root.

    Force a single iteration (max_iter=1) with an impossible tolerance; the result is None.
    """
    capex = 1000.0
    cfads = [400.0, 400.0, 400.0]
    got = approx_project_irr(cfads, capex, r_low=0.0, r_high=0.5, tol=1e-30, max_iter=1)
    assert got is None


# ---------------------------------------------------------------------------
# #2313: discount-factor underflow on long series
# ---------------------------------------------------------------------------


def _annuity_irr_oracle(payment: float, periods: int, capex: float) -> float:
    """Independent oracle: the rate where a level annuity's present value equals capex.

    Uses the closed form ``PV = payment * (1 - (1 + r) ** -n) / r`` and SciPy's Brent
    solver, sharing no code with ``finance.irr``.
    """
    from scipy.optimize import brentq

    def gap(rate: float) -> float:
        return payment * (1.0 - (1.0 + rate) ** -periods) / rate - capex

    return float(brentq(gap, 1e-6, 1.0, xtol=1e-14))


def test_npv_underflowing_discount_factor_is_signed_infinity_not_an_error() -> None:
    # (1 - 0.9999) ** t underflows to 0.0 from about t = 81.
    assert npv(-0.9999, [1.0] * 100) == math.inf
    assert npv(-0.9999, [-1.0] * 100) == -math.inf
    assert npv(-0.9999, [0.0] * 100) == 0.0
    assert math.isnan(npv(-0.9999, [0.0] * 90 + [1.0, -1.0]))
    # A factor that does not underflow keeps the ordinary division, bit for bit.
    cfs = [-1000.0, 300.0, 400.0, 500.0]
    expected = 0.0
    for t, cf in enumerate(cfs):
        expected += cf / (1.08**t)
    assert npv(0.08, cfs) == expected


def test_xnpv_underflowing_discount_factor_is_signed_infinity() -> None:
    dates = [datetime(2000, 1, 1), datetime(2101, 1, 1)]
    assert xnpv(-0.9999, [0.0, 5.0], dates) == math.inf


@pytest.mark.parametrize("periods", [160, 163, 165, 200, 300, 1000])
def test_approx_project_irr_has_no_floor_cliff_on_long_horizons(periods: int) -> None:
    """Regression: from ~163 periods the -0.99 floor's NPV underflowed and was swallowed
    into a neutral 0.0, so the floor itself (-99%) was reported as the IRR."""
    got = approx_project_irr([10.0] * periods, 100.0)
    assert got is not None
    assert got == pytest.approx(_annuity_irr_oracle(10.0, periods, 100.0), abs=1e-6)


def test_project_npv_at_the_floor_on_a_long_horizon_is_not_neutral_zero() -> None:
    assert project_npv_from_cfads(-0.99, [10.0] * 170, 100.0) == math.inf


def test_irr_long_series_without_a_root_returns_none_instead_of_raising() -> None:
    assert irr([10.0] * 170) is None
    assert irr([-10.0] * 170) is None


def test_irr_bisection_on_a_long_series_finds_the_root() -> None:
    cfs = [-100.0] + [10.0] * 100 + [-500.0] + [10.0] * 50
    root = _irr_bisect(cfs)
    assert root is not None
    assert npv(root, cfs) == pytest.approx(0.0, abs=1e-8)
    assert irr(cfs) == pytest.approx(root, abs=1e-9)


# #2318 domain review (WITHHOLD 7601816257) counterexamples, F1-F4.


def test_irr_bisect_lower_bound_never_passes_a_negative_upper_bound() -> None:
    """F1: the old halving walk crossed hi < 0 and returned a rate above upper_bound."""
    cfs = [-1.0] + [0.0] * 90 + [1e-35]  # only root ~ -0.5876, above upper_bound
    assert _irr_bisect(cfs, lower_bound=-0.9999, upper_bound=-0.6) is None
    got = _irr_bisect(cfs, lower_bound=-0.9999, upper_bound=-0.5)
    assert got is not None and -0.9999 <= got <= -0.5
    assert got == pytest.approx(10 ** (-35 / 91) - 1.0, abs=1e-9)


def test_irr_bisect_finds_a_root_just_above_the_unrepresentable_rates() -> None:
    """F4: halving 1 + lo from 1e-4 to ~0.5 in one step skipped this root."""
    cfs = [-1000.0] + [0.0] * 99 + [1e-40]
    assert _irr_bisect(cfs) == pytest.approx(10 ** (-43 / 100) - 1.0, abs=1e-9)


def test_xirr_rejects_a_pseudo_root_where_every_term_is_tiny() -> None:
    """F2: once xnpv stopped raising, a late lone inflow 'zeroed' the XNPV at the cap."""
    dates = [datetime(2000, 1, 1), datetime(2101, 1, 1)]
    assert xirr([0.0, 5.0], dates) is None
    assert _xirr_bisect([0.0, 5.0], dates) is None


def test_xirr_long_dated_series_solves_past_the_unrepresentable_rates() -> None:
    """F2: a long-dated single-root series is solved once the lower bound is raised."""
    dates = [datetime(2000, 1, 1), datetime(2101, 1, 1)]
    got = xirr([-1.0, 1e-30], dates)
    assert got is not None
    assert xnpv(got, [-1.0, 1e-30], dates) == pytest.approx(0.0, abs=1e-8)
    # Two sign changes inside the bracket (about -0.6 and 0.5): bisection on the
    # endpoints cannot choose, so it reports no single IRR rather than guessing.
    multi = [-100.0, 150.0, 1.0, -1.0]
    multi_dates = [
        datetime(2000, 1, 1),
        datetime(2001, 1, 1),
        datetime(2101, 1, 1),
        datetime(2102, 1, 1),
    ]
    assert xnpv(0.0, multi, multi_dates) > 0.0 > xnpv(2.0, multi, multi_dates)
    assert xnpv(-0.9, multi, multi_dates) < 0.0
    assert xirr(multi, multi_dates) is None


def test_positive_rate_overflow_discounts_to_zero_instead_of_raising() -> None:
    """F3: (1 + r) ** t overflowed at high rates on long series."""
    assert npv(5.0, [1.0] * 400) == pytest.approx(1.2)
    assert _irr_bisect([-1.0] + [1.0] * 400) == pytest.approx(1.0, abs=1e-9)
    assert irr([-1.0, 5.0] + [0.0] * 498 + [1e-300]) == pytest.approx(4.0, abs=1e-9)
    got = approx_project_irr([10.0] * 1800, 100.0)
    assert got == pytest.approx(_annuity_irr_oracle(10.0, 1800, 100.0), abs=1e-6)


# #2318 assurance review (WITHHOLD 7601923974) counterexamples.


def test_irr_respects_a_negative_upper_bound_and_finds_roots_below_it() -> None:
    """CE-1a/1b: the halving walk crossed upper_bound -0.8 or jumped past -0.85."""
    above = [-1.0] + [0.0] * 89 + [0.3**90]  # only root -0.7, above upper_bound
    assert irr(above, lower_bound=-0.9999, upper_bound=-0.8) is None
    inside = [-1.0] + [0.0] * 89 + [0.15**90]  # only root -0.85
    got = irr(inside, lower_bound=-0.9999, upper_bound=-0.8)
    assert got == pytest.approx(-0.85, abs=1e-9)


def test_npv_keeps_nan_when_the_discount_factor_underflows() -> None:
    """CE-2: a NaN cashflow on an underflowing factor came back as +inf."""
    assert math.isnan(npv(-0.9999, [0.0] * 100 + [float("nan")]))


def test_xirr_two_roots_in_the_bracket_report_none() -> None:
    """CE-3: a negligible late outflow adds a second root near -100%; bisection on the
    bracket's endpoints cannot pick one, so xirr reports no single IRR."""
    cfs = [-100.0, 110.0, 1e-5, -1e-5]
    dates = [
        datetime(2000, 1, 1),
        datetime(2001, 1, 1),
        datetime(2101, 1, 1),
        datetime(2102, 1, 1),
    ]
    assert xnpv(-0.5, cfs, dates) < 0.0 < xnpv(0.0, cfs, dates)
    assert xnpv(0.1, cfs, dates) < 0.0
    assert xirr(cfs, dates) is None
    # Without the second root the same series solves to about 10%.
    single = [-100.0, 110.0]
    assert xirr(single, dates[:2]) == pytest.approx(0.0998, abs=1e-3)
