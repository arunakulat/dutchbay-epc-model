"""Synthetic package 07 lifecycle bridge to canonical BESS leaf producers.

Declared USD cell events, one per operating year, with explicit restoration
and annual FX. No electrochemical design, physical warranty or actual finance.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from math import isfinite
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
from wind_resource.hub_height_engineering import AssetScope

METHOD = "synthetic_bess_lifecycle.v1"
CONSUMER = "canonical_shared_bess_allocation"


@dataclass(frozen=True)
class LifecycleEvent:
    """Explicit cell event, not an inferred engineering replacement need."""

    event_id: str
    kind: str
    operating_year: int
    event_date: date
    quantity_mwh: Decimal
    usd_per_mwh: Decimal
    restore_to_soh: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LifecycleSchedule:
    """Pinned nameplate, geometric fade, floor and dated event population."""

    asset_id: str
    first_operating_year: int
    life_years: int
    nameplate_mwh: Decimal
    annual_fade: Decimal
    floor_soh: Decimal
    events: tuple[LifecycleEvent, ...]
    annual_fx_lkr_per_usd: tuple[Decimal, ...]
    vintage: date
    price_basis_id: str
    fx_basis_id: str


@dataclass(frozen=True)
class LifecyclePlan:
    """Separately declared scope and exact fixture source identity."""

    asset_id: str
    schedule_sha256: str
    expected_event_ids: tuple[str, ...]
    owners: tuple[str, str]
    owner_a_bps: int


@dataclass(frozen=True)
class LifecycleInputs:
    """Typed declarations and pinned source payload."""

    plan: LifecyclePlan
    schedule: LifecycleSchedule
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LifecyclePrepared:
    """Dated lifecycle ledger and combined source binding."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    source_sha256: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LifecycleRequest:
    """Separate exact-subject approvals and coverage plan."""

    inputs: LifecycleInputs
    approvals: Mapping[str, SyntheticApproval]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LifecycleYear:
    """Canonical annual SoH and cash projection, distinct from native input."""

    operating_year: int
    calendar_year: int
    soh: float
    native_usd: Decimal
    fx_lkr_per_usd: Decimal
    canonical_lkr: float

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class LifecycleReceipt:
    """Non-effective lifecycle, allocation and closed consumption receipts."""

    prepared: LifecyclePrepared
    years: tuple[LifecycleYear, ...]
    allocation: AnnCBessAllocationPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: LifecycleSchedule | LifecyclePlan) -> bytes:
    """Encode exact fixture identity, without float conversion."""
    if type(record) not in (LifecycleSchedule, LifecyclePlan):
        raise ValueError("exact lifecycle fixture source required")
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


def _decimal(v: object, *, positive: bool = True) -> bool:
    if type(v) is not Decimal or not v.is_finite() or v < 0 or (positive and v == 0):
        return False
    p = v.as_tuple()
    return isinstance(p.exponent, int) and abs(p.exponent) <= 12 and len(p.digits) <= 18


def _ids(v: object) -> bool:
    return (
        type(v) is tuple
        and bool(v)
        and all(_label(x) for x in v)
        and len(set(v)) == len(v)
    )


