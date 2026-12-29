"""Opt-in feasibility evidence-readiness annex for the DBPL PDF output edge (#2120).

Consumes existing validated section/artifact/run/assembly contracts — never a
parallel validator, never duplicates #2191 assembly provenance, never runs an
evaluation, invents a KPI, upgrades an achieved grade, or resolves an approval:

* :mod:`app.reports.assembly_provenance` (#2029 / #2191) for immutable run and
  assembly provenance and exact scenario/manifest/surface binding.
* :mod:`analytics.feasibility_sections` (#705 / #2032 / #2144) for the canonical
  20-section taxonomy SSOT (``config/feasibility_sections.yaml``) and
  artifact-byte vs metadata-only completeness validation.
* :mod:`analytics.feasibility_report_contract` (DBAY-FRC-001) for strict
  section/review/source/distribution/release contracts when a package is bound.
* :mod:`analytics.run_identity` for surviving HOLD preservation
  (``#1110``, ``v15.6.1``) and non-withdrawal checks.
"""

from __future__ import annotations

import math
import re
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Dict, Literal, Mapping, Optional, Sequence

from jinja2 import BaseLoader, Environment
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from analytics.feasibility_report_contract.editorial_projection import (
    EditorialRegisterProjection,
    verify_editorial_projection,
)
from analytics.feasibility_report_contract.editorial_scorecard import (
    EditorialHandoverManifest,
    SectionCrosswalk,
    evaluate_editorial_scorecard,
)
from analytics.feasibility_report_contract.package import FeasibilityReportPackage
from analytics.feasibility_report_contract.vocabulary import (
    AchievedGrade,
    Applicability,
    AssessmentGrade,
    ConfidentialityClass,
    DisclosureAction,
    EvidenceStatus,
    FindingStatus,
    Identifier,
    PackageReleaseStatus,
    ProductionStatus,
    ReviewStatus,
    SectionAchievedGrade,
    SectionReleaseStatus,
    Sha256Hex,
)
from analytics.feasibility_sections import (
    FeasibilityCompletenessBinding,
    FeasibilitySectionsError,
    SectionArtifactBinding,
    bind_feasibility_completeness_to_artifacts,
    load_feasibility_taxonomy,
)
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    ProvenanceMismatchError,
    assembly_provenance_payload,
    sha256_bytes,
    validate_dbpl_artifact_ids,
    verify_scenario_and_manifest_binding,
    verify_surface_provenance_alignment,
)

if TYPE_CHECKING:
    from app.reports.report_model import ReportContext

__all__ = [
    "ANNEX_CONTRACT_VERSION",
    "ANNEX_HEADING",
    "ANNEX_SCHEMA_ID",
    "AnnexSectionDisposition",
    "AnnexSectionRow",
    "AnnexVisibleSource",
    "DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS",
    "DbplEvidenceReadinessAnnex",
    "DbplEvidenceReadinessError",
    "DbplEvidenceReadinessInput",
    "DbplEvidenceReadinessSettings",
    "DbplEditorialPreparationInput",
    "DbplEditorialPreparationSummary",
    "DeclaredConditionPrecedentGap",
    "DeclaredDistributionControl",
    "DeclaredEvidenceGap",
    "DeclaredHoldAndGradeState",
    "DeclaredReviewState",
    "DeclaredSourceReference",
    "DeferredSectionDisposition",
    "SectionReviewEntry",
    "VerificationState",
    "build_dbpl_evidence_readiness_annex",
    "dbpl_settings_from_config",
    "enrich_annex_with_report_context",
    "render_dbpl_evidence_readiness_annex_html",
    "settings_from_config",
]

ANNEX_SCHEMA_ID: Literal["dutchbay.dbpl.evidence_readiness_annex.v1"] = (
    "dutchbay.dbpl.evidence_readiness_annex.v1"
)
ANNEX_CONTRACT_VERSION: Literal["1.0.0"] = "1.0.0"
ANNEX_HEADING = "Annex: Feasibility Evidence-Readiness Summary"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PREFIX = "lender_report.dbpl.evidence_readiness"

VerificationState = Literal["byte_verified", "metadata_only"]
RowVerificationState = Literal["byte_verified", "metadata_only", "not_applicable"]
AnnexSectionDisposition = Literal[
    "complete", "draft", "not_applicable", "not_run", "deferred", "missing"
]

_NOT_RUN_PRODUCTION_STATUSES = frozenset(
    {
        ProductionStatus.NOT_RUN_MISSING_INPUT,
        ProductionStatus.NOT_RUN_MISSING_DEPENDENCY,
        ProductionStatus.NOT_RUN_UNSUPPORTED_JURISDICTION,
        ProductionStatus.NOT_RUN_UNSUPPORTED_TECHNOLOGY,
        ProductionStatus.FAILED,
    }
)
_GAP_EVIDENCE_STATUSES = frozenset(
    {
        EvidenceStatus.MISSING,
        EvidenceStatus.LIMITED,
        EvidenceStatus.SYNTHETIC_ONLY,
        EvidenceStatus.EXTERNAL_EVIDENCE_HOLD,
    }
)


class DbplEvidenceReadinessError(ValueError):
    """Controlled fail-closed refusal for DBPL evidence-readiness projection."""


def _require_literal_bool(value: object, field_name: str) -> bool:
    """Require a literal ``bool``, refusing ints, strings, None, and numpy bools."""
    if type(value) is not bool:
        raise ValueError(
            f"{field_name} must be a literal boolean (True/False); "
            f"got {type(value).__name__} {value!r}"
        )
    return value


def _require_non_empty_str(value: object, field_name: str) -> str:
    """Require an exact non-empty string after trimming surrounding whitespace."""
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _require_sha256_hex(value: object, field_name: str) -> str:
    """Require a valid 64-character SHA-256 hex digest (normalized lowercase)."""
    if type(value) is not str:
        raise ValueError(f"{field_name} must be a 64-char hex SHA-256 string")
    cleaned = value.strip().lower()
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(
            f"{field_name} must be a 64-char lowercase hex SHA-256 digest; got {value!r}"
        )
    return cleaned


def _coerce_sequence_to_tuple(value: object, field_name: str) -> tuple[Any, ...]:
    """Normalize explicit lists/tuples to immutable tuples while refusing scalars/maps."""
    if isinstance(value, tuple):
        return value
    if isinstance(value, list):
        return tuple(value)
    raise ValueError(
        f"{field_name} must be a tuple or list; got {type(value).__name__}"
    )


