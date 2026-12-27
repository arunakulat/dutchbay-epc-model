"""Synthetic-only A05b: dated native physical CAPEX escalation preview.

One already-dated event is evaluated at a time, using the canonical producer's
zero-period algebra. The event year is not an inferred project COD. No
construction schedule, applied marker, effective config or finance run is emitted.
"""

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from math import isfinite
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from finance.capex_price_basis import capex_escalation_factor


@dataclass(frozen=True)
class EscalationSpec:
    """Explicit synthetic assumption; not an authenticated market rate."""

    currency: str
    price_vintage: date
    price_basis_id: str
    adjustment_basis_id: str
    escalation_pct: float
    fixture_source: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class EscalationRow:
    line_id: str
    line_sha256: str
    event_date: date
    currency: str
    original_native: Fraction
    canonical_factor: float
    preview_native: float

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class EscalationPreview:
    manifest_sha256: str
    asset_id: str
    spec: EscalationSpec
    rows: tuple[EscalationRow, ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def preview_escalation(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    asset_id: str,
    expected_line_ids: tuple[str, ...],
    spec: EscalationSpec,
) -> EscalationPreview:
    """Preview closed, single-asset/currency/basis physical CAPEX only."""
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        not _label(asset_id)
        or type(spec) is not EscalationSpec
        or not all(
            _label(x)
            for x in (
                spec.currency,
                spec.price_basis_id,
                spec.adjustment_basis_id,
                spec.fixture_source,
            )
        )
        or type(spec.price_vintage) is not date
        or type(spec.escalation_pct) not in (int, float)
        or not isfinite(spec.escalation_pct)
        or not -100 < spec.escalation_pct < 100
    ):
        raise ValueError("explicit synthetic escalation assumption required")
    if (
        type(expected_line_ids) is not tuple
        or not expected_line_ids
        or any(not _label(x) for x in expected_line_ids)
        or len(set(expected_line_ids)) != len(expected_line_ids)
    ):
        raise ValueError("explicit unique expected line IDs required")
    selected = tuple(
        x
        for x in register.lines
        if x.physical_asset_id == asset_id and x.ledger is Ledger.PHYSICAL_CAPEX
    )
    if {x.line_id for x in selected} != set(expected_line_ids):
        raise ValueError("physical CAPEX scope mismatch")
    rows: list[EscalationRow] = []
    for x in selected:
        if (
            x.status is not CostStatus.SYNTHETIC
            or x.package not in (1, 2, 3, 4, 5, 6, 10)
            or x.currency != spec.currency
            or x.price_vintage_date != spec.price_vintage
            or x.price_basis_id != spec.price_basis_id
            or x.adjustment_basis_id != spec.adjustment_basis_id
            or x.event_date is None
            or x.event_date < spec.price_vintage
            or x.amount_native is None
        ):
            raise ValueError("held or incompatible dated physical CAPEX")
        original = Fraction(x.amount_native)
        try:
            resolved = capex_escalation_factor(
                {
                    "capex": {
                        "cost_basis_year": spec.price_vintage.year,
                        "price_basis": {
                            "price_year": spec.price_vintage.year,
                            "escalation_pct": spec.escalation_pct,
                            "source": spec.fixture_source,
                        },
                    },
                    # Single-date algebra only; no actual project COD implied.
                    "project": {"cod_year": x.event_year},
                    "Financing_Terms": {"construction_periods": 0},
                }
            )
            if resolved is None:
                raise ValueError("canonical escalation absent")
            factor = float(resolved["factor"])
            amount = float(original) * factor
        except OverflowError as exc:
            raise ValueError("unrepresentable escalation preview") from exc
        if (
            not isfinite(factor)
            or factor <= 0
            or not isfinite(amount)
            or (original > 0 and amount <= 0)
        ):
            raise ValueError("unrepresentable escalation preview")
        rows.append(
            EscalationRow(
                x.line_id,
                line_sha256(x),
                x.event_date,
                spec.currency,
                original,
                factor,
                amount,
            )
        )
    chosen = set(expected_line_ids)
    return EscalationPreview(
        admitted.manifest_sha256,
        asset_id,
        spec,
        tuple(rows),
        tuple(x.line_id for x in register.lines if x.line_id not in chosen),
    )
