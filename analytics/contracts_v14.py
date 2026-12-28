"""DutchBay v14 analytics contracts.

This module is the backward-compatible source of truth for v14 analytics
contracts. It deliberately uses dataclasses for the current compatibility
repair because the canonical pipeline serializes ScenarioResult with
``dataclasses.asdict``. A later migration can move these contracts into the
``analytics.contracts`` package as Pydantic models once the pipeline serializer
supports both dataclasses and Pydantic objects.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Literal, Mapping, TypeAlias, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictStr,
    field_validator,
    model_validator,
)

from analytics.feasibility_report_contract import (
    FEASIBILITY_REPORT_CONTRACT_VERSION,
    FEASIBILITY_REPORT_SCHEMA_ID,
    SECTION_CONTRACT_VERSION,
    FeasibilityReportPackage,
    ValidationModule,
)
from analytics.feasibility_report_contract.records import (
    ActorRecord,
    ActorRegister,
    ArtifactDisclosureBinding,
    ArtifactManifest,
    ArtifactRecord,
    AssumptionRecord,
    AssumptionRegister,
    CanonicalValue,
    CapabilityDisposition,
    CapabilityRegistry,
    ClaimRecord,
    ClaimRegister,
    DecisionRecord,
    DecisionRegister,
    DeferredCapability,
    DegradedCapability,
    DerivationRecord,
    DerivationRegister,
    Digest,
    DistributionControl,
    DistributionRegister,
    ErrorRecord,
    ErrorRegister,
    EvidenceRecord,
    EvidenceRegister,
    ExecutedCapability,
    FailedCapability,
    InputRecord,
    InputRegister,
    JudgementRecord,
    JudgementRegister,
    JurisdictionSubjectBinding,
    LimitationRecord,
    LimitationRegister,
    MissingDependencyCapability,
    MissingInputCapability,
    NotApplicableCapability,
    OutputReference,
    OutputRegister,
    PackageRelease,
    PackBinding,
    PackEvidenceMinimum,
    PackInputDefault,
    PackRegistry,
    PackVersionSubjectBinding,
    ReconciliationRecord,
    ReconciliationRegister,
    ReportIdentity,
    ReportSubjectBinding,
    ResponsibilityAssignment,
    ResponsibilityRegister,
    ReviewFindingRecord,
    ReviewFindingRegister,
    ReviewRecord,
    ReviewRegister,
    RunManifest,
    ScopeDeclaration,
    SectionRecord,
    SourceLocator,
    SourceRecord,
    SourceRegister,
    SubjectBinding,
    UnsupportedJurisdictionCapability,
    UnsupportedTechnologyCapability,
    ValidationRecord,
    ValidationRegister,
)
from analytics.feasibility_report_contract.vocabulary import (
    AchievedGrade,
    ActorKind,
    Applicability,
    ArtifactFormat,
    AssessmentGrade,
    AuthenticityStatus,
    CapabilityOutcome,
    ConfidentialityClass,
    CurrencyCode,
    DecisionKind,
    DecisionOutcome,
    DisclosureAction,
    EvidenceStatus,
    FindingStatus,
    GitCommit,
    GovernedSubjectKind,
    Identifier,
    IndependenceStatus,
    InputKind,
    InputResolutionStatus,
    JurisdictionCode,
    Materiality,
    NonEmptyText,
    OutputClass,
    PackageReleaseStatus,
    PackKind,
    PackStatus,
    ProductionStatus,
    ReconciliationFamily,
    ReconciliationStatus,
    ResponsibilityRole,
    ResponsibilityStatus,
    ReviewStatus,
    SectionAchievedGrade,
    SectionReleaseStatus,
    SemanticVersion,
    Sha256Hex,
    SourceClass,
    SubjectKind,
    UnitToken,
    ValidationStatus,
    ValueType,
)
from analytics.fx.fx_contracts import FXCurveOutput, FXRiskProfile, FXStructuredBlock
from analytics.operational.aep import (
    OPERATIONAL_AEP_SCHEMA,
    OperationalAEPError,
    OperationalAEPErrorCode,
    OperationalAEPInput,
    OperationalAEPReceipt,
    OperationalAEPResult,
    OperationalAEPSourceBinding,
    OperationalAEPSpec,
    OperationalBoundaryEvidence,
    OperationalComponentStatus,
    OperationalEnergyComponent,
    OperationalEnergyComponentName,
    OperationalEnergyQuantity,
    OperationalRatio,
    OperationalSupplementalComponent,
    OperationalSupplementalEnergyEvidence,
    OperationalTemporalBasis,
    estimate_operational_aep,
)
from analytics.operational.contracts import (
    OPERATIONAL_CALENDAR_MONTH_ALLOWED,
    OPERATIONAL_EVIDENCE_SCHEMA,
    OPERATIONAL_MAX_INTERVAL_SECONDS,
    OPERATIONAL_REQUIRED_DATASET_KINDS,
    OPERATIONAL_REQUIRED_ROLES,
    OperationalAmbiguousTimePolicy,
    OperationalAnalysisPurpose,
    OperationalAssessmentInput,
    OperationalColumnBinding,
    OperationalDatasetEvidence,
    OperationalDatasetKind,
    OperationalEvidenceError,
    OperationalIntervalBasis,
    OperationalNonexistentTimePolicy,
    OperationalObservationStatus,
    OperationalSourceClass,
    OperationalTimezoneTreatment,
)
from analytics.operational.eya_bridge import (
    EYA_ACTUAL_BRIDGE_SCHEMA,
    EYA_GAP_CATEGORIES,
    EYAActualBoundaryEvidence,
    EYAActualBridgeError,
    EYAActualBridgeErrorCode,
    EYAActualBridgeReceipt,
    EYAActualBridgeResult,
    EYAActualBridgeSpec,
    EYAGapAttributionEvidence,
    EYAGapCategory,
    EYAGapComponent,
    FinanceUpdateProposal,
    ResourceAssessmentSnapshot,
    build_eya_actual_bridge,
    operational_aep_claim_sha256,
    resource_assessment_claim_sha256,
)
from analytics.operational.normalization import (
    OPERATIONAL_AGGREGATION_SCHEMA,
    OPERATIONAL_NORMALIZATION_SCHEMA,
    OperationalAggregationMethod,
    OperationalAggregationReceipt,
    OperationalAggregationResult,
    OperationalAggregationSpec,
    OperationalColumnExclusion,
    OperationalExcludedRowReceipt,
    OperationalGroupQualityReceipt,
    OperationalGroupUniverse,
    OperationalNormalizationError,
    OperationalNormalizationErrorCode,
    OperationalNormalizationResult,
    OperationalQualityReceipt,
    OperationalRowExclusion,
    OperationalTimezoneRules,
    aggregate_operational_series,
    normalize_operational_csv,
)
from analytics.resource_contracts import ResourceAssessment
from analytics.run_identity import HOLD_UNION
from analytics.storage_dispatch_contracts import (
    ChronologicalDispatchInput,
    DispatchLedger,
    DispatchStep,
)
from analytics.storage_sizing import BessSizing

# Canonical CASPER contract version string. Unified Sprint 18D (D.X+5) to
# match the value already shipping in the JSON payload
# (``analytics.casper.casper_payload.CASPER_CONTRACT_VERSION``), which is the
# customer/API-visible surface. The two constants were divergent on main
# ("v1.0" here vs "casper_result_v1" in casper_payload) — disclosed as
# Defect #3 in CHANGELOG v14.14.1.
CASPER_CONTRACT_VERSION = "casper_result_v1"


def _dump(value: Any) -> Any:
    """Serialize dataclasses recursively; leave plain values unchanged."""
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _dump(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value


class ContractMixin:
    """Small compatibility mixin for dataclass contracts."""

    def model_dump(self) -> dict[str, Any]:
        return cast(dict[str, Any], _dump(self))

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


@dataclass(frozen=True)
class WaccComponents(ContractMixin):
    """The parts of a WACC.

    ``target_equity_to_value`` left out is the rest of the capital structure,
    ``1 - target_debt_to_value``: debt and equity shares sum to one by definition. A
    declared share that breaks that sum is refused (ARCH-01, #2697).
    """

    mode: str
    wacc_nominal: float
    wacc_real: float | None = None
    wacc_prudential: float = 0.0
    risk_free_rate: float = 0.0
    market_risk_premium: float = 0.0
    asset_beta: float = 0.0
    target_debt_to_equity: float = 0.0
    target_debt_to_value: float = 0.0
    target_equity_to_value: float | None = None
    cost_of_debt_pretax: float = 0.0
    cost_of_debt_aftertax: float = 0.0
    equity_beta_levered: float = 0.0
    cost_of_equity: float = 0.0
    tax_rate: float = 0.0
    inflation_rate: float | None = None
    prudential_spread_bps: int = 0

    def __post_init__(self) -> None:
        from analytics.core.strict_validation import (
            require_finite_real,
            require_strict_int,
        )

        for field_name in (
            "wacc_nominal",
            "wacc_prudential",
            "risk_free_rate",
            "market_risk_premium",
            "asset_beta",
            "target_debt_to_equity",
            "target_debt_to_value",
            "cost_of_debt_pretax",
            "cost_of_debt_aftertax",
            "equity_beta_levered",
            "cost_of_equity",
            "tax_rate",
        ):
            require_finite_real(
                getattr(self, field_name), f"WaccComponents.{field_name}"
            )
        for opt_field in ("wacc_real", "target_equity_to_value", "inflation_rate"):
            opt_val = getattr(self, opt_field)
            if opt_val is not None:
                require_finite_real(opt_val, f"WaccComponents.{opt_field}")
        require_strict_int(
            self.prudential_spread_bps, "WaccComponents.prudential_spread_bps"
        )

        rest = 1.0 - float(self.target_debt_to_value)
        if self.target_equity_to_value is None:
            object.__setattr__(self, "target_equity_to_value", rest)
        elif not math.isclose(self.target_equity_to_value, rest, abs_tol=1e-6):
            raise ValueError(
                "target_debt_to_value and target_equity_to_value must sum to 1, got "
                f"{self.target_debt_to_value} and {self.target_equity_to_value}"
            )


@dataclass(frozen=True)
class WaccResult(ContractMixin):
    base: WaccComponents
    prudential_rate: float
    prudential_npv: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        from analytics.core.strict_validation import require_finite_real

        require_finite_real(self.prudential_rate, "WaccResult.prudential_rate")
        if self.prudential_npv is not None:
            require_finite_real(self.prudential_npv, "WaccResult.prudential_npv")


@dataclass(frozen=True)
class TrancheDebtProfile(ContractMixin):
    construction_years: int
    tenor_years: int
    timeline_periods: int
    total_debt: float
    total_idc: float
    lkr_principal: float = 0.0
    usd_principal: float = 0.0
    dfi_principal: float = 0.0
    lkr_idc: float = 0.0
    usd_idc: float = 0.0
    dfi_idc: float = 0.0
    lkr_rate: float | None = None
    usd_rate: float | None = None
    dfi_rate: float | None = None
    interest_only_years: int = 0
    amortization_style: str = "sculpted"
    dscr_target: float | None = None


@dataclass(frozen=True)
class DebtCovenantSnapshot(ContractMixin):
    dscr_min: float
    dscr_threshold: float
    years_below_threshold: int
    first_breach_year: int | None
    last_breach_year: int | None
    balloon_remaining: float
    balloon_flag: bool
    audit_status: str
    notes: str = ""
    llcr: float | None = None
    plcr: float | None = None
    llcr_threshold: float | None = None
    plcr_threshold: float | None = None
    fx_min: float | None = None
    fx_max: float | None = None
    fx_avg: float | None = None


@dataclass(frozen=True)
class ScenarioResult(ContractMixin):
    scenario_name: str
    config_path: str
    # #2914: None when project NPV was not computed (missing CAPEX/CFADS or failure).
    project_npv: float | None
    # #1494: None when the IRR solver resolves no rate for the project cashflows
    # (``kpis["project_irr_status"] == "undefined"``), never a 0.0 stand-in.
    project_irr: float | None
    dscr_series: list[float]
    min_dscr: float
    max_debt_usd: float
    wacc: WaccResult | None = None
    discount_rate_used: float | None = None
    wacc_label: str | None = None
    validation_mode: str = "strict"
    config: dict[str, Any] = field(default_factory=dict)
    annual_rows: list[dict[str, Any]] = field(default_factory=list)
    debt_result: dict[str, Any] = field(default_factory=dict)
    kpis: dict[str, Any] = field(default_factory=dict)
    debt_profile: TrancheDebtProfile | None = None
    debt_covenants: DebtCovenantSnapshot | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    wacc_is_real: bool | None = None
    fx_block: FXStructuredBlock | None = None
    fx_curve: FXCurveOutput | None = None
    fx_risk_profile: FXRiskProfile | None = None
    cashflow: CashflowResult | None = None
    equity_performance: EquityPerformance | None = None
    hold_union: tuple[str, ...] = HOLD_UNION
    report_go: Literal[False] = False

    def __post_init__(self) -> None:
        if not isinstance(self.hold_union, (tuple, list)) or any(
            type(item) is not str for item in self.hold_union
        ):
            raise ValueError(
                f"ScenarioResult.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; "
                f"got {self.hold_union!r}"
            )
        normalized_holds = tuple(self.hold_union)
        if normalized_holds != HOLD_UNION:
            raise ValueError(
                f"ScenarioResult.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; "
                f"got {self.hold_union!r}"
            )
        if type(self.hold_union) is not tuple:
            object.__setattr__(self, "hold_union", normalized_holds)
        if self.report_go is not False:
            raise ValueError(
                f"ScenarioResult.report_go must remain False under active HOLDs {HOLD_UNION!r}; "
                f"got {self.report_go!r}"
            )


class D3BExecutionPhase(str, Enum):
    """Closed phases for the held D3B-1 execution boundary."""

    REQUEST = "request"
    AUTHORITY = "authority"
    CONFIG_LOAD = "config_load"
    COMPATIBILITY = "compatibility"
    GATEWAY = "gateway"
    RESULT_PROTOCOL = "result_protocol"


class D3BFailureCode(str, Enum):
    """Bounded, transport-neutral D3B-1 refusal/failure vocabulary."""

    INVALID_INPUT_TYPE = "invalid_input_type"
    PROJECT_CASE_IDENTITY_MISMATCH = "project_case_identity_mismatch"
    SCENARIO_AUTHORITY_NOT_FOUND = "scenario_authority_not_found"
    SCENARIO_AUTHORITY_MISMATCH = "scenario_authority_mismatch"
    SCENARIO_PATH_INVALID = "scenario_path_invalid"
    SCENARIO_FILE_UNAVAILABLE = "scenario_file_unavailable"
    SOURCE_FILE_DIGEST_MISMATCH = "source_file_digest_mismatch"
    CONFIG_LOAD_FAILED = "config_load_failed"
    CONFIG_VALIDATION_FAILED = "config_validation_failed"
    CONFIG_CHANGED_DURING_LOAD = "config_changed_during_load"
    RESOLVED_CONFIG_DIGEST_MISMATCH = "resolved_config_digest_mismatch"
    PROJECT_CASE_ELEMENT_SET_MISMATCH = "project_case_element_set_mismatch"
    UNBOUND_MATERIAL_PRESENT = "unbound_material_present"
    MISSING_MATERIAL_VALUE = "missing_material_value"
    ASSESSMENT_DATE_MISMATCH = "assessment_date_mismatch"
    COMPATIBILITY_MISMATCH = "compatibility_mismatch"
    AUTHORED_REDUNDANCY_MISMATCH = "authored_redundancy_mismatch"
    RUN_POSTURE_INVALID = "run_posture_invalid"
    GATEWAY_FAILED = "gateway_failed"
    GATEWAY_PROTOCOL_INVALID = "gateway_protocol_invalid"
    RUN_MANIFEST_DIGEST_MISMATCH = "run_manifest_digest_mismatch"
    RESULT_SNAPSHOT_FAILED = "result_snapshot_failed"


@dataclass(frozen=True, slots=True)
class D3BAuthorizedJurisdictionDomain(ContractMixin):
    """One explicit subject-routed jurisdiction fact in a path authority."""

    jurisdiction_binding_id: str
    jurisdiction_code: str
    subject: Literal[
        "site",
        "corporate",
        "contract",
        "grid",
        "permit",
        "tax",
        "accounting",
        "financing",
        "supply",
    ]
    base_domain: str

    def __post_init__(self) -> None:
        for name in (
            "jurisdiction_binding_id",
            "jurisdiction_code",
            "base_domain",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value or len(value) > 160:
                raise ValueError(f"D3B authority {name} must be bounded exact text")
        if self.subject not in {
            "site",
            "corporate",
            "contract",
            "grid",
            "permit",
            "tax",
            "accounting",
            "financing",
            "supply",
        }:
            raise ValueError("D3B authority jurisdiction subject is invalid")


@dataclass(frozen=True, slots=True)
class D3BAuthorizedTechnologyBinding(ContractMixin):
    """One explicit ProjectCase-to-authored-technology authority fact."""

    technology_binding_id: str
    technology_id: str
    asset_class: Literal["generation", "storage"]
    base_config_key: str
    authored_technology_kind: Literal[
        "wind_turbine", "solar_pv", "generic_generation", "storage"
    ]

    def __post_init__(self) -> None:
        for name in (
            "technology_binding_id",
            "technology_id",
            "base_config_key",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value or len(value) > 160:
                raise ValueError(f"D3B authority {name} must be bounded exact text")
        if self.asset_class not in {"generation", "storage"}:
            raise ValueError("D3B authority asset_class is invalid")
        if self.authored_technology_kind not in {
            "wind_turbine",
            "solar_pv",
            "generic_generation",
            "storage",
        }:
            raise ValueError("D3B authority technology kind is invalid")


@dataclass(frozen=True, slots=True)
class AuthoredScenarioPathBinding(ContractMixin):
    """One code-owned config-ID to repository-relative authored-path binding.

    This is an internal authority object, not request-body input.  It deliberately
    carries no arbitrary absolute file path: the path is resolved only beneath the
    owning registry's exact repository root by the D3B executor.
    """

    config_id: str
    config_version: str
    authority_source_id: str
    repository_relative_path: str
    source_file_sha256: str
    resolved_config_sha256: str
    project_case_sha256: str
    evaluation_request_sha256: str
    jurisdiction_domains: tuple[D3BAuthorizedJurisdictionDomain, ...]
    technology_bindings: tuple[D3BAuthorizedTechnologyBinding, ...]
    evidence_cutoff: date
    evidence_cutoff_authority_source_id: str
    valuation_date: date
    valuation_authority_source_id: str
    price_basis_id: str
    price_nominality: Literal["nominal", "real"]
    reporting_currency: str

    def __post_init__(self) -> None:
        for name in (
            "config_id",
            "config_version",
            "authority_source_id",
            "repository_relative_path",
            "evidence_cutoff_authority_source_id",
            "valuation_authority_source_id",
            "price_basis_id",
            "reporting_currency",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value or "\x00" in value:
                raise ValueError(
                    f"AuthoredScenarioPathBinding.{name} must be exact text"
                )
        for name in (
            "source_file_sha256",
            "resolved_config_sha256",
            "project_case_sha256",
            "evaluation_request_sha256",
        ):
            value = getattr(self, name)
            if (
                type(value) is not str
                or len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(
                    f"AuthoredScenarioPathBinding.{name} must be SHA-256 hex"
                )
        if (
            type(self.evidence_cutoff) is not date
            or type(self.valuation_date) is not date
        ):
            raise ValueError(
                "authored scenario authority dates must be exact date values"
            )
        if self.price_nominality not in {"nominal", "real"}:
            raise ValueError("authored scenario authority price nominality is invalid")
        if len(self.reporting_currency) != 3 or not self.reporting_currency.isascii():
            raise ValueError("authored scenario authority currency must be exact ASCII")
        relative = PurePosixPath(self.repository_relative_path)
        if (
            relative.is_absolute()
            or not relative.parts
            or relative.parts[0] != "scenarios"
            or any(part in {"", ".", ".."} for part in relative.parts)
            or relative.as_posix() != self.repository_relative_path
            or relative.suffix not in {".json", ".yaml", ".yml"}
        ):
            raise ValueError(
                "authored scenario path must be a normalized relative path beneath scenarios/"
            )
        if (
            type(self.jurisdiction_domains) is not tuple
            or not self.jurisdiction_domains
            or any(
                type(item) is not D3BAuthorizedJurisdictionDomain
                for item in self.jurisdiction_domains
            )
        ):
            raise ValueError("D3B authority requires exact jurisdiction-domain facts")
        if (
            type(self.technology_bindings) is not tuple
            or not self.technology_bindings
            or any(
                type(item) is not D3BAuthorizedTechnologyBinding
                for item in self.technology_bindings
            )
        ):
            raise ValueError("D3B authority requires exact technology facts")
        if len(set(self.jurisdiction_domains)) != len(self.jurisdiction_domains):
            raise ValueError("D3B authority has duplicate jurisdiction-domain facts")
        technology_ids = tuple(
            item.technology_binding_id for item in self.technology_bindings
        )
        if len(set(technology_ids)) != len(technology_ids):
            raise ValueError("D3B authority has duplicate technology bindings")


@dataclass(frozen=True, slots=True)
class AuthoredScenarioPathAuthority(ContractMixin):
    """Closed, code-owned authored-scenario path registry for one executor call."""

    authority_id: str
    repository_root: str
    bindings: tuple[AuthoredScenarioPathBinding, ...]

    def __post_init__(self) -> None:
        if type(self.authority_id) is not str or not self.authority_id:
            raise ValueError("authored scenario authority requires authority_id")
        if (
            type(self.repository_root) is not str
            or not Path(self.repository_root).is_absolute()
        ):
            raise ValueError(
                "authored scenario authority requires an absolute repository_root"
            )
        if type(self.bindings) is not tuple or not self.bindings:
            raise ValueError(
                "authored scenario authority requires exact tuple bindings"
            )
        if any(type(item) is not AuthoredScenarioPathBinding for item in self.bindings):
            raise ValueError(
                "authored scenario authority bindings must use canonical records"
            )
        config_ids = tuple(item.config_id for item in self.bindings)
        if len(set(config_ids)) != len(config_ids):
            raise ValueError("authored scenario authority has duplicate config_id")


@dataclass(frozen=True, slots=True)
class D3BExecutionFailureRecord(ContractMixin):
    """Safe public failure facts; arbitrary source/config/exception text is excluded."""

    code: D3BFailureCode
    phase: D3BExecutionPhase
    gateway_call_count: Literal[0, 1]
    cause_type: str | None = None

    def __post_init__(self) -> None:
        if type(self.code) is not D3BFailureCode:
            raise ValueError("D3B failure code must use the closed canonical enum")
        if type(self.phase) is not D3BExecutionPhase:
            raise ValueError("D3B failure phase must use the closed canonical enum")
        if type(self.gateway_call_count) is not int or self.gateway_call_count not in {
            0,
            1,
        }:
            raise ValueError("D3B gateway_call_count must be exactly 0 or 1")
        if self.cause_type is not None and (
            type(self.cause_type) is not str
            or not self.cause_type
            or len(self.cause_type) > 160
            or not self.cause_type.replace("_", "").isalnum()
        ):
            raise ValueError("D3B cause_type must be bounded identifier text")

    def model_dump(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "phase": self.phase.value,
            "gateway_call_count": self.gateway_call_count,
            "cause_type": self.cause_type,
        }

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


@dataclass(frozen=True, slots=True)
class D3BExecutionFailure:
    """Typed refusal/failure with a non-serialized in-process cause.

    ``cause`` preserves the real exception object for internal diagnostics and
    chaining.  ``model_dump`` intentionally emits only the bounded record so a web
    adapter cannot accidentally disclose exception or configuration text.
    """

    request_id: str | None
    failure: D3BExecutionFailureRecord
    cause: BaseException | None = field(default=None, repr=False, compare=False)
    outcome: Literal["failure"] = "failure"

    def __post_init__(self) -> None:
        if self.request_id is not None and (
            type(self.request_id) is not str
            or not self.request_id
            or len(self.request_id) > 160
        ):
            raise ValueError("D3B failure request_id must be bounded exact text")
        if type(self.failure) is not D3BExecutionFailureRecord:
            raise ValueError("D3B failure must carry the canonical failure record")
        if self.cause is not None and not isinstance(self.cause, BaseException):
            raise ValueError("D3B failure cause must be an exception or null")
        if self.outcome != "failure":
            raise ValueError("D3B failure outcome must be exact")

    def model_dump(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "request_id": self.request_id,
            "failure": self.failure.model_dump(),
        }

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


@dataclass(frozen=True, slots=True)
class D3BAuthoredNumericValue(ContractMixin):
    """Exact disclosure of one authored JSON number and its binary64 value."""

    json_type: Literal["integer", "binary64"]
    authored_value: str
    binary64_hex: str

    def __post_init__(self) -> None:
        if self.json_type not in {"integer", "binary64"}:
            raise ValueError("D3B authored numeric JSON type is invalid")
        if (
            type(self.authored_value) is not str
            or not self.authored_value
            or len(self.authored_value) > 256
        ):
            raise ValueError("D3B authored numeric value must be bounded exact text")
        if (
            type(self.binary64_hex) is not str
            or not self.binary64_hex
            or len(self.binary64_hex) > 256
        ):
            raise ValueError("D3B authored numeric value requires bounded binary64 hex")
        try:
            projected = float.fromhex(self.binary64_hex)
        except (OverflowError, TypeError, ValueError) as exc:
            raise ValueError("D3B authored numeric binary64 hex is invalid") from exc
        if not math.isfinite(projected) or projected.hex() != self.binary64_hex:
            raise ValueError("D3B authored numeric binary64 value must be finite")
        if self.json_type == "integer":
            if (
                re.fullmatch(r"(?:0|-[1-9][0-9]*|[1-9][0-9]*)", self.authored_value)
                is None
            ):
                raise ValueError("D3B authored integer must use canonical JSON text")
            try:
                authored_projection = float(int(self.authored_value))
            except (OverflowError, ValueError) as exc:
                raise ValueError("D3B authored integer is outside binary64") from exc
        else:
            try:
                authored_projection = float(self.authored_value)
            except ValueError as exc:
                raise ValueError("D3B authored binary64 text is invalid") from exc
            if repr(authored_projection) != self.authored_value:
                raise ValueError("D3B authored binary64 text must be canonical")
        if (
            not math.isfinite(authored_projection)
            or authored_projection.hex() != self.binary64_hex
        ):
            raise ValueError(
                "D3B authored numeric text and binary64 projection must agree"
            )

    def model_dump(self) -> dict[str, Any]:
        return {
            "json_type": self.json_type,
            "authored_value": self.authored_value,
            "binary64_hex": self.binary64_hex,
        }

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


@dataclass(frozen=True, slots=True)
class D3BNumericProjectionReceipt(ContractMixin):
    """Disclose one exact ProjectCase Decimal projection used for compatibility."""

    assertion_id: str
    project_decimal: str
    projected_binary64_hex: str
    authored_values: tuple[D3BAuthoredNumericValue, ...]

    def __post_init__(self) -> None:
        if (
            type(self.assertion_id) is not str
            or not self.assertion_id
            or len(self.assertion_id) > 160
        ):
            raise ValueError("D3B numeric receipt assertion_id is invalid")
        if (
            type(self.project_decimal) is not str
            or not self.project_decimal
            or len(self.project_decimal) > 256
        ):
            raise ValueError("D3B numeric receipt decimal is invalid")
        if (
            type(self.projected_binary64_hex) is not str
            or not self.projected_binary64_hex
            or len(self.projected_binary64_hex) > 256
        ):
            raise ValueError("D3B numeric projection receipt requires bounded hex text")
        try:
            decimal_value = Decimal(self.project_decimal)
            projected = float.fromhex(self.projected_binary64_hex)
            decimal_projection = float(decimal_value)
        except (InvalidOperation, OverflowError, TypeError, ValueError) as exc:
            raise ValueError("D3B numeric projection receipt is malformed") from exc
        if (
            not decimal_value.is_finite()
            or not math.isfinite(projected)
            or projected.hex() != self.projected_binary64_hex
        ):
            raise ValueError("D3B numeric projection receipt must be finite")
        if decimal_projection.hex() != self.projected_binary64_hex:
            raise ValueError(
                "D3B numeric projection receipt is internally inconsistent"
            )
        if decimal_value != 0 and projected == 0.0:
            raise ValueError(
                "D3B numeric projection receipt cannot collapse nonzero to binary64 zero"
            )
        if (
            type(self.authored_values) is not tuple
            or not self.authored_values
            or len(self.authored_values) > _D3B_MAX_AUTHORED_VALUES_PER_RECEIPT
            or any(
                type(item) is not D3BAuthoredNumericValue
                for item in self.authored_values
            )
        ):
            raise ValueError("D3B numeric receipt requires authored numeric values")
        if any(
            item.binary64_hex != self.projected_binary64_hex
            for item in self.authored_values
        ):
            raise ValueError("D3B numeric receipt contains a projection mismatch")
        if any(
            item.json_type == "integer"
            and Decimal(item.authored_value) != decimal_value
            for item in self.authored_values
        ):
            raise ValueError(
                "D3B authored integer and ProjectCase Decimal must agree exactly"
            )

    def model_dump(self) -> dict[str, Any]:
        return {
            "assertion_id": self.assertion_id,
            "project_decimal": self.project_decimal,
            "projected_binary64_hex": self.projected_binary64_hex,
            "authored_values": [item.model_dump() for item in self.authored_values],
        }

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


_D3B_MAX_AUTHORED_VALUES_PER_RECEIPT = 2
_D3B_MAX_NUMERIC_PROJECTION_RECEIPTS = 1_024
_D3B_MAX_RESULT_DEPTH = 128
_D3B_MAX_RESULT_CONTAINERS = 10_000
_D3B_MAX_RESULT_SCALARS = 100_000
_D3B_MAX_RESULT_TEXT_CODEPOINTS = 1_000_000
_D3B_ALLOWED_VALIDATION_MODULES = frozenset(item.value for item in ValidationModule)
_D3B_REQUIRED_VALIDATION_MODULES = frozenset(
    {ValidationModule.CASHFLOW.value, ValidationModule.DEBT.value}
)


def _dump_frozen_result(
    value: Any,
    *,
    depth: int = 0,
    counts: list[int] | None = None,
) -> Any:
    """Return a detached, occurrence-bounded dump of one frozen result.

    Shared aliases are deliberately counted on every serialized occurrence.  This
    prevents a small in-memory DAG from expanding into an unbounded detached tree.
    """
    if depth > _D3B_MAX_RESULT_DEPTH:
        raise ValueError("D3B serialized result exceeds the maximum depth")
    totals = counts if counts is not None else [0, 0, 0]
    if isinstance(value, Mapping):
        totals[0] += 1
        totals[2] += sum(len(key) for key in value if type(key) is str)
        if (
            totals[0] > _D3B_MAX_RESULT_CONTAINERS
            or totals[2] > _D3B_MAX_RESULT_TEXT_CODEPOINTS
        ):
            raise ValueError("D3B serialized result exceeds its bounded volume")
        return {
            key: _dump_frozen_result(item, depth=depth + 1, counts=totals)
            for key, item in value.items()
        }
    if isinstance(value, tuple):
        totals[0] += 1
        if totals[0] > _D3B_MAX_RESULT_CONTAINERS:
            raise ValueError("D3B serialized result exceeds its bounded volume")
        return [
            _dump_frozen_result(item, depth=depth + 1, counts=totals) for item in value
        ]
    totals[1] += 1
    if totals[1] > _D3B_MAX_RESULT_SCALARS:
        raise ValueError("D3B serialized result exceeds its bounded volume")
    if type(value) is str:
        totals[2] += len(value)
        if totals[2] > _D3B_MAX_RESULT_TEXT_CODEPOINTS:
            raise ValueError("D3B serialized result exceeds its bounded volume")
    return value


def _is_frozen_result(
    value: Any,
    *,
    active: set[int] | None = None,
    depth: int = 0,
    counts: list[int] | None = None,
) -> bool:
    """Prove a bounded immutable snapshot and its detached occurrence shape."""
    if depth > _D3B_MAX_RESULT_DEPTH:
        return False
    seen = active if active is not None else set()
    totals = counts if counts is not None else [0, 0, 0]
    if isinstance(value, MappingProxyType):
        marker = id(value)
        if marker in seen or any(
            type(key) not in {str, int, float}
            or (type(key) is float and not math.isfinite(key))
            or (type(key) is int and key.bit_length() > 4096)
            for key in value
        ):
            return False
        totals[0] += 1
        totals[2] += sum(len(key) for key in value if type(key) is str)
        if (
            totals[0] > _D3B_MAX_RESULT_CONTAINERS
            or totals[2] > _D3B_MAX_RESULT_TEXT_CODEPOINTS
        ):
            return False
        seen.add(marker)
        try:
            return all(
                _is_frozen_result(
                    item,
                    active=seen,
                    depth=depth + 1,
                    counts=totals,
                )
                for item in value.values()
            )
        finally:
            seen.remove(marker)
    if type(value) is tuple:
        marker = id(value)
        if marker in seen:
            return False
        totals[0] += 1
        if totals[0] > _D3B_MAX_RESULT_CONTAINERS:
            return False
        seen.add(marker)
        try:
            return all(
                _is_frozen_result(
                    item,
                    active=seen,
                    depth=depth + 1,
                    counts=totals,
                )
                for item in value
            )
        finally:
            seen.remove(marker)
    totals[1] += 1
    if totals[1] > _D3B_MAX_RESULT_SCALARS:
        return False
    if value is None or type(value) is bool:
        return True
    if type(value) is str:
        totals[2] += len(value)
        return totals[2] <= _D3B_MAX_RESULT_TEXT_CODEPOINTS
    if type(value) is int:
        return value.bit_length() <= 4096
    return type(value) is float and math.isfinite(value)


def _detach_frozen_result(
    value: Any,
    *,
    active: set[int] | None = None,
    memo: dict[int, Any] | None = None,
    depth: int = 0,
    counts: list[int] | None = None,
) -> Any:
    """Copy one frozen-shaped tree into contract-owned immutable containers.

    ``MappingProxyType`` only makes a view read-only; its creator can retain and
    mutate the backing dictionary.  A D3B success therefore cannot admit a
    caller-owned proxy tree directly.  This copier preserves safe aliases while
    detaching every mapping backing before the handoff is accepted.
    """
    if depth > _D3B_MAX_RESULT_DEPTH:
        raise ValueError("D3B result exceeds the maximum depth")
    seen = active if active is not None else set()
    copies = memo if memo is not None else {}
    totals = counts if counts is not None else [0, 0, 0]
    if isinstance(value, MappingProxyType):
        marker = id(value)
        if marker in seen:
            raise ValueError("D3B result contains a mapping cycle")
        if marker in copies:
            return copies[marker]
        try:
            items = tuple(value.items())
        except RuntimeError as exc:
            raise ValueError("D3B result changed during detachment") from exc
        if any(
            type(key) not in {str, int, float}
            or (type(key) is float and not math.isfinite(key))
            or (type(key) is int and key.bit_length() > 4096)
            for key, _ in items
        ):
            raise ValueError("D3B result contains an unsupported mapping key")
        totals[0] += 1
        totals[2] += sum(len(key) for key, _ in items if type(key) is str)
        if (
            totals[0] > _D3B_MAX_RESULT_CONTAINERS
            or totals[2] > _D3B_MAX_RESULT_TEXT_CODEPOINTS
        ):
            raise ValueError("D3B result exceeds its bounded volume")
        backing: dict[Any, Any] = {}
        detached = MappingProxyType(backing)
        copies[marker] = detached
        seen.add(marker)
        try:
            for key, item in items:
                backing[key] = _detach_frozen_result(
                    item,
                    active=seen,
                    memo=copies,
                    depth=depth + 1,
                    counts=totals,
                )
        except Exception:
            copies.pop(marker, None)
            raise
        finally:
            seen.remove(marker)
        return detached
    if type(value) is tuple:
        marker = id(value)
        if marker in seen:
            raise ValueError("D3B result contains a sequence cycle")
        if marker in copies:
            return copies[marker]
        totals[0] += 1
        if totals[0] > _D3B_MAX_RESULT_CONTAINERS:
            raise ValueError("D3B result exceeds its bounded volume")
        seen.add(marker)
        try:
            detached_tuple = tuple(
                _detach_frozen_result(
                    item,
                    active=seen,
                    memo=copies,
                    depth=depth + 1,
                    counts=totals,
                )
                for item in value
            )
        finally:
            seen.remove(marker)
        copies[marker] = detached_tuple
        return detached_tuple
    totals[1] += 1
    if totals[1] > _D3B_MAX_RESULT_SCALARS:
        raise ValueError("D3B result exceeds its bounded volume")
    if value is None or type(value) is bool:
        return value
    if type(value) is str:
        totals[2] += len(value)
        if totals[2] > _D3B_MAX_RESULT_TEXT_CODEPOINTS:
            raise ValueError("D3B result exceeds its bounded volume")
        return value
    if type(value) is int and value.bit_length() <= 4096:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError("D3B result contains an unsupported scalar")


@dataclass(frozen=True, slots=True)
class D3BExecutionSuccess:
    """Immutable, complete D3B-1 handoff to the later D3C assembler."""

    request_id: str
    project_id: str
    case_id: str
    project_case_revision: int
    project_case_sha256: str
    evaluation_request_sha256: str
    authority_id: str
    config_id: str
    source_file_sha256: str
    resolved_config_sha256: str
    evaluated_config_sha256: str
    evidence_cutoff: date
    valuation_date: date
    validation_modules: tuple[str, ...]
    numeric_projection_receipts: tuple[D3BNumericProjectionReceipt, ...]
    gateway_call_count: Literal[1]
    full_result: Mapping[Any, Any]
    run_manifest: Mapping[str, Any]
    warnings: tuple[str, ...]
    fx_degraded: bool
    outcome: Literal["success", "degraded_success"]

    def __post_init__(self) -> None:
        if type(self.gateway_call_count) is not int or self.gateway_call_count != 1:
            raise ValueError("successful D3B result requires exactly one gateway call")
        if type(self.fx_degraded) is not bool:
            raise ValueError("D3B fx_degraded must be an exact bool")
        if (
            type(self.validation_modules) is not tuple
            or type(self.warnings) is not tuple
            or type(self.numeric_projection_receipts) is not tuple
        ):
            raise ValueError("D3B sequence fields must be immutable tuples")
        for name in (
            "request_id",
            "project_id",
            "case_id",
            "authority_id",
            "config_id",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value or len(value) > 160:
                raise ValueError(f"D3B {name} must be bounded exact text")
        if (
            type(self.project_case_revision) is not int
            or self.project_case_revision <= 0
        ):
            raise ValueError(
                "D3B ProjectCase revision must be a positive exact integer"
            )
        for name in (
            "project_case_sha256",
            "evaluation_request_sha256",
            "source_file_sha256",
            "resolved_config_sha256",
            "evaluated_config_sha256",
        ):
            value = getattr(self, name)
            if (
                type(value) is not str
                or len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"D3B {name} must be SHA-256 hex")
        if (
            type(self.evidence_cutoff) is not date
            or type(self.valuation_date) is not date
        ):
            raise ValueError("D3B assessment dates must be exact date values")
        if (
            not self.validation_modules
            or len(self.validation_modules) > len(_D3B_ALLOWED_VALIDATION_MODULES)
            or any(
                type(item) is not str or item not in _D3B_ALLOWED_VALIDATION_MODULES
                for item in self.validation_modules
            )
            or len(set(self.validation_modules)) != len(self.validation_modules)
            or not _D3B_REQUIRED_VALIDATION_MODULES.issubset(self.validation_modules)
        ):
            raise ValueError(
                "D3B validation modules must use the closed request vocabulary"
            )
        if len(
            self.numeric_projection_receipts
        ) > _D3B_MAX_NUMERIC_PROJECTION_RECEIPTS or any(
            type(item) is not D3BNumericProjectionReceipt
            for item in self.numeric_projection_receipts
        ):
            raise ValueError("D3B numeric projection receipts must be canonical")
        receipt_ids = tuple(
            item.assertion_id for item in self.numeric_projection_receipts
        )
        if len(set(receipt_ids)) != len(receipt_ids):
            raise ValueError("D3B numeric projection receipts must be unique")
        if any(type(item) is not str for item in self.warnings):
            raise ValueError("D3B warnings must be exact text")
        if (
            len(self.warnings) > _D3B_MAX_RESULT_SCALARS
            or sum(len(item) for item in self.warnings)
            > _D3B_MAX_RESULT_TEXT_CODEPOINTS
        ):
            raise ValueError("D3B warnings exceed bounded result limits")
        if not isinstance(self.full_result, MappingProxyType) or not isinstance(
            self.run_manifest, MappingProxyType
        ):
            raise ValueError(
                "D3B result and run manifest must be recursively frozen and bounded"
            )
        if self.full_result.get("run_manifest") is not self.run_manifest:
            raise ValueError("D3B run manifest must be the exact full-result subtree")
        try:
            detached_full_result = _detach_frozen_result(self.full_result)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "D3B result and run manifest must be recursively frozen and bounded"
            ) from exc
        detached_run_manifest = detached_full_result.get("run_manifest")
        if not _is_frozen_result(detached_full_result) or not _is_frozen_result(
            detached_run_manifest
        ):
            raise ValueError(
                "D3B result and run manifest must be recursively frozen and bounded"
            )
        if not isinstance(detached_run_manifest, MappingProxyType):
            raise ValueError("D3B run manifest must be the exact full-result subtree")
        degraded = self.fx_degraded or bool(self.warnings)
        expected_outcome = "degraded_success" if degraded else "success"
        if self.outcome != expected_outcome:
            raise ValueError("D3B outcome must disclose warning/degradation state")
        object.__setattr__(self, "full_result", detached_full_result)
        object.__setattr__(self, "run_manifest", detached_run_manifest)

    def model_dump(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "request_id": self.request_id,
            "project_id": self.project_id,
            "case_id": self.case_id,
            "project_case_revision": self.project_case_revision,
            "project_case_sha256": self.project_case_sha256,
            "evaluation_request_sha256": self.evaluation_request_sha256,
            "authority_id": self.authority_id,
            "config_id": self.config_id,
            "source_file_sha256": self.source_file_sha256,
            "resolved_config_sha256": self.resolved_config_sha256,
            "evaluated_config_sha256": self.evaluated_config_sha256,
            "evidence_cutoff": self.evidence_cutoff,
            "valuation_date": self.valuation_date,
            "validation_modules": list(self.validation_modules),
            "numeric_projection_receipts": [
                item.model_dump() for item in self.numeric_projection_receipts
            ],
            "gateway_call_count": self.gateway_call_count,
            "full_result": _dump_frozen_result(self.full_result),
            "run_manifest": _dump_frozen_result(self.run_manifest),
            "warnings": list(self.warnings),
            "fx_degraded": self.fx_degraded,
        }

    def dict(self) -> dict[str, Any]:
        return self.model_dump()


D3BExecutionResult: TypeAlias = D3BExecutionSuccess | D3BExecutionFailure


@dataclass(frozen=True)
class ParameterRangeConfig(ContractMixin):
    variable_name: str
    base_value: float
    low_pct: float | None = None
    high_pct: float | None = None
    low_value: float | None = None
    high_value: float | None = None
    label: str | None = None
    points: int = 2


@dataclass(frozen=True)
class ShockSpec(ContractMixin):
    variable_name: str
    shock_value: float
    label: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ShockResult(ContractMixin):
    variable_name: str | None = None
    label: str | None = None
    low_case: float | None = None
    high_case: float | None = None
    base_case: float | None = None
    impact: float | None = None
    impact_abs: float | None = None
    metric_name: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TornadoResult(ContractMixin):
    metric_name: str
    base_metric: float
    shock_results: list[ShockResult] = field(default_factory=list)
    label: str | None = None
    impact_abs: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MultiMetricTornadoResult(ContractMixin):
    variable_name: str
    results_by_metric: dict[str, TornadoResult] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SensitivitySuite(ContractMixin):
    base_config_path: str | None = None
    metric: str = "project_irr"
    tornado_results: list[TornadoResult] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Sprint 18C — ARCH-04 unification (issue #52)
    base_kpis: dict[str, float] = field(default_factory=dict)
    scenario_name: str | None = None
    analysis_timestamp: str | None = None


@dataclass(frozen=True)
class MultiMetricSensitivitySuite(ContractMixin):
    base_config_path: str | None = None
    metrics: list[str] = field(default_factory=list)
    results: list[MultiMetricTornadoResult] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SensitivityRequest(ContractMixin):
    base_config_path: str
    parameters: list[ParameterRangeConfig]
    metric: str = "project_irr"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TwoFactorInteractionGrid(ContractMixin):
    """Two-driver sensitivity interaction surface (#739).

    ``values[i][j]`` is the RAW metric at row driver A's case ``a_labels[i]``
    and column driver B's case ``b_labels[j]`` (labels ordered base/low/high as
    emitted by the sweep adapter; raw metric values, NOT exceedance levels).
    ``interaction[i][j]`` is the deviation of the joint cell from the additive
    combination of the two one-way effects measured in the metric's own units —
    identically zero everywhere when the drivers do not interact. Cells that
    failed to evaluate carry NaN and are counted in
    ``metadata['n_failed_cells']`` (never silently substituted).
    """

    metric_name: str
    param_a_name: str
    param_b_name: str
    a_labels: list[str] = field(default_factory=list)
    b_labels: list[str] = field(default_factory=list)
    values: list[list[float]] = field(default_factory=list)
    interaction: list[list[float]] = field(default_factory=list)
    base_metric: float = 0.0
    max_abs_interaction: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BreakevenResult(ContractMixin):
    variable: str
    target_metric: str
    target_value: float
    breakeven_value: float | None = None
    status: str = "unknown"
    bracket: tuple[float, float] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StandardShockLibrary(ContractMixin):
    shocks: dict[str, ShockSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class Distribution(ContractMixin):
    dist_type: str
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DerivedParameter(ContractMixin):
    name: str
    expression: str
    dependencies: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MonteCarloScenario(ContractMixin):
    scenario_name: str
    n_iterations: int = 1000
    # DEPRECATED naming (#648): the live engine selector is the ``monte_carlo.sampler`` config
    # key (see analytics.mc.engine.MonteCarloEngine._resolve_sampler), NOT ``sampling_method``.
    # This field name predates that switch; ``monte_carlo.sampling_method`` in a scenario YAML
    # is now accepted as a deprecated alias for ``sampler`` (mapped on with a DeprecationWarning)
    # rather than silently ignored. Prefer ``sampler`` in new scenarios.
    sampling_method: str = "lhs"
    seed: int | None = None
    distributions: dict[str, Distribution] = field(default_factory=dict)
    derived_parameters: list[DerivedParameter] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MonteCarloResult(ContractMixin):
    summary: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Every position retains its original trial identity. An undefined/missing
    # metric is None, not zero and not grounds to remove the trial from other KPIs.
    trials: dict[str, list[float | None]] = field(default_factory=dict)
    percentiles: dict[int, dict[str, float]] = field(default_factory=dict)
    scenario_name: str | None = None
    iterations: int = 0
    failed_iterations: int = 0
    raw_results: list[dict[str, Any]] | None = None
    project_irr_mean: float | None = None
    project_irr_std: float | None = None
    project_irr_p10: float | None = None
    project_irr_p50: float | None = None
    project_irr_p90: float | None = None
    #: Trials whose project IRR is undefined and so are left out of the project IRR
    #: mean, std and percentiles above (#1746 step 1). None when no IRR was reported.
    project_irr_excluded_count: int | None = None
    project_npv_mean: float | None = None
    project_npv_p10: float | None = None
    project_npv_p50: float | None = None
    project_npv_p90: float | None = None
    dscr_min_p10: float | None = None
    dscr_min_p50: float | None = None
    n_iterations: int | None = None
    mean: float | None = None
    std: float | None = None
    p10: float | None = None
    p50: float | None = None
    p90: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    metric_name: str | None = None
    sampling_method: str | None = None

    def __post_init__(self) -> None:
        if not self.trials:
            return
        lengths = {metric: len(values) for metric, values in self.trials.items()}
        unique_lengths = set(lengths.values())
        if len(unique_lengths) > 1:
            raise ValueError(
                "MonteCarloResult trial arrays must all have the same length; "
                f"got lengths {lengths}"
            )

    def success_rate(self) -> float:
        """Return the Monte Carlo success rate as a percentage (0-100).

        Computed from ``iterations`` and ``failed_iterations``:
            success_rate = (iterations - failed_iterations) / iterations * 100

        Returns ``0.0`` when ``iterations == 0`` (no trials run) to avoid
        division-by-zero; callers should inspect ``iterations`` if they need
        to distinguish "no run" from "all failed".

        Consumed by ``analytics.casper.casper_payload._monte_carlo_to_dict``
        to populate the ``"success_rate_pct"`` field of the CASPER JSON payload.
        """
        if self.iterations <= 0:
            return 0.0
        successful = self.iterations - self.failed_iterations
        return 100.0 * successful / self.iterations


@dataclass(frozen=True)
class CasperResult(ContractMixin):
    scenario: ScenarioResult | str
    baseline_kpis: dict[str, float] = field(default_factory=dict)
    sensitivities: SensitivitySuite | None = None
    monte_carlo: MonteCarloResult | None = None
    # Re-instated Sprint 19 (#60 unpark): these were dropped from the contract in
    # the Palette refactor (979520b) while ``casper_payload`` kept building/reading
    # them. The generation sub-contracts (GenerationProfile / MultiTechGenerationResult
    # / TechnologyBreakdown) were already re-instated below for the same reason.
    generation: MultiTechGenerationResult | None = None
    multi_tech_generation_breakdown: list[TechnologyBreakdown] | None = None
    # Per-technology cost/return work-breakdown (ARCH-3, #475): additive read-only
    # CAPEX/OPEX/WACC attribution reconciled to the financed totals; None when the
    # scenario carries no generation.technologies block.
    multi_tech_wbs: MultiTechWBS | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    # Class-level frozen attribute (NOT __init__ arg). Resolved Sprint 18D
    # (D.X+6): previously defined as ``def contract_version(self) -> str``,
    # which silently became a bound method when callers used attribute
    # access (``result.contract_version`` rather than ``result.contract_version()``).
    # That produced misleading values in serialization paths and was
    # inconsistent with the plain string-attribute ``contract_version`` shape
    # used by sibling contracts at the time (the CHANGELOG Sprint 18D entry
    # cites ``RefinancingResult``, a contract removed before the repository
    # import; it no longer exists in tracked code).
    # ``init=False`` keeps the value pinned to the module-level constant
    # while still supporting ``ContractMixin.model_dump()`` / dataclasses.asdict.
    contract_version: str = field(default=CASPER_CONTRACT_VERSION, init=False)


@dataclass(frozen=True)
class CashflowResult(ContractMixin):
    annual_rows: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EquityPerformance(ContractMixin):
    equity_irr: float | None = None
    equity_npv: float | None = None
    equity_multiple: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DownsideMetrics(ContractMixin):
    dscr_min: float | None = None
    project_irr_p10: float | None = None
    project_npv_p10: float | None = None
    breach_probability: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Multi-technology generation contracts (re-instated Sprint 18D)
#
# These three dataclasses were originally introduced in Sprint 9 (commit
# 260fc3b) and consumed by ``analytics.casper.casper_payload``. They were
# inadvertently deleted from ``contracts_v14.py`` during the Palette refactor
# (commit 979520b, Feb 24 2026) while their import sites in
# ``analytics/casper/casper_payload.py`` were left untouched. The deletion
# survived undetected because no test imported ``analytics.casper.casper_payload``
# at module level until Sprint 18D's contract-freeze test was revived.
#
# Surfaces here match the consumer expectations in
# ``analytics/casper/casper_payload.py`` (``_generation_to_dict``,
# ``_technology_breakdown_to_list``). A same-named ``TechnologyBreakdown``
# model with a different field surface (capacity_mw / capex_usd /
# opex_annual_usd) historically lived in ``finance/contracts.py``; that module
# was removed as a dead duplicate in #299, leaving the dataclass below as the
# only ``TechnologyBreakdown`` in the codebase.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GenerationProfile(ContractMixin):
    """Per-technology generation profile (annual AEP/CFADS view)."""

    technology: str
    annual_aep_kwh: float
    annual_cfads_usd: float
    availability_pct: float | None = None
    losses_breakdown: dict[str, float] | None = None
    #: Scenario key that supplied ``annual_aep_kwh`` (e.g.
    #: ``generation.technologies.solar.aep_gwh``), so a reader can trace each technology's
    #: AEP back to its producer artifact. ``None`` when built outside the aggregator.
    aep_source: str | None = None
    #: How the run's combined CFADS was apportioned to this technology:
    #: ``"operating_margin"`` (ARCH-2) or ``"aep_share"``. ``None`` outside the aggregator.
    cfads_basis: str | None = None


@dataclass(frozen=True)
class MultiTechGenerationResult(ContractMixin):
    """Aggregated generation view across multiple technologies.

    Consumed by ``analytics.casper.casper_payload._generation_to_dict`` which
    invokes ``to_dict()`` to serialize the structure into a JSON-safe payload.
    """

    total_aep_kwh: float
    total_cfads_usd: float
    technologies: dict[str, GenerationProfile] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_aep_kwh": self.total_aep_kwh,
            "total_cfads_usd": self.total_cfads_usd,
            "technologies": {
                tech: {
                    "technology": profile.technology,
                    "annual_aep_kwh": profile.annual_aep_kwh,
                    "annual_cfads_usd": profile.annual_cfads_usd,
                    "availability_pct": profile.availability_pct,
                    "losses_breakdown": (
                        dict(profile.losses_breakdown)
                        if profile.losses_breakdown is not None
                        else None
                    ),
                    "aep_source": profile.aep_source,
                    "cfads_basis": profile.cfads_basis,
                }
                for tech, profile in self.technologies.items()
            },
        }


@dataclass(frozen=True)
class TechnologyBreakdown(ContractMixin):
    """Per-technology KPI share for lender / investor visibility.

    NOTE: this is the only ``TechnologyBreakdown`` in the codebase. A
    same-named model carrying capex/opex/capacity fields historically lived
    in ``finance/contracts.py``, but that module was removed as a dead
    duplicate in #299. The CASPER payload pipeline consumes this contract via
    ``_technology_breakdown_to_list``.
    """

    technology: str
    share_of_capex_pct: float | None = None
    share_of_cfads_pct: float | None = None
    share_of_aep_pct: float | None = None
    notes: str | None = None


@dataclass(frozen=True)
class TechnologyCostReturn(ContractMixin):
    """Per-technology cost/return line of the multi-tech work-breakdown (ARCH-3).

    Attributes the *reporting* per-tech CAPEX/OPEX/cost-of-capital of a hybrid to a
    single technology. CAPEX/OPEX are read from the ``generation.technologies.<tech>``
    block; the financed totals remain ``capex.usd_total`` / project ``opex`` (the
    deliberate phantom-capex decoupling — finance reads the total, this surface
    reports the split). ``cost_of_equity`` is a per-tech disclosure only: it is
    populated when the tech block declares its own ``wacc.cost_of_equity``, else
    ``None`` and ``wacc_basis == "blended"`` (the project WACC applies). It does NOT
    feed back into the financed economics — per-tech-WACC financing is a separate,
    KPI-moving step.
    """

    technology: str
    capex_usd: float | None = None
    opex_usd_per_year: float | None = None
    cost_of_equity: float | None = None
    wacc_basis: str = "blended"
    share_of_capex_pct: float | None = None
    share_of_opex_pct: float | None = None
    notes: str | None = None


@dataclass(frozen=True)
class MultiTechWBS(ContractMixin):
    """Per-technology cost/return work-breakdown with total reconciliation (ARCH-3).

    The keystone the audit deferred in #448: a per-tech CAPEX/OPEX/WACC breakdown
    reconciled against the authoritative financed totals. ``capex_residual_usd`` is the
    shared / balance-of-plant / unallocated bucket (e.g. grid connection, development
    cost) — a positive residual (financed > allocated) is expected and legitimate.
    Allocations that *exceed* the financed total beyond ``reconcile_tolerance_pct`` are
    a real error and fail loud at build time (CESSPIT). This surface is additive and
    read-only: it performs no finance recomputation, so committed scenarios are
    KPI-neutral.
    """

    technologies: dict[str, TechnologyCostReturn] = field(default_factory=dict)
    financed_capex_usd: float | None = None
    allocated_capex_usd: float = 0.0
    capex_residual_usd: float | None = None
    capex_reconciled: bool = False
    financed_opex_usd_per_year: float | None = None
    allocated_opex_usd_per_year: float = 0.0
    opex_residual_usd_per_year: float | None = None
    opex_reconciled: bool = False
    project_wacc_nominal: float | None = None
    reconcile_tolerance_pct: float = 1.0
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe payload (parity with ``MultiTechGenerationResult.to_dict``)."""
        return self.model_dump()


@dataclass(frozen=True)
class SharedPoiCurtailmentResult(ContractMixin):
    """Shared point-of-interconnection curtailment for a hybrid plant (ARCH-5, #476).

    When several technologies inject through one shared POI, their *combined* instantaneous
    output can exceed the POI export limit; the excess is physically curtailed (lost, not
    deemed/paid — distinct from grid-instructed curtailment). Computed from per-technology
    hourly injection profiles against ``poi_limit_mw``; ``curtailment_pct`` is the curtailed
    share of combined gross generation. Opt-in: absent a POI limit or hourly profiles, the
    interaction is not modelled (no committed scenario is affected — KPI-neutral).
    """

    poi_limit_mw: float
    gross_energy_mwh: float
    curtailed_energy_mwh: float
    curtailment_pct: float
    hours_curtailed: int
    hours_total: int


# ---------------------------------------------------------------------------
# Grid interconnection strength (advisory; issue #872)
# ---------------------------------------------------------------------------
# SCR-band thresholds for the grid-following (GFL) vs grid-forming (GFM) screen.
# Common design practice / IEEE Std 2800 territory: SCR < ~2 is weak (GFM likely
# required), SCR > ~5 is strong (GFL comfortable), the band between is marginal
# (GFM may be prudent; confirm with a dynamic study). These are SCREENING defaults,
# overridable per-site via the `grid` config block — the config values win when
# provided (CESSPIT: no silent magic constant downstream).
GRID_SCR_WEAK_BELOW = 2.0
GRID_SCR_STRONG_ABOVE = 5.0
# Below this SCR an EMT (PSCAD/EMTP) confirmation is mandated before the screen can
# feed any interconnection decision — RMS/positive-sequence screening is not trusted
# for weak-grid IBR stability. Centralized here so nothing downstream re-derives it.
GRID_EMT_CONFIRMATION_SCR = 3.0


def grid_scr_band(
    scr: float,
    *,
    weak_below: float = GRID_SCR_WEAK_BELOW,
    strong_above: float = GRID_SCR_STRONG_ABOVE,
) -> str:
    """Band an SCR value into ``"weak" | "marginal" | "strong"``.

    The single source of truth for SCR banding — the short-circuit module and any
    report surface call this, so the GFL/GFM screen never drifts between callers.
    """
    if scr < weak_below:
        return "weak"
    if scr > strong_above:
        return "strong"
    return "marginal"


def grid_gfl_gfm_recommendation(band: str) -> str:
    """Map an SCR band to the GFL-vs-GFM screening recommendation string."""
    return {
        "weak": "GFL at risk at this SCR — grid-forming (GFM) likely required; confirm the CEB/NSCC grid-forming clause.",
        "marginal": "GFL marginal at this SCR — GFM may be prudent; confirm with a dynamic study.",
        "strong": "GFL viable at this SCR.",
    }.get(band, "SCR band undetermined — recompute the screen.")


@dataclass(frozen=True)
class GridStrengthResult(ContractMixin):
    """Advisory grid-strength / interconnection screen for the POC (issue #872).

    Emitted by :mod:`analytics.grid.short_circuit` from a design-stage short-circuit
    screen (pandapower IEC 60909, or a closed-form Thevenin fallback). It is a
    SCREENING advisory ONLY — it never feeds the finance engine, so committed
    scenarios are byte-identical (KPI-neutral).

    This contract is the CONTRACT-LEVEL bankability caveat: it centralizes the two
    lender-facing rules so nothing downstream re-implements them.

    1. IEC 60909 MIN-case governs the screen. Short-circuit fault level MUST be the
       IEC 60909 *minimum* fault level at the POC (weakest credible grid). The MAX
       case (largest fault level → most optimistic SCR) is reported for context only;
       ``scr`` and ``scr_band`` are taken from the min case. A screen built on the max
       case is NOT bankable and MUST set ``bankable=False``.
    2. Provenance → caveat strength. Any in-house Python screen is design-stage: it is
       never the utility-accepted bankable connection study (CEB/NSCC require PSS/E or
       PowerFactory against their confidential grid base case). ``bankable`` therefore
       defaults to ``False``; ``emt_confirmation_required`` is set whenever the SCR is
       low enough (``< GRID_EMT_CONFIRMATION_SCR``) that RMS/positive-sequence
       screening cannot be trusted and an EMT (PSCAD/EMTP) study is mandated.

    Use :meth:`from_screen` to construct one — it applies the min-case rule, the
    banding, the GFL/GFM recommendation and the EMT caveat consistently.
    """

    scr: float
    scr_band: str
    gfl_gfm_recommendation: str
    fault_level_poc_mva: float
    fault_level_case: str = "iec60909_min"
    plant_rating_mva: float | None = None
    fault_level_poc_max_mva: float | None = None
    method: str = "closed_form"  # "pandapower_iec60909" | "closed_form"
    bankable: bool = False
    emt_confirmation_required: bool = False
    provenance: str = ""
    notes: str = ""

    @classmethod
    def from_screen(
        cls,
        *,
        scr_min: float,
        fault_level_poc_min_mva: float,
        plant_rating_mva: float,
        fault_level_poc_max_mva: float | None = None,
        method: str = "closed_form",
        provenance: str = "",
        weak_below: float = GRID_SCR_WEAK_BELOW,
        strong_above: float = GRID_SCR_STRONG_ABOVE,
        emt_confirmation_scr: float = GRID_EMT_CONFIRMATION_SCR,
        notes: str = "",
    ) -> "GridStrengthResult":
        """Build the advisory result from a MIN-case short-circuit screen.

        The SCR/band are taken from the IEC 60909 min case (rule 1). ``bankable`` is
        always ``False`` for an in-house Python screen (rule 2); ``emt_confirmation_required``
        is set when ``scr_min < emt_confirmation_scr``.
        """
        band = grid_scr_band(scr_min, weak_below=weak_below, strong_above=strong_above)
        return cls(
            scr=scr_min,
            scr_band=band,
            gfl_gfm_recommendation=grid_gfl_gfm_recommendation(band),
            fault_level_poc_mva=fault_level_poc_min_mva,
            fault_level_case="iec60909_min",
            plant_rating_mva=plant_rating_mva,
            fault_level_poc_max_mva=fault_level_poc_max_mva,
            method=method,
            bankable=False,
            emt_confirmation_required=scr_min < emt_confirmation_scr,
            provenance=provenance,
            notes=notes,
        )


# ─────────────────────────────────────────────────────────────────────────────
# D3 (#874) — steady-state reactive / voltage screen contracts.
#
# The D1 GridStrengthResult answers "is the grid stiff enough (SCR@POC)?"; D3 adds
# the reactive-capability question "can the plant hold the POC power factor / voltage
# inside the grid-code PQ box across the P × grid-voltage operating envelope, and if
# not how many Mvar short is it?". Like GridStrengthResult these are ADVISORY, design-
# stage screens — ``bankable=False`` always: the utility-accepted study is a PSS/E /
# PowerFactory run against the CEB/NSCC confidential grid base case. They therefore
# NEVER feed the finance engine (committed scenarios stay byte-identical / KPI-neutral).
# ─────────────────────────────────────────────────────────────────────────────

_REACTIVE_SCREEN_PROVENANCE = (
    "In-house Python design-stage reactive/voltage screen (pandapower AC load-flow; "
    "POC transformer + collector equivalent; per-resource Q-limits from the reactive-"
    "capability curve). NOT the utility-accepted bankable grid-connection study — "
    "CEB/NSCC require PSS/E or PowerFactory against their confidential grid base case."
)


@dataclass(frozen=True)
class ReactiveCapabilityResult(ContractMixin):
    """Advisory reactive-capability / PQ-box screen at the POC (issue #874).

    Reports whether the aggregate plant can meet the grid-code reactive requirement at
    the point of connection — expressed as the required ``pf_range`` (equivalently a
    ±Q(P) capability box) — over the worst operating point of the P × grid-voltage
    sweep. It is an ADVISORY only (``bankable=False``); it never feeds the finance
    engine.

    Fields
        pf_required_min / pf_required_max: the grid-code power-factor limits (signed;
            e.g. -0.95 lagging / +0.95 leading) the plant must be able to hold at the POC.
        mvar_required: the Mvar the grid code demands at the governing operating point
            (the ± capability the PQ box requires at that P, given the pf limit).
        mvar_available: the Mvar the plant can actually deliver at that operating point
            (sum of per-resource reactive headroom after the collector/transformer path).
        mvar_shortfall: ``max(0, mvar_required - mvar_available)`` — the Mvar gap the
            plant must close (0.0 when the plant meets the requirement). This is the
            sizing figure for any additional reactive plant (STATCOM / MSC).
        pf_at_poc: the achievable power factor at the POC at the governing operating
            point (signed; the sign follows the reactive-flow direction convention).
        inside_pq_box: True iff the plant stays inside the required PQ box at EVERY
            swept operating point (``mvar_shortfall == 0`` across the whole sweep) AND
            the governing corner's load-flow converged — a non-converged governing corner
            is a binding failure and forces this False.
        governing_p_mw / governing_grid_v_pu: the P (MW) and grid voltage (pu) of the
            worst-case operating point that set ``mvar_shortfall`` (the binding corner).
        governing_converged: whether the load-flow converged at the governing corner.
            False = the screen could not place the operating point (binding failure).
    """

    pf_required_min: float
    pf_required_max: float
    mvar_required: float
    mvar_available: float
    mvar_shortfall: float
    pf_at_poc: float
    inside_pq_box: bool
    governing_p_mw: float | None = None
    governing_grid_v_pu: float | None = None
    governing_converged: bool = True
    method: str = "pandapower_runpp"  # "pandapower_runpp" | "closed_form"
    bankable: bool = False
    provenance: str = _REACTIVE_SCREEN_PROVENANCE
    notes: str = ""

    @classmethod
    def from_screen(
        cls,
        *,
        pf_required_min: float,
        pf_required_max: float,
        mvar_required: float,
        mvar_available: float,
        pf_at_poc: float,
        governing_p_mw: float | None = None,
        governing_grid_v_pu: float | None = None,
        governing_converged: bool = True,
        method: str = "pandapower_runpp",
        provenance: str = _REACTIVE_SCREEN_PROVENANCE,
        notes: str = "",
    ) -> "ReactiveCapabilityResult":
        """Build the advisory reactive result, deriving the shortfall + PQ-box verdict.

        ``mvar_shortfall`` is ``max(0, mvar_required - mvar_available)``. A non-converged
        governing corner (``governing_converged=False``) is a BINDING failure: the shortfall
        is escalated to at least the full reactive demand and ``inside_pq_box`` is forced
        False (the screen could not place the operating point, so the plant is NOT provably
        compliant). ``inside_pq_box`` is otherwise True iff the shortfall is zero.
        ``bankable`` is always ``False`` for an in-house Python screen.
        """
        shortfall = max(0.0, float(mvar_required) - float(mvar_available))
        if not governing_converged:
            # Binding failure: the load-flow could not place the governing operating point,
            # so the reactive gap is at least the full demand there and the plant cannot be
            # certified inside the PQ box by this screen.
            shortfall = max(shortfall, float(mvar_required))
        return cls(
            pf_required_min=pf_required_min,
            pf_required_max=pf_required_max,
            mvar_required=mvar_required,
            mvar_available=mvar_available,
            mvar_shortfall=shortfall,
            pf_at_poc=pf_at_poc,
            inside_pq_box=bool(governing_converged) and shortfall <= 0.0,
            governing_p_mw=governing_p_mw,
            governing_grid_v_pu=governing_grid_v_pu,
            governing_converged=governing_converged,
            method=method,
            bankable=False,
            provenance=provenance,
            notes=notes,
        )


@dataclass(frozen=True)
class PowerFlowResult(ContractMixin):
    """Advisory steady-state AC load-flow snapshot at the governing operating point (#874).

    Captures the pandapower ``runpp`` outcome for the worst-case operating point of the
    reactive screen's P × grid-voltage sweep: the bus voltages (pu), the achieved POC
    power factor, and whether the solve converged. ADVISORY only (``bankable=False``);
    a non-converged solve (``converged=False``) means the screen could not place the
    operating point and its reactive verdict for that corner is unreliable.

    Fields
        converged: True iff the pandapower load-flow solved at the governing point.
        bus_voltages_pu: bus-name → voltage-magnitude (pu) at the governing point.
        poc_voltage_pu: the POC busbar voltage magnitude (pu) at the governing point.
        poc_pf: the achieved power factor at the POC (signed) at the governing point.
        governing_p_mw / governing_grid_v_pu: the operating point this snapshot is for.
    """

    converged: bool
    bus_voltages_pu: dict[str, float]
    poc_voltage_pu: float
    poc_pf: float
    governing_p_mw: float | None = None
    governing_grid_v_pu: float | None = None
    method: str = "pandapower_runpp"
    bankable: bool = False
    provenance: str = _REACTIVE_SCREEN_PROVENANCE
    notes: str = ""


@dataclass(frozen=True)
class GridStudyResult(ContractMixin):
    """Bundled advisory grid interconnection study for the POC (issue #874).

    The single composite the D3 gateway (:func:`analytics.grid.evaluate_grid.evaluate_grid`)
    returns: the D1 SCR/grid-strength screen plus the D3 reactive-capability + power-flow
    screens, tied to one POC. Every sub-screen is design-stage advisory
    (``bankable=False``) and none of them feeds the finance engine, so committed
    scenarios remain byte-identical (KPI-neutral).

    Fields
        strength: the D1 :class:`GridStrengthResult` (SCR@POC → GFL/GFM/EMT screen).
        reactive: the D3 :class:`ReactiveCapabilityResult` (PQ-box / Mvar-shortfall
            screen); ``None`` when the reactive screen was not run (e.g. missing config).
        power_flow: the D3 :class:`PowerFlowResult` snapshot at the governing operating
            point; ``None`` when the reactive screen did not run.
        study_enabled: echoes ``grid.study_enabled`` — the master default-off gate.
        poc_bus_name: the POC busbar identifier the study is tied to.
    """

    strength: "GridStrengthResult"
    reactive: "ReactiveCapabilityResult | None" = None
    power_flow: "PowerFlowResult | None" = None
    study_enabled: bool = False
    poc_bus_name: str | None = None
    bankable: bool = False
    provenance: str = ""
    notes: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# D5b (#880) — static hybrid POC aggregation contract.
#
# The D1/D3/D4 screens above characterise ONE resource (or one flat aggregate) at the
# POC. A hybrid plant puts MULTIPLE converter-interfaced resources (wind + solar + BESS)
# behind ONE point of connection, and two POC-level metrics only exist for the *combined*
# fleet — they are NOT a single-tech box:
#
#   * a COMPOSITE / weighted SCR (WSCR): every IBR MW added behind the POC shares the same
#     upstream fault level, so stacking solar/BESS behind a wind POC LOWERS the effective
#     SCR each inverter sees (fault level ÷ TOTAL IBR MVA). A BESS PCS additionally
#     STIFFENS the grid (adds to the fault level), so it enters both the numerator (as a
#     fault-current source) and the denominator (as IBR MVA); and
#   * an AGGREGATE Q(P,V) capability envelope: the plant's reactive headroom at the POC is
#     the VECTOR SUM of each resource's ±Q (from its D4b/c/d plug-in) MINUS the reactive
#     absorbed by the collector network + POC transformer between the resources and the
#     POC — never a single resource's box.
#
# Like every grid screen this is design-stage ADVISORY (``bankable=False``): it never
# feeds the finance engine, so committed scenarios stay byte-identical (KPI-neutral).
# ─────────────────────────────────────────────────────────────────────────────

_POC_AGGREGATION_PROVENANCE = (
    "In-house Python design-stage STATIC hybrid-POC aggregation (weighted/composite SCR "
    "over the combined IBR fleet behind one POC; aggregate ±Q(P) reactive envelope = "
    "vector sum of the per-tech D4b/c/d plug-in headroom MINUS the collector + POC-"
    "transformer reactive path). Pure static screening — NO ANDES / EMT. NOT the "
    "utility-accepted bankable grid-connection study — CEB/NSCC require PSS/E or "
    "PowerFactory against their confidential grid base case."
)


@dataclass(frozen=True)
class ResourceReactiveContribution(ContractMixin):
    """One resource's reactive + rating contribution to the hybrid POC envelope (#880).

    Pure data — the per-resource line item aggregated (vector-summed) into the plant-level
    :class:`PocCapabilityEnvelope`. Each field is the GROSS contribution at the resource
    terminals (before the collector/transformer reactive path is netted at the POC).

    Fields
        name: the resource identifier (the tech block name / label).
        tech: the resource technology class (``"wind"`` | ``"solar"`` | ``"bess"`` | …).
        rated_mva: the resource's apparent-power rating (MVA) — its IBR-MVA weight in the
            composite-SCR denominator.
        q_available_mvar: the ± reactive headroom (Mvar, symmetric magnitude) this resource
            can present at the POC active-power reference, from its D4b/c/d plug-in
            (a Type-3 DFIG's is the partial-load-narrowed value; a BESS's is SoH-degraded).
        fault_mva_contribution: the resource's contribution to the POC fault level (MVA).
            A BESS PCS adds a real (current-limited) contribution; grid-following wind/solar
            add ≈0 (they ride their current limit and do not stiffen the grid like a
            machine), so they are credited ~nothing here — exactly the D4c anti-optimism rule.
        is_synchronous: whether the resource presents a machine-like (voltage-source) fault
            contribution. Always ``False`` for the modelled IBR fleet (wind/solar/BESS are
            converter-interfaced) — a downstream aggregation must never credit them as a
            synchronous machine, which would OVERSTATE grid strength.
    """

    name: str
    tech: str
    rated_mva: float
    q_available_mvar: float
    fault_mva_contribution: float
    is_synchronous: bool = False
    rated_mw: float | None = None
    reference_p_mw: float | None = None
    active_power_basis: str = "legacy_mva_assumed"


@dataclass(frozen=True)
class PocCapabilityEnvelope(ContractMixin):
    """Advisory STATIC hybrid-POC aggregation for a combined IBR fleet (issue #880).

    Emitted by :func:`analytics.grid.hybrid.poc_aggregation.aggregate_poc_capability` for a
    hybrid plant that puts MULTIPLE converter-interfaced resources (wind + solar + BESS)
    behind ONE point of connection. It reports the two plant-level metrics that only exist
    for the combined fleet:

    1. the COMPOSITE / weighted SCR (``composite_scr``): the upstream fault level at the POC
       (source + every resource's own fault contribution) divided by the TOTAL IBR MVA
       behind the POC. Adding IBR MW behind the POC LOWERS this vs a single-tech SCR — the
       load-bearing hybrid rule. Banded (weak/moderate/strong) exactly like the D1
       :class:`GridStrengthResult`.
    2. the AGGREGATE reactive capability (``aggregate_q_available_mvar``): the VECTOR SUM of
       each resource's ±Q headroom MINUS the reactive absorbed by the collector network +
       POC transformer (``collector_transformer_q_loss_mvar``) — the ±Q the fleet can
       actually present AT THE POC — screened against the grid-code demand there
       (``aggregate_q_required_mvar``) into a Mvar ``aggregate_q_shortfall_mvar`` + PQ-box
       verdict (``inside_pq_box``).

    ADVISORY only (``bankable=False``): a pure STATIC screen (no ANDES / EMT); it never
    feeds the finance engine, so committed scenarios stay byte-identical (KPI-neutral).

    Fields
        contributions: the per-resource :class:`ResourceReactiveContribution` line items
            aggregated into the plant-level metrics (the audit trail of the vector sum).
        total_ibr_mva: the TOTAL IBR apparent-power behind the POC (Σ resource rated_mva) —
            the composite-SCR denominator.
        source_fault_level_mva: the upstream (grid source) fault level at the POC (MVA).
        aggregate_fault_level_mva: the total POC fault level = source + Σ resource fault
            contributions (a BESS PCS stiffens it; grid-following wind/solar add ≈0).
        composite_scr: the weighted/composite SCR = ``aggregate_fault_level_mva`` /
            ``total_ibr_mva`` (LOWER than a single-tech SCR because the whole fleet shares
            one fault level).
        scr_band / gfl_gfm_recommendation: the composite-SCR band + GFL/GFM recommendation
            (same thresholds/logic as the D1 grid-strength screen).
        gross_q_available_mvar: the Σ of the resources' ±Q headroom BEFORE the collector/
            transformer reactive path is netted.
        collector_transformer_q_loss_mvar: the reactive (Mvar) absorbed by the collector
            network + POC transformer between the resources and the POC (subtracted from
            the gross reactive to give the AT-POC headroom).
        aggregate_q_available_mvar: the ± reactive the fleet can present AT THE POC =
            ``max(0, gross_q_available_mvar - collector_transformer_q_loss_mvar)``.
        aggregate_q_required_mvar: the Mvar the grid code demands at the POC reference P.
        aggregate_q_shortfall_mvar: ``max(0, required - available)`` — the STATCOM/MSC
            sizing figure for the WHOLE hybrid plant at the POC.
        inside_pq_box: True iff the aggregate available reactive meets the demand
            (``aggregate_q_shortfall_mvar == 0``).
        reference_p_mw: the POC active-power reference the reactive demand is evaluated at.
        pf_required_min / pf_required_max: the grid-code pf limits (signed) the plant holds.
        n_resources: the number of resources aggregated behind the POC.
        total_rated_mw: total active-power nameplate (MW) across the aggregated fleet
            (explicit Σ rated_mw when declared; equals total_ibr_mva under legacy fallback).
        active_power_basis: ``"explicit_mw"`` when every resource declares ``rated_mw``,
            or ``"legacy_mva_assumed"`` when historical MVA=MW fallback was used.
    """

    contributions: tuple["ResourceReactiveContribution", ...]
    total_ibr_mva: float
    source_fault_level_mva: float
    aggregate_fault_level_mva: float
    composite_scr: float
    scr_band: str
    gfl_gfm_recommendation: str
    gross_q_available_mvar: float
    collector_transformer_q_loss_mvar: float
    aggregate_q_available_mvar: float
    aggregate_q_required_mvar: float
    aggregate_q_shortfall_mvar: float
    inside_pq_box: bool
    reference_p_mw: float
    pf_required_min: float
    pf_required_max: float
    n_resources: int = 0
    method: str = "static_poc_aggregation"
    bankable: bool = False
    provenance: str = _POC_AGGREGATION_PROVENANCE
    notes: str = ""
    total_rated_mw: float | None = None
    active_power_basis: str = "legacy_mva_assumed"


# ─────────────────────────────────────────────────────────────────────────────
# D4a (#875) — RMS ride-through (fault-ride-through) dynamics contract.
#
# The reactive/SCR screens above are STEADY-STATE; D4a adds the DYNAMIC question:
# "does the plant ride through a voltage dip (LVRT) / swell (HVRT) / frequency
# excursion, per the grid-code envelope?". The dynamics core
# (:mod:`analytics.grid.ride_through`) runs one generic WECC IBR RMS case per kind
# through ANDES and reports whether the time-domain solve rode it through. Like the
# other grid screens this is design-stage ADVISORY (``bankable=False``): the generic
# WECC model is NOT the OEM-certified ``.dyr``/``.dll``, and a true FRT compliance
# study is an EMT (PSCAD/EMTP) run against the utility base case. It NEVER feeds the
# finance engine (committed scenarios stay byte-identical / KPI-neutral).
# ─────────────────────────────────────────────────────────────────────────────

_RIDE_THROUGH_PROVENANCE = (
    "In-house Python design-stage RMS ride-through screen (ANDES positive-sequence "
    "time-domain; GENERIC WECC IBR model — REGCA1/REECA1/REPCA1 — NOT the OEM-certified "
    ".dyr/.dll). Screening-grade: a true fault-ride-through compliance study is an EMT "
    "(PSCAD/EMTP) run against the utility's confidential base case with the OEM binaries. "
    "NOT the utility-accepted bankable connection study."
)

_RIDE_THROUGH_DISCLAIMER = (
    "GENERIC WECC model, NOT the OEM-certified .dyr/.dll — advisory screening only; "
    "confirm with an EMT FRT study against the utility base case."
)


@dataclass(frozen=True)
class RideThroughResult(ContractMixin):
    """Advisory RMS ride-through (fault-ride-through) screen for one case (issue #875).

    Emitted by :mod:`analytics.grid.ride_through` for one of the three grid-code
    ride-through cases — ``"lvrt"`` (voltage dip), ``"hvrt"`` (voltage swell), or
    ``"frequency"`` (a frequency excursion). It reports whether the ANDES RMS
    time-domain solve rode the disturbance through, using the GENERIC WECC IBR model.
    ADVISORY only (``bankable=False``): the generic model is not the OEM-certified
    ``.dyr``/``.dll`` and a true FRT study is an EMT run — the ``disclaimer`` field
    carries that caveat. It never feeds the finance engine (KPI-neutral).

    Fields
        case: the ride-through case kind (``"lvrt"`` | ``"hvrt"`` | ``"frequency"``).
        ran: True iff the ANDES RMS solve was actually EXECUTED for this case (the
            dynamic-study gate was on AND a candidate ANDES case loaded and the TDS ran).
            It stays True for an early-terminated / diverged solve — the solver DID run, it
            just did not exit cleanly. It is False whenever the gate was off (envelope
            parsed / case set up but ANDES not run) or every candidate case failed to
            LOAD/SET UP (a genuine setup failure — no network could be built to attempt the
            solve). ``ran`` says only "did the solver run" — it is NOT a compliance verdict;
            read ``rode_through`` for that.
        converged: raw RMS-solve SMOKE TEST — whether the ANDES time-domain solve exited
            cleanly (``exit_code == 0``). Convergence is necessary but NOT sufficient for
            ride-through: a solve can converge to a state where the IBR has tripped or the
            bus voltage has collapsed/failed to recover. NEVER read convergence as
            compliance. False when the solve did not run, diverged, or terminated early on
            a stability-criteria violation.
        rode_through: the COMPLIANCE VERDICT. True = the disturbance was ridden through.
            False = a real breach — this covers BOTH a cleanly converged solve that did not
            recover / tripped the IBR (graded on the PHYSICAL ENVELOPE: post-fault recovered
            bus voltage vs the entry threshold + IBR-trip detection), AND an
            UNSTABLE / early-terminated / diverged LVRT solve under an APPLIED fault (the
            solve blew up because the bus collapsed — the plant did not ride through). It is
            NEVER read from the raw ``converged`` flag. ``None`` = NOT-RUN / UNSUPPORTED: the
            disturbance was not modeled (unmodeled HVRT / frequency), the dynamic-study gate
            was off, or a genuine case-setup failure meant no solve could be attempted at
            all. An honest ``None`` is preferred over a spurious ``True``, but a diverged
            solve under an applied fault is evidence of FAILURE (False), not absence of
            evidence (None).
        target_pu: the voltage ride-through threshold (pu) the case probes — the LVRT /
            HVRT entry pu (``None`` for the frequency case).
        target_hz: the frequency (Hz) the frequency case probes (``None`` for voltage
            cases).
        k_factor: the fault-current (reactive) injection gain the grid code demands for
            this case (0.0 for the frequency case).
        min_voltage_pu / max_voltage_pu: the deepest / highest bus voltage (pu) over the
            simulation — the depth of the dip / height of the swell the IBRs rode
            (``None`` when the solve did not run).
        freq_extreme_hz: the measured frequency EXTREME (Hz) — the nadir/zenith furthest
            from nominal — for the ``"frequency"`` case (``None`` for the voltage cases and
            when the frequency solve did not run). This is the physically-measured dynamic
            nadir the D5c combined-frequency study surfaces instead of a NOT-RUN.
        n_devices: the number of WECC IBR / synchronous devices on the dynamics case.
        disclaimer: the fixed "generic WECC model, NOT the OEM-certified .dyr/.dll"
            caveat (a distinct field so downstream reports cannot drop it).
    """

    case: str
    ran: bool
    converged: bool
    rode_through: bool | None = None
    target_pu: float | None = None
    target_hz: float | None = None
    k_factor: float = 0.0
    min_voltage_pu: float | None = None
    max_voltage_pu: float | None = None
    freq_extreme_hz: float | None = None
    n_devices: int = 0
    method: str = "andes_rms"
    bankable: bool = False
    disclaimer: str = _RIDE_THROUGH_DISCLAIMER
    provenance: str = _RIDE_THROUGH_PROVENANCE
    detail: str = ""

    @classmethod
    def from_case(
        cls,
        *,
        case: str,
        ran: bool,
        converged: bool,
        rode_through: bool | None = None,
        target_pu: float | None = None,
        target_hz: float | None = None,
        k_factor: float = 0.0,
        min_voltage_pu: float | None = None,
        max_voltage_pu: float | None = None,
        freq_extreme_hz: float | None = None,
        n_devices: int = 0,
        method: str = "andes_rms",
        provenance: str = _RIDE_THROUGH_PROVENANCE,
        detail: str = "",
    ) -> "RideThroughResult":
        """Build the advisory ride-through result for one case.

        ``bankable`` is always ``False`` (in-house generic-WECC screen) and the fixed
        OEM-model ``disclaimer`` is always stamped, so no downstream emitter can present
        the screen as a certified FRT compliance result. ``rode_through`` is the
        envelope-derived compliance verdict (``None`` = NOT-RUN / UNSUPPORTED); it is NOT
        defaulted from ``converged`` — the caller must pass the physically-derived value.
        """
        return cls(
            case=case,
            ran=bool(ran),
            converged=bool(converged),
            rode_through=rode_through,
            target_pu=target_pu,
            target_hz=target_hz,
            k_factor=k_factor,
            min_voltage_pu=min_voltage_pu,
            max_voltage_pu=max_voltage_pu,
            freq_extreme_hz=freq_extreme_hz,
            n_devices=n_devices,
            method=method,
            bankable=False,
            disclaimer=_RIDE_THROUGH_DISCLAIMER,
            provenance=provenance,
            detail=detail,
        )


# ─────────────────────────────────────────────────────────────────────────────
# D5a (#879) — shared BESS state-of-charge model + reserve-split accounting.
#
# The grid-capability plug-ins above answer converter/PQ questions at a POINT in
# time; D5a adds the ENERGY-ACCOUNTING question that every downstream multi-service
# BESS study (firming, frequency response, curtailment absorption — D5c/D6) must
# share: given the battery's usable energy at a state-of-charge, how much MWh can be
# committed to each reserve, and can the SAME MWh be claimed by more than one service?
#
# The FOUNDATIONAL invariant this contract centralizes: the sum of the reserves
# allocated in a given flow direction MUST NOT exceed the usable headroom in that
# direction at the given SoC — a request that exceeds it is REJECTED with an explicit
# shortfall, NEVER silently over-allocated (NO SPURIOUS PASS). Discharge services
# (firming + frequency-response down-regulation / droop discharge) draw from the
# energy ABOVE the min-SoC floor; curtailment-absorption charges into the room BELOW
# the max-SoC ceiling. The two directions are physically distinct energy pools, so a
# split is feasible only when BOTH directions clear.
#
# Like the other grid contracts these are design-stage ADVISORY (``bankable=False``)
# and NEVER feed the finance engine, so committed scenarios stay byte-identical
# (KPI-neutral). A later dolphin (D5c/D6) wires this SoC model into the multi-service
# dispatch; here it is a standalone, config-level accounting contract.
# ─────────────────────────────────────────────────────────────────────────────

_BESS_SOC_PROVENANCE = (
    "In-house Python design-stage BESS state-of-charge + reserve-split accounting: "
    "usable energy = nameplate * SoH, bounded by the [min_soc, max_soc] operating "
    "window; multi-service reserves (firming / frequency-response / curtailment "
    "absorption) allocated against the direction-specific headroom with a strict "
    "no-double-count energy invariant. Advisory / config-level ONLY — NOT a dispatch "
    "optimisation and NOT the utility-accepted bankable study."
)


# ─────────────────────────────────────────────────────────────────────────────
# D7 (#883) — harmonics / flicker + frequency-headroom SCR-coupled screen contract.
#
# The SCR / reactive / ride-through screens above answer stiffness, steady-state
# reactive and dynamic ride-through. D7 adds the POWER-QUALITY question, and it is
# EXPLICITLY SCR-COUPLED: harmonic voltage distortion and flicker Pst at the POC
# both WORSEN as the SCR (grid stiffness) drops, because the injected harmonic
# current and flicker current see a weaker (higher-impedance) grid. The screen also
# indexes the IEEE 519:2022 voltage/current-distortion limits by the D1 Isc/IL (SCR)
# ratio — the limit table is itself a function of grid stiffness — and sizes the
# frequency-response de-load / droop headroom (energy foregone) from the grid-code
# frequency ride-through band. Like every other grid screen this is design-stage
# ADVISORY (``bankable=False``); it is a SCREENING APPROXIMATION that DEGRADES as SCR
# falls, NOT a standalone pass/fail — a true harmonic/flicker study is a frequency-
# domain PSS/E or PowerFactory scan against the utility's confidential harmonic base
# case with the OEM current-emission spectra. It NEVER feeds the finance engine
# (committed scenarios stay byte-identical / KPI-neutral).
# ─────────────────────────────────────────────────────────────────────────────

_HARMONIC_SCREEN_PROVENANCE = (
    "In-house Python design-stage harmonics/flicker + frequency-headroom screen "
    "(SCR-coupled Zbus(h) harmonic-voltage estimate vs IEEE 519:2022 limits indexed by "
    "Isc/IL; IEC 61400-21 flicker Pst from POC Ssc; frequency-response de-load/droop "
    "headroom from the grid-code ride-through band). SCREENING APPROXIMATION that "
    "DEGRADES as SCR falls — NOT a standalone pass/fail and NOT the utility-accepted "
    "bankable study (CEB/NSCC require a frequency-domain PSS/E or PowerFactory harmonic "
    "scan against their confidential base case with the OEM current-emission spectra)."
)

_HARMONIC_SCREEN_DISCLAIMER = (
    "SCR-COUPLED SCREENING APPROXIMATION — harmonic voltage + flicker WORSEN as SCR "
    "drops; degrades as the grid weakens. NOT a standalone pass/fail; confirm with a "
    "frequency-domain harmonic study against the utility base case."
)

_CURTAILMENT_SHARE_PROVENANCE = (
    "In-house Python design-stage OpenDSSDirect QSTS (quasi-static time-series) "
    "curtailment split: per-tech generation profiles injected against an EXPLICITLY "
    "CLASSIFIED feeder input (load-flow feasibility solved), curtailed energy integrated "
    "over the year and "
    "split into DEEMED-PAID (grid-instructed — an EXPLICIT committed operator/feeder-limit "
    "schedule, NOT a monitor heuristic — paid as deemed energy under the CEB SPPA, so "
    "KPI-neutral) vs SELF-CURTAILED (physical export-cap shed of the injected generation — "
    "a real energy loss), with export-cap surplus optionally recovered into the shared BESS "
    "SoC (energy-conserved). ADVISORY / config-level ONLY — synthetic/test inputs are "
    "machine-labelled, non-site-representative, nonbankable, and refused by canonical "
    "finance; D6b may consume only a separately eligible site/utility result. NOT the "
    "utility-accepted bankable hosting-capacity study (that is a QSTS against the TSO base "
    "feeder with the OEM inverter models)."
)

# Issue #923 feeder-evidence vocabulary.  A filesystem path is not evidence of what a
# model represents, so every enabled QSTS path must carry one of these explicit kinds.
# Keep the vocabulary beside the shared result contract (CCCDIR) so grid, finance, API,
# and report consumers cannot invent subtly different tokens.
FEEDER_INPUT_KINDS = frozenset(
    {
        "utility_observed_model",
        "engineer_prepared_site_model",
        "synthetic_placeholder",
        "test_fixture",
    }
)
CANONICAL_FEEDER_INPUT_KINDS = frozenset(
    {"utility_observed_model", "engineer_prepared_site_model"}
)
SYNTHETIC_FEEDER_INPUT_KINDS = frozenset({"synthetic_placeholder", "test_fixture"})

# Issue #1072 output/evidence vocabulary. Keep the exact user-mandated warning beside the
# shared contracts (CCCDIR): grid, finance, API, and report consumers must not invent a
# softer synonym or accidentally strip it from a synthetic process-provenance artifact.
SYNTHETIC_PROCESS_PROVENANCE_WARNING = (
    "based on synthetic data - non-bankable - only for process provenance purposes"
)
QSTS_RUN_MANIFEST_SCHEMA = "dutchbay_qsts_run_manifest_v1"
QSTS_SYNTHETIC_OUTPUT_CLASS = "synthetic_process_provenance"
QSTS_CONTROLLED_OUTPUT_CLASS = "controlled_input_nonbankable"
SYNTHETIC_QSTS_OUTPUT_SCHEMA = "dutchbay.synthetic_qsts_output_records.v1"
SYNTHETIC_INPUT_HANDOFF_SCHEMA = "dutchbay_synthetic_qsts_input_handoff_v1"
SYNTHETIC_PROCESS_PROVENANCE_REPORT_SCHEMA = (
    "dutchbay.synthetic_process_provenance_financial_report.v1"
)


def _is_exact_sha256(value: object) -> bool:
    """Return whether ``value`` is an exact lowercase SHA-256 digest."""

    return bool(
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


@dataclass(frozen=True)
class QSTSRunManifest(ContractMixin):
    """Concise, typed receipt binding a QSTS result to its accepted runtime evidence.

    This is deliberately a *run receipt*, not a bankability certificate. It records the
    externally verified package identity and immutable payload digests that actually fed
    QSTS accounting, while structurally refusing lender, board, approval, release, and
    bankability claims. Synthetic/test receipts also carry the exact mandatory warning and
    a segregated output class.
    """

    schema: str
    package_id: str
    input_kind: str
    output_class: str
    payload_sha256: tuple[tuple[str, str], ...]
    source_manifest_sha256: str | None = None
    evidence_manifest_sha256: str | None = None
    finance_wiring_mode: str | None = None
    finance_wiring_enabled: bool = False
    canonical_finance_eligible: bool = False
    required_warning: str | None = None
    bankable: bool = False
    lender_eligible: bool = False
    board_approval_eligible: bool = False
    release_eligible: bool = False

    def __post_init__(self) -> None:
        """Refuse cross-mode identities and any manufactured approval claim."""

        if self.schema != QSTS_RUN_MANIFEST_SCHEMA:
            raise ValueError(
                "QSTSRunManifest.schema must be "
                f"{QSTS_RUN_MANIFEST_SCHEMA!r}, got {self.schema!r}."
            )
        if not isinstance(self.package_id, str) or not self.package_id.strip():
            raise ValueError("QSTSRunManifest.package_id must be a non-empty string.")
        if self.input_kind not in FEEDER_INPUT_KINDS:
            raise ValueError(
                "QSTSRunManifest.input_kind must be one of "
                f"{sorted(FEEDER_INPUT_KINDS)}, got {self.input_kind!r}."
            )
        if self.finance_wiring_mode is not None and (
            not isinstance(self.finance_wiring_mode, str)
            or self.finance_wiring_mode not in {"canonical", "synthetic_counterfactual"}
        ):
            raise ValueError(
                "QSTSRunManifest.finance_wiring_mode must be None, 'canonical', or "
                f"'synthetic_counterfactual', got {self.finance_wiring_mode!r}."
            )
        for field_name in (
            "finance_wiring_enabled",
            "canonical_finance_eligible",
            "bankable",
            "lender_eligible",
            "board_approval_eligible",
            "release_eligible",
        ):
            if type(getattr(self, field_name)) is not bool:  # noqa: E721
                raise ValueError(
                    f"QSTSRunManifest.{field_name} must be a literal boolean."
                )
        if any(
            (
                self.bankable,
                self.lender_eligible,
                self.board_approval_eligible,
                self.release_eligible,
            )
        ):
            raise ValueError(
                "A #1072 QSTS run receipt cannot claim bankable, lender, board, approval, "
                "or release eligibility. Those gates require separate real-data evidence "
                "and sign-off."
            )

        seen_paths: set[str] = set()
        if not isinstance(self.payload_sha256, tuple) or not self.payload_sha256:
            raise ValueError(
                "QSTSRunManifest.payload_sha256 must contain at least one accepted payload."
            )
        for item in self.payload_sha256:
            if (
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], str)
                or not item[0]
                or item[0].startswith(("/", "~"))
                or "\\" in item[0]
                or any(part in {"", ".", ".."} for part in item[0].split("/"))
                or not _is_exact_sha256(item[1])
            ):
                raise ValueError(
                    "QSTSRunManifest.payload_sha256 entries must be "
                    "(non-empty relative path, lowercase SHA-256) tuples."
                )
            if item[0] in seen_paths:
                raise ValueError(
                    f"QSTSRunManifest.payload_sha256 repeats path {item[0]!r}."
                )
            seen_paths.add(item[0])

        if self.source_manifest_sha256 is not None and not _is_exact_sha256(
            self.source_manifest_sha256
        ):
            raise ValueError(
                "QSTSRunManifest.source_manifest_sha256 must be None or an exact "
                "lowercase SHA-256 digest."
            )
        if self.evidence_manifest_sha256 is not None and not _is_exact_sha256(
            self.evidence_manifest_sha256
        ):
            raise ValueError(
                "QSTSRunManifest.evidence_manifest_sha256 must be None or an exact "
                "lowercase SHA-256 digest."
            )

        if self.input_kind in SYNTHETIC_FEEDER_INPUT_KINDS:
            if (
                self.output_class != QSTS_SYNTHETIC_OUTPUT_CLASS
                or self.required_warning != SYNTHETIC_PROCESS_PROVENANCE_WARNING
                or self.canonical_finance_eligible is not False
                or self.finance_wiring_enabled is not False
                or self.finance_wiring_mode == "canonical"
            ):
                raise ValueError(
                    "Synthetic/test QSTS receipts require the segregated "
                    "synthetic_process_provenance output class, the exact mandatory "
                    "warning, finance_wiring_enabled=false, and "
                    "canonical_finance_eligible=false."
                )
            if self.evidence_manifest_sha256 is not None:
                raise ValueError(
                    "Synthetic/test QSTS receipts cannot carry a real/site evidence "
                    "manifest identity."
                )
            if (
                self.input_kind == "synthetic_placeholder"
                and self.source_manifest_sha256 is None
            ):
                raise ValueError(
                    "A synthetic_placeholder QSTS receipt requires its externally pinned "
                    "source manifest identity."
                )
        else:
            if (
                self.output_class != QSTS_CONTROLLED_OUTPUT_CLASS
                or self.required_warning is not None
                or self.evidence_manifest_sha256 is None
                or self.source_manifest_sha256 is not None
                or self.finance_wiring_mode == "synthetic_counterfactual"
            ):
                raise ValueError(
                    "Utility/site QSTS receipts require the controlled_input_nonbankable "
                    "output class and a real/site evidence manifest identity, with no "
                    "synthetic source identity or warning."
                )
            if self.finance_wiring_enabled is True and (
                self.finance_wiring_mode != "canonical"
                or self.canonical_finance_eligible is not True
            ):
                raise ValueError(
                    "An enabled utility/site QSTS receipt requires canonical mode and "
                    "canonical_finance_eligible=true."
                )
            if self.canonical_finance_eligible is True and (
                self.finance_wiring_mode != "canonical"
            ):
                raise ValueError(
                    "QSTSRunManifest.canonical_finance_eligible=true requires canonical "
                    "finance mode."
                )


