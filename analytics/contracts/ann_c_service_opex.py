"""Synthetic packages 08/09: exclusive LTSA and residual annual service OPEX.

One declared asset/year at common price basis. The canonical physical-year
preview prices the register; shared BESS attribution is a non-additive view.
No effective contract, warranty draw, augmentation, charging or CAPEX.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from math import isclose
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
from analytics.contracts.ann_c_physical_preview import (
    AnnCPhysicalYearPreview,
    preview_ann_c_physical_year,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from wind_resource.hub_height_engineering import AssetScope, CostCategory, NativeWbsLine

METHOD = "synthetic_service_opex.v1"
CONSUMER = "canonical_physical_year_preview"
UNITS = frozenset(
    {
        QuantityUnit.ITEM,
        QuantityUnit.LOT,
        QuantityUnit.YEAR,
        QuantityUnit.HOUR,
        QuantityUnit.DAY,
        QuantityUnit.MW,
        QuantityUnit.MWH,
    }
)
EXCLUSIONS = (
    "initial_capex",
    "augmentation_replacement",
    "warranty_draws",
    "charging",
    "land_insurance_esg",
    "statutory_financing",
)


@dataclass(frozen=True)
class ServiceCost:
    """Annual quantities and one native rate for exclusive service atoms."""

    line_id: str
    kind: str
    coverage_ids: tuple[str, ...]
    quantity: Decimal
    unit: QuantityUnit
    rate: Decimal
    currency: str


@dataclass(frozen=True)
class ServiceSchedule:
    """Pinned annual service prices, event date and common-date FX."""

    asset_id: str
    package: int
    event_date: date
    vintage: date
    price_basis_id: str
    fx_lkr_per_usd: Decimal
    entries: tuple[ServiceCost, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ServicePlan:
    """Independent expected service population and exact ownership."""

    asset_id: str
    package: int
    schedule_sha256: str
    expected_line_ids: tuple[str, ...]
    expected_coverage: tuple[str, ...]
    owners: tuple[str, ...]
    owner_a_bps: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ServiceInputs:
    """Typed schedule and its exact source bytes."""

    plan: ServicePlan
    schedule: ServiceSchedule
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ServicePrepared:
    """Exact native A01 register, not a complete project budget."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    source_sha256: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ServiceRequest:
    """Explicit fixture approvals and independently assigned consumption."""

    inputs: ServiceInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ServiceReceipt:
    """Actual annual OPEX and supplemental BESS attribution receipts."""

    prepared: ServicePrepared
    physical: AnnCPhysicalYearPreview
    coverage: CoverageReconciliation
    bess_attribution: AnnCBessAllocationPreview | None
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: ServiceSchedule | ServicePlan) -> bytes:
    """Bind all authored source fields without float conversion."""
    if type(record) not in (ServiceSchedule, ServicePlan):
        raise ValueError("exact service fixture source required")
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


def _label(v: object) -> bool:
    return type(v) is str and bool(v) and v.strip() == v


def _ids(v: object) -> bool:
    return (
        type(v) is tuple
        and 0 < len(v) <= 10000
        and all(_label(x) for x in v)
        and len(set(v)) == len(v)
    )


def _positive(v: object) -> bool:
    if type(v) is not Decimal or not v.is_finite() or v <= 0:
        return False
    p = v.as_tuple()
    return isinstance(p.exponent, int) and abs(p.exponent) <= 12 and len(p.digits) <= 18


