"""Execute two landed ANN-C producers against one closed synthetic register.

Native cost, allocation and escalation are distinct views. No addition of an
escalated value to its original amount, or of owner shares to external cost.
This is a bounded executable receipt, not full A06 or TEST-02 qualification.
"""

from dataclasses import dataclass, field
from fractions import Fraction
from math import isclose, isfinite
from typing import Mapping

from analytics.contracts.ann_c_bess_allocation import (
    AnnCBessAllocationPreview,
    preview_ann_c_bess_allocation,
)
from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostRegister,
    CostStatus,
    Ledger,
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
from analytics.contracts.ann_c_escalation_preview import (
    EscalationPreview,
    EscalationSpec,
    preview_escalation,
)
from analytics.core.strict_validation import validate_dataclass_scalars

BESS_PRODUCER_CONSUMER = "ann-c-shared-bess-allocation"


@dataclass(frozen=True)
class ProducerPlan:
    """Independent expected population for a bounded shared BESS fixture."""

    register_sha256: str
    asset_id: str
    owners: tuple[str, str]
    allocation_ids: tuple[str, ...]
    escalation_ids: tuple[str, ...]
    held_ids: tuple[str, ...]
    escalation_spec: EscalationSpec

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ProducerReconciliation:
    register_sha256: str
    plan: ProducerPlan
    allocation: AnnCBessAllocationPreview
    escalation: EscalationPreview
    native_cost_by_ledger_currency: tuple[tuple[Ledger, str, Fraction], ...]
    held_ids: tuple[str, ...]
    coverage: CoverageReconciliation | None = None
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _ids(value: object) -> bool:
    return (
        type(value) is tuple
        and all(type(x) is str and bool(x) and x.strip() == x for x in value)
        and len(set(value)) == len(value)
    )


