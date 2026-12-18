"""Historical plan/accounting replay; no native producers are invoked."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
import yaml

from analytics.emit_selection import (
    plan_emitters,
    plan_report,
    reconcile_emitter_outcomes,
)
from analytics.run_manifest import config_sha256
from scripts.report_writer_invocation_reconciliation import (
    InvocationPins,
    InvocationReconciliationError,
    reconcile_historical_invocation,
)

_COMMIT = "a" * 40


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    invocation = {
        "emit_all": True,
        "write_artifacts": True,
        "emit_interaction_grid": False,
    }
    scenario: dict[str, Any] = {}
    plan = plan_emitters(invocation, scenario, write_artifacts=True)
    actual = {
        k: {
            "status": "succeeded",
            "artifact_paths": ["/private/never-follow"],
            "mc_object_id": "fixture",
        }
        for k, v in plan.items()
        if v.run
    }
    receipt = reconcile_emitter_outcomes(
        plan, actual, config_sha256=config_sha256(invocation)
    ).as_dict()
    return {
        "status": "success",
        "scenario_result": {"config": scenario},
        "run_manifest": {"git_sha": _COMMIT, "config_sha256": config_sha256(scenario)},
        "emitters": plan_report(plan),
        "emitter_receipt": receipt,
    }, invocation


def _run(summary: dict[str, Any], invocation: dict[str, Any], **changes: Any) -> Any:
    s = json.dumps(summary).encode()
    y = yaml.safe_dump(invocation).encode()
    pins = InvocationPins(
        summary_sha256=_sha(s),
        invocation_file_sha256=_sha(y),
        resolved_config_sha256=summary["run_manifest"]["config_sha256"],
        invocation_config_sha256=summary["emitter_receipt"]["invocation_config_sha256"],
        planner_git_sha=_COMMIT,
    )
    return reconcile_historical_invocation(
        s,
        y,
        pins=pins,
        actual_planner_git_sha=changes.get("actual_planner_git_sha", _COMMIT),
    )


def test_recorded_omissions_held() -> None:
    summary, invocation = _fixture()
    result = _run(summary, invocation)
    assert result.recorded_plan_matched and result.recorded_outcome_accounting_matched
    rows = {row.flag: row for row in result.rows}
    assert rows["emit_interaction_grid"].actual_status == "off"
    assert rows["emit_grid_screen"].actual_status == "not_run"
    assert rows["emit_grid_screen"].reason
    assert rows["emit_grid_screen"].artifact_path_count == 0
    assert any(row.actual_status == "succeeded" for row in result.rows)
    assert not result.full_output_coverage
    assert result.report_go is result.release_authorized is False
    assert result.new_executions == result.new_producer_receipts == 0
    assert "/private/" not in result.model_dump_json()


@pytest.mark.parametrize(
    "mutation",
    [
        "plan",
        "universe",
        "reason",
        "counter",
        "invented_artifact",
        "invalid_type",
        "resolved",
        "invocation",
        "legacy_digest",
        "producer_status",
        "commit",
    ],
)
def test_fail_closed_even_if_archive_bytes_are_repinned(mutation: str) -> None:
    summary, invocation = _fixture()
    receipt = summary["emitter_receipt"]
    if mutation == "plan":
        summary["emitters"]["emit_interaction_grid"]["status"] = "run"
    elif mutation == "universe":
        receipt["outcomes"].pop("emit_grid_screen")
    elif mutation == "reason":
        receipt["outcomes"]["emit_grid_screen"]["reason"] = "fabricated"
    elif mutation == "counter":
        receipt["n_not_run"] += 1
    elif mutation == "invented_artifact":
        receipt["outcomes"]["emit_grid_screen"]["artifact_paths"] = ["fake.xlsx"]
    elif mutation == "invalid_type":
        receipt["n_failed"] = False
    elif mutation == "resolved":
        summary["scenario_result"]["config"]["new"] = True
    elif mutation == "invocation":
        invocation["emit_interaction_grid"] = True
    elif mutation == "legacy_digest":
        receipt["config_sha256"] = "b" * 64
    elif mutation == "producer_status":
        receipt["outcomes"]["emit_executive_workbook"]["actual_status"] = "off"
    elif mutation == "commit":
        summary["run_manifest"]["git_sha"] = "b" * 40
    with pytest.raises((InvocationReconciliationError, ValueError)):
        _run(summary, invocation)


def _failure_fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    summary, invocation = _fixture()
    plan = plan_emitters(invocation, {}, write_artifacts=True)
    actual = {
        flag: {
            "status": "succeeded",
            "artifact_paths": ["/private/never-follow"],
            "mc_object_id": "fixture",
        }
        for flag, decision in plan.items()
        if decision.run
    }
    actual["emit_executive_workbook"] = {
        "status": "failed",
        "reason": "ValueError: declared input absent",
    }
    summary["emitter_receipt"] = reconcile_emitter_outcomes(
        plan, actual, config_sha256=config_sha256(invocation)
    ).as_dict()
    summary["emitters"]["emit_executive_workbook"] = {
        "status": "failed",
        "source": "emit_all",
        "reason": "ValueError: declared input absent",
        "removed_stale_outputs": ["/private/old.xlsx"],
    }
    summary["emitters"]["emit_grid_screen"]["removed_stale_outputs"] = [
        "/private/old-grid.pdf"
    ]
    return summary, invocation


def test_real_emit_all_failure_and_stale_metadata_reconcile_as_held() -> None:
    summary, invocation = _failure_fixture()
    result = _run(summary, invocation)
    rows = {row.flag: row for row in result.rows}
    assert rows["emit_executive_workbook"].actual_status == "failed"
    assert rows["emit_executive_workbook"].artifact_path_count == 0
    assert rows["emit_grid_screen"].actual_status == "not_run"
    assert not result.full_output_coverage
    assert result.report_go is result.release_authorized is False
    assert "/private/" not in result.model_dump_json()


@pytest.mark.parametrize(
    "mutate",
    ["source", "reason", "status", "unknown", "empty", "nonstring", "duplicate"],
)
def test_post_plan_failure_metadata_is_not_a_bypass(mutate: str) -> None:
    summary, invocation = _failure_fixture()
    row = summary["emitters"]["emit_executive_workbook"]
    if mutate == "source":
        row["source"] = "explicit"
    elif mutate == "reason":
        row["reason"] = "different error"
    elif mutate == "status":
        row["status"] = "run"
    elif mutate == "unknown":
        row["unrecognized"] = True
    elif mutate == "empty":
        row["removed_stale_outputs"] = []
    elif mutate == "nonstring":
        row["removed_stale_outputs"] = [1]
    else:
        row["removed_stale_outputs"] = ["same", "same"]
    with pytest.raises(InvocationReconciliationError):
        _run(summary, invocation)


def test_wrong_actual_planner_commit_refused() -> None:
    summary, invocation = _fixture()
    with pytest.raises(InvocationReconciliationError, match="planner commit"):
        _run(summary, invocation, actual_planner_git_sha="b" * 40)


def test_original_byte_pin_is_mandatory() -> None:
    summary, invocation = _fixture()
    s = json.dumps(summary).encode()
    y = yaml.safe_dump(invocation).encode()
    pins = InvocationPins(
        summary_sha256=_sha(s),
        invocation_file_sha256=_sha(y),
        resolved_config_sha256=config_sha256(summary["scenario_result"]["config"]),
        invocation_config_sha256=config_sha256(invocation),
        planner_git_sha=_COMMIT,
    )
    with pytest.raises(InvocationReconciliationError, match="summary byte pin"):
        reconcile_historical_invocation(
            s + b" ", y, pins=pins, actual_planner_git_sha=_COMMIT
        )
    with pytest.raises(InvocationReconciliationError, match="invocation byte pin"):
        reconcile_historical_invocation(
            s, y + b" ", pins=pins, actual_planner_git_sha=_COMMIT
        )
