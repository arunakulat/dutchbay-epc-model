"""Bounded synthetic package 03 geometry and material quantity production.

Rectangular gross quantities only: not a structural, geotechnical or road design.
The canonical physical-year preview and A06 remain the cost consumers.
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

METHOD = "synthetic_rectangular_civil_quantities.v1"
CONSUMER = "canonical_physical_year_preview"
UNITS = (
    ("foundation_concrete", QuantityUnit.M3),
    ("foundation_excavation", QuantityUnit.M3),
    ("foundation_reinforcement", QuantityUnit.T),
    ("local_road_aggregate", QuantityUnit.M3),
    ("crane_pad_aggregate", QuantityUnit.M3),
)


@dataclass(frozen=True)
class BarGroup:
    """Declared installed bar count, length and linear mass; no design inference."""

    group_id: str
    count: int
    length_m: Decimal
    kg_per_m: Decimal


@dataclass(frozen=True)
class CivilGeometry:
    """One turbine's declared exclusive foundation, road and pad prisms."""

    candidate_id: str
    asset_id: str
    layout_id: str
    foundation_m: tuple[Decimal, Decimal, Decimal]
    excavation_m: tuple[Decimal, Decimal, Decimal]
    road_layer_m: tuple[Decimal, Decimal, Decimal]
    pad_layer_m: tuple[Decimal, Decimal, Decimal]
    reinforcement: tuple[BarGroup, ...]


