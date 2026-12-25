"""Results before and after a grid study's curtailment, for any scenario (#1078)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

from analytics.contracts_v14 import CurtailmentShareResult
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.evidence_document import NOT_AVAILABLE, UNANSWERED
from analytics.grid import curtailment_finance_case as case_module
from analytics.grid.curtailment_finance_case import (
    BATTERY_SALES_NOTE,
    CONFIG_KEY,
    DOCUMENTS,
    LABEL_PLACEHOLDER,
    LABEL_SUPPLIED,
    CurtailmentCaseError,
    case_enabled,
    check_documents,
    curtailment_finance_case,
)
from analytics.grid.feeder_package import (
    PACKAGE_SCHEMA,
    SOURCE_FIELDS,
    FeederPackage,
    build_feeder_package,
    load_feeder_items,
    run_feeder_study,
    supplied_items,
)
from analytics.run_intake import load_intake_catalog
from run_full_pipeline_v14 import _run_feeder_data

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
WIND = "blue_whale_wind_lot5b_2026.yaml"
HYBRID = "blue_whale_hybrid_lot5b_2026.yaml"
BUILD_ONLY = "kolonnawa_epc_100mw.yaml"
BATTERY = "ceb_bess_10mw_capacity_charge.yaml"
SELLING_BATTERY = "ceb_solar_bess_nightpeak_10mw.yaml"
CAPACITY_HYBRID = "dutchbay_hybrid_bess_2025Q4.yaml"
#: Small enough to work out by hand from their own YAML files.
SIMPLE = ("good_unit_test.yaml", "example_a.yaml", "test_base_scenario.yaml")
TODAY = date(2026, 12, 25)
KPIS = ("project_irr", "equity_irr", "project_npv", "min_dscr")


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _package(
    folder: Path,
    scenario: str,
    items: dict[str, dict[str, Any]],
) -> FeederPackage:
    """The scenario's package with some items supplied, each with its document."""
    placeholder = build_feeder_package(_config(scenario), scenario=scenario)
    document = folder / "letter.pdf"
    document.write_bytes(b"signed letter")
    digest = hashlib.sha256(document.read_bytes()).hexdigest()
    raw = {
        "schema": PACKAGE_SCHEMA,
        "scenarios": [scenario],
        "items": {
            item_id: {
                "status": "real",
                "values": {
                    name: list(value) if isinstance(value, tuple) else value
                    for name, value in placeholder.items[item_id].values.items()
                }
                | changed,
                "source": {
                    name: "2026-12-01" if name.endswith("date") else f"some {name}"
                    for name in SOURCE_FIELDS
                },
                "evidence": {"path": str(document), "sha256": digest},
            }
            for item_id, changed in items.items()
        },
    }
    path = folder / "feeder.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    pin = (str(path), hashlib.sha256(path.read_bytes()).hexdigest())
    supplied = supplied_items(
        {}, scenario=scenario, on=TODAY, package=(Path(pin[0]), pin[1])
    )
    return build_feeder_package(_config(scenario), scenario=scenario, supplied=supplied)


def _limited(folder: Path, scenario: str, share: float) -> FeederPackage:
    """The plant may export only this share of its size."""
    limit = share * _config(scenario)["project"]["capacity_mw"]
    return _package(folder, scenario, {"export_limit": {"export_limit_mw": limit}})


def _case(
    scenario: str, package: FeederPackage, study: CurtailmentShareResult
) -> dict[str, Any]:
    return curtailment_finance_case(
        _config(scenario), enabled=True, package=package, study=study, answers={}
    )


def _run(config: dict[str, Any]) -> dict[str, Any]:
    result = evaluate_with_overrides(raw_config=config, return_full_result=True)
    assert isinstance(result, dict)
    return result


# --- the figures, against calculations that do not use the module ----------------------


def _root(series: list[float]) -> float:
    """The rate at which a series is worth nothing, by halving the interval."""
    low, high = -0.5, 2.0
    for _ in range(200):
        middle = (low + high) / 2
        worth = math.fsum(cash / (1 + middle) ** t for t, cash in enumerate(series))
        low, high = (middle, high) if worth > 0 else (low, middle)
    return low


