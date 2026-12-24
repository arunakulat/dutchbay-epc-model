"""Tests for the default-off runtime lender/term-sheet intake guard (#1399/#1629)."""

from __future__ import annotations

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.lender_terms_intake_guard import (
    MANDATORY_HOLD_GATES,
    REQUIRED_TERM_KEYS,
    LenderTermOwnerQuestion,
    LenderTermsCandidate,
    LenderTermsIntakeGuardError,
    TermSheetEvidenceRef,
    evaluate_lender_terms_intake_guard,
)

_SHA = "a" * 64
_SHA_B = "b" * 64


def _full_evidence(*, approved: bool = True) -> tuple[TermSheetEvidenceRef, ...]:
    return tuple(
        TermSheetEvidenceRef(
            term_key=key,
            evidenced=True,
            path=f"docs/source_materials/lender/{key}.pdf",
            locator=f"Clause {idx + 1}.1",
            sha256=_SHA,
            owner_approved=approved,
        )
        for idx, key in enumerate(REQUIRED_TERM_KEYS)
    )


def test_default_off_candidate_emits_four_intended_decision_questions() -> None:
    candidate = LenderTermsCandidate()
    receipt = evaluate_lender_terms_intake_guard(candidate)

    assert receipt.schema_version == "lender_terms.intake_guard.v1"
    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_terms_verified is False
    assert receipt.bankable is False
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(receipt.owner_questions) == 4
    for idx, question in enumerate(receipt.owner_questions):
        assert isinstance(question, LenderTermOwnerQuestion)
        assert question.decision_id == f"Q-LENDER-0{idx + 1}"
        assert question.term_key == REQUIRED_TERM_KEYS[idx]
        assert question.decision_owner_role == "Project Owner / Debt Arranger"
        assert question.status == "open"
        assert "missing" in question.blocking_reason.lower()


def test_enabled_without_evidence_fails_closed() -> None:
    candidate = LenderTermsCandidate(
        enabled=True,
        dsra_funding_form="cash",
        dsra_fund_at_close=True,
        dsra_target_months=6.0,
        coupon_rate_pct=8.5,
        margin_bps=325.0,
        daycount_convention="ACT/360",
        upfront_fee_basis="funded_debt",
        upfront_fee_pct=1.5,
        downside_debt_sizing_ratio=1.15,
    )
    with pytest.raises(LenderTermsIntakeGuardError, match="0/4 terms verified"):
        evaluate_lender_terms_intake_guard(candidate)


def test_declared_evidence_never_authenticates_a_term_sheet() -> None:
    candidate = LenderTermsCandidate(
        enabled=True,
        dsra_funding_form="lc",
        dsra_fund_at_close=False,
        dsra_target_months=6.0,
        coupon_rate_pct=9.0,
        margin_bps=350.0,
        daycount_convention="ACT/365",
        upfront_fee_basis="committed_facility",
        upfront_fee_pct=1.25,
        downside_debt_sizing_ratio=1.10,
    )
    # #2679: a typed hash and an "approved" flag used to make all four terms verified.
    with pytest.raises(LenderTermsIntakeGuardError, match="0/4 terms verified"):
        evaluate_lender_terms_intake_guard(candidate, _full_evidence())
    receipt = evaluate_lender_terms_intake_guard(
        candidate, _full_evidence(), require_authenticated_evidence=False
    )

    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_terms_verified is False
    assert receipt.bankable is False
    assert len(receipt.owner_questions) == 4
    assert all("not authenticate" in q.blocking_reason for q in receipt.owner_questions)
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    # Deterministic hash sensitivity to evidence digest change
    modified = (
        TermSheetEvidenceRef(
            term_key="dsra_funding_form",
            evidenced=True,
            path="docs/source_materials/lender/dsra_funding_form.pdf",
            locator="Clause 1.1",
            sha256=_SHA_B,
            owner_approved=True,
        ),
        *_full_evidence()[1:],
    )
    receipt_b = evaluate_lender_terms_intake_guard(
        candidate, modified, require_authenticated_evidence=False
    )
    assert receipt_b.guard_sha256 != receipt.guard_sha256


def test_claim_bankable_true_always_fails_closed() -> None:
    candidate = LenderTermsCandidate(enabled=True)
    with pytest.raises(LenderTermsIntakeGuardError, match="HOLD_UNION"):
        evaluate_lender_terms_intake_guard(
            candidate, _full_evidence(), claim_bankable=True
        )


