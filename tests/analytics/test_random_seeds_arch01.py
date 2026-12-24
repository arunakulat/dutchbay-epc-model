"""ARCH-01 (#2697): every sampling run's seed comes from the scenario or from YAML."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from analytics import random_seeds as seeds
from analytics.mc.engine import MonteCarloEngine
from analytics.mc.samplers import generate_lhs_samples
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity import optimizer
from app.reports.cost_storage_section import settings_from_config

ROOT = Path(__file__).resolve().parents[2]
TWO_PROJECTS = [
    "dutchbay_lendercase_2025Q4.yaml",
    "blue_whale_wind_lot5b_2026.yaml",
    "nso250_ltl_unit_base.yaml",
]


def _raw() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        seeds.SEEDS_PATH.read_text(encoding="utf-8")
    )
    return loaded


def test_the_governed_seeds_are_the_former_literals_and_are_labelled() -> None:
    assert seeds.SEEDS == {
        "monte_carlo": 123,
        "scenario_evaluation": 42,
        "command_line": 42,
        "pareto_search": 123,
        "global_sensitivity": 42,
        "wind_aep": 42,
        "capex": 12345,
    }
    for entry in _raw()["seeds"].values():
        assert entry["source"].startswith("ASSUMPTION")


@pytest.mark.parametrize("name", TWO_PROJECTS)
def test_the_engine_uses_the_scenario_seed(name: str) -> None:
    config = dict(load_scenario_config(str(ROOT / "scenarios" / name)))
    declared = config["monte_carlo"]["seed"]
    assert MonteCarloEngine(config)._seed == declared
    moved = {**config, "monte_carlo": {**config["monte_carlo"], "seed": declared + 7}}
    assert MonteCarloEngine(moved)._seed == declared + 7
    assert MonteCarloEngine(moved, seed=5)._seed == 5
    silent = {k: v for k, v in config["monte_carlo"].items() if k != "seed"}
    engine = MonteCarloEngine({**config, "monte_carlo": silent})
    assert engine._seed == seeds.SEEDS["monte_carlo"]


@pytest.mark.parametrize("bad", ["42", 4.2, -1, True])
def test_a_scenario_seed_that_is_not_a_whole_number_is_refused(bad: Any) -> None:
    config = {"monte_carlo": {"seed": bad}}
    with pytest.raises(ValueError, match="monte_carlo.seed must be a whole number"):
        seeds.scenario_seed(config, "monte_carlo")


@pytest.mark.parametrize("name", TWO_PROJECTS)
@pytest.mark.parametrize("block", ["monte_carlo", "Monte_Carlo", "MONTE_CARLO"])
def test_the_seed_is_read_from_the_block_that_the_engine_reads(
    name: str, block: str
) -> None:
    config = dict(load_scenario_config(str(ROOT / "scenarios" / name)))
    config[block] = {**config.pop("monte_carlo"), "seed": 777}
    engine = MonteCarloEngine(config)
    assert engine._seed == 777
    with pytest.raises(ValueError, match="conflicting"):
        seeds.scenario_seed({"monte_carlo": {}, "Monte_Carlo": {"seed": 7}}, "capex")


@pytest.mark.parametrize("bad", ["8", 7.9, -1, True])
def test_a_capex_seed_that_is_not_a_whole_number_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match="capex_mc.seed must be a whole number"):
        settings_from_config({"capex_mc": {"seed": bad}})


def test_the_pareto_search_uses_the_scenario_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    used: list[int] = []

    def plan(grid: Any, *, n_samples: int, seed: int) -> list[Any]:
        used.append(seed)
        return []

    monkeypatch.setattr(optimizer, "build_lhs_plan", plan)
    call: dict[str, Any] = {
        "objectives": [optimizer.ObjectiveSpec("project_irr", "maximize")],
        "grid": [optimizer.ParameterGridSpec("capex", "capex.usd_total", [1.0, 2.0])],
        "plan_kind": "lhs",
    }
    optimizer.run_pareto_search(base_config={"monte_carlo": {"seed": 9}}, **call)
    optimizer.run_pareto_search(base_config={}, **call)
    optimizer.run_pareto_search(base_config={}, seed=4, **call)
    assert used == [9, seeds.SEEDS["pareto_search"], 4]


def test_a_sampler_without_a_seed_draws_what_it_drew_before() -> None:
    bounds = [(0.0, 1.0), (2.0, 3.0)]
    np.testing.assert_array_equal(
        generate_lhs_samples(n_trials=16, bounds=bounds),
        generate_lhs_samples(n_trials=16, bounds=bounds, seed=123),
    )


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda raw: raw.update(schema="other"), "schema must be"),
        (lambda raw: raw["seeds"].pop("capex"), "hold exactly"),
        (lambda raw: raw["seeds"].update(capex=3), "must have a value and a source"),
        (lambda raw: raw["seeds"]["capex"].pop("value"), "capex.value must be a whole"),
        (lambda raw: raw["seeds"]["capex"].update(source=""), "capex.source must name"),
    ],
)
def test_a_faulty_file_is_refused(tmp_path: Path, change: Any, message: str) -> None:
    raw = _raw()
    change(raw)
    path = tmp_path / "seeds.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        seeds.load_seeds(path)
