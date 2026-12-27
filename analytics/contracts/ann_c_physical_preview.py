"""Bind exact synthetic ANN-C admission to the canonical physical-year preview."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    SyntheticNativeProjection,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.portfolio.tech_wbs import preview_synthetic_native_wbs
from wind_resource.hub_height_engineering import CostCategory, NativeWbsReconciliation

# Only the physical A02 ledgers. Lifecycle, storage capital, tax, financing,
# annuity and risk are not netted into this preview.
_CAPEX_PACKAGES = frozenset({1, 2, 3, 4, 5, 10})
_OPEX_PACKAGES = frozenset({8, 9, 10})
_PHYSICAL_PACKAGES = _CAPEX_PACKAGES | _OPEX_PACKAGES


@dataclass(frozen=True)
class AnnCPhysicalYearPreview:
    """Synthetic-only, scoped cost preview with full admission provenance."""

    register_manifest_sha256: str
    event_year: int
    expected_scope: tuple[tuple[str, str, CostCategory], ...]
    projections: tuple[SyntheticNativeProjection, ...]
    excluded_line_ids: tuple[str, ...]
    price_basis_id: str
    price_vintage_date: str
    fx_lkr_per_usd: Decimal
    fx_date: str
    fx_source: str
    native: NativeWbsReconciliation
    pre_levy_capex_usd: float
    annual_opex_usd: float
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def preview_ann_c_physical_year(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    event_year: int,
    expected_scope: tuple[tuple[str, str, CostCategory], ...],
    price_basis_id: str,
    price_vintage_date: str,
    fx_lkr_per_usd: Decimal,
    fx_date: str,
    fx_source: str,
    mode: str,
) -> AnnCPhysicalYearPreview:
    """Validate the entire register, then preview one declared physical year.

    The register's independent coverage is checked by A01. The additional
    expected physical scope is independently supplied, not inferred from
    projected rows. A held in-scope physical cost blocks the entire preview.
    Other years and nonphysical ledgers are listed as exclusions, not zeroes
    or implicitly aggregated project totals. This operation performs no
    escalation, lifecycle pricing, actual-use admission or scenario mutation.
    """
    if type(mode) is not str or mode != SYNTHETIC_ONLY:
        raise ValueError("ANN-C physical preview is synthetic-only")
    if type(event_year) is not int or not 1 <= event_year <= date.max.year:
        raise ValueError("explicit whole calendar event year required")
    if type(expected_scope) is not tuple or not expected_scope:
        raise ValueError("independent nonempty physical scope required")
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals, mode=mode
    )
    by_id = {p.line_id: p for p in admitted.synthetic_native_wbs}
    selected: list[SyntheticNativeProjection] = []
    excluded: list[str] = []
    for line in register.lines:
        if (
            line.event_year != event_year
            or line.package not in _PHYSICAL_PACKAGES
            or line.ledger not in (Ledger.PHYSICAL_CAPEX, Ledger.PHYSICAL_OPEX)
        ):
            excluded.append(line.line_id)
            continue
        allowed = (
            _CAPEX_PACKAGES if line.ledger is Ledger.PHYSICAL_CAPEX else _OPEX_PACKAGES
        )
        if line.package not in allowed:
            raise ValueError("physical package/ledger mismatch")
        if line.status is CostStatus.HELD:
            raise ValueError("held in-scope physical cost prevents preview")
        projection = by_id.get(line.line_id)
        if projection is None or projection.event_year != event_year:
            raise ValueError("missing exact admitted physical-year projection")
        selected.append(projection)

    ordered = tuple(sorted(selected, key=lambda p: p.line_id))
    native, capex, opex = preview_synthetic_native_wbs(
        lines=tuple(p.native_wbs for p in ordered),
        expected_scope=expected_scope,
        price_basis_id=price_basis_id,
        price_vintage_date=price_vintage_date,
        fx_lkr_per_usd=fx_lkr_per_usd,
        fx_date=fx_date,
        fx_source=fx_source,
        mode=mode,
    )
    return AnnCPhysicalYearPreview(
        register_manifest_sha256=admitted.manifest_sha256,
        event_year=event_year,
        expected_scope=tuple(
            sorted(expected_scope, key=lambda k: (k[0], k[1], k[2].value))
        ),
        projections=ordered,
        excluded_line_ids=tuple(sorted(excluded)),
        price_basis_id=price_basis_id,
        price_vintage_date=price_vintage_date,
        fx_lkr_per_usd=fx_lkr_per_usd,
        fx_date=fx_date,
        fx_source=fx_source,
        native=native,
        pre_levy_capex_usd=capex,
        annual_opex_usd=opex,
    )
