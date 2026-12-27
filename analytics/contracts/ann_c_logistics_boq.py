"""Bounded synthetic package 02 logistics BoQ and actual A01/A06 consumption.

Single homogeneous cargo lot, separate declared legs, no mixed-load packing,
route certification, legal Incoterm interpretation or effective finance admission.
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
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import (
    ConsumptionClaim,
    CoveragePlan,
    CoverageReconciliation,
    reconcile_ann_c_coverage,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.portfolio.tech_wbs import preview_synthetic_native_wbs
from wind_resource.hub_height_engineering import (
    AssetScope,
    CostCategory,
    NativeWbsLine,
    NativeWbsReconciliation,
)

METHOD = "synthetic_logistics_homogeneous_trips.v1"
CONSUMER = "canonical_native_wbs_preview"
STAGES = ("origin", "ocean", "marine", "inland")


@dataclass(frozen=True)
class Cargo:
    """One homogeneous indivisible cargo lot."""

    cargo_id: str
    count: int
    mass_t: Decimal
    dimensions_m: tuple[Decimal, Decimal, Decimal]


@dataclass(frozen=True)
class Leg:
    """Declared one-way leg, payload, envelope and certified-for-fixture slots."""

    stage: str
    route_id: str
    distance_km: Decimal
    payload_t: Decimal
    envelope_m: tuple[Decimal, Decimal, Decimal]
    slots: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TripRate:
    """One buyer-priced trip in the explicitly declared native currency."""

    stage: str
    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsSchedule:
    """Candidate-specific declared cargo and transport schedule."""

    candidate_id: str
    asset_id: str
    cargo: Cargo
    legs: tuple[Leg, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsRates:
    """Separate pricing and common price-vintage FX fixture."""

    rates: tuple[TripRate, ...]
    vintage: date
    basis_id: str
    lkr_per_usd: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsPlan:
    """Independent expected route population and economic recognition partition."""

    candidate_id: str
    asset_id: str
    expected_stages: tuple[str, ...]
    supplier_covered: tuple[str, ...]
    buyer_priced: tuple[str, ...]
    incoterm: Incoterm
    named_place: str
    schedule_sha256: str
    rates_sha256: str
    event_date: date
    owner_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsInputs:
    """Explicit pinned fixture inputs."""

    plan: LogisticsPlan
    schedule: LogisticsSchedule
    rates: LogisticsRates
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LegQuantity:
    """Derived transport quantities; distances are loaded one-way only."""

    stage: str
    route_id: str
    cargo_count: int
    cargo_mass_t: Decimal
    units_per_trip: int
    trips: int
    tonne_km: Decimal
    loaded_trip_km: Decimal
    supplier_covered: bool

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedLogistics:
    """A01 priced population and explicit unpriced supplier-covered legs."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    quantities: tuple[LegQuantity, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsRequest:
    """Explicit separate synthetic approvals and independently expected A06 plan."""

    inputs: LogisticsInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LogisticsReceipt:
    """Native and A06 receipts; never a project finance authorization."""

    prepared: PreparedLogistics
    register_sha256: str
    native: NativeWbsReconciliation
    coverage: CoverageReconciliation
    pre_levy_capex_usd: float
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: LogisticsSchedule | LogisticsRates) -> bytes:
    """Deterministic bytes for exact synthetic source identity."""
    if type(record) not in (LogisticsSchedule, LogisticsRates):
        raise ValueError("exact fixture source required")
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


def _dimensions(x: object) -> bool:
    return type(x) is tuple and len(x) == 3 and all(_positive(v) for v in x)


def _count(x: object) -> bool:
    return type(x) is int and 1 <= x <= 1000000


