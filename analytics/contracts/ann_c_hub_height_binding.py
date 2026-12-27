"""Synthetic ANN-C physical-cost bindings to the canonical hub-height screen.

The screen consumes already-declared WBS and synthetic engineering checks;
it does not estimate quantities or authenticate actual engineering approvals.
"""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from fractions import Fraction
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    validate_ann_c_register,
)
from analytics.core.strict_validation import validate_dataclass_scalars
from wind_resource.hub_height_engineering import (
    ConstraintCheckRecord,
    CostCategory,
    EngineeringDisposition,
    HubHeightCandidateSpec,
    HubHeightEngineeringScreeningReport,
    NativeWbsLine,
    TurbineGeometry,
    screen_hub_height_candidates,
)


@dataclass(frozen=True)
class HubHeightCostScope:
    """Expected WBS scope and price-basis metadata for hub-height screening."""

    package: int
    asset_id: str
    component_id: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class HubHeightBindingPlan:
    """Screening plan binding candidate layouts to A01 cost registers."""

    candidates: tuple[tuple[str, str], ...]
    baseline_id: str
    event_year: int
    price_vintage: date
    price_basis_id: str
    expected_scope: tuple[HubHeightCostScope, ...]
    expected_turbines: tuple[str, ...]
    expected_groups: tuple[str, ...]
    datum_id: str
    external_keys: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class SyntheticHubHeightInput:
    """Synthetic candidate input combining A01 cost lines and engineering geometry."""

    candidate_id: str
    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]
    geometries: tuple[TurbineGeometry, ...]
    checks: tuple[ConstraintCheckRecord, ...]
    engineering_sources: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class HubHeightBindingResult:
    """Non-reliant screening result with verified native cost deltas."""

    plan: HubHeightBindingPlan
    candidate_line_hashes: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]
    report: HubHeightEngineeringScreeningReport
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def synthetic_engineering_bytes(
    record: TurbineGeometry | ConstraintCheckRecord,
) -> bytes:
    """Exact fixture-only payload, not a signed engineering certificate."""
    if type(record) not in (TurbineGeometry, ConstraintCheckRecord):
        raise ValueError("exact engineering record required")
    payload = asdict(record)
    del payload["evidence_id"]
    return json.dumps(
        {"kind": type(record).__name__, "synthetic_only": True, "record": payload},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def _label(x: object) -> bool:
    return type(x) is str and bool(x) and x.strip() == x


def bind_hub_height_candidates(
    plan: HubHeightBindingPlan,
    candidates: tuple[SyntheticHubHeightInput, ...],
) -> HubHeightBindingResult:
    """Bind synthetic A01 cost registers to hub-height engineering screening."""
    if (
        type(plan) is not HubHeightBindingPlan
        or type(plan.candidates) is not tuple
        or len(plan.candidates) < 2
        or any(
            type(p) is not tuple or len(p) != 2 or not all(_label(x) for x in p)
            for p in plan.candidates
        )
        or len({k for k, _ in plan.candidates}) != len(plan.candidates)
        or type(plan.event_year) is not int
        or not 1 <= plan.event_year <= 9999
        or type(plan.price_vintage) is not date
        or not _label(plan.price_basis_id)
        or type(plan.expected_scope) is not tuple
        or not plan.expected_scope
        or any(
            type(x) is not HubHeightCostScope
            or type(x.package) is not int
            or not 1 <= x.package <= 5
            or not _label(x.asset_id)
            or not _label(x.component_id)
            for x in plan.expected_scope
        )
    ):
        raise ValueError(
            "explicit synthetic candidate and physical package plan required"
        )
    expected = {(x.asset_id, x.component_id): x.package for x in plan.expected_scope}
    if len(expected) != len(plan.expected_scope):
        raise ValueError("duplicate physical package scope")
    manifests = dict(plan.candidates)
    if (
        plan.baseline_id not in manifests
        or type(candidates) is not tuple
        or any(type(x) is not SyntheticHubHeightInput for x in candidates)
        or len(candidates) != len(manifests)
        or {x.candidate_id for x in candidates} != set(manifests)
    ):
        raise ValueError("candidate population mismatch")
    specs = []
    receipts = []
    totals: dict[str, dict[str, Fraction]] = {}
    for item in candidates:
        admitted = validate_ann_c_register(
            item.register, source_bytes=item.source_bytes, approvals=item.approvals
        )
        if admitted.manifest_sha256 != manifests[item.candidate_id]:
            raise ValueError("candidate manifest mismatch")
        if (
            admitted.finance_eligible is not False
            or admitted.held_count != 0
            or len(item.register.lines) != len(expected)
            or len(admitted.synthetic_native_wbs) != len(expected)
        ):
            raise ValueError("closed priced physical scope required; held is not zero")
        native: list[NativeWbsLine] = []
        seen = set()
        native_by_id = {r.line_id: r for r in admitted.synthetic_native_wbs}
        for line in item.register.lines:
            key = (line.physical_asset_id, line.component_id)
            if (
                key in seen
                or expected.get(key) != line.package
                or line.status is not CostStatus.SYNTHETIC
                or line.ledger is not Ledger.PHYSICAL_CAPEX
                or line.event_year != plan.event_year
                or line.price_vintage_date != plan.price_vintage
                or line.price_basis_id != plan.price_basis_id
            ):
                raise ValueError("physical package, event or basis mismatch")
            seen.add(key)
            native.append(native_by_id[line.line_id].native_wbs)
        if seen != set(expected):
            raise ValueError("incomplete physical scope")
        if type(item.geometries) is not tuple or type(item.checks) is not tuple:
            raise ValueError("explicit engineering tuple required")
        engineering_ids: set[str] = set()
        for record in (*item.geometries, *item.checks):
            if not isinstance(record, (TurbineGeometry, ConstraintCheckRecord)):
                raise ValueError("invalid engineering record")
            payload = synthetic_engineering_bytes(record)
            source_id = hashlib.sha256(payload).hexdigest()
            if (
                record.evidence_id != source_id
                or item.engineering_sources.get(source_id) != payload
            ):
                raise ValueError("synthetic engineering evidence mismatch")
            engineering_ids.add(source_id)
        if set(item.engineering_sources) != engineering_ids:
            raise ValueError("unexpected engineering evidence")
        specs.append(
            HubHeightCandidateSpec(
                item.candidate_id, item.geometries, item.checks, tuple(native)
            )
        )
        receipts.append(
            (
                item.candidate_id,
                tuple(
                    (r.line_id, r.line_sha256) for r in admitted.synthetic_native_wbs
                ),
            )
        )
        sums: dict[str, Fraction] = {}
        for n in native:
            sums[n.currency] = sums.get(n.currency, Fraction()) + Fraction(n.amount)
        totals[item.candidate_id] = sums
    report = screen_hub_height_candidates(
        candidates=tuple(specs),
        baseline_candidate_id=plan.baseline_id,
        expected_turbines=plan.expected_turbines,
        expected_groups=plan.expected_groups,
        datum_id=plan.datum_id,
        required_external_keys=plan.external_keys,
        expected_wbs_scope=tuple((a, c, CostCategory.CAPEX) for a, c in expected),
        price_basis_id=plan.price_basis_id,
        price_vintage_date=plan.price_vintage.isoformat(),
    )
    if (
        type(report) is not HubHeightEngineeringScreeningReport
        or report.finance_eligible is not False
        or report.certification_claim is not False
        or report.evidence_grade != "SCREENING_ONLY"
        or report.baseline_candidate_id != plan.baseline_id
        or report.datum_id != plan.datum_id
        or report.price_basis_id != plan.price_basis_id
        or report.price_vintage_date != plan.price_vintage.isoformat()
        or len(report.evaluations) != len(manifests)
        or {r.candidate_id for r in report.evaluations} != set(manifests)
    ):
        raise ValueError("engineering producer subject mismatch")
    dispositions = {x.candidate_id: x.disposition for x in report.evaluations}
    for ids, disposition in (
        (report.feasible_candidate_ids, EngineeringDisposition.PASS),
        (report.failed_candidate_ids, EngineeringDisposition.FAIL),
        (report.blocked_candidate_ids, EngineeringDisposition.BLOCKED),
    ):
        if len(ids) != len(set(ids)) or set(ids) != {
            k for k, v in dispositions.items() if v is disposition
        }:
            raise ValueError("engineering disposition population mismatch")
    if report.complete != (
        not report.blocked_candidate_ids
    ) or report.optimum_selection_allowed != (
        report.complete and bool(report.feasible_candidate_ids)
    ):
        raise ValueError("screen completeness mismatch")
    for ev in report.evaluations:
        baseline = totals[plan.baseline_id]
        current = totals[ev.candidate_id]
        delta = ev.wbs_reconciliation
        if (
            ev.is_baseline != (ev.candidate_id == plan.baseline_id)
            or ev.excluded != (ev.disposition is not EngineeringDisposition.PASS)
            or ev.engineering.candidate_id != ev.candidate_id
            or ev.engineering.disposition is not ev.disposition
            or ev.engineering.finance_eligible is not False
            or ev.engineering.certification_claim is not False
            or delta.conservation_verified is not True
            or delta.line_count != len(expected)
            or len(delta.deltas) != len(current)
            or {d.currency for d in delta.deltas} != set(current)
            or set(baseline) != set(current)
            or any(
                d.cost_category is not CostCategory.CAPEX
                or Fraction(d.baseline_amount) != baseline[d.currency]
                or Fraction(d.candidate_amount) != current[d.currency]
                or Fraction(d.delta_amount)
                != current[d.currency] - baseline[d.currency]
                for d in delta.deltas
            )
        ):
            raise ValueError("engineering native cost reconciliation mismatch")
    return HubHeightBindingResult(plan, tuple(receipts), report)
