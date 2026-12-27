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

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID: Final[str] = "#2249"
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()
_VALID_STATUSES: Final[tuple[str, ...]] = ("EXECUTED", "NOT_RUN", "HELD", "FAILED")


class AnnPipelineExecutionGuardError(ValueError):
    """Raised when ANN pipeline execution or receipt binding violates #2249 rules."""


def _is_placeholder_digest(value: str) -> bool:
    return len(set(value)) == 1 or value == _EMPTY_SHA256


def _require_strict_bool(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise AnnPipelineExecutionGuardError(
            f"{label} must be a strict bool, got {type(value).__name__}"
        )
    return value


def _require_hex64(value: str, label: str, *, reject_placeholder: bool = False) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise AnnPipelineExecutionGuardError(
            f"{label} must be a 64-char lowercase hex SHA-256"
        )
    if reject_placeholder and _is_placeholder_digest(value):
        raise AnnPipelineExecutionGuardError(
            f"{label} must not be a placeholder digest (#2679)"
        )
    return value


def package_evidence_key(package_id: str) -> str:
    """Normalize an ANN package identifier to an audit_evidence_admissions key."""
    if not isinstance(package_id, str) or not package_id.strip():
        raise AnnPipelineExecutionGuardError("package_id must be a non-empty string")
    slug = re.sub(r"[^a-z0-9]+", "_", package_id.strip().lower()).strip("_")
    if not slug:
        raise AnnPipelineExecutionGuardError(
            f"package_id {package_id!r} has no alphanumeric token for evidence_key"
        )
    return f"pkg_{slug}"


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
        if type(self.scenario_id) is not str or not self.scenario_id.strip():
            raise AnnPipelineExecutionGuardError(
                "scenario_id must be a non-empty string"
            )
        _require_strict_bool(self.enabled, "enabled")
        _require_strict_bool(self.synthetic_only, "synthetic_only")
        if (
            type(self.non_reliance_notice) is not str
            or not self.non_reliance_notice.strip()
        ):
            raise AnnPipelineExecutionGuardError(
                "non_reliance_notice must be a non-empty string"
            )
        non_synth = self.enabled and not self.synthetic_only
        _require_hex64(
            self.engine_sha256, "engine_sha256", reject_placeholder=non_synth
        )
        _require_hex64(
            self.resolved_config_sha256,
            "resolved_config_sha256",
            reject_placeholder=non_synth,
        )
        _require_hex64(
            self.a01_register_sha256,
            "a01_register_sha256",
            reject_placeholder=non_synth,
        )
        check_no_hold_withdrawal(self.non_reliance_notice, "ann_pipeline_request")
        missing_holds = [
            tok for tok in HOLD_UNION if tok not in self.non_reliance_notice
        ]
        if missing_holds:
            raise AnnPipelineExecutionGuardError(
                "ann_pipeline_request: non_reliance_notice lacks HOLD_UNION token(s): "
                f"{', '.join(missing_holds)}"
            )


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
        if type(self.package_id) is not str or not self.package_id.strip():
            raise AnnPipelineExecutionGuardError(
                "package_id must be a non-empty string"
            )
        _require_strict_bool(self.owner_approved, f"{self.package_id}.owner_approved")
        if (
            type(self.source_path) is not str
            or type(self.source_sha256) is not str
            or type(self.output_sha256) is not str
            or type(self.reason) is not str
        ):
            raise AnnPipelineExecutionGuardError(
                f"{self.package_id}: string fields must be strict str"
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
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for fname, fval in (
            ("enabled", self.enabled),
            ("baseline_preserved", self.baseline_preserved),
            ("effective_admitted", self.effective_admitted),
            ("bankable", self.bankable),
            ("independent_r3_approved", self.independent_r3_approved),
        ):
            _require_strict_bool(fval, fname)
        if (
            type(self.executed_count) is not int
            or type(self.total_packages) is not int
            or self.executed_count < 0
            or self.total_packages < 0
            or self.executed_count > self.total_packages
        ):
            raise AnnPipelineExecutionGuardError(
                "executed_count and total_packages must be non-negative ints with executed_count <= total_packages"
            )
        _require_hex64(self.receipt_sha256, "receipt_sha256", reject_placeholder=True)
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.hold_union)
        if lifted is not None:
            raise AnnPipelineExecutionGuardError(
                f"receipt lifts a HOLD (#2679): {lifted}"
            )
        if self.independent_r3_approved is not False:
            raise AnnPipelineExecutionGuardError(
                "independent_r3_approved must remain False under active HOLD_UNION"
            )
        if self.effective_admitted:
            if (
                not self.enabled
                or self.baseline_preserved
                or self.owner_questions
                or self.total_packages <= 0
                or self.executed_count != self.total_packages
                or len(self.bound_evidence) != self.total_packages
            ):
                raise AnnPipelineExecutionGuardError(
                    "receipt claims effective_admitted=True without complete bound evidence (#2679)"
                )
        if self.effective_admitted or self.bound_evidence:
            keys = [item.evidence_key for item in self.bound_evidence]
            if len(set(keys)) != len(keys):
                raise AnnPipelineExecutionGuardError(
                    "receipt carries duplicate bound_evidence keys"
                )
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts={"scenario_id": self.scenario_id},
            )
            if refusal is not None:
                raise AnnPipelineExecutionGuardError(
                    f"receipt carries unbound ANN execution evidence (#2679): {refusal}"
                )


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
    _require_strict_bool(runtime_evidence_verified, "runtime_evidence_verified")
    check_no_hold_withdrawal(request.non_reliance_notice, "ann_pipeline_request")
    missing_holds = [
        tok for tok in HOLD_UNION if tok not in request.non_reliance_notice
    ]
    if missing_holds:
        raise AnnPipelineExecutionGuardError(
            "ann_pipeline_request: non_reliance_notice lacks HOLD_UNION token(s): "
            f"{', '.join(missing_holds)}"
        )

    seen: set[str] = set()
    seen_ev_keys: set[str] = set()
    for rec in records:
        if not isinstance(rec, AnnProducerExecutionRecord):
            raise AnnPipelineExecutionGuardError(
                "records entries must be AnnProducerExecutionRecord instances"
            )
        if rec.package_id in seen:
            raise AnnPipelineExecutionGuardError(
                f"Duplicate package_id in records: {rec.package_id!r}"
            )
        ev_key = package_evidence_key(rec.package_id)
        if ev_key in seen_ev_keys:
            raise AnnPipelineExecutionGuardError(
                f"Colliding normalized package evidence_key {ev_key!r} for {rec.package_id!r}"
            )
        seen.add(rec.package_id)
        seen_ev_keys.add(ev_key)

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
    bound: list[BoundEvidence] = []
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
        elif not request.synthetic_only:
            if _is_placeholder_digest(rec.source_sha256) or _is_placeholder_digest(
                rec.output_sha256
            ):
                questions.append(
                    AnnPipelineOwnerQuestion(
                        question_id=qid,
                        package_id=rec.package_id,
                        question_text=f"Register non-placeholder execution record for {rec.package_id}.",
                        intended_decision="REVISE",
                        blocking_reason="Placeholder source/output digest refused (#2679).",
                    )
                )
                continue
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=package_evidence_key(rec.package_id),
                path=rec.source_path,
                sha256=rec.source_sha256,
                claims={
                    "package_id": rec.package_id,
                    "scenario_id": request.scenario_id,
                    "engine_sha256": request.engine_sha256,
                    "resolved_config_sha256": request.resolved_config_sha256,
                    "a01_register_sha256": request.a01_register_sha256,
                    "output_sha256": rec.output_sha256,
                },
            )
            if decision.evidence is None:
                questions.append(
                    AnnPipelineOwnerQuestion(
                        question_id=qid,
                        package_id=rec.package_id,
                        question_text=f"Register and verify #2249 execution record for {rec.package_id}.",
                        intended_decision="CONFIRM",
                        blocking_reason=f"Admission refused (#2679): {decision.reason}",
                    )
                )
            else:
                bound.append(decision.evidence)
                executed_and_approved += 1
        else:
            executed_and_approved += 1

    all_ready = executed_and_approved == len(records)
    if not request.synthetic_only and not (
        all_ready and runtime_evidence_verified and len(bound) == len(records)
    ):
        raise AnnPipelineExecutionGuardError(
            f"Effective ANN admission refused: {executed_and_approved}/{len(records)} "
            f"packages verified against #2249 register, "
            f"runtime_evidence_verified={runtime_evidence_verified} (#2679)"
        )

    effective_admitted = (
        not request.synthetic_only
        and all_ready
        and runtime_evidence_verified
        and len(bound) == len(records)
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
                "source_path": rec.source_path,
                "source_sha256": rec.source_sha256,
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
        bound_evidence=tuple(bound),
    )
