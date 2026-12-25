"""A wind job changes the wind plant that the calculation reads, in every scenario (#2698).

The scenarios are found by what they contain, not named, so a new one is covered too.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.aep_reconciliation import with_study_figures
from analytics.scenario_loader import load_scenario_config
from app.services.pipeline_service import run_finance_case, run_integrated_case
from finance.tech_types import is_storage_type
from wind_resource.cashflow_adapter import wind_export_to_scenario_patch

REPO_ROOT = Path(__file__).resolve().parents[2]


def _generating(scenario: dict[str, Any]) -> dict[str, dict[str, Any]]:
    technologies = (scenario.get("generation") or {}).get("technologies") or {}
    return {
        name: block
        for name, block in technologies.items()
        if not is_storage_type(block.get("type")) and "capacity_factor" in block
    }


def _with_technologies() -> dict[str, dict[str, Any]]:
    found = {}
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:  # a file of several documents is not one scenario
            continue
        if not isinstance(raw, dict):
            continue
        raw = with_study_figures(raw)
        if _generating(raw):
            found[path.name] = raw
    return found


SCENARIOS = _with_technologies()
WITH_WIND = sorted(n for n, raw in SCENARIOS.items() if "wind" in _generating(raw))
WITHOUT_WIND = sorted(set(SCENARIOS) - set(WITH_WIND))


def _scenario(name: str) -> dict[str, Any]:
    scenario = dict(load_scenario_config(str(REPO_ROOT / "scenarios" / name)))
    scenario["run"] = {**(scenario.get("run") or {}), "mode": "screening"}
    return scenario


def _export(capacity_mw: float, capacity_factor: float) -> dict[str, Any]:
    return {
        "scenario": "P75",
        "annual_generation_mwh": capacity_mw * capacity_factor * 8760.0,
        "capacity_factor_percent": capacity_factor * 100.0,
        "revenue_annual_usd": 1.0,
        "revenue_cumulative_usd": 20.0,
        "project_capacity_mw": capacity_mw,
        "num_turbines": 1,
        "rated_capacity_per_turbine_kw": capacity_mw * 1000.0,
        "ppa_years": 20,
        "tariff_lkr_per_kwh": 20.0,
        "exchange_rate_lkr_usd": 300.0,
    }


def _first_year_kwh(result: dict[str, Any]) -> float:
    return max(float(row.get("net_kwh") or 0.0) for row in result["annual_rows"][:4])


def test_the_scenarios_cover_plain_battery_and_hybrid_plants() -> None:
    assert len(WITH_WIND) >= 8
    assert any(len(_generating(SCENARIOS[n])) > 1 for n in WITH_WIND)
    assert any("storage_options" in SCENARIOS[n] for n in WITH_WIND)
    assert WITHOUT_WIND


@pytest.mark.parametrize("name", WITH_WIND)
def test_a_wind_job_moves_the_result(name: str) -> None:
    scenario = _scenario(name)
    wind = _generating(scenario)["wind"]
    capacity, factor = float(wind["capacity_mw"]), float(wind["capacity_factor"])

    own = run_finance_case(scenario, skip_bankable_reconciliation=True)
    same = run_integrated_case(scenario, _export(capacity, factor))
    lower = run_integrated_case(scenario, _export(capacity, factor * 0.8))

    assert same["kpis"]["project_npv"] == pytest.approx(
        own["kpis"]["project_npv"], rel=1e-3
    )
    assert _first_year_kwh(same) == pytest.approx(_first_year_kwh(own), rel=1e-4)
    assert _first_year_kwh(lower) < 0.95 * _first_year_kwh(same)
    assert lower["kpis"]["project_npv"] < same["kpis"]["project_npv"]


@pytest.mark.parametrize("name", WITH_WIND)
def test_only_the_wind_block_and_the_total_change(name: str) -> None:
    scenario = _scenario(name)
    before = copy.deepcopy(scenario)
    patched = wind_export_to_scenario_patch(
        _export(20.0, 0.30), scenario, adapter_mode="overwrite", physical_only=True
    )
    assert scenario == before
    blocks, old = _generating(patched), _generating(before)
    assert blocks["wind"]["capacity_mw"] == 20.0
    assert blocks["wind"]["capacity_factor"] == pytest.approx(0.30)
    assert blocks["wind"]["aep_gwh"] == pytest.approx(20.0 * 0.30 * 8.76)
    assert {k: v for k, v in blocks.items() if k != "wind"} == {
        k: v for k, v in old.items() if k != "wind"
    }
    project = patched["project"]
    assert project["capacity_mw"] == pytest.approx(
        sum(b["capacity_mw"] for b in blocks.values())
    )
    assert project["capacity_mw"] * project["capacity_factor"] == pytest.approx(
        sum(b["capacity_mw"] * b["capacity_factor"] for b in blocks.values())
    )


@pytest.mark.parametrize("name", WITHOUT_WIND)
def test_a_plant_without_wind_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="0 wind blocks"):
        run_integrated_case(_scenario(name), _export(20.0, 0.30))


def test_the_declared_type_decides_and_several_wind_plants_are_refused() -> None:
    block = {"capacity_mw": 10.0, "capacity_factor": 0.4}
    technologies = {
        "ridge": {**block, "type": "wind"},
        "wind": {**block, "type": "solar"},
    }
    scenario = {"generation": {"technologies": technologies}}
    patched = wind_export_to_scenario_patch(
        _export(20.0, 0.30), scenario, adapter_mode="overwrite"
    )
    blocks = patched["generation"]["technologies"]
    assert blocks["ridge"]["capacity_mw"] == 20.0
    assert blocks["wind"] == technologies["wind"]
    assert patched["project"]["capacity_mw"] == 30.0

    technologies["wind"] = {**block}
    with pytest.raises(ValueError, match=r"2 wind blocks \['ridge', 'wind'\]"):
        wind_export_to_scenario_patch(
            _export(20.0, 0.30), scenario, adapter_mode="overwrite"
        )


def test_storage_alone_leaves_the_project_figures_to_the_wind_export() -> None:
    battery = {"type": "bess", "power_mw": 5.0}
    patched = wind_export_to_scenario_patch(
        _export(20.0, 0.30),
        {"generation": {"technologies": {"unit": battery}}},
        adapter_mode="overwrite",
    )
    assert patched["generation"]["technologies"] == {"unit": battery}
    assert patched["project"] == {"capacity_mw": 20.0, "capacity_factor": 0.30}


@pytest.mark.parametrize("mode", ["fill_if_absent", "validate_only"])
def test_the_checking_modes_do_not_touch_the_blocks(mode: Any) -> None:
    scenario = {
        "project": {"capacity_mw": 20.0, "capacity_factor": 0.30},
        "generation": {
            "technologies": {"wind": {"capacity_mw": 20.0, "capacity_factor": 0.301}}
        },
    }
    patched = wind_export_to_scenario_patch(
        _export(20.0, 0.30), scenario, adapter_mode=mode, physical_only=True
    )
    assert patched["generation"] == scenario["generation"]
    assert patched["project"] == scenario["project"]
