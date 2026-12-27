"""Default-off runtime CFADS and feasibility evidence-submission guard (#1991).

Part of #924. Enforces fail-closed admission around external CFADS and
feasibility qualification evidence without modifying
``analytics/pipeline_v14_enhanced.py`` or ``analytics/cfads_qualification_verify.py``.

Keeps unverified external CFADS/feasibility evidence default-off and
``bankable=False`` until verified runtime evidence is submitted and approved,
refuses quarterly CFADS / intra-year DSCR covenant representation, and surfaces
structured ``IntendedDecision``-style owner Q&A items.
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

GATE_ID: Final[str] = "#1991"
REQUIRED_CFADS_CATEGORIES: Final[tuple[str, ...]] = (
    "covenant_row_completeness",
    "effective_resource_source",
    "grid_feeder_evidence",
    "financial_reliance_clearance",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str]]] = {
    "covenant_row_completeness": (
        "Q-CFADS-01",
        "Confirm positive-service covenant row completeness across base, Monte Carlo, and P90 downside runs.",
    ),
    "effective_resource_source": (
        "Q-CFADS-02",
        "Confirm authenticated effective wind/solar resource source and mast provenance.",
    ),
    "grid_feeder_evidence": (
        "Q-CFADS-03",
        "Confirm authenticated utility grid feeder study and curtailment boundary.",
    ),
    "financial_reliance_clearance": (
        "Q-CFADS-04",
        "Confirm independent R3 acceptance and explicit reliance clearance of the active holds.",
    ),
}


class CfadsEvidenceGuardError(ValueError):
    """Raised when CFADS/feasibility evidence violates #1991 or HOLD_UNION rules."""


