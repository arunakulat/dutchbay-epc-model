"""Bounded synthetic erection quantity producer for ANN-C package 04.

Declared fixture capacities are not actual crane charts or safety certificates.
No interpolation, crane selection, parallel scheduling or site approval.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from math import isclose
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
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

METHOD = "synthetic_serial_erection_shifts.v1"
CONSUMER = "canonical_physical_year_preview"
UNITS = (
    ("erection_crane_hire", QuantityUnit.DAY),
    ("erection_nonoperator_labour", QuantityUnit.HOUR),
    ("erection_commissioning_labour", QuantityUnit.HOUR),
    ("erection_crane_mobilization", QuantityUnit.LOT),
)


@dataclass(frozen=True)
class LiftGroup:
    """Repeated indivisible lifts; gross load includes declared rigging."""

    lift_id: str
    count: int
    component_mass_t: Decimal
    rigging_mass_t: Decimal
    radius_m: Decimal
    hook_height_m: Decimal
    hours_each: Decimal
    nonoperator_crew: int


@dataclass(frozen=True)
class CommissioningGroup:
    """Separate active commissioning work, not part of erection crew hours."""

    task_id: str
    count: int
    hours_each: Decimal
    crew: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CapacityPoint:
    """Declared synthetic allowable gross mass at one exact fixture point."""

    radius_m: Decimal
    hook_height_m: Decimal
    capacity_t: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CraneFixture:
    """Separately pinned synthetic capacity schedule for one configuration."""

    config_id: str
    points: tuple[CapacityPoint, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionSchedule:
    """Ordered serial lift groups and separate commissioning tasks."""

    candidate_id: str
    asset_id: str
    layout_id: str
    crane_config_id: str
    shift_hours: Decimal
    lifts: tuple[LiftGroup, ...]
    commissioning: tuple[CommissioningGroup, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionRate:
    """Native rate with exact basis; crane hire includes its operator."""

    component_id: str
    unit: QuantityUnit
    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionRates:
    """Separate fixture pricing and common-vintage FX."""

    entries: tuple[ErectionRate, ...]
    vintage: date
    basis_id: str
    lkr_per_usd: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionPlan:
    """Independent subject and complete declared task and cost population."""

    candidate_id: str
    asset_id: str
    layout_id: str
    owner_id: str
    schedule_sha256: str
    crane_sha256: str
    rates_sha256: str
    expected_lift_ids: tuple[str, ...]
    expected_commissioning_ids: tuple[str, ...]
    expected_components: tuple[str, ...]
    event_date: date

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionInputs:
    """Exact fixture sources."""

    plan: ErectionPlan
    schedule: ErectionSchedule
    crane: CraneFixture
    rates: ErectionRates
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionQuantities:
    """Serial working days and separate active person-hour ledgers."""

    lifts: int
    active_crane_hours: Decimal
    crane_hire_days: int
    paid_crane_hours: Decimal
    nonoperator_person_hours: Decimal
    commissioning_person_hours: Decimal
    gross_lifted_mass_t: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedErection:
    """Calculated quantities and composed A01 register."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    quantities: ErectionQuantities

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionRequest:
    """Explicit fixture approval and separately declared A06 plan."""

    inputs: ErectionInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ErectionReceipt:
    """Non-reliance result of actual canonical producer calls."""

    prepared: PreparedErection
    physical: AnnCPhysicalYearPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: ErectionSchedule | CraneFixture | ErectionRates) -> bytes:
    """Deterministically serialize separately declared fixture evidence."""
    if type(record) not in (ErectionSchedule, CraneFixture, ErectionRates):
        raise ValueError("exact erection source required")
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


def _label(x: object) -> bool:
    return type(x) is str and bool(x) and x.strip() == x


def _positive(x: object) -> bool:
    if type(x) is not Decimal or not x.is_finite() or x <= 0:
        return False
    parts = x.as_tuple()
    return (
        isinstance(parts.exponent, int)
        and abs(parts.exponent) <= 12
        and len(parts.digits) <= 18
    )