def prepare_lifecycle(inputs: LifecycleInputs) -> LifecyclePrepared:
    """Prepare exclusive dated USD lifecycle events, not initial CAPEX."""
    if type(inputs) is not LifecycleInputs:
        raise ValueError("exact lifecycle inputs required")
    p, s = inputs.plan, inputs.schedule
    if (
        type(p) is not LifecyclePlan
        or type(s) is not LifecycleSchedule
        or not _label(p.asset_id)
        or p.asset_id != s.asset_id
        or not _ids(p.expected_event_ids)
        or not _ids(p.owners)
        or len(p.owners) != 2
        or type(p.owner_a_bps) is not int
        or not 0 < p.owner_a_bps < 10000
        or type(s.life_years) is not int
        or not 1 <= s.life_years <= 100
        or type(s.first_operating_year) is not int
        or not 1 <= s.first_operating_year <= 10000 - s.life_years
        or not _decimal(s.nameplate_mwh)
        or not _decimal(s.annual_fade, positive=False)
        or s.annual_fade >= 1
        or not _decimal(s.floor_soh)
        or s.floor_soh > 1
        or type(s.vintage) is not date
        or not _label(s.price_basis_id)
        or not _label(s.fx_basis_id)
        or type(s.events) is not tuple
        or not s.events
        or type(s.annual_fx_lkr_per_usd) is not tuple
        or len(s.annual_fx_lkr_per_usd) != s.life_years
        or not all(_decimal(x) for x in s.annual_fx_lkr_per_usd)
    ):
        raise ValueError("invalid lifecycle horizon, source, ownership or rating")
    raw = fixture_payload(s)
    if (
        sha256(raw).hexdigest() != p.schedule_sha256
        or set(inputs.source_bytes) != {p.schedule_sha256}
        or inputs.source_bytes[p.schedule_sha256] != raw
    ):
        raise ValueError("lifecycle source population or bytes mismatch")
    seen_ids: set[str] = set()
    seen_years: set[int] = set()
    source = fixture_payload(p)
    digest = sha256(source).hexdigest()
    shares = (
        (p.owners[0], Decimal(f"0.{p.owner_a_bps:04d}")),
        (p.owners[1], Decimal(f"0.{10000 - p.owner_a_bps:04d}")),
    )
    lines: list[AnnCCostLine] = []
    for e in s.events:
        if (
            type(e) is not LifecycleEvent
            or not _label(e.event_id)
            or e.event_id in seen_ids
            or e.kind not in ("augmentation", "replacement")
            or type(e.operating_year) is not int
            or not 2 <= e.operating_year <= s.life_years
            or e.operating_year in seen_years
            or type(e.event_date) is not date
            or e.event_date.year != s.first_operating_year + e.operating_year - 1
            or e.event_date < s.vintage
            or not _decimal(e.quantity_mwh)
            or e.quantity_mwh > s.nameplate_mwh
            or not _decimal(e.usd_per_mwh)
            or not _decimal(e.restore_to_soh)
            or not s.floor_soh <= e.restore_to_soh <= 1
            or (
                e.kind == "replacement"
                and (e.quantity_mwh != s.nameplate_mwh or e.restore_to_soh != 1)
            )
            or (e.kind == "augmentation" and e.quantity_mwh >= s.nameplate_mwh)
        ):
            raise ValueError("invalid or duplicate dated lifecycle event")
        seen_ids.add(e.event_id)
        seen_years.add(e.operating_year)
        with localcontext() as ctx:
            ctx.prec = 80
            amount = e.quantity_mwh * e.usd_per_mwh
        if (Fraction(amount) * 100).denominator != 1:
            raise ValueError("lifecycle USD cost must be exact cents")
        lines.append(
            AnnCCostLine(
                line_id=e.event_id,
                package=7,
                status=CostStatus.SYNTHETIC,
                ledger=Ledger.LIFECYCLE_CAPEX,
                physical_asset_id=p.asset_id,
                asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
                component_id=e.kind,
                event_id=e.event_id,
                event_year=e.event_date.year,
                event_date=e.event_date,
                coverage_ids=(f"bess07-{e.event_id}",),
                quantity=e.quantity_mwh,
                quantity_unit=QuantityUnit.MWH,
                native_rate=e.usd_per_mwh,
                rate_unit=QuantityUnit.MWH,
                currency="USD",
                amount_native=amount,
                price_vintage_date=s.vintage,
                price_basis_id=s.price_basis_id,
                evidence=EvidenceRef(
                    EvidenceKind.SYNTHETIC, digest, s.vintage, e.event_id
                ),
                incoterm=Incoterm.NOT_APPLICABLE,
                incoterm_named_place=None,
                incoterm_edition=None,
                exclusions=(
                    "initial_capex",
                    "warranty",
                    "opex",
                    "grid",
                    "statutory_financing",
                ),
                adjustment_basis_id="synthetic_unadjusted",
                uncertainty_basis_id="synthetic_fixed",
                owner_allocations=shares,
            )
        )
    if seen_ids != set(p.expected_event_ids):
        raise ValueError("lifecycle event scope mismatch")
    keys = tuple(
        CoverageKey(p.asset_id, line.event_year, f"bess07-{line.line_id}")
        for line in lines
    )
    return LifecyclePrepared(
        AnnCCostRegister(SCHEMA_VERSION, keys, tuple(lines)),
        {digest: source},
        digest,
    )


