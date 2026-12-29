"""Tracker lineages and the 500-comment roll-over (#2541, Role A)."""

from __future__ import annotations

import ast
import copy
import json
import re
from pathlib import Path

import pytest

from scripts import tracker_lineage as tl
from scripts.ci import check_pr_intake as intake

ROOT = Path(__file__).resolve().parents[2]
RAW = json.loads(tl.REGISTRY_PATH.read_text(encoding="utf-8"))


def test_committed_registry_names_every_tracker_once():
    reg = tl.load_registry()
    assert reg.roll_at_comments == 500 and reg.github_comment_cap == 2500
    assert reg.lineage("roadmap").issues[:3] == (1353, 2541, 3061)
    assert reg.lineage("landings").issues[:2] == (1713, 2666)
    assert reg.lineage("messages").issues[:2] == (1714, 2667)
    assert reg.originals() == (1353, 1713, 1714)
    assert set(reg.originals()) <= set(reg.all_trackers())
    assert reg.intake_trackers()[-1] == 1353
    assert reg.intake_trackers()[0] == reg.lineage("roadmap").current


def test_consumers_read_the_registry():
    from scripts import (
        camp_ops_gateway,
        camp_ops_supervisor,
        steward_dispatch,
        steward_persist,
        steward_registry,
        steward_tracker_watch,
    )

    reg = tl.load_registry()
    every = reg.all_trackers()
    assert steward_tracker_watch.TRACKERS == every
    assert steward_persist.TRACKERS == every
    assert steward_dispatch.TRACKERS == every
    assert steward_registry.PUBLIC_TRACKERS == tuple(map(str, every))
    assert camp_ops_supervisor.PUBLIC_TRACKERS == tuple(map(str, every))
    assert camp_ops_supervisor.ORIGINAL_TRACKERS == tuple(map(str, reg.originals()))
    assert camp_ops_gateway.PUBLIC == frozenset(map(str, every))
    assert camp_ops_gateway.MESSAGES_TRACKER == reg.lineage("messages").current
    assert intake.TRACKER_NUMBERS == reg.intake_trackers()
    for issue in every:
        assert f"t{issue}:issue(number:{issue})" in steward_persist.QUERY


def test_intake_accepts_a_comment_on_any_roadmap_tracker(tmp_path):
    raw = copy.deepcopy(RAW)
    prior = tl.load_registry().intake_trackers()
    raw["lineages"]["roadmap"]["issues"].append(9999)
    path = tmp_path / "trackers.json"
    path.write_text(json.dumps(raw))
    assert intake._intake_trackers(path) == (9999, *prior)
    raw["lineages"]["roadmap"]["intake"] = False
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="no intake tracker"):
        intake._intake_trackers(path)


_REGISTERED = {str(issue) for issue in tl.load_registry().all_trackers()}


