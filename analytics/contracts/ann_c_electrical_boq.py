"""Synthetic package 05 collector cable and equipment supply quantities.

Declared routed lengths and equipment populations only. No route validation,
voltage/current sizing, losses, civil works, installation or grid certification.
Consume the existing physical-year and A06 contracts, never effective inputs.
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

METHOD = "synthetic_electrical_supply_quantities.v1"
CONSUMER = "canonical_physical_year_preview"


@dataclass(frozen=True)
class ElectricalSpec:
    """Declared rate-matching specification; rating unit depends on kind."""

    spec_id: str
    kind: str
    voltage_kv: Decimal
    rating: Decimal
    rating_unit: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CableRoute:
    """One exclusive corridor; three single-core conductors per circuit."""

    route_id: str
    corridor_id: str
    spec_id: str
    length_m: Decimal
    circuits: int
    length_multiplier: Decimal


@dataclass(frozen=True)
class EquipmentGroup:
    """Distinct declared equipment IDs, priced individually by specification."""

    group_id: str
    spec_id: str
    equipment_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalSchedule:
    """Pinned collector scope, specifications and equipment schedule."""

    candidate_id: str
    asset_id: str
    layout_id: str
    specs: tuple[ElectricalSpec, ...]
    routes: tuple[CableRoute, ...]
    equipment: tuple[EquipmentGroup, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalRate:
    """Exact specification, denomination and native supply rate."""

    spec: ElectricalSpec
    unit: QuantityUnit
    currency: str
    rate: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalRates:
    """Pinned supply prices and declared reporting FX."""

    entries: tuple[ElectricalRate, ...]
    vintage: date
    basis_id: str
    lkr_per_usd: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalPlan:
    """Independent scope, source hashes, and single owner allocation."""

    candidate_id: str
    asset_id: str
    owner_id: str
    layout_id: str
    schedule_sha256: str
    rates_sha256: str
    expected_components: tuple[str, ...]
    expected_corridors: tuple[str, ...]
    expected_equipment_ids: tuple[str, ...]
    event_date: date

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalInputs:
    """Separate declared plan and source bytes."""

    plan: ElectricalPlan
    schedule: ElectricalSchedule
    rates: ElectricalRates
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedElectrical:
    """Quantity register and composite synthetic source evidence."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    quantities: tuple[tuple[str, QuantityUnit, Decimal], ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalRequest:
    """Separate synthetic approvals and A06 coverage assignments."""

    inputs: ElectricalInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ElectricalReceipt:
    """Actual consumer receipts, explicitly non-effective."""

    prepared: PreparedElectrical
    physical: AnnCPhysicalYearPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: ElectricalSchedule | ElectricalRates) -> bytes:
    """Serialize exact source content with explicit fixture classification."""
    if type(record) not in (ElectricalSchedule, ElectricalRates):
        raise ValueError("exact electrical source required")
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
    p = x.as_tuple()
    return isinstance(p.exponent, int) and abs(p.exponent) <= 12 and len(p.digits) <= 18


def _ids(values: object) -> bool:
    return (
        type(values) is tuple
        and 0 < len(values) <= 10000
        and all(_label(x) for x in values)
        and len(set(values)) == len(values)
    )


def _spec(s: ElectricalSpec) -> bool:
    return (
        type(s) is ElectricalSpec
        and _label(s.spec_id)
        and s.kind in ("single_core_cable", "transformer", "bay")
        and _positive(s.voltage_kv)
        and _positive(s.rating)
        and s.rating_unit
        == {"single_core_cable": "mm2", "transformer": "MVA", "bay": "A"}[s.kind]
    )