def _count(x: object) -> bool:
    return type(x) is int and 1 <= x <= 10000


def _population(ids: tuple[str, ...], expected: tuple[str, ...]) -> bool:
    return (
        type(expected) is tuple
        and bool(expected)
        and all(_label(x) for x in expected)
        and len(set(ids)) == len(ids) == len(expected) == len(set(expected))
        and set(ids) == set(expected)
    )


def _quantities(s: ErectionSchedule, crane: CraneFixture) -> ErectionQuantities:
    # No lift task may be split across shifts; repeat in declared order. The
    # bounded fixture is serial and does not optimize weather or crane dispatch.
    with localcontext() as ctx:
        ctx.prec = 160
        chart = {(x.radius_m, x.hook_height_m): x.capacity_t for x in crane.points}
        days = 1
        used = Decimal(0)
        active = Decimal(0)
        crew = Decimal(0)
        gross = Decimal(0)
        for lift in s.lifts:
            load = lift.component_mass_t + lift.rigging_mass_t
            point = (lift.radius_m, lift.hook_height_m)
            if point not in chart or load > chart[point]:
                raise ValueError(
                    "declared gross load exceeds exact fixture capacity or point missing"
                )
            active += lift.hours_each * lift.count
            crew += lift.hours_each * lift.count * lift.nonoperator_crew
            gross += load * lift.count
            for _ in range(lift.count):
                if used + lift.hours_each > s.shift_hours:
                    days += 1
                    used = Decimal(0)
                used += lift.hours_each
        commission = sum(
            (x.count * x.hours_each * x.crew for x in s.commissioning), Decimal(0)
        )
        return ErectionQuantities(
            sum(x.count for x in s.lifts),
            active,
            days,
            days * s.shift_hours,
            crew,
            commission,
            gross,
        )


