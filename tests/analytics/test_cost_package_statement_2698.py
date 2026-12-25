"""All 15 cost packages stated for any scenario, from its own cost lines (#2226, #2698)."""

from __future__ import annotations

from copy import deepcopy
from math import fsum
from pathlib import Path
from typing import Any

import pytest
import yaml

import analytics.cost_package_statement as cps
from analytics.cost_package_registers import (
    PACKAGES_PATH,
    PLACEHOLDER,
    SUPPLIED,
    CostPackageError,
)
from analytics.cost_package_statement import CAPEX, OPEX, cost_package_statement
from analytics.evaluation_v14 import evaluated_scenario_config
from finance.debt_v14 import _extract_capex_usd

ROOT = Path(__file__).resolve().parents[2]
MULLIKULAM = "mullikulam_2x50mw_mannar.yaml"
WIND_BATTERY = "blue_whale_wind_10mw_2032.yaml"
HYBRID = "dutchbay_hybrid_bess_2025Q4.yaml"
LEVIED = "dutchbay_lendercase_2025Q4.yaml"
ESCALATED = "blue_whale_wind_lot5b_2026.yaml"
BATTERY_ONLY = "nso250_ltl_unit_base.yaml"


def scenario(name: str) -> dict[str, Any]:
    out = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(out, dict)
    return out


