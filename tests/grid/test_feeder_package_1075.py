"""Feeder data: supplied items, placeholders and the study, for any scenario (#1075)."""

from __future__ import annotations

import cmath
import hashlib
import json
import math
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

from analytics.contracts_v14 import CurtailmentShareResult
from analytics.evidence_document import NOT_AVAILABLE, UNANSWERED
from analytics.grid.feeder_evidence_guard import (
    CandidateFeederSubmission,
    evaluate_feeder_evidence_guard,
)
from analytics.grid.feeder_package import (
    ITEMS_PATH,
    PACKAGE_SCHEMA,
    SOURCE_FIELDS,
    STATUSES,
    FeederPackage,
    FeederPackageError,
    build_feeder_package,
    feeder_data_result,
    item_template,
    load_feeder_items,
    run_feeder_study,
    supplied_items,
)
from analytics.run_intake import load_intake_catalog
from finance.epc_margin import validate_epc_block
from finance.self_curtailment_v14 import resolve_self_curtailment_decimal
from run_full_pipeline_v14 import _run_feeder_data, cli

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
WIND = "blue_whale_wind_lot5b_2026.yaml"
BATTERY = "ceb_bess_10mw_capacity_charge.yaml"
#: Three projects: 220 kV, 33 kV, and a scenario with no grid block at all.
SCENARIOS = (LENDER, WIND, BATTERY)
TODAY = date(2026, 12, 25)
ITEM_IDS = tuple(item.id for item in load_feeder_items().items)


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / "scenarios" / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _values(scenario: str, item_id: str) -> dict[str, Any]:
    """Usable values for one item: its placeholder, as a person would type it."""
    package = build_feeder_package(_config(scenario), scenario=scenario)
    return {
        name: list(value) if isinstance(value, tuple) else value
        for name, value in package.items[item_id].values.items()
    }


