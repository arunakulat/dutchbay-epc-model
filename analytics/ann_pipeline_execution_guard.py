"""Default-off ANN pipeline execution and receipt-binding guard (#2249).

Provides opt-in, fail-closed execution and receipt verification for canonical
ANN package producers without modifying ``analytics/pipeline_v14_enhanced.py``.

Disabled-path baseline parity is preserved when ``enabled=False``. When
``enabled=True``, every declared ANN package must bind exact engine, resolved
config, A01 register, and source/output SHA-256 identities; any ``HELD``,
``NOT_RUN``, ``FAILED``, or unapproved package surfaces structured owner Q&A
items and keeps ``bankable=False`` and ``HOLD_UNION`` active.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_VALID_STATUSES: Final[tuple[str, ...]] = ("EXECUTED", "NOT_RUN", "HELD", "FAILED")


class AnnPipelineExecutionGuardError(ValueError):
    """Raised when ANN pipeline execution or receipt binding violates #2249 rules."""


def _require_hex64(value: str, label: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise AnnPipelineExecutionGuardError(
            f"{label} must be a 64-char lowercase hex SHA-256"
        )
    return value


@dataclass(frozen=True, slots=True)
class AnnPipelineExecutionRequest:
    """Default-off opt-in request for canonical ANN pipeline execution."""

    scenario_id: str
    engine_sha256: str
    resolved_config_sha256: str
    a01_register_sha256: str
    enabled: bool = False
    synthetic_only: bool = True
    non_reliance_notice: str = (
        f"Non-reliance: {', '.join(HOLD_UNION)} active; synthetic ANN execution only."
    )

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_id, str) or not self.scenario_id.strip():
            raise AnnPipelineExecutionGuardError(
                "scenario_id must be a non-empty string"
            )
        _require_hex64(self.engine_sha256, "engine_sha256")
        _require_hex64(self.resolved_config_sha256, "resolved_config_sha256")
        _require_hex64(self.a01_register_sha256, "a01_register_sha256")
        check_no_hold_withdrawal(self.non_reliance_notice, "ann_pipeline_request")


@dataclass(frozen=True, slots=True)
class AnnProducerExecutionRecord:
    """Per-package ANN producer execution/omission/error receipt."""

    package_id: str
    status: Literal["EXECUTED", "NOT_RUN", "HELD", "FAILED"]
    source_path: str = ""
    source_sha256: str = ""
    output_sha256: str = ""
    owner_approved: bool = False
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.package_id, str) or not self.package_id.strip():
            raise AnnPipelineExecutionGuardError(
                "package_id must be a non-empty string"
            )
        if self.status not in _VALID_STATUSES:
            raise AnnPipelineExecutionGuardError(
                f"Unsupported producer status: {self.status!r}"
            )
        if self.status == "EXECUTED":
            if not self.source_path.strip():
                raise AnnPipelineExecutionGuardError(
                    f"{self.package_id} requires source_path when EXECUTED"
                )
            _require_hex64(self.source_sha256, f"{self.package_id}.source_sha256")
            _require_hex64(self.output_sha256, f"{self.package_id}.output_sha256")


@dataclass(frozen=True, slots=True)
class AnnPipelineOwnerQuestion:
    """Structured IntendedDecision-style owner question for blocked/held packages."""

    question_id: str
    package_id: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class AnnPipelineExecutionReceipt:
    """Immutable read-only receipt from the ANN pipeline execution guard."""

    schema_version: str
    scenario_id: str
    enabled: bool
    baseline_preserved: bool
    executed_count: int
    total_packages: int
    effective_admitted: bool
    bankable: bool
    independent_r3_approved: bool
    owner_questions: tuple[AnnPipelineOwnerQuestion, ...]
    hold_union: tuple[str, ...]
    receipt_sha256: str