@dataclass(frozen=True)
class QSTSSolveTelemetry(ContractMixin):
    """Concise whole-horizon OpenDSS execution telemetry."""

    attempted_steps: int
    converged_steps: int
    nonconverged_steps: int
    first_nonconverged_step: int | None
    last_nonconverged_step: int | None
    monitoring_configured: bool
    voltage_min_limit_pu: float | None = None
    voltage_max_limit_pu: float | None = None
    thermal_limit_pct_norm: float | None = None
    voltage_violation_steps: int | None = None
    thermal_violation_steps: int | None = None
    generator_activation_steps: int = 0
    generator_setpoint_mismatch_steps: int = 0
    observed_voltage_min_pu: float | None = None
    observed_voltage_max_pu: float | None = None
    observed_max_pct_norm: float | None = None

    def __post_init__(self) -> None:
        """Reject contradictory counts, indexes, or partially declared monitoring."""

        for field_name in ("attempted_steps", "converged_steps", "nonconverged_steps"):
            value = getattr(self, field_name)
            if type(value) is not int or value < 0:  # noqa: E721
                raise ValueError(
                    f"QSTSSolveTelemetry.{field_name} must be a non-negative int."
                )
        for field_name in (
            "generator_activation_steps",
            "generator_setpoint_mismatch_steps",
        ):
            value = getattr(self, field_name)
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or not 0 <= value <= self.attempted_steps
            ):
                raise ValueError(f"QSTSSolveTelemetry.{field_name} is invalid.")
        if self.generator_setpoint_mismatch_steps > self.generator_activation_steps:
            raise ValueError(
                "QSTS setpoint mismatches cannot exceed generator activations."
            )
        if self.attempted_steps != self.converged_steps + self.nonconverged_steps:
            raise ValueError(
                "QSTS attempted steps must equal converged plus non-converged steps."
            )
        if type(self.monitoring_configured) is not bool:  # noqa: E721
            raise ValueError("QSTSSolveTelemetry.monitoring_configured must be bool.")
        if self.nonconverged_steps == 0:
            if (
                self.first_nonconverged_step is not None
                or self.last_nonconverged_step is not None
            ):
                raise ValueError("Converged QSTS telemetry cannot name failing steps.")
        else:
            first = self.first_nonconverged_step
            last = self.last_nonconverged_step
            if (
                type(first) is not int
                or type(last) is not int
                or first < 0
                or last < first
                or last >= self.attempted_steps
            ):
                raise ValueError("QSTS failing-step indexes are invalid.")
        configured_monitor_fields = (
            "voltage_min_limit_pu",
            "voltage_max_limit_pu",
            "thermal_limit_pct_norm",
            "voltage_violation_steps",
            "thermal_violation_steps",
        )
        observed_monitor_fields = (
            "observed_voltage_min_pu",
            "observed_voltage_max_pu",
            "observed_max_pct_norm",
        )
        configured_values = tuple(
            getattr(self, name) for name in configured_monitor_fields
        )
        observed_values = tuple(getattr(self, name) for name in observed_monitor_fields)
        if self.monitoring_configured:
            if any(value is None for value in configured_values) or (
                self.converged_steps > 0
                and any(value is None for value in observed_values)
            ):
                raise ValueError(
                    "Configured QSTS monitoring requires its limits/counts and observed "
                    "values for every horizon containing a converged step."
                )
            if self.converged_steps == 0 and any(
                value is not None for value in observed_values
            ):
                raise ValueError(
                    "QSTS monitoring cannot report observed values when no step converged."
                )
            assert self.voltage_min_limit_pu is not None
            assert self.voltage_max_limit_pu is not None
            assert self.thermal_limit_pct_norm is not None
            low = float(self.voltage_min_limit_pu)
            high = float(self.voltage_max_limit_pu)
            thermal = float(self.thermal_limit_pct_norm)
            if (
                any(not math.isfinite(value) for value in (low, high, thermal))
                or not 0.0 < low < high
                or thermal <= 0.0
            ):
                raise ValueError("QSTS voltage/thermal monitoring limits are invalid.")
            if self.converged_steps > 0:
                assert self.observed_voltage_min_pu is not None
                assert self.observed_voltage_max_pu is not None
                assert self.observed_max_pct_norm is not None
                observed_low = float(self.observed_voltage_min_pu)
                observed_high = float(self.observed_voltage_max_pu)
                observed_thermal = float(self.observed_max_pct_norm)
                if (
                    any(
                        not math.isfinite(value)
                        for value in (observed_low, observed_high, observed_thermal)
                    )
                    or not 0.0 <= observed_low <= observed_high
                    or observed_thermal < 0.0
                ):
                    raise ValueError("QSTS observed monitoring values are invalid.")
            for field_name in ("voltage_violation_steps", "thermal_violation_steps"):
                value = getattr(self, field_name)
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or not 0 <= value <= self.attempted_steps
                ):
                    raise ValueError(f"QSTSSolveTelemetry.{field_name} is invalid.")
        elif any(value is not None for value in (*configured_values, *observed_values)):
            raise ValueError(
                "Unconfigured QSTS monitoring must leave monitor fields null."
            )


