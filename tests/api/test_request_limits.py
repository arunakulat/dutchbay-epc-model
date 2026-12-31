"""A web request stays within the limits in ``config/defaults.yaml``."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, Optional

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

import api.pipeline_api as pipeline_api
import api.sensitivity_api as sensitivity_api
from analytics.core.sensitivity_runner import default_sensitivity_parameters
from api.path_safety import REPO_ROOT
from api.pipeline_api import RunPipelineRequest
from api.request_limits import RequestLimits, check_request_limits, request_limits
from api.sensitivity_api import SensitivityInput
from api.sensitivity_api import app as engine_app
from app.api.main import app as web_app
from app.jobs.models import WindJobRequest
from tests.api.test_scenario_paths import FIELDS

LIMITS = request_limits()
PROJECTS = ["dutchbay_lendercase_2025Q4.yaml", "nepal_mini_hydro_screening.yaml"]


def _nested(depth: int) -> dict[str, Any]:
    node: dict[str, Any] = {}
    for _ in range(depth - 1):
        node = {"a": node}
    return {"a": node}


PAST_A_LIMIT = [
    ({"n" * (LIMITS.max_name_length + 1): 1}, "longer than"),
    ({"block": [{"n" * (LIMITS.max_name_length + 1): 1}]}, "longer than"),
    ({f"n{i}": 1 for i in range(LIMITS.max_names + 1)}, "field names"),
    ({"block": [1] * LIMITS.max_values}, "values"),
    (_nested(LIMITS.max_nesting_depth + 1), "levels deep"),
    ({".".join("a" * (LIMITS.max_nesting_depth + 1)): 1}, "levels deep"),
    ({"Financing_Terms.tenor_years": LIMITS.max_years + 1}, "years"),
    ({"block": {"Interest_Only_YEARS": f"{LIMITS.max_years}.5"}}, "years"),
    ({"epc.construction_months": 10**400}, "months"),
    ({"construction_periods": LIMITS.max_periods + 1}, "periods"),
]


def _config(name: str) -> dict[str, Any]:
    loaded = yaml.safe_load((REPO_ROOT / "scenarios" / name).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.fixture()
def no_run(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def run(*_: Any, **__: Any) -> None:
        raise AssertionError("the scenario was read")

    monkeypatch.setattr(pipeline_api, "run_pipeline", run)
    monkeypatch.setattr(pipeline_api, "load_scenario_config", run)
    monkeypatch.setattr(pipeline_api, "run_v14_pipeline", run)
    yield


@pytest.mark.parametrize("project", PROJECTS)
@pytest.mark.parametrize(("extra", "reason"), PAST_A_LIMIT)
def test_a_request_past_a_limit_is_refused_before_it_runs(
    project: str, extra: dict[str, Any], reason: str, no_run: None
) -> None:
    client = TestClient(engine_app)
    for body in (
        {"config": {**_config(project), **extra}},
        {"config_path": f"scenarios/{project}", "overrides": extra},
    ):
        answer = client.post("/run-pipeline", json=body)
        assert answer.status_code == 422
        assert reason in answer.json()["detail"]
        assert "nnnn" not in answer.text
        assert len(answer.text) < 200


def test_the_sensitivity_request_has_the_same_limits() -> None:
    body = {
        "config_path": f"scenarios/{PROJECTS[0]}",
        "parameters": [{"n" * (LIMITS.max_name_length + 1): 1}],
    }
    answer = TestClient(engine_app).post("/run-tornado/", json=body)
    assert answer.status_code == 422
    assert "longer than" in answer.json()["detail"]


@pytest.fixture()
def no_sensitivity(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The variables that reach the engine, which isn't run."""
    reached: list[Any] = []

    def run(*_: Any, parameters: list[Any], **__: Any) -> SimpleNamespace:
        reached.extend(parameters)
        return SimpleNamespace(tornado_results=[])

    monkeypatch.setattr(sensitivity_api, "run_sensitivity_analysis", run)
    return reached


def _tornado(*parameters: dict[str, Any], project: str = PROJECTS[0]) -> Any:
    body = {"config_path": f"scenarios/{project}", "parameters": parameters}
    return TestClient(engine_app).post("/run-tornado/", json=body)


@pytest.mark.parametrize("project", PROJECTS)
def test_the_number_of_sensitivity_variables_is_limited(
    project: str, no_sensitivity: list[Any]
) -> None:
    one = {"variable_name": "capex.usd_total", "base_value": 1.0, "low_pct": -10}
    most = LIMITS.max_sensitivity_variables
    assert _tornado(*[one] * most, project=project).status_code == 200
    assert len(no_sensitivity) == most
    answer = _tornado(*[one] * (most + 1), project=project)
    assert answer.status_code == 422
    assert f"more than {most} variables" in answer.json()["detail"]
    assert len(no_sensitivity) == most
    standard = default_sensitivity_parameters(REPO_ROOT / "scenarios" / project)
    assert len(standard) * 2 < most


