"""No project input or fabricated report evidence is used in these fixtures."""

from __future__ import annotations

import hashlib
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


def test_canonical_inventory_no_inputs() -> None:
    out = inventory.project_volume_inventory({})
    assert tuple(part.part_id for part in out.parts) == (
        "V1",
        "V2",
        "V3",
        "V4",
        "V5",
        "ANN-A",
        "ANN-B",
        "ANN-C",
        "ANN-C-SYN",
        "REG",
        "ESG",
    )
    taxonomy = load_feasibility_taxonomy()
    assert set(_rows(out)) == set(taxonomy.section_names)
    primary = {
        row.section_id: part.part_id for part in out.parts for row in part.sections
    }
    assert primary["project_description_and_structure"] == "V1"
    assert primary["resource_and_energy_yield"] == "V2"
    assert primary["decision_checklist_conditions_precedent"] == "V4"
    assert _rows(out)["executive_investment_thesis"].cross_reference_parts == (
        "V2",
        "V3",
        "V4",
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
    else:
        parts[1]["sections"].pop()
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())


@pytest.mark.parametrize("bad", [b"schema_id: one\nschema_id: two", b"5: value"])
def test_duplicate_or_nonstring_yaml_keys(bad: bytes) -> None:
    with pytest.raises(inventory.VolumePlanError):
        inventory.project_volume_inventory({}, plan_bytes=bad)


def test_schema_validation() -> None:
    plan = _plan()
    plan["parts"][0]["part_id"] = "../bad"
    with pytest.raises(ValidationError):
        inventory.project_volume_inventory({}, plan_bytes=yaml.safe_dump(plan).encode())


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
