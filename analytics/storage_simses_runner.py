"""Run SimSES for a battery that a scenario declares, and return a yearly capacity curve.

:mod:`analytics.storage_simses_adapter` (#2880) checks and exports a SimSES result but leaves
the simulation to a caller-supplied ``runner``. This module is that runner. ``simses`` stays an
optional package: it is imported only when a run starts, and only the version the settings
name is accepted.

Sizes and contract length come from the scenario's ``storage_options`` block; the cell, ageing
law, converter, charging hours and time steps come from the run settings (``conf/simses_profile.yaml``).
The exported file can be named by ``storage_options.technology.battery.capacity_curve``.

The duty is one pattern for every kind of battery: refill in the charge window whenever the
battery is not full, and discharge in the discharge window every ``cycle_every_days`` days. One
day is daily cycling; a long interval is a held battery that is tested now and then.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, model_validator

from analytics.site_analysis_blocks import resolve_site_analysis_block
from analytics.storage_simses_adapter import (
    AdapterAvailability,
    SimsesPhysicsSummary,
    SimsesRunSpec,
    probe_simses_availability,
    run_simses_screening,
)

_SECONDS_PER_HOUR = 3600.0
_HOURS_PER_DAY = 24.0  # arch01: unit conversion
_DAYS_PER_YEAR = 365  # arch01: calendar year of whole days
_J_PER_MWH = 3.6e9  # arch01: unit conversion
_W_PER_MW = 1e6
#: State-of-charge distance treated as "at the limit"; rounding, not physics.
_AT_LIMIT = 1e-9

#: Names a settings file may use, and the SimSES class each one stands for.
CELLS: Dict[str, str] = {
    "sony_lfp": "simses.model.cell.sony_lfp:SonyLFP",
    "samsung_94ah_nmc": "simses.model.cell.samsung94Ah_nmc:Samsung94AhNMC",
}
CONVERTERS: Dict[str, str] = {
    "sungrow_sc1000tl": "simses.model.converter.sungrow:SungrowSC1000TL",
}
#: Ageing law: its calendar class, its cyclic class, and the cells it was fitted for.
AGEING: Dict[str, Tuple[str, str, Tuple[str, ...]]] = {
    "naumann_sony_lfp": (
        "simses.model.degradation.sony_lfp_calendar:SonyLFPCalendarDegradation",
        "simses.model.degradation.sony_lfp_cyclic:SonyLFPCyclicDegradation",
        ("sony_lfp",),
    ),
    "gasper_lfp_gr": (
        "simses.model.degradation.gasper_lfp_gr_calendar:GasperLFPGrCalendar",
        "simses.model.degradation.gasper_lfp_gr_cyclic:GasperLFPGrCyclic",
        ("sony_lfp",),
    ),
    "gasper_nmc_gr_b1": (
        "simses.model.degradation.gasper_nmc_gr_b1_calendar:GasperNMCGrB1Calendar",
        "simses.model.degradation.gasper_nmc_gr_b1_cyclic:GasperNMCGrB1Cyclic",
        ("samsung_94ah_nmc",),
    ),
}


#: Whole or decimal numbers only: no NaN, infinity, true/false or text such as "2%".
_STRICT = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class SimsesDuty(BaseModel):
    """When the battery charges and discharges. Hours are UTC, 0 to 24."""

    model_config = _STRICT

    cycle_every_days: int = Field(ge=1)
    charge_start_hour: float = Field(ge=0.0)
    charge_hours: float = Field(gt=0.0)
    discharge_start_hour: float = Field(ge=0.0)
    discharge_hours: float = Field(gt=0.0)

    @model_validator(mode="after")
    def _windows_follow_each_other(self) -> SimsesDuty:
        charge_end = self.charge_start_hour + self.charge_hours
        discharge_end = self.discharge_start_hour + self.discharge_hours
        if charge_end > self.discharge_start_hour or discharge_end > _HOURS_PER_DAY:
            raise ValueError(
                "duty: the charge window must end before the discharge window starts, "
                "and both must fit in one day"
            )
        return self


class SimsesRunSettings(BaseModel):
    """What the settings file states about a run. Every field is required."""

    model_config = _STRICT

    simses_version: str = Field(min_length=1)
    cell: str
    ageing: str
    converter: str
    series_cells: int = Field(ge=1)
    converter_rating_per_power: float = Field(ge=1.0)
    # YAML gives a list; its two numbers stay strict.
    soc_window: Tuple[float, float] = Field(strict=False)
    cell_temperature_c: float
    timestep_seconds: float = Field(gt=0.0)
    rest_timestep_seconds: float = Field(gt=0.0, le=_SECONDS_PER_HOUR)
    charge_start_hour: float
    charge_hours: float
    held_test_every_days: int = Field(ge=1)
    converter_idle_loss_pct: float
    idle_hours_per_year: float
    hvac_aux_load_kw: float
    aux_hours_per_year: float

    @model_validator(mode="after")
    def _known_and_consistent(self) -> SimsesRunSettings:
        for name, value, known in (
            ("cell", self.cell, CELLS),
            ("ageing", self.ageing, AGEING),
            ("converter", self.converter, CONVERTERS),
        ):
            if value not in known:
                raise ValueError(f"{name} must be one of {sorted(known)}, got {value}")
        if self.cell not in AGEING[self.ageing][2]:
            raise ValueError(f"ageing {self.ageing} was not fitted for {self.cell}")
        low, high = self.soc_window
        if not 0.0 <= low < high <= 1.0:
            raise ValueError("soc_window must satisfy 0 <= low < high <= 1")
        return self


class SimsesBattery(BaseModel):
    """The battery being simulated, as the scenario declares it."""

    model_config = _STRICT

    power_mw: float = Field(gt=0.0)
    installed_mwh: float = Field(gt=0.0)
    curve_years: int = Field(ge=1)
    operation: Literal["held", "cycled"]
    discharge_start_hour: float
    discharge_hours: float


def battery_from_scenario(scenario: Mapping[str, Any], option_id: str) -> SimsesBattery:
    """Read one ``storage_options`` size from a scenario.

    Args:
        scenario: The scenario mapping; must declare ``storage_options``.
        option_id: ``storage_options.sizes.options[].id`` to simulate.

    Returns:
        Its power, installed DC energy, operation, the contract years the curve must cover
        and the tariff's priority window, in which it discharges.

    Raises:
        ValueError: No ``storage_options`` block, no such option, or a priority window that
            is not one unbroken run of hours within a UTC day.
    """
    block = resolve_site_analysis_block(scenario, "storage_options")
    if block is None:
        raise ValueError("the scenario declares no storage_options block")
    options = {str(o["id"]): o for o in block["sizes"]["options"]}
    if option_id not in options:
        raise ValueError(f"option must be one of {sorted(options)}, got {option_id}")
    option = options[option_id]
    battery = block["technology"]["battery"]
    hours = sorted(int(h) for h in block["tariff"]["priority_window_utc_hours"])
    if hours != list(range(hours[0], hours[0] + len(hours))):
        raise ValueError(
            "tariff.priority_window_utc_hours must be one unbroken run of hours"
        )
    return SimsesBattery(
        power_mw=float(option["power_mw"]),
        installed_mwh=float(option["energy_mwh"]) * float(battery["dc_per_nominal"]),
        curve_years=int(block["tariff"]["contract_years"]),
        operation=option["operation"],
        discharge_start_hour=float(hours[0]),
        discharge_hours=float(len(hours)),
    )


def duty_for(settings: SimsesRunSettings, battery: SimsesBattery) -> SimsesDuty:
    """Daily cycling for a cycled battery; a periodic full test for a held one."""
    return SimsesDuty(
        cycle_every_days=(
            1 if battery.operation == "cycled" else settings.held_test_every_days
        ),
        charge_start_hour=settings.charge_start_hour,
        charge_hours=settings.charge_hours,
        discharge_start_hour=battery.discharge_start_hour,
        discharge_hours=battery.discharge_hours,
    )


def _load(target: str) -> Any:
    module, _, name = target.partition(":")
    return getattr(importlib.import_module(module), name)


def build_system(settings: SimsesRunSettings, battery: SimsesBattery) -> Any:
    """Build the SimSES converter and battery, empty and new. Needs ``simses``."""
    cell = _load(CELLS[settings.cell])()
    coldest = float(cell.thermal.min_temperature)
    hottest = float(cell.thermal.max_temperature)
    if not coldest <= settings.cell_temperature_c <= hottest:
        raise ValueError(
            f"cell_temperature_c must be within {settings.cell}'s limits, "
            f"{coldest:g} to {hottest:g}, got {settings.cell_temperature_c:g}"
        )
    cell_wh = float(cell.electrical.nominal_capacity) * float(
        cell.electrical.nominal_voltage
    )
    parallel = round(
        battery.installed_mwh * _W_PER_MW / (settings.series_cells * cell_wh)
    )
    if parallel < 1:
        raise ValueError("series_cells is too high for this battery's energy")
    calendar, cyclic, _ = AGEING[settings.ageing]
    low, high = settings.soc_window
    pack = _load("simses.battery:Battery")(
        cell,
        (settings.series_cells, parallel),
        {"start_soc": low, "start_T": settings.cell_temperature_c},
        soc_limits=(low, high),
        degradation=_load("simses.degradation:DegradationModel")(
            _load(calendar)(), _load(cyclic)(), low
        ),
    )
    return _load("simses.converter:Converter")(
        _load(CONVERTERS[settings.converter])(),
        battery.power_mw * _W_PER_MW * settings.converter_rating_per_power,
        pack,
    )


def simulate_duty(
    system: Any, settings: SimsesRunSettings, battery: SimsesBattery
) -> Dict[str, Any]:
    """Step ``system`` through the duty and measure its capacity and efficiency.

    ``system`` is a SimSES ``Converter``: ``step(power_w, seconds)``, ``state.power`` (AC,
    charging positive) and ``storage.state`` with ``soc`` and ``soh_Q``.

    Returns:
        ``soh_curve``: capacity left at the start of each year, the first 1.0; and the first
        year's AC ``energy_in_mwh`` and ``energy_out_mwh``. Each discharge is paired with the
        refill that follows it, so the first fill and an unfinished last cycle do not distort
        the efficiency; the sums are scaled to every discharge of the year.

    Raises:
        ValueError: The battery completes no cycle in the first year.
    """
    low, high = settings.soc_window
    power_w = battery.power_mw * _W_PER_MW
    duty = duty_for(settings, battery)
    state = system.storage.state

    def rest(seconds: float) -> None:
        while seconds > _AT_LIMIT:
            step = min(settings.rest_timestep_seconds, seconds)
            system.step(0.0, step)
            seconds -= step

    def run(seconds: float, sign: float) -> float:
        """Charge (+1) or discharge (-1) to the limit, then rest. Returns AC MWh."""
        moved_j = 0.0
        while seconds > _AT_LIMIT:
            full = state.soc >= high - _AT_LIMIT
            empty = state.soc <= low + _AT_LIMIT
            if (sign > 0.0 and full) or (sign < 0.0 and empty):
                break
            step = min(settings.timestep_seconds, seconds)
            system.step(sign * power_w, step)
            moved_j += max(sign * float(system.state.power), 0.0) * step
            seconds -= step
        rest(seconds)
        return moved_j / _J_PER_MWH

    charge_end = duty.charge_start_hour + duty.charge_hours
    discharge_end = duty.discharge_start_hour + duty.discharge_hours
    out: List[float] = []
    back_in: List[float] = []
    soh = [1.0]
    # The curve's last entry is the start of the last year, so that year need not run.
    # A one-year curve still needs its first year for the efficiency.
    for year in range(max(battery.curve_years - 1, 1)):
        for day in range(_DAYS_PER_YEAR):
            rest(duty.charge_start_hour * _SECONDS_PER_HOUR)
            charged = run(duty.charge_hours * _SECONDS_PER_HOUR, 1.0)
            if year == 0 and out:
                back_in[-1] += charged
            rest((duty.discharge_start_hour - charge_end) * _SECONDS_PER_HOUR)
            if (year * _DAYS_PER_YEAR + day) % duty.cycle_every_days == 0:
                sold = run(duty.discharge_hours * _SECONDS_PER_HOUR, -1.0)
                if year == 0:
                    out.append(sold)
                    back_in.append(0.0)
            else:
                rest(duty.discharge_hours * _SECONDS_PER_HOUR)
            rest((_HOURS_PER_DAY - discharge_end) * _SECONDS_PER_HOUR)
        soh.append(float(state.soh_Q))
    # The last discharge has no complete refill inside the year; leave it out of the ratio.
    pairs = len(out) - 1
    if pairs < 1 or sum(out[:pairs]) <= 0.0:
        raise ValueError("the duty completes no cycle in the first year")
    scale = len(out) / pairs
    return {
        "timestep_seconds": settings.timestep_seconds,
        "energy_in_mwh": sum(back_in[:pairs]) * scale,
        "energy_out_mwh": sum(out[:pairs]) * scale,
        "soh_curve": soh[: battery.curve_years],
        "simses_version": settings.simses_version,
    }


def run_simses_profile(
    settings: SimsesRunSettings,
    battery: SimsesBattery,
    *,
    profile_id: str,
    system_builder: Optional[Callable[[SimsesRunSettings, SimsesBattery], Any]] = None,
) -> Tuple[AdapterAvailability, Optional[SimsesPhysicsSummary]]:
    """Simulate ``battery`` and return the adapter's checked summary.

    Args:
        settings: Run settings, naming the one SimSES version accepted.
        battery: Size and curve length, from :func:`battery_from_scenario`.
        profile_id: Identifier written into the exported profile.
        system_builder: Replaces :func:`build_system` and the version check; for tests.

    Returns:
        The availability receipt and the summary, which is None when ``simses`` is not
        installed.

    Raises:
        ValueError: Another version is installed, or the result fails the adapter's checks.
    """
    if system_builder is None:
        available = probe_simses_availability()
        if not available.available:
            return available, None
        if available.version != settings.simses_version:
            raise ValueError(
                f"the settings name simses {settings.simses_version}; "
                f"{available.version} is installed"
            )
    build = system_builder or build_system

    def runner(_: SimsesRunSpec) -> Mapping[str, Any]:
        return simulate_duty(build(settings, battery), settings, battery)

    # The adapter replaces the energies and curve below with the runner's.
    spec = SimsesRunSpec(
        profile_id=profile_id,
        rated_power_mw=battery.power_mw,
        installed_energy_mwh=battery.installed_mwh,
        timestep_seconds=settings.timestep_seconds,
        energy_in_mwh=battery.installed_mwh,
        energy_out_mwh=battery.installed_mwh,
        soh_curve=(1.0,),
        converter_idle_loss_pct=settings.converter_idle_loss_pct,
        idle_hours_per_year=settings.idle_hours_per_year,
        hvac_aux_load_kw=settings.hvac_aux_load_kw,
        aux_hours_per_year=settings.aux_hours_per_year,
        cycles_per_day=1.0 / duty_for(settings, battery).cycle_every_days,
        ambient_temp_c=settings.cell_temperature_c,
        simses_version=settings.simses_version,
    )
    return run_simses_screening(spec, runner=runner)


__all__ = [
    "AGEING",
    "CELLS",
    "CONVERTERS",
    "SimsesBattery",
    "SimsesDuty",
    "SimsesRunSettings",
    "battery_from_scenario",
    "build_system",
    "duty_for",
    "run_simses_profile",
    "simulate_duty",
]