def prepare_service_opex(inputs: ServiceInputs) -> ServicePrepared:
    """Refuse double-covered LTSA/residual service and incomplete populations."""
    if type(inputs) is not ServiceInputs:
        raise ValueError("exact service inputs required")
    p, s = inputs.plan, inputs.schedule
    if (
        type(p) is not ServicePlan
        or type(s) is not ServiceSchedule
        or not _label(p.asset_id)
        or p.asset_id != s.asset_id
        or type(p.package) is not int
        or p.package not in (8, 9)
        or type(s.package) is not int
        or p.package != s.package
        or not _ids(p.expected_line_ids)
        or not _ids(p.expected_coverage)
        or not _ids(p.owners)
        or type(p.owner_a_bps) is not int
        or (p.package == 8 and (len(p.owners) != 1 or p.owner_a_bps != 10000))
        or (p.package == 9 and (len(p.owners) != 2 or not 0 < p.owner_a_bps < 10000))
        or type(s.event_date) is not date
        or type(s.vintage) is not date
        or s.vintage > s.event_date
        or not _label(s.price_basis_id)
        or not _positive(s.fx_lkr_per_usd)
        or type(s.entries) is not tuple
        or not s.entries
    ):
        raise ValueError("invalid service scope, pricing date or ownership")
    raw = fixture_payload(s)
    if (
        sha256(raw).hexdigest() != p.schedule_sha256
        or set(inputs.source_bytes) != {p.schedule_sha256}
        or inputs.source_bytes[p.schedule_sha256] != raw
    ):
        raise ValueError("service source population or bytes mismatch")
    shares = (
        ((p.owners[0], Decimal(1)),)
        if p.package == 8
        else (
            (p.owners[0], Decimal(f"0.{p.owner_a_bps:04d}")),
            (p.owners[1], Decimal(f"0.{10000 - p.owner_a_bps:04d}")),
        )
    )
    scope = (
        AssetScope.TURBINE_GROUP if p.package == 8 else AssetScope.SHARED_INFRASTRUCTURE
    )
    source = fixture_payload(p)
    digest = sha256(source).hexdigest()
    line_ids: set[str] = set()
    covered: set[str] = set()
    lines: list[AnnCCostLine] = []
    for e in s.entries:
        if (
            type(e) is not ServiceCost
            or not _label(e.line_id)
            or e.line_id in line_ids
            or e.kind not in ("ltsa", "residual")
            or not _ids(e.coverage_ids)
            or covered.intersection(e.coverage_ids)
            or type(e.unit) is not QuantityUnit
            or e.unit not in UNITS
            or not _positive(e.quantity)
            or not _positive(e.rate)
            or e.currency not in ("USD", "LKR")
            or (e.unit is QuantityUnit.YEAR and e.quantity != 1)
        ):
            raise ValueError("invalid or overlapping annual service line")
        line_ids.add(e.line_id)
        covered.update(e.coverage_ids)
        with localcontext() as ctx:
            ctx.prec = 80
            amount = e.quantity * e.rate
        if (Fraction(amount) * 100).denominator != 1:
            raise ValueError("service native cost must be exact cents")
        native = NativeWbsLine(
            p.asset_id,
            scope,
            e.line_id,
            CostCategory.OPEX_ANNUAL,
            e.currency,
            s.vintage.isoformat(),
            s.price_basis_id,
            amount,
            digest,
            shares,
            p.asset_id if p.package == 9 else None,
        )
        lines.append(
            AnnCCostLine(
                line_id=e.line_id,
                package=p.package,
                status=CostStatus.SYNTHETIC,
                ledger=Ledger.PHYSICAL_OPEX,
                physical_asset_id=p.asset_id,
                asset_scope=scope,
                component_id=e.line_id,
                event_id=f"service-{e.line_id}",
                event_year=s.event_date.year,
                event_date=s.event_date,
                coverage_ids=e.coverage_ids,
                quantity=e.quantity,
                quantity_unit=e.unit,
                native_rate=e.rate,
                rate_unit=e.unit,
                currency=e.currency,
                amount_native=amount,
                price_vintage_date=s.vintage,
                price_basis_id=s.price_basis_id,
                evidence=EvidenceRef(EvidenceKind.SYNTHETIC, digest, s.vintage, e.kind),
                incoterm=Incoterm.NOT_APPLICABLE,
                incoterm_named_place=None,
                incoterm_edition=None,
                exclusions=EXCLUSIONS,
                adjustment_basis_id=METHOD,
                uncertainty_basis_id=METHOD,
                owner_allocations=shares,
                native_wbs=native,
            )
        )
    if line_ids != set(p.expected_line_ids) or covered != set(p.expected_coverage):
        raise ValueError("independent service coverage mismatch")
    expected = tuple(
        CoverageKey(p.asset_id, s.event_date.year, key) for key in p.expected_coverage
    )
    return ServicePrepared(
        AnnCCostRegister(SCHEMA_VERSION, expected, tuple(lines)),
        {digest: source},
        digest,
    )


def _verify_bess_attribution(
    prepared: ServicePrepared,
    p: ServicePlan,
    physical: AnnCPhysicalYearPreview,
    approvals: Mapping[str, SyntheticApproval],
) -> AnnCBessAllocationPreview:
    """Conserve exact shared attribution without creating a second cost claim."""
    owners = (p.owners[0], p.owners[1])
    result = preview_ann_c_bess_allocation(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=approvals,
        asset_identity=p.asset_id,
        owners=owners,
        expected_line_ids=p.expected_line_ids,
        mode=SYNTHETIC_ONLY,
    )
    lines = {x.line_id: x for x in prepared.register.lines}
    if (
        result.register_manifest_sha256 != physical.register_manifest_sha256
        or result.finance_eligible is not False
        or result.excluded_line_ids
        or result.asset_identity != p.asset_id
        or result.owners != owners
        or len(result.rows) != len(lines)
        or {r.line_id for r in result.rows} != set(lines)
    ):
        raise ValueError("shared service attribution scope mismatch")
    for row in result.rows:
        line = lines[row.line_id]
        ev = row.allocation.event
        assert line.amount_native is not None
        minor = Fraction(line.amount_native) * 100
        if (
            row.line_sha256 != line_sha256(line)
            or row.package != 9
            or row.ledger is not Ledger.PHYSICAL_OPEX
            or row.event_id != line.event_id
            or row.coverage_ids != line.coverage_ids
            or ev.asset_identity != p.asset_id
            or ev.settlement_identity != line.line_id
            or ev.settlement_date != line.event_date
            or ev.source != prepared.source_sha256
            or ev.kind != "opex"
            or ev.currency != line.currency
            or ev.minor_units != minor
            or ev.a_bps != p.owner_a_bps
            or ev.b_bps != 10000 - p.owner_a_bps
            or row.allocation.a_minor_units != minor * p.owner_a_bps / 10000
            or row.allocation.b_minor_units != minor * (10000 - p.owner_a_bps) / 10000
        ):
            raise ValueError("shared service attribution conservation mismatch")
    return result