class _StrictModel(BaseModel):
    """Base strict immutable model for evidence-readiness contracts."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        arbitrary_types_allowed=True,
    )


class DbplEvidenceReadinessSettings(_StrictModel):
    """Run-level strict Boolean opt-in for ``lender_report.dbpl.evidence_readiness``."""

    enabled: bool = False
    compact_automated_missing: bool = True

    @field_validator("enabled", mode="before")
    @classmethod
    def _validate_enabled_bool(cls, value: object) -> bool:
        return _require_literal_bool(value, f"{_PREFIX}.enabled")

    @field_validator("compact_automated_missing", mode="before")
    @classmethod
    def _validate_compact_bool(cls, value: object) -> bool:
        return _require_literal_bool(value, f"{_PREFIX}.compact_automated_missing")


#: Default-off policy (#2120): never implicitly enabled by ``emit_all``.
DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS = DbplEvidenceReadinessSettings()


def settings_from_config(
    raw: Optional[Mapping[str, Any]],
) -> DbplEvidenceReadinessSettings:
    """Validate ``lender_report.dbpl.evidence_readiness`` strictly (CESSPIT).

    ``None`` defaults to disabled (``enabled=False``). Non-mapping inputs,
    unknown keys, or non-literal-boolean values (e.g. ``1``, ``"true"``,
    ``None``) fail closed.
    """
    if raw is None:
        return DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS
    if not isinstance(raw, Mapping):
        raise DbplEvidenceReadinessError(
            f"{_PREFIX} must be a mapping; got {type(raw).__name__}"
        )
    allowed = {"enabled", "compact_automated_missing"}
    unknown = sorted(str(k) for k in raw.keys() if str(k) not in allowed)
    if unknown:
        raise DbplEvidenceReadinessError(f"{_PREFIX}: unknown key(s) {unknown}")
    if not raw:
        return DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS
    kwargs: dict[str, Any] = {}
    if "enabled" in raw:
        kwargs["enabled"] = raw["enabled"]
    if "compact_automated_missing" in raw:
        kwargs["compact_automated_missing"] = raw["compact_automated_missing"]
    try:
        return DbplEvidenceReadinessSettings(**kwargs)
    except ValueError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc


def dbpl_settings_from_config(
    raw: Optional[Mapping[str, Any]],
) -> DbplEvidenceReadinessSettings:
    """Validate ``lender_report.dbpl`` and return its evidence-readiness settings."""
    if raw is None:
        return DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS
    if not isinstance(raw, Mapping):
        raise DbplEvidenceReadinessError(
            f"lender_report.dbpl must be a mapping; got {type(raw).__name__}"
        )
    unknown = sorted(str(k) for k in raw.keys() if str(k) != "evidence_readiness")
    if unknown:
        raise DbplEvidenceReadinessError(
            f"lender_report.dbpl: unknown key(s) {unknown}"
        )
    return settings_from_config(raw.get("evidence_readiness"))


class DeferredSectionDisposition(_StrictModel):
    """Explicit deferral disposition for one canonical feasibility section."""

    section: str
    reason: str
    decision_ref: Optional[str] = None

    @field_validator("section", "reason", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))

    @field_validator("decision_ref", mode="before")
    @classmethod
    def _validate_decision_ref(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        return _require_non_empty_str(value, "decision_ref")

    @field_validator("section")
    @classmethod
    def _validate_canonical_section(cls, value: str) -> str:
        if value not in load_feasibility_taxonomy().section_names:
            raise ValueError(
                f"deferred section {value!r} is not in config/feasibility_sections.yaml"
            )
        return value


class SectionReviewEntry(_StrictModel):
    """Declared review status for one canonical feasibility section."""

    section: str
    review_status: ReviewStatus
    reviewer_role: Optional[str] = None
    review_id: Optional[str] = None
    open_blocking_findings: int = Field(default=0, ge=0)

    @field_validator("section", mode="before")
    @classmethod
    def _validate_section_text(cls, value: object) -> str:
        return _require_non_empty_str(value, "section")

    @field_validator("section")
    @classmethod
    def _validate_canonical_section(cls, value: str) -> str:
        if value not in load_feasibility_taxonomy().section_names:
            raise ValueError(
                f"section review {value!r} is not in config/feasibility_sections.yaml"
            )
        return value


class DeclaredReviewState(_StrictModel):
    """Declared package- and section-level review state (never inferred)."""

    overall_status: ReviewStatus
    declared_by: str
    summary: str
    open_blocking_findings: int = Field(default=0, ge=0)
    open_non_blocking_findings: int = Field(default=0, ge=0)
    section_reviews: tuple[SectionReviewEntry, ...] = ()

    @field_validator("declared_by", "summary", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))

    @field_validator("section_reviews", mode="before")
    @classmethod
    def _coerce_reviews(cls, value: object) -> tuple[Any, ...]:
        return _coerce_sequence_to_tuple(value, "section_reviews")

    @model_validator(mode="after")
    def _validate_unique_sections(self) -> "DeclaredReviewState":
        seen = [entry.section for entry in self.section_reviews]
        if len(seen) != len(set(seen)):
            raise ValueError("section_reviews contains duplicate section entries")
        return self


class DeclaredHoldAndGradeState(_StrictModel):
    """Explicit non-reliance HOLD, grade ceiling, and approval-boundary state."""

    hold_active: bool = True
    surviving_holds: tuple[str, ...] = HOLD_UNION
    target_grade: AssessmentGrade = AssessmentGrade.SCREENING
    achieved_grade: AchievedGrade = AchievedGrade.UNGRADED
    release_status: PackageReleaseStatus = PackageReleaseStatus.HOLD
    approval_resolved: bool = False
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    @field_validator("hold_active", "approval_resolved", mode="before")
    @classmethod
    def _validate_literal_bools(cls, value: object, info: Any) -> bool:
        return _require_literal_bool(value, str(info.field_name))

    @field_validator("surviving_holds", mode="before")
    @classmethod
    def _coerce_holds(cls, value: object) -> tuple[Any, ...]:
        return _coerce_sequence_to_tuple(value, "surviving_holds")

    @field_validator("non_reliance_notice", mode="before")
    @classmethod
    def _validate_notice(cls, value: object) -> str:
        return _require_non_empty_str(value, "non_reliance_notice")


class DeclaredSourceReference(_StrictModel):
    """Source record declaration carrying confidentiality and disclosure posture."""

    source_id: str
    title: str
    section_ids: tuple[str, ...]
    confidentiality: ConfidentialityClass
    publication_permitted: bool
    locator: str
    content_sha256: Optional[str] = None
    disclosure_action: Optional[DisclosureAction] = None
    access_note: str = ""

    @field_validator("source_id", "title", "locator", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))

    @field_validator("publication_permitted", mode="before")
    @classmethod
    def _validate_pub_bool(cls, value: object) -> bool:
        return _require_literal_bool(value, "publication_permitted")

    @field_validator("section_ids", mode="before")
    @classmethod
    def _coerce_sections(cls, value: object) -> tuple[Any, ...]:
        return _coerce_sequence_to_tuple(value, "section_ids")

    @field_validator("content_sha256", mode="before")
    @classmethod
    def _validate_content_sha(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        return _require_sha256_hex(value, "content_sha256")

    @model_validator(mode="after")
    def _validate_sections(self) -> "DeclaredSourceReference":
        if not self.section_ids:
            raise ValueError(
                "source reference requires at least one canonical section_id"
            )
        canonical = set(load_feasibility_taxonomy().section_names)
        unknown = sorted(set(self.section_ids) - canonical)
        if unknown:
            raise ValueError(
                f"source {self.source_id!r} references unknown section(s): {unknown}"
            )
        return self


class DeclaredDistributionControl(_StrictModel):
    """Distribution control gating DBPL PDF annex projection."""

    distribution_id: str
    distributable: bool
    distribution_class: ConfidentialityClass
    intended_audience: str
    permitted_reliance: str
    redaction_policy: str

    @field_validator(
        "distribution_id",
        "intended_audience",
        "permitted_reliance",
        "redaction_policy",
        mode="before",
    )
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))

    @field_validator("distributable", mode="before")
    @classmethod
    def _validate_distributable_bool(cls, value: object) -> bool:
        return _require_literal_bool(value, "distributable")


class DeclaredConditionPrecedentGap(_StrictModel):
    """One conditions-precedent item or gating status for the annex."""

    name: str
    workstream: str
    status: Literal["satisfied", "waived", "pending", "missing", "flagged"]
    note: str = ""

    @field_validator("name", "workstream", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))


class DeclaredEvidenceGap(_StrictModel):
    """One evidence gap surfaced in the annex without fabricating remediation."""

    section: str
    item: str
    severity: Literal["blocking", "material", "advisory"] = "blocking"
    detail: str

    @field_validator("section", "item", "detail", mode="before")
    @classmethod
    def _validate_non_empty(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))


class DbplEditorialPreparationInput(_StrictModel):
    """Explicit held editorial input; digest pins must be independently retained."""

    projection: EditorialRegisterProjection
    crosswalk: SectionCrosswalk
    handover: EditorialHandoverManifest
    expected_digests: tuple[tuple[Identifier, Sha256Hex], ...]

    @model_validator(mode="after")
    def _unique_pins(self) -> DbplEditorialPreparationInput:
        if len(dict(self.expected_digests)) != len(self.expected_digests):
            raise ValueError("duplicate editorial digest pin")
        return self


class DbplEditorialPreparationSummary(_StrictModel):
    """Aggregate-only preparation receipt, not a content or release qualification."""

    input_sha256: Sha256Hex
    register_total: Literal[15] = 15
    register_artifact_bound: int = Field(ge=0, le=15)
    register_held: int = Field(ge=0, le=15)
    register_pending: int = Field(ge=0, le=15)
    register_not_applicable: int = Field(ge=0, le=15)
    section_total: Literal[20] = 20
    section_skeleton_ready: int = Field(ge=0, le=20)
    section_held: int = Field(ge=0, le=20)
    section_pending: int = Field(ge=0, le=20)
    section_not_applicable: int = Field(ge=0, le=20)
    declared_cold_start_status: Literal["verified", "incomplete", "blocked"]
    unresolved_blocker_count: int = Field(ge=0)
    qualification: Literal["not_evaluated"] = "not_evaluated"
    report_go: Literal[False] = False
    release_authorized: Literal[False] = False

    @model_validator(mode="after")
    def _complete_counts(self) -> DbplEditorialPreparationSummary:
        if (
            self.register_artifact_bound
            + self.register_held
            + self.register_pending
            + self.register_not_applicable
            != self.register_total
            or self.section_skeleton_ready
            + self.section_held
            + self.section_pending
            + self.section_not_applicable
            != self.section_total
        ):
            raise ValueError(
                "editorial preparation counts must cover all registers and sections"
            )
        if (self.declared_cold_start_status == "blocked") != (
            self.unresolved_blocker_count > 0
        ):
            raise ValueError(
                "editorial blocker count disagrees with declared cold-start status"
            )
        return self


class DbplEvidenceReadinessInput(_StrictModel):
    """Validated producer/section/run/assembly input bundle for the DBPL annex."""

    case_id: str
    run_id: str
    config_sha256: str
    assembly_provenance: AssemblyProvenance
    section_bindings: tuple[SectionArtifactBinding, ...] = ()
    completeness_binding: Optional[FeasibilityCompletenessBinding] = None
    package: Optional[FeasibilityReportPackage] = None
    editorial_preparation: Optional[DbplEditorialPreparationInput] = None
    artifact_bytes: Optional[Mapping[str, bytes]] = None
    surface_kpis: Optional[Mapping[str, Mapping[str, float]]] = None
    deferred_sections: tuple[DeferredSectionDisposition, ...] = ()
    review_state: Optional[DeclaredReviewState] = None
    hold_state: Optional[DeclaredHoldAndGradeState] = None
    distribution: Optional[DeclaredDistributionControl] = None
    sources: tuple[DeclaredSourceReference, ...] = ()
    conditions_precedent: tuple[DeclaredConditionPrecedentGap, ...] = ()
    evidence_gaps: tuple[DeclaredEvidenceGap, ...] = ()
    claimed_verification_state: Optional[VerificationState] = None
    claimed_section_grades: Mapping[str, SectionAchievedGrade] = Field(
        default_factory=lambda: MappingProxyType({})
    )

    @field_validator("case_id", "run_id", mode="before")
    @classmethod
    def _validate_ids(cls, value: object, info: Any) -> str:
        return _require_non_empty_str(value, str(info.field_name))

    @field_validator("config_sha256", mode="before")
    @classmethod
    def _validate_config_sha(cls, value: object) -> str:
        return _require_sha256_hex(value, "config_sha256")

    @field_validator(
        "section_bindings",
        "deferred_sections",
        "sources",
        "conditions_precedent",
        "evidence_gaps",
        mode="before",
    )
    @classmethod
    def _coerce_tuples(cls, value: object, info: Any) -> tuple[Any, ...]:
        return _coerce_sequence_to_tuple(value, str(info.field_name))

    @field_validator("artifact_bytes", mode="before")
    @classmethod
    def _snapshot_artifact_bytes(cls, value: object) -> Optional[Mapping[str, bytes]]:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError(
                f"artifact_bytes must be a mapping or None; got {type(value).__name__}"
            )
        snapshot: Dict[str, bytes] = {}
        for key, payload in value.items():
            if type(key) is not str or not key.strip():
                raise ValueError("artifact_bytes keys must be non-empty strings")
            if not isinstance(payload, (bytes, bytearray, memoryview)):
                raise ValueError(
                    f"artifact_bytes[{key!r}] must be bytes; got {type(payload).__name__}"
                )
            snapshot[key] = memoryview(payload).tobytes()
        return MappingProxyType(snapshot)

    @field_validator("claimed_section_grades", mode="before")
    @classmethod
    def _freeze_section_grades(
        cls, value: object
    ) -> Mapping[str, SectionAchievedGrade]:
        if value is None:
            return MappingProxyType({})
        if not isinstance(value, Mapping):
            raise ValueError("claimed_section_grades must be a mapping")
        return MappingProxyType(dict(value))


class AnnexSectionRow(_StrictModel):
    """One canonical section row projected into the DBPL annex table."""

    position: int = Field(ge=1, le=20)
    section: str
    title: str
    group: str
    disposition: AnnexSectionDisposition
    verification_state: RowVerificationState
    review_status: ReviewStatus
    evidence_status: str
    artifact_id: Optional[str] = None
    artifact_sha256: Optional[str] = None
    reason_or_note: str = ""


class AnnexVisibleSource(_StrictModel):
    """Public/permitted source binding safe for DBPL PDF projection."""

    source_id: str
    title: str
    section_ids: tuple[str, ...]
    confidentiality: ConfidentialityClass
    content_sha256: Optional[str] = None


class DbplEvidenceReadinessAnnex(_StrictModel):
    """Immutable, fail-closed validated projection for DBPL PDF annex rendering."""

    schema_id: Literal["dutchbay.dbpl.evidence_readiness_annex.v1"] = ANNEX_SCHEMA_ID
    contract_version: Literal["1.0.0"] = ANNEX_CONTRACT_VERSION
    case_id: str
    run_id: str
    computed_at: str
    model_version: str
    config_sha256: str
    source_digest: Optional[str] = None
    assembly_id: str
    assembled_at: str
    assembler_version: str
    assembly_method: str
    is_replay: bool
    assembly_provenance: AssemblyProvenance
    input_artifact_digests: tuple[tuple[str, str], ...]
    verification_state: VerificationState
    total_canonical: int = Field(ge=20, le=20)
    n_complete: int = Field(ge=0)
    n_draft: int = Field(ge=0)
    n_not_applicable: int = Field(ge=0)
    n_not_run: int = Field(ge=0)
    n_deferred: int = Field(ge=0)
    n_missing: int = Field(ge=0)
    sections: tuple[AnnexSectionRow, ...]
    review_state: DeclaredReviewState
    target_grade: AssessmentGrade
    achieved_grade: Literal["ungraded"] = "ungraded"
    release_status: Literal["hold"] = "hold"
    approval_resolved: Literal[False] = False
    hold_active: Literal[True] = True
    surviving_holds: tuple[str, ...]
    non_reliance_notice: str
    distribution: DeclaredDistributionControl
    visible_sources: tuple[AnnexVisibleSource, ...]
    n_restricted_sources_filtered: int = Field(ge=0)
    conditions_precedent: tuple[DeclaredConditionPrecedentGap, ...]
    cp_summary_line: str
    evidence_gaps: tuple[DeclaredEvidenceGap, ...]
    evidence_score_summary: Optional[str] = None
    editorial_preparation: Optional[DbplEditorialPreparationSummary] = None

    @model_validator(mode="after")
    def _validate_annex_invariants(self) -> "DbplEvidenceReadinessAnnex":
        taxonomy_names = load_feasibility_taxonomy().section_names
        if tuple(row.section for row in self.sections) != taxonomy_names:
            raise ValueError(
                "annex sections must preserve exact config/feasibility_sections.yaml order"
            )
        if (
            self.n_complete
            + self.n_draft
            + self.n_not_applicable
            + self.n_not_run
            + self.n_deferred
            + self.n_missing
            != self.total_canonical
        ):
            raise ValueError("annex section disposition counts do not sum to 20")
        if not set(HOLD_UNION) <= set(self.surviving_holds):
            raise ValueError(f"annex must preserve all surviving HOLDs {HOLD_UNION}")
        check_no_hold_withdrawal(self.non_reliance_notice, "annex.non_reliance_notice")
        return self

    def receipt(self) -> Dict[str, Any]:
        """Return compact non-sensitive runtime receipt for ``LenderReportOutput``."""
        result: Dict[str, Any] = {
            "schema_id": self.schema_id,
            "contract_version": self.contract_version,
            "case_id": self.case_id,
            "run_id": self.run_id,
            "config_sha256": self.config_sha256,
            "assembly_id": self.assembly_id,
            "verification_state": self.verification_state,
            "overall_review_status": self.review_state.overall_status.value,
            "target_grade": self.target_grade.value,
            "achieved_grade": self.achieved_grade,
            "release_status": self.release_status,
            "hold_active": self.hold_active,
            "surviving_holds": list(self.surviving_holds),
            "restricted_sources_filtered": self.n_restricted_sources_filtered,
            "section_counts": {
                "total": self.total_canonical,
                "complete": self.n_complete,
                "draft": self.n_draft,
                "not_applicable": self.n_not_applicable,
                "not_run": self.n_not_run,
                "deferred": self.n_deferred,
                "missing": self.n_missing,
            },
        }
        if self.editorial_preparation is not None:
            result["editorial_preparation"] = self.editorial_preparation.model_dump(
                mode="json"
            )
        return result


_CONFIDENTIALITY_RANK: dict[ConfidentialityClass, int] = {
    ConfidentialityClass.PUBLIC: 0,
    ConfidentialityClass.INTERNAL: 1,
    ConfidentialityClass.CONFIDENTIAL: 2,
    ConfidentialityClass.RESTRICTED: 3,
}

_DISCLOSURE_STRICTNESS: dict[DisclosureAction, int] = {
    DisclosureAction.INCLUDE: 0,
    DisclosureAction.REFERENCE_ONLY: 1,
    DisclosureAction.REDACT: 2,
    DisclosureAction.OMIT: 3,
}


def _format_cp_summary(cps: Sequence[DeclaredConditionPrecedentGap]) -> str:
    """Format canonical CP counts across the full merged CP list."""
    if not cps:
        return "No conditions-precedent items declared"
    n_sat = sum(1 for c in cps if c.status == "satisfied")
    n_waived = sum(1 for c in cps if c.status == "waived")
    n_pending = sum(1 for c in cps if c.status == "pending")
    n_missing = sum(1 for c in cps if c.status == "missing")
    n_flagged = sum(1 for c in cps if c.status == "flagged")
    parts = [
        f"{n_sat} satisfied",
        f"{n_waived} waived",
        f"{n_pending} pending",
        f"{n_missing} missing",
    ]
    if n_flagged:
        parts.append(f"{n_flagged} flagged")
    return ", ".join(parts)


def _validate_package_surface_kpis(
    surface_kpis: Mapping[str, Mapping[str, float]],
    pkg: FeasibilityReportPackage,
) -> None:
    """Validate finiteness, cross-surface parity, and package output parity."""
    if not isinstance(surface_kpis, Mapping) or not surface_kpis:
        raise DbplEvidenceReadinessError(
            "surface_kpis must be a non-empty mapping when supplied"
        )
    pkg_outputs: Dict[str, float] = {}
    short_ids: Dict[str, set[str]] = {}
    for out_ref in pkg.output_register.records:
        if ":" in out_ref.output_id:
            short_key = out_ref.output_id.split(":")[-1]
            short_ids.setdefault(short_key, set()).add(out_ref.output_id)
        if out_ref.value is None:
            continue
        raw_val = out_ref.value.value
        try:
            num = float(raw_val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(num):
            continue
        if out_ref.output_id in pkg_outputs and not math.isclose(
            pkg_outputs[out_ref.output_id], num, rel_tol=1e-9, abs_tol=1e-9
        ):
            raise DbplEvidenceReadinessError(
                f"duplicate conflicting FeasibilityReportPackage output {out_ref.output_id!r}"
            )
        pkg_outputs[out_ref.output_id] = num

    validated_surfaces: list[tuple[str, Dict[str, float]]] = []
    for surface_name, metrics in surface_kpis.items():
        if not isinstance(metrics, Mapping) or not metrics:
            raise DbplEvidenceReadinessError(
                f"surface_kpis[{surface_name!r}] must be a non-empty mapping"
            )
        surface_vals: Dict[str, float] = {}
        for kpi_name, raw in metrics.items():
            if type(raw) is bool or not isinstance(raw, (int, float)):
                raise DbplEvidenceReadinessError(
                    f"surface_kpis[{surface_name!r}][{kpi_name!r}] must be a finite real number; got {raw!r}"
                )
            val = float(raw)
            if not math.isfinite(val):
                raise DbplEvidenceReadinessError(
                    f"surface_kpis[{surface_name!r}][{kpi_name!r}] must be finite; got {raw!r}"
                )
            surface_vals[kpi_name] = val
        validated_surfaces.append((surface_name, surface_vals))

    if len(validated_surfaces) >= 2:
        ref_name, ref_kpis = validated_surfaces[0]
        for other_name, other_kpis in validated_surfaces[1:]:
            all_keys = sorted(set(ref_kpis.keys()) | set(other_kpis.keys()))
            for key in all_keys:
                if key not in ref_kpis or key not in other_kpis:
                    raise DbplEvidenceReadinessError(
                        f"surface_kpis KPI {key!r} missing between {ref_name!r} and {other_name!r}"
                    )
                v1 = ref_kpis[key]
                v2 = other_kpis[key]
                if not math.isclose(v1, v2, rel_tol=1e-9, abs_tol=1e-9):
                    raise DbplEvidenceReadinessError(
                        f"surface_kpis cross-surface drift for {key!r} between "
                        f"{ref_name!r} ({v1}) and {other_name!r} ({v2})"
                    )

    for surface_name, surface_vals in validated_surfaces:
        for kpi_name, val in surface_vals.items():
            if kpi_name in pkg_outputs:
                expected_pkg_val: Optional[float] = pkg_outputs[kpi_name]
            elif kpi_name in short_ids:
                matches = short_ids[kpi_name]
                if len(matches) > 1:
                    colliding_ids = sorted(matches)
                    raise DbplEvidenceReadinessError(
                        f"ambiguous surface_kpis key {kpi_name!r} matches multiple "
                        f"FeasibilityReportPackage outputs {colliding_ids}; use full output_id"
                    )
                full_id = next(iter(matches))
                expected_pkg_val = pkg_outputs.get(full_id)
            else:
                expected_pkg_val = None

            if expected_pkg_val is not None and not math.isclose(
                val, expected_pkg_val, rel_tol=1e-9, abs_tol=1e-9
            ):
                raise DbplEvidenceReadinessError(
                    f"surface_kpis[{surface_name!r}][{kpi_name!r}]={val} disagrees "
                    f"with FeasibilityReportPackage output {expected_pkg_val}"
                )


def _verify_artifact_bytes_against_assembly(
    assembly_provenance: AssemblyProvenance,
    artifact_bytes: Mapping[str, bytes],
) -> None:
    """Verify every declared assembly input artifact against immutable byte payloads."""
    for (
        artifact_name,
        expected_sha,
    ) in assembly_provenance.input_artifact_digests.items():
        if artifact_name not in artifact_bytes:
            raise DbplEvidenceReadinessError(
                f"artifact_bytes missing declared assembly input {artifact_name!r}; "
                "cannot claim byte_verified"
            )
        actual_sha = sha256_bytes(artifact_bytes[artifact_name])
        if actual_sha != expected_sha:
            raise DbplEvidenceReadinessError(
                f"assembly input artifact {artifact_name!r} SHA-256 mismatch: "
                f"expected {expected_sha}, got {actual_sha}"
            )


def _derive_from_package(
    pkg: FeasibilityReportPackage,
    *,
    case_id: str,
    run_id: str,
    config_sha: str,
    artifact_bytes: Optional[Mapping[str, bytes]],
) -> tuple[
    tuple[AnnexSectionRow, ...],
    VerificationState,
    DeclaredReviewState,
    DeclaredHoldAndGradeState,
    DeclaredDistributionControl,
    tuple[DeclaredSourceReference, ...],
    tuple[DeclaredConditionPrecedentGap, ...],
    tuple[DeclaredEvidenceGap, ...],
]:
    """Extract and strictly validate readiness projections from a DBAY-FRC-001 package."""
    if pkg.identity.case_id != case_id:
        raise DbplEvidenceReadinessError(
            f"FeasibilityReportPackage case_id {pkg.identity.case_id!r} disagrees "
            f"with bound case_id {case_id!r}"
        )
    if pkg.identity.run_id != run_id:
        raise DbplEvidenceReadinessError(
            f"FeasibilityReportPackage run_id {pkg.identity.run_id!r} disagrees "
            f"with bound run_id {run_id!r}"
        )
    pkg_cfg_sha = pkg.run_manifest.resolved_config_digest.value.lower()
    if pkg_cfg_sha != config_sha:
        raise DbplEvidenceReadinessError(
            f"FeasibilityReportPackage config digest {pkg_cfg_sha!r} disagrees "
            f"with bound config_sha256 {config_sha!r}"
        )
    if (
        pkg.achieved_grade is not AchievedGrade.UNGRADED
        or pkg.grade_decision_id is not None
    ):
        raise DbplEvidenceReadinessError(
            "FeasibilityReportPackage cannot escalate achieved_grade beyond ungraded"
        )
    if pkg.package_release.status is not PackageReleaseStatus.HOLD:
        raise DbplEvidenceReadinessError(
            "FeasibilityReportPackage release_status cannot be authorized while HOLDs survive"
        )

    if artifact_bytes is not None:
        for artifact in pkg.artifact_manifest.records:
            if artifact.artifact_id not in artifact_bytes:
                raise DbplEvidenceReadinessError(
                    f"artifact_bytes missing package artifact {artifact.artifact_id!r}"
                )
            actual = sha256_bytes(artifact_bytes[artifact.artifact_id])
            expected = artifact.content_digest.value.lower()
            if actual != expected:
                raise DbplEvidenceReadinessError(
                    f"package artifact {artifact.artifact_id!r} SHA-256 mismatch: "
                    f"expected {expected}, got {actual}"
                )
        verification_state: VerificationState = "byte_verified"
    else:
        verification_state = "metadata_only"

    controls = pkg.distribution_register.records
    non_restricted = [
        c
        for c in controls
        if c.distribution_class is not ConfidentialityClass.RESTRICTED
    ]
    if not non_restricted:
        raise DbplEvidenceReadinessError(
            "FeasibilityReportPackage carries only restricted distribution controls"
        )
    min_rank = min(_CONFIDENTIALITY_RANK[c.distribution_class] for c in non_restricted)
    most_public = [
        c
        for c in non_restricted
        if _CONFIDENTIALITY_RANK[c.distribution_class] == min_rank
    ]
    if len(most_public) > 1:
        ids = sorted(c.distribution_id for c in most_public)
        raise DbplEvidenceReadinessError(
            "FeasibilityReportPackage carries ambiguous non-restricted distribution "
            f"controls at class {most_public[0].distribution_class.value!r}: {ids}"
        )
    selected_ctrl = most_public[0]
    if selected_ctrl.expiry_or_review_date < pkg.captured_at.date():
        raise DbplEvidenceReadinessError(
            f"distribution control {selected_ctrl.distribution_id!r} is expired"
        )
    try:
        check_no_hold_withdrawal(
            selected_ctrl.permitted_reliance, "package distribution permitted_reliance"
        )
    except ValueError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc
    distribution = DeclaredDistributionControl(
        distribution_id=selected_ctrl.distribution_id,
        distributable=True,
        distribution_class=selected_ctrl.distribution_class,
        intended_audience=", ".join(selected_ctrl.intended_audiences),
        permitted_reliance=selected_ctrl.permitted_reliance,
        redaction_policy=selected_ctrl.redaction_policy,
    )

    # Fold multi-artifact disclosure bindings per source_id via strictest-wins precedence.
    disclosure_by_source: Dict[str, DisclosureAction] = {}
    for binding in selected_ctrl.disclosure_bindings:
        existing = disclosure_by_source.get(binding.source_id)
        if (
            existing is None
            or _DISCLOSURE_STRICTNESS[binding.action] > _DISCLOSURE_STRICTNESS[existing]
        ):
            disclosure_by_source[binding.source_id] = binding.action

    sources = tuple(
        DeclaredSourceReference(
            source_id=src.source_id,
            title=src.title,
            section_ids=src.section_ids,
            confidentiality=src.confidentiality,
            publication_permitted=src.publication_permitted,
            locator=src.locator.url
            or src.locator.evidence_path
            or src.locator.pinpoint,
            content_sha256=(
                src.content_digest.value.lower()
                if src.content_digest is not None
                else None
            ),
            disclosure_action=disclosure_by_source.get(src.source_id),
            access_note=src.access_restrictions,
        )
        for src in pkg.source_register.records
    )

    findings_by_id = {f.finding_id: f for f in pkg.review_finding_register.records}
    open_blocking = sum(
        1 for f in findings_by_id.values() if f.status is FindingStatus.OPEN_BLOCKING
    )
    open_non_blocking = sum(
        1
        for f in findings_by_id.values()
        if f.status is FindingStatus.OPEN_NON_BLOCKING
    )
    reviews_by_id = {r.review_id: r for r in pkg.review_register.records}

    taxonomy = load_feasibility_taxonomy()
    def_by_name = {d.name: d for d in taxonomy.sections}
    artifacts_list = pkg.artifact_manifest.records
    default_art = artifacts_list[0] if artifacts_list else None

    rows: list[AnnexSectionRow] = []
    section_reviews: list[SectionReviewEntry] = []
    derived_gaps: list[DeclaredEvidenceGap] = []
    evidence_by_id = {e.evidence_id: e for e in pkg.evidence_register.records}
    limitations_by_id = {
        lim.limitation_id: lim for lim in pkg.limitation_register.records
    }

    for idx, sec in enumerate(pkg.sections, start=1):
        defn = def_by_name[sec.section_id]
        if sec.achieved_grade not in {
            SectionAchievedGrade.UNGRADED,
            SectionAchievedGrade.NOT_APPLICABLE,
        }:
            raise DbplEvidenceReadinessError(
                f"section {sec.section_id!r} cannot escalate achieved_grade to "
                f"{sec.achieved_grade.value!r}"
            )
        if sec.release_status is SectionReleaseStatus.AUTHORIZED:
            raise DbplEvidenceReadinessError(
                f"section {sec.section_id!r} cannot resolve release_status='authorized' "
                "while package HOLDs survive"
            )

        if sec.applicability is Applicability.NOT_APPLICABLE:
            disposition: AnnexSectionDisposition = "not_applicable"
            row_ver: RowVerificationState = "not_applicable"
            note = sec.applicability_reason
        elif sec.production_status is ProductionStatus.INTENTIONALLY_DEFERRED:
            disposition = "deferred"
            row_ver = "not_applicable"
            note = sec.summary
        elif sec.production_status in _NOT_RUN_PRODUCTION_STATUSES:
            disposition = (
                "missing"
                if sec.production_status is ProductionStatus.NOT_RUN_MISSING_INPUT
                and sec.evidence_status is EvidenceStatus.MISSING
                else "not_run"
            )
            row_ver = "not_applicable"
            note = sec.summary
        elif sec.production_status is ProductionStatus.COMPLETE:
            disposition = "complete"
            row_ver = verification_state
            note = sec.summary
        else:
            disposition = "draft"
            row_ver = verification_state
            note = sec.summary

        art_id = (
            default_art.artifact_id
            if default_art is not None and disposition in {"complete", "draft"}
            else None
        )
        art_sha = (
            default_art.content_digest.value.lower()
            if default_art is not None and disposition in {"complete", "draft"}
            else None
        )

        rows.append(
            AnnexSectionRow(
                position=idx,
                section=sec.section_id,
                title=defn.title,
                group=defn.group,
                disposition=disposition,
                verification_state=row_ver,
                review_status=sec.review_status,
                evidence_status=sec.evidence_status.value,
                artifact_id=art_id,
                artifact_sha256=art_sha,
                reason_or_note=note,
            )
        )

        sec_blocking = sum(
            1
            for r_id in sec.review_ids
            for f_id in reviews_by_id[r_id].finding_ids
            if findings_by_id[f_id].status is FindingStatus.OPEN_BLOCKING
        )
        section_reviews.append(
            SectionReviewEntry(
                section=sec.section_id,
                review_status=sec.review_status,
                open_blocking_findings=sec_blocking,
            )
        )

        if sec.evidence_status in _GAP_EVIDENCE_STATUSES:
            req_items: list[str] = [
                req_item
                for eid in sec.evidence_ids
                for req_item in (evidence_by_id[eid].required_external_item,)
                if req_item
            ]
            lim_notes = [limitations_by_id[lid].statement for lid in sec.limitation_ids]
            derived_gaps.append(
                DeclaredEvidenceGap(
                    section=sec.section_id,
                    item=(
                        ", ".join(req_items) if req_items else sec.evidence_status.value
                    ),
                    severity=(
                        "blocking"
                        if sec.evidence_status
                        in {
                            EvidenceStatus.MISSING,
                            EvidenceStatus.EXTERNAL_EVIDENCE_HOLD,
                        }
                        else "material"
                    ),
                    detail="; ".join(lim_notes) if lim_notes else sec.summary,
                )
            )

    review_statuses = {
        r.review_status for r in rows if r.disposition != "not_applicable"
    }
    if not review_statuses or ReviewStatus.NOT_REVIEWED in review_statuses:
        overall_rev = ReviewStatus.NOT_REVIEWED
    elif ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS in review_statuses:
        overall_rev = ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS
    elif ReviewStatus.INDEPENDENT_REVIEW_PENDING in review_statuses:
        overall_rev = ReviewStatus.INDEPENDENT_REVIEW_PENDING
    elif ReviewStatus.SELF_CHECKED in review_statuses:
        overall_rev = ReviewStatus.SELF_CHECKED
    elif review_statuses == {ReviewStatus.INDEPENDENTLY_ACCEPTED}:
        overall_rev = ReviewStatus.INDEPENDENTLY_ACCEPTED
    else:
        overall_rev = ReviewStatus.NOT_REVIEWED

    review_state = DeclaredReviewState(
        overall_status=overall_rev,
        declared_by=pkg.identity.report_id,
        summary=(
            f"Package {pkg.identity.report_id} review status: {overall_rev.value}; "
            f"open_blocking_findings={open_blocking}"
        ),
        open_blocking_findings=open_blocking,
        open_non_blocking_findings=open_non_blocking,
        section_reviews=tuple(section_reviews),
    )

    hold_state = DeclaredHoldAndGradeState(
        hold_active=True,
        surviving_holds=HOLD_UNION,
        target_grade=pkg.target_grade,
        achieved_grade=pkg.achieved_grade,
        release_status=pkg.package_release.status,
        approval_resolved=False,
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
    )

    cps = tuple(
        DeclaredConditionPrecedentGap(
            name=cond,
            workstream="package_release",
            status="pending",
            note=pkg.package_release.reason,
        )
        for cond in pkg.package_release.conditions
    )

    return (
        tuple(rows),
        verification_state,
        review_state,
        hold_state,
        distribution,
        sources,
        cps,
        tuple(derived_gaps),
    )


def _validate_and_filter_sources(
    sources: Sequence[DeclaredSourceReference],
    distribution: DeclaredDistributionControl,
) -> tuple[tuple[AnnexVisibleSource, ...], tuple[DeclaredSourceReference, ...]]:
    """Enforce distribution boundary and strip raw restricted references before render."""
    if distribution.distributable is not True:
        raise DbplEvidenceReadinessError(
            f"distribution {distribution.distribution_id!r} is marked non-distributable"
        )
    if distribution.distribution_class is ConfidentialityClass.RESTRICTED:
        raise DbplEvidenceReadinessError(
            f"distribution {distribution.distribution_id!r} has restricted distribution_class; "
            "refused at DBPL PDF output edge"
        )
    try:
        check_no_hold_withdrawal(
            distribution.permitted_reliance, "distribution.permitted_reliance"
        )
    except ValueError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc

    visible: list[AnnexVisibleSource] = []
    filtered: list[DeclaredSourceReference] = []
    dist_rank = _CONFIDENTIALITY_RANK[distribution.distribution_class]
    for src in sources:
        src_rank = _CONFIDENTIALITY_RANK[src.confidentiality]
        exceeds_ceiling = src_rank > dist_rank
        if (
            src.confidentiality is ConfidentialityClass.RESTRICTED or exceeds_ceiling
        ) and src.disclosure_action is DisclosureAction.INCLUDE:
            raise DbplEvidenceReadinessError(
                f"source {src.source_id!r} ({src.confidentiality.value}) exceeds "
                f"distribution_class={distribution.distribution_class.value!r} and "
                "cannot declare disclosure_action='include'"
            )
        if distribution.distribution_class is ConfidentialityClass.PUBLIC and (
            src.confidentiality is not ConfidentialityClass.PUBLIC
            or not src.publication_permitted
        ):
            if (
                src.disclosure_action is None
                or src.disclosure_action is DisclosureAction.INCLUDE
            ):
                raise DbplEvidenceReadinessError(
                    f"public distribution cannot include non-public source {src.source_id!r} "
                    "without explicit redact/omit/reference_only disclosure binding"
                )

        is_restricted = (
            exceeds_ceiling
            or src.confidentiality is ConfidentialityClass.RESTRICTED
            or not src.publication_permitted
            or src.disclosure_action
            in {
                DisclosureAction.REDACT,
                DisclosureAction.OMIT,
                DisclosureAction.REFERENCE_ONLY,
            }
        )
        if is_restricted:
            filtered.append(src)
            continue

        visible.append(
            AnnexVisibleSource(
                source_id=src.source_id,
                title=src.title,
                section_ids=src.section_ids,
                confidentiality=src.confidentiality,
                content_sha256=src.content_sha256,
            )
        )

    return tuple(visible), tuple(filtered)


def _validate_provenance_disclosure(
    provenance: AssemblyProvenance,
    rows: tuple[AnnexSectionRow, ...],
    visible_sources: tuple[AnnexVisibleSource, ...],
    filtered_sources: tuple[DeclaredSourceReference, ...],
    package: FeasibilityReportPackage | None,
) -> None:
    """Apply the annex's source disclosure decisions to provenance values."""
    artifact_ids = (
        *provenance.input_artifact_digests,
        *(r.artifact_id for r in rows if r.artifact_id),
    )
    try:
        validate_dbpl_artifact_ids(artifact_ids)
    except ProvenanceMismatchError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc

    identifiers = {
        value.strip().casefold()
        for src in filtered_sources
        for value in (src.source_id, src.title, src.access_note)
        if value.strip()
    }
    locators = {src.locator.strip().casefold() for src in filtered_sources}
    if package is not None:
        filtered_ids = {src.source_id for src in filtered_sources}
        for src in package.source_register.records:
            if src.source_id in filtered_ids:
                identifiers.add(src.document_or_dataset_id.casefold())
                locators.update(
                    value.casefold()
                    for value in (src.locator.url, src.locator.evidence_path)
                    if value
                )

    # A pinpoint is relative to its locator. A bare page or section number is
    # not a source identity and can legitimately occur in report metadata.
    payload = assembly_provenance_payload(provenance)
    metadata_fields = (
        "run_id",
        "scenario_variant",
        "model_version",
        "computed_at",
        "assembly_id",
        "assembler_version",
        "assembled_at",
    )
    values = (
        *artifact_ids,
        *(str(payload[field]) for field in metadata_fields),
        *(value for src in visible_sources for value in (src.source_id, src.title)),
    )
    values = tuple(value.casefold() for value in values)
    # Match identifier components inside a composite label without treating a
    # short identifier as a substring of unrelated words or version numbers.
    if any(
        re.search(rf"(?<![a-z0-9]){re.escape(identifier)}(?![a-z0-9])", value)
        for identifier in identifiers
        for value in values
    ) or any(
        (
            locator in value
            if "/" in locator or "\\" in locator
            else re.search(rf"(?<![a-z0-9]){re.escape(locator)}(?![a-z0-9])", value)
        )
        for locator in locators
        if locator
        for value in values
    ):
        raise DbplEvidenceReadinessError(
            "DBPL provenance contains a source reference withheld from this distribution"
        )

    withheld_fingerprints = {
        src.content_sha256.casefold()
        for src in filtered_sources
        if src.content_sha256 is not None
    }
    emitted_values = (
        *values,
        *(value.casefold() for value in payload.values() if isinstance(value, str)),
        *(digest.casefold() for digest in provenance.input_artifact_digests.values()),
        *(r.artifact_sha256.casefold() for r in rows if r.artifact_sha256),
        *(
            src.content_sha256.casefold()
            for src in visible_sources
            if src.content_sha256
        ),
    )
    if any(
        digest in value for digest in withheld_fingerprints for value in emitted_values
    ):
        raise DbplEvidenceReadinessError(
            "DBPL provenance would expose a withheld source fingerprint"
        )


