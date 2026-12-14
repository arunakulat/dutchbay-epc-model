"""Fail-closed superseded-writer retirement proposal bundle verifier (#2277).

Read-only JSON receipt-bundle and live-recheck evaluator built directly on top of
``app.ops.cleanup_custody``. Never mutates git refs, worktrees, or remote state.

Governance boundaries (always enforced):
- ``deletion_executed`` is always ``False``.
- ``auto_delete_authorized`` is always ``False``.
- ``remote_delete_permitted`` is always ``False``.
- ``independent_r3_approved`` is always ``False``.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Mapping

from app.ops.cleanup_custody import (
    ArchiveVerification,
    CustodyGateDecision,
    RetirementAcceptance,
    SupersededWriterEvidence,
    WorktreeCustodyRecord,
    evaluate_superseded_writer_retirement,
    superseded_writer_subject,
)

BUNDLE_SCHEMA_VERSION: Final[str] = "dutchbay.cleanup.superseded-writer-bundle.v1"
MAX_BUNDLE_BYTES: Final[int] = 262_144

_TOP_LEVEL_KEYS: Final[frozenset[str]] = frozenset(
    {"schema", "record", "evidence", "acceptances"}
)
_ARCHIVE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "bundle_path",
        "bundle_sha256",
        "restored_head_sha",
        "restored_tree_sha",
        "strict_fsck_passed",
    }
)
_RECORD_REQUIRED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "resource_id",
        "path",
        "branch_ref",
        "observed_head_sha",
        "observed_tree_sha",
        "expected_head_sha",
        "expected_tree_sha",
        "custody_owner",
        "lease_released",
        "pr_merged_head_sha",
        "pr_head_ref",
        "archive",
    }
)
_RECORD_OPTIONAL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "is_dirty",
        "has_untracked_files",
        "has_ignored_files",
        "is_locked",
        "active_process_pids",
        "unresolved_evidence_deps",
        "is_ancestor_of_main",
        "owner_branch_deletion_exception_id",
        "remote_ref_exists",
        "remote_head_sha",
        "is_open_pr_base",
    }
)
_EVIDENCE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "repository",
        "pr_number",
        "pr_head_ref",
        "merged_at",
        "original_head_sha",
        "original_tree_sha",
        "original_premerge_receipt_sha256",
        "original_recorded_at",
        "final_head_sha",
        "final_tree_sha",
        "squash_sha",
        "squash_tree_sha",
        "protected_main_sha",
        "squash_parent_count",
        "squash_on_protected_main",
        "lineage_receipt_sha256",
        "disposition_receipt_sha256",
        "archive_restore_receipt_sha256",
        "owner_authorization_receipt_sha256",
        "open_pr_head_or_base",
        "remote_ref_absent",
        "writer_id",
        "coordinator_id",
    }
)
_ACCEPTANCE_KEYS: Final[frozenset[str]] = frozenset(
    {"role", "reviewer_id", "subject_sha256", "receipt_sha256", "accepted"}
)


class SupersededWriterBundleError(ValueError):
    """Raised when a superseded-writer retirement bundle fails custody or schema checks."""


@dataclass(frozen=True)
class LiveRecheckObservation:
    """Freshly obtained live observations supplied separately from the proposal bundle."""

    current_head_sha: str
    current_tree_sha: str
    current_main_sha: str
    current_remote_ref_absent: bool
    current_open_pr_head_or_base: bool
    current_custody_released: bool
    current_worktree_clear: bool


@dataclass(frozen=True)
class SupersededWriterBundleReport:
    """Immutable read-only verification report for a superseded-writer proposal."""

    bundle_path: str
    bundle_sha256: str
    subject_sha256: str
    decision: CustodyGateDecision
    allowed: bool
    refusal_reasons: tuple[str, ...]
    deletion_executed: bool = False
    auto_delete_authorized: bool = False
    remote_delete_permitted: bool = False
    independent_r3_approved: bool = False


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, val in pairs:
        if key in out:
            raise SupersededWriterBundleError(f"duplicate JSON key detected: {key!r}")
        out[key] = val
    return out


def _reject_non_finite_constant(token: str) -> object:
    raise SupersededWriterBundleError(f"non-finite JSON constant forbidden: {token!r}")


def _read_regular_file_nofollow(path: Path) -> tuple[bytes, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise SupersededWriterBundleError(
            f"failed to open proposal bundle safely (O_NOFOLLOW): {path} ({exc})"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SupersededWriterBundleError(
                f"proposal bundle must be a regular file: {path}"
            )
        if st.st_size > MAX_BUNDLE_BYTES:
            raise SupersededWriterBundleError(
                f"proposal bundle exceeds {MAX_BUNDLE_BYTES} byte limit: {st.st_size}"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65_536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BUNDLE_BYTES:
                raise SupersededWriterBundleError(
                    f"proposal bundle grew past {MAX_BUNDLE_BYTES} byte limit"
                )
            chunks.append(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    return raw, hashlib.sha256(raw).hexdigest()


def _as_mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise SupersededWriterBundleError(f"{name} must be a JSON object")
    for k in value:
        if not isinstance(k, str):
            raise SupersededWriterBundleError(f"{name} keys must be strings")
    return value


def _req_str(mapping: Mapping[str, object], key: str, ctx: str) -> str:
    val = mapping.get(key)
    if type(val) is not str:
        raise SupersededWriterBundleError(f"{ctx}.{key} must be a string")
    return val


def _opt_str(mapping: Mapping[str, object], key: str, ctx: str) -> str | None:
    val = mapping.get(key)
    if val is None:
        return None
    if type(val) is not str:
        raise SupersededWriterBundleError(f"{ctx}.{key} must be a string or null")
    return val


def _req_bool(mapping: Mapping[str, object], key: str, ctx: str) -> bool:
    val = mapping.get(key)
    if type(val) is not bool:
        raise SupersededWriterBundleError(f"{ctx}.{key} must be a boolean")
    return val


def _opt_bool(mapping: Mapping[str, object], key: str, default: bool, ctx: str) -> bool:
    if key not in mapping:
        return default
    return _req_bool(mapping, key, ctx)


def _req_int(mapping: Mapping[str, object], key: str, ctx: str) -> int:
    val = mapping.get(key)
    if type(val) is not int:
        raise SupersededWriterBundleError(f"{ctx}.{key} must be an integer (not bool)")
    return val


def _opt_int_tuple(
    mapping: Mapping[str, object], key: str, ctx: str
) -> tuple[int, ...]:
    if key not in mapping:
        return ()
    raw = mapping[key]
    if not isinstance(raw, list):
        raise SupersededWriterBundleError(f"{ctx}.{key} must be a list of integers")
    out: list[int] = []
    for idx, item in enumerate(raw):
        if type(item) is not int:
            raise SupersededWriterBundleError(
                f"{ctx}.{key}[{idx}] must be an integer (not bool)"
            )
        out.append(item)
    return tuple(out)


def _opt_str_tuple(
    mapping: Mapping[str, object], key: str, ctx: str
) -> tuple[str, ...]:
    if key not in mapping:
        return ()
    raw = mapping[key]
    if not isinstance(raw, list):
        raise SupersededWriterBundleError(f"{ctx}.{key} must be a list of strings")
    out: list[str] = []
    for idx, item in enumerate(raw):
        if type(item) is not str:
            raise SupersededWriterBundleError(f"{ctx}.{key}[{idx}] must be a string")
        out.append(item)
    return tuple(out)


def _parse_archive(raw: object) -> ArchiveVerification:
    m = _as_mapping(raw, "record.archive")
    unknown = set(m) - _ARCHIVE_KEYS
    missing = _ARCHIVE_KEYS - set(m)
    if unknown or missing:
        raise SupersededWriterBundleError(
            f"record.archive key mismatch: missing={sorted(missing)}, unknown={sorted(unknown)}"
        )
    return ArchiveVerification(
        bundle_path=_req_str(m, "bundle_path", "record.archive"),
        bundle_sha256=_req_str(m, "bundle_sha256", "record.archive"),
        restored_head_sha=_req_str(m, "restored_head_sha", "record.archive"),
        restored_tree_sha=_req_str(m, "restored_tree_sha", "record.archive"),
        strict_fsck_passed=_req_bool(m, "strict_fsck_passed", "record.archive"),
    )


def _parse_record(raw: object) -> WorktreeCustodyRecord:
    m = _as_mapping(raw, "record")
    allowed = _RECORD_REQUIRED_KEYS | _RECORD_OPTIONAL_KEYS
    unknown = set(m) - allowed
    missing = _RECORD_REQUIRED_KEYS - set(m)
    if unknown or missing:
        raise SupersededWriterBundleError(
            f"record key mismatch: missing={sorted(missing)}, unknown={sorted(unknown)}"
        )
    return WorktreeCustodyRecord(
        resource_id=_req_str(m, "resource_id", "record"),
        path=_req_str(m, "path", "record"),
        branch_ref=_req_str(m, "branch_ref", "record"),
        observed_head_sha=_req_str(m, "observed_head_sha", "record"),
        observed_tree_sha=_req_str(m, "observed_tree_sha", "record"),
        expected_head_sha=_req_str(m, "expected_head_sha", "record"),
        expected_tree_sha=_req_str(m, "expected_tree_sha", "record"),
        custody_owner=_req_str(m, "custody_owner", "record"),
        lease_released=_req_bool(m, "lease_released", "record"),
        is_dirty=_opt_bool(m, "is_dirty", False, "record"),
        has_untracked_files=_opt_bool(m, "has_untracked_files", False, "record"),
        has_ignored_files=_opt_bool(m, "has_ignored_files", False, "record"),
        is_locked=_opt_bool(m, "is_locked", False, "record"),
        active_process_pids=_opt_int_tuple(m, "active_process_pids", "record"),
        unresolved_evidence_deps=_opt_str_tuple(
            m, "unresolved_evidence_deps", "record"
        ),
        pr_merged_head_sha=_req_str(m, "pr_merged_head_sha", "record"),
        is_ancestor_of_main=_opt_bool(m, "is_ancestor_of_main", False, "record"),
        archive=_parse_archive(m["archive"]),
        owner_branch_deletion_exception_id=_opt_str(
            m, "owner_branch_deletion_exception_id", "record"
        ),
        pr_head_ref=_req_str(m, "pr_head_ref", "record"),
        remote_ref_exists=_opt_bool(m, "remote_ref_exists", False, "record"),
        remote_head_sha=_opt_str(m, "remote_head_sha", "record"),
        is_open_pr_base=_opt_bool(m, "is_open_pr_base", False, "record"),
    )


def _parse_evidence(raw: object) -> SupersededWriterEvidence:
    m = _as_mapping(raw, "evidence")
    unknown = set(m) - _EVIDENCE_KEYS
    missing = _EVIDENCE_KEYS - set(m)
    if unknown or missing:
        raise SupersededWriterBundleError(
            f"evidence key mismatch: missing={sorted(missing)}, unknown={sorted(unknown)}"
        )
    return SupersededWriterEvidence(
        repository=_req_str(m, "repository", "evidence"),
        pr_number=_req_int(m, "pr_number", "evidence"),
        pr_head_ref=_req_str(m, "pr_head_ref", "evidence"),
        merged_at=_req_str(m, "merged_at", "evidence"),
        original_head_sha=_req_str(m, "original_head_sha", "evidence"),
        original_tree_sha=_req_str(m, "original_tree_sha", "evidence"),
        original_premerge_receipt_sha256=_req_str(
            m, "original_premerge_receipt_sha256", "evidence"
        ),
        original_recorded_at=_req_str(m, "original_recorded_at", "evidence"),
        final_head_sha=_req_str(m, "final_head_sha", "evidence"),
        final_tree_sha=_req_str(m, "final_tree_sha", "evidence"),
        squash_sha=_req_str(m, "squash_sha", "evidence"),
        squash_tree_sha=_req_str(m, "squash_tree_sha", "evidence"),
        protected_main_sha=_req_str(m, "protected_main_sha", "evidence"),
        squash_parent_count=_req_int(m, "squash_parent_count", "evidence"),
        squash_on_protected_main=_req_bool(m, "squash_on_protected_main", "evidence"),
        lineage_receipt_sha256=_req_str(m, "lineage_receipt_sha256", "evidence"),
        disposition_receipt_sha256=_req_str(
            m, "disposition_receipt_sha256", "evidence"
        ),
        archive_restore_receipt_sha256=_req_str(
            m, "archive_restore_receipt_sha256", "evidence"
        ),
        owner_authorization_receipt_sha256=_req_str(
            m, "owner_authorization_receipt_sha256", "evidence"
        ),
        open_pr_head_or_base=_req_bool(m, "open_pr_head_or_base", "evidence"),
        remote_ref_absent=_req_bool(m, "remote_ref_absent", "evidence"),
        writer_id=_req_str(m, "writer_id", "evidence"),
        coordinator_id=_req_str(m, "coordinator_id", "evidence"),
    )


def _parse_acceptances(raw: object) -> tuple[RetirementAcceptance, ...]:
    if not isinstance(raw, list):
        raise SupersededWriterBundleError("acceptances must be a JSON list")
    out: list[RetirementAcceptance] = []
    for idx, entry in enumerate(raw):
        m = _as_mapping(entry, f"acceptances[{idx}]")
        unknown = set(m) - _ACCEPTANCE_KEYS
        missing = _ACCEPTANCE_KEYS - set(m)
        if unknown or missing:
            raise SupersededWriterBundleError(
                f"acceptances[{idx}] key mismatch: missing={sorted(missing)}, "
                f"unknown={sorted(unknown)}"
            )
        out.append(
            RetirementAcceptance(
                role=_req_str(m, "role", f"acceptances[{idx}]"),
                reviewer_id=_req_str(m, "reviewer_id", f"acceptances[{idx}]"),
                subject_sha256=_req_str(m, "subject_sha256", f"acceptances[{idx}]"),
                receipt_sha256=_req_str(m, "receipt_sha256", f"acceptances[{idx}]"),
                accepted=_req_bool(m, "accepted", f"acceptances[{idx}]"),
            )
        )
    return tuple(out)


def verify_superseded_writer_bundle(
    bundle_path: Path | str,
    *,
    live: LiveRecheckObservation,
) -> SupersededWriterBundleReport:
    """Verify a superseded-writer retirement proposal bundle against live state."""
    if type(live) is not LiveRecheckObservation:
        raise SupersededWriterBundleError(
            "live must be an exact LiveRecheckObservation instance"
        )
    path = Path(bundle_path)
    raw_bytes, bundle_sha256 = _read_regular_file_nofollow(path)
    try:
        decoded = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SupersededWriterBundleError(
            f"invalid UTF-8/JSON in proposal bundle: {exc}"
        ) from exc

    root = _as_mapping(decoded, "bundle")
    unknown = set(root) - _TOP_LEVEL_KEYS
    missing = _TOP_LEVEL_KEYS - set(root)
    if unknown or missing:
        raise SupersededWriterBundleError(
            f"bundle top-level key mismatch: missing={sorted(missing)}, unknown={sorted(unknown)}"
        )
    if root["schema"] != BUNDLE_SCHEMA_VERSION:
        raise SupersededWriterBundleError(
            f"unsupported bundle schema {root['schema']!r}; expected {BUNDLE_SCHEMA_VERSION!r}"
        )

    record = _parse_record(root["record"])
    evidence = _parse_evidence(root["evidence"])
    acceptances = _parse_acceptances(root["acceptances"])
    subject_sha256 = superseded_writer_subject(record, evidence)

    decision = evaluate_superseded_writer_retirement(
        record,
        evidence,
        acceptances,
        current_head_sha=live.current_head_sha,
        current_tree_sha=live.current_tree_sha,
        current_main_sha=live.current_main_sha,
        current_remote_ref_absent=live.current_remote_ref_absent,
        current_open_pr_head_or_base=live.current_open_pr_head_or_base,
        current_custody_released=live.current_custody_released,
        current_worktree_clear=live.current_worktree_clear,
    )
    return SupersededWriterBundleReport(
        bundle_path=str(path),
        bundle_sha256=bundle_sha256,
        subject_sha256=subject_sha256,
        decision=decision,
        allowed=decision.allowed,
        refusal_reasons=decision.refusal_reasons,
        deletion_executed=False,
        auto_delete_authorized=False,
        remote_delete_permitted=False,
        independent_r3_approved=False,
    )