@dataclass(frozen=True)
class SyntheticInputSourceRecord(ContractMixin):
    """One source identity retained by a governed synthetic input handoff."""

    logical_id: str
    sha256: str
    source_path: str | None
    note: str | None = None

    def __post_init__(self) -> None:
        """Reject empty identities, unsafe paths, and malformed digests."""

        if not isinstance(self.logical_id, str) or not self.logical_id.strip():
            raise ValueError("SyntheticInputSourceRecord.logical_id must be non-empty.")
        if not _is_exact_sha256(self.sha256):
            raise ValueError(
                "SyntheticInputSourceRecord.sha256 must be an exact lowercase SHA-256."
            )
        if self.source_path is not None and (
            not isinstance(self.source_path, str)
            or not self.source_path
            or self.source_path.startswith(("/", "~"))
            or "\\" in self.source_path
            or any(part in {"", ".", ".."} for part in self.source_path.split("/"))
        ):
            raise ValueError(
                "SyntheticInputSourceRecord.source_path must be None or a safe "
                "repository-relative path."
            )
        if self.note is not None and (
            not isinstance(self.note, str) or not self.note.strip()
        ):
            raise ValueError(
                "SyntheticInputSourceRecord.note must be None or non-empty."
            )


@dataclass(frozen=True)
class SyntheticInputArtifactRecord(ContractMixin):
    """One authenticated package payload exposed by the synthetic handoff."""

    relative_path: str
    sha256: str
    byte_length: int
    media_type: str

    def __post_init__(self) -> None:
        """Reject unsafe paths, malformed digests, and incomplete metadata."""

        if (
            not isinstance(self.relative_path, str)
            or not self.relative_path
            or self.relative_path.startswith(("/", "~"))
            or "\\" in self.relative_path
            or any(part in {"", ".", ".."} for part in self.relative_path.split("/"))
        ):
            raise ValueError(
                "SyntheticInputArtifactRecord.relative_path must be a safe relative path."
            )
        if not _is_exact_sha256(self.sha256):
            raise ValueError(
                "SyntheticInputArtifactRecord.sha256 must be an exact lowercase SHA-256."
            )
        if type(self.byte_length) is not int or self.byte_length <= 0:  # noqa: E721
            raise ValueError(
                "SyntheticInputArtifactRecord.byte_length must be a positive integer."
            )
        if not isinstance(self.media_type, str) or not self.media_type.strip():
            raise ValueError(
                "SyntheticInputArtifactRecord.media_type must be a non-empty string."
            )


