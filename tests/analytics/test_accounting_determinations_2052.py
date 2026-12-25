"""The 12 accounting determinations, signed or placeholder, for any scenario (#2052)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

from analytics import accounting_determinations as module
from analytics.accounting_determinations import (
    ANSWER_SCHEMA,
    CATALOG_PATH,
    NO_ENTITY,
    NO_JURISDICTION,
    AccountingDeterminationError,
    accounting_determinations_result,
    determination_template,
    load_determinations,
    supplied_determinations,
)
from analytics.evidence_document import NOT_AVAILABLE, UNANSWERED
from analytics.run_intake import load_intake_catalog
from finance.project_accounting_compliance_guard import (
    ACC_DETERMINATION_IDS,
    ACC_DETERMINATION_SUBJECTS,
)
from run_full_pipeline_v14 import _run_accounting_determinations, cli

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
WIND = "blue_whale_wind_lot5b_2026.yaml"
BATTERY = "ceb_bess_10mw_capacity_charge.yaml"
BUILD_ONLY = "kolonnawa_epc_100mw.yaml"
TODAY = date(2026, 12, 25)
QUESTIONS = tuple(f"acc_{number:02d}" for number in range(1, 13))


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _row(folder: Path, acc_id: str, **changes: Any) -> dict[str, Any]:
    document = folder / "opinion.pdf"
    document.write_bytes(b"signed opinion")
    return {
        "determination": acc_id,
        "entity": "Company A",
        "jurisdiction": "Sri Lanka",
        "treatment": "As the signed opinion states.",
        "signed_by": "A. Auditor, partner",
        "signed_on": "2026-12-01",
        "reference": "Opinion 7",
        "document": {"path": str(document), "sha256": _sha(document)},
    } | changes


def _answer(
    folder: Path, rows: list[dict[str, Any]], *, scenario: str = LENDER
) -> dict[str, Any]:
    path = folder / "answer.yaml"
    raw = {"schema": ANSWER_SCHEMA, "scenarios": [scenario], "determinations": rows}
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return _document(path)


def _document(path: Path) -> dict[str, Any]:
    return {
        "issuer": "An audit firm",
        "issue_date": "2026-12-01",
        "valid_until": "2027-12-01",
        "path": str(path),
        "sha256": _sha(path),
        "terms": {},
    }


def _result(
    config: dict[str, Any], answers: dict[str, Any], *, scenario: str = LENDER
) -> dict[str, Any]:
    signed = supplied_determinations(answers, scenario=scenario, on=TODAY)
    return accounting_determinations_result(config, answers=answers, signed=signed)


def _rows(result: dict[str, Any], acc_id: str) -> list[dict[str, Any]]:
    return [row for row in result["determinations"] if row["id"] == acc_id]


# --- the 12, and the placeholders --------------------------------------------------------


@pytest.mark.parametrize(
    "name", sorted(path.name for path in (ROOT / "scenarios").glob("*.yaml"))
)
def test_every_scenario_lists_all_twelve_as_placeholders(name: str) -> None:
    try:
        config = _config(name)
    except yaml.YAMLError:
        pytest.skip("an example file that is not one YAML document")
    result = _result(config, {}, scenario=name)
    assert [row["id"] for row in result["determinations"]] == list(
        ACC_DETERMINATION_IDS
    )
    assert (result["signed"], result["placeholders"]) == (0, 12)
    assert result["finance_eligible"] is False and result["bankable"] is False
    for row in result["determinations"]:
        assert row["status"] == "placeholder"
        assert row["source_text"].startswith("PLACEHOLDER")
        assert row["treatment_in_use"]
    json.dumps(result)


def test_the_rates_shown_are_the_scenarios_own() -> None:
    for name in (LENDER, WIND, BATTERY):
        config = _config(name)
        config["tax"]["corporate_tax_rate"] = 0.123
        (row,) = _rows(_result(config, {}), "ACC-03")
        shown = {item["path"]: item["value"] for item in row["model_values"]}
        assert shown["tax.corporate_tax_rate"] == 0.123
    assert _result(config, {})["tax_rate_source"] == "tax.corporate_tax_rate"


def _shown(config: dict[str, Any]) -> dict[str, Any]:
    rows = _result(config, {})["determinations"]
    return {v["path"]: v["value"] for row in rows for v in row["model_values"]}


@pytest.mark.parametrize("name", [LENDER, WIND, BATTERY, "example_a.yaml"])
def test_only_values_that_the_results_use_are_shown(name: str) -> None:
    config = _config(name)
    tax = config["tax"]
    for switch, path in (
        ("wht_on_interest_enabled", "tax.wht_on_interest_to_nonresidents"),
        ("wht_on_dividends_enabled", "tax.wht_on_dividends"),
    ):
        tax[path.removeprefix("tax.")] = 0.07
        assert (path in _shown(config)) is (tax.get(switch) is True)
        tax[switch] = True
        assert _shown(config)[path] == 0.07
        tax[switch] = False
        assert path not in _shown(config)
        del tax[switch]
        assert path not in _shown(config)
    split = {
        "plant_capex_share": 0.0,
        "plant_depreciation_years": 5,
        "civil_depreciation_years": 20,
    }
    for key in split:
        tax.pop(key, None)
    tax["depreciation_years"] = 20
    assert _shown(config)["tax.depreciation_years"] == 20
    tax |= split
    assert "tax.depreciation_years" not in _shown(config)
    assert _shown(config)["tax.plant_depreciation_years"] == 5


def test_what_no_question_asks_for_is_said() -> None:
    notes = " ".join(_result(_config(LENDER), {})["notes"])
    for subject in ("chart of accounts", "tax treaty", "external audit"):
        assert subject in notes


def test_a_scenario_that_only_builds_claims_no_accounts() -> None:
    result = _result(_config(BUILD_ONLY), {})
    assert {row["treatment_in_use_name"] for row in result["determinations"]} == {
        "not_modelled"
    }
    assert result["entities"] == [
        {"entity": NO_ENTITY, "jurisdiction": NO_JURISDICTION}
    ]


def test_the_statements_do_what_the_placeholders_say() -> None:
    """Tax lives, one schedule, interest in the asset and no deferred tax."""
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.three_statement import build_three_statement_from_run

    config = _config(LENDER)
    run = run_v14_pipeline(config, validation_mode="strict")
    built = build_three_statement_from_run(run, config)
    assert built is not None
    rows = run["annual_rows"]
    for row, stated in zip(rows, built.income_statement, strict=True):
        rate = row["fx_rate"]
        assert stated.depreciation == pytest.approx(
            row["total_depreciation_lkr"] / rate
        )
    named = {item.acc_id: item.placeholder_name for item in load_determinations()}
    assert named["ACC-01"] == "one_schedule_from_tax_lives"
    assert named["ACC-03"] == "current_tax_only"
    assert not any("deferred" in name for name in vars(built.income_statement[0]))


def test_the_placeholder_file_names_no_project_and_matches_the_guard() -> None:
    text = CATALOG_PATH.read_text(encoding="utf-8").lower()
    text = text.replace(module.CATALOG_SCHEMA, "")
    for word in ("dutch", "whale", "kolonnawa", "mullikulam"):
        assert word not in text
    assert tuple(item.acc_id for item in load_determinations()) == ACC_DETERMINATION_IDS
    assert set(ACC_DETERMINATION_SUBJECTS) == set(ACC_DETERMINATION_IDS)


@pytest.mark.parametrize(
    "words",
    [
        # what #2052 asks for
        "tax depreciation and allowances|ACC-01",
        "Cost lines|ACC-02",
        "deferred tax|ACC-03",
        "borrowing cost|ACC-04",
        "useful lives|ACC-05",
        "Replacement|ACC-06",
        "currency|ACC-07",
        "Restoration|ACC-08",
        "joint arrangements|ACC-09",
        "before the commercial operation date|ACC-10",
        "Impairment|ACC-11",
        "standards|ACC-12",
        # what only the guard named before
        "entity boundary|ACC-12",
        "tax holiday|ACC-03",
        "VAT and levies|ACC-02",
        "revenue and lease|ACC-12",
        "intercompany fees|ACC-09",
        "withholding tax|ACC-03",
        "amortised cost and upfront fees|ACC-04",
        "major maintenance|ACC-06",
        "audit|ACC-12",
    ],
)
def test_the_guard_follows_the_issue_and_loses_no_subject(words: str) -> None:
    text, acc_id = words.split("|")
    assert text in ACC_DETERMINATION_SUBJECTS[acc_id]


# --- signed determinations ---------------------------------------------------------------


@pytest.mark.parametrize("scenario", [LENDER, WIND, BATTERY])
def test_a_signed_determination_is_listed_and_changes_no_figure(
    tmp_path: Path, scenario: str
) -> None:
    answers = {
        "acc_03": _answer(tmp_path, [_row(tmp_path, "ACC-03")], scenario=scenario),
        "acc_08": NOT_AVAILABLE,
    }
    config = _config(scenario)
    before = json.dumps(config, sort_keys=True, default=str)
    result = _result(config, answers, scenario=scenario)
    assert json.dumps(config, sort_keys=True, default=str) == before
    (row,) = _rows(result, "ACC-03")
    assert row["status"] == "signed_not_authenticated"
    assert row["signed"]["treatment"] == "As the signed opinion states."
    assert row["entity"] == "Company A"
    # The model still works under the placeholder treatment, and the row says so.
    assert row["treatment_in_use_name"] == "current_tax_only"
    assert row["treatment_in_use"].startswith("Current tax at the scenario's rate.")
    assert _rows(result, "ACC-08")[0]["source_text"].endswith("not available")
    assert _rows(result, "ACC-01")[0]["source_text"].endswith("still open")
    assert result["finance_eligible"] is False and result["bankable"] is False
    # The person's name stays in the private file.
    assert "Auditor" not in json.dumps(result)


def test_even_twelve_signed_determinations_qualify_nothing(tmp_path: Path) -> None:
    answer = _answer(tmp_path, [_row(tmp_path, acc) for acc in ACC_DETERMINATION_IDS])
    result = _result(_config(LENDER), dict.fromkeys(QUESTIONS, answer))
    assert (result["signed"], result["placeholders"]) == (12, 0)
    assert result["finance_eligible"] is False and result["bankable"] is False


def _with_entities(*pairs: tuple[str, str]) -> dict[str, Any]:
    entities = [{"entity": name, "jurisdiction": place} for name, place in pairs]
    return _config(LENDER) | {
        "accounting_determinations": {"enabled": True, "entities": entities}
    }


def test_each_entity_needs_its_own_determination(tmp_path: Path) -> None:
    config = _with_entities(("Company A", "Sri Lanka"), ("Company B", "Singapore"))
    one = {"acc_07": _answer(tmp_path, [_row(tmp_path, "ACC-07")])}
    result = _result(config, one)
    first, second = _rows(result, "ACC-07")
    assert (first["entity"], first["status"]) == (
        "Company A",
        "signed_not_authenticated",
    )
    assert (second["entity"], second["jurisdiction"]) == ("Company B", "Singapore")
    assert second["source_text"] == "PLACEHOLDER: no determination for this entity"
    assert result["placeholders"] == 23

    both = [
        _row(tmp_path, "ACC-07"),
        _row(tmp_path, "ACC-07", entity="company b", jurisdiction="Singapore"),
    ]
    result = _result(config, {"acc_07": _answer(tmp_path, both)})
    assert result["signed"] == 2


def test_an_answer_takes_only_its_own_determination(tmp_path: Path) -> None:
    rows = [_row(tmp_path, "ACC-03"), _row(tmp_path, "ACC-05")]
    result = _result(_config(LENDER), {"acc_03": _answer(tmp_path, rows)})
    assert result["signed"] == 1
    assert _rows(result, "ACC-05")[0]["status"] == "placeholder"


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"entity": "Company C"}, "not an entity of the scenario"),
        ({"jurisdiction": "Singapore"}, "is for 'Singapore'"),
        ({"entity": " "}, "entity must not be empty"),
        ({"entity": ["Company A", "Company B"]}, "entity must not be empty"),
        ({"signed_by": None}, "signed_by must not be empty"),
        ({"treatment": ""}, "treatment must not be empty"),
        ({"reference": None}, "reference must not be empty"),
        ({"signed_on": "2026-12-26"}, "is after"),
        ({"signed_on": "last week"}, "YYYY-MM-DD"),
        ({"signed_on": None}, "YYYY-MM-DD"),
        ({"determination": "ACC-13"}, "not one of"),
        ({"authenticated": True}, "unknown=.*authenticated"),
        ({"document": {"path": "opinion.pdf", "sha256": "0" * 64}}, "absolute"),
        ({"document": {"path": "/nowhere/x.pdf", "sha256": "0" * 64}}, "cannot read"),
    ],
)
def test_an_unusable_row_is_refused(
    tmp_path: Path, changes: dict[str, Any], says: str
) -> None:
    answer = _answer(tmp_path, [_row(tmp_path, "ACC-03", **changes)])
    with pytest.raises(AccountingDeterminationError, match=says):
        _result(_with_entities(("Company A", "Sri Lanka")), {"acc_03": answer})


def test_the_files_themselves_are_checked(tmp_path: Path) -> None:
    config = _config(LENDER)
    good = _answer(tmp_path, [_row(tmp_path, "ACC-03")])

    def refused(answers: dict[str, Any], says: str, scenario: str = LENDER) -> None:
        with pytest.raises(AccountingDeterminationError, match=says):
            _result(config, answers, scenario=scenario)

    refused({"acc_03": good | {"sha256": "0" * 64}}, "does not match")
    refused({"acc_03": good | {"valid_until": "2026-12-02"}}, "expired")
    refused({"acc_03": good}, "does not name", scenario=WIND)
    refused({"acc_04": good}, "does not hold ACC-04")
    refused({"acc_13": good}, "is not a question")
    twice = _answer(tmp_path, [_row(tmp_path, "ACC-03"), _row(tmp_path, "ACC-03")])
    refused({"acc_03": twice}, "twice for one entity")
    (tmp_path / "opinion.pdf").write_bytes(b"changed")
    answer = _document(tmp_path / "answer.yaml")
    refused({"acc_03": answer}, "does not match its SHA-256")
    inside = _document(CATALOG_PATH)
    refused({"acc_03": inside}, "outside the repository")
    path = tmp_path / "answer.yaml"
    path.write_text("schema: a\nschema: b\n", encoding="utf-8")
    refused({"acc_03": _document(path)}, "twice")
    path.write_text("[unclosed", encoding="utf-8")
    refused({"acc_03": _document(path)}, "not usable YAML")


@pytest.mark.parametrize(
    ("block", "says"),
    [
        (True, "may hold only"),
        ({"enable": True}, "may hold only"),
        ({"entities": []}, "true or false"),
        ({"enabled": "yes"}, "true or false"),
        ({"enabled": True, "entities": "Company A"}, "must be a list"),
        ({"enabled": True, "entities": [{"entity": "A"}]}, "missing="),
        (
            {
                "enabled": True,
                "entities": [
                    {"entity": "A", "jurisdiction": "Sri Lanka"},
                    {"entity": "a", "jurisdiction": "Sri Lanka"},
                ],
            },
            "listed twice",
        ),
    ],
)
def test_a_faulty_scenario_block_is_refused(block: Any, says: str) -> None:
    with pytest.raises(AccountingDeterminationError, match=says):
        _result(_config(LENDER) | {"accounting_determinations": block}, {})


# --- the questionnaire -------------------------------------------------------------------


def test_the_questionnaire_asks_all_twelve_and_states_each_placeholder() -> None:
    asked = [
        field
        for field in load_intake_catalog().fields
        if field.section == "accounting_determinations"
    ]
    assert [f.id.partition(".")[2] for f in asked] == list(QUESTIONS)
    for field, item in zip(asked, load_determinations(), strict=True):
        assert field.label == f"{item.acc_id}: {item.label}"
        assert item.asks in field.asks and "signed" in field.asks
        assert item.placeholder_treatment in field.calculates
        if item.alternative is not None:
            assert item.alternative in field.calculates


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_blank_file_works_once_it_is_filled_in(tmp_path: Path, question: str) -> None:
    path = tmp_path / "blank.yaml"
    text = determination_template(question)
    path.write_text(text, encoding="utf-8")
    with pytest.raises(AccountingDeterminationError):
        _result(_config(LENDER), {question: _document(path)})
    filled = yaml.safe_load(text)
    filled["scenarios"] = [LENDER]
    (row,) = filled["determinations"]
    row |= _row(tmp_path, row["determination"])
    path.write_text(yaml.safe_dump(filled), encoding="utf-8")
    assert _result(_config(LENDER), {question: _document(path)})["signed"] == 1


def _catalog(change: Callable[[dict[str, Any]], Any], path: Path) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    change(raw)
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda raw: raw["determinations"].pop(), "ACC-01 to ACC-12"),
        (lambda raw: raw["determinations"].reverse(), "ACC-01 to ACC-12"),
        (lambda raw: raw.update(schema="other"), "schema must be"),
        (lambda raw: raw["determinations"][0].pop("alternative"), "missing="),
        (
            lambda raw: raw["determinations"][0]["placeholder"].update(name=""),
            "must not be empty",
        ),
    ],
)
def test_a_faulty_placeholder_file_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict[str, Any]], Any],
    says: str,
) -> None:
    path = tmp_path / "determinations.yaml"
    _catalog(change, path)
    monkeypatch.setattr(module, "CATALOG_PATH", path)
    load_determinations.cache_clear()
    try:
        with pytest.raises(AccountingDeterminationError, match=says):
            load_determinations()
    finally:
        load_determinations.cache_clear()


# --- the run -----------------------------------------------------------------------------


def _intake(folder: Path, answers: dict[str, Any]) -> dict[str, Any]:
    prefix = "accounting_determinations."
    record = {
        "record_sha256": "r",
        "answers": {f"{prefix}{name}": {"value": v} for name, v in answers.items()},
    }
    path = folder / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return {"status": "submitted", "path": str(path), "record_sha256": "r"}


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_the_run_reports_only_when_asked_or_answered(
    tmp_path: Path, scenario: str
) -> None:
    path = str(ROOT / "scenarios" / scenario)
    assert _run_accounting_determinations({"status": "not_submitted"}, path) is None
    still_open = _intake(tmp_path, {"acc_03": UNANSWERED, "acc_04": NOT_AVAILABLE})
    assert _run_accounting_determinations(still_open, path) is None
    answer = _answer(tmp_path, [_row(tmp_path, "ACC-03")], scenario=scenario)
    report = _run_accounting_determinations(_intake(tmp_path, {"acc_03": answer}), path)
    assert report(path)["signed"] == 1
    changed = _intake(tmp_path, {"acc_03": answer}) | {"record_sha256": "other"}
    with pytest.raises(ValueError, match="changed during the run"):
        _run_accounting_determinations(changed, path)


def test_the_main_command_lists_them_and_keeps_every_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The construction-only route and the full route, with and without the block."""
    entity = {"entity": "Company A", "jurisdiction": "Sri Lanka"}
    for name in ("good_unit_test.yaml", BUILD_ONLY):
        found = []
        for block in (None, {"enabled": True, "entities": [entity]}):
            config = _config(name)
            if block is not None:
                config["accounting_determinations"] = block
            path = tmp_path / name
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            settings = {
                "config": str(path),
                "export_dir": str(tmp_path / "out"),
                "write_artifacts": False,
                "emit_all": False,
            }
            capsys.readouterr()
            cli.__wrapped__(OmegaConf.create(settings))
            text = capsys.readouterr().out
            found.append(json.loads(text[text.index("{\n") :]))
        plain, listed = found
        assert "accounting_determinations" not in plain
        assert listed.pop("accounting_determinations")["entities"] == [entity]
        for key in ("kpis", "annual_rows", "epc_margin", "debt_result"):
            assert (key in plain) is (key in listed)
            if key in plain:
                assert plain[key] == listed[key]
