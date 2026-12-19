"""Run intake questionnaire for the inputs no scenario carries yet (#2541, Role B)."""

import copy
import json
import subprocess
import sys
from dataclasses import replace
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from analytics.contracts.ann_c_joint_mc import prepare_joint_mc_base
from analytics.run_intake import (
    APPLIED_NOW,
    CATALOG_PATH,
    NEW_SCENARIO,
    IntakeNotWiredError,
    RunIntakeError,
    apply_intake_to_plan,
    apply_intake_to_scenario,
    build_intake_record,
    list_scenarios,
    load_intake_catalog,
    prefill_from_scenario,
    render_intake_html,
    synthetic_submission,
    verify_intake_record,
)
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from tests.analytics.test_ann_c_joint_mc_2249 import case

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"


@pytest.fixture(scope="module")
def cat():
    return load_intake_catalog()


@pytest.fixture(scope="module")
def plan():
    return case()[1]


@pytest.fixture(scope="module")
def lender():
    return yaml.safe_load((ROOT / "scenarios" / LENDER).read_text())


def _answer(sub, fid, status, value):
    sub["answers"][fid] = {"status": status, "value": value}
    return sub


def test_every_field_explains_what_it_asks_and_calculates(cat):
    assert len(cat.fields) == 69
    for f in cat.fields:
        assert f.asks and f.calculates and f.label and f.unit
    sections = {f.section for f in cat.fields}
    assert sections == {s["id"] for s in cat.sections}


def test_synthetic_values_are_the_fixture_values(cat, plan):
    syn = {f.id: f.synthetic for f in cat.fields}
    r = plan.request
    fams = [f.id.split(".")[1] for f in cat.fields if f.section == "mc_bounds"]
    assert tuple(tuple(syn[f"mc_bounds.{x}"]) for x in fams) == plan.bounds
    g = r.group_cash_scope
    assert (
        syn["group_cash.valuation_year"],
        syn["group_cash.plant_start_year"],
        syn["group_cash.transmission_start_year"],
        syn["group_cash.common_project_rate"],
        syn["group_cash.common_equity_rate"],
    ) == (
        g.valuation_year,
        g.plant_start_year,
        g.transmission_start_year,
        g.common_project_rate,
        g.common_equity_rate,
    )
    assert {Fraction(str(syn["group_cash.vat_recovery_fx"]))} == {
        v for _, v in g.vat_recovery_fx
    }
    (t,) = r.vat_bridge_terms
    assert date.fromisoformat(syn["vat_bridge.draw_date"]) == t.draw_date
    assert date.fromisoformat(syn["vat_bridge.recovery_date"]) == t.recovery_date
    assert Fraction(str(syn["vat_bridge.annual_rate"])) == t.annual_rate
    assert syn["replaced_amounts.development_capex_usd"] == (
        r.replaced_development_capex_usd
    )
    assert syn["replaced_amounts.development_opex_usd"] == (
        r.replaced_development_opex_usd
    )
    assert syn["replaced_amounts.invoice_cif_usd"] == r.replaced_invoice_cif_usd
    assert syn["replaced_amounts.contemporaneous_vat_recovery"] == (
        r.contemporaneous_vat_recovery
    )
    assert syn["escalation.escalation_pct"] == r.escalation.escalation_pct
    assert date.fromisoformat(syn["escalation.price_vintage"]) == (
        r.escalation.price_vintage
    )
    assert (
        syn["risk.method"],
        syn["risk.uncertainty_pct"],
        syn["risk.confidence"],
        syn["risk.estimate_class"],
    ) == (
        r.risk.method,
        r.risk.uncertainty_pct,
        r.risk.confidence,
        r.risk.estimate_class,
    )
    stress = SyntheticAccountingStress()
    for f in cat.fields:
        if f.section == "accounting_stress":
            expected = getattr(stress, f.id.split(".")[1])
            got = (
                f.synthetic if isinstance(expected, int) else Fraction(str(f.synthetic))
            )
            assert got == expected, f.id


def test_all_synthetic_record_leaves_the_plan_unchanged(cat, plan):
    record = build_intake_record(synthetic_submission(cat), catalog=cat)
    verify_intake_record(record, cat)
    assert record["finance_eligible"] is False
    assert record["summary"]["synthetic"] == 69
    assert apply_intake_to_plan(plan, record) == plan


