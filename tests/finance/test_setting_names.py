"""A setting written twice outside the cash flow, loan and WACC names is refused (#3061)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.grid.hybrid.frequency_response import _group_tech
from analytics.grid.hybrid.poc_aggregation import (
    _collector_transformer_q_loss_mvar,
    _resource_tech,
)
from analytics.mc.engine import run_monte_carlo_analysis
from finance import setting_names as tables
from finance.cashflow_v14_params import _names_of_one_setting
from finance.setting_names import refuse_settings_written_twice
from finance.wacc_v14 import _BUILD_UP_NAMES, _WACC_INPUT_NAMES

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = ["dutchbay_lendercase_2025Q4.yaml", "india_wind_solar_hybrid_screening.yaml"]


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _refused(config: dict[str, Any], *words: str) -> None:
    with pytest.raises(Exception, match="written twice") as caught:
        evaluate_with_overrides(raw_config=config)
    assert all(word in str(caught.value) for word in words), str(caught.value)


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("second", ["financing", "debt"])
def test_a_second_loan_section_is_refused(project: str, second: str) -> None:
    config = _config(project)
    once = evaluate_with_overrides(raw_config=config)
    config[second] = copy.deepcopy(config["Financing_Terms"])
    assert evaluate_with_overrides(raw_config=config) == once
    config[second]["tenor_years"] = 7
    _refused(config, "Financing_Terms", second)


@pytest.mark.parametrize("project", PROJECTS)
def test_a_second_equity_section_is_refused(project: str) -> None:
    config = _config(project)
    config["equity_distribution"] = {"min_dscr_threshold": 1.2}
    config["equity"] = {"min_dscr_threshold": 1.1}
    _refused(config, "equity_distribution", "equity")


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("second", ["equity_contribution_usd", "initial_equity_usd"])
def test_a_second_equity_amount_is_refused(project: str, second: str) -> None:
    config = _config(project)
    section = config.setdefault("equity_distribution", {})
    section["equity_investment_usd"] = 60e6
    once = evaluate_with_overrides(raw_config=config)
    section[second] = 60e6
    assert evaluate_with_overrides(raw_config=config) == once
    section[second] = 30e6
    _refused(config, "equity_investment_usd", second)


@pytest.mark.parametrize(
    ("first", "second", "values"),
    [
        ("capacity_factor", "capacity_factor_pct", None),
        ("opex_usd_per_year", "opex_usd", (1e6, 2e6)),
        ("opex_usd_per_year", "opex_annual_usd", (1e6, 2e6)),
    ],
)
@pytest.mark.parametrize(
    "project",
    ["india_wind_solar_hybrid_screening.yaml", "blue_whale_hybrid_lot5b_2026.yaml"],
)
def test_a_second_figure_of_a_technology_is_refused(
    project: str, first: str, second: str, values: Any
) -> None:
    config = _config(project)
    name, block = next(
        (name, block)
        for name, block in config["generation"]["technologies"].items()
        if "capacity_factor" in block
    )
    if values is None:
        own = block[first]
        values = (own, 100 * own + 5)
        block[second] = 100 * own
        evaluate_with_overrides(raw_config=config)
    block[first], block[second] = values
    _refused(config, f"generation.technologies.{name}", first, second)


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(
    ("section", "values"),
    [
        ("fx", {"lkr_per_usd": 200.0}),
        ("fx", {"spot_rate": 200.0}),
        ("tax", {"depreciable_capex_lkr": 1e9, "dep_base_lkr": 5e10}),
        ("tax", {"enhanced_capital_allowance_pct": 1.1}),
        ("monte_carlo", {"n_scenarios": 100, "n_trials": 200}),
        ("monte_carlo", {"n_scenarios": 100, "iterations": 200}),
        ("wacc", {"cost_of_debt": 0.08, "base_rate": 0.05, "margin": 0.02}),
    ],
)
def test_a_second_name_that_only_a_side_calculation_reads_is_refused(
    project: str, section: str, values: dict[str, Any]
) -> None:
    config = _config(project)
    for name, value in values.items():
        block = config.setdefault(section, {})
        if isinstance(value, dict):
            block.setdefault(name, {}).update(value)
        else:
            block[name] = value
    _refused(config, section)


@pytest.mark.parametrize("project", PROJECTS)
def test_a_second_length_of_the_construction_time_is_refused(project: str) -> None:
    config = _config(project)
    config["Financing_Terms"]["construction_periods"] = 2
    config["construction_years"] = 2
    evaluate_with_overrides(raw_config=config)
    config["construction_years"] = 4
    _refused(config, "Financing_Terms.construction_periods", "construction_years")


@pytest.mark.parametrize("project", [PROJECTS[0], "blue_whale_wind_lot5b_2026.yaml"])
@pytest.mark.parametrize(
    ("name", "point"),
    [("poc_voltage_kv", "nominal_kv"), ("plant_rating_mva", "plant_rated_mva")],
)
def test_a_second_grid_figure_is_refused(project: str, name: str, point: str) -> None:
    config = _config(project)
    grid = config.setdefault("grid", {})
    grid[name] = 150.0
    grid.setdefault("poc", {})[point] = 150.0
    refuse_settings_written_twice(config)
    grid["poc"][point] = 100.0
    with pytest.raises(ValueError, match=rf"grid\..*{point}.* written twice"):
        refuse_settings_written_twice(config)


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(
    ("second", "value"), [("min", 0.5), ("max", 1.5), ("kind", "normal")]
)
def test_a_second_figure_of_a_simulation_driver_is_refused(
    project: str, second: str, value: Any
) -> None:
    config = _config(project)
    name = "Financing_Terms.tenor_years"
    driver = {"name": name, "distribution": "uniform", "low": 10.0, "high": 12.0}
    config["monte_carlo"] = {"allow_toy_fallback": False, "parameters": [driver]}
    driver[second] = value
    with pytest.raises(Exception, match="driver 1: .* written twice"):
        run_monte_carlo_analysis(base_config=config, n_trials=2, seed=1)
    del driver[second]
    config["monte_carlo"]["params"] = [{**driver, "low": 11.0}]
    with pytest.raises(Exception, match="monte_carlo.params are one setting"):
        run_monte_carlo_analysis(base_config=config, n_trials=2, seed=1)


@pytest.mark.parametrize("project", PROJECTS)
def test_an_override_of_the_equity_amount_replaces_the_other_name(project: str) -> None:
    config = _config(project)
    config.setdefault("equity_distribution", {})["initial_equity_usd"] = 60e6
    moved = evaluate_with_overrides(
        raw_config=config,
        overrides={"equity_distribution.equity_investment_usd": 50e6},
    )
    config["equity_distribution"]["initial_equity_usd"] = 50e6
    assert moved == evaluate_with_overrides(raw_config=config)


def test_a_second_name_in_the_grid_study_is_refused() -> None:
    for read in (_resource_tech, lambda resource: _group_tech(resource, 0)):
        for tech in ("wind", "solar"):
            assert read({"tech": tech, "type": tech}) == tech
            assert read({"type": tech}) == tech
            with pytest.raises(ValueError, match="written twice"):
                read({"tech": tech, "type": "bess"})
    loss = {
        "collector_transformer_q_loss_mvar": 2.0,
        "collector_transformer_q_loss_fraction": 0.1,
    }
    with pytest.raises(ValueError, match="written twice"):
        _collector_transformer_q_loss_mvar(loss, 30.0)


def test_the_tables_hold_each_name_of_the_written_list() -> None:
    """A group that is taken out of a table fails here, whatever the other tests read."""

    def written(groups: Any) -> list[list[str]]:
        return [
            [name if isinstance(name, str) else ".".join(name) for name in group]
            for group in groups
        ]

    listed = yaml.safe_load(
        (Path(__file__).parent / "names_of_one_setting.yaml").read_text("utf-8")
    )
    assert listed == {
        "settings": written(_names_of_one_setting()),
        "checked_only": written(tables.CHECKED_NAMES),
        "wacc": written(_WACC_INPUT_NAMES),
        "wacc_build_up": written(_BUILD_UP_NAMES),
        "sections": written(tables.SECTION_NAMES),
        "technology": written(tables.TECHNOLOGY_NAMES),
        "tax_allowance": written([tables.ALLOWANCE_NAMES]),
        "simulation_drivers": written([tables.DRIVER_LIST_NAMES, *tables.DRIVER_NAMES]),
    }


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(
    ("first", "same", "other"),
    [
        ({"target_gearing": 0.6}, {"gearing_pct": 60}, {"gearing_pct": 30}),
        (
            {"target_gearing": 0.6},
            {"target_gearing_pct": 60},
            {"target_gearing_pct": 30},
        ),
        (
            {"target_gearing": 0.6},
            {"target_debt_to_equity": 1.5},
            {"target_debt_to_equity": 0.4},
        ),
        ({"target_debt_to_equity": 1.5}, {"gearing": 0.6}, {"gearing": 0.3}),
    ],
)
def test_a_second_gearing_of_the_capital_asset_pricing_inputs_is_refused(
    project: str,
    first: dict[str, float],
    same: dict[str, float],
    other: dict[str, float],
) -> None:
    config = _config(project)
    config["wacc"] = {
        "risk_free_rate": 0.045,
        "market_risk_premium": 0.055,
        "asset_beta": 0.6,
        "cost_of_debt": 0.08,
        "tax_rate": 0.3,
        "inflation_rate": 0.02,
        "prudential_spread_bps": 0,
        **first,
    }
    once = evaluate_with_overrides(raw_config=config)["project_npv"]
    (name,) = other
    config["wacc"].update(same)
    assert evaluate_with_overrides(raw_config=config)["project_npv"] == once
    del config["wacc"][name]
    with pytest.raises(Exception, match=f"{name}.* written twice"):
        evaluate_with_overrides(
            raw_config=config, overrides={f"wacc.{name}": other[name]}
        )
    config["wacc"].update(other)
    _refused(config, *first, name)
