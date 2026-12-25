"""Held editorial inventory, not a manuscript or source-admission decision.

A scenario names its volume plan in its ``feasibility_volume_plan`` field (#2698). One that
names none gets the plan for a single project, which holds no project's facts. Each plan
states its own structure, and its parts are checked against that statement.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from analytics.feasibility_sections import (
    FeasibilityFinding,
    build_feasibility_report,
    load_feasibility_taxonomy,
)
from analytics.run_manifest import config_sha256

_REPO_ROOT = Path(__file__).resolve().parents[2]
#: The plan of a scenario that names none: any single project, without project facts.
_PLAN_PATH = _REPO_ROOT / "config/feasibility_volume_plans/single_project.yaml"
#: Where a scenario's own plan lives, relative to the repository root.
_NAMED_PLANS_DIR = "config/feasibility_volume_plans"
#: The portfolio plan keeps the path that DBPL-02 names. Only its own scenarios name it.
_PORTFOLIO_PLAN = "config/feasibility_volume_plan.yaml"
_MAX_PLAN_BYTES: int = 16 * 1024 * 1024
_READ_CHUNK_BYTES: int = 65536  # arch01: POSIX os.read chunk buffer size
_REQUIRED_FRONT_MATTER_IDS = frozenset(
    {"preface", "executive_summary", "table_of_contents"}
)
_REQUIRED_BACK_MATTER_IDS = frozenset(
    {"index_of_charts_graphs_illustrations", "general_subject_index"}
)
_MIN_CFA_TABLE_PROSE_WORDS: int = 200  # arch01: DBPL-02 edit-01 minimum CFA prose words
_MAX_CAPTION_FONT_SIZE_PT: int = 11  # arch01: ADB HSU caption ceiling (pt)
_INSTITUTIONAL_CONTROL_FIELDS: tuple[str, ...] = (
    "Document Name",
    "Scenario",
    "Checked / Reviewed / Approved",
    "Assembly ID",
)

PresentationProfile = Literal["diagnostic_forensic", "institutional_clean"]
HoldDisclosurePlacement = Literal[
    "per_section_banner", "recommendation_final_paragraph"
]
PartKind = Literal["volume", "annex", "register"]
EntityScope = Literal[
    "single_project",
    "consolidated_farm",
    "dedicated_entity_and_representative_spv",
    "portfolio_shared",
]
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


def _read_plan_bytes(path: Path) -> bytes:
    """Read a regular non-symlink plan file once via a bounded single fd."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise VolumePlanError("volume plan must be a regular file")
        if info.st_size > _MAX_PLAN_BYTES:
            raise VolumePlanError("volume plan exceeds byte limit")
        buf = bytearray()
        while len(buf) <= _MAX_PLAN_BYTES:
            chunk = os.read(fd, min(_READ_CHUNK_BYTES, _MAX_PLAN_BYTES + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
        if len(buf) > _MAX_PLAN_BYTES:
            raise VolumePlanError("volume plan exceeds byte limit")
        return bytes(buf)
    except OSError as exc:
        raise VolumePlanError(
            f"cannot read regular non-symlink volume plan: {path}"
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


class EditorialStandards(BaseModel):
    """Config-first editorial, length, typography, and SPV basis standards."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    volume_min_word_count: StrictInt
    executive_summary_min_word_count: StrictInt
    presentation_profile: PresentationProfile
    no_codebase_exposure: StrictBool
    table_first_cfa_analysis_min_words: StrictInt
    hold_disclosure_placement: HoldDisclosurePlacement
    executive_summary_control_box_fields: tuple[StrictStr, ...]
    author_register: StrictStr = Field(min_length=1)
    typography_and_layout_standard: StrictStr = Field(min_length=1)
    spv_lease_basis: StrictStr = Field(min_length=1)


class MatterPart(BaseModel):
    """Front-matter or back-matter deliverable specification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    part_id: StrictStr = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")
    title: StrictStr = Field(min_length=1)
    min_word_count: StrictInt | None = None


class IllustrationSpec(BaseModel):
    """Required conceptual illustration bound to one target volume."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    illustration_id: StrictStr = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")
    title: StrictStr = Field(min_length=1)
    target_volume: StrictStr = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")


class VisualStandards(BaseModel):
    """Uniform sizing, captioning, indexing, and required illustration contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    uniform_illustration_style_required: StrictBool
    uniform_illustration_width_mm: StrictInt
    uniform_illustration_height_mm: StrictInt
    single_panel_per_figure_required: StrictBool
    caption_font_size_pt: StrictInt
    captions_required: StrictBool
    separate_visual_index_part_id: StrictStr = Field(min_length=1)
    required_conceptual_illustrations: tuple[IllustrationSpec, ...]


class PlannedPart(BaseModel):
    """One ordered volume, annex, or register slot in the editorial plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    part_id: StrictStr = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")
    kind: PartKind
    title: StrictStr = Field(min_length=1)
    entity_scope: EntityScope
    min_word_count: StrictInt | None = None
    sections: tuple[StrictStr, ...]


class PlanStructure(BaseModel):
    """How many parts of each kind the plan has, and the scope of its volumes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    volumes: dict[EntityScope, StrictInt] = Field(min_length=1)
    annexes: StrictInt = Field(ge=0)
    registers: StrictInt = Field(ge=0)

    @property
    def counts(self) -> tuple[int, int, int]:
        """Volumes, annexes and registers."""
        return sum(self.volumes.values()), self.annexes, self.registers


class AllocationPlan(BaseModel):
    """Schema-v3 editorial plan with its structure, front/back matter and visual rules."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.rw.volume_plan.v3"]
    structure: PlanStructure
    editorial_standards: EditorialStandards
    front_matter: tuple[MatterPart, ...]
    back_matter: tuple[MatterPart, ...]
    visual_standards: VisualStandards
    parts: tuple[PlannedPart, ...]
    cross_references: dict[StrictStr, tuple[StrictStr, ...]]


class SectionDisposition(BaseModel):
    """Declaration status for one canonical taxonomy section."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    section_id: str
    declaration: Declaration
    source_locator: str | None
    cross_reference_parts: tuple[str, ...]


class PartInventory(BaseModel):
    """Projected inventory entry for one planned volume, annex, or register."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    part_id: str
    kind: PartKind
    title: str
    entity_scope: EntityScope
    min_word_count: int | None
    sections: tuple[SectionDisposition, ...]
    # Even a declared-complete section does not prove authored bytes or claims.
    component_status: Literal["requires_independent_content"] = (
        "requires_independent_content"
    )


class HeldVolumeInventory(BaseModel):
    """Fail-closed editorial projection without admission or release authority."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: Literal["dutchbay.rw.held_volume_inventory.v2"] = (
        "dutchbay.rw.held_volume_inventory.v2"
    )
    plan_sha256: str
    config_sha256: str
    taxonomy_sha256: str
    editorial_standards: EditorialStandards
    front_matter: tuple[MatterPart, ...]
    back_matter: tuple[MatterPart, ...]
    visual_standards: VisualStandards
    parts: tuple[PartInventory, ...]
    findings: tuple[FeasibilityFinding, ...]
    allocation_authorized: Literal[False] = False
    report_go: Literal[False] = False
    evidence_admitted: Literal[False] = False
    release_authorized: Literal[False] = False


def _validate_editorial_and_matter(plan: AllocationPlan) -> None:
    ed = plan.editorial_standards
    if ed.volume_min_word_count <= 0 or ed.executive_summary_min_word_count <= 0:
        raise VolumePlanError("editorial minimum word counts must be positive")
    if ed.table_first_cfa_analysis_min_words < _MIN_CFA_TABLE_PROSE_WORDS:
        raise VolumePlanError(
            "table_first_cfa_analysis_min_words must be at least "
            f"{_MIN_CFA_TABLE_PROSE_WORDS}"
        )
    if ed.presentation_profile == "institutional_clean":
        if ed.no_codebase_exposure is not True:
            raise VolumePlanError(
                "institutional_clean requires no_codebase_exposure=True"
            )
        if ed.hold_disclosure_placement != "recommendation_final_paragraph":
            raise VolumePlanError(
                "institutional_clean requires hold_disclosure_placement="
                "'recommendation_final_paragraph'"
            )
        if ed.executive_summary_control_box_fields != _INSTITUTIONAL_CONTROL_FIELDS:
            raise VolumePlanError(
                "institutional_clean executive_summary_control_box_fields must match "
                f"{_INSTITUTIONAL_CONTROL_FIELDS!r}"
            )
    if not (
        ed.author_register.strip()
        and ed.typography_and_layout_standard.strip()
        and ed.spv_lease_basis.strip()
    ):
        raise VolumePlanError("editorial standard prose fields must be non-blank")

    front_ids = [part.part_id for part in plan.front_matter]
    if len(set(front_ids)) != len(front_ids):
        raise VolumePlanError("duplicate front-matter part identifier")
    if any(not part.title.strip() for part in plan.front_matter):
        raise VolumePlanError("blank front-matter title")
    if not _REQUIRED_FRONT_MATTER_IDS <= set(front_ids):
        raise VolumePlanError("missing required front-matter parts")
    exec_summary = next(
        part for part in plan.front_matter if part.part_id == "executive_summary"
    )
    if (
        exec_summary.min_word_count is None
        or exec_summary.min_word_count < ed.executive_summary_min_word_count
    ):
        raise VolumePlanError("executive_summary min_word_count below editorial floor")

    back_ids = [part.part_id for part in plan.back_matter]
    if len(set(back_ids)) != len(back_ids):
        raise VolumePlanError("duplicate back-matter part identifier")
    if any(not part.title.strip() for part in plan.back_matter):
        raise VolumePlanError("blank back-matter title")
    if not _REQUIRED_BACK_MATTER_IDS <= set(back_ids):
        raise VolumePlanError("missing required back-matter parts")


def _validate_visual_standards(plan: AllocationPlan, *, volume_ids: set[str]) -> None:
    vis = plan.visual_standards
    if vis.uniform_illustration_style_required is not True:
        raise VolumePlanError("uniform illustration style is required")
    if vis.captions_required is not True:
        raise VolumePlanError("illustration captions are required")
    if vis.single_panel_per_figure_required is not True:
        raise VolumePlanError("single_panel_per_figure_required must be True")
    if not 0 < vis.caption_font_size_pt <= _MAX_CAPTION_FONT_SIZE_PT:
        raise VolumePlanError(
            f"caption_font_size_pt must lie in (0, {_MAX_CAPTION_FONT_SIZE_PT}]"
        )
    if (
        vis.uniform_illustration_width_mm <= 0
        or vis.uniform_illustration_height_mm <= 0
    ):
        raise VolumePlanError("uniform illustration dimensions must be positive")
    back_ids = {part.part_id for part in plan.back_matter}
    if vis.separate_visual_index_part_id not in back_ids:
        raise VolumePlanError("separate visual index part must exist in back_matter")
    if not vis.required_conceptual_illustrations:
        raise VolumePlanError("at least one required conceptual illustration needed")
    ill_ids = [spec.illustration_id for spec in vis.required_conceptual_illustrations]
    if len(set(ill_ids)) != len(ill_ids):
        raise VolumePlanError("duplicate required illustration identifier")
    for spec in vis.required_conceptual_illustrations:
        if not spec.title.strip():
            raise VolumePlanError("blank illustration title")
        if spec.target_volume not in volume_ids:
            raise VolumePlanError("illustration target_volume must be a planned volume")


def _named_plan_path(config: Mapping[str, Any]) -> Path:
    """The plan file that the scenario names, or the one for any single project."""
    named = config.get("feasibility_volume_plan")
    if named is None:
        return _PLAN_PATH
    if not isinstance(named, str) or (
        named != _PORTFOLIO_PLAN
        and named != f"{_NAMED_PLANS_DIR}/{PurePosixPath(named).name}"
    ):
        raise VolumePlanError(
            f"feasibility_volume_plan must name {_PORTFOLIO_PLAN} or a file in "
            f"{_NAMED_PLANS_DIR}, got {named!r}"
        )
    return _REPO_ROOT / named


def _parse_plan(raw: bytes) -> AllocationPlan:
    loader = _UniqueLoader(raw)
    try:
        return AllocationPlan.model_validate(loader.get_single_data())
    finally:
        loader.dispose()


def committed_plan_counts(plan_sha256: str) -> tuple[int, int, int] | None:
    """Volumes, annexes and registers of the committed plan with this digest, if any."""
    named = sorted((_REPO_ROOT / _NAMED_PLANS_DIR).glob("*.yaml"))
    for path in (_REPO_ROOT / _PORTFOLIO_PLAN, *named):
        raw = _read_plan_bytes(path)
        if hashlib.sha256(raw).hexdigest() == plan_sha256:
            return _parse_plan(raw).structure.counts
    return None


def project_volume_inventory(
    config: Mapping[str, Any], *, plan_bytes: bytes | None = None
) -> HeldVolumeInventory:
    """Use the canonical coverage builder; carry declaration status, never narrative.

    The caller supplies an independently recovered configuration. Its digest is
    recorded, not authenticated. The plan is the one that the configuration names in
    ``feasibility_volume_plan``, unless ``plan_bytes`` is given. The proposed allocation is not authorisation,
    and nothing here qualifies the final bound PDF or an excluded section.
    """
    if plan_bytes is None:
        raw = _read_plan_bytes(_named_plan_path(config))
    else:
        if len(plan_bytes) > _MAX_PLAN_BYTES:
            raise VolumePlanError("volume plan exceeds byte limit")
        raw = plan_bytes
    plan = _parse_plan(raw)
    _validate_editorial_and_matter(plan)
    taxonomy = load_feasibility_taxonomy()
    if any(count < 1 for count in plan.structure.volumes.values()):
        raise VolumePlanError("structure must give each volume scope at least one")
    if "portfolio_shared" in plan.structure.volumes:
        raise VolumePlanError("a volume cannot be portfolio_shared")
    n_volumes, n_annexes, n_registers = plan.structure.counts
    expected_kinds = (
        ("volume",) * n_volumes + ("annex",) * n_annexes + ("register",) * n_registers
    )
    if tuple(part.kind for part in plan.parts) != expected_kinds:
        raise VolumePlanError(
            f"the plan's structure states {n_volumes} volumes, {n_annexes} annexes and "
            f"{n_registers} registers, in that order; its parts differ"
        )
    if len({part.part_id for part in plan.parts}) != len(plan.parts):
        raise VolumePlanError("duplicate planned part identifier")
    if any(not part.title.strip() for part in plan.parts):
        raise VolumePlanError("blank part title")
    volumes = [part for part in plan.parts if part.kind == "volume"]
    if any(not part.sections for part in volumes):
        raise VolumePlanError("volume with no assigned canonical sections")
    if any(
        part.min_word_count is None
        or part.min_word_count < plan.editorial_standards.volume_min_word_count
        for part in volumes
    ):
        raise VolumePlanError("volume min_word_count below editorial floor")
    if Counter(part.entity_scope for part in volumes) != Counter(
        plan.structure.volumes
    ):
        raise VolumePlanError(
            "the scopes of the volumes differ from the plan's structure: "
            f"{dict(plan.structure.volumes)}"
        )
    for part in plan.parts:
        if part.kind != "volume" and (
            part.entity_scope != "portfolio_shared" or part.min_word_count is not None
        ):
            raise VolumePlanError(
                "annexes and registers must be portfolio_shared with null min_word_count"
            )
    volume_ids = {part.part_id for part in volumes}
    _validate_visual_standards(plan, volume_ids=volume_ids)

    counts = Counter(section for part in plan.parts for section in part.sections)
    if counts != Counter(taxonomy.section_names):
        raise VolumePlanError(
            "allocation must cover every canonical section exactly once"
        )

    if set(plan.cross_references) != set(taxonomy.section_names):
        raise VolumePlanError("cross-reference inventory must cover the taxonomy")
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
        editorial_standards=plan.editorial_standards,
        front_matter=plan.front_matter,
        back_matter=plan.back_matter,
        visual_standards=plan.visual_standards,
        parts=tuple(
            PartInventory(
                part_id=part.part_id,
                kind=part.kind,
                title=part.title,
                entity_scope=part.entity_scope,
                min_word_count=part.min_word_count,
                sections=tuple(disposition(name) for name in part.sections),
            )
            for part in plan.parts
        ),
        findings=coverage.findings,
    )
