"""#2690: a swept field changes the calculation, or is refused with a reason.

The interaction grid used to override ``project.capacity_factor`` alone. A scenario with
``generation.technologies`` and a headline battery then replaced the value from its wind
block, so the grid showed no effect for it. The rule is tested on every committed scenario,
not on one project.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

from analytics.contracts_v14 import ParameterRangeConfig
from analytics.evaluate_scenario import evaluate_with_overrides as evaluate_file
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity.engine import (
    build_one_way_sensitivity_suite,
    coherent_overrides,
    coupled_technology_capacity_factors,
    no_effect_reason,
    run_sensitivity_analysis,
)
from analytics.sensitivity.interaction import build_two_factor_interaction_grid
from analytics.storage_headline import apply_headline_storage_option
from app.reports.interaction_grid_emit import build_interaction_grid_for_scenario

SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "scenarios"
CF = "project.capacity_factor"
TARIFF = "tariff.lkr_per_kwh"


def _authored(path: Path) -> Dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:  # a multi-document example file, not a scenario
        return {}
    return data if isinstance(data, dict) else {}


ALL = {p.stem: _authored(p) for p in sorted(SCENARIOS_DIR.glob("*.yaml"))}
WITH_GRID = [name for name, cfg in ALL.items() if "interaction_grid" in cfg]
PER_TECHNOLOGY = [
    name
    for name, cfg in ALL.items()
    if coupled_technology_capacity_factors(cfg)
    and (cfg.get("project") or {}).get("capacity_factor")
]


def _load(name: str) -> Dict[str, Any]:
    return dict(load_scenario_config(str(SCENARIOS_DIR / f"{name}.yaml")))


def _range(key: str, base: float, pct: float = 10.0) -> ParameterRangeConfig:
    return ParameterRangeConfig(
        variable_name=key, base_value=base, low_pct=-pct, high_pct=pct, label=key
    )


def test_the_scenarios_cover_more_than_one_project() -> None:
    for names in (WITH_GRID, PER_TECHNOLOGY):
        assert len({name.split("_")[0] for name in names}) >= 2


@pytest.mark.parametrize("name", WITH_GRID)
def test_every_declared_grid_moves_on_both_axes(name: str) -> None:
    grid = build_interaction_grid_for_scenario(SCENARIOS_DIR / f"{name}.yaml")
    base = grid.values[0][0]
    # Labels run base, low, high: more output or a higher tariff earns more.
    assert grid.values[1][0] < base < grid.values[2][0]
    assert grid.values[0][1] < base < grid.values[0][2]
    assert grid.max_abs_interaction > 0.0


@pytest.mark.parametrize("name", PER_TECHNOLOGY)
def test_a_coupled_capacity_factor_moves_the_result_and_a_lone_one_is_refused(
    name: str,
) -> None:
    config = _load(name)
    base = evaluate_with_overrides(raw_config=copy.deepcopy(config), overrides={})
    # Half a percent is inside the engine's own 1% check, which alone would let it pass.
    shock = {CF: float(config["project"]["capacity_factor"]) * 0.995}
    moved = evaluate_with_overrides(
        raw_config=copy.deepcopy(config), overrides=coherent_overrides(config, shock)
    )
    assert moved["total_cfads_usd"] < base["total_cfads_usd"]
    with pytest.raises(ValueError, match="override both"):
        evaluate_with_overrides(raw_config=copy.deepcopy(config), overrides=shock)
    with pytest.raises(ValueError, match="override both"):
        evaluate_file(SCENARIOS_DIR / f"{name}.yaml", shock)


def test_an_override_that_changes_nothing_or_has_no_technologies_is_allowed() -> None:
    config = _load(PER_TECHNOLOGY[0])
    same = {CF: config["project"]["capacity_factor"]}
    assert evaluate_with_overrides(raw_config=config, overrides=same)
    single = _load("dutchbay_lendercase_2025Q4")
    before = evaluate_with_overrides(raw_config=single, overrides={})
    after = evaluate_with_overrides(raw_config=single, overrides={CF: 0.3})
    assert after["project_irr"] < before["project_irr"]


@pytest.mark.parametrize("name", WITH_GRID)
def test_a_headline_battery_no_longer_replaces_a_different_project_value(
    name: str,
) -> None:
    config = _load(name)
    apply_headline_storage_option(config)  # the committed scenario agrees
    config["project"] = {**config["project"], "capacity_factor": 0.3}
    with pytest.raises(ValueError, match="project value would have no effect"):
        apply_headline_storage_option(config)


@pytest.mark.parametrize(
    "name", ["blue_whale_wind_lot5b_2026", "nso250_ltl_unit_base", "kalpitiya"]
)
def test_a_field_the_scenario_does_not_use_is_refused_with_the_reason(
    name: str,
) -> None:
    """An unused field is planted in three projects; no figure can move with it."""
    match = next(key for key in ALL if key.startswith(name))
    config = _load(match)
    config["unused"] = {"field": 2.0}
    capex = _range("capex.usd_total", float(config["capex"]["usd_total"]))
    unused = _range("unused.field", 2.0)
    for pair in ((unused, capex), (capex, unused)):
        with pytest.raises(ValueError, match="unused.field moves no figure"):
            build_two_factor_interaction_grid(
                base_config=config,
                param_a=pair[0],
                param_b=pair[1],
                metric_key="min_dscr",
            )
    suite = run_sensitivity_analysis(
        base_config=config, parameters=[capex, unused], metric_keys=["min_dscr"]
    )
    computed, refused = suite.tornado_results
    assert "not_computed" not in computed.metadata
    assert "moves no figure" in refused.metadata["not_computed"]
    assert refused.impact_abs != refused.impact_abs  # NaN, never zero
    assert set(suite.metadata["not_computed_drivers"]) == {"unused.field"}
    one = build_one_way_sensitivity_suite(
        base_config=config, parameter=unused, metric_key="min_dscr"
    )
    assert "moves no figure" in one.tornado_results[0].metadata["not_computed"]


def test_a_percentage_range_around_zero_is_not_shown_as_no_effect() -> None:
    """A battery has no capacity factor: +/-10% of zero is one value, so nothing is tested."""
    config = _load("nso250_ltl_unit_base")
    suite = run_sensitivity_analysis(
        base_config=config, parameters=[_range(CF, 0.0)], metric_keys=["project_npv"]
    )
    reason = suite.tornado_results[0].metadata["not_computed"]
    assert "every swept value" in reason and "absolute low and high" in reason


def test_no_effect_reason_separates_a_flat_metric_from_an_unused_field() -> None:
    base = {"min_dscr": 1.3, "npv": 5.0, "irr": float("nan")}
    values: List[float] = [1.0, 0.9, 1.1]
    same = dict(base)
    assert "moves no figure" in str(no_effect_reason("f", values, base, [same, same]))
    # min_dscr is flat but another figure moves: that zero is a real result.
    assert no_effect_reason("f", values, base, [same, {**base, "npv": 6.0}]) is None
    # A figure that appears or disappears is a change too.
    assert no_effect_reason("f", values, base, [same, {"min_dscr": 1.3}]) is None
    assert "every swept value" in str(no_effect_reason("f", [0.0, 0.0], base, [base]))
