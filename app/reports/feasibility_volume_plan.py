"""Held editorial inventory, not a manuscript or source-admission decision."""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from analytics.feasibility_sections import (
    FeasibilityFinding,
    build_feasibility_report,
    load_feasibility_taxonomy,
)
from analytics.run_manifest import config_sha256

_PLAN_PATH = Path(__file__).resolve().parents[2] / "config/feasibility_volume_plan.yaml"
PartKind = Literal["volume", "annex", "register"]
Declaration = Literal[
    "missing", "invalid", "draft", "declared_complete", "declared_not_applicable"
]


class VolumePlanError(ValueError):
    """A proposed plan or declaration inventory cannot be projected safely."""


class _UniqueLoader(yaml.SafeLoader):
    """Reject ambiguous allocations rather than silently taking the last key."""


def _unique_mapping(loader: _UniqueLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise VolumePlanError("non-string or duplicate allocation key")
        result[key] = loader.construct_object(value_node)
    return result


_UniqueLoader.add_constructor("tag:yaml.org,2002:map", _unique_mapping)


class PlannedPart(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    part_id: StrictStr = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")
    kind: PartKind
    title: StrictStr = Field(min_length=1)
    sections: tuple[StrictStr, ...]


class AllocationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.rw.volume_plan.v1"]
    parts: tuple[PlannedPart, ...]
    cross_references: dict[StrictStr, tuple[StrictStr, ...]]


class SectionDisposition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    section_id: str
    declaration: Declaration
    source_locator: str | None
    cross_reference_parts: tuple[str, ...]


class PartInventory(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    part_id: str
    kind: PartKind
    title: str
    sections: tuple[SectionDisposition, ...]
    # Even a declared-complete section does not prove authored bytes or claims.
    component_status: Literal["requires_independent_content"] = (
        "requires_independent_content"
    )


class HeldVolumeInventory(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.rw.held_volume_inventory.v1"] = (
        "dutchbay.rw.held_volume_inventory.v1"
    )
    plan_sha256: str
    config_sha256: str
    taxonomy_sha256: str
    parts: tuple[PartInventory, ...]
    findings: tuple[FeasibilityFinding, ...]
    allocation_authorized: Literal[False] = False
    report_go: Literal[False] = False
    evidence_admitted: Literal[False] = False
    release_authorized: Literal[False] = False


def project_volume_inventory(
    config: Mapping[str, Any], *, plan_bytes: bytes | None = None
) -> HeldVolumeInventory:
    """Use the canonical coverage builder; carry declaration status, never narrative.

    The caller supplies an independently recovered configuration. Its digest is
    recorded, not authenticated. The proposed allocation is not authorisation,
    and nothing here qualifies the final bound PDF or an excluded section.
    """
    raw = _PLAN_PATH.read_bytes() if plan_bytes is None else plan_bytes
    loader = _UniqueLoader(raw)
    try:
        plan = AllocationPlan.model_validate(loader.get_single_data())
    finally:
        loader.dispose()
    taxonomy = load_feasibility_taxonomy()
    expected_kinds = ("volume",) * 5 + ("annex",) * 4 + ("register",) * 2
    if tuple(part.kind for part in plan.parts) != expected_kinds:
        raise VolumePlanError(
            "expected five volumes, four annexes, two registers in order"
        )
    if len({part.part_id for part in plan.parts}) != len(plan.parts):
        raise VolumePlanError("duplicate planned part identifier")
    if any(not part.title.strip() for part in plan.parts):
        raise VolumePlanError("blank part title")
    if any(not part.sections for part in plan.parts if part.kind == "volume"):
        raise VolumePlanError("volume with no assigned canonical sections")
    counts = Counter(section for part in plan.parts for section in part.sections)
    if counts != Counter(taxonomy.section_names):
        raise VolumePlanError(
            "allocation must cover every canonical section exactly once"
        )

    if set(plan.cross_references) != set(taxonomy.section_names):
        raise VolumePlanError("cross-reference inventory must cover the taxonomy")
    volume_ids = {part.part_id for part in plan.parts if part.kind == "volume"}
    primary = {
        section: part.part_id for part in plan.parts for section in part.sections
    }
    for section, targets in plan.cross_references.items():
        if (
            len(set(targets)) != len(targets)
            or not set(targets) <= volume_ids
            or primary[section] in targets
        ):
            raise VolumePlanError("duplicate, unknown or self cross-reference")

    # Canonical coverage tolerates duplicate list declarations; do not project
    # a misleading last-writer outcome in this editorial inventory.
    block = config.get("feasibility_sections")
    if block is not None and not isinstance(block, Mapping):
        raise VolumePlanError("invalid feasibility_sections declaration block")
    entries = block.get("sections") if isinstance(block, Mapping) else None
    locations: dict[str, str] = {}
    records: dict[str, Any] = {}
    if isinstance(entries, (list, tuple)):
        for index, entry in enumerate(entries):
            if not isinstance(entry, Mapping) or not isinstance(entry.get("name"), str):
                raise VolumePlanError("invalid list declaration name")
            name = entry["name"]
            if name in locations:
                raise VolumePlanError("duplicate section declaration")
            locations[name] = f"/feasibility_sections/sections/{index}"
            records[name] = entry
    elif isinstance(entries, Mapping):
        for name in entries:
            if not isinstance(name, str):
                raise VolumePlanError("invalid mapping declaration name")
            escaped = name.replace("~", "~0").replace("/", "~1")
            locations[name] = f"/feasibility_sections/sections/{escaped}"
            records[name] = entries[name]

    coverage = build_feasibility_report(config)
    declared = {section.name: section for section in coverage.sections}
    invalid = {f.section for f in coverage.findings if f.kind != "incomplete"}

    def disposition(name: str) -> SectionDisposition:
        section = declared.get(name)
        state: Declaration
        if name in invalid:
            state = "invalid"
        elif section is None:
            state = "missing"
        elif section.status == "complete":
            value = records[name].get("narrative")
            state = (
                "declared_complete"
                if isinstance(value, str) and value.strip()
                else "invalid"
            )
        elif section.is_excluded:
            value = records[name].get("na_reason")
            state = (
                "declared_not_applicable"
                if isinstance(value, str) and value.strip()
                else "invalid"
            )
        else:
            state = "draft"
        return SectionDisposition(
            section_id=name,
            declaration=state,
            source_locator=locations.get(name),
            cross_reference_parts=plan.cross_references[name],
        )

    return HeldVolumeInventory(
        plan_sha256=hashlib.sha256(raw).hexdigest(),
        config_sha256=config_sha256(config),
        taxonomy_sha256=config_sha256(taxonomy.model_dump(mode="json")),
        parts=tuple(
            PartInventory(
                part_id=part.part_id,
                kind=part.kind,
                title=part.title,
                sections=tuple(disposition(name) for name in part.sections),
            )
            for part in plan.parts
        ),
        findings=coverage.findings,
    )
