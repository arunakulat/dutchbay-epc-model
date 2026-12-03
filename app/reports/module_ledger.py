"""Config-first module role registry and execution ledger contracts (W1-1).

Pure contract and configuration loader surface (``CCCDIR`` / ``CESSPIT`` / ``CASPER``):

* Defines canonical pipeline stages (:class:`PipelineStage`), execution dispositions
  (:class:`ModuleExecutionStatus`), optional extra modes (:class:`OptionalExtraMode`),
  and workbook representation modes (:class:`ExcelRepresentationKind`).
* Loads and strictly validates ``config/module_roles.yaml`` via
  :func:`load_module_role_registry` (``extra="forbid"``, no silent defaults, duplicate
  YAML mapping keys rejected).
* Captures per-module runtime execution records in :class:`ModuleExecutionRecord` and
  validates ledger uniqueness, registry membership/metadata agreement, and status summary
  counts via :func:`build_module_execution_ledger`.

Architectural boundary: imports only standard library, ``pyyaml``, and ``pydantic`` —
never ``finance`` or ``analytics``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal, Optional

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    PrivateAttr,
    StrictInt,
    StringConstraints,
    model_validator,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODULE_ROLES_PATH = _REPO_ROOT / "config" / "module_roles.yaml"

#: Declared runtime optional-dependency extras in ``pyproject.toml``.
KNOWN_OPTIONAL_EXTRAS: frozenset[str] = frozenset(
    {
        "wind",
        "solar",
        "grid",
        "gis",
        "micrositing",
        "pareto",
        "report",
        "api",
        "jobs",
        "ingestion",
        "dashboard",
        "feasibility",
    }
)

ModulePath = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$",
    ),
]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RoleDescription = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=12)
]
FrozenIntMapping = Annotated[
    Mapping[str, StrictInt],
    PlainSerializer(lambda value: dict(value), return_type=dict[str, int]),
]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]
FrozenStageCounts = Annotated[
    Mapping[str, FrozenIntMapping],
    PlainSerializer(
        lambda value: {k: dict(v) for k, v in value.items()},
        return_type=dict[str, dict[str, int]],
    ),
]
FrozenStrMapping = Annotated[
    Mapping[ModulePath, NonEmptyText],
    PlainSerializer(lambda value: dict(value), return_type=dict[str, str]),
]


class PipelineStage(str, Enum):
    """Canonical ordered stages of the DutchBay model and delivery pipeline."""

    GOVERNANCE = "governance"
    SITE_GIS = "site_gis"
    RESOURCE_YIELD = "resource_yield"
    TECH_HYBRID_BESS = "tech_hybrid_bess"
    GRID_QSTS = "grid_qsts"
    COST_LEVIES_EPC = "cost_levies_epc"
    CORE_FINANCE = "core_finance"
    RISK_SENSITIVITY_OPT = "risk_sensitivity_opt"
    REPORTING_DELIVERY = "reporting_delivery"


class ModuleExecutionStatus(str, Enum):
    """Disposition of a registered module for a concrete run profile."""

    EXECUTED = "executed"
    DEGRADED = "degraded"
    GUARD_PASSED = "guard_passed"
    GUARD_REFUSED = "guard_refused"
    NOT_APPLICABLE = "not_applicable"
    SKIPPED_MISSING_INPUTS = "skipped_missing_inputs"
    SKIPPED_OPTIONAL_EXTRA = "skipped_optional_extra"
    SKIPPED_SYNC_PROFILE = "skipped_sync_profile"
    FAILED = "failed"


class OptionalExtraMode(str, Enum):
    """How declared optional extras govern execution for a registered module."""

    NONE = "none"
    REQUIRED = "required"
    CASPER_FALLBACK = "casper_fallback"
    CONDITIONAL = "conditional"


class ExcelRepresentationKind(str, Enum):
    """How a module's outputs or metadata are represented in the lender workbook."""

    FORMULA = "formula"
    ENGINE_TABLE_PLUS_ROLLUP = "engine_table_plus_rollup"
    GOVERNANCE_METADATA = "governance_metadata"
    NON_MODEL_ADAPTER = "non_model_adapter"


