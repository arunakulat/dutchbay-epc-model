"""
analytics.mc.convergence

Post-hoc Monte Carlo convergence diagnostics. Read-only: computes a running-estimate and
confidence-interval half-width trace from the FINAL per-trial arrays. It does NOT change
``n_trials`` or any KPI band — an early-stopping rule that truncated the run would move the
reported P50/P90 bands (KPI-affecting) and is deliberately out of scope. This only tells a
reader whether the chosen ``n_trials`` sufficed for a given metric on a given scenario.

Method (equivalent to a Welford online accumulator over the same arrays): at each
checkpoint ``k`` the CI half-width is the Monte Carlo standard error of the mean scaled to
a ``z``-level two-sided normal CI, ``err_k = z * sd_k / sqrt(k)`` (see the SAS DO-Loop
convergence-monitoring note). ``final_rel_ci_halfwidth = err_N / |mean_N|`` is the headline:
a reader can compare it to a target precision. NB tail statistics (P95/P99/ES, where
ES = Expected Shortfall, a.k.a. CVaR) converge slower than the mean, so a tight mean-CI
does NOT certify the tails: a 1% tail at n=1000 trials rests on only ~10 raw trials
(see the small-sample caveats at the CVaR/ES surfaces, e.g.
``analytics.core.risk_metrics.TailRiskAnalyzer.calculate_var_cvar``, #600).

Because the mean CI above does NOT certify the tails, :func:`percentile_ci_diagnostic`
(#642) adds a binomial order-statistic interval for raw percentiles (default P1/P5/P10
and P90/P95), plus a Wilson-score interval for a covenant breach probability. Raw P5/P10
correspond to exceedance P95/P90 for higher-is-better metrics; raw P90/P95 are upper tails.

For the continuous IID reference, `B ~ Binomial(n,p)` counts observations below the
population p-quantile. A two-sided interval [X_(l), X_(u)] covers it when l <= B < u.
Exact equal-tail inversion chooses the largest l with P(B < l) <= alpha/2 and the
smallest u with P(B >= u) <= alpha/2, where alpha/2 = Phi(-z). This guarantees at
least nominal rank-event coverage under that reference. Ranks 0 and n+1 represent
unbounded sides and emit None, never a clamped sample extreme. A ranked-worst excluded
IRR position has no numeric endpoint even when its ordinal rank is placed. Neither
a dependent LHS/Iman-Conover/Sobol design nor informative missingness is calibrated
by the IID reference. These diagnostic intervals are not lender-tail certification.
Wilson intervals are conditional on defined observations; full-population empirical
identification bounds are not confidence intervals.

Reuse the canonical IRR ranking contract and the shared covenant-breach primitive.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

from analytics.core.covenant_breach import prob_breach
from analytics.mc.aggregate import IRR_METRICS, ranked_worst_percentiles

#: Two-sided 95% normal quantile (z for a 95% confidence interval).
Z_95 = 1.959963984540054

#: Percentiles for which :func:`percentile_ci_diagnostic` emits an order-statistic CI by
#: default. Lower raw P5/P10 correspond to downside exceedance P95/P90 for
#: higher-is-better metrics. Preserve the existing upper raw levels.
DEFAULT_CI_PERCENTILES: Tuple[int, ...] = (1, 5, 10, 90, 95)

TrialValues = Sequence[float | None] | np.ndarray


def convergence_diagnostic(
    trials: Mapping[str, TrialValues],
    *,
    z: float = Z_95,
    min_n: int = 30,
    max_checkpoints: int = 12,
) -> Dict[str, Any]:
    """Per-metric convergence trace: running mean + CI half-width (``z*sd/sqrt(k)``) vs k.

    Args:
        trials: Literal string metric keys and per-trial observations; undefined,
            malformed, nonfinite and boolean observations are excluded.
        z: Positive finite normal quantile with representable confidence (default 95%).
        min_n: Minimum trials before a metric is diagnosed (too few → skipped).
        max_checkpoints: Number of (log-spaced) checkpoints, always ending at ``n``.

    Returns:
        ``{metric: {statistic:"mean", n, z, checkpoints, mean_trace, ci_halfwidth_trace,
        final_mean, final_ci_halfwidth, final_rel_ci_halfwidth}}``. Metrics with fewer than
        ``min_n`` finite trials are omitted. ``final_rel_ci_halfwidth`` is ``None`` when the
        mean is within one half-width of zero (its sign is not even resolved, so a *relative*
        precision is undefined — use ``final_ci_halfwidth`` there); this matters because the
        committed lender IRRs sit near zero.

    Caveats:
        The half-width is the i.i.d. normal standard error of the mean; the engine samples via
        LHS (optionally Iman-Conover-reordered), so it is an *approximation* (typically
        conservative) and a prefix subset of an LHS design is not itself an LHS design. The
        normal ``z`` slightly understates the interval at small ``k`` (Student-t at k=30 is
        ~4% wider). It bounds the MEAN only — tail statistics (P90/P95/P99/ES) converge slower,
        so a tight ``final_rel_ci_halfwidth`` does NOT certify the bands a lender reads.
    """
    z = _validated_z(z)
    # Pinned contract (test_min_n_below_one_does_not_crash): an integer min_n <= 0
    # clamps to 1. Non-integer types are refused rather than int()-coerced.
    min_n = max(1, _integer(min_n, "min_n"))
    max_checkpoints = _positive_int(max_checkpoints, "max_checkpoints")
    out: Dict[str, Any] = {}
    for metric, values in trials.items():
        if type(metric) is not str:
            raise ValueError("trial metric keys must be literal strings")
        arr = _defined_values(values)
        n = int(arr.size)
        if n < max(2, min_n):
            continue

        ks = np.unique(
            np.geomspace(min_n, n, num=min(int(max_checkpoints), n)).astype(int)
        )
        ks = ks[(ks >= min_n) & (ks <= n)]
        if ks.size == 0 or int(ks[-1]) != n:
            ks = np.append(ks, n)

        mean_trace: list[float] = []
        hw_trace: list[float] = []
        for k in ks:
            sub = arr[: int(k)]
            m = float(sub.mean())
            sd = float(sub.std(ddof=1)) if int(k) > 1 else 0.0
            mean_trace.append(m)
            hw_trace.append(float(z * sd / np.sqrt(int(k))))

        final_mean = mean_trace[-1]
        final_hw = hw_trace[-1]
        # Relative precision is only meaningful when the mean is resolved away from zero.
        # Within one half-width of zero the sign is not even certain, so |mean| in the
        # denominator would blow up to a spurious huge number (e.g. for a near-zero IRR) —
        # report None there rather than clamp silently.
        rel: float | None = (
            None if abs(final_mean) <= final_hw else float(final_hw / abs(final_mean))
        )
        out[metric] = {
            "statistic": "mean",
            "n": n,
            "defined_count": n,
            "total_count": len(values),
            "excluded_count": len(values) - n,
            "mean_basis": "defined_trials",
            "z": float(z),
            "checkpoints": [int(k) for k in ks],
            "mean_trace": mean_trace,
            "ci_halfwidth_trace": hw_trace,
            "final_mean": final_mean,
            "final_ci_halfwidth": final_hw,
            "final_rel_ci_halfwidth": rel,
        }
    return out


@lru_cache(maxsize=256)
def _order_stat_ci_ranks(
    n: int, p: float, z: float
) -> Tuple[Optional[int], Optional[int]]:
    """Exact equal-tail binomial inversion, with unbounded sides as None.

    The event is l <= B < u, not l-1 <= B < u. Search each monotone tail
    directly rather than subtracting a CDF from one (cancellation in small tails).
    SciPy is a governed core dependency; import locally to avoid extra startup work.
    """
    from scipy.stats import binom

    tail = math.erfc(_validated_z(z) / math.sqrt(2.0)) / 2.0
    if n < 1 or not 0.0 < p < 1.0:
        raise ValueError("order-statistic ranks require n >= 1 and 0 < p < 1")

    # Largest l in [0,n] whose lower tail is within budget.
    left, right = 0, n
    while left < right:
        mid = (left + right + 1) // 2
        if float(binom.cdf(mid - 1, n, p)) <= tail:
            left = mid
        else:
            right = mid - 1
    lower = left

    # Smallest u in [1,n+1] whose upper tail is within budget.
    left, right = 1, n + 1
    while left < right:
        mid = (left + right) // 2
        if float(binom.sf(mid - 1, n, p)) <= tail:
            right = mid
        else:
            left = mid + 1
    return lower or None, left if left <= n else None


def _wilson_interval(k: int, n: int, z: float) -> Tuple[float, float]:
    """Two-sided Wilson score interval for a binomial proportion ``k/n`` (pure numpy).

    Preferred over the normal Wald interval for proportions near 0/1 (a rare covenant
    breach), where Wald degenerates to a zero-width or out-of-[0,1] band. Deterministic and
    distribution-free.
    """
    if n <= 0:
        return (0.0, 0.0)
    phat = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (phat + z2 / (2.0 * n)) / denom
    margin = (z / denom) * float(np.sqrt(phat * (1.0 - phat) / n + z2 / (4.0 * n * n)))
    lo = max(0.0, center - margin)
    hi = min(1.0, center + margin)
    return (lo, hi)


def _finite_diagnostic_scalar(value: float, path: str) -> float:
    """Validate numeric diagnostic inputs without interpreting bools as numbers."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{path} must be a finite numeric scalar")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path} must be a finite numeric scalar") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{path} must be a finite numeric scalar")
    return numeric


