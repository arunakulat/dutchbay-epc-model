"""Lender-grade (bankable) AEP engine.

A transparent, standards-referenced annual-energy-production chain for a
DFI/lender assessment:

1. **Air density correction** — IEC 61400-12-1 wind-speed normalization
   ``v_corr = v * (rho_site / rho_ref)**(1/3)`` applied to a reference-density
   power curve (vs the older approach of scaling power by ``rho``).
2. **Gross AEP** — analytic integration of the (optionally density-corrected)
   power curve over the site Weibull distribution.
3. **Granular wake** — per-turbine wake loss over the real layout via PyWake
   (DTU), default Bastankhah–Porte-Agel Gaussian, using the turbine's thrust
   (Ct) curve. Replaces a flat ``wake_loss_pct`` placeholder. PyWake is an
   optional dependency (``[wind]`` extra), guarded by ``_require_pywake``.
4. **Uncertainty build-up** — IEC 61400-15-2 P50/P75/P90 from a relative
   uncertainty budget combined in quadrature, separating the time-averageable
   interannual variability so a 1-year and an N-year (project-life) P90 are
   both emitted.

All inputs are config-driven (GWTF ARCH-01). No finance logic lives here.

WHICH PARTS OF THIS MODULE THE LENDER PATH ACTUALLY CALLS (#1281)
-----------------------------------------------------------------
The committed headline is assembled by
:func:`wind_resource.aep_summary.build_aep_summary_from_config`, which calls
(1) :func:`density_velocity_factor`, (3) :func:`model_wake_loss` and (4)
:func:`exceedance_levels` / :class:`UncertaintyBudget` from here — but takes (2) gross
AEP from :func:`wind_resource.aep_integral.gross_aep_farm_gwh`, not from
:func:`gross_aep_weibull` below. That is deliberate: keeping a second, independently
written integrator OUT of the production path is what lets it serve as an oracle for
the one that is in it (``TEST-01``), and the two are pinned to agree by
``tests/analytics/test_gross_aep_integrator_parity.py``.

Stated here because the module's name otherwise implies the whole chain runs from this
file, and a reviewer looking for the live gross-AEP maths would read dead code.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
from dataclasses import asdict, dataclass, fields, replace
from functools import lru_cache
from math import exp, fsum, isclose, isfinite
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from analytics.core.exceedance import EXCEEDANCE_Z, shared_sigma_defaults

logger = logging.getLogger(__name__)

IEC_REFERENCE_AIR_DENSITY_KGM3 = (
    1.225  # arch01: ISO 2533 / IEC 61400-12-1 standard sea-level air density (kg/m3)
)
# Standard 8760-h year — MUST match analytics.wind.losses_model.HOURS_PER_YEAR and
# wind_resource.aep_integral.HOURS_PER_YEAR
# so the bankable and analytic engines reconcile exactly (was 8766 mean-Julian, a ~0.07%
# cross-engine drift; enforced by tests/lint/test_wind_aep_config_compliance.py).
HOURS_PER_YEAR = 8760.0

# Normal-distribution z-scores for exceedance probabilities (P_x = P50 - z*sigma).
# Sourced from the shared analytics.core.exceedance table so the wind and solar
# exceedance build-ups can never silently diverge (one table, parity-tested).
_EXCEEDANCE_Z = EXCEEDANCE_Z


# ---------------------------------------------------------------------------
# 1. Air density correction (IEC 61400-12-1)
# ---------------------------------------------------------------------------
def density_velocity_factor(
    rho_site_kgm3: float, rho_ref_kgm3: float = IEC_REFERENCE_AIR_DENSITY_KGM3
) -> float:
    """IEC 61400-12-1 wind-speed normalization factor ``(rho_site/rho_ref)**(1/3)``.

    To read site power at site wind speed ``v`` off a ``rho_ref``-referenced
    curve, evaluate the curve at ``v * factor``. For ``rho_site < rho_ref`` the
    factor is < 1 (a leftward shift), i.e. less power at a given wind speed.

    Args:
        rho_site_kgm3: Site air density (kg/m^3).
        rho_ref_kgm3: Reference air density the curve is defined at (default 1.225).

    Returns:
        The multiplicative wind-speed correction factor.
    """
    rho_site = positive_figure(rho_site_kgm3, "rho_site_kgm3")
    rho_ref = positive_figure(rho_ref_kgm3, "rho_ref_kgm3")
    return float((rho_site / rho_ref) ** (1.0 / 3.0))


# ---------------------------------------------------------------------------
# 2. Gross AEP via Weibull integration
# ---------------------------------------------------------------------------
def _weibull_pdf(v: np.ndarray, a: float, k: float) -> np.ndarray:
    return np.asarray(
        (k / a) * (v / a) ** (k - 1.0) * np.exp(-((v / a) ** k)), dtype=float
    )


@dataclass(frozen=True)
class GrossAEPResult:
    """Gross (pre-loss) AEP for one turbine + farm, with the CF used."""

    capacity_factor: float
    aep_mwh_per_turbine: float
    aep_gwh_farm: float
    n_turbines: int
    density_factor: float


def gross_aep_weibull(
    *,
    wind_speed_ms: Sequence[float],
    power_kw: Sequence[float],
    weibull_a: float,
    weibull_k: float,
    rated_power_kw: float,
    n_turbines: int,
    cut_in_ms: float,
    cut_out_ms: float,
    rho_site_kgm3: Optional[float] = None,
    rho_ref_kgm3: float = IEC_REFERENCE_AIR_DENSITY_KGM3,
) -> GrossAEPResult:
    """Integrate a power curve over a site Weibull to a gross CF + AEP.

    The curve is optionally air-density corrected (IEC 61400-12-1 v-shift) when
    ``rho_site_kgm3`` is given.

    NOT THE PRODUCTION INTEGRATOR (#1281). Despite this module's name, the gross AEP
    behind the committed headline is computed by
    :func:`wind_resource.aep_integral.gross_aep_farm_gwh`, which
    :func:`wind_resource.aep_summary.build_aep_summary_from_config` calls; this
    function has no production caller. It is retained deliberately, as an independently
    written second implementation that the lender path can be checked against — an
    oracle in the ``TEST-01`` sense, which it could not be if the production path used it.

    The two differ in two documented ways: cut-out is EXPLICIT here (power zeroed outside
    ``[cut_in_ms, cut_out_ms]``) and implicit there (``np.interp(..., right=0.0)``, so the
    supplied curve must encode its own cut-out), and the quadrature grids differ (a
    3,000-point ``linspace`` here, a 0.05 m/s ``arange`` there). They agree to well within
    0.1% on every curve in the store — verified by
    ``tests/analytics/test_gross_aep_integrator_parity.py``, which pins the tolerance rather
    than leaving the agreement as a docstring assertion.
    """
    a_f = positive_figure(weibull_a, "weibull_a")
    k_f = positive_figure(weibull_k, "weibull_k")
    rated_kw = positive_figure(rated_power_kw, "rated_power_kw")
    if isinstance(n_turbines, bool) or not isinstance(n_turbines, (int, np.integer)):
        raise ValueError(f"n_turbines must be an integer >= 1; got {n_turbines!r}")
    n_turb = int(n_turbines)
    if n_turb < 1:
        raise ValueError(f"n_turbines must be >= 1; got {n_turb}")
    cut_in_f = _finite_non_negative_figure(cut_in_ms, "cut_in_ms")
    cut_out_f = _finite_non_negative_figure(cut_out_ms, "cut_out_ms")
    if cut_out_f < cut_in_f:
        raise ValueError(f"cut_out_ms ({cut_out_f}) must be >= cut_in_ms ({cut_in_f})")

    ws_raw = np.asarray(wind_speed_ms)
    pw_raw = np.asarray(power_kw)
    if ws_raw.dtype == np.bool_ or pw_raw.dtype == np.bool_:
        raise ValueError("wind_speed_ms and power_kw must be numeric, not boolean")
    ws = np.asarray(ws_raw, dtype=float)
    pw = np.asarray(pw_raw, dtype=float)
    if ws.ndim != 1 or pw.ndim != 1 or ws.shape != pw.shape or ws.size < 1:
        raise ValueError(
            "wind_speed_ms and power_kw must be non-empty 1-D arrays of equal length"
        )
    if not (np.all(np.isfinite(ws)) and np.all(np.isfinite(pw))):
        raise ValueError("wind_speed_ms and power_kw must contain only finite values")

    factor = (
        density_velocity_factor(rho_site_kgm3, rho_ref_kgm3)
        if rho_site_kgm3 is not None
        else 1.0
    )

    v_top = max(30.0, cut_out_f + 0.05)  # arch01: extend quadrature past cut-out
    v = np.linspace(
        0.01,  # arch01: numerical Weibull quadrature lower bound avoiding 0^k singularity (m/s)
        v_top,
        3000,
    )
    pdf = _weibull_pdf(v, a_f, k_f)
    trap = float(np.trapezoid(pdf, v))
    if not isfinite(trap) or trap <= 0.0:
        return GrossAEPResult(
            capacity_factor=0.0,
            aep_mwh_per_turbine=0.0,
            aep_gwh_farm=0.0,
            n_turbines=n_turb,
            density_factor=factor,
        )
    target_mass = max(
        0.0, exp(-((float(v[0]) / a_f) ** k_f)) - exp(-((float(v[-1]) / a_f) ** k_f))
    )
    pdf = pdf * (target_mass / trap)

    # Density correction: look up the reference curve at the shifted speed.
    p_of_v = np.interp(v * factor, ws, pw, left=0.0, right=pw[-1])
    p_of_v = np.where((v < cut_in_f) | (v > cut_out_f), 0.0, p_of_v)

    mean_power_kw = float(np.trapezoid(p_of_v * pdf, v))
    cf = mean_power_kw / rated_kw
    aep_mwh = mean_power_kw / 1000.0 * HOURS_PER_YEAR
    return GrossAEPResult(
        capacity_factor=cf,
        aep_mwh_per_turbine=aep_mwh,
        aep_gwh_farm=aep_mwh * n_turb / 1000.0,
        n_turbines=n_turb,
        density_factor=factor,
    )


# ---------------------------------------------------------------------------
# 3. Granular wake (PyWake, optional dependency)
# ---------------------------------------------------------------------------
def _require_pywake() -> Any:
    """Import PyWake or raise a clear, actionable error (CASPER optional-dep guard)."""
    try:
        import py_wake  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised when extra missing
        raise RuntimeError(
            "The granular wake model requires PyWake (the [wind] extra). "
            "Install with: pip install -e '.[wind]'  (or: pip install py-wake)."
        ) from exc
    return py_wake


# Niayifar & Porte-Agel (2016, Energies 9(9):741, doi:10.3390/en9090741) TI-based closure
# for the Bastankhah-Porte-Agel 2014 Gaussian wake-expansion coefficient. Eq. (15) specifies
# k* = 0.3837*I + 0.003678 (0.065 < I < 0.15) using local streamwise TI; this module keeps the
# rounded 0.38*TI + 0.004 ambient-TI convention. This is the ONLY place the closure is written;
# both ``model_wake_loss`` and the coastal-TI sensitivity share it so they can never drift.
_K_STAR_SLOPE = (
    0.38  # arch01: Niayifar & Porte-Agel (2016) wake-expansion closure slope
)
_K_STAR_INTERCEPT = (
    0.004  # arch01: Niayifar & Porte-Agel (2016) wake-expansion closure intercept
)

_DEFAULTS_PATH = Path(__file__).resolve().parents[1] / "config" / "defaults.yaml"


@lru_cache(maxsize=None)
def _read_wind_figures(
    path: Path, block_name: str, names: Tuple[str, ...]
) -> Tuple[Tuple[str, float], ...]:
    import yaml  # only a run that needs the shared figures reads them

    where = f"defaults.wind_resource.{block_name} in {path.name}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        block = data["defaults"]["wind_resource"][block_name]
    except (KeyError, TypeError):
        block = None
    if not isinstance(block, Mapping):
        raise ValueError(f"{where} is missing")
    if set(block) != set(names):
        raise ValueError(
            f"{where} must state exactly {sorted(names)}; "
            f"differs in {sorted(set(block) ^ set(names), key=str)}"
        )
    return tuple(
        (name, positive_figure(block[name], f"{where}: {name}")) for name in names
    )


def _finite_non_negative_figure(value: Any, where: str) -> float:
    """``value`` as a float, refused when it is not a finite number >= 0."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, np.number))
        or not isfinite(float(value))
        or float(value) < 0.0
    ):
        raise ValueError(f"{where} must be a finite number >= 0, got {value!r}")
    return float(value)


