"""Outside evidence and independent reviews of any scenario's feasibility (#1991)."""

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

from analytics import feasibility_inputs as module
from analytics.evidence_document import NOT_AVAILABLE, UNANSWERED
from analytics.feasibility_inputs import (
    CATALOG_PATH,
    INPUT_SCHEMA,
    REVIEW_SCHEMA,
    FeasibilityInputError,
    answer_template,
    feasibility_inputs_result,
    load_feasibility_inputs,
    plant_parts,
    report_requested,
    reviewed_scenario_sha256,
    supplied_answers,
)
from analytics.run_intake import (
    apply_intake_to_scenario,
    build_intake_record,
    document_choices,
    load_intake_catalog,
    synthetic_submission,
)
from analytics.run_manifest import config_sha256
from run_full_pipeline_v14 import _run_feasibility_inputs, cli

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
WIND = "blue_whale_wind_lot5b_2026.yaml"
BATTERY = "ceb_bess_10mw_capacity_charge.yaml"
HYBRID = "dutchbay_hybrid_bess_2025Q4.yaml"
SOLAR = "dutchbay_solar_only_2025Q4.yaml"
BUILD_ONLY = "kolonnawa_epc_100mw.yaml"
TODAY = date(2026, 12, 25)
INPUTS, REVIEWS = load_feasibility_inputs()
INPUT_IDS = [item.id for item in INPUTS]
REVIEW_IDS = [item.id for item in REVIEWS]


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence(folder: Path, name: str) -> dict[str, str]:
    path = folder / f"{name}.pdf"
    path.write_bytes(f"evidence {name}".encode())
    return {"path": str(path), "sha256": _sha(path)}


def _document(path: Path) -> dict[str, Any]:
    return {
        "issuer": "An engineering firm",
        "issue_date": "2026-12-01",
        "valid_until": "2027-12-01",
        "path": str(path),
        "sha256": _sha(path),
        "terms": {},
    }


def _write(folder: Path, name: str, raw: Any) -> dict[str, Any]:
    path = folder / f"{name}.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return _document(path)


def _input(folder: Path, name: str, scenario: str, **changes: Any) -> dict[str, Any]:
    spec = {item.id: item for item in INPUTS}[name]
    raw = {
        "schema": INPUT_SCHEMA,
        "scenarios": [scenario],
        "input": name,
        "status": "real",
        "values": dict.fromkeys(spec.values, "as measured"),
        "source": {
            "prepared_by": "E. Engineer",
            "dated": "2026-11-01",
            "reference": "Report 3",
        },
        "documents": {
            doc: _evidence(folder, f"{name}-{doc}") for doc in spec.documents
        },
    }
    return _write(folder, name, raw | changes)


def _review(folder: Path, name: str, scenario: str, **changes: Any) -> dict[str, Any]:
    raw = {
        "schema": REVIEW_SCHEMA,
        "scenarios": [scenario],
        "review": name,
        "reviewer": f"Reviewer of {name}",
        "organisation": "An independent firm",
        "independent_of_the_study_team": True,
        "scenario_sha256": config_sha256(_config(scenario)),
        "outcome": "accepted",
        "signed_on": "2026-12-20",
        "record": _evidence(folder, name),
    }
    return _write(folder, name, raw | changes)


def _result(
    scenario: str,
    answers: dict[str, Any],
    *,
    debt: dict[str, Any] | None = None,
    feeder: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = _config(scenario)
    return feasibility_inputs_result(
        config,
        scenario_sha256=config_sha256(config),
        answers=answers,
        supplied=supplied_answers(answers, scenario=scenario, on=TODAY),
        debt_result=debt,
        feeder_data=feeder,
    )


def _row(result: dict[str, Any], name: str) -> dict[str, Any]:
    (row,) = [r for r in (*result["inputs"], *result["reviews"]) if r["id"] == name]
    return dict(row)


def _held(result: dict[str, Any]) -> None:
    for key in ("qualified", "bankable", "finance_eligible", "wind_source_accepted"):
        assert result[key] is False
    assert result["reliance"]["status"] == "held"


# --- placeholders ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", sorted(path.name for path in (ROOT / "scenarios").glob("*.yaml"))
)
def test_every_scenario_lists_its_inputs_and_no_review_is_done(name: str) -> None:
    try:
        _config(name)
    except yaml.YAMLError:
        pytest.skip("an example file that is not one YAML document")
    result = _result(name, {})
    assert [row["id"] for row in result["inputs"]] == INPUT_IDS
    assert {row["status"] for row in result["inputs"]} <= {
        "placeholder",
        "not_applicable",
    }
    assert [row["status"] for row in result["reviews"]] == ["not_done"] * 3
    _held(result)
    json.dumps(result)


