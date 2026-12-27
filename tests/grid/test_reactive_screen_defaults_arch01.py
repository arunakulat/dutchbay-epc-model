"""ARCH-01 (#2697): the impedances the reactive screen assumes come from YAML."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid import reactive_screen as screen
from analytics.grid.capabilities import wind as wind_cap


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


def test_grid_screening_defaults_match_defaults_yaml() -> None:
    """Shared grid_screening defaults come from config/defaults.yaml with exact legacy values."""
    loaded = screen.load_grid_screening_defaults()
    assert loaded == {
        "p_steps": 5,
        "dfig_qmin_fraction_at_zero_p": 0.10,
    }


@pytest.mark.parametrize("s_rated_mva", [10.0, 159.6])
def test_dfig_zero_p_closed_form_oracle_across_capacities(
    s_rated_mva: float,
) -> None:
    """Independent closed-form oracle at P=0 pu: Q_min = -qmin_zero_p_fraction * S_rated."""
    qmin_zero_p_fraction = screen.load_grid_screening_defaults()[
        "dfig_qmin_fraction_at_zero_p"
    ]
    grid = {
        "rated_mva": s_rated_mva,
        "turbine": {"converter_type": "type3_dfig"},
        "reactive_capability": {"max_q_mvar": s_rated_mva},
        "gridcode": {"pf_range": [-0.95, 0.95]},
    }
    spec = wind_cap.resolve_wind_converter_spec(grid)
    q_avail_zero = wind_cap.q_capability_mvar_at_p(spec, 0.0)
    q_min_zero = -q_avail_zero
    expected_q_min = -qmin_zero_p_fraction * s_rated_mva
    assert q_min_zero == pytest.approx(expected_q_min, rel=1e-12, abs=1e-12)

    result = wind_cap.screen_wind_capability(grid)
    assert result.envelope_points[0].p_mw == pytest.approx(0.0)
    assert -result.envelope_points[0].q_available_mvar == pytest.approx(
        expected_q_min, rel=1e-12, abs=1e-12
    )


def test_responsiveness_to_dfig_qmin_fraction_and_p_steps() -> None:
    """Varying dfig_qmin_fraction_at_zero_p (0.10 -> 0.15) and p_steps (5 -> 9) moves outputs."""
    base_wind_grid: dict[str, Any] = {
        "rated_mva": 159.6,
        "turbine": {"converter_type": "type3_dfig", "pf_range": [-0.95, 0.95]},
        "gridcode": {"pf_range": [-0.95, 0.95]},
    }
    res_default = wind_cap.screen_wind_capability(base_wind_grid)
    assert len(res_default.envelope_points) == 5

    override_wind_grid: dict[str, Any] = {
        **base_wind_grid,
        "reactive_screen": {
            "p_steps": 9,
            "dfig_qmin_fraction_at_zero_p": 0.15,
        },
    }
    res_override = wind_cap.screen_wind_capability(override_wind_grid)
    assert len(res_override.envelope_points) == 9
    q0_default = res_default.envelope_points[0].q_available_mvar
    q0_override = res_override.envelope_points[0].q_available_mvar
    assert q0_override == pytest.approx(q0_default * (0.15 / 0.10), rel=1e-12)

    # Explicit kwargs also take precedence over defaults and scenario overrides.
    res_kwarg = wind_cap.screen_wind_capability(
        override_wind_grid, p_steps=7, dfig_qmin_fraction_at_zero_p=0.20
    )
    assert len(res_kwarg.envelope_points) == 7
    assert res_kwarg.envelope_points[0].q_available_mvar == pytest.approx(
        q0_default * (0.20 / 0.10), rel=1e-12
    )

    # reactive_screen.screen_reactive_capability honors grid.reactive_screen.p_steps.
    rs_grid: dict[str, Any] = {
        "poc": {"nominal_kv": 132.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.95, 0.95]},
        "reactive_screen": {"p_steps": 9},
        "resources": [
            {
                "name": "wind_tight",
                "rated_mva": 100.0,
                "reactive_capability": {"min_q_mvar": -10.0, "max_q_mvar": 10.0},
            }
        ],
    }
    seen_p: list[float] = []
    orig_req = screen._required_mvar_at_p

    def _spy_req(p_mw: float, pf_req: float) -> float:
        seen_p.append(p_mw)
        return orig_req(p_mw, pf_req)

    # Closed-form sweep evaluates exactly p_steps active-power points.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(screen, "_required_mvar_at_p", _spy_req)
        screen.screen_reactive_capability(rs_grid, use_pandapower=False)
        assert len(seen_p) == 9
        seen_p.clear()
        screen.screen_reactive_capability(
            {k: v for k, v in rs_grid.items() if k != "reactive_screen"},
            use_pandapower=False,
        )
        assert len(seen_p) == 5


@pytest.mark.parametrize(
    "mutator, match",
    [
        (lambda raw: raw["defaults"].pop("grid_screening"), "grid_screening"),
        (
            lambda raw: raw["defaults"]["grid_screening"].pop("p_steps"),
            "p_steps",
        ),
        (
            lambda raw: raw["defaults"]["grid_screening"].pop(
                "dfig_qmin_fraction_at_zero_p"
            ),
            "dfig_qmin_fraction_at_zero_p",
        ),
        (
            lambda raw: raw["defaults"]["grid_screening"].update(p_steps=0),
            "positive integer",
        ),
        (
            lambda raw: raw["defaults"]["grid_screening"].update(p_steps=True),
            "positive integer",
        ),
        (
            lambda raw: raw["defaults"]["grid_screening"].update(
                dfig_qmin_fraction_at_zero_p=1.5
            ),
            "finite number in \\[0, 1\\]",
        ),
    ],
)
def test_missing_or_invalid_grid_screening_defaults_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutator: Any,
    match: str,
) -> None:
    """Missing or invalid defaults.grid_screening keys raise ValueError (never silent fallback)."""
    raw = yaml.safe_load(screen._DEFAULTS_PATH.read_text(encoding="utf-8"))
    mutator(raw)
    bad_path = tmp_path / "defaults.yaml"
    bad_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValueError, match=match):
        screen.load_grid_screening_defaults(bad_path)

    monkeypatch.setattr(screen, "_DEFAULTS_PATH", bad_path)
    dfig_grid = {
        "rated_mva": 100.0,
        "turbine": {"converter_type": "type3_dfig", "pf_range": [-0.95, 0.95]},
        "gridcode": {"pf_range": [-0.95, 0.95]},
    }
    with pytest.raises(ValueError):
        wind_cap.screen_wind_capability(dfig_grid)
    with pytest.raises(ValueError):
        wind_cap.q_capability_mvar_at_p(
            wind_cap.WindConverterSpec("type3_dfig", False, 100.0, 30.0), 0.0
        )
    with pytest.raises(ValueError):
        screen.screen_reactive_capability(
            {
                "poc": {"nominal_kv": 132.0, "plant_rated_mva": 100.0},
                "gridcode": {"pf_range": [-0.95, 0.95]},
            },
            use_pandapower=False,
        )


def test_invalid_scenario_overrides_fail_closed() -> None:
    """Malformed scenario overrides under grid.reactive_screen fail loud with ValueError."""
    base = {
        "rated_mva": 100.0,
        "turbine": {"converter_type": "type3_dfig", "pf_range": [-0.95, 0.95]},
        "gridcode": {"pf_range": [-0.95, 0.95]},
    }
    with pytest.raises(ValueError, match="positive integer"):
        wind_cap.screen_wind_capability({**base, "reactive_screen": {"p_steps": True}})
    with pytest.raises(ValueError, match="finite number in \\[0, 1\\]"):
        wind_cap.screen_wind_capability(
            {**base, "reactive_screen": {"dfig_qmin_fraction_at_zero_p": -0.1}}
        )
