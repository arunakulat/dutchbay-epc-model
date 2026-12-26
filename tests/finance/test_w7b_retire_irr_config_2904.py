"""Focused retirement guard for W7b (#2904): unused finance/irr_config.py removed."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
_UNREACHED_ROW_RE = re.compile(r"^\| `([^`]+)` \| unreached \|")


def test_irr_config_and_live_references_retired() -> None:
    assert not (REPO_ROOT / "finance" / "irr_config.py").exists()
    assert not (REPO_ROOT / "tests" / "finance" / "test_irr_config.py").exists()

    roles = yaml.safe_load(
        (REPO_ROOT / "config" / "module_roles.yaml").read_text(encoding="utf-8")
    )
    entries = (
        roles["modules"] if isinstance(roles, dict) and "modules" in roles else roles
    )
    assert "finance.irr_config" not in {e["module_path"] for e in entries}

    quick = (REPO_ROOT / "scripts" / "ci" / "quick_test_set.txt").read_text(
        encoding="utf-8"
    )
    assert "irr_config" not in quick

    cov_text = (REPO_ROOT / "docs" / "MODULE_COVERAGE_MAP.md").read_text(
        encoding="utf-8"
    )
    assert "`finance.irr_config`" not in cov_text
    unreached = [
        match.group(1)
        for line in cov_text.splitlines()
        if (match := _UNREACHED_ROW_RE.match(line)) is not None
    ]
    assert len(unreached) <= 18

    for rel in (
        "scenarios/dutchbay_master_config_v14.yaml",
        "scenarios/dutchbay_optimistic_2025Q4.yaml",
        "scenarios/dutchbay_pessimistic_2025Q4.yaml",
        "scenarios/edge_extreme_stress.yaml",
    ):
        parsed = yaml.safe_load((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert "irr_validation" not in parsed, f"dead irr_validation left in {rel}"
