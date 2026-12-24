"""The wind assessment takes its project facts from the scenario (#2698 items 8 and 9)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

import scripts.run_wind_analysis_v14 as runner
from analytics.scenario_loader import load_scenario_config
from analytics.wind.losses_model import compute_net_factor
from app.jobs.models import WindJobRequest
from app.models.inputs import WindFarmInputs
from wind_resource import EnergyCalculator, WindProjectTerms
from wind_resource.era5_retrieval import ERA5RequestConfig, compute_site_aep

REPO = Path(__file__).resolve().parents[2]
PROJECTS = [
    "scenarios/dutchbay_lendercase_2025Q4.yaml",
    "scenarios/mullikulam_2x50mw_mannar.yaml",
]


def _scenario(path: str) -> dict[str, Any]:
    return load_scenario_config(str(REPO / path))


@pytest.mark.parametrize("path", PROJECTS)
def test_terms_are_the_scenarios_own(path: str) -> None:
    scenario = _scenario(path)
    terms = WindProjectTerms.from_scenario(scenario)
    assert terms.tariff_lkr_per_kwh == scenario["tariff"]["lkr_per_kwh"]
    assert terms.exchange_rate_lkr_usd == scenario["fx"]["start_lkr_per_usd"]
    assert terms.ppa_years == scenario["tariff"]["ppa_term_years"]
    assert np.prod(list(terms.retention().values())) == pytest.approx(
        compute_net_factor(scenario["resource"]["losses"])
    )


@pytest.mark.parametrize(
    ("block", "key", "name"),
    [
        ("resource", "losses", "resource.losses"),
        ("tariff", "lkr_per_kwh", "tariff.lkr_per_kwh"),
        ("tariff", "ppa_term_years", "tariff.ppa_term_years"),
        ("fx", "start_lkr_per_usd", "fx.start_lkr_per_usd"),
    ],
)
@pytest.mark.parametrize("path", PROJECTS)
def test_a_missing_fact_is_refused_by_name(
    path: str, block: str, key: str, name: str
) -> None:
    scenario = copy.deepcopy(_scenario(path))
    del scenario[block][key]
    with pytest.raises(ValueError, match=name):
        WindProjectTerms.from_scenario(scenario)


@pytest.mark.parametrize("bad", [-1.0, "20.3", True])
def test_a_wrong_tariff_is_refused(bad: object) -> None:
    scenario = copy.deepcopy(_scenario(PROJECTS[0]))
    scenario["tariff"]["lkr_per_kwh"] = bad
    with pytest.raises(ValueError, match="tariff.lkr_per_kwh"):
        WindProjectTerms.from_scenario(scenario)


def test_losses_that_name_no_loss_are_refused() -> None:
    with pytest.raises(ValueError, match="resource.losses"):
        WindProjectTerms(losses={"note": "none"})


def test_the_calculator_gives_gross_energy_only_without_terms() -> None:
    calc = EnergyCalculator(
        pd.DataFrame({"ws_150m": np.full(48, 9.0)}),
        turbine_model="vestas_v150_5p6",
        num_turbines=2,
    )
    assert calc.calculate_gross_aep()["windfarm_aep_mwh"] > 0
    with pytest.raises(ValueError, match="project_terms is required"):
        calc.calculate_net_aep()


def test_revenue_needs_the_commercial_terms() -> None:
    calc = EnergyCalculator(
        pd.DataFrame({"ws_150m": np.full(48, 9.0)}),
        turbine_model="vestas_v150_5p6",
        num_turbines=2,
        project_terms=WindProjectTerms(losses={"availability_pct": 97.0}),
    )
    net = calc.calculate_net_aep()
    assert net["exceedance_life_years"] is None
    with pytest.raises(ValueError, match="tariff, exchange rate and PPA term"):
        calc.calculate_revenue(net)


def test_a_point_request_without_losses_gives_no_net_energy() -> None:
    config = ERA5RequestConfig(
        project_name="Site",
        latitude=8.0,
        longitude=80.0,
        start_year=2023,
        end_year=2023,
        hub_height_m=150.0,
        turbine_model="vestas_v150_5p6",
        num_turbines=2,
    )
    with pytest.raises(ValueError, match="needs its losses"):
        compute_site_aep(pd.DataFrame({"ws_150m": np.full(48, 9.0)}), config)


def test_the_shared_settings_file_holds_no_project_fact() -> None:
    settings = yaml.safe_load(
        (REPO / "wind_resource/config/era5_config.yaml").read_text(encoding="utf-8")
    )
    assert not {"losses", "revenue"} & set(settings)
    command = yaml.safe_load(
        (REPO / "conf/wind_analysis.yaml").read_text(encoding="utf-8")
    )
    assert command["scenario"] is None
    assert not {"location", "hub_height", "turbine_model", "num_turbines"} & set(
        command
    )


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scenario: str | None
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    class Pipeline:
        def __init__(self, **given: Any) -> None:
            seen.update(given)

        def run_complete_assessment(self, **given: Any) -> dict[str, Any]:
            seen.update(given)
            raise RuntimeError("stop here")

    monkeypatch.setattr(runner, "WindPipeline", Pipeline)
    cfg = OmegaConf.load(REPO / "conf/wind_analysis.yaml")
    cfg.scenario = scenario
    cfg.output_dir = str(tmp_path)
    with pytest.raises(SystemExit):
        runner.cli.__wrapped__(cfg)
    return seen


@pytest.mark.parametrize("path", PROJECTS)
def test_the_command_assesses_the_scenario_it_is_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    scenario = _scenario(path)
    era5, curve = scenario["resource"]["era5"], scenario["resource"]["power_curve"]
    seen = _run(monkeypatch, tmp_path, str(REPO / path))
    assert seen["location"] == {
        "name": Path(path).stem,
        "lat": era5["latitude"],
        "lon": era5["longitude"],
    }
    assert seen["hub_height"] == scenario["turbine"]["hub_height_m"]
    assert seen["num_turbines"] == scenario["turbine"]["n_turbines"]
    assert seen["turbine_model"] == curve["curve_key"]
    assert seen["air_density_site_kgm3"] == curve["air_density_site_kgm3"]
    assert seen["project_terms"] == WindProjectTerms.from_scenario(scenario)
    assert seen["start_date"] == f"{era5['reference']['start_year']}-01-01"
    assert seen["end_date"] == f"{era5['reference']['end_year']}-12-31"


@pytest.mark.parametrize(
    ("scenario", "named"),
    [
        (None, "scenario"),
        # Blue Whale states its wind yield, not a turbine site to assess.
        ("scenarios/blue_whale_wind_lot5b_2026.yaml", "resource"),
    ],
)
def test_the_command_refuses_what_it_cannot_assess(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    scenario: str | None,
    named: str,
) -> None:
    path = str(REPO / scenario) if scenario else None
    assert _run(monkeypatch, tmp_path, path) == {}
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "error"
    assert named in out["error"]


def _job(variant: str, **more: Any) -> WindJobRequest:
    return WindJobRequest(
        inputs=WindFarmInputs(
            scenario_variant=variant,  # type: ignore[arg-type]
            site_name="Site",
            capacity_mw=100.0,
            capacity_factor=0.35,
            project_life_years=20,
            ppa_price_lkr_per_kwh=26.0,
            ppa_term_years=20,
            capex_total_usd=150_000_000,
            opex_annual_usd=4_000_000,
            fx_start_lkr_per_usd=310.0,
        ),
        site_lat=8.0,
        site_lon=80.0,
        turbine_model="vestas_v150_5p6",
        num_turbines=10,
        hub_height_m=120.0,
        **more,
    )


def test_a_web_job_uses_the_submitted_terms() -> None:
    terms = _job("lendercase").project_terms()
    assert (terms.tariff_lkr_per_kwh, terms.exchange_rate_lkr_usd) == (26.0, 310.0)


def test_a_web_job_asks_for_losses_that_the_scenario_does_not_state() -> None:
    with pytest.raises(ValidationError, match="resource.losses"):
        _job("basecase")
    given = {"availability_pct": 96.0, "wake_loss_pct": 6.0}
    assert _job("basecase", losses=given).project_terms().losses == given
    with pytest.raises(ValidationError, match="states its own"):
        _job("lendercase", losses=given)
