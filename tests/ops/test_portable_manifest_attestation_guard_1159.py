"""Tests for runtime ANN Q&A and P01 portable-manifest attestation guard (#1159)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.ops.portable_manifest_attestation_guard import (
    DEFAULT_ENABLED,
    EVIDENCE_KEY,
    GATE_ID,
    SCHEMA_VERSION,
    CandidatePortableManifestSubmission,
    PortableManifestAttestationGuardResult,
    PortableManifestAttestationReference,
    evaluate_portable_manifest_attestation_guard,
    require_independent_manifest_attestation_for_reliance,
)
from tests._audit_evidence import use_evidence_repository

_VALID_SHA = "1" * 64
_REAL_SHA = hashlib.sha256(b"not the declared record").hexdigest()
_ROOT = Path(__file__).resolve().parents[2]


def _base_submission(**overrides: object) -> CandidatePortableManifestSubmission:
    kwargs: dict[str, object] = {
        "run_id": "run-1159-001",
        "manifest_id": "NSO-CORPUS-MANIFEST-01",
        "producer_id": "producer-role-b",
        "declared_artifact_count": 52,
        "parent_manifest_sha256": _VALID_SHA,
    }
    kwargs.update(overrides)
    return CandidatePortableManifestSubmission(**kwargs)  # type: ignore[arg-type]


def test_default_off_guard_returns_inert_non_bankable_and_refuses_reliance() -> None:
    assert DEFAULT_ENABLED is False
    sub = _base_submission()
    result = evaluate_portable_manifest_attestation_guard(sub)

    assert result.schema_version == SCHEMA_VERSION
    assert result.status == "disabled_default_off"
    assert result.enabled is False
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert result.missing_requirements == ("guard_disabled_default_off",)
    assert [q.decision_id for q in result.owner_questions] == [
        "P01-01",
        "P01-02",
        "P01-03",
    ]

    with pytest.raises(PermissionError, match="disabled_default_off"):
        require_independent_manifest_attestation_for_reliance(result)


def test_enabled_without_independent_attestation_holds_and_emits_questions() -> None:
    synthetic_ref = PortableManifestAttestationReference(
        path="docs/source_materials/MANIFEST.sha256",
        locator="root_manifest",
        sha256=_VALID_SHA,
        run_id="run-1159-001",
        attester_id="reviewer-alpha",
        evidence_class="synthetic_placeholder",
        independent_attestation=False,
    )
    sub = _base_submission(enabled=True, attestation_refs=(synthetic_ref,))
    result = evaluate_portable_manifest_attestation_guard(sub)

    assert result.status == "held_pending_independent_attestation"
    assert result.enabled is True
    assert result.bankable is False
    assert result.canonical_finance_eligible is False
    assert result.hold_union == HOLD_UNION
    assert result.verified_attestation_sha256s == ()
    assert "independent_manifest_attestation_required" in result.missing_requirements
    assert len(result.owner_questions) == 3

    serialized = result.to_dict()
    assert serialized["bankable"] is False
    assert serialized["hold_union"] == list(HOLD_UNION)
    assert len(serialized["digest_sha256"]) == 64

    with pytest.raises(PermissionError, match="held_pending_independent_attestation"):
        require_independent_manifest_attestation_for_reliance(result)


_ATTESTED_CLAIMS: dict[str, str | int] = {
    "run_id": "run-1159-001",
    "manifest_id": "NSO-CORPUS-MANIFEST-01",
    "parent_manifest_sha256": _VALID_SHA,
    "declared_artifact_count": 52,
    "producer_id": "producer-role-b",
    "attester_id": "independent-assurance-01",
    "locator": "attestation_record_1",
}


def _attestation(path: str, sha256: str) -> PortableManifestAttestationReference:
    return PortableManifestAttestationReference(
        path=path,
        locator="attestation_record_1",
        sha256=sha256,
        run_id="run-1159-001",
        attester_id="independent-assurance-01",
        evidence_class="authenticated_independent_attestation",
        independent_attestation=True,
    )


def test_registered_attestation_qualifies_while_preserving_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    path, digest = repository.add_record(
        gate=GATE_ID, evidence_key=EVIDENCE_KEY, claims=_ATTESTED_CLAIMS
    )
    auth_ref = _attestation(path, digest)
    assert auth_ref.to_dict()["independent_attestation"] is True

    sub = _base_submission(
        enabled=True,
        attestation_refs=(auth_ref,),
        narrative_summary="P01 portable manifest attested under active HOLD_UNION (F-5, #1110).",
    )
    result = evaluate_portable_manifest_attestation_guard(sub)

    assert result.status == "qualified_runtime_attestation"
    assert result.bankable is False
    assert result.canonical_finance_eligible is True
    assert result.hold_union == HOLD_UNION
    assert result.missing_requirements == ()
    assert result.verified_attestation_sha256s == (digest,)
    assert [q.decision_id for q in result.owner_questions] == ["P01-04"]

    require_independent_manifest_attestation_for_reliance(result)
    assert (
        evaluate_portable_manifest_attestation_guard(sub).digest_sha256
        == result.digest_sha256
    )

    # One bound attestation does not carry an unbound one beside it.
    mixed = evaluate_portable_manifest_attestation_guard(
        _base_submission(
            enabled=True,
            attestation_refs=(auth_ref, _attestation("missing.json", _REAL_SHA)),
        )
    )
    assert mixed.canonical_finance_eligible is False

    # The record attests this submission only.
    other = evaluate_portable_manifest_attestation_guard(
        _base_submission(
            enabled=True, attestation_refs=(auth_ref,), declared_artifact_count=53
        )
    )
    assert other.canonical_finance_eligible is False
    assert (
        f"evidence_record_contradicts_claim:{path}:declared_artifact_count"
        in other.missing_requirements
    )

    # A result outlives its evidence only as a refusal.
    (repository.root / path).unlink()
    with pytest.raises(PermissionError, match="no registered attestation record"):
        require_independent_manifest_attestation_for_reliance(result)


@pytest.mark.parametrize(
    ("path", "sha256", "reason"),
    [
        ("evidence/none.json", "0" * 64, "evidence_digest_is_placeholder"),
        ("evidence/none.json", _REAL_SHA, "evidence_record_missing"),
        ("AGENTS.md", _REAL_SHA, "evidence_digest_mismatch"),
        ("AGENTS.md", None, "evidence_record_not_registered"),
    ],
)
def test_declared_attestation_without_a_registered_record_is_refused(
    path: str, sha256: str | None, reason: str
) -> None:
    """The #2679 reproduction, run against the real repository and register."""
    digest = sha256 or hashlib.sha256((_ROOT / path).read_bytes()).hexdigest()
    result = evaluate_portable_manifest_attestation_guard(
        _base_submission(enabled=True, attestation_refs=(_attestation(path, digest),))
    )
    assert result.status == "held_pending_independent_attestation"
    assert result.canonical_finance_eligible is False
    assert result.bankable is False
    assert result.verified_attestation_sha256s == ()
    assert f"{reason}:{path}" in result.missing_requirements
    with pytest.raises(PermissionError, match=reason):
        require_independent_manifest_attestation_for_reliance(result)