def _by_hand(config: dict[str, Any], curtailed: float) -> dict[str, float]:
    """Every figure except the equity return, from the scenario's own facts."""
    project, tax, terms = config["project"], config["tax"], config["Financing_Terms"]
    capex, opex = config["capex"]["usd_total"], config["opex"]["usd_per_year"]
    rate = terms["rates"]["usd_nominal"]
    debt = terms["debt_ratio"] * capex
    first_draw = terms["debt_drawdown_pct"][0] * debt
    first_interest = first_draw * rate
    owed = debt + first_interest + (debt + first_interest) * rate
    payment = owed * rate / (1 - (1 + rate) ** -terms["tenor_years"])

    first_fx = config["fx"]["start_lkr_per_usd"]
    depreciation = capex * first_fx / tax["depreciation_years"]
    building = terms["construction_periods"]
    energy: list[float] = []
    revenue: list[float] = []
    cash: list[float] = []
    cover: list[float] = []
    balance = owed * (1 + rate) - payment  # the first loan year falls before operation
    for year in range(project["life_years"]):
        kwh = (
            project["capacity_mw"]
            * 1000
            * 8760
            * project["capacity_factor_pct"]
            / 100
            * (1 - project["degradation_pct"] / 100) ** year
            * (1 - project["grid_loss_pct"] / 100)
            * (1 - curtailed)
        )
        # The rupee has been falling since construction began.
        fallen = (1 + config["fx"]["annual_depr"]) ** (year + building)
        fx = first_fx * fallen
        lkr = kwh * config["tariff"]["lkr_per_kwh"]
        margin = lkr - opex * fx
        taxed = year >= tax["tax_holiday_years"]
        share = tax["corporate_tax_rate"] if taxed else 0.0
        kept = (1 - config["risk"]["haircut_pct"] / 100) / fx
        energy.append(kwh / 1000)
        revenue.append(lkr / fx)
        cash.append((margin - share * (margin - depreciation)) * kept)
        if balance > 1.0:
            interest = balance * rate
            relieved = margin - depreciation - interest * fx
            cover.append((margin - share * relieved) * kept / payment)
            balance += interest - payment
    discount = config["returns"]["project_discount_rate"]
    # The capex is paid at the start, and the income follows construction.
    series = [-float(capex), *[0.0] * building, *cash]
    return {
        "year_1_energy_mwh": energy[0],
        "lifetime_energy_mwh": math.fsum(energy),
        "year_1_revenue_usd": revenue[0],
        "lifetime_revenue_usd": math.fsum(revenue),
        "project_irr": _root(series),
        "project_npv": math.fsum(c / (1 + discount) ** t for t, c in enumerate(series)),
        "min_dscr": min(cover),
    }


@pytest.mark.parametrize("scenario", SIMPLE)
def test_the_figures_match_a_hand_calculation(tmp_path: Path, scenario: str) -> None:
    pytest.importorskip("opendssdirect")
    package = _limited(tmp_path, scenario, 0.7)
    made = package.value("time_series.generation_mw")
    limit = package.value("export_limit.export_limit_mw")
    lost = math.fsum(max(mw - limit, 0.0) for mw in made) / math.fsum(made)
    assert lost > 0.01
    found = _case(scenario, package, run_feeder_study(package))
    config = _config(scenario)
    before, after = _by_hand(config, 0.0), _by_hand(config, lost)
    for name, value in before.items():
        row = found["figures"][name]
        assert row["before"] == pytest.approx(value, rel=1e-6), name
        assert row["after"] == pytest.approx(after[name], rel=1e-6), name
        assert row["change"] == row["after"] - row["before"] < 0.0


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_a_smaller_capacity_factor_gives_the_same_results(
    tmp_path: Path, scenario: str
) -> None:
    """The second route: the plant makes less, and nothing is curtailed."""
    pytest.importorskip("opendssdirect")
    package = _limited(tmp_path, scenario, 0.8)
    study = run_feeder_study(package)
    assert study.self_curtailed_pct is not None and study.self_curtailed_pct > 1.0
    found = _case(scenario, package, study)
    config = _config(scenario)
    plain = _run(config)["kpis"]
    left = 1.0 - study.self_curtailed_pct / 100.0
    config["project"]["capacity_factor"] *= left
    if "generation" in config:  # the wind block, where a scenario has one, comes first
        config["generation"]["technologies"]["wind"]["capacity_factor"] *= left
    smaller = _run(config)["kpis"]
    for name in KPIS:
        row = found["figures"][name]
        assert row["before"] == plain[name]
        assert row["after"] == pytest.approx(smaller[name], rel=1e-7, abs=1e-6), name
        assert row["label"] == LABEL_PLACEHOLDER
    assert found["finance_eligible"] is False
    assert found["study"]["classification"] == "placeholder"


