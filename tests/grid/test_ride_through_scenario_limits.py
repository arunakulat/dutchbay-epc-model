"""Ride-through limits come from the scenario, else from a labelled placeholder (#2698)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid import ride_through as rt
from analytics.grid.frequency_response import freq_band_from_gridcode

REPO = Path(__file__).resolve().parents[2]
SCENARIOS = sorted(
    path
    for path in (REPO / "scenarios").glob("*.y*ml")
    if "\ngrid:" in path.read_text(encoding="utf-8")
)
DECLARED = {
    "source": "OEM data sheet, revision 3",
    "lvrt_enter_pu": 0.85,
    "hvrt_enter_pu": 1.15,
    "lvrt_k_factor": 2.5,
    "hvrt_k_factor": 1.5,
    "freq_trip_hz": {
        "underfrequency": [[48.0, 600.0], [46.5, 0.2]],
        "overfrequency": [[51.0, 600.0], [52.5, 0.2]],
    },
    "volt_trip_pu": {"overvoltage": [[1.2, 1.0], [1.25, 0.1]]},
}


def test_a_scenario_that_declares_every_limit_is_tested_against_them_all() -> None:
    envelope = rt.envelope_from_grid(
        {"ride_through": DECLARED, "gridcode": {"rc_k_factor": 9.0}}
    )
    assert envelope.lvrt_enter_pu == 0.85
    assert envelope.hvrt_enter_pu == 1.15
    assert (
        envelope.lvrt_k_factor == 2.5
    )  # the plant's own gain wins over the grid code's
    assert envelope.hvrt_k_factor == 1.5
    assert envelope.freq_continuous_hz == (48.0, 51.0)
    assert envelope.freq_trip_hz == (46.5, 52.5)
    assert envelope.ov_trip_pu == 1.25
    assert "OEM data sheet, revision 3" in envelope.source
    assert rt.PLACEHOLDER_LABEL not in envelope.source


def test_a_scenario_that_declares_nothing_gets_the_labelled_placeholder() -> None:
    envelope = rt.envelope_from_grid({})
    assert envelope.lvrt_enter_pu == rt._DEFAULT_LVRT_ENTER_PU
    assert envelope.hvrt_k_factor == rt._DEFAULT_HVRT_K
    assert envelope.source.endswith(rt.PLACEHOLDER_LABEL)


def test_the_result_says_which_limits_are_whose() -> None:
    envelope = rt.envelope_from_grid(
        {
            "ride_through": {"source": "OEM", "lvrt_enter_pu": 0.8},
            "gridcode": {
                "rc_k_factor": 3.0,
                "freq_ride_through": "48-51 Hz continuous",
            },
        }
    )
    assert envelope.lvrt_k_factor == 3.0
    assert envelope.freq_continuous_hz == (48.0, 51.0)
    own, code, placeholder = envelope.source.split("; ")
    assert own == "lvrt_enter_pu from the scenario (OEM)"
    assert code == "rc_k_factor, frequency band from the scenario's grid.gridcode"
    assert placeholder.startswith("hvrt_enter_pu, hvrt_k_factor, frequency trip limits")


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ([], "must be a mapping"),
        ({"lvrt_enter_pu": 0.9}, "source"),
        ({"source": "x", "lvrt_enter": 0.9}, "unknown field"),
        ({"source": "x", "lvrt_enter_pu": "0.9"}, "must be a number"),
        ({"source": "x", "lvrt_enter_pu": True}, "must be a number"),
        ({"source": "x", "hvrt_k_factor": -1.0}, "must be a number"),
        ({"source": "x", "lvrt_enter_pu": 1.2}, "must be below"),
        ({"source": "x", "volt_trip_pu": {"swell": [[1.3, 0.1]]}}, "takes only"),
        ({"source": "x", "volt_trip_pu": {"overvoltage": []}}, "pairs"),
        ({"source": "x", "volt_trip_pu": {"overvoltage": [[1.3]]}}, "pairs"),
        (
            {"source": "x", "freq_trip_hz": {"overfrequency": [[51.5, 1800.0]]}},
            "must give both",
        ),
    ],
)
def test_a_faulty_declaration_is_refused(block: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        rt.envelope_from_grid({"ride_through": block})


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda path: path.stem)
def test_every_committed_grid_block_uses_its_own_grid_code(path: Path) -> None:
    grid = yaml.safe_load(path.read_text(encoding="utf-8"))["grid"]
    envelope = rt.envelope_from_grid(grid)
    assert envelope.lvrt_k_factor == grid["gridcode"]["rc_k_factor"]
    assert freq_band_from_gridcode(grid["gridcode"])[2] == "gridcode.freq_ride_through"
    assert "envision" not in envelope.source.lower()


def test_the_committed_scenarios_cover_two_projects() -> None:
    names = {path.stem.split("_")[0] for path in SCENARIOS}
    assert {"blue", "dutchbay"} <= names


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "other"},
        {"source": " "},
        {"limits": None},
        {"limits": {"lvrt_enter_pu": 0.9}},
    ],
)
def test_a_faulty_placeholder_file_is_refused(
    change: dict[str, Any], tmp_path: Path
) -> None:
    raw = yaml.safe_load(rt.RIDE_THROUGH_PLACEHOLDER_PATH.read_text(encoding="utf-8"))
    path = tmp_path / "placeholder.yaml"
    path.write_text(yaml.safe_dump({**raw, **change}), encoding="utf-8")
    with pytest.raises(ValueError):
        rt.load_placeholder_limits(path)


@pytest.mark.parametrize(
    "text",
    [
        "51.5-47.5Hz continuous",
        "47.5-51.5Hz",
        "45-55Hz for 0.2 s",
        "47.5-52.0Hz for 30 min, 49-51Hz continuous",
        "see the grid code",
    ],
)
def test_text_that_does_not_state_one_continuous_band_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="freq_ride_through"):
        rt.envelope_from_grid({"gridcode": {"freq_ride_through": text}})


@pytest.mark.parametrize("dash", ["-", " - ", "\u2013", "\u2014"])
def test_a_continuous_band_is_read_with_any_dash(dash: str) -> None:
    text = f"47.5{dash}51.5 Hz continuous"
    assert freq_band_from_gridcode({"freq_ride_through": text})[:2] == (47.5, 51.5)


def _trips(low: float, high: float) -> dict[str, Any]:
    return {"underfrequency": [[low, 0.1]], "overfrequency": [[high, 0.1]]}


@pytest.mark.parametrize(
    ("grid", "message"),
    [
        (
            {"ride_through": {"source": "x", "freq_trip_hz": _trips(52.0, 47.0)}},
            "inside its",
        ),
        ({"gridcode": {"freq_ride_through": "51-52Hz continuous"}}, "must hold"),
        ({"gridcode": {"freq_ride_through": "45-55Hz continuous"}}, "inside its"),
        ({"gridcode": {"rc_k_factor": -3}}, "rc_k_factor"),
        ({"gridcode": {"rc_k_factor": "2"}}, "rc_k_factor"),
        (
            {
                "ride_through": {
                    "source": "x",
                    "volt_trip_pu": {"overvoltage": [[1.05, 0.1]]},
                }
            },
            "over-voltage trip",
        ),
        (
            {
                "ride_through": {
                    "source": "x",
                    "volt_trip_pu": {"overvoltage": [[1.3, -1]]},
                }
            },
            "pairs",
        ),
        (
            {
                "ride_through": {
                    "source": "x",
                    "volt_trip_pu": {"undervoltage": [[0.5, 1]]},
                }
            },
            "takes only",
        ),
    ],
)
def test_limits_that_contradict_each_other_are_refused(
    grid: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        rt.envelope_from_grid(grid)


def _own_trips(under: list[list[float]], over: list[list[float]]) -> dict[str, Any]:
    table = {"underfrequency": under, "overfrequency": over}
    return {"source": "relay settings", "freq_trip_hz": table}


def test_the_grid_codes_band_is_kept_beside_the_plants_trip_points() -> None:
    """Points at which the plant trips at once are not where it runs continuously."""
    envelope = rt.envelope_from_grid(
        {
            "ride_through": _own_trips([[47.0, 0.1]], [[52.0, 0.1]]),
            "gridcode": {"freq_ride_through": "47.8-51.2Hz continuous"},
        }
    )
    assert envelope.freq_continuous_hz == (47.8, 51.2)
    assert envelope.freq_trip_hz == (47.0, 52.0)
    assert "frequency band from the scenario's grid.gridcode" in envelope.source


def test_trip_points_alone_leave_the_band_to_the_labelled_placeholder() -> None:
    envelope = rt.envelope_from_grid(
        {"ride_through": _own_trips([[46.0, 0.1]], [[53.0, 0.1]])}
    )
    assert envelope.freq_continuous_hz == rt._DEFAULT_FREQ_HZ
    assert envelope.freq_trip_hz == (46.0, 53.0)
    own, placeholder = envelope.source.split("; ")
    assert own.startswith("freq_trip_hz")
    assert "continuous frequency band" in placeholder


def test_a_slow_trip_inside_the_grid_codes_band_is_refused() -> None:
    table = _own_trips([[48.5, 600.0], [47.0, 0.1]], [[51.5, 600.0], [52.0, 0.1]])
    with pytest.raises(ValueError, match=r"at \[48.5\] Hz, inside"):
        rt.envelope_from_grid(
            {
                "ride_through": table,
                "gridcode": {"freq_ride_through": "47.5-51.5Hz continuous"},
            }
        )


@pytest.mark.parametrize(
    "gridcode",
    [
        {"freq_ride_through": {"continuous_hz": [51.5, 47.5]}},
        {"freq_ride_through": {"band": [47.5, 51.5]}},
        {"freq_continuous_hz": [51, 48]},
    ],
)
def test_a_faulty_band_in_the_grid_code_is_refused(gridcode: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="does not state one continuous band"):
        rt.envelope_from_grid({"gridcode": gridcode})