def _tracker_lists(source):
    """Line numbers of tuples, lists and sets holding two or more registered trackers."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Tuple, ast.List, ast.Set))
        and sum(
            isinstance(e, ast.Constant) and str(e.value) in _REGISTERED
            for e in node.elts
        )
        > 1
    ]


def test_hardcoded_tracker_scan_covers_successors():
    """Negative control: the scan catches a list made only of successor trackers."""
    assert _tracker_lists("BAD = (2666, 2667)") == [1]
    assert _tracker_lists("BAD = {'1713', '2666'}") == [1]
    assert _tracker_lists("OK = (2666, 7)") == []


def test_no_tracker_number_set_is_hardcoded_in_steward_code():
    """ARCH-01: a collection of two or more tracker numbers lives only in the registry."""
    names = [
        "scripts/ci/check_pr_intake.py",
        "scripts/steward_persist.py",
        "scripts/steward_tracker_watch.py",
        "scripts/steward_registry.py",
        "scripts/steward_dispatch.py",
        "scripts/steward_delivery.py",
        "scripts/steward_ops_connect.py",
        "scripts/camp_ops_supervisor.py",
        "scripts/camp_ops_gateway.py",
    ]
    for name in names:
        source = (ROOT / name).read_text(encoding="utf-8")
        assert not _tracker_lists(source), f"{name} lists tracker numbers"
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not re.search(
                    r"'1353','1713'|issue\(number:1353\)|issues/(1714|2667)", node.value
                ), f"{name}:{node.lineno} names trackers in a string"


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda r: r.update(schema="x"), "schema"),
        (lambda r: r.update(repo="nope"), "owner/name"),
        (lambda r: r.update(roll_at_comments=0), "positive"),
        (lambda r: r.update(roll_at_comments=2500), "below"),
        (lambda r: r.update(lineages={}), "non-empty"),
        (lambda r: r["lineages"].update(x=[1]), "mapping"),
        (lambda r: r["lineages"]["landings"].update(issues=[]), "needs issues"),
        (lambda r: r["lineages"]["landings"].update(issues=[1713, 1]), "ascend"),
        (lambda r: r["lineages"]["landings"].update(issues=[1713, 1713]), "ascend"),
        (lambda r: r["lineages"]["landings"].update(issues=[1353]), "repeats"),
        (lambda r: r["lineages"]["landings"].update(issues=[True]), "positive"),
        (lambda r: r["lineages"]["landings"].update(intake="no"), "purpose and intake"),
        (lambda r: r["lineages"]["roadmap"].update(intake=False), "accept intake"),
    ],
)
def test_malformed_registry_is_refused(change, match):
    raw = copy.deepcopy(RAW)
    change(raw)
    with pytest.raises(tl.TrackerRegistryError, match=match):
        tl.parse_registry(raw)


def test_unreadable_registry_and_unknown_lineage(tmp_path):
    with pytest.raises(tl.TrackerRegistryError, match="cannot read"):
        tl.load_registry(tmp_path / "missing.json")
    with pytest.raises(tl.TrackerRegistryError, match="unknown"):
        tl.load_registry().lineage("nope")


class FakeGitHub:
    def __init__(self, counts, new_number=3001):
        self.counts = counts
        self.new_number = new_number
        self.calls = []

    def __call__(self, args, stdin):
        self.calls.append((tuple(args), json.loads(stdin) if stdin else None))
        if args[0] == "-X" and args[1] == "POST" and args[2].endswith("/issues"):
            return {"number": self.new_number}
        if args[0] == "-X":
            return {}
        issue = int(args[0].rsplit("/", 1)[1])
        return {
            "number": issue,
            "title": "tracking: agent messages (continued from #1)",
            "body": "Original body.",
            "comments": self.counts[issue],
            "labels": [{"name": "tracking"}],
        }


# The roll tests start from a registry whose landings and messages lineages have not
# rolled, so a real roll-over in config/trackers.json does not change what they test.
UNROLLED = copy.deepcopy(RAW)
UNROLLED["lineages"]["roadmap"]["issues"] = [1353, 2541]
UNROLLED["lineages"]["landings"]["issues"] = [1713]
UNROLLED["lineages"]["messages"]["issues"] = [1714]


def _registry_copy(tmp_path):
    path = tmp_path / "trackers.json"
    path.write_text(json.dumps(UNROLLED))
    return path


def test_status_flags_lineages_at_the_threshold(tmp_path):
    reg = tl.load_registry(_registry_copy(tmp_path))
    gh = FakeGitHub({2541: 80, 1713: 687, 1714: 1013})
    rows = {r["lineage"]: r for r in tl.status(reg, gh)}
    assert rows["roadmap"]["due"] is False and rows["roadmap"]["predecessors"] == [1353]
    assert rows["messages"]["due"] is True
    assert rows["messages"]["left_before_cap"] == 2500 - 1013


def test_roll_dry_run_and_not_due_change_nothing(tmp_path):
    path = _registry_copy(tmp_path)
    reg = tl.load_registry(path)
    gh = FakeGitHub({2541: 80, 1714: 1013})
    skipped = tl.roll(reg, "roadmap", apply=True, run=gh, path=path)
    assert skipped["skipped"] == "not due" and skipped["applied"] is False
    plan = tl.roll(reg, "messages", apply=False, run=gh, path=path)
    assert plan["due"] and not plan["applied"]
    assert plan["title"] == "tracking: agent messages (continued from #1714)"
    assert all(args[0] != "-X" for args, _ in gh.calls)
    assert json.loads(path.read_text()) == UNROLLED


def test_roll_apply_opens_successor_with_pointers(tmp_path):
    path = _registry_copy(tmp_path)
    reg = tl.load_registry(path)
    gh = FakeGitHub({1714: 1013})
    out = tl.roll(reg, "messages", apply=True, run=gh, path=path)
    assert out["applied"] and out["successor"] == 3001
    writes = [(a, body) for a, body in gh.calls if a[0] == "-X"]
    created = writes[0][1]
    assert created["labels"] == ["tracking"]
    assert created["body"].startswith(tl.POINTER_MARK)
    assert "Continues #1714. Predecessors, newest first: #1714." in created["body"]
    assert created["body"].endswith("Original body.")
    assert writes[1][0][2].endswith("/issues/1714/comments")
    assert "Continued at #3001" in writes[1][1]["body"]
    assert writes[2][0][1] == "PATCH"
    assert writes[2][1]["body"].startswith("> Continued at #3001")
    assert tl.load_registry(path).lineage("messages").issues == (1714, 3001)


def test_successor_body_replaces_an_older_pointer_header():
    lin = tl.Lineage("roadmap", "p", True, (1353, 2541))
    first = tl.successor_body(tl.Lineage("roadmap", "p", True, (1353,)), "Body.")
    again = tl.successor_body(lin, first)
    assert again.count(tl.POINTER_MARK) == 2
    assert "Predecessors, newest first: #2541, #1353." in again
    assert again.endswith("Body.")


def test_forced_roll_skips_predecessor_body_edit_when_already_pointed(tmp_path):
    path = _registry_copy(tmp_path)
    reg = tl.load_registry(path)

    class Pointed(FakeGitHub):
        def __call__(self, args, stdin):
            out = super().__call__(args, stdin)
            if args[0] != "-X":
                out["body"] = "> " + tl.predecessor_note(self.new_number) + "\n\nx"
            return out

    gh = Pointed({2541: 10})
    out = tl.roll(reg, "roadmap", apply=True, force=True, run=gh, path=path)
    assert out["successor"] == 3001
    assert not [a for a, _ in gh.calls if a[:2] == ("-X", "PATCH")]


def test_cli(tmp_path, capsys):
    path = _registry_copy(tmp_path)
    assert tl.main(["--registry", str(path), "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["intake"] == [2541, 1353]
    assert listed["current"]["messages"] == 1714
    gh = FakeGitHub({2541: 1, 1713: 2, 1714: 3})
    assert tl.main(["--registry", str(path), "status"], run=gh) == 0
    capsys.readouterr()
    gh = FakeGitHub({2541: 1, 1713: 2, 1714: 900})
    assert tl.main(["--registry", str(path), "status"], run=gh) == 1
    capsys.readouterr()
    assert tl.main(["--registry", str(path), "roll", "messages"], run=gh) == 0
    assert json.loads(capsys.readouterr().out)["applied"] is False
    assert tl.main(["--registry", str(path), "roll", "nope"], run=gh) == 2
    assert tl.main(["--registry", str(tmp_path / "missing"), "list"]) == 2


def test_gh_runner_wraps_gh_api(monkeypatch):
    class Done:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out

    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return Done(0, '{"ok": 1}') if argv[2] != "bad" else Done(1, "")

    monkeypatch.setattr(tl.subprocess, "run", fake_run)
    assert tl.gh_runner(["repos/x/y"]) == {"ok": 1}
    assert seen["argv"][:2] == ["gh", "api"]
    with pytest.raises(RuntimeError):
        tl.gh_runner(["bad"])
    monkeypatch.setattr(tl.subprocess, "run", lambda argv, **k: Done(0, " "))
    assert tl.gh_runner(["repos/x/y"]) is None
