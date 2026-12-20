"""Plain-language ANN evidence guides for run intake (#2541)."""

from pathlib import Path

from analytics.run_intake import SCENARIO_DIR, list_scenarios
from analytics.run_intake_plain_language import (
    GLOSSARY,
    augment_ann_question_plain,
    build_gate_evidence_checklist,
    build_scenario_evidence_guides,
    field_plain_help,
)

LENDER = "dutchbay_lendercase_2025Q4.yaml"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"


def test_rt02_checklist_names_capex_and_opex() -> None:
    row = next(r for r in list_scenarios() if r["file"] == LENDER)
    guide = build_scenario_evidence_guides(LENDER, row["config"], SCENARIO_DIR)
    checklist = guide["gates"]["RT-02"]["checklist"]
    text = " ".join(item["where"] for item in checklist)
    assert "capex" in text
    assert "opex" in text
    assert "Sinohydro" not in " ".join(
        str(item.get("you_might_attach", "")) for item in checklist
    )


def test_integrated_bundle_lists_three_members_in_rt02() -> None:
    row = next(r for r in list_scenarios() if r["file"] == INTEGRATED)
    guide = build_scenario_evidence_guides(INTEGRATED, row["config"], SCENARIO_DIR)
    checklist = guide["gates"]["RT-02"]["checklist"]
    members = {item["member"] for item in checklist}
    assert len(members) >= 3


def test_gate_checklist_helpers_cover_all_gates(tmp_path: Path) -> None:
    scen = tmp_path / "demo.yaml"
    scen.write_text(
        "project:\n  name: Demo\n  estimate_class: Class 5\n"
        "capex:\n  breakdown:\n    wtg_supply_usd: 100\n"
        "grid:\n  study_enabled: false\n"
        "tax:\n  corporate_tax_rate: 0.30\n"
        "development_readiness:\n  items:\n    epc:\n      status: draft\n      note: pending\n"
        "note: conf/demo_capex.yaml\n",
        encoding="utf-8",
    )
    cfg = {
        "capex": {"breakdown": {"wtg_supply_usd": 100}},
        "grid": {"study_enabled": False},
        "tax": {"corporate_tax_rate": 0.30},
        "development_readiness": {
            "items": {"epc": {"status": "draft", "note": "pending"}}
        },
    }
    for gate in ("RT-02", "RT-03", "RT-04", "RT-06"):
        items = build_gate_evidence_checklist(gate, scen, cfg)
        assert items
    assert "WBS" in GLOSSARY
    guide = build_scenario_evidence_guides("demo.yaml", cfg, tmp_path)
    q = augment_ann_question_plain(
        {"gate_id": "RT-02", "issue_ref": "#2226", "decision_id": "D1"}, guide
    )
    assert "WBS" in q["glossary_refs"]
    assert "Demo" not in q["plain_intro"]
    help_text = field_plain_help("f.x", "Label", "Asks.", "Applies to this run.")
    assert "Label" in help_text and "f.x" in help_text
