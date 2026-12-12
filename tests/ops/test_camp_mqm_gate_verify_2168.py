"""Tests for CAMP-MQM approval-packet and durable journal verifier (#2168)."""

from __future__ import annotations

from app.ops.camp_mqm_gate_verify import (
    GENESIS_PREV_HASH,
    CoordinatorApprovalPacket,
    JournalEntry,
    LivePrQueueState,
    ReviewerSignoff,
    compute_journal_entry_hash,
    evaluate_camp_mqm_gate,
    verify_journal_hash_chain,
)

_HEAD = "a" * 40
_BASE = "b" * 40
_TRUSTED = frozenset({"rev-domain", "rev-assurance", "rev-r2"})


def _clean_live() -> LivePrQueueState:
    return LivePrQueueState(
        head_sha=_HEAD,
        base_sha=_BASE,
        is_draft=False,
        mergeable_state="clean",
        check_conclusions={
            "INTAKE-01": "success",
            "VERIFY-01": "success",
            "Code Quality Checks": "success",
        },
    )


def test_r2_and_r3_qualified_packets_enforce_train_and_authority_boundaries() -> None:
    r2_packet = CoordinatorApprovalPacket(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=2366,
        risk_class="R2",
        author_id="writer-1",
        coordinator_id="coord-1",
        expected_head_sha=_HEAD,
        expected_base_sha=_BASE,
        commit_count=1,
        issued_at_utc="2026-12-12T14:00:00Z",
        required_checks=("INTAKE-01", "VERIFY-01", "Code Quality Checks"),
        signoffs=(
            ReviewerSignoff(
                reviewer_id="rev-r2", role="assurance", head_sha=_HEAD, approved=True
            ),
        ),
    )
    d2 = evaluate_camp_mqm_gate(
        r2_packet, live=_clean_live(), trusted_reviewers=_TRUSTED
    )
    assert d2.qualified is True
    assert d2.train_discovery_eligible is True
    assert d2.auto_merge_authorized is False
    assert d2.train_promotion_authorized is False
    assert d2.shared_runtime_touched is False

    r3_packet = CoordinatorApprovalPacket(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=2367,
        risk_class="R3",
        author_id="writer-1",
        coordinator_id="coord-1",
        expected_head_sha=_HEAD,
        expected_base_sha=_BASE,
        commit_count=1,
        issued_at_utc="2026-12-12T14:00:00Z",
        required_checks=("INTAKE-01", "VERIFY-01", "Code Quality Checks"),
        signoffs=(
            ReviewerSignoff(
                reviewer_id="rev-domain", role="domain", head_sha=_HEAD, approved=True
            ),
            ReviewerSignoff(
                reviewer_id="rev-assurance",
                role="assurance",
                head_sha=_HEAD,
                approved=True,
            ),
        ),
    )
    d3 = evaluate_camp_mqm_gate(
        r3_packet, live=_clean_live(), trusted_reviewers=_TRUSTED
    )
    assert d3.qualified is True
    assert d3.train_discovery_eligible is False  # R3 never eligible for train batching
    assert d3.independent_r3_approved is False


def test_hostile_stale_sha_failed_ci_and_r3_self_approval_refuse() -> None:
    bad_packet = CoordinatorApprovalPacket(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=2368,
        risk_class="R3",
        author_id="writer-1",
        coordinator_id="coord-1",
        expected_head_sha="c" * 40,  # stale head
        expected_base_sha=_BASE,
        commit_count=2,  # multi-commit refused
        issued_at_utc="2026-12-12T14:00:00Z",
        required_checks=("INTAKE-01", "Security Scan"),
        signoffs=(
            ReviewerSignoff(
                reviewer_id="writer-1", role="domain", head_sha=_HEAD, approved=True
            ),
        ),
    )
    decision = evaluate_camp_mqm_gate(
        bad_packet,
        live=_clean_live(),
        trusted_reviewers=_TRUSTED | {"writer-1"},
    )
    assert decision.qualified is False
    assert decision.train_discovery_eligible is False
    assert any("head_sha drifted" in r for r in decision.refusal_reasons)
    assert any("single-commit" in r for r in decision.refusal_reasons)
    assert any("Security Scan" in r for r in decision.refusal_reasons)
    assert any("self-approval" in r for r in decision.refusal_reasons)
    assert any("domain" in r and "assurance" in r for r in decision.refusal_reasons)


def test_durable_journal_hash_chain_valid_and_tamper_detection() -> None:
    h0 = compute_journal_entry_hash(
        seq=0,
        timestamp_utc="2026-12-12T14:00:00Z",
        event_type="packet_verified",
        payload_sha256="1" * 64,
        prev_hash=GENESIS_PREV_HASH,
    )
    e0 = JournalEntry(
        seq=0,
        timestamp_utc="2026-12-12T14:00:00Z",
        event_type="packet_verified",
        payload_sha256="1" * 64,
        prev_hash=GENESIS_PREV_HASH,
        entry_hash=h0,
    )
    h1 = compute_journal_entry_hash(
        seq=1,
        timestamp_utc="2026-12-12T14:05:00Z",
        event_type="ci_gate_checked",
        payload_sha256="2" * 64,
        prev_hash=h0,
    )
    e1 = JournalEntry(
        seq=1,
        timestamp_utc="2026-12-12T14:05:00Z",
        event_type="ci_gate_checked",
        payload_sha256="2" * 64,
        prev_hash=h0,
        entry_hash=h1,
    )
    ok, reasons = verify_journal_hash_chain((e0, e1))
    assert ok is True
    assert reasons == ()

    tampered = JournalEntry(
        seq=1,
        timestamp_utc="2026-12-12T14:05:00Z",
        event_type="auto_merged",  # tampered event_type
        payload_sha256="2" * 64,
        prev_hash=h0,
        entry_hash=h1,
    )
    ok_bad, reasons_bad = verify_journal_hash_chain((e0, tampered))
    assert ok_bad is False
    assert any("tampered" in r for r in reasons_bad)
