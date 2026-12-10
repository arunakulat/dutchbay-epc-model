"""Read-only reconciliation of transcript candidates against a repo snapshot.

T02c of #2208. Compares the issue/PR numbers and commit-like tokens cited by
``scripts.transcript_extract`` candidates with a caller-supplied, already
observed snapshot of repository state. Pure function: it never fetches
anything, so the snapshot's own source and observation time bound every
result. A claim the snapshot contradicts stays listed and marked; a claim the
snapshot confirms is still only a review candidate. Nothing is applied.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if not TYPE_CHECKING and __package__:
    from . import transcript_extract as extract_mod
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import transcript_extract as extract_mod

Candidate = extract_mod.Candidate
ExtractionReceipt = extract_mod.ExtractionReceipt

SUPPORTED_SCHEMA = "transcript.extract-candidate.v1"
_SHA = re.compile(r"[0-9a-f]{40}")
_ISSUE_REF = re.compile(r"#([1-9][0-9]{0,6})")
_SHORT_SHA = re.compile(r"[0-9a-f]{7,40}")

ItemKind = Literal["issue", "pull_request"]
ItemState = Literal["open", "closed"]
Status = Literal[
    "confirmed",
    "contradicted",
    "hedged_unresolved",
    "context_only",
    "not_in_snapshot",
    "ambiguous",
]


@dataclass(frozen=True)
class SnapshotItem:
    number: int
    kind: ItemKind
    state: ItemState
    merged: bool
    merge_commit_sha: str | None


@dataclass(frozen=True)
class RepoSnapshot:
    repository: str
    observed_at: str  # caller's ISO-8601 observation time, not checked live
    source: str  # how the caller observed it, e.g. an API endpoint
    items: tuple[SnapshotItem, ...]
    main_commits: tuple[str, ...]  # full 40-hex SHAs on the default branch


@dataclass(frozen=True)
class Reconciliation:
    conversation_id: str
    message_id: str
    start: int
    end: int
    quote_sha256: str
    kind: str
    reference: str
    status: Status
    observed: str


@dataclass(frozen=True)
class ReconcileReceipt:
    source_sha256: str
    repository: str
    observed_at: str
    snapshot_source: str
    results: tuple[Reconciliation, ...]
    contradicted_count: int
    schema: str = "transcript.reconcile-candidate.v1"
    authority: str = "untrusted_unreviewed_private_candidate"
    disposition: str = "review_required_no_automatic_apply"


def _check_snapshot(snapshot: object) -> RepoSnapshot:
    if not isinstance(snapshot, RepoSnapshot):
        raise ValueError("snapshot is not a RepoSnapshot")
    if not snapshot.repository or not snapshot.observed_at or not snapshot.source:
        raise ValueError("snapshot must name its repository, time and source")
    numbers = [i.number for i in snapshot.items]
    if len(set(numbers)) != len(numbers):
        raise ValueError("snapshot repeats an item number")
    for item in snapshot.items:
        if type(item.number) is not int or item.number < 1:
            raise ValueError("item number must be a positive integer")
        if item.kind not in ("issue", "pull_request"):
            raise ValueError("unknown item kind")
        if item.state not in ("open", "closed"):
            raise ValueError("unknown item state")
        if item.merged and (item.kind != "pull_request" or item.state != "closed"):
            raise ValueError("only a closed pull request can be merged")
        sha = item.merge_commit_sha
        if sha is not None and (not item.merged or _SHA.fullmatch(sha) is None):
            raise ValueError("merge commit needs a merged item and a full SHA")
    if any(_SHA.fullmatch(c) is None for c in snapshot.main_commits):
        raise ValueError("main commits must be full lowercase SHAs")
    return snapshot


def _item_status(candidate: Candidate, item: SnapshotItem) -> tuple[Status, str]:
    if item.kind == "pull_request":
        observed = "merged" if item.merged else f"{item.state}_unmerged"
        done = item.merged
    else:
        observed = item.state
        done = item.state == "closed"
    if candidate.kind != "completion":
        return "context_only", observed
    if candidate.uncertain:
        return "hedged_unresolved", observed
    claims_done = not candidate.negated
    return ("confirmed" if done == claims_done else "contradicted"), observed


def _commit_status(
    candidate: Candidate, token: str, commits: tuple[str, ...]
) -> tuple[Status, str]:
    hits = {c for c in commits if c.startswith(token)}
    if len(hits) > 1:
        return "ambiguous", f"{len(hits)}_main_commits_share_prefix"
    if not hits:
        return "not_in_snapshot", "not_on_main_in_snapshot"
    if candidate.kind != "completion":
        return "context_only", "on_main"
    if candidate.uncertain:
        return "hedged_unresolved", "on_main"
    return ("contradicted" if candidate.negated else "confirmed"), "on_main"


def reconcile(
    extraction: ExtractionReceipt, snapshot: RepoSnapshot
) -> ReconcileReceipt:
    """Check candidate references against ``snapshot``; no I/O, no apply."""
    if not isinstance(extraction, ExtractionReceipt):
        raise ValueError("extraction is not an ExtractionReceipt")
    if extraction.schema != SUPPORTED_SCHEMA:
        raise ValueError(f"schema {extraction.schema!r} is not supported")
    snap = _check_snapshot(snapshot)
    items = {i.number: i for i in snap.items}
    main = set(snap.main_commits)
    merge_shas = {i.merge_commit_sha: i for i in snap.items if i.merge_commit_sha}
    results: list[Reconciliation] = []
    for c in extraction.candidates:
        for ref in c.references:
            status: Status
            issue = _ISSUE_REF.fullmatch(ref)
            if issue is not None:
                item = items.get(int(issue.group(1)))
                if item is None:
                    status, observed = "not_in_snapshot", "absent"
                else:
                    status, observed = _item_status(c, item)
            elif _SHORT_SHA.fullmatch(ref) is not None:
                status, observed = _commit_status(c, ref, snap.main_commits)
                # Name the PR only when the token resolves to one main commit.
                merged_by = [
                    item
                    for sha, item in merge_shas.items()
                    if sha.startswith(ref) and sha in main
                ]
                if len(merged_by) == 1 and observed == "on_main":
                    observed += f";merge_of_#{merged_by[0].number}"
            else:
                raise ValueError("candidate carries an unrecognized reference")
            results.append(
                Reconciliation(
                    c.conversation_id,
                    c.message_id,
                    c.start,
                    c.end,
                    c.quote_sha256,
                    c.kind,
                    ref,
                    status,
                    observed,
                )
            )
    results.sort(
        key=lambda r: (r.conversation_id, r.message_id, r.start, r.kind, r.reference)
    )
    return ReconcileReceipt(
        extraction.source_sha256,
        snap.repository,
        snap.observed_at,
        snap.source,
        tuple(results),
        sum(1 for r in results if r.status == "contradicted"),
    )
