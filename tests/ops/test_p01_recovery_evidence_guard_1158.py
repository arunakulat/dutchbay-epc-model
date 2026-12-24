"""Tests for app.ops.p01_recovery_evidence_guard (#1158)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from analytics.run_identity import HOLD_UNION
from app.ops.p01_recovery_evidence_guard import (
    GATE_ID,
    REQUIRED_P01_RECOVERY_CATEGORIES,
    P01RecoveryEvidenceSubmission,
    evaluate_p01_recovery_evidence,
)
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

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


def _make_bound_submission(
    repository: EvidenceRepository, category: str
) -> P01RecoveryEvidenceSubmission:
    item = _make_submission(category)
    path, digest = repository.add_record(
        gate=GATE_ID,
        evidence_key=category,
        claims={
            "reviewer_id": item.reviewer_id,
            "tested_commit_sha": item.tested_commit_sha,
            "artifact_root_sha256": item.artifact_root_sha256,
            "locator": item.locator,
        },
    )
    return replace(item, path=path, sha256=digest)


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


def test_unauthenticated_and_unapproved_submissions_remain_unverified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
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
        _make_bound_submission(repository, "controlled_pack_validation_and_hold"),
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


def test_four_declared_submissions_without_records_verify_nothing() -> None:
    """The #2679 reproduction, run against the real repository and register."""
    real = Path(__file__).resolve().parents[2] / "AGENTS.md"
    cases = {
        "evidence_digest_is_placeholder": {},
        "evidence_record_missing": {
            "sha256": hashlib.sha256(b"not the declared record").hexdigest()
        },
        "evidence_record_not_registered": {
            "path": "AGENTS.md",
            "sha256": hashlib.sha256(real.read_bytes()).hexdigest(),
        },
    }
    for reason, change in cases.items():
        submissions = [
            replace(_make_submission(cat), **change)
            for cat in REQUIRED_P01_RECOVERY_CATEGORIES
        ]
        assessment = evaluate_p01_recovery_evidence(submissions, enabled=True)

        assert assessment.checkpoint_recovery_verified is False
        assert assessment.bankable is False
        assert assessment.verified_categories == ()
        assert assessment.missing_categories == REQUIRED_P01_RECOVERY_CATEGORIES
        assert len(assessment.owner_questions) == 4
        assert all(
            q.blocking_reason == f"{reason}:{submissions[0].path}"
            for q in assessment.owner_questions
        )


@pytest.mark.parametrize(
    "change",
    [
        {"artifact_root_sha256": "5" * 64},
        {"locator": "elsewhere"},
    ],
)
def test_record_counts_only_for_the_facts_it_states(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: dict[str, str]
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    bound = [
        _make_bound_submission(repository, cat)
        for cat in REQUIRED_P01_RECOVERY_CATEGORIES
    ]
    altered = [replace(bound[0], **change), *bound[1:]]
    assessment = evaluate_p01_recovery_evidence(altered, enabled=True)

    assert assessment.checkpoint_recovery_verified is False
    assert assessment.missing_categories == (REQUIRED_P01_RECOVERY_CATEGORIES[0],)
    assert assessment.owner_questions[0].blocking_reason == (
        f"evidence_record_contradicts_claim:{bound[0].path}:{next(iter(change))}"
    )


def test_relabelled_or_hand_built_assessments_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    submissions = [
        _make_bound_submission(repository, cat)
        for cat in REQUIRED_P01_RECOVERY_CATEGORIES
    ]
    genuine = evaluate_p01_recovery_evidence(submissions, enabled=True)
    partial = evaluate_p01_recovery_evidence(submissions[:3], enabled=True)
    empty = evaluate_p01_recovery_evidence(enabled=True)
    first = genuine.bound_evidence[0]
    other_commit = replace(
        first,
        claims=tuple(
            sorted({**dict(first.claims), "tested_commit_sha": "4" * 40}.items())
        ),
    )
    for change in (
        lambda: replace(empty, checkpoint_recovery_verified=True),
        lambda: replace(empty, verified_categories=REQUIRED_P01_RECOVERY_CATEGORIES),
        lambda: replace(partial, checkpoint_recovery_verified=True),
        lambda: replace(genuine, enabled=False),
        lambda: replace(genuine, checkpoint_recovery_verified=False),
        lambda: replace(genuine, checkpoint_recovery_verified=1),
        lambda: replace(genuine, bankable=True),
        lambda: replace(empty, bankable=True),
        lambda: replace(empty, holds_preserved=()),
        lambda: replace(empty, release_status="RELEASED"),
        lambda: replace(empty, missing_categories=()),
        lambda: replace(empty, owner_questions=()),
        lambda: replace(empty, enabled=1),
        lambda: replace(
            genuine, bound_evidence=(other_commit, *genuine.bound_evidence[1:])
        ),
        lambda: replace(
            partial,
            bound_evidence=(other_commit,),
            verified_categories=partial.verified_categories[:1],
        ),
    ):
        with pytest.raises(ValueError, match="assessment"):
            change()

    mixed = [replace(submissions[0], tested_commit_sha="4" * 40), *submissions[1:]]
    with pytest.raises(ValueError, match="share one tested_commit_sha"):
        evaluate_p01_recovery_evidence(mixed, enabled=True)
    mixed = [replace(submissions[0], reviewer_id="someone-else"), *submissions[1:]]
    with pytest.raises(ValueError, match="share one reviewer_id"):
        evaluate_p01_recovery_evidence(mixed, enabled=True)


def test_four_registered_submissions_verify_recovery_keeping_hold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    submissions = [
        _make_bound_submission(repository, cat)
        for cat in REQUIRED_P01_RECOVERY_CATEGORIES
    ]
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
