"""The files that say where to post name the current roadmap tracker (#3061).

`config/trackers.json` decides which tracker is current. When #3061 succeeded #2541 the
registry moved and these files did not, so they kept sending people to the old tracker.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from scripts import tracker_lineage as tl

ROOT = Path(__file__).resolve().parents[2]
RULES_CSV = "go_with_the_flow_rules_v3_0_clean.csv"
FILES = (
    ".agents/skills/steward/SKILL.md",
    ".claude/skills/steward/SKILL.md",
    ".github/pull_request_template.md",
    "AGENTS.md",
    "CLAUDE.md",
    "README.md",
    "Rules to follow.md",
)
# Wording that tells the reader which tracker is the one in use now.
IN_USE = re.compile(
    r"(?:currently|current successor|active tracker|comments? on(?: successor)?"
    r"|recorded on tracker|a scoped|(?<!active )successor|Capability & intake lineage:\*\*)"
    r"\s+[(`\[]*#(\d+)"
)


def _roadmap() -> tl.Lineage:
    return tl.load_registry().lineage("roadmap")


def _stale(text: str) -> list[int]:
    """Return every superseded roadmap tracker that the text presents as the one in use."""
    lineage = _roadmap()
    named = [int(n) for n in IN_USE.findall(text)]
    return [n for n in named if n in lineage.issues and n != lineage.current]


@pytest.mark.parametrize("name", FILES)
def test_file_sends_people_to_the_current_roadmap_tracker(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    assert str(_roadmap().current) in IN_USE.findall(text)
    assert _stale(text) == []


@pytest.mark.parametrize("rule_id", ("INTAKE-01", "CLEANUP-01"))
def test_rule_sends_people_to_the_current_roadmap_tracker(rule_id: str) -> None:
    with (ROOT / RULES_CSV).open(encoding="utf-8", newline="") as handle:
        rows = [r for r in csv.DictReader(handle) if r["rule_id"] == rule_id]
    assert len(rows) == 1
    text = " ".join(str(value) for value in rows[0].values())
    assert str(_roadmap().current) in IN_USE.findall(text)
    assert _stale(text) == []


@pytest.mark.parametrize(
    "old",
    (
        "record new tracker comments on successor #2541; read both.",
        "(new comments go on its successor `#2541`)",
        "**Capability & intake lineage:** [#2541](https://example.invalid)",
        "a scoped issue recorded on tracker #2541",
        "config/trackers.json (currently #2541; see",
        "Record the scoped work on the active tracker (`#2541` / `#1353`)",
        "/ successor `#2541` in",
        "record new comments on #2541 and read both",
    ),
)
def test_the_wording_left_behind_by_the_last_roll_over_is_caught(old: str) -> None:
    assert _stale(old) == [2541]
