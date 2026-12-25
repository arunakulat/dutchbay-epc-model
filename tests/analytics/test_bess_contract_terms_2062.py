"""Open battery contract terms, for any scenario that names its contract (#2062)."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as pipeline
from analytics import bess_contract_terms as bct
from analytics.evidence_document import NOT_AVAILABLE, UNANSWERED
from analytics.run_intake import (
    RunIntakeError,
    build_intake_record,
    contract_questions,
    load_intake_catalog,
    synthetic_submission,
)
from finance.bess_contract_profiles import (
    ContractResolutionRequired,
    load_bess_contract_profile,
)
from finance.bess_synthetic_settlement import (
    load_synthetic_policy,
    synthetic_policy_ids,
)

ROOT = Path(__file__).resolve().parents[2]
SECTION = "bess_contract"
CEB, NSO = "ceb_2025_addendum2", "nso_2026_250mw"
CEB_FILE, NSO_FILE = "ceb_bess_10mw_capacity_charge", "nso250_ltl_portfolio_base"
HYBRID = "dutchbay_hybrid_bess_2025Q4"


def scenario(name: str) -> dict[str, Any]:
    raw = yaml.safe_load((ROOT / f"scenarios/{name}.yaml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def report(name: str, **kwargs: Any) -> dict[str, Any]:
    result = bct.contract_terms_result(scenario(name), scenario=name, **kwargs)
    assert result is not None
    return result


def write_terms(tmp_path: Path, change: Any) -> Path:
    raw = yaml.safe_load(bct.TERMS_PATH.read_text(encoding="utf-8"))
    change(raw)
    path = tmp_path / "terms.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("name", "profile", "open_terms"),
    [
        (
            CEB_FILE,
            CEB,
            {
                "ceb_cap_interaction",
                "first_year_storage_basis",
                "annual_reconciliation_details",
                "commissioning_record",
                "meter_records",
            },
        ),
        (
            NSO_FILE,
            NSO,
            {
                "grte_source_precedence",
                "annual_reconciliation_details",
                "commissioning_record",
                "meter_records",
            },
        ),
    ],
)
def test_every_open_term_is_a_named_placeholder(
    name: str, profile: str, open_terms: set[str]
) -> None:
    result = report(name)
    assert result["contract_profile"] == profile
    assert {row["id"] for row in result["terms"]} == open_terms
    assert result["finance_eligible"] is False
    assert result["settlement_status"] == "blocked_pending_contract_resolution"
    for row in result["terms"]:
        assert row["status"] == "placeholder" and "PLACEHOLDER" in row["source_text"]
        assert [reading["used"] for reading in row["readings"]].count(True) == 1
    assert len(result["alternative_policies"]) == 1
    assert result["policy_used"] not in result["alternative_policies"]


def test_the_ceb_payments_match_the_cap_worked_out_by_hand() -> None:
    config = scenario(CEB_FILE)
    revenue = config["generation"]["technologies"]["bess_unit"]["revenue"]
    revenue["mdsc_fade_pct_annual"] = 0.0  # no fade, so every year is the same
    revenue.pop("augmentation_schedule")
    result = bct.contract_terms_result(config, scenario=CEB_FILE)
    assert result is not None
    paid = {c["id"]: c["contract_payment_lkr"] for c in result["operating_cases"]}
    inside, outside = "ceb_2025_synthetic_inside", "ceb_2025_synthetic_outside"
    full = 1_752_500 * 10 * 12 * 15
    assert paid["compliant"] == pytest.approx({inside: full, outside: full})
    # A quarter less is exported: 40 MWh in, 0.86 out, over 4 hours is 8.6 MW instructed
    # and 6.45 MW delivered, of 10 MW contracted. Half the instructions reach only 75%.
    delivered = 40 * 0.86 / 4 * 0.75 / 10
    availability = (1 - (1 - delivered) * 4 / 24) * (1 + 0.75) / 2
    deduction = 2 * (0.97 - availability)
    # The efficiency deduction alone is above 20% of the monthly charge, so it is capped.
    assert 1.5 * 35 * (0.85 - 0.86 * 0.75) * 40_000 * 28 > 0.20 * 1_752_500 * 10
    assert paid["poor_performance"] == pytest.approx(
        {inside: full * 0.80, outside: full * (1 - deduction - 0.20)}
    )
    gap = result["operating_cases"][2]["alternative_minus_placeholder_lkr"][outside]
    assert gap == pytest.approx(paid["poor_performance"][outside] - full * 0.8)


def test_the_nso_readings_differ_only_when_the_battery_cycles_little() -> None:
    result = report(NSO_FILE)
    gaps = {
        case["id"]: case["alternative_minus_placeholder_lkr"][
            "nso_2026_synthetic_fixed85"
        ]
        for case in result["operating_cases"]
    }
    # Above 25 cycles a month both readings ask for 85%.
    assert gaps["compliant"] == 0.0 and gaps["poor_performance"] == 0.0
    # At 0.6 cycles a day a 30-day month has 18 cycles: 84% against 85%. The gap is 1.5
    # times the peak tariff on one percent of the energy taken in.
    assert gaps["light_use"] < 0
    charged_kwh_a_day = 264_000 * 4 * 0.6
    days = sum(366 if year % 4 == 0 else 365 for year in range(2027, 2042))
    expected = -1.5 * 35.0 * 0.01 * charged_kwh_a_day * days
    assert gaps["light_use"] == pytest.approx(expected, rel=0.01)


def test_a_battery_inside_a_larger_plant_is_paid_on_its_own_size() -> None:
    config = scenario(HYBRID)
    assert bct.contract_terms_result(config, scenario=HYBRID) is None
    revenue = config["generation"]["technologies"]["bess_1"]["revenue"]
    revenue["contract_profile"] = CEB
    result = bct.contract_terms_result(config, scenario=HYBRID)
    assert result is not None
    paid = result["operating_cases"][0]["contract_payment_lkr"]
    assert paid["ceb_2025_synthetic_inside"] == pytest.approx(1_752_500 * 50 * 12 * 15)


def test_a_supplied_answer_is_recorded_and_does_not_change_the_policy() -> None:
    """A file and a declared flag are not enough to settle a term (#2679)."""
    supplied = {"issuer": "CEB", "authenticated": True, "terms": {"reading": 2}}
    before = report(CEB_FILE)
    after = report(
        CEB_FILE,
        answers={
            "ceb_cap_interaction": supplied,
            "first_year_storage_basis": NOT_AVAILABLE,
            "commissioning_record": UNANSWERED,
        },
    )
    status = {row["id"]: (row["status"], row["source_text"]) for row in after["terms"]}
    assert status["ceb_cap_interaction"] == (
        "answered",
        "Supplied document, not authenticated",
    )
    assert status["first_year_storage_basis"][1].endswith("document not available")
    assert status["commissioning_record"][1].endswith("question still open")
    first = next(row for row in after["terms"] if row["id"] == "ceb_cap_interaction")
    assert first["answer_confirms"] == first["readings"][1]["text"]
    assert first["readings"][1]["used"] is False
    for key in ("policy_used", "operating_cases", "settlement_status"):
        assert after[key] == before[key]
    with pytest.raises(bct.BessContractTermsError, match="unknown terms"):
        report(CEB_FILE, answers={"no_such_term": NOT_AVAILABLE})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"contract_profile": "ceb_2031"}, "expected one of"),
        ({"contract_profile": None}, "expected one of"),
        (
            {
                "contract_profile": CEB,
                "model": "energy_tariff",
                "tariff_lkr_per_kwh": 40.0,
            },
            "pays a capacity charge",
        ),
    ],
)
def test_a_contract_name_that_does_not_fit_is_refused(
    change: dict[str, Any], message: str
) -> None:
    config = scenario(CEB_FILE)
    config["generation"]["technologies"]["bess_unit"]["revenue"].update(change)
    with pytest.raises(bct.BessContractTermsError, match=message):
        bct.contract_terms_result(config, scenario=CEB_FILE)


