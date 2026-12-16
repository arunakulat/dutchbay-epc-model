"""Default-off runtime real-feeder AEP/QSTS engineering-validation guard (#1076).

Enforces the #1076-B engineering-validation and telemetry invariants without
modifying ``analytics/pipeline_v14_enhanced.py`` or overlapping #1075:
- keeps ``finance_wiring_enabled=False`` and ``canonical_eligible=False``;
- requires ``utility_observed_model`` or ``engineer_prepared_site_model``;
- verifies ``evidence_manifest_sha256``, ``code_sha``, convergence counts,
  finite non-negative energy buckets, and bounded energy-balance residual;
- emits structured ``IntendedDecision``-style owner questions for missing or
  unapproved engineering review/telemetry items;
- preserves ``HOLD_UNION`` (``F-5``, ``#1110``, ``v15.6.1``) and keeps
  ``bankable=False``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

ALLOWED_MODEL_CLASSES: Final[tuple[str, ...]] = (
    "utility_observed_model",
    "engineer_prepared_site_model",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_HEX_SHA_RE: Final[re.Pattern[str]] = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class QstsEngineeringValidationGuardError(ValueError):
    """Raised when #1076-B QSTS validation or HOLD_UNION rules are violated."""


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
            isinstance(self.attempted_steps, bool)
            or self.attempted_steps <= 0
            or isinstance(self.converged_steps, bool)
            or isinstance(self.non_converged_steps, bool)
        ):
            raise QstsEngineeringValidationGuardError(
                "attempted_steps must be > 0 and counts must be integers"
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
            if isinstance(val, bool) or not math.isfinite(val) or val < 0.0:
                raise QstsEngineeringValidationGuardError(
                    f"{name} must be finite and >= 0 (got {val!r})"
                )
        if (
            isinstance(self.energy_balance_residual_mwh, bool)
            or not math.isfinite(self.energy_balance_residual_mwh)
            or abs(self.energy_balance_residual_mwh) > self.max_residual_mwh
        ):
            raise QstsEngineeringValidationGuardError(
                "energy_balance_residual_mwh exceeds max_residual_mwh or is non-finite"
            )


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
    non_reliance_notice: str = (
        "Non-reliance: F-5, #1110, v15.6.1 active; #1076-B engineering study only."
    )

    def __post_init__(self) -> None:
        if not _HEX64_RE.fullmatch(self.evidence_manifest_sha256):
            raise QstsEngineeringValidationGuardError(
                "evidence_manifest_sha256 must be a 64-char lowercase hex SHA-256"
            )
        if not _HEX_SHA_RE.fullmatch(self.code_sha):
            raise QstsEngineeringValidationGuardError(
                "code_sha must be a 40-char or 64-char lowercase hex SHA"
            )
        if self.model_classification not in ALLOWED_MODEL_CLASSES:
            raise QstsEngineeringValidationGuardError(
                f"Unsupported model_classification: {self.model_classification!r}"
            )
        if self.finance_wiring_enabled or self.canonical_eligible:
            raise QstsEngineeringValidationGuardError(
                "#1076-B must keep finance_wiring_enabled=False and canonical_eligible=False"
            )
        check_no_hold_withdrawal(self.non_reliance_notice, "qsts_validation_request")


@dataclass(frozen=True, slots=True)
class QstsValidationOwnerQuestion:
    """Structured IntendedDecision-style owner question for #1076-B."""

    question_id: str
    topic: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"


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

    telemetry_ok = telemetry is not None
    validated = request.enabled and telemetry_ok and not questions
    payload = {
        "schema_version": "grid.qsts-engineering-validation.v1",
        "enabled": request.enabled,
        "manifest_sha256": request.evidence_manifest_sha256,
        "code_sha": request.code_sha,
        "model_classification": request.model_classification,
        "telemetry_ok": telemetry_ok,
        "validated": validated,
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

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
    )