def _require_strict_bool(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise CfadsEvidenceGuardError(
            f"{label} must be a strict bool, got {type(value).__name__}"
        )
    return value


def _is_placeholder_digest(value: str) -> bool:
    return len(set(value)) == 1 or value == _EMPTY_SHA256


@dataclass(frozen=True, slots=True)
class CfadsEvidenceRecord:
    """Authenticated evidence pointer for one #1991 qualification category."""

    category: Literal[
        "covenant_row_completeness",
        "effective_resource_source",
        "grid_feeder_evidence",
        "financial_reliance_clearance",
    ]
    source_locator: str = ""
    evidence_sha256: str = ""
    verified: bool = False
    owner_approved: bool = False

    def __post_init__(self) -> None:
        if self.category not in REQUIRED_CFADS_CATEGORIES:
            raise CfadsEvidenceGuardError(
                f"Unsupported CFADS evidence category: {self.category!r}"
            )
        _require_strict_bool(self.verified, f"{self.category}.verified")
        _require_strict_bool(self.owner_approved, f"{self.category}.owner_approved")
        if (
            type(self.source_locator) is not str
            or type(self.evidence_sha256) is not str
        ):
            raise CfadsEvidenceGuardError(
                f"{self.category}: source_locator and evidence_sha256 must be strings"
            )
        if self.verified or self.owner_approved:
            if not self.source_locator.strip():
                raise CfadsEvidenceGuardError(
                    f"{self.category} requires non-empty source_locator when verified or approved"
                )
            if not _HEX64_RE.fullmatch(self.evidence_sha256):
                raise CfadsEvidenceGuardError(
                    f"{self.category} requires a 64-char lowercase hex evidence_sha256"
                )


@dataclass(frozen=True, slots=True)
class CfadsQualificationRequest:
    """Default-off opt-in request for #1991 CFADS/feasibility evidence submission."""

    scenario_id: str
    enabled: bool = False
    synthetic_only: bool = True
    quarterly_covenant_representation_requested: bool = False
    non_reliance_notice: str = (
        f"Non-reliance: {', '.join(HOLD_UNION)} active; synthetic CFADS screening only."
    )

    def __post_init__(self) -> None:
        if type(self.scenario_id) is not str or not self.scenario_id.strip():
            raise CfadsEvidenceGuardError("scenario_id must be a non-empty string")
        _require_strict_bool(self.enabled, "enabled")
        _require_strict_bool(self.synthetic_only, "synthetic_only")
        _require_strict_bool(
            self.quarterly_covenant_representation_requested,
            "quarterly_covenant_representation_requested",
        )
        if (
            type(self.non_reliance_notice) is not str
            or not self.non_reliance_notice.strip()
        ):
            raise CfadsEvidenceGuardError(
                "non_reliance_notice must be a non-empty string"
            )
        check_no_hold_withdrawal(
            self.non_reliance_notice, "cfads_qualification_request"
        )
        missing_holds = [
            tok for tok in HOLD_UNION if tok not in self.non_reliance_notice
        ]
        if missing_holds:
            raise CfadsEvidenceGuardError(
                "cfads_qualification_request: non_reliance_notice lacks HOLD_UNION "
                f"token(s): {', '.join(missing_holds)}"
            )
        if self.quarterly_covenant_representation_requested:
            raise CfadsEvidenceGuardError(
                "Quarterly CFADS / intra-year DSCR covenant representation is refused: "
                "no such figure may be used for covenant purposes"
            )


@dataclass(frozen=True, slots=True)
class CfadsOwnerQuestion:
    """Structured IntendedDecision-style owner question for #1991."""

    question_id: str
    category: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class CfadsEvidenceGuardReceipt:
    """Immutable read-only receipt from the #1991 CFADS evidence-submission guard."""

    schema_version: str
    scenario_id: str
    enabled: bool
    satisfied_categories: int
    all_categories_verified: bool
    bankable: bool
    independent_r3_approved: bool
    owner_questions: tuple[CfadsOwnerQuestion, ...]
    hold_union: tuple[str, ...]
    guard_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for fname, fval in (
            ("enabled", self.enabled),
            ("all_categories_verified", self.all_categories_verified),
            ("bankable", self.bankable),
            ("independent_r3_approved", self.independent_r3_approved),
        ):
            _require_strict_bool(fval, fname)
        if (
            type(self.satisfied_categories) is not int
            or self.satisfied_categories < 0
            or self.satisfied_categories > len(REQUIRED_CFADS_CATEGORIES)
        ):
            raise CfadsEvidenceGuardError("satisfied_categories must be an int in 0..4")
        if (
            type(self.guard_sha256) is not str
            or not _HEX64_RE.fullmatch(self.guard_sha256)
            or _is_placeholder_digest(self.guard_sha256)
        ):
            raise CfadsEvidenceGuardError(
                "guard_sha256 must be a non-placeholder 64-char lowercase hex SHA-256"
            )
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.hold_union)
        if lifted is not None:
            raise CfadsEvidenceGuardError(f"receipt lifts a HOLD (#2679): {lifted}")
        if self.independent_r3_approved is not False:
            raise CfadsEvidenceGuardError(
                "independent_r3_approved must remain False under active HOLD_UNION"
            )
        keys = [item.evidence_key for item in self.bound_evidence]
        if len(set(keys)) != len(keys) or len(keys) != self.satisfied_categories:
            raise CfadsEvidenceGuardError(
                "receipt counts CFADS categories that it does not carry in bound_evidence (#2679)"
            )
        if self.bound_evidence:
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts={"scenario_id": self.scenario_id},
            )
            if refusal is not None or not set(keys) <= set(REQUIRED_CFADS_CATEGORIES):
                raise CfadsEvidenceGuardError(
                    f"receipt carries unbound #1991 CFADS evidence (#2679): {refusal}"
                )
        expected_all = len(keys) == len(REQUIRED_CFADS_CATEGORIES)
        if self.all_categories_verified is not expected_all:
            raise CfadsEvidenceGuardError(
                "all_categories_verified disagrees with bound_evidence count (#2679)"
            )
        if expected_all and self.owner_questions:
            raise CfadsEvidenceGuardError(
                "all_categories_verified=True cannot carry open owner_questions"
            )
        if len(self.owner_questions) != len(REQUIRED_CFADS_CATEGORIES) - len(keys):
            raise CfadsEvidenceGuardError(
                "owner_questions count disagrees with unsatisfied CFADS categories"
            )


