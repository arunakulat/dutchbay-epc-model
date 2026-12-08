"""Synthetic common-register execution: cost is not the sum of its views."""

from dataclasses import replace
from fractions import Fraction

import pytest

from analytics.contracts import ann_c_producer_reconciliation as module
from analytics.contracts.ann_c_cost import (
    CostStatus,
    EvidenceKind,
    EvidenceRef,
    Ledger,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_escalation_preview import EscalationSpec
from analytics.contracts.ann_c_producer_reconciliation import (
    ProducerPlan,
    reconcile_bess_producers,
)
from tests.contracts.test_ann_c_bess_allocation_2226 import (
    ASSET,
    OWNERS,
    RAW,
    SHA,
    VINTAGE,
    _approvals,
    _line,
    _register,
)


@pytest.fixture
def case():
    lines = (
        _line("initial", 6, Ledger.PHYSICAL_CAPEX, "100.00"),
        _line("augmentation", 7, Ledger.LIFECYCLE_CAPEX, "20.03", year=2034),
        _line("opex", 9, Ledger.PHYSICAL_OPEX, "200", currency="LKR"),
        replace(
            _line("held", 6, Ledger.PHYSICAL_CAPEX, "10", asset="other"),
            status=CostStatus.HELD,
            amount_native=None,
            native_wbs=None,
            evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
            owner_allocations=(),
        ),
    )
    reg = _register(*lines)
    approvals = _approvals(*lines)
    digest = validate_ann_c_register(
        reg, source_bytes={SHA: RAW}, approvals=approvals
    ).manifest_sha256
    plan = ProducerPlan(
        digest,
        ASSET,
        OWNERS,
        ("initial", "augmentation", "opex"),
        ("initial",),
        ("held",),
        EscalationSpec("USD", VINTAGE, "fixture-price", "fixture", 10.0, "synthetic"),
    )
    return reg, approvals, plan


def run(case, plan=None, mode="synthetic_only"):
    reg, approvals, expected = case
    return reconcile_bess_producers(
        reg,
        source_bytes={SHA: RAW},
        approvals=approvals,
        plan=expected if plan is None else plan,
        mode=mode,
    )


def test_actual_producers_reconcile_same_register(case):
    result = run(case)
    assert (
        result.allocation.register_manifest_sha256
        == result.escalation.manifest_sha256
        == result.register_sha256
    )
    assert result.held_ids == ("held",)
    assert result.finance_eligible is False
    assert {
        (ledger, currency): amount
        for ledger, currency, amount in result.native_cost_by_ledger_currency
    } == {
        (Ledger.PHYSICAL_CAPEX, "USD"): Fraction(100),
        (Ledger.LIFECYCLE_CAPEX, "USD"): Fraction(2003, 100),
        (Ledger.PHYSICAL_OPEX, "LKR"): Fraction(200),
    }
    assert result.allocation.rows[0].allocation.a_minor_units == 4000
    assert result.allocation.rows[0].allocation.b_minor_units == 6000
    assert result.escalation.rows[0].original_native == 100
    assert result.escalation.rows[0].preview_native == pytest.approx(110)


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "duplicate",
        "held",
        "manifest",
        "transform_missing",
        "transform_opex",
        "wrong_asset",
        "extra",
    ],
)
def test_independent_plan_fails_closed(case, kind):
    plan = case[2]
    bad = {
        "missing": replace(plan, allocation_ids=("initial", "opex")),
        "duplicate": replace(
            plan, allocation_ids=("initial", "initial", "augmentation", "opex")
        ),
        "held": replace(plan, held_ids=()),
        "manifest": replace(plan, register_sha256="0" * 64),
        "transform_missing": replace(plan, escalation_ids=()),
        "transform_opex": replace(plan, escalation_ids=("initial", "opex")),
        "wrong_asset": replace(plan, asset_id="other"),
        "extra": replace(plan, allocation_ids=(*plan.allocation_ids, "other")),
    }[kind]
    with pytest.raises(ValueError):
        run(case, plan=bad)


@pytest.mark.parametrize(
    "kind", ["manifest", "duplicate", "amount", "shares", "held", "hash"]
)
def test_corrupt_allocation_output_refused(case, monkeypatch, kind):
    original = module.preview_ann_c_bess_allocation

    def bad(*args, **kwargs):
        r = original(*args, **kwargs)
        first = r.rows[0]
        if kind == "manifest":
            return replace(r, register_manifest_sha256="0" * 64)
        if kind == "duplicate":
            return replace(r, rows=(first, *r.rows))
        if kind == "held":
            return replace(r, excluded_line_ids=())
        if kind == "hash":
            first = replace(first, line_sha256="0" * 64)
        elif kind == "amount":
            first = replace(
                first,
                allocation=replace(
                    first.allocation,
                    event=replace(first.allocation.event, minor_units=9999),
                ),
            )
        else:
            first = replace(
                first, allocation=replace(first.allocation, a_minor_units=Fraction(1))
            )
        return replace(r, rows=(first, *r.rows[1:]))

    monkeypatch.setattr(module, "preview_ann_c_bess_allocation", bad)
    with pytest.raises(ValueError):
        run(case)


@pytest.mark.parametrize(
    "kind",
    ["manifest", "hash", "amount", "factor", "transform", "duplicate", "excluded"],
)
def test_corrupt_escalation_output_refused(case, monkeypatch, kind):
    original = module.preview_escalation

    def bad(*args, **kwargs):
        r = original(*args, **kwargs)
        first = r.rows[0]
        if kind == "manifest":
            return replace(r, manifest_sha256="0" * 64)
        if kind == "duplicate":
            return replace(r, rows=(first, first))
        if kind == "excluded":
            return replace(r, excluded_line_ids=())
        first = replace(
            first,
            **{
                "hash": {"line_sha256": "0" * 64},
                "amount": {"original_native": Fraction(99)},
                "factor": {"canonical_factor": float("nan")},
                "transform": {"preview_native": 999.0},
            }[kind],
        )
        return replace(r, rows=(first,))

    monkeypatch.setattr(module, "preview_escalation", bad)
    with pytest.raises(ValueError):
        run(case)


def test_effective_mode_refused(case):
    with pytest.raises(ValueError):
        run(case, mode="actual")
