"""ANN-C A03b: synthetic shared-BESS native attribution, never settlement.

Bind admitted raw cost events to the canonical shared-asset allocator. This
preview does not size, dispatch, value, fund, recognize or settle an asset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.grid.capabilities.shared_bess_ledger import (
    Allocation,
    ExternalEvent,
    Kind,
    allocate,
)
from wind_resource.hub_height_engineering import AssetScope

_PACKAGE_LEDGERS: dict[int, tuple[Ledger, Kind]] = {
    6: (Ledger.PHYSICAL_CAPEX, "capex"),
    7: (Ledger.LIFECYCLE_CAPEX, "capex"),
    9: (Ledger.PHYSICAL_OPEX, "opex"),
}


@dataclass(frozen=True)
class AnnCBessAllocationRow:
    """Preserve the original cost and physical event identity."""

    line_id: str
    line_sha256: str
    package: int
    ledger: Ledger
    event_id: str
    coverage_ids: tuple[str, ...]
    allocation: Allocation

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class AnnCBessAllocationPreview:
    """Native exact pre-rounding attribution only; never finance eligible."""

    register_manifest_sha256: str
    asset_identity: str
    owners: tuple[str, str]
    rows: tuple[AnnCBessAllocationRow, ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def preview_ann_c_bess_allocation(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    asset_identity: str,
    owners: tuple[str, str],
    expected_line_ids: tuple[str, ...],
    mode: str = SYNTHETIC_ONLY,
) -> AnnCBessAllocationPreview:
    """Bind packages 06/07/09 of one shared asset to canonical allocate.

    The expected line population is declared independently of the register.
    Package 15 allocation disclosures and other scopes are excluded, not
    monetized. Only exact cents and two-owner basis-point shares are accepted.
    The canonical allocation event carries the declared physical date as a
    synthetic attribution label, not an authenticated settlement date.
    """
    validated = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals, mode=mode
    )
    if (
        not _label(asset_identity)
        or type(owners) is not tuple
        or len(owners) != 2
        or not all(_label(owner) for owner in owners)
        or owners[0] == owners[1]
        or type(expected_line_ids) is not tuple
        or not expected_line_ids
        or not all(_label(line_id) for line_id in expected_line_ids)
        or len(set(expected_line_ids)) != len(expected_line_ids)
    ):
        raise ValueError(
            "explicit asset, two distinct owners and exact line scope required"
        )
    selected: list[AnnCCostLine] = []
    excluded: list[str] = []
    for line in register.lines:
        if (
            line.physical_asset_id == asset_identity
            and line.package in _PACKAGE_LEDGERS
        ):
            selected.append(line)
        else:
            excluded.append(line.line_id)
    if {line.line_id for line in selected} != set(expected_line_ids):
        raise ValueError("shared BESS declared line scope mismatch")

    events: list[ExternalEvent] = []
    event_keys: set[tuple[str, int]] = set()
    for line in selected:
        ledger, kind = _PACKAGE_LEDGERS[line.package]
        if line.status is not CostStatus.SYNTHETIC:
            raise ValueError("held in-scope shared BESS line")
        if (
            line.asset_scope is not AssetScope.SHARED_INFRASTRUCTURE
            or line.ledger is not ledger
        ):
            raise ValueError("shared BESS package/ledger or asset scope mismatch")
        key = (line.event_id, line.event_year)
        if key in event_keys:
            raise ValueError("ambiguous duplicate shared BESS event/year")
        event_keys.add(key)
        # A01 has already verified synthetic amount/date/evidence; refuse if
        # the narrower canonical settlement interface cannot represent them.
        if (
            line.amount_native is None
            or line.event_date is None
            or line.evidence.source_sha256 is None
            or line.currency not in ("USD", "LKR")
        ):
            raise ValueError(
                "shared BESS requires dated USD/LKR native amount and source"
            )
        minor = Fraction(line.amount_native) * 100
        shares = dict(line.owner_allocations)
        if set(shares) != set(owners):
            raise ValueError("shared BESS owner scope mismatch")
        a_bps, b_bps = (Fraction(shares[owner]) * 10000 for owner in owners)
        if any(value.denominator != 1 for value in (minor, a_bps, b_bps)):
            raise ValueError(
                "shared BESS requires exact native cents and owner basis points"
            )
        events.append(
            ExternalEvent(
                asset_identity,
                line.evidence.source_sha256,
                line.line_id,
                line.event_date,
                line.currency,
                kind,
                int(minor),
                int(a_bps),
                int(b_bps),
            )
        )
    allocations = allocate(asset_identity, events)
    return AnnCBessAllocationPreview(
        validated.manifest_sha256,
        asset_identity,
        owners,
        tuple(
            AnnCBessAllocationRow(
                line.line_id,
                line_sha256(line),
                line.package,
                line.ledger,
                line.event_id,
                line.coverage_ids,
                allocation,
            )
            for line, allocation in zip(selected, allocations, strict=True)
        ),
        tuple(excluded),
    )