@pytest.mark.parametrize("both_named", [True, False])
def test_two_batteries_are_refused_and_not_guessed_at(both_named: bool) -> None:
    config = scenario(CEB_FILE)
    blocks = config["generation"]["technologies"]
    blocks["second"] = copy.deepcopy(blocks["bess_unit"])
    if not both_named:
        del blocks["second"]["revenue"]["contract_profile"]
    with pytest.raises(bct.BessContractTermsError, match="one battery"):
        bct.contract_terms_result(config, scenario=CEB_FILE)


@pytest.mark.parametrize(
    ("name", "fault", "message"),
    [
        (CEB_FILE, "name", "expected one of"),
        (NSO_FILE, "name", "expected one of"),
        (CEB_FILE, "year", "project.cod_year is needed"),
    ],
)
def test_a_wrong_contract_stops_the_run_before_anything_is_computed(
    name: str,
    fault: str,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = scenario(name)
    if fault == "name":
        for block in config["generation"]["technologies"].values():
            if block.get("type") == "bess":
                block["revenue"]["contract_profile"] = "no_such_contract"
    else:
        del config["project"]["cod_year"]
    path = tmp_path / "wrong.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    # The steps after the check must not be reached.
    monkeypatch.setattr(
        pipeline, "_run_feeder_data", lambda *_: pytest.fail("the run went on")
    )
    settings = {"config": str(path), "export_dir": str(tmp_path / "out")}
    with pytest.raises(SystemExit):
        pipeline.cli.__wrapped__(OmegaConf.create(settings))
    text = capsys.readouterr().out
    found = json.loads(text[text.index("{\n") :])
    assert found["status"] == "error" and message in found["error"]
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name", [CEB_FILE, NSO_FILE, HYBRID, "example_a"])
def test_a_right_contract_or_none_passes_the_first_check(name: str) -> None:
    bct.check_contract(scenario(name))


def test_a_scenario_that_names_a_contract_cites_the_same_tender() -> None:
    named = 0
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if "contract_profile:" not in text:
            continue
        profile_id = bct.scenario_contract(
            yaml.safe_load(text), bct.load_contract_terms()
        )
        assert profile_id is not None, path.name
        assert load_bess_contract_profile(profile_id).tender_number in text, path.name
        named += 1
    assert named >= 2


def test_every_policy_is_used_and_no_contract_becomes_settled() -> None:
    terms = bct.load_contract_terms()
    used = {p for contract in terms.contracts.values() for p in contract.policies}
    assert used == set(synthetic_policy_ids())
    for profile_id in terms.contracts:
        with pytest.raises(ContractResolutionRequired):
            load_bess_contract_profile(profile_id).require_settlement_ready()
    with pytest.raises(ValueError, match="Unknown synthetic policy"):
        load_synthetic_policy("../bess_contract_profiles/ceb_2025_addendum2")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda raw: raw["contracts"][CEB].update(
                placeholder="nso_2026_synthetic_esa"
            ),
            "is not a policy for",
        ),
        (lambda raw: raw["terms"].pop(0), "the evidence guard needs"),
        (
            lambda raw: raw["terms"][0]["by_contract"][CEB]["readings"].pop(),
            "exactly one reading",
        ),
        (
            lambda raw: raw["operating_cases"].append(raw["operating_cases"][0]),
            "listed twice",
        ),
    ],
)
def test_a_terms_file_that_does_not_add_up_is_refused(
    tmp_path: Path, change: Any, message: str
) -> None:
    with pytest.raises(bct.BessContractTermsError, match=message):
        bct.load_contract_terms(write_terms(tmp_path, change))