@pytest.mark.parametrize(
    ("scenario", "battery", "wind"),
    [
        (LENDER, False, True),
        (WIND, True, True),
        ("mullikulam_2x50mw_mannar.yaml", False, True),
        ("blue_whale_wind_10mw_2032.yaml", True, True),
        ("dutchbay_consolidated_130mw_2032.yaml", True, True),
        ("dutchbay_spv_blue_whale_basis_2026.yaml", True, True),
        ("dutchbay_spv_t15_10mw_2032.yaml", True, True),
        (BATTERY, True, False),
        (HYBRID, True, True),
        (SOLAR, False, False),
        (BUILD_ONLY, False, False),
        ("nso250_ltl_unit_base.yaml", True, False),
    ],
)
def test_a_scenario_is_asked_only_about_its_own_plant(
    scenario: str, battery: bool, wind: bool
) -> None:
    assert plant_parts(_config(scenario)) == {"battery": battery, "wind": wind}
    result = _result(scenario, {})
    assert result["counts"]["placeholder"] == 3 * battery + 2 * wind


def test_an_unknown_generator_is_still_asked_about_wind() -> None:
    blocks = {"unit_a": {"capacity_mw": 5.0, "capacity_factor": 0.3}}
    config = {"generation": {"technologies": blocks}}
    assert plant_parts(config)["wind"] is True


@pytest.mark.parametrize(
    ("name", "block", "wind"),
    [
        ("spv_wind", {"type": "wind"}, True),
        ("spv_one", {}, True),
        ("spv_one", {"type": "onshore wind"}, True),
        ("solar_farm", {"type": "Wind"}, True),
        ("wind_and_solar", {}, True),
        ("wind", {"type": "solar"}, False),
        ("solar", {}, False),
        ("roof_pv2", {}, False),
        ("unit_a", {"type": "solar_pv"}, False),
        ("unit_a", {"type": "hydro"}, False),
        ("mini_hydro", {}, False),
        ("unit_a", {"type": "tidal"}, False),
        ("run_of_river", {}, False),
        ("unit_a", {"type": "geothermal"}, False),
    ],
)
def test_a_type_then_whole_words_say_what_generates(
    name: str, block: dict[str, Any], wind: bool
) -> None:
    """A project company called SPV is not a PV plant, and hydropower is not wind."""
    unit = {"capacity_mw": 5.0, "capacity_factor": 0.3} | block
    config = {"generation": {"technologies": {name: unit}}}
    assert plant_parts(config) == {"battery": False, "wind": wind}
    # Beside a battery, and with no capacity factor of its own.
    del unit["capacity_factor"]
    battery = {"type": "bess", "power_mw": 5.0, "energy_mwh": 20.0}
    mixed = {"generation": {"technologies": {name: unit, "store": battery}}}
    assert plant_parts(mixed) == {"battery": True, "wind": wind}


def test_a_battery_carried_into_the_results_takes_evidence(tmp_path: Path) -> None:
    from analytics.storage_headline import apply_headline_storage_option

    config = _config(WIND)
    assert plant_parts(apply_headline_storage_option(config))["battery"] is True
    options = {
        k: v for k, v in config["storage_options"].items() if k != "headline_option"
    }
    assert plant_parts(config | {"storage_options": options})["battery"] is False
    name = "battery_equipment_data"
    row = _row(_result(WIND, {name: _input(tmp_path, name, WIND)}), name)
    assert row["status"] == "real"


@pytest.mark.parametrize(
    ("scenario", "share"), [("mullikulam_2x50mw_mannar.yaml", 0.6), (WIND, 0.6)]
)
def test_a_review_counts_beside_an_answer_that_the_run_applies(
    tmp_path: Path, scenario: str, share: float
) -> None:
    """Adding the signed review changes the record, but not what was reviewed."""
    source = _config(scenario)
    catalog = load_intake_catalog()

    def as_run(share: float, answers: dict[str, Any]) -> dict[str, Any]:
        sub = synthetic_submission(catalog, scenario)
        sub["site_coordinates"] = {"latitude": 7.5, "longitude": 80.2}
        sub["answers"]["lender_terms.debt_ratio"] = {
            "status": "provided",
            "value": share,
        }
        for key, value in answers.items():
            sub["answers"][f"feasibility_inputs.{key}"] = {
                "status": "provided",
                "value": value,
            }
        record = build_intake_record(sub, catalog=catalog, scenario_config=source)
        return apply_intake_to_scenario(source, record, checked_on=TODAY)[0]

    name = "review_wind_and_grid"
    first = as_run(share, {})
    signed = reviewed_scenario_sha256(first)
    review = {name: _review(tmp_path, name, scenario, scenario_sha256=signed)}
    second = as_run(share, review)
    assert config_sha256(second) != config_sha256(first)
    for config, status in (
        (second, "done"),
        (as_run(share - 0.05, review), "not_done"),
    ):
        result = feasibility_inputs_result(
            config,
            scenario_sha256=reviewed_scenario_sha256(config),
            answers=review,
            supplied=supplied_answers(review, scenario=scenario, on=TODAY),
            debt_result=None,
            feeder_data=None,
        )
        assert _row(result, name)["status"] == status