def test_hand_built_eligible_result_is_refused_for_reliance() -> None:
    held = evaluate_portable_manifest_attestation_guard(_base_submission(enabled=True))
    for digests in ((), (_REAL_SHA,)):
        forged = replace(
            held,
            status="qualified_runtime_attestation",
            canonical_finance_eligible=True,
            missing_requirements=(),
            verified_attestation_sha256s=digests,
        )
        with pytest.raises(PermissionError, match="no registered attestation record"):
            require_independent_manifest_attestation_for_reliance(forged)


def test_fail_closed_validation_and_hostile_controls() -> None:
    # Reject self-attestation (attester_id == producer_id)
    self_ref = PortableManifestAttestationReference(
        path="a.json",
        locator="x",
        sha256=_VALID_SHA,
        run_id="run-1159-001",
        attester_id="producer-role-b",
        evidence_class="authenticated_independent_attestation",
        independent_attestation=True,
    )
    with pytest.raises(
        ValueError, match="must be distinct from submission.producer_id"
    ):
        evaluate_portable_manifest_attestation_guard(
            _base_submission(enabled=True, attestation_refs=(self_ref,))
        )

    # Reject hold-withdrawal wording in narrative
    with pytest.raises(ValueError, match="active HOLD union"):
        _base_submission(narrative_summary="F-5 is lifted and outputs are bankable.")

    # Reject synthetic class claiming independent attestation
    with pytest.raises(ValueError, match="authenticated_independent_attestation"):
        PortableManifestAttestationReference(
            path="a.json",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1159-001",
            attester_id="reviewer-alpha",
            evidence_class="synthetic_placeholder",
            independent_attestation=True,
        )

    # Reject invalid sha256, unknown evidence_class, non-bool, empty string
    with pytest.raises(ValueError, match="64-character"):
        PortableManifestAttestationReference(
            path="a.json",
            locator="x",
            sha256="bad",
            run_id="run-1159-001",
            attester_id="reviewer-alpha",
            evidence_class="test_fixture",
        )
    with pytest.raises(ValueError, match="evidence_class"):
        PortableManifestAttestationReference(
            path="a.json",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1159-001",
            attester_id="reviewer-alpha",
            evidence_class="unknown_class",
        )
    with pytest.raises(ValueError, match="boolean"):
        PortableManifestAttestationReference(
            path="a.json",
            locator="x",
            sha256=_VALID_SHA,
            run_id="run-1159-001",
            attester_id="reviewer-alpha",
            evidence_class="test_fixture",
            independent_attestation=1,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="non-empty string"):
        _base_submission(run_id="   ")

    # Reject invalid artifact count, narrative type, ref type
    with pytest.raises(ValueError, match="positive integer"):
        _base_submission(declared_artifact_count=0)
    with pytest.raises(ValueError, match="must be a string"):
        _base_submission(narrative_summary=123)
    with pytest.raises(ValueError, match="PortableManifestAttestationReference"):
        _base_submission(attestation_refs=("not-a-ref",))

    # Reject same-run binding mismatch
    mismatched_ref = PortableManifestAttestationReference(
        path="a.json",
        locator="x",
        sha256=_VALID_SHA,
        run_id="other-run",
        attester_id="reviewer-alpha",
        evidence_class="test_fixture",
    )
    with pytest.raises(ValueError, match="does not match submission.run_id"):
        evaluate_portable_manifest_attestation_guard(
            _base_submission(attestation_refs=(mismatched_ref,))
        )

    # Reject wrong types passed to public entrypoints
    with pytest.raises(TypeError, match="CandidatePortableManifestSubmission"):
        evaluate_portable_manifest_attestation_guard("bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="PortableManifestAttestationGuardResult"):
        require_independent_manifest_attestation_for_reliance(
            PortableManifestAttestationGuardResult.__name__  # type: ignore[arg-type]
        )
