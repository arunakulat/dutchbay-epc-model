"""Investment-grade IRR/NPV calculations with configurable bounds.

This module provides the core discounting and IRR engines for the v14 stack
with support for project-specific validation bounds (YAML-driven when provided).

Features
--------
- Periodic NPV/IRR for regular (e.g. annual) cashflows.
- Date-aware XNPV/XIRR for irregular cashflow timing.
- Configurable search bounds for project-specific risk tolerance.
- Robust IRR solvers with:
  - Guardrails on the rate search interval.
  - Fallback bisection methods when library routines fail.
  - Graceful handling of NaN / non-bracketing cases.

These helpers are intended to be reused by:
- analytics.core.metrics (project/equity NPV & IRR),
- finance.equity_v14 (equity performance),
- Monte Carlo, sensitivity, and optimizer modules.

Author: DutchBay V14 Team
Version: 2.0 (YAML-configurable bounds)
"""

from __future__ import annotations

import math
import numbers
from datetime import datetime
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

import numpy_financial as npf

# Conservative mathematical defaults (used when no config provided)
# These are numerical stability guards, not business rules
_DEFAULT_IRR_LOWER_BOUND = -0.9999  # Prevents division by zero at -100%
_DEFAULT_IRR_UPPER_BOUND = 5.0  # 500% p.a. numerical stability cap
_DEFAULT_XIRR_UPPER_BOUND = 2.0  # 200% p.a. cap for dated cashflows

# Lower bound for the bespoke project-IRR bisection (approx_project_irr). Kept off the
# theoretical -100% floor on purpose: at -0.9999 the discount base (1+r)=1e-4 underflows
# over long CFADS series (~77+ periods), so npv() collapses to a spurious 0.0 and the
# bisection mistakes the bracket floor for an exact root. -0.99 is already "essentially
# total loss" (no real project IRR sits below it; DutchBay's are in [-3%, +6%]) and stays
# numerically safe out to ~150 periods.
_PROJECT_IRR_LOWER_BOUND = -0.99

# Rate-width convergence for approx_project_irr's bisection (#1494). ``tol`` is an absolute
# NPV tolerance in currency units, and on a large project the NPV slope near the root is
# large enough (about 1e9 USD per unit of rate on a USD 500m capex) that 50 halvings pin the
# rate to ~1e-15 while |NPV| at the midpoint can still exceed ``tol``. A bracket that still
# straddles a sign change and is narrower than this holds a root within half its width (the
# NPV is continuous on the search range), so its midpoint is the root to well below any
# reported precision. Only reached once ``max_iter`` is exhausted.
_PROJECT_IRR_RATE_TOL = 1e-10


# ============================================================================
# Internal helpers
# ============================================================================


def _normalize_cashflows(cashflows: Iterable[float]) -> List[float]:
    """Return cashflows as a list of floats, rejecting boolean elements."""
    out: List[float] = []
    for idx, x in enumerate(cashflows):
        if isinstance(x, bool) or (
            type(x).__name__ in ("bool", "bool_")
            and type(x).__module__.startswith("numpy")
        ):
            raise ValueError(f"cashflows[{idx}] must be numeric, not bool ({x!r})")
        out.append(float(x))
    return out


def _validate_solver_bounds(lower_bound: Any, upper_bound: Any) -> Tuple[float, float]:
    """Validate IRR/XIRR bisection bounds: both finite > -1.0 and ``lo < hi``."""
    lo = _validate_discount_rate(lower_bound, name="lower_bound")
    hi = _validate_discount_rate(upper_bound, name="upper_bound")
    if lo >= hi:
        raise ValueError(
            f"lower_bound ({lo}) must be strictly less than upper_bound ({hi})"
        )
    return lo, hi


def _near_zero_has_trivial_root(cfs: Sequence[float]) -> bool:
    """Return True iff an all-near-zero series is identically zero or changes sign."""
    if all(cf == 0.0 for cf in cfs):
        return True
    return any(cf < 0.0 for cf in cfs) and any(cf > 0.0 for cf in cfs)


def _all_near_zero(cashflows: Sequence[float], tol: float = 1e-12) -> bool:
    """True if all cashflows are economically zero."""
    return all(abs(cf) < tol for cf in cashflows)


