"""Default-off runtime P02 111-finding adjudication and evidence guard (#1161).

Part of #1110. Enforces the #1161 P02 adjudication invariants without modifying
``analytics/pipeline_v14_enhanced.py``:
- accounts for every finding ID in the committed register exactly once (zero missing, unknown
  or duplicate);
- requires independent reviewer identity (``reviewer_id != implementer_id``) and
  explicit ``independence_attested=True``;
- counts a finding as closed only when a registered independent result states these exact rows
  (:mod:`analytics.audit_evidence_admission`, #2679);
- preserves evidence-period separation (``audited_commit``, ``refuter``,
  ``current_main``) and keeps ``P2-F5-02`` as ``blocked_external``;
- emits structured ``IntendedDecision``-style owner questions for blocked,
  not-reassessed, review-pending, or unapproved findings;
- preserves ``HOLD_UNION`` (``#1110``, ``v15.6.1``) and keeps
  ``bankable=False`` and ``release_authorized=False``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from analytics.audit_evidence_admission import (
    BoundEvidence,
    EvidenceDecision,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID: Final[str] = "#1161"
EVIDENCE_KEY: Final[str] = "independent_adjudication_result"
FINDINGS_REGISTER_PATH: Path = (
    Path(__file__).resolve().parents[1]
    / "docs/audit/2026-08-controlled-successor/registers/findings_register.v2.json"
)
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

    def to_dict(self) -> dict[str, str | bool]:
        """Return the row as the independent result and the receipt digest cover it."""
        return {
            "finding_id": self.finding_id,
            "evidence_period": self.evidence_period,
            "status": self.status,
            "source_sha256": self.source_sha256,
            "owner_approved": self.owner_approved,
        }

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
    """Default-off opt-in request for #1161 P02 independent adjudication.

    ``result_path``, ``result_locator`` and ``result_sha256`` name the additive independent
    result that #1161 requires. No finding counts as closed without it.
    """

    implementer_id: str
    reviewer_id: str
    sandbox_commit_sha: str
    independence_attested: bool = False
    enabled: bool = False
    runtime_evidence_verified: bool = False
    result_path: str = ""
    result_locator: str = ""
    result_sha256: str = ""
    non_reliance_notice: str = (
        f"Non-reliance: {', '.join(HOLD_UNION)} active; P02 adjudication guard only."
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
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a receipt that counts closures its evidence does not state (#2679).

        The full admission check runs again here, so a relabelled or hand-built receipt cannot
        report a closed finding, and none can lift a HOLD or authorize a release.
        """
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.hold_union)
        if lifted is None and self.release_authorized is not False:
            lifted = "result_authorizes_release"
        if lifted is not None:
            raise P02AdjudicationGuardError(f"receipt lifts a HOLD: {lifted}")
        if type(self.enabled) is not bool or type(self.adjudication_complete) is not (
            bool
        ):
            raise P02AdjudicationGuardError("receipt flags must be booleans")
        counted = (
            self.closed_verified_count
            + self.blocked_external_count
            + self.not_reassessed_count
            + self.review_pending_count
        )
        if self.enabled and counted != self.total_findings:
            raise P02AdjudicationGuardError("receipt counts do not add up to its total")
        if not self.enabled and (counted or self.bound_evidence):
            raise P02AdjudicationGuardError("a disabled receipt cannot count findings")
        if not self.enabled:
            if self.adjudication_complete:
                raise P02AdjudicationGuardError(
                    "a disabled receipt cannot claim completion"
                )
            return  # nothing to compare, so no register is needed
        population, register_sha256 = load_finding_population()
        asked = {question.finding_id for question in self.owner_questions}
        if (
            self.total_findings != len(population)
            or self.blocked_external_count < 1
            or not asked <= population
            or BLOCKED_FINDING_ID not in asked
            or len(asked) < counted - self.closed_verified_count
        ):
            raise P02AdjudicationGuardError(
                "receipt leaves out findings that the committed register holds open"
            )
        if self.adjudication_complete and (
            not self.bound_evidence or self.owner_questions
        ):
            raise P02AdjudicationGuardError(
                "receipt claims completion with open questions or without a result"
            )
        if not self.bound_evidence and not self.closed_verified_count:
            return
        refusal = refuse_unbound(
            self.bound_evidence,
            gate=GATE_ID,
            evidence_keys=(EVIDENCE_KEY,),
            facts={
                "closed_verified_count": self.closed_verified_count,
                "findings_register_sha256": register_sha256,
            },
        )
        if refusal is None:
            claims = dict(self.bound_evidence[0].claims)
            reviewer, implementer = (
                claims.get("reviewer_id"),
                claims.get("implementer_id"),
            )
            if not reviewer or not implementer or reviewer == implementer:
                refusal = "reviewer_not_independent_of_implementer"
        if refusal is not None:
            raise P02AdjudicationGuardError(
                f"receipt counts closures that no registered result states: {refusal}"
            )


