"""Tests for runtime ANN Q&A and MMRA / multi-tier lock-up evidence guard (#1400)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.mmra_lockup_evidence_guard import (
    DEFAULT_ENABLED,
    GATE_ID,
    REVIEW_EVIDENCE_KEY,
    SCHEMA_VERSION,
    CandidateMmraLockupSubmission,
    MmraLockupEvidenceGuardResult,
    MmraLockupEvidenceReference,
    evaluate_mmra_lockup_evidence_guard,
    require_authenticated_mmra_lockup_for_finance,
)
from tests._audit_evidence import use_evidence_repository

_VALID_SHA = "e" * 64
_VALID_SHA_2 = "f" * 64


def _base_submission(**overrides: object) -> CandidateMmraLockupSubmission:
    kwargs: dict[str, object] = {
        "run_id": "run-1400-001",
        "facility_name": "Senior-Debt-Tranche-A",
        "mmra_target_usd": 3_500_000.0,
        "mmra_funding_source": "cfads_waterfall",
        "soft_lockup_dscr": 1.15,
        "hard_lockup_dscr": 1.25,
        "multi_year_cure_years": 2,
    }
    kwargs.update(overrides)
    return CandidateMmraLockupSubmission(**kwargs)  # type: ignore[arg-type]


def test_default_off_guard_returns_inert_non_bankable_and_refuses_finance() -> None:
    assert DEFAULT_ENABLED is False
    sub = _base_submission()
    result = evaluate_mmra_lockup_evidence_guard(sub)

    assert result.schema_version == SCHEMA_VERSION
    assert result.status == "disabled_default_off"
    assert result.enabled is False
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert result.missing_requirements == ("guard_disabled_default_off",)
    assert [q.decision_id for q in result.owner_questions] == [
        "MM-01",
        "MM-02",
        "MM-03",
    ]

    with pytest.raises(PermissionError, match="disabled_default_off"):
        require_authenticated_mmra_lockup_for_finance(result)


def test_enabled_without_authenticated_term_sheet_holds_and_emits_questions() -> None:
    synthetic_ref = MmraLockupEvidenceReference(
        path="conf/synthetic_mmra.yaml",
        locator="Financing_Terms.mmra",
        sha256=_VALID_SHA,
        run_id="run-1400-001",
        evidence_class="synthetic_placeholder",
        authenticated_by_lender=False,
    )
    sub = _base_submission(enabled=True, evidence_refs=(synthetic_ref,))
    result = evaluate_mmra_lockup_evidence_guard(sub)

    assert result.status == "held_pending_authenticated_term_sheet"
    assert result.enabled is True
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.verified_evidence_sha256s == ()
    assert (
        "authenticated_lender_term_sheet_evidence_required"
        in result.missing_requirements
    )
    assert len(result.owner_questions) == 3

    serialized = result.to_dict()
    assert serialized["bankable"] is False
    assert serialized["hold_union"] == list(HOLD_UNION)
    assert len(serialized["digest_sha256"]) == 64

    with pytest.raises(PermissionError, match="held_pending_authenticated_term_sheet"):
        require_authenticated_mmra_lockup_for_finance(result)


def test_authenticated_lender_term_sheet_qualifies_while_preserving_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    term_sheet = tmp_path / "lender_term_sheet_mmra.pdf"
    term_sheet.write_bytes(b"Signed Senior Debt Tranche A Term Sheet Clause 14 MMRA")
    real_sha = hashlib.sha256(term_sheet.read_bytes()).hexdigest()

    auth_ref = MmraLockupEvidenceReference(
        path=str(term_sheet),
        locator="clause_14_mmra_lockup",
        sha256=real_sha,
        run_id="run-1400-001",
        evidence_class="authenticated_lender_term_sheet",
        authenticated_by_lender=True,
    )
    assert auth_ref.to_dict()["authenticated_by_lender"] is True

    # Without registered #1400 review record, verified file stays held_pending_evidence_review (#2679).
    pending_sub = _base_submission(
        enabled=True,
        evidence_refs=(auth_ref,),
        narrative_summary="MMRA and lock-up screening run under active HOLD_UNION (#1110, v15.6.1).",
    )
    pending_res = evaluate_mmra_lockup_evidence_guard(pending_sub)
    assert pending_res.status == "held_pending_evidence_review"
    assert pending_res.canonical_finance_eligible is False
    assert pending_res.verified_evidence_sha256s == (real_sha,)
    with pytest.raises(PermissionError, match="held_pending_evidence_review"):
        require_authenticated_mmra_lockup_for_finance(pending_res)

    repo = use_evidence_repository(monkeypatch, tmp_path / "mmra_repo")
    rev_path, rev_sha = repo.add_record(
        gate=GATE_ID,
        evidence_key=REVIEW_EVIDENCE_KEY,
        claims={
            "run_id": "run-1400-001",
            "facility_name": "Senior-Debt-Tranche-A",
            "mmra_funding_source": "cfads_waterfall",
            "multi_year_cure_years": 2,
            "verified_term_sheet_sha256s": real_sha,
        },
    )

    sub = _base_submission(
        enabled=True,
        evidence_refs=(auth_ref,),
        narrative_summary="MMRA and lock-up screening run under active HOLD_UNION (#1110, v15.6.1).",
        review_record_path=rev_path,
        review_record_sha256=rev_sha,
    )
    result = evaluate_mmra_lockup_evidence_guard(sub)

    assert result.status == "qualified_runtime_mmra_lockup"
    assert result.bankable is False
    assert result.canonical_finance_eligible is True
    assert result.hold_union == HOLD_UNION
    assert result.missing_requirements == ()
    assert result.verified_evidence_sha256s == (real_sha,)
    assert [q.decision_id for q in result.owner_questions] == ["MM-04"]

    require_authenticated_mmra_lockup_for_finance(result)
    assert (
        evaluate_mmra_lockup_evidence_guard(sub).digest_sha256 == result.digest_sha256
    )


def test_fail_closed_validation_and_hostile_controls() -> None:
    # Reject hard_lockup_dscr < soft_lockup_dscr
    with pytest.raises(ValueError, match="hard_lockup_dscr must be >="):
        _base_submission(soft_lockup_dscr=1.30, hard_lockup_dscr=1.15)

    # Reject unknown funding source
    with pytest.raises(ValueError, match="mmra_funding_source"):
        _base_submission(mmra_funding_source="equity_guess")

    # Reject hold-withdrawal wording in narrative
    with pytest.raises(ValueError, match="active HOLD union"):
        _base_submission(narrative_summary="F-5 is lifted and outputs are bankable.")

    # Reject synthetic class claiming lender authentication
    with pytest.raises(ValueError, match="authenticated_lender_term_sheet"):
        MmraLockupEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1400-001",
            evidence_class="synthetic_placeholder",
            authenticated_by_lender=True,
        )

    # Reject invalid sha256, unknown evidence_class, non-bool, empty string
    with pytest.raises(ValueError, match="64-character"):
        MmraLockupEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256="bad",
            run_id="run-1400-001",
            evidence_class="test_fixture",
        )
    with pytest.raises(ValueError, match="evidence_class"):
        MmraLockupEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1400-001",
            evidence_class="unknown_class",
        )
    with pytest.raises(ValueError, match="boolean"):
        MmraLockupEvidenceReference(
            path="a.pdf",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1400-001",
            evidence_class="test_fixture",
            authenticated_by_lender=1,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="non-empty string"):
        _base_submission(run_id="   ")

    # Reject bool/NaN/negative numbers, invalid cure years, wrong ref type
    with pytest.raises(ValueError, match="finite number"):
        _base_submission(mmra_target_usd=True)
    with pytest.raises(ValueError, match="finite"):
        _base_submission(mmra_target_usd=float("nan"))
    with pytest.raises(ValueError, match=">= 0"):
        _base_submission(mmra_target_usd=-1.0)
    with pytest.raises(ValueError, match="> 0"):
        _base_submission(soft_lockup_dscr=0.0)
    with pytest.raises(ValueError, match="positive integer"):
        _base_submission(multi_year_cure_years=0)
    with pytest.raises(ValueError, match="must be a string"):
        _base_submission(narrative_summary=123)
    with pytest.raises(ValueError, match="MmraLockupEvidenceReference"):
        _base_submission(evidence_refs=("not-a-ref",))

    # Reject same-run binding mismatch
    mismatched_ref = MmraLockupEvidenceReference(
        path="a.pdf",
        locator="x",
        sha256=_VALID_SHA,
        run_id="other-run",
        evidence_class="test_fixture",
    )
    with pytest.raises(ValueError, match="does not match submission.run_id"):
        evaluate_mmra_lockup_evidence_guard(
            _base_submission(evidence_refs=(mismatched_ref,))
        )

    # Reject wrong types passed to public entrypoints
    with pytest.raises(TypeError, match="CandidateMmraLockupSubmission"):
        evaluate_mmra_lockup_evidence_guard("bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="MmraLockupEvidenceGuardResult"):
        require_authenticated_mmra_lockup_for_finance(
            MmraLockupEvidenceGuardResult.__name__  # type: ignore[arg-type]
        )