def _validate_real_scalar(value: Any, name: str) -> float:
    """Validate that ``value`` is a finite non-boolean real scalar."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a finite real number; got {value!r}")
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} overflows float64: {value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be a finite real number; got {value!r}")
    return numeric


def _validate_discount_rate(rate: Any, name: str = "rate") -> float:
    """Validate that ``rate`` is a finite non-boolean real scalar strictly > -1.0."""
    numeric = _validate_real_scalar(rate, name)
    if numeric <= -1.0:
        raise ValueError(
            f"{name} must be a finite real number greater than -1.0; got {rate!r}"
        )
    return numeric


def _validate_construction_years(value: Any) -> int:
    """Validate that ``construction_years`` is a non-boolean integer count."""
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"construction_years must be a finite integer; got {value!r}")
    return max(0, int(value))


def _discounted(cf: float, base: Any, exponent: float) -> Any:
    """Return ``cf / base ** exponent``, the discounted value of one cashflow (#2313).

    The discount factor can leave the float range on long series. Near -100% it
    underflows to exactly ``0.0``; the term's true value is then beyond the float range,
    so it is returned as a signed infinity (``0.0`` for a zero cashflow) instead of
    raising ``ZeroDivisionError``. At high rates the factor overflows; the term's true
    value is then below the float range, so it is returned as a signed zero instead of
    raising ``OverflowError``. Callers treat a non-finite NPV as "not evaluable at this
    rate" and move their bracket (see :func:`_finite_lower_bound`). Whenever the factor
    is representable the ordinary division runs, so every value that was returned
    before is unchanged. A negative base with a fractional exponent keeps Python's
    complex result, as before.
    """
    try:
        factor = base**exponent
    except OverflowError:
        return cf / math.inf
    if factor == 0.0:
        if cf != cf:  # NaN stays NaN
            return cf
        return 0.0 if cf == 0.0 else math.copysign(math.inf, cf)
    return cf / factor


def _finite_lower_bound(
    f: Callable[[float], float], lo: float, hi: float, f_lo: float
) -> Optional[Tuple[float, float]]:
    """Return the lowest rate in ``[lo, hi]`` where ``f`` is finite, with its value.

    An NPV is not representable near -100% on long series (an infinite term, or NaN
    where infinite terms of both signs meet; #2313). Terms shrink as the rate rises, so
    the representable rates form an interval ending at ``hi``. This bisects for its lower
    end without ever passing ``hi``, so a search bracket is only narrowed by the
    non-representable rates and never inverted. ``None`` when ``f(hi)`` is not finite.
    """
    if math.isfinite(f_lo):
        return lo, f_lo
    f_hi = f(hi)
    if not math.isfinite(f_hi):
        return None
    a, b, f_b = lo, hi, f_hi
    for _ in range(200):
        mid = 0.5 * (a + b)
        if not a < mid < b:
            break
        f_mid = f(mid)
        if math.isfinite(f_mid):
            b, f_b = mid, f_mid
        else:
            a = mid
    return b, f_b


def _have_opposite_signs(a: float, b: float) -> bool:
    """True if a and b have opposite signs."""
    return (a < 0.0 < b) or (b < 0.0 < a)


def _irr_normalization_overflows(cashflows: Sequence[float]) -> bool:
    """Detect a nonfinite companion coefficient from finite float cashflows.

    numpy-financial 1.0.0 passes reversed cashflows to ``np.roots``, which
    trims end zeros and divides by the last nonzero cashflow. An infinite
    coefficient necessarily fails NumPy's finite-matrix check before eigvals.
    Python float division detects that same overflow without emitting a warning;
    successful polynomial solves and the later root-to-rate conversion are untouched.
    """
    nonzero = [cf for cf in cashflows if cf != 0.0]
    if len(nonzero) < 2 or not all(math.isfinite(cf) for cf in nonzero):
        return False
    leading = nonzero[-1]
    return any(not math.isfinite(cf / leading) for cf in nonzero[:-1])


# ============================================================================
# PERIODIC NPV/IRR (Standard Regular Cashflows)
# ============================================================================


def npv(rate: float, cashflows: Sequence[float]) -> float:
    """Classic periodic Net Present Value using simple discounting.

    Formula: NPV = Σ(CF_t / (1 + r)^t) for t = 0, 1, 2, ...

    Parameters
    ----------
    rate:
        Periodic discount rate (e.g. annual WACC as decimal, 0.10 = 10%).
        Must be a finite non-boolean real number strictly greater than -1.0.
    cashflows:
        Sequence of cashflows where index = period number, starting at 0.

    Returns
    -------
    float
        Present value of the cashflow series at the given rate.

    Raises
    ------
    ValueError
        If ``rate`` is non-numeric, boolean, non-finite, or ``<= -1.0``.

    Note
    ----
    All intermediate calculations use float64 for precision.
    """
    r = _validate_discount_rate(rate, name="rate")
    cfs = _normalize_cashflows(cashflows)

    total = 0.0
    for t, cf in enumerate(cfs):
        total += _discounted(cf, 1.0 + r, float(t))
    return total


def irr(
    cashflows: Sequence[float],
    lower_bound: Optional[float] = None,
    upper_bound: Optional[float] = None,
) -> Optional[float]:
    """Periodic Internal Rate of Return with configurable bounds.

    Tries numpy_financial.irr first (fast), then falls back to robust
    bisection-based solver if needed (reliable).

    Parameters
    ----------
    cashflows:
        Sequence of periodic cashflows (negative = investment, positive = return).
    lower_bound:
        Minimum acceptable IRR (default: -0.9999).
        Override from YAML config for project-specific risk tolerance.
    upper_bound:
        Maximum acceptable IRR (default: 5.0).
        Override from YAML config for project-specific return caps.

    Returns
    -------
    Optional[float]
        IRR as a decimal (e.g. 0.12 for 12%) or None if no valid root exists.

    Notes
    -----
    - Returns 0.0 for economically flat series (all cashflows ≈ 0)
    - Returns None for empty series or when no sign change exists
    - Hybrid approach: library first (performance), bisection fallback (robustness)
    """
    lo, hi = _validate_solver_bounds(
        lower_bound if lower_bound is not None else _DEFAULT_IRR_LOWER_BOUND,
        upper_bound if upper_bound is not None else _DEFAULT_IRR_UPPER_BOUND,
    )
    cfs = _normalize_cashflows(cashflows)

    if not cfs:
        return None
    if _all_near_zero(cfs):
        # Economically flat – return 0% only if identically zero or sign-changing.
        return 0.0 if _near_zero_has_trivial_root(cfs) else None

    # First attempt: library IRR (fast when it works)
    try:
        if _irr_normalization_overflows(cfs):
            raise FloatingPointError("IRR polynomial normalization overflows")
        val = float(npf.irr(cfs))
    except Exception:
        val = float("nan")

    # If numpy_financial fails (NaN or out-of-bounds), fall back to bisection
    if val != val or val < lo or val > hi:
        return _irr_bisect(cfs, lower_bound=lo, upper_bound=hi)

    # numpy_financial can return an in-band value that is NOT actually a root of the NPV
    # polynomial (documented for multi-sign-change series: numpy-financial #28/#33/#39; e.g.
    # irr([1, 1, -1, 1e-135]) returns 0.0, but NPV(0.0)=1.0 — the true root is ~-0.382).
    # It was previously trusted unchecked. Verify the candidate zeroes the NPV; if not, fall
    # back to the robust bisection solver rather than return a wrong root (#595, audit §3.4).
    # The two engines agree on conventional single-sign-change series (which have a
    # unique real root), whereas multi-sign-change equity cashflows (such as refinanced
    # structures and Blue Whale solar + BESS) can have multiple real roots; this
    # verification catches spurious roots and lets equity summaries flag non-unique
    # rankings via ``equity_irr_ranks_reliably`` (#1456, #1522, #1578 L-13).
    if not _is_npv_root(val, cfs):
        return _irr_bisect(cfs, lower_bound=lo, upper_bound=hi)

    return val


def _is_npv_root(
    rate: float, cashflows: Sequence[float], *, rtol: float = 1e-6
) -> bool:
    """True when ``rate`` zeroes the NPV relative to the discounted-absolute magnitude.

    A genuine root is a near-perfect cancellation, so ``|NPV| / Σ|CF_t / (1 + r)^t| ≈ 0``.
    The relative test is invariant to cashflow scale and to the local steepness of the NPV
    curve, so a well-behaved root passes to machine precision while a materially-wrong root
    (``|NPV| / discounted_abs ~ O(1)``) is rejected. Purely relative — no absolute floor —
    so it cannot false-accept a wrong root at a tiny cashflow scale; the economically-flat
    all-near-zero series is already handled by ``irr`` before this is reached.
    """
    base = 1.0 + float(rate)
    if base <= 0.0:
        return False
    value = 0.0
    discounted_abs = 0.0
    for t, cf in enumerate(cashflows):
        disc = _discounted(float(cf), base, float(t))
        value += disc
        discounted_abs += abs(disc)
    if (
        not math.isfinite(value)
        or not math.isfinite(discounted_abs)
        or discounted_abs <= 0.0
    ):
        return False
    return abs(value) <= rtol * discounted_abs


def _irr_bisect(
    cashflows: Sequence[float],
    lower_bound: float = _DEFAULT_IRR_LOWER_BOUND,
    upper_bound: float = _DEFAULT_IRR_UPPER_BOUND,
) -> Optional[float]:
    """Bisection solver for IRR with configurable bounds. Internal use only."""
    lo, hi = _validate_solver_bounds(lower_bound, upper_bound)
    if not cashflows:
        return None

    cfs = _normalize_cashflows(cashflows)

    f_lo = npv(lo, cfs)
    f_hi = npv(hi, cfs)

    # Near -100% the NPV is not representable on long series (#2313). Raise the lower
    # bound to the lowest rate where it is, never past ``hi``, so the search still
    # covers every rate the NPV can be evaluated at. No-op when f_lo is finite.
    if not math.isfinite(f_hi):
        return None
    bounded = _finite_lower_bound(lambda rate: npv(rate, cfs), lo, hi, f_lo)
    if bounded is None:
        return None
    lo, f_lo = bounded

    # Exact roots at the bounds. Require relative cancellation as well as |NPV| < 1e-12
    # so tiny same-sign series (e.g. [1e-13, 1e-13]) are not misclassified as roots.
    if abs(f_lo) < 1e-12 and _is_npv_root(lo, cfs):
        return lo
    if abs(f_hi) < 1e-12 and _is_npv_root(hi, cfs):
        return hi

    # If no sign change, there is no guarantee of a root
    if not _have_opposite_signs(f_lo, f_hi):
        return None

    # Bisection loop (200 iterations = 2^-200 precision ≈ machine epsilon)
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = npv(mid, cfs)

        if abs(f_mid) < 1e-10 and _is_npv_root(mid, cfs):
            return mid

        if _have_opposite_signs(f_lo, f_mid):
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid

    # Verify the loop-exit midpoint actually cancels NPV before returning it.
    mid = (lo + hi) / 2.0
    return mid if _is_npv_root(mid, cfs) else None


# ============================================================================
# DATE-AWARE XNPV/XIRR (Irregular Cashflow Timing)
# ============================================================================


def xnpv(rate: float, cashflows: Sequence[float], dates: Sequence[datetime]) -> float:
    """Date-adjusted Net Present Value (XNPV).

    Discounts cashflows from their actual calendar dates to the first date.

    Formula: XNPV = Σ(CF_t / (1 + r)^((date_t - date_0) / 365.25))

    Parameters
    ----------
    rate:
        Annual discount rate.
    cashflows:
        Cashflow series (negative = investment, positive = return).
    dates:
        Matching sequence of datetime objects; must be same length as cashflows.

    Returns
    -------
    float
        Present value of the cashflows discounted from the first date.

    Raises
    ------
    ValueError:
        If cashflows and dates have different lengths, or if ``rate`` is
        non-numeric, boolean, non-finite, or ``<= -1.0``.

    Note
    ----
    Yearfraction uses ACT/365.25 convention (accounts for leap years) and
    whole-day ``(date - t0).days`` arithmetic (sub-day ``datetime`` deltas are
    truncated to whole elapsed 24-hour days).
    """
    if len(cashflows) != len(dates):
        raise ValueError("Cashflows and dates must have same length")

    r = _validate_discount_rate(rate, name="rate")

    cfs = _normalize_cashflows(cashflows)
    if not cfs:
        return 0.0

    t0 = dates[0]
    total = 0.0

    for cf, date in zip(cfs, dates, strict=True):
        days = (date - t0).days
        years = days / 365.25
        total += _discounted(cf, 1.0 + r, years)

    return total


def xirr(
    cashflows: Sequence[float],
    dates: Sequence[datetime],
    lower_bound: Optional[float] = None,
    upper_bound: Optional[float] = None,
) -> Optional[float]:
    """Date-adjusted Internal Rate of Return (XIRR) with configurable bounds.

    Uses bisection method for reliability with irregular dates under the
    ACT/365.25 day-count convention with whole-day ``(date - t0).days``
    truncation (matching :func:`xnpv`).
    """
    if len(cashflows) != len(dates):
        raise ValueError("Cashflows and dates must have same length")

    lo, hi = _validate_solver_bounds(
        lower_bound if lower_bound is not None else _DEFAULT_IRR_LOWER_BOUND,
        upper_bound if upper_bound is not None else _DEFAULT_XIRR_UPPER_BOUND,
    )
    cfs = _normalize_cashflows(cashflows)
    if not cfs:
        return None
    if _all_near_zero(cfs):
        return 0.0 if _near_zero_has_trivial_root(cfs) else None

    try:
        return _xirr_bisect(cfs, dates, lower_bound=lo, upper_bound=hi)
    except Exception:
        return None


def _xnpv_cancels(
    rate: float,
    cashflows: Sequence[float],
    dates: Sequence[datetime],
    *,
    rtol: float = 1e-6,
) -> bool:
    """True when the XNPV at ``rate`` cancels relative to its discounted magnitude."""
    t0 = dates[0]
    value = 0.0
    discounted_abs = 0.0
    for cf, date in zip(cashflows, dates, strict=True):
        disc = _discounted(float(cf), 1.0 + float(rate), (date - t0).days / 365.25)
        value += disc
        discounted_abs += abs(disc)
    if not math.isfinite(value) or not math.isfinite(discounted_abs):
        return False
    if discounted_abs == 0.0:
        return True
    return abs(value) <= rtol * discounted_abs


def _xirr_bisect(
    cashflows: Sequence[float],
    dates: Sequence[datetime],
    lower_bound: float = _DEFAULT_IRR_LOWER_BOUND,
    upper_bound: float = _DEFAULT_XIRR_UPPER_BOUND,
) -> Optional[float]:
    """Bisection solver for XIRR with configurable bounds. Internal use only."""
    lo, hi = _validate_solver_bounds(lower_bound, upper_bound)

    npv_lo = xnpv(lo, cashflows, dates)
    npv_hi = xnpv(hi, cashflows, dates)

    # Near -100% the XNPV is not representable on long-dated series (#2313): raise the
    # lower bound to the lowest rate where it is, never past ``hi``.
    if not math.isfinite(npv_hi):
        return None
    bounded = _finite_lower_bound(
        lambda rate: xnpv(rate, cashflows, dates), lo, hi, npv_lo
    )
    if bounded is None:
        return None
    lo, npv_lo = bounded

    # Exact roots at bounds. The absolute 1e-8 test alone accepted any bound where every
    # discounted term is tiny (for example a single late inflow at a high rate) as a
    # "root" with no sign change; a root must also cancel relative to the discounted
    # magnitude (#2313).
    if abs(npv_lo) < 1e-8 and _xnpv_cancels(lo, cashflows, dates):
        return lo
    if abs(npv_hi) < 1e-8 and _xnpv_cancels(hi, cashflows, dates):
        return hi

    # No sign change = no root
    if not _have_opposite_signs(npv_lo, npv_hi):
        return None

    # Bisection loop (100 iterations sufficient for date arithmetic precision)
    for _ in range(100):
        mid = (lo + hi) / 2.0
        npv_mid = xnpv(mid, cashflows, dates)

        if abs(npv_mid) < 1e-8 and _xnpv_cancels(mid, cashflows, dates):
            return mid

        if _have_opposite_signs(npv_lo, npv_mid):
            hi = mid
        else:
            lo, npv_lo = mid, npv_mid

    # Verify the loop-exit midpoint actually cancels XNPV before returning it.
    mid = (lo + hi) / 2.0
    return mid if _xnpv_cancels(mid, cashflows, dates) else None


# ============================================================================
# Project-Level IRR/NPV Helpers (R7: Singleton Pattern)
# ============================================================================
# These helpers are used by analytics.core.metrics but must be defined here
# per R7 singleton contract: all IRR/NPV calculation logic lives in finance.irr


def project_npv_from_cfads(
    rate: float,
    cfads_series: Sequence[float],
    capex_total: float,
    construction_years: int = 0,
) -> float:
    """Compute project NPV from a properly time-aligned cashflow vector.

    The project cashflow is assembled as a single signed series::

        [-capex_total] + [0.0] * construction_years + list(cfads_series)

    so capex sits at t=0, the ``construction_years`` build period produces no
    operating cash, and the FIRST operating CFADS is discounted at
    t=(construction_years + 1) — not at t=0.

    History (audit 2026-06-22, finding 2.0): the prior implementation returned
    ``NPV(cfads) - capex`` with ``npv`` enumerating ``cfads`` from t=0, so operating
    year 1 was undiscounted and the whole operating stream was pulled forward one
    period while the 2-year construction lag was ignored entirely. That overstated
    the canonical lender NPV (the reported +$2.03M was a timing artifact; correctly
    discounted it is negative). This convention now matches analytics.core.returns
    (``[-capex] + cfads``) and additionally honours the construction lag the debt
    engine already models.

    Raises
    ------
    ValueError
        If ``rate`` is non-numeric, boolean, non-finite, or ``<= -1.0``; if
        ``capex_total`` is non-numeric, boolean, or non-finite; or if
        ``construction_years`` is not a non-boolean integer.
    """
    r = _validate_discount_rate(rate, name="discount_rate")
    capex = _validate_real_scalar(capex_total, "capex_total")
    lag = _validate_construction_years(construction_years)

    project_vector = [-capex] + [0.0] * lag + [float(cf) for cf in cfads_series]
    return float(npv(r, project_vector))


def approx_project_irr(
    cfads_series: Sequence[float],
    capex_total: float,
    *,
    construction_years: int = 0,
    r_low: float = _PROJECT_IRR_LOWER_BOUND,
    r_high: float = 0.5,
    tol: float = 1e-6,
    max_iter: int = 50,
) -> Optional[float]:
    """Approximate project IRR — the rate at which project NPV ≈ 0.

    Uses the SAME time-aligned cashflow vector as ``project_npv_from_cfads``
    (capex at t=0, ``construction_years`` zero-cash build periods, then CFADS),
    so the IRR and NPV conventions cannot diverge (audit 2026-06-22, finding 2.0).

    The default search bracket spans NEGATIVE rates (``_PROJECT_IRR_LOWER_BOUND``
    = -0.99) so a value-destructive project whose lifetime CFADS fall short of
    capex reports its true negative IRR rather than being silently floored at 0.0
    (honesty fix, 2026-06-23 M3e: the prior ``r_low=0.0`` default clamped every
    sub-zero project to exactly 0.0 — see the 5usc Kalpitiya case, true IRR ~-0.3%).
    The floor sits at -0.99 rather than the theoretical -100% to stay numerically
    safe over long horizons (see ``_PROJECT_IRR_LOWER_BOUND``); an explicit
    overflow guard below additionally protects against an extreme caller-supplied
    ``r_low``.

    If no sign change is found in the initial ``[r_low, r_high]`` bracket, ``r_high``
    is expanded geometrically toward the numerical cap (``_DEFAULT_IRR_UPPER_BOUND``
    = 5.0 / 500%) before declaring no root — this removes the upper "cliff" where a
    project whose true IRR exceeds the default ``r_high`` (0.5) had POSITIVE NPV at
    both ends and was wrongly reported as 0.0. The initial bracket is left untouched
    whenever a sign change already exists (every real DutchBay scenario, IRR in
    [-0.99, 0.5]), so those results are byte-identical.

    Returns ``None`` (IRR undefined) — distinct from a genuine 0% IRR — if:
    - capex_total <= 0
    - cfads_series is empty
    - the NPV cannot be evaluated, or
    - no sign change / no sensible root can be found in [r_low, 5.0].
    """
    try:
        capex = float(capex_total)
    except (TypeError, ValueError):
        capex = 0.0

    if capex <= 0.0 or not cfads_series:
        return None

    def npv_gap(rate: float) -> float:
        return project_npv_from_cfads(
            rate, cfads_series, capex, construction_years=construction_years
        )

    try:
        f_low = npv_gap(r_low)
        f_high = npv_gap(r_high)
    except Exception:
        return None

    # Overflow guard at extreme-negative rates: (1 + r_low)^-t explodes as r_low -> -1,
    # so for a long CFADS series npv_gap(r_low) can overflow to +inf and collapse the
    # bisection onto the bracket floor — a spurious near -100% "root" that moves the WRONG
    # way as cashflows improve. (No-op for the ~20-year DutchBay scenarios — overflow only
    # bites horizons of ~77+ periods.)
    # #2313: raise r_low to the lowest rate where the NPV is representable by bisecting
    # for it, never past r_high. The previous halving walk could jump past finite roots.
    try:
        bounded = _finite_lower_bound(npv_gap, r_low, r_high, f_low)
    except Exception:
        return None
    if bounded is None:
        return None
    r_low, f_low = bounded

    if f_low == 0.0:
        return float(r_low)
    if f_high == 0.0:
        return float(r_high)

    # Upper-cliff guard: if the bracket holds no sign change, the true IRR may exceed
    # r_high (a project returning > r_high has POSITIVE NPV at both ends). Expand r_high
    # geometrically toward the numerical cap before declaring no root. This only runs when
    # the initial bracket already FAILED to bracket a root, so cases that do bracket one
    # (every real DutchBay scenario) are byte-identical.
    _g = 0
    while (
        not _have_opposite_signs(f_low, f_high)
        and r_high < _DEFAULT_IRR_UPPER_BOUND
        and _g < 64
    ):
        r_high = min(r_high * 2.0 if r_high > 0.0 else 0.5, _DEFAULT_IRR_UPPER_BOUND)
        _g += 1
        try:
            f_high = npv_gap(r_high)
        except Exception:
            return None
        if not math.isfinite(f_high):
            return None
        if f_high == 0.0:
            return float(r_high)

    if not _have_opposite_signs(f_low, f_high):
        return None

    a, b = float(r_low), float(r_high)
    fa = f_low
    for _ in range(int(max_iter)):
        mid = 0.5 * (a + b)
        fm = npv_gap(mid)
        if abs(fm) < tol:
            return mid
        if _have_opposite_signs(fa, fm):
            b = mid
        else:
            a, fa = mid, fm

    # FIN-10 (#482) / FIN-01: the bisection exhausted max_iter without reaching tol — it has
    # NOT converged. Return None (IRR undefined) rather than the final-bracket midpoint, which
    # may be far from a root; a silent unverified number is worse than an explicit "no result"
    # (matches this function's other undefined-IRR cases). Converged runs returned at line 490.
    mid = 0.5 * (a + b)
    if abs(npv_gap(mid)) < tol:
        return mid
    # #1494: the bracket [a, b] still straddles a sign change (the loop only ever keeps the
    # half that does), so once it is narrower than _PROJECT_IRR_RATE_TOL the bisection HAS
    # converged in rate, and only the currency tolerance is unmet. Return the midpoint. A
    # bracket still wider than that has not converged, and stays None (FIN-10).
    if (b - a) <= _PROJECT_IRR_RATE_TOL:
        return mid
    return None


__all__ = [
    "npv",
    "irr",
    "xnpv",
    "xirr",
    "project_npv_from_cfads",
    "approx_project_irr",
]
