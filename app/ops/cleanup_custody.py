"""CLEANUP-01 worktree custody reconciliation and archive-gated branch retirement (#2002).

Fail-closed governance gate enforcing C01–C06 of #2002 without mutating any local
repository, worktree, branch, or virtual environment.

Core invariants:
- No generic ``force`` or override parameter: CLEANUP-01 cannot be bypassed.
- Refuses dirty, untracked, ignored, locked, active-process, unknown-custody, or
  unreleased-lease resources.
- Refuses protected persistent virtual environments and active base refs (``main``).
- Refuses stale exact heads, branch-name-only merge claims (head SHA mismatch),
  unmerged PRs without verified recovery archives, failed strict fsck, unresolved
  evidence dependencies, and concurrent TOCTOU head/tree changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, Optional, Tuple

__all__ = [
    "PROTECTED_BASE_REFS",
    "VALID_ACTIONS",
    "ArchiveVerification",
    "WorktreeCustodyRecord",
    "CustodyGateDecision",
    "evaluate_cleanup_retirement",
]

#: Active base refs that may never be retired or deleted under CLEANUP-01.
PROTECTED_BASE_REFS: frozenset[str] = frozenset(
    {
        "main",
        "master",
        "origin/main",
        "origin/master",
        "refs/heads/main",
        "refs/heads/master",
        "refs/remotes/origin/main",
        "refs/remotes/origin/master",
    }
)

VALID_ACTIONS: frozenset[str] = frozenset({"retire_worktree", "retire_branch"})


def _is_hex_digest(value: Optional[str], length: int) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


def _is_protected_venv_path(path: str, protected_venv_paths: Iterable[str]) -> bool:
    norm = path.replace("\\", "/").rstrip("/")
    parts = PurePosixPath(norm).parts
    if any(part == ".venv" or part.startswith(".venv") for part in parts):
        return True
    for protected in protected_venv_paths:
        pnorm = protected.replace("\\", "/").rstrip("/")
        if not pnorm:
            continue
        if (
            norm == pnorm
            or norm.startswith(pnorm + "/")
            or pnorm.startswith(norm + "/")
        ):
            return True
    return False


@dataclass(frozen=True)
class ArchiveVerification:
    """Verified recovery bundle proof for a historical ref or worktree (#2002 C02)."""

    bundle_path: str
    bundle_sha256: str
    restored_head_sha: str
    restored_tree_sha: str
    strict_fsck_passed: bool


@dataclass(frozen=True)
class WorktreeCustodyRecord:
    """Preflight custody, cleanliness, ancestry, and archive record for one target (#2002)."""

    resource_id: str
    path: str
    branch_ref: Optional[str]
    observed_head_sha: str
    observed_tree_sha: str
    expected_head_sha: str
    expected_tree_sha: str
    custody_owner: Optional[str]
    lease_released: bool
    is_dirty: bool = False
    has_untracked_files: bool = False
    has_ignored_files: bool = False
    is_locked: bool = False
    active_process_pids: Tuple[int, ...] = ()
    unresolved_evidence_deps: Tuple[str, ...] = ()
    pr_merged_head_sha: Optional[str] = None
    is_ancestor_of_main: bool = False
    archive: Optional[ArchiveVerification] = None
    owner_branch_deletion_exception_id: Optional[str] = None


@dataclass(frozen=True)
class CustodyGateDecision:
    """Fail-closed CLEANUP-01 retirement decision with explicit refusal reasons."""

    resource_id: str
    action: str
    allowed: bool
    refusal_reasons: Tuple[str, ...]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "action": self.action,
            "allowed": self.allowed,
            "refusal_reasons": list(self.refusal_reasons),
        }


def _validate_archive(
    archive: Optional[ArchiveVerification],
    *,
    expected_head_sha: str,
    expected_tree_sha: str,
) -> Tuple[bool, Tuple[str, ...]]:
    if archive is None:
        return False, ("missing verified recovery archive",)
    reasons: list[str] = []
    if not archive.bundle_path.strip():
        reasons.append("archive bundle_path is empty")
    if not _is_hex_digest(archive.bundle_sha256, 64):
        reasons.append("archive bundle_sha256 is not a valid 64-char hex digest")
    if not archive.strict_fsck_passed:
        reasons.append("archive strict fsck verification failed")
    if archive.restored_head_sha.lower() != expected_head_sha.lower():
        reasons.append("archive restored_head_sha does not match expected_head_sha")
    if archive.restored_tree_sha.lower() != expected_tree_sha.lower():
        reasons.append("archive restored_tree_sha does not match expected_tree_sha")
    return (len(reasons) == 0), tuple(reasons)