def _package(
    folder: Path,
    scenario: str,
    items: dict[str, dict[str, Any]],
    *,
    status: str = "real",
    edit: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[Path, str]:
    """Write one package file, with a source document beside it."""
    document = folder / "utility_letter.pdf"
    document.write_bytes(b"signed letter")
    raw: dict[str, Any] = {
        "schema": PACKAGE_SCHEMA,
        "scenarios": [scenario],
        "items": {
            item_id: {
                "status": status,
                "values": {**_values(scenario, item_id), **changed},
                "source": {
                    name: "2026-12-01" if name.endswith("date") else f"some {name}"
                    for name in SOURCE_FIELDS
                },
                "evidence": {"path": str(document), "sha256": _sha(document)},
            }
            for item_id, changed in items.items()
        },
    }
    if edit is not None:
        edit(raw)
    path = folder / "feeder.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path, _sha(path)


def _build(folder: Path, scenario: str, *args: Any, **kwargs: Any) -> FeederPackage:
    path = _package(folder, scenario, *args, **kwargs)
    supplied = supplied_items({}, scenario=scenario, on=TODAY, package=path)
    return build_feeder_package(_config(scenario), scenario=scenario, supplied=supplied)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_scenario_gets_a_labelled_placeholder_for_its_own_plant(
    scenario: str,
) -> None:
    config = _config(scenario)
    package = build_feeder_package(config, scenario=scenario)
    assert package.open_items == ITEM_IDS
    assert package.classification == "placeholder"
    generation = package.value("time_series.generation_mw")
    assert max(generation) == pytest.approx(config["project"]["capacity_mw"])
    report = feeder_data_result(package)
    assert [row["status"] for row in report["items"]] == ["placeholder"] * 9
    assert report["finance_eligible"] is False
    assert report["study"] is None
    for row in report["items"]:
        assert row["source_text"].startswith("PLACEHOLDER")
        for held in row["values"].values():
            assert held["basis"] and held["basis"] != "supplied"


def test_the_placeholder_uses_the_scenarios_own_grid_facts() -> None:
    lender = build_feeder_package(_config(LENDER), scenario=LENDER)
    wind = build_feeder_package(_config(WIND), scenario=WIND)
    assert lender.plant_mw == 147.0  # 14 turbines, never the frozen 15-turbine case
    assert lender.value("topology.line_side") == "grid"
    assert lender.value("topology.grid_kv") == 220.0
    assert wind.value("topology.line_side") == "plant"
    assert wind.value("topology.plant_kv") == 33.0
    for package, name in ((lender, LENDER), (wind, WIND)):
        grid = _config(name)["grid"]
        assert package.value("topology.poc_bus") == grid["poc"]["bus_name"]
        assert package.value("line.x1_ohm_per_km") == grid["connection_x_ohm"]
        assert (
            package.value("source_equivalent.fault_level_mva")
            == grid["source_fault_level_mva"]
        )
        assert (
            package.items["line"].basis["x1_ohm_per_km"]
            == "scenario: grid.connection_x_ohm"
        )


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("item_id", ITEM_IDS)
def test_real_items_can_come_one_at_a_time(
    tmp_path: Path, scenario: str, item_id: str
) -> None:
    package = _build(tmp_path, scenario, {item_id: {}})
    assert item_id not in package.open_items
    assert len(package.open_items) == 8
    assert package.classification == "placeholder"
    row = next(
        row for row in feeder_data_result(package)["items"] if row["id"] == item_id
    )
    assert row["status"] == "real"
    assert row["source_text"] == "Supplied document, not authenticated"
    assert row["source"]["usage_permission"] == "some usage_permission"
    assert row["evidence_sha256"] and row["package_sha256"]


def test_placeholders_follow_a_supplied_voltage(tmp_path: Path) -> None:
    package = _build(
        tmp_path, BATTERY, {"transformer": {"grid_kv": 132.0, "plant_kv": 11.0}}
    )
    assert package.value("topology.grid_kv") == 132.0
    assert package.value("source_equivalent.nominal_kv") == 132.0
    assert package.value("topology.plant_kv") == 11.0


@pytest.mark.parametrize("status", STATUSES)
def test_only_documented_items_leave_the_placeholder_class(
    tmp_path: Path, status: str
) -> None:
    package = _build(tmp_path, WIND, dict.fromkeys(ITEM_IDS, {}), status=status)
    documented = status in {"real", "engineer_prepared"}
    assert package.classification == (
        "supplied_not_authenticated" if documented else "placeholder"
    )
    assert package.open_items == (() if documented else ITEM_IDS)


def _drop(*path: str) -> Callable[[dict[str, Any]], None]:
    def edit(raw: dict[str, Any]) -> None:
        for key in path[:-1]:
            raw = raw[key]
        del raw[path[-1]]

    return edit


def _put(value: Any, *path: str) -> Callable[[dict[str, Any]], None]:
    def edit(raw: dict[str, Any]) -> None:
        for key in path[:-1]:
            raw = raw[key]
        raw[path[-1]] = value

    return edit


LINE = ("items", "line")


@pytest.mark.parametrize(
    ("edit", "says"),
    [
        (_drop(*LINE, "values", "x0_ohm_per_km"), r"line\.values.*x0_ohm_per_km"),
        (_put(1, *LINE, "values", "extra"), r"line\.values.*extra"),
        (_put(None, *LINE, "values", "length_km"), r"line\.length_km needs a number"),
        (_put(True, *LINE, "values", "length_km"), r"line\.length_km needs a number"),
        (_put(0, *LINE, "values", "length_km"), r"line\.length_km must be above"),
        (_put(1.5, *LINE, "values", "circuits"), r"line\.circuits needs a whole"),
        (_put(-1, *LINE, "values", "r1_ohm_per_km"), r"r1_ohm_per_km is below"),
        (_put(1, *LINE, "values", "emergency_amps"), r"emergency_amps is below"),
        (_drop(*LINE, "source", "usage_permission"), r"source.*usage_permission"),
        (_put(" ", *LINE, "source", "custody"), r"source\.custody needs text"),
        (_put("soon", *LINE, "source", "issue_date"), r"issue_date needs"),
        (_put("genuine", *LINE, "status"), r"status must be one of"),
        (_put(None, *LINE, "evidence"), r"needs the source document"),
        (_put("0" * 64, *LINE, "evidence", "sha256"), r"does not match its SHA-256"),
        (_put([WIND], "scenarios"), r"not for the scenario"),
        (_put("other", "schema"), r"schema must be"),
        (_put({}, "items"), r"supplies no item"),
        (_put({}, "items", "weather"), r"unknown feeder item 'weather'"),
    ],
)
def test_an_unusable_package_is_refused_by_name(
    tmp_path: Path, edit: Callable[[dict[str, Any]], None], says: str
) -> None:
    with pytest.raises(FeederPackageError, match=says):
        _build(tmp_path, LENDER, {"line": {}}, edit=edit)


@pytest.mark.parametrize(
    ("items", "says"),
    [
        # The frozen 15-turbine series never fits the 14-turbine plant.
        (
            {"time_series": {"generation_mw": [157.5] * 24}},
            r"reaches 157\.5 MW.*plant is 147 MW",
        ),
        ({"time_series": {"load_mw": [0.0]}}, r"load_mw has 1 time steps"),
        ({"dispatch_schedule": {"instructed_mw": [0.0] * 8760}}, r"8760 time steps"),
        ({"dispatch_schedule": {"instructed_mw": [147.0] * 24}}, r"\[0\] is 147 MW"),
        ({"time_series": {"timezone": "Asia/Nowhere"}}, r"unknown time zone"),
        ({"time_series": {"timezone": "Asia/Colombo"}}, r"UTC offset"),
        ({"time_series": {"start": "2026-01-01T00:00:00"}}, r"UTC offset"),
        ({"time_series": {"generation_mw": []}}, r"one number per step"),
        ({"time_series": {"missing_steps": 25}}, r"missing_steps"),
        ({"time_series": {"voltage_min_pu": 1.1}}, r"voltage_min_pu must be below"),
        ({"source_equivalent": {"nominal_kv": 132.0}, "topology": {}}, r"is 132 kV"),
        ({"transformer": {"plant_kv": 11.0}, "topology": {}}, r"is 11 kV"),
        ({"transformer": {"earthing": "impedance"}}, r"earthing"),
        ({"transformer": {"earthing_r_ohm": 5.0}}, r"earthing"),
        ({"transformer": {"vector_group": "Zz0"}}, r"vector_group must be one of"),
        ({"topology": {"poc_bus": ""}}, r"poc_bus needs text"),
    ],
)
def test_items_that_do_not_fit_are_refused_by_name(
    tmp_path: Path, items: dict[str, dict[str, Any]], says: str
) -> None:
    with pytest.raises(FeederPackageError, match=says):
        _build(tmp_path, LENDER, items)


def test_the_file_itself_is_checked(tmp_path: Path) -> None:
    path, sha256 = _package(tmp_path, LENDER, {"line": {}})

    def read(target: Path, digest: str) -> None:
        supplied_items({}, scenario=LENDER, on=TODAY, package=(target, digest))

    read(path, sha256)
    with pytest.raises(FeederPackageError, match="does not match its SHA-256"):
        read(path, "0" * 64)
    with pytest.raises(FeederPackageError, match="cannot read the file"):
        read(tmp_path / "absent.yaml", sha256)
    with pytest.raises(FeederPackageError, match="outside the repository"):
        read(ITEMS_PATH, _sha(ITEMS_PATH))
    path.write_text("schema: a\nschema: b\n", encoding="utf-8")
    with pytest.raises(FeederPackageError, match="twice"):
        read(path, _sha(path))


def test_values_may_sit_in_their_own_file(tmp_path: Path) -> None:
    held = tmp_path / "line.yaml"
    held.write_text(yaml.safe_dump(_values(WIND, "line")), encoding="utf-8")

    def move(digest: str) -> Callable[[dict[str, Any]], None]:
        def edit(raw: dict[str, Any]) -> None:
            entry = raw["items"]["line"]
            del entry["values"]
            entry["values_file"] = {"path": str(held), "sha256": digest}

        return edit

    package = _build(tmp_path, WIND, {"line": {}}, edit=move(_sha(held)))
    assert dict(package.items["line"].values) == _values(WIND, "line")
    with pytest.raises(FeederPackageError, match="does not match its SHA-256"):
        _build(tmp_path, WIND, {"line": {}}, edit=move("0" * 64))


def _answer(path: Path, sha256: str) -> dict[str, Any]:
    return {
        "issuer": "The utility",
        "issue_date": "2026-12-01",
        "valid_until": "2027-12-01",
        "path": str(path),
        "sha256": sha256,
        "terms": {},
    }


def test_the_questionnaire_supplies_items_and_open_answers_keep_placeholders(
    tmp_path: Path,
) -> None:
    path, sha256 = _package(
        tmp_path, WIND, {"line": {"length_km": 7.0}, "topology": {}}
    )
    answers = {
        "line": _answer(path, sha256),
        "transformer": NOT_AVAILABLE,
        "time_series": UNANSWERED,
    }
    supplied = supplied_items(answers, scenario=WIND, on=TODAY)
    # The file also holds the layout, but nobody gave it as the answer to that question.
    assert set(supplied) == {"line"}
    package = build_feeder_package(_config(WIND), scenario=WIND, supplied=supplied)
    assert package.value("line.length_km") == 7.0
    text = {
        row["id"]: row["source_text"]
        for row in feeder_data_result(package, answers=answers)["items"]
    }
    assert text["line"] == "Supplied document, not authenticated"
    assert text["transformer"] == "PLACEHOLDER: document not available"
    assert text["time_series"] == "PLACEHOLDER: question still open"
    with pytest.raises(FeederPackageError, match="does not hold 'transformer'"):
        supplied_items({"transformer": answers["line"]}, scenario=WIND, on=TODAY)
    with pytest.raises(FeederPackageError, match="also in the run's feeder package"):
        supplied_items(answers, scenario=WIND, on=TODAY, package=(path, sha256))
    with pytest.raises(FeederPackageError, match="expired"):
        supplied_items(answers, scenario=WIND, on=date(2028, 1, 1))


def test_the_questionnaire_asks_for_every_item_and_names_no_project() -> None:
    items = load_feeder_items()
    asked = [f for f in load_intake_catalog().fields if f.section == "feeder_data"]
    assert [f.id for f in asked] == [f"feeder_data.{item_id}" for item_id in ITEM_IDS]
    for field, item in zip(asked, items.items, strict=True):
        assert field.kind == "document"
        assert field.label == item.label
        assert field.asks.startswith(" ".join(item.asks.split()))
    guard = evaluate_feeder_evidence_guard(
        CandidateFeederSubmission("run", "utility", "bus", 1.0, 1.0, 0.0, enabled=True)
    )
    assert {q for item in items.items for q in item.questions} == {
        question.decision_id for question in guard.owner_questions
    }
    text = ITEMS_PATH.read_text(encoding="utf-8").lower().replace("dutchbay.", "")
    for name in ("dutch", "whale", "kalpitiya", "wariyapola", "envision"):
        assert name not in text


@pytest.mark.parametrize("item_id", ITEM_IDS)
def test_a_blank_template_is_refused_until_it_is_filled_in(
    tmp_path: Path, item_id: str
) -> None:
    raw = yaml.safe_load(item_template(item_id))
    assert set(raw["items"][item_id]["source"]) == set(SOURCE_FIELDS)
    assert set(raw["items"][item_id]["values"]) == set(_values(WIND, item_id))
    path = tmp_path / "blank.yaml"
    path.write_text(item_template(item_id), encoding="utf-8")
    with pytest.raises(FeederPackageError):
        supplied_items({}, scenario=WIND, on=TODAY, package=(path, _sha(path)))


@pytest.mark.parametrize("capacity", [None, True, 0, "10", math.nan])
def test_a_scenario_without_a_plant_size_is_refused(capacity: object) -> None:
    with pytest.raises(FeederPackageError, match="epc.plant_mw"):
        build_feeder_package({"project": {"capacity_mw": capacity}}, scenario="x.yaml")


def _refused_by_main_results(study: CurtailmentShareResult) -> None:
    """Every setting asks for the main results to use it. The result itself is refused."""
    wired = {
        "grid": {
            "qsts": {
                "enabled": True,
                "input_kind": "engineer_prepared_site_model",
                "feeder_model_path": study.feeder_source,
                "evidence_manifest_path": "manifest.json",
                "evidence_manifest_sha256": "a" * 64,
                "finance_wiring": {
                    "mode": "canonical",
                    "enabled": True,
                    "canonical_eligible": True,
                },
            }
        }
    }
    with pytest.raises(ValueError, match="refused a noncanonical feeder result"):
        resolve_self_curtailment_decimal(wired, study)


# --- the study itself ------------------------------------------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_mixed_package_runs_and_main_results_refuse_it(
    tmp_path: Path, scenario: str
) -> None:
    pytest.importorskip("opendssdirect")
    plant = _config(scenario)["project"]["capacity_mw"]
    package = _build(
        tmp_path, scenario, {"export_limit": {"export_limit_mw": 0.8 * plant}}
    )
    study = run_feeder_study(package)
    made = package.value("time_series.generation_mw")
    assert study.ran is True
    assert study.feeder_input_kind == "synthetic_placeholder"
    assert study.generated_input is True
    assert study.canonical_finance_eligible is False
    assert study.gross_energy_mwh == pytest.approx(math.fsum(made))
    assert study.self_curtailed_energy_mwh == pytest.approx(
        math.fsum(max(mw - 0.8 * plant, 0.0) for mw in made)
    )
    assert study.deemed_paid_energy_mwh == 0.0
    telemetry = study.qsts_solve_telemetry
    assert telemetry is not None and telemetry.nonconverged_steps == 0
    # A solver at the wrong frequency converges on zero volts.
    assert telemetry.observed_voltage_min_pu is not None
    assert telemetry.observed_voltage_min_pu > 0.9
    report = feeder_data_result(package, study=study)
    assert report["study"]["feeder_input_kind"] == "synthetic_placeholder"
    _refused_by_main_results(study)


