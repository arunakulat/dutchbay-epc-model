"""The turbulence and the ranges of the energy sensitivity are inputs (#2697, ARCH-01).

A scenario states its own; ``config/defaults.yaml`` holds the shared ones, and a result names
each shared figure that it used. The figures are checked on two projects.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.scenario_loader import load_scenario_config
from analytics.wind.aep_tornado import RANGE_KEYS, tornado_from_config, tornado_ranges
from app.reports.aep_resource_sensitivity import build_aep_resource_sensitivity
from wind_resource import aep_summary, bankable_aep

REPO = Path(__file__).resolve().parents[2]
PROJECTS = ("kalpitiya_lendercase_160m_fitted", "mullikulam_2x50mw_mannar")
OWN = {
    "wind_bias_pct": 7.5,
    "shear_delta": 0.06,
    "losses_rel_pct": 12.5,
    "wind_data_height_m": 80.0,
}


def _project(name: str) -> Dict[str, Any]:
    return dict(load_scenario_config(str(REPO / "scenarios" / f"{name}.yaml")))


def _with(name: str, ranges: Any) -> Dict[str, Any]:
    cfg = _project(name)
    cfg["resource"] = {**cfg["resource"], "aep_tornado": ranges}
    return cfg


@pytest.mark.parametrize("name", PROJECTS)
def test_a_project_without_ranges_takes_the_shared_ones(name: str) -> None:
    cfg = _project(name)
    shared = bankable_aep.shared_wind_figures("aep_tornado", RANGE_KEYS)
    assert tornado_ranges(cfg["resource"])[1] == shared
    stated = tornado_from_config(_with(name, dict(shared)))
    assert tornado_from_config(cfg).equals(stated)


@pytest.mark.parametrize("name", PROJECTS)
def test_each_range_of_the_project_is_used(name: str) -> None:
    base = tornado_from_config(_project(name)).set_index("driver")["abs_swing_gwh"]
    moved = {
        "wind_bias_pct": "wind_speed_bias",
        "shear_delta": "shear_exponent",
        "losses_rel_pct": "losses",
        "wind_data_height_m": "shear_exponent",
    }
    for key, driver in moved.items():
        cfg = _with(name, {key: OWN[key]})
        shared = tornado_ranges(cfg["resource"])[1]
        assert set(shared) == set(RANGE_KEYS) - {key}
        swing = tornado_from_config(cfg).set_index("driver")["abs_swing_gwh"]
        assert swing[driver] != base[driver]
        others = [d for d in base.index if d != driver]
        assert swing[others].to_dict() == base[others].to_dict()


@pytest.mark.parametrize("name", PROJECTS)
def test_the_report_names_the_shared_ranges_only(name: str) -> None:
    def notes(cfg: Dict[str, Any]) -> str:
        cfg.setdefault("monte_carlo", {})
        cfg["monte_carlo"] = {**cfg["monte_carlo"], "weibull_uncertainty_pct": 5.0}
        block = build_aep_resource_sensitivity(cfg, {}, n_samples=50)
        assert not isinstance(block, str), block
        return " ".join(block.reconciliation)

    text = notes(_project(name))
    assert "mean wind speed, plus and minus 5%" in text
    assert "height of the wind data, 100 m" in text
    text = notes(_with(name, {"wind_bias_pct": 7.5}))
    assert "mean wind speed" not in text and "shear exponent, plus" in text
    assert "Shared defaults" not in notes(_with(name, OWN))


@pytest.mark.parametrize(
    "ranges",
    [
        [],
        {"wind_bias": 5.0},
        {"wind_bias_pct": 0.0},
        {"wind_bias_pct": 100.0},
        {"shear_delta": None},
        {"shear_delta": True},
        {"losses_rel_pct": "20"},
        {"wind_data_height_m": float("inf")},
    ],
)
def test_an_unusable_range_is_refused(ranges: Any) -> None:
    with pytest.raises(ValueError, match="resource.aep_tornado"):
        tornado_ranges({"aep_tornado": ranges})


def test_the_report_says_why_a_faulty_range_stops_it() -> None:
    cfg = _with(PROJECTS[0], {"shear_delta": -1.0})
    block = build_aep_resource_sensitivity(cfg, {})
    assert isinstance(block, str) and "resource.aep_tornado.shear_delta" in block


@pytest.mark.parametrize("ti", [None, 0.10, 0.07])
def test_the_live_wake_names_a_shared_turbulence(
    ti: float | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from analytics.power_curves.oem_parser import parse_power_curve

    used: Dict[str, float] = {}

    def fake(**kwargs: Any) -> Any:
        used["ti"] = kwargs["turbulence_intensity"]
        return type("R", (), {"wake_loss_pct": 6.0, "deficit_model": "m"})()

    monkeypatch.setattr(bankable_aep, "model_wake_loss", fake)
    wake: Dict[str, Any] = {
        "model_live": True,
        "coordinates": {"x_m": [0.0, 0.0], "y_m": [0.0, 900.0]},
        "wind_rose_freq": [1.0, 2.0, 3.0, 4.0],
        "rotor_diameter_m": 170.0,
    }
    if ti is not None:
        wake["turbulence_intensity"] = ti
    _, source = aep_summary._resolve_wake_loss(
        {"wake": wake},
        parse_power_curve("iea_reference_10mw"),
        weibull_a=8.0,
        weibull_k=2.2,
        hub_height_m=120.0,
    )
    assert used["ti"] == (0.10 if ti is None else ti)
    assert ("from shared defaults" in source) is (ti is None)
    assert ("belongs to no project" in caplog.text) is (ti is None)


@pytest.mark.parametrize(
    "block",
    [
        None,
        {},
        {"turbulence_intensity": 0.1, "other": 1.0},
        {"turbulence_intensity": "0.1"},
        {"turbulence_intensity": 0},
        {"turbulence_intensity": 10.0},
    ],
)
def test_a_faulty_settings_file_is_refused(
    block: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "defaults.yaml"
    path.write_text(
        yaml.safe_dump({"defaults": {"wind_resource": {"wake_model": block}}})
    )
    monkeypatch.setattr(bankable_aep, "_DEFAULTS_PATH", path)
    with pytest.raises(ValueError, match="wake_model"):
        bankable_aep.default_turbulence_intensity()