def prepare_electrical(inputs: ElectricalInputs) -> PreparedElectrical:
    """Derive supply-only metres and item quantities from closed schedules."""
    if type(inputs) is not ElectricalInputs:
        raise ValueError("exact electrical inputs required")
    p, g, r = inputs.plan, inputs.schedule, inputs.rates
    if (
        type(p) is not ElectricalPlan
        or type(g) is not ElectricalSchedule
        or type(r) is not ElectricalRates
        or not all(
            _label(x)
            for x in (p.candidate_id, p.asset_id, p.owner_id, p.layout_id, r.basis_id)
        )
        or (g.candidate_id, g.asset_id, g.layout_id)
        != (p.candidate_id, p.asset_id, p.layout_id)
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or not _positive(r.lkr_per_usd)
        or not all(
            _ids(x)
            for x in (
                p.expected_components,
                p.expected_corridors,
                p.expected_equipment_ids,
            )
        )
        or type(g.specs) is not tuple
        or not g.specs
        or len(g.specs) > 1000
        or not all(_spec(s) for s in g.specs)
    ):
        raise ValueError("invalid electrical scope or specification")
    specs = {s.spec_id: s for s in g.specs}
    if len(specs) != len(g.specs):
        raise ValueError("duplicate electrical specification")
    if (
        type(g.routes) is not tuple
        or not g.routes
        or len(g.routes) > 1000
        or any(
            type(x) is not CableRoute
            or not _label(x.route_id)
            or not _label(x.corridor_id)
            or not _label(x.spec_id)
            or x.spec_id not in specs
            or specs[x.spec_id].kind != "single_core_cable"
            or not _positive(x.length_m)
            or type(x.circuits) is not int
            or not 1 <= x.circuits <= 1000
            or not _positive(x.length_multiplier)
            or x.length_multiplier < 1
            for x in g.routes
        )
    ):
        raise ValueError("invalid single-core cable route schedule")
    corridors = tuple(x.corridor_id for x in g.routes)
    if not _ids(corridors) or set(corridors) != set(p.expected_corridors):
        raise ValueError("exclusive corridor scope mismatch")
    if (
        type(g.equipment) is not tuple
        or not g.equipment
        or len(g.equipment) > 1000
        or any(
            type(x) is not EquipmentGroup
            or not _label(x.group_id)
            or not _label(x.spec_id)
            or x.spec_id not in specs
            or specs[x.spec_id].kind not in ("transformer", "bay")
            or not _ids(x.equipment_ids)
            for x in g.equipment
        )
    ):
        raise ValueError("invalid equipment population")
    equipment_ids = tuple(i for x in g.equipment for i in x.equipment_ids)
    components = tuple(x.route_id for x in g.routes) + tuple(
        x.group_id for x in g.equipment
    )
    if (
        not _ids(equipment_ids)
        or set(equipment_ids) != set(p.expected_equipment_ids)
        or not _ids(components)
        or set(components) != set(p.expected_components)
    ):
        raise ValueError("electrical component or equipment scope mismatch")
    used = {x.spec_id for x in g.routes} | {x.spec_id for x in g.equipment}
    if used != set(specs) or {specs[s].kind for s in used} != {
        "single_core_cable",
        "transformer",
        "bay",
    }:
        raise ValueError(
            "closed cable, transformer and bay specification population required"
        )
    if (
        type(r.entries) is not tuple
        or len(r.entries) != len(specs)
        or any(
            type(x) is not ElectricalRate
            or not _spec(x.spec)
            or specs.get(x.spec.spec_id) != x.spec
            or x.unit
            is not (
                QuantityUnit.M
                if x.spec.kind == "single_core_cable"
                else QuantityUnit.ITEM
            )
            or x.currency not in ("USD", "LKR")
            or not _positive(x.rate)
            for x in r.entries
        )
        or {x.spec.spec_id for x in r.entries} != used
    ):
        raise ValueError("exact specification-matched electrical rates required")
    for record, digest in ((g, p.schedule_sha256), (r, p.rates_sha256)):
        raw = fixture_payload(record)
        if (
            hashlib.sha256(raw).hexdigest() != digest
            or inputs.source_bytes.get(digest) != raw
        ):
            raise ValueError("electrical source identity mismatch")
    if set(inputs.source_bytes) != {p.schedule_sha256, p.rates_sha256}:
        raise ValueError("unexpected electrical source")
    prices = {x.spec.spec_id: x for x in r.entries}
    shares = ((p.owner_id, Decimal(1)),)
    lines = []
    sources = {}
    with localcontext() as ctx:
        ctx.prec = 160
        items = [
            (
                x.route_id,
                x.spec_id,
                QuantityUnit.M,
                x.length_m * Decimal(x.circuits) * Decimal(3) * x.length_multiplier,
            )
            for x in g.routes
        ]
        items.extend(
            (x.group_id, x.spec_id, QuantityUnit.ITEM, Decimal(len(x.equipment_ids)))
            for x in g.equipment
        )
        quantities = tuple((c, u, q) for c, _, u, q in items)
        for component, spec_id, unit, qty in items:
            price = prices[spec_id]
            amount = qty * price.rate
            raw = json.dumps(
                {
                    "method": METHOD,
                    "synthetic_only": True,
                    "plan": asdict(p),
                    "component": component,
                    "quantity": str(qty),
                    "unit": unit.value,
                    "rate": asdict(price),
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
            digest = hashlib.sha256(raw).hexdigest()
            sources[digest] = raw
            native = NativeWbsLine(
                p.asset_id,
                AssetScope.SHARED_INFRASTRUCTURE,
                component,
                CostCategory.CAPEX,
                price.currency,
                r.vintage.isoformat(),
                r.basis_id,
                amount,
                digest,
                shares,
            )
            lines.append(
                AnnCCostLine(
                    component,
                    5,
                    CostStatus.SYNTHETIC,
                    Ledger.PHYSICAL_CAPEX,
                    p.asset_id,
                    AssetScope.SHARED_INFRASTRUCTURE,
                    component,
                    "electrical-" + component,
                    p.event_date.year,
                    p.event_date,
                    (component,),
                    qty,
                    unit,
                    price.rate,
                    unit,
                    price.currency,
                    amount,
                    r.vintage,
                    r.basis_id,
                    EvidenceRef(EvidenceKind.SYNTHETIC, digest, r.vintage, METHOD),
                    Incoterm.NOT_APPLICABLE,
                    None,
                    None,
                    (
                        "electrical_sizing",
                        "route_verification",
                        "civil_works",
                        "installation",
                        "commissioning",
                        "external_transmission",
                        "freight",
                        "tax",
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
    return PreparedElectrical(
        AnnCCostRegister(SCHEMA_VERSION, expected, tuple(lines)), sources, quantities
    )


def execute_electrical(
    request: ElectricalRequest | None = None,
) -> ElectricalReceipt | None:
    """Default off; invoke landed physical-year producer and exact A06."""
    if request is None:
        return None
    if type(request) is not ElectricalRequest:
        raise ValueError("exact electrical request required")
    prepared = prepare_electrical(request.inputs)
    reg = prepared.register
    p, r = request.inputs.plan, request.inputs.rates
    physical = preview_ann_c_physical_year(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        event_year=p.event_date.year,
        expected_scope=tuple(
            (p.asset_id, x, CostCategory.CAPEX) for x in p.expected_components
        ),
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
        or len(physical.projections) != len(reg.lines)
        or {x.line_id for x in physical.projections} != {x.line_id for x in reg.lines}
        or physical.price_basis_id != r.basis_id
        or physical.price_vintage_date != r.vintage.isoformat()
        or physical.fx_lkr_per_usd != r.lkr_per_usd
        or physical.fx_source != p.rates_sha256
        or physical.fx_date != r.vintage.isoformat()
    ):
        raise ValueError("electrical physical producer scope mismatch")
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
            raise ValueError("electrical physical projection identity mismatch")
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
        raise ValueError("electrical native cost conservation mismatch")
    coverage = reconcile_ann_c_coverage(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return ElectricalReceipt(prepared, physical, coverage)
