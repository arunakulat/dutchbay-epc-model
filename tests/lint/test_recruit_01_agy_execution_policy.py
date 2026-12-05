"""Pin the owner-approved AGY execution controls and mirrored skill routing."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "docs/governance/recruit_01/04_staged_delegation_and_ingress.md"
SKILLS = tuple(
    ROOT / host / "skills/steward/SKILL.md" for host in (".claude", ".agents")
)
CONTROLS = (
    "use `--print-timeout 0` and `--output-format stream-json` by default",
    "it does not remove provider limits, capacity admission, or supervision",
    "separate polling intervals from execution deadlines",
    "Never bypass permissions.",
    "Elapsed time alone is not grounds for termination.",
    "record retirement and a replacement lease before any reassigned edits",
    "A partial stream, interruption, or timeout is not a completed disposition.",
    "make an explicit documented handoff to an available supervisor or safely stop the owned worker",
    "grants no Ready, merge, release, reliance, or HOLD authority",
)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _check_policy(text: str) -> None:
    section = text.split("### 4.1 Supervised AGY headless execution", 1)[1].split(
        "## 5. Staged waves", 1
    )[0]
    for control in CONTROLS:
        assert _normalize(control) in _normalize(section), control


def test_complex_agy_policy() -> None:
    _check_policy(MODULE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("control", CONTROLS)
def test_each_control_is_required(control: str) -> None:
    text = _normalize(MODULE.read_text(encoding="utf-8"))
    assert _normalize(control) in text
    with pytest.raises(AssertionError):
        _check_policy(text.replace(_normalize(control), "REMOVED_CONTROL", 1))


def test_mirrored_steward_routes_to_canonical_policy() -> None:
    a, b = (path.read_bytes() for path in SKILLS)
    assert a == b
    text = _normalize(a.decode())
    assert "follow RECRUIT-01 module 4 §4.1" in text
    assert "`--print-timeout 0` and `--output-format stream-json`" in text
