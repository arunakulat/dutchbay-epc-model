"""Synthetic-only read-only reconciliation controls for #2208 T02c."""

from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import transcript_extract as x
from scripts import transcript_ingest as t
from scripts import transcript_reconcile as r

MAIN = "72e3c533087372cb5764163eb3ba1a30db90b4d4"
OTHER = "2ad9438b617aa3999d22a766a2d69c74211cd20e"


def extraction(user: str, assistant: str = "ok") -> x.ExtractionReceipt:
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

    conv: dict[str, Any] = {
        "id": "c1",
        "current_node": "a",
        "mapping": {
            "root": node("root", None, ["u"], "system", "x"),
            "u": node("u", "root", ["a"], "user", user),
            "a": node("a", "u", [], "assistant", assistant),
        },
    }
    return x.extract(t.normalize(json.dumps([conv]).encode()))


def snapshot(*items: r.SnapshotItem, commits: tuple[str, ...] = (MAIN,)):
    return r.RepoSnapshot(
        "owner/repo", "2026-12-10T10:00:00Z", "synthetic", items, commits
    )


MERGED = r.SnapshotItem(10, "pull_request", "closed", True, MAIN)
OPEN_PR = r.SnapshotItem(11, "pull_request", "open", False, None)
CLOSED_ISSUE = r.SnapshotItem(12, "issue", "closed", False, None)


def results(user: str, assistant: str = "ok", **kw: Any) -> list[tuple[str, str]]:
    snap = snapshot(MERGED, OPEN_PR, CLOSED_ISSUE, **kw)
    out = r.reconcile(extraction(user, assistant), snap)
    return [(res.reference, res.status) for res in out.results]


def test_true_completion_claims_are_confirmed() -> None:
    assert results("hi", "PR #10 is merged. Issue #12 is closed.") == [
        ("#10", "confirmed"),
        ("#12", "confirmed"),
    ]


def test_false_completion_claim_is_contradicted_and_kept() -> None:
    snap = snapshot(MERGED, OPEN_PR)
    out = r.reconcile(extraction("hi", "PR #11 has landed."), snap)
    assert [(x_.reference, x_.status, x_.observed) for x_ in out.results] == [
        ("#11", "contradicted", "open_unmerged")
    ]
    assert out.contradicted_count == 1
    assert out.disposition == "review_required_no_automatic_apply"
    assert out.authority == "untrusted_unreviewed_private_candidate"


def test_negated_and_hedged_claims() -> None:
    assert results("hi", "PR #11 is not merged.") == [("#11", "confirmed")]
    assert results("hi", "PR #10 is not merged.") == [("#10", "contradicted")]
    assert results("hi", "PR #11 is probably merged.") == [("#11", "hedged_unresolved")]


def test_non_completion_kinds_are_context_only() -> None:
    assert results("I approve #11.") == [("#11", "context_only")]


def test_missing_items_are_not_guessed() -> None:
    assert results("hi", "PR #99 is merged.") == [("#99", "not_in_snapshot")]


def test_commit_tokens_resolve_by_unique_prefix() -> None:
    out = r.reconcile(
        extraction("hi", "It landed at 72e3c53."), snapshot(MERGED, OPEN_PR)
    )
    (res,) = out.results
    assert (res.status, res.observed) == ("confirmed", "on_main;merge_of_#10")
    assert results("hi", "It landed at 1234abc.") == [("1234abc", "not_in_snapshot")]
    clash = (MAIN, MAIN[:7] + "f" * 33)
    assert results("hi", "It landed at 72e3c53.", commits=clash) == [
        ("72e3c53", "ambiguous")
    ]


def test_output_is_sorted_and_rerun_identical() -> None:
    ex = extraction("hi", "PR #12 closed. PR #10 merged at 72e3c53.")
    snap = snapshot(MERGED, CLOSED_ISSUE)
    one = r.reconcile(ex, snap)
    flipped = snapshot(CLOSED_ISSUE, MERGED, commits=(OTHER, MAIN))
    assert one.results == r.reconcile(ex, flipped).results
    keys = [(x_.start, x_.reference) for x_ in one.results]
    assert keys == sorted(keys)


@pytest.mark.parametrize(
    "bad",
    [
        snapshot(MERGED, MERGED),
        snapshot(r.SnapshotItem(1, "issue", "closed", True, None)),
        snapshot(r.SnapshotItem(1, "pull_request", "open", True, None)),
        snapshot(r.SnapshotItem(1, "pull_request", "closed", False, MAIN)),
        snapshot(r.SnapshotItem(1, "pull_request", "closed", True, "abc")),
        snapshot(commits=("ABC",)),
        r.RepoSnapshot("", "t", "s", (), ()),
        object(),
    ],
)
def test_refuses_malformed_snapshots(bad: Any) -> None:
    with pytest.raises(ValueError):
        r.reconcile(extraction("hi"), bad)


def test_refuses_foreign_extractions() -> None:
    ex = extraction("hi")
    with pytest.raises(ValueError, match="not an ExtractionReceipt"):
        r.reconcile(object(), snapshot())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="not supported"):
        r.reconcile(dataclasses.replace(ex, schema="other"), snapshot())


def test_module_has_no_io_surface() -> None:
    tree = ast.parse(Path(r.__file__).read_text(encoding="utf-8"))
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
        "re",
        "dataclasses",
        "typing",
        "transcript_extract",
    }
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"open", "print", "exec", "eval", "input", "__import__"}


@pytest.mark.parametrize(
    "text", ["PR #0 is merged.", "Item #01 is done.", "Ticket #١٢ closed."]
)
def test_every_extracted_reference_is_reconcilable(text: str) -> None:
    out = r.reconcile(extraction("hi", text), snapshot(MERGED))
    assert out.results == ()


def test_merge_annotation_only_for_a_unique_main_commit() -> None:
    off_main = r.SnapshotItem(13, "pull_request", "closed", True, OTHER)
    out = r.reconcile(extraction("hi", "It landed at 2ad9438."), snapshot(off_main))
    assert [(x_.status, x_.observed) for x_ in out.results] == [
        ("not_in_snapshot", "not_on_main_in_snapshot")
    ]


@pytest.mark.parametrize("number", [True, 0, -3])
def test_refuses_non_positive_or_bool_numbers(number: Any) -> None:
    bad = r.SnapshotItem(number, "issue", "open", False, None)
    with pytest.raises(ValueError, match="positive integer"):
        r.reconcile(extraction("hi"), snapshot(bad))
