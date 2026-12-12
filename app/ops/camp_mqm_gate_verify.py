"""Fail-closed CAMP-MQM merge-queue approval-packet and journal verifier (#2168).

Read-only verification slice for #2168 ("CAMP-MQM guarded persistent merge queue
controller"). Never touches the shared runtime, never auto-merges, never builds or
promotes trains, and never mutates git refs.

Governance boundaries (always enforced):
- ``auto_merge_authorized`` is always ``False``.
- ``train_promotion_authorized`` is always ``False``.
- ``shared_runtime_touched`` is always ``False``.
- ``independent_r3_approved`` is always ``False``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Final, Mapping, Sequence

ALLOWED_REPOSITORIES: Final[frozenset[str]] = frozenset(
    {"arunakulat/dutchbay-epc-model", "arunakulat/dutchbay-rag"}
)
VALID_RISK_CLASSES: Final[frozenset[str]] = frozenset({"R0", "R1", "R2", "R3"})
_UTC_TS_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
)
_HEX_40_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_HEX_64_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
GENESIS_PREV_HASH: Final[str] = "0" * 64


class CampMqmGateError(ValueError):
    """Raised when a CAMP-MQM packet or journal entry is structurally invalid."""


@dataclass(frozen=True)
class ReviewerSignoff:
    """Trusted review signoff bound to a specific PR head SHA."""

    reviewer_id: str
    role: str
    head_sha: str
    approved: bool


@dataclass(frozen=True)
class CoordinatorApprovalPacket:
    """Exact-head/base coordinator approval packet for one queued PR."""

    repository: str
    pr_number: int
    risk_class: str
    author_id: str
    coordinator_id: str
    expected_head_sha: str
    expected_base_sha: str
    commit_count: int
    issued_at_utc: str
    required_checks: tuple[str, ...]
    signoffs: tuple[ReviewerSignoff, ...]


@dataclass(frozen=True)
class LivePrQueueState:
    """Freshly observed live PR state supplied separately from the approval packet."""

    head_sha: str
    base_sha: str
    is_draft: bool
    mergeable_state: str
    check_conclusions: Mapping[str, str]


@dataclass(frozen=True)
class CampMqmGateDecision:
    """Immutable read-only CAMP-MQM queue gate decision."""

    repository: str
    pr_number: int
    risk_class: str
    qualified: bool
    train_discovery_eligible: bool
    refusal_reasons: tuple[str, ...]
    auto_merge_authorized: bool = False
    train_promotion_authorized: bool = False
    shared_runtime_touched: bool = False
    independent_r3_approved: bool = False


@dataclass(frozen=True)
class JournalEntry:
    """Single entry in a CAMP-MQM append-only hash-chained durable journal."""

    seq: int
    timestamp_utc: str
    event_type: str
    payload_sha256: str
    prev_hash: str
    entry_hash: str


def compute_journal_entry_hash(
    *,
    seq: int,
    timestamp_utc: str,
    event_type: str,
    payload_sha256: str,
    prev_hash: str,
) -> str:
    """Compute canonical SHA-256 hash for one CAMP-MQM journal entry."""
    canonical = json.dumps(
        {
            "seq": seq,
            "timestamp_utc": timestamp_utc,
            "event_type": event_type,
            "payload_sha256": payload_sha256,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def verify_journal_hash_chain(
    entries: Sequence[JournalEntry],
) -> tuple[bool, tuple[str, ...]]:
    """Verify contiguous sequence and cryptographic hash-chain integrity of a journal."""
    if not entries:
        return False, ("journal is empty",)
    reasons: list[str] = []
    expected_prev = GENESIS_PREV_HASH
    for idx, entry in enumerate(entries):
        if type(entry) is not JournalEntry:
            reasons.append(f"entries[{idx}] must be a JournalEntry")
            continue
        if type(entry.seq) is not int or entry.seq != idx:
            reasons.append(f"entries[{idx}] non-contiguous seq {entry.seq!r} != {idx}")
        if not _UTC_TS_RE.fullmatch(entry.timestamp_utc):
            reasons.append(
                f"entries[{idx}] invalid UTC timestamp {entry.timestamp_utc!r}"
            )
        if not entry.event_type.strip():
            reasons.append(f"entries[{idx}] empty event_type")
        if not _HEX_64_RE.fullmatch(entry.payload_sha256):
            reasons.append(f"entries[{idx}] invalid payload_sha256")
        if entry.prev_hash != expected_prev:
            reasons.append(
                f"entries[{idx}] broken prev_hash link: got {entry.prev_hash!r}, "
                f"expected {expected_prev!r}"
            )
        recomputed = compute_journal_entry_hash(
            seq=entry.seq,
            timestamp_utc=entry.timestamp_utc,
            event_type=entry.event_type,
            payload_sha256=entry.payload_sha256,
            prev_hash=entry.prev_hash,
        )
        if entry.entry_hash != recomputed:
            reasons.append(f"entries[{idx}] entry_hash mismatch (tampered record)")
        expected_prev = entry.entry_hash
    return (len(reasons) == 0), tuple(reasons)


def evaluate_camp_mqm_gate(
    packet: CoordinatorApprovalPacket,
    *,
    live: LivePrQueueState,
    trusted_reviewers: frozenset[str],
) -> CampMqmGateDecision:
    """Evaluate a CAMP-MQM approval packet against fresh live PR and CI state."""
    if type(packet) is not CoordinatorApprovalPacket:
        raise CampMqmGateError("packet must be an exact CoordinatorApprovalPacket")
    if type(live) is not LivePrQueueState:
        raise CampMqmGateError("live must be an exact LivePrQueueState")

    reasons: list[str] = []
    if packet.repository not in ALLOWED_REPOSITORIES:
        reasons.append(f"unsupported repository {packet.repository!r}")
    if type(packet.pr_number) is not int or packet.pr_number <= 0:
        reasons.append("pr_number must be a positive integer")
    if packet.risk_class not in VALID_RISK_CLASSES:
        reasons.append(f"invalid risk_class {packet.risk_class!r}")
    if type(packet.commit_count) is not int or packet.commit_count != 1:
        reasons.append(
            "SHA-pinned rebase slice requires single-commit PR (commit_count == 1)"
        )
    if not _UTC_TS_RE.fullmatch(packet.issued_at_utc):
        reasons.append("issued_at_utc must be YYYY-MM-DDTHH:MM:SSZ")

    if not _HEX_40_RE.fullmatch(packet.expected_head_sha) or not _HEX_40_RE.fullmatch(
        live.head_sha
    ):
        reasons.append("head_sha must be a 40-char lowercase hex SHA")
    elif packet.expected_head_sha != live.head_sha:
        reasons.append("stale approval packet: live head_sha drifted")

    if not _HEX_40_RE.fullmatch(packet.expected_base_sha) or not _HEX_40_RE.fullmatch(
        live.base_sha
    ):
        reasons.append("base_sha must be a 40-char lowercase hex SHA")
    elif packet.expected_base_sha != live.base_sha:
        reasons.append("stale approval packet: live base_sha drifted")

    if live.is_draft is not False:
        reasons.append("draft PR is not eligible for landing gate")
    if live.mergeable_state != "clean":
        reasons.append(
            f"PR mergeable_state must be 'clean', got {live.mergeable_state!r}"
        )

    if not packet.required_checks:
        reasons.append("required_checks must be non-empty")
    else:
        for check_name in packet.required_checks:
            conclusion = live.check_conclusions.get(check_name)
            if conclusion != "success":
                reasons.append(
                    f"required CI check {check_name!r} not passing (got {conclusion!r})"
                )

    if not packet.author_id.strip() or not packet.coordinator_id.strip():
        reasons.append("author_id and coordinator_id must be non-empty")

    valid_signoffs: list[ReviewerSignoff] = []
    seen_reviewers: set[str] = set()
    for idx, so in enumerate(packet.signoffs):
        if type(so) is not ReviewerSignoff:
            reasons.append(f"signoffs[{idx}] must be ReviewerSignoff")
            continue
        if so.approved is not True:
            reasons.append(f"signoffs[{idx}] is not approved")
            continue
        if so.head_sha != live.head_sha:
            reasons.append(f"signoffs[{idx}] head_sha does not match live head_sha")
            continue
        if so.reviewer_id not in trusted_reviewers:
            reasons.append(f"signoffs[{idx}] reviewer {so.reviewer_id!r} is untrusted")
            continue
        if so.reviewer_id == packet.author_id:
            reasons.append(f"signoffs[{idx}] self-approval by author is forbidden")
            continue
        if so.reviewer_id in seen_reviewers:
            reasons.append(f"signoffs[{idx}] duplicate reviewer {so.reviewer_id!r}")
            continue
        seen_reviewers.add(so.reviewer_id)
        valid_signoffs.append(so)

    if packet.risk_class == "R3":
        roles = {so.role for so in valid_signoffs}
        if len(valid_signoffs) < 2 or not {"domain", "assurance"}.issubset(roles):
            reasons.append(
                "R3 requires independent trusted 'domain' and 'assurance' signoffs"
            )
        if any(so.reviewer_id == packet.coordinator_id for so in valid_signoffs):
            reasons.append("R3 reviewers must be distinct from coordinator")
    elif packet.risk_class in VALID_RISK_CLASSES:
        if len(valid_signoffs) < 1:
            reasons.append(
                f"{packet.risk_class} requires at least one trusted non-author signoff"
            )

    qualified = len(reasons) == 0
    # Train discovery eligibility is strictly limited to qualified non-R3 PRs.
    train_eligible = qualified and packet.risk_class in {"R0", "R1", "R2"}
    return CampMqmGateDecision(
        repository=packet.repository,
        pr_number=packet.pr_number,
        risk_class=packet.risk_class,
        qualified=qualified,
        train_discovery_eligible=train_eligible,
        refusal_reasons=tuple(reasons),
        auto_merge_authorized=False,
        train_promotion_authorized=False,
        shared_runtime_touched=False,
        independent_r3_approved=False,
    )