def positive_figure(value: Any, where: str) -> float:
    """``value`` as a float, refused when it is not a finite number above zero."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, np.number))
        or not isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise ValueError(f"{where} must be a finite number above 0, got {value!r}")
    return float(value)


def shared_wind_figures(block_name: str, names: Tuple[str, ...]) -> Dict[str, float]:
    """Figures of ``defaults.wind_resource`` in ``config/defaults.yaml`` (#2697).

    They belong to no project. A caller uses one only where the scenario states none, and
    names it in its result.

    Args:
        block_name: ``wake_model`` or ``aep_tornado``.
        names: The figures that the caller needs. The block must state exactly these.

    Raises:
        ValueError: If the block is missing, leaves a figure out, names another or holds no
            finite number above zero.
    """
    return dict(_read_wind_figures(_DEFAULTS_PATH, block_name, names))


def default_turbulence_intensity() -> float:
    """The turbulence of a live wake calculation whose scenario states none (a fraction)."""
    name = "turbulence_intensity"
    value = shared_wind_figures("wake_model", (name,))[name]
    if value > 1.0:
        raise ValueError(
            f"defaults.wind_resource.wake_model.{name} is a fraction, got {value!r}"
        )
    return value


def default_wind_rose_sectors() -> int:
    """Default wind-rose sector count from ``config/defaults.yaml`` (#2919, ARCH-01)."""
    name = "n_sectors"
    value = shared_wind_figures("wind_rose", (name,))[name]
    if value != int(value):
        raise ValueError(
            f"defaults.wind_resource.wind_rose.{name} must be an integer, got {value!r}"
        )
    return int(value)


def gaussian_k_star(turbulence_intensity: float) -> float:
    """Bastankhah-Porte-Agel Gaussian wake-growth rate ``k* = 0.38*TI + 0.004``.

    The single source of truth for the TI -> ``k*`` closure (Niayifar & Porte-Agel
    2016). Lower ambient TI (a low-roughness coastal/water site, z0 ~ 0.01-0.1 m) gives
    a smaller ``k*`` and hence slower wake recovery-width growth; the *net* effect on
    array wake LOSS is site-and-layout-specific and is what the sensitivity discloses.
    """
    return _K_STAR_SLOPE * float(turbulence_intensity) + _K_STAR_INTERCEPT


@dataclass(frozen=True)
class TurbineWake:
    """One turbine's share of a wake run, in layout order.

    ``sector_wake_loss_pct`` and ``sector_energy_share`` follow the wind-rose sectors
    (sector 0 centred on North). The energy share is the turbine's waked energy rose: the
    fraction of its waked energy that arrives from each sector.
    """

    index: int
    counted: bool
    aep_gross_gwh: float
    aep_wake_gwh: float
    wake_loss_pct: float
    sector_wake_loss_pct: Tuple[float, ...]
    sector_energy_share: Tuple[float, ...]


@dataclass(frozen=True)
class WakeResult:
    """Modeled wake loss over a layout."""

    wake_loss_pct: float
    deficit_model: str
    n_turbines: int
    aep_gross_gwh: float
    aep_wake_gwh: float
    #: Every turbine in layout order, counted or not (#1589 per-turbine sensitivity).
    #: The farm figures above are computed exactly as before and do not depend on it.
    per_turbine: Tuple[TurbineWake, ...] = ()


def model_wake_loss(
    *,
    wind_speed_ms: Sequence[float],
    power_kw: Sequence[float],
    thrust_coefficient: Sequence[float],
    rotor_diameter_m: float,
    hub_height_m: float,
    layout_x_m: Sequence[float],
    layout_y_m: Sequence[float],
    weibull_a: float,
    weibull_k: float,
    wind_rose_freq: Optional[Sequence[float]] = None,
    turbulence_intensity: float,
    deficit_model: str = "bastankhah",
    counted: Optional[Sequence[bool]] = None,
) -> WakeResult:
    """Per-turbine wake loss via PyWake over the real layout + wind rose.

    Args:
        thrust_coefficient: Ct(ws) curve aligned to ``wind_speed_ms``.
        layout_x_m/layout_y_m: turbine positions (m); equal length = n_turbines.
        wind_rose_freq: directional frequency per equal sector (sums to 1); when
            None an omnidirectional rose is used (conservative for a single row).
        deficit_model: 'bastankhah' (primary) or 'turbopark' (conservative
            deep-array cross-check).
        counted: optional per-turbine flags, aligned to the layout. A turbine flagged
            ``False`` stands in the flow and wakes its neighbours, but its energy is left
            out of the gross, waked and loss figures (#1577: a neighbouring project's
            turbine inside the array). ``None`` counts every turbine, as before.

    Returns:
        A :class:`WakeResult` with the modeled wake loss percentage over the counted
        turbines; ``n_turbines`` is the number counted.

    Raises:
        ValueError: If ``counted`` does not match the layout or counts no turbine.
    """
    _require_pywake()
    from py_wake.literature.gaussian_models import Bastankhah_PorteAgel_2014
    from py_wake.site import UniformWeibullSite
    from py_wake.wind_turbines import WindTurbine
    from py_wake.wind_turbines.power_ct_functions import PowerCtTabular

    ws = np.asarray(wind_speed_ms, dtype=float)
    wt = WindTurbine(
        name="ref",
        diameter=float(rotor_diameter_m),
        hub_height=float(hub_height_m),
        powerCtFunction=PowerCtTabular(
            ws,
            np.asarray(power_kw, dtype=float) * 1000.0,
            "w",
            np.asarray(thrust_coefficient, dtype=float),
        ),
    )

    n_sectors = len(wind_rose_freq) if wind_rose_freq is not None else 12
    freq = (
        np.asarray(wind_rose_freq, dtype=float)
        if wind_rose_freq is not None
        else np.full(n_sectors, 1.0 / n_sectors)
    )
    freq = freq / freq.sum()
    site = UniformWeibullSite(
        p_wd=freq,
        a=[float(weibull_a)] * n_sectors,
        k=[float(weibull_k)] * n_sectors,
        ti=float(turbulence_intensity),
    )

    model = deficit_model.lower()
    if model in ("turbopark", "turbo", "turbo_gaussian"):
        from py_wake.deficit_models.gaussian import TurboGaussianDeficit
        from py_wake.wind_farm_models import PropagateDownwind

        wfm = PropagateDownwind(site, wt, wake_deficitModel=TurboGaussianDeficit())
        model_name = "TurboGaussian (TurbOPark)"
    else:
        # Wake-expansion coefficient k*: Niayifar & Porte-Agel (2016) TI-based
        # relation k* = 0.38*I + 0.004. Lowering the ambient TI (a low-roughness
        # coastal site) lowers k*; the shared :func:`gaussian_k_star` is the single
        # source of the closure so the sensitivity can never drift from the engine.
        k_star = gaussian_k_star(turbulence_intensity)
        wfm = Bastankhah_PorteAgel_2014(site, wt, k=k_star)
        model_name = f"Bastankhah-PorteAgel 2014 (Gaussian, k*={k_star:.4f})"

    x = np.asarray(layout_x_m, dtype=float)
    y = np.asarray(layout_y_m, dtype=float)
    if counted is None:
        mask = np.ones(len(x), dtype=bool)
    else:
        mask = np.asarray([bool(c) for c in counted], dtype=bool)
        if mask.shape != x.shape:
            raise ValueError(
                f"counted has {mask.size} flags for a layout of {x.size} turbines; "
                "give one flag per turbine."
            )
        if not mask.any():
            raise ValueError("counted flags no turbine; at least one must be counted.")
    sim = wfm(x, y)
    if counted is None:
        aep_wake = float(sim.aep().sum())
        aep_gross = float(sim.aep(with_wake_loss=False).sum())
    else:
        per_wt_wake = np.asarray(sim.aep().sum(["wd", "ws"]).values, dtype=float)
        per_wt_gross = np.asarray(
            sim.aep(with_wake_loss=False).sum(["wd", "ws"]).values, dtype=float
        )
        aep_wake = float(per_wt_wake[mask].sum())
        aep_gross = float(per_wt_gross[mask].sum())
    wake_loss = 1.0 - aep_wake / aep_gross if aep_gross > 0 else 0.0
    return WakeResult(
        wake_loss_pct=100.0 * wake_loss,
        deficit_model=model_name,
        n_turbines=int(mask.sum()),
        aep_gross_gwh=aep_gross,
        aep_wake_gwh=aep_wake,
        per_turbine=_per_turbine(sim, mask, n_sectors),
    )


def _per_turbine(sim: Any, mask: np.ndarray, n_sectors: int) -> Tuple[TurbineWake, ...]:
    """Split a PyWake simulation into per-turbine totals and sector roses.

    PyWake resolves the rose into fine wind directions; each is assigned to its
    North-centred sector the same way :mod:`analytics.wind.wind_rose` bins bearings.
    """
    waked = sim.aep().sum("ws")
    gross = sim.aep(with_wake_loss=False).sum("ws")
    wd = np.asarray(waked["wd"].values, dtype=float)
    width = 360.0 / n_sectors
    sector = np.floor(np.mod(wd + width / 2.0, 360.0) / width).astype(int) % n_sectors
    w = np.asarray(waked.transpose("wt", "wd").values, dtype=float)
    g = np.asarray(gross.transpose("wt", "wd").values, dtype=float)
    out: List[TurbineWake] = []
    for i in range(w.shape[0]):
        w_sec = np.bincount(sector, weights=w[i], minlength=n_sectors)
        g_sec = np.bincount(sector, weights=g[i], minlength=n_sectors)
        w_tot, g_tot = float(w[i].sum()), float(g[i].sum())
        out.append(
            TurbineWake(
                index=i,
                counted=bool(mask[i]),
                aep_gross_gwh=g_tot,
                aep_wake_gwh=w_tot,
                wake_loss_pct=100.0 * (1.0 - w_tot / g_tot) if g_tot > 0 else 0.0,
                sector_wake_loss_pct=tuple(
                    float(100.0 * (1.0 - ws_ / gs_)) if gs_ > 0 else 0.0
                    for ws_, gs_ in zip(w_sec, g_sec, strict=True)
                ),
                sector_energy_share=tuple(
                    float(v / w_tot) if w_tot > 0 else 0.0 for v in w_sec
                ),
            )
        )
    return tuple(out)


@dataclass(frozen=True)
class WakeTISensitivityPoint:
    """One (TI, k*, wake-loss%) triple from a coastal-TI sensitivity sweep."""

    turbulence_intensity: float
    k_star: float
    wake_loss_pct: float
    #: wake-loss % at this TI minus wake-loss % at the sweep's baseline TI.
    delta_wake_loss_pct: float


@dataclass(frozen=True)
class WakeTISensitivity:
    """Array-wake-loss sensitivity to ambient turbulence intensity (issue #832).

    The honest-economics disclosure: rather than silently baking a new coastal wake
    number in, this surfaces HOW array wake loss moves as the site TI is lowered from
    the onshore-default value toward a low-roughness coastal value, over the REAL
    layout + wind rose (numbers come from actual PyWake recomputation, never a table).
    """

    baseline_ti: float
    baseline_wake_loss_pct: float
    points: Sequence[WakeTISensitivityPoint]

    def per_0p01_ti_pct(self) -> Optional[float]:
        """Mean Δ(wake-loss %) per 0.01 TI shift across the swept range (a screening slope).

        Returns ``None`` when fewer than two points were swept.
        """
        if len(self.points) < 2:
            return None
        lo, hi = self.points[0], self.points[-1]
        d_ti = hi.turbulence_intensity - lo.turbulence_intensity
        if d_ti == 0.0:
            return None
        return (
            (hi.wake_loss_pct - lo.wake_loss_pct)
            / d_ti
            * 0.01  # arch01: percentage-point to fractional TI unit conversion (1 pp = 0.01)
        )


def wake_loss_ti_sensitivity(
    *,
    wind_speed_ms: Sequence[float],
    power_kw: Sequence[float],
    thrust_coefficient: Sequence[float],
    rotor_diameter_m: float,
    hub_height_m: float,
    layout_x_m: Sequence[float],
    layout_y_m: Sequence[float],
    weibull_a: float,
    weibull_k: float,
    wind_rose_freq: Optional[Sequence[float]] = None,
    baseline_ti: float,
    ti_grid: Sequence[float] = (0.06, 0.08, 0.10, 0.12, 0.14),
    deficit_model: str = "bastankhah",
) -> WakeTISensitivity:
    """Recompute array wake loss over a grid of ambient TI values (issue #832).

    This is a SCREENING disclosure, not a committed KPI: it re-runs
    :func:`model_wake_loss` over the real layout/wind-rose at each TI in ``ti_grid``
    (plus ``baseline_ti`` if absent) so a lender can see the wake-loss slope vs TI and
    judge how much a coastal-appropriate (lower-roughness, lower-TI) assumption would
    move the number. It changes NO committed value; the caller decides whether to adopt
    a new TI (a dated, oracle-gated config edit), and that adoption is out of scope here.

    Args:
        ti_grid: ambient turbulence intensities to evaluate (fractions, e.g. 0.08).
        baseline_ti: the reference TI the deltas are measured against, the project's own.
            Added to the grid if not already present.

    Returns:
        A :class:`WakeTISensitivity` with a ``WakeTISensitivityPoint`` per TI, sorted by
        TI ascending, and the Δwake-loss vs the baseline.
    """
    _require_pywake()
    tis = sorted({round(float(t), 6) for t in ti_grid} | {round(float(baseline_ti), 6)})

    def _loss(ti: float) -> float:
        res = model_wake_loss(
            wind_speed_ms=wind_speed_ms,
            power_kw=power_kw,
            thrust_coefficient=thrust_coefficient,
            rotor_diameter_m=rotor_diameter_m,
            hub_height_m=hub_height_m,
            layout_x_m=layout_x_m,
            layout_y_m=layout_y_m,
            weibull_a=weibull_a,
            weibull_k=weibull_k,
            wind_rose_freq=wind_rose_freq,
            turbulence_intensity=ti,
            deficit_model=deficit_model,
        )
        return float(res.wake_loss_pct)

    loss_by_ti = {ti: _loss(ti) for ti in tis}
    base_key = round(float(baseline_ti), 6)
    baseline_loss = loss_by_ti[base_key]
    points = [
        WakeTISensitivityPoint(
            turbulence_intensity=ti,
            k_star=gaussian_k_star(ti),
            wake_loss_pct=loss_by_ti[ti],
            delta_wake_loss_pct=loss_by_ti[ti] - baseline_loss,
        )
        for ti in tis
    ]
    return WakeTISensitivity(
        baseline_ti=base_key,
        baseline_wake_loss_pct=baseline_loss,
        points=points,
    )


# ---------------------------------------------------------------------------
# 4. IEC 61400-15-2 uncertainty build-up
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class UncertaintyBudget:
    """Relative (% of P50 AEP) 1-sigma uncertainties — IEC 61400-15-2 categories.

    All but ``interannual_variability_pct`` are treated as systematic (constant
    over the project life); the interannual term is time-averageable and is
    divided by sqrt(life_years) for the multi-year P90.

    WIND-6 (#484): these category sigmas are NOT hardcoded into the AEP path — every field
    is an input. A scenario states its own under ``resource.uncertainty.*`` (see
    ``wind_resource.aep_summary._uncertainty_from_config``); for one that it leaves out,
    :meth:`shared_defaults` gives the shared figure of ``config/defaults.yaml`` (#2697). The ``interannual_variability_pct``
    in particular CAN and should be validated against the value COMPUTED from the site
    timeseries (``wind_analyzer.calculate_interannual_variability`` -> ``cov_annual_ws``):
    :func:`interannual_variability_drift` surfaces the computed-vs-assumed gap so the assumed
    figure is no longer asserted blind. Adopting the measured value is a deliberate, dated config
    edit (it moves the committed P90), NOT an automatic side effect — the same validate-mode
    discipline as the Weibull-drift check.
    """

    wind_measurement_pct: float
    long_term_pct: float
    vertical_extrapolation_pct: float
    horizontal_flow_pct: float
    power_curve_pct: float
    wake_model_pct: float
    interannual_variability_pct: float

    def __post_init__(self) -> None:
        for f in fields(self):
            _finite_non_negative_figure(getattr(self, f.name), f.name)

    @classmethod
    def shared_defaults(cls) -> "UncertaintyBudget":
        """The shared figures of ``config/defaults.yaml``, which belong to no project."""
        names = tuple(f.name for f in fields(cls))
        return cls(**shared_sigma_defaults("wind_resource", names))

    def systematic_sigma_pct(self, correlation: float = 0.0) -> float:
        """Combined sigma of the systematic (non-IAV) categories.

        ``correlation`` rho in [0, 1] is a uniform inter-category correlation. The
        standard IEC 61400-15-2 convention combines categories as the root-sum-of-
        squares (rho=0, uncorrelated) — but empirical work (e.g. Lee & Fields, 2021, Wind Energy Science 6:311-365, doi:10.5194/wes-6-311-2021) shows this
        understates total uncertainty. With a single uniform rho the variance is
        ``(1-rho)*RSS^2 + rho*(sum sigma)^2``, so rho=0 -> RSS and rho=1 -> linear sum
        (fully correlated). Default 0.0 preserves the IEC RSS baseline.
        """
        rho = _finite_non_negative_figure(correlation, "correlation")
        if rho > 1.0:
            raise ValueError(f"correlation must lie in [0, 1], got {correlation!r}")
        sigmas = (
            self.wind_measurement_pct,
            self.long_term_pct,
            self.vertical_extrapolation_pct,
            self.horizontal_flow_pct,
            self.power_curve_pct,
            self.wake_model_pct,
        )
        rss_sq = float(sum(s**2 for s in sigmas))
        lin_sq = float(sum(sigmas)) ** 2
        return float(np.sqrt((1.0 - rho) * rss_sq + rho * lin_sq))

    def combined_sigma_pct(self, life_years: float, correlation: float = 0.0) -> float:
        """Total sigma for an averaging window of ``life_years`` years."""
        years = positive_figure(life_years, "life_years")
        if years < 1.0:
            raise ValueError(f"life_years must be >= 1, got {life_years!r}")
        iav = self.interannual_variability_pct / np.sqrt(years)
        return float(np.sqrt(self.systematic_sigma_pct(correlation) ** 2 + iav**2))


#: The seven IEC 61400-15-2 category sigmas ``budget_from_mapping`` consumes —
#: derived from the dataclass fields so this allowlist can never drift from them.
_SIGMA_KEYS: frozenset[str] = frozenset(f.name for f in fields(UncertaintyBudget))

#: Policy knobs that legitimately share the ``resource.uncertainty`` mapping but are
#: deliberately consumed by the CALLERS, never by this parser (the #653/#618 split):
#: ``wind_resource.energy_calculator.calculate_net_aep`` and
#: ``wind_resource.aep_summary._uncertainty_from_config`` read these directly.
_CALLER_POLICY_KEYS: frozenset[str] = frozenset(
    {"p50_haircut_pct", "correlation", "life_years"}
)


def budget_from_mapping(uncertainty: Mapping[str, Any]) -> UncertaintyBudget:
    """Build an :class:`UncertaintyBudget` from a ``resource.uncertainty``-shaped mapping.

    Consumes ONLY the seven IEC 61400-15-2 category sigmas; a key that is absent takes
    the shared figure of ``config/defaults.yaml``, so an empty mapping gives
    ``UncertaintyBudget.shared_defaults()`` exactly. The policy knobs that also live under
    ``resource.uncertainty`` (``p50_haircut_pct``, ``correlation``, ``life_years``) are
    deliberately NOT resolved here — each consumer applies its own policy layer (the
    bankable builder's haircut default vs the timeseries diagnostic's 0.0 pin is an
    open policy question, #653), and keeping this helper policy-free is what lets both
    layers share ONE sigma parser that cannot drift (#618).

    Any OTHER key fails loud (CESSPIT, #683): a typo'd sigma
    (``wind_measurment_pct``) previously yielded the ALL-defaults budget silently —
    the worst failure mode for a lender-facing P90. The error names the unknown
    key(s), spells out the full allowlist, and suggests the nearest valid key.

    Raises:
        ValueError: the mapping carries a key that is neither one of the seven
            sigma fields nor a caller-consumed policy knob.
    """
    allowed = _SIGMA_KEYS | _CALLER_POLICY_KEYS
    unknown = sorted(str(k) for k in uncertainty if k not in allowed)
    if unknown:
        valid = sorted(allowed)
        described: list[str] = []
        for key in unknown:
            close = difflib.get_close_matches(key, valid, n=1)
            hint = f" (did you mean {close[0]!r}?)" if close else ""
            described.append(f"{key!r}{hint}")
        raise ValueError(
            "resource.uncertainty has unknown key(s): "
            + ", ".join(described)
            + ". Valid IEC 61400-15-2 sigma keys: "
            + ", ".join(sorted(_SIGMA_KEYS))
            + "; caller-consumed policy knobs: "
            + ", ".join(sorted(_CALLER_POLICY_KEYS))
            + "."
        )
    own = {
        k: _finite_non_negative_figure(uncertainty[k], f"resource.uncertainty.{k}")
        for k in _SIGMA_KEYS
        if k in uncertainty
    }
    return replace(UncertaintyBudget.shared_defaults(), **own)


def sigmas_from_shared_defaults(uncertainty: Mapping[str, Any]) -> List[str]:
    """The one-sigma figures that the scenario leaves out, so the shared ones are used."""
    return sorted(_SIGMA_KEYS - set(uncertainty))


def interannual_variability_drift(
    computed_cov_pct: float,
    assumed_pct: float,
    tolerance_pct: float = 1.5,
) -> Dict[str, Any]:
    """Validate the ASSUMED interannual-variability sigma against the COMPUTED one (WIND-6).

    The bankable P90 build-up uses ``UncertaintyBudget.interannual_variability_pct``: the
    scenario's own figure, or the shared default. The site timeseries independently yields an interannual CoV
    (``wind_analyzer.calculate_interannual_variability`` -> ``cov_annual_ws``). This compares
    the two and returns the absolute drift (percentage points) plus a ``within_tolerance`` flag,
    so a lender can see whether the assumed IAV is conservative (assumed >= computed) or
    optimistic (assumed < computed) relative to the data. It is a VALIDATE-mode signal only — it
    NEVER mutates the budget or the committed P90; adopting ``computed_cov_pct`` is a deliberate
    config edit. Mirrors :func:`wind_resource.weibull_fit.weibull_drift`.
    """
    computed = _finite_non_negative_figure(computed_cov_pct, "computed_cov_pct")
    assumed = _finite_non_negative_figure(assumed_pct, "assumed_pct")
    tol = _finite_non_negative_figure(tolerance_pct, "tolerance_pct")
    drift_pp = computed - assumed
    return {
        "computed_iav_pct": round(computed, 4),
        "assumed_iav_pct": round(assumed, 4),
        "drift_pp": round(drift_pp, 4),
        "within_tolerance": abs(drift_pp) <= tol,
        "tolerance_pp": tol,
        # assumed >= computed -> the bankable P90 is conservative on interannual risk.
        "assumed_is_conservative": assumed >= computed,
    }


@dataclass(frozen=True)
class ExceedanceResult:
    p50_gwh: float
    p75_gwh: float
    p90_1yr_gwh: float
    p90_life_gwh: float
    sigma_1yr_pct: float
    sigma_life_pct: float
    life_years: int


#: Recommended default pre-construction P50 over-prediction haircut (%), applied by the config
#: layer (:func:`wind_resource.aep_summary._uncertainty_from_config`) ONLY when a
#: scenario declares no ``resource.uncertainty.p50_haircut_pct``. Operational P50s run BELOW
#: pre-construction model estimates: Hammond & Simley (WES 2026, doi:10.5194/wes-11-1251-2026) measure a −6.6%/−7.4%
#: pre-construction bias, and the operational-vs-predicted validation literature places the
#: adjustment in a ~0–7% range. 5.0% is a documented default that is deliberately CONSERVATIVE —
#: it sits below the WES-2026 central estimate — for a project WITHOUT its own operational or
#: third-party EYA. A project that HAS an EYA should override it: the DutchBay lender case sets 2.0%
#: (its bankable P50 464.3 GWh — modelled 473.8, post-2% — matches the Envision EN220 EYA P50 464.5
#: to within 0.04%; note that corroboration bounds MODEL-vs-EYA drift, not EYA-vs-operations bias —
#: the EN220 EYA is the OEM's own pre-construction estimate, i.e. the WES-2026 population, so the 2.0%
#: is a separately-authorized calibration choice, not a claim that the model beats the measured bias).
#: The :func:`exceedance_levels` KERNEL keeps a 0.0 identity default — this is a *policy* default,
#: applied only at config consumption, never in the math. Wind-only by design; the solar exceedance
#: layer (:mod:`solar_resource.exceedance`) intentionally stays 0.0. (#587)
RECOMMENDED_P50_HAIRCUT_PCT = 5.0


def exceedance_levels(
    p50_gwh: float,
    budget: UncertaintyBudget,
    *,
    life_years: int,
    p50_haircut_pct: float = 0.0,
    correlation: float = 0.0,
) -> ExceedanceResult:
    """P50/P75/P90 (1-year and project-life) from an uncertainty budget.

    ``life_years`` is the project's own life, which the caller states (#2697).

    ``p50_haircut_pct`` applies a bankability haircut to the modelled P50 BEFORE the
    exceedance build-up (pre-construction P50 has historically been over-predicted,
    ~0-7% across studies; default 0.0 = no haircut). ``correlation`` (rho in [0,1]) is
    passed to the systematic-sigma combination (0.0 = IEC RSS baseline).
    """
    p50_base = _finite_non_negative_figure(p50_gwh, "p50_gwh")
    if (
        isinstance(life_years, bool)
        or not isinstance(life_years, int)
        or life_years < 1
    ):
        raise ValueError(f"life_years must be an integer >= 1, got {life_years!r}")
    haircut = _finite_non_negative_figure(p50_haircut_pct, "p50_haircut_pct")
    if haircut >= 100.0:
        raise ValueError(
            f"p50_haircut_pct must lie in [0, 100), got {p50_haircut_pct!r}"
        )
    rho = _finite_non_negative_figure(correlation, "correlation")
    if rho > 1.0:
        raise ValueError(f"correlation must lie in [0, 1], got {correlation!r}")

    p50_adj = p50_base * (1.0 - haircut / 100.0)
    sig1 = budget.combined_sigma_pct(1.0, rho)
    sigl = budget.combined_sigma_pct(life_years, rho)

    def pxx(sigma_pct: float, z: float) -> float:
        return p50_adj * (1.0 - z * sigma_pct / 100.0)

    return ExceedanceResult(
        p50_gwh=p50_adj,
        p75_gwh=pxx(sig1, _EXCEEDANCE_Z[75]),
        p90_1yr_gwh=pxx(sig1, _EXCEEDANCE_Z[90]),
        p90_life_gwh=pxx(sigl, _EXCEEDANCE_Z[90]),
        sigma_1yr_pct=sig1,
        sigma_life_pct=sigl,
        life_years=life_years,
    )


# ---------------------------------------------------------------------------
# 5. Non-wake loss stack (availability/electrical/curtailment/other)
# ---------------------------------------------------------------------------
def non_wake_retention(losses: Mapping[str, Any]) -> float:
    """Multiplicative retention for the non-wake loss components.

    Wake is modeled separately (see :func:`model_wake_loss`), so it is excluded
    here. Delegates to the config-driven, fail-loud loss taxonomy in
    :mod:`analytics.wind.losses_model` (single source of truth — same taxonomy as
    :func:`~analytics.wind.losses_model.apply_losses`), so any finer non-wake loss a
    scenario itemises (turbine performance, icing, transmission, …) is honoured and
    an unknown loss key raises instead of being silently dropped.
    """
    from analytics.wind.losses_model import compute_net_factor

    return compute_net_factor(losses, exclude={"wake_loss_pct"})


# Mixed-height distribution screening (#2074 / CAMP-03A).
# Promoted from frozen HH02a draft #2078; no canonical cashflow export.
@dataclass(frozen=True)
class HeightScreenTurbine:
    """One physical turbine with a unique identity and explicit geometry."""

    turbine_id: str
    owner_id: str
    x_m: float
    y_m: float
    hub_height_m: float
    rotor_diameter_m: float
    wind_speed_ms: tuple[float, ...]
    power_kw: tuple[float, ...]
    thrust_coefficient: tuple[float, ...]
    curve_id: str


@dataclass(frozen=True)
class HeightScreenResource:
    """Explicit sector-wise Weibull basis at a common reference height."""

    basis_id: str
    reference_height_m: float
    sector_frequency: tuple[float, ...]
    weibull_a_ms: tuple[float, ...]
    weibull_k: tuple[float, ...]
    shear_alpha: float
    turbulence_intensity: float


@dataclass(frozen=True)
class HeightScreenEnergy:
    """Annual gross and post-wake energy on the same distribution basis."""

    gross_gwh: float
    waked_gwh: float


@dataclass(frozen=True)
class HeightScreenTurbineEnergy:
    """Physical turbine attribution; every turbine is counted once."""

    turbine_id: str
    owner_id: str
    energy: HeightScreenEnergy


@dataclass(frozen=True)
class HeightScreenResult:
    """Noncanonical screen_mixed_heights; no permission to use in finance or certification."""

    basis_id: str
    turbines: tuple[HeightScreenTurbineEnergy, ...]
    owners: tuple[tuple[str, HeightScreenEnergy], ...]
    total: HeightScreenEnergy


def _height_finite(value: float) -> bool:
    return not isinstance(value, bool) and isfinite(value)


def _height_positive(value: float) -> bool:
    return _height_finite(value) and value > 0


def _height_require_id(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing source or physical identity")


def _validate_height_screen(
    turbines: tuple[HeightScreenTurbine, ...], resource: HeightScreenResource
) -> None:
    _height_require_id(resource.basis_id)
    if not _height_positive(resource.reference_height_m):
        raise ValueError("invalid reference height")
    n = len(resource.sector_frequency)
    if (
        n == 0
        or len(resource.weibull_a_ms) != n
        or len(resource.weibull_k) != n
        or not all(_height_finite(p) and p >= 0 for p in resource.sector_frequency)
        or not isclose(fsum(resource.sector_frequency), 1.0, abs_tol=1e-10)
        or not all(_height_positive(a) for a in resource.weibull_a_ms)
        or not all(_height_positive(k) for k in resource.weibull_k)
        or not _height_finite(resource.shear_alpha)
        or not _height_positive(resource.turbulence_intensity)
        or resource.turbulence_intensity > 1
    ):
        raise ValueError("invalid resource distribution or shear/TI")
    if not turbines or len({t.turbine_id for t in turbines}) != len(turbines):
        raise ValueError("duplicate or empty physical turbine population")
    if len({(t.x_m, t.y_m) for t in turbines}) != len(turbines):
        raise ValueError("duplicate turbine coordinates")
    for t in turbines:
        for value in (t.turbine_id, t.owner_id, t.curve_id):
            _height_require_id(value)
        if not (
            _height_finite(t.x_m)
            and _height_finite(t.y_m)
            and _height_positive(t.hub_height_m)
            and _height_positive(t.rotor_diameter_m)
            and t.hub_height_m > t.rotor_diameter_m / 2
        ):
            raise ValueError("invalid turbine geometry")
        if (
            len(t.wind_speed_ms) < 2
            or len(t.wind_speed_ms) != len(t.power_kw)
            or len(t.wind_speed_ms) != len(t.thrust_coefficient)
            or not all(_height_finite(w) and w >= 0 for w in t.wind_speed_ms)
            or any(
                a >= b
                for a, b in zip(t.wind_speed_ms, t.wind_speed_ms[1:], strict=False)
            )
            or not all(_height_finite(p) and p >= 0 for p in t.power_kw)
            or not all(_height_finite(c) and 0 <= c <= 1 for c in t.thrust_coefficient)
        ):
            raise ValueError("invalid aligned turbine power/Ct curve")


def _combine_height_energy(items: tuple[HeightScreenEnergy, ...]) -> HeightScreenEnergy:
    return HeightScreenEnergy(
        fsum(item.gross_gwh for item in items),
        fsum(item.waked_gwh for item in items),
    )


def screen_mixed_heights(
    turbines: tuple[HeightScreenTurbine, ...], resource: HeightScreenResource
) -> HeightScreenResult:
    """Evaluate all turbines in one reciprocal PyWake flow and attribute energy.

    Power curves must already share the specified wind-speed/density basis.
    Shear is applied exactly once by PyWake from the supplied reference height.
    The result is a stationary annual distribution screen_mixed_heights, not chronological
    AEP, a P-level, or admitted finance input.
    """
    _validate_height_screen(turbines, resource)
    try:
        from py_wake.literature.gaussian_models import Bastankhah_PorteAgel_2014
        from py_wake.site import UniformWeibullSite
        from py_wake.site.shear import PowerShear
        from py_wake.wind_turbines import WindTurbine, WindTurbines
        from py_wake.wind_turbines.power_ct_functions import PowerCtTabular
    except ImportError as exc:
        raise RuntimeError("mixed-height screening requires the wind extra") from exc

    # PyWake turbine types bind each physical unit's height, diameter and curve.
    types: list[Any] = [
        WindTurbine(
            name=t.turbine_id,
            diameter=t.rotor_diameter_m,
            hub_height=t.hub_height_m,
            powerCtFunction=PowerCtTabular(
                np.asarray(t.wind_speed_ms),
                np.asarray(t.power_kw) * 1000.0,
                "w",
                np.asarray(t.thrust_coefficient),
            ),
        )
        for t in turbines
    ]
    site = UniformWeibullSite(
        p_wd=np.asarray(resource.sector_frequency),
        a=np.asarray(resource.weibull_a_ms),
        k=np.asarray(resource.weibull_k),
        ti=resource.turbulence_intensity,
        shear=PowerShear(h_ref=resource.reference_height_m, alpha=resource.shear_alpha),
    )
    wfm = Bastankhah_PorteAgel_2014(
        site,
        WindTurbines.from_WindTurbine_lst(types),
        k=gaussian_k_star(resource.turbulence_intensity),
    )
    sim = wfm(
        np.asarray([t.x_m for t in turbines]),
        np.asarray([t.y_m for t in turbines]),
        type=np.arange(len(turbines)),
    )
    gross = np.asarray(
        sim.aep(with_wake_loss=False).sum(["wd", "ws"]).values, dtype=float
    )
    waked = np.asarray(sim.aep().sum(["wd", "ws"]).values, dtype=float)
    if gross.shape != (len(turbines),) or waked.shape != gross.shape:
        raise ValueError("unexpected per-turbine energy shape")
    if not (
        np.all(np.isfinite(gross))
        and np.all(np.isfinite(waked))
        and np.all(gross >= 0)
        and np.all(waked >= 0)
        and np.all(waked <= gross + 1e-9)
    ):
        raise ValueError("invalid per-turbine gross/waked energy")
    rows = tuple(
        HeightScreenTurbineEnergy(
            t.turbine_id, t.owner_id, HeightScreenEnergy(float(g), float(w))
        )
        for t, g, w in zip(turbines, gross, waked, strict=True)
    )
    owners = tuple(
        (
            owner,
            _combine_height_energy(
                tuple(r.energy for r in rows if r.owner_id == owner)
            ),
        )
        for owner in sorted({r.owner_id for r in rows})
    )
    return HeightScreenResult(
        resource.basis_id,
        rows,
        owners,
        _combine_height_energy(tuple(r.energy for r in rows)),
    )


def _height_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Refuse duplicate JSON keys before a candidate can be silently replaced."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate height-screen JSON key: {key}")
        result[key] = value
    return result


def _height_object(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f"{label}: expected exactly {sorted(keys)}")
    return value


def _height_number(value: Any, label: str) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError(f"{label}: finite number required")
    return float(value)


def _height_vector(value: Any, label: str) -> tuple[float, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label}: nonempty array required")
    return tuple(_height_number(v, label) for v in value)


def _height_id(value: Any) -> str:
    _height_require_id(value)
    return str(value)


def run_hub_height_screen(input_path: Path, expected_sha256: str) -> dict[str, Any]:
    """Run an explicit discrete height screen on one frozen distribution basis.

    Only hub heights may vary between candidates. Source authenticity,
    structural feasibility and bankable/chronological net AEP are NOT inferred.
    The digest must be supplied separately; it binds bytes, not evidence admission.
    """
    if (
        not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(c not in "0123456789abcdef" for c in expected_sha256)
    ):
        raise ValueError("explicit lowercase height-screen input SHA256 required")
    raw = input_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("height-screen input SHA256 mismatch")
    data = _height_object(
        json.loads(raw, object_pairs_hook=_height_json_object),
        {
            "schema",
            "resource",
            "turbines",
            "candidates",
            "baseline_id",
            "curve_density_kgm3",
            "coordinate_basis_id",
        },
        "height-screen input",
    )
    if data["schema"] != "dutchbay.hub_height_screen.input.v1":
        raise ValueError("unsupported height-screen input schema")
    density = _height_number(data["curve_density_kgm3"], "common curve density")
    if density <= 0:
        raise ValueError("common curve density must be positive")
    coordinate_basis = _height_id(data["coordinate_basis_id"])
    r = _height_object(
        data["resource"],
        {
            "basis_id",
            "reference_height_m",
            "sector_frequency",
            "weibull_a_ms",
            "weibull_k",
            "shear_alpha",
            "turbulence_intensity",
        },
        "resource",
    )
    resource = HeightScreenResource(
        _height_id(r["basis_id"]),
        _height_number(r["reference_height_m"], "reference height"),
        _height_vector(r["sector_frequency"], "sector frequency"),
        _height_vector(r["weibull_a_ms"], "Weibull A"),
        _height_vector(r["weibull_k"], "Weibull k"),
        _height_number(r["shear_alpha"], "shear alpha"),
        _height_number(r["turbulence_intensity"], "turbulence intensity"),
    )
    if not isinstance(data["turbines"], list) or not data["turbines"]:
        raise ValueError("nonempty physical turbine fleet required")
    fleet = []
    for raw_t in data["turbines"]:
        t = _height_object(
            raw_t,
            {
                "turbine_id",
                "owner_id",
                "x_m",
                "y_m",
                "hub_height_m",
                "rotor_diameter_m",
                "wind_speed_ms",
                "power_kw",
                "thrust_coefficient",
                "curve_id",
            },
            "turbine",
        )
        fleet.append(
            HeightScreenTurbine(
                _height_id(t["turbine_id"]),
                _height_id(t["owner_id"]),
                _height_number(t["x_m"], "x_m"),
                _height_number(t["y_m"], "y_m"),
                _height_number(t["hub_height_m"], "hub height"),
                _height_number(t["rotor_diameter_m"], "rotor diameter"),
                _height_vector(t["wind_speed_ms"], "curve speed"),
                _height_vector(t["power_kw"], "curve power"),
                _height_vector(t["thrust_coefficient"], "curve thrust"),
                _height_id(t["curve_id"]),
            )
        )
    turbines = tuple(fleet)
    _validate_height_screen(turbines, resource)
    ids = {t.turbine_id for t in turbines}
    base_heights = {t.turbine_id: t.hub_height_m for t in turbines}
    baseline_id = _height_id(data["baseline_id"])
    if not isinstance(data["candidates"], list) or not data["candidates"]:
        raise ValueError("nonempty candidate population required")
    candidates: dict[str, dict[str, float]] = {}
    configurations: set[tuple[tuple[str, float], ...]] = set()
    for raw_c in data["candidates"]:
        c = _height_object(raw_c, {"candidate_id", "heights_m"}, "candidate")
        candidate_id = _height_id(c["candidate_id"])
        if candidate_id in candidates:
            raise ValueError("duplicate candidate identity")
        raw_heights = _height_object(c["heights_m"], ids, "candidate height coverage")
        heights = {
            k: _height_number(v, "candidate height") for k, v in raw_heights.items()
        }
        configuration = tuple(sorted(heights.items()))
        if configuration in configurations:
            raise ValueError("duplicate height configuration")
        configurations.add(configuration)
        candidates[candidate_id] = heights
        # Validate every candidate before evaluating ANY of them.
        _validate_height_screen(
            tuple(replace(t, hub_height_m=heights[t.turbine_id]) for t in turbines),
            resource,
        )
    if candidates.get(baseline_id) != base_heights:
        raise ValueError("baseline missing or inconsistent with declared fleet")
    results = []
    for candidate_id, heights in sorted(candidates.items()):
        evaluated = screen_mixed_heights(
            tuple(replace(t, hub_height_m=heights[t.turbine_id]) for t in turbines),
            resource,
        )
        results.append(
            {
                "candidate_id": candidate_id,
                "heights_m": heights,
                "distribution_energy": asdict(evaluated),
            }
        )
    return {
        "status": "success",
        "schema": "dutchbay.hub_height_screen.output.v1",
        "output_class": "distribution_screening_only",
        "canonical_finance_eligible": False,
        "finance_wiring_enabled": False,
        "bankable": False,
        "input_sha256": expected_sha256,
        "coordinate_basis_id": coordinate_basis,
        "curve_density_kgm3": density,
        "baseline_id": baseline_id,
        "candidates": results,
        "limitations": [
            "Stationary sector distribution and scalar shear only; no chronological net yield or P-level.",
            "Curves must already share the supplied density basis; no density correction is applied here.",
            "No source admission, engineering suitability, cost, financial ranking or design approval.",
            "Not a canonical wind assessment or cashflow export.",
        ],
    }
