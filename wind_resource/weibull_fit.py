"""Fit a 2-parameter Weibull to a wind-speed series + drift vs a declared baseline.

The ARCO single-point ERA5 path (:mod:`wind_resource.era5_retrieval`) produces an
hourly hub-height wind-speed *timeseries*; the canonical lender AEP engine
(:func:`wind_resource.aep_summary.build_aep_summary_from_config`) instead
consumes a *declared* Weibull ``(A, k)``. This module bridges the two: it fits an
``(A_fit, k_fit)`` on the ARCO series (same MLE as
:meth:`wind_resource.wind_analyzer.WindAnalyzer.fit_weibull` — ``scipy weibull_min``
with ``floc=0``) and reports the **drift** of that fit against the scenario's
declared ``wind_resource.weibull_a/k``.

Per project policy the fit does NOT overwrite the declared baseline (which backs the
auditable headline: bankable net P50 **464.3 GWh**, i.e. the modelled 473.8 GWh less the
2.0% pre-construction over-prediction haircut, frozen in
``scenarios/aep_summary_dutchbay_10mw.json``). It runs in VALIDATE mode: surface the
drift so silent resource erosion is caught; adopting a new ``(A, k)`` is a deliberate,
dated config edit, not an automatic side effect.

Do not calibrate an acceptable drift against 483.6 GWh: that was the net P50 on the
superseded DECLARED Weibull (A=8.32/k=2.1), which the ERA5 fit showed overstated the
resource by 2.0%. It was retired by the re-baseline this module exists to catch (#1277).

GWTF: config-first, fully typed, no hardcoded site constants.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict

import numpy as np
import pandas as pd
from scipy import stats

#: Weibull scale parameter A == scipy ``weibull_min`` ``scale``; shape k == ``c``.
FitMethod = str


def _is_bool_like(value: Any) -> bool:
    """Return True for Python ``bool`` or NumPy ``bool_``/``bool`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _validate_positive_finite_param(value: Any, *, name: str) -> float:
    """Require a strictly positive, finite, non-boolean scalar parameter."""
    if _is_bool_like(value) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    return val


def _extract_strict_wind_speeds(series: pd.DataFrame, ws_column: str) -> np.ndarray:
    """Extract ``series[ws_column]`` failing closed on strings, booleans, NaN, +/-inf, or < 0 (#2913)."""
    if not isinstance(series, pd.DataFrame) or ws_column not in series.columns:
        cols = list(series.columns) if isinstance(series, pd.DataFrame) else []
        raise ValueError(f"Series has no column {ws_column!r}; got {cols}.")
    col = series[ws_column]
    if len(col) == 0:
        raise ValueError(f"Column {ws_column!r} is empty.")
    if pd.api.types.is_bool_dtype(col.dtype):
        raise ValueError(f"Column {ws_column!r} contains boolean values.")

    if col.dtype == object or pd.api.types.is_string_dtype(col.dtype):
        cleaned: list[float] = []
        for idx, item in enumerate(col.tolist()):
            if _is_bool_like(item) or not isinstance(item, (int, float, np.number)):
                raise ValueError(
                    f"Column {ws_column!r} contains non-numeric or boolean value "
                    f"at index {idx}: {item!r}"
                )
            cleaned.append(float(item))
        arr = np.asarray(cleaned, dtype="float64")
    else:
        raw = col.to_numpy()
        if raw.dtype.kind == "b":
            raise ValueError(f"Column {ws_column!r} contains boolean values.")
        try:
            arr = np.asarray(raw, dtype="float64")
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Column {ws_column!r} cannot be converted to float64: {exc}"
            ) from exc

    # Check finiteness BEFORE '< 0.0': IEEE-754 NaN < 0.0 evaluates to False (#2913).
    if not np.all(np.isfinite(arr)):
        raise ValueError(
            f"Column {ws_column!r} contains non-finite (NaN or +/-inf) wind speeds."
        )
    if np.any(arr < 0.0):
        raise ValueError(f"Column {ws_column!r} contains negative wind speeds.")
    return arr


@dataclass(frozen=True)
class WeibullFit:
    """An MLE Weibull fit on a wind-speed series (A = scale m/s, k = shape)."""

    weibull_a: float  # scale (m/s)
    weibull_k: float  # shape (dimensionless)
    mean_ws_ms: float
    std_ws_ms: float  # Weibull-implied std (consistent with A,k), not raw sample std
    r_squared: float  # CDF goodness-of-fit (bulk-dominated; see energy_gof_pct)
    ks_pvalue: float
    energy_gof_pct: (
        float  # WIND-9: tail-sensitive E[v^3] relative error (%), diagnostic
    )
    n_samples: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "weibull_a": round(self.weibull_a, 4),
            "weibull_k": round(self.weibull_k, 4),
            "mean_ws_ms": round(self.mean_ws_ms, 4),
            "std_ws_ms": round(self.std_ws_ms, 4),
            "r_squared": round(self.r_squared, 5),
            "ks_pvalue": round(self.ks_pvalue, 5),
            # Energy-weighted (v^3) fit error — high-wind-tail sensitive, unlike r_squared.
            "energy_gof_pct": round(self.energy_gof_pct, 4),
            "n_samples": self.n_samples,
        }


@dataclass(frozen=True)
class WeibullDrift:
    """Relative drift of a fitted Weibull vs the declared scenario baseline."""

    a_declared: float
    k_declared: float
    a_fit: float
    k_fit: float
    a_drift_pct: float
    k_drift_pct: float
    tolerance_pct: float
    within_tolerance: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "a_declared": self.a_declared,
            "k_declared": self.k_declared,
            "a_fit": round(self.a_fit, 4),
            "k_fit": round(self.k_fit, 4),
            "a_drift_pct": round(self.a_drift_pct, 3),
            "k_drift_pct": round(self.k_drift_pct, 3),
            "tolerance_pct": self.tolerance_pct,
            "within_tolerance": self.within_tolerance,
        }


def weibull_std(weibull_a: float, weibull_k: float) -> float:
    """Standard deviation implied by a Weibull ``(A, k)`` (m/s).

    ``std = A * sqrt(Γ(1 + 2/k) - Γ(1 + 1/k)^2)``. Used for the ``ws150_std_ms``
    interface field so it is consistent with the fitted distribution rather than the
    raw (clipped) sample std.
    """
    a_val = _validate_positive_finite_param(weibull_a, name="weibull_a")
    k_val = _validate_positive_finite_param(weibull_k, name="weibull_k")
    g1 = math.gamma(1.0 + 1.0 / k_val)
    g2 = math.gamma(1.0 + 2.0 / k_val)
    return a_val * math.sqrt(max(g2 - g1 * g1, 0.0))


def energy_moment_gof_pct(arr: np.ndarray, weibull_a: float, weibull_k: float) -> float:
    """Energy-weighted goodness-of-fit: relative error in the wind-power third moment."""
    a_val = _validate_positive_finite_param(weibull_a, name="weibull_a")
    k_val = _validate_positive_finite_param(weibull_k, name="weibull_k")
    raw = np.asarray(arr)
    if raw.dtype.kind == "b" or raw.size == 0:
        raise ValueError("arr must be a non-empty numeric wind-speed array")
    a = np.asarray(raw, dtype="float64")
    if not np.all(np.isfinite(a)) or np.any(a < 0.0):
        raise ValueError("arr must contain finite non-negative wind speeds")
    emp_m3 = float(np.mean(a**3))
    if emp_m3 <= 0.0:
        return float("nan")
    fit_m3 = a_val**3 * math.gamma(1.0 + 3.0 / k_val)
    return 100.0 * abs(fit_m3 - emp_m3) / emp_m3


def fit_weibull_on_series(
    series: pd.DataFrame, ws_column: str, method: FitMethod = "mle"
) -> WeibullFit:
    """Fit a 2-parameter Weibull to ``series[ws_column]`` (MLE, ``floc=0``).

    Mirrors :meth:`wind_resource.wind_analyzer.WindAnalyzer.fit_weibull` so the fitted
    ``(A, k)`` are method-consistent with the rest of the wind stack.

    WIND-8 (#484): this is a POOLED ALL-HOURS fit — every hour of the series enters one
    distribution, so diurnal/seasonal structure is not stratified into the ``(A, k)``. This is
    appropriate for an annual-energy P50: AEP is the expectation of ``power(v)`` over the full
    annual wind-speed distribution, and the pooled distribution equals the time-averaged one
    when the resource has no strong seasonal regime change. The temporal patterns ARE observed
    separately (``wind_analyzer`` computes monthly/seasonal/diurnal means as diagnostics); if a
    site shows large monthly ``(A, k)`` spread (e.g. a monsoon regime), a time-stratified fit
    should be considered — a documented limitation, not a silent one. The returned
    ``energy_gof_pct`` (WIND-9) guards the energy-relevant tail that a pooled CDF R² can mask.

    Raises:
        ValueError: if ``method`` is unsupported, the column is missing, or the series
            has no finite positive wind speeds to fit.
    """
    if method != "mle":
        raise ValueError(f"Unsupported Weibull fit method: {method!r} (only 'mle').")

    all_ws = _extract_strict_wind_speeds(series, ws_column)
    arr = all_ws[all_ws > 0.0]
    if len(arr) < 2:
        raise ValueError(
            f"Need >=2 positive wind speeds to fit a Weibull; got {len(arr)}."
        )

    shape_k, _loc, scale_c = stats.weibull_min.fit(arr, floc=0)

    sorted_ws = np.sort(arr)
    theoretical_cdf = stats.weibull_min.cdf(sorted_ws, shape_k, loc=0, scale=scale_c)
    empirical_cdf = np.arange(1, len(sorted_ws) + 1) / len(sorted_ws)
    ss_res = float(np.sum((empirical_cdf - theoretical_cdf) ** 2))
    ss_tot = float(np.sum((empirical_cdf - np.mean(empirical_cdf)) ** 2))
    r_squared = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    ks_result = stats.kstest(
        arr, lambda x: stats.weibull_min.cdf(x, shape_k, loc=0, scale=scale_c)
    )

    return WeibullFit(
        weibull_a=float(scale_c),
        weibull_k=float(shape_k),
        mean_ws_ms=float(arr.mean()),
        std_ws_ms=weibull_std(float(scale_c), float(shape_k)),
        r_squared=float(r_squared),
        ks_pvalue=float(ks_result.pvalue),
        energy_gof_pct=energy_moment_gof_pct(arr, float(scale_c), float(shape_k)),
        n_samples=int(len(arr)),
    )


def weibull_drift(
    a_fit: float,
    k_fit: float,
    a_declared: float,
    k_declared: float,
    tolerance_pct: float,
) -> WeibullDrift:
    """Relative drift of a fitted ``(A, k)`` against the declared baseline.

    Drift is ``100 * (fit - declared) / declared`` for each parameter; the result is
    ``within_tolerance`` when BOTH absolute drifts are <= ``tolerance_pct``. This is a
    VALIDATE-mode signal — it never mutates the declared values.
    """
    a_fit_f = _validate_positive_finite_param(a_fit, name="a_fit")
    k_fit_f = _validate_positive_finite_param(k_fit, name="k_fit")
    a_dec_f = _validate_positive_finite_param(a_declared, name="a_declared")
    k_dec_f = _validate_positive_finite_param(k_declared, name="k_declared")
    if (
        _is_bool_like(tolerance_pct)
        or not isinstance(tolerance_pct, (int, float, np.number))
        or not math.isfinite(float(tolerance_pct))
        or float(tolerance_pct) < 0.0
    ):
        raise ValueError(
            f"tolerance_pct must be a non-negative finite number, got {tolerance_pct!r}"
        )
    tol_f = float(tolerance_pct)
    a_drift = 100.0 * (a_fit_f - a_dec_f) / a_dec_f
    k_drift = 100.0 * (k_fit_f - k_dec_f) / k_dec_f
    within = abs(a_drift) <= tol_f and abs(k_drift) <= tol_f
    return WeibullDrift(
        a_declared=a_dec_f,
        k_declared=k_dec_f,
        a_fit=a_fit_f,
        k_fit=k_fit_f,
        a_drift_pct=float(a_drift),
        k_drift_pct=float(k_drift),
        tolerance_pct=tol_f,
        within_tolerance=bool(within),
    )


__all__ = [
    "WeibullFit",
    "WeibullDrift",
    "weibull_std",
    "fit_weibull_on_series",
    "weibull_drift",
]