# --- what the study may and may not do --------------------------------------------------


@pytest.mark.parametrize("scenario", [LENDER, WIND, HYBRID])
def test_no_effect_is_reported_as_exactly_none(scenario: str) -> None:
    """The placeholder's export limit is the plant's own size, so it curtails nothing."""
    pytest.importorskip("opendssdirect")
    config = _config(scenario)
    package = build_feeder_package(config, scenario=scenario)
    found = _case(scenario, package, run_feeder_study(package))
    assert found["effect"] == "none"
    assert found["loss"]["added_by_study"] == 0.0
    assert {row["change"] for row in found["figures"].values()} == {0.0}
    assert found["study"]["plant_mw"] == config["project"]["capacity_mw"]
    assert found["study"]["reaches_plant_output"] is True


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_paid_orders_take_nothing_off_the_results(
    tmp_path: Path, scenario: str
) -> None:
    pytest.importorskip("opendssdirect")
    plant = _config(scenario)["project"]["capacity_mw"]
    steps = len(
        build_feeder_package(_config(scenario), scenario=scenario).value(
            "time_series.generation_mw"
        )
    )
    package = _package(
        tmp_path,
        scenario,
        {"dispatch_schedule": {"instructed_mw": [0.1 * plant] * steps}},
    )
    found = _case(scenario, package, run_feeder_study(package))
    assert found["study"]["deemed_paid_mwh"] > 0.0
    assert found["study"]["plant_curtailed_mwh"] == 0.0
    assert found["effect"] == "none"
    assert {row["change"] for row in found["figures"].values()} == {0.0}


def _study(package: FeederPackage) -> CurtailmentShareResult:
    pytest.importorskip("opendssdirect")
    study: CurtailmentShareResult = run_feeder_study(package)
    return study


@pytest.mark.parametrize(
    ("scenario", "says"),
    [(BATTERY, "no generated energy"), (BUILD_ONLY, "only builds")],
)
def test_a_scenario_that_sells_no_energy_says_so(scenario: str, says: str) -> None:
    package = build_feeder_package(_config(scenario), scenario=scenario)
    found = _case(scenario, package, _study(package))
    assert found["applies"] is False
    assert says in found["reason"]
    assert "figures" not in found


@pytest.mark.parametrize(
    ("scenario", "applies", "sells"),
    [
        (SELLING_BATTERY, False, True),
        (BATTERY, False, False),
        (HYBRID, True, True),
        (CAPACITY_HYBRID, True, False),
    ],
)
def test_a_battery_that_sells_energy_is_told_what_is_not_covered(
    scenario: str, applies: bool, sells: bool
) -> None:
    package = build_feeder_package(_config(scenario), scenario=scenario)
    found = _case(scenario, package, _study(package))
    assert found["applies"] is applies
    said = " ".join(found["notes"]) if applies else found["reason"]
    assert (BATTERY_SALES_NOTE in said) is sells


