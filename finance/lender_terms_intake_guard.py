"""Default-off runtime lender/term-sheet Q&A and evidence-submission guard (#1399 / #1629).

Collects candidate lender and term-sheet inputs (DSRA funding form,
coupon/margin/daycount, upfront fee basis, downside debt-sizing ratio) and
authenticated term-sheet evidence references (``path``, ``locator``,
``sha256``), emits structured owner questions (``IntendedDecision``-style), and
enforces ``bankable=False`` plus ``HOLD_UNION`` (via
``analytics.run_identity.check_no_hold_withdrawal``) until authenticated
term-sheet evidence is submitted at runtime.

Verification proves intake-guard enforcement ONLY; it never creates
contractual lender commitments, lifts active HOLDs (HOLD-79-80, HOLD-1110,
TEST-02), or grants independent R3 approval.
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

MANDATORY_HOLD_GATES: Final[tuple[str, ...]] = (
    "HOLD-79-80",
    "HOLD-1110",
    "TEST-02",
)
REQUIRED_TERM_KEYS: Final[tuple[str, ...]] = (
    "dsra_funding_form",
    "coupon_margin_daycount",
    "upfront_fee_basis",
    "downside_debt_sizing_ratio",
)
ALLOWED_DSRA_FUNDING_FORMS: Final[frozenset[str]] = frozenset(
    {"", "cash", "lc", "none"}
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str, str]]] = {
    "dsra_funding_form": (
        "Q-LENDER-01",
        "Confirm authenticated term-sheet DSRA funding form (cash vs. LC), fund_at_close, and target months.",
        "Project Owner / Debt Arranger",
    ),
    "coupon_margin_daycount": (
        "Q-LENDER-02",
        "Confirm authenticated term-sheet benchmark, coupon/margin (bps), reset, and day-count convention.",
        "Project Owner / Debt Arranger",
    ),
    "upfront_fee_basis": (
        "Q-LENDER-03",
        "Confirm authenticated term-sheet upfront fee basis (funded vs. committed) and cash-funding source.",
        "Project Owner / Debt Arranger",
    ),
    "downside_debt_sizing_ratio": (
        "Q-LENDER-04",
        "Confirm authenticated term-sheet downside debt-sizing ratio, CFADS haircut, and binding DSCR.",
        "Project Owner / Debt Arranger",
    ),
}


class LenderTermsIntakeGuardError(ValueError):
    """Raised when lender/term-sheet inputs violate the runtime intake guard."""


def _validate_notice_with_holds(notice: str, surface: str) -> None:
    if not notice.strip():
        raise LenderTermsIntakeGuardError(
            f"{surface}: non-reliance notice must be non-empty"
        )
    check_no_hold_withdrawal(notice, surface)
    missing_tokens = [tok for tok in HOLD_UNION if tok not in notice]
    if missing_tokens:
        raise LenderTermsIntakeGuardError(
            f"{surface}: notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
        )


def _check_finite_non_negative(value: float | None, field_name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LenderTermsIntakeGuardError(f"{field_name} must be a real number")
    if not math.isfinite(float(value)) or float(value) < 0.0:
        raise LenderTermsIntakeGuardError(
            f"{field_name} must be finite and non-negative, got {value!r}"
        )


@dataclass(frozen=True, slots=True)
class LenderTermsCandidate:
    """Default-off candidate lender/term-sheet inputs awaiting runtime evidence."""

    enabled: bool = False
    dsra_funding_form: Literal["", "cash", "lc", "none"] = ""
    dsra_fund_at_close: bool | None = None
    dsra_target_months: float | None = None
    coupon_rate_pct: float | None = None
    margin_bps: float | None = None
    daycount_convention: str = ""
    upfront_fee_basis: str = ""
    upfront_fee_pct: float | None = None
    downside_debt_sizing_ratio: float | None = None
    notice: str = F5_NON_RELIANCE_NOTICE

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise LenderTermsIntakeGuardError("enabled must be a bool")
        if self.dsra_funding_form not in ALLOWED_DSRA_FUNDING_FORMS:
            raise LenderTermsIntakeGuardError(
                f"Unsupported dsra_funding_form: {self.dsra_funding_form!r}"
            )
        if self.dsra_fund_at_close is not None and not isinstance(
            self.dsra_fund_at_close, bool
        ):
            raise LenderTermsIntakeGuardError(
                "dsra_fund_at_close must be a bool or None"
            )
        _check_finite_non_negative(self.dsra_target_months, "dsra_target_months")
        _check_finite_non_negative(self.coupon_rate_pct, "coupon_rate_pct")
        _check_finite_non_negative(self.margin_bps, "margin_bps")
        _check_finite_non_negative(self.upfront_fee_pct, "upfront_fee_pct")
        _check_finite_non_negative(
            self.downside_debt_sizing_ratio, "downside_debt_sizing_ratio"
        )
        _validate_notice_with_holds(self.notice, "lender_terms_candidate.notice")


@dataclass(frozen=True, slots=True)
class TermSheetEvidenceRef:
    """Authenticated term-sheet evidence reference for one required term key."""

    term_key: Literal[
        "dsra_funding_form",
        "coupon_margin_daycount",
        "upfront_fee_basis",
        "downside_debt_sizing_ratio",
    ]
    evidenced: bool
    path: str = ""
    locator: str = ""
    sha256: str = ""
    owner_approved: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.term_key not in REQUIRED_TERM_KEYS:
            raise LenderTermsIntakeGuardError(
                f"Unsupported term_key: {self.term_key!r}"
            )
        if not isinstance(self.evidenced, bool) or not isinstance(
            self.owner_approved, bool
        ):
            raise LenderTermsIntakeGuardError(
                "evidenced and owner_approved must be booleans"
            )
        if self.evidenced or self.owner_approved:
            if not self.path.strip():
                raise LenderTermsIntakeGuardError(
                    f"{self.term_key} requires a non-empty path when evidenced or approved"
                )
            if not self.locator.strip():
                raise LenderTermsIntakeGuardError(
                    f"{self.term_key} requires a non-empty locator when evidenced or approved"
                )
            if not _HEX64_RE.fullmatch(self.sha256):
                raise LenderTermsIntakeGuardError(
                    f"{self.term_key} requires a 64-char lowercase hex sha256"
                )
        if self.note.strip():
            check_no_hold_withdrawal(self.note, f"term_sheet_evidence:{self.term_key}")


@dataclass(frozen=True, slots=True)
class LenderTermOwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    decision_id: str
    term_key: str
    decision_question: str
    decision_owner_role: str
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class LenderTermsIntakeReceipt:
    """Immutable read-only receipt from the runtime lender-terms intake guard."""

    schema_version: str
    evidence_count_satisfied: int
    all_terms_verified: bool
    bankable: bool
    owner_questions: tuple[LenderTermOwnerQuestion, ...]
    preserved_hold_union: tuple[str, ...]
    preserved_hold_gates: tuple[str, ...]
    non_reliance_notice: str
    guard_sha256: str


def evaluate_lender_terms_intake_guard(
    candidate: LenderTermsCandidate,
    evidence_refs: Sequence[TermSheetEvidenceRef] = (),
    *,
    require_authenticated_evidence: bool = True,
    claim_bankable: bool = False,
) -> LenderTermsIntakeReceipt:
    """Verify #1399/#1629 term-sheet evidence submission and emit owner questions.

    Args:
        candidate: Default-off ``LenderTermsCandidate`` inputs.
        evidence_refs: Optional sequence of authenticated ``TermSheetEvidenceRef``.
        require_authenticated_evidence: When ``True`` (default), refuses
            ``candidate.enabled=True`` unless all 4 term-sheet evidence items
            are evidenced and owner-approved.
        claim_bankable: Must remain ``False`` while ``HOLD_UNION`` is active;
            passing ``True`` fails closed.
    """
    if not isinstance(candidate, LenderTermsCandidate):
        raise LenderTermsIntakeGuardError(
            "candidate must be a LenderTermsCandidate instance"
        )
    if claim_bankable:
        raise LenderTermsIntakeGuardError(
            "Cannot claim bankable=True while HOLD_UNION "
            f"({', '.join(HOLD_UNION)}) is active"
        )

    by_key: dict[str, TermSheetEvidenceRef] = {}
    for item in evidence_refs:
        if not isinstance(item, TermSheetEvidenceRef):
            raise LenderTermsIntakeGuardError(
                "evidence_refs entries must be TermSheetEvidenceRef instances"
            )
        if item.term_key in by_key:
            raise LenderTermsIntakeGuardError(
                f"Duplicate term_key in evidence_refs: {item.term_key!r}"
            )
        by_key[item.term_key] = item

    questions: list[LenderTermOwnerQuestion] = []
    satisfied = 0  # no evidence route authenticates a term sheet yet
    for key in REQUIRED_TERM_KEYS:
        qid, qtext, owner_role = _QUESTION_TEMPLATES[key]
        record = by_key.get(key)
        if record is None:
            questions.append(
                LenderTermOwnerQuestion(
                    decision_id=qid,
                    term_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Authenticated term-sheet evidence reference is missing.",
                )
            )
        elif not record.evidenced:
            questions.append(
                LenderTermOwnerQuestion(
                    decision_id=qid,
                    term_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Term-sheet input is not backed by evidenced source data.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                LenderTermOwnerQuestion(
                    decision_id=qid,
                    term_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason="Term-sheet evidence awaits explicit owner approval.",
                )
            )
        else:
            # Declared flags and a typed hash are not authentication (#2679), and nothing
            # in the repository authenticates a term sheet, so the question stays open.
            questions.append(
                LenderTermOwnerQuestion(
                    decision_id=qid,
                    term_key=key,
                    decision_question=qtext,
                    decision_owner_role=owner_role,
                    blocking_reason=(
                        "A declared hash and approval do not authenticate a term sheet."
                    ),
                )
            )

    all_verified = satisfied == len(REQUIRED_TERM_KEYS)
    if not all_verified and require_authenticated_evidence and candidate.enabled:
        raise LenderTermsIntakeGuardError(
            f"Lender term-sheet activation refused: only {satisfied}/4 terms verified "
            f"({len(questions)} open owner questions)"
        )

    _validate_notice_with_holds(
        candidate.notice, "lender_terms_intake_receipt.non_reliance_notice"
    )

    canonical_payload = {
        "schema_version": "lender_terms.intake_guard.v1",
        "enabled": candidate.enabled,
        "satisfied": satisfied,
        "all_verified": all_verified,
        "bankable": False,
        "evidence": [
            {
                "term_key": key,
                "path": by_key[key].path if key in by_key else "",
                "locator": by_key[key].locator if key in by_key else "",
                "sha256": by_key[key].sha256 if key in by_key else "",
                "approved": by_key[key].owner_approved if key in by_key else False,
            }
            for key in REQUIRED_TERM_KEYS
        ],
        "hold_union": list(HOLD_UNION),
        "holds": list(MANDATORY_HOLD_GATES),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return LenderTermsIntakeReceipt(
        schema_version="lender_terms.intake_guard.v1",
        evidence_count_satisfied=satisfied,
        all_terms_verified=all_verified,
        bankable=False,
        owner_questions=tuple(questions),
        preserved_hold_union=HOLD_UNION,
        preserved_hold_gates=MANDATORY_HOLD_GATES,
        non_reliance_notice=candidate.notice,
        guard_sha256=digest,
    )
