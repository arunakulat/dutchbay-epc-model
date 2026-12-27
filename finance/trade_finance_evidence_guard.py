"""Default-off runtime trade-finance Q&A and bank-quotation guard (#2060).

Collects candidate confirming-bank, LC, and procurement-security inputs alongside
authenticated bank-quotation evidence references (``path``, ``locator``,
``sha256``), emits structured ``IntendedDecision``-style owner questions, and
enforces ``bankable=False`` and ``HOLD_UNION`` non-reliance. Caller-supplied
``authenticated`` and ``owner_approved`` flags never satisfy any category on
their own (#2679); a category is satisfied only when bound to a registered,
hash-verified record in ``config/qualification/audit_evidence_admissions.yaml``.

This module never alters canonical KPIs, withdraws active HOLDs, or grants
independent R3 approval.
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
    check_evidence_record,
    refuse_lifted_hold,
    refuse_unbound,
)
from analytics.run_identity import HOLD_UNION, check_no_hold_withdrawal

GATE_ID: Final[str] = "#2060"
REQUIRED_QUOTE_CATEGORIES: Final[tuple[str, ...]] = (
    "confirming_bank",
    "lc_terms",
    "procurement_security",
)
_HEX64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")

_QUESTION_TEMPLATES: Final[dict[str, tuple[str, str]]] = {
    "confirming_bank": (
        "Q-TF-01",
        "Confirm authenticated confirming-bank quotation, credit rating eligibility, and fee schedule.",
    ),
    "lc_terms": (
        "Q-TF-02",
        "Confirm authenticated LC tenor, commitment/confirmation fees, and draw conditions.",
    ),
    "procurement_security": (
        "Q-TF-03",
        "Confirm authenticated OEM/EPC procurement security instrument, coverage percentage, and expiry.",
    ),
}


class TradeFinanceEvidenceGuardError(ValueError):
    """Raised when trade-finance inputs violate bank-quotation or HOLD-union rules."""


@dataclass(frozen=True, slots=True)
class BankQuotationEvidence:
    """Authenticated bank-quotation evidence pointer for #2060."""

    category: Literal["confirming_bank", "lc_terms", "procurement_security"]
    institution_name: str
    path: str
    locator: str
    sha256: str
    authenticated: bool = False
    owner_approved: bool = False

    def __post_init__(self) -> None:
        if self.category not in REQUIRED_QUOTE_CATEGORIES:
            raise TradeFinanceEvidenceGuardError(
                f"Unsupported quotation category: {self.category!r}"
            )
        if type(self.institution_name) is not str or not self.institution_name.strip():
            raise TradeFinanceEvidenceGuardError(
                f"{self.category} requires a non-empty institution_name"
            )
        if (
            type(self.path) is not str
            or type(self.locator) is not str
            or not self.path.strip()
            or not self.locator.strip()
        ):
            raise TradeFinanceEvidenceGuardError(
                f"{self.category} requires non-empty path and locator"
            )
        if type(self.sha256) is not str or not _HEX64_RE.fullmatch(self.sha256):
            raise TradeFinanceEvidenceGuardError(
                f"{self.category} requires a 64-char lowercase hex sha256"
            )
        if (
            type(self.authenticated) is not bool
            or type(self.owner_approved) is not bool
        ):
            raise TradeFinanceEvidenceGuardError(
                f"{self.category} authenticated and owner_approved must be booleans"
            )


