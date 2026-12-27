"""Default-off runtime real-feeder AEP/QSTS engineering-validation guard (#1076).

Enforces the #1076-B engineering-validation and telemetry invariants without
modifying ``analytics/pipeline_v14_enhanced.py`` or overlapping #1075:
- keeps ``finance_wiring_enabled=False`` and ``canonical_eligible=False``;
- requires ``utility_observed_model`` or ``engineer_prepared_site_model``;
- verifies ``evidence_manifest_sha256``, ``code_sha``, strict integer convergence
  counts, finite non-negative energy buckets, and recomputed energy-balance
  residual conservation (``gross - (delivered + self_curtailed + deemed_paid)``);
- binds ``telemetry_verified`` and ``engineering_validated`` to a registered
  ``#1076`` admission record in
  ``config/qualification/audit_evidence_admissions.yaml`` (#2679) rather than
  trusting caller-supplied booleans;
- binds all telemetry numerics, reviewer identity, approval flags, notice, and
  open owner questions into ``receipt_sha256``;
- preserves ``HOLD_UNION`` (``#1110``, ``v15.6.1``) and keeps
  ``bankable=False``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Final, Literal

from analytics.audit_evidence_admission import (
    BoundEvidence,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID: Final[str] = "#1076"
EVIDENCE_KEY: Final[str] = "qsts_engineering_validation"
ALLOWED_MODEL_CLASSES: Final[tuple[str, ...]] = (
    "utility_observed_model",
    "engineer_prepared_site_model",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_HEX_SHA_RE: Final[re.Pattern[str]] = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()
_RESIDUAL_PARITY_TOL_MWH: Final[float] = (
    1e-6  # arch01: energy-balance residual consistency tolerance
)


class QstsEngineeringValidationGuardError(ValueError):
    """Raised when #1076-B QSTS validation or HOLD_UNION rules are violated."""


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


def _canonical_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class QstsTelemetrySummary:
    """Bounded real/site QSTS telemetry & convergence summary (no per-step logs)."""

    attempted_steps: int
    converged_steps: int
    non_converged_steps: int
    gross_mwh: float
    delivered_mwh: float
    self_curtailed_mwh: float
    deemed_paid_mwh: float
    energy_balance_residual_mwh: float
    max_residual_mwh: float = 1e-3

    def __post_init__(self) -> None:
        if (
            type(self.attempted_steps) is not int
            or self.attempted_steps <= 0
            or type(self.converged_steps) is not int
            or type(self.non_converged_steps) is not int
        ):
            raise QstsEngineeringValidationGuardError(
                "attempted_steps must be > 0 and counts must be strict integers"
            )
        if (
            self.converged_steps != self.attempted_steps
            or self.non_converged_steps != 0
        ):
            raise QstsEngineeringValidationGuardError(
                "QSTS horizon must have 100% convergence (non_converged_steps == 0)"
            )
        for name, val in (
            ("gross_mwh", self.gross_mwh),
            ("delivered_mwh", self.delivered_mwh),
            ("self_curtailed_mwh", self.self_curtailed_mwh),
            ("deemed_paid_mwh", self.deemed_paid_mwh),
            ("max_residual_mwh", self.max_residual_mwh),
        ):
            if (
                isinstance(val, bool)
                or not isinstance(val, (int, float))
                or not math.isfinite(float(val))
                or float(val) < 0.0
            ):
                raise QstsEngineeringValidationGuardError(
                    f"{name} must be finite and >= 0 (got {val!r})"
                )
        if (
            isinstance(self.energy_balance_residual_mwh, bool)
            or not isinstance(self.energy_balance_residual_mwh, (int, float))
            or not math.isfinite(float(self.energy_balance_residual_mwh))
        ):
            raise QstsEngineeringValidationGuardError(
                "energy_balance_residual_mwh exceeds max_residual_mwh or is non-finite"
            )
        recomputed_residual = float(self.gross_mwh) - (
            float(self.delivered_mwh)
            + float(self.self_curtailed_mwh)
            + float(self.deemed_paid_mwh)
        )
        declared_residual = float(self.energy_balance_residual_mwh)
        max_res = float(self.max_residual_mwh)
        if (
            abs(declared_residual) > max_res
            or abs(recomputed_residual) > max_res
            or abs(declared_residual - recomputed_residual)
            > max(_RESIDUAL_PARITY_TOL_MWH, max_res)
        ):
            raise QstsEngineeringValidationGuardError(
                "energy_balance_residual_mwh exceeds max_residual_mwh or disagrees "
                f"with recomputed energy balance (declared={declared_residual}, "
                f"recomputed={recomputed_residual}, max={max_res})"
            )
        if abs(declared_residual - recomputed_residual) > _RESIDUAL_PARITY_TOL_MWH:
            raise QstsEngineeringValidationGuardError(
                "energy_balance_residual_mwh disagrees with recomputed energy balance "
                f"(declared={declared_residual}, recomputed={recomputed_residual})"
            )

    def to_dict(self) -> dict[str, Any]:
        """Return canonical dictionary of all telemetry fields for digest binding."""
        return {
            "attempted_steps": self.attempted_steps,
            "converged_steps": self.converged_steps,
            "non_converged_steps": self.non_converged_steps,
            "gross_mwh": float(self.gross_mwh),
            "delivered_mwh": float(self.delivered_mwh),
            "self_curtailed_mwh": float(self.self_curtailed_mwh),
            "deemed_paid_mwh": float(self.deemed_paid_mwh),
            "energy_balance_residual_mwh": float(self.energy_balance_residual_mwh),
            "max_residual_mwh": float(self.max_residual_mwh),
        }

    def telemetry_sha256(self) -> str:
        """Return deterministic SHA-256 over all telemetry summary fields."""
        return _canonical_sha256(self.to_dict())