_REASON_REQUIRED_STATUSES: frozenset[ModuleExecutionStatus] = frozenset(
    {
        ModuleExecutionStatus.DEGRADED,
        ModuleExecutionStatus.FAILED,
        ModuleExecutionStatus.GUARD_REFUSED,
        ModuleExecutionStatus.NOT_APPLICABLE,
        ModuleExecutionStatus.SKIPPED_MISSING_INPUTS,
        ModuleExecutionStatus.SKIPPED_OPTIONAL_EXTRA,
        ModuleExecutionStatus.SKIPPED_SYNC_PROFILE,
    }
)


class _StrictSafeLoader(yaml.SafeLoader):
    """Accept plain registry collections, including inside aliases and merge sources."""

    def compose_node(
        self, parent: yaml.nodes.Node | None, index: Any
    ) -> yaml.nodes.Node | None:
        node = super().compose_node(parent, index)
        # Check the YAML representation before SafeLoader can turn a tagged
        # collection (e.g. !!set or !!pairs) into a different Python shape.
        if isinstance(node, yaml.nodes.MappingNode):
            if node.tag != self.DEFAULT_MAPPING_TAG:
                raise ValueError(f"Expected plain YAML mapping, got {node.tag}")
            if sum(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value) > 1:
                raise ValueError(
                    "Duplicate YAML mapping key '<<' in module role registry"
                )
        elif (
            isinstance(node, yaml.nodes.SequenceNode)
            and node.tag != self.DEFAULT_SEQUENCE_TAG
        ):
            raise ValueError(f"Expected plain YAML sequence, got {node.tag}")
        return node