def test_open_and_not_available_are_told_apart() -> None:
    result = _result(
        HYBRID,
        {
            "site_wind_measurements": NOT_AVAILABLE,
            "turbine_curve_data": UNANSWERED,
            "review_wind_and_grid": NOT_AVAILABLE,
        },
    )
    assert _row(result, "site_wind_measurements")["status_text"].endswith(
        "not available"
    )
    assert _row(result, "turbine_curve_data")["status_text"].endswith("still open")
    # A review has no placeholder, whatever the answer says.
    assert _row(result, "review_wind_and_grid")["status"] == "not_done"


def test_the_catalog_names_no_project_and_the_form_agrees_with_it() -> None:
    text = CATALOG_PATH.read_text(encoding="utf-8").lower()
    text = text.replace("dutchbay.feasibility_inputs.v1", "")
    for word in ("dutch", "whale", "kolonnawa", "mullikulam", "kalpitiya"):
        assert word not in text
    asked = {
        field.id.partition(".")[2]: field
        for field in load_intake_catalog().fields
        if field.section == "feasibility_inputs"
    }
    assert list(asked) == INPUT_IDS + REVIEW_IDS
    for item in INPUTS:
        assert asked[item.id].label == item.label
        assert item.asks in asked[item.id].asks
        assert item.placeholder_treatment in asked[item.id].calculates
    for review in REVIEWS:
        assert review.asks in asked[review.id].asks
        assert "No placeholder can replace it" in asked[review.id].calculates
        choices = document_choices(asked[review.id])
        assert not any("placeholder" in text for text in choices.values())


# --- supplied evidence -------------------------------------------------------------------


@pytest.mark.parametrize("status", ["real", "estimated"])
def test_a_supplied_input_shows_its_status_and_keeps_its_values_private(
    tmp_path: Path, status: str
) -> None:
    name = "site_wind_measurements"
    for scenario in (LENDER, WIND):
        answer = _input(tmp_path, name, scenario, status=status)
        result = _result(scenario, {name: answer})
        row = _row(result, name)
        assert (row["status"], row["placeholder"]) == (status, None)
        assert row["status_text"].endswith("not authenticated")
        assert result["counts"][status] == 1
        # The results still rest on the scenario's own energy, and the row says so.
        assert "own estimate" in row["used_in_results"]
        for private in ("Engineer", "as measured", str(tmp_path)):
            assert private not in json.dumps(result)
        _held(result)


def test_everything_supplied_and_reviewed_still_qualifies_nothing(
    tmp_path: Path,
) -> None:
    answers = {name: _input(tmp_path, name, HYBRID) for name in INPUT_IDS}
    answers |= {name: _review(tmp_path, name, HYBRID) for name in REVIEW_IDS}
    result = _result(HYBRID, answers, feeder={"open_items": []})
    assert result["counts"]["real"] == 5
    assert result["counts"]["reviews_done"] == 3
    assert result["grid"]["status"] == "real"
    assert "Reviewer of" not in json.dumps(result)
    _held(result)


def test_a_review_counts_only_for_the_scenario_it_read(tmp_path: Path) -> None:
    name = "review_wind_and_grid"
    refused = _review(tmp_path, name, WIND, outcome="not_accepted")
    row = _row(_result(WIND, {name: refused}), name)
    assert (row["status"], row["outcome"]) == ("done", "not_accepted")
    stale = _review(tmp_path, name, WIND, scenario_sha256="0" * 64)
    row = _row(_result(WIND, {name: stale}), name)
    assert (row["status"], row["outcome"]) == ("not_done", None)
    assert "another version" in row["status_text"]