def _validate_hold_and_grade(hold_state: DeclaredHoldAndGradeState) -> None:
    """Refuse HOLD weakening, grade escalation, or resolved approval."""
    if hold_state.hold_active is not True:
        raise DbplEvidenceReadinessError(
            "surviving HOLDs remain active; hold_active=False is refused"
        )
    missing_holds = [h for h in HOLD_UNION if h not in hold_state.surviving_holds]
    if missing_holds:
        raise DbplEvidenceReadinessError(
            f"surviving_holds missing required HOLD token(s): {missing_holds}"
        )
    if hold_state.achieved_grade is not AchievedGrade.UNGRADED:
        raise DbplEvidenceReadinessError(
            f"grade escalation refused: achieved_grade={hold_state.achieved_grade.value!r} "
            "(only 'ungraded' is permitted while HOLDs remain active)"
        )
    if hold_state.release_status is not PackageReleaseStatus.HOLD:
        raise DbplEvidenceReadinessError(
            f"approval/release escalation refused: release_status={hold_state.release_status.value!r}"
        )
    if hold_state.approval_resolved is not False:
        raise DbplEvidenceReadinessError(
            "approval resolution refused: approval_resolved=True is not permitted"
        )
    for token in HOLD_UNION:
        if token not in hold_state.non_reliance_notice:
            raise DbplEvidenceReadinessError(
                f"non_reliance_notice missing surviving HOLD token {token!r}"
            )
    try:
        check_no_hold_withdrawal(
            hold_state.non_reliance_notice, "hold_state.non_reliance_notice"
        )
    except ValueError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc


