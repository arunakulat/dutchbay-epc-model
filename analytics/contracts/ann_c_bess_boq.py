"""Synthetic package 06 initial shared BESS supply and installation.

Exact declared nameplate and equipment populations only; no sizing
optimization, dispatch, augmentation, warranty, grid or procurement approval.
The existing shared BESS allocator is the only consuming destination.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from typing import Mapping

from analytics.contracts.ann_c_bess_allocation import (
    AnnCBessAllocationPreview,
    preview_ann_c_bess_allocation,
)
from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    SYNTHETIC_ONLY,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Incoterm,
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
)
from analytics.contracts.ann_c_coverage import (
    ConsumptionClaim,
    CoveragePlan,
    CoverageReconciliation,
    reconcile_ann_c_coverage,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.storage_sizing import BessSizing
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

METHOD = "synthetic_bess_initial_boq.v1"
CONSUMER = "canonical_shared_bess_allocation"
COMPONENTS = ("battery_container_supply", "pcs_supply", "equipment_installation")
EXCLUSIONS = (
    "freight",
    "civil_works",
    "collector_and_grid_equipment",
    "commissioning",
    "augmentation_replacement",
    "warranty_ltsa_opex",
    "statutory_financing",
)


@dataclass(frozen=True)
class BessEquipmentSchedule:
    """Declared exact equipment population and ratings, not optimized sizing."""

    candidate_id: str
    asset_id: str
    power_mw: Decimal
    duration_h: Decimal
    energy_mwh: Decimal
    container_spec: str
    container_mwh: Decimal
    container_ids: tuple[str, ...]
    pcs_spec: str
    pcs_mw: Decimal
    pcs_ids: tuple[str, ...]


@dataclass(frozen=True)
class BessRate:
    """Native rate per declared item; spec pins the price to equipment."""

    component: str
    spec: str
    currency: str
    rate: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class BessRates:
    """Dated fixture pricing; excludes all other package scope."""

    entries: tuple[BessRate, ...]
    vintage: date
    basis_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class BessPlan:
    """Independent population, source and owner allocation declaration."""

    candidate_id: str
    asset_id: str
    schedule_sha256: str
    rates_sha256: str
    expected_container_ids: tuple[str, ...]
    expected_pcs_ids: tuple[str, ...]
    expected_components: tuple[str, ...]
    event_date: date
    owners: tuple[str, str]
    owner_a_bps: int


@dataclass(frozen=True)
class BessInputs:
    """Separate source records and exact pinned source bytes."""

    plan: BessPlan
    schedule: BessEquipmentSchedule
    rates: BessRates
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedBess:
    """Source-bound A01 cost register for initial equipment only."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    source_sha256: str
    quantities: tuple[tuple[str, int], ...]
    sizing: BessSizing

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class BessRequest:
    """Separate explicit approvals and closed A06 coverage plan."""

    inputs: BessInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class BessReceipt:
    """Native cost and exact allocation, never effective project admission."""

    prepared: PreparedBess
    allocation: AnnCBessAllocationPreview
    coverage: CoverageReconciliation
    native_totals: tuple[tuple[str, Decimal], ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: BessEquipmentSchedule | BessRates | BessPlan) -> bytes:
    """Serialize typed fixture content, including classification and units."""
    if type(record) not in (BessEquipmentSchedule, BessRates, BessPlan):
        raise ValueError("exact BESS fixture source required")
    return json.dumps(
        {
            "method": METHOD,
            "synthetic_only": True,
            "kind": type(record).__name__,
            "record": asdict(record),
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode()


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def _positive(value: object) -> bool:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        return False
    parts = value.as_tuple()
    return (
        isinstance(parts.exponent, int)
        and abs(parts.exponent) <= 12
        and len(parts.digits) <= 18
    )


def _ids(value: object) -> bool:
    return (
        type(value) is tuple
        and 0 < len(value) <= 10000
        and all(_label(x) for x in value)
        and len(set(value)) == len(value)
    )


def prepare_bess_boq(inputs: BessInputs) -> PreparedBess:
    """Derive count-priced initial cost lines; reject incomplete or drifted scope."""
    if type(inputs) is not BessInputs:
        raise ValueError("exact BESS inputs required")
    p, s, r = inputs.plan, inputs.schedule, inputs.rates
    if (
        type(p) is not BessPlan
        or type(s) is not BessEquipmentSchedule
        or type(r) is not BessRates
        or not all(
            _label(x)
            for x in (
                p.candidate_id,
                p.asset_id,
                s.container_spec,
                s.pcs_spec,
                r.basis_id,
            )
        )
        or p.candidate_id != s.candidate_id
        or p.asset_id != s.asset_id
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or r.vintage > p.event_date
        or not _ids(p.owners)
        or len(p.owners) != 2
        or type(p.owner_a_bps) is not int
        or not 0 < p.owner_a_bps < 10000
        or not _ids(p.expected_components)
        or set(p.expected_components) != set(COMPONENTS)
        or not _ids(s.container_ids)
        or not _ids(s.pcs_ids)
        or not _ids(p.expected_container_ids)
        or not _ids(p.expected_pcs_ids)
        or set(s.container_ids) != set(p.expected_container_ids)
        or set(s.pcs_ids) != set(p.expected_pcs_ids)
        or set(s.container_ids) & set(s.pcs_ids)
        or s.container_spec == s.pcs_spec
        or not all(
            _positive(v)
            for v in (
                s.power_mw,
                s.duration_h,
                s.energy_mwh,
                s.container_mwh,
                s.pcs_mw,
            )
        )
    ):
        raise ValueError("invalid or incomplete BESS scope, rating or ownership")
    for record, digest in ((s, p.schedule_sha256), (r, p.rates_sha256)):
        raw = fixture_payload(record)
        if sha256(raw).hexdigest() != digest or inputs.source_bytes.get(digest) != raw:
            raise ValueError("BESS source bytes or digest mismatch")

    # Canonical declared rating contract, followed by the narrower exact
    # homogeneous installed-population scope of this synthetic fixture.
    sizing = BessSizing(float(s.power_mw), float(s.duration_h), float(s.energy_mwh))
    if (
        Fraction(s.power_mw) * Fraction(s.duration_h) != Fraction(s.energy_mwh)
        or len(s.container_ids) * Fraction(s.container_mwh) != Fraction(s.energy_mwh)
        or len(s.pcs_ids) * Fraction(s.pcs_mw) != Fraction(s.power_mw)
    ):
        raise ValueError("exact installed nameplate population mismatch")

    quantities = (
        (COMPONENTS[0], len(s.container_ids)),
        (COMPONENTS[1], len(s.pcs_ids)),
        (COMPONENTS[2], len(s.container_ids) + len(s.pcs_ids)),
    )
    specs = {
        COMPONENTS[0]: s.container_spec,
        COMPONENTS[1]: s.pcs_spec,
        COMPONENTS[2]: "container_and_pcs_item_installation",
    }
    if type(r.entries) is not tuple:
        raise ValueError("exact BESS rate population required")
    rates: dict[str, BessRate] = {}
    for entry in r.entries:
        if (
            type(entry) is not BessRate
            or entry.component not in specs
            or entry.component in rates
            or entry.spec != specs[entry.component]
            or entry.currency not in ("USD", "LKR")
            or not _positive(entry.rate)
        ):
            raise ValueError("duplicate or mismatched BESS rate")
        rates[entry.component] = entry
    if rates.keys() != specs.keys():
        raise ValueError("missing BESS rate")

    raw = fixture_payload(p)
    source = sha256(raw).hexdigest()
    shares = (
        (p.owners[0], Decimal(f"0.{p.owner_a_bps:04d}")),
        (p.owners[1], Decimal(f"0.{10000 - p.owner_a_bps:04d}")),
    )
    lines: list[AnnCCostLine] = []
    for component, count in quantities:
        rate = rates[component]
        with localcontext() as ctx:
            ctx.prec = 80
            amount = Decimal(count) * rate.rate
        if (Fraction(amount) * 100).denominator != 1:
            raise ValueError("BESS native cost must be exact cents")
        native = NativeWbsLine(
            p.asset_id,
            AssetScope.SHARED_INFRASTRUCTURE,
            component,
            CostCategory.CAPEX,
            rate.currency,
            r.vintage.isoformat(),
            r.basis_id,
            amount,
            source,
            shares,
            p.asset_id,
        )
        lines.append(
            AnnCCostLine(
                line_id=f"bess06-{component}",
                package=6,
                status=CostStatus.SYNTHETIC,
                ledger=Ledger.PHYSICAL_CAPEX,
                physical_asset_id=p.asset_id,
                asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
                component_id=component,
                event_id=f"bess06-event-{component}",
                event_year=p.event_date.year,
                event_date=p.event_date,
                coverage_ids=(f"bess06-{component}",),
                quantity=Decimal(count),
                quantity_unit=QuantityUnit.ITEM,
                native_rate=rate.rate,
                rate_unit=QuantityUnit.ITEM,
                currency=rate.currency,
                amount_native=amount,
                price_vintage_date=r.vintage,
                price_basis_id=r.basis_id,
                evidence=EvidenceRef(
                    EvidenceKind.SYNTHETIC, source, r.vintage, component
                ),
                incoterm=Incoterm.NOT_APPLICABLE,
                incoterm_named_place=None,
                incoterm_edition=None,
                exclusions=EXCLUSIONS,
                adjustment_basis_id="synthetic_unadjusted",
                uncertainty_basis_id="synthetic_fixed",
                owner_allocations=shares,
                native_wbs=native,
            )
        )
    coverage = tuple(
        CoverageKey(p.asset_id, p.event_date.year, f"bess06-{c}")
        for c in p.expected_components
    )
    return PreparedBess(
        AnnCCostRegister(SCHEMA_VERSION, coverage, tuple(lines)),
        {source: raw},
        source,
        quantities,
        sizing,
    )


def execute_bess_boq(
    request: BessRequest | None = None, *, mode: str = SYNTHETIC_ONLY
) -> BessReceipt | None:
    """Default-off execution with A01, actual allocation and A06 receipts."""
    if request is None:
        return None
    if type(request) is not BessRequest or mode != SYNTHETIC_ONLY:
        raise ValueError("synthetic-only typed BESS request required")
    prepared = prepare_bess_boq(request.inputs)
    plan = request.inputs.plan
    lines = {line.line_id: line for line in prepared.register.lines}
    result = preview_ann_c_bess_allocation(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        asset_identity=plan.asset_id,
        owners=plan.owners,
        expected_line_ids=tuple(f"bess06-{c}" for c in plan.expected_components),
        mode=mode,
    )
    if (
        result.finance_eligible is not False
        or result.asset_identity != plan.asset_id
        or result.owners != plan.owners
        or result.excluded_line_ids
        or len(result.rows) != len(lines)
        or {row.line_id for row in result.rows} != set(lines)
    ):
        raise ValueError("BESS allocation receipt scope mismatch")
    claims: list[ConsumptionClaim] = []
    totals: dict[str, Decimal] = {}
    for row in result.rows:
        line = lines[row.line_id]
        event = row.allocation.event
        assert line.amount_native is not None and line.currency is not None
        minor = Fraction(line.amount_native) * 100
        if (
            row.line_sha256 != line_sha256(line)
            or row.package != 6
            or row.ledger is not Ledger.PHYSICAL_CAPEX
            or row.event_id != line.event_id
            or row.coverage_ids != line.coverage_ids
            or event.asset_identity != plan.asset_id
            or event.settlement_identity != line.line_id
            or event.settlement_date != line.event_date
            or event.source != prepared.source_sha256
            or event.kind != "capex"
            or event.currency != line.currency
            or event.minor_units != minor
            or event.a_bps != plan.owner_a_bps
            or event.b_bps != 10000 - plan.owner_a_bps
            or row.allocation.a_minor_units != minor * plan.owner_a_bps / 10000
            or row.allocation.b_minor_units
            != minor * (10000 - plan.owner_a_bps) / 10000
        ):
            raise ValueError(
                "BESS allocation receipt identity or conservation mismatch"
            )
        with localcontext() as ctx:
            ctx.prec = 80
            amount = Decimal(event.minor_units) / Decimal(100)
            totals[event.currency] = totals.get(event.currency, Decimal(0)) + amount
        claims.append(
            ConsumptionClaim(
                result.register_manifest_sha256,
                row.line_id,
                row.line_sha256,
                CONSUMER,
                event.currency,
                amount,
            )
        )
    coverage = reconcile_ann_c_coverage(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return BessReceipt(prepared, result, coverage, tuple(sorted(totals.items())))
