"""Editable intake field rows (#2541)."""

from __future__ import annotations

from pathlib import Path

from analytics.run_intake import BUNDLE_DIR, render_intake_html
from analytics.run_intake_editable_fields import (
    classify_value,
    enrich_checklist_item,
    section_editable_rows,
    section_editable_rows_report,
)
from analytics.run_intake_plain_language import build_scenario_evidence_guides
from analytics.scenario_yaml_view import scenario_yaml_full_sections

SCENARIO_DIR = Path(__file__).resolve().parents[2] / "scenarios"
INTEGRATED = "dutchbay_blue_whale_integrated_wind_bess_2026.yaml"
LENDER = SCENARIO_DIR / "dutchbay_lendercase_2025Q4.yaml"


def test_tax_section_rows_include_editable_metadata():
    import yaml

    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    text = LENDER.read_text(encoding="utf-8")
    rows = section_editable_rows(cfg, "tax", file_text=text, member_label="lender.yaml")
    assert rows
    corporate = next((r for r in rows if "corporate" in r["path"].lower()), rows[0])
    assert corporate["value_class"] in ("real", "synthetic", "calculated")
    assert "row_id" in corporate
    assert corporate["value_class"] != "calculated" or corporate["editable"] is False


def test_primary_pct_and_ratio_inputs_stay_editable_while_outputs_calculated():
    assert (
        classify_value("resource.losses.wake_loss_pct", 7.32, file_is_screening=False)
        == "real"
    )
    assert (
        classify_value("Financing_Terms.debt_ratio", 0.70, file_is_screening=False)
        == "real"
    )
    assert (
        classify_value(
            "expected_results.net_aep_p50_gwh", 417.1, file_is_screening=False
        )
        == "calculated"
    )
    assert (
        classify_value("resource.losses.total_loss_pct", 14.5, file_is_screening=False)
        == "calculated"
    )
    # config= is forwarded so placeholder evidence-register tiers are surfaced.
    cfg = {
        "capex": {"usd_total": 100.0},
        "evidence_register": {"entries": {"capex": {"tier": "placeholder"}}},
    }
    item = enrich_checklist_item(
        {"where": "s.yaml → `capex.usd_total`", "what_it_is": "Capex", "status": "ok"},
        gate_id="RT-02",
        index=0,
        member="m",
        config=cfg,
        file_text="",
    )
    assert item["value_class"] == "synthetic"
    # truncated flag reported when section exceeds max depth / cap.
    deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": 1}}}}}}}}
    _rows, truncated = section_editable_rows_report(deep, "a", file_text="")
    assert truncated is True


def test_rt06_checklist_rows_carry_value_columns():
    import yaml

    bundle = yaml.safe_load((BUNDLE_DIR / INTEGRATED).read_text(encoding="utf-8"))
    guide = build_scenario_evidence_guides(INTEGRATED, bundle, SCENARIO_DIR)
    rows = guide["gates"]["RT-06"]["checklist"]
    assert any("current_value" in r for r in rows)
    assert any("editable" in r for r in rows)


def test_wizard_html_includes_per_row_inputs():
    html = render_intake_html(selected=INTEGRATED)
    assert "editable-grid" in html
    assert "evidence-row-input" in html
    assert "yaml-row-input" in html
    assert "How this value is set" in html
    from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT

    assert "flushCurrentStep" in RUN_INTAKE_WIZARD_SCRIPT
    assert "navigateStep" in RUN_INTAKE_WIZARD_SCRIPT
    assert "stepDrafts" in RUN_INTAKE_WIZARD_SCRIPT


def test_file_header_section_has_no_editable_rows():
    import yaml

    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    text = LENDER.read_text(encoding="utf-8")
    assert (
        section_editable_rows(cfg, "File header", file_text=text, member_label="x.yaml")
        == []
    )


def test_yaml_full_sections_include_editable_rows():
    import yaml

    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    secs = scenario_yaml_full_sections(LENDER, config=cfg, member_label=LENDER.name)
    tax = next(s for s in secs if s["key"] == "tax")
    assert tax["editable_rows"]
    assert tax["truncated"] is False