def reconcile_bess_producers(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    plan: ProducerPlan,
    mode: str = SYNTHETIC_ONLY,
    coverage: CoveragePlan | None = None,
) -> ProducerReconciliation:
    """Execute landed producers on identical admitted A01 input.

    Every synthetic line belongs to the bounded shared-BESS population. Only
    physical CAPEX is transformed in the separate escalation view. Held lines
    must be explicitly enumerated and excluded from both producer outputs.
    An optional independent A06 plan binds the actual allocation inputs once;
    escalation and owner shares are non-additive views, not new consumption.
    Caller provenance/plan authorship is not independently authenticated.
    """
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals, mode=mode
    )
    if (
        type(plan) is not ProducerPlan
        or plan.register_sha256 != admitted.manifest_sha256
        or not _ids(plan.allocation_ids)
        or not plan.allocation_ids
        or not _ids(plan.escalation_ids)
        or not plan.escalation_ids
        or not _ids(plan.held_ids)
    ):
        raise ValueError("exact independent producer plan required")
    lines = {x.line_id: x for x in register.lines}
    allocated = set(plan.allocation_ids)
    escalated = set(plan.escalation_ids)
    held = set(plan.held_ids)
    if (
        allocated & held
        or allocated | held != set(lines)
        or held != {x.line_id for x in register.lines if x.status is CostStatus.HELD}
        or escalated
        != {key for key in allocated if lines[key].ledger is Ledger.PHYSICAL_CAPEX}
    ):
        raise ValueError(
            "closed native population and CAPEX transformation scope required"
        )
    if any(lines[key].physical_asset_id != plan.asset_id for key in allocated):
        raise ValueError("bounded single shared asset required")
    allocation = preview_ann_c_bess_allocation(
        register,
        source_bytes=source_bytes,
        approvals=approvals,
        asset_identity=plan.asset_id,
        owners=plan.owners,
        expected_line_ids=plan.allocation_ids,
        mode=mode,
    )
    escalation = preview_escalation(
        register,
        source_bytes=source_bytes,
        approvals=approvals,
        asset_id=plan.asset_id,
        expected_line_ids=plan.escalation_ids,
        spec=plan.escalation_spec,
    )
    if (
        type(allocation) is not AnnCBessAllocationPreview
        or type(escalation) is not EscalationPreview
        or allocation.register_manifest_sha256 != admitted.manifest_sha256
        or escalation.manifest_sha256 != admitted.manifest_sha256
        or allocation.finance_eligible is not False
        or escalation.finance_eligible is not False
        or allocation.asset_identity != plan.asset_id
        or allocation.owners != plan.owners
        or escalation.asset_id != plan.asset_id
        or escalation.spec != plan.escalation_spec
    ):
        raise ValueError("producer subject or non-reliance mismatch")
    if (
        not _ids(tuple(r.line_id for r in allocation.rows))
        or {r.line_id for r in allocation.rows} != allocated
        or not _ids(tuple(r.line_id for r in escalation.rows))
        or {r.line_id for r in escalation.rows} != escalated
        or not _ids(allocation.excluded_line_ids)
        or set(allocation.excluded_line_ids) != held
        or not _ids(escalation.excluded_line_ids)
        or set(escalation.excluded_line_ids) != set(lines) - escalated
    ):
        raise ValueError("producer returned incorrect line population")
    totals: dict[tuple[Ledger, str], Fraction] = {}
    claims: list[ConsumptionClaim] = []
    for row in allocation.rows:
        line = lines[row.line_id]
        event = row.allocation.event
        if line.amount_native is None or line.currency is None:
            raise ValueError("native amount absent")
        amount = Fraction(line.amount_native)
        shares = dict(line.owner_allocations)
        if (
            row.line_sha256 != line_sha256(line)
            or row.package != line.package
            or row.ledger is not line.ledger
            or row.event_id != line.event_id
            or row.coverage_ids != line.coverage_ids
            or event.currency != line.currency
            or event.minor_units != amount * 100
            or event.settlement_date != line.event_date
            or event.settlement_identity != line.line_id
            or event.source != line.evidence.source_sha256
            or row.allocation.a_minor_units
            != amount * 100 * Fraction(shares[plan.owners[0]])
            or row.allocation.b_minor_units
            != amount * 100 * Fraction(shares[plan.owners[1]])
        ):
            raise ValueError("allocation returned inconsistent native input or shares")
        if coverage is not None:
            claims.append(
                ConsumptionClaim(
                    admitted.manifest_sha256,
                    row.line_id,
                    row.line_sha256,
                    BESS_PRODUCER_CONSUMER,
                    event.currency,
                    line.amount_native,
                )
            )
        key = (line.ledger, line.currency)
        totals[key] = totals.get(key, Fraction()) + amount
    for transformed in escalation.rows:
        line = lines[transformed.line_id]
        if (
            line.amount_native is None
            or transformed.line_sha256 != line_sha256(line)
            or transformed.event_date != line.event_date
            or transformed.currency != line.currency
            or transformed.original_native != Fraction(line.amount_native)
            or not isfinite(transformed.canonical_factor)
            or transformed.canonical_factor <= 0
            or not isfinite(transformed.preview_native)
            or not isclose(
                transformed.preview_native,
                float(transformed.original_native) * transformed.canonical_factor,
                rel_tol=1e-12,
                abs_tol=0.0,
            )
        ):
            raise ValueError("escalation returned inconsistent input or transform")
    reconciled = (
        reconcile_ann_c_coverage(
            register,
            source_bytes=source_bytes,
            approvals=approvals,
            plan=coverage,
            claims=tuple(claims),
        )
        if coverage is not None
        else None
    )
    return ProducerReconciliation(
        admitted.manifest_sha256,
        plan,
        allocation,
        escalation,
        tuple(
            (ledger, currency, amount)
            for (ledger, currency), amount in sorted(
                totals.items(), key=lambda item: (item[0][0].value, item[0][1])
            )
        ),
        tuple(sorted(held)),
        reconciled,
    )
