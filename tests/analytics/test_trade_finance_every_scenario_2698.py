"""Trade finance on every committed scenario, not on one project (#2698).

The expected figures are worked out here from each scenario's own YAML, not read back from
the modules under test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.trade_finance_assessment import assess
from analytics.trade_finance_postcod import replay
from app.reports.trade_finance_annexure import compute, equipment_text
from app.reports.trade_finance_extended_emit import compute_extension
from finance.capex_price_basis import UnappliedCapexPriceBasisError
from finance.trade_finance import evaluate_synthetic_quote, load_synthetic_quote
from finance.trade_finance_procurement import (
    EquipmentLineError,
    back_to_back_amounts,
    equipment_line,
    funded_credit_amounts,
    share_usd,
    size_placeholder,
)
from finance.trade_finance_structures import from_security, funded_credit

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / "conf" / "trade_finance_assessment_2060.yaml"
EXTENDED = ROOT / "conf" / "trade_finance_extended_2060.yaml"
QUOTE = ROOT / "conf" / "trade_finance_synthetic_2060.json"
LINE = "wtg_supply_usd"


def _capex(path: Path) -> Any:
    """The capital cost as written, or None for a file that is not one project."""
    try:
        raw = yaml.safe_load(path.read_text("utf-8"))
    except yaml.YAMLError:
        return None
    return raw.get("capex") if isinstance(raw, dict) else None


ALL = {
    path.name: capex
    for path in sorted((ROOT / "scenarios").glob("*.yaml"))
    if isinstance(capex := _capex(path), dict)
}
WITH_TURBINES = [
    name for name, capex in ALL.items() if LINE in (capex.get("breakdown") or {})
]
WITHOUT = [name for name in ALL if name not in WITH_TURBINES]


def _settings(tmp_path: Path, source: Path) -> Path:
    cfg = yaml.safe_load(source.read_text("utf-8"))
    if "monte_carlo" in cfg:
        cfg["monte_carlo"]["trials"] = 2
    else:
        cfg["trials"] = 2
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(cfg), "utf-8")
    return path


def test_the_committed_settings_name_no_project() -> None:
    for path in (SETTINGS, EXTENDED):
        cfg = yaml.safe_load(path.read_text("utf-8"))
        assert "scenario" not in cfg
        amounts = [
            key
            for block in ("back_to_back", "funded_credit")
            for key in cfg[block]
            if key.endswith("_usd")
        ]
        assert amounts == []


def test_the_scenarios_cover_several_projects() -> None:
    assert len(WITH_TURBINES) >= 12
    projects = {name.split("_")[0] for name in WITH_TURBINES}
    assert {"blue", "dutchbay", "kalpitiya", "mullikulam"} <= projects
    assert len(WITHOUT) >= 19


@pytest.mark.parametrize("name", WITH_TURBINES)
def test_every_scenario_with_a_turbine_cost_is_assessed(
    name: str, tmp_path: Path
) -> None:
    got = compute(
        _settings(tmp_path, SETTINGS), repo_root=ROOT, scenario=f"scenarios/{name}"
    )
    stated = ALL[name]["breakdown"][LINE]
    basis = ALL[name].get("price_basis")
    line = got["equipment_line"]["usd"]
    if basis is None:
        assert line == stated
    else:
        # The price date is not after the construction draws, so the line can only grow.
        assert stated <= line < 1.6 * stated
    shipment = got["shipment_usd"]
    assert shipment == pytest.approx(0.20 * line, abs=0.01)
    confirmed = shipment * (0.005 + 0.02 + 0.0025) + 10_000
    by_name = {c["name"]: c["incremental_buyer_cost_usd"] for c in got["cases"]}
    assert by_name == pytest.approx(
        {
            "confirmed_lc": confirmed,
            "back_to_back_lc": shipment * 0.025,
            "funded_credit": confirmed + shipment / 2 * (0.08 + 0.005),
        },
        abs=0.05,
    )
    assert got["scenario"] == f"scenarios/{name}"
    assert f"USD {line:,.0f}" in equipment_text(got)


@pytest.mark.parametrize("name", WITHOUT)
def test_a_scenario_without_a_turbine_cost_is_refused_with_the_reason(
    name: str,
) -> None:
    capex = {k: v for k, v in ALL[name].items() if k != "price_basis"}
    with pytest.raises(EquipmentLineError) as caught:
        equipment_line({"capex": capex}, LINE)
    breakdown = ALL[name].get("breakdown")
    if breakdown is None:
        assert "has no capex.breakdown" in str(caught.value)
    else:
        # It names the lines the scenario does have, so the reader can choose one.
        assert "epc_usd" in breakdown and "epc_usd" in str(caught.value)


@pytest.mark.parametrize(
    "name",
    [
        "example_a.yaml",
        "nso250_ltl_portfolio_base.yaml",
        "dutchbay_basecase_2025Q4.yaml",
    ],
)
def test_no_module_stops_with_a_bare_error(name: str, tmp_path: Path) -> None:
    scenario = f"scenarios/{name}"
    result: Any = evaluate_with_overrides(ROOT / scenario, return_full_result=True)
    base = from_security(
        evaluate_synthetic_quote(
            load_synthetic_quote(QUOTE), as_of=load_synthetic_quote(QUOTE).quote_date
        )
    )
    credit = funded_credit(
        base,
        draw_usd=1e6,
        annual_interest_pct=8,
        maturity_day=910,
        funding_fee_usd=5_000,
    )
    # Without a structure the scenario's own valuation is still replayed.
    assert assess(result, None, wbs_key=LINE, existing_fee_overlap_usd=0).name
    with pytest.raises(EquipmentLineError):
        assess(result, base, wbs_key=LINE, existing_fee_overlap_usd=0)
    with pytest.raises(EquipmentLineError):
        replay(
            result,
            credit,
            wbs_key=LINE,
            capitalize_security_fees=True,
            capitalize_funding_fee=True,
        )
    with pytest.raises(EquipmentLineError):
        compute(_settings(tmp_path, SETTINGS), repo_root=ROOT, scenario=scenario)
    with pytest.raises(EquipmentLineError):
        compute_extension(
            _settings(tmp_path, EXTENDED), repo_root=ROOT, scenario=scenario
        )


@pytest.mark.parametrize(
    "name", ["dutchbay_aggregate_123p5mw_2032.yaml", "dutchbay_lendercase_2025Q4.yaml"]
)
def test_the_extension_follows_the_scenario_it_is_given(
    name: str, tmp_path: Path
) -> None:
    got = compute_extension(
        _settings(tmp_path, EXTENDED), repo_root=ROOT, scenario=f"scenarios/{name}"
    )
    shipment = 0.20 * ALL[name]["breakdown"][LINE]
    assert got["shipment_usd"] == pytest.approx(shipment, abs=0.01)
    assert got["postcod"]["funded_principal_usd"] == pytest.approx(
        shipment / 2, abs=0.01
    )


def test_the_caller_and_the_settings_must_agree_on_the_scenario(tmp_path: Path) -> None:
    path = _settings(tmp_path, SETTINGS)
    with pytest.raises(ValueError, match="no scenario is named"):
        compute(path, repo_root=ROOT)
    cfg = yaml.safe_load(path.read_text("utf-8"))
    path.write_text(yaml.safe_dump({**cfg, "scenario": "scenarios/a.yaml"}), "utf-8")
    with pytest.raises(ValueError, match="the caller asks for"):
        compute(path, repo_root=ROOT, scenario="scenarios/b.yaml")


def test_another_equipment_line_can_be_named() -> None:
    config = {"capex": {"breakdown": {"pv_modules_usd": 4_000_000.0}}}
    line = equipment_line(config, "pv_modules_usd")
    quote = size_placeholder(load_synthetic_quote(QUOTE), line, 25)
    assert quote.terms.principal_usd == 1_000_000
    assert quote.quote_id == load_synthetic_quote(QUOTE).quote_id


@pytest.mark.parametrize(
    ("config", "key", "reason"),
    [
        ({}, LINE, "states no capital cost"),
        ({"capex": None}, LINE, "states no capital cost"),
        ({"capex": {"breakdown": {LINE: 0}}}, LINE, "cost above zero"),
        ({"capex": {"breakdown": {LINE: True}}}, LINE, "cost above zero"),
        ({"capex": {"breakdown": {LINE: float("nan")}}}, LINE, "cost above zero"),
        ({"capex": {"breakdown": {}}}, "financing_fees_usd", "loan's own fees"),
    ],
)
def test_unusable_cost_lines_are_refused(
    config: dict[str, Any], key: str, reason: str
) -> None:
    with pytest.raises(EquipmentLineError, match=reason):
        equipment_line(config, key)


def test_a_price_that_was_not_moved_to_the_draws_is_refused() -> None:
    capex = {"price_basis": {"price_year": 2026}, "breakdown": {LINE: 1.0}}
    with pytest.raises(UnappliedCapexPriceBasisError):
        equipment_line({"capex": capex}, LINE)


def test_shares_are_checked() -> None:
    for bad in (-1, 101, True, "20", float("nan"), None):
        with pytest.raises(ValueError, match="percentage from 0 to 100"):
            share_usd(bad, 100.0, "share")
    line = equipment_line({"capex": {"breakdown": {LINE: 100.0}}}, LINE)
    with pytest.raises(ValueError, match="shipment on wtg_supply_usd is zero"):
        size_placeholder(load_synthetic_quote(QUOTE), line, 0)
    with pytest.raises(ValueError, match="back_to_back must state exactly"):
        back_to_back_amounts({"upstream_fee_usd": 200_000}, 1.0)
    with pytest.raises(ValueError, match="funded_credit must state exactly"):
        funded_credit_amounts(None, 1.0)
