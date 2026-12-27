"""Tests for finance.bess_contract_evidence_guard (#2062)."""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.run_identity import HOLD_UNION
from finance.bess_contract_evidence_guard import (
    GATE_ID,
    REQUIRED_BESS_EVIDENCE_CATEGORIES,
    BessContractEvidenceSubmission,
    evaluate_bess_contract_evidence,
)
from finance.bess_contract_profiles import load_bess_contract_profile
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA_A = "a" * 64


def _make_submission(
    category: str,
    *,
    authenticated: bool = True,
    owner_approved: bool = True,
    hold_notice: str = "Preserves F-5, #1110, v15.6.1, HOLD-79-80, and TEST-02 NOT_READY.",
) -> BessContractEvidenceSubmission:
    return BessContractEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        resolution_summary=f"Resolved {category} via executed addendum",
        authority_source="CEB Signed Addendum",
        path="evidence/bess/ceb_addendum.pdf",
        locator="Clause 4.2",
        sha256=_SHA_A,
        authenticated=authenticated,
        owner_approved=owner_approved,
        hold_notice=hold_notice,
    )


def test_default_off_returns_non_bankable_without_questions() -> None:
    assessment = evaluate_bess_contract_evidence()

    assert assessment.enabled is False
    assert assessment.profile_id == "ceb_2025_addendum2"
    assert assessment.bankable is False
    assert assessment.settlement_qualified is False
    assert assessment.independent_r3_approved is False
    assert assessment.verified_categories == ()
    assert assessment.missing_categories == REQUIRED_BESS_EVIDENCE_CATEGORIES
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_enabled_without_submissions_emits_four_owner_questions() -> None:
    profile = load_bess_contract_profile("nso_2026_250mw")
    assessment = evaluate_bess_contract_evidence(profile, enabled=True)

    assert assessment.enabled is True
    assert assessment.profile_id == "nso_2026_250mw"
    assert assessment.bankable is False
    assert assessment.settlement_qualified is False
    assert [q.question_id for q in assessment.owner_questions] == [
        "Q-BESS-01",
        "Q-BESS-02",
        "Q-BESS-03",
        "Q-BESS-04",
    ]
    assert all(
        q.blocking_reason == "missing_runtime_evidence"
        for q in assessment.owner_questions
    )


def _make_registered_submission(
    repo: EvidenceRepository,
    category: str,
    *,
    profile_id: str = "ceb_2025_addendum2",
) -> BessContractEvidenceSubmission:
    profile = load_bess_contract_profile(profile_id)
    summary = f"Resolved {category} via executed addendum"
    authority = "CEB Signed Addendum"
    locator = "Clause 4.2"
    path, digest = repo.add_record(
        gate=GATE_ID,
        evidence_key=category,
        claims={
            "profile_id": profile.profile_id,
            "tender_number": profile.tender_number,
            "locator": locator,
            "authority_source": authority,
            "resolution_summary": summary,
        },
    )
    return BessContractEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        resolution_summary=summary,
        authority_source=authority,
        path=path,
        locator=locator,
        sha256=digest,
        authenticated=True,
        owner_approved=True,
    )


def test_unauthenticated_and_unapproved_submissions_remain_non_bankable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = use_evidence_repository(monkeypatch, tmp_path)
    submissions = [
        _make_submission(
            "ceb_cap_interaction", authenticated=False, owner_approved=True
        ),
        _make_submission(
            "first_year_storage_basis", authenticated=True, owner_approved=False
        ),
        _make_registered_submission(repo, "annual_reconciliation_details"),
    ]
    assessment = evaluate_bess_contract_evidence(submissions=submissions, enabled=True)

    assert assessment.bankable is False
    assert assessment.settlement_qualified is False
    assert assessment.verified_categories == ("annual_reconciliation_details",)
    assert assessment.missing_categories == (
        "ceb_cap_interaction",
        "first_year_storage_basis",
        "grte_source_precedence",
    )
    reasons = {q.category: q.blocking_reason for q in assessment.owner_questions}
    assert reasons == {
        "ceb_cap_interaction": "unauthenticated_evidence",
        "first_year_storage_basis": "pending_owner_approval",
        "grte_source_precedence": "missing_runtime_evidence",
    }


def test_all_four_verified_submissions_qualify_without_r3_or_hold_withdrawal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Caller-asserted DTOs without registered #2062 records fail closed (#2679).
    unreg = [_make_submission(cat) for cat in REQUIRED_BESS_EVIDENCE_CATEGORIES]
    unreg_assessment = evaluate_bess_contract_evidence(submissions=unreg, enabled=True)
    assert unreg_assessment.bankable is False
    assert unreg_assessment.settlement_qualified is False
    assert unreg_assessment.verified_categories == ()

    repo = use_evidence_repository(monkeypatch, tmp_path)
    submissions = [
        _make_registered_submission(repo, cat)
        for cat in REQUIRED_BESS_EVIDENCE_CATEGORIES
    ]
    assessment = evaluate_bess_contract_evidence(submissions=submissions, enabled=True)

    assert assessment.bankable is False
    assert assessment.settlement_qualified is True
    assert assessment.independent_r3_approved is False
    assert assessment.verified_categories == REQUIRED_BESS_EVIDENCE_CATEGORIES
    assert assessment.missing_categories == ()
    assert assessment.owner_questions == ()
    assert assessment.holds_preserved == HOLD_UNION


def test_submission_validation_and_duplicate_category_refusals() -> None:
    with pytest.raises(ValueError, match="resolution_summary"):
        BessContractEvidenceSubmission(
            category="ceb_cap_interaction",
            resolution_summary=" ",
            authority_source="CEB",
            path="a.pdf",
            locator="p.1",
            sha256=_SHA_A,
        )
    with pytest.raises(ValueError, match="authority_source"):
        BessContractEvidenceSubmission(
            category="ceb_cap_interaction",
            resolution_summary="ok",
            authority_source=" ",
            path="a.pdf",
            locator="p.1",
            sha256=_SHA_A,
        )
    with pytest.raises(ValueError, match="path and locator"):
        BessContractEvidenceSubmission(
            category="ceb_cap_interaction",
            resolution_summary="ok",
            authority_source="CEB",
            path="",
            locator="p.1",
            sha256=_SHA_A,
        )
    with pytest.raises(ValueError, match="sha256"):
        BessContractEvidenceSubmission(
            category="ceb_cap_interaction",
            resolution_summary="ok",
            authority_source="CEB",
            path="a.pdf",
            locator="p.1",
            sha256="not-hex",
        )
    with pytest.raises(ValueError, match="hold_notice"):
        _make_submission("ceb_cap_interaction", hold_notice="  ")
    with pytest.raises(ValueError, match="HOLD"):
        _make_submission(
            "ceb_cap_interaction",
            hold_notice="HOLD lifted and F-5 cleared.",
        )

    dup = [
        _make_submission("ceb_cap_interaction"),
        _make_submission("ceb_cap_interaction"),
    ]
    with pytest.raises(ValueError, match="Duplicate evidence submission category"):
        evaluate_bess_contract_evidence(submissions=dup, enabled=True)
    with pytest.raises(ValueError, match="BessContractProfile"):
        evaluate_bess_contract_evidence(profile="bad", enabled=True)  # type: ignore[arg-type]
