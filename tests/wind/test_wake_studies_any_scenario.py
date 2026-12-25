"""The three wake scripts run for any scenario that names its study files (#2698).

A synthetic second project, with its own layout, turbine names, notes and wind, goes through
each script's command path. DutchBay's and Blue Whale's committed summaries are reproduced in
their own test files.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any, Dict, Optional

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = {
    "rebaseline_config": "run_wake_rebaseline_v14.py",
    "gap_config": "analyze_wake_gap_v14.py",
    "neighbour_config": "run_neighbour_wake_sensitivity_v14.py",
}
OTHER_PROJECTS = ("dutch", "blue whale", "kalpitiya", "T2", "#1577", "#1589", "#1887")


def _cli(key: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"wake_{key}", REPO_ROOT / "scripts" / SCRIPTS[key]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, content: Any) -> str:
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return str(path)


def _project(
    tmp: Path, *, waker: Optional[str] = "N1", row: bool = True
) -> Dict[str, Any]:
    """A five-turbine project at another place; ``waker`` belongs to somebody else."""
    ids = ("N1", "N2", "N3", "N4", "N5")
    rebaseline: Dict[str, Any] = {
        "work_item": "record 7",
        "frozen_wake_pct": 5.0,
        "waker_proxy_note": "Every machine is the reference machine.",
        "per_turbine_work_item": "record 8",
        "per_turbine_note": "The live and frozen figures come from different models.",
        "output_decimals": 3,
        "turbine": {
            "curve_key": "iea_reference_10mw",
            "rotor_diameter_m": 198,
            "hub_height_m": 119,
        },
        "resource": {
            "weibull_a": 9.0,
            "weibull_k": 2.1,
            "turbulence_intensity": 0.08,
            "deficit_model": "bastankhah",
            "wind_rose_freq": [1, 1, 1, 1, 1, 1, 6, 1],
        },
        "layout": {
            "turbines": [
                {
                    "id": tid,
                    "lat_deg": 6.1 - 0.008 * i,
                    "lon_deg": 81.2,
                    "role": "external_waker" if tid == waker else "counted",
                }
                for i, tid in enumerate(ids)
            ]
        },
    }
    if row:
        rebaseline["synthetic_row"] = {
            "n_turbines": 5,
            "spacing_m": 900.0,
            "external_waker_index": 0,
        }
    layout = _write(tmp / "layout.yaml", {"wake_rebaseline": rebaseline})
    gap = {
        "layout_config": layout,
        "wake_gap": {
            "work_item": "record 9",
            "rotor_diameter_m": [198.0],
            "turbulence_intensity": [0.08],
            "deficit_models": ["bastankhah"],
            "pinned_inputs": [],
        },
    }
    rose = [{"sector": i, "centre_deg": 90.0 * i, "frequency": 0.25} for i in range(4)]
    wind = {"weibull_a_ms": 9.0, "weibull_k": 2.1, "rose": rose}
    (tmp / "wind.json").write_text(json.dumps({"long_term": wind}))
    (tmp / "basis.json").write_text(
        json.dumps({"per_turbine_sensitivity": {"scale_to_basis": 0.5}})
    )
    neighbour = {
        "layout_config": layout,
        "neighbour_wake": {
            "work_item": "record 10",
            "waked_id": "N3",
            "resource_summary": str(tmp / "wind.json"),
            "resource_block": "long_term",
            "label": "A sensitivity.",
            "scaled_note": "A second reading.",
            "uncertainty_note": "ASSUMPTION.",
            "rebaseline_summary": str(tmp / "basis.json"),
            "geometries": {"own": {"rotor_diameter_m": 198.0, "hub_height_m": 119.0}},
            "primary_geometry": "own",
            "turbulence_intensity": [0.08],
            "primary_turbulence_intensity": 0.08,
            "deficit_models": ["bastankhah"],
            "primary_deficit_model": "bastankhah",
            "wake_uncertainty_fraction_of_loss": 0.2,
            "committed_wake_model_pct": 1.5,
            "output_decimals": 3,
        },
    }
    studies = {
        "rebaseline_config": layout,
        "gap_config": _write(tmp / "gap.yaml", gap),
        "neighbour_config": _write(tmp / "neighbour.yaml", neighbour),
    }
    scenario = _write(tmp / "scenario.yaml", {"wake_studies": studies})
    return {"scenario": scenario}


def _run(key: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    pytest.importorskip("py_wake")
    pytest.importorskip("pyproj")
    out: Dict[str, Any] = _cli(key).run_for_scenario(raw)
    assert out["status"] == "completed"
    text = json.dumps(out).lower()
    for foreign in OTHER_PROJECTS:
        assert f'"{foreign.lower()}"' not in text and f" {foreign.lower()} " not in text
    return out


def test_another_project_rebaselines_its_own_wake(tmp_path: Path) -> None:
    out = _run("rebaseline_config", _project(tmp_path))
    real = out["real_layout"]
    everything, counted = real["all_turbines"], real["counted_wakers_standing"]
    assert everything["n_turbines_counted"] == 5
    assert counted["n_turbines_counted"] == 4
    assert out["rebaselined_wake_pct"] == pytest.approx(
        5.0 * counted["wake_loss_pct"] / everything["wake_loss_pct"], abs=5e-4
    )
    # A turbine that stands in the wind wakes the others; without it they lose less.
    assert real["ratio_wakers_removed"] < real["ratio_wakers_standing"]
    assert "over the 4 counted turbines with N1 standing and waking" in out["method"]
    assert "live loss over all 5" in out["method"]
    block = out["per_turbine_sensitivity"]
    assert "with N1 standing and waking" in block["label"]
    assert "come from different models" in block["label"]
    assert (out["work_item"], block["work_item"]) == ("record 7", "record 8")


def test_a_project_without_other_wakers_or_a_row_keeps_its_frozen_value(
    tmp_path: Path,
) -> None:
    out = _run("rebaseline_config", _project(tmp_path, waker=None, row=False))
    assert out["rebaselined_wake_pct"] == 5.0
    assert out["real_layout"]["ratio_wakers_standing"] == pytest.approx(1.0)
    assert "synthetic_row" not in out
    assert set(out["sensitivities_pct"]) == {"wakers_removed_from_flow_real_layout"}
    assert "standing and waking" not in out["method"]


def test_another_project_measures_its_own_gap(tmp_path: Path) -> None:
    raw = _project(tmp_path)
    out = _run("gap_config", raw)
    basis = _run("rebaseline_config", raw)
    assert out["basis_wake_pct"] == basis["rebaselined_wake_pct"]
    # The layout is always pinned, without being listed.
    assert len(out["inputs_sha256"]) == 1
    assert out["label"].startswith(
        "Investigation and disclosed sensitivity only (record 9)."
    )
    assert out["attribution_pp"]["total_frozen_to_live_recorded"] == pytest.approx(
        basis["real_layout"]["all_turbines"]["wake_loss_pct"] - 5.0, abs=1e-3
    )
    assert set(out["per_turbine_live_pct"]) == {"N2", "N3", "N4", "N5"}


def test_a_gap_study_needs_the_row_its_frozen_value_cites(tmp_path: Path) -> None:
    raw = _project(tmp_path, row=False)
    with pytest.raises(ValueError, match="synthetic_row must state the row"):
        _cli("gap_config").run_for_scenario(raw)


def test_another_projects_turbine_is_waked_by_its_neighbours(tmp_path: Path) -> None:
    out = _run("neighbour_config", _project(tmp_path))
    assert out["waked_id"] == "N3"
    assert {n["id"] for n in out["nearest_neighbours_m"][:2]} == {"N2", "N4"}
    # The turbines stand in a north-south line, so only north and south winds lose energy.
    north, east, south, west = out["primary"]["sector_wake_loss_pct"]
    assert min(north, south) > 1.0 > max(east, west)
    assert out["scaled_to_rebaseline_basis"]["wake_loss_pct"] == pytest.approx(
        0.5 * out["primary"]["wake_loss_pct"], abs=1e-3
    )
    committed = out["implied_wake_model_uncertainty_pct"]["committed_wake_model_pct"]
    assert committed == 1.5


@pytest.mark.parametrize("key", sorted(SCRIPTS))
def test_every_scenario_names_its_study_or_is_not_applicable(key: str) -> None:
    cli = _cli(key)
    rebaseline = _cli("rebaseline_config")
    named = {
        path.stem
        for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml"))
        if len(list(yaml.safe_load_all(path.read_text(encoding="utf-8")))) == 1
        and rebaseline.scenario_study(str(path), key)[0] is not None
    }
    expected = {
        "rebaseline_config": {"dutchbay_lendercase_5usc_fixed_lkr"},
        "gap_config": {"dutchbay_lendercase_5usc_fixed_lkr"},
        "neighbour_config": {"blue_whale_hybrid_lot5b_2026"},
    }
    assert named == expected[key]
    label = "scenarios/mullikulam_2x50mw_mannar.yaml"
    assert cli.run_for_scenario({"scenario": label}) == {
        "scenario": label,
        "status": "not_applicable",
        "reason": "the scenario declares no wake_studies block",
    }
    with pytest.raises(ValueError, match="scenario=<path> is required"):
        cli.run_for_scenario({"scenario": None})


def test_a_block_without_this_study_says_so() -> None:
    label = "scenarios/blue_whale_hybrid_lot5b_2026.yaml"
    out = _cli("gap_config").run_for_scenario({"scenario": label})
    assert out["status"] == "not_applicable"
    assert out["reason"] == "the scenario's wake_studies block names no gap_config"


@pytest.mark.parametrize("block", ["conf/a.yaml", [], {"layout": "conf/a.yaml"}])
def test_a_malformed_block_is_refused(tmp_path: Path, block: Any) -> None:
    scenario = _write(tmp_path / "s.yaml", {"wake_studies": block})
    with pytest.raises(ValueError, match="wake_studies accepts only"):
        _cli("rebaseline_config").run_for_scenario({"scenario": scenario})


def test_a_study_must_name_its_layout(tmp_path: Path) -> None:
    study = _write(tmp_path / "gap.yaml", {"wake_gap": {}})
    raw = {
        "scenario": _write(tmp_path / "s.yaml", {"wake_studies": {"gap_config": study}})
    }
    with pytest.raises(ValueError, match="layout_config"):
        _cli("gap_config").run_for_scenario(raw)


def test_a_study_may_stand_in_the_scenario_itself(tmp_path: Path) -> None:
    raw = _project(tmp_path)
    scenario = yaml.safe_load(Path(raw["scenario"]).read_text(encoding="utf-8"))
    named = scenario["wake_studies"]["neighbour_config"]
    study = yaml.safe_load(Path(named).read_text(encoding="utf-8"))
    scenario["wake_studies"]["neighbour_config"] = study
    inline = {"scenario": _write(tmp_path / "inline.yaml", scenario)}
    apart, within = _run("neighbour_config", raw), _run("neighbour_config", inline)
    assert within.pop("config") == within.pop("scenario") == inline["scenario"]
    assert apart.pop("config") == named and apart.pop("scenario") == raw["scenario"]
    assert within == apart