def test_provided_answers_replace_only_their_term_and_still_run(cat, plan):
    sub = synthetic_submission(cat)
    _answer(sub, "mc_bounds.tower", "provided", [0.95, 1.05])
    _answer(sub, "mc_bounds.bess_service", "provided", [1.0, 1.1])
    _answer(sub, "group_cash.common_project_rate", "provided", 0.0983)
    _answer(sub, "group_cash.common_equity_rate", "provided", 0.13)
    _answer(sub, "group_cash.vat_recovery_fx", "provided", 333.79)
    _answer(sub, "vat_bridge.annual_rate", "provided", 0.12)
    _answer(sub, "risk.estimate_class", "provided", "4")
    record = build_intake_record(sub, catalog=cat)
    assert record["summary"]["provided"] == 7
    assert record["summary"]["deferred_answers"] == []
    new = apply_intake_to_plan(plan, record)
    assert new.bounds[0] == (0.95, 1.05) and new.bounds[8] == (1.0, 1.1)
    assert new.bounds[1:8] == plan.bounds[1:8]
    g = new.request.group_cash_scope
    assert (g.common_project_rate, g.common_equity_rate) == (0.0983, 0.13)
    assert g.valuation_year == plan.request.group_cash_scope.valuation_year
    assert g.vat_recovery_fx == (("event", Fraction("333.79")),)
    assert new.request.vat_bridge_terms[0].annual_rate == Fraction(12, 100)
    assert new.request.risk == replace(plan.request.risk, estimate_class="4")
    assert new.request.plant == plan.request.plant
    assert new.accounting_stress == plan.accounting_stress
    # The changed plan still passes the joint execution's own checks.
    base = prepare_joint_mc_base(case()[0], new)
    assert (
        base["ann_c_joint_mc_fixture"]
        != prepare_joint_mc_base(case()[0], plan)["ann_c_joint_mc_fixture"]
    )


@pytest.mark.parametrize(
    "fid,value",
    [
        ("group_cash.valuation_year", 2031),
        ("vat_bridge.recovery_date", "2031-06-30"),
        ("escalation.escalation_pct", 2.5),
        ("risk.method", "fixed"),
        ("replaced_amounts.invoice_cif_usd", 1001),
    ],
)
def test_answers_that_cannot_change_the_run_yet_are_recorded_not_run(
    cat, plan, fid, value
):
    sub = _answer(synthetic_submission(cat), fid, "provided", value)
    record = build_intake_record(sub, catalog=cat)
    assert record["answers"][fid] == {"status": "provided", "value": value}
    assert record["summary"]["deferred_answers"] == [fid]
    with pytest.raises(IntakeNotWiredError, match=fid):
        apply_intake_to_plan(plan, record)


def test_applies_now_matches_the_plan_builder(cat, tmp_path):
    assert {f.id for f in cat.fields if f.applies == "now"} == APPLIED_NOW
    raw = yaml.safe_load(CATALOG_PATH.read_text())
    for entry in raw["fields"]:
        if entry["id"] == "escalation.escalation_pct":
            entry["applies"] = "now"
    bad = tmp_path / "catalog.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(RunIntakeError, match="escalation.escalation_pct"):
        load_intake_catalog(bad)


def test_scenario_values_must_match_the_scenario(cat, lender):
    pre = prefill_from_scenario(cat, lender)
    assert pre["group_cash.valuation_year"] == lender["project"]["cod_year"]
    assert pre["group_cash.common_equity_rate"] == 0.12
    assert "accounting_stress.tax_rate" not in pre  # always the scenario's own rate
    sub = synthetic_submission(cat, LENDER)
    _answer(sub, "group_cash.valuation_year", "from_scenario", 2027)
    record = build_intake_record(sub, catalog=cat, scenario_config=lender)
    assert record["summary"]["from_scenario"] == 1
    assert record["summary"]["deferred_answers"] == ["group_cash.valuation_year"]
    with pytest.raises(RunIntakeError, match="holds no value"):
        build_intake_record(sub, catalog=cat)
    _answer(sub, "group_cash.valuation_year", "from_scenario", 2028)
    with pytest.raises(RunIntakeError, match="differs"):
        build_intake_record(sub, catalog=cat, scenario_config=lender)