def prepare_erection(inputs: ErectionInputs) -> PreparedErection:
    """Compute physical quantities and compose cost lines from pinned rates."""
    if type(inputs) is not ErectionInputs:
        raise ValueError("exact erection inputs required")
    p, s, c, r = inputs.plan, inputs.schedule, inputs.crane, inputs.rates
    units = dict(UNITS)
    if (
        type(p) is not ErectionPlan
        or type(s) is not ErectionSchedule
        or type(c) is not CraneFixture
        or type(r) is not ErectionRates
        or not all(
            _label(x)
            for x in (
                p.candidate_id,
                p.asset_id,
                p.layout_id,
                p.owner_id,
                c.config_id,
                r.basis_id,
            )
        )
        or (s.candidate_id, s.asset_id, s.layout_id)
        != (p.candidate_id, p.asset_id, p.layout_id)
        or s.crane_config_id != c.config_id
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or type(p.expected_components) is not tuple
        or p.expected_components != tuple(units)
        or not _positive(s.shift_hours)
        or s.shift_hours > 24
        or not _positive(r.lkr_per_usd)
    ):
        raise ValueError("invalid erection identity or cost scope")
    if (
        type(s.lifts) is not tuple
        or not s.lifts
        or len(s.lifts) > 1000
        or any(
            type(x) is not LiftGroup
            or not _label(x.lift_id)
            or not _count(x.count)
            or not _count(x.nonoperator_crew)
            or not all(
                _positive(v)
                for v in (
                    x.component_mass_t,
                    x.rigging_mass_t,
                    x.radius_m,
                    x.hook_height_m,
                    x.hours_each,
                )
            )
            or x.hours_each > s.shift_hours
            for x in s.lifts
        )
        or sum(x.count for x in s.lifts) > 10000
        or not _population(tuple(x.lift_id for x in s.lifts), p.expected_lift_ids)
    ):
        raise ValueError("invalid or incomplete indivisible lift schedule")
    if (
        type(s.commissioning) is not tuple
        or not s.commissioning
        or len(s.commissioning) > 1000
        or any(
            type(x) is not CommissioningGroup
            or not _label(x.task_id)
            or not _count(x.count)
            or not _count(x.crew)
            or not _positive(x.hours_each)
            for x in s.commissioning
        )
        or not _population(
            tuple(x.task_id for x in s.commissioning), p.expected_commissioning_ids
        )
        or set(p.expected_lift_ids) & set(p.expected_commissioning_ids)
    ):
        raise ValueError("invalid or overlapping commissioning population")
    if (
        type(c.points) is not tuple
        or not c.points
        or len(c.points) > 1000
        or any(
            type(x) is not CapacityPoint
            or not all(
                _positive(v) for v in (x.radius_m, x.hook_height_m, x.capacity_t)
            )
            for x in c.points
        )
    ):
        raise ValueError("invalid fixture capacity points")
    keys = {(x.radius_m, x.hook_height_m) for x in c.points}
    if len(keys) != len(c.points) or keys != {
        (x.radius_m, x.hook_height_m) for x in s.lifts
    }:
        raise ValueError("capacity point population mismatch")
    if (
        type(r.entries) is not tuple
        or len(r.entries) != len(units)
        or any(
            type(x) is not ErectionRate
            or not _label(x.component_id)
            or x.component_id not in units
            or x.unit is not units[x.component_id]
            or x.currency not in ("USD", "LKR")
            or not _positive(x.amount)
            for x in r.entries
        )
        or {x.component_id for x in r.entries} != set(units)
    ):
        raise ValueError("exact erection rate population and units required")
    for record, expected_hash in (
        (s, p.schedule_sha256),
        (c, p.crane_sha256),
        (r, p.rates_sha256),
    ):
        raw = fixture_payload(record)
        if (
            hashlib.sha256(raw).hexdigest() != expected_hash
            or inputs.source_bytes.get(expected_hash) != raw
        ):
            raise ValueError("erection source identity mismatch")
    if set(inputs.source_bytes) != {p.schedule_sha256, p.crane_sha256, p.rates_sha256}:
        raise ValueError("unexpected erection source")
    q = _quantities(s, c)
    prices = {x.component_id: x for x in r.entries}
    shares = ((p.owner_id, Decimal(1)),)
    lines = []
    sources = {}
    with localcontext() as ctx:
        ctx.prec = 160
        amounts = (
            Decimal(q.crane_hire_days),
            q.nonoperator_person_hours,
            q.commissioning_person_hours,
            Decimal(1),
        )
        for (component, unit), qty in zip(UNITS, amounts, strict=True):
            rate = prices[component]
            amount = qty * rate.amount
            raw = json.dumps(
                {
                    "method": METHOD,
                    "synthetic_only": True,
                    "plan": asdict(p),
                    "quantities": asdict(q),
                    "component": component,
                    "quantity": str(qty),
                    "unit": unit.value,
                    "rate": asdict(rate),
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
            digest = hashlib.sha256(raw).hexdigest()
            sources[digest] = raw
            native = NativeWbsLine(
                p.asset_id,
                AssetScope.TURBINE,
                component,
                CostCategory.CAPEX,
                rate.currency,
                r.vintage.isoformat(),
                r.basis_id,
                amount,
                digest,
                shares,
            )
            lines.append(
                AnnCCostLine(
                    component,
                    4,
                    CostStatus.SYNTHETIC,
                    Ledger.PHYSICAL_CAPEX,
                    p.asset_id,
                    AssetScope.TURBINE,
                    component,
                    "erection-" + component,
                    p.event_date.year,
                    p.event_date,
                    (component,),
                    qty,
                    unit,
                    rate.amount,
                    unit,
                    rate.currency,
                    amount,
                    r.vintage,
                    r.basis_id,
                    EvidenceRef(EvidenceKind.SYNTHETIC, digest, r.vintage, METHOD),
                    Incoterm.NOT_APPLICABLE,
                    None,
                    None,
                    (
                        "actual_crane_certification",
                        "weather_standby",
                        "shared_mobilization",
                        "crew_standby",
                        "electrical_materials",
                    ),
                    METHOD,
                    METHOD,
                    shares,
                    native,
                )
            )
    expected = tuple(
        CoverageKey(p.asset_id, p.event_date.year, x) for x in p.expected_components
    )
    return PreparedErection(
        AnnCCostRegister(SCHEMA_VERSION, expected, tuple(lines)), sources, q
    )


def execute_erection(request: ErectionRequest | None = None) -> ErectionReceipt | None:
    """Default off; execute landed physical-year and A06 consumers."""
    if request is None:
        return None
    if type(request) is not ErectionRequest:
        raise ValueError("exact erection request required")
    prepared = prepare_erection(request.inputs)
    reg = prepared.register
    p, r = request.inputs.plan, request.inputs.rates
    scope = tuple(
        sorted((p.asset_id, x, CostCategory.CAPEX) for x in p.expected_components)
    )
    physical = preview_ann_c_physical_year(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        event_year=p.event_date.year,
        expected_scope=scope,
        price_basis_id=r.basis_id,
        price_vintage_date=r.vintage.isoformat(),
        fx_lkr_per_usd=r.lkr_per_usd,
        fx_date=r.vintage.isoformat(),
        fx_source=p.rates_sha256,
        mode="synthetic_only",
    )
    if (
        type(physical) is not AnnCPhysicalYearPreview
        or physical.finance_eligible is not False
        or physical.excluded_line_ids
        or physical.event_year != p.event_date.year
        or physical.expected_scope != scope
        or len(physical.projections) != len(reg.lines)
        or {x.line_id for x in physical.projections} != {x.line_id for x in reg.lines}
        or physical.price_basis_id != r.basis_id
        or physical.price_vintage_date != r.vintage.isoformat()
        or physical.fx_lkr_per_usd != r.lkr_per_usd
        or physical.fx_source != p.rates_sha256
        or physical.fx_date != r.vintage.isoformat()
    ):
        raise ValueError("erection physical producer scope mismatch")
    by_id = {x.line_id: x for x in reg.lines}
    sums: dict[str, Fraction] = {}
    claims = []
    for projection in physical.projections:
        line = by_id[projection.line_id]
        w = projection.native_wbs
        if (
            projection.line_sha256 != line_sha256(line)
            or w != line.native_wbs
            or projection.event_id != line.event_id
            or projection.event_year != line.event_year
            or projection.event_date != line.event_date
        ):
            raise ValueError("erection physical projection identity mismatch")
        sums[w.currency] = sums.get(w.currency, Fraction()) + Fraction(w.amount)
        claims.append(
            ConsumptionClaim(
                physical.register_manifest_sha256,
                projection.line_id,
                projection.line_sha256,
                CONSUMER,
                w.currency,
                w.amount,
            )
        )
    usd = sum(
        (v if c == "USD" else v / Fraction(r.lkr_per_usd) for c, v in sums.items()),
        Fraction(),
    )
    native = physical.native
    if (
        native.conservation_verified is not True
        or native.line_count != len(claims)
        or native.price_basis_id != r.basis_id
        or native.price_vintage_date != r.vintage.isoformat()
        or len(native.deltas) != len(sums)
        or {d.currency for d in native.deltas} != set(sums)
        or any(
            d.cost_category is not CostCategory.CAPEX
            or Fraction(d.candidate_amount) != sums[d.currency]
            or d.baseline_amount != d.candidate_amount
            or d.delta_amount != 0
            for d in native.deltas
        )
        or not isclose(
            physical.pre_levy_capex_usd, float(usd), rel_tol=1e-12, abs_tol=0
        )
        or physical.annual_opex_usd != 0
    ):
        raise ValueError("erection native cost conservation mismatch")
    coverage = reconcile_ann_c_coverage(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return ErectionReceipt(prepared, physical, coverage)
