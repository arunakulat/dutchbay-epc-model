"""Tests for finance.wbs_lifecycle_evidence_guard (#2226)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from analytics.run_identity import HOLD_UNION
from finance.wbs_lifecycle_cost_verify import WbsLifecycleCostReceipt
from finance.wbs_lifecycle_evidence_guard import (
    REQUIRED_WBS_COST_CATEGORIES,
    WbsLifecycleEvidenceSubmission,
    evaluate_wbs_lifecycle_evidence,
)

_SHA_C = "c" * 64


def _sample_receipt() -> WbsLifecycleCostReceipt:
    return WbsLifecycleCostReceipt(
        schema_version="ann-c-wbs-lifecycle-v1",
        price_basis_id="BW-2026-Q4",
        price_vintage_date="2026-12-01",
        fx_lkr_per_usd=Decimal("300.00"),
        line_count=4,
        capex_usd=100_000_000.0,
        opex_annual_usd=2_500_000.0,
        replacement_usd=12_000_000.0,
        decommissioning_usd=3_000_000.0,
        lifecycle_total_usd=117_500_000.0,
        capex_residual_usd=0.0,
        ledger_sha256=_SHA_C,
    )


def _make_submission(
    category: str,
    *,
    authenticated: bool = True,
    owner_approved: bool = True,
    hold_notice: str = (
        "Preserves F-5, #1110, v15.6.1, HOLD-79-80, and TEST-02 NOT_READY."
    ),
) -> WbsLifecycleEvidenceSubmission:
    return WbsLifecycleEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        evidence_id=f"EV-{category.upper()}-01",
        vendor_or_source="Executed EPC / O&M Schedule",
        path=f"evidence/wbs/{category}.pdf",
        locator="Schedule 3",
        sha256=_SHA_C,
        authenticated=authenticated,
        owner_approved=owner_approved,
        hold_notice=hold_notice,
    )


def test_default_off_returns_non_bankable_without_questions() -> None:
    assessment = evaluate_wbs_lifecycle_evidence()

    assert assessment.enabled is False
    assert assessment.price_basis_id is None
    assert assessment.ledger_sha256 is None
    assert assessment.bankable is False
    assert assessment.bankable_cost_certified is False
    assert assessment.independent_r3_approved is False
    assert assessment.verified_categories == ()
    assert assessment.missing_categories == REQUIRED_WBS_COST_CATEGORIES
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_enabled_with_receipt_and_no_submissions_emits_four_questions() -> None:
    receipt = _sample_receipt()
    assessment = evaluate_wbs_lifecycle_evidence(receipt=receipt, enabled=True)

    assert assessment.enabled is True
    assert assessment.price_basis_id == "BW-2026-Q4"
    assert assessment.ledger_sha256 == _SHA_C
    assert assessment.bankable is False
    assert assessment.bankable_cost_certified is False
    assert [q.question_id for q in assessment.owner_questions] == [
        "Q-WBS-01",
        "Q-WBS-02",
        "Q-WBS-03",
        "Q-WBS-04",
    ]
    assert all(
        q.blocking_reason == "missing_runtime_evidence"
        for q in assessment.owner_questions
    )


def test_unauthenticated_and_unapproved_submissions_remain_non_bankable() -> None:
    submissions = [
        _make_submission("capex", authenticated=False, owner_approved=True),
        _make_submission("opex_annual", authenticated=True, owner_approved=False),
        _make_submission("replacement"),
    ]
    assessment = evaluate_wbs_lifecycle_evidence(submissions, enabled=True)

    assert assessment.bankable is False
    assert assessment.bankable_cost_certified is False
    assert assessment.verified_categories == ("replacement",)
    assert assessment.missing_categories == (
        "capex",
        "opex_annual",
        "decommissioning",
    )
    reasons = {q.category: q.blocking_reason for q in assessment.owner_questions}
    assert reasons == {
        "capex": "unauthenticated_evidence",
        "opex_annual": "pending_owner_approval",
        "decommissioning": "missing_runtime_evidence",
    }


def test_all_four_verified_submissions_certify_without_r3_or_hold_withdrawal() -> None:
    submissions = [_make_submission(cat) for cat in REQUIRED_WBS_COST_CATEGORIES]
    assessment = evaluate_wbs_lifecycle_evidence(
        submissions, receipt=_sample_receipt(), enabled=True
    )

    assert assessment.bankable is True
    assert assessment.bankable_cost_certified is True
    assert assessment.independent_r3_approved is False
    assert assessment.verified_categories == REQUIRED_WBS_COST_CATEGORIES
    assert assessment.missing_categories == ()
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_submission_validation_and_receipt_refusals() -> None:
    with pytest.raises(ValueError, match="evidence_id"):
        WbsLifecycleEvidenceSubmission(
            category="capex",
            evidence_id=" ",
            vendor_or_source="EPC",
            path="a.pdf",
            locator="p.1",
            sha256=_SHA_C,
        )
    with pytest.raises(ValueError, match="vendor_or_source"):
        WbsLifecycleEvidenceSubmission(
            category="capex",
            evidence_id="EV-1",
            vendor_or_source=" ",
            path="a.pdf",
            locator="p.1",
            sha256=_SHA_C,
        )
    with pytest.raises(ValueError, match="path and locator"):
        WbsLifecycleEvidenceSubmission(
            category="capex",
            evidence_id="EV-1",
            vendor_or_source="EPC",
            path="",
            locator="p.1",
            sha256=_SHA_C,
        )
    with pytest.raises(ValueError, match="sha256"):
        WbsLifecycleEvidenceSubmission(
            category="capex",
            evidence_id="EV-1",
            vendor_or_source="EPC",
            path="a.pdf",
            locator="p.1",
            sha256="bad-hex",
        )
    with pytest.raises(ValueError, match="hold_notice"):
        _make_submission("capex", hold_notice=" ")
    with pytest.raises(ValueError, match="HOLD"):
        _make_submission("capex", hold_notice="HOLD lifted and F-5 cleared.")

    dup = [_make_submission("capex"), _make_submission("capex")]
    with pytest.raises(ValueError, match="Duplicate evidence submission category"):
        evaluate_wbs_lifecycle_evidence(dup, enabled=True)
    with pytest.raises(ValueError, match="WbsLifecycleCostReceipt"):
        evaluate_wbs_lifecycle_evidence(receipt="bad", enabled=True)  # type: ignore[arg-type]
