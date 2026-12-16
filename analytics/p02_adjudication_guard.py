"""Default-off runtime P02 111-finding adjudication and evidence guard (#1161).

Part of #1110. Enforces the #1161 P02 adjudication invariants without modifying
``analytics/pipeline_v14_enhanced.py``:
- accounts for all 111 finding IDs exactly once (zero missing/duplicate);
- requires independent reviewer identity (``reviewer_id != implementer_id``) and
  explicit ``independence_attested=True``;
- preserves evidence-period separation (``audited_commit``, ``refuter``,
  ``current_main``) and keeps ``P2-F5-02`` as ``blocked_external``;
- emits structured ``IntendedDecision``-style owner questions for blocked,
  not-reassessed, review-pending, or unapproved findings;
- preserves ``HOLD_UNION`` (``F-5``, ``#1110``, ``v15.6.1``) and keeps
  ``bankable=False`` and ``release_authorized=False``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

EXPECTED_FINDING_COUNT: Final[int] = 111
BLOCKED_FINDING_ID: Final[str] = "P2-F5-02"
VALID_EVIDENCE_PERIODS: Final[tuple[str, ...]] = (
    "audited_commit",
    "refuter",
    "current_main",
)
VALID_FINDING_STATUSES: Final[tuple[str, ...]] = (
    "closed_verified",
    "blocked_external",
    "not_reassessed",
    "review_pending",
)
_HEX_SHA_RE: Final[re.Pattern[str]] = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")


class P02AdjudicationGuardError(ValueError):
    """Raised when P02 adjudication inputs violate #1161 or HOLD_UNION rules."""


@dataclass(frozen=True, slots=True)
class P02FindingAdjudication:
    """Single-finding adjudication record across explicit evidence periods."""

    finding_id: str
    evidence_period: Literal["audited_commit", "refuter", "current_main"]
    status: Literal[
        "closed_verified", "blocked_external", "not_reassessed", "review_pending"
    ]
    source_sha256: str = ""
    owner_approved: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.finding_id, str) or not self.finding_id.strip():
            raise P02AdjudicationGuardError("finding_id must be a non-empty string")
        if self.evidence_period not in VALID_EVIDENCE_PERIODS:
            raise P02AdjudicationGuardError(
                f"Unsupported evidence_period: {self.evidence_period!r}"
            )
        if self.status not in VALID_FINDING_STATUSES:
            raise P02AdjudicationGuardError(f"Unsupported status: {self.status!r}")
        if self.finding_id == BLOCKED_FINDING_ID and self.status != "blocked_external":
            raise P02AdjudicationGuardError(
                f"{BLOCKED_FINDING_ID} must remain 'blocked_external'"
            )
        if self.status == "closed_verified" and not _HEX64_RE.fullmatch(
            self.source_sha256
        ):
            raise P02AdjudicationGuardError(
                f"{self.finding_id} requires a 64-char lowercase hex source_sha256 when closed_verified"
            )


@dataclass(frozen=True, slots=True)
class P02AdjudicationRequest:
    """Default-off opt-in request for #1161 P02 independent adjudication."""

    implementer_id: str
    reviewer_id: str
    sandbox_commit_sha: str
    independence_attested: bool = False
    enabled: bool = False
    runtime_evidence_verified: bool = False
    non_reliance_notice: str = (
        "Non-reliance: F-5, #1110, v15.6.1 active; P02 adjudication guard only."
    )

    def __post_init__(self) -> None:
        if not isinstance(self.implementer_id, str) or not self.implementer_id.strip():
            raise P02AdjudicationGuardError("implementer_id must be a non-empty string")
        if not isinstance(self.reviewer_id, str) or not self.reviewer_id.strip():
            raise P02AdjudicationGuardError("reviewer_id must be a non-empty string")
        if self.reviewer_id.strip() == self.implementer_id.strip():
            raise P02AdjudicationGuardError(
                "reviewer_id must be distinct from implementer_id"
            )
        if not _HEX_SHA_RE.fullmatch(self.sandbox_commit_sha):
            raise P02AdjudicationGuardError(
                "sandbox_commit_sha must be a 40-char or 64-char lowercase hex SHA"
            )
        check_no_hold_withdrawal(self.non_reliance_notice, "p02_adjudication_request")


@dataclass(frozen=True, slots=True)
class P02OwnerQuestion:
    """Structured IntendedDecision-style owner question for #1161."""

    question_id: str
    finding_id: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class P02AdjudicationReceipt:
    """Immutable read-only receipt from the P02 111-finding adjudication guard."""

    schema_version: str
    enabled: bool
    total_findings: int
    closed_verified_count: int
    blocked_external_count: int
    not_reassessed_count: int
    review_pending_count: int
    adjudication_complete: bool
    bankable: bool
    release_authorized: bool
    owner_questions: tuple[P02OwnerQuestion, ...]
    hold_union: tuple[str, ...]
    receipt_sha256: str


