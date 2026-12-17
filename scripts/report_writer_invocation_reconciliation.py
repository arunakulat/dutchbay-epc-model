"""Replay the recorded emitter plan and outcome accounting, never the producers.

Run against the original clean planner checkout, using separately retained byte
and configuration pins. This is held historical reconciliation, not a detached
native receipt, independent assurance, or permission to generate a report.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
from pathlib import Path
from typing import Any, Literal

from omegaconf import OmegaConf
from pydantic import BaseModel, ConfigDict, Field

from analytics import emit_selection
from analytics.emit_selection import (
    plan_emitters,
    plan_report,
    reconcile_emitter_outcomes,
)
from analytics.run_manifest import config_sha256

_MAX_SUMMARY = 64 * 1024 * 1024
_MAX_INVOCATION = 4 * 1024 * 1024
_SHA = r"^[0-9a-f]{64}$"
_GIT_SHA = r"^[0-9a-f]{40}$"


class InvocationReconciliationError(ValueError):
    """The historical evidence cannot be reconciled without assumption."""


class InvocationPins(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    summary_sha256: str = Field(pattern=_SHA)
    invocation_file_sha256: str = Field(pattern=_SHA)
    resolved_config_sha256: str = Field(pattern=_SHA)
    invocation_config_sha256: str = Field(pattern=_SHA)
    planner_git_sha: str = Field(pattern=_GIT_SHA)


class HeldEmitterRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    flag: str
    actual_status: Literal["succeeded", "failed", "not_run", "off"]
    source: str
    reason: str | None
    artifact_path_count: int


class HeldInvocationReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_id: Literal["dutchbay.rw2.held-invocation-reconciliation.v1"] = (
        "dutchbay.rw2.held-invocation-reconciliation.v1"
    )
    pins: InvocationPins
    recorded_plan_matched: Literal[True] = True
    recorded_outcome_accounting_matched: Literal[True] = True
    rows: tuple[HeldEmitterRow, ...]
    full_output_coverage: bool
    new_executions: Literal[0] = 0
    new_producer_receipts: Literal[0] = 0
    qualification: Literal["not_evaluated"] = "not_evaluated"
    report_go: Literal[False] = False
    release_authorized: Literal[False] = False


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise InvocationReconciliationError(label)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mapping(value: Any, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), label)
    return dict(value)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        _require(k not in result, "duplicate JSON key")
        result[k] = v
    return result


def _nonfinite(token: str) -> Any:
    raise InvocationReconciliationError("non-finite JSON constant")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def reconcile_historical_invocation(
    summary_json: bytes,
    invocation_yaml: bytes,
    *,
    pins: InvocationPins,
    actual_planner_git_sha: str,
) -> HeldInvocationReconciliation:
    """Reconcile immutable records with the exact historical planner, not a new run.

    The public CLI verifies the actual clean checkout identity independently.
    Direct callers must likewise independently establish the planner checkout.
    Receipt equality proves accounting consistency only, not artifact existence.
    """
    _require(actual_planner_git_sha == pins.planner_git_sha, "planner commit mismatch")
    _require(
        0 < len(summary_json) <= _MAX_SUMMARY
        and 0 < len(invocation_yaml) <= _MAX_INVOCATION,
        "archive byte bound",
    )
    _require(_sha(summary_json) == pins.summary_sha256, "summary byte pin mismatch")
    _require(
        _sha(invocation_yaml) == pins.invocation_file_sha256,
        "invocation byte pin mismatch",
    )
    try:
        summary = _mapping(
            json.loads(
                summary_json, object_pairs_hook=_unique, parse_constant=_nonfinite
            ),
            "invalid summary",
        )
        invocation = _mapping(
            OmegaConf.to_container(
                OmegaConf.load(io.StringIO(invocation_yaml.decode("utf-8"))),
                resolve=False,
            ),
            "invalid invocation mapping",
        )
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise InvocationReconciliationError(
            "invalid archive encoding or structure"
        ) from exc
    _require(summary.get("status") == "success", "summary not successful")
    manifest = _mapping(summary.get("run_manifest"), "missing run manifest")
    scenario = _mapping(
        _mapping(summary.get("scenario_result"), "missing scenario result").get(
            "config"
        ),
        "missing resolved configuration",
    )
    receipt = _mapping(summary.get("emitter_receipt"), "missing emitter receipt")
    _require(
        manifest.get("git_sha") == pins.planner_git_sha, "manifest planner mismatch"
    )
    _require(
        config_sha256(scenario)
        == manifest.get("config_sha256")
        == pins.resolved_config_sha256,
        "resolved configuration mismatch",
    )
    _require(
        config_sha256(invocation)
        == receipt.get("invocation_config_sha256")
        == receipt.get("config_sha256")
        == pins.invocation_config_sha256,
        "invocation configuration mismatch",
    )
    write = invocation.get("write_artifacts", False)
    _require(type(write) is bool, "invalid write_artifacts switch")
    # Unresolved mapping: do not substitute ambient values for interpolations.
    # Any resulting planner disagreement blocks reconciliation rather than guessing.
    plan = plan_emitters(invocation, scenario, write_artifacts=write)
    outcomes = _mapping(receipt.get("outcomes"), "missing emitter outcomes")
    _require(set(outcomes) == set(plan), "historical emitter universe mismatch")
    executed: dict[str, dict[str, Any]] = {}
    for flag, decision in plan.items():
        row = _mapping(outcomes[flag], "invalid outcome")
        if decision.run:
            paths = row.get("artifact_paths")
            _require(
                isinstance(paths, list) and all(type(path) is str for path in paths),
                "invalid recorded artifact paths",
            )
            executed[flag] = {
                "status": row.get("actual_status"),
                **{
                    key: row[key]
                    for key in (
                        "artifact_paths",
                        "error",
                        "mc_object_id",
                        "cohort_content_id",
                    )
                    if key in row
                },
            }
    exit_code = receipt.get("cli_exit_code")
    if type(exit_code) is not int:
        raise InvocationReconciliationError("invalid recorded CLI exit code")
    replay = reconcile_emitter_outcomes(
        plan,
        executed,
        config_sha256=pins.invocation_config_sha256,
        cli_exit_code=exit_code,
    ).as_dict()
    _require(_canonical(replay) == _canonical(receipt), "recorded outcome mismatch")
    # The CLI records the early plan but replaces a failed emit-all row with
    # the failure reason and can append inert stale-output cleanup metadata.
    # Compare against the independently replayed outcome, not a self-reported
    # status. Cleanup paths are recorded only, never followed or authenticated.
    expected = plan_report(plan)
    recorded = _mapping(summary.get("emitters"), "missing historical planner")
    _require(set(recorded) == set(expected), "historical planner universe mismatch")
    for flag, planned in expected.items():
        entry = _mapping(recorded[flag], "invalid historical planner row")
        outcome = replay["outcomes"][flag]
        if "removed_stale_outputs" in entry:
            removed = entry.pop("removed_stale_outputs")
            _require(
                isinstance(removed, list)
                and bool(removed)
                and all(type(path) is str and bool(path.strip()) for path in removed)
                and len(set(removed)) == len(removed),
                "invalid recorded stale-output metadata",
            )
        if outcome["actual_status"] == "failed":
            _require(
                planned["status"] == "run" and planned["source"] == "emit_all",
                "unexpected failed emitter in successful summary",
            )
            planned = {
                "status": "failed",
                "source": "emit_all",
                "reason": outcome["error"],
            }
        _require(
            _canonical(planned) == _canonical(entry),
            "historical planner mismatch",
        )
    rows = tuple(
        HeldEmitterRow(
            flag=flag,
            actual_status=outcomes[flag]["actual_status"],
            source=outcomes[flag]["source"],
            reason=outcomes[flag].get("reason"),
            artifact_path_count=len(outcomes[flag]["artifact_paths"]),
        )
        for flag in sorted(plan)
    )
    return HeldInvocationReconciliation(
        pins=pins,
        rows=rows,
        full_output_coverage=replay["full_output_coverage"],
    )


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise InvocationReconciliationError("archive must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, "archive byte bound")
    return raw


def _planner_checkout_sha() -> str:
    root = Path(emit_selection.__file__).resolve().parents[1]

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        ).stdout.strip()

    _require(
        Path(git("rev-parse", "--show-toplevel")).resolve() == root,
        "planner checkout mismatch",
    )
    _require(
        not git("status", "--porcelain", "--untracked-files=all"),
        "planner checkout not clean",
    )
    return git("rev-parse", "HEAD")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--invocation", type=Path, required=True)
    parser.add_argument("--pins", type=Path, required=True)
    args = parser.parse_args()
    pins = InvocationPins.model_validate_json(_read(args.pins, 4096))
    result = reconcile_historical_invocation(
        _read(args.summary, _MAX_SUMMARY),
        _read(args.invocation, _MAX_INVOCATION),
        pins=pins,
        actual_planner_git_sha=_planner_checkout_sha(),
    )
    print(result.model_dump_json())


if __name__ == "__main__":
    main()
