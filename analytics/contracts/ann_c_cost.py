"""ANN-C A01: held and synthetic-only dated cost-line admission.

This is a provenance and conservation contract, not a pricing or valuation
engine. No result is finance eligible and no actual source is admitted.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction
from typing import Mapping

from analytics.core.strict_validation import validate_dataclass_scalars
from wind_resource.hub_height_engineering import (
    AssetScope,
    CostCategory,
    NativeWbsLine,
    reconcile_native_wbs,
)

SCHEMA_VERSION = "dutchbay.ann_c.cost_register.v1"
SYNTHETIC_ONLY = "synthetic_only"


class CostStatus(str, Enum):
    """Explicit non-effective admission status."""

    HELD = "held"
    SYNTHETIC = "synthetic"
    ADMITTED_REGISTER = "admitted_register"


class EvidenceKind(str, Enum):
    """Source classification; none authorizes effective project use."""

    MISSING = "missing"
    UNADMITTED = "unadmitted"
    SYNTHETIC = "synthetic"
    ADMITTED_REGISTER = "admitted_register"


class Ledger(str, Enum):
    """Separate economic and disclosure ledgers; never pooled."""

    PHYSICAL_CAPEX = "physical_capex"
    PHYSICAL_OPEX = "physical_opex"
    LIFECYCLE_CAPEX = "lifecycle_capex"
    STATUTORY = "statutory"
    TRANSMISSION_CAPEX = "transmission_capex"
    ANNUITY_RECEIPT = "annuity_receipt"
    FINANCING = "financing"
    ACCOUNTING = "accounting"
    RISK_ADJUSTMENT = "risk_adjustment"
    ALLOCATION = "allocation"


class QuantityUnit(str, Enum):
    """Explicit unit denominator for native rates; no implicit conversion."""

    ITEM = "item"
    LOT = "lot"
    M = "m"
    KM = "km"
    M2 = "m2"
    M3 = "m3"
    KG = "kg"
    T = "t"
    KW = "kW"
    MW = "MW"
    KWH = "kWh"
    MWH = "MWh"
    HOUR = "hour"
    DAY = "day"
    MONTH = "month"
    YEAR = "year"


class Incoterm(str, Enum):
    """Declared trade scope or explicit non-applicability."""

    EXW = "EXW"
    FCA = "FCA"
    CPT = "CPT"
    CIP = "CIP"
    DAP = "DAP"
    DPU = "DPU"
    DDP = "DDP"
    FAS = "FAS"
    FOB = "FOB"
    CFR = "CFR"
    CIF = "CIF"
    NOT_APPLICABLE = "not_applicable"
    UNDECLARED = "undeclared"


@dataclass(frozen=True)
class EvidenceRef:
    """Exact source metadata, with explicit nulls where evidence is absent."""

    kind: EvidenceKind
    source_sha256: str | None
    source_date: date | None
    locator: str | None

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CoverageKey:
    """Atomic cost coverage within one physical asset and event year."""

    physical_asset_id: str
    event_year: int
    coverage_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class AnnCCostLine:
    """One declared cost event; native WBS is composed, not recalculated."""

    line_id: str
    package: int
    status: CostStatus
    ledger: Ledger
    physical_asset_id: str
    asset_scope: AssetScope
    component_id: str
    event_id: str
    event_year: int
    event_date: date | None
    coverage_ids: tuple[str, ...]
    quantity: Decimal | None
    quantity_unit: QuantityUnit | None
    native_rate: Decimal | None
    rate_unit: QuantityUnit | None
    currency: str | None
    amount_native: Decimal | None
    price_vintage_date: date | None
    price_basis_id: str | None
    evidence: EvidenceRef
    incoterm: Incoterm
    incoterm_named_place: str | None
    incoterm_edition: str | None
    exclusions: tuple[str, ...]
    adjustment_basis_id: str | None
    uncertainty_basis_id: str | None
    owner_allocations: tuple[tuple[str, Decimal], ...]
    native_wbs: NativeWbsLine | None = None


@dataclass(frozen=True)
class SyntheticApproval:
    """Fixture-only exact-subject approval, never an owner G0 decision."""

    approval_id: str
    line_sha256: str
    source_sha256: str
    purpose: str = SYNTHETIC_ONLY

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class AnnCCostRegister:
    """Independent expected coverage and versioned declared cost lines."""

    schema_version: str
    expected_coverage: tuple[CoverageKey, ...]
    lines: tuple[AnnCCostLine, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class SyntheticNativeProjection:
    """Keep dated identity bound to the composed native WBS object."""

    line_id: str
    event_id: str
    event_year: int
    event_date: date
    line_sha256: str
    native_wbs: NativeWbsLine

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class AnnCValidation:
    """Validated synthetic projection and held counts, with no reliance."""

    manifest_sha256: str
    held_count: int
    synthetic_count: int
    synthetic_native_wbs: tuple[SyntheticNativeProjection, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _text(value: object, name: str) -> None:
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError(f"{name} requires a nonblank canonical string")


def _sha(value: object, name: str) -> None:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{name} requires lowercase SHA256")


def _date(value: object, name: str) -> None:
    if type(value) is not date:
        raise ValueError(f"{name} requires an exact date")


def _year(value: object) -> None:
    if type(value) is not int or not 1 <= value <= 9999:
        raise ValueError("event_year requires an explicit calendar year")


def _decimal(value: object, name: str, *, positive: bool = False) -> None:
    # Bounded representation protects exact-rational verification from
    # pathological exponents; it is not a project amount/rate assumption.
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError(f"{name} requires finite Decimal")
    parts = value.as_tuple()
    if (
        not isinstance(parts.exponent, int)
        or abs(parts.exponent) > 80
        or len(parts.digits) > 80
        or value < 0
        or (positive and value == 0)
    ):
        raise ValueError(f"{name} invalid exact Decimal representation or sign")


def _unique_labels(values: tuple[str, ...], name: str, *, required: bool) -> None:
    if type(values) is not tuple or (required and not values):
        raise ValueError(f"{name} requires explicit tuple coverage")
    for value in values:
        _text(value, name)
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {name}")


def _allocations(values: tuple[tuple[str, Decimal], ...], *, required: bool) -> None:
    if type(values) is not tuple or (required and not values):
        raise ValueError("explicit owner allocations required")
    owners: set[str] = set()
    total = Fraction(0)
    for pair in values:
        if type(pair) is not tuple or len(pair) != 2:
            raise ValueError("owner allocation requires exact owner/share pair")
        owner, share = pair
        _text(owner, "owner")
        _decimal(share, "owner share", positive=True)
        if owner in owners or share > 1:
            raise ValueError("duplicate owner or invalid owner share")
        owners.add(owner)
        total += Fraction(share)
    if values and total != 1:
        raise ValueError("owner allocation must conserve exactly one")


def _json_default(value: object) -> str:
    if type(value) is Decimal:
        return str(value)
    if type(value) is date:
        return value.isoformat()
    raise TypeError(f"unsupported ANN-C hash value: {type(value).__name__}")


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            default=_json_default,
        ).encode("utf-8")
    ).hexdigest()


def line_sha256(line: AnnCCostLine) -> str:
    """Hash exact declared line metadata and composed native WBS bytes."""

    return _digest({"schema_version": SCHEMA_VERSION, "line": asdict(line)})


def _validate_evidence(evidence: EvidenceRef) -> None:
    if type(evidence) is not EvidenceRef or not isinstance(evidence.kind, EvidenceKind):
        raise ValueError("invalid evidence classification")
    if evidence.kind is EvidenceKind.MISSING:
        if any(
            v is not None
            for v in (evidence.source_sha256, evidence.source_date, evidence.locator)
        ):
            raise ValueError("missing evidence cannot assert source metadata")
        return
    if evidence.source_sha256 is not None:
        _sha(evidence.source_sha256, "source")
        _date(evidence.source_date, "source_date")
        _text(evidence.locator, "source locator")
    elif evidence.kind is EvidenceKind.SYNTHETIC:
        raise ValueError("synthetic evidence requires source digest")
    else:
        if evidence.source_date is not None:
            _date(evidence.source_date, "source_date")
        if evidence.locator is not None:
            _text(evidence.locator, "source locator")


def _validate_native(line: AnnCCostLine) -> NativeWbsLine | None:
    categories = {
        Ledger.PHYSICAL_CAPEX: CostCategory.CAPEX,
        Ledger.PHYSICAL_OPEX: CostCategory.OPEX_ANNUAL,
    }
    category = categories.get(line.ledger)
    native = line.native_wbs
    if category is None:
        if native is not None:
            raise ValueError("separate ledger must not project into physical WBS")
        return None
    if type(native) is not NativeWbsLine:
        raise ValueError("synthetic physical ledger requires composed NativeWbsLine")
    if (
        native.asset_id != line.physical_asset_id
        or native.asset_scope is not line.asset_scope
        or native.component_id != line.component_id
        or native.cost_category is not category
        or native.currency != line.currency
        or line.price_vintage_date is None
        or native.price_vintage_date != line.price_vintage_date.isoformat()
        or native.price_basis_id != line.price_basis_id
        or native.amount != line.amount_native
        or native.evidence_id != line.evidence.source_sha256
        or native.owner_allocations != line.owner_allocations
    ):
        raise ValueError("native WBS metadata mismatch")
    _decimal(native.amount, "native WBS amount")
    _allocations(native.owner_allocations, required=True)
    if native.shared_asset_ref not in (None, line.physical_asset_id):
        raise ValueError("native shared asset identity mismatch")
    # The canonical WBS producer supplies scope, category, currency and
    # sharing validation. Dated event uniqueness is checked by this adapter.
    # Sufficient precision for the bounded Decimal representation above.
    with localcontext() as ctx:
        ctx.prec = 400
        reconcile_native_wbs(
            baseline=(native,),
            candidate=(native,),
            expected_scope=((native.asset_id, native.component_id, category),),
            price_basis_id=native.price_basis_id,
            price_vintage_date=native.price_vintage_date,
        )
    return native


def _validate_line(line: AnnCCostLine) -> NativeWbsLine | None:
    if type(line) is not AnnCCostLine:
        raise ValueError("exact ANN-C cost line required")
    if type(line.package) is not int or not 1 <= line.package <= 15:
        raise ValueError("ANN-C package must be 01–15")
    if (
        not isinstance(line.status, CostStatus)
        or not isinstance(line.ledger, Ledger)
        or not isinstance(line.asset_scope, AssetScope)
        or not isinstance(line.incoterm, Incoterm)
    ):
        raise ValueError("invalid cost status, ledger, scope or Incoterm")
    for name in ("line_id", "physical_asset_id", "component_id", "event_id"):
        _text(getattr(line, name), name)
    _year(line.event_year)
    if line.event_date is not None:
        _date(line.event_date, "event_date")
        if line.event_date.year != line.event_year:
            raise ValueError("event date/year mismatch")
    _unique_labels(line.coverage_ids, "coverage", required=True)
    _unique_labels(line.exclusions, "exclusions", required=False)
    _validate_evidence(line.evidence)
    for value, name in (
        (line.quantity_unit, "quantity unit"),
        (line.rate_unit, "rate denominator"),
    ):
        if value is not None and not isinstance(value, QuantityUnit):
            raise ValueError(f"invalid {name}")
    if line.quantity is not None:
        _decimal(line.quantity, "quantity", positive=True)
        if line.quantity_unit is None:
            raise ValueError("quantity unit missing")
    if line.native_rate is not None:
        _decimal(line.native_rate, "native rate")
        if line.rate_unit is None or line.currency is None:
            raise ValueError("native rate denominator or currency missing")
    if line.rate_unit is not None and line.rate_unit is not line.quantity_unit:
        raise ValueError("quantity and rate units differ")
    if line.currency is not None and (
        type(line.currency) is not str
        or re.fullmatch(r"[A-Z]{3}", line.currency) is None
    ):
        raise ValueError("native currency requires three uppercase letters")
    if line.price_vintage_date is not None:
        _date(line.price_vintage_date, "price_vintage_date")
    for basis, name in (
        (line.price_basis_id, "price basis"),
        (line.adjustment_basis_id, "adjustment basis"),
        (line.uncertainty_basis_id, "uncertainty basis"),
    ):
        if basis is not None:
            _text(basis, name)
    if line.incoterm in (Incoterm.UNDECLARED, Incoterm.NOT_APPLICABLE):
        if line.incoterm_named_place is not None or line.incoterm_edition is not None:
            raise ValueError("unexpected Incoterm named place/edition")
    else:
        _text(line.incoterm_named_place, "Incoterm named place")
        _text(line.incoterm_edition, "Incoterm edition")
    _allocations(line.owner_allocations, required=line.status is CostStatus.SYNTHETIC)
    if line.status is CostStatus.HELD:
        if line.amount_native is not None or line.native_wbs is not None:
            raise ValueError("held line must remain unpriced and unprojected")
        if line.evidence.kind is EvidenceKind.ADMITTED_REGISTER:
            raise ValueError(
                "held line with admitted_register evidence cannot enter synthetic admission"
            )
        return None
    if (
        line.status is not CostStatus.SYNTHETIC
        or line.evidence.kind is not EvidenceKind.SYNTHETIC
    ):
        raise ValueError(
            "actual/unadmitted status or evidence cannot enter synthetic admission"
        )
    if (
        line.quantity is None
        or line.native_rate is None
        or line.amount_native is None
        or line.event_date is None
        or line.price_vintage_date is None
        or line.price_basis_id is None
        or line.adjustment_basis_id is None
        or line.uncertainty_basis_id is None
        or line.incoterm is Incoterm.UNDECLARED
    ):
        raise ValueError("synthetic line missing declared basis or amount")
    _decimal(line.amount_native, "native amount")
    if Fraction(line.quantity) * Fraction(line.native_rate) != Fraction(
        line.amount_native
    ):
        raise ValueError("declared native amount differs from exact quantity × rate")
    return _validate_native(line)


def validate_ann_c_register(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    mode: str = SYNTHETIC_ONLY,
) -> AnnCValidation:
    """Validate exact coverage, provenance and fixture-only WBS projection.

    External expected coverage is mandatory; no inferred completeness or
    owner approval. Source bytes are verified but never emitted.
    """

    if type(mode) is not str or mode != SYNTHETIC_ONLY:
        raise ValueError("A01 refuses actual/effective admission")
    if (
        type(register) is not AnnCCostRegister
        or type(register.schema_version) is not str
        or register.schema_version != SCHEMA_VERSION
    ):
        raise ValueError("unsupported ANN-C register schema")
    if type(register.expected_coverage) is not tuple or not register.expected_coverage:
        raise ValueError("independent expected coverage required")
    expected: set[CoverageKey] = set()
    for key in register.expected_coverage:
        if type(key) is not CoverageKey:
            raise ValueError("invalid expected coverage key")
        _text(key.physical_asset_id, "coverage physical asset")
        _year(key.event_year)
        _text(key.coverage_id, "coverage identifier")
        if key in expected:
            raise ValueError("duplicate expected coverage")
        expected.add(key)
    if type(register.lines) is not tuple or not register.lines:
        raise ValueError("nonempty exact cost-line tuple required")
    seen: set[CoverageKey] = set()
    line_ids: set[str] = set()
    events: set[tuple[str, str, str, int]] = set()
    source_ids: set[str] = set()
    synthetic_ids: set[str] = set()
    projections: list[SyntheticNativeProjection] = []
    for line in register.lines:
        native = _validate_line(line)
        event = (
            line.physical_asset_id,
            line.component_id,
            line.event_id,
            line.event_year,
        )
        if line.line_id in line_ids or event in events:
            raise ValueError("duplicate line or physical component event/year")
        line_ids.add(line.line_id)
        events.add(event)
        for coverage_id in line.coverage_ids:
            key = CoverageKey(line.physical_asset_id, line.event_year, coverage_id)
            if key in seen:
                raise ValueError("overlapping package/component coverage")
            seen.add(key)
        source_id = line.evidence.source_sha256
        if source_id is not None:
            source_ids.add(source_id)
            raw = source_bytes.get(source_id)
            if (
                type(raw) is not bytes
                or not raw
                or hashlib.sha256(raw).hexdigest() != source_id
            ):
                raise ValueError("source bytes/hash mismatch")
        if line.status is CostStatus.SYNTHETIC:
            synthetic_ids.add(line.line_id)
            approval = approvals.get(line.line_id)
            if (
                type(approval) is not SyntheticApproval
                or type(approval.purpose) is not str
                or approval.purpose != SYNTHETIC_ONLY
            ):
                raise ValueError("exact synthetic-only approval required")
            _text(approval.approval_id, "synthetic approval id")
            _sha(approval.line_sha256, "approval line hash")
            _sha(approval.source_sha256, "approval source hash")
            if (
                approval.line_sha256 != line_sha256(line)
                or approval.source_sha256 != source_id
            ):
                raise ValueError("synthetic approval subject/source mismatch")
            if native is not None:
                # Synthetic line validation already requires a dated event.
                if line.event_date is None:
                    raise ValueError("synthetic projection requires event date")
                projections.append(
                    SyntheticNativeProjection(
                        line.line_id,
                        line.event_id,
                        line.event_year,
                        line.event_date,
                        approval.line_sha256,
                        native,
                    )
                )
    if seen != expected:
        raise ValueError("declared coverage incomplete or unexpected")
    if set(source_bytes) != source_ids or set(approvals) != synthetic_ids:
        raise ValueError("unexpected or missing source/approval identities")
    return AnnCValidation(
        manifest_sha256=_digest(
            {
                "register": asdict(register),
                "approvals": {key: asdict(value) for key, value in approvals.items()},
            }
        ),
        held_count=len(line_ids) - len(synthetic_ids),
        synthetic_count=len(synthetic_ids),
        synthetic_native_wbs=tuple(projections),
    )