def evaluate_p02_adjudication_guard(
    request: P02AdjudicationRequest,
    findings: Sequence[P02FindingAdjudication] = (),
) -> P02AdjudicationReceipt:
    """Verify P02 111-finding population exactness, independence, and HOLD_UNION."""
    if not isinstance(request, P02AdjudicationRequest):
        raise P02AdjudicationGuardError(
            "request must be a P02AdjudicationRequest instance"
        )
    check_no_hold_withdrawal(request.non_reliance_notice, "p02_adjudication_request")

    if not request.enabled:
        digest = hashlib.sha256(
            json.dumps(
                {
                    "schema_version": "audit.p02-adjudication-guard.v1",
                    "enabled": False,
                    "hold_union": list(HOLD_UNION),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return P02AdjudicationReceipt(
            schema_version="audit.p02-adjudication-guard.v1",
            enabled=False,
            total_findings=len(findings),
            closed_verified_count=0,
            blocked_external_count=0,
            not_reassessed_count=0,
            review_pending_count=0,
            adjudication_complete=False,
            bankable=False,
            release_authorized=False,
            owner_questions=(),
            hold_union=HOLD_UNION,
            receipt_sha256=digest,
        )

    if not request.independence_attested:
        raise P02AdjudicationGuardError(
            "enabled P02 adjudication requires independence_attested=True"
        )

    seen: set[str] = set()
    for row in findings:
        if not isinstance(row, P02FindingAdjudication):
            raise P02AdjudicationGuardError(
                "findings entries must be P02FindingAdjudication instances"
            )
        if row.finding_id in seen:
            raise P02AdjudicationGuardError(
                f"Duplicate finding_id in findings: {row.finding_id!r}"
            )
        seen.add(row.finding_id)

    if len(findings) != EXPECTED_FINDING_COUNT:
        raise P02AdjudicationGuardError(
            f"P02 adjudication requires exactly {EXPECTED_FINDING_COUNT} unique findings "
            f"(got {len(findings)})"
        )
    if BLOCKED_FINDING_ID not in seen:
        raise P02AdjudicationGuardError(
            f"P02 adjudication must include {BLOCKED_FINDING_ID} as blocked_external"
        )

    counts: Counter[str] = Counter(row.status for row in findings)
    questions: list[P02OwnerQuestion] = []
    q_idx = 0
    for row in findings:
        if row.status == "blocked_external":
            q_idx += 1
            questions.append(
                P02OwnerQuestion(
                    question_id=f"Q-P02-{q_idx:03d}",
                    finding_id=row.finding_id,
                    question_text=f"Confirm external-evidence hold retention for {row.finding_id}.",
                    intended_decision="DEFER",
                    blocking_reason="Finding remains separately external-evidence-blocked.",
                )
            )
        elif row.status == "not_reassessed":
            q_idx += 1
            questions.append(
                P02OwnerQuestion(
                    question_id=f"Q-P02-{q_idx:03d}",
                    finding_id=row.finding_id,
                    question_text=f"Confirm disposition or reassessment scope for {row.finding_id}.",
                    intended_decision="REVISE",
                    blocking_reason="Finding has not been reassessed.",
                )
            )
        elif row.status == "review_pending" or not row.owner_approved:
            q_idx += 1
            questions.append(
                P02OwnerQuestion(
                    question_id=f"Q-P02-{q_idx:03d}",
                    finding_id=row.finding_id,
                    question_text=f"Confirm independent review and owner acceptance for {row.finding_id}.",
                    intended_decision="CONFIRM",
                    blocking_reason="Finding awaits independent review or owner approval.",
                )
            )

    adjudication_complete = request.runtime_evidence_verified and not questions
    payload = {
        "schema_version": "audit.p02-adjudication-guard.v1",
        "implementer_id": request.implementer_id,
        "reviewer_id": request.reviewer_id,
        "sandbox_commit_sha": request.sandbox_commit_sha,
        "counts": {k: counts[k] for k in VALID_FINDING_STATUSES},
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return P02AdjudicationReceipt(
        schema_version="audit.p02-adjudication-guard.v1",
        enabled=True,
        total_findings=EXPECTED_FINDING_COUNT,
        closed_verified_count=counts["closed_verified"],
        blocked_external_count=counts["blocked_external"],
        not_reassessed_count=counts["not_reassessed"],
        review_pending_count=counts["review_pending"],
        adjudication_complete=adjudication_complete,
        bankable=False,
        release_authorized=False,
        owner_questions=tuple(questions),
        hold_union=HOLD_UNION,
        receipt_sha256=digest,
    )
