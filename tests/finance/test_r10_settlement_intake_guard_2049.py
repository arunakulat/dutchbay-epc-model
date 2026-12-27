"""Tests for the default-off runtime R10 settlement/covenant intake guard (#2049)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.covenant_replay_verify import CovenantReplayReceipt
from finance.r10_settlement_intake_guard import (
    GATE_ID,
    MANDATORY_HOLD_GATES,
    REQUIRED_R10_EVIDENCE_KEYS,
    R10EvidenceRef,
    R10OwnerQuestion,
    R10SettlementCandidate,
    R10SettlementIntakeGuardError,
    evaluate_r10_settlement_intake_guard,
)
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

_SHA = hashlib.sha256(b"r10-covenant-ledger-v1").hexdigest()
_SHA_B = hashlib.sha256(b"r10-covenant-ledger-v2").hexdigest()


def _sample_replay_receipt(
    *,
    waiver: bool = False,
    approved: bool = False,
) -> CovenantReplayReceipt:
    return CovenantReplayReceipt(
        schema_version="r10-covenant-replay-v1",
        scenario_id="synthetic-r10-01",
        period_count=10,
        lockup_dscr_threshold=1.15,
        default_dscr_threshold=1.05,
        min_dscr=1.22,
        lockup_period_count=0,
        default_breach_count=0,
        ledger_sha256=_SHA,
        lender_covenant_waiver_granted=waiver,
        independent_r3_approved=approved,
    )


def _full_evidence() -> tuple[R10EvidenceRef, ...]:
    return tuple(
        R10EvidenceRef(
            evidence_key=key,  # type: ignore[arg-type]
            evidenced=True,
            path=f"docs/source_materials/r10/{key}.json",
            locator=f"Section {idx + 1}",
            sha256=_SHA,
            owner_approved=True,
        )
        for idx, key in enumerate(REQUIRED_R10_EVIDENCE_KEYS)
    )


def test_default_off_candidate_emits_four_owner_questions() -> None:
    candidate = R10SettlementCandidate()
    receipt = evaluate_r10_settlement_intake_guard(candidate)

    assert receipt.schema_version == "r10.settlement_intake_guard.v1"
    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert receipt.lender_covenant_waiver_granted is False
    assert receipt.independent_r3_approved is False
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(receipt.owner_questions) == 4
    for idx, question in enumerate(receipt.owner_questions):
        assert isinstance(question, R10OwnerQuestion)
        assert question.decision_id == f"Q-R10-0{idx + 1}"
        assert question.evidence_key == REQUIRED_R10_EVIDENCE_KEYS[idx]
        assert question.status == "open"
        assert "missing" in question.blocking_reason.lower()


def test_enabled_without_evidence_fails_closed() -> None:
    candidate = R10SettlementCandidate(
        enabled=True,
        external_storage_asset_id="bess-shared-01",
        allocated_lkr_operating_income=125_000_000.0,
        allocated_lkr_operating_cost=35_000_000.0,
        spv_count=2,
        covenant_replay_receipt=_sample_replay_receipt(),
    )
    with pytest.raises(R10SettlementIntakeGuardError, match="0/4 evidence items"):
        evaluate_r10_settlement_intake_guard(candidate)


def _registered_full_evidence(
    repo: EvidenceRepository,
    *,
    asset_id: str = "bess-shared-01",
    spv_count: int = 2,
    ledger_sha256: str = _SHA,
    scenario_id: str = "synthetic-r10-01",
    prefix: str = "v1",
) -> tuple[R10EvidenceRef, ...]:
    refs: list[R10EvidenceRef] = []
    for idx, key in enumerate(REQUIRED_R10_EVIDENCE_KEYS):
        locator = f"Section {idx + 1}"
        claims: dict[str, str | int] = {
            "locator": locator,
            "external_storage_asset_id": asset_id,
            "spv_count": spv_count,
        }
        if key == "covenant_replay_ledger":
            claims["ledger_sha256"] = ledger_sha256
            claims["scenario_id"] = scenario_id
        path, digest = repo.add_record(
            gate=GATE_ID,
            evidence_key=key,
            path=f"evidence/2049/{prefix}_{key}.json",
            claims=claims,
        )
        refs.append(
            R10EvidenceRef(
                evidence_key=key,  # type: ignore[arg-type]
                evidenced=True,
                path=path,
                locator=locator,
                sha256=digest,
                owner_approved=True,
            )
        )
    return tuple(refs)


def test_full_authenticated_evidence_allows_enabled_and_preserves_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    candidate = R10SettlementCandidate(
        enabled=True,
        external_storage_asset_id="bess-shared-01",
        allocated_lkr_operating_income=125_000_000.0,
        allocated_lkr_operating_cost=35_000_000.0,
        spv_count=2,
        covenant_replay_receipt=_sample_replay_receipt(),
    )
    # Unregistered caller-asserted DTOs fail closed (#2679).
    with pytest.raises(R10SettlementIntakeGuardError, match="0/4 evidence items"):
        evaluate_r10_settlement_intake_guard(candidate, _full_evidence())

    repo = use_evidence_repository(monkeypatch, tmp_path / "r1")
    refs_v1 = _registered_full_evidence(repo, prefix="v1")
    receipt = evaluate_r10_settlement_intake_guard(candidate, refs_v1)

    assert receipt.evidence_count_satisfied == 4
    assert receipt.all_evidence_verified is True
    assert receipt.bankable is False
    assert receipt.lender_covenant_waiver_granted is False
    assert receipt.independent_r3_approved is False
    assert receipt.owner_questions == ()
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    repo_b = use_evidence_repository(monkeypatch, tmp_path / "r2")
    refs_v2 = _registered_full_evidence(repo_b, prefix="v2")
    receipt_b = evaluate_r10_settlement_intake_guard(candidate, refs_v2)
    assert receipt_b.guard_sha256 != receipt.guard_sha256


def test_claim_bankable_true_always_fails_closed() -> None:
    candidate = R10SettlementCandidate(enabled=True)
    with pytest.raises(R10SettlementIntakeGuardError, match="HOLD_UNION"):
        evaluate_r10_settlement_intake_guard(
            candidate, _full_evidence(), claim_bankable=True
        )


def test_unevidenced_and_unapproved_evidence_surface_distinct_questions() -> None:
    candidate = R10SettlementCandidate(enabled=False)
    refs = (
        R10EvidenceRef(
            evidence_key="external_storage_settlement_bridge", evidenced=False
        ),
        R10EvidenceRef(
            evidence_key="lkr_operating_allocation_once",
            evidenced=True,
            path="docs/source_materials/r10/alloc.json",
            locator="Table 2",
            sha256=_SHA,
            owner_approved=False,
            note="HOLD (F-5, #1110, v15.6.1): draft R10 allocation note.",
        ),
    )
    receipt = evaluate_r10_settlement_intake_guard(candidate, refs)
    assert receipt.evidence_count_satisfied == 0
    assert len(receipt.owner_questions) == 4
    by_key = {q.evidence_key: q for q in receipt.owner_questions}
    assert (
        "not backed by evidenced"
        in by_key["external_storage_settlement_bridge"].blocking_reason
    )
    assert (
        "awaits explicit owner approval"
        in by_key["lkr_operating_allocation_once"].blocking_reason
    )
    assert "missing" in by_key["covenant_replay_ledger"].blocking_reason


def test_require_authenticated_evidence_false_allows_inspection_only() -> None:
    candidate = R10SettlementCandidate(enabled=True)
    receipt = evaluate_r10_settlement_intake_guard(
        candidate, (), require_authenticated_evidence=False
    )
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert len(receipt.owner_questions) == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": "yes"},
        {"spv_count": 3},
        {"spv_count": True},
        {"allocated_lkr_operating_income": -1.0},
        {"allocated_lkr_operating_cost": float("nan")},
        {"allocated_lkr_operating_cost": True},
        {"covenant_replay_receipt": "bad-receipt"},
        {"covenant_replay_receipt": _sample_replay_receipt(waiver=True)},
        {"covenant_replay_receipt": _sample_replay_receipt(approved=True)},
        {"notice": ""},
        {"notice": "Screening only without hold tokens."},
    ],
)
def test_candidate_validation_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    with pytest.raises(R10SettlementIntakeGuardError):
        R10SettlementCandidate(**kwargs)  # type: ignore[arg-type]


def test_candidate_and_evidence_reject_hold_withdrawal_wording() -> None:
    with pytest.raises(ValueError, match="HOLD union"):
        R10SettlementCandidate(
            notice="F-5, #1110, v15.6.1: F-5 has been lifted and bankable."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        R10EvidenceRef(
            evidence_key="external_storage_settlement_bridge",
            evidenced=False,
            note="This is bankable for lender reliance.",
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"evidence_key": "unknown_key", "evidenced": False},
        {"evidence_key": "covenant_replay_ledger", "evidenced": "yes"},
        {
            "evidence_key": "covenant_replay_ledger",
            "evidenced": True,
            "path": " ",
            "locator": "p.1",
            "sha256": _SHA,
        },
        {
            "evidence_key": "covenant_replay_ledger",
            "evidenced": True,
            "path": "a.json",
            "locator": "",
            "sha256": _SHA,
        },
        {
            "evidence_key": "covenant_replay_ledger",
            "evidenced": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
        {
            "evidence_key": "covenant_replay_ledger",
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
    with pytest.raises(R10SettlementIntakeGuardError):
        R10EvidenceRef(**kwargs)  # type: ignore[arg-type]


def test_evaluate_rejects_bad_types_and_duplicates() -> None:
    with pytest.raises(R10SettlementIntakeGuardError, match="R10SettlementCandidate"):
        evaluate_r10_settlement_intake_guard("not-a-candidate")  # type: ignore[arg-type]

    with pytest.raises(R10SettlementIntakeGuardError, match="R10EvidenceRef"):
        evaluate_r10_settlement_intake_guard(
            R10SettlementCandidate(), ["bad-ref"]  # type: ignore[list-item]
        )

    dup = (
        R10EvidenceRef(evidence_key="covenant_replay_ledger", evidenced=False),
        R10EvidenceRef(evidence_key="covenant_replay_ledger", evidenced=False),
    )
    with pytest.raises(R10SettlementIntakeGuardError, match="Duplicate evidence_key"):
        evaluate_r10_settlement_intake_guard(R10SettlementCandidate(), dup)