@pytest.mark.parametrize(
    "fid,status,value,match",
    [
        ("mc_bounds.civil", "provided", [1.02, 1.08], "low <= 1.0 <= high"),
        ("mc_bounds.civil", "provided", [0.5, 1.1], "below its minimum"),
        ("vat_bridge.annual_rate", "provided", 1.2, "strictly between"),
        ("vat_bridge.recovery_date", "provided", "2029-12-31", "after the draw"),
        ("vat_bridge.draw_date", "provided", "01/01/2030", "YYYY-MM-DD"),
        ("risk.estimate_class", "provided", "7", "must be one of"),
        ("group_cash.valuation_year", "provided", 2030.5, "whole number"),
        ("group_cash.valuation_year", "synthetic", 2031, "keep the synthetic"),
        ("group_cash.valuation_year", "guess", 2030, "status must be"),
        ("cost_packages.civil", "provided", {"path": "x.yaml"}, "register file"),
    ],
)
def test_bad_answers_are_refused(cat, fid, status, value, match):
    sub = _answer(synthetic_submission(cat), fid, status, value)
    with pytest.raises(RunIntakeError, match=match):
        build_intake_record(sub, catalog=cat)


def test_submission_shape_is_checked(cat):
    sub = synthetic_submission(cat)
    del sub["answers"]["risk.method"]
    with pytest.raises(RunIntakeError, match="missing"):
        build_intake_record(sub, catalog=cat)
    sub = synthetic_submission(cat)
    sub["catalog_sha256"] = "0" * 64
    with pytest.raises(RunIntakeError, match="different catalog"):
        build_intake_record(sub, catalog=cat)
    sub = synthetic_submission(cat)
    sub["ann_answers"] = {"ANN-C-RT-02-EVIDENCE": {"sha256": "abc"}}
    with pytest.raises(RunIntakeError, match="64 hex"):
        build_intake_record(sub, catalog=cat)


def test_named_register_is_recorded_but_not_run(cat, plan):
    sub = synthetic_submission(cat)
    _answer(
        sub,
        "cost_packages.tower",
        "provided",
        {"path": "registers/tower.yaml", "sha256": "a" * 64},
    )
    sub["ann_answers"] = {"ANN-C-RT-02-EVIDENCE": {"answer": "quotes due Q1"}}
    record = build_intake_record(sub, catalog=cat)
    assert record["summary"]["registers_pending_admission"] == ["cost_packages.tower"]
    assert record["ann_answers"] == {
        "ANN-C-RT-02-EVIDENCE": {"answer": "quotes due Q1"}
    }
    assert record["summary"]["deferred_answers"] == ["cost_packages.tower"]
    with pytest.raises(IntakeNotWiredError, match="cost_packages.tower"):
        apply_intake_to_plan(plan, record)


def test_tampered_record_is_refused(cat, plan):
    record = build_intake_record(synthetic_submission(cat), catalog=cat)
    record["answers"]["mc_bounds.tower"]["value"] = [0.5, 1.5]
    with pytest.raises(RunIntakeError, match="not intact"):
        apply_intake_to_plan(plan, record)