def _canonical_sha256(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def load_finding_population() -> tuple[frozenset[str], str]:
    """Return the committed register's finding IDs and the SHA-256 of its bytes.

    Raises:
        P02AdjudicationGuardError: If the register is absent, malformed, has duplicate IDs or
            lacks the externally blocked finding.
    """
    try:
        if FINDINGS_REGISTER_PATH.is_symlink():
            raise OSError("findings register must not be a symlink")
        data = FINDINGS_REGISTER_PATH.read_bytes()
        parsed = json.loads(data)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("findings"), list):
            raise TypeError("findings must be a JSON list")
        ids: list[str] = []
        for row in parsed["findings"]:
            if not isinstance(row, dict):
                raise TypeError("finding row must be a JSON object")
            fid = row["finding_id"]
            if not isinstance(fid, str) or not fid.strip():
                raise ValueError("finding_id must be a non-empty string")
            ids.append(fid)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise P02AdjudicationGuardError(
            f"P02 findings register is missing or malformed: {FINDINGS_REGISTER_PATH.name}"
        ) from exc
    population = frozenset(ids)
    if len(population) != len(ids) or BLOCKED_FINDING_ID not in population:
        raise P02AdjudicationGuardError(
            f"P02 findings register must list unique IDs, including {BLOCKED_FINDING_ID}"
        )
    return population, hashlib.sha256(data).hexdigest()


def adjudications_sha256(findings: Sequence[P02FindingAdjudication]) -> str:
    """Return the digest that an independent result must state for these rows."""
    ordered = sorted(findings, key=lambda row: row.finding_id)
    return _canonical_sha256([row.to_dict() for row in ordered])


def _check_result(
    request: P02AdjudicationRequest,
    findings: Sequence[P02FindingAdjudication],
    register_sha256: str,
) -> EvidenceDecision:
    """Check the independent result against this request and these exact rows."""
    return check_evidence_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        path=request.result_path,
        sha256=request.result_sha256,
        claims={
            "implementer_id": request.implementer_id,
            "reviewer_id": request.reviewer_id,
            "sandbox_commit_sha": request.sandbox_commit_sha,
            "locator": request.result_locator,
            "findings_register_sha256": register_sha256,
            "adjudications_sha256": adjudications_sha256(findings),
            "closed_verified_count": sum(
                row.status == "closed_verified" for row in findings
            ),
        },
    )


def evaluate_p02_adjudication_guard(
    request: P02AdjudicationRequest,
    findings: Sequence[P02FindingAdjudication] = (),
) -> P02AdjudicationReceipt:
    """Verify the P02 population, independence and HOLD_UNION.

    The findings must be exactly the IDs in the committed findings register. A row that declares
    ``closed_verified`` counts as closed only when the request names a registered independent
    result that states this exact set of rows. Otherwise it counts as ``review_pending``.
    """
    if not isinstance(request, P02AdjudicationRequest):
        raise P02AdjudicationGuardError(
            "request must be a P02AdjudicationRequest instance"
        )
    check_no_hold_withdrawal(request.non_reliance_notice, "p02_adjudication_request")

    if not request.enabled:
        digest = hashlib.sha256(
            json.dumps(
                {
                    "schema_version": "audit.p02-adjudication-guard.v2",
                    "enabled": False,
                    "hold_union": list(HOLD_UNION),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return P02AdjudicationReceipt(
            schema_version="audit.p02-adjudication-guard.v2",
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

    population, register_sha256 = load_finding_population()
    unknown = sorted(seen - population)
    missing = sorted(population - seen)
    if unknown or missing:
        raise P02AdjudicationGuardError(
            f"P02 adjudication requires exactly the {len(population)} registered findings: "
            f"{len(unknown)} unknown {unknown[:5]}, {len(missing)} missing {missing[:5]}"
        )

    closures = any(row.status == "closed_verified" for row in findings)
    decision = _check_result(request, findings, register_sha256) if closures else None
    result = decision.evidence if decision is not None else None
    effective = {
        row.finding_id: (
            "review_pending"
            if row.status == "closed_verified" and result is None
            else row.status
        )
        for row in findings
    }
    counts: Counter[str] = Counter(effective.values())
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
        elif effective[row.finding_id] == "review_pending" or not row.owner_approved:
            q_idx += 1
            blocking_reason = "Finding awaits independent review or owner approval."
            if (
                row.status == "closed_verified"
                and decision is not None
                and result is None
            ):
                blocking_reason = (
                    "Closure is not bound to a registered independent result: "
                    f"{decision.reason}"
                )
            questions.append(
                P02OwnerQuestion(
                    question_id=f"Q-P02-{q_idx:03d}",
                    finding_id=row.finding_id,
                    question_text=f"Confirm independent review and owner acceptance for {row.finding_id}.",
                    intended_decision="CONFIRM",
                    blocking_reason=blocking_reason,
                )
            )

    adjudication_complete = request.runtime_evidence_verified and not questions
    payload = {
        "schema_version": "audit.p02-adjudication-guard.v2",
        "implementer_id": request.implementer_id,
        "reviewer_id": request.reviewer_id,
        "sandbox_commit_sha": request.sandbox_commit_sha,
        "counts": {k: counts[k] for k in VALID_FINDING_STATUSES},
        "findings_register_sha256": register_sha256,
        "adjudications_sha256": adjudications_sha256(findings),
        "result_sha256": result.sha256 if result is not None else None,
        "hold_union": list(HOLD_UNION),
    }
    digest = _canonical_sha256(payload)

    return P02AdjudicationReceipt(
        schema_version="audit.p02-adjudication-guard.v2",
        enabled=True,
        total_findings=len(population),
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
        bound_evidence=(result,) if result is not None else (),
    )
