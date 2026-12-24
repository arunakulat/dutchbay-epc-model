"""Loan and power purchase terms: questions, overlay, evidence and report (#1629)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.lender_terms import (
    RECORDED,
    SECTION,
    USED,
    LenderTermsError,
    _sweeps,
    lender_term_rows,
    validate_block,
)
from analytics.run_intake import (
    RunIntakeError,
    apply_intake_to_plan,
    apply_intake_to_scenario,
    build_intake_record,
    list_scenarios,
    load_intake_catalog,
    present_terms,
    render_intake_html,
    synthetic_submission,
)
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from app.reports.report_model import _build_lender_terms
from finance.lender_terms_intake_guard import (
    LenderTermsCandidate,
    evaluate_lender_terms_intake_guard,
)

ROOT = Path(__file__).resolve().parents[2]
BLUE_WHALE = "blue_whale_wind_lot5b_2026.yaml"
TODAY = date(2027, 3, 1)
SITE = {"latitude": 7.5, "longitude": 80.2}


@pytest.fixture(scope="module")
def cat() -> Any:
    return load_intake_catalog()


@pytest.fixture(scope="module")
def blue_whale() -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / BLUE_WHALE).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _scenario(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _band(name: str, low: float, high: float) -> dict[str, float]:
    return {f"{name}_low": low, f"{name}_high": high}


def _record(cat: Any, scenario: dict[str, Any], **answers: Any) -> dict[str, Any]:
    sub = synthetic_submission(cat, BLUE_WHALE)
    sub["site_coordinates"] = SITE
    for name, value in answers.items():
        status = "not_available" if value == "not_available" else "provided"
        sub["answers"][f"{SECTION}.{name}"] = {"status": status, "value": value}
    return build_intake_record(sub, catalog=cat, scenario_config=scenario)


def _apply(
    cat: Any, scenario: dict[str, Any], **answers: Any
) -> tuple[dict[str, Any], list[str]]:
    return apply_intake_to_scenario(
        scenario, _record(cat, scenario, **answers), checked_on=TODAY
    )


def _document(folder: Path, **changes: Any) -> dict[str, Any]:
    file = folder / "terms.pdf"
    file.write_bytes(b"synthetic term sheet")
    return {
        "issuer": "Test Lender",
        "issue_date": "2027-02-01",
        "valid_until": "2027-04-01",
        "path": str(file),
        "sha256": hashlib.sha256(b"synthetic term sheet").hexdigest(),
        "terms": {},
        **changes,
    }


def _kpis(config: dict[str, Any]) -> dict[str, Any]:
    out = evaluate_with_overrides(raw_config=copy.deepcopy(config))
    assert isinstance(out, dict)
    return out


# --- questions -----------------------------------------------------------------------


def test_every_term_the_scope_names_is_asked(cat):
    names = {f.id.split(".")[1] for f in cat.fields if f.section == SECTION}
    assert names >= {
        "ppa",
        "term_sheet",
        "bind_downside",
        "downside_ratio",
        "target_dscr",
        "dsra_funding_form",
        "dsra_months",
        "rate_benchmark",
        "margin_bps",
        "rate_reset",
        "day_count",
        "fee_basis",
        "fee_source",
    }


def test_the_guards_four_questions_are_in_the_questionnaire(cat):
    receipt = evaluate_lender_terms_intake_guard(LenderTermsCandidate())
    labels = " ".join(f.label for f in cat.fields if f.section == SECTION)
    for question in receipt.owner_questions:
        assert question.decision_id in labels


def test_blue_whale_states_a_status_for_every_term_with_a_value(blue_whale):
    for row in lender_term_rows(blue_whale):
        if row.value is None:
            assert row.evidence == "Open: not stated"
        else:
            assert row.name in blue_whale["lender_terms"]["status"], row.name


def test_the_page_shows_each_present_value_and_its_status(cat, blue_whale):
    shown = present_terms(cat, blue_whale)
    assert shown["lender_terms.debt_ratio"] == "0.7. PLACEHOLDER"
    assert shown["lender_terms.tariff_lkr_per_kwh"].startswith("25.73. Published rate")
    assert shown["lender_terms.rate_benchmark"] == "Open: not stated"
    no_block = {k: v for k, v in blue_whale.items() if k != "lender_terms"}
    assert "source not stated" in present_terms(cat, no_block)["lender_terms.lkr_rate"]
    page = render_intake_html(cat, list_scenarios(ROOT / "scenarios"))
    assert '"present_terms"' in page


# --- nothing changes until someone answers -------------------------------------------


def test_open_and_accepted_answers_change_nothing(cat, blue_whale):
    record = _record(cat, blue_whale, ppa="not_available", term_sheet="not_available")
    record_sub = synthetic_submission(cat, BLUE_WHALE)
    record_sub["site_coordinates"] = SITE
    record_sub["answers"]["lender_terms.debt_ratio"] = {
        "status": "from_scenario",
        "value": 0.7,
    }
    accepted = build_intake_record(record_sub, catalog=cat, scenario_config=blue_whale)
    for rec in (record, accepted):
        patched, applied = apply_intake_to_scenario(blue_whale, rec, checked_on=TODAY)
        assert applied == []
        assert patched == blue_whale


def test_the_declared_terms_do_not_change_blue_whale_results(blue_whale):
    before = copy.deepcopy(blue_whale)
    del before["lender_terms"]
    for key in ("bind_downside", "downside_cfads_factor", "target_dscr_p90", "dsra"):
        del before["Financing_Terms"][key]
    assert _kpis(before) == _kpis(blue_whale)


def test_recorded_answers_do_not_hold_back_the_ann_run(cat, blue_whale):
    record = _record(cat, blue_whale, debt_ratio=0.6, cure_rights="Two a year")
    assert record["summary"]["deferred_answers"] == []
    assert record["summary"]["terms_recorded_only"] == ["lender_terms.cure_rights"]
    with pytest.raises(RunIntakeError, match="SyntheticJointMcPlan"):
        apply_intake_to_plan(object(), record)


# --- an answer reaches the run --------------------------------------------------------


@pytest.mark.parametrize(
    ("answers", "path", "kpi"),
    [
        (
            {"tariff_lkr_per_kwh": 30.0, **_band("tariff_lkr_per_kwh", 27.0, 33.0)},
            "tariff.lkr_per_kwh",
            "total_cfads_usd",
        ),
        ({"debt_ratio": 0.2}, "Financing_Terms.debt_ratio", "max_debt_usd"),
        ({"tenor_years": 10}, "Financing_Terms.tenor_years", "project_npv"),
        (
            {"interest_only_years": 2},
            "Financing_Terms.interest_only_years",
            "equity_irr",
        ),
        ({"lkr_rate": 0.1}, "Financing_Terms.rates.lkr_nominal", "max_debt_usd"),
        ({"target_dscr": 1.5}, "Financing_Terms.target_dscr", "max_debt_usd"),
        ({"bind_downside": True}, "Financing_Terms.bind_downside", "max_debt_usd"),
        (
            {"dsra_funding_form": "cash_at_close"},
            "Financing_Terms.dsra.funding_form",
            "equity_irr",
        ),
        ({"dsra_months": 12.0}, "Financing_Terms.reserves.dsra_months", "equity_irr"),
        ({"upfront_fee": 0.03}, "Financing_Terms.fees.upfront_pct", "project_npv"),
    ],
)
def test_a_used_answer_moves_the_results(cat, blue_whale, answers, path, kpi):
    patched, applied = _apply(cat, blue_whale, **answers)
    name, value = next(iter(answers.items()))
    assert applied == [f"lender_terms.{key}" for key in answers]
    node: Any = patched
    for part in path.split("."):
        node = node[part]
    assert node == value
    assert patched["lender_terms"]["status"][name] == "answered"
    assert _kpis(patched)[kpi] != _kpis(blue_whale)[kpi]
    assert blue_whale["lender_terms"]["status"][name] != "answered"


def test_the_covenant_answer_reaches_the_covenant_reader(cat, blue_whale):
    from analytics.mc.covenant import resolve_min_dscr_covenant

    patched, _ = _apply(cat, blue_whale, covenant_dscr=1.1)
    assert resolve_min_dscr_covenant(patched) == 1.1


def test_downside_terms_apply_with_the_switch(cat, blue_whale):
    base, _ = _apply(cat, blue_whale, bind_downside=True)
    ratio, _ = _apply(cat, blue_whale, bind_downside=True, downside_ratio=0.6)
    cover, _ = _apply(cat, blue_whale, bind_downside=True, downside_dscr=1.8)
    debts = [_kpis(c)["max_debt_usd"] for c in (base, ratio, cover)]
    assert debts[1] < debts[0] and debts[2] < debts[0]


def test_a_scenario_without_the_block_gains_it_with_the_answer(cat, blue_whale):
    scenario = {k: v for k, v in blue_whale.items() if k != "lender_terms"}
    record = _record(cat, scenario, debt_ratio=0.6)
    patched, _ = apply_intake_to_scenario(scenario, record, checked_on=TODAY)
    assert patched["lender_terms"] == {
        "status": {"debt_ratio": "answered"},
        "record_sha256": record["record_sha256"],
    }


# --- an answer that would be ignored is refused --------------------------------------


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ({"usd_rate": 0.05}, "no USD loan"),
        ({"dfi_rate": 0.05}, "no DFI loan"),
        ({"downside_ratio": 0.6}, "bind_downside"),
        ({"downside_dscr": 1.4}, "bind_downside"),
        ({"dsra_lc_fee": 0.02}, "letter_of_credit"),
        ({"dsra_funding_form": "letter_of_credit"}, "lc_fee_pct"),
        ({"tenor_years": 1}, "grace period"),
        ({"benchmark_rate": 0.09, "margin_bps": 300.0}, "0.120000"),
    ],
)
def test_an_answer_without_effect_is_refused(cat, blue_whale, answers, message):
    with pytest.raises(RunIntakeError, match=message):
        _apply(cat, blue_whale, **answers)


def test_answers_the_scenario_has_no_use_for_are_refused(cat, blue_whale):
    declared_rate = copy.deepcopy(blue_whale)
    declared_rate["wacc"]["mode"] = "declared"
    with pytest.raises(RunIntakeError, match="wacc.mode is not build_up"):
        _apply(cat, declared_rate, upfront_fee=0.02)
    row = next(r for r in lender_term_rows(declared_rate) if r.name == "upfront_fee")
    assert row.used is False
    capacity_paid = copy.deepcopy(blue_whale)
    capacity_paid["tariff"]["lkr_per_kwh"] = 0.0
    with pytest.raises(RunIntakeError, match="earns nothing from an energy tariff"):
        _apply(cat, capacity_paid, tariff_lkr_per_kwh=30.0)


def test_an_answer_another_key_overrides_is_refused(cat, blue_whale):
    scenario = copy.deepcopy(blue_whale)
    scenario["Financing_Terms"]["dsra_months"] = 6
    with pytest.raises(RunIntakeError, match="would have no effect"):
        _apply(cat, scenario, dsra_months=9.0)


def test_a_consistent_rate_basis_is_recorded(cat, blue_whale):
    patched, _ = _apply(
        cat, blue_whale, benchmark_rate=0.09, margin_bps=300.0, lkr_rate=0.12
    )
    assert patched["lender_terms"]["recorded"]["margin_bps"] == 300.0
    assert patched["Financing_Terms"]["rates"]["lkr_nominal"] == 0.12


@pytest.mark.parametrize("name", ["debt_ratio", "cure_rights", "day_count"])
def test_provided_needs_a_value(cat, blue_whale, name):
    with pytest.raises(RunIntakeError, match="needs a value"):
        _record(cat, blue_whale, **{name: "unanswered"})


# --- documents ------------------------------------------------------------------------


def test_a_document_labels_only_its_own_terms(cat, blue_whale, tmp_path):
    patched, applied = _apply(
        cat,
        blue_whale,
        term_sheet=_document(tmp_path),
        debt_ratio=0.6,
        tariff_lkr_per_kwh=26.0,
        **_band("tariff_lkr_per_kwh", 23.0, 28.0),
    )
    assert applied[0] == "lender_terms.term_sheet"
    rows = {row.name: row for row in lender_term_rows(patched)}
    assert "lender term sheet is supplied, not authenticated" in (
        rows["debt_ratio"].evidence
    )
    assert rows["tariff_lkr_per_kwh"].evidence.endswith("no document")
    assert rows["tenor_years"].evidence == "PLACEHOLDER"
    # The private file's place never enters the scenario or the report.
    assert str(tmp_path) not in str(patched)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"valid_until": "2027-02-15"}, "2027"),
        ({"issue_date": "2027-03-15"}, "dated after"),
        ({"sha256": "0" * 64}, "does not match"),
        ({"path": str(ROOT / "README.md")}, "repository"),
    ],
)
def test_a_faulty_document_stops_the_run(cat, blue_whale, tmp_path, changes, message):
    with pytest.raises(RunIntakeError, match=message):
        _apply(cat, blue_whale, term_sheet=_document(tmp_path, **changes))


# --- the scenario block ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"typo": {}}, "unknown keys"),
        ({"status": []}, "must be a mapping"),
        ({"status": {"nope": "placeholder"}}, "unknown term"),
        ({"status": {"debt_ratio": "signed"}}, "must be one of"),
        ({"status": {"rate_benchmark": "placeholder"}}, "has no value"),
        (
            {"status": {"debt_ratio": "answered_document_supplied"}},
            "only a questionnaire record",
        ),
        ({"status": {"debt_ratio": "answered"}}, "only a questionnaire record"),
        ({"recorded": {"debt_ratio": 0.7}}, "recorded-only"),
        ({"recorded": {"margin_bps": "300"}}, "number"),
        ({"recorded": {"fee_source": "unanswered"}}, "leave an open term empty"),
        ({"record_sha256": "0" * 64}, "cannot claim one"),
        ({"recorded": {"ppa_term_years": 20}}, "at its own path"),
        (
            {
                "documents": {
                    "term_sheet": {
                        "issuer": "",
                        "issue_date": "never",
                        "valid_until": "1999-01-01",
                        "sha256": "x",
                    }
                }
            },
            "cannot claim one",
        ),
    ],
)
def test_a_malformed_block_is_refused_before_the_run(blue_whale, change, message):
    scenario = {**blue_whale, "lender_terms": change}
    with pytest.raises(LenderTermsError, match=message):
        validate_block(scenario)
    with pytest.raises(ConfigValidationError, match=message):
        validate_config_for_v14(scenario, "test", ["debt"])


def test_a_scenario_file_cannot_copy_an_answer(cat, blue_whale):
    patched, _ = _apply(cat, blue_whale, debt_ratio=0.6)
    typed = copy.deepcopy(patched)
    del typed["lender_terms"]["record_sha256"]
    with pytest.raises(LenderTermsError, match="only a questionnaire record"):
        validate_block(typed)
    validate_block(patched)
    patched["lender_terms"]["status"]["tenor_years"] = "answered"
    with pytest.raises(LenderTermsError, match="only a questionnaire record"):
        validate_block(patched)


# --- one module for every scenario ----------------------------------------------------

#: One scenario for each loan structure the committed files use, from different projects:
#: a fixed debt share, coverage sizing with a downside case or without, one or several loan
#: currencies, and level repayments.
STRUCTURES = (
    BLUE_WHALE,
    "dutchbay_basecase_2025Q4.yaml",
    "dutchbay_lendercase_2025Q4.yaml",
    "dutchbay_hybrid_windsolar_2025Q4.yaml",
    "nso250_ltl_unit_base.yaml",
    "example_a.yaml",
)
EXTREMES: dict[str, Any] = {
    "tariff_lkr_per_kwh": 45.0,
    "debt_ratio": 0.05,
    "tenor_years": 6,
    "interest_only_years": 3,
    "lkr_rate": 0.3,
    "usd_rate": 0.3,
    "dfi_rate": 0.3,
    "target_dscr": 3.0,
    "bind_downside": True,
    "downside_ratio": 0.1,
    "downside_dscr": 5.0,
    "dsra_funding_form": "cash_at_close",
    "dsra_months": 18.0,
    "upfront_fee": 0.15,
}


def _all_scenarios() -> list[str]:
    names = []
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        documents = list(yaml.safe_load_all(path.read_text("utf-8")))
        if len(documents) == 1 and documents[0].get("Financing_Terms"):
            names.append(path.name)
    return names


def test_the_module_names_no_project(cat):
    asked = " ".join(
        f"{f.label} {f.asks} {f.calculates}" for f in cat.fields if f.section == SECTION
    )
    code = (ROOT / "analytics" / "lender_terms.py").read_text("utf-8")
    for project in ("Blue Whale", "DutchBay", "Kalpitiya", "Mannar", "NSO"):
        assert project.lower() not in f"{asked} {code}".lower()


@pytest.mark.parametrize("name", _all_scenarios())
def test_every_scenario_gets_the_same_section(cat, name):
    scenario = _scenario(name)
    block = _build_lender_terms(scenario)
    assert block is not None
    assert len(block.used) + len(block.recorded) == sum(
        f.applies in (USED, RECORDED) for f in cat.fields
    )
    for row in block.used:
        assert row.in_use == ""
    for row in block.recorded:
        assert row.in_use
    if "lender_terms" not in scenario:
        assert all(row.is_placeholder for row in block.used)


@pytest.mark.parametrize("name", STRUCTURES)
def test_an_accepted_answer_moves_a_result_in_every_structure(cat, name):
    scenario = _scenario(name)
    base = _kpis(scenario)
    moved = 0
    for term, value in EXTREMES.items():
        extra: dict[str, Any] = {}
        if term.startswith("downside"):
            extra["bind_downside"] = True
        field = cat.field(f"{SECTION}.{term}")
        if _sweeps(scenario, field.scenario_source):
            extra.update(_band(term, value * 0.9, value * 1.1))
        try:
            patched, _ = _apply(cat, scenario, **{term: value}, **extra)
        except RunIntakeError as exc:
            assert re.search("no effect|no .* loan", str(exc)), (term, str(exc))
            continue
        already = scenario["Financing_Terms"].get(term) == value
        result = _kpis(patched)
        assert already or any(result[key] != base[key] for key in base), term
        moved += 1
    assert moved >= 5


def test_a_downside_answer_is_refused_where_coverage_does_not_size_the_debt(cat):
    scenario = _scenario("dutchbay_basecase_2025Q4.yaml")
    with pytest.raises(RunIntakeError, match="does not size the debt by coverage"):
        _apply(cat, scenario, bind_downside=True, downside_ratio=0.1, downside_dscr=5.0)
    level = _scenario("example_a.yaml")
    with pytest.raises(RunIntakeError, match="level instalments"):
        _apply(cat, level, target_dscr=5.0)
    rows = {row.name: row for row in lender_term_rows(level)}
    assert not rows["target_dscr"].used
    assert rows["target_dscr"].in_use.startswith("Not used: ")


# --- a term the scenario tests over a range -------------------------------------------


@pytest.mark.parametrize(
    ("name", "term", "value"),
    [
        ("dutchbay_lendercase_2025Q4.yaml", "tariff_lkr_per_kwh", 30.0),
        ("nso250_ltl_unit_base.yaml", "lkr_rate", 0.2),
        (BLUE_WHALE, "tariff_lkr_per_kwh", 30.0),
    ],
)
def test_a_tested_term_needs_its_new_range(cat, name, term, value):
    scenario = _scenario(name)
    with pytest.raises(RunIntakeError, match="hide the answer in the risk results"):
        _apply(cat, scenario, **{term: value})
    with pytest.raises(RunIntakeError, match="must contain the value"):
        _apply(cat, scenario, **{term: value}, **_band(term, value * 1.1, value * 1.2))
    patched, _ = _apply(
        cat, scenario, **{term: value}, **_band(term, value * 0.9, value * 1.1)
    )
    path = cat.field(f"{SECTION}.{term}").scenario_source
    for sweep, (low, high) in _sweeps(patched, path):
        assert (sweep[low], sweep[high]) == (value * 0.9, value * 1.1)
        assert sweep.get("base_value", value) == value
    row = next(r for r in lender_term_rows(patched) if r.name == term)
    assert row.tested == (value * 0.9, value * 1.1)


@pytest.mark.parametrize(
    ("name", "term", "value"),
    [
        ("dutchbay_lendercase_2025Q4.yaml", "tariff_lkr_per_kwh", 30.0),
        ("nso250_ltl_unit_base.yaml", "lkr_rate", 0.2),
    ],
)
def test_the_answer_reaches_the_monte_carlo_results(cat, name, term, value):
    from analytics.mc.engine import MonteCarloEngine

    scenario = _scenario(name)
    patched, _ = _apply(
        cat, scenario, **{term: value}, **_band(term, value * 0.9, value * 1.1)
    )
    means = []
    for config in (scenario, patched):
        outcome = MonteCarloEngine(config, seed=42).run(n_trials=6)
        means.append(outcome.summary)
    assert means[0] != means[1]


def test_a_range_nobody_tests_is_refused(cat):
    scenario = _scenario("example_a.yaml")
    with pytest.raises(RunIntakeError, match="does not test a range"):
        _apply(cat, scenario, tariff_lkr_per_kwh_low=20.0, tariff_lkr_per_kwh_high=30.0)


# --- terms the results do not read ----------------------------------------------------


def test_the_power_purchase_term_has_one_source(cat, blue_whale):
    assert "ppa_term_years" not in blue_whale["lender_terms"]["recorded"]
    patched, _ = _apply(cat, blue_whale, ppa_term_years=10)
    assert patched["tariff"]["ppa_term_years"] == 10
    assert patched["ppa"]["ppa_term_years"] == 10


def test_the_report_says_what_the_results_use_instead(blue_whale):
    rows = {row.name: row for row in lender_term_rows(blue_whale)}
    assert "4.93 LKR per kWh of the tariff rises 3.21% a year" == (
        rows["tariff_indexation"].in_use
    )
    assert "project life, 20 years" in rows["ppa_term_years"].in_use
    flat = {
        row.name: row
        for row in lender_term_rows(_scenario("dutchbay_lendercase_2025Q4.yaml"))
    }
    assert "not indexed" in flat["tariff_indexation"].in_use
    assert "evidence register (tier: assumption)" in flat["debt_ratio"].evidence
    assert flat["debt_ratio"].is_placeholder


# --- the report -----------------------------------------------------------------------


def test_the_report_separates_used_terms_from_idle_ones(cat, blue_whale):
    block = _build_lender_terms(blue_whale)
    assert block is not None
    used = {row.label for row in block.used}
    label = {f.id.split(".")[1]: f.label for f in cat.fields if f.section == SECTION}
    assert label["lkr_rate"] in used
    assert label["usd_rate"] not in used
    assert label["downside_ratio"] not in used
    assert label["dsra_lc_fee"] not in used
    assert len(block.used) + len(block.recorded) == sum(
        f.applies in (USED, RECORDED) for f in cat.fields
    )
    assert block.n_placeholders == sum(
        row.is_placeholder for row in block.used + block.recorded
    )
    assert any("8.00%" in note for note in block.notes)
    assert _build_lender_terms({"project": {}}) is None
    assert _build_lender_terms(None) is None


def test_the_report_page_prints_the_terms(cat, blue_whale):
    from jinja2 import Environment, FileSystemLoader

    env = Environment(
        loader=FileSystemLoader(ROOT / "app" / "reports" / "templates"),
        autoescape=True,
    )
    patched, _ = _apply(cat, blue_whale, debt_ratio=0.6, cure_rights="<b>Two</b>")
    block = _build_lender_terms(patched)
    assert block is not None
    page = env.get_template("_lender_terms.html.j2").render(ctx={"lender_terms": block})
    assert f"{block.n_placeholders} placeholder terms" in page
    assert "Entered in the questionnaire, no document" in page
    assert "&lt;b&gt;Two" in page
    parent = (ROOT / "app/reports/templates/report.html.j2").read_text("utf-8")
    assert '{%- if ctx.lender_terms %}{% include "_lender_terms.html.j2" %}' in parent


def test_the_pipeline_runs_the_answered_scenario(cat, blue_whale, tmp_path):
    from run_full_pipeline_v14 import _apply_run_intake_scenario_physical

    source = tmp_path / BLUE_WHALE
    source.write_text(yaml.safe_dump(blue_whale, sort_keys=False), "utf-8")
    record = tmp_path / "record.json"
    record.write_text(json.dumps(_record(cat, blue_whale, debt_ratio=0.6)), "utf-8")
    path, applied = _apply_run_intake_scenario_physical(source, str(record))
    assert applied == ["lender_terms.debt_ratio"]
    run = yaml.safe_load(Path(path).read_text("utf-8"))
    assert run["Financing_Terms"]["debt_ratio"] == 0.6
    assert run["lender_terms"]["status"]["debt_ratio"] == "answered"
    assert yaml.safe_load(source.read_text("utf-8")) == blue_whale
