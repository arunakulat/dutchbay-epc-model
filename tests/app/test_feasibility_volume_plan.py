"""Tests for the schema-v2 five-volume feasibility report plan (#924 / RW2-09).

No project input or fabricated report evidence is used in these fixtures.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from analytics.feasibility_sections import (
    FeasibilitySectionsError,
    load_feasibility_taxonomy,
)
from analytics.run_manifest import config_sha256
from app.reports import feasibility_volume_plan as inventory


def _rows(
    out: inventory.HeldVolumeInventory,
) -> dict[str, inventory.SectionDisposition]:
    return {row.section_id: row for part in out.parts for row in part.sections}


def _plan() -> dict[str, Any]:
    data = yaml.safe_load(inventory._PLAN_PATH.read_bytes())
    assert isinstance(data, dict)
    return data


def test_canonical_inventory_v2_no_inputs() -> None:
    out = inventory.project_volume_inventory({})
    assert out.schema_id == "dutchbay.rw.held_volume_inventory.v2"
    assert tuple(part.part_id for part in out.parts) == (
        "V1",
        "V2",
        "V3",
        "V4",
        "V5",
        "ANN-A",
        "ANN-B",
        "ANN-D",
        "ANN-E",
        "REG",
        "ESG",
    )
    by_id = {part.part_id: part for part in out.parts}
    for vid in ("V1", "V3", "V4", "V5"):
        assert by_id[vid].entity_scope == "consolidated_farm"
        assert by_id[vid].min_word_count == 2500
    assert by_id["V2"].entity_scope == "dedicated_entity_and_representative_spv"
    assert by_id["V2"].min_word_count == 2500
    assert "Lot 5B" not in by_id["V2"].title
    assert "Blue Whale" in by_id["V2"].title
    for pid in ("ANN-A", "ANN-B", "ANN-D", "ANN-E", "REG", "ESG"):
        assert by_id[pid].entity_scope == "portfolio_shared"
        assert by_id[pid].min_word_count is None
        assert "ANN-C" not in pid and "ANN-C" not in by_id[pid].title

    taxonomy = load_feasibility_taxonomy()
    assert set(_rows(out)) == set(taxonomy.section_names)
    primary = {
        row.section_id: part.part_id for part in out.parts for row in part.sections
    }
    assert primary["project_description_and_structure"] == "V1"
    assert primary["site_land_permits_legal_status"] == "V2"
    assert primary["optimization_alternatives_analysis"] == "V2"
    assert primary["resource_and_energy_yield"] == "V3"
    assert primary["financing_plan_debt_sizing"] == "V4"
    assert primary["decision_checklist_conditions_precedent"] == "V5"
    assert primary["environmental_social_summary"] == "V5"
    assert primary["climate_resilience_assessment"] == "V5"
    assert primary["appendices_provenance_audit_trail"] == "ANN-B"
    assert _rows(out)["executive_investment_thesis"].cross_reference_parts == (
        "V2",
        "V3",
        "V4",
        "V5",
    )
    assert _rows(out)["site_land_permits_legal_status"].cross_reference_parts == (
        "V1",
        "V3",
        "V5",
    )
    assert sum(len(part.sections) for part in out.parts) == len(taxonomy.sections)
    assert all(
        row.declaration == "missing" and row.source_locator is None
        for row in _rows(out).values()
    )
    assert all(
        part.component_status == "requires_independent_content" for part in out.parts
    )

    assert out.editorial_standards.volume_min_word_count == 2500
    assert out.editorial_standards.executive_summary_min_word_count == 1500
    assert out.editorial_standards.presentation_profile == "institutional_clean"
    assert out.editorial_standards.no_codebase_exposure is True
    assert out.editorial_standards.table_first_cfa_analysis_min_words == 200
    assert (
        out.editorial_standards.hold_disclosure_placement
        == "recommendation_final_paragraph"
    )
    assert out.editorial_standards.executive_summary_control_box_fields == (
        "Document Name",
        "Scenario",
        "Checked / Reviewed / Approved",
        "Assembly ID",
    )
    assert "CFA" in out.editorial_standards.author_register
    assert "Oxbridge" in out.editorial_standards.author_register
    assert "Economist" in out.editorial_standards.author_register
    assert "New Yorker" in out.editorial_standards.author_register
    assert "Wall Street Journal" in out.editorial_standards.author_register
    assert "DBPL-02" in out.editorial_standards.author_register
    assert "ADB" in out.editorial_standards.author_register
    assert "ADB" in out.editorial_standards.typography_and_layout_standard
    assert (
        "Information Graphics" in out.editorial_standards.typography_and_layout_standard
    )
    assert "Dona M. Wong" in out.editorial_standards.typography_and_layout_standard
    assert "2032-04-01" in out.editorial_standards.spv_lease_basis
    assert "LKR 334,340/yr" in out.editorial_standards.spv_lease_basis
    assert "LKR 321,229/yr" in out.editorial_standards.spv_lease_basis
    assert "334.34" in out.editorial_standards.spv_lease_basis
    assert "USD 1,000/yr" in out.editorial_standards.spv_lease_basis
    assert "0.0%" in out.editorial_standards.spv_lease_basis
    assert "optimized_residual_sweep" in out.editorial_standards.spv_lease_basis
    assert "253.0 m" in out.editorial_standards.spv_lease_basis
    assert "active in Dolphin 3" in out.editorial_standards.spv_lease_basis
    assert "config/spv/land_ownership_lease_waterfall.yaml" in (
        out.editorial_standards.spv_lease_basis
    )
    assert tuple(p.part_id for p in out.front_matter) == (
        "preface",
        "executive_summary",
        "table_of_contents",
    )
    assert out.front_matter[1].min_word_count == 1500
    assert tuple(p.part_id for p in out.back_matter) == (
        "index_of_charts_graphs_illustrations",
        "general_subject_index",
    )
    assert out.visual_standards.uniform_illustration_style_required is True
    assert out.visual_standards.uniform_illustration_width_mm == 170
    assert out.visual_standards.uniform_illustration_height_mm == 95
    assert out.visual_standards.single_panel_per_figure_required is True
    assert out.visual_standards.caption_font_size_pt == 9
    assert out.visual_standards.captions_required is True
    assert (
        out.visual_standards.separate_visual_index_part_id
        == "index_of_charts_graphs_illustrations"
    )
    assert {
        spec.illustration_id: spec.target_volume
        for spec in out.visual_standards.required_conceptual_illustrations
    } == {
        "spv_22yr_land_lease_waterfall": "V2",
        "pywake_wake_effect_and_hub_height": "V3",
        "met_mast_transfiguration": "V3",
        "bess_dispatch_and_curtailment": "V3",
        "debt_sizing_and_dscr_sculpting": "V4",
        "kalpitiya_14pad_roads_eia_jetty_map": "V3",
        "kalpitiya_wariyapola_220kv_corridor_map": "V3",
        "kalpitiya_14pad_pywake_150m_deficit_ti_map": "V3",
        "kalpitiya_14pad_shadow_flicker_noise_map": "V5",
    }

    assert (
        out.plan_sha256 == hashlib.sha256(inventory._PLAN_PATH.read_bytes()).hexdigest()
    )
    assert out.config_sha256 == config_sha256({})
    assert out.taxonomy_sha256 == config_sha256(taxonomy.model_dump(mode="json"))
    assert (
        out.evidence_admitted
        is out.report_go
        is out.allocation_authorized
        is out.release_authorized
        is False
    )


@pytest.mark.parametrize("as_list", [False, True])
def test_dispositions_never_copy_claims(as_list: bool) -> None:
    names = load_feasibility_taxonomy().section_names
    values: list[dict[str, Any]] = [
        {"status": "complete", "narrative": "fictional author claim"},
        {"status": "draft"},
        {"status": "not_applicable", "na_reason": "fictional exclusion"},
        {"status": "not_applicable"},
        {"status": "complete"},
        {"status": "invalid"},
        {"status": "complete", "narrative": 0},
        {"status": "not_applicable", "na_reason": False},
        {},
    ]
    records: Any = (
        [dict(v, name=n) for n, v in zip(names[: len(values)], values, strict=True)]
        if as_list
        else dict(zip(names[: len(values)], values, strict=True))
    )
    config = {"feasibility_sections": {"sections": records}}
    out = inventory.project_volume_inventory(config)
    rows = _rows(out)
    assert [rows[name].declaration for name in names[:9]] == [
        "declared_complete",
        "draft",
        "declared_not_applicable",
        "invalid",
        "invalid",
        "invalid",
        "invalid",
        "invalid",
        "invalid",
    ]
    assert rows[names[0]].source_locator == (
        "/feasibility_sections/sections/0"
        if as_list
        else f"/feasibility_sections/sections/{names[0]}"
    )
    assert rows[names[-1]].source_locator is None
    assert out.config_sha256 == config_sha256(config)
    assert "fictional author claim" not in out.model_dump_json()
    assert "fictional exclusion" not in out.model_dump_json()
    assert any(f.kind == "unknown_status" for f in out.findings)


@pytest.mark.parametrize(
    "fault",
    [
        "omit_part",
        "repeat_id",
        "blank_title",
        "empty_volume",
        "repeat_section",
        "unknown_section",
        "omit_section",
        "wrong_scope_count",
        "volume_below_floor",
        "volume_null_word_count",
        "annex_wrong_scope",
        "annex_word_count_set",
    ],
)
def test_invalid_partition(fault: str) -> None:
    plan = _plan()
    parts = plan["parts"]
    if fault == "omit_part":
        parts.pop()
    elif fault == "repeat_id":
        parts[1]["part_id"] = parts[0]["part_id"]
    elif fault == "blank_title":
        parts[0]["title"] = " "
    elif fault == "empty_volume":
        parts[0]["sections"] = []
    elif fault == "repeat_section":
        parts[1]["sections"].append(parts[0]["sections"][0])
    elif fault == "unknown_section":
        parts[1]["sections"][0] = "unknown"
    elif fault == "omit_section":
        parts[1]["sections"].pop()
    elif fault == "wrong_scope_count":
        parts[1]["entity_scope"] = "consolidated_farm"
    elif fault == "volume_below_floor":
        parts[0]["min_word_count"] = 2499
    elif fault == "volume_null_word_count":
        parts[0]["min_word_count"] = None
    elif fault == "annex_wrong_scope":
        parts[5]["entity_scope"] = "consolidated_farm"
    else:
        parts[5]["min_word_count"] = 100
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())


@pytest.mark.parametrize(
    "fault",
    [
        "vol_floor_zero",
        "exec_floor_zero",
        "blank_prose",
        "dup_front",
        "blank_front_title",
        "missing_front",
        "exec_below_floor",
        "exec_null_words",
        "dup_back",
        "blank_back_title",
        "missing_back",
        "uniform_style_false",
        "captions_false",
        "width_zero",
        "height_zero",
        "bad_index_ref",
        "empty_illustrations",
        "dup_illustration_id",
        "blank_illustration_title",
        "invalid_target_volume",
        "cfa_words_below_200",
        "clean_exposure_false",
        "clean_wrong_hold_placement",
        "clean_wrong_control_fields",
        "single_panel_false",
        "caption_pt_zero",
        "caption_pt_too_large",
    ],
)
def test_invalid_editorial_matter_and_visual_standards(fault: str) -> None:
    plan = _plan()
    if fault == "vol_floor_zero":
        plan["editorial_standards"]["volume_min_word_count"] = 0
    elif fault == "exec_floor_zero":
        plan["editorial_standards"]["executive_summary_min_word_count"] = 0
    elif fault == "blank_prose":
        plan["editorial_standards"]["author_register"] = "   "
    elif fault == "dup_front":
        plan["front_matter"].append(dict(plan["front_matter"][0]))
    elif fault == "blank_front_title":
        plan["front_matter"][0]["title"] = " "
    elif fault == "missing_front":
        plan["front_matter"] = [
            p for p in plan["front_matter"] if p["part_id"] != "preface"
        ]
    elif fault == "exec_below_floor":
        plan["front_matter"][1]["min_word_count"] = 1499
    elif fault == "exec_null_words":
        plan["front_matter"][1]["min_word_count"] = None
    elif fault == "dup_back":
        plan["back_matter"].append(dict(plan["back_matter"][0]))
    elif fault == "blank_back_title":
        plan["back_matter"][0]["title"] = " "
    elif fault == "missing_back":
        plan["back_matter"] = [
            p for p in plan["back_matter"] if p["part_id"] != "general_subject_index"
        ]
    elif fault == "uniform_style_false":
        plan["visual_standards"]["uniform_illustration_style_required"] = False
    elif fault == "captions_false":
        plan["visual_standards"]["captions_required"] = False
    elif fault == "width_zero":
        plan["visual_standards"]["uniform_illustration_width_mm"] = 0
    elif fault == "height_zero":
        plan["visual_standards"]["uniform_illustration_height_mm"] = 0
    elif fault == "bad_index_ref":
        plan["visual_standards"]["separate_visual_index_part_id"] = "nonexistent"
    elif fault == "empty_illustrations":
        plan["visual_standards"]["required_conceptual_illustrations"] = []
    elif fault == "dup_illustration_id":
        plan["visual_standards"]["required_conceptual_illustrations"].append(
            dict(plan["visual_standards"]["required_conceptual_illustrations"][0])
        )
    elif fault == "blank_illustration_title":
        plan["visual_standards"]["required_conceptual_illustrations"][0]["title"] = " "
    elif fault == "cfa_words_below_200":
        plan["editorial_standards"]["table_first_cfa_analysis_min_words"] = 199
    elif fault == "clean_exposure_false":
        plan["editorial_standards"]["no_codebase_exposure"] = False
    elif fault == "clean_wrong_hold_placement":
        plan["editorial_standards"]["hold_disclosure_placement"] = "per_section_banner"
    elif fault == "clean_wrong_control_fields":
        plan["editorial_standards"]["executive_summary_control_box_fields"] = ["Only"]
    elif fault == "single_panel_false":
        plan["visual_standards"]["single_panel_per_figure_required"] = False
    elif fault == "caption_pt_zero":
        plan["visual_standards"]["caption_font_size_pt"] = 0
    elif fault == "caption_pt_too_large":
        plan["visual_standards"]["caption_font_size_pt"] = 12
    else:
        plan["visual_standards"]["required_conceptual_illustrations"][0][
            "target_volume"
        ] = "ANN-A"
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())


@pytest.mark.parametrize("bad", [b"schema_id: one\nschema_id: two", b"5: value"])
def test_duplicate_or_nonstring_yaml_keys(bad: bytes) -> None:
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=bad)


@pytest.mark.parametrize(
    "mutator",
    [
        "bad_part_id",
        "bool_word_count",
        "bool_width_mm",
        "bool_height_mm",
        "int_uniform_style",
        "extra_field",
        "old_schema_v1",
    ],
)
def test_schema_validation(mutator: str) -> None:
    plan = _plan()
    if mutator == "bad_part_id":
        plan["parts"][0]["part_id"] = "../bad"
    elif mutator == "bool_word_count":
        plan["parts"][0]["min_word_count"] = True
    elif mutator == "bool_width_mm":
        plan["visual_standards"]["uniform_illustration_width_mm"] = True
    elif mutator == "bool_height_mm":
        plan["visual_standards"]["uniform_illustration_height_mm"] = False
    elif mutator == "int_uniform_style":
        plan["visual_standards"]["uniform_illustration_style_required"] = 1
    elif mutator == "extra_field":
        plan["unexpected"] = "nope"
    else:
        plan["schema_id"] = "dutchbay.rw.volume_plan.v1"
    with pytest.raises(ValidationError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())


def test_bounded_regular_file_custody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo_path = tmp_path / "plan.fifo"
    os.mkfifo(fifo_path)
    with pytest.raises(inventory.VolumePlanError, match="regular file"):
        inventory._read_plan_bytes(fifo_path)

    sym_path = tmp_path / "plan_link.yaml"
    sym_path.symlink_to(inventory._PLAN_PATH)
    with pytest.raises(inventory.VolumePlanError, match="non-symlink"):
        inventory._read_plan_bytes(sym_path)

    big_file = tmp_path / "big.yaml"
    big_file.write_bytes(b"a" * 32)
    with monkeypatch.context() as mp:
        mp.setattr(inventory, "_MAX_PLAN_BYTES", 16)
        with pytest.raises(inventory.VolumePlanError, match="byte limit"):
            inventory._read_plan_bytes(big_file)
        with pytest.raises(inventory.VolumePlanError, match="byte limit"):
            inventory.project_volume_inventory({}, plan_bytes=b"a" * 17)


@pytest.mark.parametrize(
    "block",
    [
        "bad",
        {"sections": [{"name": "x"}, {"name": "x"}]},
        {"sections": [17]},
        {"sections": {7: {}}},
    ],
)
def test_bad_declaration_shape(block: Any) -> None:
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({"feasibility_sections": block})


def test_canonical_malformed_sections_container() -> None:
    with pytest.raises(FeasibilitySectionsError):
        inventory.project_volume_inventory({"feasibility_sections": {"sections": 99}})


def test_unknown_declaration_remains_finding() -> None:
    out = inventory.project_volume_inventory(
        {
            "feasibility_sections": {
                "sections": {
                    "not_a_canonical_section": {
                        "status": "complete",
                        "narrative": "not admitted",
                    }
                }
            }
        }
    )
    assert all(row.declaration == "missing" for row in _rows(out).values())
    assert any(f.kind == "unknown_section" for f in out.findings)


@pytest.mark.parametrize("fault", ["omit", "repeat", "self", "unknown"])
def test_invalid_cross_reference(fault: str) -> None:
    plan = _plan()
    refs = plan["cross_references"]
    key = "executive_investment_thesis"
    if fault == "omit":
        refs.pop(key)
    elif fault == "repeat":
        refs[key].append(refs[key][0])
    elif fault == "self":
        refs[key].append("V1")
    else:
        refs[key].append("ANN-A")
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())
