"""Structural tests for mandatory DOG procedure discovery and stage coverage."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
METHOD = ROOT / "DOG.md"
SKILL = ROOT / ".agents/skills/dutchbay-dog/SKILL.md"


def test_canonical_skill_discovery() -> None:
    """Both gateway and catalog route to one canonical method."""
    alias = ROOT / ".claude/skills/dutchbay-dog/SKILL.md"
    assert alias.is_symlink()
    assert alias.resolve() == SKILL.resolve()
    assert "../../../DOG.md" in SKILL.read_text()
    gateway = (ROOT / "AGENTS.md").read_text()
    assert "[DOG.md](DOG.md)" in gateway
    assert "all future issue-to-PR work" in gateway
    assert "dutchbay-dog/SKILL.md" in gateway
    catalog = (ROOT / "docs/governance/capability_skills.md").read_text()
    assert "dutchbay-dog/SKILL.md" in catalog


def test_ordered_stages_and_evidence_index() -> None:
    """All seven stages and their evidence rows exist in canonical order."""
    stages = [
        ("01", "Research"),
        ("02", "Reproduce"),
        ("03", "Design"),
        ("04", "Implement"),
        ("05", "Verify"),
        ("06", "Deliver"),
        ("07", "Handover"),
    ]
    text = METHOD.read_text()
    assert re.findall(r"^### DOG-(\d\d) (\w+)$", text, re.M) == stages
    assert re.findall(r"^\| DOG-(\d\d) \|", text, re.M) == [
        number for number, _ in stages
    ]


def test_method_preserves_authority_and_oracles() -> None:
    """Keep explicit boundaries discoverable; do not infer compliance."""
    text = METHOD.read_text()
    for token in (
        "RECRUIT-01",
        "TEST-01 independent oracles",
        "Role C retains protected landing coordination",
        "No forced",
        "No new generated evidence files in Git",
        "An unassigned issue is not an available writer lease",
        "DOG does not initiate new WHALEs",
        "not a\npermanent mutation lease",
        "DOG coordinator and each other",
        "A vacant or unacknowledged",
    ):
        assert token in text


def test_local_document_links_resolve() -> None:
    """All relative links in the canonical procedure and skill are live."""
    for doc in (METHOD, SKILL):
        for target in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
            if not target.startswith("https://"):
                assert (doc.parent / target).resolve().exists(), target
