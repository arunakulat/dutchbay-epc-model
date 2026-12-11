"""Advisory evidence adapters for Q02, Q03 and Q05; never authorize mutation.

All remote reads use the existing GET-only adapter. Independently supplied
pins bind content, not the trustworthiness of the issuer. No local timestamp,
classification, successful command, or missing merge is execution authority.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

import camp_mqm as core

core.register_loaded("camp_mqm_evidence.py", Path(__file__))
REPOS = frozenset({core.EPC, core.RAG})
TRACKERS = {core.EPC: (1353, 1713, 1714), core.RAG: (32, 84)}
MAX_RECORDS = 5000
MAX_BODY = 1_000_000
MAX_CAPTURE_BYTES = 64_000_000
SCOPES = frozenset(
    {
        "MERGE",
        "ALL",
        "UNKNOWN",
        "PROJECT_EXECUTION",
        "RELIANCE",
        "RELEASE",
        "PRODUCTION",
    }
)
BLOCKING = frozenset({"MERGE", "ALL", "UNKNOWN"})


def closed(value: Any, keys: set[str], reason: str) -> dict[str, Any]:
    result = core.mapping(value, reason)
    core.require(set(result) == keys, reason)
    return result


def repo_name(value: Any) -> str:
    core.require(isinstance(value, str) and value in REPOS, "Unrecognized repository")
    return str(value)


def hex_value(value: Any, size: int, name: str) -> str:
    core.require(
        isinstance(value, str)
        and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None,
        name,
    )
    return str(value)


def pin(value: Any, expected: Any, name: str) -> None:
    core.require(core.digest(value) == hex_value(expected, 64, name), name)


def body_sha(body: Any) -> str:
    core.require(
        isinstance(body, str) and len(body.encode()) <= MAX_BODY,
        "Invalid or oversized source body",
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _source(key: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": key,
        "kind": kind,
        "sha256": core.digest(payload),
        "payload": payload,
    }


def _checked_comment(repo: str, issue: int, obj: Any) -> dict[str, Any]:
    c = core.mapping(obj, "Invalid comment")
    ident = core.exact_int(c.get("id"), "comment ID")
    core.require(
        c.get("issue_url") == f"https://api.github.com/repos/{repo}/issues/{issue}",
        "Comment issue identity mismatch",
    )
    core.require(
        c.get("html_url")
        == f"https://github.com/{repo}/issues/{issue}#issuecomment-{ident}"
        or c.get("html_url")
        == f"https://github.com/{repo}/pull/{issue}#issuecomment-{ident}",
        "Comment URL mismatch",
    )
    created = core.timestamp(c.get("created_at"), "created_at")
    updated = core.timestamp(c.get("updated_at"), "updated_at")
    core.require(created <= updated, "Reversed source chronology")
    user = core.mapping(c.get("user"), "Comment account missing")
    app = c.get("performed_via_github_app")
    return {
        "repository": repo,
        "issue": issue,
        "id": ident,
        "created_at": c["created_at"],
        "updated_at": c["updated_at"],
        "body": c["body"],
        "body_sha256": body_sha(c.get("body")),
        "author": core.text(user.get("login"), "Missing author"),
        "author_id": core.exact_int(user.get("id"), "author ID"),
        "author_type": user.get("type"),
        "association": c.get("author_association"),
        "app_id": (
            None
            if app is None
            else core.exact_int(core.mapping(app, "Invalid app").get("id"), "app ID")
        ),
    }


def _issue_header(repo: str, issue: int) -> dict[str, Any]:
    x = core.mapping(core.api(repo, f"issues/{issue}"), "Issue unavailable")
    core.require(
        type(x.get("number")) is int
        and x["number"] == issue
        and x.get("url") == f"https://api.github.com/repos/{repo}/issues/{issue}",
        "Issue identity mismatch",
    )
    n = x.get("comments")
    core.require(
        type(n) is int and 0 <= n <= MAX_RECORDS, "Issue comment count out of bound"
    )
    body = x.get("body") or ""
    body_sha(body)
    return {
        "repository": repo,
        "issue": issue,
        "title": x["title"],
        "body": body,
        "state": x["state"],
        "labels": sorted(a["name"] for a in x.get("labels", [])),
        "comments": n,
        "updated_at": x["updated_at"],
    }


def _comments(repo: str, issue: int, count: int) -> list[dict[str, Any]]:
    rows = core.items(
        core.api(repo, f"issues/{issue}/comments?per_page=100", paged=True),
        "Missing comment census",
    )
    core.require(len(rows) == count, "Incomplete comment census")
    result = [_checked_comment(repo, issue, x) for x in rows]
    core.require(len({x["id"] for x in result}) == count, "Duplicate comment identity")
    core.require(
        sum(len(x["body"].encode()) for x in result) <= MAX_CAPTURE_BYTES,
        "Comment census exceeds byte bound",
    )
    return sorted(result, key=lambda x: x["id"])


def capture_tracker(repo: str, issue: int) -> dict[str, Any]:
    """Two complete observations; not an atomic server snapshot."""
    repo = repo_name(repo)
    issue = core.exact_int(issue, "issue")
    a = _issue_header(repo, issue)
    first = _comments(repo, issue, a["comments"])
    b = _issue_header(repo, issue)
    core.require(a == b, "Tracker changed during census")
    second = _comments(repo, issue, b["comments"])
    core.require(
        a == _issue_header(repo, issue) and first == second,
        "Tracker changed during repeated census",
    )
    prefix = f"{repo}#{issue}"
    return {
        "repository": repo,
        "issue": issue,
        "records": [
            _source(prefix + ":issue", "issue", a),
            *[_source(f"{prefix}:comment:{x['id']}", "comment", x) for x in first],
        ],
    }


def _pr_header(repo: str, pr: int) -> dict[str, Any]:
    x = core.mapping(core.api(repo, f"pulls/{pr}"), "PR unavailable")
    core.require(
        type(x.get("number")) is int
        and x["number"] == pr
        and x.get("url") == f"https://api.github.com/repos/{repo}/pulls/{pr}",
        "PR identity mismatch",
    )
    core.require(
        x["base"]["repo"]["full_name"] == repo and x["base"]["ref"] == "main",
        "Unexpected PR destination",
    )
    result = {
        k: x[k]
        for k in (
            "number",
            "state",
            "draft",
            "title",
            "comments",
            "commits",
            "review_comments",
            "changed_files",
        )
    }
    for key in ("comments", "commits", "review_comments", "changed_files"):
        core.require(
            type(result[key]) is int and 0 <= result[key] <= MAX_RECORDS,
            "PR count out of bound",
        )
    result.update(
        head=hex_value(x["head"]["sha"], 40, "PR head"),
        base=hex_value(x["base"]["sha"], 40, "PR base"),
        body=x.get("body") or "",
        labels=sorted(a["name"] for a in x.get("labels", [])),
        head_repo=x["head"]["repo"]["full_name"],
    )
    body_sha(result["body"])
    return result


def _pr_records(repo: str, pr: int, h: dict[str, Any]) -> list[dict[str, Any]]:
    records = [_source(f"{repo}#{pr}:pr", "pr", h)]
    for suffix, kind, expected in (
        ("commits", "commit", h["commits"]),
        ("reviews", "review", None),
        ("comments", "review_comment", h["review_comments"]),
    ):
        rows = core.items(
            core.api(repo, f"pulls/{pr}/{suffix}?per_page=100", paged=True),
            "PR surface unavailable",
        )
        core.require(
            len(rows) <= MAX_RECORDS and (expected is None or len(rows) == expected),
            "Incomplete PR surface",
        )
        seen = set()
        for row in rows:
            x = core.mapping(row, "Invalid PR source")
            ident = (
                hex_value(x.get("sha"), 40, "Commit ID")
                if kind == "commit"
                else str(core.exact_int(x.get("id"), "Review ID"))
            )
            core.require(ident not in seen, "Duplicate PR source identity")
            seen.add(ident)
            # Preserve the whole API source version, including author and review state.
            core.require(len(core.canonical(x)) <= MAX_BODY, "PR source exceeds bound")
            records.append(_source(f"{repo}#{pr}:{kind}:{ident}", kind, x))
    return sorted(records, key=lambda x: x["key"])


def capture_pr(repo: str, pr: int) -> dict[str, Any]:
    repo = repo_name(repo)
    pr = core.exact_int(pr, "pr")
    h = _pr_header(repo, pr)
    a = _pr_records(repo, pr, h)
    core.require(_pr_header(repo, pr) == h, "PR changed during census")
    b = _pr_records(repo, pr, h)
    core.require(
        a == b and _pr_header(repo, pr) == h, "PR changed during repeated census"
    )
    return {
        "subject": {"repo": repo, "pr": pr, "head": h["head"], "base": h["base"]},
        "records": a,
    }


def capture_subject(repo: str, pr: int, related: list[int]) -> dict[str, Any]:
    """Mandatory governance trackers plus explicit work items and PR surfaces.

    RAG scope includes its own restricted trackers and EPC authority trackers;
    the resulting packet must remain in the restricted lane.
    """
    repo = repo_name(repo)
    pr = core.exact_int(pr, "pr")
    core.require(
        isinstance(related, list) and len(related) <= 50,
        "Related issue scope out of bound",
    )
    scopes = {(core.EPC, n) for n in TRACKERS[core.EPC]} | {
        (repo, n) for n in TRACKERS[repo]
    }
    scopes |= {(repo, core.exact_int(n, "related issue")) for n in [pr, *related]}
    p = capture_pr(repo, pr)
    rows = list(p["records"])
    for r, n in sorted(scopes):
        rows.extend(capture_tracker(r, n)["records"])
    core.require(capture_pr(repo, pr) == p, "PR changed during combined census")
    core.require(
        len(rows) <= MAX_RECORDS * 4 and len(core.canonical(rows)) <= MAX_CAPTURE_BYTES,
        "Combined census out of bound",
    )
    core.require(
        len({x["key"] for x in rows}) == len(rows), "Duplicate combined source"
    )
    return {
        "schema": "camp-mqm.restriction-census.v1",
        "subject": p["subject"],
        "scopes": [list(x) for x in sorted(scopes)],
        "records": sorted(rows, key=lambda x: x["key"]),
    }


def steward_versions(
    census: dict[str, Any], rows: Any, expected_sha256: str
) -> list[dict[str, Any]]:
    """Adapt detached STEWARD registry.evidence rows, including old versions.

    Pin must be acquired independently; current journal/registry completeness
    is not inferred from the exported rows. Require current-version parity.
    """
    pin(rows, expected_sha256, "STEWARD export pin differs")
    sources = core.items(rows, "STEWARD export must be rows")
    core.require(
        len(sources) <= MAX_RECORDS * 4
        and len(core.canonical(sources)) <= MAX_CAPTURE_BYTES,
        "STEWARD export exceeds bound",
    )
    allowed = {tuple(x) for x in census["scopes"]}
    expected = {}
    for r in census["records"]:
        if r["kind"] == "comment":
            p = r["payload"]
            expected[(p["repository"], p["issue"], p["id"])] = (
                p["body_sha256"],
                p["created_at"],
                p["updated_at"],
            )
    result, seen, current = [], set(), {}
    for row in sources:
        x = core.mapping(row, "Invalid STEWARD row")
        repo = repo_name(x.get("repository"))
        tracker = x.get("tracker")
        ident = x.get("comment_id")
        core.require(
            isinstance(tracker, str)
            and tracker.isdecimal()
            and isinstance(ident, str)
            and ident.isdecimal(),
            "Invalid STEWARD identifiers",
        )
        assert isinstance(tracker, str) and isinstance(ident, str)
        key = (repo, int(tracker), int(ident))
        core.require(
            (repo, key[1]) in allowed and key[2] > 0, "Out-of-scope STEWARD row"
        )
        digest = body_sha(x.get("body"))
        core.require(digest == x.get("sha256"), "STEWARD body hash mismatch")
        core.require(
            type(x.get("current_version")) is int and x["current_version"] in (0, 1),
            "Invalid version flag",
        )
        core.require(
            core.timestamp(x.get("created"), "created")
            <= core.timestamp(x.get("updated"), "updated"),
            "STEWARD chronology invalid",
        )
        version = (*key, digest, x["updated"])
        core.require(version not in seen, "Duplicate STEWARD version")
        seen.add(version)
        if x["current_version"]:
            core.require(key not in current, "Multiple current STEWARD versions")
            current[key] = (digest, x["created"], x["updated"])
        else:
            result.append(
                _source(
                    f"{repo}#{tracker}:history:{ident}:{digest}:{x['updated']}",
                    "steward_history",
                    {
                        k: x[k]
                        for k in (
                            "repository",
                            "tracker",
                            "comment_id",
                            "sha256",
                            "created",
                            "updated",
                            "body",
                            "current_version",
                        )
                    },
                )
            )
    # Only registered tracker scopes require registry parity; PR/related issues
    # are live sources outside the registry's landed tracker contract.
    tracked = {(r, n) for r, nums in TRACKERS.items() for n in nums}
    need = {k: v for k, v in expected.items() if k[:2] in tracked}
    core.require(
        current == need, "STEWARD current census differs from live tracker census"
    )
    return result


def _restriction(value: Any) -> dict[str, Any]:
    x = closed(value, {"id", "scope", "reason"}, "Invalid restriction")
    core.text(x["id"], "Restriction ID missing")
    core.text(x["reason"], "Restriction reason missing")
    core.require(x["scope"] in SCOPES, "Unknown restriction scope")
    return x


def resolve_holds(
    census: dict[str, Any],
    history: Any,
    history_pin: str,
    assessment: Any,
    assessment_pin: str,
    prior_holds: Any,
    prior_pin: str,
) -> dict[str, Any]:
    """Union independently classified source restrictions, never infer release.

    Caller-supplied pins and classifications still need independent trust
    qualification. Missing classifications remain UNKNOWN, not NO_HOLD.
    """
    core.require(
        census.get("schema") == "camp-mqm.restriction-census.v1",
        "Unknown census schema",
    )
    repo = repo_name(census["subject"]["repo"])
    required = (
        {(core.EPC, n) for n in TRACKERS[core.EPC]}
        | {(repo, n) for n in TRACKERS[repo]}
        | {(repo, core.exact_int(census["subject"]["pr"], "PR"))}
    )
    core.require(
        required <= {tuple(x) for x in census["scopes"]},
        "Mandatory tracker scope missing",
    )
    for row in census["records"]:
        core.require(
            row["sha256"] == core.digest(row["payload"]), "Source payload hash differs"
        )
    old = steward_versions(census, history, history_pin)
    pin(prior_holds, prior_pin, "Prior restriction register pin differs")
    pin(assessment, assessment_pin, "Assessment pin differs")
    a = closed(
        assessment,
        {"subject", "census_sha256", "history_sha256", "classifications"},
        "Invalid assessment",
    )
    core.require(
        a["subject"] == census["subject"]
        and a["census_sha256"] == core.digest(census)
        and a["history_sha256"] == history_pin,
        "Assessment subject/version mismatch",
    )
    all_sources = {r["key"]: r for r in [*census["records"], *old]}
    core.require(
        len(all_sources) == len(census["records"]) + len(old), "Duplicate source keys"
    )
    decisions = core.items(a["classifications"], "Invalid classification rows")
    done = set()
    unknown = set(all_sources)
    holds = [
        _restriction(x) for x in core.items(prior_holds, "Prior holds must be list")
    ]
    for row in decisions:
        x = closed(
            row,
            {"key", "sha256", "disposition", "reason", "restrictions"},
            "Invalid classification",
        )
        key = x["key"]
        core.require(
            isinstance(key, str)
            and key in all_sources
            and key not in done
            and x["sha256"] == all_sources[key]["sha256"],
            "Unknown, duplicate or stale classification",
        )
        done.add(key)
        core.text(x["reason"], "Classification reason missing")
        r = [
            _restriction(v)
            for v in core.items(x["restrictions"], "Invalid restriction rows")
        ]
        core.require(
            x["disposition"] in ("NO_HOLD", "HOLD", "UNKNOWN"),
            "Release or unsupported disposition refused",
        )
        core.require(
            (x["disposition"] == "HOLD" and bool(r))
            or (x["disposition"] != "HOLD" and not r),
            "Classification and restriction mismatch",
        )
        holds.extend(r)
        if x["disposition"] != "UNKNOWN":
            unknown.remove(key)
    # Native adverse surfaces cannot be cleared by a classification.
    for r in census["records"]:
        x = r["payload"]
        if r["kind"] == "pr" and (
            any(core.HOLD_LABEL.search(s) for s in x["labels"])
            or re.search(r"\bDO NOT MERGE\b", x["title"], re.I)
        ):
            holds.append(
                {"id": r["key"], "scope": "MERGE", "reason": "Native title/label veto"}
            )
        if r["kind"] == "review" and x.get("state") == "CHANGES_REQUESTED":
            holds.append(
                {
                    "id": r["key"],
                    "scope": "MERGE",
                    "reason": "Native changes-requested history; no automatic release",
                }
            )
    union = sorted(
        {core.digest(x): x for x in holds}.values(),
        key=lambda x: (x["id"], x["scope"], x["reason"]),
    )
    return {
        "subject": census["subject"],
        "census_sha256": core.digest(census),
        "assessment_sha256": assessment_pin,
        "history_sha256": history_pin,
        "prior_holds_sha256": prior_pin,
        "action_permitted": False,
        "unknown_sources": sorted(unknown),
        "restrictions": union,
        "advisory_merge_blocked": bool(unknown)
        or any(x["scope"] in BLOCKING for x in union),
        "authority_granted": False,
        "semantic_completeness_qualified": False,
    }


def receipt_version(expected: Any) -> dict[str, Any]:
    """Read the exact pinned external account-attributed comment version."""
    p = closed(
        expected,
        {
            "repository",
            "issue",
            "id",
            "created_at",
            "body_sha256",
            "author",
            "author_id",
            "association",
            "author_type",
            "app_id",
        },
        "Invalid receipt pin",
    )
    repo = repo_name(p["repository"])
    issue = core.exact_int(p["issue"], "receipt issue")
    ident = core.exact_int(p["id"], "receipt ID")
    hex_value(p["body_sha256"], 64, "receipt body hash")
    core.exact_int(p["author_id"], "receipt author ID")
    if p["app_id"] is not None:
        core.exact_int(p["app_id"], "receipt app ID")
    a = _checked_comment(repo, issue, core.api(repo, f"issues/comments/{ident}"))
    core.require(
        all(a[k] == v for k, v in p.items()) and a["created_at"] == a["updated_at"],
        "Receipt version or account identity changed",
    )
    return a


def _bound_receipt(
    expected: Any, purpose: str, payload: dict[str, Any]
) -> dict[str, Any]:
    result = receipt_version(expected)
    line = f"CAMP-MQM-{purpose}-V1: {core.digest(payload)}"
    markers = [
        x
        for x in result["body"].splitlines()
        if x.startswith(f"CAMP-MQM-{purpose}-V1:")
    ]
    core.require(markers == [line], "Receipt lacks unique exact payload binding")
    return {k: v for k, v in result.items() if k != "body"}


def external_manifest(
    repo: str, pr: int, tree: str, count: int, allowed: list[Any]
) -> str:
    """Recompute the existing changed-path/blob manifest against remote objects."""
    files = core.items(
        core.api(repo, f"pulls/{pr}/files?per_page=100", paged=True),
        "Changed paths unavailable",
    )
    core.require(len(files) == count and 0 < count < 3000, "Incomplete changed paths")
    names = set()
    current = {}
    for row in files:
        f = core.mapping(row, "Invalid changed file")
        name = core.text(f.get("filename"), "Changed path missing")
        core.require(name not in current, "Duplicate changed file")
        current[name] = f
        names.add(name)
        if f.get("previous_filename"):
            names.add(core.text(f["previous_filename"], "Previous path missing"))
    core.require(names <= set(allowed), "Changed path outside intake")
    core.require(
        all(not any(ord(ch) < 32 or ord(ch) == 127 for ch in name) for name in names),
        "Ambiguous manifest path",
    )
    t = core.mapping(
        core.api(repo, f"git/trees/{tree}?recursive=1"), "Tree unavailable"
    )
    core.require(
        t.get("sha") == tree and t.get("truncated") is False,
        "Incomplete or wrong remote tree",
    )
    entries = {}
    for row in core.items(t.get("tree"), "Tree entries unavailable"):
        x = core.mapping(row, "Invalid tree entry")
        if x.get("path") in names:
            core.require(
                x["path"] not in entries
                and x.get("type") == "blob"
                and x.get("mode") in ("100644", "100755", "120000"),
                "Unsupported manifest tree object",
            )
            entries[x["path"]] = hex_value(x.get("sha"), 40, "Tree blob")
    for name, f in current.items():
        if f.get("status") == "removed":
            core.require(name not in entries, "Removed path present in head")
        else:
            core.require(
                name in entries and entries[name] == f.get("sha"),
                "Changed blob differs from head tree",
            )
    lines = b"".join(
        name.encode() + b"\t" + entries[name].encode() + b"\n"
        for name in sorted(entries, key=lambda x: x.encode())
    )
    core.require(bool(lines), "Empty subject manifest")
    return hashlib.sha256(lines).hexdigest()


def verify_chronology(packet: Any) -> dict[str, Any]:
    """Prove strict order of external receipts, not first local edit or consent."""
    p = closed(
        packet,
        {"scope", "subject", "action_id", "intake", "publication", "authorization"},
        "Invalid chronology packet",
    )
    scope = closed(
        p["scope"], {"repo", "pr", "work_item", "base", "paths"}, "Invalid intake scope"
    )
    repo = repo_name(scope["repo"])
    pr = core.exact_int(scope["pr"], "PR")
    core.exact_int(scope["work_item"], "work item")
    hex_value(scope["base"], 40, "intake base")
    paths = core.items(scope["paths"], "Missing path scope")
    core.require(
        bool(paths)
        and len(paths) <= 500
        and all(
            isinstance(x, str)
            and 0 < len(x) <= 1024
            and not x.startswith("/")
            and ".." not in x.split("/")
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in x)
            for x in paths
        )
        and len(set(paths)) == len(paths),
        "Invalid intake paths",
    )
    sub = closed(
        p["subject"],
        {"repo", "pr", "head", "base", "tree", "manifest_sha256"},
        "Invalid exact subject",
    )
    core.require(
        (sub["repo"], sub["pr"], sub["base"]) == (repo, pr, scope["base"]),
        "Subject outside intake scope",
    )
    for name in ("head", "base", "tree"):
        hex_value(sub[name], 40, name)
    hex_value(sub["manifest_sha256"], 64, "manifest")
    action_id = hex_value(p["action_id"], 32, "action ID")
    i = _bound_receipt(p["intake"], "INTAKE", scope)
    pub_payload = {"scope_sha256": core.digest(scope), "intake": i, "subject": sub}
    b = _bound_receipt(p["publication"], "PUBLICATION", pub_payload)
    auth_payload = {
        "action_id": action_id,
        "action": "merge",
        "publication": b,
        "subject": sub,
    }
    a = _bound_receipt(p["authorization"], "AUTHORIZATION", auth_payload)
    core.require(
        (
            a["repository"],
            a["issue"],
            a["author"],
            a["author_id"],
            a["author_type"],
            a["association"],
            a["app_id"],
        )
        == (
            core.EPC,
            1713,
            core.AUTH_LOGIN,
            core.AUTH_USER_ID,
            "User",
            core.AUTH_ASSOCIATION,
            None,
        ),
        "Authorization not attributed to pinned owner account",
    )
    core.require(
        i["repository"] == repo
        and i["issue"] in (*TRACKERS[repo], scope["work_item"])
        and b["repository"] == repo
        and b["issue"] == pr,
        "Receipt outside expected source scope",
    )
    core.require(len({i["id"], b["id"], a["id"]}) == 3, "Reused receipt identity")
    times = [
        core.timestamp(x["created_at"], "external receipt time") for x in (i, b, a)
    ]
    core.require(
        times[0] < times[1] < times[2], "External receipt order not strictly proved"
    )
    h = _pr_header(repo, pr)
    core.require(
        (h["head"], h["base"]) == (sub["head"], sub["base"]), "PR head/base changed"
    )
    obj = _remote_commit(repo, sub["head"])
    core.require(obj["tree"] == sub["tree"], "Remote head tree differs")
    core.require(
        h["head_repo"] == repo and _main(repo) == sub["base"],
        "Protected base or head repository differs",
    )
    manifest = external_manifest(repo, pr, sub["tree"], h["changed_files"], paths)
    core.require(manifest == sub["manifest_sha256"], "Remote subject manifest differs")
    # Check all exact external versions again after the live object reads.
    core.require(
        _bound_receipt(p["intake"], "INTAKE", scope) == i
        and _bound_receipt(p["publication"], "PUBLICATION", pub_payload) == b
        and _bound_receipt(p["authorization"], "AUTHORIZATION", auth_payload) == a
        and _pr_header(repo, pr) == h
        and _main(repo) == sub["base"]
        and external_manifest(repo, pr, sub["tree"], h["changed_files"], paths)
        == manifest,
        "External receipt or PR changed during verification",
    )
    return {
        "status": "EXTERNAL_RECEIPT_ORDER_VERIFIED",
        "subject": sub,
        "action_id": action_id,
        "receipt_versions": [i, b, a],
        "first_local_edit_proven": False,
        "human_identity_proven": False,
        "authority_granted": False,
    }


def _remote_commit(repo: str, sha: str) -> dict[str, Any]:
    x = core.mapping(
        core.api(repo, f"git/commits/{hex_value(sha, 40, 'commit SHA')}"),
        "Git commit unavailable",
    )
    core.require(x.get("sha") == sha, "Commit identity differs")
    author = core.mapping(x.get("author"), "Author missing")
    message = core.text(x.get("message"), "Commit message unavailable")
    body_sha(message)
    return {
        "sha": sha,
        "tree": hex_value(x["tree"]["sha"], 40, "Tree SHA"),
        "parents": [
            hex_value(y["sha"], 40, "Parent SHA")
            for y in core.items(x.get("parents"), "Parents missing")
        ],
        "message": message,
        "author": {
            "name": core.text(author.get("name"), "Author name missing"),
            "email": core.text(author.get("email"), "Author email missing"),
            "date": core.timestamp(author.get("date"), "Author date").isoformat(),
        },
    }


def _main(repo: str) -> str:
    ref = core.mapping(
        core.api(repo, "git/ref/heads/main"), "Protected ref unavailable"
    )
    core.require(
        ref.get("ref") == "refs/heads/main" and ref["object"]["type"] == "commit",
        "Unexpected protected ref",
    )
    return hex_value(ref["object"]["sha"], 40, "Protected ref SHA")


def _merge_observation(repo: str, pr: int) -> dict[str, Any]:
    x = core.mapping(core.api(repo, f"pulls/{pr}"), "PR unavailable")
    core.require(
        type(x.get("number")) is int
        and x["number"] == pr
        and x.get("url") == f"https://api.github.com/repos/{repo}/pulls/{pr}"
        and x["base"]["repo"]["full_name"] == repo
        and x["base"]["ref"] == "main",
        "PR effect identity mismatch",
    )
    core.require(type(x.get("merged")) is bool, "Missing merged flag")
    return {
        "state": x["state"],
        "merged": x["merged"],
        "merged_at": x.get("merged_at"),
        "merge_commit": x.get("merge_commit_sha"),
        "head": hex_value(x["head"]["sha"], 40, "Observed head"),
        "head_repo": x["head"]["repo"]["full_name"],
    }


def reconcile_effect(intent: Any) -> dict[str, Any]:
    """Idempotent observation of a preserved single-commit rebase merge intent.

    Never retry, remove pending state, or infer a no-effect verdict from an open
    PR. A matching outcome does not prove which request or actor caused it.
    """
    p = closed(
        intent,
        {
            "repo",
            "pr",
            "base",
            "head",
            "tree",
            "message_blob",
            "author",
            "approval_sha256",
            "activation_sha256",
            "authority_body_sha256",
            "at",
        },
        "Unsupported or incomplete merge intent",
    )
    repo = repo_name(p["repo"])
    pr = core.exact_int(p["pr"], "intent PR")
    for k in ("base", "head", "tree", "message_blob"):
        hex_value(p[k], 40, k)
    for k in ("approval_sha256", "activation_sha256", "authority_body_sha256"):
        hex_value(p[k], 64, k)
    core.text(p["author"], "Intent author missing")
    local_intent_at = core.timestamp(p["at"], "intent time")
    a = _merge_observation(repo, pr)
    main = _main(repo)
    result = {
        "schema": "camp-mqm.effect-observation.v1",
        "intent_sha256": core.digest(p),
        "repo": repo,
        "pr": pr,
        "observation": a,
        "protected_main": main,
        "status": "UNCERTAIN_EXTERNAL_EFFECT",
        "reason": "Unmerged or no independently verified terminal outcome",
        "action_permitted": False,
        "retry_permitted": False,
        "pending_may_be_deleted": False,
        "causal_request_proven": False,
    }
    if a["merged"]:
        landed_sha = hex_value(a["merge_commit"], 40, "Landed commit")
        actual = _remote_commit(repo, landed_sha)
        head = _remote_commit(repo, p["head"])
        comparison = None
        ancestry = main == landed_sha
        if not ancestry:
            c = core.mapping(
                core.api(repo, f"compare/{landed_sha}...{main}?per_page=1"),
                "Ancestry unavailable",
            )
            comparison = {
                "status": c.get("status"),
                "base": c["base_commit"]["sha"],
                "merge_base": c["merge_base_commit"]["sha"],
                "ahead_by": c.get("ahead_by"),
                "behind_by": c.get("behind_by"),
            }
            ancestry = (
                comparison["status"] == "ahead"
                and comparison["base"] == landed_sha
                and comparison["merge_base"] == landed_sha
                and type(comparison["ahead_by"]) is int
                and comparison["ahead_by"] > 0
                and type(comparison["behind_by"]) is int
                and comparison["behind_by"] == 0
            )
        # GitHub's JSON message can normalize trailing newlines. Do not accept a
        # normalization guess: exact intent blob must match returned bytes.
        exact = (
            a["state"] == "closed"
            and a["head"] == p["head"]
            and a["head_repo"] == repo
            and core.timestamp(a["merged_at"], "merged_at") >= local_intent_at
            and head["tree"] == actual["tree"] == p["tree"]
            and head["parents"] == actual["parents"] == [p["base"]]
            and head["message"] == actual["message"]
            and core.git_blob(actual["message"].encode()) == p["message_blob"]
            and head["author"] == actual["author"]
            and f"{actual['author']['name']} <{actual['author']['email']}>"
            == p["author"]
            and ancestry
        )
        result.update(
            landed_commit=actual,
            original_head=head,
            ancestry_observation=comparison,
            status=(
                "MATCHING_LANDING_OBSERVED"
                if exact
                else "CONFLICTING_OR_UNPROVEN_LANDING"
            ),
            reason=(
                "Exact remote tree, parent, message, author, PR and ancestry match; causal request and raw author timezone not proved"
                if exact
                else "At least one exact landing condition did not match"
            ),
        )
        core.require(
            _remote_commit(repo, landed_sha) == actual
            and _remote_commit(repo, p["head"]) == head,
            "Git commit observation changed",
        )
    core.require(
        _merge_observation(repo, pr) == a and _main(repo) == main,
        "Remote effect observation changed",
    )
    return result


def read_evidence(path: Path, limit: int = MAX_CAPTURE_BYTES) -> Any:
    """Bounded, no-follow exact local read. Same-UID hostile custody unqualified."""
    core.local_name(path.name)
    with core.owned_directory(path.parent) as directory:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        try:
            core.regular_at(directory, path.name, fd)
            before = os.fstat(fd)
            core.require(before.st_size <= limit, "Evidence exceeds bound")
            with os.fdopen(fd, "rb", closefd=False) as f:
                raw = f.read(limit + 1)
            core.regular_at(directory, path.name, fd)
            after = os.fstat(fd)

            def identity(x: Any) -> tuple[int, ...]:
                return (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)

            core.require(
                len(raw) == before.st_size <= limit
                and identity(before)
                == identity(after)
                == identity(
                    os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                ),
                "Evidence changed during read",
            )
            return core.strict_json(raw)
        finally:
            os.close(fd)


def persist_observation(directory: Path, result: dict[str, Any]) -> Path:
    """Append one exact-content receipt; same observation is idempotent.

    Caller must select a dedicated evidence directory, never the live state
    root or its pending/claim paths. Interrupted partial records refuse.
    """
    root = core.DEFAULT_STATE.resolve()
    core.require(
        directory.is_absolute()
        and directory.resolve() == directory
        and directory != root
        and directory.name == "effect-evidence",
        "Dedicated effect-evidence directory required",
    )
    # Only candidate-local evidence is writable by this advisory CLI.
    allowed = core.LOCAL.parent / "evidence" / "effect-evidence"
    core.require(
        directory == allowed
        and core.LOCAL.name == "subject"
        and (core.LOCAL.parent / "evidence").is_dir(),
        "Effect evidence outside isolated candidate",
    )
    with core.owned_directory(directory, create=True) as fd:
        core.require(
            not os.fstat(fd).st_mode & 0o077, "Effect evidence directory is not private"
        )
    path = directory / (
        hex_value(result["intent_sha256"], 64, "Intent digest")
        + "-"
        + core.digest(result)
        + ".json"
    )
    try:
        core.write_exclusive(path, result)
    except FileExistsError:
        pass
    core.require(
        not path.lstat().st_mode & 0o077 and read_evidence(path) == result,
        "Existing observation receipt differs; preserve and reconcile",
    )
    return path


def persist_private(kind: str, repo: str, value: dict[str, Any]) -> Path:
    """Write a digest-addressed private packet, never print raw source bodies.

    No cross-lane export or general-purpose path argument is accepted.
    """
    repo = repo_name(repo)
    core.require(
        value.get("subject", {}).get("repo") == repo, "Evidence subject lane mismatch"
    )
    core.require(
        kind in {"hold-census", "hold-result", "chronology"}, "Unknown evidence kind"
    )
    parent = core.LOCAL.parent / "evidence"
    core.require(
        core.LOCAL.name == "subject" and parent.is_dir(),
        "Evidence outside isolated candidate",
    )
    core.require(
        len(core.canonical(value)) + 1 <= MAX_CAPTURE_BYTES, "Evidence exceeds bound"
    )
    lane = "restricted" if repo == core.RAG else "general"
    directory = parent / (lane + "-" + kind)
    with core.owned_directory(directory, create=True) as fd:
        core.require(
            not os.fstat(fd).st_mode & 0o077, "Evidence directory is not private"
        )
    path = directory / (core.digest(value) + ".json")
    try:
        core.write_exclusive(path, value)
    except FileExistsError:
        pass
    core.require(
        not path.lstat().st_mode & 0o077 and read_evidence(path) == value,
        "Existing evidence receipt differs or is not private",
    )
    return path
