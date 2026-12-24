"""LESSON-01: the register is valid, each refusal fires, and the collector stays private."""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.lessons_register import (
    LEDGER,
    LessonsError,
    collect,
    dispose,
    load_register,
    passages,
    run,
    search,
)

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs" / "governance" / "lessons"
RULESET = "go_with_the_flow_rules_v3_0_clean.csv"
SECRET = "Lesson: the quiet harbour figure was wrong because nobody checked it"


def _lesson(**changes: Any) -> dict[str, Any]:
    lesson: dict[str, Any] = {
        "title": "Check the branch",
        "theme": "git-and-custody",
        "status": "active",
        "recorded": "2026-12-23",
        "applies_when": "Any commit",
        "failure": "Commits landed on main.",
        "practice": "Check the branch first.",
        "rules": ["GOV-02"],
        "coverage": "covered",
        "check": {"kind": "review"},
        "sources": ["claude"],
        "evidence": ["#262"],
    }
    lesson.update(changes)
    return {key: value for key, value in lesson.items() if value is not ...}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "lessons").mkdir(parents=True)
    shutil.copy(ROOT / RULESET, root / RULESET)
    return root


def _write(repo: Path, name: str = "check-the-branch", **changes: Any) -> None:
    (repo / "lessons" / f"{name}.yaml").write_text(
        yaml.safe_dump(_lesson(**changes)), encoding="utf-8"
    )


def _problems(repo: Path) -> list[str]:
    return load_register(repo / "lessons", repo)[1]


def test_committed_register_is_valid() -> None:
    lessons, problems = load_register(REGISTER)
    assert problems == []
    assert set(lessons) == {path.stem for path in REGISTER.iterdir()}


def test_valid_lesson_passes(repo: Path) -> None:
    _write(repo)
    assert _problems(repo) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"practice": ...}, "practice"),
        ({"practice": "   "}, "practice"),
        ({"owner_approved": True}, "unknown field: Extra"),
        ({"theme": "misc"}, "theme"),
        ({"rules": []}, "rules"),
        ({"rules": ["GOV-99"]}, "rules entry 1 is not an active rule"),
        ({"sources": ["claude", "claude"]}, "sources"),
        ({"evidence": ["#0"]}, "evidence is not"),
        ({"evidence": ["docs/missing.md"]}, "evidence is not"),
        ({"evidence": ["../outside.md"]}, "evidence is not"),
        ({"check": {"kind": "automated"}}, "check"),
        ({"check": {"kind": "review", "path": RULESET}}, "check"),
        ({"check": {"kind": "automated", "path": "tests/none.py"}}, "check path"),
        ({"status": "superseded"}, "superseded_by"),
        ({"superseded_by": "other"}, "superseded_by"),
        ({"status": "superseded", "superseded_by": "other"}, "not an active lesson"),
    ],
)
def test_invalid_lesson_is_refused(
    repo: Path, changes: dict[str, Any], expected: str
) -> None:
    (repo.parent / "outside.md").write_text("x", encoding="utf-8")
    _write(repo, **changes)
    assert any(expected in problem for problem in _problems(repo))


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Ask someone" + "@" + "example.org first", "email address"),
        ("Look in /" + "Users/someone/notes", "local path"),
        ("Use gh" + "p_" + "a1B2c3D4e5F6", "credential"),
        ("Call +" + "44 20 7946 0000 today", "phone number"),
        ("Call 0" + "11 555 0100 today", "phone number"),
        ("Look in ~" + "/notes first", "local path"),
        ("Send Bearer" + " abcdef123456789", "credential"),
        ("Use pass" + "word: hunter", "credential"),
    ],
)
def test_private_text_is_refused_without_being_repeated(
    repo: Path, text: str, kind: str
) -> None:
    _write(repo, failure=text)
    assert _problems(repo) == [f"check-the-branch.yaml: contains a {kind}"]


def test_register_level_defects_are_refused(repo: Path) -> None:
    assert _problems(repo) == ["the register is missing or empty"]
    _write(repo)
    _write(repo, "same-title", title="CHECK the branch")
    (repo / "lessons" / "Bad_Name.yaml").write_text("{}", encoding="utf-8")
    (repo / "lessons" / "notes.md").write_text("x", encoding="utf-8")
    (repo / "lessons" / "twice.yaml").write_text("title: a\ntitle: b\n")
    (repo / "lessons" / "a-list.yaml").write_text("- a\n")
    found = "\n".join(_problems(repo))
    for expected in (
        "same-title.yaml: same title as check-the-branch.yaml",
        "Bad_Name.yaml: expected",
        "notes.md: expected",
        "twice.yaml: unreadable lesson",
        "a-list.yaml: lesson",
    ):
        assert expected in found


