"""Tests for the default-off #1160 P01 additive completion guard."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from analytics.bankability_readiness import build_bankability_readiness_summary
from analytics.p01_completion_guard import (
    GATE_ID,
    MANDATORY_HOLD_GATES,
    REQUIRED_P01_EVIDENCE_KEYS,
    P01CompletionCandidate,
    P01CompletionGuardError,
    P01EvidenceRef,
    P01OwnerQuestion,
    evaluate_p01_completion_guard,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA = "a" * 64
_SHA_B = "b" * 64
_COMMIT = "c" * 40


def _valid_enabled_candidate() -> P01CompletionCandidate:
    return P01CompletionCandidate(
        enabled=True,
        clean_room_recovery_sha256=_SHA,
        manifest_attestation_sha256=_SHA_B,
        reviewed_commit_sha=_COMMIT,
        reviewer_identity="independent-assurance-lane",
        independence_statement="No shared write custody with candidate head.",
        decision_timestamp="2026-12-15T22:15:00Z",
        review_scope="P01 clean-room recovery execution and manifest attestation.",
        immutable_inputs_resolved=True,
        population_complete=True,
    )


def _full_evidence() -> tuple[P01EvidenceRef, ...]:
    return tuple(
        P01EvidenceRef(
            evidence_key=key,
            evidenced=True,
            path=f"docs/governance/{key}.json",
            locator=f"Section {idx + 1}",
            sha256=_SHA,
            owner_approved=True,
        )
        for idx, key in enumerate(REQUIRED_P01_EVIDENCE_KEYS)
    )


def _bound_evidence(repository: EvidenceRepository) -> tuple[P01EvidenceRef, ...]:
    candidate = _valid_enabled_candidate()
    own_facts: dict[str, dict[str, str | int]] = {
        "p01_clean_room_recovery_execution": {"clean_room_recovery_sha256": _SHA},
        "p01_manifest_attestation": {"manifest_attestation_sha256": _SHA_B},
        "p01_independent_reviewer_attestation": {
            "reviewer_identity": candidate.reviewer_identity,
            "independence_statement": candidate.independence_statement,
            "decision_timestamp": candidate.decision_timestamp,
            "review_scope": candidate.review_scope,
        },
        "p01_immutable_inputs_and_population": {
            "immutable_inputs_resolved": True,
            "population_complete": True,
        },
    }
    refs = []
    for declared in _full_evidence():
        path, digest = repository.add_record(
            gate=GATE_ID,
            evidence_key=declared.evidence_key,
            claims={
                "locator": declared.locator,
                "reviewed_commit_sha": _COMMIT,
                **own_facts[declared.evidence_key],
            },
        )
        refs.append(replace(declared, path=path, sha256=digest))
    return tuple(refs)


def test_default_off_candidate_remains_pending_with_four_questions() -> None:
    candidate = P01CompletionCandidate()
    receipt = evaluate_p01_completion_guard(candidate)

    assert receipt.schema_version == "p01.completion_guard.v1"
    assert receipt.p01_status == "pending"
    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert receipt.hold_retained is True
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(receipt.owner_questions) == 4
    for idx, question in enumerate(receipt.owner_questions):
        assert isinstance(question, P01OwnerQuestion)
        assert question.decision_id == f"Q-P01-0{idx + 1}"
        assert question.evidence_key == REQUIRED_P01_EVIDENCE_KEYS[idx]
        assert question.status == "open"


def test_enabled_without_evidence_fails_closed() -> None:
    with pytest.raises(P01CompletionGuardError, match="0/4 evidence items"):
        evaluate_p01_completion_guard(_valid_enabled_candidate())


def test_registered_evidence_completes_p01_and_retains_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    candidate = _valid_enabled_candidate()
    evidence = _bound_evidence(repository)
    receipt = evaluate_p01_completion_guard(candidate, evidence)

    assert receipt.p01_status == "complete"
    assert receipt.evidence_count_satisfied == 4
    assert receipt.all_evidence_verified is True
    assert receipt.bankable is False
    assert receipt.hold_retained is True
    assert receipt.owner_questions == ()
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    assert [b.sha256 for b in receipt.bound_evidence] == [r.sha256 for r in evidence]
    repeat = evaluate_p01_completion_guard(candidate, evidence)
    assert repeat.guard_sha256 == receipt.guard_sha256
    pending = evaluate_p01_completion_guard(replace(candidate, enabled=False), evidence)
    assert pending.p01_status == "pending"
    assert pending.guard_sha256 != receipt.guard_sha256


@pytest.mark.parametrize(
    ("change", "refused_key"),
    [
        ({"clean_room_recovery_sha256": _SHA_B}, REQUIRED_P01_EVIDENCE_KEYS[0]),
        ({"manifest_attestation_sha256": _SHA}, REQUIRED_P01_EVIDENCE_KEYS[1]),
        ({"reviewer_identity": "someone-else"}, REQUIRED_P01_EVIDENCE_KEYS[2]),
        ({"review_scope": "Everything."}, REQUIRED_P01_EVIDENCE_KEYS[2]),
    ],
)
def test_records_count_only_for_the_candidate_they_describe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: dict[str, str],
    refused_key: str,
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    evidence = _bound_evidence(repository)
    candidate = replace(_valid_enabled_candidate(), **change)
    with pytest.raises(P01CompletionGuardError, match="only 3/4 evidence items"):
        evaluate_p01_completion_guard(candidate, evidence)
    receipt = evaluate_p01_completion_guard(
        candidate, evidence, require_authenticated_evidence=False
    )
    assert receipt.p01_status == "pending"
    assert [q.evidence_key for q in receipt.owner_questions] == [refused_key]
    assert (
        "evidence_record_contradicts_claim"
        in receipt.owner_questions[0].blocking_reason
    )


@pytest.mark.parametrize(
    ("path", "sha256", "reason"),
    [
        ("evidence/none.json", "a" * 64, "evidence_digest_is_placeholder"),
        (
            "evidence/none.json",
            hashlib.sha256(b"not the declared record").hexdigest(),
            "evidence_record_missing",
        ),
        ("AGENTS.md", None, "evidence_record_not_registered"),
    ],
)
def test_declared_evidence_without_records_leaves_the_gate_open(
    path: str, sha256: str | None, reason: str
) -> None:
    """The #2679 reproduction, run against the real repository and register."""
    root = Path(__file__).resolve().parents[2]
    digest = sha256 or hashlib.sha256((root / path).read_bytes()).hexdigest()
    declared = tuple(replace(r, path=path, sha256=digest) for r in _full_evidence())
    candidate = _valid_enabled_candidate()
    with pytest.raises(P01CompletionGuardError, match="only 0/4 evidence items"):
        evaluate_p01_completion_guard(candidate, declared)

    receipt = evaluate_p01_completion_guard(
        candidate, declared, require_authenticated_evidence=False
    )
    assert receipt.p01_status == "pending"
    assert receipt.evidence_count_satisfied == 0
    assert all(f"{reason}:{path}" in q.blocking_reason for q in receipt.owner_questions)
    baseline = build_bankability_readiness_summary()
    with_receipt = build_bankability_readiness_summary(p01_receipt=receipt)
    assert with_receipt.open_blocking_gate_count == baseline.open_blocking_gate_count


