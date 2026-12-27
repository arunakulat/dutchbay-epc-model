"""pvlib-based solar AEP producer (optional ``[solar]`` extra).

Turns a fixed-tilt PV-system spec + a measured site irradiance level into a bankable
annual energy / capacity factor, mirroring how ``wind_resource.bankable_aep`` turns a
turbine + Weibull resource into a wind AEP. ``pvlib`` is an OPTIONAL dependency, imported
lazily behind :func:`_require_pvlib` (CASPER fail-loud guard) — exactly like ``py-wake``
in the wind producer — so the core finance stack never depends on it.

Design (GWTF / CESSPIT / CCCDIR):

* **Config-first** — every input is a typed :class:`SolarResourceConfig` field; nothing is
  hardcoded. :meth:`SolarResourceConfig.from_scenario` reads a ``resource.solar`` block. The
  array, its losses and the site climate are the project's own, and a run that needs one that
  is not stated is refused. The module temperature coefficient and the inverter efficiency
  have shared defaults in ``config/defaults.yaml``; a run names each one it used (#2697).
* **Reproducible, no network / no TMY files** — a clear-sky year (pvlib Ineichen) is
  scaled to the site's **measured annual GHI** (``annual_ghi_kwh_m2`` — the single
  resource knob, a measurable site property), then Erbs/DISC decomposition →
  Hay-Davies/isotropic transposition → PVWatts DC → PVWatts inverter clip → flat system
  losses. Same config → same number (a fixed reference calendar year, no ``Date.now``).
* **VALIDATE here; OVERWRITE in the adapter** — :func:`validate_declared_solar_cf` compares
  the producer to the config-declared P50 CF and flags drift (mirrors
  ``wind_resource.arco_assessment`` VALIDATE mode); it does not mutate the scenario, leaving
  the declared P50 as the financed driver. To instead make the *modelled* CF the financed
  driver, use the complementary OVERWRITE surface
  :func:`solar_resource.cashflow_adapter.solar_export_to_scenario_patch` (pvlib-free, via a
  frozen export — the photovoltaic analogue of ``wind_resource.cashflow_adapter``).

Capacity-factor convention: CF is reported against the **DC nameplate** (``MWp``), i.e.
``annual_ac_energy / (dc_capacity_mw · 8760)`` — the same basis the
``generation.technologies.solar.capacity_factor`` block uses for a ``capacity_mw`` given in
MWp.

Deep-research audit dispositions (#485), each RE-VERIFIED against this code:

* **SOLAR-4 (degradation) — correct as-is.** The producer emits a deterministic YEAR-1 P50 by
  design; recurring multi-year module degradation (solar 0.4%/yr) is applied by the FINANCE
  layer's per-tech ``degradation_pct`` schedule (``cashflow_v14_production``), and the loss
  chain carries only the one-time ``lid_pct``. Adding a producer degradation curve would
  double-count. The boundary is documented in ``loss_model``/``exceedance``.
* **SOLAR-7 (zenith convention) — correct as-is.** ``pvlib.irradiance.disc`` is documented to
  take the **TRUE** (not refraction-corrected) zenith, which is what it is given
  (``solpos["zenith"]``); the Hay-Davies transposition correctly uses ``apparent_zenith``. The
  mixed convention is pvlib-correct, not an inconsistency.
* **SOLAR-8 (inverter clip) — correct as-is.** ``pvwatts`` is called with
  ``pdc0 = ac_nameplate / inverter_eff_nom`` so the inverter saturates AC at exactly the AC
  nameplate, and ``.clip(upper=ac_nameplate)`` belt-and-suspenders it. At DC 50 MWp / ILR 1.2
  (AC 41.67 MW) the clip DOES engage at tropical midday — it is not "disabled".
* **SOLAR-9 (bifacial) — producer/finance chain is monofacial.**
  The producer and the committed hybrid lender case never admit bifacial: the financed solar
  P50 is the frozen monofacial pvlib yield (0.1685). The solar assessment report
  (``app/reports/solar_assessment.py``) finances the capacity factor its scenario declares;
  since #1784 it applies no bifacial uplift.
* **SOLAR-6 (TMY ingest) + SOLAR-12 (hourly thermal) — IMPLEMENTED (#529, opt-in).** When
  ``tmy_path`` points at a FROZEN hourly TMY (the #469 frozen-vs-live call, resolved to FROZEN
  for reproducibility + a pvlib-free finance stack), the producer uses the TMY's measured
  hourly GHI/DNI/DHI AND its hourly ambient temp / wind for Faiman cell temperature — so the
  clear-sky-shape assumption and the flattened scalar-temp hot-hour losses are both removed.
  Absent ``tmy_path`` the clear-sky path is byte-identical to the prior behaviour. The
  committed hybrid was re-baselined on a frozen PVGIS TMY (solar P50 0.179 -> 0.1685, -5.9%:
  real GHI ~1871 vs the declared 2000 + hot-hour thermal); see CHANGELOG #529.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from solar_resource.exceedance import (
    SolarExceedanceResult,
    SolarUncertaintyBudget,
    exceedance_levels_solar,
    solar_sigmas_from_shared_defaults,
    solar_uncertainty_from_config,
)
from solar_resource.loss_model import compute_net_solar_loss_factor
from solar_resource.soiling_profile import soiling_profile_from_config

logger = logging.getLogger(__name__)

#: Repo root (solar_resource/ -> repo root), for resolving a relative frozen TMY path.
_REPO_ROOT = Path(__file__).resolve().parents[1]

#: Reference (non-leap) calendar year for the clear-sky shape. A fixed constant keeps the
#: producer reproducible (``Date.now`` is unavailable / would break regression pins); it is
#: only a calendar template — the energy is set by ``annual_ghi_kwh_m2``, not by the year.
_REFERENCE_YEAR = 2021  # arch01: fixed non-leap 8760-h calendar template year for pvlib timestamp alignment
_HOURS_PER_YEAR = 8760.0

_DEFAULTS_PATH = _REPO_ROOT / "config" / "defaults.yaml"

#: The plant figures that may come from ``defaults.solar_resource.plant_figures``.
_SHARED_PLANT_FIGURES: Tuple[str, ...] = ("gamma_pdc_per_c", "inverter_eff_nom")

#: ``resource.solar`` keys that are NOT :class:`SolarResourceConfig` physics inputs and are
#: consumed elsewhere, so :meth:`SolarResourceConfig.from_scenario` skips them rather than
#: rejecting them as typos. ``source_quality`` (#743) is graded into the provenance block by
#: ``solar_resource.source_quality``; it is pure metadata and bills off nothing.
#: ``turbine_shading`` (#1518) configures ``solar_resource.turbine_shading``, which estimates a
#: loss the scenario may then carry as ``losses.turbine_shading_pct``; the producer itself
#: never reads it.
_PRODUCER_IGNORED_KEYS: frozenset[str] = frozenset(
    {"source_quality", "turbine_shading"}
)

#: ``resource.solar`` keys that every PV scenario states: the site and its array.
_REQUIRED_KEYS: Tuple[str, ...] = (
    "latitude",
    "longitude",
    "annual_ghi_kwh_m2",
    "dc_capacity_mw",
    "tilt_deg",
    "azimuth_deg",
    "dc_ac_ratio",
)


def _require_pvlib() -> Any:
    """Import pvlib or raise a clear, actionable error (CASPER optional-dep guard)."""
    try:
        import pvlib  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised when the extra is absent
        raise RuntimeError(
            "The solar AEP producer requires pvlib (the [solar] extra). "
            "Install with: pip install -e '.[solar]'  (or: pip install pvlib)."
        ) from exc
    return pvlib


def shared_plant_figures() -> Dict[str, float]:
    """Return the shared module and inverter figures of ``config/defaults.yaml``.

    They belong to no project (#2697): a scenario that states its own never reads them.

    Raises:
        ValueError: The block is absent, lacks a figure, names another one, or holds a value
            that is not a finite number.
    """
    import yaml  # project core dep

    data = yaml.safe_load(_DEFAULTS_PATH.read_text(encoding="utf-8"))
    try:
        block = data["defaults"]["solar_resource"]["plant_figures"]
    except (KeyError, TypeError):
        block = None
    where = f"{_DEFAULTS_PATH.name} defaults.solar_resource.plant_figures"
    if not isinstance(block, Mapping) or set(block) != set(_SHARED_PLANT_FIGURES):
        raise ValueError(f"{where} must state exactly {list(_SHARED_PLANT_FIGURES)}")
    for name, value in block.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"{where}.{name} must be a finite number; got {value!r}")
    return {name: float(block[name]) for name in _SHARED_PLANT_FIGURES}


@dataclass(frozen=True)
class SolarResourceConfig:
    """Typed, config-first inputs for the PV producer.

    Resource:
        latitude, longitude: site coordinates (degrees; +N, +E).
        annual_ghi_kwh_m2: measured annual global horizontal irradiance (kWh/m²/yr) — the
            site resource knob (Puttalam ~2000). The clear-sky year is scaled to this total.
        timezone: IANA tz (e.g. ``"Asia/Colombo"``); altitude_m: site elevation.
    System (fixed-tilt PVWatts):
        dc_capacity_mw: DC nameplate (MWp). tilt_deg / azimuth_deg: array geometry
            (azimuth 180 = equator-facing in the N hemisphere, 0 in the S). dc_ac_ratio:
            DC/AC (ILR). All four are facts of the project, without a default.
        gamma_pdc_per_c: PVWatts power temp-coefficient (1/°C, negative). None = not stated:
            the energy run takes the shared default and says so.
        system_loss_pct: flat soiling/wiring/mismatch/availability derate (% of AC). Ignored
            when ``losses`` is provided. The energy run needs one of the two.
        losses: optional itemised gross->net loss stack (``resource.solar.losses``) that
            REPLACES the flat ``system_loss_pct`` when present (config-first taxonomy).
        uncertainty: optional ``resource.solar.uncertainty`` block (#604) — budget 1-sigma
            overrides plus the ``p50_haircut_pct`` / ``correlation`` / ``life_years``
            exceedance knobs, consumed by ``compute_solar_aep(emit_exceedance=True)``.
        ambient_temp_c, wind_speed_ms: Faiman cell-temperature drivers (annual means of the
            site). The energy run needs both when there is no ``tmy_path``.
        inverter_eff_nom: PVWatts nominal inverter efficiency. None = not stated, as for
            ``gamma_pdc_per_c``.
    """

    latitude: float
    longitude: float
    annual_ghi_kwh_m2: float
    dc_capacity_mw: float
    tilt_deg: float
    azimuth_deg: float
    dc_ac_ratio: float
    timezone: str = "UTC"
    altitude_m: float = 0.0
    gamma_pdc_per_c: Optional[float] = None
    system_loss_pct: Optional[float] = None
    ambient_temp_c: Optional[float] = None
    wind_speed_ms: Optional[float] = None
    inverter_eff_nom: Optional[float] = None
    reference_year: int = _REFERENCE_YEAR
    #: Optional itemised gross->net loss stack (``resource.solar.losses``). When present it
    #: REPLACES the flat ``system_loss_pct`` derate, resolved through the config-first solar
    #: loss taxonomy (solar_resource.loss_model). ``hash=False`` keeps the frozen dataclass
    #: hashable despite the mapping field.
    losses: Optional[Mapping[str, Any]] = field(default=None, hash=False)
    #: SOLAR-6/12 (#529): optional path to a FROZEN hourly TMY CSV (columns ``ghi``, ``dni``,
    #: ``dhi`` in W/m2, ``temp_air`` in degC, ``wind_speed`` in m/s; 8760 hourly rows, UTC
    #: index). When supplied, the producer uses the TMY's measured hourly irradiance AND its
    #: hourly ambient temp / wind for cell temperature (SOLAR-12), instead of the clear-sky
    #: year scaled to ``annual_ghi_kwh_m2`` and the scalar ``ambient_temp_c`` / ``wind_speed_ms``.
    #: Absent (default), the clear-sky path is byte-identical to the prior behaviour. Frozen
    #: (not fetched live) to keep finance pvlib/network-free + reproducible (the #469 ERA5
    #: discipline). Path is resolved relative to the repo root.
    tmy_path: Optional[str] = None
    #: OPTIONAL scenario uncertainty block (``resource.solar.uncertainty``, #604): 1-sigma
    #: budget category overrides plus the ``p50_haircut_pct`` / ``correlation`` /
    #: ``life_years`` exceedance knobs, parsed by
    #: :func:`solar_resource.exceedance.solar_uncertainty_from_config` and consumed by
    #: :func:`compute_solar_aep` when ``emit_exceedance=True``. Validated at construction
    #: (typo'd keys fail loud, CESSPIT). Absent (default), the exceedance defaults are
    #: byte-identical to the pre-wiring behaviour — haircut 0.0; the wind side's no-EYA
    #: haircut policy default (#587) deliberately does NOT port to solar. ``hash=False``
    #: mirrors ``losses`` (a mapping field on a frozen dataclass).
    uncertainty: Optional[Mapping[str, Any]] = field(default=None, hash=False)
    #: OPTIONAL time-varying soiling profile (``resource.solar.soiling_profile``, #743): a
    #: daily accumulation rate + wash cadence (+ optional clean floor / saturation cap),
    #: parsed by :func:`solar_resource.soiling_profile.soiling_profile_from_config`. When
    #: present, its energy-weighted effective soiling percent REPLACES the flat static soiling
    #: in the loss chain (the itemised ``losses['soiling_pct']`` entry, or an added soiling
    #: reduction on the flat ``system_loss_pct`` path). Validated at construction (typo'd keys
    #: fail loud, CESSPIT). Absent (default), the loss chain is byte-identical to the flat
    #: soiling behaviour — the committed hybrid declares no profile. Applying a profile to move
    #: the committed solar CF is a producer-driven re-baseline = USER GATE (same class as #529
    #: SOLAR-6/12). ``hash=False`` mirrors ``losses`` / ``uncertainty``.
    soiling_profile: Optional[Mapping[str, Any]] = field(default=None, hash=False)
    #: The project life that the scenario states (#2697), the averaging window of the
    #: project-life P90. It is a fact of the project, not a ``resource.solar`` key:
    #: :meth:`from_scenario` reads it from the project blocks. An uncertainty block may
    #: name another window. None when the scenario states none.
    project_life_years: Optional[int] = None

    def __post_init__(self) -> None:
        def _require_num(val: Any, name: str) -> float:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"{name} must be a finite numeric value; got {val!r}")
            out = float(val)
            if not math.isfinite(out):
                raise ValueError(f"{name} must be finite; got {val!r}")
            return out

        dc_mw = _require_num(self.dc_capacity_mw, "dc_capacity_mw")
        if dc_mw <= 0.0:
            raise ValueError(f"dc_capacity_mw must be > 0; got {self.dc_capacity_mw}")
        ghi = _require_num(self.annual_ghi_kwh_m2, "annual_ghi_kwh_m2")
        if ghi <= 0.0:
            raise ValueError(
                f"annual_ghi_kwh_m2 must be > 0; got {self.annual_ghi_kwh_m2}"
            )
        lat = _require_num(self.latitude, "latitude")
        if not -90.0 <= lat <= 90.0:
            raise ValueError(f"latitude out of range: {self.latitude}")
        lon = _require_num(self.longitude, "longitude")
        if not -180.0 <= lon <= 180.0:
            raise ValueError(f"longitude out of range: {self.longitude}")
        ilr = _require_num(self.dc_ac_ratio, "dc_ac_ratio")
        if ilr <= 0.0:
            raise ValueError(f"dc_ac_ratio must be > 0; got {self.dc_ac_ratio}")
        _require_num(self.altitude_m, "altitude_m")
        if self.gamma_pdc_per_c is not None:
            _require_num(self.gamma_pdc_per_c, "gamma_pdc_per_c")
        if self.ambient_temp_c is not None:
            _require_num(self.ambient_temp_c, "ambient_temp_c")
        if self.wind_speed_ms is not None:
            ws_val = _require_num(self.wind_speed_ms, "wind_speed_ms")
            if ws_val < 0.0:
                raise ValueError(
                    f"wind_speed_ms must be >= 0; got {self.wind_speed_ms}"
                )
        if self.system_loss_pct is not None:
            loss_pct = _require_num(self.system_loss_pct, "system_loss_pct")
            if not 0.0 <= loss_pct < 100.0:
                raise ValueError(
                    f"system_loss_pct must be in [0, 100); got {self.system_loss_pct}"
                )
        if self.inverter_eff_nom is not None:
            inv_eff = _require_num(self.inverter_eff_nom, "inverter_eff_nom")
            if not 0.0 < inv_eff <= 1.0:
                raise ValueError(
                    f"inverter_eff_nom must be in (0, 1]; got {self.inverter_eff_nom}"
                )
        az = _require_num(self.azimuth_deg, "azimuth_deg")
        if not 0.0 <= az <= 360.0:
            raise ValueError(f"azimuth_deg must be in [0, 360]; got {self.azimuth_deg}")
        tilt = _require_num(self.tilt_deg, "tilt_deg")
        if not 0.0 <= tilt <= 90.0:
            raise ValueError(f"tilt_deg must be in [0, 90]; got {self.tilt_deg}")
        if isinstance(self.reference_year, bool) or not isinstance(
            self.reference_year, int
        ):
            raise ValueError(
                f"reference_year must be an integer; got {self.reference_year!r}"
            )
        if self.project_life_years is not None and (
            isinstance(self.project_life_years, bool)
            or not isinstance(self.project_life_years, int)
            or self.project_life_years < 1
        ):
            raise ValueError(
                f"project_life_years must be an integer >= 1; got {self.project_life_years!r}"
            )
        if self.losses is not None and not isinstance(self.losses, Mapping):
            raise TypeError(
                "losses must be a mapping of *_pct components; got "
                f"{type(self.losses).__name__}"
            )
        if self.uncertainty is not None:
            if not isinstance(self.uncertainty, Mapping):
                raise TypeError(
                    "uncertainty must be a mapping of budget *_pct sigmas plus the "
                    "p50_haircut_pct/correlation/life_years knobs; got "
                    f"{type(self.uncertainty).__name__}"
                )
            # CESSPIT pre-flight: parse the block NOW so a typo'd budget key or a
            # non-numeric knob fails loud at construction, not at the first
            # emit_exceedance consumption (which is opt-in and may never run).
            solar_uncertainty_from_config(self.uncertainty)
        if self.soiling_profile is not None:
            if not isinstance(self.soiling_profile, Mapping):
                raise TypeError(
                    "soiling_profile must be a mapping (accumulation_rate_pct_per_day, "
                    "wash_interval_days, ...); got "
                    f"{type(self.soiling_profile).__name__}"
                )
            # CESSPIT pre-flight: build the profile NOW so a typo'd or out-of-range key
            # fails loud at construction, not at the first compute_solar_aep consumption.
            soiling_profile_from_config(self.soiling_profile)

    @classmethod
    def from_scenario(cls, scenario: Mapping[str, Any]) -> "SolarResourceConfig":
        """Build from a scenario's ``resource.solar`` block (CCCDIR: explicit keys).

        Raises:
            KeyError: if ``resource.solar`` is absent or missing a required field.
        """
        resource = scenario.get("resource")
        block = resource.get("solar") if isinstance(resource, Mapping) else None
        if not isinstance(block, Mapping):
            raise KeyError(
                "Scenario has no resource.solar block for the PV producer "
                f"(needs {', '.join(_REQUIRED_KEYS)})."
            )
        required = _REQUIRED_KEYS
        missing = [k for k in required if block.get(k) is None]
        if missing:
            raise KeyError(f"resource.solar is missing required field(s): {missing}")

        from finance.cashflow_v14_params import stated_project_life

        known = set(cls.__dataclass_fields__) - {"project_life_years"}
        # PROVENANCE-ONLY keys the PRODUCER does not consume: they live in resource.solar
        # for a lender audit trail but are not physics inputs. source_quality (#743) is graded
        # by solar_resource.source_quality into the provenance block, never a billed field, so
        # the producer skips it here rather than rejecting it as a typo.
        block = {k: v for k, v in block.items() if k not in _PRODUCER_IGNORED_KEYS}
        # CESSPIT: reject unknown keys rather than silently dropping them, so a typo'd
        # field (e.g. system_los_pct) fails loud instead of reverting to a default.
        unknown = [k for k in block if k not in known]
        if unknown:
            raise KeyError(
                f"resource.solar has unknown field(s): {sorted(unknown)}; "
                f"valid keys: {sorted(known)}"
            )
        # CESSPIT: a flat derate AND an itemised stack is ambiguous intent — pick one.
        if "losses" in block and "system_loss_pct" in block:
            raise KeyError(
                "resource.solar declares BOTH system_loss_pct and losses, which is "
                "ambiguous; use one — the flat system_loss_pct OR the itemised losses block."
            )
        return cls(**block, project_life_years=stated_project_life(scenario))


@dataclass(frozen=True)
class SolarAEPResult:
    """The producer's output for a PV system."""

    annual_energy_gwh: float
    capacity_factor: float  # against the DC nameplate (MWp)
    specific_yield_kwh_per_kwp: float
    poa_kwh_m2: float  # plane-of-array insolation over the year
    ghi_kwh_m2: float  # the (scaled) site GHI used
    clearsky_scale: float  # clear-sky index applied to hit annual_ghi_kwh_m2
    #: P50/P75/P90 exceedance build-up, populated only when compute_solar_aep is
    #: called with emit_exceedance=True; None otherwise (backward-compatible).
    exceedance: Optional[SolarExceedanceResult] = None
    #: The plant figures that the scenario does not state, so that this energy rests on the
    #: shared defaults of ``config/defaults.yaml`` for them (#2697). Empty when all are its own.
    figures_from_shared_defaults: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SolarCfValidation:
    """VALIDATE outcome: producer CF vs a config-declared P50 CF."""

    declared_cf: float
    modelled_cf: float
    relative_diff: float  # |modelled - declared| / declared
    tolerance: float  # fractional
    within_tolerance: bool
    result: SolarAEPResult = field(repr=False)


#: Hourly TMY columns the producer consumes (SOLAR-6/12). Irradiance W/m2, temp degC, wind m/s.
_TMY_REQUIRED_COLUMNS: tuple[str, ...] = ("ghi", "dni", "dhi", "temp_air", "wind_speed")


def _load_tmy(tmy_path: str) -> Any:
    """Load a frozen hourly TMY CSV into a tz-aware (UTC) DataFrame (SOLAR-6).

    The CSV must carry an hourly timestamp index plus :data:`_TMY_REQUIRED_COLUMNS`. A
    tz-naive index is localised to UTC (PVGIS/NSRDB TMY convention). Resolved relative to the
    repo root when not absolute.

    Raises:
        FileNotFoundError: the path does not exist.
        ValueError: required columns are missing, the row count is not 8760, or values are
            non-finite (CESSPIT — a malformed frozen TMY must fail loud, not skew the P50).
    """
    import numpy as np
    import pandas as pd

    path = Path(tmy_path)
    if not path.is_absolute():
        path = _REPO_ROOT / tmy_path
    if not path.exists():
        raise FileNotFoundError(f"TMY file not found: {path}")
    tmy = pd.read_csv(path, index_col=0, parse_dates=True)
    missing = [c for c in _TMY_REQUIRED_COLUMNS if c not in tmy.columns]
    if missing:
        raise ValueError(
            f"TMY {path.name} is missing required column(s): {missing}; "
            f"need {list(_TMY_REQUIRED_COLUMNS)}"
        )
    tmy = tmy[list(_TMY_REQUIRED_COLUMNS)]
    if len(tmy) != _HOURS_PER_YEAR:
        raise ValueError(
            f"TMY {path.name} has {len(tmy)} rows; expected {_HOURS_PER_YEAR} hourly steps"
        )
    if not np.isfinite(tmy.to_numpy(dtype=float)).all():
        raise ValueError(f"TMY {path.name} contains non-finite values; clean it first")
    if (tmy[["ghi", "dni", "dhi"]].to_numpy(dtype=float) < 0).any():
        raise ValueError(
            f"TMY {path.name} has negative irradiance; clean it first (irradiance >= 0)"
        )
    index = pd.DatetimeIndex(tmy.index)
    if index.tz is None:
        index = index.tz_localize("UTC")
    if not index.is_monotonic_increasing or index.has_duplicates:
        raise ValueError(
            f"TMY {path.name} index must be unique and monotonically increasing (hourly)"
        )
    tmy.index = index
    return tmy


def refuse_unstated_energy_inputs(config: SolarResourceConfig) -> None:
    """Refuse an energy run that lacks a project figure, naming each one (#2697)."""
    missing = []
    if config.system_loss_pct is None and config.losses is None:
        missing.append("system_loss_pct (or an itemised losses block)")
    if config.tmy_path is None:
        missing += [
            f"{name} (or an hourly tmy_path)"
            for name in ("ambient_temp_c", "wind_speed_ms")
            if getattr(config, name) is None
        ]
    if missing:
        raise ValueError(
            "resource.solar does not state "
            + ", ".join(missing)
            + "; the solar energy "
            "needs the project's own figure, and none is assumed"
        )


def module_and_inverter_figures(
    config: SolarResourceConfig,
) -> Tuple[Dict[str, float], Tuple[str, ...]]:
    """Return the module and inverter figures, and the names of those that are shared."""
    stated = {
        name: float(getattr(config, name))
        for name in _SHARED_PLANT_FIGURES
        if getattr(config, name) is not None
    }
    shared = tuple(name for name in _SHARED_PLANT_FIGURES if name not in stated)
    if not shared:
        return stated, shared
    logger.warning(
        "resource.solar does not state %s: the solar energy uses the shared defaults of "
        "config/defaults.yaml, which belong to no project.",
        ", ".join(shared),
    )
    return {**shared_plant_figures(), **stated}, shared


def compute_solar_aep(
    config: SolarResourceConfig,
    *,
    emit_exceedance: bool = False,
    uncertainty_budget: Optional[SolarUncertaintyBudget] = None,
    p50_haircut_pct: Optional[float] = None,
    life_years: Optional[int] = None,
    correlation: Optional[float] = None,
) -> SolarAEPResult:
    """Produce the bankable annual energy / capacity factor for a PV system.

    Pipeline (all pvlib): clear-sky GHI (Ineichen) for a reference year → scale to the
    measured ``annual_ghi_kwh_m2`` → DISC decomposition to DNI → closure DHI → Hay-Davies
    plane-of-array transposition → Faiman cell temperature → PVWatts DC → PVWatts inverter
    (clipped at the AC nameplate) → system-loss derate → annual AC energy. The derate is the
    flat ``system_loss_pct`` by default, or the itemised ``resource.solar.losses`` chain
    (solar_resource.loss_model) when the config carries one.

    The deterministic P50 above is unchanged by the keyword-only arguments, which only add
    an OPTIONAL P50/P75/P90 exceedance build-up on top (mirroring the wind producer). Each
    exceedance knob resolves with the precedence **explicit keyword argument > the config's
    ``resource.solar.uncertainty`` block (#604) > the module default** — ``None`` (the
    keyword default) means "inherit from the config block when declared":

    Args:
        config: The typed PV-system + resource inputs.
        emit_exceedance: When True, populate ``SolarAEPResult.exceedance`` with the
            P50/P75/P90 levels; when False (default) it stays None and the result is
            byte-identical to the prior P50-only contract.
        uncertainty_budget: The 1-sigma PV uncertainty budget; None (default) falls back to
            the config's ``uncertainty`` block sigmas when declared, else the
            shared figures of ``config/defaults.yaml``, and the run says so.
        p50_haircut_pct: Bankability haircut applied to the modelled P50 before the
            exceedance build-up; None (default) falls back to the config block's
            ``p50_haircut_pct``, else 0.0 — the wind side's no-EYA haircut policy default
            (#587) deliberately does NOT port to solar.
        life_years: Averaging window for the project-life P90; None (default) falls back
            to the config block's ``life_years``, else the project life that the
            scenario states. With none of them, no exceedance is computed.
        correlation: Uniform inter-category correlation rho in [0, 1]; None (default) falls
            back to the config block's ``correlation``, else 0.0 (the RSS baseline).

    The exceedance build-up is pure (no pvlib), so it never affects the import contract.

    Raises:
        RuntimeError: if pvlib (the [solar] extra) is not installed.
        ValueError: if the config lacks its losses, or lacks the site's air temperature or
            wind and has no hourly TMY.
    """
    pvlib = _require_pvlib()
    refuse_unstated_energy_inputs(config)
    plant, shared_figures = module_and_inverter_figures(config)
    import numpy as np
    import pandas as pd

    loc = pvlib.location.Location(
        config.latitude,
        config.longitude,
        tz=config.timezone,
        altitude=config.altitude_m,
    )

    if config.tmy_path is not None:
        # SOLAR-6/12: measured hourly TMY irradiance + hourly ambient temp / wind. The TMY
        # sets the resource (annual_ghi_kwh_m2 becomes informational), and Faiman runs on the
        # hourly temp/wind series so hot-hour thermal losses are no longer flattened.
        tmy = _load_tmy(config.tmy_path)
        times = tmy.index
        ghi = tmy["ghi"]
        dni = tmy["dni"]
        dhi = tmy["dhi"]
        temp_air: Any = tmy["temp_air"]
        wind_speed: Any = tmy["wind_speed"]
        ghi_used_kwh_m2 = float(ghi.sum()) / 1000.0
        scale = float("nan")  # not applicable to a measured TMY
        solpos = loc.get_solarposition(times)
    else:
        times = pd.date_range(
            f"{config.reference_year}-01-01 00:00",
            f"{config.reference_year}-12-31 23:00",
            freq="1h",
            tz=config.timezone,
        )
        clearsky = loc.get_clearsky(times, model="ineichen")
        clearsky_ghi_annual_kwh = float(clearsky["ghi"].sum()) / 1000.0
        # Defensive guard: pvlib clear-sky is always positive for a valid site.
        if clearsky_ghi_annual_kwh <= 0:  # pragma: no cover
            raise RuntimeError(
                "Clear-sky GHI computed as non-positive — check site/timezone."
            )
        # Scale the clear-sky shape so its annual GHI equals the measured site total (the
        # clear-sky index). A sunny tropical site lands near ~0.8.
        scale = config.annual_ghi_kwh_m2 / clearsky_ghi_annual_kwh
        ghi = clearsky["ghi"] * scale
        solpos = loc.get_solarposition(times)
        dni = pvlib.irradiance.disc(ghi, solpos["zenith"], times)["dni"]
        cos_zen = np.cos(np.radians(solpos["zenith"]))
        dhi = (ghi - dni * cos_zen).clip(lower=0.0)
        temp_air = config.ambient_temp_c
        wind_speed = config.wind_speed_ms
        ghi_used_kwh_m2 = config.annual_ghi_kwh_m2

    dni_extra = pvlib.irradiance.get_extra_radiation(times)
    poa = pvlib.irradiance.get_total_irradiance(
        surface_tilt=config.tilt_deg,
        surface_azimuth=config.azimuth_deg,
        solar_zenith=solpos["apparent_zenith"],
        solar_azimuth=solpos["azimuth"],
        dni=dni,
        ghi=ghi,
        dhi=dhi,
        dni_extra=dni_extra,
        model="haydavies",  # anisotropic (lender-preferred over the isotropic default)
    )["poa_global"].clip(lower=0.0)

    cell_temp = pvlib.temperature.faiman(poa, temp_air=temp_air, wind_speed=wind_speed)
    pdc0_w = config.dc_capacity_mw * 1.0e6
    dc_power = pvlib.pvsystem.pvwatts_dc(
        poa, cell_temp, pdc0_w, plant["gamma_pdc_per_c"]
    )
    ac_nameplate_w = pdc0_w / config.dc_ac_ratio
    ac_power = pvlib.inverter.pvwatts(
        dc_power,
        pdc0=ac_nameplate_w / plant["inverter_eff_nom"],
        eta_inv_nom=plant["inverter_eff_nom"],
    ).clip(upper=ac_nameplate_w)

    # OPTIONAL time-varying soiling profile (#743). Present only when the scenario declares
    # resource.solar.soiling_profile; None (default) -> the whole block below is skipped and
    # the loss chain is byte-identical to the flat-soiling behaviour.
    effective_soiling_pct: Optional[float] = None
    if config.soiling_profile is not None:
        profile = soiling_profile_from_config(config.soiling_profile)
        assert (
            profile is not None
        )  # non-None config -> non-None profile (mypy narrowing)
        effective_soiling_pct = profile.effective_soiling_pct()

    # Itemised loss chain (config-first) when resource.solar.losses is declared, else the
    # flat system_loss_pct derate (byte-identical to the prior behaviour when absent).
    if config.losses is not None:
        losses = config.losses
        if effective_soiling_pct is not None:
            # Time-varying soiling REPLACES the static soiling_pct entry in the itemised
            # stack (no double-count): the profile's energy-weighted mean is the soiling term.
            losses = {**dict(losses), "soiling_pct": effective_soiling_pct}
        loss_factor = compute_net_solar_loss_factor(losses)
    else:
        assert (
            config.system_loss_pct is not None
        )  # refuse_unstated_energy_inputs (narrowing)
        loss_factor = 1.0 - config.system_loss_pct / 100.0
        if effective_soiling_pct is not None:
            # The flat system_loss_pct has no separable soiling component, so the profile's
            # effective soiling is applied as its OWN multiplicative reduction on top. A
            # scenario opting into a profile on the flat path should therefore net soiling
            # OUT of system_loss_pct to avoid double-counting (documented on the config field).
            loss_factor *= 1.0 - effective_soiling_pct / 100.0
    annual_ac_wh = float(ac_power.sum()) * loss_factor
    annual_energy_gwh = annual_ac_wh / 1.0e9
    capacity_factor = annual_ac_wh / (pdc0_w * _HOURS_PER_YEAR)
    # kWh/kWp = (Wh / 1000) / (MWp * 1000) = Wh / (MWp * 1e6)
    specific_yield = annual_ac_wh / (config.dc_capacity_mw * 1.0e6)
    poa_annual_kwh = float(poa.sum()) / 1000.0

    # Defensive guard: valid PV inputs always yield a finite positive CF.
    if not math.isfinite(capacity_factor) or capacity_factor <= 0:  # pragma: no cover
        raise RuntimeError(
            f"Solar AEP produced a non-positive/NaN capacity factor ({capacity_factor}); "
            "check the resource.solar inputs."
        )

    logger.info(
        "Solar AEP: %.1f GWh, CF %.3f, yield %.0f kWh/kWp (GHI %.0f kWh/m2, scale %.3f, "
        "source %s)",
        annual_energy_gwh,
        capacity_factor,
        specific_yield,
        ghi_used_kwh_m2,
        scale,
        "TMY" if config.tmy_path is not None else "clear-sky",
    )
    exceedance: Optional[SolarExceedanceResult] = None
    if emit_exceedance:
        # Config-first (#604): a scenario-declared resource.solar.uncertainty block
        # supplies the defaults; an explicit keyword argument overrides it
        # (kwarg > config block > module default). With neither, the helper returns the
        # pre-wiring defaults (default budget, haircut 0.0, rho 0.0). The life is the
        # stated one in every case (#2697).
        cfg_budget, cfg_haircut_pct, cfg_correlation, cfg_life_years = (
            solar_uncertainty_from_config(config.uncertainty)
        )
        shared = solar_sigmas_from_shared_defaults(config.uncertainty)
        if uncertainty_budget is None and shared:
            logger.warning(
                "resource.solar.uncertainty does not state %s: the solar P75 and P90 use the "
                "shared defaults of config/defaults.yaml, which belong to no project.",
                ", ".join(shared),
            )
        window = next(
            (
                years
                for years in (life_years, cfg_life_years, config.project_life_years)
                if years is not None
            ),
            None,
        )
        if window is None:
            raise ValueError(
                "the project-life P90 needs the project life, and none is stated: give "
                "project.life_years in the scenario"
            )
        exceedance = exceedance_levels_solar(
            annual_energy_gwh,
            uncertainty_budget if uncertainty_budget is not None else cfg_budget,
            life_years=window,
            p50_haircut_pct=(
                p50_haircut_pct if p50_haircut_pct is not None else cfg_haircut_pct
            ),
            correlation=correlation if correlation is not None else cfg_correlation,
        )

    return SolarAEPResult(
        annual_energy_gwh=annual_energy_gwh,
        capacity_factor=capacity_factor,
        specific_yield_kwh_per_kwp=specific_yield,
        poa_kwh_m2=poa_annual_kwh,
        ghi_kwh_m2=float(ghi.sum()) / 1000.0,
        clearsky_scale=scale,
        exceedance=exceedance,
        figures_from_shared_defaults=shared_figures,
    )


def validate_declared_solar_cf(
    config: SolarResourceConfig,
    declared_cf: float,
    *,
    tolerance_pct: float = 10.0,
) -> SolarCfValidation:
    """VALIDATE a config-declared P50 solar CF against the pvlib producer (no overwrite).

    Computes the producer CF and compares it to ``declared_cf``; drift beyond
    ``tolerance_pct`` is flagged (``within_tolerance=False``) and logged at WARNING — the
    declared P50 is never mutated (mirrors ``wind_resource.arco_assessment`` VALIDATE).

    Raises:
        ValueError: if ``declared_cf`` is non-positive.
        RuntimeError: if pvlib (the [solar] extra) is not installed.
    """
    if declared_cf <= 0:
        raise ValueError(f"declared_cf must be > 0; got {declared_cf}")
    result = compute_solar_aep(config)
    relative = abs(result.capacity_factor - declared_cf) / declared_cf
    tolerance = tolerance_pct / 100.0
    within = relative <= tolerance
    if not within:
        logger.warning(
            "Declared solar CF %.3f differs from the pvlib producer %.3f by %.1f%% "
            "(> %.1f%% tolerance) — review the resource.solar inputs or the declared P50.",
            declared_cf,
            result.capacity_factor,
            relative * 100.0,
            tolerance_pct,
        )
    return SolarCfValidation(
        declared_cf=declared_cf,
        modelled_cf=result.capacity_factor,
        relative_diff=relative,
        tolerance=tolerance,
        within_tolerance=within,
        result=result,
    )


__all__ = [
    "SolarResourceConfig",
    "SolarAEPResult",
    "SolarCfValidation",
    "compute_solar_aep",
    "validate_declared_solar_cf",
    "module_and_inverter_figures",
    "refuse_unstated_energy_inputs",
    "_require_pvlib",
]