@pytest.mark.parametrize("scenario", [SELLING_BATTERY, HYBRID])
def test_the_engine_keeps_the_battery_income_as_the_note_says(scenario: str) -> None:
    config = _config(scenario)
    income = []
    for pct in (0.0, 0.5):
        config["project"]["curtailment_pct"] = pct
        result = evaluate_with_overrides(raw_config=config, return_full_result=True)
        income.append([row["bess_revenue_lkr"] for row in result["annual_rows"]])
    assert income[0] == income[1] and income[0][0] > 0


def test_curtailment_already_in_the_scenario_is_kept(tmp_path: Path) -> None:
    package = _limited(tmp_path, LENDER, 0.8)
    study = _study(package)
    config = _config(LENDER)
    config["project"]["curtailment_pct"] = 0.1
    found = curtailment_finance_case(
        config, enabled=True, package=package, study=study, answers={}
    )
    added = found["loss"]["added_by_study"]
    assert found["loss"]["scenario_curtailment"] == pytest.approx(0.1)
    assert found["loss"]["after"] == pytest.approx(1 - 0.9 * (1 - added))
    assert config["project"]["curtailment_pct"] == 0.1


def test_supplied_data_change_the_label_but_are_not_accepted(tmp_path: Path) -> None:
    every: dict[str, dict[str, Any]] = {
        item.id: {} for item in load_feeder_items().items
    }
    package = _package(tmp_path, WIND, every)
    found = _case(WIND, package, _study(package))
    assert {row["label"] for row in found["figures"].values()} == {LABEL_SUPPLIED}
    assert "not accepted" in LABEL_SUPPLIED
    assert found["finance_eligible"] is False


def _unsolved(study: CurtailmentShareResult) -> CurtailmentShareResult:
    assert study.qsts_solve_telemetry is not None
    telemetry = replace(study.qsts_solve_telemetry)
    object.__setattr__(telemetry, "nonconverged_steps", 3)
    return _with(study, "qsts_solve_telemetry", telemetry)


def _with(
    study: CurtailmentShareResult, name: str, value: Any
) -> CurtailmentShareResult:
    """A faulty study. The contract would refuse to build it, so it is forced."""
    changed = replace(study)
    object.__setattr__(changed, name, value)
    return changed


@pytest.mark.parametrize(
    ("fault", "says"),
    [
        (lambda study: None, "did not run"),
        (lambda study: _with(study, "ran", False), "did not run"),
        (lambda study: _with(study, "qsts_solve_telemetry", None), "did not run"),
        (_unsolved, "no solution at 3 of"),
        (lambda study: _with(study, "self_curtailed_pct", None), "below 100%"),
        (lambda study: _with(study, "self_curtailed_pct", math.nan), "below 100%"),
        (lambda study: _with(study, "self_curtailed_pct", -1.0), "below 100%"),
        (lambda study: _with(study, "self_curtailed_pct", 100.0), "below 100%"),
    ],
)
def test_an_incomplete_study_is_refused(
    fault: Callable[[CurtailmentShareResult], Any], says: str
) -> None:
    package = build_feeder_package(_config(WIND), scenario=WIND)
    with pytest.raises(CurtailmentCaseError, match=says):
        _case(WIND, package, fault(_study(package)))


def test_results_that_do_not_follow_the_loss_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _limited(tmp_path, WIND, 0.8)
    study = _study(package)
    same = case_module._results(_config(WIND))
    monkeypatch.setattr(case_module, "_results", lambda config: dict(same))
    with pytest.raises(CurtailmentCaseError, match="did not fall"):
        _case(WIND, package, study)


# --- the setting, the questions and the run ----------------------------------------------


@pytest.mark.parametrize(
    "block", [True, {}, {"enabled": "yes"}, {"enabled": 1}, {"enable": True}, None]
)
def test_a_faulty_setting_is_refused(block: object) -> None:
    with pytest.raises(CurtailmentCaseError, match=CONFIG_KEY):
        case_enabled({CONFIG_KEY: block})


def test_it_is_off_unless_a_scenario_asks() -> None:
    assert case_enabled({}) is False
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        assert CONFIG_KEY not in path.read_text(encoding="utf-8"), path.name


