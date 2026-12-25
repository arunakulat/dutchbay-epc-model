"""Default-off runtime R10 operating settlement & covenant replay guard (#2049).

Collects candidate R10 shared operating settlement inputs (external storage
asset bridge, once-allocated LKR operating income/costs across two SPVs,
common realized R04/R05 trial projection, and ``CovenantReplayReceipt``) and
authenticated runtime evidence references (``path``, ``locator``, ``sha256``),
emits structured owner questions (``IntendedDecision``-style), and enforces
``bankable=False`` plus ``HOLD_UNION`` (``check_no_hold_withdrawal``) until
authenticated runtime evidence is submitted.

Verification proves intake-guard enforcement ONLY; it never creates
contractual settlement rights, grants a lender covenant waiver, lifts active
HOLDs (HOLD-79-80, HOLD-1110, TEST-02), or confers independent R3 approval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from finance.covenant_replay_verify import CovenantReplayReceipt

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "TEST-02",
)
REQUIRED_R10_EVIDENCE_KEYS: Final[tuple[str, ...]] = (
    "external_storage_settlement_bridge",
    "lkr_operating_allocation_once",
    "realized_r04_r05_trial_projection",
    "covenant_replay_ledger",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str, str]]] = {
    "external_storage_settlement_bridge": (
        "Q-R10-01",
        "Confirm authenticated operating settlement bridge for the externally funded grid-charged storage asset.",
        "Project Owner / Settlement Coordinator",
    ),
    "lkr_operating_allocation_once": (
        "Q-R10-02",
        "Confirm once-only LKR operating income and cost allocation across the two SPVs without CAPEX/depreciation allocation.",
        "Project Owner / Financial Controller",
    ),
    "realized_r04_r05_trial_projection": (
        "Q-R10-03",
        "Confirm authenticated common ordered realized trial projection inputs for R04 and R05.",
        "Project Owner / Model Risk Lead",
    ),
    "covenant_replay_ledger": (
        "Q-R10-04",
        "Confirm authenticated R03-R06 realized covenant replay ledger and lock-up/default thresholds.",
        "Project Owner / Debt Arranger",
    ),
}


class R10SettlementIntakeGuardError(ValueError):
    """Raised when R10 settlement or covenant inputs violate the intake guard."""


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if not notice.strip():
        raise R10SettlementIntakeGuardError(
            f"{surface}: non-reliance notice must be non-empty"
        )
    check_no_hold_withdrawal(notice, surface)
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise R10SettlementIntakeGuardError(
            f"{surface}: notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
        )


def _check_finite_non_negative(value: float | None, field_name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise R10SettlementIntakeGuardError(f"{field_name} must be a real number")
    if not math.isfinite(float(value)) or float(value) < 0.0:
        raise R10SettlementIntakeGuardError(
            f"{field_name} must be finite and non-negative, got {value!r}"
        )


@dataclass(frozen=True, slots=True)
class R10SettlementCandidate:
    """Default-off candidate R10 shared operating settlement and covenant inputs."""

    enabled: bool = False
    external_storage_asset_id: str = ""
    allocated_lkr_operating_income: float | None = None
    allocated_lkr_operating_cost: float | None = None
    spv_count: int = 2
    covenant_replay_receipt: CovenantReplayReceipt | None = None
    notice: str = F5_NON_RELIANCE_NOTICE

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise R10SettlementIntakeGuardError("enabled must be a bool")
        if type(self.spv_count) is not int or self.spv_count != 2:
            raise R10SettlementIntakeGuardError(
                f"spv_count must equal 2 for R10 shared settlement, got {self.spv_count!r}"
            )
        _check_finite_non_negative(
            self.allocated_lkr_operating_income, "allocated_lkr_operating_income"
        )
        _check_finite_non_negative(
            self.allocated_lkr_operating_cost, "allocated_lkr_operating_cost"
        )
        if self.covenant_replay_receipt is not None:
            if not isinstance(self.covenant_replay_receipt, CovenantReplayReceipt):
                raise R10SettlementIntakeGuardError(
                    "covenant_replay_receipt must be a CovenantReplayReceipt instance"
                )
            if self.covenant_replay_receipt.lender_covenant_waiver_granted:
                raise R10SettlementIntakeGuardError(
                    "lender_covenant_waiver_granted must remain False"
                )
            if self.covenant_replay_receipt.independent_r3_approved:
                raise R10SettlementIntakeGuardError(
                    "independent_r3_approved must remain False"
                )
        _validate_notice_with_holds(self.notice, "r10_settlement_candidate.notice")


@dataclass(frozen=True, slots=True)
class R10EvidenceRef:
    """Authenticated evidence reference for one mandatory R10 intake key."""

    evidence_key: Literal[
        "external_storage_settlement_bridge",
        "lkr_operating_allocation_once",
        "realized_r04_r05_trial_projection",
        "covenant_replay_ledger",
    ]
    evidenced: bool
    path: str = ""
    locator: str = ""
    sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.evidence_key not in REQUIRED_R10_EVIDENCE_KEYS:
            raise R10SettlementIntakeGuardError(
                f"Unsupported evidence_key: {self.evidence_key!r}"
            )
        if not isinstance(self.evidenced, bool) or not isinstance(
            self.owner_approved, bool
        ):
            raise R10SettlementIntakeGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if self.evidenced or self.owner_approved:
            if not self.path.strip():
                raise R10SettlementIntakeGuardError(
                    f"{self.evidence_key} requires a non-empty path when evidenced or approved"
                )
            if not self.locator.strip():
                raise R10SettlementIntakeGuardError(
                    f"{self.evidence_key} requires a non-empty locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.sha256):
                raise R10SettlementIntakeGuardError(
                    f"{self.evidence_key} requires a 64-char lowercase hex sha256"
                )
        if self.note.strip():
            check_no_hold_withdrawal(self.note, f"r10_evidence:{self.evidence_key}")


@dataclass(frozen=True, slots=True)
class R10OwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    decision_id: str
    evidence_key: str
    decision_question: str
    decision_owner_role: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class R10SettlementIntakeReceipt:
    """Immutable read-only receipt from the runtime R10 settlement intake guard."""

    schema_version: str
    evidence_count_satisfied: int
    all_evidence_verified: bool
    bankable: bool
    lender_covenant_waiver_granted: bool
    independent_r3_approved: bool
    owner_questions: tuple[R10OwnerQuestion, ...]
    preserved_hold_union: tuple[str, ...]
    preserved_hold_gates: tuple[str, ...]
    non_reliance_notice: str
    guard_sha256: str


def evaluate_r10_settlement_intake_guard(
    candidate: R10SettlementCandidate,
    evidence_refs: Sequence[R10EvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> R10SettlementIntakeReceipt:
    """Verify #2049 R10 settlement/covenant evidence and emit owner questions.

    Args:
        candidate: Default-off ``R10SettlementCandidate`` inputs.
        evidence_refs: Optional sequence of authenticated ``R10EvidenceRef``.
        require_authenticated_evidence: When ``True`` (default), refuses
            ``candidate.enabled=True`` unless all 4 evidence items are
            evidenced and owner-approved.
        claim_bankable: Must remain ``False`` while ``HOLD_UNION`` is active;
            passing ``True`` fails closed.
    """
    if not isinstance(candidate, R10SettlementCandidate):
        raise R10SettlementIntakeGuardError(
            "candidate must be an R10SettlementCandidate instance"
        )
    if claim_bankable:
        raise R10SettlementIntakeGuardError(
            "Cannot claim bankable=True while HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) is active"
        )

    by_key: dict[str, R10EvidenceRef] = {}
    for item in evidence_refs:
        if not isinstance(item, R10EvidenceRef):
            raise R10SettlementIntakeGuardError(
                "evidence_refs entries must be R10EvidenceRef instances"
            )
        if item.evidence_key in by_key:
            raise R10SettlementIntakeGuardError(
                f"Duplicate evidence_key in evidence_refs: {item.evidence_key!r}"
            )
        by_key[item.evidence_key] = item

    questions: list[R10OwnerQuestion] = []
    satisfied = 0
    for key in REQUIRED_R10_EVIDENCE_KEYS:
        qid, qtext, owner_role = _QUESTION_TEMPLATES[key]
        record = by_key.get(key)
        if record is None:
            questions.append(
                R10OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Authenticated R10 evidence reference is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                R10OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="R10 input is not backed by evidenced source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                R10OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="R10 evidence awaits explicit owner approval.",
                )
            )
        else:
            satisfied += 1

    all_verified = satisfied == len(REQUIRED_R10_EVIDENCE_KEYS)
    if not all_verified and require_authenticated_evidence and candidate.enabled:
        raise R10SettlementIntakeGuardError(
            f"R10 settlement activation refused: only {satisfied}/4 evidence items verified "
            f"({len(questions)} open owner questions)"
        )

    _validate_notice_with_holds(
        candidate.notice, "r10_settlement_intake_receipt.non_reliance_notice"
    )

    canonical_payload = {
        "schema_version": "r10.settlement_intake_guard.v1",
        "enabled": candidate.enabled,
        "satisfied": satisfied,
        "all_verified": all_verified,
        "bankable": False,
        "replay_sha256": (
            candidate.covenant_replay_receipt.ledger_sha256
            if candidate.covenant_replay_receipt is not None
            else ""
        ),
        "evidence": [
            {
                "evidence_key": key,
                "path": by_key[key].path if key in by_key else "",
                "locator": by_key[key].locator if key in by_key else "",
                "sha256": by_key[key].sha256 if key in by_key else "",
                "approved": by_key[key].owner_approved if key in by_key else False,
            }
            for key in REQUIRED_R10_EVIDENCE_KEYS
        ],
        "hold_union": list(HOLD_UNION),
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return R10SettlementIntakeReceipt(
        schema_version="r10.settlement_intake_guard.v1",
        evidence_count_satisfied=satisfied,
        all_evidence_verified=all_verified,
        bankable=False,
        lender_covenant_waiver_granted=False,
        independent_r3_approved=False,
        owner_questions=tuple(questions),
        preserved_hold_union=HOLD_UNION,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        non_reliance_notice=candidate.notice,
        guard_sha256=digest,
    )
