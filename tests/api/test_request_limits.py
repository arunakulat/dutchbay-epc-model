"""A web request stays within the limits in ``config/defaults.yaml``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import api.pipeline_api as pipeline_api
from api.path_safety import REPO_ROOT
from api.pipeline_api import RunPipelineRequest
from api.request_limits import RequestLimits, check_request_limits, request_limits
from api.sensitivity_api import SensitivityInput
from api.sensitivity_api import app as engine_app
from app.api.commercial_router import TestWebhookSignatureRequest
from app.api.main import app as web_app
from app.api.workspaces_router import (
    CreateCaseRevisionRequest,
    RegisterEvidenceArtifactRequest,
)
from app.jobs.models import WindJobRequest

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


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (RunPipelineRequest, "config"),
        (RunPipelineRequest, "overrides"),
        (SensitivityInput, "parameters"),
        (WindJobRequest, "losses"),
        (CreateCaseRevisionRequest, "config"),
        (CreateCaseRevisionRequest, "kpi_summary"),
        (RegisterEvidenceArtifactRequest, "metadata"),
        (TestWebhookSignatureRequest, "event_payload"),
    ],
)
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


def test_at_the_limit_is_accepted() -> None:
    check_request_limits({"n" * LIMITS.max_name_length: 1})
    check_request_limits({f"n{i}": 1 for i in range(LIMITS.max_names)})
    check_request_limits(_nested(LIMITS.max_nesting_depth - 1))


@pytest.mark.parametrize("field", list(RequestLimits.model_fields))
@pytest.mark.parametrize("value", [None, 0, -1, True, "5", 1.5])
def test_a_limit_must_be_a_whole_number_above_zero(field: str, value: object) -> None:
    stated: dict[str, object] = LIMITS.model_dump()
    with pytest.raises(ValidationError):
        RequestLimits.model_validate({**stated, field: value})
    del stated[field]
    with pytest.raises(ValidationError):
        RequestLimits.model_validate(stated)
