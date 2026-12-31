"""An override may name a setting differently from the scenario; one figure must count.

Sensitivity, Monte Carlo, tornado, what-if, web form and API runs set figures by overrides.
Where the override's name is one the engine reads first, main ran it on the new figure and
it must keep doing so. Where the engine reads the scenario's name first, main ignored the
override without a message; that is now refused (#3061).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.contracts_v14 import ParameterRangeConfig
from analytics.evaluate_scenario import evaluate_with_overrides as evaluate_file
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.engine import MonteCarloConfigError, run_monte_carlo_analysis
from analytics.sensitivity.engine import SensitivityRunConfig, run_sensitivity_analysis
from analytics.what_if_cases import load_what_if_case
from finance.cashflow_v14_utils import OneSettingWrittenTwiceError

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
BASE = "dutchbay_basecase_2025Q4.yaml"
HYDRO = "nepal_mini_hydro_screening.yaml"
TWICE = r"written\s+twice"


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _renamed(config: dict[str, Any], section: str, old: str, new: str) -> None:
    config[section][new] = config[section].pop(old)


@pytest.mark.parametrize("name", [LENDER, BASE])
@pytest.mark.parametrize(
    ("other", "own", "value", "own_value", "rename"),
    [
        ("finance.capex_usd", "capex.usd_total", 1.6e8, 1.6e8, None),
        ("finance.capex_total_usd", "capex.usd_total", 1.6e8, 1.6e8, None),
        ("project.capacity_factor_pct", "project.capacity_factor", 35.0, 0.35, None),
        (
            "Financing_Terms.rates.usd_nominal_pct",
            "Financing_Terms.rates.usd_nominal",
            9.0,
            0.09,
            None,
        ),
        (
            "Financing_Terms.tenor_years",
            "Financing_Terms.tenor_years",
            10,
            10,
            ("tenor_years", "term_years"),
        ),
    ],
)
def test_an_override_under_the_name_read_first_still_works(
    name: str,
    other: str,
    own: str,
    value: float,
    own_value: float,
    rename: tuple[str, str] | None,
) -> None:
    config = _config(name)
    wanted = evaluate_with_overrides(raw_config=config, overrides={own: own_value})
    assert wanted != evaluate_with_overrides(raw_config=config)
    if rename:
        _renamed(config, "Financing_Terms", *rename)
    before = copy.deepcopy(config)
    assert (
        evaluate_with_overrides(raw_config=config, overrides={other: value}) == wanted
    )
    assert config == before


def test_a_gearing_override_replaces_the_percentage_and_moves_the_loan() -> None:
    config = _config(BASE)
    wanted = evaluate_with_overrides(
        raw_config=config, overrides={"Financing_Terms.debt_ratio": 0.5}
    )
    terms = config["Financing_Terms"]
    terms["debt_pct"] = 100 * terms.pop("debt_ratio")
    assert (
        evaluate_with_overrides(
            raw_config=config, overrides={"Financing_Terms.debt_ratio": 0.5}
        )
        == wanted
    )


@pytest.mark.parametrize("name", [LENDER, HYDRO])
@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("capex.epc_usd", 1.0e8),
        ("costs.capex_usd", 1.0e8),
        ("project.capacity", 100),
        ("opex.annual_opex_usd", 3.3e6),
        ("Financing_Terms.term_years", 9),
        ("tariff.usd_per_mwh", 80),
    ],
)
def test_an_override_that_main_ignored_is_refused(
    name: str, path: str, value: float
) -> None:
    config = _config(name)
    if path == "tariff.usd_per_mwh" and "usd_per_mwh" in config["tariff"]:
        path = "tariff.usd_per_kwh"
    with pytest.raises(Exception, match=TWICE):
        evaluate_with_overrides(raw_config=config, overrides={path: value})


@pytest.mark.parametrize("name", [LENDER, BASE])
def test_the_file_gateway_and_the_api_agree(name: str) -> None:
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from api.sensitivity_api import app

    path = f"scenarios/{name}"
    wanted = evaluate_file(str(ROOT / path), {"capex.usd_total": 1.6e8})
    given = evaluate_file(str(ROOT / path), {"finance.capex_usd": 1.6e8})
    assert given["project_irr"] == wanted["project_irr"]
    client = TestClient(app)
    figures = []
    for override in ("capex.usd_total", "finance.capex_usd"):
        answer = client.post(
            "/run-pipeline", json={"config_path": path, "overrides": {override: 1.6e8}}
        )
        assert answer.status_code == 200, answer.text
        figures.append((answer.json()["kpis"], answer.json()["cost"]))
    assert figures[0] == figures[1]
    refused = client.post(
        "/run-pipeline",
        json={"config_path": path, "overrides": {"costs.capex_usd": 1.6e8}},
    )
    assert refused.status_code >= 400


@pytest.mark.parametrize("name", [LENDER, BASE])
def test_a_sweep_under_the_other_name_gives_the_same_bars(name: str) -> None:
    config = _config(name)
    total = config["capex"]["usd_total"]
    run_cfg = SensitivityRunConfig(strict=False)
    values = {}
    for variable in ("capex.usd_total", "finance.capex_usd", "costs.capex_usd"):
        suite = run_sensitivity_analysis(
            base_config=config,
            parameters=[ParameterRangeConfig(variable, total, -10.0, 10.0)],
            metric_keys=["project_irr"],
            run_cfg=run_cfg,
        )
        (bar,) = suite.tornado_results
        (shock,) = bar.shock_results
        values[variable] = (shock.low_case, shock.high_case)
        if variable == "costs.capex_usd":
            assert "written twice" in bar.metadata["not_computed"]
    assert values["capex.usd_total"] == values["finance.capex_usd"]
    assert values["capex.usd_total"][0] != values["capex.usd_total"][1]


@pytest.mark.parametrize("name", [LENDER, BASE])
def test_a_simulation_under_the_other_name_draws_the_same_results(name: str) -> None:
    config = _config(name)
    total = config["capex"]["usd_total"]

    def run(variable: str) -> Any:
        trial = copy.deepcopy(config)
        trial["monte_carlo"] = {
            **trial.get("monte_carlo", {}),
            "fixed_debt_stress": False,
            "allow_toy_fallback": False,
            "parameters": [
                {
                    "name": variable,
                    "distribution": "uniform",
                    "low": 0.9 * total,
                    "high": 1.1 * total,
                }
            ],
        }
        trial["monte_carlo"].pop("correlation", None)
        return run_monte_carlo_analysis(base_config=trial, n_trials=3, seed=7)

    wanted, given = run("capex.usd_total"), run("finance.capex_usd")
    assert given.trials["project_irr"] == wanted.trials["project_irr"]
    assert len(set(wanted.trials["project_irr"])) == 3
    with pytest.raises(MonteCarloConfigError, match=TWICE):
        run("costs.capex_usd")


def _count_trials(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    ran: list[int] = []

    def evaluate(**_: Any) -> dict[str, float]:
        ran.append(1)
        return {"project_npv": 1.0}

    monkeypatch.setattr("analytics.mc.engine.evaluate_with_overrides", evaluate)
    return ran


@pytest.mark.parametrize("toy", [True, False])
@pytest.mark.parametrize("name", [LENDER, HYDRO])
@pytest.mark.parametrize(
    ("own", "drawn", "low"),
    [
        ("degradation", "degradation", 0.02),
        ("grid_loss_pct", "parameters.grid_loss_pct", 4.0),
        ("curtailment_pct", "curtailment_pct", 3.0),
    ],
)
def test_a_draw_that_the_scenario_states_elsewhere_is_refused_before_a_trial(
    name: str,
    toy: bool,
    own: str,
    drawn: str,
    low: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _count_trials(monkeypatch)
    config = _config(name)
    for key in ("degradation", "degradation_pct"):
        config["project"].pop(key, None)
    config["project"][own] = low / 2
    config["monte_carlo"] = {
        "allow_toy_fallback": toy,
        "parameters": [{"name": drawn, "low": low, "high": low * 1.1}],
    }
    with pytest.raises(MonteCarloConfigError, match=TWICE) as drawn_twice:
        run_monte_carlo_analysis(base_config=config, n_trials=2, seed=7)
    # When the scenario itself states both, no draw is needed to see it.
    *section, key = drawn.split(".")
    (config.setdefault(section[0], {}) if section else config)[key] = low
    config["monte_carlo"]["parameters"][0] = {
        "name": "project.capacity_mw",
        "low": 1.0,
        "high": 2.0,
    }
    with pytest.raises(MonteCarloConfigError, match=TWICE) as stated_twice:
        run_monte_carlo_analysis(base_config=config, n_trials=2, seed=7)
    for caught in (drawn_twice, stated_twice):
        assert "toy" not in str(caught.value)
    assert ran == []


@pytest.mark.parametrize("name", [LENDER, HYDRO])
def test_a_trial_refused_for_two_names_never_points_to_the_stand_in_results(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def evaluate(**_: Any) -> None:
        try:
            raise OneSettingWrittenTwiceError("a and b are one setting written twice")
        except ValueError as exc:
            raise RuntimeError(f"Pipeline execution failed: {exc}") from exc

    monkeypatch.setattr("analytics.mc.engine.evaluate_with_overrides", evaluate)
    for toy in (True, False):
        config = _config(name)
        config["monte_carlo"] = {
            "allow_toy_fallback": toy,
            "parameters": [{"name": "project.capacity_mw", "low": 1.0, "high": 2.0}],
        }
        with pytest.raises(RuntimeError, match="is refused: ") as caught:
            run_monte_carlo_analysis(base_config=config, n_trials=2, seed=7)
        assert "toy" not in str(caught.value)


@pytest.mark.parametrize("variant", ["lendercase", "basecase"])
def test_a_form_edit_reaches_the_whole_model(variant: str) -> None:
    from app.models import WindFarmInputs
    from app.models.inputs import variant_scenario_paths

    path = variant_scenario_paths(ROOT)[variant]
    own = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    form = WindFarmInputs(
        scenario_variant=variant,
        site_name=str(own["project"]["name"]),
        project_life_years=own["returns"]["project_life_years"],
        fx_start_lkr_per_usd=own["fx"]["start_lkr_per_usd"],
        capex_total_usd=1.6e8,
        opex_annual_usd=3.3e6,
        ppa_price_lkr_per_kwh=own["tariff"]["lkr_per_kwh"],
        ppa_term_years=own["tariff"]["ppa_term_years"],
    )
    wanted = evaluate_with_overrides(
        raw_config=own,
        overrides={"capex.usd_total": 1.6e8, "opex.usd_per_year": 3.3e6},
    )
    got = evaluate_with_overrides(raw_config=form.to_scenario_config())
    for key in ("project_irr", "equity_irr", "min_dscr"):
        assert got[key] == pytest.approx(wanted[key], abs=1e-12)


@pytest.mark.parametrize(
    "name", ["tariff_reference.yaml", "dutchbay_wind_bess_2026_tariff_reference.yaml"]
)
def test_a_what_if_case_that_states_its_figure_twice_is_refused(
    tmp_path: Path, name: str
) -> None:
    text = (ROOT / "scenarios" / "what_if" / name).read_text(encoding="utf-8")
    scenario = f"scenarios/{LENDER}"
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    load_what_if_case(path, repo_root=ROOT, scenario=scenario)
    path.write_text(
        text.replace("      value: 25.73\n", "      value: 25.73\n      value: 35.0\n"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="tariff_per_kwh.value' is written twice"):
        load_what_if_case(path, repo_root=ROOT, scenario=scenario)


def test_the_compact_debt_section_knows_gearing_as_a_name() -> None:
    from finance.debt_v14 import _extract_financing_terms

    debt = {"debt_ratio": 0.7, "gearing": 0.4, "tenor_years": 10}
    with pytest.raises(ValueError, match="debt.debt_ratio and debt.gearing"):
        _extract_financing_terms({"debt": debt, "construction_periods": 2})
