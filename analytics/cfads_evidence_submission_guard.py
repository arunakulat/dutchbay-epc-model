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

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

REQUIRED_CFADS_CATEGORIES: Final[tuple[str, ...]] = (
    "covenant_row_completeness",
    "effective_resource_source",
    "grid_feeder_evidence",
    "financial_reliance_clearance",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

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
        if not isinstance(self.scenario_id, str) or not self.scenario_id.strip():
            raise CfadsEvidenceGuardError("scenario_id must be a non-empty string")
        check_no_hold_withdrawal(
            self.non_reliance_notice, "cfads_qualification_request"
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
        else:
            satisfied += 1

    all_verified = satisfied == len(REQUIRED_CFADS_CATEGORIES)
    # The flags are what a caller declares, so they admit nothing (#2679). Evidence is
    # matched to its files in analytics/feasibility_inputs.py, which qualifies nothing.
    if request.enabled and not request.synthetic_only:
        raise CfadsEvidenceGuardError(
            f"Non-synthetic CFADS qualification refused: {satisfied}/4 categories "
            f"declared verified, runtime_evidence_verified={runtime_evidence_verified}. "
            "A declared flag is not evidence."
        )

    bankable = False
    canonical_payload = {
        "schema_version": "cfads.evidence-guard.v1",
        "scenario_id": request.scenario_id,
        "enabled": request.enabled,
        "satisfied": satisfied,
        "bankable": bankable,
        "categories": [
            {
                "category": cat,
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
    )