def _validate_review_consistency(
    review_state: DeclaredReviewState,
    rows: Sequence[AnnexSectionRow],
    verification_state: VerificationState,
) -> None:
    """Refuse forged review acceptance against missing/unverified sections or open blockers."""
    try:
        check_no_hold_withdrawal(review_state.summary, "review_state.summary")
    except ValueError as exc:
        raise DbplEvidenceReadinessError(str(exc)) from exc

    row_by_sec = {r.section: r for r in rows}
    if review_state.overall_status is ReviewStatus.INDEPENDENTLY_ACCEPTED:
        if review_state.open_blocking_findings > 0:
            raise DbplEvidenceReadinessError(
                "review_state cannot claim independently_accepted with open_blocking_findings > 0"
            )
        if verification_state != "byte_verified":
            raise DbplEvidenceReadinessError(
                "review_state cannot claim independently_accepted under metadata_only verification"
            )
        incomplete = [
            r.section
            for r in rows
            if r.disposition in {"missing", "not_run", "deferred", "draft"}
        ]
        if incomplete:
            raise DbplEvidenceReadinessError(
                "review_state cannot claim independently_accepted with non-complete "
                f"sections: {incomplete}"
            )
        for entry in review_state.section_reviews:
            if entry.open_blocking_findings > 0:
                raise DbplEvidenceReadinessError(
                    "review_state cannot claim independently_accepted while section "
                    f"{entry.section!r} has open_blocking_findings > 0"
                )
            row = row_by_sec[entry.section]
            if row.disposition == "not_applicable":
                if entry.review_status not in {
                    ReviewStatus.NOT_REQUIRED,
                    ReviewStatus.INDEPENDENTLY_ACCEPTED,
                }:
                    raise DbplEvidenceReadinessError(
                        "review_state cannot claim independently_accepted while "
                        f"not_applicable section {entry.section!r} has "
                        f"review_status={entry.review_status.value!r}"
                    )
            elif entry.review_status is not ReviewStatus.INDEPENDENTLY_ACCEPTED:
                raise DbplEvidenceReadinessError(
                    "review_state cannot claim independently_accepted while section "
                    f"{entry.section!r} has review_status={entry.review_status.value!r}"
                )

    for entry in review_state.section_reviews:
        row = row_by_sec[entry.section]
        if entry.review_status is ReviewStatus.INDEPENDENTLY_ACCEPTED:
            if entry.open_blocking_findings > 0:
                raise DbplEvidenceReadinessError(
                    f"section {entry.section!r} cannot claim independently_accepted "
                    "with open_blocking_findings > 0"
                )
            if verification_state != "byte_verified":
                raise DbplEvidenceReadinessError(
                    f"section {entry.section!r} cannot claim independently_accepted "
                    "under metadata_only verification"
                )
            if row.disposition != "complete":
                raise DbplEvidenceReadinessError(
                    f"section {entry.section!r} with disposition={row.disposition!r} "
                    "cannot claim independently_accepted"
                )
        if row.disposition == "not_applicable" and entry.open_blocking_findings > 0:
            raise DbplEvidenceReadinessError(
                f"not_applicable section {entry.section!r} cannot have open_blocking_findings > 0"
            )

    max_section_blocking = max(
        (e.open_blocking_findings for e in review_state.section_reviews),
        default=0,
    )
    if review_state.open_blocking_findings < max_section_blocking:
        raise DbplEvidenceReadinessError(
            "review_state.open_blocking_findings "
            f"({review_state.open_blocking_findings}) cannot be less than section "
            f"open_blocking_findings ({max_section_blocking})"
        )

    unproduced_forbidden_reviews = {
        ReviewStatus.SELF_CHECKED,
        ReviewStatus.INDEPENDENTLY_ACCEPTED,
        ReviewStatus.INDEPENDENT_REVIEW_COMPLETED_WITH_FINDINGS,
    }
    for row in rows:
        if row.disposition == "not_applicable":
            if row.review_status is not ReviewStatus.NOT_REQUIRED:
                raise DbplEvidenceReadinessError(
                    f"not_applicable section {row.section!r} must have "
                    f"review_status='not_required'; got {row.review_status.value!r}"
                )
        elif row.disposition in {"missing", "not_run", "deferred"}:
            if row.review_status in unproduced_forbidden_reviews:
                raise DbplEvidenceReadinessError(
                    f"unproduced section {row.section!r} (disposition={row.disposition!r}) "
                    f"cannot declare review_status={row.review_status.value!r}"
                )


