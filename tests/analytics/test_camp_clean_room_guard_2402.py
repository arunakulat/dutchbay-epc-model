"""Tests for the default-off #2402 clean-room reproducibility guard."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from analytics.bankability_readiness import build_bankability_readiness_summary
from analytics.camp_clean_room_guard import (
    GATE_ID,
    LANDED_2402_LOTS,
    MANDATORY_HOLD_GATES,
    REQUIRED_CLEAN_ROOM_KEYS,
    CampCleanRoomGuardError,
    CleanRoomEvidenceRef,
    CleanRoomOwnerQuestion,
    CleanRoomReproCandidate,
    evaluate_camp_clean_room_guard,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHA = "a" * 64
_COMMIT = "c" * 40


def _full_evidence() -> tuple[CleanRoomEvidenceRef, ...]:
    return tuple(
        CleanRoomEvidenceRef(
            evidence_key=key,
            evidenced=True,
            path=f"docs/governance/{key}.json",
            locator=f"Clause {idx + 1}",
            sha256=_SHA,
            owner_approved=True,
        )
        for idx, key in enumerate(REQUIRED_CLEAN_ROOM_KEYS)
    )


def _bound_evidence(
    repository: EvidenceRepository,
) -> tuple[CleanRoomEvidenceRef, ...]:
    refs = []
    for declared in _full_evidence():
        path, digest = repository.add_record(
            gate=GATE_ID,
            evidence_key=declared.evidence_key,
            claims={"locator": declared.locator, "source_commit_sha": _COMMIT},
        )
        refs.append(replace(declared, path=path, sha256=digest))
    return tuple(refs)


def test_default_off_candidate_verifies_landed_lots_and_emits_questions() -> None:
    candidate = CleanRoomReproCandidate(
        repo_root=_REPO_ROOT,
        candidate_paths=(
            "scripts/camp_runtime/__init__.py",
            "scripts/steward_recovery/__init__.py",
        ),
    )
    receipt = evaluate_camp_clean_room_guard(candidate)

    assert receipt.schema_version == "camp.clean_room_guard.v1"
    assert receipt.landed_lots_checked == tuple(LANDED_2402_LOTS.keys())
    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_evidence_verified is False
    assert receipt.adoption_authorized is False
    assert receipt.bankable is False
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(receipt.owner_questions) == 4
    for idx, question in enumerate(receipt.owner_questions):
        assert isinstance(question, CleanRoomOwnerQuestion)
        assert question.decision_id == f"Q-CAMP-REPRO-0{idx + 1}"
        assert question.evidence_key == REQUIRED_CLEAN_ROOM_KEYS[idx]
        assert question.status == "open"


def test_enabled_or_supervisor_without_evidence_fails_closed() -> None:
    with pytest.raises(CampCleanRoomGuardError, match="0/4 evidence items"):
        evaluate_camp_clean_room_guard(CleanRoomReproCandidate(enabled=True))
    with pytest.raises(CampCleanRoomGuardError, match="0/4 evidence items"):
        evaluate_camp_clean_room_guard(CleanRoomReproCandidate(supervisor_enabled=True))


def test_registered_evidence_allows_adoption_and_preserves_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    evidence = _bound_evidence(repository)
    candidate = CleanRoomReproCandidate(
        enabled=True,
        source_commit_sha=_COMMIT,
        supervisor_enabled=True,
        repo_root=_REPO_ROOT,
        candidate_paths=("scripts/camp_provenance/__init__.py",),
    )
    receipt = evaluate_camp_clean_room_guard(candidate, evidence)

    assert receipt.evidence_count_satisfied == 4
    assert receipt.all_evidence_verified is True
    assert receipt.adoption_authorized is True
    assert receipt.bankable is False
    assert receipt.owner_questions == ()
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    assert [b.sha256 for b in receipt.bound_evidence] == [r.sha256 for r in evidence]
    repeat = evaluate_camp_clean_room_guard(candidate, evidence)
    assert repeat.guard_sha256 == receipt.guard_sha256

    moved = (replace(evidence[0], locator="Clause 9"), *evidence[1:])
    with pytest.raises(CampCleanRoomGuardError, match="only 3/4 evidence items"):
        evaluate_camp_clean_room_guard(candidate, moved)
    partial = evaluate_camp_clean_room_guard(
        candidate, moved, require_authenticated_evidence=False
    )
    assert partial.adoption_authorized is False
    assert (
        "evidence_record_contradicts_claim"
        in partial.owner_questions[0].blocking_reason
    )
    assert partial.guard_sha256 != receipt.guard_sha256

    other_commit = replace(candidate, source_commit_sha="d" * 40)
    with pytest.raises(CampCleanRoomGuardError, match="only 0/4 evidence items"):
        evaluate_camp_clean_room_guard(other_commit, evidence)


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
def test_declared_evidence_without_records_authorizes_nothing(
    path: str, sha256: str | None, reason: str
) -> None:
    """The #2679 reproduction, run against the real repository and register."""
    digest = sha256 or hashlib.sha256((_REPO_ROOT / path).read_bytes()).hexdigest()
    declared = tuple(replace(r, path=path, sha256=digest) for r in _full_evidence())
    for switch in ("enabled", "supervisor_enabled"):
        with pytest.raises(CampCleanRoomGuardError, match="only 0/4 evidence items"):
            evaluate_camp_clean_room_guard(
                CleanRoomReproCandidate(**{switch: True}), declared
            )

    receipt = evaluate_camp_clean_room_guard(CleanRoomReproCandidate(), declared)
    assert receipt.adoption_authorized is False
    assert receipt.evidence_count_satisfied == 0
    assert all(f"{reason}:{path}" in q.blocking_reason for q in receipt.owner_questions)
    baseline = build_bankability_readiness_summary()
    with_receipt = build_bankability_readiness_summary(camp_receipt=receipt)
    assert with_receipt.open_blocking_gate_count == baseline.open_blocking_gate_count