def test_page_puts_scenario_ann_qa_and_questionnaire_together(cat):
    rows = list_scenarios()
    files = [r["file"] for r in rows]
    assert LENDER in files
    page = render_intake_html(cat, rows, selected=LENDER)
    assert f'<option value="{LENDER}" selected>' in page
    assert f'<option value="{NEW_SCENARIO}">' in page
    assert 'id="wizard"' in page
    assert "Before you start" in page
    assert "Download my answers" in page
    lender_row = next(r for r in rows if r["file"] == LENDER)
    titles = [s["title"] for s in lender_row["yaml_sections"]]
    assert "CAPEX & EPC-related costs" in titles
    assert "Grid, substation & interconnection" in titles
    assert "OPEX" in titles
    assert "site-lat" in page
    data = page.split('<script type="application/json" id="intake">', 1)[1]
    payload = json.loads(data.split("</script>", 1)[0])
    lender_payload = next(s for s in payload["scenarios"] if s["file"] == LENDER)
    assert lender_payload["yaml_sections"]
    assert lender_payload["yaml_full_sections"]
    assert payload["scenario_order"]
    assert payload["glossary"]["WBS"]
    rt02 = payload["questions"][LENDER]
    assert any(q.get("evidence_checklist") for q in rt02 if q["gate_id"] == "RT-02")
    assert len(payload["fields"]) == 69
    assert {q["gate_id"] for q in payload["questions"][NEW_SCENARIO]} == {
        "RT-02",
        "RT-03",
        "RT-04",
        "RT-06",
    }
    rt02 = next(
        q for q in payload["questions"][NEW_SCENARIO] if q["gate_id"] == "RT-02"
    )
    assert rt02["gate_subject"].startswith("ANN-C bottom-up")
    assert rt02["decision_id"] == "ANN-C-RT-02-EVIDENCE"
    assert "ANN-C-RT-02-EVIDENCE" in rt02["decision_id_note"]
    bw = next(r for r in rows if r["file"] == "blue_whale_wind_lot5b_2026.yaml")
    assert bw["needs_site_coordinates"] is True
    assert bw["latitude"] is None
    assert payload["prefill"][LENDER]["group_cash.vat_recovery_fx"] == 333.79
    assert "config" not in payload["scenarios"][0]
    with pytest.raises(RunIntakeError, match="not in the list"):
        render_intake_html(cat, rows, selected="nope.yaml")


def test_blue_whale_requires_site_coordinates_in_submission(cat):
    bw = "blue_whale_wind_lot5b_2026.yaml"
    config = yaml.safe_load((ROOT / "scenarios" / bw).read_text(encoding="utf-8"))
    sub = synthetic_submission(cat, bw)
    with pytest.raises(RunIntakeError, match="site_coordinates"):
        build_intake_record(sub, catalog=cat, scenario_config=config)
    sub["site_coordinates"] = {"latitude": 8.15, "longitude": 79.77}
    record = build_intake_record(sub, catalog=cat, scenario_config=config)
    assert record["site_coordinates"]["latitude"] == 8.15
    scenario = copy.deepcopy(config)
    _, applied = apply_intake_to_scenario(scenario, record)
    assert "site.latitude" in applied
    assert scenario["resource"]["era5"]["latitude"] == 8.15


def test_cli_render_and_build(tmp_path, cat):
    page = tmp_path / "intake.html"
    cmd = [sys.executable, str(ROOT / "scripts" / "run_intake.py")]
    subprocess.run([*cmd, "render", "--out", str(page)], check=True, cwd=ROOT)
    assert page.read_text().startswith("<!DOCTYPE html>")
    sub = synthetic_submission(cat, LENDER)
    _answer(sub, "group_cash.vat_recovery_fx", "from_scenario", 333.79)
    src = tmp_path / "sub.json"
    src.write_text(json.dumps(sub))
    out = tmp_path / "record.json"
    subprocess.run([*cmd, "build", str(src), "--out", str(out)], check=True, cwd=ROOT)
    record = json.loads(out.read_text())
    verify_intake_record(record, cat)
    assert record["summary"]["from_scenario"] == 1
    _answer(sub, "group_cash.vat_recovery_fx", "from_scenario", 300.0)
    src.write_text(json.dumps(sub))
    bad = subprocess.run(
        [*cmd, "build", str(src), "--out", str(out)], cwd=ROOT, capture_output=True
    )
    assert bad.returncode == 2 and b"differs" in bad.stderr


def test_accounting_stress_answers_replace_only_their_term(cat, plan):
    sub = synthetic_submission(cat)
    _answer(sub, "accounting_stress.lease_rate", "provided", 0.095)
    _answer(sub, "accounting_stress.revised_terminal_lkr", "provided", 350_000_000)
    _answer(sub, "accounting_stress.revision_year", "provided", 2038)
    _answer(sub, "accounting_stress.cgu_viu_fraction", "provided", 0.85)
    record = build_intake_record(sub, catalog=cat)
    assert record["summary"]["deferred_answers"] == []
    new = apply_intake_to_plan(plan, record)
    assert new.accounting_stress == replace(
        SyntheticAccountingStress(),
        lease_rate=Fraction(95, 1000),
        revised_terminal_lkr=350_000_000,
        revision_year=2038,
        cgu_viu_fraction=Fraction(85, 100),
    )
    assert new.request == plan.request and new.bounds == plan.bounds
    # An all-synthetic stress section leaves a stress-free plan stress-free.
    assert (
        apply_intake_to_plan(
            plan, build_intake_record(synthetic_submission(cat), catalog=cat)
        ).accounting_stress
        is None
    )


