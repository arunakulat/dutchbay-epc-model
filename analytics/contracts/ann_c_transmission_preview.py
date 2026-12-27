"""Synthetic-only standalone transmission project: investment and declared receipts.

Not a revenue calculator, engineering design, title determination or finance run.
No presumed payer, contract, annuity formula, currency conversion or shared settlement.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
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


@dataclass(frozen=True)
class AssetProject:
    """Independent fixture-level allocation of an asset to an economic project."""

    asset_id: str
    project_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ReceiptDeclaration:
    """One explicitly sourced external-payer receipt event, not computed revenue."""

    line_id: str
    agreement_id: str
    payer_id: str
    recipient_project_id: str
    in_service_date: date
    payment_trigger_date: date

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TransmissionEvent:
    line: AnnCCostLine
    line_sha256: str
    amount_native: Fraction
    receipt: ReceiptDeclaration | None

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TransmissionPreview:
    register_manifest_sha256: str
    project_id: str
    sending_interface: str
    receiving_interface: str
    asset_partition: tuple[AssetProject, ...]
    investments: tuple[TransmissionEvent, ...]
    receipts: tuple[TransmissionEvent, ...]
    investment_by_currency: tuple[tuple[str, Fraction], ...]
    receipt_by_currency: tuple[tuple[str, Fraction], ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _text(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def _labels(values: tuple[str, ...]) -> bool:
    return (
        type(values) is tuple
        and bool(values)
        and all(_text(x) for x in values)
        and len(set(values)) == len(values)
    )


def _contract_event_bytes(
    line: AnnCCostLine,
    declaration: ReceiptDeclaration,
    sending_interface: str,
    receiving_interface: str,
) -> bytes:
    """Strict synthetic event envelope. Not a legal instrument parser."""
    if line.event_date is None or line.price_vintage_date is None:
        raise ValueError("explicit receipt date and vintage required")
    payload = {
        "kind": "synthetic_transmission_receipt.v1",
        "line_id": line.line_id,
        "asset_id": line.physical_asset_id,
        "component_id": line.component_id,
        "event_id": line.event_id,
        "event_date": line.event_date.isoformat(),
        "currency": line.currency,
        "amount_native": str(line.amount_native),
        "price_vintage_date": line.price_vintage_date.isoformat(),
        "price_basis_id": line.price_basis_id,
        "adjustment_basis_id": line.adjustment_basis_id,
        "agreement_id": declaration.agreement_id,
        "payer_id": declaration.payer_id,
        "recipient_project_id": declaration.recipient_project_id,
        "sending_interface": sending_interface,
        "receiving_interface": receiving_interface,
        "in_service_date": declaration.in_service_date.isoformat(),
        "payment_trigger_date": declaration.payment_trigger_date.isoformat(),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _totals(
    events: tuple[TransmissionEvent, ...],
) -> tuple[tuple[str, Fraction], ...]:
    totals: dict[str, Fraction] = {}
    for event in events:
        currency = event.line.currency
        if currency is None:
            raise ValueError("explicit native currency required")
        totals[currency] = totals.get(currency, Fraction(0)) + event.amount_native
    return tuple(sorted(totals.items()))


def preview_transmission(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    project_id: str,
    sending_interface: str,
    receiving_interface: str,
    asset_partition: tuple[AssetProject, ...],
    expected_investment_ids: tuple[str, ...],
    expected_receipt_ids: tuple[str, ...],
    receipt_declarations: tuple[ReceiptDeclaration, ...],
    mode: str,
) -> TransmissionPreview:
    """Bind an independent project partition and declared contract events to A01.

    Other projects' lines are excluded, not silently pooled or assigned zero.
    Missing dedicated costs or payment terms block this bounded preview.
    """
    if type(mode) is not str or mode != SYNTHETIC_ONLY:
        raise ValueError("transmission preview is synthetic-only")
    if not all(_text(x) for x in (project_id, sending_interface, receiving_interface)):
        raise ValueError("explicit project and interfaces required")
    if sending_interface == receiving_interface:
        raise ValueError("distinct interfaces required")
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals, mode=mode
    )
    if type(asset_partition) is not tuple or not asset_partition:
        raise ValueError("independent asset-project partition required")
    projects: dict[str, str] = {}
    for item in asset_partition:
        if (
            type(item) is not AssetProject
            or not _text(item.asset_id)
            or not _text(item.project_id)
            or item.asset_id in projects
        ):
            raise ValueError("invalid or duplicate asset-project assignment")
        projects[item.asset_id] = item.project_id
    if set(projects) != {line.physical_asset_id for line in register.lines}:
        raise ValueError("asset-project partition does not cover exact register")
    if project_id not in projects.values() or project_id in projects:
        raise ValueError("distinct transmission project identity required")
    if not _labels(expected_investment_ids) or not _labels(expected_receipt_ids):
        raise ValueError("independent investment and receipt IDs required")
    investment_ids = set(expected_investment_ids)
    receipt_ids = set(expected_receipt_ids)
    if investment_ids & receipt_ids:
        raise ValueError("investment and receipt identities overlap")
    if type(receipt_declarations) is not tuple:
        raise ValueError("explicit receipt declaration tuple required")
    declarations: dict[str, ReceiptDeclaration] = {}
    for declared in receipt_declarations:
        if (
            type(declared) is not ReceiptDeclaration
            or not all(
                _text(x)
                for x in (
                    declared.line_id,
                    declared.agreement_id,
                    declared.payer_id,
                    declared.recipient_project_id,
                )
            )
            or declared.line_id in declarations
            or declared.recipient_project_id != project_id
            or declared.payer_id in projects.values()
            or type(declared.in_service_date) is not date
            or type(declared.payment_trigger_date) is not date
            or declared.payment_trigger_date < declared.in_service_date
        ):
            raise ValueError("invalid external-payer receipt declaration")
        declarations[declared.line_id] = declared
    if set(declarations) != receipt_ids:
        raise ValueError("receipt declaration scope mismatch")

    investments: list[TransmissionEvent] = []
    receipts: list[TransmissionEvent] = []
    excluded: list[AnnCCostLine] = []
    for line in register.lines:
        is_tx = projects[line.physical_asset_id] == project_id
        is_package = line.package == 12 or line.ledger in (
            Ledger.TRANSMISSION_CAPEX,
            Ledger.ANNUITY_RECEIPT,
        )
        if not is_tx:
            if is_package:
                raise ValueError("transmission event assigned to another project")
            excluded.append(line)
            continue
        if (
            line.package != 12
            or line.ledger not in (Ledger.TRANSMISSION_CAPEX, Ledger.ANNUITY_RECEIPT)
            or line.native_wbs is not None
            or line.status is not CostStatus.SYNTHETIC
            or line.amount_native is None
            or line.amount_native <= 0
            or line.event_date is None
            or line.price_vintage_date is None
            or line.price_vintage_date > line.event_date
        ):
            raise ValueError("held or incompatible dedicated transmission event")
        declaration: ReceiptDeclaration | None = None
        if line.ledger is Ledger.TRANSMISSION_CAPEX:
            if line.line_id not in investment_ids:
                raise ValueError("unexpected transmission investment")
        else:
            declaration = declarations.get(line.line_id)
            if (
                declaration is None
                or line.event_date < declaration.payment_trigger_date
            ):
                raise ValueError("missing receipt declaration or premature payment")
            if line.evidence.source_sha256 is None or source_bytes[
                line.evidence.source_sha256
            ] != _contract_event_bytes(
                line, declaration, sending_interface, receiving_interface
            ):
                raise ValueError("receipt contract event bytes mismatch")
        event = TransmissionEvent(
            line, line_sha256(line), Fraction(line.amount_native), declaration
        )
        if declaration is None:
            investments.append(event)
        else:
            receipts.append(event)

    if {e.line.line_id for e in investments} != investment_ids or {
        e.line.line_id for e in receipts
    } != receipt_ids:
        raise ValueError("dedicated investment or receipt coverage incomplete")

    # A01 uniqueness is per asset/year. Reject reuse of dedicated investment
    # coverage or the exact source row across other economic project assets.
    tx_costs = {
        (key, event.line.event_year)
        for event in investments
        for key in event.line.coverage_ids
    }
    if len(tx_costs) != sum(len(event.line.coverage_ids) for event in investments):
        raise ValueError("duplicate transmission investment coverage across assets")
    invoice_rows = {
        (event.line.evidence.source_sha256, event.line.evidence.locator)
        for event in investments
    }
    if len(invoice_rows) != len(investments):
        raise ValueError("duplicate transmission source row")
    for line in excluded:
        if (
            any((key, line.event_year) in tx_costs for key in line.coverage_ids)
            or (
                line.evidence.source_sha256,
                line.evidence.locator,
            )
            in invoice_rows
        ):
            raise ValueError("transmission investment overlaps another project")

    investment_rows = tuple(investments)
    receipt_rows = tuple(receipts)
    return TransmissionPreview(
        admitted.manifest_sha256,
        project_id,
        sending_interface,
        receiving_interface,
        asset_partition,
        investment_rows,
        receipt_rows,
        _totals(investment_rows),
        _totals(receipt_rows),
        tuple(line.line_id for line in excluded),
    )
