"""A questionnaire record becomes a proposed scenario file, for any scenario (#2698)."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.lender_terms import validate_block
from analytics.run_intake import (
    apply_intake_to_scenario,
    build_intake_record,
    list_scenarios,
    load_intake_catalog,
    site_coordinates_required,
    synthetic_submission,
)
from analytics.scenario_proposal import (
    NOT_DEFINED,
    ScenarioProposalError,
    compare_results,
    edit_yaml_text,
    propose_scenario,
    render_changes,
)
from scripts import run_intake as cli

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "scenarios"
#: One wind farm, one battery-only project and one with a loan block of another project.
PROJECTS = (
    "mullikulam_2x50mw_mannar.yaml",
    "ceb_bess_10mw_capacity_charge.yaml",
    "dutchbay_lendercase_2025Q4.yaml",
)
WIND = PROJECTS[0]
LENDER = PROJECTS[2]
BUNDLE = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def _text(name: str) -> str:
    return (SCENARIOS / name).read_text("utf-8")


@pytest.fixture(scope="module")
def pages() -> dict[str, dict[str, Any]]:
    """The rows that the page shows, and sends back, for each scenario."""
    return {
        scenario["file"]: {
            row["row_id"]: row["current_value"]
            for section in scenario["yaml_full_sections"]
            for row in section.get("editable_rows", [])
        }
        for scenario in list_scenarios()
    }


def _record(
    file: str,
    rows: dict[str, Any],
    typed: dict[str, Any] | None = None,
    **answers: Any,
) -> dict[str, Any]:
    folder = SCENARIOS if (SCENARIOS / file).is_file() else cli.BUNDLE_DIR
    config = yaml.safe_load((folder / file).read_text("utf-8"))
    sub = synthetic_submission(load_intake_catalog(), file)
    if site_coordinates_required(config):
        sub["site_coordinates"] = {"latitude": 8.2, "longitude": 79.7}
    for name, value in answers.items():
        sub["answers"][name.replace("__", ".")] = {"status": "provided", "value": value}
    sub["yaml_field_values"] = {
        **rows,
        **{(k if "|" in k else f"{file}|{k}"): v for k, v in (typed or {}).items()},
    }
    return build_intake_record(sub, scenario_config=config)


# --- the text ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(SCENARIOS.glob("*.yaml")), ids=lambda p: p.name)
def test_every_scenario_can_be_edited_with_its_comments_kept(path: Path) -> None:
    text = path.read_text("utf-8")
    try:
        scenario = yaml.safe_load(text)
    except yaml.YAMLError:
        pytest.skip("holds several documents, so the page does not offer it")
    assert edit_yaml_text(text, scenario) == text
    after = copy.deepcopy(scenario)
    for value in after.values():
        if isinstance(value, dict):
            value["added_here"] = 1.5
    after["added_block"] = {"inside": {"deep": "a: #b"}}
    edited = edit_yaml_text(text, after)
    assert yaml.safe_load(edited) == after
    kept = [line for line in edited.splitlines() if line in text.splitlines()]
    assert kept == text.splitlines()


@pytest.mark.parametrize(
    ("text", "path", "value", "expected"),
    [
        ("a: 1  # why\nb: 2\n", ("a",), 3, "a: 3  # why\nb: 2\n"),
        ("a:  # open\nb: 2\n", ("a",), 3, "a: 3  # open\nb: 2\n"),
        ("a: {b: 1, c: 2}\n", ("a", "b"), 9, "a: {b: 9, c: 2}\n"),
        ("a: {b: 1}\n", ("a", "c"), 9, "a: {b: 1, c: 9}\n"),
        ("a: {}\n", ("a", "c"), 9, "a: {c: 9}\n"),
        ("a:\n  - {n: x, low: 1}\n", ("a", 0, "low"), 0.5, "a:\n  - {n: x, low: 0.5}\n"),
        ("a:\n  b: 1\n\n# next\nc: 2\n", ("a", "d"), 5, "a:\n  b: 1\n  d: 5\n\n# next\nc: 2\n"),
        ("a: |\n  one\n  two\nb: 1\n", ("a",), "x", "a: x\nb: 1\n"),
        ("a:\n  b: |\n    one\nc: 1\n", ("a", "d"), 2, "a:\n  b: |\n    one\n  d: 2\nc: 1\n"),
        ("a: 'x'\n", ("a",), "yes", "a: 'yes'\n"),
        ("a: 1", ("b",), 2, "a: 1\nb: 2"),
    ],
)  # fmt: skip
def test_edit_touches_only_its_own_value(
    text: str, path: tuple[Any, ...], value: Any, expected: str
) -> None:
    after = yaml.safe_load(text)
    node = after
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value
    assert edit_yaml_text(text, after) == expected


@pytest.mark.parametrize(
    ("text", "after"),
    [
        ("a: [1, 2]\n", {"a": [1, 2, 3]}),
        ("a:\n  b: 1\n", {"a": 5}),
        ("a: 1\nb: 2\n", {"a": 1}),
        ("a: &x {b: 1}\nc: *x\n", {"a": {"b": 2}, "c": {"b": 1}}),
    ],
)
def test_an_edit_that_cannot_be_exact_is_refused(text: str, after: Any) -> None:
    with pytest.raises(ScenarioProposalError):
        edit_yaml_text(text, after)


# --- the values -------------------------------------------------------------------------


@pytest.mark.parametrize("file", PROJECTS)
def test_an_untouched_page_changes_nothing(
    file: str, pages: dict[str, dict[str, Any]]
) -> None:
    text = _text(file)
    proposal = propose_scenario(text, file, _record(file, pages[file]))
    assert proposal.changes == ()
    assert proposal.text == text


@pytest.mark.parametrize("file", PROJECTS)
def test_a_typed_value_reaches_the_file_and_the_model(
    file: str, pages: dict[str, dict[str, Any]]
) -> None:
    text = _text(file)
    before = yaml.safe_load(text)
    typed = float(before["opex"]["usd_per_year"]) + 250_000
    record = _record(file, pages[file], {"opex.usd_per_year": str(typed)})
    proposal = propose_scenario(text, file, record)
    assert [(c.dotted, c.after) for c in proposal.changes] == [
        ("opex.usd_per_year", typed)
    ]
    changed = [
        (old, new)
        for old, new in zip(text.splitlines(), proposal.text.splitlines(), strict=True)
        if old != new
    ]
    assert len(changed) == 1
    results = {
        name: (a, b) for name, a, b in compare_results(before, proposal.scenario)
    }
    old, new = results["project_npv"]
    # Hand check: a yearly cost of 250,000 for the project's life, less any tax relief,
    # lowers the value by more than one year of it and by less than all of it.
    assert 250_000 < old - new < 250_000 * before["project"]["life_years"]


@pytest.mark.parametrize("file", PROJECTS[::2])
def test_an_answer_gives_the_file_what_a_run_uses(file: str) -> None:
    text = _text(file)
    record = _record(file, {}, lender_terms__payment_security="Letter of credit")
    proposal = propose_scenario(text, file, record, checked_on=date(2027, 3, 1))
    run_copy, _ = apply_intake_to_scenario(
        yaml.safe_load(text), record, checked_on=date(2027, 3, 1)
    )
    mine = yaml.safe_load(proposal.text)
    assert mine["lender_terms"]["recorded"] == run_copy["lender_terms"]["recorded"]
    # A scenario file cannot claim an answer, so this one must pass pre-flight unaided.
    assert "record_sha256" not in mine["lender_terms"]
    assert "answered" not in json.dumps(mine["lender_terms"])
    validate_block(yaml.safe_load(proposal.text))


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "answered"])
def test_a_changed_term_loses_the_label_of_its_old_value(typed: bool) -> None:
    scenario = yaml.safe_load(_text(WIND))
    scenario["lender_terms"] = {"status": {"tenor_years": "owner_decision"}}
    new = scenario["Financing_Terms"]["tenor_years"] - 1
    sub = synthetic_submission(load_intake_catalog(), WIND)
    if site_coordinates_required(scenario):
        sub["site_coordinates"] = {"latitude": 8.2, "longitude": 79.7}
    if typed:
        sub["yaml_field_values"] = {f"{WIND}|Financing_Terms.tenor_years": new}
    else:
        sub["answers"]["lender_terms.tenor_years"] = {
            "status": "provided",
            "value": new,
        }
    record = build_intake_record(sub, scenario_config=scenario)
    text = yaml.safe_dump(scenario, sort_keys=False)
    proposal = propose_scenario(text, WIND, record)
    assert proposal.scenario["Financing_Terms"]["tenor_years"] == new
    assert proposal.scenario["lender_terms"] == {
        "status": {"tenor_years": "placeholder"}
    }
    validate_block(yaml.safe_load(proposal.text))


@pytest.mark.parametrize(
    ("typed", "message"),
    [
        ({"opex.usd_per_year": ""}, "the box is empty"),
        ({"opex.usd_per_year": "3 million"}, "not a plain number"),
        ({"opex.usd_per_year": "nan"}, "not a plain number"),
        ({"opex.no_such_row": "1"}, "no longer has this row"),
        ({"project.capacity_factor": "0.9"}, "the model calculates this"),
        ({"project.grid_poi": "__new_grid_poi__"}, "was not saved"),
    ],
)
def test_a_value_the_scenario_cannot_take_is_refused(
    typed: dict[str, str], message: str, pages: dict[str, dict[str, Any]]
) -> None:
    record = _record(LENDER, pages[LENDER], typed)
    with pytest.raises(ScenarioProposalError, match=message):
        propose_scenario(_text(LENDER), LENDER, record)


def test_yes_and_no_stay_yes_and_no() -> None:
    text = "project: {name: x}\nswitch: {enabled: true, note: ~}\n"
    config = yaml.safe_load(text)
    sub = synthetic_submission(load_intake_catalog(), "x.yaml")
    sub["yaml_field_values"] = {
        "x.yaml|switch.enabled": "no",
        "x.yaml|switch.note": "0.5",
    }
    record = build_intake_record(sub, scenario_config=config)
    proposal = propose_scenario(text, "x.yaml", record)
    assert proposal.scenario["switch"] == {"enabled": False, "note": 0.5}
    sub["yaml_field_values"] = {"x.yaml|switch.enabled": "maybe"}
    record = build_intake_record(sub, scenario_config=config)
    with pytest.raises(ScenarioProposalError, match="answer yes or no"):
        propose_scenario(text, "x.yaml", record)


def test_one_term_given_twice_is_refused(pages: dict[str, dict[str, Any]]) -> None:
    record = _record(
        WIND,
        pages[WIND],
        {"Financing_Terms.debt_ratio": "0.5"},
        lender_terms__debt_ratio=0.6,
    )
    with pytest.raises(ScenarioProposalError, match="keep one"):
        propose_scenario(_text(WIND), WIND, record)


def test_a_file_that_changed_since_is_refused(
    pages: dict[str, dict[str, Any]],
) -> None:
    record = _record(WIND, pages[WIND])
    moved = _text(WIND).replace("debt_ratio: 0.7", "debt_ratio: 0.65")
    assert moved != _text(WIND)
    with pytest.raises(ScenarioProposalError, match="has changed since"):
        propose_scenario(moved, WIND, record)


def test_an_edited_record_and_a_wrong_file_are_refused(
    pages: dict[str, dict[str, Any]],
) -> None:
    record = _record(WIND, pages[WIND])
    with pytest.raises(ScenarioProposalError, match="was not made for"):
        propose_scenario(_text(LENDER), LENDER, record)
    record["yaml_field_values"][f"{WIND}|opex.usd_per_year"] = "1"
    with pytest.raises(ScenarioProposalError, match="not intact"):
        propose_scenario(_text(WIND), WIND, record)


def test_the_list_names_what_still_describes_the_old_value(
    pages: dict[str, dict[str, Any]],
) -> None:
    record = _record(LENDER, pages[LENDER], {"opex.usd_per_year": "9000000"})
    notes = " ".join(propose_scenario(_text(LENDER), LENDER, record).notes)
    assert "evidence register entry" in notes
    assert "does not move that range" in notes
    assert "`expected_results`" in notes


def test_a_scenario_the_model_refuses_is_not_proposed() -> None:
    before = yaml.safe_load(_text(WIND))
    after = copy.deepcopy(before)
    after["Financing_Terms"]["tenor_years"] = -3
    with pytest.raises(ScenarioProposalError, match="the model refuses"):
        compare_results(before, after)
    assert compare_results({"epc": {}}, {"epc": {}}) == []


def test_a_result_that_does_not_exist_is_said_to_be_undefined(
    pages: dict[str, dict[str, Any]],
) -> None:
    text = _text(WIND)
    record = _record(WIND, pages[WIND], {"opex.usd_per_year": "3000000"})
    proposal = propose_scenario(text, WIND, record)
    results = compare_results(yaml.safe_load(text), proposal.scenario)
    assert {name: b for name, _, b in results}["project_irr"] == NOT_DEFINED
    listing = render_changes(proposal, results, record_sha256="r", base_sha256="b")
    assert "| not defined |" in listing


# --- the command --------------------------------------------------------------------------


def _run(record: dict[str, Any], folder: Path, *extra: str) -> int:
    path = folder / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return cli.main(["propose", str(path), "--out-dir", str(folder / "out"), *extra])


def test_the_command_writes_beside_and_never_into_the_scenarios(
    tmp_path: Path, pages: dict[str, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    before = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SCENARIOS.iterdir()
        if p.is_file()
    }  # fmt: skip
    record = _record(WIND, pages[WIND], {"opex.usd_per_year": "1200000"})
    assert _run(record, tmp_path) == 0
    stem = Path(WIND).stem
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        f"{stem}.changes.md",
        f"{stem}.proposed.yaml",
    ]
    listing = (tmp_path / "out" / f"{stem}.changes.md").read_text("utf-8")
    assert "| `opex.usd_per_year` | 1120000 | 1200000 |" in listing
    assert record["record_sha256"] in listing and before[WIND] in listing
    assert _run(record, tmp_path) == 2  # never over an earlier proposal
    assert "already there" in capsys.readouterr().err
    assert before == {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SCENARIOS.iterdir()
        if p.is_file()
    }  # fmt: skip


def test_the_command_refuses_a_folder_in_the_repository(
    tmp_path: Path, pages: dict[str, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "record.json"
    path.write_text(json.dumps(_record(WIND, pages[WIND])), encoding="utf-8")
    assert cli.main(["propose", str(path), "--out-dir", str(ROOT / "outputs")]) == 2
    assert "outside this repository" in capsys.readouterr().err
    assert cli.main(["propose", str(path)]) == 2


def test_nothing_changed_writes_nothing(
    tmp_path: Path, pages: dict[str, dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(_record(WIND, pages[WIND]), tmp_path) == 0
    assert "no change" in capsys.readouterr().out
    assert list((tmp_path / "out").iterdir()) == []


def test_a_combined_scenario_changes_the_member_that_the_row_names(
    tmp_path: Path, pages: dict[str, dict[str, Any]]
) -> None:
    rows = pages[BUNDLE]
    members = {row.partition("|")[0] for row in rows}
    assert len(members) >= 2
    record = _record(BUNDLE, rows, {f"{LENDER}|opex.usd_per_year": "9000000"})
    assert _run(record, tmp_path) == 0
    stem = Path(LENDER).stem
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        f"{stem}.changes.md",
        f"{stem}.proposed.yaml",
    ]
    assert "one member of a combined" in (
        tmp_path / "out" / f"{stem}.changes.md"
    ).read_text("utf-8")