def answer_file(tmp_path: Path, **change: Any) -> dict[str, Any]:
    path = tmp_path / "answer.pdf"
    path.write_bytes(b"test letter")
    return {
        "issuer": "Test buyer",
        "issue_date": "2026-01-01",
        "valid_until": "2046-01-01",
        "path": str(path),
        "sha256": hashlib.sha256(b"test letter").hexdigest(),
        "terms": {"reading": 1},
    } | change


@pytest.mark.parametrize(
    ("name", "term"),
    [(CEB_FILE, "ceb_cap_interaction"), (NSO_FILE, "grte_source_precedence")],
)
def test_an_answer_is_checked_against_its_file_and_the_contract(
    tmp_path: Path, name: str, term: str
) -> None:
    config, on = scenario(name), date(2026, 6, 1)
    good = answer_file(tmp_path)
    bct.check_contract_answers(config, {term: good}, on=on)
    other = {CEB_FILE: "grte_source_precedence", NSO_FILE: "ceb_cap_interaction"}[name]
    for answers, message in (
        ({term: good | {"sha256": "0" * 64}}, "does not match"),
        ({term: good | {"terms": {}}}, "which reading"),
        ({term: good | {"terms": {"reading": 3}}}, "above its maximum"),
        ({term: good | {"path": str(bct.TERMS_PATH)}}, "outside the repository"),
        ({other: good}, "does not ask this"),
        ({other: NOT_AVAILABLE}, "does not ask this"),
    ):
        with pytest.raises(bct.BessContractTermsError, match=message):
            bct.check_contract_answers(config, answers, on=on)


