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
from app.jobs.models import JobRecord, WindJobRequest
from app.jobs.runner import new_queued_record, run_wind_job
from app.jobs.store import InMemoryJobStore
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
        pd.DataFrame({"ws_150m": np.full(8760, 9.0)}),
        turbine_model="vestas_v150_5p6",
        num_turbines=2,
    )
    assert calc.calculate_gross_aep()["windfarm_aep_mwh"] > 0
    with pytest.raises(ValueError, match="project_terms is required"):
        calc.calculate_net_aep()


def test_revenue_needs_the_commercial_terms() -> None:
    calc = EnergyCalculator(
        pd.DataFrame({"ws_150m": np.full(8760, 9.0)}),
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


#: What the shared settings file held for every project before #2698.
FORMER_GENERIC = {
    "availability_pct": 97.0,
    "wake_loss_pct": 5.0,
    "electrical_loss_pct": 2.0,
    "environmental_pct": 1.0,
    "curtailment_pct": 2.0,
}


@pytest.mark.parametrize(
    "losses",
    [
        {"wake": 5.0, "availability_pct": 97.0},
        {"wake_loss": 5.0, "availability_pct": 97.0},
        {"total_loss_pct": 12.0, "availability_pct": 97.0},
        {"wake_loss_pct": None, "availability_pct": 97.0},
    ],
)
def test_a_misnamed_or_empty_loss_is_refused_not_left_out(
    losses: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="which is not a loss"):
        WindProjectTerms(losses=losses)
    with pytest.raises(ValidationError, match="losses"):
        _job("basecase", losses=losses)
    noted = {"note": "from the yield report", "availability_pct": 97.0}
    assert WindProjectTerms(losses=noted).retention() == {"availability_pct": 0.97}


@pytest.mark.parametrize(
    ("block", "key", "value"),
    [
        ("tariff", "ppa_term_years", 19.9),
        ("tariff", "lkr_per_kwh", float("inf")),
        ("fx", "start_lkr_per_usd", float("nan")),
    ],
)
def test_a_term_that_is_not_a_plain_figure_is_refused(
    block: str, key: str, value: float
) -> None:
    scenario = _scenario(PROJECTS[0])
    scenario[block] = {**scenario[block], key: value}
    with pytest.raises(ValueError, match=f"{block}.{key}"):
        WindProjectTerms.from_scenario(scenario)


@pytest.mark.parametrize(
    ("variant", "losses", "irr", "npv_musd"),
    [
        # Was -1.912% and -101.52 with the shared losses; now the scenario's own (#2960 10% CIF uplift).
        ("lendercase", None, -0.023115, -104.205),
        # The former shared losses, stated in the request, give the former result.
        ("basecase", FORMER_GENERIC, -0.004523, -86.265),
    ],
)
def test_a_web_jobs_finance_result_follows_the_projects_losses(
    variant: str, losses: dict[str, float] | None, irr: float, npv_musd: float
) -> None:
    """The figures that a web wind job reports (DOC-02): no committed run uses this path."""
    request = _job(
        variant,
        losses=losses,
        resource_mode="weibull",
        weibull_a=8.199,
        weibull_k=2.665,
    ).model_copy(
        update={
            "turbine_model": "iea_reference_10mw",
            "num_turbines": 15,
            "hub_height_m": 119.0,
        }
    )
    inputs = request.inputs.model_copy(
        update={
            "capacity_mw": 147.0,
            "capacity_factor": 0.332,
            "ppa_price_lkr_per_kwh": 20.30,
            "capex_total_usd": 159_600_000.0,
            "opex_annual_usd": 5_000_000.0,
            "fx_start_lkr_per_usd": 333.79,
        }
    )
    store = InMemoryJobStore()
    store.create(JobRecord(**new_queued_record("j", now="t0", owner="u")))
    run_wind_job("j", request.model_copy(update={"inputs": inputs}), store)
    record = store.get("j")
    assert record is not None and record.result is not None, record
    assert record.result["kpis"]["project_irr"] == pytest.approx(irr, abs=1e-6)
    assert record.result["kpis"]["project_npv"] / 1e6 == pytest.approx(
        npv_musd, abs=1e-3
    )