@dataclass(frozen=True, slots=True)
class TradeFinanceCandidateInput:
    """Candidate confirming-bank/LC/procurement-security screening parameters."""

    confirming_bank_name: str = ""
    lc_tenor_days: int = 0
    lc_confirmation_fee_bps: float = 0.0
    procurement_security_pct: float = 0.0
    synthetic_only: bool = True
    non_reliance_notice: str = (
        f"Non-reliance: {', '.join(HOLD_UNION)} active; synthetic screening only."
    )

    def __post_init__(self) -> None:
        if type(self.confirming_bank_name) is not str:
            raise TradeFinanceEvidenceGuardError(
                "confirming_bank_name must be a string"
            )
        if type(self.lc_tenor_days) is not int or self.lc_tenor_days < 0:
            raise TradeFinanceEvidenceGuardError("lc_tenor_days must be >= 0")
        if type(self.synthetic_only) is not bool:
            raise TradeFinanceEvidenceGuardError("synthetic_only must be a bool")
        if (
            isinstance(self.lc_confirmation_fee_bps, bool)
            or not isinstance(self.lc_confirmation_fee_bps, (int, float))
            or not math.isfinite(self.lc_confirmation_fee_bps)
            or self.lc_confirmation_fee_bps < 0.0
        ):
            raise TradeFinanceEvidenceGuardError(
                "lc_confirmation_fee_bps must be finite and >= 0"
            )
        if (
            isinstance(self.procurement_security_pct, bool)
            or not isinstance(self.procurement_security_pct, (int, float))
            or not math.isfinite(self.procurement_security_pct)
            or not (0.0 <= self.procurement_security_pct <= 100.0)
        ):
            raise TradeFinanceEvidenceGuardError(
                "procurement_security_pct must be finite and in [0, 100]"
            )
        if (
            type(self.non_reliance_notice) is not str
            or not self.non_reliance_notice.strip()
        ):
            raise TradeFinanceEvidenceGuardError(
                "non_reliance_notice must be a non-empty string"
            )
        check_no_hold_withdrawal(self.non_reliance_notice, "trade_finance_candidate")
        missing_tokens = [
            tok for tok in HOLD_UNION if tok not in self.non_reliance_notice
        ]
        if missing_tokens:
            raise TradeFinanceEvidenceGuardError(
                f"non_reliance_notice missing HOLD_UNION tokens: {', '.join(missing_tokens)}"
            )


@dataclass(frozen=True, slots=True)
class TradeFinanceOwnerQuestion:
    """Structured IntendedDecision-style question surfaced to the owner."""

    question_id: str
    category: str
    question_text: str
    intended_decision: Literal["CONFIRM", "REVISE", "REJECT", "DEFER"]
    blocking_reason: str
    status: Literal["open"] = "open"


@dataclass(frozen=True, slots=True)
class TradeFinanceEvidenceReceipt:
    """Immutable read-only receipt from the trade-finance quotation guard."""

    schema_version: str
    satisfied_categories: int
    all_quotations_verified: bool
    bankable: bool
    independent_r3_approved: bool
    owner_questions: tuple[TradeFinanceOwnerQuestion, ...]
    hold_union: tuple[str, ...]
    guard_sha256: str
    bound_evidence: tuple[BoundEvidence, ...] = ()

    def __post_init__(self) -> None:
        for bname, bval in (
            ("all_quotations_verified", self.all_quotations_verified),
            ("bankable", self.bankable),
            ("independent_r3_approved", self.independent_r3_approved),
        ):
            if type(bval) is not bool:
                raise TradeFinanceEvidenceGuardError(f"receipt.{bname} must be a bool")
        if type(self.satisfied_categories) is not int:
            raise TradeFinanceEvidenceGuardError(
                "receipt.satisfied_categories must be an int"
            )
        if type(self.guard_sha256) is not str or not _HEX64_RE.fullmatch(
            self.guard_sha256
        ):
            raise TradeFinanceEvidenceGuardError(
                "receipt.guard_sha256 must be a 64-char lowercase hex SHA-256"
            )
        lifted = refuse_lifted_hold(bankable=self.bankable, holds=self.hold_union)
        if lifted is None and self.independent_r3_approved is not False:
            lifted = "result_claims_independent_r3_approved"
        if lifted is not None:
            raise TradeFinanceEvidenceGuardError(f"receipt lifts a HOLD: {lifted}")

        keys = [item.evidence_key for item in self.bound_evidence]
        if len(set(keys)) != len(keys) or len(keys) != self.satisfied_categories:
            raise TradeFinanceEvidenceGuardError(
                "receipt counts trade-finance evidence that it does not carry"
            )
        if self.bound_evidence:
            refusal = refuse_unbound(
                self.bound_evidence,
                gate=GATE_ID,
                evidence_keys=keys,
                facts={},
            )
            if refusal is not None or not set(keys) <= set(REQUIRED_QUOTE_CATEGORIES):
                raise TradeFinanceEvidenceGuardError(
                    f"receipt carries unbound trade-finance evidence: {refusal}"
                )
        expected_all = len(keys) == len(REQUIRED_QUOTE_CATEGORIES)
        asked_cats = [q.category for q in self.owner_questions]
        expected_open = [cat for cat in REQUIRED_QUOTE_CATEGORIES if cat not in keys]
        if (
            self.all_quotations_verified is not expected_all
            or asked_cats != expected_open
        ):
            raise TradeFinanceEvidenceGuardError(
                "receipt status disagrees with bound trade-finance evidence"
            )


