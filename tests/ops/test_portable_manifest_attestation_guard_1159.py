"""Tests for runtime ANN Q&A and P01 portable-manifest attestation guard (#1159)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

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

    with pytest.raises(ValueError, match="same record twice"):
        evaluate_portable_manifest_attestation_guard(
            _base_submission(enabled=True, attestation_refs=(auth_ref, auth_ref))
        )

    a_copy = _attestation("evidence/copy.json", digest)
    with pytest.raises(ValueError, match="same record twice"):
        evaluate_portable_manifest_attestation_guard(
            _base_submission(enabled=True, attestation_refs=(auth_ref, a_copy))
        )

    # A result outlives its evidence only as a refusal.
    (repository.root / path).unlink()
    with pytest.raises(PermissionError, match="no registered attestation record"):
        require_independent_manifest_attestation_for_reliance(result)


@pytest.mark.parametrize(
    ("fact", "value"),
    [
        ("run_id", "run-B"),
        ("manifest_id", "ANOTHER-MANIFEST"),
        ("parent_manifest_sha256", "2" * 64),
        ("declared_artifact_count", 53),
        ("producer_id", "another-producer"),
        ("attester_id", "another-attester"),
        ("locator", "another-section"),
    ],
)
def test_attestation_counts_only_for_the_facts_it_states(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fact: str, value: Any
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    path, digest = repository.add_record(
        gate=GATE_ID, evidence_key=EVIDENCE_KEY, claims=_ATTESTED_CLAIMS
    )
    ref = _attestation(path, digest)
    on_submission = fact not in ("attester_id", "locator")
    if fact in ("run_id", "attester_id", "locator"):
        ref = replace(ref, **{fact: value})
    result = evaluate_portable_manifest_attestation_guard(
        _base_submission(
            enabled=True,
            attestation_refs=(ref,),
            **({fact: value} if on_submission else {}),
        )
    )
    assert result.canonical_finance_eligible is False
    assert (
        f"evidence_record_contradicts_claim:{path}:{fact}"
        in result.missing_requirements
    )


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


def _reseal(result: PortableManifestAttestationGuardResult, **changes: Any) -> Any:
    """Change a result and give it a digest that matches, as a forger would."""
    changed = replace(result, **changes)
    payload = json.dumps(
        changed.sealed_payload(), sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return replace(changed, digest_sha256=hashlib.sha256(payload).hexdigest())


def test_relabelled_or_hand_built_results_are_refused_for_reliance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each case is tried beside one genuine registered record for another run."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    path, digest = repository.add_record(
        gate=GATE_ID, evidence_key=EVIDENCE_KEY, claims=_ATTESTED_CLAIMS
    )
    other_key_path, other_key = repository.add_record(
        gate=GATE_ID, evidence_key="another_item", claims=_ATTESTED_CLAIMS
    )
    released_path, released = repository.add_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        claims=_ATTESTED_CLAIMS,
        path="evidence/released.json",
        release_status="RELEASED",
    )
    genuine = evaluate_portable_manifest_attestation_guard(
        _base_submission(enabled=True, attestation_refs=(_attestation(path, digest),))
    )
    require_independent_manifest_attestation_for_reliance(genuine)
    held = evaluate_portable_manifest_attestation_guard(
        _base_submission(enabled=True, run_id="run-B")
    )
    evidence = genuine.bound_evidence[0]
    for_run_b = replace(
        evidence,
        claims=tuple(sorted({**dict(evidence.claims), "run_id": "run-B"}.items())),
    )
    eligible: dict[str, Any] = {
        "canonical_finance_eligible": True,
        "verified_attestation_sha256s": (digest,),
        "bound_evidence": (evidence,),
    }
    promoted = {
        **eligible,
        "status": genuine.status,
        "missing_requirements": (),
    }
    cases = {
        "genuine result relabelled": (replace(genuine, run_id="run-B"), "run_id"),
        "relabelled and resealed": (_reseal(genuine, run_id="run-B"), "run_id"),
        "relabelled evidence": (
            _reseal(genuine, run_id="run-B", bound_evidence=(for_run_b,)),
            "contradicts_claim",
        ),
        "held result with the flag and digest": (_reseal(held, **eligible), "run_id"),
        "held result fully promoted": (_reseal(held, **promoted), "run_id"),
        "no evidence": (
            _reseal(genuine, verified_attestation_sha256s=(), bound_evidence=()),
            "evidence_keys_incomplete",
        ),
        "digest without evidence": (
            _reseal(genuine, bound_evidence=()),
            "evidence_keys_incomplete",
        ),
        "changed digest": (replace(genuine, digest_sha256="0" * 64), "result_differs"),
        "other digest list": (
            _reseal(genuine, verified_attestation_sha256s=()),
            "result_differs",
        ),
        "open requirement": (
            _reseal(genuine, missing_requirements=("x",)),
            "result_differs",
        ),
        "record of another key": (
            _reseal(
                genuine,
                verified_attestation_sha256s=(other_key,),
                bound_evidence=(
                    replace(evidence, path=other_key_path, sha256=other_key),
                ),
            ),
            "not_registered",
        ),
        "record that states a release": (
            _reseal(
                genuine,
                verified_attestation_sha256s=(released,),
                bound_evidence=(
                    replace(evidence, path=released_path, sha256=released),
                ),
            ),
            "release_status",
        ),
    }
    hold_free: dict[str, Any] = {
        "bankable": True,
        "hold_union": (),
        "non_reliance_notice": "HOLD lifted",
        "owner_questions": (),
    }
    notice = genuine.non_reliance_notice
    for field, value, reason in (
        ("bankable", True, "result_claims_bankable"),
        ("bankable", 0, "result_claims_bankable"),
        ("hold_union", (), "result_changes_hold_list"),
        ("hold_union", genuine.hold_union[:1], "result_changes_hold_list"),
        ("non_reliance_notice", "", "result_notice_omits_hold"),
        ("non_reliance_notice", "#1110 and v15.6.1", "result_differs"),
        ("non_reliance_notice", f"{notice} Bankable.", "result_notice"),
        ("owner_questions", (), "result_differs"),
        ("owner_questions", held.owner_questions, "result_differs"),
        ("schema_version", "another.v1", "result_differs"),
        ("enabled", 1, "result_differs"),
        ("canonical_finance_eligible", 1, "result_differs"),
    ):
        cases[f"{field}={value!r}"] = (_reseal(genuine, **{field: value}), reason)
    cases["every HOLD removed"] = (_reseal(genuine, **hold_free), "bankable")
    for name, (forged, reason) in cases.items():
        assert forged.canonical_finance_eligible, name
        with pytest.raises(PermissionError, match=reason):
            require_independent_manifest_attestation_for_reliance(forged)


@pytest.mark.parametrize(
    "claims",
    [
        {**_ATTESTED_CLAIMS, "attester_id": "producer-role-b"},
        {k: v for k, v in _ATTESTED_CLAIMS.items() if k != "attester_id"},
        {k: v for k, v in _ATTESTED_CLAIMS.items() if k != "producer_id"},
    ],
    ids=["self-attested", "no attester stated", "no producer stated"],
)
def test_reliance_needs_an_attester_who_is_not_the_producer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claims: dict[str, str | int]
) -> None:
    """The record is registered and otherwise valid, so only this rule refuses it."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    genuine_path, genuine_digest = repository.add_record(
        gate=GATE_ID, evidence_key=EVIDENCE_KEY, claims=_ATTESTED_CLAIMS
    )
    path, digest = repository.add_record(
        gate=GATE_ID,
        evidence_key=EVIDENCE_KEY,
        claims=claims,
        path="evidence/dependent.json",
    )
    genuine = evaluate_portable_manifest_attestation_guard(
        _base_submission(
            enabled=True, attestation_refs=(_attestation(genuine_path, genuine_digest),)
        )
    )
    require_independent_manifest_attestation_for_reliance(genuine)
    dependent = replace(
        genuine.bound_evidence[0],
        path=path,
        sha256=digest,
        claims=tuple(sorted(claims.items())),
    )
    forged = _reseal(
        genuine, verified_attestation_sha256s=(digest,), bound_evidence=(dependent,)
    )
    with pytest.raises(PermissionError, match="attester_not_independent"):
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
