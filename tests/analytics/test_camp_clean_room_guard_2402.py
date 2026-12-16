"""Tests for the default-off #2402 clean-room reproducibility guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from analytics.camp_clean_room_guard import (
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

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHA = "a" * 64
_SHA_B = "b" * 64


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


def test_full_authenticated_evidence_allows_adoption_and_preserves_holds() -> None:
    candidate = CleanRoomReproCandidate(
        enabled=True,
        supervisor_enabled=True,
        repo_root=_REPO_ROOT,
        candidate_paths=("scripts/camp_provenance/__init__.py",),
    )
    receipt = evaluate_camp_clean_room_guard(candidate, _full_evidence())

    assert receipt.evidence_count_satisfied == 4
    assert receipt.all_evidence_verified is True
    assert receipt.adoption_authorized is True
    assert receipt.bankable is False
    assert receipt.owner_questions == ()
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    modified = (
        CleanRoomEvidenceRef(
            evidence_key="clean_room_manifest_pin",
            evidenced=True,
            path="docs/governance/clean_room_manifest_pin.json",
            locator="Clause 1",
            sha256=_SHA_B,
            owner_approved=True,
        ),
        *_full_evidence()[1:],
    )
    receipt_b = evaluate_camp_clean_room_guard(candidate, modified)
    assert receipt_b.guard_sha256 != receipt.guard_sha256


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
