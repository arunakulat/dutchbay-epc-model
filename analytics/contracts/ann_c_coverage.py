"""Synthetic ANN-C cross-consumer coverage reconciliation.

Validates declared consumption claims against a separately authored closed
plan and the raw A01 register. Does not invoke producers, price costs, qualify
consumer semantics, or authorize financial execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars


@dataclass(frozen=True)
class CoverageAssignment:
    """One expected consuming destination, or an explicit held disposition."""

    line_id: str
    line_sha256: str
    consumer_id: str | None
    held_reason: str | None = None

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CoveragePlan:
    """Independent closed assignment population bound to one A01 register."""

    register_sha256: str
    assignments: tuple[CoverageAssignment, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ConsumptionClaim:
    """Declared native-input consumption, not proof of producer execution."""

    register_sha256: str
    line_id: str
    line_sha256: str
    consumer_id: str
    currency: str
    amount_native: Decimal

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class CoverageReconciliation:
    """Retain exact claims and held dispositions without pooling ledgers."""

    register_sha256: str
    assignments: tuple[CoverageAssignment, ...]
    claims: tuple[ConsumptionClaim, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _label(value: object) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


def reconcile_ann_c_coverage(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    plan: CoveragePlan,
    claims: tuple[ConsumptionClaim, ...],
) -> CoverageReconciliation:
    """Refuse omitted, duplicated, held, or inconsistent consumption claims.

    The caller must supply a genuinely independent scope plan. This contract
    checks its coverage and binding, not its authorship or domain correctness.
    Native claim amounts describe inputs, not escalated or converted outputs.
    """
    validated = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    manifest = validated.manifest_sha256
    if type(plan) is not CoveragePlan or plan.register_sha256 != manifest:
        raise ValueError("coverage plan register identity mismatch")
    if type(plan.assignments) is not tuple or type(claims) is not tuple:
        raise ValueError("exact assignment and claim tuples required")

    lines = {line.line_id: line for line in register.lines}
    hashes = {key: line_sha256(line) for key, line in lines.items()}
    assignments: dict[str, CoverageAssignment] = {}
    for assignment in plan.assignments:
        if type(assignment) is not CoverageAssignment or not _label(assignment.line_id):
            raise ValueError("invalid coverage assignment")
        key = assignment.line_id
        if key in assignments or key not in lines:
            raise ValueError("duplicate or unexpected coverage assignment")
        if assignment.line_sha256 != hashes[key]:
            raise ValueError("assignment line identity mismatch")
        if lines[key].status is CostStatus.HELD:
            if assignment.consumer_id is not None or not _label(assignment.held_reason):
                raise ValueError("held line requires unpriced disposition")
        elif not _label(assignment.consumer_id) or assignment.held_reason is not None:
            raise ValueError("synthetic line requires one consuming destination")
        assignments[key] = assignment
    if assignments.keys() != lines.keys():
        raise ValueError("coverage plan incomplete")

    seen: dict[str, ConsumptionClaim] = {}
    for claim in claims:
        if type(claim) is not ConsumptionClaim or not _label(claim.line_id):
            raise ValueError("invalid consumption claim")
        key = claim.line_id
        if key in seen or key not in lines:
            raise ValueError("duplicate or unexpected consumption claim")
        line = lines[key]
        if line.status is CostStatus.HELD:
            raise ValueError("held line cannot be consumed")
        if claim.register_sha256 != manifest or claim.line_sha256 != hashes[key]:
            raise ValueError("claim identity mismatch")
        if claim.consumer_id != assignments[key].consumer_id:
            raise ValueError("claim destination mismatch")
        if (
            type(claim.currency) is not str
            or claim.currency != line.currency
            or type(claim.amount_native) is not Decimal
            or not claim.amount_native.is_finite()
            or claim.amount_native != line.amount_native
        ):
            raise ValueError("claim native amount or currency mismatch")
        seen[key] = claim
    if seen.keys() != {
        key for key, line in lines.items() if line.status is CostStatus.SYNTHETIC
    }:
        raise ValueError("synthetic consumption incomplete")
    return CoverageReconciliation(
        manifest,
        tuple(assignments[key] for key in sorted(assignments)),
        tuple(seen[key] for key in sorted(seen)),
    )
