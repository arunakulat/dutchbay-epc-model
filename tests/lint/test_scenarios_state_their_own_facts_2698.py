"""Scenarios do not carry another scenario's identity (#2698, item 11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

SCENARIO_DIR = Path(__file__).resolve().parents[2] / "scenarios"
SCENARIOS = sorted(SCENARIO_DIR.glob("*.yaml"))


def _documents(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    return [doc for doc in yaml.safe_load_all(text) if isinstance(doc, dict)]


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_a_stated_source_path_is_the_scenario_itself(path: Path) -> None:
    for doc in _documents(path):
        stated = (doc.get("meta") or {}).get("source_path")
        assert stated in (None, f"scenarios/{path.name}")


@pytest.mark.parametrize(
    "stem", ["mullikulam_2x50mw_mannar", "kalpitiya_lendercase_160m_fitted"]
)
def test_the_two_corrected_scenarios_write_to_their_own_places(stem: str) -> None:
    (doc,) = _documents(SCENARIO_DIR / f"{stem}.yaml")
    assert doc["pipeline"]["output_dir"] == f"outputs/{stem}"
    assert stem in doc["monte_carlo"]["output_path"]
    title = doc["sensitivity"]["analysis"]["tornado_chart_title"]
    assert "DutchBay 150MW" not in title
    assert "BOI/2025" not in doc["metadata"]["assumptions_source"]


def test_mullikulam_does_not_name_the_dutchbay_company() -> None:
    """Its developer is not known, and no DutchBay fact stands in its place."""
    (doc,) = _documents(SCENARIO_DIR / "mullikulam_2x50mw_mannar.yaml")
    assert doc["project"]["developer"] == "not known"
    assert doc["project"]["boi_agreement_date"] == "not known"
