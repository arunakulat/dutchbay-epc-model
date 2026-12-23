"""Unit tests for runtime trade-finance Q&A and bank-quotation guard (#2060)."""

from __future__ import annotations

import pytest

from analytics.run_identity import HOLD_UNION
from finance.trade_finance_evidence_guard import (
    BankQuotationEvidence,
    TradeFinanceCandidateInput,
    TradeFinanceEvidenceGuardError,
    evaluate_trade_finance_evidence_guard,
)

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64


def _all_three_quotations() -> tuple[BankQuotationEvidence, ...]:
    return (
        BankQuotationEvidence(
            category="confirming_bank",
            institution_name="Bank A",
            path="docs/quotes/bank_a.pdf",
            locator="p.2",
            sha256=_SHA_A,
            authenticated=True,
            owner_approved=True,
        ),
        BankQuotationEvidence(
            category="lc_terms",
            institution_name="Bank A",
            path="docs/quotes/lc_terms.pdf",
            locator="clause 4",
            sha256=_SHA_B,
            authenticated=True,
            owner_approved=True,
        ),
        BankQuotationEvidence(
            category="procurement_security",
            institution_name="Bank B",
            path="docs/quotes/security.pdf",
            locator="s.3",
            sha256=_SHA_C,
            authenticated=True,
            owner_approved=True,
        ),
    )


def test_synthetic_candidate_stays_non_bankable_with_three_questions() -> None:
    receipt = evaluate_trade_finance_evidence_guard(TradeFinanceCandidateInput())
    assert receipt.satisfied_categories == 0
    assert receipt.all_quotations_verified is False
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert receipt.hold_union == HOLD_UNION
    assert [q.question_id for q in receipt.owner_questions] == [
        "Q-TF-01",
        "Q-TF-02",
        "Q-TF-03",
    ]
    assert len(receipt.guard_sha256) == 64


def test_non_synthetic_refused_without_all_three_authenticated_quotes() -> None:
    non_synth = TradeFinanceCandidateInput(
        confirming_bank_name="Bank A",
        lc_tenor_days=180,
        lc_confirmation_fee_bps=125.0,
        procurement_security_pct=10.0,
        synthetic_only=False,
    )
    with pytest.raises(TradeFinanceEvidenceGuardError, match="0/3 quotation"):
        evaluate_trade_finance_evidence_guard(non_synth)

    partial = (
        BankQuotationEvidence(
            category="confirming_bank",
            institution_name="Bank A",
            path="docs/q.pdf",
            locator="p.1",
            sha256=_SHA_A,
            authenticated=False,
        ),
        BankQuotationEvidence(
            category="lc_terms",
            institution_name="Bank A",
            path="docs/l.pdf",
            locator="p.2",
            sha256=_SHA_B,
            authenticated=True,
            owner_approved=False,
        ),
    )
    receipt = evaluate_trade_finance_evidence_guard(
        non_synth, partial, require_authenticated_quotations=False
    )
    assert receipt.bankable is False
    assert [q.intended_decision for q in receipt.owner_questions] == [
        "REVISE",
        "CONFIRM",
        "CONFIRM",
    ]


def test_declared_flags_and_hashes_alone_never_qualify_a_quotation() -> None:
    """The paths do not exist and the digests are invented (#2679)."""
    non_synth = TradeFinanceCandidateInput(synthetic_only=False)
    with pytest.raises(TradeFinanceEvidenceGuardError, match="0/3 quotation"):
        evaluate_trade_finance_evidence_guard(non_synth, _all_three_quotations())
    receipt = evaluate_trade_finance_evidence_guard(
        non_synth, _all_three_quotations(), require_authenticated_quotations=False
    )
    assert receipt.satisfied_categories == 0
    assert receipt.all_quotations_verified is False
    assert receipt.bankable is False
    assert receipt.independent_r3_approved is False
    assert [q.blocking_reason for q in receipt.owner_questions] == [
        "Authentication and owner approval are declared only; "
        "no record of either has been checked."
    ] * 3


def test_rejects_hold_withdrawal_and_malformed_inputs() -> None:
    with pytest.raises(ValueError, match="HOLD"):
        TradeFinanceCandidateInput(non_reliance_notice="F-5 lifted")

    with pytest.raises(TradeFinanceEvidenceGuardError, match="lc_tenor_days"):
        TradeFinanceCandidateInput(lc_tenor_days=-1)

    with pytest.raises(TradeFinanceEvidenceGuardError, match="lc_confirmation_fee_bps"):
        TradeFinanceCandidateInput(lc_confirmation_fee_bps=-0.5)

    with pytest.raises(
        TradeFinanceEvidenceGuardError, match="procurement_security_pct"
    ):
        TradeFinanceCandidateInput(procurement_security_pct=101.0)

    with pytest.raises(
        TradeFinanceEvidenceGuardError, match="TradeFinanceCandidateInput"
    ):
        evaluate_trade_finance_evidence_guard("bad")  # type: ignore[arg-type]

    with pytest.raises(TradeFinanceEvidenceGuardError, match="BankQuotationEvidence"):
        evaluate_trade_finance_evidence_guard(
            TradeFinanceCandidateInput(), ["bad"]  # type: ignore[list-item]
        )

    dup = (_all_three_quotations()[0], _all_three_quotations()[0])
    with pytest.raises(TradeFinanceEvidenceGuardError, match="Duplicate quotation"):
        evaluate_trade_finance_evidence_guard(TradeFinanceCandidateInput(), dup)

    with pytest.raises(TradeFinanceEvidenceGuardError, match="Unsupported quotation"):
        BankQuotationEvidence(
            category="other",  # type: ignore[arg-type]
            institution_name="B",
            path="p",
            locator="l",
            sha256=_SHA_A,
        )

    with pytest.raises(TradeFinanceEvidenceGuardError, match="institution_name"):
        BankQuotationEvidence(
            category="lc_terms",
            institution_name="  ",
            path="p",
            locator="l",
            sha256=_SHA_A,
        )

    with pytest.raises(TradeFinanceEvidenceGuardError, match="path and locator"):
        BankQuotationEvidence(
            category="lc_terms",
            institution_name="Bank A",
            path=" ",
            locator="l",
            sha256=_SHA_A,
        )

    with pytest.raises(TradeFinanceEvidenceGuardError, match="sha256"):
        BankQuotationEvidence(
            category="lc_terms",
            institution_name="Bank A",
            path="p",
            locator="l",
            sha256="bad-hex",
        )
