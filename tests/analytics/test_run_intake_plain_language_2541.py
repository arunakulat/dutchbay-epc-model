"""Plain-language ANN evidence guides for run intake (#2541)."""

from analytics.run_intake import SCENARIO_DIR, list_scenarios
from analytics.run_intake_plain_language import build_scenario_evidence_guides

LENDER = "dutchbay_lendercase_2025Q4.yaml"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def test_rt02_checklist_names_capex_and_opex():
    row = next(r for r in list_scenarios() if r["file"] == LENDER)
    guide = build_scenario_evidence_guides(LENDER, row["config"], SCENARIO_DIR)
    checklist = guide["gates"]["RT-02"]["checklist"]
    text = " ".join(item["where"] for item in checklist)
    assert "capex" in text
    assert "opex" in text


def test_integrated_bundle_lists_three_members_in_rt02():
    row = next(r for r in list_scenarios() if r["file"] == INTEGRATED)
    guide = build_scenario_evidence_guides(INTEGRATED, row["config"], SCENARIO_DIR)
    checklist = guide["gates"]["RT-02"]["checklist"]
    members = {item["member"] for item in checklist}
    assert len(members) >= 3
