"""Tests for CAMP-03 evidence-bound new-project scenario builder (#2030)."""

from __future__ import annotations

from pathlib import Path
from typing import List

import pytest
import yaml

from analytics.scenario_builder import (
    ScenarioBuilderError,
    ScenarioFieldSpec,
    build_evidence_bound_scenario,
)
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14


def _synthetic_valid_fields(ns: str = "synth_north_50mw") -> List[ScenarioFieldSpec]:
    return [
        ScenarioFieldSpec(
            path="project.jurisdiction",
            value="Sri Lanka",
            unit="code",
            status="assumption",
            project_namespace=ns,
            note="Synthetic jurisdiction selection",
        ),
        ScenarioFieldSpec(
            path="project.capacity_mw",
            value=50.0,
            unit="MW",
            status="measured_evidenced",
            project_namespace=ns,
            source_span="synth_brief.md#L12",
            as_of="2026-12-01",
        ),
        ScenarioFieldSpec(
            path="project.capacity_factor_pct",
            value=34.0,
            unit="pct",
            status="assumption",
            project_namespace=ns,
            note="Declared screening capacity factor",
        ),
        ScenarioFieldSpec(
            path="project.degradation_pct",
            value=0.5,
            unit="pct",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="project.grid_loss_pct",
            value=2.0,
            unit="pct",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="project.life_years",
            value=20,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tariff.lkr_per_kwh",
            value=42.0,
            unit="LKR/kWh",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="fx.start_lkr_per_usd",
            value=300.0,
            unit="LKR/USD",
            status="measured_evidenced",
            project_namespace=ns,
            source_span="cbsl_rate.csv#L4",
            as_of="2026-12-01",
        ),
        ScenarioFieldSpec(
            path="fx.annual_depr",
            value=0.04,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="opex.usd_per_year",
            value=4_500_000.0,
            unit="USD/year",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="capex.usd_total",
            value=62_000_000.0,
            unit="USD",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.corporate_tax_rate",
            value=0.30,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.depreciation_method",
            value="straight_line",
            unit="enum",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.depreciation_start_year",
            value=1,
            unit="year_index",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.depreciation_years",
            value=20,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.enhanced_allowance_applies",
            value=False,
            unit="bool",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.enhanced_capital_allowance_multiple",
            value=1.0,
            unit="multiple",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.loss_carryforward_years",
            value=25,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.tax_holiday_start_year",
            value=1,
            unit="year_index",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.tax_holiday_years",
            value=0,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.wht_on_interest_to_nonresidents",
            value=0.0,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.wht_on_interest_enabled",
            value=False,
            unit="bool",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.wht_gross_up",
            value=False,
            unit="bool",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="tax.interest_deductibility",
            value=True,
            unit="bool",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="risk.haircut_pct",
            value=5.0,
            unit="pct",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.debt_ratio",
            value=0.70,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.tenor_years",
            value=12,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.construction_periods",
            value=2,
            unit="count",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.construction_schedule",
            value=[50.0, 50.0],
            unit="pct_list",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.debt_drawdown_pct",
            value=[0.5, 0.5],
            unit="ratio_list",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.interest_only_years",
            value=0,
            unit="years",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.amortization_style",
            value="annuity",
            unit="enum",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.target_dscr",
            value=1.30,
            unit="multiple",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.mix.lkr_max",
            value=0.0,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.mix.dfi_max",
            value=0.0,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.mix.usd_commercial_min",
            value=1.0,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.rates.usd_nominal",
            value=0.08,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="Financing_Terms.reserves.dsra_months",
            value=6,
            unit="months",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="constraints.max_balloon_pct",
            value=0.10,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="constraints.min_dscr_covenant",
            value=1.30,
            unit="multiple",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="returns.project_discount_rate",
            value=0.085,
            unit="ratio",
            status="assumption",
            project_namespace=ns,
        ),
        ScenarioFieldSpec(
            path="notes.met_mast_id",
            value=None,
            unit="id",
            status="unknown",
            project_namespace=ns,
            note="No on-site measurement campaign yet",
        ),
        ScenarioFieldSpec(
            path="notes.unverified_vendor_quote",
            value="dropped",
            unit="text",
            status="rejected",
            project_namespace=ns,
            note="Rejected unverified quote",
        ),
    ]


