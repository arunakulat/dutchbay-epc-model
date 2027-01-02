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

import hashlib
import json
import posixpath
import re
from dataclasses import asdict, dataclass
from datetime import datetime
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
    "SupersededWriterEvidence",
    "RetirementAcceptance",
    "superseded_writer_subject",
    "evaluate_superseded_writer_retirement",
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

#: Last part of a ref that names an active base ref, or a pointer that can lead to one.
_PROTECTED_LAST_PARTS: frozenset[str] = frozenset(
    {"main", "master", "@", "head", "fetch_head", "orig_head", "merge_head"}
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


def _is_protected_ref(ref: str) -> bool:
    """Whether ``ref`` may name an active base ref in any spelling Git accepts.

    Upper and lower case count as one, because a Mac file system treats them so. The last
    part decides, so ``heads/main`` and any remote's ``main`` are protected. Revision
    syntax (``main~0``, ``@``) names a commit and not a branch, so it is refused as well.
    """
    name = re.sub(r"/+", "/", ref.strip().replace("\\", "/")).strip("/").lower()
    if not name or ".." in name or "@{" in name or name.endswith((".", ".lock")):
        return True
    if any(ch.isspace() or not ch.isprintable() or ch in "~^:?*[" for ch in name):
        return True
    last = name.rsplit("/", 1)[-1]
    return last in _PROTECTED_LAST_PARTS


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
    if (
        not _is_hex_digest(archive.bundle_sha256, 64)
        or archive.bundle_sha256 != archive.bundle_sha256.lower()
    ):
        reasons.append(
            "archive bundle_sha256 is not a valid 64-char lowercase hex digest"
        )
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
        and record.branch_ref.strip()
        and _is_protected_ref(record.branch_ref)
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


@dataclass(frozen=True)
class SupersededWriterEvidence:
    """Externally verified, exact-subject facts for the local-only squash route.

    Receipt digests identify retained evidence, not self-authenticating authority.
    The coordinator must obtain the live observations and authenticate the
    distinct acceptance records independently of the writer.
    """

    repository: str
    pr_number: int
    pr_head_ref: str
    merged_at: str
    original_head_sha: str
    original_tree_sha: str
    original_premerge_receipt_sha256: str
    original_recorded_at: str
    final_head_sha: str
    final_tree_sha: str
    squash_sha: str
    squash_tree_sha: str
    protected_main_sha: str
    squash_parent_count: int
    squash_on_protected_main: bool
    lineage_receipt_sha256: str
    disposition_receipt_sha256: str
    archive_restore_receipt_sha256: str
    owner_authorization_receipt_sha256: str
    open_pr_head_or_base: bool
    remote_ref_absent: bool
    writer_id: str
    coordinator_id: str


@dataclass(frozen=True)
class RetirementAcceptance:
    """Independent role acceptance bound to the complete retirement subject."""

    role: str
    reviewer_id: str
    subject_sha256: str
    receipt_sha256: str
    accepted: bool


def _canon_hex_if_valid(value: Any, length: int) -> Any:
    if isinstance(value, str) and _is_hex_digest(value, length):
        return value.lower()
    return value


def _canonicalize_subject_mapping(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(v, dict):
            out[k] = _canonicalize_subject_mapping(v)
        elif k.endswith("_sha256"):
            out[k] = _canon_hex_if_valid(v, 64)
        elif k.endswith("_sha"):
            out[k] = _canon_hex_if_valid(v, 40)
        else:
            out[k] = v
    return out


def superseded_writer_subject(
    record: WorktreeCustodyRecord, evidence: SupersededWriterEvidence
) -> str:
    """Hash the exact immutable proposed retirement, including recovery identity."""
    payload = {
        "schema": "dutchbay.cleanup.superseded-writer.v1",
        "record": _canonicalize_subject_mapping(asdict(record)),
        "evidence": _canonicalize_subject_mapping(asdict(evidence)),
    }
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def evaluate_superseded_writer_retirement(
    record: WorktreeCustodyRecord,
    evidence: SupersededWriterEvidence,
    acceptances: tuple[RetirementAcceptance, ...],
    *,
    current_head_sha: str,
    current_tree_sha: str,
    current_main_sha: str,
    current_remote_ref_absent: bool,
    current_open_pr_head_or_base: bool,
    current_custody_released: bool,
    current_worktree_clear: bool,
) -> CustodyGateDecision:
    """Plan local retirement only; never mutate refs, paths or remote state.

    The live recheck arguments must be freshly obtained, not copied from the
    initial receipt. Approval is not an execution token: repeat the checks
    under exclusive custody immediately before removal and local compare-and-
    swap deletion. Independent review must cover all superseded differences.
    """
    action = "retire_branch"
    reasons: list[str] = []
    if (
        type(record) is not WorktreeCustodyRecord
        or type(evidence) is not SupersededWriterEvidence
    ):
        return CustodyGateDecision(
            "invalid", action, False, ("invalid exact receipt type",)
        )
    # Reuse every existing common custody/path/cleanliness/archive gate.
    common = evaluate_cleanup_retirement(
        record,
        action="retire_worktree",
        current_head_sha=current_head_sha,
        current_tree_sha=current_tree_sha,
    )
    reasons.extend(common.refusal_reasons)
    archive_ok, archive_reasons = _validate_archive(
        record.archive,
        expected_head_sha=record.expected_head_sha,
        expected_tree_sha=record.expected_tree_sha,
    )
    if not archive_ok:
        reasons.extend(archive_reasons)
    branch = record.branch_ref
    if (
        type(branch) is not str
        or not branch.strip()
        or branch != branch.strip()
        or branch != evidence.pr_head_ref
        or record.pr_head_ref != branch
        or branch.lower().startswith(("refs/", "heads/", "remotes/"))
        or _is_protected_ref(branch)
    ):
        reasons.append("exact non-protected same-PR local branch required")
    if evidence.repository != "arunakulat/dutchbay-epc-model":
        reasons.append("same-repository PR required")
    if (
        type(evidence.pr_number) is not int
        or evidence.pr_number <= 0
        or type(evidence.merged_at) is not str
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", evidence.merged_at)
    ):
        reasons.append("live merged PR identity required")
    try:
        original_time = datetime.strptime(
            evidence.original_recorded_at, "%Y-%m-%dT%H:%M:%SZ"
        )
        merge_time = datetime.strptime(evidence.merged_at, "%Y-%m-%dT%H:%M:%SZ")
        if (
            original_time >= merge_time
            or original_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            != evidence.original_recorded_at
        ):
            reasons.append("original writer receipt must precede the merge")
    except (TypeError, ValueError):
        reasons.append("valid pre-merge writer and merge timestamps required")
    for name in (
        "original_head_sha",
        "original_tree_sha",
        "final_head_sha",
        "final_tree_sha",
        "squash_sha",
        "squash_tree_sha",
        "protected_main_sha",
    ):
        value = getattr(evidence, name)
        if not _is_hex_digest(value, 40) or value != value.lower():
            # Git prints lower case. Another casing would pass one commit as several.
            reasons.append(f"invalid {name}")
    for name in (
        "original_premerge_receipt_sha256",
        "lineage_receipt_sha256",
        "disposition_receipt_sha256",
        "archive_restore_receipt_sha256",
        "owner_authorization_receipt_sha256",
    ):
        val64 = getattr(evidence, name)
        if not _is_hex_digest(val64, 64) or val64 != val64.lower():
            reasons.append(f"invalid {name}")
    orig_head_norm = (
        evidence.original_head_sha.lower()
        if isinstance(evidence.original_head_sha, str)
        else ""
    )
    orig_tree_norm = (
        evidence.original_tree_sha.lower()
        if isinstance(evidence.original_tree_sha, str)
        else ""
    )
    final_head_norm = (
        evidence.final_head_sha.lower()
        if isinstance(evidence.final_head_sha, str)
        else ""
    )
    final_tree_norm = (
        evidence.final_tree_sha.lower()
        if isinstance(evidence.final_tree_sha, str)
        else ""
    )
    squash_sha_norm = (
        evidence.squash_sha.lower() if isinstance(evidence.squash_sha, str) else ""
    )
    squash_tree_norm = (
        evidence.squash_tree_sha.lower()
        if isinstance(evidence.squash_tree_sha, str)
        else ""
    )
    prot_main_norm = (
        evidence.protected_main_sha.lower()
        if isinstance(evidence.protected_main_sha, str)
        else ""
    )
    rec_exp_head_norm = (
        record.expected_head_sha.lower()
        if isinstance(record.expected_head_sha, str)
        else None
    )
    rec_exp_tree_norm = (
        record.expected_tree_sha.lower()
        if isinstance(record.expected_tree_sha, str)
        else None
    )
    rec_merged_norm = (
        record.pr_merged_head_sha.lower()
        if isinstance(record.pr_merged_head_sha, str)
        else None
    )
    cur_main_norm = (
        current_main_sha.lower() if isinstance(current_main_sha, str) else None
    )
    if (
        orig_head_norm != rec_exp_head_norm
        or orig_tree_norm != rec_exp_tree_norm
        or final_head_norm != rec_merged_norm
        or orig_head_norm == final_head_norm
        or final_head_norm == squash_sha_norm
        or orig_head_norm == squash_sha_norm
    ):
        reasons.append("superseded writer/final PR identity mismatch")
    if (
        type(evidence.squash_parent_count) is not int
        or evidence.squash_parent_count != 1
        or final_tree_norm != squash_tree_norm
        or evidence.squash_on_protected_main is not True
        or prot_main_norm != cur_main_norm
        or not _is_hex_digest(current_main_sha, 40)
    ):
        reasons.append("verified squash landing and current main required")
    if (
        record.remote_ref_exists is not False
        or record.remote_head_sha is not None
        or evidence.remote_ref_absent is not True
        or current_remote_ref_absent is not True
    ):
        reasons.append("superseded route requires absent remote ref")
    if (
        record.is_open_pr_base is not False
        or evidence.open_pr_head_or_base is not False
        or current_open_pr_head_or_base is not False
    ):
        reasons.append("open PR head or base dependency")
    if (
        current_custody_released is not True
        or current_worktree_clear is not True
        or not _is_hex_digest(current_head_sha, 40)
        or not _is_hex_digest(current_tree_sha, 40)
    ):
        reasons.append("fresh exact custody and worktree recheck required")
    identities = (evidence.writer_id, evidence.coordinator_id)
    if (
        any(type(x) is not str or not x.strip() or x != x.strip() for x in identities)
        or len(set(identities)) != 2
    ):
        reasons.append("distinct writer and coordinator identities required")
    if not reasons:
        try:
            subject = superseded_writer_subject(record, evidence)
        except (TypeError, ValueError):
            return CustodyGateDecision(
                record.resource_id,
                action,
                False,
                ("invalid canonical retirement subject",),
            )
        if (
            type(acceptances) is not tuple
            or len(acceptances) != 2
            or any(type(a) is not RetirementAcceptance for a in acceptances)
        ):
            reasons.append("two independent exact-subject acceptances required")
        else:
            if any(type(a.role) is not str for a in acceptances) or {
                a.role for a in acceptances
            } != {"domain", "assurance"}:
                reasons.append("domain and assurance acceptances required")
            reviewers = [a.reviewer_id for a in acceptances]
            if (
                any(
                    type(x) is not str or not x.strip() or x != x.strip()
                    for x in reviewers
                )
                or len(set(reviewers + list(identities))) != 4
            ):
                reasons.append("reviewers must be distinct from writer/coordinator")
            if (
                any(
                    a.accepted is not True
                    or not _is_hex_digest(a.subject_sha256, 64)
                    or a.subject_sha256 != a.subject_sha256.lower()
                    or a.subject_sha256.lower() != subject
                    or not _is_hex_digest(a.receipt_sha256, 64)
                    or a.receipt_sha256 != a.receipt_sha256.lower()
                    for a in acceptances
                )
                or acceptances[0].receipt_sha256.lower()
                == acceptances[1].receipt_sha256.lower()
            ):
                reasons.append("invalid or stale independent acceptance")
    return CustodyGateDecision(record.resource_id, action, not reasons, tuple(reasons))