def evaluate_cfads_evidence_guard(
    request: CfadsQualificationRequest,
    evidence: Sequence[CfadsEvidenceRecord] = (),
    *,
    runtime_evidence_verified: bool = False,
) -> CfadsEvidenceGuardReceipt:
    """Evaluate #1991 CFADS/feasibility evidence submission and surface owner Q&A."""
    if not isinstance(request, CfadsQualificationRequest):
        raise CfadsEvidenceGuardError(
            "request must be a CfadsQualificationRequest instance"
        )
    _require_strict_bool(runtime_evidence_verified, "runtime_evidence_verified")
    check_no_hold_withdrawal(request.non_reliance_notice, "cfads_qualification_request")

    by_category: dict[str, CfadsEvidenceRecord] = {}
    for item in evidence:
        if not isinstance(item, CfadsEvidenceRecord):
            raise CfadsEvidenceGuardError(
                "evidence entries must be CfadsEvidenceRecord instances"
            )
        if item.category in by_category:
            raise CfadsEvidenceGuardError(
                f"Duplicate CFADS evidence category: {item.category!r}"
            )
        by_category[item.category] = item

    questions: list[CfadsOwnerQuestion] = []
    bound: list[BoundEvidence] = []
    satisfied = 0
    for category in REQUIRED_CFADS_CATEGORIES:
        qid, qtext = _QUESTION_TEMPLATES[category]
        record = by_category.get(category)
        if record is None:
            questions.append(
                CfadsOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="DEFER",
                    blocking_reason="CFADS/feasibility evidence record is missing.",
                )
            )
        elif not record.verified:
            questions.append(
                CfadsOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="REVISE",
                    blocking_reason="CFADS/feasibility evidence is not yet verified.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                CfadsOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="CONFIRM",
                    blocking_reason="Verified CFADS/feasibility evidence awaits owner approval.",
                )
            )
        elif request.synthetic_only or not request.enabled:
            # Declared flags in synthetic/disabled mode never count as verified (#2679).
            questions.append(
                CfadsOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="CONFIRM",
                    blocking_reason=(
                        "Synthetic or disabled CFADS screening cannot verify categories "
                        "from declared caller flags (#2679)."
                    ),
                )
            )
        elif _is_placeholder_digest(record.evidence_sha256):
            questions.append(
                CfadsOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="REVISE",
                    blocking_reason="Placeholder evidence_sha256 digest refused (#2679).",
                )
            )
        else:
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=category,
                path=record.source_locator,
                sha256=record.evidence_sha256,
                claims={
                    "category": category,
                    "scenario_id": request.scenario_id,
                },
            )
            if decision.evidence is None:
                questions.append(
                    CfadsOwnerQuestion(
                        question_id=qid,
                        category=category,
                        question_text=qtext,
                        intended_decision="CONFIRM",
                        blocking_reason=f"Admission refused (#2679): {decision.reason}",
                    )
                )
            else:
                bound.append(decision.evidence)
                satisfied += 1

    all_verified = satisfied == len(REQUIRED_CFADS_CATEGORIES) and len(bound) == len(
        REQUIRED_CFADS_CATEGORIES
    )
    if (
        request.enabled
        and not request.synthetic_only
        and not (all_verified and runtime_evidence_verified)
    ):
        raise CfadsEvidenceGuardError(
            f"Non-synthetic CFADS qualification refused: {satisfied}/4 categories "
            f"bound to registered #1991 records, runtime_evidence_verified={runtime_evidence_verified}. "
            "A declared flag is not evidence (#2679)."
        )

    bankable = False
    canonical_payload = {
        "schema_version": "cfads.evidence-guard.v1",
        "scenario_id": request.scenario_id,
        "enabled": request.enabled,
        "synthetic_only": request.synthetic_only,
        "satisfied": satisfied,
        "bankable": bankable,
        "categories": [
            {
                "category": cat,
                "locator": (
                    by_category[cat].source_locator if cat in by_category else ""
                ),
                "sha256": (
                    by_category[cat].evidence_sha256 if cat in by_category else ""
                ),
                "approved": (
                    by_category[cat].owner_approved if cat in by_category else False
                ),
            }
            for cat in REQUIRED_CFADS_CATEGORIES
        ],
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return CfadsEvidenceGuardReceipt(
        schema_version="cfads.evidence-guard.v1",
        scenario_id=request.scenario_id,
        enabled=request.enabled,
        satisfied_categories=satisfied,
        all_categories_verified=all_verified,
        bankable=bankable,
        independent_r3_approved=False,
        owner_questions=tuple(questions),
        hold_union=HOLD_UNION,
        guard_sha256=digest,
        bound_evidence=tuple(bound),
    )