def test_a_fully_supplied_package_is_still_not_accepted_evidence(
    tmp_path: Path,
) -> None:
    pytest.importorskip("opendssdirect")
    study = run_feeder_study(_build(tmp_path, WIND, dict.fromkeys(ITEM_IDS, {})))
    assert study.feeder_input_kind is None
    assert study.generated_input is False
    assert study.site_representative is False
    assert study.canonical_finance_eligible is False
    assert any("none was authenticated" in text for text in study.limitations)
    _refused_by_main_results(study)


def test_operator_orders_are_paid_and_the_plants_own_reduction_is_not(
    tmp_path: Path,
) -> None:
    pytest.importorskip("opendssdirect")
    study = run_feeder_study(
        _build(
            tmp_path,
            WIND,
            {
                "time_series": {
                    "timestep_hours": 0.5,
                    "generation_mw": [2.0, 9.0, 9.0],
                    "load_mw": [0.0, 0.0, 0.0],
                },
                "export_limit": {"export_limit_mw": 7.0},
                "dispatch_schedule": {"instructed_mw": [0.0, 0.0, 3.0]},
            },
        )
    )
    assert study.gross_energy_mwh == pytest.approx(10.0)
    assert study.self_curtailed_energy_mwh == pytest.approx(2.0)
    assert study.deemed_paid_energy_mwh == pytest.approx(1.5)


