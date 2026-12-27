"""Analytic gross farm AEP: a Weibull resource integrated over a power curve.

This is the main wind engine's home for the integral that the AEP summary builder
(:mod:`wind_resource.aep_summary`), the AEP tornado and Monte Carlo modules in
``analytics/wind/``, the met-mast transfer and the Blue Whale wind scripts all share.
It moved here from ``analytics/wind/aep_tornado.py`` unchanged (#1615, owner ruling of
2026-11-16), so every live caller imports it from ``wind_resource/``.
``analytics.wind.aep_tornado`` re-exports these names, so there is one implementation.

Context:
    Sprint 10 - Issue #25 (AEP tornado sensitivities); moved under #1615.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

HOURS_PER_YEAR = 8760.0
# Fine wind-speed grid (m/s) for the analytic Weibull integral. Starts just above 0 (not
# 0.0): the Weibull pdf (v/a)**(k-1) is +inf at v=0 for shape k<1, which would poison the
# trapezoid normalisation and return NaN gross AEP. The 1e-4 floor (the bankable engine
# uses 0.01) keeps the integral finite for all k; for k>=1 the pdf is ~0 near zero so the
# floor shifts net AEP by <1e-3 GWh/turbine — negligible at reporting precision (canonical
# base AEP 473.84 GWh unchanged) but NOT bit-for-bit identical to a 0.01 lower bound.
_WS_GRID = np.arange(
    1e-4,  # arch01: numerical Weibull quadrature grid lower bound (m/s)
    30.0001,
    0.05,  # arch01: numerical Weibull quadrature grid step (m/s)
)


def _weibull_pdf(v: np.ndarray, a: float, k: float) -> np.ndarray:
    pdf = (k / a) * (v / a) ** (k - 1.0) * np.exp(-((v / a) ** k))
    return np.asarray(pdf, dtype=float)


def _require_positive_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{name} must be a positive finite number; got {value!r}")
    out = float(value)
    if not math.isfinite(out) or out <= 0.0:
        raise ValueError(f"{name} must be finite and > 0; got {value!r}")
    return out


def gross_aep_farm_gwh(
    weibull_a: float,
    weibull_k: float,
    curve_ws: np.ndarray,
    curve_power_kw: np.ndarray,
    n_turbines: int,
) -> float:
    """Analytic gross farm AEP (GWh) from a Weibull and a power curve.

    Shared with the #24 Monte-Carlo AEP module so both use the same method.

    WIND-3 (#484): cut-out is handled IMPLICITLY here via ``np.interp(..., right=0.0)`` — the
    supplied power curve must already encode the cut-out (its last point is the cut-out speed,
    above which interp returns 0). ``wind_resource.bankable_aep.gross_aep_weibull`` instead
    zeroes power EXPLICITLY outside ``[cut_in, cut_out]``. The two agree to well within 0.1%
    on every curve in the store, so this is a documented, bounded modelling-style difference,
    not a bug; the committed headline (464.3 GWh) is the FROZEN
    ``aep_summary_dutchbay_10mw.json`` value and is unaffected by either integrator at runtime.

    That agreement is now EXECUTED rather than asserted here (#1281):
    ``tests/analytics/test_gross_aep_integrator_parity.py`` pins it at 0.05% across the whole
    curve store and a sweep of the plausible site resource range. This is the module a reader
    should open for the live gross-AEP maths — ``bankable_aep`` carries the cross-check
    implementation, deliberately kept off the production path so it can act as its oracle.
    """
    a_f = _require_positive_finite(weibull_a, "weibull_a")
    k_f = _require_positive_finite(weibull_k, "weibull_k")
    if isinstance(n_turbines, bool) or not isinstance(n_turbines, (int, np.integer)):
        raise ValueError(f"n_turbines must be an integer >= 1; got {n_turbines!r}")
    n_turb = int(n_turbines)
    if n_turb < 1:
        raise ValueError(f"n_turbines must be >= 1; got {n_turb}")

    ws_arr = np.asarray(curve_ws)
    pw_arr = np.asarray(curve_power_kw)
    if ws_arr.dtype == np.bool_ or pw_arr.dtype == np.bool_:
        raise ValueError("curve_ws and curve_power_kw must be numeric, not boolean")
    ws_arr = np.asarray(ws_arr, dtype=float)
    pw_arr = np.asarray(pw_arr, dtype=float)
    if (
        ws_arr.ndim != 1
        or pw_arr.ndim != 1
        or ws_arr.shape != pw_arr.shape
        or ws_arr.size < 1
    ):
        raise ValueError(
            "curve_ws and curve_power_kw must be non-empty 1-D arrays of equal length"
        )
    if not (np.all(np.isfinite(ws_arr)) and np.all(np.isfinite(pw_arr))):
        raise ValueError("curve_ws and curve_power_kw must contain only finite values")

    max_ws = float(ws_arr.max())
    if max_ws <= float(_WS_GRID[-1]):
        grid = _WS_GRID
    else:
        step = float(_WS_GRID[1] - _WS_GRID[0])
        grid = np.arange(float(_WS_GRID[0]), max_ws + 2.0 * step, step)

    pdf = _weibull_pdf(grid, a_f, k_f)
    trap = float(np.trapezoid(pdf, grid))
    if not math.isfinite(trap) or trap <= 0.0:
        return 0.0
    # Preserve the true analytical Weibull mass on [grid[0], grid[-1]] instead of
    # distorting tail probability above the grid upper bound.
    cdf_low = math.exp(-((float(grid[0]) / a_f) ** k_f))
    cdf_high = math.exp(-((float(grid[-1]) / a_f) ** k_f))
    target_mass = max(0.0, cdf_low - cdf_high)
    pdf = pdf * (target_mass / trap)

    power = np.interp(grid, ws_arr, pw_arr, left=0.0, right=0.0)
    mean_power_kw = float(np.trapezoid(power * pdf, grid))
    per_turbine_gwh = mean_power_kw * HOURS_PER_YEAR / 1e6
    return per_turbine_gwh * n_turb


__all__ = ["HOURS_PER_YEAR", "gross_aep_farm_gwh"]