def _validated_z(value: float) -> float:
    z = _finite_diagnostic_scalar(value, "z")
    if z <= 0.0 or not math.isfinite(z * z):
        raise ValueError("z must be positive with a finite square")
    confidence = 1.0 - math.erfc(z / math.sqrt(2.0))
    if not 0.0 < confidence < 1.0:
        raise ValueError(
            "z must produce a representable confidence strictly between 0 and 1"
        )
    return z


def _validated_percentile_levels(percentiles: Sequence[int]) -> list[int]:
    """Refuse, never coerce or silently drop, malformed percentile levels."""
    if isinstance(percentiles, (str, bytes)):
        raise ValueError("percentiles must be a sequence of integer levels")
    levels: set[int] = set()
    for level in percentiles:
        if (
            isinstance(level, (bool, np.bool_))
            or not isinstance(level, (int, np.integer))
            or not 0 < int(level) < 100
        ):
            raise ValueError(
                f"percentile level {level!r} must be an integer strictly between 0 and 100"
            )
        levels.add(int(level))
    if not levels:
        raise ValueError("at least one percentile level is required")
    return sorted(levels)


def _integer(value: Any, name: str) -> int:
    """Refuse, never coerce, a non-integer (including boolean) count argument."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer")
    return int(value)


def _positive_int(value: Any, name: str) -> int:
    """Refuse, never coerce, a non-integer or non-positive count argument."""
    if _integer(value, name) < 1:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def _defined_values(values: TrialValues) -> np.ndarray:
    """Match aggregate's finite/invalid policy, excluding Python and NumPy booleans.

    The vector itself must be a one-dimensional sequence: a string, bytes, mapping
    or multi-dimensional container is refused rather than iterated. Within the
    vector, numeric strings parse exactly as ``aggregate`` parses them; any other
    unparseable or nonfinite element is an excluded (undefined) observation.
    """
    if isinstance(values, (str, bytes, bytearray, Mapping)):
        raise ValueError("trial vector must be a one-dimensional sequence")
    if isinstance(values, np.ndarray) and values.ndim != 1:
        raise ValueError("trial vector must be one-dimensional")
    defined: list[float] = []
    for value in values:
        if isinstance(value, (list, tuple, dict, set, np.ndarray)):
            raise ValueError("trial vector must be one-dimensional")
        if value is None or isinstance(value, (bool, np.bool_)):
            continue
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(numeric):
            defined.append(numeric)
    return np.asarray(defined, dtype=float)


def percentile_ci_diagnostic(
    trials: Mapping[str, TrialValues],
    *,
    percentiles: Sequence[int] = DEFAULT_CI_PERCENTILES,
    z: float = Z_95,
    min_n: int = 30,
    breach_thresholds: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    """Exact-binomial-reference order-statistic CI for raw percentiles.

    Complements :func:`convergence_diagnostic` (which bounds only the mean): the reported
    tail percentiles converge slower than the mean; this estimates uncertainty using
    an exact equal-tail binomial reference interval. See the
    module docstring for the method and the ``None``-omission convention.

    Args:
        trials: ``{metric: [per-trial values]}``, with literal string metric keys.
            Nonfinite/unavailable IRRs rank worst under #1746; other metrics use their
            defined observations. Boolean observations are excluded, not coerced.
        percentiles: Raw percentile levels (in 0-100), default P1/P5/P10/P90/P95.
        z: Positive finite normal quantile with representable confidence (default 95%).
        min_n: Minimum finite trials before a metric is diagnosed (too few → skipped).
        breach_thresholds: Optional ``{metric: threshold}``; when a metric matches, a Wilson
            CI for ``P(value < threshold)`` (a downside covenant breach) is added under
            ``breach_probability_ci``. Representation-noise values pinned to the covenant
            are excluded through the shared covenant-breach primitive. Thresholds must
            be finite non-boolean numeric scalars. No threshold → no breach block.

    Returns:
        ``{metric: {statistic:"percentile_ci", n, z, percentiles: {p: {point, ci_lower,
        ci_upper, rank_lower, rank_upper}}, [breach_probability_ci]}}``. A percentile whose
        upper (or lower) rank cannot be placed at this ``n`` reports that bound as ``None``
        (with its rank ``None``). For ranked IRR, an excluded position has no numeric
        point or bound, even if its rank is known. Population counts and raw direction
        are explicit. The Wilson interval is conditional on defined observations;
        empirical full-population bounds are identification bounds, not a CI. Metrics
        with fewer than ``min_n`` finite trials are omitted entirely.
    """
    z = _validated_z(z)
    min_n = _positive_int(min_n, "min_n")
    levels = _validated_percentile_levels(percentiles)
    thresholds: Dict[str, float] = {}
    for metric, threshold in (breach_thresholds or {}).items():
        if type(metric) is not str:
            raise ValueError("breach_thresholds metric keys must be literal strings")
        thresholds[metric] = _finite_diagnostic_scalar(
            threshold, f"breach_thresholds[{metric!r}]"
        )
    out: Dict[str, Any] = {}
    for metric, values in trials.items():
        if type(metric) is not str:
            raise ValueError("trial metric keys must be literal strings")
        arr = _defined_values(values)
        n = int(arr.size)
        if n < max(2, min_n):
            continue
        srt = np.sort(arr)
        total = len(values)
        excluded = total - n
        ranked = metric in IRR_METRICS and excluded > 0
        population = total if ranked else n
        offset = excluded if ranked else 0
        ranked_points = (
            ranked_worst_percentiles(srt, excluded, levels) if ranked else {}
        )

        per_level: Dict[str, Any] = {}
        for p in levels:
            q = p / 100.0
            point = ranked_points[p] if ranked else float(np.quantile(srt, q))
            lo_rank, hi_rank = _order_stat_ci_ranks(population, q, z)
            # A valid full-population rank can refer to an excluded, nonnumeric IRR.
            ci_lower = (
                float(srt[lo_rank - offset - 1])
                if lo_rank is not None and lo_rank > offset
                else None
            )
            ci_upper = (
                float(srt[hi_rank - offset - 1])
                if hi_rank is not None and hi_rank > offset
                else None
            )
            per_level[str(p)] = {
                "point": point,
                "ci_lower": ci_lower,
                "ci_upper": ci_upper,
                "rank_lower": lo_rank,
                "rank_upper": hi_rank,
            }

        entry: Dict[str, Any] = {
            "statistic": "percentile_ci",
            "n": n,
            "defined_count": n,
            "total_count": total,
            "excluded_count": excluded,
            "percentile_population_count": population,
            "percentile_basis": (
                "excluded_trials_ranked_worst" if ranked else "defined_trials"
            ),
            "percentile_direction": "raw",
            "rank_ci_method": "exact_binomial_equal_tail",
            "rank_ci_reference": "iid_continuous",
            "rank_nominal_confidence": 1.0 - math.erfc(z / math.sqrt(2.0)),
            "z": float(z),
            "percentiles": per_level,
        }

        thr = thresholds.get(metric)
        if thr is not None:
            breach_probability = prob_breach(srt, thr)
            breaches = int(round(breach_probability * n))
            b_lo, b_hi = _wilson_interval(breaches, n, z)
            entry["breach_probability_ci"] = {
                "threshold": thr,
                "point": breach_probability,
                "ci_lower": b_lo,
                "ci_upper": b_hi,
                "n_breaches": breaches,
                "method": "wilson",
                "basis": "defined_trials",
                "defined_count": n,
                "total_count": total,
                "excluded_count": excluded,
                "all_trial_empirical_bounds": {
                    "lower": breaches / total,
                    "upper": (breaches + excluded) / total,
                },
            }

        out[metric] = entry
    return out
