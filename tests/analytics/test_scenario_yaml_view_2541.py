"""Scenario YAML presentation helpers for run intake (#2541)."""

from pathlib import Path

from analytics.run_intake import SCENARIO_DIR, list_scenarios
from analytics.scenario_yaml_view import (
    scenario_yaml_full_sections,
    split_yaml_top_level_sections,
)

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def test_top_level_sections_preserve_capex_block():
    text = (SCENARIO_DIR / LENDER).read_text(encoding="utf-8")
    keys = [k for k, _ in split_yaml_top_level_sections(text)]
    assert "capex" in keys
    assert "opex" in keys
    assert "grid" in keys


def test_full_sections_include_paginated_capex():
    secs = scenario_yaml_full_sections(SCENARIO_DIR / LENDER, lines_per_page=40)
    capex = next(s for s in secs if s["key"] == "capex")
    assert capex["pages"]
    assert "usd_total" in capex["pages"][0]


def test_integrated_bundle_appears_with_member_yaml():
    rows = list_scenarios()
    names = [r["file"] for r in rows]
    assert INTEGRATED in names
    row = next(r for r in rows if r["file"] == INTEGRATED)
    assert row["is_bundle"] is True
    assert row["bundle_members"] == [
        "dutchbay_lendercase_2025Q4.yaml",
        "blue_whale_wind_lot5b_2026.yaml",
        "blue_whale_solar_bess_lot5b_2026.yaml",
    ]
    titles = " ".join(s["title"] for s in row["yaml_full_sections"])
    assert "dutchbay_lendercase_2025Q4.yaml — capex" in titles
    assert "blue_whale_wind_lot5b_2026.yaml" in titles