def test_relabelled_or_hand_built_receipts_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each case is tried beside four genuine registered records."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    genuine = evaluate_p01_completion_guard(
        _valid_enabled_candidate(), _bound_evidence(repository)
    )
    evidence = genuine.bound_evidence
    pending = evaluate_p01_completion_guard(P01CompletionCandidate())
    counted = {
        "p01_status": "complete",
        "evidence_count_satisfied": 4,
        "all_evidence_verified": True,
    }
    other_commit = tuple(
        replace(
            item,
            claims=tuple(
                sorted({**dict(item.claims), "reviewed_commit_sha": "d" * 40}.items())
            ),
        )
        for item in evidence
    )
    for change in (
        {"p01_status": "complete"},
        {"all_evidence_verified": True},
        counted,
        {**counted, "bound_evidence": evidence[:3]},
        {**counted, "bound_evidence": (evidence[0],) * 4},
        {**counted, "bound_evidence": other_commit},
        {**counted, "bound_evidence": (other_commit[0], *evidence[1:])},
        {"evidence_count_satisfied": 3, "bound_evidence": evidence},
        {**counted, "bound_evidence": evidence},  # its questions are still open
        {"owner_questions": ()},
        {"all_evidence_verified": 0},
        {"bankable": True},
        {"preserved_hold_union": ()},
        {"preserved_hold_gates": ()},
        {"non_reliance_notice": "No reliance."},
        {"non_reliance_notice": f"{pending.non_reliance_notice} F-5 is lifted."},
        {"hold_retained": False},
        {"p01_status": "done"},
    ):
        with pytest.raises(P01CompletionGuardError, match="receipt"):
            replace(pending, **change)

    (repository.root / evidence[0].path).unlink()
    with pytest.raises(P01CompletionGuardError, match="evidence_record_missing"):
        replace(genuine)


def test_claim_bankable_true_always_fails_closed() -> None:
    with pytest.raises(P01CompletionGuardError, match="HOLD_UNION"):
        evaluate_p01_completion_guard(
            _valid_enabled_candidate(), _full_evidence(), claim_bankable=True
        )


def test_unevidenced_and_unapproved_evidence_surface_distinct_questions() -> None:
    candidate = P01CompletionCandidate(enabled=False)
    refs = (
        P01EvidenceRef(
            evidence_key="p01_clean_room_recovery_execution", evidenced=False
        ),
        P01EvidenceRef(
            evidence_key="p01_manifest_attestation",
            evidenced=True,
            path="docs/governance/manifest.json",
            locator="Entry 2",
            sha256=_SHA,
            owner_approved=False,
            note="HOLD (F-5, #1110, v15.6.1): draft attestation note.",
        ),
    )
    receipt = evaluate_p01_completion_guard(candidate, refs)
    assert receipt.p01_status == "pending"
    assert receipt.evidence_count_satisfied == 0
    assert len(receipt.owner_questions) == 4
    by_key = {q.evidence_key: q for q in receipt.owner_questions}
    assert (
        "not backed by evidenced"
        in by_key["p01_clean_room_recovery_execution"].blocking_reason
    )
    assert (
        "awaits explicit owner approval"
        in by_key["p01_manifest_attestation"].blocking_reason
    )
    assert "missing" in by_key["p01_independent_reviewer_attestation"].blocking_reason


