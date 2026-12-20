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


def test_decimal_fraction_pct_and_compound_units():
    from analytics.run_intake_field_semantics import (
        calculation_trace,
        evidence_register_entry,
        provenance_for_field,
    )

    dec = value_in_plain_units("taxes_indirect.vat_capex_pct", 0.18)
    assert "0–1 decimal fraction" in dec and "18.00%" in dec
    pts = value_in_plain_units("resource.losses.wake_loss_pct", 7.32)
    assert "0–100 percent points" in pts
    assert "LKR per USD" in value_in_plain_units("fx.start_lkr_per_usd", 333.79)
    assert "USD per EUR" in value_in_plain_units("fx.usd_per_eur", 1.08)
    assert "LKR per kWh" in value_in_plain_units("tariff.lkr_per_kwh", 20.3)
    assert "USD per kW-year" in value_in_plain_units("opex.opex_per_kw_yr_usd", 19.37)
    assert "USD per kW" in value_in_plain_units("capex.capex_per_kw_usd", 1029.98)
    assert "0–1 fraction" in value_in_plain_units("opex.components.usd_share", 0.5)
    assert "Meters" in value_in_plain_units("turbine.hub_height_m", 150)

    # Expanded evidence register prefixes and resource.wind.aep_gwh trace.
    cfg = {
        "project": {"capacity_mw": 100.0},
        "resource": {"wind": {"aep_gwh": 350.0}},
        "evidence_register": {
            "entries": {
                "debt_terms": {"source": "term sheet", "tier": "contracted"},
                "tax": {"source": "IR Act", "tier": "statutory"},
                "discount_rate": {"source": "WACC memo", "tier": "derived"},
            }
        },
    }
    assert (
        evidence_register_entry(cfg, "Financing_Terms.debt_ratio")["key"]
        == "debt_terms"
    )
    assert evidence_register_entry(cfg, "taxes_indirect.vat_capex_pct")["key"] == "tax"
    assert (
        evidence_register_entry(cfg, "returns.project_discount_rate")["key"]
        == "discount_rate"
    )
    formula, _ = calculation_trace("project.capacity_factor", 0.4, cfg)
    assert "350.0 GWh" in formula

    # External-only curve metadata and whitespace-normalized POI matching.
    ext_prov = provenance_for_field(
        "resource.power_curve.curve_key",
        "real",
        "envision_en206_10p5_rho1148",
        {},
        file_is_screening=False,
    )
    assert "external_only=True" in ext_prov
    assert "air_density_kgm3=1.148" in ext_prov
    poi_prov = provenance_for_field(
        "project.grid_poi",
        "real",
        "Puttalam 220kV Substation",
        {},
        file_is_screening=False,
    )
    assert "puttalam_220kv" in poi_prov


def test_lendercase_decimal_fraction_pct_leaves_and_cf_guard():
    from analytics.run_intake_field_semantics import (
        _decimal_fraction_pct_paths,
        evidence_register_entry,
    )

    cfg = yaml.safe_load(LENDER.read_text(encoding="utf-8"))
    decimal_paths = _decimal_fraction_pct_paths()
    for required in (
        "constraints.refinancing.max_refinance_pct",
        "statutory.success_fee_pct",
        "statutory.env_surcharge_pct",
        "statutory.social_services_levy_pct",
    ):
        assert required in decimal_paths

    leaves: list[tuple[str, object]] = []

    def _walk(node: object, prefix: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                nxt = f"{prefix}.{k}" if prefix else str(k)
                _walk(v, nxt)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{prefix}[{idx}]")
        elif prefix.endswith(("_pct", "_percent")):
            leaves.append((prefix, node))

    _walk(cfg)
    seen_decimal = set()
    for path, val in leaves:
        explained = explain_yaml_field(path, val)
        if path in decimal_paths:
            seen_decimal.add(path)
            assert "0–1 decimal fraction" in explained, f"{path}={val!r}: {explained}"
            assert "0–100 percent points" not in explained, f"{path}: {explained}"
        else:
            assert "0–100 percent points" in explained, f"{path}={val!r}: {explained}"

    assert "constraints.refinancing.max_refinance_pct" in seen_decimal
    assert "statutory.success_fee_pct" in seen_decimal
    assert "statutory.env_surcharge_pct" in seen_decimal
    assert "statutory.social_services_levy_pct" in seen_decimal

    # Guard against multiplying percent-point capacity_factor (>1.0) by 100.
    cf_bad = value_in_plain_units("project.capacity_factor", 32.4)
    assert "3240" not in cf_bad
    assert "expected a **0–1 fraction**" in cf_bad

    # project.capacity_mw must not inherit the capacity_factor evidence register row.
    reg_cfg = {
        "evidence_register": {
            "entries": {
                "capacity_factor": {"source": "AEP study", "tier": "derived"},
                "project_capacity": {"source": "PPA nameplate", "tier": "contracted"},
            }
        }
    }
    assert evidence_register_entry(reg_cfg, "project.capacity_mw")["key"] == (
        "project_capacity"
    )
    reg_without_cap = {
        "evidence_register": {
            "entries": {"capacity_factor": {"source": "AEP study", "tier": "derived"}}
        }
    }
    assert evidence_register_entry(reg_without_cap, "project.capacity_mw") is None
