"""Structural checks for the source-safe Report Writer procedural aid."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents/skills/dutchbay-report-writer/SKILL.md"
PROCEDURE = ROOT / "docs/governance/report_writer_operations.md"


def test_canonical_skill_alias_and_catalogue() -> None:
    alias = ROOT / ".claude/skills/dutchbay-report-writer/SKILL.md"
    assert alias.is_symlink()
    assert alias.resolve() == SKILL.resolve()
    assert (
        "dutchbay-report-writer/SKILL.md"
        in (ROOT / "docs/governance/capability_skills.md").read_text()
    )


def test_eight_steps_and_separate_authorities() -> None:
    text = PROCEDURE.read_text()
    assert re.findall(r"^### Step (\d\d)", text, re.M) == [
        f"{i:02}" for i in range(1, 9)
    ]
    for token in (
        "G0",
        "G1",
        "Report Writer GO",
        "ANN-C.SYN",
        "WITHHOLD",
        "Separate owner circulation",
        "No new run",
    ):
        assert token in text


def test_local_document_links_resolve() -> None:
    for doc in (SKILL, PROCEDURE):
        for target in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
            if not target.startswith("https://"):
                assert (doc.parent / target).resolve().exists(), target