def _refused(scenario: str, answers: dict[str, Any], says: str) -> None:
    with pytest.raises(FeasibilityInputError, match=says):
        _result(scenario, answers)


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"status": "placeholder"}, "real or estimated"),
        ({"status": True}, "real or estimated"),
        ({"scenarios": [WIND]}, "does not name"),
        ({"input": "turbine_curve_data"}, "the file is for"),
        ({"values": {}}, "missing="),
        ({"schema": REVIEW_SCHEMA}, "schema must be"),
        ({"accepted": True}, "unknown=.*accepted"),
        ({"documents": {}}, "missing=.*evidence"),
        (
            {"documents": {"evidence": {"path": "a.pdf", "sha256": "0" * 64}}},
            "absolute",
        ),
        (
            {"documents": {"evidence": {"path": "/no/a.pdf", "sha256": "0" * 64}}},
            "cannot read",
        ),
        (
            {
                "source": {
                    "prepared_by": "E",
                    "dated": "2026-12-26",
                    "reference": "R",
                }
            },
            "is after",
        ),
        (
            {"source": {"prepared_by": "", "dated": "2026-12-01", "reference": "R"}},
            "prepared_by must not be empty",
        ),
    ],
)
def test_an_unusable_input_is_refused(
    tmp_path: Path, changes: dict[str, Any], says: str
) -> None:
    name = "site_wind_measurements"
    _refused(LENDER, {name: _input(tmp_path, name, LENDER, **changes)}, says)


@pytest.mark.parametrize("value", [None, "", True, -1.0, float("nan"), [1]])
def test_a_stated_value_must_be_usable(tmp_path: Path, value: Any) -> None:
    name = "site_wind_measurements"
    spec = {item.id: item for item in INPUTS}[name]
    values = dict.fromkeys(spec.values, 80) | {"uncertainty_pct": value}
    _refused(
        LENDER, {name: _input(tmp_path, name, LENDER, values=values)}, "uncertainty_pct"
    )


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"reviewer": ""}, "reviewer must not be empty"),
        ({"organisation": None}, "organisation must not be empty"),
        ({"independent_of_the_study_team": False}, "must be independent"),
        ({"independent_of_the_study_team": "yes"}, "must be independent"),
        ({"outcome": "fine"}, "outcome must be one of"),
        ({"scenario_sha256": "abc"}, "64 lowercase hex"),
        ({"signed_on": "2026-12-26"}, "is after"),
        ({"review": "review_wind_and_grid"}, "the file is for"),
        ({"record": {"path": "/no/x.pdf", "sha256": "0" * 64}}, "cannot read"),
    ],
)
def test_an_unusable_review_is_refused(
    tmp_path: Path, changes: dict[str, Any], says: str
) -> None:
    name = "review_code_and_provenance"
    _refused(LENDER, {name: _review(tmp_path, name, LENDER, **changes)}, says)


def test_evidence_must_be_its_own_and_fit_the_plant(tmp_path: Path) -> None:
    one, two = REVIEW_IDS[:2]
    same = _review(tmp_path, two, LENDER, reviewer=f"reviewer OF  {one}")
    _refused(LENDER, {one: _review(tmp_path, one, LENDER), two: same}, "its own")
    shared = _evidence(tmp_path, one)
    copy = _review(tmp_path, two, LENDER, record=shared)
    _refused(LENDER, {one: _review(tmp_path, one, LENDER), two: copy}, "its own")
    curve = "turbine_curve_data"
    both = {"evidence": shared, "permission": shared}
    twice = _input(tmp_path, curve, LENDER, documents=both)
    _refused(LENDER, {curve: twice}, "two documents")
    duty = "battery_restoration_duty"
    _refused(LENDER, {duty: _input(tmp_path, duty, LENDER)}, "has no battery")
    _refused(LENDER, {"covenant_rows": UNANSWERED}, "is not a question")
    changed = _input(tmp_path, curve, LENDER)
    (tmp_path / f"{curve}-permission.pdf").write_bytes(b"changed")
    _refused(LENDER, {curve: changed}, "does not match")
    _refused(LENDER, {curve: _document(CATALOG_PATH)}, "outside the repository")


@pytest.mark.parametrize("name", INPUT_IDS + REVIEW_IDS)
def test_a_blank_file_works_only_once_it_is_filled_in(
    tmp_path: Path, name: str
) -> None:
    path = tmp_path / "blank.yaml"
    path.write_text(answer_template(name), encoding="utf-8")
    _refused(HYBRID, {name: _document(path)}, name)
    blank = yaml.safe_load(answer_template(name))
    make = _input if name in INPUT_IDS else _review
    answer = make(tmp_path, name, HYBRID)
    filled = yaml.safe_load(Path(answer["path"]).read_text(encoding="utf-8"))
    assert set(blank) == set(filled)
    assert _row(_result(HYBRID, {name: answer}), name)["status"] in ("real", "done")


# --- the model's own check and the grid pointer --------------------------------------------


