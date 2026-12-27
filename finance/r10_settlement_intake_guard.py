"""Default-off runtime R10 operating settlement & covenant replay guard (#2049).

Collects candidate R10 shared operating settlement inputs (external storage
asset bridge, once-allocated LKR operating income/costs across two SPVs,
common realized R04/R05 trial projection, and ``CovenantReplayReceipt``) and
authenticated runtime evidence references (``path``, ``locator``, ``sha256``),
emits structured owner questions (``IntendedDecision``-style), and enforces
``bankable=False`` plus ``HOLD_UNION`` (``check_no_hold_withdrawal``) until
authenticated runtime evidence is bound to registered records in
``config/qualification/audit_evidence_admissions.yaml`` (#2679) and
``covenant_replay_receipt.ledger_sha256`` is cross-verified.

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
from finance.covenant_replay_verify import CovenantReplayReceipt

GATE_ID: Final[str] = "#2049"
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
_EMPTY_SHA256: Final[str] = hashlib.sha256(b"").hexdigest()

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


def _is_placeholder_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_SHA256


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if type(notice) is not str or not notice.strip():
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
        if type(self.enabled) is not bool:
            raise R10SettlementIntakeGuardError("enabled must be a bool")
        if type(self.external_storage_asset_id) is not str:
            raise R10SettlementIntakeGuardError(
                "external_storage_asset_id must be a string"
            )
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
        if type(self.evidenced) is not bool or type(self.owner_approved) is not bool:
            raise R10SettlementIntakeGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if (
            type(self.path) is not str
            or type(self.locator) is not str
            or type(self.sha256) is not str
            or type(self.note) is not str
        ):
            raise R10SettlementIntakeGuardError(
                "path, locator, sha256, and note must be strings"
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
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for flag_name, flag_val in (
            ("all_evidence_verified", self.all_evidence_verified),
            ("bankable", self.bankable),
            ("lender_covenant_waiver_granted", self.lender_covenant_waiver_granted),
            ("independent_r3_approved", self.independent_r3_approved),
        ):
            if type(flag_val) is not bool:
                raise R10SettlementIntakeGuardError(
                    f"receipt.{flag_name} must be a bool"
                )
        if type(self.evidence_count_satisfied) is not int:
            raise R10SettlementIntakeGuardError(
                "receipt.evidence_count_satisfied must be an int"
            )
        lifted = refuse_lifted_hold(
            bankable=self.bankable,
            holds=self.preserved_hold_union,
            notice=self.non_reliance_notice,
        )
        if lifted is None and (
            self.preserved_hold_gates != MANDATORY_HOLD_GATES
            or self.lender_covenant_waiver_granted is not False
            or self.independent_r3_approved is not False
        ):
            lifted = "result_changes_hold_or_authority_gates"
        if lifted is not None:
            raise R10SettlementIntakeGuardError(f"receipt lifts a HOLD: {lifted}")

        keys = [item.evidence_key for item in self.bound_evidence]
        if len(set(keys)) != len(keys) or len(keys) != self.evidence_count_satisfied:
            raise R10SettlementIntakeGuardError(
                "receipt counts R10 evidence that it does not carry"
            )
        if self.bound_evidence:
            asset_id = str(
                dict(self.bound_evidence[0].claims).get("external_storage_asset_id", "")
            )
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts={"external_storage_asset_id": asset_id, "spv_count": 2},
            )
            if refusal is not None or not set(keys) <= set(REQUIRED_R10_EVIDENCE_KEYS):
                raise R10SettlementIntakeGuardError(
                    f"receipt carries unbound R10 evidence: {refusal}"
                )
            for item in self.bound_evidence:
                if item.evidence_key == "covenant_replay_ledger":
                    ledger_sha = str(dict(item.claims).get("ledger_sha256", ""))
                    if not _HEX64_RE.fullmatch(ledger_sha) or _is_placeholder_digest(
                        ledger_sha
                    ):
                        raise R10SettlementIntakeGuardError(
                            "receipt covenant_replay_ledger lacks a real ledger_sha256 claim"
                        )
        asked = [
            (item.decision_id, item.decision_question, item.decision_owner_role)
            for item in self.owner_questions
        ]
        still_open = [
            _QUESTION_TEMPLATES[key]
            for key in REQUIRED_R10_EVIDENCE_KEYS
            if key not in keys
        ]
        if (
            self.all_evidence_verified
            is not (len(keys) == len(REQUIRED_R10_EVIDENCE_KEYS))
            or asked != still_open
        ):
            raise R10SettlementIntakeGuardError(
                "receipt status disagrees with the R10 evidence it counts"
            )


def _check_r10_evidence(
    candidate: R10SettlementCandidate, record: R10EvidenceRef
) -> tuple[EvidenceDecision | None, str]:
    asset_id = candidate.external_storage_asset_id.strip()
    if not asset_id:
        return None, "external_storage_asset_id is empty"
    claims: dict[str, str | int] = {
        "locator": record.locator,
        "external_storage_asset_id": asset_id,
        "spv_count": candidate.spv_count,
    }
    if record.evidence_key == "covenant_replay_ledger":
        if candidate.covenant_replay_receipt is None:
            return (
                None,
                "CovenantReplayReceipt is required to cross-verify covenant_replay_ledger.",
            )
        ledger_sha = candidate.covenant_replay_receipt.ledger_sha256
        if not _HEX64_RE.fullmatch(ledger_sha) or _is_placeholder_digest(ledger_sha):
            return (
                None,
                "CovenantReplayReceipt.ledger_sha256 must be a non-placeholder 64-hex SHA-256.",
            )
        claims["ledger_sha256"] = ledger_sha
        claims["scenario_id"] = candidate.covenant_replay_receipt.scenario_id
    decision = check_evidence_record(
        gate=GATE_ID,
        evidence_key=record.evidence_key,
        path=record.path,
        sha256=record.sha256,
        claims=claims,
    )
    return decision, decision.reason


def evaluate_r10_settlement_intake_guard(
    candidate: R10SettlementCandidate,
    evidence_refs: Sequence[R10EvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> R10SettlementIntakeReceipt:
    """Verify #2049 R10 settlement/covenant evidence and emit owner questions."""
    if not isinstance(candidate, R10SettlementCandidate):
        raise R10SettlementIntakeGuardError(
            "candidate must be an R10SettlementCandidate instance"
        )
    if (
        type(require_authenticated_evidence) is not bool
        or type(claim_bankable) is not bool
    ):
        raise R10SettlementIntakeGuardError(
            "require_authenticated_evidence and claim_bankable must be booleans"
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
    bound: list[BoundEvidence] = []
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
            decision, reason = _check_r10_evidence(candidate, record)
            if decision is not None and decision.evidence is not None:
                bound.append(decision.evidence)
                continue
            questions.append(
                R10OwnerQuestion(
                    decision_id=qid,
                    evidence_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason=(
                        f"R10 evidence is not bound to a registered record (#2679): {reason}"
                    ),
                )
            )

    satisfied = len(bound)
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
        "external_storage_asset_id": candidate.external_storage_asset_id,
        "allocated_lkr_operating_income": candidate.allocated_lkr_operating_income,
        "allocated_lkr_operating_cost": candidate.allocated_lkr_operating_cost,
        "spv_count": candidate.spv_count,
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
        bound_evidence=tuple(bound),
    )
