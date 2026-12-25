"""Tests for runtime ANN Q&A and POC feeder evidence-submission guard (#1075)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.grid.feeder_evidence_guard import (
    DEFAULT_ENABLED,
    SCHEMA_VERSION,
    CandidateFeederSubmission,
    FeederEvidenceGuardResult,
    FeederEvidenceReference,
    evaluate_feeder_evidence_guard,
    require_authenticated_feeder_for_finance,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_VALID_SHA = "a" * 64
_VALID_SHA_2 = "b" * 64


def _base_submission(**overrides: object) -> CandidateFeederSubmission:
    kwargs: dict[str, object] = {
        "run_id": "run-1075-001",
        "candidate_utility": "CEB",
        "poc_bus_or_feeder": "POC-132kV-Feeder-A",
        "export_cap_mw": 90.0,
        "qsts_timestep_hours": 0.25,
        "bess_pcs_mw": 40.32,
    }
    kwargs.update(overrides)
    return CandidateFeederSubmission(**kwargs)  # type: ignore[arg-type]


def test_default_off_guard_returns_inert_non_bankable_and_refuses_finance() -> None:
    assert DEFAULT_ENABLED is False
    sub = _base_submission()
    result = evaluate_feeder_evidence_guard(sub)

    assert result.schema_version == SCHEMA_VERSION
    assert result.status == "disabled_default_off"
    assert result.enabled is False
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert result.missing_requirements == ("guard_disabled_default_off",)
    assert [q.decision_id for q in result.owner_questions] == [
        "FD-01",
        "FD-02",
        "FD-03",
    ]

    with pytest.raises(PermissionError, match="disabled_default_off"):
        require_authenticated_feeder_for_finance(result)


def test_enabled_without_authenticated_feeder_holds_and_emits_owner_questions() -> None:
    synthetic_ref = FeederEvidenceReference(
        path="conf/synthetic_feeder_placeholder.yaml",
        locator="grid.qsts.feeder",
        sha256=_VALID_SHA,
        run_id="run-1075-001",
        evidence_class="synthetic_placeholder",
        authenticated_by_utility=False,
    )
    sub = _base_submission(enabled=True, evidence_refs=(synthetic_ref,))
    result = evaluate_feeder_evidence_guard(sub)

    assert result.status == "held_pending_authenticated_feeder"
    assert result.enabled is True
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.verified_evidence_sha256s == ()
    assert (
        "authenticated_utility_feeder_evidence_required" in result.missing_requirements
    )
    assert len(result.owner_questions) == 3

    serialized = result.to_dict()
    assert serialized["bankable"] is False
    assert serialized["hold_union"] == list(HOLD_UNION)
    assert len(serialized["digest_sha256"]) == 64

    with pytest.raises(PermissionError, match="held_pending_authenticated_feeder"):
        require_authenticated_feeder_for_finance(result)


def _authenticated_ref(path: object, sha256: str) -> FeederEvidenceReference:
    return FeederEvidenceReference(
        path=str(path),
        locator="feeder/Master.dss",
        sha256=sha256,
        run_id="run-1075-001",
        evidence_class="authenticated_utility_feeder",
        authenticated_by_utility=True,
    )


def test_a_matching_file_waits_for_the_evidence_review(tmp_path: Path) -> None:
    model = tmp_path / "Master.dss"
    model.write_bytes(b"New Circuit.utility")
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    ref = _authenticated_ref(model, digest)
    assert ref.to_dict()["authenticated_by_utility"] is True

    sub = _base_submission(
        enabled=True,
        evidence_refs=(ref,),
        narrative_summary="Screening QSTS run under active HOLD_UNION (F-5, #1110).",
    )
    result = evaluate_feeder_evidence_guard(sub)

    assert result.status == "held_pending_evidence_review"
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.missing_requirements == ("documented_evidence_review_decision",)
    assert result.verified_evidence_sha256s == (digest,)
    assert [q.decision_id for q in result.owner_questions] == ["FD-04"]
    with pytest.raises(PermissionError, match="held_pending_evidence_review"):
        require_authenticated_feeder_for_finance(result)

    # Deterministic replay produces identical digest
    assert evaluate_feeder_evidence_guard(sub).digest_sha256 == result.digest_sha256


def test_a_declared_flag_without_its_file_does_not_count(tmp_path: Path) -> None:
    good = tmp_path / "good.dss"
    good.write_bytes(b"New Circuit.utility")
    matching = _authenticated_ref(good, hashlib.sha256(good.read_bytes()).hexdigest())
    for bad in (
        _authenticated_ref("evidence/ceb_feeder_master.dss", _VALID_SHA_2),
        _authenticated_ref(tmp_path / "absent.dss", _VALID_SHA_2),
        _authenticated_ref(good, _VALID_SHA_2),
    ):
        # One good file does not carry a bad one with it.
        for refs in ((bad,), (matching, bad)):
            result = evaluate_feeder_evidence_guard(
                _base_submission(enabled=True, evidence_refs=refs)
            )
            assert result.status == "held_pending_authenticated_feeder"
            assert "evidence_file_missing_or_changed" in result.missing_requirements
            assert result.verified_evidence_sha256s == ()
            assert result.canonical_finance_eligible is False


def test_fail_closed_validation_and_hostile_controls() -> None:
    # Reject hold-withdrawal wording in narrative
    with pytest.raises(ValueError, match="active HOLD union"):
        _base_submission(narrative_summary="F-5 is lifted and outputs are bankable.")

    # Reject synthetic class claiming utility authentication
    with pytest.raises(ValueError, match="authenticated_utility_feeder"):
        FeederEvidenceReference(
            path="a.dss",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1075-001",
            evidence_class="synthetic_placeholder",
            authenticated_by_utility=True,
        )

    # Reject invalid sha256, unknown evidence_class, non-bool, empty string
    with pytest.raises(ValueError, match="64-character"):
        FeederEvidenceReference(
            path="a.dss",
            locator="x",
            sha256="bad",
            run_id="run-1075-001",
            evidence_class="test_fixture",
        )
    with pytest.raises(ValueError, match="evidence_class"):
        FeederEvidenceReference(
            path="a.dss",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1075-001",
            evidence_class="unknown_class",
        )
    with pytest.raises(ValueError, match="boolean"):
        FeederEvidenceReference(
            path="a.dss",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1075-001",
            evidence_class="test_fixture",
            authenticated_by_utility=1,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="non-empty string"):
        _base_submission(run_id="   ")

    # Reject bool/NaN/negative numbers and wrong ref type
    with pytest.raises(ValueError, match="finite number"):
        _base_submission(export_cap_mw=True)
    with pytest.raises(ValueError, match="finite"):
        _base_submission(export_cap_mw=float("nan"))
    with pytest.raises(ValueError, match="> 0"):
        _base_submission(qsts_timestep_hours=0.0)
    with pytest.raises(ValueError, match=">= 0"):
        _base_submission(bess_pcs_mw=-1.0)
    with pytest.raises(ValueError, match="must be a string"):
        _base_submission(narrative_summary=123)
    with pytest.raises(ValueError, match="FeederEvidenceReference"):
        _base_submission(evidence_refs=("not-a-ref",))

    # Reject same-run binding mismatch
    mismatched_ref = FeederEvidenceReference(
        path="a.dss",
        locator="x",
        sha256=_VALID_SHA,
        run_id="other-run",
        evidence_class="test_fixture",
    )
    with pytest.raises(ValueError, match="does not match submission.run_id"):
        evaluate_feeder_evidence_guard(
            _base_submission(evidence_refs=(mismatched_ref,))
        )

    # Reject wrong types passed to public entrypoints
    with pytest.raises(TypeError, match="CandidateFeederSubmission"):
        evaluate_feeder_evidence_guard("bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="FeederEvidenceGuardResult"):
        require_authenticated_feeder_for_finance(
            FeederEvidenceGuardResult.__name__  # type: ignore[arg-type]
        )
