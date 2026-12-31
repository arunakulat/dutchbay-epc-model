"""The SimSES runner: scenario inputs, duty, energy pairing and version pin.

A stand-in system with known losses and fade replaces SimSES, so the expected figures are
worked by hand and no optional package is needed. One further test runs the pinned SimSES
itself where it is installed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest
import yaml
from omegaconf import OmegaConf

from analytics import storage_simses_runner as runner
from analytics.storage_simses_adapter import (
    AdapterAvailability,
    export_bess_profile_yaml,
    probe_simses_availability,
)
from finance.bess_revenue import load_bess_profile
from scripts import run_simses_profile_v14 as cli

REPO = Path(__file__).resolve().parents[2]
WIND_REL = "scenarios/blue_whale_wind_lot5b_2026.yaml"


def _yaml(rel: str) -> Dict[str, Any]:
    data: Dict[str, Any] = yaml.safe_load((REPO / rel).read_text(encoding="utf-8"))
    return data


def _settings(**changes: Any) -> runner.SimsesRunSettings:
    return runner.SimsesRunSettings(
        **(_yaml("conf/simses_profile.yaml")["settings"] | changes)
    )


def _battery(**changes: Any) -> runner.SimsesBattery:
    values: Dict[str, Any] = {
        "power_mw": 1.0,
        "installed_mwh": 4.0,
        "curve_years": 3,
        "operation": "cycled",
        "discharge_start_hour": 12.0,
        "discharge_hours": 5.0,
    }
    return runner.SimsesBattery(**(values | changes))


class _Stand:
    """A 4 MWh store: 90% efficient charging, lossless discharging, fade per calendar day."""

    def __init__(self, low: float, fade_per_day: float) -> None:
        self.storage = SimpleNamespace(state=SimpleNamespace(soc=low, soh_Q=1.0))
        self.state = SimpleNamespace(power=0.0)
        self.fade, self.seconds = fade_per_day, 0.0
        self.active: List[float] = []

    def step(self, power: float, dt: float) -> None:
        s = self.storage.state
        gain = power * dt / 3.6e9 * (0.9 if power > 0 else 1.0) / 4.0
        room = (0.955 - s.soc) if power > 0 else (0.045 - s.soc)
        share = 1.0 if power == 0 else min(1.0, room / gain)
        s.soc += gain * share
        self.state.power = power * share
        self.seconds += dt
        s.soh_Q = 1.0 - self.fade * self.seconds / 86400.0
        if power:
            self.active.append(dt)


def _builder(fade: float, seen: List[_Stand]) -> Callable[..., _Stand]:
    def build(settings: runner.SimsesRunSettings, _: Any) -> _Stand:
        seen.append(_Stand(settings.soc_window[0], fade))
        return seen[-1]

    return build


@pytest.mark.parametrize(("operation", "events"), [("cycled", 365), ("held", 13)])
def test_energy_and_fade_match_hand_arithmetic(operation: str, events: int) -> None:
    seen: List[_Stand] = []
    battery = _battery(operation=operation)
    _, got = runner.run_simses_profile(
        _settings(), battery, profile_id="t", system_builder=_builder(1e-4, seen)
    )
    assert got is not None
    # 91% of 4 MWh leaves on each discharge; refilling it takes 1/0.9 of that. The first
    # fill and the unfinished last cycle must not show up in the ratio.
    assert got.energy_out_mwh == pytest.approx(events * 3.64, rel=1e-6)
    assert got.raw_ac_rte == pytest.approx(0.9, rel=1e-6)
    # New at the start of year 1, then one and two years of 365 days at 0.01% a day.
    assert got.soh_curve == pytest.approx((1.0, 0.9635, 0.9270))
    assert max(seen[0].active) <= 60.0
    assert seen[0].seconds == pytest.approx(2 * 365 * 86400)


def test_an_empty_first_year_is_refused() -> None:
    with pytest.raises(ValueError, match="no cycle"):
        runner.simulate_duty(
            _Stand(0.045, 0.0),
            _settings(held_test_every_days=400),
            _battery(operation="held"),
        )


def test_battery_comes_from_the_scenario() -> None:
    got = runner.battery_from_scenario(_yaml(WIND_REL), "cycled_0_5_2")
    assert got == _battery(
        power_mw=0.5,
        installed_mwh=2.0 * 1.1,
        curve_years=15,
        discharge_start_hour=12.0,
        discharge_hours=4.0,
    )
    held = runner.battery_from_scenario(_yaml(WIND_REL), "held_0_5_0_5")
    assert runner.duty_for(_settings(), held).cycle_every_days == 30
    assert runner.duty_for(_settings(), got).cycle_every_days == 1


def test_scenario_errors_are_reported() -> None:
    with pytest.raises(ValueError, match="option must be one of"):
        runner.battery_from_scenario(_yaml(WIND_REL), "nope")
    with pytest.raises(ValueError, match="declares no storage_options"):
        runner.battery_from_scenario({}, "nope")
    split = _yaml(WIND_REL)
    split["storage_options"]["tariff"]["priority_window_utc_hours"] = [0, 1, 22, 23]
    with pytest.raises(ValueError, match="unbroken run"):
        runner.battery_from_scenario(split, "cycled_0_5_2")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"cell": "x"}, "cell must be one of"),
        ({"ageing": "x"}, "ageing must be one of"),
        ({"converter": "x"}, "converter must be one of"),
        ({"cell": "samsung_94ah_nmc"}, "was not fitted for"),
        ({"soc_window": [0.9, 0.1]}, "soc_window"),
        ({"unknown": 1}, "Extra inputs"),
    ],
)
def test_bad_settings_are_refused(changes: Dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _settings(**changes)


_NOT_NUMBERS = [float("nan"), float("inf"), float("-inf"), True, "2%", "60"]
_NUMBERS = sorted(
    key
    for key, value in _yaml("conf/simses_profile.yaml")["settings"].items()
    if isinstance(value, (int, float))
)


@pytest.mark.parametrize("bad", _NOT_NUMBERS)
def test_every_number_must_be_a_finite_number(bad: Any) -> None:
    """Each setting and battery size is refused by name, never read as something else."""
    assert len(_NUMBERS) == 12
    for key in _NUMBERS:
        with pytest.raises(ValueError, match=key):
            _settings(**{key: bad})
    with pytest.raises(ValueError, match="soc_window"):
        _settings(soc_window=[0.045, bad])
    for key in ("power_mw", "installed_mwh", "curve_years", "discharge_hours"):
        with pytest.raises(ValueError, match=key):
            _battery(**{key: bad})


def test_command_refuses_references(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "run", lambda raw: pytest.fail("must not run"))
    cfg = OmegaConf.create({"option": "${oc.env:HOME}"})
    with pytest.raises(ValueError, match="references"):
        cli.main.__wrapped__(cfg)


def test_overlapping_windows_and_long_steps_are_refused() -> None:
    with pytest.raises(ValueError, match="charge window must end"):
        runner.duty_for(_settings(charge_hours=11.0), _battery())
    with pytest.raises(ValueError, match="timestep_seconds must be within"):
        runner.run_simses_profile(
            _settings(timestep_seconds=3600.0),
            _battery(),
            profile_id="t",
            system_builder=_builder(0.0, []),
        )


def _pretend(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    monkeypatch.setattr(
        runner,
        "probe_simses_availability",
        lambda: AdapterAvailability(
            tool="simses", available=version is not None, version=version, reason="test"
        ),
    )


def test_missing_and_other_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    _pretend(monkeypatch, None)
    receipt, summary = runner.run_simses_profile(
        _settings(), _battery(), profile_id="t"
    )
    assert not receipt.available and summary is None
    _pretend(monkeypatch, "2.1.1")
    with pytest.raises(ValueError, match="2.1.1 is installed"):
        runner.run_simses_profile(_settings(), _battery(), profile_id="t")


def _cli_args(output: Path) -> Dict[str, Any]:
    return _yaml("conf/simses_profile.yaml") | {
        "scenario": WIND_REL,
        "option": "cycled_0_5_2",
        "output": str(output),
    }


def test_command_writes_only_when_simses_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "profile.yaml"
    _pretend(monkeypatch, None)
    assert cli.run(_cli_args(target))["written"] is None
    assert not target.exists()
    _pretend(monkeypatch, _settings().simses_version)
    monkeypatch.setattr(runner, "build_system", _builder(1e-5, []))
    result = cli.run(_cli_args(target))
    profile = load_bess_profile(target, allow_external=True)
    assert list(profile["soh_curve"]) == pytest.approx(result["soh_curve"])
    assert len(profile["soh_curve"]) == 15
    with pytest.raises(ValueError, match="option=<value> is required"):
        cli.run(_cli_args(target) | {"option": None})


def test_system_is_sized_from_the_battery(monkeypatch: pytest.MonkeyPatch) -> None:
    made: Dict[str, Any] = {}

    def record(name: str, value: Any = None) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            made[name] = (args, kwargs)
            return value or name

        return call

    cell = SimpleNamespace(
        electrical=SimpleNamespace(nominal_capacity=3.0, nominal_voltage=3.2),
        thermal=SimpleNamespace(min_temperature=0.0, max_temperature=60.0),
    )
    monkeypatch.setattr(
        runner,
        "_load",
        lambda target: record(
            target.split(":")[1], cell if target.endswith("SonyLFP") else None
        ),
    )
    assert runner.build_system(_settings(), _battery()) == "Converter"
    # 4 MWh / (416 cells x 9.6 Wh) = 1,001.6 strings.
    assert made["Battery"][0][1] == (416, 1002)
    assert made["Battery"][1]["soc_limits"] == (0.045, 0.955)
    assert made["Converter"][0][1] == pytest.approx(1.0001e6)
    with pytest.raises(ValueError, match="series_cells is too high"):
        runner.build_system(_settings(), _battery(installed_mwh=0.001))
    for too_far in (-0.1, 60.1):
        with pytest.raises(ValueError, match="cell_temperature_c must be within"):
            runner.build_system(_settings(cell_temperature_c=too_far), _battery())


@pytest.mark.skipif(
    probe_simses_availability().version != _settings().simses_version,
    reason="the pinned SimSES is optional and not installed",
)
def test_pinned_simses_run(tmp_path: Path) -> None:
    battery = _battery(power_mw=0.5, installed_mwh=2.2, discharge_hours=4.0)
    _, got = runner.run_simses_profile(_settings(), battery, profile_id="real")
    assert got is not None
    assert got.raw_ac_rte == pytest.approx(0.9352, abs=5e-4)
    assert got.soh_curve == pytest.approx((1.0, 0.9714, 0.9527), abs=5e-4)
    out = export_bess_profile_yaml(got, tmp_path / "p.yaml")
    assert load_bess_profile(out, allow_external=True)["soh_curve"]
