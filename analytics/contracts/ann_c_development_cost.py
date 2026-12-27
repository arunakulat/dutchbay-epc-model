"""Synthetic package 10 cost ingress; no effective capitalization decision."""

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction
from hashlib import sha256
from math import isclose
from typing import Mapping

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

METHOD = "synthetic_development_cost.v1"
CONSUMER = "canonical_physical_year_preview"
EXCLUSIONS = (
    "statutory_tax",
    "financing_idc",
    "service_ltsa",
    "freight",
    "contingency_escalation",
    "shared_allocation",
    "accounting_admission",
)


class DevelopmentKind(str, Enum):
    """Declared synthetic scope, not a legal or accounting determination."""

    DEVELOPMENT_CAPITAL = "development_capital"
    LAND_ACQUISITION = "land_acquisition"
    LAND_LEASE = "land_lease"
    CONSTRUCTION_INSURANCE = "construction_insurance"
    OPERATING_INSURANCE = "operating_insurance"
    ESG_CAPITAL = "esg_capital"
    ESG_OPERATING = "esg_operating"


_CAPITAL = frozenset(
    {
        DevelopmentKind.DEVELOPMENT_CAPITAL,
        DevelopmentKind.LAND_ACQUISITION,
        DevelopmentKind.CONSTRUCTION_INSURANCE,
        DevelopmentKind.ESG_CAPITAL,
    }
)
_FIXED = frozenset({QuantityUnit.ITEM, QuantityUnit.LOT})
_UNITS = {
    DevelopmentKind.DEVELOPMENT_CAPITAL: _FIXED | {QuantityUnit.HOUR, QuantityUnit.DAY},
    DevelopmentKind.LAND_ACQUISITION: _FIXED | {QuantityUnit.M2},
    DevelopmentKind.LAND_LEASE: _FIXED | {QuantityUnit.M2, QuantityUnit.YEAR},
    DevelopmentKind.CONSTRUCTION_INSURANCE: _FIXED,
    DevelopmentKind.OPERATING_INSURANCE: _FIXED | {QuantityUnit.YEAR},
    DevelopmentKind.ESG_CAPITAL: _FIXED | {QuantityUnit.HOUR, QuantityUnit.DAY},
    DevelopmentKind.ESG_OPERATING: _FIXED
    | {QuantityUnit.HOUR, QuantityUnit.DAY, QuantityUnit.YEAR},
}


@dataclass(frozen=True)
class DevelopmentScope:
    """Independently declared line, cost class and exclusive coverage atoms."""

    line_id: str
    kind: DevelopmentKind
    coverage_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentCost:
    """One synthetic quantity and native unit rate."""

    scope: DevelopmentScope
    quantity: Decimal
    unit: QuantityUnit
    rate: Decimal
    currency: str


