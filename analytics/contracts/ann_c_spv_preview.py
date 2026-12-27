"""Synthetic ANN-C package 15 shared-cost allocation and cash elimination.

Reuse the canonical invoice/accounting allocator. This is an analytical
same-currency group view, not legal or IFRS consolidation, and not an engine.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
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
from finance.project_shared_accounting import (
    AllocatedLine,
    Allocation,
    InvoiceLine,
    ProjectPolicy,
    TransactionFX,
    allocate_register,
    country_baskets,
)


@dataclass(frozen=True)
class SpvScope:
    """Independent closed fixture population, bound to the full A01 manifest."""

    register_sha256: str
    projects: tuple[str, ...]
    currency: str
    year: int
    line_ids: tuple[str, ...]
    transfer_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class InvoiceBinding:
    line_id: str
    invoice: InvoiceLine
    allocations: tuple[Allocation, ...]
    fx: tuple[TransactionFX, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class TransferLeg:
    """One explicitly declared synthetic cash leg; no inferred liability."""

    transfer_id: str
    event_id: str
    project: str
    counterparty: str
    direction: Literal["out", "in"]
    day: date
    currency: str
    amount_minor: int
    source_sha256: str


@dataclass(frozen=True)
class ProjectCash:
    event_id: str
    project: str
    external_paid_minor: int
    book_minor: int
    internal_paid_minor: int
    internal_received_minor: int
    net_paid_minor: int
    unallocated_funding_difference_minor: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class SpvPreview:
    scope: SpvScope
    line_hashes: tuple[tuple[str, str], ...]
    allocation_rows: tuple[AllocatedLine, ...]
    transfer_legs: tuple[TransferLeg, ...]
    project_cash: tuple[ProjectCash, ...]
    external_cash_minor: int
    book_ppe_minor: int
    eliminated_internal_paid_minor: int
    eliminated_internal_received_minor: int
    group_net_cash_minor: int
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def _unique(values: object, *, required: bool = True) -> bool:
    return (
        type(values) is tuple
        and (bool(values) or not required)
        and all(_label(x) for x in values)
        and len(set(values)) == len(values)
    )


def preview_spv_allocation(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    scope: SpvScope,
    policies: tuple[ProjectPolicy, ...],
    bindings: tuple[InvoiceBinding, ...],
    legs: tuple[TransferLeg, ...],
    transfer_source_bytes: Mapping[str, bytes],
) -> SpvPreview:
    """Reconcile same-year, same-currency PPE and explicit reimbursements.

    A01 ownership shares must match separately declared book/rights shares.
    Benefit and funding weights remain independent. Only matched, non-excess
    reimbursements are eliminated; outstanding differences stay diagnostic.
    No tax, FX conversion, markup, legal control or accounting admission.
    """
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        type(scope) is not SpvScope
        or scope.register_sha256 != admitted.manifest_sha256
        or not _unique(scope.projects)
        or len(scope.projects) < 2
        or scope.currency not in ("USD", "LKR")
        or type(scope.year) is not int
        or not 1 <= scope.year <= 9999
        or not _unique(scope.line_ids)
        or not _unique(scope.transfer_ids, required=False)
    ):
        raise ValueError("explicit closed SPV scope required")
    if type(policies) is not tuple or any(
        type(p) is not ProjectPolicy for p in policies
    ):
        raise ValueError("exact project policies required")
    by_project = {p.project: p for p in policies}
    if (
        len(by_project) != len(policies)
        or set(by_project) != set(scope.projects)
        or len({p.reporting_entity for p in policies}) != len(policies)
        or len({(p.jurisdiction, p.framework, p.edition_reference) for p in policies})
        != 1
        or any(p.functional_currency != scope.currency for p in policies)
    ):
        raise ValueError(
            "distinct entities and common accounting/currency basis required"
        )
    lines = {row.line_id: row for row in register.lines}
    if (
        set(lines) != set(scope.line_ids)
        or type(bindings) is not tuple
        or any(type(b) is not InvoiceBinding for b in bindings)
        or len(bindings) != len(lines)
        or {b.line_id for b in bindings} != set(lines)
    ):
        raise ValueError("exact unique invoice line population required")

    invoices: dict[str, InvoiceLine] = {}
    active_projects: set[str] = set()
    for b in bindings:
        line = lines[b.line_id]
        invoice = b.invoice
        if (
            type(invoice) is not InvoiceLine
            or line.status is not CostStatus.SYNTHETIC
            or line.ledger is not Ledger.PHYSICAL_CAPEX
            or line.package in (11, 12, 13, 14, 15)
            or line.amount_native is None
            or line.currency != scope.currency
            or line.event_year != scope.year
            or invoice.event_id in invoices
            or invoice.event_id != line.event_id
            or invoice.asset_id != line.physical_asset_id
            or invoice.category != line.component_id
            or invoice.day != line.event_date
            or invoice.currency != scope.currency
            or invoice.minor_digits != 2
            or invoice.other_levies_minor != 0
            or invoice.vat_minor != 0
            or invoice.kind not in ("acquisition", "direct_construction")
            or invoice.source != line.evidence.source_sha256
            or Fraction(line.amount_native) * 100 != invoice.gross_minor
        ):
            raise ValueError(
                "invoice identity, amount or supported CAPEX scope mismatch"
            )
        if (
            type(b.allocations) is not tuple
            or type(b.fx) is not tuple
            or any(type(a) is not Allocation for a in b.allocations)
            or any(type(q) is not TransactionFX for q in b.fx)
        ):
            raise ValueError("exact allocation and FX tuples required")
        shares = {
            project: Fraction(weight) for project, weight in line.owner_allocations
        }
        if (
            set(shares) != {a.project for a in b.allocations}
            or len(b.allocations) != len(shares)
            or not set(shares) <= set(by_project)
            or any(
                a.treatment != "ppe"
                or a.accounting_weight != shares[a.project]
                or a.rights_weight != shares[a.project]
                or a.vat_recovery_fraction != 0
                for a in b.allocations
            )
            or any(
                q.invoice_currency != scope.currency
                or q.functional_currency != scope.currency
                or q.functional_per_invoice != 1
                for q in b.fx
            )
        ):
            raise ValueError(
                "ownership, accounting share or same-currency basis mismatch"
            )
        invoices[invoice.event_id] = invoice
        active_projects.update(shares)
    if active_projects != set(scope.projects):
        raise ValueError("declared project population incomplete")

    rows = allocate_register(
        policies, tuple((b.invoice, b.allocations, b.fx) for b in bindings)
    )
    # Apply existing entity-policy checks; no cross-currency basket summation.
    country_baskets(policies, rows)
    row_map = {(r.event_id, r.project): r for r in rows}
    differences = {
        key: r.book_gross_native_minor - r.funded_gross_native_minor
        for key, r in row_map.items()
    }
    paid = dict.fromkeys(row_map, 0)
    received = dict.fromkeys(row_map, 0)

    if type(legs) is not tuple:
        raise ValueError("exact transfer leg tuple required")
    pairs: dict[str, dict[str, TransferLeg]] = {}
    used_sources: set[str] = set()
    for leg in legs:
        if (
            type(leg) is not TransferLeg
            or not _label(leg.transfer_id)
            or not _label(leg.event_id)
            or not _label(leg.project)
            or not _label(leg.counterparty)
            or leg.project == leg.counterparty
            or leg.direction not in ("out", "in")
            or (leg.event_id, leg.project) not in row_map
            or (leg.event_id, leg.counterparty) not in row_map
            or type(leg.day) is not date
            or leg.day.year != scope.year
            or leg.day < invoices[leg.event_id].day
            or leg.currency != scope.currency
            or type(leg.amount_minor) is not int
            or leg.amount_minor <= 0
            or not _label(leg.source_sha256)
        ):
            raise ValueError("invalid internal cash leg")
        raw = transfer_source_bytes.get(leg.source_sha256)
        if (
            type(raw) is not bytes
            or not raw
            or hashlib.sha256(raw).hexdigest() != leg.source_sha256
        ):
            raise ValueError("transfer source bytes/hash mismatch")
        used_sources.add(leg.source_sha256)
        pair = pairs.setdefault(leg.transfer_id, {})
        if leg.direction in pair:
            raise ValueError("duplicate transfer leg")
        pair[leg.direction] = leg
    if set(pairs) != set(scope.transfer_ids) or used_sources != set(
        transfer_source_bytes
    ):
        raise ValueError("transfer population/source scope mismatch")

    for pair in pairs.values():
        if set(pair) != {"out", "in"}:
            raise ValueError("unmatched transfer leg")
        out, inc = pair["out"], pair["in"]
        if (
            out.project != inc.counterparty
            or out.counterparty != inc.project
            or out.event_id != inc.event_id
            or out.day != inc.day
            or out.currency != inc.currency
            or out.amount_minor != inc.amount_minor
        ):
            raise ValueError("nonreciprocal transfer legs")
        payer = (out.event_id, out.project)
        recipient = (inc.event_id, inc.project)
        paid[payer] += out.amount_minor
        received[recipient] += inc.amount_minor
    # Only direct reimbursement of the same invoice funding gap is supported.
    # No circular flows, inferred debt, cross-event offsets or overpayment.
    cash: list[ProjectCash] = []
    for key, r in sorted(row_map.items()):
        gap = differences[key]
        if paid[key] > max(0, gap) or received[key] > max(0, -gap):
            raise ValueError("transfer exceeds or reverses invoice funding difference")
        net = r.funded_gross_native_minor + paid[key] - received[key]
        cash.append(
            ProjectCash(
                r.event_id,
                r.project,
                r.funded_gross_native_minor,
                r.book_gross_native_minor,
                paid[key],
                received[key],
                net,
                r.book_gross_native_minor - net,
            )
        )
    external = sum(i.gross_minor for i in invoices.values())
    group_paid = sum(r.net_paid_minor for r in cash)
    book = sum(r.book_minor for r in cash)
    ppe = sum((r.accounting_ppe * 100 for r in rows), Fraction(0))
    internal_paid = sum(paid.values())
    internal_received = sum(received.values())
    if (
        external != group_paid
        or external != book
        or ppe != book
        or internal_paid != internal_received
        or sum(r.external_paid_minor for r in cash) != external
    ):
        raise ValueError("group external cost or internal cash fails conservation")
    return SpvPreview(
        scope,
        tuple((key, line_sha256(lines[key])) for key in sorted(lines)),
        rows,
        tuple(sorted(legs, key=lambda leg: (leg.transfer_id, leg.direction))),
        tuple(cash),
        external,
        book,
        internal_paid,
        internal_received,
        group_paid,
    )