def _plant_voltage(package: FeederPackage, mw: float, load_mw: float) -> float:
    """Voltage at the plant by hand: one source, one series impedance, constant power."""
    base = package.plant_mw
    get = package.value
    fault = base / get("source_equivalent.fault_level_mva")
    ratio = get("source_equivalent.x_over_r")
    source = complex(1.0, ratio) * fault / math.hypot(1.0, ratio)
    source *= (get("source_equivalent.nominal_kv") / get("topology.grid_kv")) ** 2
    transformer = complex(
        get("transformer.resistance_pct"), get("transformer.impedance_pct")
    ) * (base / get("transformer.rated_mva") / 100.0)
    side = "grid_kv" if get("topology.line_side") == "grid" else "plant_kv"
    ohm = get(f"topology.{side}") ** 2 / base
    line = (
        complex(get("line.r1_ohm_per_km"), get("line.x1_ohm_per_km"))
        * get("line.length_km")
        / get("line.circuits")
        / ohm
    )
    impedance = source + transformer + line
    factor = get("reactive_control.study_power_factor")
    reactive = mw * math.tan(math.acos(factor))
    if get("reactive_control.study_reactive_power") == "absorbing":
        reactive = -reactive
    power = complex(mw - load_mw, reactive) / base
    voltage = complex(1.0, 0.0)
    for _ in range(200):
        voltage = 1.0 + impedance * (power / voltage).conjugate()
    return abs(voltage) if cmath.isfinite(voltage) else math.nan


