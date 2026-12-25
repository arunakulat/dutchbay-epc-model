"""Equity NPV uses the rate the scenario states, and there is none in the code (#2697)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from finance.equity_distribution_v14_hydra import (
    EquityDistributionConfig,
    _build_distribution_config,
    resolve_equity_discount_rate,
)
from finance.irr import npv

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"


def _run(name: str) -> tuple[dict, dict]:
    result = run_v14_pipeline(str(SCENARIOS / f"{name}.yaml"))
    return result, result["equity_distribution"]


@pytest.mark.parametrize(
    ("section", "returns", "expected"),
    [
        (
            {"discount_rate": 0.14},
            {"equity_discount_rate": 0.12},
            (0.14, "equity.discount_rate"),
        ),
        (
            {"Discount_Rate": 0.14},
            {"equity_discount_rate": 0.12},
            (0.14, "equity.discount_rate"),
        ),
        (
            {"enabled": True},
            {"equity_discount_rate": 0.12},
            (0.12, "returns.equity_discount_rate"),
        ),
        (
            {"discount_rate": None},
            {"equity_discount_rate": 0.15},
            (0.15, "returns.equity_discount_rate"),
        ),
        (
            {"discount_rate": 0.0},
            {"equity_discount_rate": 0.12},
            (0.0, "equity.discount_rate"),
        ),
        ({"enabled": True}, {"project_discount_rate": 0.1}, (None, "not_stated")),
        ({}, None, (None, "not_stated")),
    ],
)
def test_the_rate_and_the_key_that_states_it(section, returns, expected):
    assert (
        resolve_equity_discount_rate({"equity": section, "returns": returns})
        == expected
    )


@pytest.mark.parametrize("bad", ["twelve", True, -0.01, 12.0, float("nan")])
@pytest.mark.parametrize(
    "path", ["equity.discount_rate", "returns.equity_discount_rate"]
)
def test_a_stated_rate_that_is_no_rate_is_refused_by_name(path, bad):
    block, key = path.split(".")
    with pytest.raises(ValueError, match=path):
        resolve_equity_discount_rate({block: {key: bad}})


def test_the_settings_hold_no_rate_of_their_own():
    settings = EquityDistributionConfig(min_dscr_threshold=1.3, min_reserve_months=3.0)
    assert settings.discount_rate is None


@pytest.mark.parametrize(
    "name",
    [
        "dutchbay_basecase_2025Q4",  # states 12%, does not discount at its WACC
        "dutchbay_equitycase_2025Q4",  # states 15%, does not discount at its WACC
        "dutchbay_lendercase_2025Q4",  # discounts equity at its cost of equity
        "blue_whale_wind_lot5b_2026",  # another project
        "nso250_ltl_unit_base",  # another project, 15%
    ],
)
def test_equity_npv_is_at_the_rate_the_scenario_states(name):
    stated = load_scenario_config(str(SCENARIOS / f"{name}.yaml"))["returns"][
        "equity_discount_rate"
    ]
    result, equity = _run(name)
    assert equity["metadata"]["discount_rate"] == pytest.approx(stated)
    assert result["kpis"]["equity_npv"] == pytest.approx(
        npv(stated, equity["equity_cashflows_usd"])
    )


@pytest.mark.parametrize("name", ["example_a", "dutchbay_basecase_2025Q4"])
def test_a_scenario_without_an_equity_rate_has_no_equity_npv(name, tmp_path):
    config = load_scenario_config(str(SCENARIOS / f"{name}.yaml"))
    del config["returns"]["equity_discount_rate"]
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = run_v14_pipeline(str(path))
    equity = result["equity_distribution"]
    assert equity["metadata"]["discount_rate"] is None
    assert equity["metadata"]["discount_rate_source"] == "not_stated"
    assert equity["equity_summary"]["equity_npv"] is None
    assert "equity_npv" not in result["kpis"]
    # The return needs no rate, so it is still there.
    assert result["kpis"]["equity_irr"] is not None


def test_every_committed_scenario_that_states_a_rate_gets_it():
    checked = set()
    for path in sorted(SCENARIOS.glob("*.yaml")):
        try:
            config = load_scenario_config(str(path))
        except Exception:  # the folder holds files that are broken on purpose
            continue
        stated = (config.get("returns") or {}).get("equity_discount_rate")
        if stated is None or not (config.get("constraints") or {}):
            continue
        try:
            built = _build_distribution_config(config)
        except ValueError:
            continue  # refused for a term of its own, before any rate is used
        assert built.discount_rate == pytest.approx(stated), path.name
        checked.add(path.stem.split("_")[0])
    assert {"dutchbay", "blue", "nso250"} <= checked


def test_the_scenario_form_offers_the_rate():
    catalog = yaml.safe_load(
        (SCENARIOS.parent / "config/scenario_form/catalog.yaml").read_text("utf-8")
    )
    offered = {field["path"] for field in catalog["fields"]}
    assert {"returns.project_discount_rate", "returns.equity_discount_rate"} <= offered
