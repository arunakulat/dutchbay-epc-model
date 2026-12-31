"""A submitted scenario names files in the project's scenario folders only."""

from __future__ import annotations

import ast
import builtins
import copy
import io
import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from api import path_safety
from api.path_safety import (
    REPO_ROOT,
    UnsafePathError,
    confine_scenario_files,
    scenario_file_names,
    scenario_file_roots,
)
from api.pipeline_api import RunPipelineRequest, run_pipeline
from api.sensitivity_api import app as engine_app
from app.api.main import app as web_app
from app.jobs.config import get_jobs_audit_log_path
from app.jobs.models import WindJobRequest
from app.jobs.runner import _ephemeral_workspace
from app.services.pipeline_service import run_finance_case

PROJECTS = ["dutchbay_lendercase_2025Q4.yaml", "nepal_mini_hydro_screening.yaml"]
SETTINGS = [
    "resource.power_curve.approved_sources_yaml",
    "resource.aep_summary_path",
    "wake_basis.study_output",
    "wake_basis.study_settings",
    "spv_commercial_structure.config_path",
    "generation.technologies.battery.revenue.profile_path",
    "hydro.source_locator",
    "a_new_block.a_new_setting",
]


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((REPO_ROOT / "scenarios" / name).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _put(config: dict[str, Any], setting: str, value: Any) -> dict[str, Any]:
    *sections, key = setting.split(".")
    node = config = copy.deepcopy(config)
    for section in sections:
        node = node.setdefault(section, {})
    node[key] = value
    return config


def _put_place(config: dict[str, Any], setting: str, value: str) -> dict[str, Any]:
    """Put an output place, in a complete block where the block has required settings."""
    resource = config.get("resource") or {}
    if setting.startswith("resource.era5.") and "era5" not in resource:
        config = _put(config, "resource.era5", _config(PROJECTS[0])["resource"]["era5"])
    return _put(config, setting, value)


def _answer(**request: Any) -> str:
    with pytest.raises(HTTPException) as caught:
        run_pipeline(RunPipelineRequest(**request))
    assert caught.value.status_code == 422
    return str(caught.value.detail)


@pytest.fixture(autouse=True)
def _no_replacement_stays_behind() -> Iterator[None]:
    """The lists are kept for the whole process, so a test must not fill one with its own."""
    yield
    for kept in (
        path_safety.allowed_roots(),
        scenario_file_roots(),
        path_safety.scenario_file_names(),
    ):
        assert kept and all(place.is_relative_to(REPO_ROOT) for place in kept)


@pytest.fixture()
def outside(tmp_path: Path) -> Path:
    path = tmp_path / "outside.yaml"
    path.write_text("first_word: [unclosed\nsecond_word", encoding="utf-8")
    return path


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("setting", SETTINGS)
def test_the_answer_does_not_depend_on_the_file(
    project: str, setting: str, outside: Path
) -> None:
    config = _config(project)
    there, absent = str(outside), str(outside.with_name("absent.yaml"))
    answers = {
        _answer(config=_put(config, setting, there)),
        _answer(config=_put(config, setting, absent)),
        _answer(config=config, overrides={setting: there}),
        _answer(config_path=f"scenarios/{project}", overrides={setting: absent}),
    }
    assert len(answers) == 1
    (answer,) = answers
    assert setting in answer
    for text in (str(outside.parent), str(REPO_ROOT), "word", "absent"):
        assert text not in answer


@pytest.mark.parametrize("project", PROJECTS)
def test_a_run_on_the_operators_own_computer_takes_any_file(
    project: str, outside: Path
) -> None:
    config = _put(_config(project), "notes_for_the_operator.file", str(outside))
    assert run_finance_case(config)["status"] == "success"


def test_the_loaders_record_of_the_scenario_file_is_accepted(outside: Path) -> None:
    confine_scenario_files({"meta": {"source_path": str(outside)}})
    with pytest.raises(UnsafePathError):
        confine_scenario_files({"meta": {"other_path": str(outside)}})


@pytest.mark.parametrize(
    "name",
    [
        "/a/b.yaml",
        " /a/b.yaml",
        "../b.yaml",
        "scenarios/../../b.yaml",
        "scenarios/../VERSION",
        "~/b.yaml",
        "~someone/b.yaml",
        "file:///a/b.yaml",
        "FILE:///a/b.yaml",
        "file:scenarios/%2e%2e/%2e%2e/b.yaml",
        "C:\\a\\b.yaml",
        "\\\\a\\b.yaml",
        "scenarios\\..\\..\\b.yaml",
        "https://a.example/../../b.yaml",
        ".hidden",
        "scenarios/../.hidden/b",
        "b.yaml",
        "VERSION",
        "a name.yaml",
        "scenarios/a\0b.yaml",
        "",
    ],
)
def test_each_way_to_write_a_place_outside_is_refused(name: str) -> None:
    if name:
        for settings in ({"summary_path": name}, {"x": [{"summary_path": [name]}]}):
            with pytest.raises(UnsafePathError):
                confine_scenario_files(settings)
        with pytest.raises(UnsafePathError):
            confine_scenario_files({"block.summary_path": name})
    confine_scenario_files({"summary_path": "scenarios/a.json", "x": None, "y": 1})


@pytest.mark.parametrize(
    ("setting", "text"),
    [
        ("unit", "kWh/m2"),
        ("size", ".5 MW/.75 MW"),
        ("source", "N/A"),
        ("summary", "N/A"),
        ("aep_summary_path", "N/A"),
        ("note", "About 9.83%/year. See the report, table 4.2/4.3"),
        ("source", "~9.83% build-up (project discount 10% / equity 12%)"),
        ("reference_url", "https://www.example.org/a/b.html"),
        ("timezone", "Asia/Colombo"),
        ("source_locator", "synthetic://gauge-v1"),
        ("study_output", "TBC"),
        ("executive_summary", "Wind farm near the coast"),
        ("annual_output", "412 GWh"),
        ("change", "~150"),
        ("study_output", "docs/wind/dutchbay_14_pad_150m_wake_study.json"),
    ],
)
def test_ordinary_text_is_accepted(setting: str, text: str) -> None:
    confine_scenario_files({"block": {setting: text}})


@pytest.mark.parametrize(
    "name",
    [
        "docs/wind/another.json",
        "docs/source_materials/a.json",
        "outputs/another",
        "outputs/dutchbay_lendercase_2025Q4/a.json",
        "inputs/a.csv",
        "exports/a.json",
        "http://a.example/b.yaml",
    ],
)
def test_a_place_that_no_committed_scenario_names_is_refused(name: str) -> None:
    with pytest.raises(UnsafePathError):
        confine_scenario_files({"block": {"study_output": name}})


def test_a_link_that_leads_outside_is_refused(
    outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    root = tmp_path / "project"
    (root / "scenarios").mkdir(parents=True)
    (root / "scenarios" / "own.yaml").write_text("a: 1", encoding="utf-8")
    os.symlink(outside, root / "scenarios" / "link.yaml")
    os.symlink("own.yaml", root / "scenarios" / "inner.yaml")
    os.symlink(outside.parent, root / "scenarios" / "folder")
    monkeypatch.setattr(path_safety, "REPO_ROOT", root)
    monkeypatch.setattr(
        path_safety, "scenario_file_roots", lambda: (root / "scenarios",)
    )
    monkeypatch.setattr(path_safety, "scenario_file_names", lambda: frozenset())
    monkeypatch.chdir(root)
    for name in ("scenarios/own.yaml", "scenarios/inner.yaml"):
        confine_scenario_files({"summary_path": name})
    for name in ("scenarios/link.yaml", "scenarios/folder/outside.yaml"):
        with pytest.raises(UnsafePathError):
            confine_scenario_files({"summary_path": name})


def test_every_scenario_that_prices_passes() -> None:
    """Notes, links to web pages and the files that the scenarios name are accepted."""
    passed, refused = 0, []
    for path in sorted((REPO_ROOT / "scenarios").rglob("*.yaml")):
        config = yaml.safe_load(path.read_text("utf-8"))
        if isinstance(config, dict) and "fx" in config and "tax" in config:
            passed += 1
            try:
                confine_scenario_files(config)
            except UnsafePathError as exc:
                refused.append(f"{path.relative_to(REPO_ROOT)}: {exc}")
    assert not refused, (
        "The web service would refuse these committed scenarios. A scenario names a file "
        "by its path from the project folder, without '..', and never one in a folder "
        "under defaults.api.scenario_file_never in config/defaults.yaml. Naming a file "
        "makes it readable over the web, so never name a private one, nor a place that a "
        f"web request or a user can write to: {refused}"
    )
    assert passed >= 40


def test_a_committed_scenario_opens_only_the_files_it_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    (root / "scenarios").mkdir(parents=True)
    named = ["docs/a/b.json", "docs/private/c.json", "../d.json", "/e/f.json"]
    named += [".hidden/g.json", "https://a.example/h.json", "notes/N/A", "i.json"]
    for number, name in enumerate(named):
        (root / "scenarios" / f"{number}.yaml").write_text(
            yaml.safe_dump({"block": {"summary_path": name}}), encoding="utf-8"
        )
    (root / "scenarios" / "broken.yaml").write_text("a: [", encoding="utf-8")
    monkeypatch.setattr(path_safety, "REPO_ROOT", root)
    monkeypatch.setattr(path_safety, "_roots", lambda key: (root / "docs/private",))
    found = path_safety.scenario_file_names.__wrapped__()
    assert {p.relative_to(root).as_posix() for p in found} == {
        "docs/a/b.json",
        "notes/N/A",
    }


@pytest.mark.parametrize("folder", [True, False])
def test_a_link_out_of_the_scenarios_folder_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, folder: bool
) -> None:
    root, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    (root / "scenarios").mkdir(parents=True)
    elsewhere.mkdir()
    saved = elsewhere / "saved.yaml"
    saved.write_text("summary_path: docs/a/b.json", encoding="utf-8")
    monkeypatch.setattr(path_safety, "REPO_ROOT", root)
    monkeypatch.setattr(path_safety, "_roots", lambda key: (root / "conf",))
    monkeypatch.setattr(path_safety, "scenario_file_roots", lambda: (root / "conf",))
    monkeypatch.setattr(
        path_safety, "scenario_file_names", scenario_file_names.__wrapped__
    )
    assert path_safety.scenario_file_names() == frozenset()
    target = elsewhere if folder else saved
    (root / "scenarios" / "link.yaml").symlink_to(target)
    with pytest.raises(UnsafePathError, match="leads out of it"):
        confine_scenario_files({"summary_path": "docs/a/b.json"})


def test_a_submitted_scenario_adds_no_name(tmp_path: Path) -> None:
    config = _put(_config(PROJECTS[0]), "wake_basis.study_output", "docs/new/x.json")
    before = scenario_file_names()
    for _ in range(2):
        assert "study_output" in _answer(config=config)
    with _ephemeral_workspace() as workspace:
        for place in (tmp_path, workspace):
            (place / "saved.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        assert scenario_file_names.__wrapped__() == before


#: Every web request field that takes free-form settings or a file name, and what keeps it
#: from naming a file that the server then opens. A new one fails the test below.
FIELDS = {
    "RunPipelineRequest.config": "checked by confine_scenario_files",
    "RunPipelineRequest.overrides": "checked by confine_scenario_files",
    "RunPipelineRequest.config_path": "checked by confined_path",
    "SensitivityInput.config_path": "checked by confined_path",
    "SensitivityInput.parameters[]": "read as numbers beside a setting's name",
    "WindJobRequest.losses": "numbers only",
    "CreateCaseRevisionRequest.config": "stored and hashed, never run",
    "CreateCaseRevisionRequest.kpi_summary": "stored, never read by the engine",
    "RegisterEvidenceArtifactRequest.metadata": "stored, never opened",
    "RegisterEvidenceArtifactRequest.filename": "stored, never opened",
    "TestWebhookSignatureRequest.event_payload": "signed, never opened",
    "MeasurementQcRequest.filename": "a label without separators; the text is in the body",
}


def _fields(schema: dict[str, Any], where: str, parts: dict[str, Any]) -> set[str]:
    """The free-form blocks and file names in one request schema."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _fields(parts[name], name, parts)
    found: set[str] = set()
    for kind in ("anyOf", "oneOf", "allOf"):
        for choice in schema.get(kind, []):
            found |= _fields(choice, where, parts)
    if "items" in schema:
        found |= _fields(schema["items"], f"{where}[]", parts)
    for key, value in schema.get("properties", {}).items():
        found |= _fields(value, f"{where}.{key}", parts)
    known = {"type", "$ref", "anyOf", "oneOf", "allOf", "enum", "const"}
    closed = schema.get("properties") and not schema.get("additionalProperties")
    if (schema.get("type") == "object" and not closed) or not known & set(schema):
        found.add(where)
    last = where.rsplit(".", 1)[-1].lower()
    if schema.get("type") == "string" and re.search(
        r"path|file|folder|director|locator|yaml", last
    ):
        found.add(where)
    return found


#: The routes that take a page's form, which the published schema leaves out.
FORMS = {
    "/login": "a user name and a password",
    "/logout": "no field",
    "/wizard/run": "the typed fields of the published case routes",
    "/wizard/report.html": "the typed fields of the published case routes",
    "/wizard/report.pdf": "the typed fields of the published case routes",
    "/wizard/report.xlsx": "the typed fields of the published case routes",
    "/wizard/new-scenario/save": "numbers, choices, a scenario name and a place name",
    "/wizard/new-scenario/run": "numbers, choices, a scenario name and a place name",
    "/wizard/new-scenario/report.html": "the ids of a saved scenario",
    "/wizard/new-scenario/report.pdf": "the ids of a saved scenario",
    "/wizard/new-scenario/report.xlsx": "the ids of a saved scenario",
    "/screening/badges": "numbers and choices",
    "/screening/qc": "the text of a file, in the form itself",
}
_SENDS = {"POST", "PUT", "PATCH", "DELETE"}


def _routes(routes: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Each route with its path, also those of an included router."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is None:
            yield prefix + route.path, route
        else:
            yield from _routes(inner.routes, prefix + route.include_context.prefix)


def test_every_form_route_is_known() -> None:
    held = {path for path, r in _routes(web_app.routes) if hasattr(r, "methods")}
    assert set(FORMS) <= held and "/v1/cases/surface" in held


def test_each_web_field_that_could_name_a_file_is_accounted_for() -> None:
    found: set[str] = set()
    for app in (web_app, engine_app):
        schema = app.openapi()
        for routes in schema["paths"].values():
            for route in routes.values():
                body = route.get("requestBody", {}).get("content", {})
                for content in body.values():
                    parts = schema["components"]["schemas"]
                    found |= _fields(content["schema"], "", parts)
        for path, route in _routes(app.routes):
            if getattr(route, "methods", None) and _SENDS & route.methods:
                assert path in schema["paths"] or path in FORMS, (
                    f"{path} is not in the published schema, so its fields can't be "
                    "listed here. Publish it, or write in FORMS what keeps them from naming "
                    "a file."
                )
    assert found == set(FIELDS), (
        "A web request field that takes free-form settings or a file name is new or gone. "
        "If the engine runs it, pass it to api.path_safety.confine_scenario_files before "
        "anything opens a file. Then write in FIELDS what keeps it from naming a file."
    )


@pytest.mark.parametrize("field", ["start_date", "end_date"])
def test_a_wind_job_takes_a_date_only(field: str) -> None:
    body = {
        "inputs": {},
        "turbine_model": "none",
        field: "2014-12-01/../x",
    }
    with pytest.raises(ValidationError) as caught:
        WindJobRequest.model_validate(body)
    assert field in {error["loc"][0] for error in caught.value.errors()}


#: The parts of the web service that write to the disk, and where. None writes in a folder
#: that a scenario may name; confine_scenario_files relies on that.
WRITERS = {
    "app/api/main.py": "a temporary workbook",
    "app/jobs/audit_ledger.py": "the ledger that the operator's environment names",
    "app/jobs/runner.py": "a temporary folder for each job",
    "app/services/report_global_sa.py": "a temporary scenario",
    "app/services/report_tornado.py": "a temporary scenario",
    "app/workspace/billing.py": "the database that the operator's environment names",
    "app/workspace/store.py": "the database that the operator's environment names",
}
_WRITING_CALLS = {
    *("write_text", "write_bytes", "mkdir", "makedirs", "touch", "symlink_to"),
    *("hardlink_to", "symlink", "link", "mkstemp", "mkdtemp", "NamedTemporaryFile"),
    *("TemporaryDirectory", "copyfile", "copy2", "copytree", "move", "rename"),
    *("savefig", "to_csv", "to_excel", "to_parquet", "to_netcdf", "extractall"),
}


def _writes(call: ast.Call) -> bool:
    name = getattr(call.func, "attr", getattr(call.func, "id", ""))
    if name == "open":
        words = [*call.args, *(keyword.value for keyword in call.keywords)]
        modes = [w.value for w in words if isinstance(w, ast.Constant)]
        return any(re.fullmatch(r"[rwaxbt+]*[wax+][rwaxbt+]*", str(m)) for m in modes)
    return name in _WRITING_CALLS


def test_no_part_of_the_web_service_writes_where_a_scenario_may_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writers = set()
    for folder in ("api", "app"):
        for path in (REPO_ROOT / folder).rglob("*.py"):
            # The report writers are given their place by the operator who runs them.
            if "reports" not in path.parts:
                writers |= _writers_in(path)
    assert writers == set(WRITERS), (
        "A part of the web service that writes to the disk is new or gone. It must not "
        "write in a folder or under a name that config/defaults.yaml lists in "
        "scenario_file_roots, nor in one that a committed scenario names. Then write in "
        "WRITERS where it writes."
    )
    # Neither the jobs' folder nor the two places from the environment are such a place.
    monkeypatch.delenv("DUTCHBAY_JOBS_AUDIT_LOG", raising=False)
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH", raising=False)
    assert get_jobs_audit_log_path() == ""
    with _ephemeral_workspace() as place:
        assert not place.resolve().is_relative_to(REPO_ROOT)
    for written in ("inputs/wind_data/a.csv", "outputs/wind_assessment/a.json"):
        with pytest.raises(UnsafePathError):
            confine_scenario_files({"summary_path": written})


def _writers_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text("utf-8"))
    calls = (node for node in ast.walk(tree) if isinstance(node, ast.Call))
    if any(_writes(call) for call in calls):
        return {path.relative_to(REPO_ROOT).as_posix()}
    return set()


@pytest.mark.parametrize("project", PROJECTS)
def test_a_web_run_changes_nothing_where_a_scenario_may_read(project: str) -> None:
    def state() -> dict[str, tuple[int, int]]:
        files = [f for root in scenario_file_roots() for f in root.rglob("*")]
        files += [f for name in scenario_file_names() for f in (name, *name.rglob("*"))]
        return {
            str(f): (f.stat().st_mtime_ns, f.stat().st_size)
            for f in files
            if f.is_file() and "__pycache__" not in f.parts
        }

    before = state()
    run_pipeline(RunPipelineRequest(config=_config(project)))
    assert state() == before


@pytest.mark.parametrize("project", PROJECTS)
def test_a_file_that_cannot_be_read_is_not_quoted(
    project: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.CRITICAL)
    name = "inputs/solar_tmy/README.md"
    text = (REPO_ROOT / name).read_text("utf-8")
    with pytest.raises(yaml.YAMLError) as error:
        yaml.safe_load(text)
    mark = error.value.problem_mark
    assert mark is not None
    quoted = text.splitlines()[mark.line].strip()[:12]
    assert quoted in str(error.value)
    for setting in SETTINGS[:2]:
        answer = _answer(config=_put(_config(project), setting, name))
        for part in (quoted, "column", str(REPO_ROOT)):
            assert part not in answer


def _defaults() -> dict[str, Any]:
    return yaml.safe_load((REPO_ROOT / "config/defaults.yaml").read_text())["defaults"][
        "api"
    ]


OUTPUTS = _defaults()["scenario_output_settings"]
LABELS = _defaults()["scenario_labels"]


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize("setting", OUTPUTS)
def test_an_output_place_may_have_any_name_in_the_output_folder(
    project: str, setting: str
) -> None:
    name = "outputs/a_name_that_no_scenario_has"
    config = _put_place(_config(project), setting, name)
    assert run_pipeline(RunPipelineRequest(config=config)).kpis
    run_pipeline(RunPipelineRequest(config=config, overrides={setting: name}))
    for other in ("../a", "/a/b", "scenarios/a", "outputs/../VERSION", "~/a", "a"):
        assert setting in _answer(config=_put(config, setting, other))
    committed = _config(PROJECTS[0])["pipeline"]["output_dir"]
    for place in (name, committed, "outputs"):
        with pytest.raises(UnsafePathError):
            confine_scenario_files({"block": {"summary_path": place}})


@pytest.mark.parametrize("label", LABELS, ids=lambda label: label["setting"])
def test_a_label_takes_a_description_only_while_nothing_opens_it(
    label: dict[str, str],
) -> None:
    setting, when, value = label["setting"], label["when"], label["is"]
    described = {when: value}
    for text in ("https://a.example/station/450", "Gauge 450, 1990-2015"):
        confine_scenario_files({setting: text}, described)
        confine_scenario_files({setting: text, **described})
        for run in (
            [{}],
            [{when: "another"}],
            [described, {when: "another"}],
            [described, {when.upper(): "another"}],
            [described, _put({}, when, "another")],
        ):
            with pytest.raises(UnsafePathError):
                confine_scenario_files({setting: text}, *run)
    for text in ("/a/b.csv", "../b", "file:a", "b.csv", ".hidden", "a.b/../../c"):
        with pytest.raises(UnsafePathError):
            confine_scenario_files({setting: text}, described)


def test_a_description_is_accepted_beside_a_committed_scenario() -> None:
    project, text = PROJECTS[1], "Gauge 450, 1990-2015"
    config = _config(project)
    (label,) = LABELS
    setting, when = label["setting"], label["when"]
    expected = run_pipeline(RunPipelineRequest(config=config)).kpis
    for request in (
        {"config": _put(config, setting, text)},
        {"config": config, "overrides": {setting: text}},
        {"config_path": f"scenarios/{project}", "overrides": {setting: text}},
    ):
        assert run_pipeline(RunPipelineRequest(**request)).kpis == expected
    answer = _answer(
        config_path=f"scenarios/{project}",
        overrides={setting: text, when: "authenticated_gauge"},
    )
    assert answer.startswith(setting)


_TOUCHES = (
    "stat",
    "lstat",
    "open",
    "mkdir",
    "scandir",
    "listdir",
    "access",
    "readlink",
)


def _touched(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], mark: str
) -> set[str]:
    """What a web run asks of the disk under a name that holds ``mark``."""
    seen: set[str] = set()

    def watched(name: str, real: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            if args and mark in str(args[0]):
                seen.add(name)
            return real(*args, **kwargs)

        return call

    with monkeypatch.context() as patch:
        patch.setattr("api.pipeline_api.confine_scenario_files", lambda *_: None)
        for name in _TOUCHES:
            patch.setattr(os, name, watched(name, getattr(os, name)))
        for module in (io, builtins):
            patch.setattr(module, "open", watched("open", io.open))
        try:
            run_pipeline(RunPipelineRequest(config=config))
        except HTTPException:
            seen.add("refused")
    return seen


@pytest.mark.parametrize("project", PROJECTS)
def test_nothing_opens_a_setting_that_is_not_checked_as_a_file(
    project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If this fails, take the setting out of the lists in config/defaults.yaml."""
    config, mark = _config(project), "a_mark_for_this_test"
    read = _put(config, "resource.aep_summary_path", f"scenarios/{mark}.json")
    assert _touched(monkeypatch, read, mark) >= {"stat", "refused"}
    names = {setting: f"outputs/{mark}" for setting in OUTPUTS}
    if "hydro" in config:
        names |= {label["setting"]: f"{mark} 450" for label in LABELS}
    for setting, name in names.items():
        marked = _put_place(config, setting, name)
        assert _touched(monkeypatch, marked, mark) == set(), setting


#: The code that takes a setting of these names from a block of settings. A web run of a
#: submitted scenario reaches none that opens it.
READERS = {
    "analytics/cli/cli_capital_structure_optimize_hydra.py": "a command line's own",
    "analytics/cli/cli_monte_carlo_hydra.py": "a command line's own",
    "analytics/cli/cli_sensitivity_hydra.py": "a command line's own",
    "analytics/gis/gis_export.py": "run by the operator",
    "analytics/grid/synthetic_aep_qsts_output_records.py": "run by the operator",
    "analytics/grid/synthetic_feeder_placeholder.py": "run by the operator",
    "analytics/grid/synthetic_input_records.py": "run by the operator",
    "analytics/operational/aep.py": "a label in a record",
    "analytics/operational/eya_bridge.py": "a label in a record",
    "analytics/operational/normalization.py": "a label in a record",
    "analytics/run_intake_evidence_guards.py": "run by the operator",
    "app/reports/synthetic_qsts_finance_report.py": "run by the operator",
    "hydro_resource/contracts.py": "a label, opened for an authenticated gauge only",
    "hydro_resource/hydro_producer.py": "a label, opened for an authenticated gauge only",
    "wind_resource/arco_assessment.py": "run by the operator",
    "wind_resource/era5_retrieval.py": "run by the operator",
}


def _reads(node: ast.AST, settings: set[tuple[str, str]]) -> bool:
    if isinstance(node, ast.Constant):
        return node.value in {key for _, key in settings}
    if not isinstance(node, ast.Attribute):
        return False
    block = getattr(node.value, "attr", getattr(node.value, "id", ""))
    return (block, node.attr) in settings


def test_each_reader_of_a_setting_that_is_not_checked_is_known() -> None:
    settings = set()
    for setting in [*OUTPUTS, *(label["setting"] for label in LABELS)]:
        block, key = setting.split(".")[-2:]
        settings.add((block, key))
    folders = "analytics analysis_tools api app finance grid hydro_resource"
    readers = set()
    for folder in f"{folders} solar_resource wind_resource".split():
        for path in (REPO_ROOT / folder).rglob("*.py"):
            if any(_reads(n, settings) for n in ast.walk(ast.parse(path.read_text()))):
                readers.add(path.relative_to(REPO_ROOT).as_posix())
    assert readers == set(READERS), (
        "A reader of a setting that the web service does not check as a file is new or "
        "gone. If a web run can reach one that opens it, take the setting out of "
        "scenario_output_settings or scenario_labels in config/defaults.yaml. Otherwise "
        "write in READERS why it can't."
    )


def test_the_hydro_reader_takes_its_source_in_known_places() -> None:
    """A new place must open it for an authenticated gauge only; see READERS."""
    found = set()
    for path in (REPO_ROOT / "hydro_resource").rglob("*.py"):
        for part in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(part, ast.FunctionDef) and any(
                "source_locator" in (getattr(n, "attr", ""), getattr(n, "id", ""))
                for n in ast.walk(part)
            ):
                found.add(part.name)
    assert found == {
        "compute_hydro_assessment",
        "_verify_authenticated_gauge_bytes",
        "resolve_gauge_source_path",
        "verify_hydro_assessment_export",
    }


def test_a_very_long_name_is_refused_before_it_is_looked_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(*_: Any, **__: Any) -> Path:
        raise AssertionError("looked up")

    scenario_file_names(), path_safety.allowed_roots(), scenario_file_roots()
    name = "scenarios/" + "a/" * 5000 + "b.yaml"
    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(UnsafePathError):
        confine_scenario_files({"summary_path": name})
    with pytest.raises(UnsafePathError):
        path_safety.confined_path(name)


def test_a_text_that_cannot_be_written_is_refused() -> None:
    half = "\ud800"  # valid in JSON, but no text can hold it
    for config, named in (
        ({"summary_path": f"scenarios/{half}"}, "summary_path"),
        ({f"{half}_path": "a"}, "?_path"),
    ):
        answer = _answer(config=config)
        assert answer.startswith(f"{named}: ") and answer.encode("utf-8")
    with pytest.raises(UnsafePathError, match="can't be the name"):
        path_safety.confined_path(half)


def test_a_home_folder_is_never_looked_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(REPO_ROOT / "scenarios"))
    for name in ("~/a.yaml", "~root/a.yaml", "~nobody_of_this_name/a.yaml"):
        with pytest.raises(UnsafePathError, match="outside the allowed roots"):
            path_safety.confined_path(name)
