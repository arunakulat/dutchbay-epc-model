"""Load the committed deliverable requirement set for the deliverable-code register.

``config/deliverable_requirements/ann_c_v1.yaml`` declares each held ANN-C
report family's deliverables, their required native artifacts, and their links
to the 20 canonical feasibility sections. This module validates the file
strictly and turns it into the ``StandaloneRequirement`` and
``SectionRequirements`` objects that ``scripts/deliverable_code_register.py``
consumes. A declaration is not evidence: the registers and the census still
authenticate native output, and every result stays ``finance_eligible=False``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

import yaml

# scripts/ is not a package: the scripts mypy gate names modules by basename, so
# import by basename for type checking and by the package path at runtime.
if not TYPE_CHECKING and __package__:
    from scripts.deliverable_code_register import (
        _ID,
        DeliverableReference,
        SectionRequirements,
        SourceBinding,
        StandaloneRequirement,
    )
else:
    from deliverable_code_register import (
        _ID,
        DeliverableReference,
        SectionRequirements,
        SourceBinding,
        StandaloneRequirement,
    )

SCHEMA = "dutchbay.deliverable_requirement_set.v1"
DEFAULT_PATH = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "deliverable_requirements"
    / "ann_c_v1.yaml"
)


def _family_files() -> dict[str, tuple[str, ...]]:
    from app.reports import (
        ann_c_joint_emit,
        ann_c_lifecycle_emit,
        independent_entity_accounting_emit,
    )

    return {
        "ann_c_joint": tuple(ann_c_joint_emit.FILES),
        "ann_c_lifecycle": tuple(ann_c_lifecycle_emit.FILES),
        "independent_entity": tuple(independent_entity_accounting_emit.FILES),
    }


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"deliverable requirement set: {message}")


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        _require(key not in out, f"duplicate key {key!r}")
        out[key] = loader.construct_object(value_node, deep=True)
    return out


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping
)


@dataclass(frozen=True)
class RequirementSet:
    """Validated declarations; build register inputs from these, never from output."""

    registers: Mapping[str, Mapping[str, tuple[str, ...]]]
    sections: tuple[SectionRequirements, ...]

    def standalone(
        self, register_id: str, consumer: SourceBinding | None = None
    ) -> tuple[StandaloneRequirement, ...]:
        """Requirements for one register, optionally bound to a consumer pin."""
        _require(register_id in self.registers, f"unknown register {register_id!r}")
        return tuple(
            StandaloneRequirement(deliverable, artifacts, consumer)
            for deliverable, artifacts in sorted(self.registers[register_id].items())
        )


def parse_requirement_set(data: Any) -> RequirementSet:
    """Validate a parsed requirement-set mapping."""
    from analytics.feasibility_report_contract.taxonomy_identity import (
        FEASIBILITY_SECTION_IDS,
    )

    _require(isinstance(data, dict), "top level must be a mapping")
    _require(
        set(data) == {"schema", "registers", "sections"}, "unexpected top-level keys"
    )
    _require(data["schema"] == SCHEMA, "unknown schema")
    families = _family_files()
    registers_raw = data["registers"]
    _require(
        isinstance(registers_raw, dict) and bool(registers_raw), "registers required"
    )
    registers: dict[str, dict[str, tuple[str, ...]]] = {}
    seen_ids: set[str] = set()
    for rid, deliverables in registers_raw.items():
        _require(rid in families, f"unknown register family {rid!r}")
        _require(
            isinstance(deliverables, dict) and bool(deliverables),
            f"{rid}: deliverables required",
        )
        registers[rid] = {}
        covered: set[str] = set()
        for did, spec in deliverables.items():
            _require(
                type(did) is str and bool(_ID.fullmatch(did)),
                f"{rid}: invalid deliverable id {did!r}",
            )
            _require(
                did.casefold() not in seen_ids, f"duplicate deliverable id {did!r}"
            )
            seen_ids.add(did.casefold())
            _require(
                isinstance(spec, dict) and set(spec) == {"purpose", "artifacts"},
                f"{rid}/{did}: needs exactly purpose and artifacts",
            )
            _require(
                type(spec["purpose"]) is str and bool(spec["purpose"].strip()),
                f"{rid}/{did}: purpose required",
            )
            artifacts = spec["artifacts"]
            _require(
                isinstance(artifacts, list)
                and bool(artifacts)
                and all(type(a) is str for a in artifacts)
                and len(set(artifacts)) == len(artifacts),
                f"{rid}/{did}: artifacts must be a non-empty unique list",
            )
            unknown = sorted(set(artifacts) - set(families[rid]))
            _require(not unknown, f"{rid}/{did}: not native artifacts {unknown}")
            covered |= set(artifacts)
            registers[rid][did] = tuple(artifacts)
        missing = sorted(set(families[rid]) - covered)
        _require(not missing, f"{rid}: native artifacts with no deliverable {missing}")
    sections_raw = data["sections"]
    _require(isinstance(sections_raw, dict), "sections must be a mapping")
    _require(
        tuple(sections_raw) == tuple(FEASIBILITY_SECTION_IDS),
        "sections must list all 20 canonical sections in canonical order",
    )
    linked: set[tuple[str, str]] = set()
    sections = []
    for section_id, refs in sections_raw.items():
        _require(isinstance(refs, list), f"{section_id}: links must be a list")
        references = []
        for ref in refs:
            _require(
                type(ref) is str and ref.count("/") == 1,
                f"{section_id}: link must be register/deliverable",
            )
            rid, did = ref.split("/")
            _require(
                did in registers.get(rid, {}), f"{section_id}: undeclared link {ref}"
            )
            linked.add((rid, did))
            references.append(DeliverableReference(rid, did))
        sections.append(SectionRequirements(section_id, tuple(references)))
    unlinked = sorted(
        f"{rid}/{did}"
        for rid, ds in registers.items()
        for did in ds
        if (rid, did) not in linked
    )
    _require(not unlinked, f"deliverables linked to no section {unlinked}")
    return RequirementSet(registers, tuple(sections))


def load_requirement_set(path: Path = DEFAULT_PATH) -> RequirementSet:
    """Load and validate a committed requirement-set file."""
    with path.open(encoding="utf-8") as fh:
        data = yaml.load(
            fh, Loader=_UniqueKeyLoader
        )  # noqa: S506 - SafeLoader subclass
    return parse_requirement_set(data)