@pytest.mark.parametrize("direction", ["exporting", "absorbing"])
def test_the_solved_voltage_matches_a_hand_calculation(
    tmp_path: Path, direction: str
) -> None:
    pytest.importorskip("opendssdirect")
    package = _build(
        tmp_path,
        WIND,
        {
            "line": {"length_km": 2.5, "circuits": 2},
            "time_series": {"generation_mw": [9.5], "load_mw": [4.0]},
            "dispatch_schedule": {"instructed_mw": [0.0]},
            "reactive_control": {
                "study_power_factor": 0.95,
                "study_reactive_power": direction,
            },
        },
    )
    telemetry = run_feeder_study(package).qsts_solve_telemetry
    assert telemetry is not None
    expected = _plant_voltage(package, 9.5, 4.0)
    # The plant is the far end, so it holds the highest or the lowest voltage.
    seen = (
        telemetry.observed_voltage_max_pu
        if direction == "exporting"
        else telemetry.observed_voltage_min_pu
    )
    assert abs(expected - 1.0) > 0.005
    assert seen == pytest.approx(expected, abs=2e-4)


def test_the_study_leaves_the_solvers_frequency_as_it_was() -> None:
    dss = pytest.importorskip("opendssdirect")

    def frequency() -> str:
        dss.Basic.ClearAll()
        dss.Text.Command("New Circuit.probe")
        dss.Text.Command("get DefaultBaseFrequency")
        return str(dss.Text.Result())

    dss.Basic.ClearAll()
    dss.Text.Command("Set DefaultBaseFrequency=60")
    try:
        before = frequency()
        assert float(before) != 50.0
        run_feeder_study(build_feeder_package(_config(WIND), scenario=WIND))
        assert frequency() == before
    finally:
        dss.Basic.ClearAll()
        dss.Text.Command("Set DefaultBaseFrequency=60")