def execute_service_opex(
    request: ServiceRequest | None = None,
    *,
    mode: str = SYNTHETIC_ONLY,
) -> ServiceReceipt | None:
    """Default off; use canonical annual OPEX preview and exact A06 binding."""
    if request is None:
        return None
    if type(request) is not ServiceRequest or mode != SYNTHETIC_ONLY:
        raise ValueError("synthetic-only service request required")
    prepared = prepare_service_opex(request.inputs)
    p, s = request.inputs.plan, request.inputs.schedule
    lines = {x.line_id: x for x in prepared.register.lines}
    expected = tuple(
        (p.asset_id, x, CostCategory.OPEX_ANNUAL) for x in p.expected_line_ids
    )
    # Bounded quantities and rates; high precision protects exact native aggregation.
    with localcontext() as ctx:
        ctx.prec = 400
        physical = preview_ann_c_physical_year(
            prepared.register,
            source_bytes=prepared.source_bytes,
            approvals=request.approvals,
            event_year=s.event_date.year,
            expected_scope=expected,
            price_basis_id=s.price_basis_id,
            price_vintage_date=s.vintage.isoformat(),
            fx_lkr_per_usd=s.fx_lkr_per_usd,
            fx_date=s.vintage.isoformat(),
            fx_source=p.schedule_sha256,
            mode=mode,
        )
    if (
        type(physical) is not AnnCPhysicalYearPreview
        or physical.finance_eligible is not False
        or physical.excluded_line_ids
        or physical.event_year != s.event_date.year
        or set(physical.expected_scope) != set(expected)
        or len(physical.projections) != len(lines)
        or {x.line_id for x in physical.projections} != set(lines)
        or physical.price_basis_id != s.price_basis_id
        or physical.price_vintage_date != s.vintage.isoformat()
        or physical.fx_lkr_per_usd != s.fx_lkr_per_usd
        or physical.fx_date != s.vintage.isoformat()
        or physical.fx_source != p.schedule_sha256
    ):
        raise ValueError("service physical receipt scope mismatch")
    claims: list[ConsumptionClaim] = []
    sums: dict[str, Fraction] = {}
    for proj in physical.projections:
        line = lines[proj.line_id]
        w = proj.native_wbs
        if (
            proj.line_sha256 != line_sha256(line)
            or w != line.native_wbs
            or proj.event_id != line.event_id
            or proj.event_year != line.event_year
            or proj.event_date != line.event_date
        ):
            raise ValueError("service physical receipt identity mismatch")
        sums[w.currency] = sums.get(w.currency, Fraction()) + Fraction(w.amount)
        claims.append(
            ConsumptionClaim(
                physical.register_manifest_sha256,
                proj.line_id,
                proj.line_sha256,
                CONSUMER,
                w.currency,
                w.amount,
            )
        )
    usd = sum(
        (v if c == "USD" else v / Fraction(s.fx_lkr_per_usd) for c, v in sums.items()),
        Fraction(),
    )
    native = physical.native
    if (
        native.conservation_verified is not True
        or native.line_count != len(lines)
        or len(native.deltas) != len(sums)
        or {d.currency for d in native.deltas} != set(sums)
        or any(
            d.cost_category is not CostCategory.OPEX_ANNUAL
            or Fraction(d.candidate_amount) != sums[d.currency]
            or d.baseline_amount != d.candidate_amount
            or d.delta_amount != 0
            for d in native.deltas
        )
        or physical.pre_levy_capex_usd != 0
        or not isclose(physical.annual_opex_usd, float(usd), rel_tol=1e-12, abs_tol=0)
    ):
        raise ValueError("service native cost conservation mismatch")
    coverage = reconcile_ann_c_coverage(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    attribution = (
        _verify_bess_attribution(prepared, p, physical, request.approvals)
        if p.package == 9
        else None
    )
    return ServiceReceipt(prepared, physical, coverage, attribution)
