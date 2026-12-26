"""The grid screens' figures are the scenario's own, or named shared ones (ARCH-01, #2697).

The modules held a system frequency of 50 Hz that no scenario could change, so a project on a
60 Hz grid was screened against 50 Hz.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.grid import harmonics, ride_through
from analytics.grid.capabilities.solar import DEFAULT_FAULT_CURRENT_PU
from analytics.grid.frequency_response import (
    DEFAULT_DEADBAND_HZ,
    DEFAULT_DROOP,
    DEFAULT_FREQ_BAND_HZ,
    DEFAULT_RESPONSE_BAND_HZ,
    NOMINAL_FREQ_HZ,
)
from analytics.grid.hybrid import frequency_response as hybrid
from analytics.grid.reactive_screen import DEFAULT_GRID_VOLTAGE_WINDOW_PU
from analytics.grid.screening_defaults import (
    SCREENING_DEFAULTS_PATH,
    load_screening_defaults,
    nominal_frequency_hz,
)

POC = {"nominal_kv": 230.0, "plant_rated_mva": 100.0}
PPC = {
    "groups": [
        {
            "name": "wind",
            "tech": "wind",
            "rated_mw": 100.0,
            "freq_droop_pct": 4.0,
            "output_mw": 80.0,
        }
    ],
    "p_priority_order": ["wind"],
}
#: A project on a 60 Hz grid that states all of its figures, and one on a 50 Hz grid.
SIXTY: Dict[str, Any] = {
    "poc": POC,
    "nominal_frequency_hz": 60.0,
    "droop": 0.05,
    "flicker_coefficient": 3.0,
    "flicker_pst_limit": 0.4,
    "freq_response_sustain_s": 30.0,
    "gridcode": {
        "freq_ride_through": "58.5-61.5Hz continuous",
        "droop_deadband_hz": 0.036,
        "droop_response_band_hz": 0.3,
    },
    "ride_through": {
        "source": "a 60 Hz grid code",
        "freq_trip_hz": {
            "underfrequency": [[58.0, 300.0], [57.0, 0.1]],
            "overfrequency": [[62.0, 300.0], [62.5, 0.1]],
        },
    },
}
FIFTY: Dict[str, Any] = {
    "poc": POC,
    "gridcode": {"freq_ride_through": "47.5-51.5Hz continuous"},
}


def test_the_modules_hold_the_figures_of_the_settings_file() -> None:
    shared = load_screening_defaults()
    assert NOMINAL_FREQ_HZ == shared["nominal_frequency_hz"] == 50.0
    assert DEFAULT_FREQ_BAND_HZ == (47.5, 51.5)
    assert (DEFAULT_DROOP, DEFAULT_DEADBAND_HZ, DEFAULT_RESPONSE_BAND_HZ) == (
        0.04,
        0.15,
        0.2,
    )
    assert harmonics.DEFAULT_FLICKER_PST_LIMIT == 0.35
    assert harmonics.DEFAULT_FLICKER_COEFFICIENT == 4.0
    assert DEFAULT_GRID_VOLTAGE_WINDOW_PU == (0.9, 1.1)
    assert DEFAULT_FAULT_CURRENT_PU == 1.1
    assert hybrid._DEFAULT_SUSTAIN_S == 15.0


@pytest.mark.parametrize(
    "spoil",
    [
        lambda raw: raw.update(schema="other"),
        lambda raw: raw.pop("defaults"),
        lambda raw: raw["defaults"].pop("governor_droop"),
        lambda raw: raw["defaults"].update(other={"value": 1.0}),
        lambda raw: raw["defaults"]["governor_droop"].update(value=0.0),
        lambda raw: raw["defaults"]["governor_droop"].update(value="four"),
        lambda raw: raw["defaults"]["governor_droop"].update(source=" "),
        lambda raw: raw["defaults"]["governor_droop"].pop("scenario_key"),
    ],
    ids=["schema", "none", "missing", "unknown", "zero", "text", "source", "key"],
)
def test_a_faulty_settings_file_is_refused(tmp_path: Path, spoil: Any) -> None:
    raw = yaml.safe_load(SCREENING_DEFAULTS_PATH.read_text(encoding="utf-8"))
    spoil(raw)
    path = tmp_path / "screening_defaults.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError):
        load_screening_defaults(path)


def test_the_system_frequency_is_the_scenarios_own() -> None:
    assert nominal_frequency_hz(SIXTY) == 60.0
    assert nominal_frequency_hz(FIFTY) == nominal_frequency_hz(None) == 50.0


@pytest.mark.parametrize("bad", [0, -50.0, "60", True, float("nan")])
def test_a_faulty_system_frequency_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match="grid.nominal_frequency_hz"):
        nominal_frequency_hz({"nominal_frequency_hz": bad})


def test_the_harmonics_screen_uses_and_names_the_right_figures() -> None:
    own = harmonics.screen_harmonics(SIXTY, scr=5.0)
    # 0.3 Hz beyond the dead band, on 60 Hz and 5% droop, of 100 MVA.
    assert own.freq_response_headroom_mw == pytest.approx(0.3 / 60.0 / 0.05 * 100.0)
    assert own.flicker_pst == pytest.approx(3.0 / 5.0)
    assert own.flicker_pst_limit == 0.4
    assert "ASSUMED" not in own.notes

    shared = harmonics.screen_harmonics(FIFTY, scr=5.0)
    assert shared.freq_response_headroom_mw == pytest.approx(0.2 / 50.0 / 0.04 * 100.0)
    for name in (
        "nominal_frequency_hz = 50",
        "governor_droop = 0.04",
        "droop_deadband_hz = 0.15",
        "droop_response_band_hz = 0.2",
        "flicker_pst_limit = 0.35",
        "flicker_coefficient = 4",
    ):
        assert name in shared.notes


@pytest.mark.parametrize("key", ["droop_deadband_hz", "droop_response_band_hz"])
@pytest.mark.parametrize("bad", [-0.1, "wide", float("inf")])
def test_a_faulty_band_is_refused(key: str, bad: Any) -> None:
    grid = {**FIFTY, "gridcode": {**FIFTY["gridcode"], key: bad}}
    with pytest.raises(ValueError, match=key):
        harmonics.screen_harmonics(grid, scr=5.0)


def test_the_droop_study_uses_and_names_the_right_figures() -> None:
    own = hybrid.run_hybrid_frequency_response(
        {"grid": {**SIXTY, "ppc": PPC, "freq_event_hz": 60.3}}
    )
    assert own.nominal_hz == 60.0
    assert own.deviation_hz == pytest.approx(0.3)
    assert own.total_commanded_mw == pytest.approx(0.3 / 60.0 / 0.04 * 100.0)
    assert (own.band_under_hz, own.band_over_hz) == (58.5, 61.5)
    assert own.band_compliant is True
    assert "ASSUMED" not in own.notes

    shared = hybrid.run_hybrid_frequency_response(
        {"grid": {**FIFTY, "ppc": PPC, "freq_event_hz": 50.3}}
    )
    assert shared.nominal_hz == 50.0
    assert "nominal_frequency_hz = 50" in shared.notes
    assert "frequency_response_sustain_s = 15" in shared.notes


def test_the_ride_through_limits_carry_the_system_frequency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sixty = ride_through.envelope_from_grid(SIXTY)
    assert sixty.nominal_hz == 60.0
    assert sixty.freq_continuous_hz == (58.5, 61.5)
    assert ride_through.envelope_from_grid(FIFTY).nominal_hz == 50.0

    seen: Dict[str, float] = {}

    def _solve(_andes: Any, _spec: Any, *, nominal_hz: float, tf: float) -> Any:
        seen["nominal_hz"] = nominal_hz
        return False, False, 0, None, None, None, None, None, "not solved"

    monkeypatch.setattr(ride_through, "_require_andes", lambda: object())
    monkeypatch.setattr(ride_through, "_solve_case", _solve)
    ride_through.run_ride_through_case("frequency", run_dynamics=True, envelope=sixty)
    assert seen == {"nominal_hz": 60.0}


@pytest.mark.parametrize(
    "grid",
    [
        {"poc": POC, "nominal_frequency_hz": 60.0},
        {"poc": POC, "gridcode": SIXTY["gridcode"]},
    ],
    ids=["60 Hz without its band", "60 Hz band without its frequency"],
)
def test_a_band_that_does_not_hold_the_frequency_is_refused(
    grid: Dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="grid.nominal_frequency_hz"):
        harmonics.screen_harmonics(grid, scr=5.0)
    with pytest.raises(ValueError, match="grid.nominal_frequency_hz"):
        ride_through.envelope_from_grid(grid)
    with pytest.raises(ValueError, match="grid.nominal_frequency_hz"):
        hybrid.run_hybrid_frequency_response(
            {"grid": {**grid, "ppc": PPC}}, deviation_hz=0.2
        )