def test_search_matches_all_words_and_skips_superseded(repo: Path) -> None:
    _write(repo)
    _write(
        repo,
        "older",
        title="Older",
        status="superseded",
        superseded_by="check-the-branch",
    )
    lessons, problems = load_register(repo / "lessons", repo)
    assert problems == []
    assert [item["id"] for item in search(lessons)] == ["check-the-branch"]
    assert len(search(lessons, query="BRANCH gov-02")) == 1
    assert search(lessons, query="branch turbine") == []
    assert search(lessons, theme="verification") == []


def test_passages_follow_headings_items_and_words() -> None:
    text = """---
description: lessons in front matter are not a passage
modified: 2026-12-23 after a lesson
---
# Notes
Ordinary text about the weather today.

## Lessons
- First item with enough words
  continued on another line
- Second item with enough words
### Detail
Nested text still belongs to the lesson.
## Status
Nothing to see in this section.
A pitfall: this sentence stands on its own.

```bash
# Lesson heading inside a code block
```
"""
    assert passages(text, "notes.md") == [
        (2, "description: lessons in front matter are not a passage"),
        (9, "- First item with enough words continued on another line"),
        (11, "- Second item with enough words"),
        (13, "Nested text still belongs to the lesson."),
        (
            15,
            "Nothing to see in this section. A pitfall: this sentence stands on its own.",
        ),
        (18, "```bash # Lesson heading inside a code block ```"),
    ]


def test_short_items_and_underlined_headings_are_not_dropped() -> None:
    text = """Lessons
=======
- Never force push
- Stop

Other work
----------
- Not this one

---
"""
    assert passages(text, "notes.md") == [
        (3, "- Never force push"),
        (4, "- Stop"),
        (8, "- Not this one"),
    ]
    assert passages(text.replace("----------", "=========="), "notes.md") == [
        (3, "- Never force push"),
        (4, "- Stop"),
    ]
    assert passages("Lesson: stop", "notes.md") == [(1, "Lesson: stop")]


def test_unclosed_fence_does_not_swallow_later_headings() -> None:
    text = "```\nsome code\n\n## Lessons\n- Stop\n"
    assert passages(text, "notes.md") == [(5, "- Stop")]


@pytest.mark.parametrize(
    "text", ["Mistake: no backup", "Root cause: no lock", "Owner correction: ask first"]
)
def test_common_lesson_wording_is_recognised(text: str) -> None:
    assert passages(text, "notes.md") == [(1, text)]


def test_ordinary_hyphenated_words_are_not_credentials(repo: Path) -> None:
    _write(repo, failure="A risk-adjusted and task-specific figure was wrong.")
    assert _problems(repo) == []


def test_impossible_date_is_a_named_problem(repo: Path) -> None:
    _write(repo)
    path = repo / "lessons" / "check-the-branch.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("'2026-12-23'", "2026-13-45"), encoding="utf-8")
    assert _problems(repo) == ["check-the-branch.yaml: unreadable lesson: ValueError"]


def test_file_name_makes_every_block_a_passage() -> None:
    assert passages("Always check the branch first.", "lessons_learnt.md") == [
        (1, "Always check the branch first.")
    ]
    assert passages("Always check the branch first.", "notes.md") == []


def _agents(tmp_path: Path) -> dict[str, list[str]]:
    for agent in ("claude", "gemini"):
        folder = tmp_path / agent
        folder.mkdir()
        (folder / "notes.md").write_text(f"- {SECRET}\n", encoding="utf-8")
    (tmp_path / "gemini" / "notes.md").write_text(
        f"- {SECRET}\n- Never do this\n", encoding="utf-8"
    )
    (tmp_path / "claude" / "broken.md").write_bytes(b"\xff\xfe\xfa lesson")
    return {
        "claude": [str(tmp_path / "claude" / "*.md")],
        "gemini": [str(tmp_path / "gemini" / "*.md")],
        "cursor": [str(tmp_path / "cursor" / "*.md")],
    }