@dataclass(frozen=True, slots=True)
class QstsEngineeringValidationRequest:
    """Default-off opt-in request for #1076-B engineering validation."""

    evidence_manifest_sha256: str
    code_sha: str
    model_classification: Literal[
        "utility_observed_model", "engineer_prepared_site_model"
    ]
    enabled: bool = False
    finance_wiring_enabled: bool = False
    canonical_eligible: bool = False
    engineer_reviewer_id: str = ""
    engineering_review_attested: bool = False
    owner_approved: bool = False
    evidence_record_path: str = ""
    evidence_record_locator: str = ""
    evidence_record_sha256: str = ""
    non_reliance_notice: str = (
        f"Non-reliance: {', '.join(HOLD_UNION)} active; #1076-B engineering study only."
    )

    def __post_init__(self) -> None:
        for bname, bval in (
            ("enabled", self.enabled),
            ("finance_wiring_enabled", self.finance_wiring_enabled),
            ("canonical_eligible", self.canonical_eligible),
            ("engineering_review_attested", self.engineering_review_attested),
            ("owner_approved", self.owner_approved),
        ):
            if type(bval) is not bool:
                raise QstsEngineeringValidationGuardError(
                    f"{bname} must be a strict bool"
                )
        for sname, sval in (
            ("evidence_manifest_sha256", self.evidence_manifest_sha256),
            ("code_sha", self.code_sha),
            ("engineer_reviewer_id", self.engineer_reviewer_id),
            ("evidence_record_path", self.evidence_record_path),
            ("evidence_record_locator", self.evidence_record_locator),
            ("evidence_record_sha256", self.evidence_record_sha256),
            ("non_reliance_notice", self.non_reliance_notice),
        ):
            if type(sval) is not str:
                raise QstsEngineeringValidationGuardError(f"{sname} must be a string")
        if not _HEX64_RE.fullmatch(self.evidence_manifest_sha256):
            raise QstsEngineeringValidationGuardError(
                "evidence_manifest_sha256 must be a 64-char lowercase hex SHA-256"
            )
        if not _HEX_SHA_RE.fullmatch(self.code_sha):
            raise QstsEngineeringValidationGuardError(
                "code_sha must be a 40-char or 64-char lowercase hex SHA"
            )
        if self.evidence_record_sha256 and not _HEX64_RE.fullmatch(
            self.evidence_record_sha256
        ):
            raise QstsEngineeringValidationGuardError(
                "evidence_record_sha256 must be a 64-char lowercase hex SHA-256"
            )
        if self.model_classification not in ALLOWED_MODEL_CLASSES:
            raise QstsEngineeringValidationGuardError(
                f"Unsupported model_classification: {self.model_classification!r}"
            )
        if self.finance_wiring_enabled or self.canonical_eligible:
            raise QstsEngineeringValidationGuardError(
                "#1076-B must keep finance_wiring_enabled=False and canonical_eligible=False"
            )
        if not self.non_reliance_notice.strip():
            raise QstsEngineeringValidationGuardError(
                "non_reliance_notice must be a non-empty string"
            )
        check_no_hold_withdrawal(self.non_reliance_notice, "qsts_validation_request")
        missing_tokens = [
            tok for tok in HOLD_UNION if tok not in self.non_reliance_notice
        ]
        if missing_tokens:
            raise QstsEngineeringValidationGuardError(
                f"non_reliance_notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
            )


