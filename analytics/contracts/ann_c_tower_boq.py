"""Synthetic tower BoQ: candidate BOM quantities -> A01 -> native WBS -> A06.

The section schedule and unit rate are explicit fixture inputs, not a structural
design model, supplier certification, effective configuration or pipeline run.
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

METHOD = "synthetic_tower_section_mass_sum.v1"
CONSUMER = "canonical_native_wbs_preview"


@dataclass(frozen=True)
class TowerSection:
    """Synthetic tower BoQ TowerSection."""

    section_id: str
    count: int
    mass_each_t: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerDesign:
    """Synthetic tower BoQ TowerDesign."""

    candidate_id: str
    asset_id: str
    tower_config_id: str
    layout_id: str
    hub_height_m: Decimal
    sections: tuple[TowerSection, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerRate:
    """Synthetic tower BoQ TowerRate."""

    tower_config_id: str
    currency: str
    rate_per_t: Decimal
    vintage: date
    basis_id: str


@dataclass(frozen=True)
class FixtureFx:
    """Synthetic tower BoQ FixtureFx."""

    lkr_per_usd: Decimal
    vintage: date

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerBoqPlan:
    """Synthetic tower BoQ TowerBoqPlan."""

    candidate_id: str
    asset_id: str
    section_ids: tuple[str, ...]
    design_sha256: str
    rate_sha256: str
    fx_sha256: str
    line_id: str
    event_id: str
    event_date: date
    owner_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerBoqInputs:
    """Synthetic tower BoQ TowerBoqInputs."""

    plan: TowerBoqPlan
    design: TowerDesign
    rate: TowerRate
    fx: FixtureFx
    source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class PreparedTowerBoq:
    """Synthetic tower BoQ PreparedTowerBoq."""

    register: AnnCCostRegister
    source_sha256: str
    source_bytes: bytes
    mass_t: Decimal
    method: str = METHOD

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerBoqRequest:
    """Synthetic tower BoQ TowerBoqRequest."""

    inputs: TowerBoqInputs
    approval: SyntheticApproval
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TowerBoqReceipt:
    """Synthetic tower BoQ TowerBoqReceipt."""

    prepared: PreparedTowerBoq
    register_sha256: str
    coverage: CoverageReconciliation
    native: NativeWbsReconciliation
    pre_levy_capex_usd: float
    annual_opex_usd: float
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def fixture_payload(record: TowerDesign | TowerRate | FixtureFx) -> bytes:
    """Synthetic tower BoQ fixture_payload."""
    if type(record) not in (TowerDesign, TowerRate, FixtureFx):
        raise ValueError("exact fixture object required")
    return json.dumps(
        {
            "kind": type(record).__name__,
            "synthetic_only": True,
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
    return isinstance(p.exponent, int) and abs(p.exponent) <= 24 and len(p.digits) <= 24


def prepare_tower_boq(inputs: TowerBoqInputs) -> PreparedTowerBoq:
    """Synthetic tower BoQ prepare_tower_boq."""
    if type(inputs) is not TowerBoqInputs:
        raise ValueError("exact synthetic BoQ inputs required")
    p, d, r, fx = inputs.plan, inputs.design, inputs.rate, inputs.fx
    if (
        type(p) is not TowerBoqPlan
        or type(d) is not TowerDesign
        or type(r) is not TowerRate
        or type(fx) is not FixtureFx
        or not all(
            _label(x)
            for x in (
                p.candidate_id,
                p.asset_id,
                p.line_id,
                p.event_id,
                p.owner_id,
                d.tower_config_id,
                d.layout_id,
                r.basis_id,
            )
        )
        or d.candidate_id != p.candidate_id
        or d.asset_id != p.asset_id
        or d.tower_config_id != r.tower_config_id
        or type(p.event_date) is not date
        or type(r.vintage) is not date
        or type(fx.vintage) is not date
        or fx.vintage != r.vintage
        or r.currency not in ("USD", "LKR")
        or not all(_positive(x) for x in (d.hub_height_m, r.rate_per_t, fx.lkr_per_usd))
        or type(d.sections) is not tuple
        or not d.sections
        or len(d.sections) > 1000
        or type(p.section_ids) is not tuple
        or not p.section_ids
        or any(not _label(x) for x in p.section_ids)
        or len(set(p.section_ids)) != len(p.section_ids)
    ):
        raise ValueError("missing or invalid candidate, price or quantity scope")
    if any(
        type(s) is not TowerSection
        or not _label(s.section_id)
        or type(s.count) is not int
        or not 1 <= s.count <= 1000000
        or not _positive(s.mass_each_t)
        for s in d.sections
    ):
        raise ValueError("invalid or unpriced tower section")
    ids = tuple(s.section_id for s in d.sections)
    if len(ids) != len(set(ids)) or set(ids) != set(p.section_ids):
        raise ValueError("independent section population mismatch")
    for record, expected in (
        (d, p.design_sha256),
        (r, p.rate_sha256),
        (fx, p.fx_sha256),
    ):
        raw = fixture_payload(record)
        if (
            hashlib.sha256(raw).hexdigest() != expected
            or inputs.source_bytes.get(expected) != raw
        ):
            raise ValueError("candidate, rate or FX evidence mismatch")
    if set(inputs.source_bytes) != {p.design_sha256, p.rate_sha256, p.fx_sha256}:
        raise ValueError("unexpected fixture evidence")
    with localcontext() as ctx:
        ctx.prec = 200
        mass = sum((s.mass_each_t * s.count for s in d.sections), Decimal(0))
        amount = mass * r.rate_per_t
    if Fraction(mass) != sum(
        (Fraction(s.mass_each_t) * s.count for s in d.sections), Fraction()
    ):
        raise ValueError("section quantity lost exact conservation")
    # Composite evidence links the exact declared design, rates and method.
    raw = json.dumps(
        {
            "method": METHOD,
            "synthetic_only": True,
            "plan": asdict(p),
            "mass_t": str(mass),
            "amount_native": str(amount),
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    sha = hashlib.sha256(raw).hexdigest()
    shares = ((p.owner_id, Decimal(1)),)
    native = NativeWbsLine(
        p.asset_id,
        AssetScope.TURBINE,
        "tower_steel",
        CostCategory.CAPEX,
        r.currency,
        r.vintage.isoformat(),
        r.basis_id,
        amount,
        sha,
        shares,
    )
    line = AnnCCostLine(
        p.line_id,
        1,
        CostStatus.SYNTHETIC,
        Ledger.PHYSICAL_CAPEX,
        p.asset_id,
        AssetScope.TURBINE,
        "tower_steel",
        p.event_id,
        p.event_date.year,
        p.event_date,
        ("tower_steel",),
        mass,
        QuantityUnit.T,
        r.rate_per_t,
        QuantityUnit.T,
        r.currency,
        amount,
        r.vintage,
        r.basis_id,
        EvidenceRef(EvidenceKind.SYNTHETIC, sha, r.vintage, METHOD),
        Incoterm.NOT_APPLICABLE,
        None,
        None,
        (),
        METHOD,
        METHOD,
        shares,
        native,
    )
    register = AnnCCostRegister(
        SCHEMA_VERSION,
        (CoverageKey(p.asset_id, p.event_date.year, "tower_steel"),),
        (line,),
    )
    return PreparedTowerBoq(register, sha, raw, mass)


def execute_tower_boq(request: TowerBoqRequest | None = None) -> TowerBoqReceipt | None:
    """Default off; execute an authorized synthetic fixture only."""
    if request is None:
        return None
    if type(request) is not TowerBoqRequest:
        raise ValueError("exact synthetic request required")
    prepared = prepare_tower_boq(request.inputs)
    reg = prepared.register
    line = reg.lines[0]
    raw = {prepared.source_sha256: prepared.source_bytes}
    approvals = {line.line_id: request.approval}
    admitted = validate_ann_c_register(reg, source_bytes=raw, approvals=approvals)
    if (
        admitted.finance_eligible is not False
        or len(admitted.synthetic_native_wbs) != 1
    ):
        raise ValueError("physical admission mismatch")
    projection = admitted.synthetic_native_wbs[0]
    rate, fx = request.inputs.rate, request.inputs.fx
    native, capex, opex = preview_synthetic_native_wbs(
        lines=(projection.native_wbs,),
        expected_scope=(
            (request.inputs.plan.asset_id, "tower_steel", CostCategory.CAPEX),
        ),
        price_basis_id=rate.basis_id,
        price_vintage_date=rate.vintage.isoformat(),
        fx_lkr_per_usd=fx.lkr_per_usd,
        fx_date=fx.vintage.isoformat(),
        fx_source=request.inputs.plan.fx_sha256,
        mode="synthetic_only",
    )
    if len(native.deltas) != 1 or line.amount_native is None or line.currency is None:
        raise ValueError("native producer population mismatch")
    delta = native.deltas[0]
    usd = Fraction(line.amount_native)
    if line.currency == "LKR":
        usd /= Fraction(fx.lkr_per_usd)
    if (
        native.line_count != 1
        or native.conservation_verified is not True
        or native.price_basis_id != rate.basis_id
        or native.price_vintage_date != rate.vintage.isoformat()
        or delta.cost_category is not CostCategory.CAPEX
        or delta.currency != line.currency
        or delta.baseline_amount != line.amount_native
        or delta.candidate_amount != line.amount_native
        or delta.delta_amount != 0
        or projection.line_sha256 != line_sha256(line)
        or not isclose(capex, float(usd), rel_tol=1e-12, abs_tol=0)
        or opex != 0
    ):
        raise ValueError("native producer cost mismatch")
    coverage = reconcile_ann_c_coverage(
        reg,
        source_bytes=raw,
        approvals=approvals,
        plan=request.coverage,
        claims=(
            ConsumptionClaim(
                admitted.manifest_sha256,
                projection.line_id,
                projection.line_sha256,
                CONSUMER,
                delta.currency,
                delta.candidate_amount,
            ),
        ),
    )
    return TowerBoqReceipt(
        prepared, admitted.manifest_sha256, coverage, native, capex, opex
    )
