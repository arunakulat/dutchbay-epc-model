"""Tests for app.ops.steward_endpoint_guard (#2268)."""

from __future__ import annotations

import pytest

from analytics.run_identity import HOLD_UNION
from app.ops.steward_endpoint_guard import (
    REQUIRED_STEWARD_ENDPOINT_CATEGORIES,
    StewardEndpointEvidenceSubmission,
    evaluate_steward_endpoint_qualification,
)

_SHA_B = "b" * 64


def _make_submission(
    category: str,
    *,
    authenticated: bool = True,
    owner_approved: bool = True,
    hold_notice: str = (
        "Preserves F-5, #1110, v15.6.1, HOLD-79-80, and TEST-02 NOT_READY."
    ),
) -> StewardEndpointEvidenceSubmission:
    return StewardEndpointEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        endpoint_identity="role-c-claude-local-v1",
        verification_summary=f"Verified {category} against live endpoint",
        path="evidence/steward/role_c_live.json",
        locator="receipt_01",
        sha256=_SHA_B,
        authenticated=authenticated,
        owner_approved=owner_approved,
        hold_notice=hold_notice,
    )


def test_default_off_returns_non_activated_without_questions() -> None:
    assessment = evaluate_steward_endpoint_qualification()

    assert assessment.enabled is False
    assert assessment.production_activated is False
    assert assessment.recovery_invariants_ok is True
    assert assessment.verified_categories == ()
    assert assessment.missing_categories == REQUIRED_STEWARD_ENDPOINT_CATEGORIES
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_enabled_without_submissions_emits_four_owner_questions() -> None:
    assessment = evaluate_steward_endpoint_qualification(enabled=True)

    assert assessment.enabled is True
    assert assessment.production_activated is False
    assert [q.question_id for q in assessment.owner_questions] == [
        "Q-STEW-01",
        "Q-STEW-02",
        "Q-STEW-03",
        "Q-STEW-04",
    ]
    assert all(
        q.blocking_reason == "missing_runtime_evidence"
        for q in assessment.owner_questions
    )


def test_unauthenticated_and_unapproved_submissions_remain_non_activated() -> None:
    submissions = [
        _make_submission(
            "authenticated_recipient_identity",
            authenticated=False,
            owner_approved=True,
        ),
        _make_submission(
            "recipient_bound_wake_ack",
            authenticated=True,
            owner_approved=False,
        ),
        _make_submission("source_boundary_isolation"),
    ]
    assessment = evaluate_steward_endpoint_qualification(submissions, enabled=True)

    assert assessment.production_activated is False
    assert assessment.verified_categories == ("source_boundary_isolation",)
    assert assessment.missing_categories == (
        "authenticated_recipient_identity",
        "recipient_bound_wake_ack",
        "external_busy_atomic_custody",
    )
    reasons = {q.category: q.blocking_reason for q in assessment.owner_questions}
    assert reasons == {
        "authenticated_recipient_identity": "unauthenticated_evidence",
        "recipient_bound_wake_ack": "pending_owner_approval",
        "external_busy_atomic_custody": "missing_runtime_evidence",
    }


def test_all_four_verified_submissions_activate_with_holds_preserved() -> None:
    submissions = [
        _make_submission(cat) for cat in REQUIRED_STEWARD_ENDPOINT_CATEGORIES
    ]
    assessment = evaluate_steward_endpoint_qualification(submissions, enabled=True)

    assert assessment.production_activated is True
    assert assessment.recovery_invariants_ok is True
    assert assessment.verified_categories == REQUIRED_STEWARD_ENDPOINT_CATEGORIES
    assert assessment.missing_categories == ()
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_recovery_invariant_and_submission_refusals() -> None:
    with pytest.raises(ValueError, match="recovery invariants"):
        evaluate_steward_endpoint_qualification(
            enabled=True, stale_running_quarantined=False
        )
    with pytest.raises(ValueError, match="recovery invariants"):
        evaluate_steward_endpoint_qualification(
            enabled=True, ambiguous_blocks_overtaking=False
        )
    with pytest.raises(ValueError, match="recovery invariants"):
        evaluate_steward_endpoint_qualification(enabled=True, busy_exit_code=1)

    with pytest.raises(ValueError, match="endpoint_identity"):
        StewardEndpointEvidenceSubmission(
            category="authenticated_recipient_identity",
            endpoint_identity=" ",
            verification_summary="ok",
            path="a.json",
            locator="r1",
            sha256=_SHA_B,
        )
    with pytest.raises(ValueError, match="verification_summary"):
        StewardEndpointEvidenceSubmission(
            category="authenticated_recipient_identity",
            endpoint_identity="role-c",
            verification_summary=" ",
            path="a.json",
            locator="r1",
            sha256=_SHA_B,
        )
    with pytest.raises(ValueError, match="path and locator"):
        StewardEndpointEvidenceSubmission(
            category="authenticated_recipient_identity",
            endpoint_identity="role-c",
            verification_summary="ok",
            path="",
            locator="r1",
            sha256=_SHA_B,
        )
    with pytest.raises(ValueError, match="sha256"):
        StewardEndpointEvidenceSubmission(
            category="authenticated_recipient_identity",
            endpoint_identity="role-c",
            verification_summary="ok",
            path="a.json",
            locator="r1",
            sha256="bad-hex",
        )
    with pytest.raises(ValueError, match="hold_notice"):
        _make_submission("authenticated_recipient_identity", hold_notice=" ")
    with pytest.raises(ValueError, match="HOLD"):
        _make_submission(
            "authenticated_recipient_identity",
            hold_notice="HOLD lifted and F-5 cleared.",
        )

    dup = [
        _make_submission("authenticated_recipient_identity"),
        _make_submission("authenticated_recipient_identity"),
    ]
    with pytest.raises(ValueError, match="Duplicate evidence submission category"):
        evaluate_steward_endpoint_qualification(dup, enabled=True)