def test_the_questionnaire_asks_every_term_and_only_where_it_applies() -> None:
    catalog = load_intake_catalog()
    fields = {f.id.partition(".")[2]: f for f in catalog.fields if f.section == SECTION}
    terms = {term.id: term for term in bct.load_contract_terms().terms}
    assert set(fields) == set(terms)
    for name, field in fields.items():
        most = max(len(c.readings) for c in terms[name].by_contract.values())
        assert [(t.name, t.maximum) for t in field.terms] == (
            [("reading", most)] if most > 1 else []
        )
    for name in (CEB_FILE, NSO_FILE):
        asked = contract_questions(catalog, scenario(name))
        assert set(asked) == {f"{SECTION}.{row['id']}" for row in report(name)["terms"]}
    assert contract_questions(catalog, scenario("dutchbay_lendercase_2025Q4")) == {}
    broken = scenario(CEB_FILE)
    revenue = broken["generation"]["technologies"]["bess_unit"]["revenue"]
    revenue["contract_profile"] = "ceb_2031"
    shown = contract_questions(catalog, broken)
    assert set(shown) == {f"{SECTION}.{name}" for name in terms}
    assert all("expected one of" in q["clause"] for q in shown.values())


def test_a_record_refuses_an_answer_that_the_scenario_does_not_ask(
    tmp_path: Path,
) -> None:
    field = f"{SECTION}.ceb_cap_interaction"
    for name, accepted in ((CEB_FILE, True), (NSO_FILE, False)):
        submission = synthetic_submission(scenario_file=f"{name}.yaml")
        submission["answers"][field] = {
            "status": "provided",
            "value": answer_file(tmp_path),
        }
        if accepted:
            record = build_intake_record(submission, scenario_config=scenario(name))
            assert record["answers"][field]["value"]["terms"] == {"reading": 1}
            assert record["finance_eligible"] is False
        else:
            with pytest.raises(RunIntakeError, match="does not ask this"):
                build_intake_record(submission, scenario_config=scenario(name))


def test_the_shared_code_and_questions_name_no_project() -> None:
    for path in (Path(bct.__file__), bct.TERMS_PATH):
        text = path.read_text(encoding="utf-8").lower()
        for name in ("blue whale", "dutch bay", "mullikulam", "ltl", "lendercase"):
            assert name not in text, (path.name, name)