def evaluate_cleanup_retirement(
    record: WorktreeCustodyRecord,
    *,
    action: str = "retire_worktree",
    current_head_sha: Optional[str] = None,
    current_tree_sha: Optional[str] = None,
    protected_venv_paths: Iterable[str] = (),
) -> CustodyGateDecision:
    """Evaluate whether a worktree or historical branch passes CLEANUP-01 gates (#2002).

    Deliberately exposes no generic ``force`` or override switch.
    """
    if action not in VALID_ACTIONS:
        raise ValueError(
            f"Unsupported action {action!r}; expected one of {sorted(VALID_ACTIONS)}"
        )

    reasons: list[str] = []

    # 1. Protected persistent venv and active base refs
    if _is_protected_venv_path(record.path, protected_venv_paths):
        reasons.append("target overlaps protected persistent virtual environment")
    if (
        record.branch_ref is not None
        and record.branch_ref.strip() in PROTECTED_BASE_REFS
    ):
        reasons.append(f"active base ref '{record.branch_ref}' is protected")

    # 2. Custody and lease release
    if not isinstance(record.custody_owner, str) or not record.custody_owner.strip():
        reasons.append("unknown custody owner")
    if not record.lease_released:
        reasons.append("custody lease has not been explicitly released")

    # 3. Cleanliness, locks, active processes, and evidence dependencies
    if record.is_dirty:
        reasons.append("working tree is dirty")
    if record.has_untracked_files:
        reasons.append("working tree contains untracked files")
    if record.has_ignored_files:
        reasons.append("working tree contains ignored files requiring reconciliation")
    if record.is_locked:
        reasons.append("worktree is locked")
    if record.active_process_pids:
        reasons.append(
            f"active process references detected (pids={list(record.active_process_pids)})"
        )
    if record.unresolved_evidence_deps:
        reasons.append(
            f"unresolved evidence dependencies ({len(record.unresolved_evidence_deps)})"
        )

    # 4. Exact-head and tree binding (preflight + concurrent TOCTOU recheck)
    if not _is_hex_digest(record.expected_head_sha, 40) or not _is_hex_digest(
        record.observed_head_sha, 40
    ):
        reasons.append("invalid 40-char head SHA")
    elif record.observed_head_sha.lower() != record.expected_head_sha.lower():
        reasons.append("stale exact head SHA (observed != expected)")

    if not _is_hex_digest(record.expected_tree_sha, 40) or not _is_hex_digest(
        record.observed_tree_sha, 40
    ):
        reasons.append("invalid 40-char tree SHA")
    elif record.observed_tree_sha.lower() != record.expected_tree_sha.lower():
        reasons.append("stale exact tree SHA (observed != expected)")

    if current_head_sha is not None and (
        current_head_sha.lower() != record.expected_head_sha.lower()
    ):
        reasons.append("concurrent state change detected: live head SHA drifted")
    if current_tree_sha is not None and (
        current_tree_sha.lower() != record.expected_tree_sha.lower()
    ):
        reasons.append("concurrent state change detected: live tree SHA drifted")

    # 5. Merged-head vs archive-gated retirement
    exact_merged = (
        record.pr_merged_head_sha is not None
        and _is_hex_digest(record.pr_merged_head_sha, 40)
        and record.pr_merged_head_sha.lower() == record.expected_head_sha.lower()
        and record.is_ancestor_of_main
    )
    archive_ok, archive_reasons = _validate_archive(
        record.archive,
        expected_head_sha=record.expected_head_sha,
        expected_tree_sha=record.expected_tree_sha,
    )

    if action == "retire_worktree":
        if not exact_merged and not archive_ok:
            if record.pr_merged_head_sha is not None:
                reasons.append(
                    "branch/PR merged-head mismatch (branch name is not a merged-head gate pass)"
                )
            else:
                reasons.append("unmerged PR without verified recovery archive")
            reasons.extend(archive_reasons)
    else:  # retire_branch
        if not exact_merged:
            has_exception = isinstance(
                record.owner_branch_deletion_exception_id, str
            ) and bool(record.owner_branch_deletion_exception_id.strip())
            if not (archive_ok and has_exception):
                if record.pr_merged_head_sha is not None:
                    reasons.append(
                        "branch/PR merged-head mismatch; local branch deletion requires "
                        "verified archive and explicit owner exception"
                    )
                else:
                    reasons.append(
                        "unmerged branch deletion requires exact live merge gate or "
                        "verified archive plus explicit owner exception"
                    )
                if not archive_ok:
                    reasons.extend(archive_reasons)
                if not has_exception:
                    reasons.append(
                        "missing explicit owner_branch_deletion_exception_id"
                    )

    return CustodyGateDecision(
        resource_id=record.resource_id,
        action=action,
        allowed=len(reasons) == 0,
        refusal_reasons=tuple(reasons),
    )