def _merge_context_projections(
    annex: DbplEvidenceReadinessAnnex,
    report_context: Optional[ReportContext],
) -> DbplEvidenceReadinessAnnex:
    """Enrich CP/evidence-gap projections read-only from ReportContext without recomputing."""
    if report_context is None:
        return annex

    cps = list(annex.conditions_precedent)
    existing_cp_names = {c.name.strip() for c in cps}
    cp_summary = annex.cp_summary_line
    cp_block = getattr(report_context, "cp_checklist", None)
    if cp_block is not None:
        flagged_set = {
            str(x).strip() for x in getattr(cp_block, "flagged", ()) if str(x).strip()
        }
        for cp_row in cp_block.rows:
            cp_name = str(cp_row.name).strip()
            if cp_name and cp_name not in existing_cp_names:
                is_flagged = cp_name in flagged_set
                status: Literal[
                    "satisfied", "waived", "pending", "missing", "flagged"
                ] = (
                    "flagged"
                    if is_flagged
                    else (
                        cp_row.status
                        if cp_row.status in {"satisfied", "waived", "pending"}
                        else "flagged"
                    )
                )
                workstream = (cp_row.workstream or "").strip() or "Unclassified"
                base_note = (cp_row.waived_reason or cp_row.note or "").strip()
                if is_flagged:
                    flagged_note = (
                        "Flagged malformed or unrecognized item in scenario "
                        "conditions_precedent checklist"
                    )
                    if base_note:
                        note = (
                            f"{flagged_note} (raw status={cp_row.status!r}: "
                            f"{base_note})"
                        )
                    elif cp_row.status:
                        note = f"{flagged_note} (raw status={cp_row.status!r})"
                    else:
                        note = flagged_note
                else:
                    note = base_note
                cps.append(
                    DeclaredConditionPrecedentGap(
                        name=cp_name,
                        workstream=workstream,
                        status=status,
                        note=note,
                    )
                )
                existing_cp_names.add(cp_name)
        for missing_cp in cp_block.missing:
            missing_name = str(missing_cp).strip()
            if missing_name and missing_name not in existing_cp_names:
                cps.append(
                    DeclaredConditionPrecedentGap(
                        name=missing_name,
                        workstream="undeclared",
                        status="missing",
                        note="Not declared on scenario conditions_precedent checklist",
                    )
                )
                existing_cp_names.add(missing_name)
        for flagged_cp in getattr(cp_block, "flagged", ()):
            flagged_name = str(flagged_cp).strip()
            if flagged_name and flagged_name not in existing_cp_names:
                cps.append(
                    DeclaredConditionPrecedentGap(
                        name=flagged_name,
                        workstream="flagged",
                        status="flagged",
                        note=(
                            "Flagged malformed or unrecognized item in scenario "
                            "conditions_precedent checklist"
                        ),
                    )
                )
                existing_cp_names.add(flagged_name)
        cp_summary = _format_cp_summary(cps)

    gaps = list(annex.evidence_gaps)
    existing_gap_keys = {(g.section, g.item) for g in gaps}
    ev_block = getattr(report_context, "evidence", None)
    if ev_block is not None:
        for missing_item in ev_block.missing:
            key = ("evidence_register", str(missing_item))
            if key not in existing_gap_keys:
                gaps.append(
                    DeclaredEvidenceGap(
                        section="evidence_register",
                        item=str(missing_item),
                        severity="blocking",
                        detail="Material assumption missing from evidence_register",
                    )
                )
                existing_gap_keys.add(key)

    score_summary = annex.evidence_score_summary
    score_block = getattr(report_context, "evidence_score", None)
    if score_block is not None:
        score_summary = (
            f"Bankability evidence score: {score_block.score:.1f}/100 "
            f"({score_block.band}; {score_block.covered}/{score_block.total} "
            "material assumptions covered)"
        )

    return annex.model_copy(
        update={
            "conditions_precedent": tuple(cps),
            "cp_summary_line": cp_summary,
            "evidence_gaps": tuple(gaps),
            "evidence_score_summary": score_summary,
        }
    )