@dataclass(frozen=True)
class SyntheticInputRecordHandoff(ContractMixin):
    """Authenticated #1077 input-only handoff to the synthetic QSTS execution gate.

    This contract deliberately has no AEP, curtailment, convergence, KPI, or finance
    outcome fields. It binds the exact generated package and runtime-exposed input values
    while structurally fixing every evidence, publication, and finance eligibility flag to
    false. The detached handoff digest is external and therefore is not a field here.
    """

    schema: str
    issue: int
    handoff_target_issue: int
    generated_at_utc: str
    repository_commit: str
    engine_version: str
    package_schema: str
    package_manifest_path: str
    package_manifest_sha256: str
    resolved_generator_config_sha256: str
    generator_code_sha256: str
    verifier_code_sha256: str
    adapter_code_sha256: str
    generator_version: str
    random_seed: int
    algorithm: str
    profile_path: str
    profile_sha256: str
    profile_values_sha256: str
    profile_row_count: int
    profile_start_utc: str
    profile_end_utc: str
    profile_timezone: str
    profile_timestep_hours: float
    profile_unit: str
    export_cap_mw: float
    feeder_master_path: str
    source_records: tuple[SyntheticInputSourceRecord, ...]
    artifact_records: tuple[SyntheticInputArtifactRecord, ...]
    limitation_records: tuple[str, ...]
    assumption_locations: tuple[str, ...]
    opendss_compile_status: str
    convergence_status: str
    operator_schedule_present: bool
    operator_schedule_status: str
    input_kind: str
    output_class: str
    required_warning: str
    generated_input: bool
    observed_network_data: bool
    site_representative: bool
    canonical_finance_eligible: bool
    bankable: bool
    publishable: bool
    lender_eligible: bool
    board_eligible: bool
    qsts_executed: bool
    finance_executed: bool

    def model_dump(self) -> dict[str, Any]:
        """Serialize nested immutable records into JSON-compatible collections."""

        payload = super().model_dump()
        payload["source_records"] = [
            record.model_dump() for record in self.source_records
        ]
        payload["artifact_records"] = [
            record.model_dump() for record in self.artifact_records
        ]
        payload["limitation_records"] = list(self.limitation_records)
        payload["assumption_locations"] = list(self.assumption_locations)
        return payload

    def __post_init__(self) -> None:
        """Fail closed on identity drift, evidence upgrades, or result leakage."""

        if self.schema != SYNTHETIC_INPUT_HANDOFF_SCHEMA:
            raise ValueError(
                "SyntheticInputRecordHandoff.schema must be "
                f"{SYNTHETIC_INPUT_HANDOFF_SCHEMA!r}."
            )
        if self.issue != 1077 or self.handoff_target_issue != 1073:
            raise ValueError(
                "SyntheticInputRecordHandoff must remain the #1077 input handoff to #1073."
            )
        try:
            generated_at = datetime.fromisoformat(
                self.generated_at_utc.replace("Z", "+00:00")
            )
        except (AttributeError, ValueError) as exc:
            raise ValueError(
                "SyntheticInputRecordHandoff.generated_at_utc must be ISO-8601."
            ) from exc
        if (
            generated_at.tzinfo is None
            or generated_at.utcoffset() != timezone.utc.utcoffset(generated_at)
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff.generated_at_utc must be explicit UTC."
            )
        if (
            not isinstance(self.repository_commit, str)
            or len(self.repository_commit) != 40
            or any(
                character not in "0123456789abcdef"
                for character in self.repository_commit
            )
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff.repository_commit must be an exact "
                "lowercase 40-character Git SHA."
            )
        if self.package_schema != "dutchbay.issue923.synthetic_feeder_manifest.v1":
            raise ValueError(
                "SyntheticInputRecordHandoff.package_schema must name the governed "
                "synthetic feeder manifest schema."
            )
        for field_name in ("engine_version", "generator_version", "algorithm"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"SyntheticInputRecordHandoff.{field_name} must be non-empty."
                )
        if type(self.random_seed) is not int or self.random_seed < 0:  # noqa: E721
            raise ValueError(
                "SyntheticInputRecordHandoff.random_seed must be a non-negative integer."
            )
        for field_name in (
            "package_manifest_sha256",
            "resolved_generator_config_sha256",
            "generator_code_sha256",
            "verifier_code_sha256",
            "adapter_code_sha256",
            "profile_sha256",
            "profile_values_sha256",
        ):
            if not _is_exact_sha256(getattr(self, field_name)):
                raise ValueError(
                    f"SyntheticInputRecordHandoff.{field_name} must be an exact "
                    "lowercase SHA-256."
                )
        for field_name in (
            "package_manifest_path",
            "profile_path",
            "feeder_master_path",
        ):
            value = getattr(self, field_name)
            if (
                not isinstance(value, str)
                or not value
                or value.startswith(("/", "~"))
                or "\\" in value
                or any(part in {"", ".", ".."} for part in value.split("/"))
            ):
                raise ValueError(
                    f"SyntheticInputRecordHandoff.{field_name} must be a safe relative path."
                )
        if self.profile_row_count != 8760:
            raise ValueError(
                "SyntheticInputRecordHandoff.profile_row_count must be exactly 8760."
            )
        if self.profile_timezone != "UTC" or self.profile_unit != "MW":
            raise ValueError(
                "SyntheticInputRecordHandoff profile timezone/unit must be UTC/MW."
            )
        if self.profile_timestep_hours != 1.0:
            raise ValueError(
                "SyntheticInputRecordHandoff.profile_timestep_hours must be 1.0."
            )
        if (
            self.profile_start_utc != "2021-01-01T00:00:00Z"
            or self.profile_end_utc != "2021-12-31T23:00:00Z"
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff must retain the complete governed 2021 "
                "UTC timestamp horizon."
            )
        if (
            type(self.export_cap_mw) not in {int, float}
            or not math.isfinite(self.export_cap_mw)
            or self.export_cap_mw <= 0
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff.export_cap_mw must be positive."
            )
        if self.generator_code_sha256 != self.verifier_code_sha256:
            raise ValueError(
                "The #1077 generator and verifier identities must name their shared "
                "governed source module."
            )
        if self.opendss_compile_status != "passed_compile_only_no_convergence_claim":
            raise ValueError(
                "The #1077 handoff requires the detached OpenDSS compile-only gate."
            )
        if self.convergence_status != "not_examined_deferred_issue_923_C":
            raise ValueError(
                "The #1077 handoff must defer timestep convergence to #1073."
            )
        if (
            self.operator_schedule_present is not False
            or self.operator_schedule_status
            != ("absent_no_observed_operator_instructions")
        ):
            raise ValueError(
                "The #1077 handoff must explicitly retain the absence of an operator "
                "instruction schedule."
            )
        if (
            self.input_kind != "synthetic_placeholder"
            or self.output_class != QSTS_SYNTHETIC_OUTPUT_CLASS
            or self.required_warning != SYNTHETIC_PROCESS_PROVENANCE_WARNING
        ):
            raise ValueError(
                "The #1077 handoff requires the synthetic_placeholder classification, "
                "segregated output class, and exact mandatory warning."
            )
        expected_flags = {
            "generated_input": True,
            "observed_network_data": False,
            "site_representative": False,
            "canonical_finance_eligible": False,
            "bankable": False,
            "publishable": False,
            "lender_eligible": False,
            "board_eligible": False,
            "qsts_executed": False,
            "finance_executed": False,
        }
        for field_name, expected in expected_flags.items():
            value = getattr(self, field_name)
            if type(value) is not bool or value is not expected:  # noqa: E721
                raise ValueError(
                    f"SyntheticInputRecordHandoff.{field_name} must be {expected}."
                )
        required_source_ids = {
            "scenario",
            "era5_summary",
            "era5_request",
            "power_curves",
            "era5_calculator_config",
            "version_file",
            "frozen_issue_923_spec",
            "synthetic_chronology_decision",
            "generator_source",
        }
        if (
            not isinstance(self.source_records, tuple)
            or any(
                not isinstance(record, SyntheticInputSourceRecord)
                for record in self.source_records
            )
            or {record.logical_id for record in self.source_records}
            != required_source_ids
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff.source_records must contain the exact "
                "governed source set."
            )
        required_artifact_paths = {
            "feeder/Master.dss",
            "feeder/Source.dss",
            "feeder/Transformer.dss",
            "feeder/Connection.dss",
            "feeder/Plant.dss",
            "profile/generation_profile.csv",
            "manifest.json",
            "MANIFEST.sha256",
        }
        if (
            not isinstance(self.artifact_records, tuple)
            or any(
                not isinstance(record, SyntheticInputArtifactRecord)
                for record in self.artifact_records
            )
            or {record.relative_path for record in self.artifact_records}
            != required_artifact_paths
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff.artifact_records must contain the exact "
                "eight-file governed package."
            )
        artifact_sha256 = {
            record.relative_path: record.sha256 for record in self.artifact_records
        }
        source_sha256 = {
            record.logical_id: record.sha256 for record in self.source_records
        }
        if (
            artifact_sha256["manifest.json"] != self.package_manifest_sha256
            or artifact_sha256["profile/generation_profile.csv"] != self.profile_sha256
            or source_sha256["generator_source"] != self.generator_code_sha256
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff duplicated identities do not match their "
                "authenticated manifest, profile, or generator records."
            )
        if (
            not isinstance(self.limitation_records, tuple)
            or not self.limitation_records
            or any(
                not isinstance(value, str) or not value.strip()
                for value in self.limitation_records
            )
            or not isinstance(self.assumption_locations, tuple)
            or not self.assumption_locations
            or any(
                not isinstance(value, str) or not value.strip()
                for value in self.assumption_locations
            )
        ):
            raise ValueError(
                "SyntheticInputRecordHandoff must retain limitations and assumption locations."
            )


