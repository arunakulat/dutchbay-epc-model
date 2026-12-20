"""Bounded checks for operative cross-host guidance routing, not semantic approval."""

from pathlib import Path

from tests.lint.test_gwtf_policy_surfaces import normalized, operative_blocks

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/governance/geo_engineering_delivery.md"


def test_mirrored_steward_routes_to_shared_guidance() -> None:
    codex = (ROOT / ".agents/skills/steward/SKILL.md").read_text()
    claude = (ROOT / ".claude/skills/steward/SKILL.md").read_text()
    assert codex == claude
    blocks = operative_blocks(codex, "## Engineering lessons and communication custody")
    assert len(blocks) == 1
    assert "docs/governance/geo_engineering_delivery.md" in blocks[0]
    assert "actual recipient-owned acknowledgements" in blocks[0]
    assert "no new authority, service, approval gate or HOLD release" in blocks[0]


def test_review_guidance_routes_without_additional_gate() -> None:
    module = (
        ROOT / "docs/governance/recruit_01/03_independent_review_and_attestation.md"
    ).read_text()
    blocks = operative_blocks(module, "## 3. Review method")
    assert any(
        "../geo_engineering_delivery.md" in block
        and "existing review receipt" in block
        and "no separate review gate" in block
        for block in blocks
    )


def test_shared_guidance_preserves_evidence_and_transport_boundaries() -> None:
    text = GUIDE.read_text()
    for heading, clauses in (
        (
            "## 1. Engineering design and compatibility",
            (
                "ordered source inputs",
                "canonical replay",
                "operator reduction is not payment entitlement",
            ),
        ),
        (
            "## 4. STEWARD communication lifecycle",
            (
                "Never acknowledge on behalf of another agent",
                "Do not start a competing instance",
                "activate draft code",
                "authorized unrelated engineering may continue",
            ),
        ),
    ):
        blocks = operative_blocks(text, heading)
        visible = normalized(" ".join(blocks))
        for clause in clauses:
            assert clause in visible