def _construct_mapping_no_duplicates(
    loader: yaml.SafeLoader,
    node: yaml.nodes.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            already_present = key in mapping
        except TypeError as exc:
            raise ValueError(
                f"Unhashable YAML mapping key {key!r} in module role registry"
            ) from exc
        if already_present:
            raise ValueError(
                f"Duplicate YAML mapping key {key!r} in module role registry"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_duplicates,
)


def _validate_optional_extras(value: tuple[str, ...]) -> tuple[str, ...]:
    unknown = [entry for entry in value if entry not in KNOWN_OPTIONAL_EXTRAS]
    if unknown:
        known = ", ".join(sorted(KNOWN_OPTIONAL_EXTRAS))
        bad = ", ".join(repr(entry) for entry in unknown)
        raise ValueError(
            f"Unknown optional_extras entry {bad}; expected one of: {known}"
        )
    counts = Counter(value)
    duplicates = sorted(entry for entry, count in counts.items() if count > 1)
    if duplicates:
        raise ValueError(
            f"Duplicate entries in optional_extras: {', '.join(duplicates)}"
        )
    return value


ExtraNames = Annotated[tuple[str, ...], AfterValidator(_validate_optional_extras)]
DependencyPathName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class DependencyPath(BaseModel):
    """Optional packages required together for a named execution path."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: DependencyPathName
    required_extras: ExtraNames


class ModuleRoleSpec(BaseModel):
    """Declared architectural role and workbook mapping for one Python module."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    module_path: ModulePath
    pipeline_stage: PipelineStage
    role_description: RoleDescription
    excel_representation: ExcelRepresentationKind
    optional_extras: ExtraNames = ()
    dependency_paths: tuple[DependencyPath, ...] = ()
    extra_mode: OptionalExtraMode = OptionalExtraMode.NONE
    notes: Optional[NonEmptyText] = None

    @model_validator(mode="after")
    def _validate_extra_mode_consistency(self) -> ModuleRoleSpec:
        has_extras = len(self.optional_extras) > 0
        if not has_extras and self.extra_mode is not OptionalExtraMode.NONE:
            raise ValueError(
                "ModuleRoleSpec with empty optional_extras must use extra_mode='none'"
            )
        if has_extras and self.extra_mode is OptionalExtraMode.NONE:
            raise ValueError(
                "ModuleRoleSpec with non-empty optional_extras cannot use extra_mode='none'"
            )
        if self.extra_mode is OptionalExtraMode.CONDITIONAL:
            names = {path.name for path in self.dependency_paths}
            if len(names) != len(self.dependency_paths):
                raise ValueError("Duplicate dependency path name")
            requirements = {
                frozenset(path.required_extras) for path in self.dependency_paths
            }
            if len(requirements) < 2:
                raise ValueError("Conditional paths must declare distinct requirements")
            if set(self.optional_extras) != {
                extra for path in requirements for extra in path
            }:
                raise ValueError(
                    "optional_extras must equal the union of path requirements"
                )
        elif self.dependency_paths:
            raise ValueError("dependency_paths require extra_mode='conditional'")
        return self


class ModuleRoleRegistry(BaseModel):
    """Validated config-first registry of all model and delivery module roles."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"]
    stages: tuple[PipelineStage, ...]
    modules: tuple[ModuleRoleSpec, ...]
    _by_path: Mapping[str, ModuleRoleSpec] = PrivateAttr(
        default_factory=lambda: MappingProxyType({})
    )

    @model_validator(mode="after")
    def _validate_registry_integrity(self) -> ModuleRoleRegistry:
        stage_counts = Counter(self.stages)
        duplicate_stages = sorted(
            stage.value for stage, count in stage_counts.items() if count > 1
        )
        if duplicate_stages:
            raise ValueError(
                f"Duplicate pipeline stage(s) in registry: {', '.join(duplicate_stages)}"
            )

        present_stages = set(self.stages)
        missing_stages = [
            stage.value for stage in PipelineStage if stage not in present_stages
        ]
        if missing_stages:
            raise ValueError(
                f"Missing pipeline stage(s) in registry: {', '.join(missing_stages)}"
            )

        canonical_stages = tuple(PipelineStage)
        if self.stages != canonical_stages:
            expected_order = ", ".join(stage.value for stage in canonical_stages)
            raise ValueError(
                "Pipeline stages in registry must follow canonical order: "
                f"{expected_order}"
            )

        if not self.modules:
            raise ValueError("ModuleRoleRegistry must define at least one module")

        path_counts = Counter(spec.module_path for spec in self.modules)
        duplicate_paths = sorted(
            path for path, count in path_counts.items() if count > 1
        )
        if duplicate_paths:
            raise ValueError(
                f"Duplicate module_path entries in registry: {', '.join(duplicate_paths)}"
            )

        populated_stages = {spec.pipeline_stage for spec in self.modules}
        empty_stages = [
            stage.value for stage in PipelineStage if stage not in populated_stages
        ]
        if empty_stages:
            raise ValueError(
                "Every PipelineStage must have at least one registered module; "
                f"empty stage(s): {', '.join(empty_stages)}"
            )

        object.__setattr__(
            self,
            "_by_path",
            MappingProxyType({spec.module_path: spec for spec in self.modules}),
        )
        return self

    @property
    def by_path(self) -> Mapping[str, ModuleRoleSpec]:
        """Read-only mapping from dotted module path to :class:`ModuleRoleSpec`."""
        return self._by_path

    def __contains__(self, module_path: object) -> bool:
        return isinstance(module_path, str) and module_path in self._by_path

    def get(self, module_path: str) -> ModuleRoleSpec:
        """Return the role specification for ``module_path`` or fail loudly."""
        spec = self._by_path.get(module_path)
        if spec is None:
            raise KeyError(
                f"Module {module_path!r} is not registered in ModuleRoleRegistry"
            )
        return spec

    def by_stage(self, stage: PipelineStage | str) -> tuple[ModuleRoleSpec, ...]:
        """Return all registered module specifications belonging to ``stage``."""
        target = PipelineStage(stage)
        return tuple(spec for spec in self.modules if spec.pipeline_stage is target)


class ModuleExecutionRecord(BaseModel):
    """Per-module execution disposition recorded for one run profile."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    module_path: ModulePath
    pipeline_stage: PipelineStage
    role_description: RoleDescription
    status: ModuleExecutionStatus
    excel_representation: ExcelRepresentationKind
    dependency_path: DependencyPathName | None = None
    missing_extra: str | None = None
    reason: Optional[NonEmptyText] = None
    key_outputs: tuple[NonEmptyText, ...] = ()
    provenance_refs: tuple[NonEmptyText, ...] = ()
    caveat: Optional[NonEmptyText] = None

    @model_validator(mode="after")
    def _validate_status_details(self) -> ModuleExecutionRecord:
        if self.missing_extra is not None and (
            self.status is not ModuleExecutionStatus.SKIPPED_OPTIONAL_EXTRA
            or self.missing_extra not in KNOWN_OPTIONAL_EXTRAS
        ):
            raise ValueError(
                "missing_extra must name a known extra for a skipped_optional_extra record"
            )
        if self.status in _REASON_REQUIRED_STATUSES and (
            self.reason is None or not self.reason.strip()
        ):
            raise ValueError(
                f"ModuleExecutionRecord for {self.module_path!r} with status "
                f"{self.status.value!r} requires a non-empty reason"
            )
        return self


def _compute_summary_counts(
    records: tuple[ModuleExecutionRecord, ...],
) -> dict[str, int]:
    counts: dict[str, int] = {status.value: 0 for status in ModuleExecutionStatus}
    for record in records:
        counts[record.status.value] += 1
    return counts


class ModuleExecutionLedger(BaseModel):
    """Immutable run-level ledger of module execution dispositions and status totals."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: NonEmptyText
    records: tuple[ModuleExecutionRecord, ...]
    summary_counts: FrozenIntMapping = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_ledger_integrity(self) -> ModuleExecutionLedger:
        path_counts = Counter(record.module_path for record in self.records)
        duplicates = sorted(path for path, count in path_counts.items() if count > 1)
        if duplicates:
            raise ValueError(
                f"Duplicate module_path entries in execution ledger: {', '.join(duplicates)}"
            )

        expected_counts = _compute_summary_counts(self.records)
        if "summary_counts" in self.model_fields_set:
            provided = dict(self.summary_counts)
            if provided != expected_counts:
                raise ValueError(
                    "ModuleExecutionLedger summary_counts do not match records: "
                    f"got {provided}, expected {expected_counts}"
                )

        object.__setattr__(self, "summary_counts", MappingProxyType(expected_counts))
        return self


def _validate_record_dependencies(
    record: ModuleExecutionRecord, spec: ModuleRoleSpec
) -> None:
    """Check the selected path and the dependency cited for a skip."""
    skipped = record.status is ModuleExecutionStatus.SKIPPED_OPTIONAL_EXTRA
    if skipped and spec.extra_mode is OptionalExtraMode.CONDITIONAL:
        if record.dependency_path is None or record.missing_extra is None:
            raise ValueError(
                f"A skipped_optional_extra record for {spec.module_path} "
                "requires dependency_path and missing_extra"
            )

    extras = spec.optional_extras
    if record.dependency_path is not None:
        for path in spec.dependency_paths:
            if path.name == record.dependency_path:
                extras = path.required_extras
                break
        else:
            raise ValueError(
                f"Unknown dependency_path {record.dependency_path!r} for {spec.module_path}"
            )

    if record.missing_extra is not None and record.missing_extra not in extras:
        raise ValueError(
            f"Missing extra {record.missing_extra!r} is not declared for "
            f"{spec.module_path} on path {record.dependency_path!r}"
        )
    if skipped and not extras:
        raise ValueError(
            f"ModuleExecutionRecord for {spec.module_path!r} cannot have "
            "status 'skipped_optional_extra' when registry optional_extras is empty"
        )


def build_module_execution_ledger(
    profile: str,
    records: Iterable[ModuleExecutionRecord],
    registry: Optional[ModuleRoleRegistry] = None,
) -> ModuleExecutionLedger:
    """Validate and assemble a :class:`ModuleExecutionLedger` for a run profile.

    Fails loudly on duplicate ``module_path`` entries and, when ``registry`` is
    supplied, on unregistered modules, metadata drift against ``registry``, or
    skips unsupported by the selected dependencies. For a conditional module,
    a missing-extra skip must identify both the selected path and an extra
    required there. Other modules retain reason-only skip records. For all
    statuses, a supplied path must belong to the module.
    """
    records_tuple = tuple(records)

    if registry is not None:
        unregistered = sorted(
            {
                record.module_path
                for record in records_tuple
                if record.module_path not in registry
            }
        )
        if unregistered:
            raise ValueError(
                "Unregistered module_path(s) in execution ledger: "
                f"{', '.join(unregistered)}"
            )

        for record in records_tuple:
            spec = registry.get(record.module_path)
            if record.pipeline_stage != spec.pipeline_stage:
                raise ValueError(
                    f"ModuleExecutionRecord for {record.module_path!r} has "
                    f"pipeline_stage={record.pipeline_stage.value!r}, expected "
                    f"{spec.pipeline_stage.value!r} from registry"
                )
            if record.excel_representation != spec.excel_representation:
                raise ValueError(
                    f"ModuleExecutionRecord for {record.module_path!r} has "
                    f"excel_representation={record.excel_representation.value!r}, expected "
                    f"{spec.excel_representation.value!r} from registry"
                )
            if record.role_description != spec.role_description:
                raise ValueError(
                    f"ModuleExecutionRecord for {record.module_path!r} has "
                    "role_description that does not match registry spec"
                )
            _validate_record_dependencies(record, spec)

    return ModuleExecutionLedger(profile=profile, records=records_tuple)


def load_module_role_registry(
    path: Path = DEFAULT_MODULE_ROLES_PATH,
) -> ModuleRoleRegistry:
    """Strictly load and validate the module role registry YAML without defaults."""
    resolved = Path(path)
    raw_text = resolved.read_text(encoding="utf-8")
    loaded = yaml.load(raw_text, Loader=_StrictSafeLoader)  # nosec B506
    if not isinstance(loaded, Mapping):
        raise ValueError(
            f"Expected YAML mapping at root of {resolved}, got {type(loaded).__name__}"
        )
    return ModuleRoleRegistry.model_validate(loaded)


UNASSESSED_STATUS = "unassessed"


class ModuleCoverageReconciliation(BaseModel):
    """Actual-vs-registry module execution and applicability coverage (#2031, CAMP-04).

    Never infers execution from the static registry, execution plans, or a successful
    CLI exit: every registered module without an actual :class:`ModuleExecutionRecord`
    is explicitly accounted for under :data:`UNASSESSED_STATUS`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: NonEmptyText
    registry_total: NonNegativeInt
    assessed_count: NonNegativeInt
    unassessed_count: NonNegativeInt
    unassessed_modules: tuple[ModulePath, ...]
    coverage_counts: FrozenIntMapping
    by_stage_counts: FrozenStageCounts
    ledger: ModuleExecutionLedger
    observed_artifacts: FrozenStrMapping = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_reconciliation_integrity(self) -> ModuleCoverageReconciliation:
        if self.profile != self.ledger.profile:
            raise ValueError(
                f"Reconciliation profile {self.profile!r} does not match "
                f"ledger profile {self.ledger.profile!r}"
            )

        if self.assessed_count != len(self.ledger.records):
            raise ValueError(
                f"assessed_count ({self.assessed_count}) does not match "
                f"ledger record count ({len(self.ledger.records)})"
            )

        if self.assessed_count + self.unassessed_count != self.registry_total:
            raise ValueError(
                f"assessed_count ({self.assessed_count}) + unassessed_count "
                f"({self.unassessed_count}) != registry_total ({self.registry_total})"
            )

        if len(self.unassessed_modules) != self.unassessed_count:
            raise ValueError(
                f"len(unassessed_modules) ({len(self.unassessed_modules)}) does not "
                f"match unassessed_count ({self.unassessed_count})"
            )

        unassessed_counts = Counter(self.unassessed_modules)
        dup_unassessed = sorted(
            path for path, count in unassessed_counts.items() if count > 1
        )
        if dup_unassessed:
            raise ValueError(
                "Duplicate module_path entries in unassessed_modules: "
                f"{', '.join(dup_unassessed)}"
            )

        assessed_paths = {rec.module_path for rec in self.ledger.records}
        overlap = sorted(assessed_paths.intersection(self.unassessed_modules))
        if overlap:
            raise ValueError(
                "unassessed_modules must be disjoint from ledger records: "
                f"{', '.join(overlap)}"
            )

        expected_coverage = {
            **dict(self.ledger.summary_counts),
            UNASSESSED_STATUS: self.unassessed_count,
        }
        if dict(self.coverage_counts) != expected_coverage:
            raise ValueError(
                "ModuleCoverageReconciliation coverage_counts do not match "
                f"ledger + unassessed_count: got {dict(self.coverage_counts)}, "
                f"expected {expected_coverage}"
            )

        expected_status_keys = {s.value for s in ModuleExecutionStatus} | {
            UNASSESSED_STATUS
        }
        stage_totals: dict[str, int] = {k: 0 for k in expected_status_keys}
        frozen_stages: dict[str, Mapping[str, int]] = {}
        for stage_name, stage_map in self.by_stage_counts.items():
            stage_dict = dict(stage_map)
            if set(stage_dict.keys()) != expected_status_keys:
                raise ValueError(
                    f"by_stage_counts[{stage_name!r}] has unexpected status keys: "
                    f"{sorted(stage_dict.keys())}"
                )
            for status_key, count in stage_dict.items():
                if count < 0:
                    raise ValueError(
                        f"by_stage_counts[{stage_name!r}][{status_key!r}] must be >= 0"
                    )
                stage_totals[status_key] += count
            frozen_stages[stage_name] = MappingProxyType(stage_dict)

        if stage_totals != expected_coverage:
            raise ValueError(
                "ModuleCoverageReconciliation by_stage_counts totals do not match "
                f"coverage_counts: got {stage_totals}, expected {expected_coverage}"
            )

        unknown_artifact_keys = sorted(
            path for path in self.observed_artifacts if path not in assessed_paths
        )
        if unknown_artifact_keys:
            raise ValueError(
                "observed_artifacts keys must correspond to assessed ledger records: "
                f"{', '.join(unknown_artifact_keys)}"
            )

        object.__setattr__(self, "coverage_counts", MappingProxyType(expected_coverage))
        object.__setattr__(self, "by_stage_counts", MappingProxyType(frozen_stages))
        object.__setattr__(
            self,
            "observed_artifacts",
            MappingProxyType(dict(self.observed_artifacts)),
        )
        return self

    @property
    def is_complete_coverage(self) -> bool:
        """True only when every registered module has an actual non-failed disposition."""
        return (
            self.unassessed_count == 0
            and self.coverage_counts.get(ModuleExecutionStatus.FAILED.value, 0) == 0
        )


def reconcile_module_execution_coverage(
    profile: str,
    actual_records: Iterable[ModuleExecutionRecord],
    registry: Optional[ModuleRoleRegistry] = None,
    *,
    require_artifact_evidence: bool = True,
    observed_artifacts: Optional[Mapping[str, str]] = None,
) -> ModuleCoverageReconciliation:
    """Reconcile actual module execution records against the canonical role registry.

    Args:
        profile: Execution profile name (e.g. ``"camp_synthetic_full"``).
        actual_records: Actual runtime :class:`ModuleExecutionRecord` entries observed
            during execution. Static plans or CLI exit codes are never accepted as
            evidence of execution.
        registry: Canonical :class:`ModuleRoleRegistry`. Loaded from
            ``config/module_roles.yaml`` when omitted.
        require_artifact_evidence: When True (default), every ``executed`` or
            ``degraded`` record must carry non-empty ``key_outputs`` or
            ``provenance_refs`` (or a matching entry in ``observed_artifacts``);
            otherwise fail closed with :class:`ValueError`.
        observed_artifacts: Optional mapping of ``module_path -> artifact_ref`` for
            externally verified artifact receipts.

    Returns:
        Immutable :class:`ModuleCoverageReconciliation` with exact ledger parity and
        ``sum(coverage_counts.values()) == registry_total``.
    """
    reg = registry if registry is not None else load_module_role_registry()
    records_tuple = tuple(actual_records)
    ledger = build_module_execution_ledger(profile, records_tuple, registry=reg)
    assessed_paths = {rec.module_path for rec in ledger.records}

    normalized_artifacts: dict[str, str] = {}
    if observed_artifacts is not None:
        if not isinstance(observed_artifacts, Mapping):
            raise ValueError(
                "observed_artifacts must be a mapping of module_path -> artifact_ref"
            )
        registered_paths = {spec.module_path for spec in reg.modules}
        for mod_path, artifact_ref in observed_artifacts.items():
            if not isinstance(mod_path, str) or mod_path not in registered_paths:
                raise ValueError(
                    f"Unregistered module_path in observed_artifacts: {mod_path!r}"
                )
            if mod_path not in assessed_paths:
                raise ValueError(
                    f"observed_artifacts entry for {mod_path!r} has no matching "
                    "actual execution record"
                )
            if not isinstance(artifact_ref, str) or not artifact_ref.strip():
                raise ValueError(
                    f"observed_artifacts value for {mod_path!r} must be a non-empty string"
                )
            normalized_artifacts[mod_path] = artifact_ref.strip()

    if require_artifact_evidence:
        for rec in ledger.records:
            if rec.status in (
                ModuleExecutionStatus.EXECUTED,
                ModuleExecutionStatus.DEGRADED,
            ):
                has_evidence = (
                    bool(rec.key_outputs)
                    or bool(rec.provenance_refs)
                    or bool(normalized_artifacts.get(rec.module_path))
                )
                if not has_evidence:
                    raise ValueError(
                        f"ModuleExecutionRecord for {rec.module_path!r} with status "
                        f"{rec.status.value!r} requires artifact or provenance evidence "
                        "(key_outputs, provenance_refs, or observed_artifacts)"
                    )

    unassessed = tuple(
        spec.module_path
        for spec in reg.modules
        if spec.module_path not in assessed_paths
    )

    counts: dict[str, int] = dict(ledger.summary_counts)
    counts[UNASSESSED_STATUS] = len(unassessed)

    by_stage_raw: dict[str, dict[str, int]] = {
        stage.value: {
            **{s.value: 0 for s in ModuleExecutionStatus},
            UNASSESSED_STATUS: 0,
        }
        for stage in reg.stages
    }
    for rec in ledger.records:
        by_stage_raw[rec.pipeline_stage.value][rec.status.value] += 1
    for path in unassessed:
        spec = reg.get(path)
        by_stage_raw[spec.pipeline_stage.value][UNASSESSED_STATUS] += 1

    by_stage_frozen: dict[str, Mapping[str, int]] = {
        stage: MappingProxyType(stage_counts)
        for stage, stage_counts in by_stage_raw.items()
    }

    return ModuleCoverageReconciliation(
        profile=profile,
        registry_total=len(reg.modules),
        assessed_count=len(ledger.records),
        unassessed_count=len(unassessed),
        unassessed_modules=unassessed,
        coverage_counts=MappingProxyType(counts),
        by_stage_counts=MappingProxyType(by_stage_frozen),
        ledger=ledger,
        observed_artifacts=MappingProxyType(normalized_artifacts),
    )


__all__ = [
    "DEFAULT_MODULE_ROLES_PATH",
    "DependencyPath",
    "ExcelRepresentationKind",
    "KNOWN_OPTIONAL_EXTRAS",
    "ModuleCoverageReconciliation",
    "ModuleExecutionLedger",
    "ModuleExecutionRecord",
    "ModuleExecutionStatus",
    "ModuleRoleRegistry",
    "ModuleRoleSpec",
    "OptionalExtraMode",
    "PipelineStage",
    "UNASSESSED_STATUS",
    "build_module_execution_ledger",
    "load_module_role_registry",
    "reconcile_module_execution_coverage",
]