# --- the pipeline ----------------------------------------------------------------------


def _pipeline(
    folder: Path, scenario: str, block: dict[str, Any] | None, answers: dict[str, Any]
) -> Any:
    record = {
        "record_sha256": "r",
        "answers": {f"feeder_data.{name}": {"value": v} for name, v in answers.items()},
    }
    path = folder / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    settings = {} if block is None else {"feeder_data": block}
    return _run_feeder_data(
        OmegaConf.create(settings),
        {"status": "submitted", "path": str(path), "record_sha256": "r"},
        str(ROOT / "scenarios" / scenario),
    )


OFF = {"package": None, "package_sha256": None, "run_study": False}


@pytest.mark.parametrize("block", [None, OFF])
def test_a_run_that_supplies_nothing_gets_no_report(
    tmp_path: Path, block: dict[str, Any] | None
) -> None:
    assert _pipeline(tmp_path, WIND, block, {"line": UNANSWERED}) is None


@pytest.mark.parametrize("scenario", [LENDER, WIND])
def test_the_run_reports_answers_and_its_package_together(
    tmp_path: Path, scenario: str
) -> None:
    pytest.importorskip("opendssdirect")
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    line = _answer(*_package(first, scenario, {"line": {}}))
    path, sha256 = _package(second, scenario, {"export_limit": {}})
    block = {"package": str(path), "package_sha256": sha256, "run_study": True}
    report = _pipeline(tmp_path, scenario, block, {"line": line})
    result = report(str(ROOT / "scenarios" / scenario))
    assert set(ITEM_IDS) - set(result["open_items"]) == {"line", "export_limit"}
    assert result["study"]["ran"] is True
    assert result["finance_eligible"] is False
    json.dumps(result)


@pytest.mark.parametrize(
    ("block", "says"),
    [
        ({"run_study": True}, "exactly"),
        ({**OFF, "run_study": "yes"}, "true or false"),
        ({**OFF, "package": "/tmp/feeder.yaml"}, "go together"),
        (
            {**OFF, "package": "feeder.yaml", "package_sha256": "0" * 64},
            "absolute path",
        ),
    ],
)
def test_faulty_run_settings_are_refused_before_the_run(
    tmp_path: Path, block: dict[str, Any], says: str
) -> None:
    with pytest.raises(ValueError, match=says):
        _pipeline(tmp_path, WIND, block, {})


# --- a scenario that only builds the plant ----------------------------------------------


