"""The dashboard's driver table starts from the scenario that was entered (#2698 item 7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from analytics.core.sensitivity_runner import run_sensitivity_analysis
from analytics.dashboard import streamlit_app as dashboard
from analytics.scenario_loader import load_scenario_config

REPO = Path(__file__).resolve().parents[2]
SCENARIOS = {
    name: str(REPO / "scenarios" / f"{name}.yaml")
    for name in (
        "dutchbay_lendercase_2025Q4",
        "blue_whale_wind_lot5b_2026",
        "mullikulam_2x50mw_mannar",
        "ceb_bess_10mw_capacity_charge",
    )
}


def _held(config: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        config = config[part]
    return config


@pytest.mark.parametrize("name", SCENARIOS)
def test_the_table_holds_the_scenarios_own_values(name: str) -> None:
    config = load_scenario_config(SCENARIOS[name])
    rows = dashboard._driver_rows(SCENARIOS[name])
    assert rows
    for row in rows:
        assert row["base_value"] == _held(config, row["variable_name"])
        assert row["low_value"] < row["high_value"]


def test_a_battery_without_an_energy_tariff_has_no_tariff_row() -> None:
    names = {
        row["variable_name"]
        for row in dashboard._driver_rows(SCENARIOS["ceb_bess_10mw_capacity_charge"])
    }
    assert "capex.usd_total" in names
    assert not names & {"tariff.lkr_per_kwh", "project.capacity_factor"}


@pytest.mark.parametrize(
    "name", ["dutchbay_lendercase_2025Q4", "blue_whale_wind_lot5b_2026"]
)
def test_the_unchanged_table_gives_the_engines_own_tornado(name: str) -> None:
    path = SCENARIOS[name]
    table = pd.DataFrame(dashboard._driver_rows(path)).head(2)
    ours = run_sensitivity_analysis(path, parameters=dashboard._build_params(table))
    engine = {
        shock.variable_name: shock
        for result in run_sensitivity_analysis(path).tornado_results
        for shock in result.shock_results
    }
    shocks = [s for result in ours.tornado_results for s in result.shock_results]
    assert len(shocks) == 2
    for shock in shocks:
        same = engine[shock.variable_name]
        assert shock.low_case == pytest.approx(same.low_case, abs=1e-9)
        assert shock.high_case == pytest.approx(same.high_case, abs=1e-9)


def test_the_page_follows_the_entered_scenario(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DUTCHBAY_DASHBOARD_SCENARIO", raising=False)
    page = AppTest.from_file(str(dashboard.__file__), default_timeout=60).run()
    assert not page.exception
    assert not page.button
    page.text_input[0].set_value(SCENARIOS["blue_whale_wind_lot5b_2026"]).run()
    assert not page.exception
    assert [button.label for button in page.button] == ["Run sensitivity"]
    page.text_input[0].set_value("no/such/scenario.yaml").run()
    assert not page.exception
    assert "could not be read" in page.error[0].value
