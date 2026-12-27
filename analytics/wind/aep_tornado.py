"""AEP tornado sensitivities (#25) — wind, shear, losses, power curve.

Deterministic one-at-a-time sensitivity of **net AEP** to the key resource
assumptions, ranked by impact, for lender tornado charts. Gross AEP is computed
by an analytic Weibull integral with **linear** power-curve interpolation
(matching :class:`wind_resource.EnergyCalculator`, which integrates a wind
timeseries with a linear curve); losses are applied via the #23 losses model.
The selected curve carries the IEC 61400-12-1 velocity-cube air-density
correction (``density_factor``), so with the ERA5-fitted Weibull (A=8.199, k=2.665)
and the 15 x IEA-10MW lender curve this reproduces the canonical base
(~473.8 GWh net / CF 0.339) — method-consistent with the headline AEP. (The legacy
declared A=8.32/k=2.1 and 23 x EN-171/6.5 base, ~402.6 GWh, regenerate from their own config.)

Drivers:
    - ``wind_speed_bias``   ± on mean wind speed (scales Weibull A)
    - ``shear_exponent``    ± on shear (re-extrapolates A from the wind data height)
    - ``losses``            ± relative on the loss stack
    - ``power_curve``       certified OEM curve vs an alternative store curve

Context:
    Sprint 10 - Issue #25 (AEP tornado sensitivities).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

import numpy as np
import pandas as pd
import yaml

from analytics.power_curves.oem_parser import (
    CANONICAL_CURVE_KEY,
    POWER_CURVE_STORE,
    _entry_air_density_ref,
)
from analytics.wind.losses_model import apply_losses, default_loss_taxonomy
from wind_resource.aep_integral import (  # noqa: F401  (re-exported, #1615)
    _WS_GRID,
    HOURS_PER_YEAR,
    _weibull_pdf,
    gross_aep_farm_gwh,
)
from wind_resource.bankable_aep import (
    density_velocity_factor,
    positive_figure,
    shared_wind_figures,
)

# The losses driver scales whatever the config-resolved taxonomy declares (see
# _scaled_losses); there is no hardcoded reduction-key tuple here any more, so a
# scenario that itemises finer IEC 61400-15-2 sub-losses is swept in full rather
# than leaving the extra keys unscaled (which understated the losses sensitivity).


@dataclass(frozen=True)
class AEPTornadoConfig:
    """Sensitivity ranges for the AEP tornado (analysis parameters).

    None of them has a value here (#2697). :func:`tornado_ranges` takes each from the
    scenario's ``resource.aep_tornado``, or from ``config/defaults.yaml`` where it is silent.
    """

    wind_bias_pct: float  # ± on mean wind speed (scales Weibull A)
    shear_delta: float  # ± on the shear exponent
    losses_rel_pct: float  # ± relative on the loss stack
    wind_data_height_m: float  # the shear carries the wind from here to the hub
    # The project's own; tornado_from_config reads it. None refuses the shear driver.
    hub_height_m: float | None = None
    # No baked machine for the power-curve driver (a specific 5.5 MW curve would be a
    # DutchBay/global-reuse hardcode). Sourced from resource.power_curve.alt_curve_key;
    # the driver is simply skipped when the scenario names no alternative.
    alt_curve_key: str | None = None


#: The figures of ``resource.aep_tornado``, which a scenario may state one by one.
RANGE_KEYS = ("wind_bias_pct", "shear_delta", "losses_rel_pct", "wind_data_height_m")


def tornado_ranges(
    resource: Mapping[str, Any],
) -> Tuple[AEPTornadoConfig, Dict[str, float]]:
    """The tornado's ranges for one scenario, and those that are shared defaults.

    Args:
        resource: The scenario's ``resource`` block.

    Returns:
        The ranges, and the figures of ``config/defaults.yaml`` that stand in for ones the
        scenario does not state.

    Raises:
        ValueError: For an unknown key, a figure that is no finite number above zero, or a
            percentage of 100 or more.
    """
    block = resource.get("aep_tornado")
    where = "resource.aep_tornado"
    if block is None:
        block = {}
    if not isinstance(block, Mapping):
        raise ValueError(f"{where} must be a mapping, got {type(block).__name__}")
    unknown = sorted(set(block) - set(RANGE_KEYS), key=str)
    if unknown:
        raise ValueError(
            f"{where} has unknown key(s) {unknown}; it may state {sorted(RANGE_KEYS)}"
        )
    own = {k: positive_figure(v, f"{where}.{k}") for k, v in block.items()}
    shared: Dict[str, float] = {}
    if set(own) != set(RANGE_KEYS):
        defaults = shared_wind_figures("aep_tornado", RANGE_KEYS)
        shared = {k: defaults[k] for k in RANGE_KEYS if k not in own}
    figures: Dict[str, float] = {**shared, **own}
    for key in ("wind_bias_pct", "losses_rel_pct"):
        if figures[key] >= 100.0:
            raise ValueError(f"{where}.{key} must be below 100, got {figures[key]!r}")
    ranges = AEPTornadoConfig(
        wind_bias_pct=figures["wind_bias_pct"],
        shear_delta=figures["shear_delta"],
        losses_rel_pct=figures["losses_rel_pct"],
        wind_data_height_m=figures["wind_data_height_m"],
    )
    return ranges, shared


def _load_curve(
    key: str, store: Path = POWER_CURVE_STORE
) -> Tuple[np.ndarray, np.ndarray]:
    """Load (wind_speed, power_kw) arrays for a turbine key from the store."""
    data = yaml.safe_load(store.read_text())
    if not isinstance(data, dict) or key not in data:
        raise KeyError(f"Power-curve key {key!r} not found in {store}")
    entry = data[key]
    if entry.get("external_only"):
        from wind_resource.power_curve_sourcing import resolve_external_entry

        pc = resolve_external_entry(entry)["power_curve"]
    else:
        pc = entry["power_curve"]
    return (
        np.array([float(x) for x in pc["ws"]], dtype=float),
        np.array([float(x) for x in pc["power"]], dtype=float),
    )


def _net_aep_gwh(
    weibull_a: float,
    weibull_k: float,
    curve_ws: np.ndarray,
    curve_power_kw: np.ndarray,
    n_turbines: int,
    losses: Mapping[str, Any],
) -> float:
    gross = gross_aep_farm_gwh(
        weibull_a, weibull_k, curve_ws, curve_power_kw, n_turbines
    )
    return apply_losses(gross, losses).net_aep_gwh


def _require_finite_non_bool(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{name} must be a finite numeric value; got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite; got {value!r}")
    return out


def _scaled_losses(losses: Mapping[str, Any], rel: float) -> Dict[str, Any]:
    """Scale the loss stack by a relative fraction (``+rel`` = heavier losses).

    Driven off the config-resolved loss taxonomy (``default_loss_taxonomy``) so every
    itemised loss line the scenario declares is swept, not just four back-compat keys:

    - ``reduction``-kind ``*_pct`` keys (wake, electrical, curtailment, transmission,
      icing, soiling, …) scale directly — a larger pct is a heavier loss.
    - ``uptime``-kind keys (availability, grid_availability) scale their *downtime*
      complement, so heavier losses lower the uptime.

    Keys absent from the taxonomy (result/metadata fields such as ``total_loss_pct``)
    are left untouched. Scaled values are clamped to the ``[0, 100]`` band that
    ``_retention_from_pct`` requires. Byte-identical to the previous 4-reduction +
    availability behaviour for the canonical DutchBay stack.
    """
    rel_f = _require_finite_non_bool(rel, "rel")
    taxonomy = default_loss_taxonomy()
    out: Dict[str, Any] = dict(losses)
    for key, value in losses.items():
        if value is None:
            continue
        kind = taxonomy.get(key)
        if kind in ("reduction", "uptime"):
            val_f = _require_finite_non_bool(value, f"losses[{key!r}]")
            if not 0.0 <= val_f <= 100.0:
                raise ValueError(f"losses[{key!r}] must lie in [0, 100]; got {value!r}")
            if kind == "reduction":
                out[key] = min(100.0, max(0.0, val_f * (1.0 + rel_f)))
            else:
                downtime = (100.0 - val_f) * (1.0 + rel_f)
                out[key] = min(100.0, max(0.0, 100.0 - downtime))
    return out


def run_aep_tornado(
    *,
    weibull_a: float,
    weibull_k: float,
    losses: Mapping[str, Any],
    n_turbines: int,
    curve_key: str = CANONICAL_CURVE_KEY,
    density_factor: float = 1.0,
    alt_density_factor: float | None = None,
    cfg: AEPTornadoConfig,
) -> pd.DataFrame:
    """Run the AEP tornado and return a DataFrame ranked by absolute swing.

    Columns: ``driver``, ``minus_label``, ``plus_label``, ``aep_minus_gwh``,
    ``aep_plus_gwh``, ``base_aep_gwh``, ``swing_gwh`` (signed plus−minus),
    ``abs_swing_gwh``, ``swing_pct`` (of base).

    ``density_factor`` is the IEC 61400-12-1 velocity-cube ratio
    ``(rho_site / rho_ref) ** (1/3)`` (1.0 = no correction). Applying it is
    equivalent to shifting the curve's wind-speed axis by ``1 / density_factor``,
    so a sub-unity factor (thinner air) raises the speed needed for each power
    level and yields the canonical density-corrected AEP — matching the bankable
    engine, without disturbing the shared :func:`gross_aep_farm_gwh`.
    """
    df_factor = _require_finite_non_bool(density_factor, "density_factor")
    if df_factor <= 0.0:
        raise ValueError(f"density_factor must be > 0; got {density_factor!r}")
    if alt_density_factor is not None:
        alt_df = _require_finite_non_bool(alt_density_factor, "alt_density_factor")
        if alt_df <= 0.0:
            raise ValueError(
                f"alt_density_factor must be > 0; got {alt_density_factor!r}"
            )
    else:
        alt_df = None
    base_ws, base_power = _load_curve(curve_key)
    base_ws = base_ws / df_factor
    base = _net_aep_gwh(weibull_a, weibull_k, base_ws, base_power, n_turbines, losses)
    if not math.isfinite(base) or base <= 0.0:
        raise ValueError(f"base_aep_gwh must be finite and > 0; got {base!r}")

    rows: List[Dict[str, Any]] = []

    def _row(
        driver: str,
        minus_label: str,
        plus_label: str,
        aep_minus: float,
        aep_plus: float,
    ) -> None:
        rows.append(
            {
                "driver": driver,
                "minus_label": minus_label,
                "plus_label": plus_label,
                "aep_minus_gwh": round(aep_minus, 3),
                "aep_plus_gwh": round(aep_plus, 3),
            }
        )

    # 1. Wind-speed bias (scale A).
    fwb = cfg.wind_bias_pct / 100.0
    _row(
        "wind_speed_bias",
        f"-{cfg.wind_bias_pct:g}%",
        f"+{cfg.wind_bias_pct:g}%",
        _net_aep_gwh(
            weibull_a * (1.0 - fwb), weibull_k, base_ws, base_power, n_turbines, losses
        ),
        _net_aep_gwh(
            weibull_a * (1.0 + fwb), weibull_k, base_ws, base_power, n_turbines, losses
        ),
    )

    # 2. Shear exponent (re-extrapolate A from the height of the wind data).
    if cfg.hub_height_m is None:
        raise ValueError(
            "the shear driver needs the project's hub_height_m, and none is stated"
        )
    ratio = cfg.hub_height_m / cfg.wind_data_height_m
    _row(
        "shear_exponent",
        f"-{cfg.shear_delta:g}",
        f"+{cfg.shear_delta:g}",
        _net_aep_gwh(
            weibull_a * ratio ** (-cfg.shear_delta),
            weibull_k,
            base_ws,
            base_power,
            n_turbines,
            losses,
        ),
        _net_aep_gwh(
            weibull_a * ratio ** (cfg.shear_delta),
            weibull_k,
            base_ws,
            base_power,
            n_turbines,
            losses,
        ),
    )

    # 3. Losses (relative). +rel = heavier losses → lower AEP.
    frl = cfg.losses_rel_pct / 100.0
    _row(
        "losses",
        f"-{cfg.losses_rel_pct:g}%",
        f"+{cfg.losses_rel_pct:g}%",
        _net_aep_gwh(
            weibull_a,
            weibull_k,
            base_ws,
            base_power,
            n_turbines,
            _scaled_losses(losses, -frl),
        ),
        _net_aep_gwh(
            weibull_a,
            weibull_k,
            base_ws,
            base_power,
            n_turbines,
            _scaled_losses(losses, frl),
        ),
    )

    # 4. Power curve: certified OEM vs an alternative store curve. Optional — only
    # when the scenario names a comparable alternative (no baked default machine).
    if cfg.alt_curve_key is not None:
        alt_ws, alt_power = _load_curve(cfg.alt_curve_key)
        alt_ws = alt_ws / (df_factor if alt_df is None else alt_df)
        alt_aep = _net_aep_gwh(
            weibull_a, weibull_k, alt_ws, alt_power, n_turbines, losses
        )
        _row(
            "power_curve", f"alt:{cfg.alt_curve_key}", f"oem:{curve_key}", alt_aep, base
        )

    df = pd.DataFrame(rows)
    df["base_aep_gwh"] = round(base, 3)
    df["swing_gwh"] = (df["aep_plus_gwh"] - df["aep_minus_gwh"]).round(3)
    df["abs_swing_gwh"] = df["swing_gwh"].abs()
    df["swing_pct"] = (100.0 * df["abs_swing_gwh"] / base).round(2)
    df = df.sort_values("abs_swing_gwh", ascending=False).reset_index(drop=True)
    return df


def tornado_from_config(
    config: Mapping[str, Any],
) -> pd.DataFrame:
    """Build and run the AEP tornado from a parsed v14 scenario config.

    Reads the selected power curve and the IEC air-density basis from
    ``resource.power_curve``. ``curve_key`` is REQUIRED (ARCH-01 / CESSPIT — no
    silent fallback to the legacy EN-171 curve, which would tornado the wrong
    turbine class); the air-density correction is skipped only when both density
    fields are genuinely absent. The ranges come from :func:`tornado_ranges`.

    Raises:
        KeyError: if ``resource.power_curve.curve_key`` is missing.
    """
    wr = config.get("wind_resource", {}) or {}
    resource = config.get("resource", {}) or {}
    power_curve = resource.get("power_curve", {}) or {}
    if "curve_key" not in power_curve:
        raise KeyError(
            "resource.power_curve.curve_key is required for the AEP tornado "
            "(config-driven; no silent fallback to the legacy curve)."
        )
    curve_key = power_curve["curve_key"]
    rho_site = power_curve.get("air_density_site_kgm3", wr.get("air_density_kgm3"))
    rho_ref = power_curve.get("air_density_ref_kgm3", wr.get("air_density_ref_kgm3"))
    density_factor = (
        density_velocity_factor(float(rho_site), float(rho_ref))
        if rho_site is not None and rho_ref is not None
        else 1.0
    )
    # Hub height drives the shear sensitivity; source it from config (required, like
    # the AEP summary) so the tornado is correct for THIS project's turbine, not 150 m.
    turbines = resource.get("turbines", {}) or {}
    if "hub_height_m" not in turbines:
        raise KeyError(
            "resource.turbines.hub_height_m is required for the AEP tornado "
            "(config-driven; no silent 150 m default)."
        )
    ranges, _ = tornado_ranges(resource)
    cfg = replace(ranges, hub_height_m=float(turbines["hub_height_m"]))
    # Use a comparable alternative machine for the power-curve sensitivity driver
    # when the scenario names one (e.g. the other 10 MW reference), so the driver
    # measures curve choice rather than a turbine-class mismatch. Skipped if absent.
    alt_curve_key = power_curve.get("alt_curve_key")
    if alt_curve_key:
        cfg = replace(cfg, alt_curve_key=alt_curve_key)
    alt_density_factor = 1.0
    if rho_site is not None and rho_ref is not None and cfg.alt_curve_key is not None:
        store_data = yaml.safe_load(POWER_CURVE_STORE.read_text())
        alt_entry = (
            store_data.get(cfg.alt_curve_key) if isinstance(store_data, dict) else None
        )
        if isinstance(alt_entry, Mapping):
            alt_density_factor = density_velocity_factor(
                float(rho_site), _entry_air_density_ref(alt_entry)
            )
        else:
            alt_density_factor = density_factor
    return run_aep_tornado(
        weibull_a=float(wr["weibull_a"]),
        weibull_k=float(wr["weibull_k"]),
        losses=resource["losses"],
        n_turbines=int(resource["turbines"]["count"]),
        curve_key=curve_key,
        density_factor=density_factor,
        alt_density_factor=alt_density_factor,
        cfg=cfg,
    )


def write_tornado_csv(df: pd.DataFrame, output_path: str) -> Path:
    """Write a tornado DataFrame to a lender-ready CSV; returns the path."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    return out


__all__ = [
    "AEPTornadoConfig",
    "gross_aep_farm_gwh",
    "run_aep_tornado",
    "tornado_from_config",
    "tornado_ranges",
    "write_tornado_csv",
]