@dataclass(frozen=True)
class DevelopmentSchedule:
    """One asset and one cost year on a common explicit price basis."""

    asset_id: str
    owner: str
    event_date: date
    vintage: date
    price_basis_id: str
    fx_lkr_per_usd: Decimal
    entries: tuple[DevelopmentCost, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentPlan:
    """Independent scope and ownership bound to exact schedule bytes."""

    asset_id: str
    owner: str
    schedule_sha256: str
    expected_scope: tuple[DevelopmentScope, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentInputs:
    """Typed schedule and exact authored fixture bytes."""

    plan: DevelopmentPlan
    schedule: DevelopmentSchedule
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentPrepared:
    """A01 input and the source that binds plan to schedule."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    source_sha256: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentRequest:
    """Explicit synthetic admission and separately assigned A06 coverage."""

    inputs: DevelopmentInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class DevelopmentReceipt:
    """Actual physical-year output and reconciled native consumption."""

    prepared: DevelopmentPrepared
    physical: AnnCPhysicalYearPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: DevelopmentSchedule | DevelopmentPlan) -> bytes:
    """Encode exact typed fixture content without a float conversion."""
    if type(record) not in (DevelopmentSchedule, DevelopmentPlan):
        raise ValueError("exact development fixture required")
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


def _scope_index(scopes: tuple[DevelopmentScope, ...]) -> dict[str, DevelopmentScope]:
    if type(scopes) is not tuple or not 0 < len(scopes) <= 10000:
        raise ValueError("nonempty closed development scope required")
    result: dict[str, DevelopmentScope] = {}
    atoms: set[str] = set()
    for scope in scopes:
        if (
            type(scope) is not DevelopmentScope
            or not _label(scope.line_id)
            or scope.line_id in result
            or type(scope.kind) is not DevelopmentKind
            or type(scope.coverage_ids) is not tuple
            or not 0 < len(scope.coverage_ids) <= 10000
            or not all(_label(atom) for atom in scope.coverage_ids)
            or len(set(scope.coverage_ids)) != len(scope.coverage_ids)
            or atoms.intersection(scope.coverage_ids)
        ):
            raise ValueError("duplicate or invalid development scope")
        result[scope.line_id] = scope
        atoms.update(scope.coverage_ids)
    return result


def _category(kind: DevelopmentKind) -> CostCategory:
    return CostCategory.CAPEX if kind in _CAPITAL else CostCategory.OPEX_ANNUAL


def prepare_development_cost(inputs: DevelopmentInputs) -> DevelopmentPrepared:
    """Compose exact native A01 lines, with no implicit rate or classification."""
    if type(inputs) is not DevelopmentInputs:
        raise ValueError("exact development inputs required")
    p, s = inputs.plan, inputs.schedule
    if (
        type(p) is not DevelopmentPlan
        or type(s) is not DevelopmentSchedule
        or not _label(p.asset_id)
        or p.asset_id != s.asset_id
        or not _label(p.owner)
        or p.owner != s.owner
        or type(s.event_date) is not date
        or type(s.vintage) is not date
        or s.vintage > s.event_date
        or not _label(s.price_basis_id)
        or not _positive(s.fx_lkr_per_usd)
        or type(s.entries) is not tuple
        or not 0 < len(s.entries) <= 10000
        or any(type(e) is not DevelopmentCost for e in s.entries)
    ):
        raise ValueError("invalid development schedule or ownership")
    expected = _scope_index(p.expected_scope)
    actual = _scope_index(tuple(e.scope for e in s.entries))
    if actual != expected:
        raise ValueError("independent development scope mismatch")
    raw = fixture_payload(s)
    if (
        sha256(raw).hexdigest() != p.schedule_sha256
        or set(inputs.source_bytes) != {p.schedule_sha256}
        or inputs.source_bytes[p.schedule_sha256] != raw
    ):
        raise ValueError("development source bytes mismatch")
    source = fixture_payload(p)
    digest = sha256(source).hexdigest()
    shares = ((p.owner, Decimal(1)),)
    lines: list[AnnCCostLine] = []
    for e in s.entries:
        k = e.scope
        if (
            type(e.unit) is not QuantityUnit
            or e.unit not in _UNITS[k.kind]
            or not _positive(e.quantity)
            or not _positive(e.rate)
            or e.currency not in ("USD", "LKR")
            or (e.unit is QuantityUnit.YEAR and e.quantity != 1)
        ):
            raise ValueError("invalid development quantity, rate or unit")
        with localcontext() as ctx:
            ctx.prec = 80
            amount = e.quantity * e.rate
        if (Fraction(amount) * 100).denominator != 1:
            raise ValueError("development native cost must be exact cents")
        category = _category(k.kind)
        ledger = (
            Ledger.PHYSICAL_CAPEX
            if category is CostCategory.CAPEX
            else Ledger.PHYSICAL_OPEX
        )
        native = NativeWbsLine(
            p.asset_id,
            AssetScope.TURBINE_GROUP,
            k.line_id,
            category,
            e.currency,
            s.vintage.isoformat(),
            s.price_basis_id,
            amount,
            digest,
            shares,
            None,
        )
        lines.append(
            AnnCCostLine(
                line_id=k.line_id,
                package=10,
                status=CostStatus.SYNTHETIC,
                ledger=ledger,
                physical_asset_id=p.asset_id,
                asset_scope=AssetScope.TURBINE_GROUP,
                component_id=k.line_id,
                event_id=f"development-{k.line_id}",
                event_year=s.event_date.year,
                event_date=s.event_date,
                coverage_ids=k.coverage_ids,
                quantity=e.quantity,
                quantity_unit=e.unit,
                native_rate=e.rate,
                rate_unit=e.unit,
                currency=e.currency,
                amount_native=amount,
                price_vintage_date=s.vintage,
                price_basis_id=s.price_basis_id,
                evidence=EvidenceRef(
                    EvidenceKind.SYNTHETIC, digest, s.vintage, k.kind.value
                ),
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
    coverage = tuple(
        CoverageKey(p.asset_id, s.event_date.year, atom)
        for scope in p.expected_scope
        for atom in scope.coverage_ids
    )
    return DevelopmentPrepared(
        AnnCCostRegister(SCHEMA_VERSION, coverage, tuple(lines)),
        {digest: source},
        digest,
    )


def execute_development_cost(
    request: DevelopmentRequest | None = None,
    *,
    mode: str = SYNTHETIC_ONLY,
) -> DevelopmentReceipt | None:
    """Default off; invoke canonical physical-year and A06, verify exact parity."""
    if request is None:
        return None
    if type(request) is not DevelopmentRequest or mode != SYNTHETIC_ONLY:
        raise ValueError("synthetic-only development request required")
    prepared = prepare_development_cost(request.inputs)
    p, s = request.inputs.plan, request.inputs.schedule
    lines = {line.line_id: line for line in prepared.register.lines}
    expected = tuple(
        (p.asset_id, k.line_id, _category(k.kind)) for k in p.expected_scope
    )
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
        raise ValueError("development physical receipt scope mismatch")
    claims: list[ConsumptionClaim] = []
    sums: dict[tuple[CostCategory, str], Fraction] = {}
    for proj in physical.projections:
        line = lines[proj.line_id]
        w = proj.native_wbs
        if (
            proj.line_sha256 != line_sha256(line)
            or w != line.native_wbs
            or proj.event_id != line.event_id
            or proj.event_date != line.event_date
            or proj.event_year != line.event_year
        ):
            raise ValueError("development physical receipt identity mismatch")
        bucket = (w.cost_category, w.currency)
        sums[bucket] = sums.get(bucket, Fraction()) + Fraction(w.amount)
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
    native = physical.native
    if (
        native.conservation_verified is not True
        or native.line_count != len(lines)
        or len(native.deltas) != len(sums)
        or {(d.cost_category, d.currency) for d in native.deltas} != set(sums)
        or any(
            Fraction(d.candidate_amount) != sums[(d.cost_category, d.currency)]
            or d.baseline_amount != d.candidate_amount
            or d.delta_amount != 0
            for d in native.deltas
        )
    ):
        raise ValueError("development native cost conservation mismatch")
    for category, projected in (
        (CostCategory.CAPEX, physical.pre_levy_capex_usd),
        (CostCategory.OPEX_ANNUAL, physical.annual_opex_usd),
    ):
        total = sum(
            (
                v if currency == "USD" else v / Fraction(s.fx_lkr_per_usd)
                for (cat, currency), v in sums.items()
                if cat is category
            ),
            Fraction(),
        )
        if not isclose(projected, float(total), rel_tol=1e-12, abs_tol=0):
            raise ValueError("development USD cost conservation mismatch")
    coverage = reconcile_ann_c_coverage(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return DevelopmentReceipt(prepared, physical, coverage)