def test_registered_records_without_a_commit_authorize_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repository = use_evidence_repository(monkeypatch, tmp_path)
    refs = []
    for declared in _full_evidence():
        path, digest = repository.add_record(
            gate=GATE_ID,
            evidence_key=declared.evidence_key,
            claims={"locator": declared.locator, "source_commit_sha": ""},
        )
        refs.append(replace(declared, path=path, sha256=digest))
    receipt = evaluate_camp_clean_room_guard(CleanRoomReproCandidate(), tuple(refs))
    assert receipt.evidence_count_satisfied == 0
    assert receipt.adoption_authorized is False
    assert len(receipt.owner_questions) == len(REQUIRED_CLEAN_ROOM_KEYS)
    assert all(
        "evidence_claim_is_blank" in question.blocking_reason
        for question in receipt.owner_questions
    )


def test_relabelled_or_hand_built_receipts_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each case is tried beside four genuine registered records."""
    repository = use_evidence_repository(monkeypatch, tmp_path)
    genuine = evaluate_camp_clean_room_guard(
        CleanRoomReproCandidate(source_commit_sha=_COMMIT), _bound_evidence(repository)
    )
    assert genuine.adoption_authorized is True
    evidence = genuine.bound_evidence
    pending = evaluate_camp_clean_room_guard(CleanRoomReproCandidate())
    counted = {
        "adoption_authorized": True,
        "evidence_count_satisfied": 4,
        "all_evidence_verified": True,
    }
    other_commit = tuple(
        replace(
            item,
            claims=tuple(
                sorted({**dict(item.claims), "source_commit_sha": "d" * 40}.items())
            ),
        )
        for item in evidence
    )
    for change in (
        {"adoption_authorized": True},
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
        {"adoption_authorized": 0},
    ):
        with pytest.raises(CampCleanRoomGuardError, match="receipt"):
            replace(pending, **change)

    (repository.root / evidence[0].path).unlink()
    with pytest.raises(CampCleanRoomGuardError, match="evidence_record_missing"):
        replace(genuine)


def test_claim_bankable_true_always_fails_closed() -> None:
    candidate = CleanRoomReproCandidate(enabled=True)
    with pytest.raises(CampCleanRoomGuardError, match="HOLD_UNION"):
        evaluate_camp_clean_room_guard(candidate, _full_evidence(), claim_bankable=True)


def test_unevidenced_and_unapproved_evidence_surface_distinct_questions() -> None:
    candidate = CleanRoomReproCandidate(enabled=False)
    refs = (
        CleanRoomEvidenceRef(evidence_key="clean_room_manifest_pin", evidenced=False),
        CleanRoomEvidenceRef(
            evidence_key="recovery_drill_receipt",
            evidenced=True,
            path="docs/governance/recovery_drill.json",
            locator="Section 2",
            sha256=_SHA,
            owner_approved=False,
            note="HOLD (F-5, #1110, v15.6.1): sandboxed recovery drill note.",
        ),
    )
    receipt = evaluate_camp_clean_room_guard(candidate, refs)
    assert receipt.evidence_count_satisfied == 0
    assert len(receipt.owner_questions) == 4
    by_key = {q.evidence_key: q for q in receipt.owner_questions}
    assert (
        "not backed by evidenced" in by_key["clean_room_manifest_pin"].blocking_reason
    )
    assert (
        "awaits explicit owner approval"
        in by_key["recovery_drill_receipt"].blocking_reason
    )
    assert "missing" in by_key["owner_go_adoption"].blocking_reason


def test_require_authenticated_evidence_false_allows_inspection_only() -> None:
    candidate = CleanRoomReproCandidate(enabled=True)
    receipt = evaluate_camp_clean_room_guard(
        candidate, (), require_authenticated_evidence=False
    )
    assert receipt.all_evidence_verified is False
    assert receipt.adoption_authorized is False
    assert receipt.bankable is False
    assert len(receipt.owner_questions) == 4


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "/etc/passwd",
        "../secret.txt",
        "state/live.sqlite",
        "state/live.db",
        "state/live.wal",
        "state/live.shm",
        ".env",
        "keys/id_rsa",
        "certs/server.pem",
        "logs/workstation_uuid_dump.json",
        "logs/provider_transcript.txt",
        "logs/raw_operational_journal.jsonl",
    ],
)
def test_private_artifact_and_unsafe_paths_fail_closed(bad_path: str) -> None:
    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomReproCandidate(candidate_paths=(bad_path,))


def test_candidate_validation_rejects_bad_types_and_missing_lots(
    tmp_path: Path,
) -> None:
    with pytest.raises(CampCleanRoomGuardError, match="Missing landed #2402"):
        CleanRoomReproCandidate(repo_root=tmp_path)

    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomReproCandidate(enabled="yes")  # type: ignore[arg-type]

    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomReproCandidate(candidate_paths=["scripts/camp_runtime/__init__.py"])  # type: ignore[arg-type]

    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomReproCandidate(repo_root="not-a-path")  # type: ignore[arg-type]

    with pytest.raises(CampCleanRoomGuardError, match="source_commit_sha"):
        CleanRoomReproCandidate(source_commit_sha="main")

    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomReproCandidate(notice="")

    with pytest.raises(CampCleanRoomGuardError, match="HOLD_UNION"):
        CleanRoomReproCandidate(notice="Screening only without hold tokens.")


def test_candidate_and_evidence_reject_hold_withdrawal_wording() -> None:
    with pytest.raises(ValueError, match="HOLD union"):
        CleanRoomReproCandidate(
            notice="F-5, #1110, v15.6.1: F-5 has been lifted and bankable."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        CleanRoomEvidenceRef(
            evidence_key="clean_room_manifest_pin",
            evidenced=False,
            note="This is bankable for lender reliance.",
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"evidence_key": "unknown_key", "evidenced": False},
        {"evidence_key": "clean_room_manifest_pin", "evidenced": "yes"},
        {
            "evidence_key": "clean_room_manifest_pin",
            "evidenced": True,
            "path": " ",
            "locator": "p.1",
            "sha256": _SHA,
        },
        {
            "evidence_key": "clean_room_manifest_pin",
            "evidenced": True,
            "path": "a.json",
            "locator": "",
            "sha256": _SHA,
        },
        {
            "evidence_key": "clean_room_manifest_pin",
            "evidenced": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
        {
            "evidence_key": "clean_room_manifest_pin",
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
    with pytest.raises(CampCleanRoomGuardError):
        CleanRoomEvidenceRef(**kwargs)  # type: ignore[arg-type]


def test_evaluate_rejects_bad_types_and_duplicates() -> None:
    with pytest.raises(CampCleanRoomGuardError, match="CleanRoomReproCandidate"):
        evaluate_camp_clean_room_guard("not-a-candidate")  # type: ignore[arg-type]

    with pytest.raises(CampCleanRoomGuardError, match="CleanRoomEvidenceRef"):
        evaluate_camp_clean_room_guard(
            CleanRoomReproCandidate(), ["bad-ref"]  # type: ignore[list-item]
        )

    dup = (
        CleanRoomEvidenceRef(evidence_key="clean_room_manifest_pin", evidenced=False),
        CleanRoomEvidenceRef(evidence_key="clean_room_manifest_pin", evidenced=False),
    )
    with pytest.raises(CampCleanRoomGuardError, match="Duplicate evidence_key"):
        evaluate_camp_clean_room_guard(CleanRoomReproCandidate(), dup)
