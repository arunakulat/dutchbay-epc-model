"""Field semantics for intake tables (#2541)."""

from __future__ import annotations

from pathlib import Path

import yaml

from analytics.run_intake_editable_fields import section_editable_rows
from analytics.run_intake_field_semantics import (
    explain_yaml_field,
    value_in_plain_units,
    yaml_inline_comment,
)

REPO = Path(__file__).resolve().parents[2]
LENDER = REPO / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
PROVENANCE_FIXTURE = (
    REPO
    / "tests"
    / "fixtures"
    / "run_intake"
    / "lender_provenance_en206_wariyapola.yaml"
)


def test_degradation_explanation_clarifies_percent_not_fraction():
    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    deg = cfg["project"]["degradation"]
    text = explain_yaml_field(
        "project.degradation",
        deg,
        file_comment="Annual production degradation (0.5%/year)",
    )
    assert "percent per year" in text.lower()
    assert "not 50%" in text.lower() or "not 50 %" in text.lower()
    units = value_in_plain_units("project.degradation", deg)
    assert "percent per year" in units.lower()


def test_editable_rows_use_project_degradation_not_doubled_path():
    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    text = LENDER.read_text(encoding="utf-8")
    rows = section_editable_rows(cfg, "project", file_text=text, member_label="x.yaml")
    paths = {r["path"] for r in rows}
    assert "project.degradation" in paths
    assert "project.project.degradation" not in paths
    deg_row = next(r for r in rows if r["path"] == "project.degradation")
    assert deg_row["row_id"] == "x.yaml|project.degradation"
    deg_row = next(r for r in rows if r["path"] == "project.degradation")
    assert "provenance" in deg_row
    assert "Annual energy degradation" in deg_row["explanation"]
    assert "industry-standard onshore wind aging" in deg_row["provenance"]
    assert "Primary numbers:" in deg_row["provenance"]
    assert "Calculation:" in deg_row["provenance"]


def test_yaml_comment_matches_full_path_not_last_leaf_name():
    text = PROVENANCE_FIXTURE.read_text(encoding="utf-8")
    turbine_hub = yaml_inline_comment(text, "turbine.hub_height_m")
    resource_hub = yaml_inline_comment(text, "resource.turbines.hub_height_m")
    assert turbine_hub != "MUST equal turbine.hub_height_m (cross-asserted)"
    if resource_hub:
        assert "MUST equal" in resource_hub or resource_hub != turbine_hub


def test_turbine_model_provenance_cites_oem_curve_store():
    cfg = yaml.safe_load(PROVENANCE_FIXTURE.read_text(encoding="utf-8"))
    text = PROVENANCE_FIXTURE.read_text(encoding="utf-8")
    rows = section_editable_rows(
        cfg, "turbine", file_text=text, member_label="lender.yaml"
    )
    model = next(r for r in rows if r["path"] == "turbine.model")
    prov = model["provenance"]
    assert model["current_value"] == "envision_en206_10p5_rho1148"
    assert "PMD-004447" in prov
    assert "power_curves.yaml" in prov
    assert "No evidence-register" not in prov


def test_grid_poi_provenance_cites_catalog_and_screening():
    cfg = yaml.safe_load(PROVENANCE_FIXTURE.read_text(encoding="utf-8"))
    text = PROVENANCE_FIXTURE.read_text(encoding="utf-8")
    rows = section_editable_rows(
        cfg, "project", file_text=text, member_label="lender.yaml"
    )
    poi = next(r for r in rows if r["path"] == "project.grid_poi")
    prov = poi["provenance"]
    assert "Wariyapola South 220 kV Grid Substation (CEB)" in prov
    assert "wariyapola_south_220kv" in prov
    assert "sri_lanka_grid_poi_catalog.yaml" in prov
    assert "dutchbay_wariyapola_grid_screening_2541.json" in prov
    assert "104.77" in prov
