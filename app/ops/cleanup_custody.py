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

import posixpath
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, Optional, Tuple

__all__ = [
    "CANONICAL_PROTECTED_VENV_PATHS",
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

#: Canonical protected persistent venv (and its resolved volume form); always enforced
#: in addition to any caller-supplied list, so an empty list is never a silent default.
CANONICAL_PROTECTED_VENV_PATHS: Tuple[str, ...] = (
    "/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv",
    "/Volumes/Data backup/MacMini_Downloads/Dutchbay_EPC_Model/.venv",
)

VALID_ACTIONS: frozenset[str] = frozenset({"retire_worktree", "retire_branch"})


def _is_hex_digest(value: Optional[str], length: int) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


def _is_protected_venv_path(path: Any, protected_venv_paths: Iterable[str]) -> bool:
    if not isinstance(path, str) or not path.strip():
        return False
    collapsed = re.sub(r"/+", "/", path.strip().replace("\\", "/"))
    norm = posixpath.normpath(collapsed).lower()
    if norm in ("", "."):
        return False
    parts = PurePosixPath(norm).parts
    if any(part == ".venv" or part.startswith(".venv") for part in parts):
        return True
    extra: Iterable[str] = (
        (protected_venv_paths,)
        if isinstance(protected_venv_paths, str)
        else protected_venv_paths
    )
    for protected in (*CANONICAL_PROTECTED_VENV_PATHS, *extra):
        if not isinstance(protected, str) or not protected.strip():
            continue
        pcollapsed = re.sub(r"/+", "/", protected.strip().replace("\\", "/"))
        pnorm = posixpath.normpath(pcollapsed).lower()
        if pnorm in ("", ".", "/"):
            continue
        norm_cmp = norm.rstrip("/") or "/"
        pnorm_cmp = pnorm.rstrip("/") or "/"
        # "/" already ends with a separator; do not double it ("//" never matches).
        norm_prefix = norm_cmp if norm_cmp.endswith("/") else norm_cmp + "/"
        pnorm_prefix = pnorm_cmp if pnorm_cmp.endswith("/") else pnorm_cmp + "/"
        if (
            norm_cmp == pnorm_cmp
            or norm_cmp.startswith(pnorm_prefix)
            or pnorm_cmp.startswith(norm_prefix)
        ):
            return True
    return False


def _non_bool_fields(obj: Any, names: Iterable[str]) -> list[str]:
    """Names of gate flags that are not literally ``bool`` (fail closed on unknown)."""
    return [name for name in names if type(getattr(obj, name)) is not bool]


_RECORD_BOOL_FLAGS: Tuple[str, ...] = (
    "lease_released",
    "is_dirty",
    "has_untracked_files",
    "has_ignored_files",
    "is_locked",
    "is_ancestor_of_main",
    "remote_ref_exists",
    "is_open_pr_base",
)


def _norm_branch_name(ref: str) -> str:
    cleaned = ref.strip()
    if cleaned.startswith("refs/heads/"):
        return cleaned[len("refs/heads/") :]
    return cleaned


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
    pr_head_ref: Optional[str] = None
    remote_ref_exists: bool = False
    remote_head_sha: Optional[str] = None
    is_open_pr_base: bool = False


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
    if not isinstance(archive, ArchiveVerification):
        return False, ("archive must be an ArchiveVerification instance",)
    reasons: list[str] = []
    if not isinstance(archive.bundle_path, str) or not archive.bundle_path.strip():
        reasons.append("archive bundle_path is empty")
    if not _is_hex_digest(archive.bundle_sha256, 64):
        reasons.append("archive bundle_sha256 is not a valid 64-char hex digest")
    if type(archive.strict_fsck_passed) is not bool:
        reasons.append("archive strict_fsck_passed must be a bool")
    elif not archive.strict_fsck_passed:
        reasons.append("archive strict fsck verification failed")
    if (
        not _is_hex_digest(expected_head_sha, 40)
        or not _is_hex_digest(archive.restored_head_sha, 40)
        or archive.restored_head_sha.lower() != expected_head_sha.lower()
    ):
        reasons.append("archive restored_head_sha does not match expected_head_sha")
    if (
        not _is_hex_digest(expected_tree_sha, 40)
        or not _is_hex_digest(archive.restored_tree_sha, 40)
        or archive.restored_tree_sha.lower() != expected_tree_sha.lower()
    ):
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

    # 0. Required target identifiers
    if not isinstance(record.resource_id, str) or not record.resource_id.strip():
        reasons.append("resource_id is empty")
    if not isinstance(record.path, str) or not record.path.strip():
        reasons.append("target path is empty")
    if action == "retire_branch" and (
        not isinstance(record.branch_ref, str)
        or not record.branch_ref.strip()
        or not _norm_branch_name(record.branch_ref)
    ):
        reasons.append("branch_ref is required for branch retirement")

    # 1. Protected persistent venv and active base refs
    if isinstance(record.path, str) and record.path.strip():
        stripped = record.path.strip().replace("\\", "/")
        if not stripped.startswith("/"):
            reasons.append(
                "target path must be absolute (relative paths cannot be proven "
                "outside the protected virtual environment)"
            )
    if _is_protected_venv_path(record.path, protected_venv_paths):
        reasons.append("target overlaps protected persistent virtual environment")
    if (
        isinstance(record.branch_ref, str)
        and record.branch_ref.strip().lower() in PROTECTED_BASE_REFS
    ):
        reasons.append(f"active base ref '{record.branch_ref}' is protected")

    # 2. Custody and lease release
    if not isinstance(record.custody_owner, str) or not record.custody_owner.strip():
        reasons.append("unknown custody owner")
    for name in _non_bool_fields(record, _RECORD_BOOL_FLAGS):
        reasons.append(f"{name} must be a bool (unknown state refuses)")
    if record.lease_released is False:
        reasons.append("custody lease has not been explicitly released")

    # 3. Cleanliness, locks, active processes, and evidence dependencies
    if record.is_dirty is True:
        reasons.append("working tree is dirty")
    if record.has_untracked_files is True:
        reasons.append("working tree contains untracked files")
    if record.has_ignored_files is True:
        reasons.append("working tree contains ignored files requiring reconciliation")
    if record.is_locked is True:
        reasons.append("worktree is locked")
    if type(record.active_process_pids) is not tuple:
        reasons.append("active_process_pids must be a tuple (unknown state refuses)")
    elif record.active_process_pids:
        reasons.append(
            f"active process references detected (pids={list(record.active_process_pids)})"
        )
    if type(record.unresolved_evidence_deps) is not tuple:
        reasons.append(
            "unresolved_evidence_deps must be a tuple (unknown state refuses)"
        )
    elif record.unresolved_evidence_deps:
        reasons.append(
            f"unresolved evidence dependencies ({len(record.unresolved_evidence_deps)})"
        )

    # 4. Exact-head and tree binding (preflight + concurrent TOCTOU recheck)
    expected_head_valid = _is_hex_digest(record.expected_head_sha, 40)
    expected_tree_valid = _is_hex_digest(record.expected_tree_sha, 40)

    if not expected_head_valid or not _is_hex_digest(record.observed_head_sha, 40):
        reasons.append("invalid 40-char head SHA")
    elif record.observed_head_sha.lower() != record.expected_head_sha.lower():
        reasons.append("stale exact head SHA (observed != expected)")

    if not expected_tree_valid or not _is_hex_digest(record.observed_tree_sha, 40):
        reasons.append("invalid 40-char tree SHA")
    elif record.observed_tree_sha.lower() != record.expected_tree_sha.lower():
        reasons.append("stale exact tree SHA (observed != expected)")

    if current_head_sha is not None and (
        not expected_head_valid
        or not _is_hex_digest(current_head_sha, 40)
        or current_head_sha.lower() != record.expected_head_sha.lower()
    ):
        reasons.append("concurrent state change detected: live head SHA drifted")
    if current_tree_sha is not None and (
        not expected_tree_valid
        or not _is_hex_digest(current_tree_sha, 40)
        or current_tree_sha.lower() != record.expected_tree_sha.lower()
    ):
        reasons.append("concurrent state change detected: live tree SHA drifted")

    # 4b. CLEANUP-01 branch-deletion guards (PR head.ref, remote parity, open PR base)
    if record.pr_head_ref is not None:
        if (
            not isinstance(record.pr_head_ref, str)
            or not record.pr_head_ref.strip()
            or not _norm_branch_name(record.pr_head_ref)
            or not isinstance(record.branch_ref, str)
            or not record.branch_ref.strip()
            or _norm_branch_name(record.pr_head_ref)
            != _norm_branch_name(record.branch_ref)
        ):
            reasons.append("PR head.ref does not match branch_ref")
    if record.remote_ref_exists is not False:
        if (
            not expected_head_valid
            or not _is_hex_digest(record.remote_head_sha, 40)
            or record.remote_head_sha.lower() != record.expected_head_sha.lower()  # type: ignore[union-attr]
        ):
            reasons.append("remote ref head SHA does not match expected_head_sha")
    if record.is_open_pr_base is not False:
        reasons.append("branch_ref is in use as an open PR base")

    # 5. Merged-head vs archive-gated retirement
    merged_head_matches = (
        expected_head_valid
        and record.pr_merged_head_sha is not None
        and _is_hex_digest(record.pr_merged_head_sha, 40)
        and record.pr_merged_head_sha.lower() == record.expected_head_sha.lower()
    )
    exact_merged = merged_head_matches and record.is_ancestor_of_main is True
    archive_ok, archive_reasons = _validate_archive(
        record.archive,
        expected_head_sha=record.expected_head_sha,
        expected_tree_sha=record.expected_tree_sha,
    )

    if action == "retire_worktree":
        if not exact_merged and not archive_ok:
            if merged_head_matches and record.is_ancestor_of_main is not True:
                reasons.append("merged head is not an ancestor of origin/main")
            elif record.pr_merged_head_sha is not None:
                reasons.append(
                    "branch/PR merged-head mismatch (branch name is not a merged-head gate pass)"
                )
            else:
                reasons.append("unmerged PR without verified recovery archive")
            reasons.extend(archive_reasons)
    else:  # retire_branch
        has_exception = isinstance(
            record.owner_branch_deletion_exception_id, str
        ) and bool(record.owner_branch_deletion_exception_id.strip())
        if exact_merged and not (archive_ok and has_exception):
            if (
                not isinstance(record.pr_head_ref, str)
                or not record.pr_head_ref.strip()
            ):
                reasons.append(
                    "pr_head_ref is required for merged-PR branch retirement"
                )
        if not exact_merged:
            if not (archive_ok and has_exception):
                if merged_head_matches and record.is_ancestor_of_main is not True:
                    reasons.append(
                        "merged head is not an ancestor of origin/main; local branch "
                        "deletion requires verified archive and explicit owner exception"
                    )
                elif record.pr_merged_head_sha is not None:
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
