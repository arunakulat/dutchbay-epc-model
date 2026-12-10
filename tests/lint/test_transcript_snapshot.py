"""Synthetic-only snapshot builder controls for #2208 T02d."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import transcript_extract as x
from scripts import transcript_ingest as t
from scripts import transcript_reconcile as r
from scripts import transcript_snapshot as s

REPO = "owner/repo"
WHEN = "2026-12-10T11:00:00Z"
SHA_A = "a" * 39 + "1"
SHA_B = "b" * 39 + "2"
TEST_MERGE = "c" * 39 + "3"


def js(value: Any) -> bytes:
    return json.dumps(value).encode()


def issue(n: int, state: str = "open", **extra: Any) -> dict[str, Any]:
    return {
        "number": n,
        "state": state,
        "repository_url": "https://api.github.com/repos/" + REPO,
        **extra,
    }


def pull(
    n: int, state: str = "open", merged_at: str | None = None, sha: str | None = None
) -> dict[str, Any]:
    return {
        "number": n,
        "state": state,
        "merged_at": merged_at,
        "merge_commit_sha": sha,
        "base": {"repo": {"full_name": REPO}},
    }


def build(**kw: Any) -> r.RepoSnapshot:
    return s.build_snapshot(REPO, WHEN, "gh api (synthetic)", **kw)


def test_builds_a_sorted_valid_snapshot() -> None:
    snap = build(
        issues_json=js(
            [
                issue(5, "closed"),
                issue(3, "closed", pull_request={"merged_at": "2026-12-01T00:00:00Z"}),
            ]
        ),
        pulls_json=js(
            [
                pull(3, "closed", "2026-12-01T00:00:00Z", SHA_A),
                pull(4, "open", None, TEST_MERGE),
            ]
        ),
        commits_json=js([{"sha": SHA_B}, {"sha": SHA_A}]),
    )
    assert snap.items == (
        r.SnapshotItem(3, "pull_request", "closed", True, SHA_A),
        r.SnapshotItem(4, "pull_request", "open", False, None),
        r.SnapshotItem(5, "issue", "closed", False, None),
    )
    assert snap.main_commits == (SHA_A, SHA_B)
    assert (snap.repository, snap.observed_at) == (REPO, WHEN)


def test_unmerged_test_merge_sha_is_dropped() -> None:
    snap = build(pulls_json=js([pull(4, "closed", None, TEST_MERGE)]))
    assert snap.items == (r.SnapshotItem(4, "pull_request", "closed", False, None),)


def test_rerun_and_input_order_are_irrelevant() -> None:
    a = [pull(1, "closed", "2026-01-01T00:00:00Z", SHA_A), pull(2)]
    one = build(pulls_json=js(a), commits_json=js([{"sha": SHA_A}, {"sha": SHA_B}]))
    two = build(
        pulls_json=js(a[::-1]), commits_json=js([{"sha": SHA_B}, {"sha": SHA_A}])
    )
    assert (
        one
        == two
        == build(pulls_json=js(a), commits_json=js([{"sha": SHA_A}, {"sha": SHA_B}]))
    )


def test_end_to_end_with_reconcile() -> None:
    def node(name: str, parent: str | None, kids: list[str], role: str, text: str):
        return {
            "id": name,
            "parent": parent,
            "children": kids,
            "message": {
                "id": "m-" + name,
                "author": {"role": role},
                "recipient": "all",
                "metadata": {},
                "content": {"content_type": "text", "parts": [text]},
            },
        }

    conv = {
        "id": "c1",
        "current_node": "a",
        "mapping": {
            "root": node("root", None, ["u"], "system", "x"),
            "u": node("u", "root", ["a"], "user", "status?"),
            "a": node("a", "u", [], "assistant", "PR #3 merged. PR #4 merged."),
        },
    }
    ex = x.extract(t.normalize(js([conv])))
    snap = build(
        pulls_json=js([pull(3, "closed", "2026-12-01T00:00:00Z", SHA_A), pull(4)]),
        commits_json=js([{"sha": SHA_A}]),
    )
    out = r.reconcile(ex, snap)
    assert [(res.reference, res.status) for res in out.results] == [
        ("#3", "confirmed"),
        ("#4", "contradicted"),
    ]


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"issues_json": js([issue(1), issue(1)])}, "repeats"),
        ({"issues_json": js([issue(1, repository_url="x/repos/a/b")])}, "another"),
        (
            {"pulls_json": js([{**pull(1), "base": {"repo": {"full_name": "a/b"}}}])},
            "another",
        ),
        ({"pulls_json": js([{"number": 1, "state": "open"}])}, "lacks merged_at"),
        ({"pulls_json": js([pull(1, "closed", "", None)])}, "merged_at"),
        ({"pulls_json": js([pull(1, "closed", "soon", None)])}, "merged_at"),
        (
            {"pulls_json": js([pull(1, "closed", "2026-12-01T00:00", None)])},
            "merged_at",
        ),
        (
            {"pulls_json": js([pull(1, "closed", "2026-12-01T00:00:00Z", "abc")])},
            "full lowercase",
        ),
        ({"pulls_json": js([pull(1, "draft")])}, "open or closed"),
        ({"pulls_json": js([{**pull(1), "number": True}])}, "positive integer"),
        ({"pulls_json": js([{**pull(1), "number": 0}])}, "positive integer"),
        (
            {"pulls_json": js([pull(1, "open", "2026-12-01T00:00:00Z", SHA_A)])},
            "closed pull",
        ),
        ({"commits_json": js([{"sha": SHA_A.upper()}])}, "lowercase"),
        ({"commits_json": js({"sha": SHA_A})}, "array"),
        ({"commits_json": b'[{"sha": 1, "sha": 2}]'}, "valid JSON"),
        ({"commits_json": b"[NaN]"}, "valid JSON"),
        ({"commits_json": b"\xff"}, "valid JSON"),
        ({"commits_json": js([1])}, "objects"),
        ({"commits_json": "[]"}, "bytes"),
        (
            {"issues_json": js([issue(1, pull_request={})])},
            "merge state of PR #1 is unknown",
        ),
        (
            {"issues_json": js([issue(1, pull_request="yes")])},
            "must be an object",
        ),
        (
            {"issues_json": js([issue(1, "closed")]), "pulls_json": js([pull(1)])},
            "disagree on an item's kind or state",
        ),
        (
            {
                "issues_json": js(
                    [issue(1, "closed", pull_request={"merged_at": None})]
                ),
                "pulls_json": js([pull(1, "closed", "2026-12-01T00:00:00Z", SHA_A)]),
            },
            "disagree on whether",
        ),
    ],
)
def test_refuses_inconsistent_or_malformed_payloads(
    kw: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        build(**kw)


@pytest.mark.parametrize(
    "base", [None, "owner/repo", {"repo": None}, {"repo": "owner/repo"}, {}]
)
def test_present_but_malformed_base_is_refused(base: Any) -> None:
    with pytest.raises(ValueError, match="another repository"):
        build(pulls_json=js([{**pull(1), "base": base}]))


def test_omitted_base_is_unchecked() -> None:
    entry = pull(1)
    del entry["base"]
    snap = build(pulls_json=js([entry]))
    assert snap.items == (r.SnapshotItem(1, "pull_request", "open", False, None),)


def test_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s, "MAX_BYTES", 4)
    with pytest.raises(ValueError, match="size limit"):
        build(commits_json=b"[   ]")
    monkeypatch.setattr(s, "MAX_BYTES", 1024)
    monkeypatch.setattr(s, "MAX_ENTRIES", 1)
    with pytest.raises(ValueError, match="bounded"):
        build(commits_json=js([{"sha": SHA_A}, {"sha": SHA_B}]))


@pytest.mark.parametrize(
    ("repo", "when", "source", "match"),
    [
        ("owner", WHEN, "x", "owner/name"),
        (REPO, "yesterday", "x", "ISO-8601"),
        (REPO, "2026-12-10T11:00:00", "x", "time zone"),
        (REPO, WHEN, "  ", "source"),
    ],
)
def test_refuses_unbound_snapshot_identity(
    repo: str, when: str, source: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        s.build_snapshot(repo, when, source)


def test_module_has_no_io_surface() -> None:
    tree = ast.parse(Path(s.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imported.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            if n.module:
                imported.add(n.module.split(".")[0])
            else:
                imported.update(a.name for a in n.names)
    assert imported <= {
        "__future__",
        "json",
        "re",
        "dataclasses",
        "datetime",
        "typing",
        "transcript_reconcile",
    }
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"open", "print", "exec", "eval", "input", "__import__"}
