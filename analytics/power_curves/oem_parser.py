#!/usr/bin/env python
"""OEM power curve parser for wind turbine manufacturers.

Loads the manufacturer-certified Envision EN-171/6.5 MW power curve from the
canonical config store (``wind_resource/config/power_curves.yaml`` — the single
source of truth shared with :class:`wind_resource.EnergyCalculator`) and applies
air-density correction per IEC 61400-12-1:2022.

History / why this module changed:
    This module previously carried a HAND-TYPED 10 MW placeholder curve
    "extrapolated" from the 6.5 MW baseline, plus ``ENVISION_EN171_65_*`` aliases
    that silently returned the 10 MW data. That fiction over-stated the auxiliary
    Monte-Carlo AEP path by ~10/6.5 (the curve peaked at 10 MW while the capacity
    factor divided by the 6.5 MW rating). The placeholder and the aliasing have
    been removed: the Envision EN-171/6.5 turbine (23 x 6.5 MW = 149.5 MW) is the
    canonical machine, and its curve is now sourced from config — never hardcoded
    (GWTF ARCH-01).

Supports:
- Envision EN-171/6.5 (6.5 MW) certified curve, config-sourced
- PCHIP (monotonic) / cubic-spline interpolation
- Air-density correction (site-specific)
- AEP calculation from 8760-hour wind distributions

References:
    - IEC 61400-12-1:2022 Power performance measurements

Context:
    Sprint 17 - Issue #16: OEM Power Curve Integration
    All parameters MUST come from YAML config (GWTF ARCH-01)
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, cast

import numpy as np
import pandas as pd
import yaml
from scipy.interpolate import CubicSpline, PchipInterpolator

logger = logging.getLogger(__name__)


# ═════════════════════════════════════════════════════════════════════════════
# CANONICAL CONFIG SOURCE (GWTF ARCH-01: no hardcoded power curves)
# ═════════════════════════════════════════════════════════════════════════════

# Single source of truth, shared with wind_resource.EnergyCalculator. Reading
# this data file (not importing the module) keeps analytics decoupled from the
# wind_resource package while consuming the same certified curve.
POWER_CURVE_STORE: Path = (
    Path(__file__).resolve().parents[2]
    / "wind_resource"
    / "config"
    / "power_curves.yaml"
)
CANONICAL_CURVE_KEY: str = "envision_en171_6p5"

# IEC 61400-12-1:2022 reference air density (a physical standard, not a tunable).
IEC_REFERENCE_AIR_DENSITY_KGM3: float = 1.225
# Plausible site air-density band (kg/m^3) used to validate caller input.
AIR_DENSITY_MIN_KGM3: float = 0.8
AIR_DENSITY_MAX_KGM3: float = 1.4


def _is_bool_like(value: Any) -> bool:
    """Return True for Python ``bool`` or NumPy ``bool_``/``bool`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _validate_wind_speed_array(wind_speeds_ms: Any) -> np.ndarray:
    """Validate wind speeds strictly: non-empty, non-bool, finite, and >= 0 m/s (#2913)."""
    if _is_bool_like(wind_speeds_ms) or isinstance(wind_speeds_ms, (str, bytes)):
        raise ValueError(
            f"Wind speeds must be a 1-D numeric sequence, got {type(wind_speeds_ms).__name__}"
        )
    raw = np.asarray(wind_speeds_ms)
    if raw.ndim != 1 or raw.size == 0:
        raise ValueError(
            f"Wind speeds must be a non-empty 1-D array, got shape {raw.shape}"
        )
    if raw.dtype.kind == "b":
        raise ValueError("Wind speeds cannot be boolean values")
    if raw.dtype.kind in ("O", "U", "S"):
        vals: List[float] = []
        for idx, item in enumerate(raw.tolist()):
            if _is_bool_like(item) or not isinstance(item, (int, float, np.number)):
                raise ValueError(
                    f"Wind speeds contain non-numeric or boolean entry at index {idx}: {item!r}"
                )
            vals.append(float(item))
        arr = np.asarray(vals, dtype="float64")
    else:
        try:
            arr = np.asarray(raw, dtype="float64")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Wind speeds must be numeric: {exc}") from exc

    # Check finiteness BEFORE '< 0.0': IEEE-754 NaN < 0.0 is False (#2913).
    if not np.all(np.isfinite(arr)):
        raise ValueError("Wind speeds must be finite (NaN and +/-inf are forbidden)")
    if np.any(arr < 0.0):
        raise ValueError("Wind speeds cannot be negative")
    return arr


def _validate_curve_knots(
    wind_speeds_raw: Any,
    powers_raw: Any,
    *,
    context: str = "Power curve",
) -> Tuple[np.ndarray, np.ndarray]:
    """Validate strictly increasing finite >= 0 wind-speed knots and matching finite >= 0 power."""
    if _is_bool_like(wind_speeds_raw) or isinstance(wind_speeds_raw, (str, bytes)):
        raise ValueError(
            f"{context} wind_speed_ms must be a 1-D numeric sequence, got {type(wind_speeds_raw).__name__}"
        )
    if _is_bool_like(powers_raw) or isinstance(powers_raw, (str, bytes)):
        raise ValueError(
            f"{context} power_kw must be a 1-D numeric sequence, got {type(powers_raw).__name__}"
        )

    ws_raw = np.asarray(wind_speeds_raw)
    pw_raw = np.asarray(powers_raw)
    if ws_raw.ndim != 1 or pw_raw.ndim != 1 or ws_raw.size != pw_raw.size:
        raise ValueError(
            f"{context} wind_speed_ms and power_kw must be 1-D sequences of matching length "
            f"(got shapes {ws_raw.shape} and {pw_raw.shape})"
        )
    if ws_raw.size < 2:
        raise ValueError(
            f"{context} contains insufficient knots: at least 2 required (got {ws_raw.size})"
        )
    if ws_raw.dtype.kind == "b" or pw_raw.dtype.kind == "b":
        raise ValueError(
            f"{context} wind_speed_ms and power_kw cannot contain boolean values"
        )

    def _to_float64(arr: np.ndarray, label: str) -> np.ndarray:
        if arr.dtype.kind not in ("i", "u", "f"):
            out: List[float] = []
            for idx, item in enumerate(arr.tolist()):
                if _is_bool_like(item) or not isinstance(
                    item, (int, float, np.integer, np.floating)
                ):
                    raise ValueError(
                        f"{context} {label} contains non-numeric or boolean entry at index {idx}: {item!r}"
                    )
                out.append(float(item))
            return np.asarray(out, dtype="float64")
        return np.asarray(arr, dtype="float64")

    ws = _to_float64(ws_raw, "wind_speed_ms")
    pw = _to_float64(pw_raw, "power_kw")
    if not (np.all(np.isfinite(ws)) and np.all(np.isfinite(pw))):
        raise ValueError(
            f"{context} wind_speed_ms and power_kw must contain only finite values"
        )
    if np.any(ws < 0.0):
        raise ValueError(f"{context} wind_speed_ms cannot be negative")
    if np.any(pw < 0.0):
        raise ValueError(f"{context} power_kw cannot be negative")
    if not np.all(np.diff(ws) > 0.0):
        raise ValueError(
            f"{context} wind_speed_ms must be strictly increasing (no unsorted or duplicate knots)"
        )
    return ws, pw


def _load_curve_entry(
    store_path: Path = POWER_CURVE_STORE,
    key: str = CANONICAL_CURVE_KEY,
) -> Dict[str, Any]:
    """Load a single turbine entry from the canonical power-curve store.

    Args:
        store_path: Path to the ``power_curves.yaml`` store.
        key: Top-level turbine key to load (e.g. ``envision_en171_6p5``).

    Returns:
        The turbine entry mapping (manufacturer, model, ratings, power_curve).

    Raises:
        KeyError: If ``key`` is not present in the store.
    """
    store = yaml.safe_load(store_path.read_text(encoding="utf-8"))
    if not isinstance(store, dict) or key not in store:
        available = sorted(store) if isinstance(store, dict) else "<none>"
        raise KeyError(
            f"Power-curve key {key!r} not found in {store_path}. Available: {available}"
        )
    return cast(Dict[str, Any], store[key])


def _build_base_curve(entry: Dict[str, Any]) -> pd.DataFrame:
    """Build the reference (uncorrected) power-curve DataFrame from a store entry.

    Adds a ``thrust_coefficient`` column when the store entry carries a
    ``thrust_curve`` block (IEA/DTU reference designs sourced via
    ``power_curve_sourcing``; #166). Ct is air-density-independent, so it rides
    through the IEC correction unchanged. Curves without a thrust curve (the
    canonical EN-171/6.5 and Cp-only sources) simply omit the column.
    """
    pc = entry["power_curve"]
    ws_arr, pw_arr = _validate_curve_knots(
        pc["ws"], pc["power"], context="Store power_curve"
    )
    ws = ws_arr.tolist()
    data: Dict[str, List[float]] = {
        "wind_speed_ms": ws,
        "power_kw": pw_arr.tolist(),
    }
    thrust = entry.get("thrust_curve")
    if thrust:
        t_ws_arr, t_ct_arr = _validate_curve_knots(
            thrust["ws"], thrust["ct"], context="Store thrust_curve"
        )
        t_ws = t_ws_arr.tolist()
        t_ct = t_ct_arr.tolist()
        # Aligned to the power grid (the store writes matching grids); interpolate
        # defensively if a future source provides Ct on a different wind-speed grid.
        data["thrust_coefficient"] = (
            t_ct
            if t_ws == ws
            else [float(c) for c in np.interp(ws_arr, t_ws_arr, t_ct_arr)]
        )
    return pd.DataFrame(data)


def _entry_air_density_ref(entry: Mapping[str, Any]) -> float:
    """Resolve a store entry's reference air density, defaulting to IEC 1.225 kg/m³."""
    raw = entry.get("air_density_kgm3")
    if raw is None and isinstance(entry.get("provenance"), dict):
        raw = entry["provenance"].get("air_density_kgm3")
    return float(IEC_REFERENCE_AIR_DENSITY_KGM3 if raw is None else raw)


def _build_specs(entry: Dict[str, Any], key: str) -> Dict[str, Any]:
    """Build the turbine specs mapping from a store entry."""
    rated_kw = float(entry["rated_capacity_kw"])
    hub_heights = entry.get("hub_heights")
    hub_height_m: Optional[float] = None
    if isinstance(hub_heights, Sequence) and not isinstance(hub_heights, (str, bytes)):
        if len(hub_heights) > 0:
            hub_height_m = float(hub_heights[len(hub_heights) // 2])
    elif hub_heights is not None:
        raise ValueError(
            f"Power-curve {key!r} hub_heights must be a sequence, got {hub_heights!r}"
        )
    return {
        "model": entry.get("model", key),
        "manufacturer": entry.get("manufacturer", "unknown"),
        "rated_power_kw": rated_kw,
        "rated_power_mw": rated_kw / 1000.0,
        "hub_height_m": hub_height_m,
        "cut_in_ms": float(entry["cut_in"]),
        "rated_wind_speed_ms": float(entry["rated"]),
        "cut_out_ms": float(entry["cut_out"]),
        "air_density_ref_kgm3": _entry_air_density_ref(entry),
        "source": f"{POWER_CURVE_STORE.name}:{key}",
    }


# Module-level canonical curve + specs (config-sourced once at import).
_CURVE_ENTRY: Dict[str, Any] = _load_curve_entry()

#: Reference EN-171/6.5 MW power curve (uncorrected), config-sourced.
ENVISION_EN171_65_POWER_CURVE: pd.DataFrame = _build_base_curve(_CURVE_ENTRY)

#: EN-171/6.5 MW turbine specifications, config-sourced.
ENVISION_EN171_65_SPECS: Dict[str, Any] = _build_specs(
    _CURVE_ENTRY, CANONICAL_CURVE_KEY
)


def _apply_air_density_correction(
    base_curve: pd.DataFrame,
    specs: Dict[str, Any],
    air_density_kgm3: Optional[float],
) -> pd.DataFrame:
    """Apply the IEC 61400-12-1 air-density correction to a base curve.

    Args:
        base_curve: Reference (uncorrected) curve (``wind_speed_ms``/``power_kw``).
        specs: The turbine specs (provides reference density + metadata).
        air_density_kgm3: Site air density (kg/m^3); defaults to the IEC reference.

    Raises:
        ValueError: If ``air_density_kgm3`` is outside the plausible site band.
    """
    rho_ref = cast(float, specs["air_density_ref_kgm3"])
    if air_density_kgm3 is None:
        air_density_kgm3 = rho_ref
    if (
        isinstance(air_density_kgm3, bool)
        or not isinstance(air_density_kgm3, (int, float))
        or not math.isfinite(float(air_density_kgm3))
        or not (AIR_DENSITY_MIN_KGM3 <= float(air_density_kgm3) <= AIR_DENSITY_MAX_KGM3)
    ):
        raise ValueError(
            f"Air density must be in range "
            f"[{AIR_DENSITY_MIN_KGM3}, {AIR_DENSITY_MAX_KGM3}] kg/m^3 "
            f"(finite non-boolean), got {air_density_kgm3!r}"
        )
    air_density_kgm3 = float(air_density_kgm3)

    curve = base_curve.copy()

    # IEC 61400-12-1 air-density correction is a WIND-SPEED normalisation, NOT a power
    # scaling: site power at wind speed v = the reference-density curve read at the shifted
    # speed v * (rho_site/rho_ref)**(1/3). The previous code scaled POWER by
    # (rho/rho_ref)**(1/3) — it applied the *velocity* exponent to power, overstating site
    # AEP (~+2% at 1.15 kg/m^3) and diverging from the canonical wind_resource.bankable_aep
    # engine. Reuse that engine's factor so the two AEP paths agree. Byte-identical at the
    # reference density (factor == 1.0 -> the curve reads itself).
    from wind_resource.bankable_aep import density_velocity_factor

    factor = density_velocity_factor(air_density_kgm3, rho_ref)
    ws = curve["wind_speed_ms"].to_numpy(dtype=float)
    power_ref = curve["power_kw"].to_numpy(dtype=float)
    curve["power_kw"] = np.interp(ws * factor, ws, power_ref)
    curve["power_mw"] = curve["power_kw"] / 1000.0

    curve.attrs["model"] = specs["model"]
    curve.attrs["rated_power_mw"] = specs["rated_power_mw"]
    curve.attrs["air_density_site_kgm3"] = air_density_kgm3
    curve.attrs["air_density_ref_kgm3"] = rho_ref
    curve.attrs["iec_standard"] = "IEC 61400-12-1:2022"
    curve.attrs["source"] = specs["source"]

    logger.info(
        "Loaded %s power curve: rated %.1f MW, air density %.3f kg/m^3 "
        "(IEC wind-speed factor %.4f)",
        specs["model"],
        specs["rated_power_mw"],
        air_density_kgm3,
        factor,
    )
    return curve


def parse_power_curve(
    curve_key: str = CANONICAL_CURVE_KEY,
    air_density_kgm3: Optional[float] = None,
    *,
    store_path: Path = POWER_CURVE_STORE,
) -> pd.DataFrame:
    """Parse a config-selected power curve from the store, air-density corrected.

    ``curve_key`` is the ``power_curves.yaml`` slug the model selected (the same
    key the config's ``turbine.model`` / :class:`wind_resource.EnergyCalculator`
    uses). The turbine is NOT hardwired (GWTF ARCH-01) — pass the model's choice.

    Args:
        curve_key: Store slug of the turbine curve (e.g. ``vestas_v150_5p6``).
        air_density_kgm3: Site air density (kg/m^3); defaults to the IEC reference.
        store_path: Path to the ``power_curves.yaml`` store.

    Returns:
        DataFrame with ``wind_speed_ms`` / ``power_kw`` / ``power_mw`` columns.

    Raises:
        KeyError: If ``curve_key`` is not in the store.
        ValueError: If ``air_density_kgm3`` is outside the plausible site band.
    """
    from wind_resource.power_curve_sourcing import resolve_external_entry

    entry = resolve_external_entry(_load_curve_entry(store_path, curve_key))
    base = _build_base_curve(entry)
    specs = _build_specs(entry, curve_key)
    return _apply_air_density_correction(base, specs, air_density_kgm3)


def parse_envision_en171_curve(
    air_density_kgm3: Optional[float] = None,
) -> pd.DataFrame:
    """Back-compat wrapper for the canonical Envision EN-171/6.5 MW curve.

    Prefer :func:`parse_power_curve` with the model-selected ``curve_key``.
    """
    return parse_power_curve(CANONICAL_CURVE_KEY, air_density_kgm3)


def interpolate_power_curve(
    curve: pd.DataFrame,
    wind_speeds_ms: np.ndarray,
    method: str = "pchip",
) -> np.ndarray:
    """Interpolate power output for arbitrary wind speeds.

    Args:
        curve: Power curve DataFrame (``wind_speed_ms``, ``power_kw``).
        wind_speeds_ms: Array of wind speeds to interpolate (m/s).
        method: ``"pchip"`` (monotonic) or ``"cubic"`` (smooth, may overshoot).

    Returns:
        Array of power outputs (kW), clipped to ``[0, rated]``.

    Raises:
        ValueError: If ``method`` is unknown.
    """
    if not isinstance(curve, pd.DataFrame) or not {
        "wind_speed_ms",
        "power_kw",
    }.issubset(curve.columns):
        raise ValueError(
            "curve must be a DataFrame containing 'wind_speed_ms' and 'power_kw' columns"
        )
    ws_arr = _validate_wind_speed_array(wind_speeds_ms)
    curve_ws, curve_pw = _validate_curve_knots(
        curve["wind_speed_ms"].to_numpy(),
        curve["power_kw"].to_numpy(),
        context="Power curve",
    )

    # interp_func is one of several scipy interpolators (PchipInterpolator /
    # CubicSpline); annotate the common callable shape so both branches assign
    # to the same declared type.
    interp_func: Callable[..., np.ndarray]
    if method == "pchip":
        interp_func = PchipInterpolator(curve_ws, curve_pw, extrapolate=False)
    elif method == "cubic":
        interp_func = CubicSpline(
            curve_ws, curve_pw, bc_type="natural", extrapolate=False
        )
    else:
        raise ValueError(f"Unknown interpolation method: {method}")

    power_interpolated = np.asarray(interp_func(ws_arr), dtype="float64")
    # Out-of-domain speeds (< min curve ws or > cut-out ws) map to 0.0 kW, never NaN/extrapolation.
    out_of_domain = (ws_arr < float(curve_ws[0])) | (ws_arr > float(curve_ws[-1]))
    power_interpolated = np.where(out_of_domain, 0.0, power_interpolated)
    power_interpolated = np.clip(power_interpolated, 0.0, float(np.max(curve_pw)))

    return cast("np.ndarray", power_interpolated)


def compute_aep_from_curve(
    wind_dist_ms: np.ndarray,
    curve: pd.DataFrame,
    n_turbines: int,
    capacity_mw: float,
    apply_losses: bool = True,
    wake_loss_pct: Optional[float] = None,
    availability_pct: Optional[float] = None,
    electrical_loss_pct: Optional[float] = None,
    *,
    allow_partial_year: bool = False,
) -> Tuple[float, float, Dict[str, float]]:
    """Compute Annual Energy Production (AEP) from a wind distribution.

    CRITICAL: All loss parameters MUST come from YAML config (GWTF ARCH-01).
    Never hardcode loss factors in function calls.

    Args:
        wind_dist_ms: 8760-hour wind speed timeseries (m/s), unless
            ``allow_partial_year=True`` is explicitly requested for screening.
        curve: Power curve DataFrame from :func:`parse_power_curve`.
        n_turbines: Number of turbines (from ``config.resource.turbines.count``).
        capacity_mw: Per-turbine rated capacity in MW (farm capacity is computed
            internally as ``n_turbines * capacity_mw``). E.g. 6.5 for EN-171/6.5.
        apply_losses: If True, apply wake/availability/electrical losses; all three must
            then be given.
        wake_loss_pct: Wake loss percentage (from config).
        availability_pct: Availability percentage (from config).
        electrical_loss_pct: Electrical loss percentage (from config).
        allow_partial_year: Explicit opt-in to annualize a non-8760 series via
            sample-mean power * 8760 hours. Defaults to False (fail-closed).

    Returns:
        Tuple of ``(net_aep_gwh, capacity_factor, losses_dict)``.
    """
    if type(allow_partial_year) is not bool:
        raise ValueError(
            f"allow_partial_year must be a strict bool (True or False), got {allow_partial_year!r}"
        )
    if type(apply_losses) is not bool:
        raise ValueError(
            f"apply_losses must be a strict bool (True or False), got {apply_losses!r}"
        )
    if (
        _is_bool_like(n_turbines)
        or not isinstance(n_turbines, (int, np.integer))
        or int(n_turbines) <= 0
    ):
        raise ValueError(f"n_turbines must be a positive integer, got {n_turbines!r}")
    if (
        _is_bool_like(capacity_mw)
        or not isinstance(capacity_mw, (int, float, np.number))
        or not np.isfinite(float(capacity_mw))
        or float(capacity_mw) <= 0.0
    ):
        raise ValueError(
            f"capacity_mw must be a positive finite number, got {capacity_mw!r}"
        )

    ws_arr = _validate_wind_speed_array(wind_dist_ms)
    hours_per_year = 8760
    if not allow_partial_year and len(ws_arr) != hours_per_year:
        raise ValueError(
            f"Expected 8760-hour timeseries, got {len(ws_arr)} hours "
            "(pass allow_partial_year=True only for explicit partial-year screening)"
        )

    # Interpolate power for each hour (monotonic PCHIP).
    power_per_hour_kw = interpolate_power_curve(
        curve=curve,
        wind_speeds_ms=ws_arr,
        method="pchip",
    )

    # Gross AEP (single turbine, annualized over 8760 h) then farm-level.
    # For len(ws_arr) == 8760, mean * 8760 == sum identically.
    gross_aep_single_turbine_gwh = (
        float(np.mean(power_per_hour_kw)) * float(hours_per_year) / 1e6
    )
    gross_aep_farm_gwh = gross_aep_single_turbine_gwh * int(n_turbines)

    losses_dict: Dict[str, float] = {}
    if apply_losses:
        if (
            wake_loss_pct is None
            or availability_pct is None
            or electrical_loss_pct is None
        ):
            raise ValueError(
                "applying losses needs wake_loss_pct, availability_pct and "
                "electrical_loss_pct, as the project states them"
            )
        for loss_name, loss_val in (
            ("wake_loss_pct", wake_loss_pct),
            ("availability_pct", availability_pct),
            ("electrical_loss_pct", electrical_loss_pct),
        ):
            if (
                _is_bool_like(loss_val)
                or not isinstance(loss_val, (int, float, np.number))
                or not np.isfinite(float(loss_val))
                or not (0.0 <= float(loss_val) <= 100.0)
            ):
                raise ValueError(
                    f"{loss_name} must be a finite percentage in [0, 100], got {loss_val!r}"
                )
        wake_f = float(wake_loss_pct)
        avail_f = float(availability_pct)
        elec_f = float(electrical_loss_pct)
        wake_multiplier = 1.0 - (wake_f / 100.0)
        availability_multiplier = avail_f / 100.0
        electrical_multiplier = 1.0 - (elec_f / 100.0)

        losses_dict["wake_loss_pct"] = wake_f
        losses_dict["availability_pct"] = avail_f
        losses_dict["availability_loss_pct"] = 100.0 - avail_f
        losses_dict["electrical_loss_pct"] = elec_f

        net_aep_gwh = (
            gross_aep_farm_gwh
            * wake_multiplier
            * availability_multiplier
            * electrical_multiplier
        )
        losses_dict["total_loss_pct"] = (
            100.0 * (1.0 - net_aep_gwh / gross_aep_farm_gwh)
            if gross_aep_farm_gwh > 0.0
            else 100.0
            * (1.0 - wake_multiplier * availability_multiplier * electrical_multiplier)
        )
    else:
        net_aep_gwh = gross_aep_farm_gwh
        losses_dict["total_loss_pct"] = 0.0

    # Capacity factor. net_aep_gwh is FARM-level (scaled by n_turbines above),
    # so the denominator must be FARM capacity = n_turbines * capacity_mw.
    farm_capacity_mw = int(n_turbines) * float(capacity_mw)
    capacity_factor = net_aep_gwh / (
        farm_capacity_mw * (float(hours_per_year) / 1000.0)
    )

    logger.info(
        "AEP: %d turbines x %.1f MW | gross %.2f GWh | net %.2f GWh | "
        "CF %.2f%% | losses %.2f%%",
        n_turbines,
        capacity_mw,
        gross_aep_farm_gwh,
        net_aep_gwh,
        capacity_factor * 100.0,
        losses_dict.get("total_loss_pct", 0.0),
    )

    return net_aep_gwh, capacity_factor, losses_dict


def validate_power_curve_iec_compliance(
    curve: pd.DataFrame,
    *,
    cut_in_ms: Optional[float] = None,
    rated_power_kw: Optional[float] = None,
    rated_power_tolerance_pct: float = 0.0,
) -> Dict[str, Any]:
    """Validate a power curve against IEC 61400-12-1:2022 (lightweight checks).

    Args:
        curve: Power curve DataFrame (``wind_speed_ms``, ``power_kw``).
        cut_in_ms: Optional cut-in wind speed (m/s). Falls back to ``curve.attrs``
            if present; otherwise checks that the lowest-speed point starts at zero.
        rated_power_kw: Optional expected rated power (kW). Falls back to
            ``curve.attrs['rated_power_mw'] * 1000`` or ``rated_power_kw``, else
            uses the curve peak itself.
        rated_power_tolerance_pct: Permitted percent deviation from ``rated_power_kw``
            (default 0.0, with numerical epsilon 1e-6%).

    Returns:
        Dict of validation results (rated power, monotonicity, cut-in/out).
    """
    if (
        not isinstance(curve, pd.DataFrame)
        or curve.empty
        or "wind_speed_ms" not in curve.columns
        or "power_kw" not in curve.columns
    ):
        raise ValueError(
            "curve must be non-empty with 'wind_speed_ms' and 'power_kw' columns"
        )
    ws, power = _validate_curve_knots(
        curve["wind_speed_ms"].to_numpy(),
        curve["power_kw"].to_numpy(),
        context="curve",
    )

    if (
        isinstance(rated_power_tolerance_pct, bool)
        or not isinstance(rated_power_tolerance_pct, (int, float))
        or not math.isfinite(float(rated_power_tolerance_pct))
        or float(rated_power_tolerance_pct) < 0.0
    ):
        raise ValueError(
            f"rated_power_tolerance_pct must be finite and >= 0; got {rated_power_tolerance_pct!r}"
        )
    tol_pct = float(rated_power_tolerance_pct)

    max_power_kw = float(power.max())
    if rated_power_kw is not None:
        if (
            isinstance(rated_power_kw, bool)
            or not isinstance(rated_power_kw, (int, float))
            or not math.isfinite(float(rated_power_kw))
            or float(rated_power_kw) <= 0.0
        ):
            raise ValueError(
                f"rated_power_kw must be finite and > 0; got {rated_power_kw!r}"
            )
        target_rated_kw = float(rated_power_kw)
    elif (
        isinstance(curve.attrs.get("rated_power_mw"), (int, float))
        and not isinstance(curve.attrs.get("rated_power_mw"), bool)
        and math.isfinite(float(curve.attrs["rated_power_mw"]))
        and float(curve.attrs["rated_power_mw"]) > 0.0
    ):
        target_rated_kw = float(curve.attrs["rated_power_mw"]) * 1000.0
    elif (
        isinstance(curve.attrs.get("rated_power_kw"), (int, float))
        and not isinstance(curve.attrs.get("rated_power_kw"), bool)
        and math.isfinite(float(curve.attrs["rated_power_kw"]))
        and float(curve.attrs["rated_power_kw"]) > 0.0
    ):
        target_rated_kw = float(curve.attrs["rated_power_kw"])
    else:
        target_rated_kw = max_power_kw

    diff_pct = (
        abs(max_power_kw - target_rated_kw) / target_rated_kw * 100.0
        if target_rated_kw > 0.0
        else 100.0
    )
    effective_tol = 1e-6 if tol_pct == 0.0 else tol_pct
    rated_power_ok = bool(
        max_power_kw > 0.0 and target_rated_kw > 0.0 and diff_pct <= effective_tol
    )

    # Monotonic non-decreasing up to the rated wind speed (index of max power).
    rated_idx = int(np.argmax(power))
    monotonic_ok = bool(np.all(np.diff(power[: rated_idx + 1]) >= -1e-6))

    resolved_cut_in: Optional[float] = None
    if cut_in_ms is not None:
        if (
            isinstance(cut_in_ms, bool)
            or not isinstance(cut_in_ms, (int, float))
            or not math.isfinite(float(cut_in_ms))
            or float(cut_in_ms) < 0.0
        ):
            raise ValueError(f"cut_in_ms must be finite and >= 0; got {cut_in_ms!r}")
        resolved_cut_in = float(cut_in_ms)
    elif (
        isinstance(curve.attrs.get("cut_in_ms"), (int, float))
        and not isinstance(curve.attrs.get("cut_in_ms"), bool)
        and math.isfinite(float(curve.attrs["cut_in_ms"]))
        and float(curve.attrs["cut_in_ms"]) >= 0.0
    ):
        resolved_cut_in = float(curve.attrs["cut_in_ms"])

    if resolved_cut_in is not None:
        below_cutin = power[ws <= resolved_cut_in]
        cutin_ok = bool(below_cutin.size > 0 and below_cutin.min() <= 1e-6)
    else:
        cutin_ok = bool(power[0] <= 1e-6)

    cutout_ok = bool(power[-1] <= 1e-6)

    return {
        "compliant": bool(rated_power_ok and monotonic_ok and cutin_ok and cutout_ok),
        "rated_power_ok": rated_power_ok,
        "monotonic_ok": monotonic_ok,
        "cutin_ok": cutin_ok,
        "cutout_ok": cutout_ok,
        "rated_power_tolerance_pct": round(diff_pct, 4),
        "max_power_kw": max_power_kw,
    }


__all__ = [
    "ENVISION_EN171_65_POWER_CURVE",
    "ENVISION_EN171_65_SPECS",
    "POWER_CURVE_STORE",
    "CANONICAL_CURVE_KEY",
    "parse_power_curve",
    "parse_envision_en171_curve",
    "interpolate_power_curve",
    "compute_aep_from_curve",
    "validate_power_curve_iec_compliance",
]
