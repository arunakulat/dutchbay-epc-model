"""The project-life P90 and the debt sizing use stated terms only (#2697 step 7)."""

from __future__ import annotations

import copy
import inspect
import math
from pathlib import Path
from typing import Any, Callable, Dict

import pytest
import yaml

from analytics.aep_reconciliation import with_study_figures
from analytics.capital_risk_layer_v14 import compute_capital_risk_layer
from finance.cashflow_v14_params import stated_project_life, with_project_life
from finance.debt.sizing import size_debt_with_dual_dscr
from solar_resource.exceedance import exceedance_levels_solar
from solar_resource.pv_producer import SolarResourceConfig, compute_solar_aep
from wind_resource.aep_summary import build_aep_summary_from_config
from wind_resource.bankable_aep import exceedance_levels

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
WIND = (
    "dutchbay_lendercase_5usc_fixed_lkr.yaml",
    "dutchbay_aggregate_123p5mw_2032.yaml",
)


def _load(name: str) -> Dict[str, Any]:
    loaded = yaml.safe_load((SCENARIOS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return with_study_figures(loaded)


@pytest.mark.parametrize(
    ("function", "names"),
    [
        (exceedance_levels, ("life_years",)),
        (exceedance_levels_solar, ("life_years",)),
        (compute_capital_risk_layer, ("dscr_covenant",)),
        (
            size_debt_with_dual_dscr,
            ("dscr_target_p50", "dscr_target_p99", "debt_ratio_max", "debt_rate"),
        ),
    ],
)
def test_the_caller_states_the_term(
    function: Callable[..., Any], names: tuple[str, ...]
) -> None:
    parameters = inspect.signature(function).parameters
    for name in names:
        assert parameters[name].default is inspect.Parameter.empty, name


@pytest.mark.parametrize("name", WIND)
def test_the_wind_p90_averages_over_the_life_the_scenario_states(name: str) -> None:
    config = _load(name)
    stated = stated_project_life(config)
    assert stated is not None
    config["resource"].setdefault("uncertainty", {}).pop("life_years", None)

    own = build_aep_summary_from_config(config)
    assert own["uncertainty"]["life_years"] == stated

    shorter = build_aep_summary_from_config(with_project_life(config, 5))
    assert shorter["uncertainty"]["life_years"] == 5
    # A shorter life averages out less of the year-to-year wind, so its P90 is lower.
    assert shorter["exceedance"]["sigma_life_pct"] > own["exceedance"]["sigma_life_pct"]
    assert (
        shorter["exceedance"]["net_aep_p90_life_gwh"]
        < own["exceedance"]["net_aep_p90_life_gwh"]
    )
    assert (
        shorter["exceedance"]["net_aep_p90_1yr_gwh"]
        == own["exceedance"]["net_aep_p90_1yr_gwh"]
    )


def test_a_wind_scenario_without_a_life_is_refused() -> None:
    config = _load(WIND[0])
    config["resource"].setdefault("uncertainty", {}).pop("life_years", None)
    for block in ("project", "parameters", "returns"):
        for key in ("life_years", "project_life_years"):
            (config.get(block) or {}).pop(key, None)
    assert stated_project_life(config) is None
    with pytest.raises(ValueError, match="project.life_years"):
        build_aep_summary_from_config(config)


SOLAR = {
    "latitude": 8.27,
    "longitude": 79.75,
    "annual_ghi_kwh_m2": 2000.0,
    "dc_capacity_mw": 50.0,
    "tilt_deg": 8.0,
    "azimuth_deg": 180.0,
    "dc_ac_ratio": 1.2,
    "system_loss_pct": 14.0,
    "ambient_temp_c": 25.0,
    "wind_speed_ms": 2.0,
}


@pytest.mark.parametrize("life", [15, 25])
def test_the_solar_p90_averages_over_the_stated_life(life: int) -> None:
    pytest.importorskip("pvlib")
    scenario = {"project": {"life_years": life}, "resource": {"solar": dict(SOLAR)}}
    result = compute_solar_aep(
        SolarResourceConfig.from_scenario(scenario), emit_exceedance=True
    ).exceedance
    assert result is not None and result.life_years == life
    assert not math.isclose(result.sigma_life_pct, result.sigma_1yr_pct)


def test_a_solar_scenario_without_a_life_is_refused() -> None:
    pytest.importorskip("pvlib")
    config = SolarResourceConfig.from_scenario({"resource": {"solar": dict(SOLAR)}})
    assert config.project_life_years is None
    assert compute_solar_aep(config).exceedance is None
    with pytest.raises(ValueError, match="project.life_years"):
        compute_solar_aep(config, emit_exceedance=True)


def test_the_life_is_no_solar_key() -> None:
    scenario = {
        "resource": {"solar": {**copy.deepcopy(SOLAR), "project_life_years": 9}}
    }
    with pytest.raises(KeyError, match="project_life_years"):
        SolarResourceConfig.from_scenario(scenario)
