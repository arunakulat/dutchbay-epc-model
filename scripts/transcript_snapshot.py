"""Build a T02c ``RepoSnapshot`` from caller-supplied GitHub REST JSON.

T02d of #2208. The caller fetches repository state itself (for example with
``gh api``) and passes the response bytes here. This module never fetches
anything: no network, filesystem, CLI, model, memory or tracker access. It
parses three JSON arrays as GitHub's REST API returns them (issues, pulls and
commits), checks they agree with each other and with the named repository,
and returns a validated, sorted snapshot. Inconsistent or malformed input is
refused rather than guessed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

if not TYPE_CHECKING and __package__:
    from . import transcript_reconcile as reconcile_mod
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import transcript_reconcile as reconcile_mod

RepoSnapshot = reconcile_mod.RepoSnapshot
SnapshotItem = reconcile_mod.SnapshotItem
ItemKind = reconcile_mod.ItemKind
ItemState = reconcile_mod.ItemState

MAX_BYTES = 32 * 1024 * 1024
MAX_ENTRIES = 200_000  # arch01: operational transcript snapshot entry cap
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class _Seen:
    kind: ItemKind
    state: ItemState
    merged: bool | None  # None: payload did not say
    merge_commit_sha: str | None


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _bad_constant(_: str) -> Any:
    raise ValueError("nonfinite JSON constant")


def _array(raw: bytes | None, name: str) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if type(raw) is not bytes or len(raw) > MAX_BYTES:
        raise ValueError(f"{name} payload must be bytes within the size limit")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_bad_constant
        )
    except (UnicodeError, RecursionError, ValueError) as exc:
        raise ValueError(f"{name} payload is not valid JSON") from exc
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        raise ValueError(f"{name} payload must be a bounded JSON array")
    if any(not isinstance(v, dict) for v in value):
        raise ValueError(f"{name} entries must be objects")
    return value


def _number(entry: dict[str, Any]) -> int:
    n = entry.get("number")
    if type(n) is not int or n < 1:
        raise ValueError("item number must be a positive integer")
    return n


def _state(entry: dict[str, Any]) -> ItemState:
    state = entry.get("state")
    if state == "open":
        return "open"
    if state == "closed":
        return "closed"
    raise ValueError("item state must be open or closed")


def _merged_at(value: object) -> bool:
    if value is None:
        return False
    try:
        if not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is None:
            raise ValueError
    except ValueError as exc:
        raise ValueError("merged_at must be null or an ISO-8601 timestamp") from exc
    return True


def _repo_url_matches(url: object, repository: str) -> bool:
    return isinstance(url, str) and url.lower().endswith("/repos/" + repository.lower())


def _from_issue(entry: dict[str, Any], repository: str) -> _Seen:
    if "repository_url" in entry and not _repo_url_matches(
        entry["repository_url"], repository
    ):
        raise ValueError("issue belongs to another repository")
    state = _state(entry)
    pr = entry.get("pull_request")
    if pr is None:
        return _Seen("issue", state, False, None)
    if not isinstance(pr, dict):
        raise ValueError("pull_request marker must be an object")
    merged = _merged_at(pr["merged_at"]) if "merged_at" in pr else None
    return _Seen("pull_request", state, merged, None)


def _from_pull(entry: dict[str, Any], repository: str) -> _Seen:
    # An omitted base is unchecked; a present one must name this repository.
    # A null or malformed base or base.repo is refused, never skipped.
    if "base" in entry:
        base = entry["base"]
        repo = base.get("repo") if isinstance(base, dict) else None
        full = repo.get("full_name") if isinstance(repo, dict) else None
        if not isinstance(full, str) or full.lower() != repository.lower():
            raise ValueError("pull request targets another repository")
    if "merged_at" not in entry:
        raise ValueError("pull request entry lacks merged_at")
    merged = _merged_at(entry["merged_at"])
    sha = entry.get("merge_commit_sha")
    # GitHub fills merge_commit_sha with a test merge for unmerged PRs; ignore it.
    if not merged:
        sha = None
    elif sha is not None and (not isinstance(sha, str) or _SHA.fullmatch(sha) is None):
        raise ValueError("merge_commit_sha must be a full lowercase SHA")
    return _Seen("pull_request", _state(entry), merged, sha)


def _combine(a: _Seen, b: _Seen) -> _Seen:
    if a.kind != b.kind or a.state != b.state:
        raise ValueError("payloads disagree on an item's kind or state")
    if a.merged is not None and b.merged is not None and a.merged != b.merged:
        raise ValueError("payloads disagree on whether an item is merged")
    if (
        a.merge_commit_sha
        and b.merge_commit_sha
        and a.merge_commit_sha != b.merge_commit_sha
    ):
        raise ValueError("payloads disagree on a merge commit")
    return _Seen(
        a.kind,
        a.state,
        a.merged if a.merged is not None else b.merged,
        a.merge_commit_sha or b.merge_commit_sha,
    )


def build_snapshot(
    repository: str,
    observed_at: str,
    source: str,
    *,
    issues_json: bytes | None = None,
    pulls_json: bytes | None = None,
    commits_json: bytes | None = None,
) -> RepoSnapshot:
    """Parse supplied GitHub REST payloads into a snapshot; no I/O."""
    if not isinstance(repository, str) or _REPO.fullmatch(repository) is None:
        raise ValueError("repository must be owner/name")
    try:
        when = datetime.fromisoformat(observed_at)
    except (TypeError, ValueError) as exc:
        raise ValueError("observed_at must be an ISO-8601 time") from exc
    if when.tzinfo is None:
        raise ValueError("observed_at must carry a time zone")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must describe how the payloads were observed")
    seen: dict[int, _Seen] = {}
    for name, raw, parse in (
        ("issues", issues_json, _from_issue),
        ("pulls", pulls_json, _from_pull),
    ):
        local: set[int] = set()
        for entry in _array(raw, name):
            n = _number(entry)
            if n in local:
                raise ValueError(f"{name} payload repeats item #{n}")
            local.add(n)
            item = parse(entry, repository)
            seen[n] = _combine(seen[n], item) if n in seen else item
    commits: set[str] = set()
    for entry in _array(commits_json, "commits"):
        sha = entry.get("sha")
        if not isinstance(sha, str) or _SHA.fullmatch(sha) is None:
            raise ValueError("commit sha must be a full lowercase SHA")
        commits.add(sha)
    items = []
    for n in sorted(seen):
        s = seen[n]
        if s.kind == "pull_request" and s.merged is None:
            raise ValueError(f"merge state of PR #{n} is unknown")
        items.append(
            SnapshotItem(n, s.kind, s.state, bool(s.merged), s.merge_commit_sha)
        )
    snapshot = RepoSnapshot(
        repository, observed_at, source.strip(), tuple(items), tuple(sorted(commits))
    )
    return reconcile_mod._check_snapshot(snapshot)