def _editorial_preparation_summary(
    data: DbplEvidenceReadinessInput,
) -> Optional[DbplEditorialPreparationSummary]:
    """Reuse canonical editorial verifiers after package/byte verification.

    Only aggregate counts and a digest of the supplied editorial input leave this
    boundary. No private claim references, blocker reasons or handover IDs render.
    """
    editorial = data.editorial_preparation
    if editorial is None:
        return None
    package = data.package
    if package is None or data.artifact_bytes is None:
        raise DbplEvidenceReadinessError(
            "editorial preparation requires a byte-verified FeasibilityReportPackage"
        )
    try:
        editorial = DbplEditorialPreparationInput.model_validate_json(
            editorial.model_dump_json()
        )
        receipt = verify_editorial_projection(
            package,
            editorial.projection,
            expected_digests=dict(editorial.expected_digests),
        )
        for artifact_id, digest in receipt.artifact_digests:
            if (
                data.assembly_provenance.input_artifact_digests.get(artifact_id)
                != digest
            ):
                raise ValueError(
                    "editorial artifact is not bound to assembly provenance"
                )
            if sha256_bytes(data.artifact_bytes[artifact_id]) != digest:
                raise ValueError(
                    "editorial artifact bytes disagree with independent pin"
                )
        claims = {
            claim.claim_id: claim.section_id for claim in package.claim_register.records
        }
        sections = {section.section_id: section for section in package.sections}
        for row in editorial.crosswalk.rows:
            if (
                row.claim_ref is not None
                and claims.get(row.claim_ref) != row.section_id
            ):
                raise ValueError(
                    "editorial crosswalk claim is missing or belongs to another section"
                )
            if (
                row.status == "not_applicable"
                and sections[row.section_id].applicability
                is not Applicability.NOT_APPLICABLE
            ):
                raise ValueError(
                    "editorial crosswalk cannot exclude an applicable section"
                )
        score = evaluate_editorial_scorecard(
            receipt, editorial.crosswalk, editorial.handover
        )
        return DbplEditorialPreparationSummary(
            input_sha256=sha256_bytes(editorial.model_dump_json().encode("utf-8")),
            register_artifact_bound=score.register_artifact_bound_count,
            register_held=score.register_held_count,
            register_pending=score.register_pending_count,
            register_not_applicable=score.register_not_applicable_count,
            section_skeleton_ready=score.section_skeleton_ready_count,
            section_held=score.section_held_count,
            section_pending=score.section_pending_count,
            section_not_applicable=score.section_not_applicable_count,
            declared_cold_start_status=score.cold_start_status,
            unresolved_blocker_count=len(score.unresolved_blockers),
        )
    except (ValueError, KeyError) as exc:
        raise DbplEvidenceReadinessError(
            "editorial preparation binding failed"
        ) from exc


def build_dbpl_evidence_readiness_annex(
    readiness_input: DbplEvidenceReadinessInput | Mapping[str, Any],
    *,
    scenario_variant: Optional[str] = None,
    run_manifest: Optional[Mapping[str, Any]] = None,
    scenario_config: Optional[Mapping[str, Any]] = None,
    report_context: Optional[ReportContext] = None,
    html_text: Optional[str] = None,
) -> DbplEvidenceReadinessAnnex:
    """Validate producer/section/run/assembly contracts and project the DBPL annex.

    Never starts an evaluation, invents a KPI, upgrades a grade, or resolves an approval.
    Refuses absent, inconsistent, wrong-case/run-digest, forged-completion, grade-escalated,
    or non-distributable inputs via :class:`DbplEvidenceReadinessError`.
    """
    if isinstance(readiness_input, Mapping):
        try:
            data = DbplEvidenceReadinessInput.model_validate(readiness_input)
        except ValueError as exc:
            raise DbplEvidenceReadinessError(
                f"Invalid evidence-readiness input: {exc}"
            ) from exc
    elif isinstance(readiness_input, DbplEvidenceReadinessInput):
        data = readiness_input
    else:
        raise DbplEvidenceReadinessError(
            "evidence_readiness_input must be DbplEvidenceReadinessInput or mapping; "
            f"got {type(readiness_input).__name__}"
        )

    prov = data.assembly_provenance
    orig = prov.original_run

    # Cross-check case/run/config identity against #2191 AssemblyProvenance.
    if orig.run_id != data.run_id:
        raise DbplEvidenceReadinessError(
            f"run_id {data.run_id!r} disagrees with assembly_provenance original_run.run_id "
            f"{orig.run_id!r}"
        )
    if orig.config_sha256 != data.config_sha256:
        raise DbplEvidenceReadinessError(
            f"config_sha256 {data.config_sha256!r} disagrees with assembly_provenance "
            f"original_run.config_sha256 {orig.config_sha256!r}"
        )
    if orig.scenario_variant != data.case_id:
        raise DbplEvidenceReadinessError(
            f"case_id {data.case_id!r} disagrees with assembly_provenance "
            f"original_run.scenario_variant {orig.scenario_variant!r}"
        )
    if scenario_variant is not None and scenario_variant.strip() != data.case_id:
        raise DbplEvidenceReadinessError(
            f"case_id {data.case_id!r} disagrees with active scenario_variant "
            f"{scenario_variant!r}"
        )

    if run_manifest is None and scenario_config is None:
        raise DbplEvidenceReadinessError(
            "run_manifest or scenario_config must be supplied to verify run identity"
        )
    if run_manifest is not None:
        if not isinstance(run_manifest, Mapping):
            raise DbplEvidenceReadinessError("run_manifest must be a mapping")
        manifest_run_id = run_manifest.get("run_id")
        if manifest_run_id is not None and str(manifest_run_id).strip() != data.run_id:
            raise DbplEvidenceReadinessError(
                f"run_manifest run_id {manifest_run_id!r} disagrees with {data.run_id!r}"
            )
    try:
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant=data.case_id,
            run_manifest=run_manifest,
            scenario_config=scenario_config,
        )
    except ProvenanceMismatchError as exc:
        raise DbplEvidenceReadinessError(f"Provenance binding failed: {exc}") from exc

    if report_context is not None:
        if report_context.scenario_variant != data.case_id:
            raise DbplEvidenceReadinessError(
                f"ReportContext scenario_variant {report_context.scenario_variant!r} "
                f"disagrees with case_id {data.case_id!r}"
            )
        if (
            report_context.assembly_provenance is not None
            and report_context.assembly_provenance != prov
        ):
            raise DbplEvidenceReadinessError(
                "ReportContext.assembly_provenance disagrees with evidence_readiness "
                "assembly_provenance"
            )
        if report_context.assembly_provenance is not None and html_text is not None:
            try:
                verify_surface_provenance_alignment(prov, html_text=html_text)
            except ProvenanceMismatchError as exc:
                raise DbplEvidenceReadinessError(
                    f"HTML assembly provenance mismatch: {exc}"
                ) from exc

    if data.artifact_bytes is not None:
        _verify_artifact_bytes_against_assembly(prov, data.artifact_bytes)

    taxonomy = load_feasibility_taxonomy()
    if data.package is None and not data.section_bindings:
        raise DbplEvidenceReadinessError(
            "evidence-readiness requires validated section_bindings or FeasibilityReportPackage"
        )

    for sec_name, claimed_grade in data.claimed_section_grades.items():
        if sec_name not in taxonomy.section_names:
            raise DbplEvidenceReadinessError(
                f"claimed_section_grades names unknown section {sec_name!r}"
            )
        if claimed_grade not in {
            SectionAchievedGrade.UNGRADED,
            SectionAchievedGrade.NOT_APPLICABLE,
        }:
            raise DbplEvidenceReadinessError(
                f"section {sec_name!r} grade escalation refused: {claimed_grade.value!r}"
            )

    if data.package is not None:
        conflicting: list[str] = []
        if data.review_state is not None:
            conflicting.append("review_state")
        if data.hold_state is not None:
            conflicting.append("hold_state")
        if data.distribution is not None:
            conflicting.append("distribution")
        if data.sources:
            conflicting.append("sources")
        if data.conditions_precedent:
            conflicting.append("conditions_precedent")
        if data.evidence_gaps:
            conflicting.append("evidence_gaps")
        if data.section_bindings:
            conflicting.append("section_bindings")
        if data.deferred_sections:
            conflicting.append("deferred_sections")
        if data.completeness_binding is not None:
            conflicting.append("completeness_binding")
        if conflicting:
            raise DbplEvidenceReadinessError(
                "cannot combine FeasibilityReportPackage with caller override field(s): "
                f"{conflicting}; package-derived truth is authoritative"
            )
        if data.surface_kpis is not None:
            _validate_package_surface_kpis(data.surface_kpis, data.package)

        (
            rows,
            verification_state,
            pkg_review,
            pkg_hold,
            pkg_dist,
            pkg_sources,
            pkg_cps,
            pkg_gaps,
        ) = _derive_from_package(
            data.package,
            case_id=data.case_id,
            run_id=data.run_id,
            config_sha=data.config_sha256,
            artifact_bytes=data.artifact_bytes,
        )
        review_state = pkg_review
        hold_state = pkg_hold
        distribution = pkg_dist
        sources = pkg_sources
        cps = pkg_cps
        gaps = pkg_gaps
    else:
        if data.review_state is None:
            raise DbplEvidenceReadinessError(
                "declared review_state is required when FeasibilityReportPackage is absent"
            )
        if data.hold_state is None:
            raise DbplEvidenceReadinessError(
                "declared hold_state is required when FeasibilityReportPackage is absent"
            )
        if data.distribution is None:
            raise DbplEvidenceReadinessError(
                "declared distribution control is required when FeasibilityReportPackage is absent"
            )

        try:
            computed_binding = bind_feasibility_completeness_to_artifacts(
                run_id=data.run_id,
                config_sha256=data.config_sha256,
                bindings=data.section_bindings,
                hold_active=data.hold_state.hold_active,
                artifact_bytes=data.artifact_bytes,
                surface_kpis=data.surface_kpis,
                enforce=True,
            )
        except FeasibilitySectionsError as exc:
            raise DbplEvidenceReadinessError(
                f"Section artifact binding failed closed: {exc}"
            ) from exc

        if data.completeness_binding is not None:
            cb = data.completeness_binding
            if not cb.is_clean:
                raise DbplEvidenceReadinessError(
                    "supplied completeness_binding contains unresolved findings"
                )
            if (
                cb.run_id != computed_binding.run_id
                or cb.config_sha256 != computed_binding.config_sha256
                or cb.hold_active != computed_binding.hold_active
                or cb.total_canonical != computed_binding.total_canonical
                or cb.n_complete != computed_binding.n_complete
                or cb.n_draft != computed_binding.n_draft
                or cb.n_not_applicable != computed_binding.n_not_applicable
                or cb.n_not_run != computed_binding.n_not_run
                or cb.n_missing != computed_binding.n_missing
                or cb.missing_sections != computed_binding.missing_sections
                or cb.not_run_sections != computed_binding.not_run_sections
                or cb.kpi_parity_checked != computed_binding.kpi_parity_checked
            ):
                raise DbplEvidenceReadinessError(
                    "supplied completeness_binding disagrees with validated section_bindings"
                )

        # Verify section artifact digests align with #2191 assembly provenance when shared.
        for b in data.section_bindings:
            if (
                b.artifact_id
                and b.artifact_sha256
                and b.artifact_id in prov.input_artifact_digests
            ):
                expected_art_sha = prov.input_artifact_digests[b.artifact_id]
                if b.artifact_sha256.strip().lower() != expected_art_sha:
                    raise DbplEvidenceReadinessError(
                        f"section {b.section!r} artifact {b.artifact_id!r} digest "
                        "disagrees with assembly_provenance.input_artifact_digests"
                    )

        deferred_map: Dict[str, DeferredSectionDisposition] = {}
        for d in data.deferred_sections:
            if d.section in deferred_map:
                raise DbplEvidenceReadinessError(
                    f"duplicate deferred_sections entry for {d.section!r}"
                )
            deferred_map[d.section] = d

        bindings_by_sec = {b.section: b for b in data.section_bindings}
        overlap = sorted(set(deferred_map) & set(bindings_by_sec))
        for sec_name in overlap:
            if bindings_by_sec[sec_name].status != "missing":
                raise DbplEvidenceReadinessError(
                    f"section {sec_name!r} cannot be both deferred and "
                    f"{bindings_by_sec[sec_name].status!r}"
                )

        verification_state = (
            "byte_verified" if data.artifact_bytes is not None else "metadata_only"
        )
        review_by_sec = {r.section: r for r in data.review_state.section_reviews}

        built_rows: list[AnnexSectionRow] = []
        built_gaps: list[DeclaredEvidenceGap] = list(data.evidence_gaps)
        existing_gap_keys = {(g.section, g.item) for g in built_gaps}

        for idx, defn in enumerate(taxonomy.sections, start=1):
            sec = defn.name
            if sec in deferred_map:
                sec_disposition: AnnexSectionDisposition = "deferred"
            elif sec not in bindings_by_sec or bindings_by_sec[sec].status == "missing":
                sec_disposition = "missing"
            else:
                sec_disposition = bindings_by_sec[sec].status

            if sec in review_by_sec:
                sec_review = review_by_sec[sec].review_status
            elif sec_disposition == "not_applicable":
                sec_review = ReviewStatus.NOT_REQUIRED
            elif sec_disposition in {"missing", "not_run", "deferred"}:
                sec_review = ReviewStatus.NOT_REVIEWED
            else:
                sec_review = data.review_state.overall_status
            if sec in deferred_map:
                d_rec = deferred_map[sec]
                note = d_rec.reason
                if d_rec.decision_ref:
                    note = f"{note} (ref: {d_rec.decision_ref})"
                built_rows.append(
                    AnnexSectionRow(
                        position=idx,
                        section=sec,
                        title=defn.title,
                        group=defn.group,
                        disposition="deferred",
                        verification_state="not_applicable",
                        review_status=sec_review,
                        evidence_status="deferred",
                        reason_or_note=note,
                    )
                )
                if (sec, "deferred") not in existing_gap_keys:
                    built_gaps.append(
                        DeclaredEvidenceGap(
                            section=sec,
                            item="deferred",
                            severity="material",
                            detail=note,
                        )
                    )
                continue

            if sec not in bindings_by_sec or bindings_by_sec[sec].status == "missing":
                reason = (
                    bindings_by_sec[sec].reason.strip()
                    if sec in bindings_by_sec and bindings_by_sec[sec].reason.strip()
                    else "No bound section evidence record supplied"
                )
                built_rows.append(
                    AnnexSectionRow(
                        position=idx,
                        section=sec,
                        title=defn.title,
                        group=defn.group,
                        disposition="missing",
                        verification_state="not_applicable",
                        review_status=sec_review,
                        evidence_status="missing",
                        reason_or_note=reason,
                    )
                )
                if (sec, "missing_section") not in existing_gap_keys:
                    built_gaps.append(
                        DeclaredEvidenceGap(
                            section=sec,
                            item="missing_section",
                            severity="blocking",
                            detail=reason,
                        )
                    )
                continue

            binding = bindings_by_sec[sec]
            if binding.status == "not_applicable":
                built_rows.append(
                    AnnexSectionRow(
                        position=idx,
                        section=sec,
                        title=defn.title,
                        group=defn.group,
                        disposition="not_applicable",
                        verification_state="not_applicable",
                        review_status=sec_review,
                        evidence_status="not_required",
                        reason_or_note=binding.reason,
                    )
                )
            elif binding.status == "not_run":
                built_rows.append(
                    AnnexSectionRow(
                        position=idx,
                        section=sec,
                        title=defn.title,
                        group=defn.group,
                        disposition="not_run",
                        verification_state="not_applicable",
                        review_status=sec_review,
                        evidence_status="not_run",
                        reason_or_note=binding.reason,
                    )
                )
                if (sec, "not_run") not in existing_gap_keys:
                    built_gaps.append(
                        DeclaredEvidenceGap(
                            section=sec,
                            item="not_run",
                            severity="material",
                            detail=binding.reason,
                        )
                    )
            else:
                # complete or draft
                art_sha = (
                    binding.artifact_sha256.strip().lower()
                    if binding.artifact_sha256
                    else None
                )
                built_rows.append(
                    AnnexSectionRow(
                        position=idx,
                        section=sec,
                        title=defn.title,
                        group=defn.group,
                        disposition=binding.status,
                        verification_state=verification_state,
                        review_status=sec_review,
                        evidence_status=(
                            "substantive_bound"
                            if binding.has_substantive_evidence
                            else "limited"
                        ),
                        artifact_id=binding.artifact_id,
                        artifact_sha256=art_sha,
                        reason_or_note=binding.reason,
                    )
                )

        rows = tuple(built_rows)
        review_state = data.review_state
        hold_state = data.hold_state
        distribution = data.distribution
        sources = data.sources
        cps = data.conditions_precedent
        gaps = tuple(built_gaps)

    if (
        data.claimed_verification_state is not None
        and data.claimed_verification_state != verification_state
    ):
        raise DbplEvidenceReadinessError(
            f"claimed_verification_state={data.claimed_verification_state!r} disagrees "
            f"with actual verification_state={verification_state!r}"
        )

    _validate_hold_and_grade(hold_state)
    _validate_review_consistency(review_state, rows, verification_state)
    visible_sources, filtered_sources = _validate_and_filter_sources(
        sources, distribution
    )
    _validate_provenance_disclosure(
        prov, rows, visible_sources, filtered_sources, data.package
    )

    n_complete = sum(1 for r in rows if r.disposition == "complete")
    n_draft = sum(1 for r in rows if r.disposition == "draft")
    n_na = sum(1 for r in rows if r.disposition == "not_applicable")
    n_not_run = sum(1 for r in rows if r.disposition == "not_run")
    n_deferred = sum(1 for r in rows if r.disposition == "deferred")
    n_missing = sum(1 for r in rows if r.disposition == "missing")

    cp_summary = _format_cp_summary(cps)

    annex = DbplEvidenceReadinessAnnex(
        case_id=data.case_id,
        run_id=data.run_id,
        computed_at=orig.computed_at,
        model_version=orig.model_version,
        config_sha256=data.config_sha256,
        source_digest=orig.source_digest,
        assembly_id=prov.assembly_id,
        assembled_at=prov.assembled_at,
        assembler_version=prov.assembler_version,
        assembly_method=prov.assembly_method,
        is_replay=prov.is_replay,
        assembly_provenance=prov,
        input_artifact_digests=tuple(sorted(prov.input_artifact_digests.items())),
        verification_state=verification_state,
        total_canonical=len(taxonomy.section_names),
        n_complete=n_complete,
        n_draft=n_draft,
        n_not_applicable=n_na,
        n_not_run=n_not_run,
        n_deferred=n_deferred,
        n_missing=n_missing,
        sections=rows,
        review_state=review_state,
        target_grade=hold_state.target_grade,
        achieved_grade="ungraded",
        release_status="hold",
        approval_resolved=False,
        hold_active=True,
        surviving_holds=hold_state.surviving_holds,
        non_reliance_notice=hold_state.non_reliance_notice,
        distribution=distribution,
        visible_sources=visible_sources,
        n_restricted_sources_filtered=len(filtered_sources),
        conditions_precedent=tuple(cps),
        cp_summary_line=cp_summary,
        evidence_gaps=tuple(gaps),
        editorial_preparation=_editorial_preparation_summary(data),
    )
    return enrich_annex_with_report_context(annex, report_context)