def execute_lifecycle(
    request: LifecycleRequest | None = None,
    *,
    mode: str = SYNTHETIC_ONLY,
) -> LifecycleReceipt | None:
    """Call actual canonical lifecycle and allocation consumers on synthetic events."""
    if request is None:
        return None
    if type(request) is not LifecycleRequest or mode != SYNTHETIC_ONLY:
        raise ValueError("synthetic-only typed lifecycle request required")
    # Pure canonical leaf functions; no finance-engine or pipeline invocation.
    from finance.bess_revenue import (
        bess_augmentation_capex_lkr_for_year,
        mdsc_soh_for_year,
    )

    prepared = prepare_lifecycle(request.inputs)
    s, p = request.inputs.schedule, request.inputs.plan
    lines = {line.line_id: line for line in prepared.register.lines}
    allocation = preview_ann_c_bess_allocation(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=request.approvals,
        asset_identity=p.asset_id,
        owners=p.owners,
        expected_line_ids=p.expected_event_ids,
        mode=mode,
    )
    if (
        allocation.finance_eligible is not False
        or allocation.asset_identity != p.asset_id
        or allocation.owners != p.owners
        or allocation.excluded_line_ids
        or len(allocation.rows) != len(lines)
        or {r.line_id for r in allocation.rows} != set(lines)
    ):
        raise ValueError("lifecycle allocation scope mismatch")
    claims: list[ConsumptionClaim] = []
    for row in allocation.rows:
        line = lines[row.line_id]
        ev = row.allocation.event
        assert line.amount_native is not None
        minor = Fraction(line.amount_native) * 100
        if (
            row.line_sha256 != line_sha256(line)
            or row.package != 7
            or row.ledger is not Ledger.LIFECYCLE_CAPEX
            or row.event_id != line.event_id
            or row.coverage_ids != line.coverage_ids
            or ev.asset_identity != p.asset_id
            or ev.settlement_identity != line.line_id
            or ev.settlement_date != line.event_date
            or ev.source != prepared.source_sha256
            or ev.kind != "capex"
            or ev.currency != "USD"
            or ev.minor_units != minor
            or ev.a_bps != p.owner_a_bps
            or ev.b_bps != 10000 - p.owner_a_bps
            or row.allocation.a_minor_units != minor * p.owner_a_bps / 10000
            or row.allocation.b_minor_units != minor * (10000 - p.owner_a_bps) / 10000
        ):
            raise ValueError("lifecycle allocation identity or conservation mismatch")
        with localcontext() as ctx:
            ctx.prec = 80
            amount = Decimal(ev.minor_units) / Decimal(100)
        claims.append(
            ConsumptionClaim(
                allocation.register_manifest_sha256,
                row.line_id,
                row.line_sha256,
                CONSUMER,
                ev.currency,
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

    canonical_events: list[dict[str, int | float]] = []
    spec = {
        "soh_model": "geometric",
        "mdsc_fade_pct_annual": float(s.annual_fade),
        "mdsc_floor_soh": float(s.floor_soh),
        "augmentation_events": canonical_events,
    }
    events = {e.operating_year: e for e in s.events}
    years: list[LifecycleYear] = []
    for year, fx in enumerate(s.annual_fx_lkr_per_usd, 1):
        e = events.get(year)
        amount = Decimal(0)
        if e is not None:
            native = lines[e.event_id].amount_native
            assert native is not None
            amount = native
            # Compare to the actual pre-event canonical SoH, not a second curve.
            before = mdsc_soh_for_year(spec, year - 1)
            if float(e.restore_to_soh) < before:
                raise ValueError("declared restoration reduces canonical pre-event SoH")
            canonical_events.append(
                {
                    "year": year,
                    "capex_usd": float(amount),
                    "restore_to_soh": float(e.restore_to_soh),
                }
            )
        soh = mdsc_soh_for_year(spec, year - 1)
        cash = bess_augmentation_capex_lkr_for_year([spec], year - 1, float(fx))
        exact = Fraction(amount) * Fraction(fx)
        if (
            not isfinite(soh)
            or not float(s.floor_soh) <= soh <= 1
            or not isfinite(cash)
            or abs(Fraction(cash) - exact) >= Fraction(1, 200)
        ):
            raise ValueError("canonical lifecycle cash or SoH reconciliation failed")
        if e is not None and soh != float(e.restore_to_soh):
            raise ValueError("canonical event restoration mismatch")
        years.append(
            LifecycleYear(
                year, s.first_operating_year + year - 1, soh, amount, fx, cash
            )
        )
    return LifecycleReceipt(prepared, tuple(years), allocation, coverage)