@dataclass(frozen=True)
class CivilRate:
    """Native cost per declared engineering unit."""

    component_id: str
    unit: QuantityUnit
    currency: str
    rate: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CivilRates:
    """Pinned native rates and common price vintage conversion."""

    entries: tuple[CivilRate, ...]
    vintage: date
    basis_id: str
    lkr_per_usd: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CivilPlan:
    """Independently declared closed geometry and pricing scope."""

    candidate_id: str
    asset_id: str
    owner_id: str
    layout_id: str
    geometry_sha256: str
    rates_sha256: str
    bar_group_ids: tuple[str, ...]
    expected_components: tuple[str, ...]
    event_date: date

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CivilInputs:
    """Separate declared sources and plan."""

    plan: CivilPlan
    geometry: CivilGeometry
    rates: CivilRates
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedCivil:
    """Exact quantity-derived cost register and composite source bytes."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    quantities: tuple[tuple[str, QuantityUnit, Decimal], ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CivilRequest:
    """Separate fixture approvals and A06 assignments."""

    inputs: CivilInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CivilReceipt:
    """Actual canonical producer and coverage result, without effective admission."""

    prepared: PreparedCivil
    physical: AnnCPhysicalYearPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: CivilGeometry | CivilRates) -> bytes:
    """Serialize exact fixture source content."""
    if type(record) not in (CivilGeometry, CivilRates):
        raise ValueError("exact civil source required")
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


def _prism(x: object) -> bool:
    return type(x) is tuple and len(x) == 3 and all(_positive(v) for v in x)


def _volume(x: tuple[Decimal, Decimal, Decimal]) -> Decimal:
    return x[0] * x[1] * x[2]


def prepare_civil(inputs: CivilInputs) -> PreparedCivil:
    """Calculate gross prism volumes and declared reinforcement mass."""
    if type(inputs) is not CivilInputs:
        raise ValueError("exact civil inputs required")
    p, g, r = inputs.plan, inputs.geometry, inputs.rates
    units = dict(UNITS)
    if (
        type(p) is not CivilPlan
        or type(g) is not CivilGeometry
        or type(r) is not CivilRates
        or not all(
            _label(x)
            for x in (p.candidate_id, p.asset_id, p.owner_id, p.layout_id, r.basis_id)
        )
        or (g.candidate_id, g.asset_id, g.layout_id)
        != (p.candidate_id, p.asset_id, p.layout_id)
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or not _positive(r.lkr_per_usd)
        or type(p.expected_components) is not tuple
        or p.expected_components != tuple(units)
        or not all(
            _prism(x)
            for x in (g.foundation_m, g.excavation_m, g.road_layer_m, g.pad_layer_m)
        )
        or any(a > b for a, b in zip(g.foundation_m, g.excavation_m, strict=True))
    ):
        raise ValueError("invalid civil identity, scope or gross geometry")
    if (
        type(g.reinforcement) is not tuple
        or not g.reinforcement
        or len(g.reinforcement) > 1000
        or any(
            type(b) is not BarGroup
            or not _label(b.group_id)
            or type(b.count) is not int
            or not 1 <= b.count <= 1000000
            or not _positive(b.length_m)
            or not _positive(b.kg_per_m)
            for b in g.reinforcement
        )
        or type(p.bar_group_ids) is not tuple
        or not p.bar_group_ids
        or any(not _label(x) for x in p.bar_group_ids)
        or len(set(p.bar_group_ids)) != len(p.bar_group_ids)
    ):
        raise ValueError("invalid declared reinforcement schedule")
    ids = tuple(b.group_id for b in g.reinforcement)
    if len(set(ids)) != len(ids) or set(ids) != set(p.bar_group_ids):
        raise ValueError("reinforcement scope mismatch")
    if (
        type(r.entries) is not tuple
        or len(r.entries) != len(units)
        or any(
            type(x) is not CivilRate
            or not _label(x.component_id)
            or x.component_id not in units
            or x.unit is not units[x.component_id]
            or x.currency not in ("USD", "LKR")
            or not _positive(x.rate)
            for x in r.entries
        )
        or {x.component_id for x in r.entries} != set(units)
    ):
        raise ValueError("exact civil rate population and units required")
    for record, expected_hash in ((g, p.geometry_sha256), (r, p.rates_sha256)):
        raw = fixture_payload(record)
        if (
            hashlib.sha256(raw).hexdigest() != expected_hash
            or inputs.source_bytes.get(expected_hash) != raw
        ):
            raise ValueError("civil source identity mismatch")
    if set(inputs.source_bytes) != {p.geometry_sha256, p.rates_sha256}:
        raise ValueError("unexpected civil source")
    prices = {x.component_id: x for x in r.entries}
    shares = ((p.owner_id, Decimal(1)),)
    lines = []
    sources = {}
    with localcontext() as ctx:
        ctx.prec = 160
        tonnes = sum(
            (Decimal(b.count) * b.length_m * b.kg_per_m for b in g.reinforcement),
            Decimal(0),
        ) / Decimal(1000)
        amounts = (
            _volume(g.foundation_m),
            _volume(g.excavation_m),
            tonnes,
            _volume(g.road_layer_m),
            _volume(g.pad_layer_m),
        )
        quantities = tuple(
            (component, unit, qty)
            for (component, unit), qty in zip(UNITS, amounts, strict=True)
        )
        for component, unit, qty in quantities:
            price = prices[component]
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
                AssetScope.TURBINE,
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
                    3,
                    CostStatus.SYNTHETIC,
                    Ledger.PHYSICAL_CAPEX,
                    p.asset_id,
                    AssetScope.TURBINE,
                    component,
                    "civil-" + component,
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
                        "structural_design",
                        "geotechnical_design",
                        "backfill",
                        "drainage",
                        "waste_and_bulking",
                        "shared_roads",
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
    return PreparedCivil(
        AnnCCostRegister(SCHEMA_VERSION, expected, tuple(lines)), sources, quantities
    )


def execute_civil(request: CivilRequest | None = None) -> CivilReceipt | None:
    """Default off; invoke landed physical-year producer and exact A06."""
    if request is None:
        return None
    if type(request) is not CivilRequest:
        raise ValueError("exact civil request required")
    prepared = prepare_civil(request.inputs)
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
        raise ValueError("civil physical producer scope mismatch")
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
            raise ValueError("civil physical projection identity mismatch")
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
        raise ValueError("civil native cost conservation mismatch")
    coverage = reconcile_ann_c_coverage(
        reg,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return CivilReceipt(prepared, physical, coverage)