@dataclass(frozen=True, slots=True)
class QstsValidationOwnerQuestion:
    """Structured IntendedDecision-style owner question for #1076-B."""

    question_id: str
    topic: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"

    def to_dict(self) -> dict[str, str]:
        return {
            "question_id": self.question_id,
            "topic": self.topic,
            "question_text": self.question_text,
            "intended_decision": self.intended_decision,
            "blocking_reason": self.blocking_reason,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class QstsEngineeringValidationReceipt:
    """Immutable read-only receipt from #1076-B engineering-validation guard."""

    schema_version: str
    enabled: bool
    model_classification: str
    telemetry_verified: bool
    engineering_validated: bool
    bankable: bool
    independent_r3_approved: bool
    owner_questions: tuple[QstsValidationOwnerQuestion, ...]
    hold_union: tuple[str, ...]
    receipt_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for bname, bval in (
            ("enabled", self.enabled),
            ("telemetry_verified", self.telemetry_verified),
            ("engineering_validated", self.engineering_validated),
            ("bankable", self.bankable),
            ("independent_r3_approved", self.independent_r3_approved),
        ):
            if type(bval) is not bool:
                raise QstsEngineeringValidationGuardError(
                    f"receipt.{bname} must be a strict bool"
                )
        if self.model_classification not in ALLOWED_MODEL_CLASSES:
            raise QstsEngineeringValidationGuardError(
                f"unsupported receipt.model_classification: {self.model_classification!r}"
            )
        if type(self.receipt_sha256) is not str or not _HEX64_RE.fullmatch(
            self.receipt_sha256
        ):
            raise QstsEngineeringValidationGuardError(
                "receipt_sha256 must be a 64-char lowercase hex SHA-256"
            )
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.hold_union)
        if lifted is None and self.independent_r3_approved is not False:
            lifted = "result_claims_independent_r3_approved"
        if lifted is not None:
            raise QstsEngineeringValidationGuardError(
                f"QSTS receipt lifts a HOLD or authority gate: {lifted}"
            )
        if self.telemetry_verified or self.engineering_validated:
            if (
                not self.enabled
                or not self.telemetry_verified
                or not self.bound_evidence
                or (self.engineering_validated and self.owner_questions)
            ):
                raise QstsEngineeringValidationGuardError(
                    "verified/validated QSTS receipt requires enabled=True and bound #1076 evidence"
                )
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=(EVIDENCE_KEY,),
                facts={"model_classification": self.model_classification},
            )
            if refusal is not None:
                raise QstsEngineeringValidationGuardError(
                    f"QSTS receipt carries unbound #1076 evidence: {refusal}"
                )
        elif self.bound_evidence:
            raise QstsEngineeringValidationGuardError(
                "unverified QSTS receipt must not carry bound evidence"
            )