def test_synthetic_scenario_builds_passes_strict_guard_and_writes_bundle(
    tmp_path: Path,
) -> None:
    """Intentional synthetic assumptions build draft YAML + manifest and pass strict schema_guard."""
    artifact = build_evidence_bound_scenario(
        project_namespace="synth_north_50mw",
        input_schema_version="v14-camp03-1",
        fields=_synthetic_valid_fields("synth_north_50mw"),
    )

    assert artifact.evidence_manifest["schema_guard_passed"] is True
    assert artifact.evidence_manifest["status_counts"]["measured_evidenced"] == 2
    assert artifact.unknown_paths == ["notes.met_mast_id"]
    assert artifact.rejected_paths == ["notes.unverified_vendor_quote"]
    assert "notes" not in artifact.scenario

    yaml_path, manifest_path = artifact.write_bundle(tmp_path)
    reloaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    validate_config_for_v14(reloaded, str(yaml_path), ["cashflow", "debt"])
    assert manifest_path.is_file()


def test_missing_required_fields_fails_strict_schema_guard() -> None:
    """Omitting required FX or tax fields fails closed via canonical schema_guard."""
    fields = [f for f in _synthetic_valid_fields() if f.path != "fx.start_lkr_per_usd"]
    with pytest.raises(ConfigValidationError, match="start_lkr_per_usd"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
        )


def test_contradictory_units_and_misscaled_ratio_rejected() -> None:
    """Contradictory unit declarations or percentage-point values on ratio paths fail closed."""
    fields = _synthetic_valid_fields()
    bad_unit = [
        f.model_copy(update={"unit": "USD"}) if f.path == "project.capacity_mw" else f
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bad_unit,
        )

    bad_ratio = [
        (
            f.model_copy(update={"value": 30.0})
            if f.path == "tax.corporate_tax_rate"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="outside \\[0, 1\\]"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bad_ratio,
        )


def test_mixed_namespace_and_inherited_historical_data_rejected() -> None:
    """Mixed project namespace or inherited historical project tokens fail closed."""
    fields = _synthetic_valid_fields()
    mixed = [
        (
            f.model_copy(update={"project_namespace": "other_project"})
            if f.path == "tariff.lkr_per_kwh"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="mixed project namespace"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=mixed,
        )

    contaminated = [
        (
            f.model_copy(update={"source_span": "SINOHYDRO Mannar EPC quote p.4"})
            if f.path == "project.capacity_mw"
            else f
        )
        for f in fields
    ]
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=contaminated,
        )


def test_evidenced_field_without_source_span_rejected() -> None:
    """A measured_evidenced field without source_span fails closed."""
    fields = [
        (
            f.model_copy(update={"source_span": None})
            if f.path == "project.capacity_mw"
            else f
        )
        for f in _synthetic_valid_fields()
    ]
    with pytest.raises(ScenarioBuilderError, match="requires a non-empty source_span"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
        )


def test_extra_evidence_entries_contract_and_register_validation() -> None:
    """extra_evidence_entries enforces mapping, namespace, key, token, and register rules."""
    fields = _synthetic_valid_fields()

    # Non-mapping entry raises ScenarioBuilderError (not bare TypeError).
    with pytest.raises(ScenarioBuilderError, match="must be a mapping"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
            extra_evidence_entries={"capacity_factor": "bad-entry"},  # type: ignore[dict-item]
        )

    # Mixed project_namespace inside extra_evidence_entries fails closed.
    with pytest.raises(ScenarioBuilderError, match="mixed project namespace"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
            extra_evidence_entries={
                "capacity_factor": {
                    "source": "Met mast report",
                    "as_of": "2026-12-01",
                    "tier": "measured",
                    "project_namespace": "other_project",
                }
            },
        )

    # Un-evidenced / non-canonical key fails closed.
    with pytest.raises(ScenarioBuilderError, match="not a canonical"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
            extra_evidence_entries={
                "arbitrary.unevidenced.key": {
                    "source": "Note",
                    "as_of": "2026-12-01",
                    "tier": "measured",
                }
            },
        )

    # Historical project token inside extra_evidence_entries fails closed.
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
            extra_evidence_entries={
                "capacity_factor": {
                    "source": "Mannar met mast",
                    "as_of": "2026-12-01",
                    "tier": "measured",
                }
            },
        )

    # Invalid evidence_register tier fails via validate_evidence_register.
    with pytest.raises(ScenarioBuilderError, match="invalid extra_evidence_entries"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=fields,
            extra_evidence_entries={
                "capacity_factor": {
                    "source": "Met mast report",
                    "as_of": "2026-12-01",
                    "tier": "bogus_tier",
                }
            },
        )

    # Valid canonical entry passes and is audited in evidence_manifest.
    artifact = build_evidence_bound_scenario(
        project_namespace="synth_north_50mw",
        input_schema_version="v14-camp03-1",
        fields=fields,
        extra_evidence_entries={
            "capacity_factor": {
                "source": "North 50MW met mast report",
                "as_of": "2026-12-01",
                "tier": "measured",
                "project_namespace": "synth_north_50mw",
            }
        },
    )
    assert "capacity_factor" in artifact.evidence_manifest["extra_evidence_entries"]