@pytest.mark.parametrize(
    "bounds",
    [
        {"base_value": 1e6},
        {"base_value": 15, "high_pct": 1e6},
        {"base_value": 15, "low_value": 1, "high_value": 1e6},
        {"base_value": 15, "low_value": 1e6, "high_value": 1},
    ],
)
def test_a_sensitivity_variable_has_the_limit_on_times(
    bounds: dict[str, float], no_sensitivity: list[Any]
) -> None:
    answer = _tornado({"variable_name": "Financing_Terms.tenor_years", **bounds})
    assert answer.status_code == 422
    assert "years" in answer.json()["detail"]
    assert no_sensitivity == []


def _models(parent: type[BaseModel] = BaseModel) -> Iterator[type[BaseModel]]:
    for child in parent.__subclasses__():
        yield child
        yield from _models(child)


def _free_form_blocks() -> list[tuple[type[BaseModel], str]]:
    """The blocks among the fields that test_scenario_paths.py takes from the schemas."""
    models = {model.__name__: model for model in _models()}
    blocks = []
    for listed in FIELDS:
        name, field = listed.removesuffix("[]").split(".")
        kind = models[name].model_fields[field].annotation
        if kind not in (str, Optional[str]):
            blocks.append((models[name], field))
    return blocks


def test_the_free_form_blocks_are_found() -> None:
    assert (RunPipelineRequest, "config") in _free_form_blocks()
    assert (SensitivityInput, "parameters") in _free_form_blocks()
    assert (WindJobRequest, "losses") in _free_form_blocks()


@pytest.mark.parametrize(("model", "field"), _free_form_blocks())
def test_each_free_form_block_has_the_limits(model: Any, field: str) -> None:
    name = "n" * (LIMITS.max_name_length + 1)
    block = [{name: 1}] if field == "parameters" else {name: 1}
    with pytest.raises(HTTPException) as caught:
        model.model_validate({field: block})
    assert caught.value.status_code == 422
    assert "longer than" in str(caught.value.detail)


@pytest.mark.parametrize("client_app", [engine_app, web_app])
@pytest.mark.parametrize("stated", [True, False])
def test_a_request_that_is_too_large_is_refused(client_app: Any, stated: bool) -> None:
    body = b"{" + b" " * LIMITS.max_request_bytes + b"}"
    parts = (body[i : i + 65536] for i in range(0, len(body), 65536))
    path = "/run-pipeline" if client_app is engine_app else "/v1/token"
    answer = TestClient(client_app).post(
        path,
        content=body if stated else parts,
        headers={"content-type": "application/json"},
    )
    assert answer.status_code == 413
    assert str(LIMITS.max_request_bytes) in answer.json()["detail"]
    if client_app is web_app:
        assert answer.headers["x-content-type-options"] == "nosniff"


def test_every_committed_scenario_is_far_inside_the_limits() -> None:
    half = LIMITS.model_dump()
    counted = 0
    for path in sorted((REPO_ROOT / "scenarios").rglob("*.yaml")):
        try:
            config = yaml.safe_load(path.read_text("utf-8"))
        except yaml.YAMLError:
            continue
        check_request_limits(config)
        check_request_limits([config] * 4)
        assert path.stat().st_size * 4 < half["max_request_bytes"]
        counted += 1
    assert counted > 40


def _times(node: Any) -> Iterator[tuple[str, float]]:
    """Each stated length of time with its unit; ``max_`` settings are limits themselves."""
    if isinstance(node, list):
        for value in node:
            yield from _times(value)
    elif isinstance(node, dict):
        for name, value in node.items():
            unit = str(name).casefold().rsplit("_", 1)[-1]
            if type(value) in (int, float) and not str(name).startswith("max_"):
                yield unit, value
            yield from _times(value)


def test_the_limits_on_times_are_far_above_scenarios_and_country_packs() -> None:
    longest = {"years": 0.0, "months": 0.0, "periods": 0.0}
    for folder in ("scenarios", "config"):
        for path in (REPO_ROOT / folder).rglob("*.yaml"):
            try:
                pages = list(yaml.safe_load_all(path.read_text("utf-8")))
            except yaml.YAMLError:
                continue
            for unit, value in _times(pages):
                if unit in longest:
                    longest[unit] = max(longest[unit], value)
    for unit, value in longest.items():
        assert 0 < value * 2 <= getattr(LIMITS, f"max_{unit}"), unit


def test_at_the_limit_is_accepted() -> None:
    check_request_limits({"n" * LIMITS.max_name_length: 1})
    check_request_limits({f"n{i}": 1 for i in range(LIMITS.max_names)})
    check_request_limits(_nested(LIMITS.max_nesting_depth - 1))
    check_request_limits(
        {"tenor_years": LIMITS.max_years, "months": [10**9], "years": {}}
    )
    check_request_limits({"commissioning_year": 2032, "period_years": None})


@pytest.mark.parametrize("field", list(RequestLimits.model_fields))
@pytest.mark.parametrize("value", [None, 0, -1, True, "5", 1.5])
def test_a_limit_must_be_a_whole_number_above_zero(field: str, value: object) -> None:
    stated: dict[str, object] = LIMITS.model_dump()
    with pytest.raises(ValidationError):
        RequestLimits.model_validate({**stated, field: value})
    del stated[field]
    with pytest.raises(ValidationError):
        RequestLimits.model_validate(stated)