def evaluate_ann_pipeline_execution(
    request: AnnPipelineExecutionRequest,
    records: Sequence[AnnProducerExecutionRecord] = (),
    *,
    runtime_evidence_verified: bool = False,
) -> AnnPipelineExecutionReceipt:
    """Verify opt-in ANN pipeline execution receipts and enforce HOLD_UNION."""
    if not isinstance(request, AnnPipelineExecutionRequest):
        raise AnnPipelineExecutionGuardError(
            "request must be an AnnPipelineExecutionRequest instance"
        )
    check_no_hold_withdrawal(request.non_reliance_notice, "ann_pipeline_request")

    seen: set[str] = set()
    for rec in records:
        if not isinstance(rec, AnnProducerExecutionRecord):
            raise AnnPipelineExecutionGuardError(
                "records entries must be AnnProducerExecutionRecord instances"
            )
        if rec.package_id in seen:
            raise AnnPipelineExecutionGuardError(
                f"Duplicate package_id in records: {rec.package_id!r}"
            )
        seen.add(rec.package_id)

    if not request.enabled:
        digest = hashlib.sha256(
            json.dumps(
                {
                    "schema_version": "ann.pipeline-execution-guard.v1",
                    "scenario_id": request.scenario_id,
                    "enabled": False,
                    "hold_union": list(HOLD_UNION),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return AnnPipelineExecutionReceipt(
            schema_version="ann.pipeline-execution-guard.v1",
            scenario_id=request.scenario_id,
            enabled=False,
            baseline_preserved=True,
            executed_count=0,
            total_packages=len(records),
            effective_admitted=False,
            bankable=False,
            independent_r3_approved=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            receipt_sha256=digest,
        )

    if not records:
        raise AnnPipelineExecutionGuardError(
            "enabled ANN pipeline execution requires at least one producer record"
        )

    questions: list[AnnPipelineOwnerQuestion] = []
    executed_and_approved = 0
    for idx, rec in enumerate(records, start=1):
        if rec.status == "FAILED":
            raise AnnPipelineExecutionGuardError(
                f"ANN producer {rec.package_id} failed: {rec.reason or 'unspecified'}"
            )
        qid = f"Q-ANN-{idx:02d}"
        if rec.status == "HELD":
            questions.append(
                AnnPipelineOwnerQuestion(
                    question_id=qid,
                    package_id=rec.package_id,
                    question_text=f"Confirm disposition or release evidence for held package {rec.package_id}.",
                    intended_decision="DEFER",
                    blocking_reason=rec.reason or "Package is HELD.",
                )
            )
        elif rec.status == "NOT_RUN":
            questions.append(
                AnnPipelineOwnerQuestion(
                    question_id=qid,
                    package_id=rec.package_id,
                    question_text=f"Confirm applicability or invocation request for package {rec.package_id}.",
                    intended_decision="REVISE",
                    blocking_reason=rec.reason or "Package was NOT_RUN.",
                )
            )
        elif not rec.owner_approved:
            questions.append(
                AnnPipelineOwnerQuestion(
                    question_id=qid,
                    package_id=rec.package_id,
                    question_text=f"Confirm owner approval for executed package {rec.package_id}.",
                    intended_decision="CONFIRM",
                    blocking_reason="Executed package awaits explicit owner approval.",
                )
            )
        else:
            executed_and_approved += 1

    all_ready = executed_and_approved == len(records)
    if not request.synthetic_only and not (all_ready and runtime_evidence_verified):
        raise AnnPipelineExecutionGuardError(
            f"Effective ANN admission refused: {executed_and_approved}/{len(records)} "
            f"packages approved, runtime_evidence_verified={runtime_evidence_verified}"
        )

    effective_admitted = (
        not request.synthetic_only and all_ready and runtime_evidence_verified
    )
    canonical_payload = {
        "schema_version": "ann.pipeline-execution-guard.v1",
        "scenario_id": request.scenario_id,
        "engine_sha256": request.engine_sha256,
        "resolved_config_sha256": request.resolved_config_sha256,
        "a01_register_sha256": request.a01_register_sha256,
        "effective_admitted": effective_admitted,
        "packages": [
            {
                "id": rec.package_id,
                "status": rec.status,
                "output_sha256": rec.output_sha256,
                "approved": rec.owner_approved,
            }
            for rec in records
        ],
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return AnnPipelineExecutionReceipt(
        schema_version="ann.pipeline-execution-guard.v1",
        scenario_id=request.scenario_id,
        enabled=True,
        baseline_preserved=False,
        executed_count=sum(1 for rec in records if rec.status == "EXECUTED"),
        total_packages=len(records),
        effective_admitted=effective_admitted,
        bankable=False,
        independent_r3_approved=False,
        owner_questions=tuple(questions),
        hold_union=HOLD_UNION,
        receipt_sha256=digest,
    )