@pytest.mark.parametrize(
    "answers",
    [
        {"accounting_stress.debt_eir": 0.05},  # EIR at or below the 6% coupon
        {"accounting_stress.debt_coupon": 0.09},
    ],
)
def test_stress_answers_that_cannot_book_are_refused(cat, plan, answers):
    sub = synthetic_submission(cat)
    for fid, value in answers.items():
        _answer(sub, fid, "provided", value)
    record = build_intake_record(sub, catalog=cat)
    with pytest.raises(RunIntakeError, match="accounting stress answers"):
        apply_intake_to_plan(plan, record)


# Role A (#2541): RG-01 to RG-07 emitter gate inputs.
RG_GATES = {
    "emitter_inputs.interaction_grid": "emit_interaction_grid",
    "emitter_inputs.tech_comparison": "emit_tech_comparison",
    "emitter_inputs.grid_study": "emit_grid_screen",
    "emitter_inputs.project_accounting_request": "emit_project_accounting",
    "emitter_inputs.risk_debt_request": "emit_risk_debt",
    "emitter_inputs.joint_spv_request": "emit_joint_spv",
    "emitter_inputs.shared_bess_request": "emit_shared_bess",
}


def test_emitter_gate_fields_cover_every_input_gated_emitter(cat):
    from analytics.emit_selection import APPLICABILITY, EMIT_FLAGS

    # Not emitter gates: always-on emitters, the Monte Carlo emitter (its parameters are
    # in the scenario) and the ANN-C joint emitter (#2564), whose plan is what the rest
    # of this questionnaire already asks for.
    not_gates = (
        "_always",
        "_needs_monte_carlo_parameters",
        "_needs_ann_c_joint_plan",
    )
    gated = {
        flag for flag in EMIT_FLAGS if APPLICABILITY[flag].__name__ not in not_gates
    }
    fields = [f for f in cat.fields if f.section == "emitter_inputs"]
    assert {f.id for f in fields} == set(RG_GATES)
    assert set(RG_GATES.values()) == gated
    for f in fields:
        assert f.applies == "emitter_gate" and f.kind == "evidence"
        assert f.synthetic == "synthetic"
        assert RG_GATES[f.id] in f.calculates


def test_named_emitter_input_is_recorded_and_does_not_hold_the_run(cat, plan):
    sub = synthetic_submission(cat)
    _answer(
        sub,
        "emitter_inputs.shared_bess_request",
        "provided",
        {"path": "requests/shared_bess.json", "sha256": "b" * 64},
    )
    record = build_intake_record(sub, catalog=cat)
    verify_intake_record(record, cat)
    summary = record["summary"]
    assert summary["emitter_inputs_named"] == ["emitter_inputs.shared_bess_request"]
    assert summary["registers_pending_admission"] == []
    assert summary["deferred_answers"] == []
    assert record["finance_eligible"] is False
    # Recorded only: the shared run is unchanged and no emitter is switched on.
    assert apply_intake_to_plan(plan, record) == plan


def test_emitter_gate_answer_shape_is_checked(cat):
    sub = synthetic_submission(cat)
    _answer(sub, "emitter_inputs.risk_debt_request", "provided", {"path": "x.json"})
    with pytest.raises(RunIntakeError, match="path, sha256"):
        build_intake_record(sub, catalog=cat)


def test_emitter_gate_and_registers_are_the_only_evidence_applies(tmp_path):
    raw = yaml.safe_load(CATALOG_PATH.read_text())
    field = next(f for f in raw["fields"] if f["id"].startswith("emitter_inputs."))
    field["applies"] = "now"
    bad = tmp_path / "catalog.yaml"
    bad.write_text(yaml.safe_dump(raw))
    with pytest.raises(RunIntakeError, match="with_registers or emitter_gate"):
        load_intake_catalog(bad)