def evaluate_qsts_engineering_validation(
    request: QstsEngineeringValidationRequest,
    telemetry: QstsTelemetrySummary | None = None,
) -> QstsEngineeringValidationReceipt:
    """Verify #1076-B real-feeder QSTS engineering validation and HOLD_UNION."""
    if not isinstance(request, QstsEngineeringValidationRequest):
        raise QstsEngineeringValidationGuardError(
            "request must be a QstsEngineeringValidationRequest instance"
        )
    check_no_hold_withdrawal(request.non_reliance_notice, "qsts_validation_request")
    if telemetry is not None and not isinstance(telemetry, QstsTelemetrySummary):
        raise QstsEngineeringValidationGuardError(
            "telemetry must be a QstsTelemetrySummary instance"
        )

    questions: list[QstsValidationOwnerQuestion] = []
    if telemetry is None:
        questions.append(
            QstsValidationOwnerQuestion(
                question_id="Q-1076-01",
                topic="qsts_telemetry",
                question_text="Submit converged real-feeder QSTS telemetry and energy-balance summary.",
                intended_decision="DEFER",
                blocking_reason="QSTS telemetry summary is missing.",
            )
        )
    if (
        not request.engineering_review_attested
        or not request.engineer_reviewer_id.strip()
    ):
        questions.append(
            QstsValidationOwnerQuestion(
                question_id="Q-1076-02",
                topic="engineering_review",
                question_text="Confirm independent engineering review of convergence, suitability, and limitations.",
                intended_decision="REVISE",
                blocking_reason="Engineering reviewer sign-off is missing or unattested.",
            )
        )
    if not request.owner_approved:
        questions.append(
            QstsValidationOwnerQuestion(
                question_id="Q-1076-03",
                topic="owner_advancement",
                question_text="Confirm owner approval to advance validated #1076-B summary to #923-B review.",
                intended_decision="CONFIRM",
                blocking_reason="Explicit owner approval is pending.",
            )
        )

    bound: tuple[BoundEvidence, ...] = ()
    if request.enabled and telemetry is not None and not questions:
        if _is_placeholder_digest(
            request.evidence_manifest_sha256
        ) or _is_placeholder_digest(request.code_sha):
            questions.append(
                QstsValidationOwnerQuestion(
                    question_id="Q-1076-04",
                    topic="independent_evidence_admission",
                    question_text=(
                        "Register authenticated #1076 QSTS manifest, telemetry digest, "
                        "and reviewer attestation in audit_evidence_admissions.yaml."
                    ),
                    intended_decision="CONFIRM",
                    blocking_reason=(
                        "QSTS evidence_manifest_sha256 or code_sha is a placeholder digest (#2679)."
                    ),
                )
            )
        else:
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=EVIDENCE_KEY,
                path=request.evidence_record_path.strip(),
                sha256=request.evidence_record_sha256.strip(),
                claims={
                    "evidence_manifest_sha256": request.evidence_manifest_sha256,
                    "code_sha": request.code_sha,
                    "model_classification": request.model_classification,
                    "engineer_reviewer_id": request.engineer_reviewer_id.strip(),
                    "locator": request.evidence_record_locator.strip() or "#1076",
                    "attempted_steps": telemetry.attempted_steps,
                    "converged_steps": telemetry.converged_steps,
                    "non_converged_steps": telemetry.non_converged_steps,
                    "telemetry_sha256": telemetry.telemetry_sha256(),
                },
            )
            if decision.evidence is not None:
                bound = (decision.evidence,)
            else:
                questions.append(
                    QstsValidationOwnerQuestion(
                        question_id="Q-1076-04",
                        topic="independent_evidence_admission",
                        question_text=(
                            "Register authenticated #1076 QSTS manifest, telemetry digest, "
                            "and reviewer attestation in audit_evidence_admissions.yaml."
                        ),
                        intended_decision="CONFIRM",
                        blocking_reason=(
                            "QSTS validation evidence is not bound to a registered record "
                            f"(#2679): {decision.reason}"
                        ),
                    )
                )

    telemetry_ok = bool(bound)
    validated = request.enabled and telemetry_ok and not questions
    payload = {
        "schema_version": "grid.qsts-engineering-validation.v1",
        "enabled": request.enabled,
        "manifest_sha256": request.evidence_manifest_sha256,
        "code_sha": request.code_sha,
        "model_classification": request.model_classification,
        "engineer_reviewer_id": request.engineer_reviewer_id.strip(),
        "engineering_review_attested": request.engineering_review_attested,
        "owner_approved": request.owner_approved,
        "evidence_record_path": request.evidence_record_path.strip(),
        "evidence_record_locator": request.evidence_record_locator.strip(),
        "evidence_record_sha256": request.evidence_record_sha256.strip(),
        "non_reliance_notice": request.non_reliance_notice,
        "telemetry": telemetry.to_dict() if telemetry is not None else None,
        "telemetry_ok": telemetry_ok,
        "validated": validated,
        "owner_questions": [q.to_dict() for q in questions],
        "hold_union": list(HOLD_UNION),
    }
    digest = _canonical_sha256(payload)

    return QstsEngineeringValidationReceipt(
        schema_version="grid.qsts-engineering-validation.v1",
        enabled=request.enabled,
        model_classification=request.model_classification,
        telemetry_verified=telemetry_ok,
        engineering_validated=validated,
        bankable=False,
        independent_r3_approved=False,
        owner_questions=tuple(questions),
        hold_union=HOLD_UNION,
        receipt_sha256=digest,
        bound_evidence=bound,
    )
