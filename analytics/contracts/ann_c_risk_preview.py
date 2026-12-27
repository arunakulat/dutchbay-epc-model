"""Synthetic-only A05a: explicit price-basis and exclusive risk provision."""

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from math import isfinite
from typing import Literal, Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.cost.contingency import ContingencyResult, resolve_contingency
from analytics.cost.cost_basis import resolve_cost_basis_year


@dataclass(frozen=True)
class RiskSpec:
    method: Literal["fixed", "qra"]
    fixed_line_id: str | None = None
    uncertainty_pct: float | None = None
    confidence: float | None = None
    estimate_class: str | None = None


@dataclass(frozen=True)
class RiskPreview:
    manifest_sha256: str
    asset_id: str
    event_year: int
    price_vintage: date
    price_basis_id: str
    cost_basis_year: int
    base_usd: Fraction
    fixed_provision_usd: Fraction | None
    canonical_contingency: ContingencyResult
    line_hashes: tuple[tuple[str, str], ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def preview_risk(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    asset_id: str,
    event_year: int,
    price_vintage: date,
    price_basis_id: str,
    expected_base_ids: tuple[str, ...],
    spec: RiskSpec,
) -> RiskPreview:
    """Use a declared USD physical base only; never escalate or execute MC."""
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        type(asset_id) is not str
        or not asset_id.strip()
        or type(event_year) is not int
        or not 1 <= event_year <= 9999
        or type(price_vintage) is not date
        or type(price_basis_id) is not str
        or not price_basis_id.strip()
        or type(spec) is not RiskSpec
    ):
        raise ValueError(
            "explicit asset, year, vintage, price basis and risk spec required"
        )
    if (
        type(expected_base_ids) is not tuple
        or not expected_base_ids
        or any(type(x) is not str or not x for x in expected_base_ids)
        or len(set(expected_base_ids)) != len(expected_base_ids)
    ):
        raise ValueError("explicit unique base line IDs required")
    scoped = tuple(
        x
        for x in register.lines
        if x.physical_asset_id == asset_id and x.event_year == event_year
    )
    base = tuple(x for x in scoped if x.ledger is Ledger.PHYSICAL_CAPEX)
    risk = tuple(
        x for x in scoped if x.ledger is Ledger.RISK_ADJUSTMENT or x.package == 14
    )
    if {x.line_id for x in base} != set(expected_base_ids):
        raise ValueError("base scope mismatch")
    if any(x.package == 14 for x in base):
        raise ValueError("risk provision cannot be physical base")
    for x in base + risk:
        if (
            x.status is not CostStatus.SYNTHETIC
            or x.currency != "USD"
            or x.price_vintage_date != price_vintage
            or x.price_basis_id != price_basis_id
            or x.amount_native is None
        ):
            raise ValueError("held or mixed price basis")
    if any(x.ledger is not Ledger.RISK_ADJUSTMENT or x.package != 14 for x in risk):
        raise ValueError("risk provision requires separate package 14 ledger")
    exact = sum(
        (Fraction(x.amount_native) for x in base if x.amount_native is not None),
        Fraction(),
    )
    if exact <= 0:
        raise ValueError("positive physical base required")
    amount = float(exact)
    if not isfinite(amount) or amount <= 0:
        raise ValueError("base outside canonical producer representation")
    fixed: Fraction | None = None
    if spec.method == "fixed":
        if (
            len(risk) != 1
            or risk[0].line_id != spec.fixed_line_id
            or spec.uncertainty_pct is not None
            or spec.confidence is not None
            or spec.estimate_class is not None
            or risk[0].amount_native is None
        ):
            raise ValueError("fixed requires exactly one provision, no QRA inputs")
        fixed = Fraction(risk[0].amount_native)
        canonical = resolve_contingency(amount, {"contingency": {"method": "fixed"}})
    elif spec.method == "qra":
        if (
            risk
            or spec.fixed_line_id is not None
            or type(spec.uncertainty_pct) not in (int, float)
            or type(spec.confidence) not in (int, float)
            or spec.uncertainty_pct is None
            or spec.confidence is None
            or not isfinite(spec.uncertainty_pct)
            or spec.uncertainty_pct < 0
            or not isfinite(spec.confidence)
            or not 0.5 <= spec.confidence < 1
            or spec.estimate_class not in ("1", "2", "3", "4", "5")
        ):
            raise ValueError(
                "QRA requires explicit finite inputs and no fixed provision"
            )
        canonical = resolve_contingency(
            amount,
            {
                "contingency": {
                    "method": "qra",
                    "base_cost_uncertainty_pct": spec.uncertainty_pct,
                    "confidence_level": spec.confidence,
                    "estimate_class": spec.estimate_class,
                }
            },
        )
    else:
        raise ValueError("explicit fixed or qra method required")
    if not isfinite(canonical.contingency_usd):
        raise ValueError("nonfinite canonical contingency")
    basis_year = resolve_cost_basis_year(
        {"capex": {"cost_basis_year": price_vintage.year}}
    )
    chosen = {x.line_id for x in base + risk}
    return RiskPreview(
        admitted.manifest_sha256,
        asset_id,
        event_year,
        price_vintage,
        price_basis_id,
        basis_year,
        exact,
        fixed,
        canonical,
        tuple((x.line_id, line_sha256(x)) for x in base + risk),
        tuple(x.line_id for x in register.lines if x.line_id not in chosen),
    )
