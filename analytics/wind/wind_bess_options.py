"""Battery options for a wind-only project: tariff basis, dispatch and engine mapping.

A wind plant charges a co-located battery from its own turbine (the charged energy forgoes the
wind tariff) and discharges it in the Prioritized Feed-in Time. PUCSL's BESS tariff names solar
PV only, so the peak rate here is a WORKING ASSUMPTION built from the solar + BESS formula
(methodology s.5.1.2): priority = R_charging / RTE + BESS component.

Every KPI comes from :func:`analytics.evaluation_v14.evaluate_with_overrides`; this module only
builds the scenario the engine evaluates. :mod:`analytics.wind.wind_bess_options_runner` runs it
for any scenario that declares a ``storage_options`` block (#1578 U2), and for the single-site
config through its own script.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

import numpy as np
from numpy.typing import NDArray

from analytics.core.returns import calculate_irr, calculate_npv
from analytics.storage_headline import strip_headline_option
from analytics.wind.commercial_bess_lp import (
    CommercialBessLpResult,
    CommercialBessLpSpec,
    _require_finite_scalar,
    _to_1d_array,
    solve_commercial_bess_lp,
)

FloatArray = NDArray[np.float64]
HOURS_PER_YEAR = 8760.0
PUCSL_REVENUE_BASES = (
    "whole_wind_peak_rate",
    "stacked",
    "whole_wind_peak_rate_on_all_window_exports",
)
REVENUE_BASES = (
    *PUCSL_REVENUE_BASES,
    "commercial_capacity_plus_night_peak",
)
OPERATIONS = ("cycled", "held")


# ---------------------------------------------------------------------------
# Config (strict: every key required, unknown keys refused)
# ---------------------------------------------------------------------------
CONFIG_KEYS: Dict[str, Optional[Tuple[str, ...]]] = {
    "schema_version": None,
    "scenario": None,
    "retrieved": None,
    "sources": None,
    "tariff": (
        "wind_lkr_per_kwh",
        "wind_components",
        "solar_bess_priority_components",
        "solar_bess_other_components",
        "floating_priority_components",
        "floating_other_components",
        "pucsl_round_trip_efficiency",
        "component_check_tolerance_lkr_per_kwh",
        "contract_years",
        "one_time_adjustment_weights",
    ),
    "revenue_bases": ("base", "sensitivities"),
    "window": ("utc_hours",),
    "limits": ("standardised_ppa_mw", "readings"),
    "profile": (
        "reference_config",
        "reference_point",
        "transfer_summary",
        "reference_height_m",
        "hub_height_m",
        "rotor_diameter_m",
        "rated_mw",
        "air_density_kgm3",
        "cut_in_ms",
        "cut_out_ms",
        "power_loss_fractions",
    ),
    "battery": (
        "duration_h_for_tariff",
        "usd_per_kwh",
        "om_usd_per_dc_kwh_year",
        "dc_per_nominal",
        "round_trip_efficiency",
        "black_start_reserve_mwh",
    ),
    "options": None,
    "down_ramp": (
        "substation_limit_mw_per_min",
        "illustrative_other_wind_mw",
        "supplier",
    ),
    "monte_carlo": (
        "seed",
        "n_trials",
        "sampler",
        "rte",
        "residual_fade",
        "wind_yield_sigma",
        "rte_grid",
    ),
    "output": ("summary_json",),
}
#: Keys a config block may add to its :data:`CONFIG_KEYS`; absent means "not modelled".
OPTIONAL_CONFIG_KEYS: Mapping[str, Tuple[str, ...]] = {
    "battery": ("standby", "capacity_curve")
}
STANDBY_LOAD_KEYS = (
    "converter_no_load_loss_fraction",
    "auxiliary_load_kw_per_dc_mwh",
    "hours_per_year",
)
STANDBY_TARIFF_KEYS = ("tariff_lkr_per_kwh", "tariff_from_scenario_tariff")
SUPPLIER_KEYS = (
    "offer_usd_per_dc_kwh",
    "dc_block_usd_per_dc_kwh",
    "ac_skid_usd",
    "ac_skid_mw",
    "ems_usd",
    "install_transport_share",
    "service_share_of_cif_per_year",
    "usable_per_dc",
    "smallest_block_dc_mwh",
    "power_cell_premium",
)
SCHEMA_VERSION = "blue_whale_wind_bess_options_v1"
OPTION_KEYS = ("name", "power_mw", "energy_mwh", "operation")


def validate_config(
    cfg: Mapping[str, Any], *, schema_version: str = SCHEMA_VERSION
) -> None:
    """Refuse a config with a missing or unknown key, or an inconsistent option list.

    ``schema_version`` is the value the config must carry: the single-site config's by
    default, or the one the scenario-driven runner gives the config it builds (#1578 U2).

    Raises:
        ValueError: On any missing or unknown key, a schema mismatch, an unknown revenue
            basis or operation, a duplicate option name or a non-positive option size.
    """
    keys = set(cfg)
    if keys != set(CONFIG_KEYS):
        raise ValueError(
            f"config keys differ: missing {sorted(set(CONFIG_KEYS) - keys)}, "
            f"unknown {sorted(keys - set(CONFIG_KEYS))}"
        )
    if cfg["schema_version"] != schema_version:
        raise ValueError(f"schema_version must be {schema_version}")
    for block, expected in CONFIG_KEYS.items():
        if expected is None:
            continue
        given = set(cfg[block]) - set(OPTIONAL_CONFIG_KEYS.get(block, ()))
        if given != set(expected):
            raise ValueError(
                f"{block}: missing {sorted(set(expected) - given)}, "
                f"unknown {sorted(given - set(expected))}"
            )
    if "standby" in cfg["battery"]:
        # Building the load checks the block; the size is immaterial to the check.
        StandbyLoad.from_block(cfg["battery"]["standby"], power_mw=0.0, dc_mwh=0.0)
    if "capacity_curve" in cfg["battery"]:
        capacity_by_year(
            cfg["battery"]["capacity_curve"],
            contract_years=int(cfg["tariff"]["contract_years"]),
        )
    bases = [cfg["revenue_bases"]["base"], *cfg["revenue_bases"]["sensitivities"]]
    if any(b not in PUCSL_REVENUE_BASES for b in bases) or len(set(bases)) != len(
        bases
    ):
        raise ValueError(
            f"revenue bases must be distinct members of {PUCSL_REVENUE_BASES}; "
            "'commercial_capacity_plus_night_peak' runs through "
            "dispatch_commercial_lp() / solve_commercial_bess_lp()"
        )
    names: List[str] = []
    for opt in cfg["options"]:
        if set(opt) != set(OPTION_KEYS):
            raise ValueError(f"option keys must be exactly {OPTION_KEYS}")
        if opt["operation"] not in OPERATIONS:
            raise ValueError(f"option {opt['name']}: unknown operation")
        if float(opt["power_mw"]) <= 0 or float(opt["energy_mwh"]) <= 0:
            raise ValueError(f"option {opt['name']}: sizes must be positive")
        names.append(str(opt["name"]))
    if len(set(names)) != len(names):
        raise ValueError("option names must be unique")
    supplier = cfg["down_ramp"]["supplier"]
    if set(supplier) != set(SUPPLIER_KEYS):
        raise ValueError(
            f"down_ramp.supplier: missing {sorted(set(SUPPLIER_KEYS) - set(supplier))}, "
            f"unknown {sorted(set(supplier) - set(SUPPLIER_KEYS))}"
        )
    nested = {
        "battery.usd_per_kwh": (cfg["battery"]["usd_per_kwh"], {"low", "mode", "high"}),
        "monte_carlo.rte": (cfg["monte_carlo"]["rte"], {"low", "high"}),
        "monte_carlo.residual_fade": (
            cfg["monte_carlo"]["residual_fade"],
            {"low", "mode", "high"},
        ),
        "tariff.one_time_adjustment_weights": (
            cfg["tariff"]["one_time_adjustment_weights"],
            {"lkr_usd", "ccpi"},
        ),
    }
    for name, (block, allowed) in nested.items():
        if set(block) != allowed:
            raise ValueError(f"{name} must hold exactly {sorted(allowed)}")
    for name, reading in cfg["limits"]["readings"].items():
        if set(reading) != {"export_cap_mw"}:
            raise ValueError(f"limits.readings.{name} must hold export_cap_mw only")


# ---------------------------------------------------------------------------
# Tariff basis
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PeakRate:
    """A peak (Prioritized Feed-in Time) rate as non-escalable and escalable parts (LKR/kWh)."""

    non_escalable: float
    escalable: float

    @property
    def total(self) -> float:
        """The whole rate."""
        return self.non_escalable + self.escalable


def bess_component(
    priority: Sequence[float], other: Sequence[float], pucsl_rte: float
) -> Tuple[float, float]:
    """The BESS component of a Table 7 line: priority - other / RTE, per tariff component.

    Args:
        priority: (non-escalable, escalable O&M) at the Prioritized Feed-in Time.
        other: (non-escalable, escalable O&M) at other periods (the standalone R_charging).
        pucsl_rte: The round-trip efficiency PUCSL used (s.2.2.3.5).

    Raises:
        ValueError: If the inputs are not two positive pairs or the RTE is outside (0, 1].
    """
    if len(priority) != 2 or len(other) != 2:
        raise ValueError("tariff components must be (non-escalable, escalable) pairs")
    rte = _require_finite_scalar(
        pucsl_rte, "pucsl_rte", min_value=0.0, max_value=1.0, strict_min=True
    )
    p0 = _require_finite_scalar(priority[0], "priority[0]", min_value=0.0)
    p1 = _require_finite_scalar(priority[1], "priority[1]", min_value=0.0)
    o0 = _require_finite_scalar(other[0], "other[0]", min_value=0.0)
    o1 = _require_finite_scalar(other[1], "other[1]", min_value=0.0)
    return (
        p0 - o0 / rte,
        p1 - o1 / rte,
    )


def whole_wind_peak_rate(
    wind: Sequence[float], component: Sequence[float], pucsl_rte: float
) -> PeakRate:
    """The solar + BESS formula with the wind tariff as R_charging.

    Non-escalable: wind_non_escalable / RTE + component_non_escalable; escalable:
    wind_escalable / RTE + component_escalable (the component's own escalable part is
    PUCSL's rounding remainder, kept, not dropped).
    """
    return PeakRate(
        non_escalable=float(wind[0]) / pucsl_rte + float(component[0]),
        escalable=float(wind[1]) / pucsl_rte + float(component[1]),
    )


def stacked_rate(wind: Sequence[float], component: Sequence[float]) -> PeakRate:
    """The wind tariff plus the BESS component, per discharged kWh.

    The component's own escalable part (PUCSL's rounding remainder) is kept, as in
    :func:`whole_wind_peak_rate`.
    """
    return PeakRate(
        non_escalable=float(wind[0]) + float(component[0]),
        escalable=float(wind[1]) + float(component[1]),
    )


def derive_rates(tariff: Mapping[str, Any]) -> Dict[str, PeakRate]:
    """Every rate the options use, from the config's ``tariff`` block.

    The BESS component is derived from both Table 7 lines (ground mounted and floating) and
    the two must agree within the configured tolerance, per component.

    Raises:
        ValueError: If the two lines disagree or the wind components do not sum to the tariff.
    """
    rte = float(tariff["pucsl_round_trip_efficiency"])
    tol = float(tariff["component_check_tolerance_lkr_per_kwh"])
    ground = bess_component(
        tariff["solar_bess_priority_components"],
        tariff["solar_bess_other_components"],
        rte,
    )
    floating = bess_component(
        tariff["floating_priority_components"], tariff["floating_other_components"], rte
    )
    if abs(ground[0] - floating[0]) > tol or abs(ground[1] - floating[1]) > tol:
        raise ValueError(
            f"BESS components disagree: ground {ground}, floating {floating}"
        )
    wind_c = [float(x) for x in tariff["wind_components"]]
    if not math.isclose(sum(wind_c), float(tariff["wind_lkr_per_kwh"]), abs_tol=1e-9):
        raise ValueError("wind components do not sum to the wind tariff")
    component = PeakRate(*ground)
    wind = PeakRate(*wind_c)
    return {
        "wind": wind,
        "bess_component": component,
        "bess_component_floating": PeakRate(*floating),
        "whole_wind_peak_rate": whole_wind_peak_rate(wind_c, ground, rte),
        "stacked": stacked_rate(wind_c, ground),
    }


def one_time_adjustment_factor(
    weights: Mapping[str, float], *, lkr_usd_depreciation: float, ccpi_inflation: float
) -> float:
    """Table 7 note [1]'s single adjustment after 12 months, for one year of each path."""
    w_fx, w_cpi = float(weights["lkr_usd"]), float(weights["ccpi"])
    if not math.isclose(w_fx + w_cpi, 1.0, abs_tol=1e-9):
        raise ValueError("one-time adjustment weights must sum to 1")
    return w_fx * (1.0 + lkr_usd_depreciation) + w_cpi * (1.0 + ccpi_inflation)


# ---------------------------------------------------------------------------
# Hourly turbine profile (shape only)
# ---------------------------------------------------------------------------
def parameter_digest(block: Mapping[str, Any]) -> str:
    """SHA-256 of a NASA POWER ``properties.parameter`` block, as the met-mast config pins it."""
    text = json.dumps(block, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def load_reference_ws50(
    directory: Path,
    *,
    subdir: str,
    first_year: int,
    last_year: int,
    pins: Mapping[str, str],
    latitude_deg_n: float,
    longitude_deg_e: float,
) -> Tuple[List[str], FloatArray]:
    """Read and content-check the pinned yearly NASA POWER files; return UTC stamps and WS50M.

    Raises:
        ValueError: On a digest mismatch, a fill value or a file at another point.
        FileNotFoundError: If a year's file is missing.
    """
    stamps: List[str] = []
    speeds: List[float] = []
    for year in range(first_year, last_year + 1):
        doc = json.loads((directory / subdir / f"wsd_{year}.json").read_text())
        block = doc["properties"]["parameter"]
        if parameter_digest(block) != pins[str(year)]:
            raise ValueError(f"reference {year} does not match its pin")
        lon, lat = doc["geometry"]["coordinates"][:2]
        if abs(lat - latitude_deg_n) > 1e-3 or abs(lon - longitude_deg_e) > 1e-3:
            raise ValueError(f"reference {year} is not at the configured point")
        for key in sorted(block["WS50M"]):
            value = float(block["WS50M"][key])
            if value < 0:
                raise ValueError(f"reference {year} carries a fill value at {key}")
            stamps.append(key)
            speeds.append(value)
    return stamps, np.asarray(speeds, dtype=np.float64)


def generic_power_mw(
    speed_ms: FloatArray,
    *,
    cp: float,
    rotor_diameter_m: float,
    air_density_kgm3: float,
    rated_mw: float,
    cut_in_ms: float,
    cut_out_ms: float,
) -> FloatArray:
    """A generic Cp-limited curve: 0.5 rho A Cp v^3, clipped at rated, zero outside cut-in/out."""
    area = math.pi * (rotor_diameter_m / 2.0) ** 2
    p = 0.5 * air_density_kgm3 * area * cp * speed_ms**3 / 1e6
    p = np.minimum(p, rated_mw)
    p[(speed_ms < cut_in_ms) | (speed_ms > cut_out_ms)] = 0.0
    return p


def calibrate_cp(speed_ms: FloatArray, target_gross_cf: float, **curve: float) -> float:
    """The Cp at which the generic curve's mean output equals ``target_gross_cf`` x rated.

    Raises:
        ValueError: If no Cp up to the Betz limit reaches the target.
    """
    rated = float(curve["rated_mw"])

    def cf(cp: float) -> float:
        return float(generic_power_mw(speed_ms, cp=cp, **curve).mean()) / rated

    lo, hi = 1e-6, 16.0 / 27.0
    if cf(hi) < target_gross_cf:
        raise ValueError("target gross capacity factor is above the Betz-limited curve")
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if cf(mid) < target_gross_cf else (lo, mid)
    return 0.5 * (lo + hi)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DispatchResult:
    """Mean-year and per-year battery energy (MWh) for each size."""

    delivered_mwh: FloatArray
    charged_mwh: FloatArray
    delivered_min_year_mwh: FloatArray
    years: Tuple[int, ...]


def dispatch(
    wind_mw: FloatArray,
    stamps_utc: Sequence[str],
    *,
    power_mw: Sequence[float],
    energy_mwh: Sequence[float],
    round_trip_efficiency: Union[float, Sequence[float]],
    window_utc_hours: Sequence[int],
    export_cap_mw: Optional[float],
    reserve_mwh: Union[float, Sequence[float]] = 0.0,
) -> DispatchResult:
    """Charge from the turbine only, outside the window; discharge only in the window.

    Every loss is booked on charge (input x RTE is stored; the nameplate is delivered energy).
    Charging is limited by the battery power and the turbine output; discharge by the power,
    the state of charge and the export headroom ``export_cap_mw - wind`` (``None``: no cap).
    The turbine is never curtailed for the battery. Leftover energy carries to the next day.
    ``round_trip_efficiency`` is one value or one per size, so a Monte Carlo runs in one pass.
    ``reserve_mwh`` (one value or one per size) is a state-of-charge floor that discharge for
    revenue never draws below: the energy held for black start or down-ramp firming. It is
    charged first, like any other energy, and never released in this dispatch.
    """
    wind_arr = _to_1d_array(
        wind_mw, "wind_mw", expected_len=len(stamps_utc), non_negative=True
    )
    p = _to_1d_array(power_mw, "power_mw", non_negative=True)
    e = _to_1d_array(energy_mwh, "energy_mwh", expected_len=p.size, non_negative=True)
    if isinstance(round_trip_efficiency, (int, float, np.number, bool)) or (
        isinstance(round_trip_efficiency, np.ndarray)
        and round_trip_efficiency.ndim == 0
    ):
        rte_val = _require_finite_scalar(
            (
                round_trip_efficiency.item()
                if isinstance(round_trip_efficiency, np.ndarray)
                else round_trip_efficiency
            ),
            "round_trip_efficiency",
            min_value=0.0,
            max_value=1.0,
            strict_min=True,
        )
        rte = np.broadcast_to(np.asarray(rte_val, dtype=np.float64), p.shape)
    else:
        rte = _to_1d_array(
            round_trip_efficiency, "round_trip_efficiency", expected_len=p.size
        )
        if (rte <= 0.0).any() or (rte > 1.0).any():
            raise ValueError("round-trip efficiency must be in (0, 1]")
    if isinstance(reserve_mwh, (int, float, np.number, bool)) or (
        isinstance(reserve_mwh, np.ndarray) and reserve_mwh.ndim == 0
    ):
        floor_val = _require_finite_scalar(
            reserve_mwh.item() if isinstance(reserve_mwh, np.ndarray) else reserve_mwh,
            "reserve_mwh",
            min_value=0.0,
        )
        floor = np.broadcast_to(np.asarray(floor_val, dtype=np.float64), p.shape)
    else:
        floor = _to_1d_array(
            reserve_mwh, "reserve_mwh", expected_len=p.size, non_negative=True
        )
    if (floor > e).any():
        raise ValueError("the reserve must be in [0, energy]")
    if export_cap_mw is not None:
        cap = _require_finite_scalar(export_cap_mw, "export_cap_mw", min_value=0.0)
    else:
        cap = math.inf
    hours = np.array([int(s[8:10]) for s in stamps_utc])
    years = np.array([int(s[:4]) for s in stamps_utc])
    window = np.isin(hours, np.asarray(window_utc_hours))
    uniq = tuple(sorted(set(years.tolist())))
    d = {y: np.zeros_like(p) for y in uniq}
    c = {y: np.zeros_like(p) for y in uniq}
    soc = np.zeros_like(p)
    for i in range(len(wind_arr)):
        w = float(wind_arr[i])
        if window[i]:
            out = np.minimum(
                np.minimum(p, max(cap - w, 0.0)), np.maximum(soc - floor, 0.0)
            )
            soc -= out
            d[years[i]] += out
        else:
            inp = np.minimum(np.minimum(p, w), (e - soc) / rte)
            soc = np.minimum(soc + inp * rte, e)
            c[years[i]] += inp
    dm = np.mean([d[y] for y in uniq], axis=0)
    cm = np.mean([c[y] for y in uniq], axis=0)
    return DispatchResult(dm, cm, np.min([d[y] for y in uniq], axis=0), uniq)


# ---------------------------------------------------------------------------
# Engine mapping
# ---------------------------------------------------------------------------
def _set_dotted(scenario: Dict[str, Any], dotted: str, value: Any) -> None:
    node = scenario
    parts = dotted.split(".")
    for key in parts[:-1]:
        node = node[key]
    if parts[-1] not in node:
        raise KeyError(f"scenario has no {dotted}")
    node[parts[-1]] = value


@dataclass(frozen=True)
class StandbyLoad:
    """Electricity one battery draws while it stands ready, and what that electricity costs.

    Attributes:
        converter_no_load_loss_fraction: Converter no-load loss as a share of rated power.
        converter_loss_kw: That loss for this battery (kW).
        auxiliary_load_kw: Cooling and control load for this battery (kW).
        hours_per_year: Hours a year both loads run.
        tariff_lkr_per_kwh: Price of the electricity, or ``None`` for the scenario's own
            energy tariff (exports given up to feed the battery).
    """

    converter_no_load_loss_fraction: float
    converter_loss_kw: float
    auxiliary_load_kw: float
    hours_per_year: float
    tariff_lkr_per_kwh: Optional[float]

    @classmethod
    def from_block(
        cls, block: Mapping[str, Any], *, power_mw: float, dc_mwh: float
    ) -> StandbyLoad:
        """Size a ``standby`` block for one battery.

        The converter loss scales with rated power and the auxiliary load with installed DC
        energy, so one block serves every option size.

        Args:
            block: The scenario's ``storage_options.technology.battery.standby`` mapping.
            power_mw: The battery's rated power (MW).
            dc_mwh: The battery's installed DC energy (MWh).

        Raises:
            ValueError: On a missing or unknown key, a value out of range, or anything other
                than exactly one electricity price.
        """
        if not isinstance(block, Mapping):
            raise ValueError("battery.standby must be a mapping")
        loads = set(block) - set(STANDBY_TARIFF_KEYS)
        if loads != set(STANDBY_LOAD_KEYS):
            raise ValueError(
                f"battery.standby: missing {sorted(set(STANDBY_LOAD_KEYS) - loads)}, "
                f"unknown {sorted(loads - set(STANDBY_LOAD_KEYS))}"
            )
        if len(set(block) & set(STANDBY_TARIFF_KEYS)) != 1:
            raise ValueError(
                f"battery.standby: declare exactly one of {STANDBY_TARIFF_KEYS}"
            )
        if block.get("tariff_from_scenario_tariff", True) is not True:
            raise ValueError(
                "battery.standby.tariff_from_scenario_tariff must be true when declared"
            )
        fraction = _require_finite_scalar(
            block["converter_no_load_loss_fraction"],
            "battery.standby.converter_no_load_loss_fraction",
            min_value=0.0,
            max_value=1.0,
        )
        per_dc_mwh = _require_finite_scalar(
            block["auxiliary_load_kw_per_dc_mwh"],
            "battery.standby.auxiliary_load_kw_per_dc_mwh",
            min_value=0.0,
        )
        hours = _require_finite_scalar(
            block["hours_per_year"], "battery.standby.hours_per_year", min_value=0.0
        )
        tariff = (
            _require_finite_scalar(
                block["tariff_lkr_per_kwh"],
                "battery.standby.tariff_lkr_per_kwh",
                min_value=0.0,
            )
            if "tariff_lkr_per_kwh" in block
            else None
        )
        return cls(
            converter_no_load_loss_fraction=fraction,
            converter_loss_kw=fraction * power_mw * 1000.0,
            auxiliary_load_kw=per_dc_mwh * dc_mwh,
            hours_per_year=hours,
            tariff_lkr_per_kwh=tariff,
        )

    @property
    def energy_kwh_per_year(self) -> float:
        """Electricity drawn in a year (kWh)."""
        return (self.converter_loss_kw + self.auxiliary_load_kw) * self.hours_per_year

    def rate(self, scenario_rate: PeakRate) -> PeakRate:
        """The price of the electricity: the stated flat rate, or ``scenario_rate``."""
        if self.tariff_lkr_per_kwh is None:
            return scenario_rate
        return PeakRate(self.tariff_lkr_per_kwh, 0.0)

    def engine_block(self) -> Dict[str, Any]:
        """The technology's ``standby`` mapping that ``finance.bess_revenue`` prices.

        The engine's ``converter_idle_loss_pct`` is a fraction of rated power despite its name.
        """
        out: Dict[str, Any] = {
            "standby_load_kw": self.auxiliary_load_kw,
            "converter_idle_loss_pct": self.converter_no_load_loss_fraction,
            "standby_hours_per_year": self.hours_per_year,
        }
        if self.tariff_lkr_per_kwh is None:
            out["standby_tariff_from_scenario_tariff"] = True
        else:
            out["standby_tariff_lkr_per_kwh"] = self.tariff_lkr_per_kwh
        return out


def _checked_shares(values: Sequence[Any], name: str) -> Tuple[float, ...]:
    """Validate yearly shares: finite, in (0, 1] and never increasing."""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(f"{name} must be a list of yearly shares")
    out = tuple(
        _require_finite_scalar(
            v, f"{name}[{i}]", min_value=0.0, max_value=1.0, strict_min=True
        )
        for i, v in enumerate(values)
    )
    if not out:
        raise ValueError(f"{name} must hold at least one year")
    if any(later > earlier for earlier, later in zip(out, out[1:], strict=False)):
        raise ValueError(f"{name} must never increase")
    return out


def capacity_by_year(
    block: Mapping[str, Any], *, contract_years: int
) -> Tuple[float, ...]:
    """Share of the new battery's capacity left at the start of each contract year.

    Args:
        block: The scenario's ``storage_options.technology.battery.capacity_curve`` mapping:
            ``soh_curve`` (one value per year, the first for the new battery) or
            ``profile_path`` (a ``dutchbay.bess_profile.v1`` file, of which only the capacity
            curve is read; efficiency and auxiliary load stay with the scenario's own keys).
        contract_years: Years the curve must cover.

    Returns:
        ``contract_years`` shares, the first 1.0. A curve that starts below 1.0 is restated
        against its own start, because the option's energy is already the usable energy when new.

    Raises:
        ValueError: On anything other than exactly one source, a value outside (0, 1], an
            increase, or a curve shorter than the contract.
    """
    # Imported here, as the other battery modules do: the analytics layer takes only the
    # engine's own profile reader from finance, so a file is validated in one place.
    from finance.bess_revenue import load_bess_profile

    if not isinstance(block, Mapping) or len(block) != 1:
        raise ValueError(
            "battery.capacity_curve: declare exactly one of soh_curve and profile_path"
        )
    if "soh_curve" in block:
        raw = block["soh_curve"]
    elif "profile_path" in block:
        raw = load_bess_profile(block["profile_path"])["soh_curve"]
    else:
        raise ValueError(f"battery.capacity_curve: unknown {sorted(block)}")
    shares = _checked_shares(raw, "battery.capacity_curve")
    if len(shares) < contract_years:
        raise ValueError(
            f"battery.capacity_curve covers {len(shares)} years; the storage contract "
            f"runs {contract_years}"
        )
    return tuple(s / shares[0] for s in shares[:contract_years])


def delivered_share_by_year(delivered_mwh: Sequence[float]) -> Tuple[float, ...]:
    """Each year's delivered energy as a share of the first year's.

    ``delivered_mwh`` comes from one dispatch per year at that year's capacity. The share
    falls faster than the capacity when a reserve is kept, since ageing eats only the energy
    above the reserve. A battery that delivers nothing when new has nothing to scale.

    Raises:
        ValueError: The aged battery can no longer deliver anything.
    """
    first = float(delivered_mwh[0])
    if first <= 0.0:
        return tuple(1.0 for _ in delivered_mwh)
    shares = np.minimum.accumulate(
        np.asarray(delivered_mwh, dtype=np.float64) / first
    )  # a smaller battery never delivers more; this drops rounding noise only
    return _checked_shares([float(s) for s in shares], "delivered energy by year")


def scenario_with_battery(
    scenario: Mapping[str, Any],
    *,
    power_mw: float,
    energy_mwh: float,
    operation: str,
    usd_per_kwh: float,
    om_usd_per_dc_kwh_year: float,
    dc_per_nominal: float,
    round_trip_efficiency: float,
    delivered_mwh: float,
    charged_mwh: float,
    peak_rate: PeakRate,
    wind_rate: PeakRate,
    contract_years: int,
    window_wind_mwh: float = 0.0,
    residual_fade: float = 0.0,
    wind_yield_multiplier: float = 1.0,
    scenario_overrides: Optional[Mapping[str, Any]] = None,
    standby: Optional[StandbyLoad] = None,
    delivered_share: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """The wind scenario carrying one battery, for ``evaluate_with_overrides``.

    Mapping: the wind capacity factor falls by the round-trip loss (charged - delivered), for
    the whole term (after the BESS contract the discharged energy earns the standalone wind
    tariff, PUCSL Table 7 note [2]); ``bess_1`` (``energy_tariff``) is paid the peak rate's
    premium over the wind tariff on the delivered kWh for ``contract_years``. A ``held`` battery
    is never cycled: capex and O&M only. ``window_wind_mwh`` > 0 also pays the premium on the
    turbine's own window exports (the all-window-exports reading).

    ``bess_1`` carries ``availability_factor`` 1.0 (ASSUMPTION: no further availability
    derate, since the delivered energy already comes from the hourly dispatch) and
    ``availability_pct`` 97.0, which the energy-tariff revenue does not read.

    Conservative simplifications, stated rather than modelled: the battery keeps cycling (and
    losing the round trip) after the contract, where an operator would hold it; without
    ``standby``, the standby and auxiliary load (BMS, HVAC, idle converter) is excluded.

    ``standby`` books that electricity as an operating cost in every operating year, held or
    cycled. Its hours must leave out any load the round-trip efficiency already contains.

    ``delivered_share`` is each contract year's delivered energy as a share of the first
    year's (:func:`delivered_share_by_year`); it replaces ``residual_fade``. Only the
    battery's own energy ages: ``window_wind_mwh`` is the turbine's and keeps its full
    premium. The round-trip loss stays at the first year's level, which is conservative.

    Raises:
        ValueError: On an unknown operation, a negative premium or inconsistent energy.
    """
    if operation not in OPERATIONS:
        raise ValueError(f"operation {operation!r} is not one of {OPERATIONS}")
    # #1823: the battery is added to the wind-only case, so a scenario's own headline battery
    # request is dropped first (one already carried into the figures is refused).
    s: Dict[str, Any] = copy.deepcopy(strip_headline_option(scenario))
    for key, value in (scenario_overrides or {}).items():
        _set_dotted(s, key, value)
    wind = s["generation"]["technologies"]["wind"]
    cap_mw = float(wind["capacity_mw"])
    wind["capacity_factor"] = float(wind["capacity_factor"]) * wind_yield_multiplier
    if power_mw <= 0.0:
        s["project"]["capacity_factor"] = wind["capacity_factor"]
        return s
    if operation == "held":
        delivered_mwh = charged_mwh = window_wind_mwh = 0.0
    if delivered_mwh < 0 or charged_mwh < delivered_mwh:
        raise ValueError("delivered energy must be in [0, charged]")
    capex = energy_mwh * 1000.0 * usd_per_kwh
    s["capex"]["usd_total"] = float(s["capex"]["usd_total"]) + capex
    s["capex"]["capex_per_kw_usd"] = s["capex"]["usd_total"] / (cap_mw * 1000.0)
    om = energy_mwh * 1000.0 * dc_per_nominal * om_usd_per_dc_kwh_year
    s["opex"]["currency_split"]["components"].append(
        {"name": "bess_om", "usd_per_year": om, "usd_share": 0.0}
    )
    s["opex"]["usd_per_year"] = float(s["opex"]["usd_per_year"]) + om
    s["opex"]["opex_per_kw_yr_usd"] = s["opex"]["usd_per_year"] / (cap_mw * 1000.0)
    wind["capacity_factor"] -= (charged_mwh - delivered_mwh) / (cap_mw * HOURS_PER_YEAR)
    s["project"]["capacity_factor"] = wind["capacity_factor"]
    premium = PeakRate(
        peak_rate.non_escalable - wind_rate.non_escalable,
        peak_rate.escalable - wind_rate.escalable,
    )
    if premium.total < 0:
        raise ValueError("the peak rate is below the wind tariff")
    if delivered_share is not None and residual_fade:
        raise ValueError(
            "residual_fade and delivered_share both age the battery; give only one"
        )
    paid = delivered_mwh + window_wind_mwh
    cycled = operation == "cycled" and paid > 0
    s["generation"]["technologies"]["bess_1"] = {
        "type": "bess",
        "power_mw": power_mw,
        "energy_mwh": energy_mwh,
        "duration_h": energy_mwh / power_mw,
        "capex_usd": capex,
        "availability_pct": 97.0,
        "revenue": {
            "model": "energy_tariff",
            "tariff_lkr_per_kwh": premium.total if cycled else 0.0,
            "escalable_om_lkr_per_kwh": (
                min(max(premium.escalable, 0.0), premium.total) if cycled else 0.0
            ),
            "cycles_per_year": (
                paid / (energy_mwh * round_trip_efficiency) if cycled else 1.0
            ),
            "round_trip_efficiency": round_trip_efficiency,
            "availability_factor": 1.0,
            "contract_years": contract_years,
            "mdsc_fade_pct_annual": residual_fade,
        },
    }
    bess = s["generation"]["technologies"]["bess_1"]
    if standby is not None:
        bess["standby"] = standby.engine_block()
    if delivered_share is not None and cycled:
        shares = _checked_shares(delivered_share, "delivered_share")
        if len(shares) < contract_years:
            raise ValueError("delivered_share must cover every contract year")
        paid_shares = [(delivered_mwh * f + window_wind_mwh) / paid for f in shares]
        del bess["revenue"]["mdsc_fade_pct_annual"]
        bess["revenue"] |= {
            "soh_model": "tabular_curve",
            "soh_curve": paid_shares,
            # The engine lifts a share below its floor; the curve is the figure to use.
            "mdsc_floor_soh": min(paid_shares),
        }
    return s


def battery_pretax(
    *,
    energy_mwh: float,
    usd_per_kwh: float,
    om_usd_per_dc_kwh_year: float,
    dc_per_nominal: float,
    delivered_mwh: float,
    charged_mwh: float,
    peak_rate: PeakRate,
    wind_rate: PeakRate,
    contract_years: int,
    term_years: int,
    lkr_per_usd: float,
    index_rate: float,
    pre_operation_years: int,
    opex_escalation: float,
    capex_price_factor: float,
    construction_years: int,
    discount_rate: float,
    standby: Optional[StandbyLoad] = None,
    delivered_share: Optional[Sequence[float]] = None,
) -> Dict[str, Optional[float]]:
    """The battery's own pre-tax cash flow (USD): capex at the draw, then margin less O&M.

    Revenue in a contract year is delivered x peak rate - charged x wind tariff, each with its
    escalable part indexed at ``index_rate`` from the tariff base year; after the contract the
    delivered energy earns the wind tariff. No tax, debt or CFADS haircut. ``standby``
    electricity, when given, is paid for in every year. ``delivered_share`` scales the premium
    on the discharged energy in each contract year; the round-trip loss stays at the first
    year's level, as in the engine.

    ``capex_price_factor`` is the engine's own price-year escalation of the capex
    (``capex.price_basis``), so the battery is priced at the same draw as in the engine.
    """
    capex = energy_mwh * 1000.0 * usd_per_kwh * capex_price_factor
    flows = [-capex] + [0.0] * (construction_years - 1)
    for year in range(1, term_years + 1):
        idx = (1.0 + index_rate) ** (pre_operation_years + year - 1)
        wind_lkr = wind_rate.non_escalable + wind_rate.escalable * idx
        peak_lkr = (
            peak_rate.non_escalable + peak_rate.escalable * idx
            if year <= contract_years
            else wind_lkr
        )
        revenue = (
            (delivered_mwh * peak_lkr - charged_mwh * wind_lkr) * 1000.0 / lkr_per_usd
        )
        if delivered_share is not None and year <= contract_years:
            lost_mwh = delivered_mwh * (1.0 - delivered_share[year - 1])
            revenue -= lost_mwh * (peak_lkr - wind_lkr) * 1000.0 / lkr_per_usd
        om = (
            energy_mwh
            * 1000.0
            * dc_per_nominal
            * om_usd_per_dc_kwh_year
            * (1.0 + opex_escalation) ** (pre_operation_years + year - 1)
        )
        standby_usd = 0.0
        if standby is not None:
            rate = standby.rate(wind_rate)
            standby_usd = (
                standby.energy_kwh_per_year
                * (rate.non_escalable + rate.escalable * idx)
                / lkr_per_usd
            )
        flows.append(revenue - om - standby_usd)
    rate_of_return = calculate_irr(flows)
    return {
        "npv_usd": calculate_npv(flows, discount_rate),
        "irr": None if rate_of_return is None else float(rate_of_return),
        "capex_usd_at_draw": capex,
        "year1_net_usd": flows[construction_years],
    }


def down_ramp_firming(rated_mw: float, ramp_mw_per_min: float) -> Dict[str, float]:
    """Worst-case firming of a full drop from rated at an allowed ramp: power and energy."""
    if ramp_mw_per_min <= 0:
        raise ValueError("ramp rate must be positive")
    minutes = rated_mw / ramp_mw_per_min
    return {
        "power_mw": rated_mw,
        "energy_mwh": rated_mw * minutes / 2.0 / 60.0,
        "minutes": minutes,
    }


def _all_in_factor(
    supplier: Mapping[str, Any], all_in_usd_per_kwh_mode: float
) -> float:
    """All-in / CIF: the repository's all-in mode over the offer per usable kWh.

    The offer per usable kWh is the offer per DC kWh over the published (rounded) usable
    fraction (owner decision, 2026-11-15).
    """
    usable = float(supplier["usable_per_dc"])
    return all_in_usd_per_kwh_mode / (float(supplier["offer_usd_per_dc_kwh"]) / usable)


def bottom_up_price(
    supplier: Mapping[str, Any],
    *,
    power_mw: float,
    energy_mwh: float,
    all_in_usd_per_kwh_mode: float,
) -> Dict[str, float]:
    """Price a battery bottom-up from the supplier's lines; CIF and all-in (USD).

    The skid is taken pro rata by power, the EMS once per site, and the DC energy for
    ``energy_mwh`` usable at the offer's DC rate, plus the installation and transport share.
    All-in uses the same factor as :func:`firming_unit_prices`. The flat per-kWh mode prices a
    battery as a slice of a 4-hour product, so it understates the power-related and per-site
    cost of a short-duration unit; this is the comparison.

    Raises:
        ValueError: If the power or the energy is not positive.
    """
    if power_mw <= 0.0 or energy_mwh <= 0.0:
        raise ValueError("bottom-up power and energy must be positive")
    usable = float(supplier["usable_per_dc"])
    soft = 1.0 + float(supplier["install_transport_share"])
    cif = (
        float(supplier["ac_skid_usd"]) * power_mw / float(supplier["ac_skid_mw"])
        + float(supplier["ems_usd"])
        + energy_mwh / usable * 1000.0 * float(supplier["dc_block_usd_per_dc_kwh"])
    ) * soft
    all_in = cif * _all_in_factor(supplier, all_in_usd_per_kwh_mode)
    return {
        "cif_usd": cif,
        "all_in_usd": all_in,
        "all_in_usd_per_kwh": all_in / (energy_mwh * 1000.0),
    }


def firming_unit_prices(
    supplier: Mapping[str, Any],
    *,
    power_mw: float,
    energy_mwh: float,
    all_in_usd_per_kwh_mode: float,
) -> Dict[str, Dict[str, float]]:
    """Price a held firming unit two ways from a supplier offer; CIF, all-in and O&M (USD).

    ``power_heavy_cells_x{k}``: one AC skid (needs ``power_mw`` <= the skid), the EMS, and the
    DC energy for ``energy_mwh`` usable at the offer's DC rate times a power-cell premium ``k``,
    plus the installation and transport share. ``smallest_block``: the supplier's smallest
    block with one skid at the flat offer rate per DC kWh. All-in = CIF x
    ``all_in_usd_per_kwh_mode`` / the offer's CIF per usable kWh, which is the offer per DC
    kWh over the published (rounded) usable fraction. O&M = a generic service share of CIF a
    year (an assumption, not from the offer).

    Raises:
        ValueError: If the power exceeds one skid or an input is not positive.
    """
    skid_mw = float(supplier["ac_skid_mw"])
    if not 0.0 < power_mw <= skid_mw or energy_mwh <= 0.0:
        raise ValueError("firming power must be in (0, one skid] and energy positive")
    usable = float(supplier["usable_per_dc"])
    soft = 1.0 + float(supplier["install_transport_share"])
    factor = _all_in_factor(supplier, all_in_usd_per_kwh_mode)
    service = float(supplier["service_share_of_cif_per_year"])
    dc_kwh = energy_mwh / usable * 1000.0
    out: Dict[str, Dict[str, float]] = {}
    for k in supplier["power_cell_premium"]:
        cif = (
            float(supplier["ac_skid_usd"])
            + float(supplier["ems_usd"])
            + dc_kwh * float(supplier["dc_block_usd_per_dc_kwh"]) * float(k)
        ) * soft
        out[f"power_heavy_cells_x{float(k):g}"] = {
            "power_mw": power_mw,
            "energy_mwh": energy_mwh,
            "cif_usd": cif,
            "all_in_usd": cif * factor,
            "om_usd_per_year": cif * service,
        }
    block_dc = float(supplier["smallest_block_dc_mwh"])
    cif = block_dc * 1000.0 * float(supplier["offer_usd_per_dc_kwh"])
    out["smallest_block"] = {
        "power_mw": power_mw,
        "energy_mwh": block_dc * usable,
        "cif_usd": cif,
        "all_in_usd": cif * factor,
        "om_usd_per_year": cif * service,
    }
    return out


def dispatch_commercial_lp(spec: CommercialBessLpSpec) -> CommercialBessLpResult:
    """Optimize hourly commercial capacity-charge + night-peak dispatch via HiGHS."""
    return solve_commercial_bess_lp(spec)


__all__ = [
    "CommercialBessLpResult",
    "CommercialBessLpSpec",
    "DispatchResult",
    "PUCSL_REVENUE_BASES",
    "PeakRate",
    "REVENUE_BASES",
    "StandbyLoad",
    "battery_pretax",
    "bess_component",
    "bottom_up_price",
    "calibrate_cp",
    "capacity_by_year",
    "delivered_share_by_year",
    "derive_rates",
    "dispatch",
    "dispatch_commercial_lp",
    "down_ramp_firming",
    "firming_unit_prices",
    "generic_power_mw",
    "load_reference_ws50",
    "one_time_adjustment_factor",
    "parameter_digest",
    "scenario_with_battery",
    "solve_commercial_bess_lp",
    "stacked_rate",
    "validate_config",
    "whole_wind_peak_rate",
]