def _build_only(folder: Path, name: str) -> Path:
    """The committed construction-only scenario, or another contract of another size."""
    path = folder / f"{name}.yaml"
    if name == "kolonnawa_epc_100mw":
        text = (ROOT / "scenarios" / path.name).read_text(encoding="utf-8")
    else:
        text = yaml.safe_dump(
            {
                "scenario_kind": "epc_only",
                "epc": {
                    "plant_mw": 12.5,
                    "contract_value_usd": 9_000_000,
                    "cost": {"supply_usd": 8_000_000},
                    "construction_months": 10,
                    "payment_schedule": [
                        {"month": 0, "pct": 0.2},
                        {"month": 9, "pct": 0.8},
                    ],
                },
            }
        )
    path.write_text(text, encoding="utf-8")
    return path


def _main_command(
    folder: Path, scenario: Path, capsys: pytest.CaptureFixture[str], **extra: Any
) -> dict[str, Any]:
    settings = {
        "config": str(scenario),
        "export_dir": str(folder / "out"),
        "write_artifacts": True,
        "emit_all": False,
    } | extra
    capsys.readouterr()
    try:
        cli.__wrapped__(OmegaConf.create(settings))
    except SystemExit as exc:
        assert exc.code == 1
    text = capsys.readouterr().out
    result = json.loads(text[text.index("{\n") :])
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize(
    ("name", "plant"), [("kolonnawa_epc_100mw", 100.0), ("another_contract", 12.5)]
)
def test_a_construction_only_scenario_gets_its_feeder_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, plant: float
) -> None:
    pytest.importorskip("opendssdirect")
    scenario = _build_only(tmp_path, name)
    plain = _main_command(tmp_path, scenario, capsys)
    assert plain["status"] == "success"
    assert "feeder_data" not in plain
    config = yaml.safe_load(scenario.read_text(encoding="utf-8"))
    placeholder = build_feeder_package(config, scenario=scenario.name)
    values = dict(placeholder.items["export_limit"].values)
    document = tmp_path / "letter.pdf"
    document.write_bytes(b"signed letter")
    package = tmp_path / "feeder.yaml"
    package.write_text(
        yaml.safe_dump(
            {
                "schema": PACKAGE_SCHEMA,
                "scenarios": [scenario.name],
                "items": {
                    "export_limit": {
                        "status": "real",
                        "values": values | {"export_limit_mw": 0.8 * plant},
                        "source": {
                            field: "2026-12-01" if field.endswith("date") else "known"
                            for field in SOURCE_FIELDS
                        },
                        "evidence": {"path": str(document), "sha256": _sha(document)},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    block = {"package": str(package), "package_sha256": _sha(package)}
    for run_study in (False, True):
        found = _main_command(
            tmp_path, scenario, capsys, feeder_data={**block, "run_study": run_study}
        )
        assert found["status"] == "success"
        assert found["epc_margin"] == plain["epc_margin"]
        report = found["feeder_data"]
        assert report["plant_mw"] == plant
        assert report["finance_eligible"] is False
        assert "export_limit" not in report["open_items"]
        assert (report["study"] is not None) is run_study
    assert report["study"]["ran"] is True
    assert report["study"]["export_cap_mw"] == 0.8 * plant
    assert "before the export limit" in report["study"]["limitations"][0]
    written = json.loads((tmp_path / "out" / "summary.json").read_text("utf-8"))
    assert written["feeder_data"]["plant_mw"] == plant


def test_a_missing_plant_size_is_refused_with_advice_that_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario = _build_only(tmp_path, "another_contract")
    config = yaml.safe_load(scenario.read_text(encoding="utf-8"))
    del config["epc"]["plant_mw"]
    scenario.write_text(yaml.safe_dump(config), encoding="utf-8")
    wanted = {**OFF, "run_study": True}
    refused = _main_command(tmp_path, scenario, capsys, feeder_data=wanted)
    assert refused["status"] == "error"
    assert "epc.plant_mw" in refused["error"]
    assert _main_command(tmp_path, scenario, capsys)["status"] == "success"


@pytest.mark.parametrize("size", [None, 0, -1, True, "100", math.nan])
def test_a_faulty_plant_size_in_the_epc_block_is_refused(
    tmp_path: Path, size: object
) -> None:
    config = yaml.safe_load(_build_only(tmp_path, "another").read_text("utf-8"))
    errors: list[str] = []
    validate_epc_block(config, errors)
    assert errors == []
    config["epc"]["plant_mw"] = size
    validate_epc_block(config, errors)
    assert len(errors) == 1 and "plant_mw" in errors[0]