def state(config: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return cost_package_statement(config, scenario_file="x.yaml", **kwargs)


def package(statement: dict[str, Any], number: int) -> dict[str, Any]:
    row = statement["packages"][number - 1]
    assert row["package"] == number
    return dict(row)


def shown(statement: dict[str, Any], kind: str) -> float:
    return fsum(
        row[kind]
        for part in ("packages", "shared", "not_in_a_package")
        for row in statement[part]
        if row.get(kind) is not None
    )


def _scenarios() -> list[str]:
    names = []
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(raw, dict):
            names.append(path.name)
    return names


@pytest.mark.parametrize("name", _scenarios())
def test_every_scenario_states_all_15_and_adds_up_to_its_own_cost(name: str) -> None:
    config = scenario(name)
    before = deepcopy(config)
    result = state(config)
    assert config == before
    assert [r["package"] for r in result["packages"]] == list(range(1, 16))
    assert {r["status"] for r in result["packages"]} == {PLACEHOLDER}
    assert result["finance_eligible"] is False
    try:
        priced = evaluated_scenario_config(config)
        financed = _extract_capex_usd(priced)
    except ValueError:  # a file that holds no project cost
        assert result["totals"][CAPEX] is None
        assert result["financed_capital_cost_usd"] is None
        return
    # The debt engine's own figure, not one worked out by the statement.
    assert result["financed_capital_cost_usd"] == pytest.approx(financed, abs=0.02)
    assert shown(result, CAPEX) == pytest.approx(result["totals"][CAPEX], abs=0.01)
    opex = (priced.get("opex") or {}).get("usd_per_year")
    if opex is None:  # nothing the cash flow reads, which it takes as nought
        assert not result["totals"][OPEX]
    else:
        assert result["totals"][OPEX] == pytest.approx(opex)
        assert shown(result, OPEX) == pytest.approx(opex, abs=0.01)


def test_enough_scenarios_have_a_project_cost_for_the_check_above_to_mean_something() -> (
    None
):
    costed = [n for n in _scenarios() if state(scenario(n))["totals"][CAPEX]]
    assert len(costed) > 30


def test_a_line_for_one_package_is_stated_and_a_line_for_several_is_not_split() -> None:
    result = state(scenario(MULLIKULAM))
    civil = package(result, 3)
    assert civil["basis"] == cps.ONE
    assert civil[CAPEX] == 3_028_800 + 1_211_520
    assert civil["lines"] == [
        "capex.breakdown.foundation_usd",
        "capex.breakdown.site_preparation_usd",
    ]
    turbine, transport = package(result, 1), package(result, 2)
    for row in (turbine, transport):
        assert row["basis"] == cps.SHARED and row[CAPEX] is None
        assert row["shared_lines"] == ["capex.breakdown.wtg_supply_usd"]
    supply = result["shared"][0]
    assert supply[CAPEX] == 43_539_000 and supply["packages"] == [1, 2]
    assert package(result, 6)["basis"] == cps.NOT_IN_PLANT
    assert package(result, 15)["basis"] == cps.NOT_STATED


def test_a_scenario_with_only_a_total_invents_no_split() -> None:
    result = state(scenario("example_a.yaml"))
    assert all(r[CAPEX] is None and r[OPEX] is None for r in result["packages"])
    assert result["shared"] == []
    assert [
        (r["line"], r.get(CAPEX), r.get(OPEX)) for r in result["not_in_a_package"]
    ] == [
        ("capex.usd_total", 120_000_000.0, None),
        ("opex.usd_per_year", None, 10_000_000.0),
    ]


def test_the_battery_a_scenario_carries_into_its_results_is_its_own_package() -> None:
    result = state(scenario(WIND_BATTERY))
    assert package(result, 6)[CAPEX] == pytest.approx(500 * 140.74)
    assert package(result, 9)[OPEX] == pytest.approx(500 * 1.1 * 1.8)
    assert package(result, 5)[CAPEX] == 500_000  # the breakdown is kept beside it
    assert result["totals"][CAPEX] == pytest.approx(6_860_151 + 70_370)


def test_a_mixed_plant_states_each_technology_apart() -> None:
    config = scenario(HYBRID)
    technologies = config["generation"]["technologies"]
    result = state(config)
    assert package(result, 6)[CAPEX] == technologies["bess_1"]["capex_usd"]
    assert result["shared"][0]["line"] == "generation.technologies.wind.capex_usd"
    solar = result["not_in_a_package"][0]
    assert solar[CAPEX] == technologies["solar"]["capex_usd"]
    assert solar["reason"] == "none of the 15 packages covers it"


def test_a_plant_without_turbines_has_no_wind_package() -> None:
    result = state(scenario(BATTERY_ONLY))
    assert package(result, 1)["basis"] == cps.NOT_IN_PLANT
    assert package(result, 8)["basis"] == cps.NOT_IN_PLANT
    assert package(result, 6)["basis"] == cps.NOT_STATED
    solar = state(scenario("dutchbay_solar_only_2025Q4.yaml"))
    assert package(solar, 8)[OPEX] is None and package(solar, 9)[OPEX] is None
    rows = {r["line"]: r["reason"] for r in solar["not_in_a_package"]}
    assert rows["opex.breakdown.om_contract_usd"] == "none of the 15 packages covers it"


def test_import_charges_and_escalation_are_shown_apart_from_the_stated_cost() -> None:
    levied = state(scenario(LEVIED))
    added = package(levied, 11)["added_by_the_model_usd"]
    assert added > 0 and package(levied, 14)["added_by_the_model_usd"] is None
    assert levied["financed_capital_cost_usd"] == pytest.approx(151_407_200 + added)

    escalated = state(scenario(ESCALATED))
    later = package(escalated, 14)["added_by_the_model_usd"]
    assert later > 0 and package(escalated, 11)["added_by_the_model_usd"] is None
    assert escalated["financed_capital_cost_usd"] == pytest.approx(
        escalated["totals"][CAPEX] + later
    )


def test_an_unknown_line_and_a_total_above_its_lines_are_listed() -> None:
    config = scenario(MULLIKULAM)
    config["capex"]["breakdown"]["visitor_centre_usd"] = 100_000
    config["capex"]["usd_total"] += 350_000
    rows = {r["line"]: r for r in state(config)["not_in_a_package"]}
    assert rows["capex.breakdown.visitor_centre_usd"] == {
        "line": "capex.breakdown.visitor_centre_usd",
        CAPEX: 100_000,
        "reason": "this cost line is not in the list of known lines",
    }
    assert rows["the rest of the total"][CAPEX] == pytest.approx(250_000)


def test_a_running_cost_stated_in_another_place_is_not_missed() -> None:
    config = scenario("example_a.yaml")
    del config["opex"]
    config["costs"] = {"opex_usd_per_year": 9_000_000}
    result = state(config)
    assert result["totals"][OPEX] == 9_000_000
    rest = result["not_in_a_package"][-1]
    assert rest["line"] == "the rest of the total" and rest[OPEX] == 9_000_000


def test_a_cost_in_rupees_is_stated_in_dollars() -> None:
    config = {
        "fx": {"start_lkr_per_usd": 317.25},
        "timeline": {"construction_years": 2},
        "capex": {
            "input": {
                "currency": "LKR",
                "amount": 6_345_000.0,
                "price_date": "2026-02-01",
                "financial_close_date": "2027-01-10",
                "conversion": {
                    "rate_lkr_per_usd": 317.25,
                    "date": "2027-01-10",
                    "source": "test quotation",
                    "basis": "financial_close",
                },
            }
        },
    }
    result = state(config)
    assert result["totals"] == {CAPEX: pytest.approx(20_000), OPEX: None}
    assert [r["line"] for r in result["not_in_a_package"]] == ["capex.usd_total"]


def test_a_supplied_register_changes_the_label_and_not_the_amounts() -> None:
    config = scenario(MULLIKULAM)
    registers = {"packages": [{"package": 3, "status": SUPPLIED}]}
    plain, labelled = state(config), state(config, registers=registers)
    assert package(labelled, 3)["status"] == SUPPLIED
    assert package(labelled, 4)["status"] == PLACEHOLDER
    labelled["packages"][2]["status"] = PLACEHOLDER
    assert labelled == plain


def test_a_statement_that_does_not_add_up_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = state(scenario(MULLIKULAM))
    kept = [p for p in cps.load_cost_packages() if p.number != 3]
    with monkeypatch.context() as patch:
        patch.setattr(cps, "load_cost_packages", lambda: kept)
        with pytest.raises(CostPackageError, match="the packages show"):
            state(scenario(MULLIKULAM))
    result["packages"][2][CAPEX] += 1
    with pytest.raises(CostPackageError, match="the packages show"):
        cps._check_adds_up(result)
    result["totals"][CAPEX] = None
    with pytest.raises(CostPackageError, match="the scenario states none"):
        cps._check_adds_up(result)


@pytest.mark.parametrize("wrong", [[3, 3], [16], 3])
def test_a_malformed_list_of_lines_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: Any
) -> None:
    raw = yaml.safe_load(PACKAGES_PATH.read_text(encoding="utf-8"))
    raw["scenario_lines"]["foundation_usd"] = wrong
    path = tmp_path / "packages.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setattr(cps, "PACKAGES_PATH", path)
    cps._mapping.cache_clear()
    try:
        with pytest.raises(CostPackageError, match="foundation_usd must list"):
            state(scenario(MULLIKULAM))
    finally:
        cps._mapping.cache_clear()


def test_the_list_names_no_project_and_covers_every_committed_cost_line() -> None:
    lines, _ = cps._mapping()
    text = " ".join(lines).lower()
    for project in ("blue_whale", "dutchbay", "mullikulam", "kalpitiya", "nso"):
        assert project not in text
    for name in _scenarios():
        for row in state(scenario(name))["not_in_a_package"]:
            assert "not in the list of known lines" not in row["reason"], (name, row)


@pytest.mark.parametrize("name", [MULLIKULAM, WIND_BATTERY])
def test_the_run_reports_the_statement(name: str) -> None:
    from run_full_pipeline_v14 import _run_cost_package_statement

    path = ROOT / "scenarios" / name
    result = _run_cost_package_statement(path, name, None)
    assert result == cost_package_statement(scenario(name), scenario_file=name)


def test_costs_that_cannot_be_listed_do_not_stop_the_run(tmp_path: Path) -> None:
    from run_full_pipeline_v14 import _run_cost_package_statement

    config = scenario(MULLIKULAM)
    config["opex"]["usd_per_year"] = "unknown"
    path = tmp_path / "s.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = _run_cost_package_statement(path, "s.yaml", None)
    assert result["status"] == "not available" and result["reason"]
    assert result["finance_eligible"] is False
