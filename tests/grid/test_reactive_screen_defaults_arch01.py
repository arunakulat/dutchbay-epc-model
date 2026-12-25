"""ARCH-01 (#2697): the impedances the reactive screen assumes come from YAML."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid import reactive_screen as screen


def _raw() -> dict[str, Any]:
    text = screen.REACTIVE_SCREEN_DEFAULTS_PATH.read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def test_the_governed_values_are_the_former_literals_and_are_labelled() -> None:
    assert screen.load_reactive_screen_defaults() == {
        "poc_transformer_r_ohm": 0.0,
        "poc_transformer_x_ohm": 0.5,
        "collector_r_ohm": 0.05,
        "collector_x_ohm": 0.2,
    }
    for entry in _raw()["defaults"].values():
        assert entry["source"].startswith("ASSUMPTION")
        assert entry["scenario_key"].startswith("grid.")


@pytest.mark.parametrize(
    "transformer, collector",
    [
        ({"r_ohm": 0.05, "x_ohm": 1.2}, {"nominal_kv": 33.0, "r_ohm": 0.1, "x_ohm": 0}),
        ({"r_ohm": 0.4, "x_ohm": 7.5}, {"nominal_kv": 20.0, "r_ohm": 0.0, "x_ohm": 3}),
    ],
)
def test_a_project_value_wins_key_by_key(
    transformer: dict[str, Any], collector: dict[str, Any]
) -> None:
    governed = screen.load_reactive_screen_defaults()
    assert screen._series_impedance(None, None) == governed
    assert screen._series_impedance(transformer, collector) == {
        "poc_transformer_r_ohm": transformer["r_ohm"],
        "poc_transformer_x_ohm": transformer["x_ohm"],
        "collector_r_ohm": collector["r_ohm"],
        "collector_x_ohm": collector["x_ohm"],
    }
    partial = screen._series_impedance({"x_ohm": 9.0}, {"nominal_kv": 33.0})
    assert partial == {**governed, "poc_transformer_x_ohm": 9.0}


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda raw: raw.update(schema="other"), "schema must be"),
        (lambda raw: raw["defaults"].pop("collector_x_ohm"), "hold exactly"),
        (lambda raw: raw["defaults"].update(extra={}), "hold exactly"),
        (
            lambda raw: raw["defaults"]["collector_x_ohm"].update(value=-1),
            "collector_x_ohm.value must be a finite number of zero or more",
        ),
        (
            lambda raw: raw["defaults"]["collector_r_ohm"].pop("value"),
            "collector_r_ohm.value must be a finite number of zero or more",
        ),
        (
            lambda raw: raw["defaults"]["collector_r_ohm"].update(source=" "),
            "collector_r_ohm.source must name its source",
        ),
    ],
)
def test_a_faulty_file_is_refused(tmp_path: Path, change: Any, message: str) -> None:
    raw = _raw()
    change(raw)
    path = tmp_path / "defaults.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        screen.load_reactive_screen_defaults(path)


def test_the_network_uses_the_resolved_impedances() -> None:
    pp = pytest.importorskip("pandapower")
    build = {"poc_kv": 132.0, "p_mw": 50.0, "q_mvar_total": 5.0, "grid_v_pu": 1.0}
    net, _, _ = screen._build_network(pp, poc_transformer=None, collector=None, **build)
    assert list(net.line.r_ohm_per_km) == [0.0, 0.05]
    assert list(net.line.x_ohm_per_km) == [0.5, 0.2]
    own, _, _ = screen._build_network(
        pp, poc_transformer={"r_ohm": 0.3, "x_ohm": 4.0}, collector=None, **build
    )
    assert list(own.line.r_ohm_per_km) == [0.3, 0.05]
    assert list(own.line.x_ohm_per_km) == [4.0, 0.2]


_DECLARED: dict[str, Any] = {
    "poc_transformer": {"r_ohm": 0.3, "x_ohm": 4.0},
    "collector_equivalent": {"r_ohm": 0.1, "x_ohm": 0.6},
    "gridcode": {"pf_range": [-0.95, 0.95], "voltage_window_pu": [0.95, 1.05]},
}


def test_the_note_names_each_assumed_input_and_no_declared_one() -> None:
    assert screen.assumed_inputs_note(_DECLARED) == ""
    bare = screen.assumed_inputs_note({})
    for text in (
        "grid.poc_transformer.r_ohm = 0 ohm",
        "grid.poc_transformer.x_ohm = 0.5 ohm",
        "grid.collector_equivalent.r_ohm = 0.05 ohm",
        "grid.collector_equivalent.x_ohm = 0.2 ohm",
        "grid.gridcode.voltage_window_pu = 0.9 to 1.1 pu",
    ):
        assert text in bare
    partial = {**_DECLARED, "collector_equivalent": {"nominal_kv": 33.0, "r_ohm": 0.1}}
    note = screen.assumed_inputs_note(partial)
    assert "grid.collector_equivalent.x_ohm = 0.2 ohm" in note
    assert note.count(" ohm") == 1 and "voltage_window" not in note


@pytest.mark.parametrize("poc_kv, plant_mva", [(132.0, 12.0), (220.0, 165.0)])
def test_the_result_and_the_report_say_what_is_assumed(
    poc_kv: float, plant_mva: float
) -> None:
    pytest.importorskip("pandapower")
    grid = {
        "poc": {"nominal_kv": poc_kv, "plant_rated_mva": plant_mva},
        "gridcode": {"pf_range": [-0.95, 0.95]},
    }
    assumed, _ = screen.screen_reactive_capability(grid, p_steps=2)
    assert "ASSUMED, not declared by the scenario" in assumed.notes
    declared, _ = screen.screen_reactive_capability({**grid, **_DECLARED}, p_steps=2)
    assert "ASSUMED" not in declared.notes
    closed, _ = screen.screen_reactive_capability(grid, p_steps=2, use_pandapower=False)
    assert "ASSUMED" not in closed.notes
    template = Path("app/reports/templates/grid_screening.html.j2")
    root = Path(__file__).resolve().parents[2]
    text = (root / template).read_text(encoding="utf-8")
    assert "{{ m.study.reactive.notes }}" in text