@dataclass(frozen=True)
class SyntheticQSTSOutputRecord(ContractMixin):
    """Governed #1073 synthetic AEP/QSTS result for the #1074 report gate only."""

    schema: str
    issue: int
    downstream_issue: int
    run_started_at_utc: str
    run_completed_at_utc: str
    repository_commit: str
    qsts_code_sha256: str
    orchestrator_code_sha256: str
    resolved_run_config_sha256: str
    python_version: str
    opendssdirect_version: str
    opendss_engine_version: str
    input_handoff_schema: str
    input_handoff_sha256: str
    input_package_manifest_sha256: str
    input_profile_sha256: str
    input_profile_values_sha256: str
    payload_records: tuple[SyntheticInputArtifactRecord, ...]
    profile_row_count: int
    profile_start_utc: str
    profile_end_utc: str
    profile_timezone: str
    profile_timestep_hours: float
    profile_unit: str
    synthetic_aep_mwh: float
    synthetic_aep_gwh: float
    aep_calculation_basis: str
    aep_integration_residual_mwh: float
    gross_energy_mwh: float
    delivered_energy_mwh: float
    deemed_paid_energy_mwh: float
    self_curtailed_pre_bess_mwh: float
    bess_recovered_energy_mwh: float
    self_curtailed_energy_mwh: float
    curtailed_total_mwh: float
    export_cap_breach_timesteps: int
    energy_balance_residual_mwh: float
    energy_balance_tolerance_mwh: float
    warning_category_counts: tuple[tuple[str, int], ...]
    error_category_counts: tuple[tuple[str, int], ...]
    operator_schedule_status: str
    solver_telemetry: QSTSSolveTelemetry
    qsts_run_manifest: QSTSRunManifest
    input_kind: str
    output_class: str
    required_warning: str
    generated_input: bool
    observed_network_data: bool
    site_representative: bool
    canonical_finance_eligible: bool
    bankable: bool
    publishable: bool
    lender_eligible: bool
    board_eligible: bool
    finance_wiring_enabled: bool
    finance_executed: bool
    qsts_executed: bool

    def model_dump(self) -> dict[str, Any]:
        """Serialize nested immutable records into JSON-compatible collections."""

        payload = super().model_dump()
        payload["payload_records"] = [
            record.model_dump() for record in self.payload_records
        ]
        payload["warning_category_counts"] = [
            [name, count] for name, count in self.warning_category_counts
        ]
        payload["error_category_counts"] = [
            [name, count] for name, count in self.error_category_counts
        ]
        return payload

    def __post_init__(self) -> None:
        """Reject incomplete execution, accounting drift, or evidence upgrades."""

        if self.schema != SYNTHETIC_QSTS_OUTPUT_SCHEMA:
            raise ValueError(
                f"SyntheticQSTSOutputRecord.schema must be {SYNTHETIC_QSTS_OUTPUT_SCHEMA!r}."
            )
        if self.issue != 1073 or self.downstream_issue != 1074:
            raise ValueError(
                "Synthetic QSTS output must remain the #1073 to #1074 handoff."
            )
        parsed_times: dict[str, datetime] = {}
        for field_name in ("run_started_at_utc", "run_completed_at_utc"):
            value = getattr(self, field_name)
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (AttributeError, ValueError) as exc:
                raise ValueError(f"{field_name} must be ISO-8601 UTC.") from exc
            if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(
                parsed
            ):
                raise ValueError(f"{field_name} must be explicit UTC.")
            parsed_times[field_name] = parsed
        if parsed_times["run_completed_at_utc"] < parsed_times["run_started_at_utc"]:
            raise ValueError("Synthetic QSTS run completion precedes its start.")
        if (
            not isinstance(self.repository_commit, str)
            or len(self.repository_commit) != 40
            or any(
                character not in "0123456789abcdef"
                for character in self.repository_commit
            )
        ):
            raise ValueError("repository_commit must be an exact lowercase Git SHA.")
        for field_name in (
            "qsts_code_sha256",
            "orchestrator_code_sha256",
            "resolved_run_config_sha256",
            "input_handoff_sha256",
            "input_package_manifest_sha256",
            "input_profile_sha256",
            "input_profile_values_sha256",
        ):
            if not _is_exact_sha256(getattr(self, field_name)):
                raise ValueError(f"{field_name} must be an exact lowercase SHA-256.")
        for field_name in (
            "python_version",
            "opendssdirect_version",
            "opendss_engine_version",
            "aep_calculation_basis",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be non-empty.")
        if (
            self.input_handoff_schema != SYNTHETIC_INPUT_HANDOFF_SCHEMA
            or self.profile_row_count != 8760
            or self.profile_start_utc != "2021-01-01T00:00:00Z"
            or self.profile_end_utc != "2021-12-31T23:00:00Z"
            or self.profile_timezone != "UTC"
            or self.profile_timestep_hours != 1.0
            or self.profile_unit != "MW"
        ):
            raise ValueError(
                "Synthetic QSTS output requires the complete governed UTC/MW horizon."
            )
        if (
            not isinstance(self.payload_records, tuple)
            or len(self.payload_records) != 8
            or any(
                not isinstance(value, SyntheticInputArtifactRecord)
                for value in self.payload_records
            )
        ):
            raise ValueError(
                "Synthetic QSTS output must retain all eight authenticated payload records."
            )
        numeric_fields = (
            "synthetic_aep_mwh",
            "synthetic_aep_gwh",
            "aep_integration_residual_mwh",
            "gross_energy_mwh",
            "delivered_energy_mwh",
            "deemed_paid_energy_mwh",
            "self_curtailed_pre_bess_mwh",
            "bess_recovered_energy_mwh",
            "self_curtailed_energy_mwh",
            "curtailed_total_mwh",
            "energy_balance_residual_mwh",
            "energy_balance_tolerance_mwh",
        )
        if any(
            type(getattr(self, name)) not in {int, float}
            or not math.isfinite(float(getattr(self, name)))
            for name in numeric_fields
        ):
            raise ValueError("Synthetic QSTS energy fields must be finite numbers.")
        tolerance = self.energy_balance_tolerance_mwh
        if tolerance <= 0.0:
            raise ValueError("energy_balance_tolerance_mwh must be positive.")
        for field_name in (
            "synthetic_aep_mwh",
            "synthetic_aep_gwh",
            "gross_energy_mwh",
            "delivered_energy_mwh",
            "deemed_paid_energy_mwh",
            "self_curtailed_pre_bess_mwh",
            "bess_recovered_energy_mwh",
            "self_curtailed_energy_mwh",
            "curtailed_total_mwh",
        ):
            if getattr(self, field_name) < 0.0:
                raise ValueError(f"{field_name} must be non-negative.")
        if not math.isclose(
            self.synthetic_aep_gwh,
            self.synthetic_aep_mwh / 1000.0,
            rel_tol=0.0,
            abs_tol=tolerance / 1000.0,
        ) or not math.isclose(
            self.synthetic_aep_mwh,
            self.gross_energy_mwh,
            rel_tol=0.0,
            abs_tol=tolerance,
        ):
            raise ValueError(
                "Synthetic AEP MWh/GWh/gross-energy identities do not reconcile."
            )
        expected_delivered = (
            self.gross_energy_mwh
            - self.deemed_paid_energy_mwh
            - self.self_curtailed_pre_bess_mwh
        )
        balance = self.gross_energy_mwh - (
            self.delivered_energy_mwh
            + self.deemed_paid_energy_mwh
            + self.self_curtailed_energy_mwh
            + self.bess_recovered_energy_mwh
        )
        if (
            abs(self.aep_integration_residual_mwh) > tolerance
            or abs(self.energy_balance_residual_mwh) > tolerance
            or not math.isclose(
                self.delivered_energy_mwh,
                expected_delivered,
                rel_tol=0.0,
                abs_tol=tolerance,
            )
            or not math.isclose(
                balance,
                self.energy_balance_residual_mwh,
                rel_tol=0.0,
                abs_tol=tolerance,
            )
            or not math.isclose(
                self.self_curtailed_pre_bess_mwh,
                self.self_curtailed_energy_mwh + self.bess_recovered_energy_mwh,
                rel_tol=0.0,
                abs_tol=tolerance,
            )
            or not math.isclose(
                self.curtailed_total_mwh,
                self.deemed_paid_energy_mwh + self.self_curtailed_pre_bess_mwh,
                rel_tol=0.0,
                abs_tol=tolerance,
            )
        ):
            raise ValueError("Synthetic QSTS energy accounting does not reconcile.")
        if (
            type(self.export_cap_breach_timesteps) is not int
            or not 0 <= self.export_cap_breach_timesteps <= 8760
        ):  # noqa: E721
            raise ValueError("export_cap_breach_timesteps is invalid.")
        for field_name in ("warning_category_counts", "error_category_counts"):
            values = getattr(self, field_name)
            if (
                not isinstance(values, tuple)
                or values != tuple(sorted(values))
                or len({name for name, _ in values}) != len(values)
                or any(
                    not isinstance(name, str)
                    or not name
                    or type(count) is not int
                    or count < 0
                    for name, count in values
                )  # noqa: E721
            ):
                raise ValueError(
                    f"{field_name} must be sorted unique non-negative counts."
                )
        telemetry = self.solver_telemetry
        if (
            not isinstance(telemetry, QSTSSolveTelemetry)
            or telemetry.attempted_steps != 8760
            or telemetry.converged_steps != 8760
            or telemetry.nonconverged_steps != 0
            or telemetry.generator_activation_steps != 8760
            or telemetry.generator_setpoint_mismatch_steps != 0
            or not telemetry.monitoring_configured
        ):
            raise ValueError(
                "Synthetic QSTS output requires 8,760 verified converged OpenDSS solves."
            )
        if not isinstance(self.qsts_run_manifest, QSTSRunManifest):
            raise ValueError("qsts_run_manifest must be the typed runtime receipt.")
        if (
            self.qsts_run_manifest.input_kind != "synthetic_placeholder"
            or self.qsts_run_manifest.source_manifest_sha256
            != self.input_package_manifest_sha256
            or self.qsts_run_manifest.finance_wiring_enabled
        ):
            raise ValueError(
                "Synthetic QSTS run manifest contradicts its authenticated input boundary."
            )
        if self.operator_schedule_status != "absent_no_observed_operator_instructions":
            raise ValueError(
                "Synthetic output must retain the absent observed operator schedule status."
            )
        if (
            self.input_kind != "synthetic_placeholder"
            or self.output_class != QSTS_SYNTHETIC_OUTPUT_CLASS
            or self.required_warning != SYNTHETIC_PROCESS_PROVENANCE_WARNING
        ):
            raise ValueError(
                "Synthetic output classification or required warning changed."
            )
        expected_flags = {
            "generated_input": True,
            "observed_network_data": False,
            "site_representative": False,
            "canonical_finance_eligible": False,
            "bankable": False,
            "publishable": False,
            "lender_eligible": False,
            "board_eligible": False,
            "finance_wiring_enabled": False,
            "finance_executed": False,
            "qsts_executed": True,
        }
        for field_name, expected in expected_flags.items():
            if (
                type(getattr(self, field_name)) is not bool
                or getattr(self, field_name) is not expected
            ):  # noqa: E721
                raise ValueError(
                    f"SyntheticQSTSOutputRecord.{field_name} must be {expected}."
                )


@dataclass(frozen=True)
class SyntheticFinanceKpis(ContractMixin):
    """One strict KPI snapshot for the segregated #1074 counterfactual."""

    project_irr: float
    equity_irr: float
    project_npv_usd: float
    minimum_dscr: float
    year1_net_generation_mwh: float
    lifetime_net_generation_mwh: float
    year1_revenue_usd: float
    lifetime_revenue_usd: float

    def __post_init__(self) -> None:
        """Reject non-finite or physically impossible report values."""

        for item in fields(self):
            value = getattr(self, item.name)
            if type(value) not in {int, float} or not math.isfinite(float(value)):
                raise ValueError(
                    f"SyntheticFinanceKpis.{item.name} must be a finite number."
                )


@dataclass(frozen=True)
class SyntheticFinanceKpiMovement(ContractMixin):
    """Baseline, synthetic counterfactual, and exact after-minus-before movement."""

    baseline: SyntheticFinanceKpis
    counterfactual: SyntheticFinanceKpis
    movement: SyntheticFinanceKpis

    def __post_init__(self) -> None:
        """Bind every displayed movement to its two evaluated endpoints."""

        if not all(
            isinstance(value, SyntheticFinanceKpis)
            for value in (self.baseline, self.counterfactual, self.movement)
        ):
            raise ValueError("Synthetic finance KPI movement requires typed snapshots.")
        for snapshot_name in ("baseline", "counterfactual"):
            snapshot = getattr(self, snapshot_name)
            for field_name in (
                "minimum_dscr",
                "year1_net_generation_mwh",
                "lifetime_net_generation_mwh",
                "year1_revenue_usd",
                "lifetime_revenue_usd",
            ):
                if getattr(snapshot, field_name) < 0.0:
                    raise ValueError(
                        f"Synthetic finance {snapshot_name} {field_name} must be "
                        "non-negative."
                    )
        for item in fields(SyntheticFinanceKpis):
            expected = getattr(self.counterfactual, item.name) - getattr(
                self.baseline, item.name
            )
            if not math.isclose(
                getattr(self.movement, item.name),
                expected,
                rel_tol=0.0,
                abs_tol=1.0e-9,
            ):
                raise ValueError(
                    f"Synthetic finance KPI movement does not reconcile for {item.name}."
                )


@dataclass(frozen=True)
class SyntheticProcessProvenanceReportRecord(ContractMixin):
    """Terminal #1074 report receipt with a structural canonical-finance refusal."""

    schema: str
    issue: int
    source_input_issue: int
    source_qsts_issue: int
    generated_at_utc: str
    repository_commit: str
    report_code_sha256: str
    report_template_sha256: str
    resolved_report_config_sha256: str
    scenario_path: str
    scenario_sha256: str
    input_handoff_schema: str
    input_handoff_sha256: str
    qsts_output_schema: str
    qsts_output_sha256: str
    package_manifest_sha256: str
    profile_sha256: str
    profile_values_sha256: str
    profile_row_count: int
    profile_start_utc: str
    profile_end_utc: str
    profile_timezone: str
    profile_timestep_hours: float
    profile_unit: str
    synthetic_aep_mwh: float
    synthetic_aep_gwh: float
    gross_energy_mwh: float
    delivered_energy_mwh: float
    deemed_paid_energy_mwh: float
    self_curtailed_pre_bess_mwh: float
    bess_recovered_energy_mwh: float
    self_curtailed_energy_mwh: float
    curtailed_total_mwh: float
    export_cap_breach_timesteps: int
    energy_balance_residual_mwh: float
    qsts_attempted_steps: int
    qsts_converged_steps: int
    qsts_nonconverged_steps: int
    voltage_violation_steps: int
    thermal_violation_steps: int
    operator_schedule_status: str
    baseline_project_curtailment_decimal: float
    synthetic_self_curtailment_decimal: float
    counterfactual_project_curtailment_decimal: float
    deemed_paid_finance_haircut_decimal: float
    kpis: SyntheticFinanceKpiMovement
    report_html_filename: str
    report_html_sha256: str
    report_pdf_filename: str
    report_pdf_sha256: str
    pdf_page_count: int
    pdf_warning_page_count: int
    html_warning_occurrences: int
    input_kind: str
    output_class: str
    finance_mode: str
    required_warning: str
    generated_input: bool
    observed_network_data: bool
    site_representative: bool
    canonical_finance_eligible: bool
    bankable: bool
    publishable: bool
    lender_eligible: bool
    board_eligible: bool
    approval_eligible: bool
    release_eligible: bool
    finance_wiring_enabled: bool
    canonical_finance_executed: bool
    segregated_counterfactual_finance_executed: bool
    canonical_scenario_mutated: bool
    canonical_expected_results_mutated: bool
    canonical_finance_release_refused: bool

    def __post_init__(self) -> None:
        """Reject evidence drift, bad accounting, or a synthetic release upgrade."""

        if self.schema != SYNTHETIC_PROCESS_PROVENANCE_REPORT_SCHEMA:
            raise ValueError(
                "Synthetic process-provenance report schema is not the governed version."
            )
        if (
            self.issue != 1074
            or self.source_input_issue != 1077
            or self.source_qsts_issue != 1073
        ):
            raise ValueError(
                "Synthetic report must remain the #1077/#1073 to #1074 path."
            )
        try:
            generated = datetime.fromisoformat(
                self.generated_at_utc.replace("Z", "+00:00")
            )
        except (AttributeError, ValueError) as exc:
            raise ValueError("generated_at_utc must be ISO-8601 UTC.") from exc
        if generated.tzinfo is None or generated.utcoffset() != timezone.utc.utcoffset(
            generated
        ):
            raise ValueError("generated_at_utc must be explicit UTC.")
        if (
            not isinstance(self.repository_commit, str)
            or len(self.repository_commit) != 40
            or any(
                character not in "0123456789abcdef"
                for character in self.repository_commit
            )
        ):
            raise ValueError("repository_commit must be an exact lowercase Git SHA.")
        for field_name in (
            "report_code_sha256",
            "report_template_sha256",
            "resolved_report_config_sha256",
            "scenario_sha256",
            "input_handoff_sha256",
            "qsts_output_sha256",
            "package_manifest_sha256",
            "profile_sha256",
            "profile_values_sha256",
            "report_html_sha256",
            "report_pdf_sha256",
        ):
            if not _is_exact_sha256(getattr(self, field_name)):
                raise ValueError(f"{field_name} must be an exact lowercase SHA-256.")
        if (
            self.input_handoff_schema != SYNTHETIC_INPUT_HANDOFF_SCHEMA
            or self.qsts_output_schema != SYNTHETIC_QSTS_OUTPUT_SCHEMA
            or self.profile_row_count != 8760
            or self.profile_start_utc != "2021-01-01T00:00:00Z"
            or self.profile_end_utc != "2021-12-31T23:00:00Z"
            or self.profile_timezone != "UTC"
            or self.profile_timestep_hours != 1.0
            or self.profile_unit != "MW"
        ):
            raise ValueError("Synthetic report lost the governed UTC/MW input horizon.")
        energy_fields = (
            "synthetic_aep_mwh",
            "synthetic_aep_gwh",
            "gross_energy_mwh",
            "delivered_energy_mwh",
            "deemed_paid_energy_mwh",
            "self_curtailed_pre_bess_mwh",
            "bess_recovered_energy_mwh",
            "self_curtailed_energy_mwh",
            "curtailed_total_mwh",
            "energy_balance_residual_mwh",
            "baseline_project_curtailment_decimal",
            "synthetic_self_curtailment_decimal",
            "counterfactual_project_curtailment_decimal",
            "deemed_paid_finance_haircut_decimal",
        )
        if any(
            type(getattr(self, name)) not in {int, float}
            or not math.isfinite(float(getattr(self, name)))
            for name in energy_fields
        ):
            raise ValueError(
                "Synthetic report energy and treatment fields must be finite."
            )
        if not math.isclose(
            self.synthetic_aep_gwh,
            self.synthetic_aep_mwh / 1000.0,
            rel_tol=0.0,
            abs_tol=1.0e-9,
        ) or not math.isclose(
            self.synthetic_aep_mwh,
            self.gross_energy_mwh,
            rel_tol=0.0,
            abs_tol=1.0e-6,
        ):
            raise ValueError("Synthetic report AEP units do not reconcile.")
        expected_self_fraction = self.self_curtailed_energy_mwh / self.gross_energy_mwh
        expected_composed = 1.0 - (
            (1.0 - self.baseline_project_curtailment_decimal)
            * (1.0 - self.synthetic_self_curtailment_decimal)
        )
        if (
            self.gross_energy_mwh <= 0.0
            or not 0.0 <= self.baseline_project_curtailment_decimal < 1.0
            or not 0.0 <= self.synthetic_self_curtailment_decimal < 1.0
            or not math.isclose(
                self.synthetic_self_curtailment_decimal,
                expected_self_fraction,
                rel_tol=0.0,
                abs_tol=1.0e-12,
            )
            or not math.isclose(
                self.counterfactual_project_curtailment_decimal,
                expected_composed,
                rel_tol=0.0,
                abs_tol=1.0e-12,
            )
            or self.deemed_paid_finance_haircut_decimal != 0.0
        ):
            raise ValueError(
                "Synthetic report finance treatment must use only net self-curtailment."
            )
        if (
            self.qsts_attempted_steps != 8760
            or self.qsts_converged_steps != 8760
            or self.qsts_nonconverged_steps != 0
            or not 0 <= self.voltage_violation_steps <= 8760
            or not 0 <= self.thermal_violation_steps <= 8760
            or self.operator_schedule_status
            != "absent_no_observed_operator_instructions"
        ):
            raise ValueError(
                "Synthetic report requires complete converged QSTS evidence."
            )
        if (
            not isinstance(self.kpis, SyntheticFinanceKpiMovement)
            or self.pdf_page_count < 1
            or self.pdf_warning_page_count != self.pdf_page_count
            or self.html_warning_occurrences < self.pdf_page_count
            or not self.report_html_filename.endswith(".html")
            or not self.report_pdf_filename.endswith(".pdf")
        ):
            raise ValueError(
                "Synthetic report artifacts are incomplete or warning-incomplete."
            )
        if (
            self.input_kind != "synthetic_placeholder"
            or self.output_class != "synthetic_process_provenance_financial_report"
            or self.finance_mode != "segregated_synthetic_counterfactual"
            or self.required_warning != SYNTHETIC_PROCESS_PROVENANCE_WARNING
        ):
            raise ValueError("Synthetic report classification or warning changed.")
        expected_flags = {
            "generated_input": True,
            "observed_network_data": False,
            "site_representative": False,
            "canonical_finance_eligible": False,
            "bankable": False,
            "publishable": False,
            "lender_eligible": False,
            "board_eligible": False,
            "approval_eligible": False,
            "release_eligible": False,
            "finance_wiring_enabled": False,
            "canonical_finance_executed": False,
            "segregated_counterfactual_finance_executed": True,
            "canonical_scenario_mutated": False,
            "canonical_expected_results_mutated": False,
            "canonical_finance_release_refused": True,
        }
        for field_name, expected in expected_flags.items():
            if (
                type(getattr(self, field_name)) is not bool
                or getattr(self, field_name) is not expected
            ):  # noqa: E721
                raise ValueError(
                    f"SyntheticProcessProvenanceReportRecord.{field_name} must be "
                    f"{expected}."
                )


@dataclass(frozen=True)
class BessSocState(ContractMixin):
    """The usable-energy picture of a BESS at one state-of-charge (issue #879).

    A pure energy-accounting snapshot shared by every multi-service BESS study so the
    SAME usable-capacity / headroom numbers are computed ONCE, not re-derived (and
    subtly diverged) per service. ADVISORY / config-level (``bankable=False``); it
    never feeds the finance engine.

    All energies are MWh at the AC terminals (round-trip efficiency is a dispatch-layer
    concern, out of scope for this static accounting snapshot).

    Fields
        nameplate_energy_mwh: the BESS nameplate (beginning-of-life) energy rating.
        soh_fraction: the state-of-health fraction in (0, 1] applied to the nameplate
            to get the usable energy at this point in life.
        usable_energy_mwh: ``nameplate_energy_mwh * soh_fraction`` — the SoH-degraded
            usable energy that the operating SoC window is taken against.
        soc_fraction: the state-of-charge fraction in [0, 1] (fraction of usable energy
            currently stored).
        min_soc_fraction / max_soc_fraction: the operating SoC window [floor, ceiling]
            (fractions in [0, 1], floor < ceiling) the battery is held within.
        stored_energy_mwh: ``usable_energy_mwh * soc_fraction`` — energy currently stored.
        dischargeable_mwh: energy available to DISCHARGE before hitting the min-SoC floor
            (``max(0, (soc - min_soc)) * usable_energy_mwh``) — the pool firming and
            frequency-response down/droop-discharge reserves compete for.
        chargeable_mwh: room available to CHARGE before hitting the max-SoC ceiling
            (``max(0, (max_soc - soc)) * usable_energy_mwh``) — the pool
            curtailment-absorption competes for.
    """

    nameplate_energy_mwh: float
    soh_fraction: float
    usable_energy_mwh: float
    soc_fraction: float
    min_soc_fraction: float
    max_soc_fraction: float
    stored_energy_mwh: float
    dischargeable_mwh: float
    chargeable_mwh: float
    method: str = "closed_form"
    bankable: bool = False
    provenance: str = _BESS_SOC_PROVENANCE
    notes: str = ""


@dataclass(frozen=True)
class ReserveSplitResult(ContractMixin):
    """Advisory allocation of a BESS's usable energy across competing reserves (#879).

    Enforces the FOUNDATIONAL no-double-count energy invariant: the SAME MWh cannot be
    claimed by firming AND frequency-response AND curtailment-absorption at once. Each
    service is allocated against the headroom in its flow direction (discharge services
    against ``dischargeable_mwh``; curtailment-absorption against ``chargeable_mwh``),
    and a request whose direction-total EXCEEDS that headroom is REJECTED — ``feasible``
    is False and the per-direction shortfall is reported (NO SPURIOUS PASS: the split is
    never silently over-allocated). ADVISORY / config-level (``bankable=False``); it
    never feeds the finance engine.

    Fields
        soc: the :class:`BessSocState` the split is evaluated against.
        firming_request_mwh / frequency_request_mwh: the requested DISCHARGE-direction
            reserves (MWh) for firming and frequency response.
        curtailment_request_mwh: the requested CHARGE-direction reserve (MWh) for
            curtailment absorption.
        firming_allocated_mwh / frequency_allocated_mwh / curtailment_allocated_mwh:
            the MWh actually allocatable to each service WITHOUT breaching its direction's
            headroom. On a feasible split each equals its request; on an infeasible split
            the granted MWh are clamped to the available headroom (never over-allocated).
        discharge_requested_mwh / discharge_available_mwh / discharge_shortfall_mwh: the
            total requested vs available vs missing MWh in the DISCHARGE direction
            (firming + frequency vs ``dischargeable_mwh``).
        charge_requested_mwh / charge_available_mwh / charge_shortfall_mwh: the same for
            the CHARGE direction (curtailment vs ``chargeable_mwh``).
        feasible: True iff BOTH directions clear (every reserve is fully covered by its
            direction's headroom — zero shortfall in each direction). A single MWh is
            NEVER counted toward more than one service, so the invariant
            (Σ discharge reserves ≤ dischargeable) AND (Σ charge reserves ≤ chargeable)
            holds by construction whenever ``feasible`` is True.
    """

    soc: "BessSocState"
    firming_request_mwh: float
    frequency_request_mwh: float
    curtailment_request_mwh: float
    firming_allocated_mwh: float
    frequency_allocated_mwh: float
    curtailment_allocated_mwh: float
    discharge_requested_mwh: float
    discharge_available_mwh: float
    discharge_shortfall_mwh: float
    charge_requested_mwh: float
    charge_available_mwh: float
    charge_shortfall_mwh: float
    feasible: bool
    method: str = "closed_form"
    bankable: bool = False
    provenance: str = _BESS_SOC_PROVENANCE
    notes: str = ""


@dataclass(frozen=True)
class HarmonicComplianceResult(ContractMixin):
    """Advisory SCR-coupled harmonics / flicker + frequency-headroom screen (issue #883).

    Emitted by :mod:`analytics.grid.harmonics` (with the frequency-headroom sizing from
    :mod:`analytics.grid.frequency_response`). Reports, at the POC:

      1. the worst per-order harmonic voltage distortion (``V_h = |Zbus(h)| · I_h`` from an
         OEM/config current-emission spectrum) and the total harmonic voltage distortion
         (THD_v), each compared to the IEEE 519:2022 voltage-distortion limits that are
         INDEXED by the D1 Isc/IL (SCR) ratio;
      2. the IEC 61400-21 short-term flicker ``Pst`` at the POC from the plant's flicker
         coefficient and the POC short-circuit apparent power ``Ssc``; and
      3. the frequency-response de-load / droop headroom (MW held in reserve + the annual
         ENERGY FOREGONE, MWh/yr) implied by the grid-code frequency ride-through band.

    EXPLICITLY SCR-COUPLED: both the harmonic voltage and the flicker Pst scale INVERSELY
    with grid stiffness — as the SCR (equivalently ``Ssc``) drops, the same injected
    harmonic / flicker current produces a LARGER POC voltage disturbance, so the screen
    verdict DEGRADES. It is a SCREENING APPROXIMATION, NOT a standalone pass/fail, and is
    ADVISORY only (``bankable=False``); it never feeds the finance engine (KPI-neutral).

    Fields
        scr: the short-circuit ratio the screen is coupled to (from the D1 SCR screen);
            lower SCR ⇒ higher harmonic voltage + flicker.
        isc_il_ratio: the IEEE 519 Isc/IL ratio (short-circuit current ÷ plant load
            current at the POC) that INDEXES the distortion-limit table.
        worst_harmonic_order: the harmonic order (h) with the largest voltage distortion.
        worst_harmonic_voltage_pct: the worst per-order harmonic voltage V_h (% of nominal).
        harmonic_voltage_limit_pct: the IEEE 519:2022 individual-harmonic voltage limit
            (%) at the plant's voltage level (the per-order compliance yardstick).
        thd_voltage_pct: total harmonic voltage distortion at the POC (% of nominal).
        thd_voltage_limit_pct: the IEEE 519:2022 THD_v limit (%) at the plant's voltage.
        current_tdd_pct: total demand distortion of the injected harmonic current (% of IL).
        current_tdd_limit_pct: the IEEE 519:2022 current-TDD limit (%) INDEXED by
            ``isc_il_ratio`` (a weaker grid ⇒ a lower allowed TDD).
        flicker_pst: the IEC 61400-21 short-term flicker severity at the POC.
        flicker_pst_limit: the flicker Pst planning limit (typically 0.35 at HV).
        poc_ssc_mva: the POC short-circuit apparent power (MVA) the flicker / harmonic
            voltage are referred to (the SCR coupling term).
        harmonic_within_limits / flicker_within_limits: per-domain SCREENING verdicts —
            True iff the estimate sits within the (SCR-indexed) limit. ``None`` when the
            screen could not evaluate that domain (missing spectrum / flicker coefficient)
            — an honest NOT-RUN, never a spurious pass.
        freq_response_headroom_mw: the MW of active-power reserve the grid-code droop /
            de-load requirement holds back (the frequency-response headroom).
        energy_foregone_mwh_yr: the annual energy (MWh/yr) foregone to hold that headroom
            (the de-load opportunity cost) — a SIZING figure, advisory only.
        method: the screen method (``"pandapower_zbus"`` when the frequency-domain
            bus-impedance scan ran, else ``"closed_form"``).
        disclaimer: the fixed SCR-coupled-screening caveat (a distinct field so downstream
            reports cannot drop it).
    """

    scr: float
    isc_il_ratio: float
    worst_harmonic_order: int | None
    worst_harmonic_voltage_pct: float | None
    harmonic_voltage_limit_pct: float
    thd_voltage_pct: float | None
    thd_voltage_limit_pct: float
    current_tdd_pct: float | None
    current_tdd_limit_pct: float
    flicker_pst: float | None
    flicker_pst_limit: float
    poc_ssc_mva: float
    harmonic_within_limits: bool | None = None
    flicker_within_limits: bool | None = None
    freq_response_headroom_mw: float | None = None
    energy_foregone_mwh_yr: float | None = None
    method: str = "closed_form"
    bankable: bool = False
    disclaimer: str = _HARMONIC_SCREEN_DISCLAIMER
    provenance: str = _HARMONIC_SCREEN_PROVENANCE
    notes: str = ""

    @classmethod
    def from_screen(
        cls,
        *,
        scr: float,
        isc_il_ratio: float,
        worst_harmonic_order: int | None,
        worst_harmonic_voltage_pct: float | None,
        harmonic_voltage_limit_pct: float,
        thd_voltage_pct: float | None,
        thd_voltage_limit_pct: float,
        current_tdd_pct: float | None,
        current_tdd_limit_pct: float,
        flicker_pst: float | None,
        flicker_pst_limit: float,
        poc_ssc_mva: float,
        freq_response_headroom_mw: float | None = None,
        energy_foregone_mwh_yr: float | None = None,
        method: str = "closed_form",
        provenance: str = _HARMONIC_SCREEN_PROVENANCE,
        notes: str = "",
    ) -> "HarmonicComplianceResult":
        """Build the advisory harmonics/flicker result, deriving the per-domain verdicts.

        The per-domain SCREENING verdicts are derived from PHYSICAL evidence, never
        assumed:

          * ``harmonic_within_limits`` is ``None`` (NOT-RUN) when neither a worst-order
            harmonic voltage NOR a THD_v estimate is available (no current-emission
            spectrum was supplied) — an honest NOT-RUN, not a spurious pass. Otherwise it
            is True iff BOTH the worst per-order V_h ≤ the IEEE 519 individual limit AND
            the THD_v ≤ the THD_v limit AND (when a current TDD was computed) the current
            TDD ≤ the SCR-indexed current-TDD limit.
          * ``flicker_within_limits`` is ``None`` (NOT-RUN) when no flicker Pst could be
            computed (no flicker coefficient), else True iff ``flicker_pst`` ≤ the limit.

        ``bankable`` is always ``False`` (in-house SCR-coupled screen) and the fixed
        SCR-coupled-screening ``disclaimer`` is always stamped.
        """
        harmonic_verdict: bool | None
        if worst_harmonic_voltage_pct is None and thd_voltage_pct is None:
            harmonic_verdict = None
        else:
            ok = True
            if worst_harmonic_voltage_pct is not None:
                ok = ok and worst_harmonic_voltage_pct <= harmonic_voltage_limit_pct
            if thd_voltage_pct is not None:
                ok = ok and thd_voltage_pct <= thd_voltage_limit_pct
            if current_tdd_pct is not None:
                ok = ok and current_tdd_pct <= current_tdd_limit_pct
            harmonic_verdict = ok

        flicker_verdict: bool | None
        if flicker_pst is None:
            flicker_verdict = None
        else:
            flicker_verdict = flicker_pst <= flicker_pst_limit

        return cls(
            scr=scr,
            isc_il_ratio=isc_il_ratio,
            worst_harmonic_order=worst_harmonic_order,
            worst_harmonic_voltage_pct=worst_harmonic_voltage_pct,
            harmonic_voltage_limit_pct=harmonic_voltage_limit_pct,
            thd_voltage_pct=thd_voltage_pct,
            thd_voltage_limit_pct=thd_voltage_limit_pct,
            current_tdd_pct=current_tdd_pct,
            current_tdd_limit_pct=current_tdd_limit_pct,
            flicker_pst=flicker_pst,
            flicker_pst_limit=flicker_pst_limit,
            poc_ssc_mva=poc_ssc_mva,
            harmonic_within_limits=harmonic_verdict,
            flicker_within_limits=flicker_verdict,
            freq_response_headroom_mw=freq_response_headroom_mw,
            energy_foregone_mwh_yr=energy_foregone_mwh_yr,
            method=method,
            bankable=False,
            disclaimer=_HARMONIC_SCREEN_DISCLAIMER,
            provenance=provenance,
            notes=notes,
        )


# ─────────────────────────────────────────────────────────────────────────────
# D5c (#881) — combined frequency-droop study with an ENPPC plant controller.
#
# The D7 sizer (:mod:`analytics.grid.frequency_response`) answers the STATIC
# de-load COST of a droop obligation; D5c adds the COMBINED-FLEET, EVENT question:
# for a given frequency event Δf, how does the plant power controller SPLIT the
# required P(f) response across the multiple droop-capable groups behind one POC
# (the ENPPC 6-group logic — per-group freq_droop_pct, dispatched in a p_priority
# _order), is each group's share physically deliverable (wind spinning/de-load
# headroom; a BESS group's SOC-limited discharge energy via the ONE shared D5a
# SOC / frequency reserve — no double-count), and does the settling frequency sit
# inside the grid-code ride-through band? Both verdicts (band compliance, response
# adequacy) derive from PHYSICAL evidence, never a solver flag; the un-modelled
# dynamic ANDES nadir is returned NOT-RUN. Like the other grid contracts this is
# design-stage ADVISORY (``bankable=False``): it is NOT a dynamic RMS/EMT
# primary-frequency-response study against the utility base case. It NEVER feeds
# the finance engine (committed scenarios stay byte-identical / KPI-neutral).
# ─────────────────────────────────────────────────────────────────────────────

_FREQ_RESPONSE_PROVENANCE = (
    "In-house Python design-stage COMBINED frequency-droop study with an ENPPC-style "
    "plant controller: a frequency event Δf is split across the droop-capable groups "
    "(per-group freq_droop_pct, dispatched in p_priority_order), each group's "
    "droop-commanded P(f) capped at its physical headroom (wind spinning/de-load; BESS via "
    "the ONE shared D5a SOC / frequency reserve — no double-count), and the settling "
    "frequency screened against the grid-code ride-through band. Closed-form per-group "
    "split + band compliance are physical; the ANDES dynamic nadir is now measured by the "
    "D4b ride-through frequency excursion when the dynamic gate is on (else NOT-RUN). "
    "ADVISORY / design-stage ONLY — NOT a dynamic RMS/EMT "
    "primary-frequency-response study against the utility base case, and NOT bankable."
)


@dataclass(frozen=True)
class GroupDroopContribution(ContractMixin):
    """The P(f) contribution of ONE ENPPC dispatch group for a frequency event (#881).

    A pure line item in the :class:`FreqResponseResult` per-group split — the audit trail of
    the PPC aggregate-fill dispatch: each group's own droop share, the maximum headroom the
    PPC could dispatch it to, and what it actually delivered. ADVISORY / config-level
    (``bankable=False``).

    Fields
        name: the group identifier (from ``ppc.groups[].name`` / its index).
        tech: the group's technology token (``wind`` | ``solar`` | ``bess`` | ...).
        rated_mw: the group's rated active power (MW) — the droop base.
        droop: the group's governor droop fraction (``freq_droop_pct`` / 100).
        commanded_mw: the group's OWN droop share of the plant obligation for this Δf
            (``(|Δf|/f_n)/droop · rated_mw``), a positive magnitude. The PLANT obligation the
            PPC fills is the SUM of these shares; a group may be DISPATCHED above or below its
            own share (up to its headroom) by the PPC to cover the plant residual.
        headroom_mw: the MAXIMUM |ΔP| the PPC could dispatch this group to in the required
            direction (up-regulation = rating minus current output, further SOC-energy-capped
            for a BESS group; down-regulation = current output shed toward zero).
        delivered_mw: the |ΔP| the PPC actually dispatched this group to — its headroom or the
            residual plant obligation still unmet by higher-priority groups, whichever binds.
        soc_limited: True iff a BESS group was DISPATCHED up to its SOC-bound headroom (the
            shared D5a dischargeable ENERGY — not its converter power rating — capped what it
            could deliver). A group the PPC never pushed to its cap is not flagged, so this is
            physical evidence of an actual energy-limited dispatch, not a hypothetical.
    """

    name: str
    tech: str
    rated_mw: float
    droop: float
    commanded_mw: float
    headroom_mw: float
    delivered_mw: float
    soc_limited: bool = False


@dataclass(frozen=True)
class FreqResponseResult(ContractMixin):
    """Advisory combined frequency-droop study for a hybrid plant (issue #881).

    Emitted by :mod:`analytics.grid.hybrid.frequency_response`. For a frequency event Δf it
    reports how the ENPPC plant controller met the PLANT-LEVEL P(f) obligation (the SUM of the
    groups' droop shares) by dispatching the droop-capable groups behind one POC in
    ``p_priority_order`` — each group dispatched up to its physical HEADROOM (wind
    spinning/de-load; BESS via the ONE shared D5a SOC / frequency reserve, honouring the
    no-double-count invariant), a higher-priority group covering the shortfall a lower-priority
    group cannot (so the priority order is load-bearing) — the estimated SETTLING frequency,
    and whether it sits inside the grid-code ride-through band.

    Both verdicts are derived from PHYSICAL evidence, never a solver flag:
      * ``band_compliant`` — the settling frequency vs the continuous band. ``None`` (NOT-RUN)
        when there was no command to respond to (no settling point to judge).
      * ``response_adequate`` — the delivered response met the aggregate droop command.
        ``None`` (NOT-RUN) for a zero-deviation / zero-command event.
    The dynamic ANDES frequency nadir is NOT modelled by the D4a core yet (a shunt fault
    cannot apply a frequency excursion), so ``dynamic_nadir_hz`` is an explicit ``None``
    (NOT-RUN) even when the dynamic gate is on — never a fabricated value. ADVISORY only
    (``bankable=False``): a true primary-frequency-response study is a dynamic RMS/EMT run
    against the utility base case. It never feeds the finance engine (KPI-neutral).

    Fields
        contributions: the per-group :class:`GroupDroopContribution` line items, in
            ``p_priority_order`` — the audit trail of the split.
        deviation_hz: the SIGNED event deviation Δf (Hz; negative = under-frequency /
            up-regulation, positive = over-frequency / down-regulation).
        nominal_hz: the nominal system frequency (Hz) the droop is referred to.
        sustain_s: the mandated response sustain window (s) a BESS group's SOC must cover.
        total_commanded_mw / total_delivered_mw: the aggregate droop-commanded vs
            physically-delivered |ΔP| (MW) summed over the groups.
        settling_frequency_hz: the estimated post-response settling frequency (Hz), or
            ``None`` when there was no command to respond to.
        band_under_hz / band_over_hz: the grid-code continuous ride-through band edges (Hz)
            the settling frequency is screened against.
        band_compliant: the settling frequency sits inside the band (``None`` = NOT-RUN).
        response_adequate: the delivered response met the aggregate command
            (``None`` = NOT-RUN for a zero-command event).
        dynamic_ran: whether the ANDES dynamic solve EXECUTED (the D4a frequency case is
            NOT-RUN / unmodelled, so this is False unless a later dolphin models it).
        dynamic_nadir_hz: the measured dynamic frequency nadir/zenith (Hz) — ``None``
            (NOT-RUN) because the frequency-excursion dynamics are not modelled yet.
        n_groups: the number of dispatch groups in the split.
        n_soc_limited: how many BESS groups were SOC-energy-limited (delivered below their
            droop command because their dischargeable energy could not sustain it).
    """

    contributions: tuple["GroupDroopContribution", ...]
    deviation_hz: float
    nominal_hz: float
    sustain_s: float
    total_commanded_mw: float
    total_delivered_mw: float
    settling_frequency_hz: float | None
    band_under_hz: float
    band_over_hz: float
    band_compliant: bool | None = None
    response_adequate: bool | None = None
    dynamic_ran: bool = False
    dynamic_nadir_hz: float | None = None
    n_groups: int = 0
    n_soc_limited: int = 0
    method: str = "enppc_group_droop"
    bankable: bool = False
    provenance: str = _FREQ_RESPONSE_PROVENANCE
    notes: str = ""


@dataclass(frozen=True)
class CurtailmentShareResult(ContractMixin):
    """Advisory QSTS curtailment split — deemed-paid vs self-curtailed (issue #882).

    Emitted by :mod:`analytics.grid.curtailment_qsts`. A hybrid plant behind ONE export
    cap loses energy for two physically distinct reasons, and the CEB SPPA treats them
    OPPOSITELY, so they MUST be split:

      (a) **deemed-paid / grid-instructed** curtailment — an operator dispatch /
          upstream-feeder-limit instruction. Under the CEB standardised PPA this is PAID as
          *deemed energy*, so it must NOT haircut revenue → KPI-NEUTRAL. It is an EXPLICIT
          INPUT (the committed ``grid.qsts.grid_instructed_profile_mw`` schedule, or zeros),
          NOT inferred from a QSTS monitor heuristic — deriving it from an export-cap breach
          would double-count the plant's own self-curtailment. Reported for the record; never
          subtracted from generation.
      (b) **self-curtailed** — the plant physically sheds its OWN excess above the export
          cap (the combined instantaneous output exceeds the POC export limit and there is
          nowhere for the surplus to go). This is a REAL energy loss — the SOLE future
          KPI-mover — but it is NOT wired to finance HERE (D6b does that); this result is
          advisory only.

    **BESS charge-from-surplus (energy-conserved).** When a co-located BESS has charge
    headroom, surplus that would be self-curtailed is instead ABSORBED into the shared D5a
    SoC model (:func:`analytics.grid.capabilities.bess_soc.split_reserves`, the
    curtailment-absorption CHARGE-direction reserve). Absorbed MWh is RECOVERED energy, so
    ``self_curtailed_energy_mwh`` is the self-shed surplus MINUS ``bess_absorbed_energy_mwh``
    — the battery converts a would-be loss into stored energy WITHOUT creating energy from
    nothing (``bess_absorbed_energy_mwh <= chargeable headroom``, enforced by the D5a
    no-double-count invariant).

    **Energy is conserved** and the invariant is asserted at emit:
    ``curtailed_total = deemed_paid + self_curtailed_pre_bess`` and
    ``self_curtailed = self_curtailed_pre_bess - bess_absorbed`` (≥ 0). None of these come
    from a solver convergence flag — every MWh is an INTEGRAL of physical evidence
    (export-cap breaches of the injected generation → self-shed; the committed grid-instruction
    schedule → deemed; SoC headroom → recovery).

    **Execution is not evidence grade.** ``ran=True`` means OpenDSS/accounting executed; it
    does not mean that the input was observed, site-representative, utility-accepted, or
    bankable. A path-backed synthetic/test fixture may execute for software diagnostics,
    while its typed provenance keeps ``canonical_finance_eligible=False``. Default-off,
    absent files, and the pathless built-in demo remain ``ran=False`` with ``None`` energy
    fields. This distinction prevents both fabricated zero-loss passes and path laundering.

    Fields
        ran: True when the QSTS/accounting executed and produced integrated energy; evidence
            grade is expressed by the dedicated provenance fields, never inferred from ran.
        feeder_source: the resolved path, or ``"synthetic_demo"`` / ``"none"`` for inert
            pathless states.
        feeder_input_kind: explicit utility/site/synthetic/test evidence classification.
        generated_input / observed_network_data / site_representative: independent evidence
            flags retained in serialized results.
        canonical_finance_eligible: explicit gate; always false for generated/test inputs.
        solver_converged_all_steps / n_nonconverged_steps: convergence evidence populated by
            the separate #923-C dolphin.
        source_manifest_sha256: exact external package identity propagated only after the
            #923-B2 runtime verifier accepts the governed synthetic placeholder.
        evidence_manifest_sha256: exact external real/site evidence-package identity,
            propagated only after the #1072 verifier binds every runtime payload.
        qsts_run_manifest: concise typed receipt for the exact payloads and output class
            accepted by the run. It never grants bankability or approval status.
        limitations: durable machine-readable evidence limitations.
        export_cap_mw: the POC export limit the self-curtailment is measured against.
        gross_energy_mwh: total generation injected over the horizon BEFORE any curtailment.
        curtailed_total_mwh: total curtailed energy = deemed_paid + self_curtailed_pre_bess.
        deemed_paid_energy_mwh: grid-instructed curtailment — PAID as deemed energy
            (KPI-neutral; never haircuts revenue).
        self_curtailed_pre_bess_mwh: physical export-cap surplus shed BEFORE BESS recovery.
        bess_absorbed_energy_mwh: surplus recovered into the BESS (energy-conserved; bounded
            by the D5a chargeable headroom).
        self_curtailed_energy_mwh: the NET real self-curtailment loss AFTER BESS recovery
            (``self_curtailed_pre_bess - bess_absorbed``) — the D6b KPI-mover, ≥ 0.
        deemed_paid_pct / self_curtailed_pct: the deemed / net-self shares of gross energy.
        hours_self_curtailed / hours_total: QSTS timestep counts (export-cap-breach hours,
            total horizon hours).
        reason: a human string; for NOT-RUN paths it states WHY the QSTS did not run.
    """

    ran: bool
    feeder_source: str
    export_cap_mw: float | None = None
    gross_energy_mwh: float | None = None
    curtailed_total_mwh: float | None = None
    deemed_paid_energy_mwh: float | None = None
    self_curtailed_pre_bess_mwh: float | None = None
    bess_absorbed_energy_mwh: float | None = None
    self_curtailed_energy_mwh: float | None = None
    deemed_paid_pct: float | None = None
    self_curtailed_pct: float | None = None
    hours_self_curtailed: int | None = None
    hours_total: int | None = None
    method: str = "opendss_qsts"
    bankable: bool = False
    provenance: str = _CURTAILMENT_SHARE_PROVENANCE
    reason: str = ""
    notes: str = ""
    # Append-only compatibility rule: new provenance fields deliberately follow every
    # pre-existing field so legacy positional construction retains its historical binding.
    # New code should still use keywords, but the public dataclass contract cannot assume
    # that all downstream callers already do so.
    feeder_input_kind: str | None = None
    generated_input: bool = False
    observed_network_data: bool = False
    site_representative: bool = False
    canonical_finance_eligible: bool = False
    solver_converged_all_steps: bool | None = None
    n_nonconverged_steps: int | None = None
    source_manifest_sha256: str | None = None
    limitations: tuple[str, ...] = ()
    evidence_manifest_sha256: str | None = None
    qsts_run_manifest: QSTSRunManifest | None = None
    qsts_solve_telemetry: QSTSSolveTelemetry | None = None

    def __post_init__(self) -> None:
        """Enforce machine-readable feeder provenance before it can be serialized.

        ``feeder_input_kind=None`` remains valid for append-only compatibility with legacy
        callers. Once a kind is declared, however, contradictory generated/observed/site/
        finance flags are a contract error rather than a misleading payload.
        """
        for field_name in (
            "ran",
            "generated_input",
            "observed_network_data",
            "site_representative",
            "canonical_finance_eligible",
            "bankable",
        ):
            value = getattr(self, field_name)
            if type(value) is not bool:  # noqa: E721 - exact bool is the contract
                raise ValueError(
                    f"CurtailmentShareResult.{field_name} must be a literal boolean, "
                    f"got {value!r}."
                )
        if (
            self.solver_converged_all_steps is not None
            and type(self.solver_converged_all_steps) is not bool
        ):
            raise ValueError(
                "CurtailmentShareResult.solver_converged_all_steps must be bool or None, "
                f"got {self.solver_converged_all_steps!r}."
            )

        manifest_sha256 = self.source_manifest_sha256
        if manifest_sha256 is not None and (
            not isinstance(manifest_sha256, str)
            or len(manifest_sha256) != 64
            or any(character not in "0123456789abcdef" for character in manifest_sha256)
        ):
            raise ValueError(
                "CurtailmentShareResult.source_manifest_sha256 must be None or exactly "
                "64 lowercase hexadecimal characters, "
                f"got {manifest_sha256!r}."
            )

        evidence_manifest_sha256 = self.evidence_manifest_sha256
        if evidence_manifest_sha256 is not None and not _is_exact_sha256(
            evidence_manifest_sha256
        ):
            raise ValueError(
                "CurtailmentShareResult.evidence_manifest_sha256 must be None or exactly "
                "64 lowercase hexadecimal characters, "
                f"got {evidence_manifest_sha256!r}."
            )

        kind = self.feeder_input_kind
        if kind is not None and (
            not isinstance(kind, str) or kind not in FEEDER_INPUT_KINDS
        ):
            raise ValueError(
                "CurtailmentShareResult.feeder_input_kind must be None or one of "
                f"{sorted(FEEDER_INPUT_KINDS)}, got {kind!r}."
            )

        if manifest_sha256 is not None and kind != "synthetic_placeholder":
            raise ValueError(
                "CurtailmentShareResult.source_manifest_sha256 is reserved for the "
                "governed synthetic_placeholder package; "
                f"got feeder_input_kind={kind!r}."
            )
        if (
            evidence_manifest_sha256 is not None
            and kind not in CANONICAL_FEEDER_INPUT_KINDS
        ):
            raise ValueError(
                "CurtailmentShareResult.evidence_manifest_sha256 is reserved for a "
                "verified utility/site evidence package; "
                f"got feeder_input_kind={kind!r}."
            )
        if manifest_sha256 is not None and evidence_manifest_sha256 is not None:
            raise ValueError(
                "CurtailmentShareResult cannot carry synthetic and real/site manifest "
                "identities at the same time."
            )

        receipt = self.qsts_run_manifest
        if receipt is not None:
            if not isinstance(receipt, QSTSRunManifest):
                raise ValueError(
                    "CurtailmentShareResult.qsts_run_manifest must be a QSTSRunManifest "
                    "or None."
                )
            if receipt.input_kind != kind:
                raise ValueError(
                    "CurtailmentShareResult feeder kind does not match its QSTS run "
                    f"receipt: {kind!r} != {receipt.input_kind!r}."
                )
            if receipt.source_manifest_sha256 != manifest_sha256:
                raise ValueError(
                    "CurtailmentShareResult synthetic manifest identity does not match "
                    "its QSTS run receipt."
                )
            if receipt.evidence_manifest_sha256 != evidence_manifest_sha256:
                raise ValueError(
                    "CurtailmentShareResult real/site evidence identity does not match "
                    "its QSTS run receipt."
                )
            if receipt.canonical_finance_eligible != self.canonical_finance_eligible:
                raise ValueError(
                    "CurtailmentShareResult canonical eligibility does not match its "
                    "QSTS run receipt."
                )

        if self.qsts_solve_telemetry is not None and not isinstance(
            self.qsts_solve_telemetry, QSTSSolveTelemetry
        ):
            raise ValueError(
                "CurtailmentShareResult.qsts_solve_telemetry must be QSTSSolveTelemetry or None."
            )

        if kind in SYNTHETIC_FEEDER_INPUT_KINDS:
            if (
                self.generated_input is not True
                or self.observed_network_data is not False
                or self.site_representative is not False
                or self.canonical_finance_eligible is not False
                or self.bankable is not False
            ):
                raise ValueError(
                    "Synthetic/test CurtailmentShareResult provenance is contradictory: "
                    "generated_input must be true; observed_network_data, "
                    "site_representative, canonical_finance_eligible, and bankable must "
                    "all be false."
                )
        elif self.generated_input is True:
            raise ValueError(
                "CurtailmentShareResult.generated_input=true requires feeder_input_kind "
                "synthetic_placeholder or test_fixture."
            )

        if self.canonical_finance_eligible is True and (
            kind not in CANONICAL_FEEDER_INPUT_KINDS
            or self.generated_input is not False
            or self.site_representative is not True
        ):
            raise ValueError(
                "CurtailmentShareResult.canonical_finance_eligible=true requires a "
                "non-generated utility/site input with site_representative=true."
            )

        if self.ran is True and kind in CANONICAL_FEEDER_INPUT_KINDS:
            if (
                self.generated_input is not False
                or self.site_representative is not True
            ):
                raise ValueError(
                    "A ran=true utility/site CurtailmentShareResult must be non-generated "
                    "and site_representative=true."
                )
            if (
                kind == "utility_observed_model"
                and self.observed_network_data is not True
            ):
                raise ValueError(
                    "A ran=true utility_observed_model result requires "
                    "observed_network_data=true."
                )


@dataclass(frozen=True)
class IrrBridgeComponent(ContractMixin):
    """One leg of the project→equity IRR bridge (an additive IRR contribution, decimal).

    ``contribution`` is the change in IRR (decimal, e.g. 0.012 = +1.2 pp) attributed to this
    effect as the cashflow is transformed step-by-step from the project basis toward the equity
    basis. ``irr_after`` is the intermediate IRR of the *cumulative* transformation up to and
    including this leg (so successive ``irr_after`` values walk from the project IRR to the
    equity IRR), or ``None`` if that intermediate IRR is undefined. Every leg is a labelled,
    signed step — no leg silently re-derives a published headline KPI.
    """

    name: str
    contribution: float
    irr_after: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class ProjectEquityIrrBridge(ContractMixin):
    """Reconciliation of the published project IRR to the published equity IRR (IC disclosure).

    A **disclosure-only** decomposition of the leverage uplift ``equity_irr − project_irr`` into
    labelled legs (leverage, cost of debt, tax shield, cashflow timing) plus an explicit
    ``residual`` that captures everything not attributed to a named leg (covenant lockup, DSRA,
    WHT, terminal value, and the intrinsic non-additivity of IRR). By construction
    ``sum(component.contribution for component in components) + residual == equity_irr −
    project_irr`` to within ``reconcile_tolerance`` — asserted at build time (CESSPIT). It never
    recomputes or moves a headline KPI: ``project_irr`` and ``equity_irr`` are the engine-published
    values, and the legs only *explain* the gap between them. ``None``-valued IRRs (undefined
    project or equity IRR) are represented honestly rather than coerced to a number.
    """

    project_irr: float | None
    equity_irr: float | None
    total_uplift: float | None
    components: list[IrrBridgeComponent] = field(default_factory=list)
    residual: float = 0.0
    reconciled: bool = False
    reconcile_tolerance: float = 1e-9
    currency: str = "USD"
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Capital-structure optimizer contracts (#740)
#
# Opt-in ANALYSIS surfaces: the debt-tranche-mix optimizer and the
# capex-contingency optimizer search a candidate space against a return
# objective subject to covenant constraints, scoring each candidate through the
# ``analytics.evaluation_v14.evaluate_with_overrides`` gateway (CCCDIR / ARCH-04
# — no re-implemented pipeline, no IRR/NPV redefinition). They are NEVER wired
# into ``run_v14_pipeline``, so committed scenarios stay byte-identical. The
# rich infeasibility diagnostics + full optimization audit log are a separate
# issue (#741); these carry only the minimal result surface (#740).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DebtTrancheMix(ContractMixin):
    """One point in the debt-tranche-mix search space: the lkr/usd/dfi split.

    The three shares are financing PROPORTIONS of the auto-sized total debt, not
    absolute principals (the engine sizes total debt via ``dual_dscr`` and then
    splits it by ``Financing_Terms.mix``). By construction
    ``lkr_share + usd_share + dfi_share == 1`` to within ``_SHARE_SUM_TOL``;
    ``usd_share`` is the residual (``1 - lkr_share - dfi_share``), mirroring the
    engine's ``_solve_mix`` where the USD_Commercial tranche absorbs the balance.
    """

    lkr_share: float
    dfi_share: float
    usd_share: float


@dataclass(frozen=True)
class CapitalStructurePoint(ContractMixin):
    """One evaluated candidate: the decision value, its objective and constraints.

    ``value`` is a JSON-safe scalar/tuple encoding of the candidate (a
    ``(lkr_share, dfi_share)`` pair for the debt-mix optimizer, a scalar
    contingency fraction for the contingency optimizer). ``objective`` is the
    read-back objective KPI; ``constraints`` records every constrained KPI's
    value; ``feasible`` reflects whether ALL constraint bounds were satisfied
    within tolerance; ``binding_constraints`` names the constraint keys that were
    violated (empty when feasible) — a minimal diagnostic (rich diagnostics: #741).
    """

    value: tuple[float, ...]
    mix: DebtTrancheMix | None
    objective: float
    constraints: dict[str, float] = field(default_factory=dict)
    feasible: bool = True
    binding_constraints: tuple[str, ...] = ()


@dataclass(frozen=True)
class CovenantConstraint(ContractMixin):
    """A single covenant bound applied to a KPI during the optimizer search.

    ``minimum`` / ``maximum`` are inclusive bounds (either may be ``None``); at
    least one is set. A candidate satisfies the constraint when its KPI value
    lies within ``[minimum, maximum]`` to within the optimizer's shared
    floating-point ``_bound_slack`` tolerance (the same tolerance
    ``optimization_v14`` uses so DSCR-sculpt plateaus are not spuriously
    marked infeasible).
    """

    key: str
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class CapitalStructureOptimizationResult(ContractMixin):
    """Outcome of a debt-mix or capex-contingency optimizer run (#740).

    ``kind`` is ``"debt_mix"`` or ``"capex_contingency"``. ``best`` is the
    highest-scoring FEASIBLE candidate in the requested ``direction`` (or
    ``None`` when the search is infeasible everywhere). ``curve`` is the full
    evaluated candidate set in evaluation order (the objective/feasibility
    surface). ``feasible`` is ``True`` iff at least one candidate was feasible;
    when it is ``False`` the search failed loud and ``infeasible_reason`` names
    the constraint(s) that bound every candidate (a minimal diagnostic — the
    full infeasibility register is #741).

    ``diagnostics`` / ``audit_log`` (#741) are populated ONLY on the infeasible
    path (``feasible=False``) with the structured why-infeasible register
    (per-covenant bound + achieved vs required) and a lightweight optimization
    audit trail. On a feasible solve BOTH stay ``None`` so the numeric result is
    byte-identical to the #740 surface. They are typed ``Any`` to avoid an
    import cycle (``analytics.infeasibility_diagnostics`` imports nothing from
    this module); their concrete types are that module's
    ``InfeasibilityDiagnostics`` / ``OptimizationAuditLog``, which serialize
    cleanly via ``asdict`` / ``model_dump``.
    """

    kind: str
    objective_key: str
    direction: str
    constraints: list[CovenantConstraint]
    best: CapitalStructurePoint | None
    curve: list[CapitalStructurePoint] = field(default_factory=list)
    feasible: bool = True
    infeasible_reason: str | None = None
    diagnostics: Any = None
    audit_log: Any = None


__all__ = [
    "BessSizing",
    "ChronologicalDispatchInput",
    "DispatchLedger",
    "DispatchStep",
    "CASPER_CONTRACT_VERSION",
    "FEASIBILITY_REPORT_CONTRACT_VERSION",
    "FEASIBILITY_REPORT_SCHEMA_ID",
    "SECTION_CONTRACT_VERSION",
    "FeasibilityReportPackage",
    "ReportIdentity",
    "ScopeDeclaration",
    "SectionRecord",
    "CapabilityDisposition",
    "CapabilityRegistry",
    "ExecutedCapability",
    "DegradedCapability",
    "FailedCapability",
    "MissingInputCapability",
    "MissingDependencyCapability",
    "UnsupportedJurisdictionCapability",
    "UnsupportedTechnologyCapability",
    "DeferredCapability",
    "NotApplicableCapability",
    "ActorRecord",
    "ActorRegister",
    "ReportSubjectBinding",
    "PackVersionSubjectBinding",
    "SubjectBinding",
    "ResponsibilityAssignment",
    "ResponsibilityRegister",
    "PackBinding",
    "PackInputDefault",
    "PackEvidenceMinimum",
    "PackRegistry",
    "InputRecord",
    "InputRegister",
    "JurisdictionSubjectBinding",
    "SourceLocator",
    "SourceRecord",
    "SourceRegister",
    "OutputReference",
    "OutputRegister",
    "ClaimRecord",
    "ClaimRegister",
    "EvidenceRecord",
    "EvidenceRegister",
    "AssumptionRecord",
    "AssumptionRegister",
    "JudgementRecord",
    "JudgementRegister",
    "DerivationRecord",
    "DerivationRegister",
    "LimitationRecord",
    "LimitationRegister",
    "ErrorRecord",
    "ErrorRegister",
    "ReviewFindingRecord",
    "ReviewFindingRegister",
    "ReviewRecord",
    "ReviewRegister",
    "DecisionRecord",
    "DecisionRegister",
    "ReconciliationRecord",
    "ReconciliationRegister",
    "ValidationRecord",
    "ValidationRegister",
    "RunManifest",
    "ArtifactDisclosureBinding",
    "ArtifactRecord",
    "ArtifactManifest",
    "DistributionControl",
    "DistributionRegister",
    "PackageRelease",
    "Digest",
    "CanonicalValue",
    "Identifier",
    "NonEmptyText",
    "Sha256Hex",
    "GitCommit",
    "SemanticVersion",
    "CurrencyCode",
    "UnitToken",
    "JurisdictionCode",
    "Applicability",
    "ProductionStatus",
    "EvidenceStatus",
    "ReviewStatus",
    "SectionReleaseStatus",
    "PackageReleaseStatus",
    "AssessmentGrade",
    "AchievedGrade",
    "SectionAchievedGrade",
    "Materiality",
    "PackKind",
    "GovernedSubjectKind",
    "PackStatus",
    "CapabilityOutcome",
    "InputKind",
    "InputResolutionStatus",
    "ValueType",
    "SourceClass",
    "AuthenticityStatus",
    "ActorKind",
    "ResponsibilityRole",
    "ResponsibilityStatus",
    "IndependenceStatus",
    "FindingStatus",
    "DecisionKind",
    "DecisionOutcome",
    "SubjectKind",
    "ReconciliationStatus",
    "ReconciliationFamily",
    "OutputClass",
    "ArtifactFormat",
    "ConfidentialityClass",
    "ValidationStatus",
    "DisclosureAction",
    "WaccComponents",
    "WaccResult",
    "ScenarioResult",
    "AuthoredScenarioPathAuthority",
    "AuthoredScenarioPathBinding",
    "D3BAuthorizedJurisdictionDomain",
    "D3BAuthorizedTechnologyBinding",
    "D3BAuthoredNumericValue",
    "D3BExecutionFailure",
    "D3BExecutionFailureRecord",
    "D3BExecutionPhase",
    "D3BExecutionResult",
    "D3BExecutionSuccess",
    "D3BFailureCode",
    "D3BNumericProjectionReceipt",
    "FXStructuredBlock",
    "FXCurveOutput",
    "FXRiskProfile",
    "ShockSpec",
    "StandardShockLibrary",
    "TornadoResult",
    "MultiMetricTornadoResult",
    "ParameterRangeConfig",
    "SensitivitySuite",
    "MultiMetricSensitivitySuite",
    "SensitivityRequest",
    "TwoFactorInteractionGrid",
    "BreakevenResult",
    "ShockResult",
    "Distribution",
    "DerivedParameter",
    "MonteCarloScenario",
    "MonteCarloResult",
    "CasperResult",
    "TrancheDebtProfile",
    "DebtCovenantSnapshot",
    "CashflowResult",
    "EquityPerformance",
    "DownsideMetrics",
    "GenerationProfile",
    "MultiTechGenerationResult",
    "TechnologyBreakdown",
    "TechnologyCostReturn",
    "MultiTechWBS",
    "SharedPoiCurtailmentResult",
    "GridStrengthResult",
    "ReactiveCapabilityResult",
    "PowerFlowResult",
    "GridStudyResult",
    "RideThroughResult",
    "BessSocState",
    "ReserveSplitResult",
    "ResourceReactiveContribution",
    "PocCapabilityEnvelope",
    "HarmonicComplianceResult",
    "FEEDER_INPUT_KINDS",
    "CANONICAL_FEEDER_INPUT_KINDS",
    "SYNTHETIC_FEEDER_INPUT_KINDS",
    "SYNTHETIC_PROCESS_PROVENANCE_WARNING",
    "QSTS_RUN_MANIFEST_SCHEMA",
    "QSTS_SYNTHETIC_OUTPUT_CLASS",
    "QSTS_CONTROLLED_OUTPUT_CLASS",
    "QSTSRunManifest",
    "QSTSSolveTelemetry",
    "SYNTHETIC_QSTS_OUTPUT_SCHEMA",
    "SYNTHETIC_INPUT_HANDOFF_SCHEMA",
    "SYNTHETIC_PROCESS_PROVENANCE_REPORT_SCHEMA",
    "SyntheticInputSourceRecord",
    "SyntheticInputArtifactRecord",
    "SyntheticInputRecordHandoff",
    "SyntheticQSTSOutputRecord",
    "SyntheticFinanceKpis",
    "SyntheticFinanceKpiMovement",
    "SyntheticProcessProvenanceReportRecord",
    "CurtailmentShareResult",
    "GroupDroopContribution",
    "FreqResponseResult",
    "grid_scr_band",
    "grid_gfl_gfm_recommendation",
    "GRID_SCR_WEAK_BELOW",
    "GRID_SCR_STRONG_ABOVE",
    "GRID_EMT_CONFIRMATION_SCR",
    "IrrBridgeComponent",
    "ProjectEquityIrrBridge",
    "DebtTrancheMix",
    "CapitalStructurePoint",
    "CovenantConstraint",
    "CapitalStructureOptimizationResult",
    "ResourceAssessment",
    "ResourceAssessmentSnapshot",
    "EYA_ACTUAL_BRIDGE_SCHEMA",
    "EYA_GAP_CATEGORIES",
    "EYAActualBoundaryEvidence",
    "EYAActualBridgeError",
    "EYAActualBridgeErrorCode",
    "EYAActualBridgeReceipt",
    "EYAActualBridgeResult",
    "EYAActualBridgeSpec",
    "EYAGapAttributionEvidence",
    "EYAGapCategory",
    "EYAGapComponent",
    "FinanceUpdateProposal",
    "OPERATIONAL_AEP_SCHEMA",
    "OPERATIONAL_AGGREGATION_SCHEMA",
    "OPERATIONAL_CALENDAR_MONTH_ALLOWED",
    "OPERATIONAL_EVIDENCE_SCHEMA",
    "OPERATIONAL_MAX_INTERVAL_SECONDS",
    "OPERATIONAL_NORMALIZATION_SCHEMA",
    "OPERATIONAL_REQUIRED_DATASET_KINDS",
    "OPERATIONAL_REQUIRED_ROLES",
    "OperationalAmbiguousTimePolicy",
    "OperationalAEPError",
    "OperationalAEPErrorCode",
    "OperationalAEPInput",
    "OperationalAEPReceipt",
    "OperationalAEPResult",
    "OperationalAEPSpec",
    "OperationalAEPSourceBinding",
    "OperationalAggregationMethod",
    "OperationalAggregationReceipt",
    "OperationalAggregationResult",
    "OperationalAggregationSpec",
    "OperationalAnalysisPurpose",
    "OperationalAssessmentInput",
    "OperationalColumnBinding",
    "OperationalColumnExclusion",
    "OperationalComponentStatus",
    "OperationalDatasetEvidence",
    "OperationalDatasetKind",
    "OperationalEvidenceError",
    "OperationalEnergyComponent",
    "OperationalEnergyComponentName",
    "OperationalEnergyQuantity",
    "OperationalExcludedRowReceipt",
    "OperationalGroupQualityReceipt",
    "OperationalGroupUniverse",
    "OperationalIntervalBasis",
    "OperationalNonexistentTimePolicy",
    "OperationalNormalizationError",
    "OperationalNormalizationErrorCode",
    "OperationalNormalizationResult",
    "OperationalObservationStatus",
    "OperationalSourceClass",
    "OperationalTimezoneTreatment",
    "OperationalQualityReceipt",
    "OperationalRatio",
    "OperationalRowExclusion",
    "OperationalTimezoneRules",
    "OperationalTemporalBasis",
    "OperationalBoundaryEvidence",
    "OperationalSupplementalComponent",
    "OperationalSupplementalEnergyEvidence",
    "aggregate_operational_series",
    "build_eya_actual_bridge",
    "normalize_operational_csv",
    "estimate_operational_aep",
    "operational_aep_claim_sha256",
    "resource_assessment_claim_sha256",
    "CANONICAL_WIND_INTERFACE_FIELDS",
    "HydroConfig",
    "SyntheticMCPMeasurementRecord",
    "require_canonical_wind_measurement",
]


# ---------------------------------------------------------------------------------------
# Synthetic MCP measurement (#961)
#
# wind_resource/mcp.py implements measure-correlate-predict but had no production consumer.
# It cannot be wired to the CANONICAL path: with no on-site campaign in the repository it
# would emit a long-term-adjusted number that resembles a measured one, which is worse than
# honest dead code. It CAN be wired inside the governed synthetic lane, which is already
# fenced off from canonical finance by contract, so the code path is exercised end to end
# before the real evidence chain (#1075 -> #1076 -> #1078) lands.
#
# The fence below is three layers, all reusing the existing vocabulary rather than inventing
# a parallel one:
#   1. TYPE      - Literal-typed classification fields; mypy rejects a canonical value.
#   2. VALIDATOR - __post_init__ re-checks against SYNTHETIC_FEEDER_INPUT_KINDS,
#                  QSTS_SYNTHETIC_OUTPUT_CLASS and SYNTHETIC_PROCESS_PROVENANCE_WARNING, so
#                  dataclasses.replace() cannot launder the record either.
#   3. ADMISSION - require_canonical_wind_measurement() refuses it at the door.
#
# Layer 1b is the copy-paste stopper: the canonical wind->finance interface is the six keys
# resource.wind.{ws150_mean_ms, ws150_std_ms, capacity_factor, aep_gwh, source_id,
# source_type}. This record deliberately shares NONE of those names, and asserts that
# disjointness, so `resource.wind.update(record.model_dump())` cannot populate a canonical
# field even by accident.
# ---------------------------------------------------------------------------------------

#: The canonical wind -> finance interface field names. A synthetic record must not collide
#: with any of them (see SyntheticMCPMeasurementRecord.__post_init__).
CANONICAL_WIND_INTERFACE_FIELDS: frozenset[str] = frozenset(
    {
        "ws150_mean_ms",
        "ws150_std_ms",
        "capacity_factor",
        "aep_gwh",
        "source_id",
        "source_type",
    }
)


@dataclass(frozen=True)
class SyntheticMCPMeasurementRecord(ContractMixin):
    """A measure-correlate-predict estimate fitted on a SYNTHETIC, GENERATED mast series.

    This is process provenance, not a wind resource assessment. The mast series it was fitted
    on does not exist: it is deterministically generated from the pinned reanalysis summary
    so the MCP code path can be exercised. Nothing here may reach canonical finance, a lender
    pack, or a board pack.
    """

    # --- identity / provenance -----------------------------------------------------------
    schema: str
    generated_at_utc: str
    generator_version: str
    reference_seed: int
    mast_seed: int
    source_scenario_sha256: str
    source_era5_summary_sha256: str

    # --- the MCP result, deliberately NOT named like the canonical interface --------------
    mcp_method: str
    mcp_n_concurrent: int
    synthetic_predicted_long_term_mean_ms: float
    synthetic_weibull_a: float
    synthetic_weibull_k: float
    synthetic_uplift_pct: float
    campaign_adequacy: str

    # --- classification: Literal-typed so mypy refuses a canonical value ------------------
    input_kind: Literal["synthetic_placeholder"] = "synthetic_placeholder"
    output_class: Literal["synthetic_process_provenance"] = (
        "synthetic_process_provenance"
    )
    required_warning: str = SYNTHETIC_PROCESS_PROVENANCE_WARNING
    finance_wiring_mode: Literal["synthetic_counterfactual"] = (
        "synthetic_counterfactual"
    )
    finance_wiring_enabled: Literal[False] = False
    canonical_finance_eligible: Literal[False] = False
    generated_input: Literal[True] = True
    observed_measurement: Literal[False] = False
    site_representative: Literal[False] = False
    bankable: Literal[False] = False
    lender_eligible: Literal[False] = False
    board_eligible: Literal[False] = False

    def __post_init__(self) -> None:
        if self.input_kind not in SYNTHETIC_FEEDER_INPUT_KINDS:
            raise ValueError(
                "SyntheticMCPMeasurementRecord.input_kind must be a synthetic kind from "
                f"{sorted(SYNTHETIC_FEEDER_INPUT_KINDS)}; got {self.input_kind!r}."
            )
        if self.output_class != QSTS_SYNTHETIC_OUTPUT_CLASS:
            raise ValueError(
                "SyntheticMCPMeasurementRecord requires the segregated "
                f"{QSTS_SYNTHETIC_OUTPUT_CLASS!r} output class."
            )
        if self.required_warning != SYNTHETIC_PROCESS_PROVENANCE_WARNING:
            raise ValueError(
                "SyntheticMCPMeasurementRecord must carry the exact mandatory synthetic "
                "warning; a softer synonym is not acceptable and stripping it is refused."
            )
        # Read through str() deliberately: the Literal annotation makes mypy consider this
        # comparison dead, but Literal is not enforced at RUNTIME - dataclasses.replace()
        # will happily set "canonical" - so the guard is what actually stops laundering.
        if str(self.finance_wiring_mode) == "canonical":
            raise ValueError(
                "A synthetic MCP measurement can never be wired to canonical finance."
            )
        # Strict booleans: the repo's house rule. `1`/`0` must not pass for True/False.
        for field_name in (
            "finance_wiring_enabled",
            "canonical_finance_eligible",
            "generated_input",
            "observed_measurement",
            "site_representative",
            "bankable",
            "lender_eligible",
            "board_eligible",
        ):
            value = getattr(self, field_name)
            if type(value) is not bool:
                raise ValueError(
                    f"SyntheticMCPMeasurementRecord.{field_name} must be a real bool."
                )
        if self.canonical_finance_eligible is not False:
            raise ValueError(
                "SyntheticMCPMeasurementRecord.canonical_finance_eligible must be False."
            )
        if self.generated_input is not True or self.observed_measurement is not False:
            raise ValueError(
                "SyntheticMCPMeasurementRecord describes a GENERATED series; it must not "
                "claim to be an observed measurement."
            )
        for flag in (
            "bankable",
            "lender_eligible",
            "board_eligible",
            "site_representative",
        ):
            if getattr(self, flag) is not False:
                raise ValueError(
                    f"SyntheticMCPMeasurementRecord.{flag} must be False - a synthetic mast "
                    "series is not evidence of anything about the site."
                )
        # Layer 1b: refuse any field name that could populate the canonical wind interface.
        collisions = CANONICAL_WIND_INTERFACE_FIELDS.intersection(self.model_dump())
        if collisions:
            raise ValueError(
                "SyntheticMCPMeasurementRecord must not share field names with the "
                f"canonical wind interface; collided on {sorted(collisions)}."
            )


def require_canonical_wind_measurement(record: object) -> None:
    """Refuse a synthetic wind estimate at the door of any canonical/bankable consumer.

    Mirrors the admission gates the repository already uses to keep noncanonical results out
    of canonical finance. Call this from anything that is about to treat a wind estimate as
    real, so the refusal is mechanical rather than a matter of the caller remembering.

    Raises:
        ValueError: if ``record`` is a synthetic measurement, or is not marked canonical.
    """

    input_kind = getattr(record, "input_kind", None)
    if input_kind in SYNTHETIC_FEEDER_INPUT_KINDS:
        raise ValueError(
            "This wind estimate was fitted on a SYNTHETIC generated mast series and cannot "
            "enter canonical finance, a lender pack or a board pack. It exists to exercise "
            "the MCP path before real evidence lands (#1075 -> #1076 -> #1078). Never "
            "reclassify a generated series as a measurement."
        )
    if getattr(record, "canonical_finance_eligible", False) is not True:
        raise ValueError(
            "Wind estimate is not marked canonical_finance_eligible; it cannot enter "
            "canonical finance."
        )
    if getattr(record, "finance_wiring_mode", None) != "canonical":
        raise ValueError(
            "Wind estimate is not wired in canonical mode; it cannot enter canonical "
            "finance."
        )


@dataclass(frozen=True)
class BessSyntheticMonthlySettlement:
    """Synthetic monthly operating/payment ledger, always non-contractual."""

    contract_year: int
    contract_month: int
    calendar_month: str
    represented_hours: float
    coverage_fraction: float
    capacity_availability_fraction: float
    dispatch_availability_fraction: float
    monthly_availability_fraction: float
    storage_payment_fraction: float
    imported_energy_kwh: float
    exported_energy_kwh: float
    opening_stored_energy_kwh: float
    closing_stored_energy_kwh: float
    conversion_and_auxiliary_loss_kwh: float
    allowable_self_discharge_kwh: float
    round_trip_efficiency_fraction: float | None
    full_equivalent_cycles: float
    gross_capacity_charge_lkr: float
    availability_adjusted_charge_lkr: float
    availability_deduction_lkr: float
    efficiency_ld_lkr: float
    functional_ld_lkr: float
    total_applied_deductions_lkr: float
    net_before_refund_lkr: float
    annual_refund_lkr: float
    net_payment_lkr: float
    eligible_functional_events: int
    valid_dispatch_instructions: int
    monthly_cycle_floor_breach: bool


@dataclass(frozen=True)
class BessSyntheticAnnualSettlement:
    """Synthetic annual reporting reconciliation and cycle-allocation conservation."""

    contract_year: int
    annual_availability_fraction: float
    monthly_net_before_refund_lkr: float
    availability_refund_lkr: float
    net_payment_lkr: float
    used_full_equivalent_cycles: float
    allocated_full_equivalent_cycles: float
    unused_cycle_carryforward: float
    cycle_allocation_excess: float
    complete_reporting_year: bool


@dataclass(frozen=True)
class BessSyntheticSettlementResult:
    """Assumption-bound synthetic result; no issuer, covenant or reliance authority."""

    policy_id: str
    source_profile_id: str
    request_sha256: str
    policy_sha256: str
    rate_lkr_per_mw_month: float
    computation_sha256: str
    monthly: tuple[BessSyntheticMonthlySettlement, ...]
    annual: tuple[BessSyntheticAnnualSettlement, ...]
    assumptions: tuple[str, ...]
    evidence_kind: str = "SYNTHETIC_NOT_CONTRACTUAL"


class HydroConfig(BaseModel):
    """Strict fail-closed v14 scenario ``hydro:`` configuration block (#3015)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scheme_type: Literal["run_of_river", "pondage"]
    series_mode: Literal["monthly_flow_m3s", "daily_flow_m3s", "fdc_quantiles_m3s"]
    gross_head_m: Any
    penstock_head_loss_pct: Any
    design_flow_m3s: Any
    min_turbine_flow_m3s: Any
    ecological_residual_flow_m3s: Any
    rated_capacity_mw: Any
    turbine_efficiency_pct: Any
    generator_efficiency_pct: Any
    transformer_availability_pct: Any
    pondage_active_storage_m3: Any = None
    initial_pondage_storage_m3: Any = 0.0
    monthly_inflow_m3s: Any = None
    daily_inflow_m3s: Any = None
    fdc_quantiles_m3s: Any = None
    p75_multiplier: Any = None
    p90_multiplier: Any = None
    source_locator: StrictStr
    hydrology_sha256: StrictStr
    data_mode: Literal["synthetic_screening", "authenticated_gauge"]
    exceedance_level: Literal["P50", "P75", "P90"] = "P50"
    tech_key: StrictStr = "hydro"
    adapter_mode: Literal["overwrite", "fill_if_absent", "validate_only"] = "overwrite"
    tolerance_pct: float | None = None
    allow_authenticated_gauge: StrictBool = False

    @field_validator("tech_key")
    @classmethod
    def _validate_tech_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("hydro.tech_key must be non-empty")
        return stripped

    @field_validator("tolerance_pct", mode="before")
    @classmethod
    def _validate_tolerance_pct(cls, value: Any) -> float | None:
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise ValueError("hydro.tolerance_pct must be a finite non-boolean number")
        num = float(value)
        if num < 0.0:
            raise ValueError("hydro.tolerance_pct must be non-negative")
        return num

    def to_plant_spec(self) -> Any:
        """Build the validated ``HydroPlantSpec`` from this scenario block."""
        from hydro_resource.contracts import HydroPlantSpec

        return HydroPlantSpec(
            gross_head_m=self.gross_head_m,
            penstock_head_loss_pct=self.penstock_head_loss_pct,
            design_flow_m3s=self.design_flow_m3s,
            min_turbine_flow_m3s=self.min_turbine_flow_m3s,
            ecological_residual_flow_m3s=self.ecological_residual_flow_m3s,
            rated_capacity_mw=self.rated_capacity_mw,
            turbine_efficiency_pct=self.turbine_efficiency_pct,
            generator_efficiency_pct=self.generator_efficiency_pct,
            transformer_availability_pct=self.transformer_availability_pct,
            scheme_type=self.scheme_type,
            pondage_active_storage_m3=self.pondage_active_storage_m3,
            initial_pondage_storage_m3=self.initial_pondage_storage_m3,
        )

    def to_hydrology_input(self) -> Any:
        """Build the validated ``HydrologySeriesInput`` from this scenario block."""
        from hydro_resource.contracts import HydrologySeriesInput

        return HydrologySeriesInput(
            series_mode=self.series_mode,
            monthly_inflow_m3s=self.monthly_inflow_m3s,
            daily_inflow_m3s=self.daily_inflow_m3s,
            fdc_quantiles_m3s=self.fdc_quantiles_m3s,
            p75_multiplier=self.p75_multiplier,
            p90_multiplier=self.p90_multiplier,
            source_locator=self.source_locator,
            hydrology_sha256=self.hydrology_sha256,
            data_mode=self.data_mode,
        )

    @model_validator(mode="after")
    def _validate_hydro_subcontracts(self) -> HydroConfig:
        self.to_plant_spec()
        self.to_hydrology_input()
        return self
