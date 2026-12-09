"""Synthetic package 15 controls, no actual entity/control admission."""

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction as F

import pytest

from analytics.contracts.ann_c_cost import (
    CostStatus,
    EvidenceKind,
    EvidenceRef,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_spv_preview import (
    InvoiceBinding,
    SpvScope,
    TransferLeg,
    preview_spv_allocation,
)
from finance.project_shared_accounting import InvoiceLine
from tests.contracts.test_ann_c_cost_2226 import (
    DAY,
    RAW,
    SHA,
    approvals,
    line,
    register,
)
from tests.finance.test_project_shared_accounting_coverage_2057 import alloc, fx, policy

D = Decimal
TRANSFER_RAW = b"synthetic cash leg evidence only"
TRANSFER_SHA = hashlib.sha256(TRANSFER_RAW).hexdigest()


@pytest.fixture
def case():
    first = line()
    # Third SPV has a separate, unshared invoice. All amounts synthetic.
    third_shares = (("C", D("1")),)
    second = replace(
        first,
        line_id="C-line",
        event_id="C-event",
        component_id="C-component",
        physical_asset_id="C-asset",
        coverage_ids=("C-cover",),
        amount_native=D("10"),
        quantity=D("1"),
        native_rate=D("10"),
        owner_allocations=third_shares,
        native_wbs=replace(
            first.native_wbs,
            asset_id="C-asset",
            component_id="C-component",
            amount=D("10"),
            owner_allocations=third_shares,
            shared_asset_ref="C-asset",
        ),
    )
    reg = register(first, second)
    approved = approvals(first, second)
    digest = validate_ann_c_register(
        reg, source_bytes={SHA: RAW}, approvals=approved
    ).manifest_sha256
    policies = tuple(policy(p, functional_currency="USD") for p in ("A", "B", "C"))
    # A funds all 250 cents; B recognizes 150. Benefit shares intentionally differ.
    a = alloc(
        "A",
        F(2, 5),
        beneficiary_weight=F(1, 2),
        funding_weight=F(1),
        vat_recovery_fraction=F(0),
    )
    b = alloc(
        "B",
        F(3, 5),
        beneficiary_weight=F(1, 2),
        funding_weight=F(0),
        vat_recovery_fraction=F(0),
    )
    c = alloc("C", F(1), vat_recovery_fraction=F(0))

    def inv(row, amount):
        return InvoiceLine(
            row.event_id,
            row.physical_asset_id,
            row.component_id,
            DAY,
            "USD",
            2,
            amount,
            0,
            0,
            "acquisition",
            SHA,
        )

    def quote(p):
        return fx(p, F(1), day=DAY, functional_currency="USD")

    bindings = (
        InvoiceBinding(
            first.line_id, inv(first, 250), (a, b), (quote("A"), quote("B"))
        ),
        InvoiceBinding(second.line_id, inv(second, 1000), (c,), (quote("C"),)),
    )
    scope = SpvScope(
        digest,
        ("A", "B", "C"),
        "USD",
        DAY.year,
        (first.line_id, second.line_id),
        ("reimburse",),
    )
    out = TransferLeg(
        "reimburse",
        first.event_id,
        "B",
        "A",
        "out",
        date(2030, 1, 2),
        "USD",
        150,
        TRANSFER_SHA,
    )
    inc = replace(out, project="A", counterparty="B", direction="in")
    return reg, approved, scope, policies, bindings, (out, inc)


def run(case, **changes):
    reg, approved, scope, policies, bindings, legs = case
    kwargs = dict(
        source_bytes={SHA: RAW},
        approvals=approved,
        scope=scope,
        policies=policies,
        bindings=bindings,
        legs=legs,
        transfer_source_bytes={TRANSFER_SHA: TRANSFER_RAW},
    )
    kwargs.update(changes)
    return preview_spv_allocation(reg, **kwargs)


def test_three_spv_reimbursement_does_not_inflate_external_cost(case):
    result = run(case)
    rows = {r.project: r for r in result.project_cash}
    assert (
        result.external_cash_minor
        == result.book_ppe_minor
        == result.group_net_cash_minor
        == 1250
    )
    assert (
        result.eliminated_internal_paid_minor
        == result.eliminated_internal_received_minor
        == 150
    )
    assert (rows["A"].external_paid_minor, rows["A"].net_paid_minor) == (250, 100)
    assert (rows["B"].external_paid_minor, rows["B"].net_paid_minor) == (0, 150)
    assert rows["C"].net_paid_minor == 1000
    assert all(r.unallocated_funding_difference_minor == 0 for r in rows.values())
    assert result.finance_eligible is False
    assert sum(r.beneficiary_cost for r in result.allocation_rows) == F(1250, 100)
    assert sum(r.accounting_ppe for r in result.allocation_rows) == F(1250, 100)


@pytest.mark.parametrize("amount", [50, 149])
def test_partial_reimbursement_retains_residual(case, amount):
    legs = tuple(replace(leg, amount_minor=amount) for leg in case[-1])
    result = run(case, legs=legs)
    rows = {r.project: r for r in result.project_cash}
    assert rows["B"].unallocated_funding_difference_minor == 150 - amount
    assert rows["A"].unallocated_funding_difference_minor == amount - 150
    assert result.group_net_cash_minor == 1250


def test_no_transfers_does_not_infer_receivables_or_settlement(case):
    result = run(
        case, scope=replace(case[2], transfer_ids=()), legs=(), transfer_source_bytes={}
    )
    assert result.eliminated_internal_paid_minor == 0
    assert {
        r.project: r.unallocated_funding_difference_minor for r in result.project_cash
    } == {"A": -150, "B": 150, "C": 0}


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "duplicate",
        "amount",
        "date",
        "early",
        "currency",
        "party",
        "unknown",
        "overpay",
        "reverse",
        "zero",
        "boolean",
        "hash",
        "cross_year",
        "self",
    ],
)
def test_invalid_transfer_refused(case, kind):
    out, inc = case[-1]
    legs = {
        "missing": (out,),
        "duplicate": (out, out, inc),
        "amount": (out, replace(inc, amount_minor=149)),
        "date": (out, replace(inc, day=date(2030, 1, 3))),
        "early": tuple(replace(leg, day=date(2029, 12, 31)) for leg in (out, inc)),
        "currency": (out, replace(inc, currency="LKR")),
        "party": (out, replace(inc, counterparty="C")),
        "unknown": tuple(replace(leg, transfer_id="other") for leg in (out, inc)),
        "overpay": tuple(replace(leg, amount_minor=151) for leg in (out, inc)),
        "reverse": (replace(out, direction="in"), replace(inc, direction="out")),
        "zero": tuple(replace(leg, amount_minor=0) for leg in (out, inc)),
        "boolean": tuple(replace(leg, amount_minor=True) for leg in (out, inc)),
        "hash": (out, replace(inc, source_sha256="0" * 64)),
        "cross_year": tuple(replace(leg, day=date(2031, 1, 1)) for leg in (out, inc)),
        "self": (replace(out, counterparty="B"), inc),
    }[kind]
    with pytest.raises(ValueError):
        run(case, legs=legs)


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "duplicate",
        "source",
        "amount",
        "date",
        "asset",
        "vat",
        "levy",
        "owner",
        "rights",
        "fx",
        "entity",
        "population",
        "manifest",
        "extra_source",
    ],
)
def test_invalid_accounting_scope_refused(case, kind):
    _, _, scope, policies, bindings, _ = case
    first, second = bindings
    inv = first.invoice
    a, b = first.allocations
    changes = {
        "missing": dict(bindings=(first,)),
        "duplicate": dict(bindings=(first, first)),
        "source": dict(
            bindings=(replace(first, invoice=replace(inv, source="different")), second)
        ),
        "amount": dict(
            bindings=(
                replace(first, invoice=replace(inv, acquisition_minor=251)),
                second,
            )
        ),
        "date": dict(
            bindings=(
                replace(first, invoice=replace(inv, day=date(2030, 1, 2))),
                second,
            )
        ),
        "asset": dict(
            bindings=(replace(first, invoice=replace(inv, asset_id="other")), second)
        ),
        "vat": dict(
            bindings=(
                replace(
                    first, invoice=replace(inv, vat_minor=1, acquisition_minor=249)
                ),
                second,
            )
        ),
        "levy": dict(
            bindings=(
                replace(
                    first,
                    invoice=replace(inv, other_levies_minor=1, acquisition_minor=249),
                ),
                second,
            )
        ),
        "owner": dict(
            bindings=(
                replace(first, allocations=(replace(a, accounting_weight=F(1, 2)), b)),
                second,
            )
        ),
        "rights": dict(
            bindings=(
                replace(first, allocations=(replace(a, rights_weight=F(1, 2)), b)),
                second,
            )
        ),
        "fx": dict(
            bindings=(
                replace(
                    first,
                    fx=(replace(first.fx[0], functional_per_invoice=F(2)), first.fx[1]),
                ),
                second,
            )
        ),
        "entity": dict(
            policies=(
                policies[0],
                replace(policies[1], reporting_entity=policies[0].reporting_entity),
                policies[2],
            )
        ),
        "population": dict(scope=replace(scope, projects=("A", "B"))),
        "manifest": dict(scope=replace(scope, register_sha256="0" * 64)),
        "extra_source": dict(
            transfer_source_bytes={TRANSFER_SHA: TRANSFER_RAW, SHA: RAW}
        ),
    }[kind]
    with pytest.raises(ValueError):
        run(case, **changes)


def test_held_invoice_cannot_be_treated_as_zero(case):
    reg, _, scope, policies, bindings, legs = case
    first, second = reg.lines
    held = replace(
        first,
        status=CostStatus.HELD,
        quantity=None,
        native_rate=None,
        amount_native=None,
        native_wbs=None,
        owner_allocations=(),
        evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
    )
    changed = register(held, second)
    approved = approvals(held, second)
    digest = validate_ann_c_register(
        changed, source_bytes={SHA: RAW}, approvals=approved
    ).manifest_sha256
    with pytest.raises(ValueError, match="invoice identity"):
        preview_spv_allocation(
            changed,
            source_bytes={SHA: RAW},
            approvals=approved,
            scope=replace(scope, register_sha256=digest),
            policies=policies,
            bindings=bindings,
            legs=legs,
            transfer_source_bytes={TRANSFER_SHA: TRANSFER_RAW},
        )