def test_unevidenced_and_unapproved_evidence_surface_distinct_questions() -> None:
    candidate = LenderTermsCandidate(enabled=False)
    refs = (
        TermSheetEvidenceRef(term_key="dsra_funding_form", evidenced=False),
        TermSheetEvidenceRef(
            term_key="coupon_margin_daycount",
            evidenced=True,
            path="docs/source_materials/lender/ts.pdf",
            locator="p. 4",
            sha256=_SHA,
            owner_approved=False,
            note="HOLD (F-5, #1110, v15.6.1): draft term sheet note.",
        ),
    )
    receipt = evaluate_lender_terms_intake_guard(candidate, refs)
    assert receipt.evidence_count_satisfied == 0
    assert len(receipt.owner_questions) == 4
    by_key = {q.term_key: q for q in receipt.owner_questions}
    assert "not backed by evidenced" in by_key["dsra_funding_form"].blocking_reason
    assert (
        "awaits explicit owner approval"
        in by_key["coupon_margin_daycount"].blocking_reason
    )
    assert "missing" in by_key["upfront_fee_basis"].blocking_reason


def test_require_authenticated_evidence_false_allows_inspection_only() -> None:
    candidate = LenderTermsCandidate(enabled=True, dsra_funding_form="none")
    receipt = evaluate_lender_terms_intake_guard(
        candidate, (), require_authenticated_evidence=False
    )
    assert receipt.all_terms_verified is False
    assert receipt.bankable is False
    assert len(receipt.owner_questions) == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": "yes"},
        {"dsra_funding_form": "letter_of_credit"},
        {"dsra_fund_at_close": "true"},
        {"dsra_target_months": -1.0},
        {"coupon_rate_pct": float("nan")},
        {"margin_bps": True},
        {"upfront_fee_pct": float("inf")},
        {"downside_debt_sizing_ratio": -0.5},
        {"notice": ""},
        {"notice": "Screening only without hold tokens."},
    ],
)
def test_candidate_validation_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    with pytest.raises(LenderTermsIntakeGuardError):
        LenderTermsCandidate(**kwargs)  # type: ignore[arg-type]


def test_candidate_and_evidence_reject_hold_withdrawal_wording() -> None:
    with pytest.raises(ValueError, match="HOLD union"):
        LenderTermsCandidate(
            notice="F-5, #1110, v15.6.1: F-5 has been lifted and bankable."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        TermSheetEvidenceRef(
            term_key="dsra_funding_form",
            evidenced=False,
            note="This is bankable for lender reliance.",
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"term_key": "unknown_key", "evidenced": False},
        {"term_key": "dsra_funding_form", "evidenced": "yes"},
        {
            "term_key": "dsra_funding_form",
            "evidenced": True,
            "path": " ",
            "locator": "p.1",
            "sha256": _SHA,
        },
        {
            "term_key": "dsra_funding_form",
            "evidenced": True,
            "path": "a.pdf",
            "locator": "",
            "sha256": _SHA,
        },
        {
            "term_key": "dsra_funding_form",
            "evidenced": True,
            "path": "a.pdf",
            "locator": "p.1",
            "sha256": "bad",
        },
        {
            "term_key": "dsra_funding_form",
            "evidenced": False,
            "owner_approved": True,
            "path": "a.pdf",
            "locator": "p.1",
            "sha256": "bad",
        },
    ],
)
def test_evidence_ref_validation_rejects_bad_metadata(
    kwargs: dict[str, object],
) -> None:
    with pytest.raises(LenderTermsIntakeGuardError):
        TermSheetEvidenceRef(**kwargs)  # type: ignore[arg-type]


def test_evaluate_rejects_bad_types_and_duplicates() -> None:
    with pytest.raises(LenderTermsIntakeGuardError, match="LenderTermsCandidate"):
        evaluate_lender_terms_intake_guard("not-a-candidate")  # type: ignore[arg-type]

    with pytest.raises(LenderTermsIntakeGuardError, match="TermSheetEvidenceRef"):
        evaluate_lender_terms_intake_guard(
            LenderTermsCandidate(), ["bad-ref"]  # type: ignore[list-item]
        )

    dup = (
        TermSheetEvidenceRef(term_key="dsra_funding_form", evidenced=False),
        TermSheetEvidenceRef(term_key="dsra_funding_form", evidenced=False),
    )
    with pytest.raises(LenderTermsIntakeGuardError, match="Duplicate term_key"):
        evaluate_lender_terms_intake_guard(LenderTermsCandidate(), dup)
