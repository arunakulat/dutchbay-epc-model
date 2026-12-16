"""Tests for app.ops.p01_recovery_evidence_guard (#1158)."""

from __future__ import annotations

import pytest

from analytics.run_identity import HOLD_UNION
from app.ops.p01_recovery_evidence_guard import (
    REQUIRED_P01_RECOVERY_CATEGORIES,
    P01RecoveryEvidenceSubmission,
    evaluate_p01_recovery_evidence,
)

_COMMIT_SHA = "3b8c370f5bdb1258ed4d109dbc1fcfdb03b17b1b"
_SHA_D = "d" * 64


def _make_submission(
    category: str,
    *,
    authenticated: bool = True,
    owner_approved: bool = True,
    hold_notice: str = (
        "release_status: HOLD. Preserves F-5, #1110, v15.6.1, HOLD-79-80, "
        "and TEST-02 NOT_READY."
    ),
) -> P01RecoveryEvidenceSubmission:
    return P01RecoveryEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        reviewer_id="independent-assurance-reviewer-01",
        tested_commit_sha=_COMMIT_SHA,
        artifact_root_sha256=_SHA_D,
        path="evidence/p01/clean_room_result.json",
        locator=category,
        sha256=_SHA_D,
        authenticated=authenticated,
        owner_approved=owner_approved,
        hold_notice=hold_notice,
    )


def test_default_off_returns_non_verified_hold_without_questions() -> None:
    assessment = evaluate_p01_recovery_evidence()

    assert assessment.enabled is False
    assert assessment.bankable is False
    assert assessment.checkpoint_recovery_verified is False
    assert assessment.release_status == "HOLD"
    assert assessment.verified_categories == ()
    assert assessment.missing_categories == REQUIRED_P01_RECOVERY_CATEGORIES
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_enabled_without_submissions_emits_four_questions() -> None:
    assessment = evaluate_p01_recovery_evidence(enabled=True)

    assert assessment.enabled is True
    assert assessment.bankable is False
    assert assessment.checkpoint_recovery_verified is False
    assert assessment.release_status == "HOLD"
    assert [q.question_id for q in assessment.owner_questions] == [
        "Q-P01-01",
        "Q-P01-02",
        "Q-P01-03",
        "Q-P01-04",
    ]
    assert all(
        q.blocking_reason == "missing_runtime_evidence"
        for q in assessment.owner_questions
    )


def test_unauthenticated_and_unapproved_submissions_remain_unverified() -> None:
    submissions = [
        _make_submission(
            "reviewer_independence_and_pin",
            authenticated=False,
            owner_approved=True,
        ),
        _make_submission(
            "portable_materialization_and_manifests",
            authenticated=True,
            owner_approved=False,
        ),
        _make_submission("controlled_pack_validation_and_hold"),
    ]
    assessment = evaluate_p01_recovery_evidence(submissions, enabled=True)

    assert assessment.bankable is False
    assert assessment.checkpoint_recovery_verified is False
    assert assessment.verified_categories == ("controlled_pack_validation_and_hold",)
    assert assessment.missing_categories == (
        "reviewer_independence_and_pin",
        "portable_materialization_and_manifests",
        "negative_control_missing_input",
    )
    reasons = {q.category: q.blocking_reason for q in assessment.owner_questions}
    assert reasons == {
        "reviewer_independence_and_pin": "unauthenticated_evidence",
        "portable_materialization_and_manifests": "pending_owner_approval",
        "negative_control_missing_input": "missing_runtime_evidence",
    }


def test_all_four_verified_submissions_verify_recovery_keeping_hold() -> None:
    submissions = [_make_submission(cat) for cat in REQUIRED_P01_RECOVERY_CATEGORIES]
    assessment = evaluate_p01_recovery_evidence(submissions, enabled=True)

    assert assessment.checkpoint_recovery_verified is True
    assert assessment.bankable is False
    assert assessment.release_status == "HOLD"
    assert assessment.verified_categories == REQUIRED_P01_RECOVERY_CATEGORIES
    assert assessment.missing_categories == ()
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_submission_validation_and_duplicate_category_refusals() -> None:
    with pytest.raises(ValueError, match="reviewer_id"):
        P01RecoveryEvidenceSubmission(
            category="reviewer_independence_and_pin",
            reviewer_id=" ",
            tested_commit_sha=_COMMIT_SHA,
            artifact_root_sha256=_SHA_D,
            path="a.json",
            locator="r1",
            sha256=_SHA_D,
        )
    with pytest.raises(ValueError, match="tested_commit_sha"):
        P01RecoveryEvidenceSubmission(
            category="reviewer_independence_and_pin",
            reviewer_id="rev-1",
            tested_commit_sha="short",
            artifact_root_sha256=_SHA_D,
            path="a.json",
            locator="r1",
            sha256=_SHA_D,
        )
    with pytest.raises(ValueError, match="artifact_root_sha256"):
        P01RecoveryEvidenceSubmission(
            category="reviewer_independence_and_pin",
            reviewer_id="rev-1",
            tested_commit_sha=_COMMIT_SHA,
            artifact_root_sha256="bad",
            path="a.json",
            locator="r1",
            sha256=_SHA_D,
        )
    with pytest.raises(ValueError, match="path and locator"):
        P01RecoveryEvidenceSubmission(
            category="reviewer_independence_and_pin",
            reviewer_id="rev-1",
            tested_commit_sha=_COMMIT_SHA,
            artifact_root_sha256=_SHA_D,
            path="",
            locator="r1",
            sha256=_SHA_D,
        )
    with pytest.raises(ValueError, match="sha256"):
        P01RecoveryEvidenceSubmission(
            category="reviewer_independence_and_pin",
            reviewer_id="rev-1",
            tested_commit_sha=_COMMIT_SHA,
            artifact_root_sha256=_SHA_D,
            path="a.json",
            locator="r1",
            sha256="bad",
        )
    with pytest.raises(ValueError, match="hold_notice"):
        _make_submission("reviewer_independence_and_pin", hold_notice=" ")
    with pytest.raises(ValueError, match="HOLD"):
        _make_submission(
            "reviewer_independence_and_pin",
            hold_notice="HOLD lifted and F-5 cleared.",
        )

    dup = [
        _make_submission("reviewer_independence_and_pin"),
        _make_submission("reviewer_independence_and_pin"),
    ]
    with pytest.raises(ValueError, match="Duplicate evidence submission category"):
        evaluate_p01_recovery_evidence(dup, enabled=True)