def prepare_logistics(inputs: LogisticsInputs) -> PreparedLogistics:
    """Calculate trips from bounded homogeneous cargo and price buyer legs only."""
    if type(inputs) is not LogisticsInputs:
        raise ValueError("exact logistics inputs required")
    p, s, r = inputs.plan, inputs.schedule, inputs.rates
    if (
        type(p) is not LogisticsPlan
        or type(s) is not LogisticsSchedule
        or type(r) is not LogisticsRates
        or not all(
            _label(x)
            for x in (p.candidate_id, p.asset_id, p.owner_id, p.named_place, r.basis_id)
        )
        or s.candidate_id != p.candidate_id
        or s.asset_id != p.asset_id
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or not _positive(r.lkr_per_usd)
        or p.incoterm not in (Incoterm.EXW, Incoterm.FOB, Incoterm.CIF)
        or not isinstance(p.incoterm, Incoterm)
        or p.expected_stages != STAGES
        or type(p.expected_stages) is not tuple
        or type(p.supplier_covered) is not tuple
        or type(p.buyer_priced) is not tuple
        or any(not _label(x) for x in (*p.supplier_covered, *p.buyer_priced))
        or not p.buyer_priced
    ):
        raise ValueError("invalid bounded logistics plan")
    covered, buyer = set(p.supplier_covered), set(p.buyer_priced)
    if (
        len(covered) != len(p.supplier_covered)
        or len(buyer) != len(p.buyer_priced)
        or covered & buyer
        or covered | buyer != set(STAGES)
    ):
        raise ValueError("supplier/buyer leg partition must be exact and disjoint")
    # Conservative fixture refusal only. An actual contract's delivery and
    # risk-transfer boundaries require independently applicable evidence.
    if (
        p.incoterm is Incoterm.EXW
        and covered
        or p.incoterm is Incoterm.FOB
        and "origin" not in covered
        or p.incoterm is Incoterm.CIF
        and not {"origin", "ocean"} <= covered
    ):
        raise ValueError("fixture trade scope risks duplicate supplier freight")
    cargo = s.cargo
    if (
        type(cargo) is not Cargo
        or not _label(cargo.cargo_id)
        or not _count(cargo.count)
        or not _positive(cargo.mass_t)
        or not _dimensions(cargo.dimensions_m)
    ):
        raise ValueError("invalid homogeneous cargo")
    if (
        type(s.legs) is not tuple
        or any(type(x) is not Leg for x in s.legs)
        or tuple(x.stage for x in s.legs) != p.expected_stages
    ):
        raise ValueError("missing, duplicate or reordered transport leg")
    if (
        type(r.rates) is not tuple
        or any(
            type(x) is not TripRate
            or not _label(x.stage)
            or x.currency not in ("USD", "LKR")
            or not _positive(x.amount)
            for x in r.rates
        )
        or len(r.rates) != len(buyer)
        or {x.stage for x in r.rates} != buyer
    ):
        raise ValueError("rate population must price only buyer legs")
    for record, expected in ((s, p.schedule_sha256), (r, p.rates_sha256)):
        raw = fixture_payload(record)
        if (
            hashlib.sha256(raw).hexdigest() != expected
            or inputs.source_bytes.get(expected) != raw
        ):
            raise ValueError("schedule or rate source mismatch")
    if set(inputs.source_bytes) != {p.schedule_sha256, p.rates_sha256}:
        raise ValueError("unexpected logistics source")
    prices = {x.stage: x for x in r.rates}
    quantities = []
    lines = []
    sources = {}
    shares = ((p.owner_id, Decimal(1)),)
    with localcontext() as ctx:
        ctx.prec = 160
        total_mass = cargo.count * cargo.mass_t
        for leg in s.legs:
            if (
                not _label(leg.route_id)
                or not _positive(leg.distance_km)
                or not _positive(leg.payload_t)
                or not _dimensions(leg.envelope_m)
                or not _count(leg.slots)
                or any(
                    a > b
                    for a, b in zip(cargo.dimensions_m, leg.envelope_m, strict=True)
                )
            ):
                raise ValueError("invalid or incompatible declared route envelope")
            capacity = min(
                leg.slots, int(Fraction(leg.payload_t) // Fraction(cargo.mass_t))
            )
            if capacity < 1:
                raise ValueError("indivisible cargo exceeds payload")
            trips = (cargo.count + capacity - 1) // capacity
            q = LegQuantity(
                leg.stage,
                leg.route_id,
                cargo.count,
                total_mass,
                capacity,
                trips,
                total_mass * leg.distance_km,
                Decimal(trips) * leg.distance_km,
                leg.stage in covered,
            )
            quantities.append(q)
            if q.supplier_covered:
                continue
            rate = prices[leg.stage]
            amount = Decimal(trips) * rate.amount
            raw = json.dumps(
                {
                    "method": METHOD,
                    "synthetic_only": True,
                    "plan": asdict(p),
                    "quantity": asdict(q),
                    "rate": asdict(rate),
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
            digest = hashlib.sha256(raw).hexdigest()
            sources[digest] = raw
            component = "logistics_" + leg.stage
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
                    2,
                    CostStatus.SYNTHETIC,
                    Ledger.PHYSICAL_CAPEX,
                    p.asset_id,
                    AssetScope.TURBINE,
                    component,
                    "transport-" + leg.stage,
                    p.event_date.year,
                    p.event_date,
                    (component,),
                    Decimal(trips),
                    QuantityUnit.ITEM,
                    rate.amount,
                    QuantityUnit.ITEM,
                    rate.currency,
                    amount,
                    r.vintage,
                    r.basis_id,
                    EvidenceRef(EvidenceKind.SYNTHETIC, digest, r.vintage, METHOD),
                    p.incoterm,
                    p.named_place,
                    "2020",
                    tuple("supplier_" + x for x in p.supplier_covered),
                    METHOD,
                    METHOD,
                    shares,
                    native,
                )
            )
    expected_coverage = tuple(
        CoverageKey(p.asset_id, p.event_date.year, "logistics_" + stage)
        for stage in p.expected_stages
        if stage in buyer
    )
    return PreparedLogistics(
        AnnCCostRegister(SCHEMA_VERSION, expected_coverage, tuple(lines)),
        sources,
        tuple(quantities),
    )


def execute_logistics(
    request: LogisticsRequest | None = None,
) -> LogisticsReceipt | None:
    """Default off; actual admitted WBS and closed buyer-scope A06 preview."""
    if request is None:
        return None
    if type(request) is not LogisticsRequest:
        raise ValueError("exact logistics request required")
    prepared = prepare_logistics(request.inputs)
    reg = prepared.register
    p, r = request.inputs.plan, request.inputs.rates
    admitted = validate_ann_c_register(
        reg, source_bytes=prepared.source_bytes, approvals=request.approvals
    )
    if admitted.finance_eligible is not False or admitted.held_count != 0:
        raise ValueError("synthetic priced logistics admission required")
    native, capex, opex = preview_synthetic_native_wbs(
        lines=tuple(x.native_wbs for x in admitted.synthetic_native_wbs),
        expected_scope=tuple(
            (p.asset_id, "logistics_" + stage, CostCategory.CAPEX)
            for stage in p.buyer_priced
        ),
        price_basis_id=r.basis_id,
        price_vintage_date=r.vintage.isoformat(),
        fx_lkr_per_usd=r.lkr_per_usd,
        fx_date=r.vintage.isoformat(),
        fx_source=p.rates_sha256,
        mode="synthetic_only",
    )
    sums: dict[str, Fraction] = {}
    claims = []
    for x, line in zip(admitted.synthetic_native_wbs, reg.lines, strict=True):
        w = x.native_wbs
        if (
            x.line_id != line.line_id
            or x.line_sha256 != line_sha256(line)
            or w.amount != line.amount_native
            or w.currency != line.currency
        ):
            raise ValueError("native line identity mismatch")
        sums[w.currency] = sums.get(w.currency, Fraction()) + Fraction(w.amount)
        claims.append(
            ConsumptionClaim(
                admitted.manifest_sha256,
                x.line_id,
                x.line_sha256,
                CONSUMER,
                w.currency,
                w.amount,
            )
        )
    usd = sum(
        (v if c == "USD" else v / Fraction(r.lkr_per_usd) for c, v in sums.items()),
        Fraction(),
    )
    if (
        native.conservation_verified is not True
        or native.line_count != len(claims)
        or len(native.deltas) != len(sums)
        or {d.currency for d in native.deltas} != set(sums)
        or any(
            d.cost_category is not CostCategory.CAPEX
            or Fraction(d.candidate_amount) != sums[d.currency]
            or d.baseline_amount != d.candidate_amount
            or d.delta_amount != 0
            for d in native.deltas
        )
        or not isclose(capex, float(usd), rel_tol=1e-12, abs_tol=0)
        or opex != 0
    ):
        raise ValueError("native logistics reconciliation mismatch")
    coverage = reconcile_ann_c_coverage(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return LogisticsReceipt(prepared, admitted.manifest_sha256, native, coverage, capex)
