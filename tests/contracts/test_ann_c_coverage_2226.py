"""Independent synthetic coverage controls for ANN-C A06."""

from dataclasses import replace
from decimal import Decimal

import pytest

from analytics.contracts.ann_c_cost import (
    CostStatus,
    EvidenceKind,
    EvidenceRef,
    Ledger,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import (
    ConsumptionClaim,
    CoverageAssignment,
    CoveragePlan,
    reconcile_ann_c_coverage,
)
from tests.contracts.test_ann_c_cost_2226 import RAW, SHA, approvals, line, register


@pytest.fixture
def case():
    first = line()
    second = replace(
        first,
        line_id="fee",
        package=13,
        ledger=Ledger.FINANCING,
        component_id="fee-component",
        event_id="fee-event",
        coverage_ids=("fee-coverage",),
        native_wbs=None,
        currency="LKR",
        amount_native=Decimal("2.5"),
    )
    held = replace(
        second,
        line_id="held",
        component_id="held-component",
        event_id="held-event",
        coverage_ids=("held-coverage",),
        status=CostStatus.HELD,
        amount_native=None,
        quantity=None,
        native_rate=None,
        evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
        owner_allocations=(),
    )
    reg = register(first, second, held)
    sources = {SHA: RAW}
    approved = approvals(first, second, held)
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approved
    ).manifest_sha256
    # Explicit independent routing: one physical line, one financing line,
    # one missing input. The fee must never appear in the physical destination.
    plan = CoveragePlan(
        digest,
        (
            CoverageAssignment(first.line_id, line_sha256(first), "physical"),
            CoverageAssignment("fee", line_sha256(second), "financing"),
            CoverageAssignment("held", line_sha256(held), None, "missing quote"),
        ),
    )
    claims = (
        ConsumptionClaim(
            digest, first.line_id, line_sha256(first), "physical", "USD", Decimal("2.5")
        ),
        ConsumptionClaim(
            digest, "fee", line_sha256(second), "financing", "LKR", Decimal("2.5")
        ),
    )
    return reg, sources, approved, plan, claims


def verify(case, *, plan=None, claims=None):
    reg, sources, approved, expected, actual = case
    return reconcile_ann_c_coverage(
        reg,
        source_bytes=sources,
        approvals=approved,
        plan=expected if plan is None else plan,
        claims=actual if claims is None else claims,
    )


def test_closed_partition_is_order_independent_and_not_finance_eligible(case):
    result = verify(case)
    plan, claims = case[3:]
    assert result == verify(
        case,
        plan=replace(plan, assignments=plan.assignments[::-1]),
        claims=claims[::-1],
    )
    assert result.finance_eligible is False
    assert [(c.line_id, c.consumer_id, c.currency) for c in result.claims] == [
        ("fee", "financing", "LKR"),
        ("fixture-line", "physical", "USD"),
    ]
    assert result.assignments[-1].held_reason == "missing quote"


@pytest.mark.parametrize("kind", ["missing", "duplicate", "unknown", "held"])
def test_claim_population_fails_closed(case, kind):
    plan, claims = case[3:]
    bad = {
        "missing": claims[:1],
        "duplicate": claims + (claims[0],),
        "unknown": claims + (replace(claims[0], line_id="not-in-register"),),
        "held": claims
        + (
            replace(
                claims[0], line_id="held", line_sha256=plan.assignments[2].line_sha256
            ),
        ),
    }[kind]
    with pytest.raises(ValueError, match="incomplete|duplicate|unexpected|held"):
        verify(case, claims=bad)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"register_sha256": "0" * 64}, "identity"),
        ({"line_sha256": "0" * 64}, "identity"),
        ({"consumer_id": "financing"}, "destination"),
        ({"currency": "LKR"}, "currency"),
        ({"amount_native": Decimal("0")}, "amount"),
        ({"amount_native": Decimal("NaN")}, "amount"),
        ({"amount_native": 2.5}, "amount"),
    ],
)
def test_claim_identity_and_native_value(case, changes, message):
    claims = case[4]
    with pytest.raises(ValueError, match=message):
        verify(case, claims=(replace(claims[0], **changes), claims[1]))


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "duplicate",
        "unknown",
        "stale",
        "held_consumer",
        "held_no_reason",
        "synthetic_held",
    ],
)
def test_plan_population_and_dispositions(case, kind):
    plan = case[3]
    first, second, held = plan.assignments
    bad = {
        "missing": (first, second),
        "duplicate": (first, second, held, first),
        "unknown": (first, second, replace(held, line_id="other")),
        "stale": (replace(first, line_sha256="0" * 64), second, held),
        "held_consumer": (first, second, replace(held, consumer_id="physical")),
        "held_no_reason": (first, second, replace(held, held_reason=None)),
        "synthetic_held": (
            replace(first, consumer_id=None, held_reason="missing"),
            second,
            held,
        ),
    }[kind]
    with pytest.raises(ValueError):
        verify(case, plan=replace(plan, assignments=bad))


def test_plan_manifest_and_raw_source_are_revalidated(case):
    reg, _, approved, plan, claims = case
    with pytest.raises(ValueError, match="register identity"):
        verify(case, plan=replace(plan, register_sha256="0" * 64))
    with pytest.raises(ValueError, match="source bytes"):
        reconcile_ann_c_coverage(
            reg,
            source_bytes={SHA: b"tampered"},
            approvals=approved,
            plan=plan,
            claims=claims,
        )


def test_held_only_register_does_not_require_fake_zero_claim(case):
    held = case[0].lines[-1]
    reg = register(held)
    digest = validate_ann_c_register(reg, source_bytes={}, approvals={}).manifest_sha256
    plan = CoveragePlan(
        digest, (CoverageAssignment("held", line_sha256(held), None, "missing quote"),)
    )
    result = reconcile_ann_c_coverage(
        reg, source_bytes={}, approvals={}, plan=plan, claims=()
    )
    assert result.claims == ()
    assert result.finance_eligible is False
