"""Default-off runtime P01 additive hash-bound completion decision guard (#1160).

Collects candidate P01 completion inputs (clean-room recovery execution hash,
manifest-attestation hash, reviewed repository commit SHA, independent reviewer
identity/statement/timestamp/scope, immutable-input & population flags) and
authenticated runtime evidence references (``path``, ``locator``, ``sha256``),
emits structured ``IntendedDecision``-style owner questions (``Q-P01-01``..
``Q-P01-04``), and enforces ``bankable=False`` + ``HOLD_UNION``
(``check_no_hold_withdrawal``) until authenticated runtime evidence is
submitted.

Verification proves additive P01 gate enforcement ONLY; it never modifies the
v1 plan or candidate self-check, lifts active HOLDs (HOLD-79-80, HOLD-1110,
TEST-02), or authorizes issue closure or circulation.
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
    EvidenceDecision,
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "TEST-02",
)
REQUIRED_P01_EVIDENCE_KEYS: Final[tuple[str, ...]] = (
    "p01_clean_room_recovery_execution",
    "p01_manifest_attestation",
    "p01_independent_reviewer_attestation",
    "p01_immutable_inputs_and_population",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_HEX40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str, str]]] = {
    "p01_clean_room_recovery_execution": (
        "Q-P01-01",
        "Confirm authenticated P01 independent clean-room recovery execution result hash.",
        "Independent P01 Execution Reviewer",
    ),
    "p01_manifest_attestation": (
        "Q-P01-02",
        "Confirm authenticated P01 independent evidence-integrity and manifest-attestation hash.",
        "Independent Assurance Reviewer",
    ),
    "p01_independent_reviewer_attestation": (
        "Q-P01-03",
        "Confirm reviewer identity, independence/conflict statement, timestamp, and review scope.",
        "Independent Domain & Assurance Reviewers",
    ),
    "p01_immutable_inputs_and_population": (
        "Q-P01-04",
        "Confirm exact programme-gate population and immutable-input identities are resolved.",
        "Project Owner / Programme Steward",
    ),
}


GATE_ID: Final[str] = "#1160"


class P01CompletionGuardError(ValueError):
    """Raised when P01 additive completion inputs violate gate invariants."""


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if not notice.strip():
        raise P01CompletionGuardError(
            f"{surface}: non-reliance notice must be non-empty"
        )
    check_no_hold_withdrawal(notice, surface)
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise P01CompletionGuardError(
            f"{surface}: notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
        )


@dataclass(frozen=True, slots=True)
class P01CompletionCandidate:
    """Default-off candidate P01 additive hash-bound completion decision."""

    enabled: bool = False
    clean_room_recovery_sha256: str = ""
    manifest_attestation_sha256: str = ""
    reviewed_commit_sha: str = ""
    reviewer_identity: str = ""
    independence_statement: str = ""
    decision_timestamp: str = ""
    review_scope: str = ""
    immutable_inputs_resolved: bool = False
    population_complete: bool = False
    notice: str = F5_NON_RELIANCE_NOTICE

    def __post_init__(self) -> None:
        for flag_name, flag_val in (
            ("enabled", self.enabled),
            ("immutable_inputs_resolved", self.immutable_inputs_resolved),
            ("population_complete", self.population_complete),
        ):
            if not isinstance(flag_val, bool):
                raise P01CompletionGuardError(f"{flag_name} must be a bool")

        if self.clean_room_recovery_sha256 and not _HEX64_RE.fullmatch(
            self.clean_room_recovery_sha256
        ):
            raise P01CompletionGuardError(
                "clean_room_recovery_sha256 must be 64-char lowercase hex"
            )
        if self.manifest_attestation_sha256 and not _HEX64_RE.fullmatch(
            self.manifest_attestation_sha256
        ):
            raise P01CompletionGuardError(
                "manifest_attestation_sha256 must be 64-char lowercase hex"
            )
        if self.reviewed_commit_sha and not _HEX40_RE.fullmatch(
            self.reviewed_commit_sha
        ):
            raise P01CompletionGuardError(
                "reviewed_commit_sha must be 40-char lowercase hex"
            )

        if self.enabled:
            if not self.clean_room_recovery_sha256:
                raise P01CompletionGuardError(
                    "clean_room_recovery_sha256 is required when enabled=True"
                )
            if not self.manifest_attestation_sha256:
                raise P01CompletionGuardError(
                    "manifest_attestation_sha256 is required when enabled=True"
                )
            if not self.reviewed_commit_sha:
                raise P01CompletionGuardError(
                    "reviewed_commit_sha is required when enabled=True"
                )
            for field_name, value in (
                ("reviewer_identity", self.reviewer_identity),
                ("independence_statement", self.independence_statement),
                ("decision_timestamp", self.decision_timestamp),
                ("review_scope", self.review_scope),
            ):
                if not value.strip():
                    raise P01CompletionGuardError(
                        f"{field_name} is required when enabled=True"
                    )
            if not self.immutable_inputs_resolved:
                raise P01CompletionGuardError(
                    "immutable_inputs_resolved must be True when enabled=True"
                )
            if not self.population_complete:
                raise P01CompletionGuardError(
                    "population_complete must be True when enabled=True"
                )

        if self.independence_statement.strip():
            check_no_hold_withdrawal(
                self.independence_statement, "p01_candidate.independence_statement"
            )
        _validate_notice_with_holds(self.notice, "p01_candidate.notice")


@dataclass(frozen=True, slots=True)
class P01EvidenceRef:
    """Authenticated evidence reference for one mandatory P01 gate item."""

    evidence_key: Literal[
        "p01_clean_room_recovery_execution",
        "p01_manifest_attestation",
        "p01_independent_reviewer_attestation",
        "p01_immutable_inputs_and_population",
    ]
    evidenced: bool
    path: str = ""
    locator: str = ""
    sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.evidence_key not in REQUIRED_P01_EVIDENCE_KEYS:
            raise P01CompletionGuardError(
                f"Unsupported evidence_key: {self.evidence_key!r}"
            )
        if not isinstance(self.evidenced, bool) or not isinstance(
            self.owner_approved, bool
        ):
            raise P01CompletionGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if self.evidenced or self.owner_approved:
            if not self.path.strip():
                raise P01CompletionGuardError(
                    f"{self.evidence_key} requires a non-empty path when evidenced or approved"
                )
            if not self.locator.strip():
                raise P01CompletionGuardError(
                    f"{self.evidence_key} requires a non-empty locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.sha256):
                raise P01CompletionGuardError(
                    f"{self.evidence_key} requires a 64-char lowercase hex sha256"
                )
        if self.note.strip():
            check_no_hold_withdrawal(self.note, f"p01_evidence:{self.evidence_key}")


@dataclass(frozen=True, slots=True)
class P01OwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    decision_id: str
    evidence_key: str
    decision_question: str
    decision_owner_role: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class P01CompletionReceipt:
    """Immutable read-only receipt from the #1160 P01 completion guard."""

    schema_version: str
    p01_status: Literal["pending", "complete"]
    evidence_count_satisfied: int
    all_evidence_verified: bool
    bankable: bool
    hold_retained: bool
    owner_questions: tuple[P01OwnerQuestion, ...]
    preserved_hold_union: tuple[str, ...]
    preserved_hold_gates: tuple[str, ...]
    non_reliance_notice: str
    guard_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a receipt that counts evidence it does not carry (#2679).

        The full admission check runs again here, so a relabelled or hand-built receipt cannot
        lower the readiness summary's open-gate count, and none can lift a HOLD.
        """
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.preserved_hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is None and (
            self.preserved_hold_gates != MANDATORY_HOLD_GATES
            or self.hold_retained is not True
        ):
            lifted = "result_changes_hold_gates"
        if lifted is not None:
            raise P01CompletionGuardError(f"receipt lifts a HOLD: {lifted}")
        required = len(REQUIRED_P01_EVIDENCE_KEYS)
        keys = [item.evidence_key for item in self.bound_evidence]
        if len(set(keys)) != len(keys) or len(keys) != self.evidence_count_satisfied:
            raise P01CompletionGuardError(
                "receipt counts P01 evidence that it does not carry"
            )
        if self.bound_evidence:
            commit = dict(self.bound_evidence[0].claims).get("reviewed_commit_sha", "")
            facts = {"reviewed_commit_sha": commit}
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts=facts,
            )
            if refusal is not None or not set(keys) <= set(REQUIRED_P01_EVIDENCE_KEYS):
                raise P01CompletionGuardError(
                    f"receipt carries unbound P01 evidence: {refusal}"
                )
        asked = [
            (item.decision_id, item.decision_question, item.decision_owner_role)
            for item in self.owner_questions
        ]
        still_open = [
            _QUESTION_TEMPLATES[key]
            for key in REQUIRED_P01_EVIDENCE_KEYS
            if key not in keys
        ]
        if (
            self.all_evidence_verified is not (len(keys) == required)
            or self.p01_status not in ("pending", "complete")
            or (self.p01_status == "complete" and not self.all_evidence_verified)
            or asked != still_open
        ):
            raise P01CompletionGuardError(
                "receipt status disagrees with the P01 evidence it counts"
            )


def _check_evidence(
    candidate: P01CompletionCandidate, record: P01EvidenceRef
) -> EvidenceDecision:
    """Check one reference against its registered record and the candidate's own facts."""
    claims: dict[str, str | int] = {
        "locator": record.locator,
        "reviewed_commit_sha": candidate.reviewed_commit_sha,
    }
    if record.evidence_key == "p01_clean_room_recovery_execution":
        claims["clean_room_recovery_sha256"] = candidate.clean_room_recovery_sha256
    elif record.evidence_key == "p01_manifest_attestation":
        claims["manifest_attestation_sha256"] = candidate.manifest_attestation_sha256
    elif record.evidence_key == "p01_independent_reviewer_attestation":
        claims.update(
            reviewer_identity=candidate.reviewer_identity,
            independence_statement=candidate.independence_statement,
            decision_timestamp=candidate.decision_timestamp,
            review_scope=candidate.review_scope,
        )
    else:
        claims.update(
            immutable_inputs_resolved=candidate.immutable_inputs_resolved,
            population_complete=candidate.population_complete,
        )
    return check_evidence_record(
        gate=GATE_ID,
        evidence_key=record.evidence_key,
        path=record.path,
        sha256=record.sha256,
        claims=claims,
    )


def evaluate_p01_completion_guard(
    candidate: P01CompletionCandidate,
    evidence_refs: Sequence[P01EvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> P01CompletionReceipt:
    """Verify #1160 P01 additive hash-bound completion decision and emit questions.

    Args:
        candidate: Default-off ``P01CompletionCandidate`` inputs.
        evidence_refs: Optional sequence of authenticated ``P01EvidenceRef``.
        require_authenticated_evidence: When ``True`` (default), refuses
            ``candidate.enabled=True`` unless all 4 P01 evidence items are
            evidenced, owner-approved and bound to a registered record that
            states the candidate's own facts (#2679).
        claim_bankable: Must remain ``False`` while ``HOLD_UNION`` is active;
            passing ``True`` fails closed.
    """
    if not isinstance(candidate, P01CompletionCandidate):
        raise P01CompletionGuardError(
            "candidate must be a P01CompletionCandidate instance"
        )
    if claim_bankable:
        raise P01CompletionGuardError(
            "Cannot claim bankable=True while HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) is active"
        )

    by_key: dict[str, P01EvidenceRef] = {}
    for item in evidence_refs:
        if not isinstance(item, P01EvidenceRef):
            raise P01CompletionGuardError(
                "evidence_refs entries must be P01EvidenceRef instances"
            )
        if item.evidence_key in by_key:
            raise P01CompletionGuardError(
                f"Duplicate evidence_key in evidence_refs: {item.evidence_key!r}"
            )
        by_key[item.evidence_key] = item

    questions: list[P01OwnerQuestion] = []
    bound: list[BoundEvidence] = []
    for key in REQUIRED_P01_EVIDENCE_KEYS:
        qid, qtext, owner_role = _QUESTION_TEMPLATES[key]
        record = by_key.get(key)
        if record is None:
            questions.append(
                P01OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Authenticated P01 evidence reference is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                P01OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="P01 gate item is not backed by evidenced source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                P01OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="P01 gate evidence awaits explicit owner approval.",
                )
            )
        else:
            decision = _check_evidence(candidate, record)
            if decision.evidence is not None:
                bound.append(decision.evidence)
                continue
            questions.append(
                P01OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason=(
                        "P01 evidence is not bound to a registered record: "
                        f"{decision.reason}"
                    ),
                )
            )

    satisfied = len(bound)
    all_verified = satisfied == len(REQUIRED_P01_EVIDENCE_KEYS)
    if not all_verified and require_authenticated_evidence and candidate.enabled:
        raise P01CompletionGuardError(
            f"P01 completion activation refused: only {satisfied}/4 evidence items verified "
            f"({len(questions)} open owner questions)"
        )

    _validate_notice_with_holds(
        candidate.notice, "p01_completion_receipt.non_reliance_notice"
    )

    p01_status: Literal["pending", "complete"] = (
        "complete" if (all_verified and candidate.enabled) else "pending"
    )
    canonical_payload = {
        "schema_version": "p01.completion_guard.v1",
        "enabled": candidate.enabled,
        "p01_status": p01_status,
        "clean_room_recovery_sha256": candidate.clean_room_recovery_sha256,
        "manifest_attestation_sha256": candidate.manifest_attestation_sha256,
        "reviewed_commit_sha": candidate.reviewed_commit_sha,
        "satisfied": satisfied,
        "all_verified": all_verified,
        "bankable": False,
        "hold_retained": True,
        "evidence": [
            {
                "evidence_key": key,
                "path": by_key[key].path if key in by_key else "",
                "locator": by_key[key].locator if key in by_key else "",
                "sha256": by_key[key].sha256 if key in by_key else "",
                "approved": by_key[key].owner_approved if key in by_key else False,
            }
            for key in REQUIRED_P01_EVIDENCE_KEYS
        ],
        "hold_union": list(HOLD_UNION),
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return P01CompletionReceipt(
        schema_version="p01.completion_guard.v1",
        p01_status=p01_status,
        evidence_count_satisfied=satisfied,
        all_evidence_verified=all_verified,
        bankable=False,
        hold_retained=True,
        owner_questions=tuple(questions),
        preserved_hold_union=HOLD_UNION,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        non_reliance_notice=candidate.notice,
        guard_sha256=digest,
        bound_evidence=tuple(bound),
    )
