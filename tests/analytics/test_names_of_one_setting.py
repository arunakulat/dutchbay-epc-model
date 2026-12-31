"""Every setting that the engine accepts under several names, two names at a time (#3061).

The table is the one the overrides use, ``_names_of_one_setting``. For each pair of names:
two different values are refused, two equal ones run as one, and an override under any name
moves the figures as the scenario's own name does, or is refused.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.mc.engine import MonteCarloConfigError, run_monte_carlo_analysis
from finance.cashflow_v14_params import _names_of_one_setting
from finance.cashflow_v14_utils import get_nested

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
HYDRO = "nepal_mini_hydro_screening.yaml"
PROJECTS = [LENDER, HYDRO]
#: The schema guard has its own words for two yearly changes of the exchange rate.
TWICE = r"written\s+twice|contradictory"

#: Loan sections that the engine reads only when ``Financing_Terms`` is absent.
OTHER_LOAN_SECTIONS = {"financing", "debt"}
SETTINGS = [
    paths for paths in _names_of_one_setting() if paths[0][0] not in OTHER_LOAN_SECTIONS
]
#: A value for settings that a project does not state, as the name without ``_pct`` has it.
SAMPLES: dict[str, Any] = {
    "drawdown_pct": [0.5, 0.5],
    "debt_drawdown_pct": [0.5, 0.5],
    "curve": [300.0, 310.0],
}
NAMES = [
    pytest.param(paths, path, id=".".join(path))
    for paths in SETTINGS
    for path in paths
    # The bare ``tariff`` is also the name of the section that holds the other names.
    if path != ("tariff",)
]


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _put(config: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        config = config.setdefault(key, {})
    if value is None:
        config.pop(path[-1], None)
    else:
        config[path[-1]] = value


def _under(path: tuple[str, ...], value: Any) -> Any:
    """``value`` as this name states it: rates of these three are percent under ``_pct``."""
    explicit = path[0] in ("wacc", "fx") or "rates" in path
    return value * 100 if explicit and path[-1].endswith("_pct") else value


def _own(
    config: dict[str, Any], paths: tuple[tuple[str, ...], ...]
) -> tuple[tuple[str, ...], Any]:
    """The name under which the project states the setting, and its value."""
    for path in paths:
        value = get_nested(config, path, None)
        if value is not None and not isinstance(value, dict):
            scale = _under(path, 1)
            return path, value / scale if scale != 1 else value
    return paths[0], SAMPLES.get(paths[0][-1], 0.05)


def _other(value: Any) -> Any:
    return [v * 1.1 for v in value] if isinstance(value, list) else value * 1.1 or 0.05


def _outcome(config: dict[str, Any], overrides: dict[str, Any] | None = None) -> Any:
    try:
        return evaluate_with_overrides(raw_config=config, overrides=overrides)
    except Exception as exc:  # noqa: BLE001 - a refusal is one of the outcomes
        return str(exc)


def _other_unit(path: tuple[str, ...]) -> bool:
    """A tariff in dollars is another figure than one in rupees."""
    return "tariff" in ".".join(path) and "usd" in path[-1]


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(("paths", "path"), NAMES)
def test_two_names_of_one_setting(
    project: str, paths: tuple[tuple[str, ...], ...], path: tuple[str, ...]
) -> None:
    config = _config(project)
    own, value = _own(config, paths)
    if path == own:
        path = next(name for name in paths if name != own)
    _put(config, own, _under(own, value))
    once = _outcome(config)

    different = copy.deepcopy(config)
    _put(different, path, _under(path, _other(value)))
    with pytest.raises(Exception, match=TWICE):
        evaluate_with_overrides(raw_config=different)

    equal = copy.deepcopy(config)
    _put(equal, path, _under(path, value))
    if paths[0][0] == "Financing_Terms" or _other_unit(path):
        # The loan reader refuses a second name even for the same value.
        with pytest.raises(Exception, match=TWICE):
            evaluate_with_overrides(raw_config=equal)
    else:
        assert _outcome(equal) == once


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(("paths", "path"), NAMES)
def test_an_override_under_any_name_counts_or_is_refused(
    project: str, paths: tuple[tuple[str, ...], ...], path: tuple[str, ...]
) -> None:
    if _other_unit(path):
        pytest.skip("a tariff in another currency is another figure")
    config = _config(project)
    own, value = _own(config, paths)
    value = _other(value)
    wanted = _outcome(config, {".".join(own): _under(own, value)})
    got = _outcome(config, {".".join(path): _under(path, value)})
    if isinstance(got, dict):
        assert got == wanted
    elif isinstance(wanted, dict):
        assert re.search(f"{TWICE}|does not read", got), got


@pytest.mark.parametrize("project", PROJECTS)
def test_a_stress_on_the_exchange_rate_moves_the_result_or_is_refused(
    project: str,
) -> None:
    config = _config(project)
    start = float(config["fx"]["start_lkr_per_usd"])
    base = evaluate_with_overrides(raw_config=config)
    moved = evaluate_with_overrides(
        raw_config=config, overrides={"fx.start_lkr_per_usd": 0.75 * start}
    )
    assert moved["project_irr"] != base["project_irr"]
    for name in ("fx.start", "fx.base", "fx.base_rate", "start_lkr_per_usd"):
        with pytest.raises(Exception, match=TWICE):
            evaluate_with_overrides(raw_config=config, overrides={name: 0.75 * start})


@pytest.mark.parametrize("project", PROJECTS)
def test_a_simulation_on_the_exchange_rate_moves_the_result_or_is_refused(
    project: str,
) -> None:
    config = _config(project)
    start = float(config["fx"]["start_lkr_per_usd"])

    def run(variable: str) -> list[Any]:
        trial = copy.deepcopy(config)
        trial["monte_carlo"] = {
            **trial.get("monte_carlo", {}),
            "fixed_debt_stress": False,
            "allow_toy_fallback": False,
            "parameters": [
                {
                    "name": variable,
                    "distribution": "uniform",
                    "low": 0.75 * start,
                    "high": 0.8 * start,
                }
            ],
        }
        trial["monte_carlo"].pop("correlation", None)
        result = run_monte_carlo_analysis(base_config=trial, n_trials=3, seed=7)
        return list(result.trials["project_irr"])

    assert len(set(run("fx.start_lkr_per_usd"))) == 3
    for name in ("fx.start", "fx.base"):
        with pytest.raises(MonteCarloConfigError, match=TWICE):
            run(name)


@pytest.mark.parametrize("project", PROJECTS)
def test_degradation_is_percent_under_both_names(project: str) -> None:
    config = _config(project)
    config["project"].pop("degradation", None)
    config["project"]["degradation_pct"] = 0.5
    config["degradation"] = 0.005
    with pytest.raises(Exception, match=TWICE):
        evaluate_with_overrides(raw_config=config)


@pytest.mark.parametrize("project", PROJECTS)
def test_a_fraction_under_a_pct_name_is_not_a_hundredth_of_it(project: str) -> None:
    config = _config(project)
    config.setdefault("statutory", {}).update(success_fee_pct=0.5, success_fee=0.005)
    with pytest.raises(Exception, match=TWICE):
        evaluate_with_overrides(raw_config=config)


@pytest.mark.parametrize(
    "project", ["example_a.yaml", "example_b.yaml", "blue_whale_wind_lot5b_2026.yaml"]
)
def test_a_loan_rate_override_in_percent_still_works(project: str) -> None:
    config = _config(project)
    rates = config["Financing_Terms"]["rates"]
    key = "lkr_nominal" if "blue_whale" in project else "usd_nominal"
    assert key in rates
    path = f"Financing_Terms.rates.{key}"
    given = evaluate_with_overrides(raw_config=config, overrides={f"{path}_pct": 12})
    assert given == evaluate_with_overrides(raw_config=config, overrides={path: 0.12})