def test_require_authenticated_evidence_false_allows_inspection_only() -> None:
    receipt = evaluate_p01_completion_guard(
        _valid_enabled_candidate(), (), require_authenticated_evidence=False
    )
    assert receipt.p01_status == "pending"
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert receipt.hold_retained is True
    assert len(receipt.owner_questions) == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": "yes"},
        {"immutable_inputs_resolved": "true"},
        {"population_complete": 1},
        {"clean_room_recovery_sha256": "bad"},
        {"manifest_attestation_sha256": "bad"},
        {"reviewed_commit_sha": "bad"},
        {"enabled": True},
        {"enabled": True, "clean_room_recovery_sha256": _SHA},
        {
            "enabled": True,
            "clean_room_recovery_sha256": _SHA,
            "manifest_attestation_sha256": _SHA_B,
        },
        {
            "enabled": True,
            "clean_room_recovery_sha256": _SHA,
            "manifest_attestation_sha256": _SHA_B,
            "reviewed_commit_sha": _COMMIT,
        },
        {
            "enabled": True,
            "clean_room_recovery_sha256": _SHA,
            "manifest_attestation_sha256": _SHA_B,
            "reviewed_commit_sha": _COMMIT,
            "reviewer_identity": "rev",
            "independence_statement": "indep",
            "decision_timestamp": "2026-12-15T00:00:00Z",
            "review_scope": "scope",
            "immutable_inputs_resolved": False,
            "population_complete": True,
        },
        {
            "enabled": True,
            "clean_room_recovery_sha256": _SHA,
            "manifest_attestation_sha256": _SHA_B,
            "reviewed_commit_sha": _COMMIT,
            "reviewer_identity": "rev",
            "independence_statement": "indep",
            "decision_timestamp": "2026-12-15T00:00:00Z",
            "review_scope": "scope",
            "immutable_inputs_resolved": True,
            "population_complete": False,
        },
        {"notice": ""},
        {"notice": "Screening only without hold tokens."},
    ],
)
def test_candidate_validation_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    with pytest.raises(P01CompletionGuardError):
        P01CompletionCandidate(**kwargs)  # type: ignore[arg-type]


def test_candidate_and_evidence_reject_hold_withdrawal_wording() -> None:
    with pytest.raises(ValueError, match="HOLD union"):
        P01CompletionCandidate(
            notice="F-5, #1110, v15.6.1: F-5 has been lifted and bankable."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        P01CompletionCandidate(
            independence_statement="This is bankable for lender reliance."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        P01EvidenceRef(
            evidence_key="p01_manifest_attestation",
            evidenced=False,
            note="This is bankable for lender reliance.",
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"evidence_key": "unknown_key", "evidenced": False},
        {"evidence_key": "p01_manifest_attestation", "evidenced": "yes"},
        {
            "evidence_key": "p01_manifest_attestation",
            "evidenced": True,
            "path": " ",
            "locator": "p.1",
            "sha256": _SHA,
        },
        {
            "evidence_key": "p01_manifest_attestation",
            "evidenced": True,
            "path": "a.json",
            "locator": "",
            "sha256": _SHA,
        },
        {
            "evidence_key": "p01_manifest_attestation",
            "evidenced": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
        {
            "evidence_key": "p01_manifest_attestation",
            "evidenced": False,
            "owner_approved": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
    ],
)
def test_evidence_ref_validation_rejects_bad_metadata(
    kwargs: dict[str, object],
) -> None:
    with pytest.raises(P01CompletionGuardError):
        P01EvidenceRef(**kwargs)  # type: ignore[arg-type]


def test_evaluate_rejects_bad_types_and_duplicates() -> None:
    with pytest.raises(P01CompletionGuardError, match="P01CompletionCandidate"):
        evaluate_p01_completion_guard("not-a-candidate")  # type: ignore[arg-type]

    with pytest.raises(P01CompletionGuardError, match="P01EvidenceRef"):
        evaluate_p01_completion_guard(
            P01CompletionCandidate(), ["bad-ref"]  # type: ignore[list-item]
        )

    dup = (
        P01EvidenceRef(evidence_key="p01_manifest_attestation", evidenced=False),
        P01EvidenceRef(evidence_key="p01_manifest_attestation", evidenced=False),
    )
    with pytest.raises(P01CompletionGuardError, match="Duplicate evidence_key"):
        evaluate_p01_completion_guard(P01CompletionCandidate(), dup)