def test_historical_tokens_in_nested_values_and_non_mannar_namespace() -> None:
    """Historical markers inside nested list/dict values and non_mannar namespaces fail closed."""
    fields = _synthetic_valid_fields()

    nested_contaminated = [
        *fields,
        ScenarioFieldSpec(
            path="project.notes_list",
            value=["clean", {"ref": "DutchBay historical curve"}],
            unit="text_list",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=nested_contaminated,
        )

    # Substring 'mannar' in 'non_mannar_50mw' must not disable Mannar detection.
    non_mannar_fields = [
        (
            f.model_copy(
                update={
                    "project_namespace": "non_mannar_50mw",
                    "source_span": "Mannar site baseline",
                }
            )
            if f.path == "project.capacity_mw"
            else f.model_copy(update={"project_namespace": "non_mannar_50mw"})
        )
        for f in fields
    ]
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="non_mannar_50mw",
            input_schema_version="v14-camp03-1",
            fields=non_mannar_fields,
        )


def test_path_collision_empty_segment_and_namespace_traversal_rejected() -> None:
    """Path collisions, empty segments, and path-traversal namespaces fail closed."""
    fields = _synthetic_valid_fields()

    # Empty segment path rejected.
    bad_segment = [
        (
            f.model_copy(update={"path": "tax..corporate_tax_rate"})
            if f.path == "tax.corporate_tax_rate"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="invalid dotted path"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bad_segment,
        )

    # Parent path following child paths cannot overwrite existing nested dict.
    parent_collision = [
        *fields,
        ScenarioFieldSpec(
            path="tax",
            value="overwrite",
            unit="text",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="already a mapping"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=parent_collision,
        )

    # Path-traversal project_namespace rejected.
    traversal_fields = [
        f.model_copy(update={"project_namespace": "../escape"}) for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="invalid project_namespace"):
        build_evidence_bound_scenario(
            project_namespace="../escape",
            input_schema_version="v14-camp03-1",
            fields=traversal_fields,
        )

    valid_artifact = build_evidence_bound_scenario(
        project_namespace="synth_north_50mw",
        input_schema_version="v14-camp03-1",
        fields=fields,
    )
    tampered = valid_artifact.model_copy(update={"project_namespace": "../escape"})
    with pytest.raises(ScenarioBuilderError, match="invalid project_namespace"):
        tampered.write_bundle(Path("/tmp/unused_dir"))


def test_strict_bool_pct_ratio_and_stock_flow_unit_guards() -> None:
    """Reject bools, pct-as-ratio, stock/flow mismatches, and invalid list elements."""
    fields = _synthetic_valid_fields()

    # Bool rejected on ratio path.
    bool_ratio = [
        (
            f.model_copy(update={"value": True})
            if f.path == "tax.corporate_tax_rate"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="finite number"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bool_ratio,
        )

    # _pct field cannot pass with unit="ratio" and value=0.005.
    pct_as_ratio = [
        (
            f.model_copy(update={"value": 0.005, "unit": "ratio"})
            if f.path == "project.degradation_pct"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="percentage field"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=pct_as_ratio,
        )

    # Case-insensitive decimal-ratio alias (financing_terms.rates.lkr_nominal > 1.0) rejected.
    bad_alias = [
        *fields,
        ScenarioFieldSpec(
            path="financing_terms.rates.lkr_nominal",
            value=12.0,
            unit="ratio",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="outside \\[0, 1\\]"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bad_alias,
        )

    # Flow unit usd/year rejected on capital stock field capex.epc_usd.
    flow_on_stock = [
        *fields,
        ScenarioFieldSpec(
            path="capex.epc_usd",
            value=1_000_000.0,
            unit="usd/year",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=flow_on_stock,
        )

    # Bare usd rejected on flow field opex.usd_per_year.
    stock_on_flow = [
        (f.model_copy(update={"unit": "usd"}) if f.path == "opex.usd_per_year" else f)
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=stock_on_flow,
        )

    # Bool inside pct_list rejected.
    bool_in_list = [
        (
            f.model_copy(update={"value": [True, 50.0]})
            if f.path == "Financing_Terms.construction_schedule"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="finite number"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=bool_in_list,
        )

    # USD/kWh rejected on tariff.lkr_per_kwh (B2081-01).
    usd_on_lkr_tariff = [
        (
            f.model_copy(update={"unit": "USD/kWh"})
            if f.path == "tariff.lkr_per_kwh"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=usd_on_lkr_tariff,
        )

    # USD rejected on *_lkr field (e.g. tax.depreciable_capex_lkr).
    usd_on_lkr_field = [
        *fields,
        ScenarioFieldSpec(
            path="tax.depreciable_capex_lkr",
            value=1_000_000.0,
            unit="USD",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=usd_on_lkr_field,
        )


def test_evidence_register_field_bypass_path_as_of_and_case_duplicate_rejected() -> (
    None
):
    """Reject evidence_register.* fields, path/as_of historical tokens, and case-variant duplicates."""
    fields = _synthetic_valid_fields()

    # Direct evidence_register.* injection via ScenarioFieldSpec fails closed (B2081-R3-01).
    ev_bypass = [
        *fields,
        ScenarioFieldSpec(
            path="Evidence_Register.entries.capacity_factor",
            value={"source": "unvalidated", "as_of": "2026-12-01", "tier": "bogus"},
            unit="mapping",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="extra_evidence_entries"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=ev_bypass,
        )

    # Historical token in field.path fails closed (B2081-R3-02).
    token_in_path = [
        *fields,
        ScenarioFieldSpec(
            path="project.mannar_flag",
            value="none",
            unit="text",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=token_in_path,
        )

    # Historical token in field.as_of fails closed (B2081-R3-02).
    token_in_as_of = [
        (
            f.model_copy(update={"as_of": "2026-12-01 (DutchBay)"})
            if f.path == "project.capacity_mw"
            else f
        )
        for f in fields
    ]
    with pytest.raises(
        ScenarioBuilderError, match="inherits historical project marker"
    ):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=token_in_as_of,
        )

    # Case-variant duplicate path fails closed.
    case_dup = [
        *fields,
        ScenarioFieldSpec(
            path="financing_terms.debt_ratio",
            value=0.65,
            unit="ratio",
            status="assumption",
            project_namespace="synth_north_50mw",
        ),
    ]
    with pytest.raises(ScenarioBuilderError, match="duplicate field path"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=case_dup,
        )


def test_pct_to_decimal_ambiguous_scale_guard_f2081_01() -> None:
    """F-2081-01: pct_to_decimal-backed *_pct paths refuse (0, 1] with unit='pct'."""
    fields = _synthetic_valid_fields()
    ambiguous = [
        (
            f.model_copy(update={"value": 0.8})
            if f.path == "project.grid_loss_pct"
            else f
        )
        for f in fields
    ]
    with pytest.raises(ScenarioBuilderError, match="100x scale corruption"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=ambiguous,
        )

    # Values > 1.0 (e.g. 2.5%) and 0.0% are unambiguous and succeed.
    for valid_val in (0.0, 2.5):
        artifact = build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=[
                (
                    f.model_copy(update={"value": valid_val})
                    if f.path == "project.grid_loss_pct"
                    else f
                )
                for f in fields
            ],
        )
        assert artifact.scenario["project"]["grid_loss_pct"] == valid_val


def test_missing_decimal_ratio_pct_paths_f2081_02() -> None:
    """F-2081-02: taxes_indirect/constraints/guarantee_revenue *_pct enforce decimal ratios."""
    fields = _synthetic_valid_fields()
    decimal_pct_paths = (
        ("taxes_indirect.import_share_pct", 0.60),
        ("taxes_indirect.cid_pct", 0.05),
        ("taxes_indirect.pal_pct", 0.05),
        ("taxes_indirect.sscl_import_pct", 0.025),
        ("taxes_indirect.vat_capex_pct", 0.18),
        ("taxes_indirect.vat_opex_pct", 0.18),
        ("constraints.warn_balloon_pct", 0.25),
        ("constraints.refinancing.max_refinance_pct", 0.50),
        ("Financing_Terms.guarantee_revenue_pct", 0.02),
    )

    for path, val in decimal_pct_paths:
        # Passing unit="pct" fails closed.
        with pytest.raises(ScenarioBuilderError, match="contradictory unit"):
            build_evidence_bound_scenario(
                project_namespace="synth_north_50mw",
                input_schema_version="v14-camp03-1",
                fields=[
                    *fields,
                    ScenarioFieldSpec(
                        path=path,
                        value=val * 100.0,
                        unit="pct",
                        status="assumption",
                        project_namespace="synth_north_50mw",
                    ),
                ],
            )
        # Passing value > 1.0 with unit="ratio" fails closed.
        with pytest.raises(ScenarioBuilderError, match=r"outside \[0, 1\]"):
            build_evidence_bound_scenario(
                project_namespace="synth_north_50mw",
                input_schema_version="v14-camp03-1",
                fields=[
                    *fields,
                    ScenarioFieldSpec(
                        path=path,
                        value=15.0,
                        unit="ratio",
                        status="assumption",
                        project_namespace="synth_north_50mw",
                    ),
                ],
            )

    # Round-trip with all valid decimal ratios passes strict schema validation.
    valid_extra = [
        ScenarioFieldSpec(
            path=path,
            value=val,
            unit="ratio",
            status="assumption",
            project_namespace="synth_north_50mw",
        )
        for path, val in decimal_pct_paths
    ]
    artifact = build_evidence_bound_scenario(
        project_namespace="synth_north_50mw",
        input_schema_version="v14-camp03-1",
        fields=[*fields, *valid_extra],
    )
    assert artifact.scenario["taxes_indirect"]["vat_capex_pct"] == 0.18
    assert artifact.scenario["constraints"]["refinancing"]["max_refinance_pct"] == 0.50
    assert artifact.scenario["Financing_Terms"]["guarantee_revenue_pct"] == 0.02


def test_parent_case_conflict_and_dutch_bay_tokens_n2081_01_02() -> None:
    """N-2081-01/02: reject conflicting parent case spellings and dutch bay tokens."""
    fields = _synthetic_valid_fields()

    # N-2081-01: Financing_Terms.* vs financing_terms.*
    with pytest.raises(ScenarioBuilderError, match="conflicting case spelling"):
        build_evidence_bound_scenario(
            project_namespace="synth_north_50mw",
            input_schema_version="v14-camp03-1",
            fields=[
                *fields,
                ScenarioFieldSpec(
                    path="financing_terms.guarantee_revenue_pct",
                    value=0.01,
                    unit="ratio",
                    status="assumption",
                    project_namespace="synth_north_50mw",
                ),
            ],
        )

    # N-2081-02: "dutch bay" and "dutch_bay" tokens
    for token in ("Dutch Bay phase 1", "dutch_bay_ref"):
        bad_fields = [
            (
                f.model_copy(update={"as_of": token})
                if f.path == "project.capacity_mw"
                else f
            )
            for f in fields
        ]
        with pytest.raises(
            ScenarioBuilderError, match="inherits historical project marker"
        ):
            build_evidence_bound_scenario(
                project_namespace="synth_north_50mw",
                input_schema_version="v14-camp03-1",
                fields=bad_fields,
            )