def enrich_annex_with_report_context(
    annex: DbplEvidenceReadinessAnnex,
    report_context: Optional[ReportContext],
    *,
    html_text: Optional[str] = None,
) -> DbplEvidenceReadinessAnnex:
    """Bind optional read-only ``ReportContext`` CPs/gaps and verify HTML provenance."""
    if report_context is not None:
        if report_context.scenario_variant != annex.case_id:
            raise DbplEvidenceReadinessError(
                f"ReportContext scenario_variant {report_context.scenario_variant!r} "
                f"disagrees with annex case_id {annex.case_id!r}"
            )
        if report_context.assembly_provenance is not None:
            ap = report_context.assembly_provenance
            if ap != annex.assembly_provenance:
                raise DbplEvidenceReadinessError(
                    "ReportContext.assembly_provenance disagrees with annex binding"
                )
            if html_text is not None:
                try:
                    verify_surface_provenance_alignment(ap, html_text=html_text)
                except ProvenanceMismatchError as exc:
                    raise DbplEvidenceReadinessError(
                        f"HTML assembly provenance mismatch: {exc}"
                    ) from exc
    return _merge_context_projections(annex, report_context)


_ANNEX_HTML_TEMPLATE = """\
<div class="dbpl-annex" data-dutchbay-evidence-readiness-schema="{{ annex.schema_id }}" data-dutchbay-evidence-readiness-version="{{ annex.contract_version }}">
  <h2>{{ heading }}</h2>
  <p class="dbpl-lede">
    Evidence-readiness status for case <span class="dbpl-id">{{ annex.case_id }}</span>
    (verification: <strong>{{ annex.verification_state }}</strong>;
    target grade: <strong>{{ annex.target_grade.value }}</strong>;
    achieved grade: <strong>{{ annex.achieved_grade }}</strong>;
    release status: <strong>{{ annex.release_status }}</strong>;
    surviving HOLDs: <strong>{{ annex.surviving_holds | join(", ") }}</strong>).
  </p>

  <h3>1. Source, Run, Config &amp; Assembly Binding</h3>
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Binding field</th><th scope="col">Bound value</th></tr></thead>
    <tbody>
      <tr><td>Case ID</td><td><span class="dbpl-id">{{ annex.case_id }}</span></td></tr>
      <tr><td>Run ID</td><td><span class="dbpl-id">{{ annex.run_id }}</span></td></tr>
      <tr><td>Computed at</td><td>{{ annex.computed_at }}</td></tr>
      <tr><td>Model version</td><td>{{ annex.model_version }}</td></tr>
      <tr><td>Scenario config SHA-256</td><td><span class="dbpl-hash">{{ annex.config_sha256 }}</span></td></tr>
      <tr><td>Source digest</td><td>{% if annex.source_digest %}<span class="dbpl-hash">{{ annex.source_digest }}</span>{% else %}&mdash;{% endif %}</td></tr>
      <tr><td>Assembly ID</td><td><span class="dbpl-id">{{ annex.assembly_id }}</span></td></tr>
      <tr><td>Assembled at</td><td>{{ annex.assembled_at }}</td></tr>
      <tr><td>Assembler / method</td><td>{{ annex.assembler_version }} / {{ annex.assembly_method }}{% if annex.is_replay %} (replay){% endif %}</td></tr>
      <tr><td>Verification state</td><td><strong>{{ annex.verification_state }}</strong>{% if annex.verification_state == "metadata_only" %} (metadata digests checked; raw bytes not verified at PDF edge){% else %} (SHA-256 digests verified against immutable bytes){% endif %}</td></tr>
      <tr><td>Distribution boundary</td><td>{{ annex.distribution.distribution_id }} ({{ annex.distribution.distribution_class.value }}; audience: {{ annex.distribution.intended_audience }})</td></tr>
      <tr><td>Restricted source filter</td><td>{{ annex.n_restricted_sources_filtered }} restricted/non-public source reference(s) filtered prior to render</td></tr>
    </tbody>
  </table>
  </div>

  {% if annex.input_artifact_digests %}
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Input artifact</th><th scope="col">SHA-256 digest</th></tr></thead>
    <tbody>
      {% for name, digest in annex.input_artifact_digests %}
      <tr><td>{{ name }}</td><td><span class="dbpl-hash">{{ digest }}</span></td></tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
  {% endif %}

  {% if annex.visible_sources %}
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Permitted source ID</th><th scope="col">Title</th><th scope="col">Class</th><th scope="col">Content SHA-256</th></tr></thead>
    <tbody>
      {% for src in annex.visible_sources %}
      <tr>
        <td><span class="dbpl-id">{{ src.source_id }}</span></td>
        <td>{{ src.title }}</td>
        <td>{{ src.confidentiality.value }}</td>
        <td>{% if src.content_sha256 %}<span class="dbpl-hash">{{ src.content_sha256 }}</span>{% else %}&mdash;{% endif %}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
  {% endif %}

  <h3>2. Canonical 20-Section Readiness &amp; Disposition Register</h3>
  <p>
    Canonical 20-section taxonomy coverage:
    <strong>{{ annex.n_complete }} complete</strong>,
    {{ annex.n_draft }} draft,
    {{ annex.n_not_applicable }} not_applicable,
    {{ annex.n_not_run }} not_run,
    {{ annex.n_deferred }} deferred,
    {{ annex.n_missing }} missing
    (of {{ annex.total_canonical }} canonical sections).
  </p>
  {% if compact_mode %}
  <p>
    <em>Automated-run compact disposition rollup:</em> all {{ annex.total_canonical }} canonical
    feasibility sections share the uniform automated unreviewed <strong>missing</strong>
    disposition (<code>{{ annex.review_state.declared_by }}</code>); grouped below by canonical
    taxonomy group rather than repeating {{ annex.total_canonical }} identical missing-artifact rows.
  </p>
  <table>
    <thead>
      <tr>
        <th scope="col">Taxonomy group</th>
        <th scope="col" class="num">Count</th>
        <th scope="col">Canonical sections</th>
        <th scope="col">Disposition &amp; review</th>
        <th scope="col">Shared automated-run note</th>
      </tr>
    </thead>
    <tbody>
      {% for grp in group_rollup %}
      <tr class="dbpl-emphasis">
        <td><strong>{{ grp.group }}</strong></td>
        <td class="num">{{ grp.count }}</td>
        <td>{{ grp.section_summary }}</td>
        <td><strong>missing</strong> (not_applicable)<br>not_reviewed / missing</td>
        <td>{{ grp.note }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <table>
    <thead>
      <tr>
        <th scope="col" class="num">#</th>
        <th scope="col">Canonical section &amp; group</th>
        <th scope="col">Disposition &amp; verification</th>
        <th scope="col">Review &amp; evidence status</th>
        <th scope="col">Artifact / Note</th>
      </tr>
    </thead>
    <tbody>
      {% for row in annex.sections %}
      <tr{% if row.disposition in ("missing", "not_run", "deferred") %} class="dbpl-emphasis"{% endif %}>
        <td class="num">{{ row.position }}</td>
        <td>{{ row.title }}<br><span class="dbpl-id">{{ row.section }}</span> ({{ row.group }})</td>
        <td><strong>{{ row.disposition }}</strong><br>{{ row.verification_state }}</td>
        <td>{{ row.review_status.value }}<br>{{ row.evidence_status }}</td>
        <td>{% if row.artifact_id %}<span class="dbpl-id">{{ row.artifact_id }}</span>{% if row.artifact_sha256 %} (<span class="dbpl-hash">{{ row.artifact_sha256[:12] }}</span>){% endif %}{% if row.reason_or_note %}<br>{{ row.reason_or_note }}{% endif %}{% else %}{{ row.reason_or_note or "—" }}{% endif %}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}

  <h3>3. Declared Review State, Grade Ceiling &amp; Surviving HOLDs</h3>
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Governance axis</th><th scope="col">Declared posture</th></tr></thead>
    <tbody>
      <tr><td>Overall review state</td><td><strong>{{ annex.review_state.overall_status.value }}</strong></td></tr>
      <tr><td>Declared by</td><td>{{ annex.review_state.declared_by }}</td></tr>
      <tr><td>Review summary</td><td>{{ annex.review_state.summary }}</td></tr>
      <tr><td>Open review findings</td><td>{{ annex.review_state.open_blocking_findings }} blocking, {{ annex.review_state.open_non_blocking_findings }} non-blocking</td></tr>
      <tr><td>Target / achieved grade</td><td>{{ annex.target_grade.value }} / <strong>{{ annex.achieved_grade }}</strong></td></tr>
      <tr><td>Release &amp; approval</td><td><strong>{{ annex.release_status }}</strong> (approval_resolved={{ annex.approval_resolved }})</td></tr>
      <tr><td>Surviving HOLDs</td><td><strong>{{ annex.surviving_holds | join(", ") }}</strong></td></tr>
      <tr><td>Non-reliance notice</td><td>{{ annex.non_reliance_notice }}</td></tr>
    </tbody>
  </table>
  </div>

  <h3>4. Conditions Precedent &amp; Evidence Gaps</h3>
  <p>Conditions precedent summary: {{ annex.cp_summary_line }}.</p>
  {% if annex.evidence_score_summary %}
  <p>{{ annex.evidence_score_summary }}</p>
  {% endif %}
  {% if annex.conditions_precedent %}
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Condition</th><th scope="col">Workstream</th><th scope="col">Status</th><th scope="col">Note</th></tr></thead>
    <tbody>
      {% for cp in annex.conditions_precedent %}
      <tr>
        <td>{{ cp.name }}</td>
        <td>{{ cp.workstream }}</td>
        <td><strong>{{ cp.status }}</strong></td>
        <td>{{ cp.note or "—" }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
  {% endif %}
  {% if rendered_gaps %}
  <div class="dbpl-keep">
  <table>
    <thead><tr><th scope="col">Section</th><th scope="col">Evidence gap</th><th scope="col">Severity</th><th scope="col">Detail</th></tr></thead>
    <tbody>
      {% for gap in rendered_gaps %}
      <tr>
        <td><span class="dbpl-id">{{ gap.section }}</span></td>
        <td>{{ gap.item }}</td>
        <td><strong>{{ gap.severity }}</strong></td>
        <td>{{ gap.detail }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  </div>
  {% else %}
  <p>No unresolved evidence gaps declared for this assembly.</p>
  {% endif %}
  {% if annex.editorial_preparation is not none %}
  {% set editorial = annex.editorial_preparation %}
  <h3>5. Editorial preparation (held; not independently qualified)</h3>
  <p>Register dispositions: {{ editorial.register_artifact_bound }} artifact-bound,
    {{ editorial.register_held }} held, {{ editorial.register_pending }} pending,
    {{ editorial.register_not_applicable }} not applicable (of {{ editorial.register_total }}).</p>
  <p>Section skeletons: {{ editorial.section_skeleton_ready }} ready,
    {{ editorial.section_held }} held, {{ editorial.section_pending }} pending,
    {{ editorial.section_not_applicable }} not applicable (of {{ editorial.section_total }}).</p>
  <p>Declared cold-start status: {{ editorial.declared_cold_start_status }};
    {{ editorial.unresolved_blocker_count }} declared blockers.
    Preparation only; qualification not evaluated; no Report Writer GO or release authorization.</p>
  <p>Editorial input SHA-256: <span class="dbpl-hash">{{ editorial.input_sha256 }}</span></p>
  {% endif %}
</div>
"""