def test_collect_returns_pointers_and_reports_what_it_could_not_read(
    tmp_path: Path, repo: Path
) -> None:
    state = tmp_path / "state"
    result = collect(_agents(tmp_path), state, limit=10, root=repo)
    assert (result["files_read"], result["passages"], result["pending"]) == (2, 1, 1)
    assert [seen["agent"] for seen in result["entries"][0]["seen_in"]] == [
        "claude",
        "gemini",
    ]
    assert result["unmarked_blocks"] == 1
    assert result["absent"] == [f"cursor: {tmp_path / 'cursor' / '*.md'}"]
    assert result["unreadable"] == [str((tmp_path / "claude" / "broken.md").resolve())]
    assert "quiet harbour" not in json.dumps(result)
    assert not state.exists()


def test_a_disposed_passage_leaves_the_list_and_an_edited_one_returns(
    tmp_path: Path, repo: Path
) -> None:
    sources, state = _agents(tmp_path), tmp_path / "state"
    key = collect(sources, state, limit=1, root=repo)["entries"][0]["key"]
    dispose(
        state,
        key=key,
        disposition="duplicate",
        lesson="known",
        lessons=["known"],
        root=repo,
    )
    assert collect(sources, state, limit=1, root=repo)["pending"] == 0
    assert "quiet harbour" not in (state / LEDGER).read_text(encoding="utf-8")
    with (tmp_path / "gemini" / "notes.md").open("a", encoding="utf-8") as handle:
        handle.write("- Lesson: a new one was written after the scan\n")
    assert collect(sources, state, limit=1, root=repo)["pending"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"key": "short"},
        {"disposition": "ignored"},
        {"lesson": "unknown"},
        {"lesson": None},
        {"disposition": "private", "lesson": None},
        {"disposition": "not-a-lesson", "lesson": None, "note": "  "},
        {"disposition": "not-a-lesson", "note": "names a lesson as well"},
    ],
)
def test_refused_disposition_writes_nothing(
    tmp_path: Path, repo: Path, changes: dict[str, Any]
) -> None:
    request: dict[str, Any] = {
        "key": "a" * 64,
        "disposition": "registered",
        "lesson": "known",
    }
    with pytest.raises(LessonsError):
        dispose(
            tmp_path / "state", lessons=["known"], root=repo, **{**request, **changes}
        )
    assert not (tmp_path / "state").exists()


def test_state_must_be_outside_every_repository(tmp_path: Path, repo: Path) -> None:
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(repo, target_is_directory=True)
    for state in (repo / "state", link / "state", other / "state"):
        with pytest.raises(LessonsError, match="outside the repository"):
            collect({}, state, limit=1, root=repo)


def test_damaged_ledger_and_second_disposition_are_refused(
    tmp_path: Path, repo: Path
) -> None:
    state = tmp_path / "state"
    request: dict[str, Any] = {
        "key": "b" * 64,
        "disposition": "private",
        "note": "commercial",
        "lessons": [],
        "root": repo,
    }
    dispose(state, **request)
    with pytest.raises(LessonsError, match="already"):
        dispose(state, **request)
    (state / LEDGER).write_text("{not json\n", encoding="utf-8")
    with pytest.raises(LessonsError, match="damaged"):
        collect({}, state, limit=1, root=repo)


def test_run_refuses_unknown_action_and_missing_state() -> None:
    base = {"register": "docs/governance/lessons", "state_dir": None}
    for action in ("publish", "collect", "dispose"):
        with pytest.raises(LessonsError):
            run({**base, "action": action})


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["action=check"], 0),
        (["action=search", "query=2026"], 0),
        (["action=search", "theme=misc"], 2),
        (["action=collect"], 2),
        (["action=collect", "state_dir=/nowhere", "limit=x"], 2),
    ],
)
def test_command_line_prints_one_json_object(
    tmp_path: Path, arguments: list[str], code: int
) -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "lessons_register.py"), *arguments],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert done.returncode == code, done.stderr
    assert json.loads(done.stdout)["ok"] is (code == 0)
    assert list(tmp_path.iterdir()) == []


def test_rule_and_gateways_point_to_the_module() -> None:
    with (ROOT / RULESET).open(encoding="utf-8", newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row["rule_id"] == "LESSON-01"]
    assert len(rows) == 1
    assert rows[0]["status"] == "active"
    for phrase in (
        "every future lesson is included",
        "CITE, NEVER RESTATE",
        "grants no authority and lifts no HOLD",
        "the rule governs",
        "cannot reach cloud session memory",
        "docs/governance/lessons_learnt.md",
    ):
        assert phrase in rows[0]["description"]
    for name in (
        "AGENTS.md",
        "DOG.md",
        "Rules to follow.md",
        ".github/pull_request_template.md",
        "docs/governance/lessons_learnt.md",
    ):
        assert "LESSON-01" in (ROOT / name).read_text(encoding="utf-8"), name