@pytest.fixture(scope="module", params=[LENDER, BATTERY])
def debt_result(request: pytest.FixtureRequest) -> dict[str, Any]:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    path = ROOT / "scenarios" / request.param
    run = run_v14_pipeline(str(path), validation_mode="strict")
    return dict(run["debt_result"])


def test_the_model_answers_the_coverage_question(debt_result: dict[str, Any]) -> None:
    found = _result(LENDER, {}, debt=debt_result)["coverage"]
    service = debt_result["debt_service_total"]
    tested = [
        row
        for row in debt_result["annual_row_debt_period_map"]
        if service[row["debt_period"]] > 0
    ]
    assert found["status"] == "complete"
    assert found["rows"] == len(tested) > 0
    # One year's cash flow taken out: the check, not a person, says incomplete.
    rows = [dict(row) for row in debt_result["annual_row_debt_period_map"]]
    del rows[1]["cfads_usd"]
    broken = debt_result | {"annual_row_debt_period_map": rows}
    found = _result(LENDER, {}, debt=broken)["coverage"]
    assert found["status"] == "incomplete"
    assert "row 1" in found["detail"]
    assert _result(LENDER, {})["coverage"]["status"] == "not_applicable"
    assert not any("covenant" in name for name in INPUT_IDS)


def test_the_grid_question_points_to_the_feeder_data() -> None:
    for feeder, status in (
        (None, "placeholder"),
        ({"open_items": ["line"]}, "placeholder"),
        ({"open_items": []}, "real"),
    ):
        grid = _result(WIND, {}, feeder=feeder)["grid"]
        assert (grid["status"], grid["asked_under"]) == (status, "feeder_data")


# --- settings and the run ----------------------------------------------------------------


def test_the_scenario_switch() -> None:
    assert report_requested({}) is False
    assert report_requested({"feasibility_inputs": {"enabled": True}}) is True
    for bad in (True, {}, {"enabled": "yes"}, {"enabled": True, "qualified": True}):
        with pytest.raises(FeasibilityInputError):
            report_requested({"feasibility_inputs": bad})


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda raw: raw["reviews"].pop(), "exactly 3 reviews"),
        (lambda raw: raw["inputs"].append(raw["inputs"][0]), "each input once"),
        (lambda raw: raw["inputs"][0].update(needs="solar"), "needs must be"),
        (lambda raw: raw["reviews"][0].update(placeholder={}), "unknown=.*placeholder"),
        (lambda raw: raw.update(schema="other"), "schema must be"),
    ],
)
def test_a_faulty_catalog_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict[str, Any]], Any],
    says: str,
) -> None:
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    change(raw)
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setattr(module, "CATALOG_PATH", path)
    load_feasibility_inputs.cache_clear()
    try:
        with pytest.raises(FeasibilityInputError, match=says):
            load_feasibility_inputs()
    finally:
        load_feasibility_inputs.cache_clear()


def _intake(folder: Path, answers: dict[str, Any]) -> dict[str, Any]:
    record = {
        "record_sha256": "r",
        "answers": {
            f"feasibility_inputs.{k}": {"value": v} for k, v in answers.items()
        },
    }
    path = folder / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return {"status": "submitted", "path": str(path), "record_sha256": "r"}


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_the_run_lists_only_when_asked_or_answered(
    tmp_path: Path, scenario: str
) -> None:
    path = str(ROOT / "scenarios" / scenario)
    assert _run_feasibility_inputs({"status": "not_submitted"}, path) is None
    still_open = _intake(tmp_path, {"turbine_curve_data": NOT_AVAILABLE})
    assert _run_feasibility_inputs(still_open, path) is None
    name = "review_code_and_provenance"
    intake = _intake(tmp_path, {name: _review(tmp_path, name, scenario)})
    report = _run_feasibility_inputs(intake, path)
    assert report(path, {})["counts"]["reviews_done"] == 1
    with pytest.raises(ValueError, match="changed during the run"):
        _run_feasibility_inputs(intake | {"record_sha256": "other"}, path)


def test_the_main_command_lists_them_and_keeps_every_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The construction-only route and the full route, with and without the switch."""
    for name in ("good_unit_test.yaml", BUILD_ONLY):
        found = []
        for switch in (False, True):
            config = _config(name)
            if switch:
                config["feasibility_inputs"] = {"enabled": True}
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
        assert "feasibility_inputs" not in plain
        report = listed["feasibility_inputs"]
        assert report["scenario_sha256"] == config_sha256(config)
        _held(report)
        for key in ("kpis", "annual_rows", "epc_margin", "debt_result"):
            assert (key in plain) is (key in listed)
            if key in plain:
                assert plain[key] == listed[key]
