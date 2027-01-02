"""An amount or rate that cannot be read, or cannot be true, stops the run.

On main at ca5ed8c0 each input below ran without a message and moved the result, almost
always upwards: ``project.curtailment_pct: -5`` took the lender case's project IRR from
-0.61% to +27.56%, and an unreadable haircut or escalation counted as zero.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.core.metrics import calculate_scenario_kpis
from analytics.evaluation_v14 import evaluate_with_overrides
from finance.bess_revenue import resolve_bess_specs
from finance.cashflow_v14_params import _build_cashflow_params, validate_parameters
from finance.wacc_v14 import wacc_drives_discount_rate

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
HYBRID = "blue_whale_hybrid_lot5b_2026.yaml"
HYDRO = "nepal_mini_hydro_screening.yaml"
PROJECTS = (LENDER, HYBRID, HYDRO)
UNREADABLE = ("2.5%", "2,5", True, float("nan"), float("inf"))
RATES = (
    "project.grid_loss_pct",
    "project.curtailment_pct",
    "project.grid_outage_pct",
    "statutory.success_fee_pct",
    "statutory.env_surcharge_pct",
    "statutory.social_services_levy_pct",
    "risk_adjustment.cfads_haircut_pct",
)


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _with(name: str, key: str, value: Any) -> dict[str, Any]:
    config = _config(name)
    node = config
    *sections, leaf = key.split(".")
    for section in sections:
        if not isinstance(node.get(section), dict):
            node[section] = {}
        node = node[section]
    node[leaf] = value
    return config


def _run(tmp_path: Path, config: dict[str, Any]) -> Any:
    path = tmp_path / "case.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return evaluate_with_overrides(str(path), return_full_result=True)


# --- losses, levies, fees and haircuts -----------------------------------------------


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("key", RATES)
@pytest.mark.parametrize("value", [*UNREADABLE, -5, -0.02, 250])
def test_a_bad_loss_levy_or_haircut_is_refused_and_named(
    name: str, key: str, value: Any
) -> None:
    config = _with(name, key, value)
    with pytest.raises(ValueError, match=key.rsplit(".", 1)[1]):
        _build_cashflow_params(config)
    with pytest.raises(ValueError, match="validation failed"):
        validate_parameters(config)


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("value", [*UNREADABLE, -5, -0.6, 250])
def test_a_bad_opex_escalation_is_refused(name: str, value: Any) -> None:
    config = _with(name, "opex.escalation_pct", value)
    config["opex"].pop("currency_split", None)
    with pytest.raises(ValueError, match="opex.escalation_pct"):
        _build_cashflow_params(config)
    with pytest.raises(ValueError, match="opex.escalation_pct"):
        validate_parameters(config)


def test_falling_opex_and_stated_losses_are_still_read() -> None:
    config = _with(LENDER, "opex.escalation_pct", -0.02)
    config["project"]["curtailment_pct"] = 5
    config["project"]["grid_outage_pct"] = "1.5"
    params = _build_cashflow_params(config)
    assert params.opex_escalation_pct == pytest.approx(-0.02)
    assert params.curtailment_pct == pytest.approx(0.05)
    assert params.grid_outage_pct == pytest.approx(0.015)


@pytest.mark.parametrize(
    ("name", "key", "value"),
    [
        (LENDER, "project.curtailment_pct", -5),
        (LENDER, "risk_adjustment.cfads_haircut_pct", float("nan")),
        (HYBRID, "opex.escalation_pct", "2%"),
        (HYDRO, "statutory.success_fee_pct", -2),
    ],
)
def test_the_whole_pipeline_stops(
    tmp_path: Path, name: str, key: str, value: Any
) -> None:
    config = _with(name, key, value)
    with pytest.raises(Exception, match=key.rsplit(".", 1)[1]):
        _run(tmp_path, config)


def test_an_unreadable_opening_exchange_rate_does_not_become_the_default() -> None:
    config = _with(LENDER, "tariff", {"usd_per_mwh": 60})
    config["fx"]["start_lkr_per_usd"] = "300,5"
    with pytest.raises(ValueError, match="fx.start_lkr_per_usd"):
        _build_cashflow_params(config)


# --- technology blocks ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("capacity_mw", -9.5),
        ("capacity_mw", True),
        ("capacity_mw", "9.5 MW"),
        ("capacity_factor", -0.1),
        ("capacity_factor", 1.2),
        ("capacity_factor", float("nan")),
    ],
)
@pytest.mark.parametrize("technology", ["wind", "solar"])
def test_a_bad_technology_block_is_refused(
    tmp_path: Path, technology: str, field: str, value: Any
) -> None:
    config = _with(HYBRID, f"generation.technologies.{technology}.{field}", value)
    with pytest.raises(Exception, match=rf"{technology}'\]\.{field}"):
        _run(tmp_path, config)


def test_a_negative_block_cannot_hide_behind_a_larger_one(tmp_path: Path) -> None:
    config = _config(HYBRID)
    blocks = config["generation"]["technologies"]
    wind, solar = blocks["wind"], blocks["solar"]
    moved = 2 * wind["capacity_mw"] * wind["capacity_factor"]
    wind["capacity_mw"] = -wind["capacity_mw"]
    solar["capacity_mw"] += moved / solar["capacity_factor"]
    with pytest.raises(Exception, match=r"wind'\]\.capacity_mw=-9.5 must be 0 or more"):
        _run(tmp_path, config)


# --- battery cycles ------------------------------------------------------------------


def _battery(name: str) -> str:
    blocks = _config(name)["generation"]["technologies"]
    return next(k for k, v in blocks.items() if v.get("type") == "bess")


BATTERY_PROJECTS = (HYBRID, "blue_whale_solar_bess_lot5b_2026.yaml")


@pytest.mark.parametrize("name", BATTERY_PROJECTS)
@pytest.mark.parametrize("value", [*UNREADABLE, 0, -365])
def test_bad_battery_cycles_are_refused(name: str, value: Any) -> None:
    key = f"generation.technologies.{_battery(name)}.revenue.cycles_per_year"
    with pytest.raises(ValueError, match="cycles_per_year"):
        resolve_bess_specs(_with(name, key, value))


@pytest.mark.parametrize("name", BATTERY_PROJECTS)
def test_more_cycles_than_fit_in_a_year_give_a_warning(
    name: str, caplog: pytest.LogCaptureFixture
) -> None:
    battery = _battery(name)
    config = _config(name)
    block = config["generation"]["technologies"][battery]
    limit = 8784.0 / (2 * block["duration_h"])
    block["revenue"]["cycles_per_year"] = limit * 0.999
    specs = resolve_bess_specs(config)
    assert specs is not None
    assert specs[0]["cycles_per_year"] == pytest.approx(limit * 0.999)
    assert "does not fit in a year" not in caplog.text
    block["revenue"]["cycles_per_year"] = limit * 1.001
    resolve_bess_specs(config)
    assert "does not fit in a year" in caplog.text


# --- equity amounts and withholding --------------------------------------------------


@pytest.mark.parametrize("name", [LENDER, HYBRID])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("equity_investment_usd", "60,000,000"),
        ("equity_investment_usd", True),
        ("equity_investment_usd", -1.0),
        ("terminal_value_usd", "10,000,000"),
        ("default_equity_investment_usd", float("nan")),
    ],
)
def test_a_bad_equity_amount_is_refused(
    tmp_path: Path, name: str, field: str, value: Any
) -> None:
    config = _with(name, f"equity_distribution.{field}", value)
    with pytest.raises(Exception, match=field):
        _run(tmp_path, config)


@pytest.mark.parametrize("value", ["15%", True, -0.15, 15, float("nan")])
@pytest.mark.parametrize(
    "field", ["wht_on_dividends", "wht_on_interest_to_nonresidents"]
)
def test_a_bad_withholding_rate_is_refused_without_a_country_pack(
    field: str, value: Any
) -> None:
    from finance.equity_distribution_v14_hydra import _build_distribution_config

    config = _config(LENDER)
    config["project"].pop("jurisdiction", None)
    config.pop("jurisdiction", None)
    config["tax"].update({"wht_on_dividends_enabled": True, field: value})
    config["tax"]["wht_on_interest_enabled"] = True
    config["tax"].setdefault("wht_on_interest_to_nonresidents", 0.1)
    with pytest.raises(ValueError, match=field):
        _build_distribution_config(config)


# --- the WACC switch -----------------------------------------------------------------


@pytest.mark.parametrize("name", PROJECTS)
@pytest.mark.parametrize("value", ["false", "true", 0, 1, "no"])
def test_the_wacc_switch_must_be_true_or_false(
    tmp_path: Path, name: str, value: Any
) -> None:
    config = _with(name, "wacc.drives_discount_rate", value)
    with pytest.raises(Exception, match="wacc.drives_discount_rate"):
        _run(tmp_path, config)
    with pytest.raises(ValueError, match="wacc.drives_discount_rate"):
        calculate_scenario_kpis(
            config=copy.deepcopy(config), annual_rows=[], debt_result={}
        )


def test_the_wacc_switch_reads_true_false_and_absent() -> None:
    assert wacc_drives_discount_rate({"drives_discount_rate": True}) is True
    assert wacc_drives_discount_rate({"drives_discount_rate": False}) is False
    assert wacc_drives_discount_rate({}) is False
