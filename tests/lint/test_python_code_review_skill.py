"""Structural checks for the canonical Python 3.12 code-review skill and playbook."""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents/skills/dutchbay-python-code-review/SKILL.md"
SOURCES = ROOT / ".agents/skills/dutchbay-python-code-review/references/sources.md"
CLAUDE_SKILL = ROOT / ".claude/skills/dutchbay-python-code-review/SKILL.md"
CLAUDE_SOURCES = (
    ROOT / ".claude/skills/dutchbay-python-code-review/references/sources.md"
)
PLAYBOOK = ROOT / "docs/governance/python_code_review_playbook.md"
CATALOG = ROOT / "docs/governance/capability_skills.md"

_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
_RESTRICTED_84_RE = re.compile(r"#84\b|issue\s*84\b", re.IGNORECASE)


def _strip_markdown_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans before link extraction."""
    without_fenced = _FENCED_CODE_RE.sub("", text)
    return _INLINE_CODE_RE.sub("", without_fenced)


def test_canonical_skill_aliases_and_catalogue() -> None:
    """Claude aliases must be relative symlinks resolving to canonical .agents targets."""
    assert SKILL.is_file()
    assert SOURCES.is_file()
    assert PLAYBOOK.is_file()

    for alias, target in ((CLAUDE_SKILL, SKILL), (CLAUDE_SOURCES, SOURCES)):
        assert alias.is_symlink(), f"{alias} must be a symlink"
        raw_link = os.readlink(alias)
        assert not os.path.isabs(raw_link), f"{alias} symlink must be relative"
        assert alias.resolve() == target.resolve()
        assert alias.read_bytes() == target.read_bytes()

    catalog_text = CATALOG.read_text(encoding="utf-8")
    assert "dutchbay-python-code-review/SKILL.md" in catalog_text
    assert "dutchbay-python-code-review/references/sources.md" in catalog_text
    assert "python_code_review_playbook.md" in catalog_text


def test_local_markdown_links_resolve() -> None:
    """All local relative Markdown links resolve from both .agents and .claude views."""
    resolved_count = 0
    for doc in (SKILL, SOURCES, CLAUDE_SKILL, CLAUDE_SOURCES, PLAYBOOK, CATALOG):
        prose = _strip_markdown_code(doc.read_text(encoding="utf-8"))
        for raw_target in _MARKDOWN_LINK_RE.findall(prose):
            target = raw_target.split("#", 1)[0].strip()
            if not target or target.startswith(("https://", "http://", "mailto:")):
                continue
            resolved = (doc.parent / target).resolve()
            assert resolved.exists(), f"{doc}: broken relative link {raw_target!r}"
            resolved_count += 1
    assert resolved_count >= 15


def test_authority_boundary_multipass_protocol_and_synthesis_coverage() -> None:
    """Skill, source register, and playbook preserve RECRUIT-01 read-only boundaries."""
    skill_text = SKILL.read_text(encoding="utf-8")
    sources_text = SOURCES.read_text(encoding="utf-8")
    playbook_text = PLAYBOOK.read_text(encoding="utf-8")

    # Six ordered review passes (Pass 0 .. Pass 5) and five severity tags in SKILL.md
    assert re.findall(r"\*\*Pass (\d) —", skill_text) == ["0", "1", "2", "3", "4", "5"]
    for severity in (
        "`[BLOCKING]`",
        "`[MAJOR]`",
        "`[MINOR]`",
        "`[NIT]`",
        "`[QUESTION]`",
    ):
        assert severity in skill_text

    # Explicit read-only & non-authority guardrails in both SKILL.md and Playbook
    for doc_name, text in (("SKILL.md", skill_text), ("playbook", playbook_text)):
        for required in (
            "RECRUIT-01",
            "read-only",
            "TEST-01",
            "ARCH-01",
            "DATA-01",
            "HOLD_UNION",
        ):
            assert required in text, f"{doc_name} missing required token {required!r}"

    assert (
        "grants no new mutation, merge, publication, professional, lender, release or HOLD authority"
        in skill_text
    )
    assert (
        "Neither this playbook nor an accepting review disposition grants merge, release, lender, Board, professional, deployment, publication, or `HOLD`-lifting authority."
        in playbook_text
    )

    # Systems providers & Python craft authorities synthesized in sources.md and playbook
    for provider in (
        "Anthropic",
        "Google",
        "Meta",
        "OpenAI",
        "Microsoft",
        "Amazon",
        "Stripe",
        "Dropbox",
        "Jane Street",
    ):
        assert provider in sources_text
        assert provider in playbook_text

    for craft_ref in (
        "PEP 8",
        "PEP 484",
        "PEP 544",
        "PEP 695",
        "Luciano Ramalho",
        "Brett Slatkin",
        "Hynek Schlawack",
        "Raymond Hettinger",
        "Brandon Rhodes",
        "Ned Batchelder",
        "OWASP",
        "Hypothesis",
    ):
        assert craft_ref in sources_text


def test_clean_room_and_retired_identifier_hygiene() -> None:
    """Ensure zero restricted #84/OEM tokens and zero retired F-5 wording."""
    for doc in (SKILL, SOURCES, PLAYBOOK, CATALOG):
        text = doc.read_text(encoding="utf-8")
        lowered = text.casefold()
        assert "F-5" not in text, f"{doc} contains retired identifier F-5"
        assert not _RESTRICTED_84_RE.search(text), f"{doc} references restricted #84"
        assert "pmd-004447" not in lowered, f"{doc} references restricted OEM doc ID"
        assert (
            "kalpitiya60mw" not in lowered
        ), f"{doc} references restricted parcel token"