_AUTOMATED_PIPELINE_DECLARER = "pipeline:run_full_pipeline_v14"


def _is_uniform_automated_missing_run(annex: DbplEvidenceReadinessAnnex) -> bool:
    """Return True iff the annex is a uniform automated 20/20-missing pipeline run (#3039)."""
    if annex.review_state.declared_by != _AUTOMATED_PIPELINE_DECLARER:
        return False
    if annex.review_state.overall_status != ReviewStatus.NOT_REVIEWED:
        return False
    if (
        annex.review_state.open_blocking_findings != 0
        or annex.review_state.open_non_blocking_findings != 0
    ):
        return False
    if annex.visible_sources or annex.editorial_preparation is not None:
        return False
    if annex.n_missing != annex.total_canonical or not annex.sections:
        return False
    first_note = annex.sections[0].reason_or_note or ""
    return all(
        row.disposition == "missing"
        and row.verification_state == "not_applicable"
        and row.review_status == ReviewStatus.NOT_REVIEWED
        and row.evidence_status == "missing"
        and row.artifact_id is None
        and (row.reason_or_note or "") == first_note
        for row in annex.sections
    )


def _build_compact_group_rollup(
    annex: DbplEvidenceReadinessAnnex,
) -> tuple[list[dict[str, Any]], tuple[Any, ...]]:
    """Group uniform automated missing sections by taxonomy group and collapse section gaps."""
    groups_in_order: list[str] = []
    by_group: dict[str, list[AnnexSectionRow]] = {}
    for row in annex.sections:
        if row.group not in by_group:
            groups_in_order.append(row.group)
            by_group[row.group] = []
        by_group[row.group].append(row)

    shared_note = (annex.sections[0].reason_or_note or "—") if annex.sections else "—"
    rollup: list[dict[str, Any]] = []
    for grp in groups_in_order:
        rows = by_group[grp]
        items = ", ".join(f"#{r.position} {r.section}" for r in rows)
        rollup.append(
            {
                "group": grp,
                "count": len(rows),
                "section_summary": items,
                "note": shared_note,
            }
        )

    canonical_sec_set = {r.section for r in annex.sections}
    missing_sec_gaps = [
        g
        for g in annex.evidence_gaps
        if g.section in canonical_sec_set and g.item == "missing_section"
    ]
    other_gaps = [
        g
        for g in annex.evidence_gaps
        if not (g.section in canonical_sec_set and g.item == "missing_section")
    ]
    rendered_gaps: list[Any] = []
    if len(missing_sec_gaps) == annex.total_canonical:
        rendered_gaps.append(
            {
                "section": f"all_{annex.total_canonical}_canonical_sections",
                "item": (
                    f"missing_section ({annex.total_canonical}/{annex.total_canonical} "
                    "uniform automated-run gap)"
                ),
                "severity": "blocking",
                "detail": missing_sec_gaps[0].detail,
            }
        )
        rendered_gaps.extend(other_gaps)
    else:
        rendered_gaps = list(annex.evidence_gaps)

    return rollup, tuple(rendered_gaps)


def render_dbpl_evidence_readiness_annex_html(
    annex: DbplEvidenceReadinessAnnex,
    *,
    compact_automated_missing: bool = True,
) -> str:
    """Render a validated :class:`DbplEvidenceReadinessAnnex` to autoescaped HTML.

    Intended to be embedded into the DBPL print body before ``to_dbpl_print_html``
    applies house heading classes, per-section F-5 caveat bands, table classes,
    and ADB table source notes. When ``compact_automated_missing`` is ``True``
    (default) and the annex represents an automated ``pipeline:run_full_pipeline_v14``
    run with uniform 20/20 missing unreviewed sections, Section 2 renders a concise
    taxonomy-group rollup and Section 4 collapses the 20 identical
    ``missing_section`` rows into a single blocking rollup row (#3039).
    """
    _require_literal_bool(
        compact_automated_missing, f"{_PREFIX}.compact_automated_missing"
    )
    if not isinstance(annex, DbplEvidenceReadinessAnnex):
        raise DbplEvidenceReadinessError(
            "annex must be a DbplEvidenceReadinessAnnex instance"
        )
    # Defense-in-depth against model_construct() bypassing validators.
    if not annex.hold_active or not set(HOLD_UNION) <= set(annex.surviving_holds):
        raise DbplEvidenceReadinessError("cannot render annex without surviving HOLDs")
    if (
        annex.achieved_grade != "ungraded"
        or annex.release_status != "hold"
        or annex.approval_resolved
    ):
        raise DbplEvidenceReadinessError(
            "cannot render annex with escalated grade or resolved approval"
        )
    if (
        tuple(r.section for r in annex.sections)
        != load_feasibility_taxonomy().section_names
    ):
        raise DbplEvidenceReadinessError(
            "cannot render annex with non-canonical section order"
        )
    if annex.editorial_preparation is not None:
        try:
            DbplEditorialPreparationSummary.model_validate_json(
                annex.editorial_preparation.model_dump_json()
            )
        except ValueError as exc:
            raise DbplEvidenceReadinessError(
                "invalid editorial preparation summary"
            ) from exc
    compact_mode = bool(
        compact_automated_missing and _is_uniform_automated_missing_run(annex)
    )
    if compact_mode:
        group_rollup, rendered_gaps = _build_compact_group_rollup(annex)
    else:
        group_rollup = []
        rendered_gaps = annex.evidence_gaps
    env = Environment(
        loader=BaseLoader(),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.from_string(_ANNEX_HTML_TEMPLATE)
    return template.render(
        annex=annex,
        heading=ANNEX_HEADING,
        compact_mode=compact_mode,
        group_rollup=group_rollup,
        rendered_gaps=rendered_gaps,
    )