def _answer(path: Path, **changes: Any) -> dict[str, Any]:
    return {
        "issuer": "The engineer",
        "issue_date": "2026-12-01",
        "valid_until": "2099-12-01",
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "terms": {},
    } | changes


def test_documents_are_listed_and_never_accepted(tmp_path: Path) -> None:
    path = tmp_path / "study.pdf"
    path.write_bytes(b"study")
    answers = {
        "study": _answer(path),
        "engineering_review": NOT_AVAILABLE,
        "owner_decision": UNANSWERED,
    }
    check_documents(answers, on=TODAY)
    package = build_feeder_package(_config(WIND), scenario=WIND)
    found = curtailment_finance_case(
        _config(WIND), enabled=False, package=package, study=None, answers=answers
    )
    assert [row["source_text"] for row in found["documents"]] == [
        "Supplied document, not authenticated",
        "PLACEHOLDER: document not available",
        "PLACEHOLDER: question still open",
    ]
    assert not any(row["accepted"] for row in found["documents"])
    assert "figures" not in found and CONFIG_KEY in found["reason"]
    for answer, says in (
        (_answer(path, sha256="0" * 64), "SHA-256"),
        (_answer(path, valid_until="2026-12-02"), "expired"),
    ):
        with pytest.raises(CurtailmentCaseError, match=says):
            check_documents({"study": answer}, on=TODAY)
    with pytest.raises(CurtailmentCaseError, match="not a question"):
        check_documents({"approval": NOT_AVAILABLE}, on=TODAY)


def test_the_questions_match_the_documents_and_name_no_project() -> None:
    fields = [f for f in load_intake_catalog().fields if f.section == "grid_finance"]
    assert [f.id.partition(".")[2] for f in fields] == list(DOCUMENTS)
    text = (ROOT / "analytics/grid/curtailment_finance_case.py").read_text("utf-8")
    text += " ".join(f"{f.label} {f.asks}" for f in fields)
    assert not re.search(r"blue.?whale|dutch.?bay|kalpitiya|mannar", text, re.I)


def _pipeline(folder: Path, scenario: Path, answers: dict[str, Any]) -> Any:
    record = {
        "record_sha256": "r",
        "answers": {name: {"value": value} for name, value in answers.items()},
    }
    path = folder / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return _run_feeder_data(
        OmegaConf.create({}),
        {"status": "submitted", "path": str(path), "record_sha256": "r"},
        str(scenario),
    )


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_the_scenario_alone_switches_the_case_on(tmp_path: Path, scenario: str) -> None:
    pytest.importorskip("opendssdirect")
    text = (ROOT / "scenarios" / scenario).read_text(encoding="utf-8")
    path = tmp_path / scenario
    path.write_text(text, encoding="utf-8")
    assert _pipeline(tmp_path, path, {"grid_finance.study": UNANSWERED}) is None
    path.write_text(f"{text}\n{CONFIG_KEY}:\n  enabled: true\n", encoding="utf-8")
    result = _pipeline(tmp_path, path, {})(str(path))
    assert result["study"]["ran"] is True
    found = result["finance_case"]
    assert found["enabled"] is True and found["applies"] is True
    plain = _run(_config(scenario))["kpis"]
    assert found["figures"]["project_irr"]["before"] == plain["project_irr"]
    json.dumps(result)


def test_a_document_alone_is_reported_and_a_faulty_one_stops_the_run(
    tmp_path: Path,
) -> None:
    study = tmp_path / "study.pdf"
    study.write_bytes(b"study")
    scenario = ROOT / "scenarios" / WIND
    result = _pipeline(tmp_path, scenario, {"grid_finance.study": _answer(study)})(
        str(scenario)
    )
    assert result["study"] is None
    assert result["finance_case"]["enabled"] is False
    assert result["finance_case"]["documents"][0]["sha256"] is not None
    faulty = _answer(study, sha256="0" * 64)
    with pytest.raises(ValueError, match="SHA-256"):
        _pipeline(tmp_path, scenario, {"grid_finance.study": faulty})