def evaluate_trade_finance_evidence_guard(
    candidate: TradeFinanceCandidateInput,
    quotations: Sequence[BankQuotationEvidence] = (),
    *,
    require_authenticated_quotations: bool = True,
) -> TradeFinanceEvidenceReceipt:
    """Verify #2060 bank-quotation evidence and surface owner Q&A items."""
    if not isinstance(candidate, TradeFinanceCandidateInput):
        raise TradeFinanceEvidenceGuardError(
            "candidate must be a TradeFinanceCandidateInput instance"
        )
    if type(require_authenticated_quotations) is not bool:
        raise TradeFinanceEvidenceGuardError(
            "require_authenticated_quotations must be a bool"
        )
    check_no_hold_withdrawal(candidate.non_reliance_notice, "trade_finance_candidate")

    by_category: dict[str, BankQuotationEvidence] = {}
    for item in quotations:
        if not isinstance(item, BankQuotationEvidence):
            raise TradeFinanceEvidenceGuardError(
                "quotations entries must be BankQuotationEvidence instances"
            )
        if item.category in by_category:
            raise TradeFinanceEvidenceGuardError(
                f"Duplicate quotation category: {item.category!r}"
            )
        by_category[item.category] = item

    questions: list[TradeFinanceOwnerQuestion] = []
    bound: list[BoundEvidence] = []
    for category in REQUIRED_QUOTE_CATEGORIES:
        qid, qtext = _QUESTION_TEMPLATES[category]
        record = by_category.get(category)
        if record is None:
            questions.append(
                TradeFinanceOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="CONFIRM",
                    blocking_reason="Authenticated bank quotation is missing.",
                )
            )
        elif not record.authenticated:
            questions.append(
                TradeFinanceOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="REVISE",
                    blocking_reason="Bank quotation is not yet authenticated.",
                )
            )
        elif not record.owner_approved:
            questions.append(
                TradeFinanceOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="CONFIRM",
                    blocking_reason="Authenticated bank quotation awaits owner approval.",
                )
            )
        else:
            decision = check_evidence_record(
                gate=GATE_ID,
                evidence_key=category,
                path=record.path,
                sha256=record.sha256,
                claims={
                    "category": category,
                    "institution_name": record.institution_name.strip(),
                    "locator": record.locator.strip(),
                },
            )
            if decision.evidence is not None:
                bound.append(decision.evidence)
                continue
            questions.append(
                TradeFinanceOwnerQuestion(
                    question_id=qid,
                    category=category,
                    question_text=qtext,
                    intended_decision="CONFIRM",
                    blocking_reason=(
                        "Authentication and owner approval are declared only; "
                        "no record of either has been checked."
                    ),
                )
            )

    satisfied = len(bound)
    all_verified = satisfied == len(REQUIRED_QUOTE_CATEGORIES)
    if (
        not all_verified
        and require_authenticated_quotations
        and not candidate.synthetic_only
    ):
        raise TradeFinanceEvidenceGuardError(
            f"Non-synthetic trade-finance claim refused: only {satisfied}/3 quotation "
            f"categories verified ({len(questions)} open owner questions)"
        )

    bankable = False
    canonical_payload = {
        "schema_version": "trade-finance.evidence-guard.v1",
        "satisfied": satisfied,
        "bankable": bankable,
        "quotations": [
            {
                "category": cat,
                "sha256": by_category[cat].sha256 if cat in by_category else "",
                "approved": (
                    by_category[cat].owner_approved if cat in by_category else False
                ),
            }
            for cat in REQUIRED_QUOTE_CATEGORIES
        ],
        "hold_union": list(HOLD_UNION),
    }
    digest = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return TradeFinanceEvidenceReceipt(
        schema_version="trade-finance.evidence-guard.v1",
        satisfied_categories=satisfied,
        all_quotations_verified=all_verified,
        bankable=bankable,
        independent_r3_approved=False,
        owner_questions=tuple(questions),
        hold_union=HOLD_UNION,
        guard_sha256=digest,
        bound_evidence=tuple(bound),
    )
