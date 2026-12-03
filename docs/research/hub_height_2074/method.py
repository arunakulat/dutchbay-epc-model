"""Source-independent, noncanonical hub-height candidate ranking contract.

The caller supplies evaluated metrics and engineering dispositions. This module
does not compute wind resource, loads, costs or financial returns, and cannot
qualify a physical design. All numeric quantities use the declared common basis.
"""

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import Callable


class Disposition(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class HeightOption:
    """Explicit discrete tower configuration for a turbine group."""

    group_id: str
    height_m: float
    evidence_id: str


@dataclass(frozen=True)
class Candidate:
    """One immutable complete configuration, including all turbine groups."""

    candidate_id: str
    heights: tuple[HeightOption, ...]


@dataclass(frozen=True)
class Basis:
    """Identity of common inputs and valuation basis, not evidence admission."""

    resource_id: str
    chronology_id: str
    valuation_id: str
    currency: str


@dataclass(frozen=True)
class Constraint:
    """Disposition of one required engineering or commercial condition."""

    constraint_id: str
    disposition: Disposition
    reason: str
    evidence_id: str


@dataclass(frozen=True)
class Metrics:
    """Comparable results supplied by an external evaluation gateway."""

    net_aep_gwh: float
    capex: float
    project_npv: float


@dataclass(frozen=True)
class Evaluation:
    """Candidate-bound evaluator response; missing metrics must stay missing."""

    candidate_id: str
    basis: Basis
    constraints: tuple[Constraint, ...]
    metrics: Metrics | None


@dataclass(frozen=True)
class RankedResult:
    """Ranked feasible evaluations and explicitly excluded evaluations.

    best is None when coverage is incomplete or no feasible candidate exists.
    Even a complete result is a conditional screening ranking, not a design
    approval or proof that unenumerated configurations are inferior.
    """

    ranked: tuple[Evaluation, ...]
    excluded: tuple[Evaluation, ...]
    baseline: Evaluation
    best: Evaluation | None
    complete: bool


def _nonempty(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a nonempty string")


def _finite(value: float, label: str, *, positive: bool = False) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or (positive and value <= 0)
    ):
        raise ValueError(f"{label} must be finite and valid")


def _unique(values: tuple[str, ...], label: str) -> set[str]:
    for value in values:
        _nonempty(value, label)
    result = set(values)
    if len(result) != len(values) or not result:
        raise ValueError(f"{label} must be unique and nonempty")
    return result


def rank_candidates(
    candidates: tuple[Candidate, ...],
    *,
    baseline_id: str,
    group_ids: tuple[str, ...],
    required_constraints: tuple[str, ...],
    basis: Basis,
    evaluate: Callable[[Candidate], Evaluation],
) -> RankedResult:
    """Evaluate a finite, explicit search set and rank by supplied project NPV.

    All required constraints must pass, with explicit evidence identifiers.
    Blocked evaluations prevent designation of a best candidate across the
    declared search set. Ties use candidate identity, not input order.
    """

    groups = _unique(group_ids, "group IDs")
    required = _unique(required_constraints, "required constraints")
    ids = _unique(tuple(c.candidate_id for c in candidates), "candidate IDs")
    if baseline_id not in ids:
        raise ValueError("baseline candidate missing")
    for label, value in (
        ("resource ID", basis.resource_id),
        ("chronology ID", basis.chronology_id),
        ("valuation ID", basis.valuation_id),
        ("currency", basis.currency),
    ):
        _nonempty(value, label)
    geometries: set[tuple[tuple[str, float], ...]] = set()
    for candidate in candidates:
        if (
            _unique(tuple(h.group_id for h in candidate.heights), "height groups")
            != groups
        ):
            raise ValueError("candidate must cover exactly the declared groups")
        for option in candidate.heights:
            _finite(option.height_m, "hub height", positive=True)
            _nonempty(option.evidence_id, "tower option evidence ID")
        geometry = tuple(sorted((h.group_id, h.height_m) for h in candidate.heights))
        if geometry in geometries:
            raise ValueError("duplicate candidate height configuration")
        geometries.add(geometry)
    feasible: list[Evaluation] = []
    excluded: list[Evaluation] = []
    by_id: dict[str, Evaluation] = {}
    blocked = False
    for candidate in sorted(candidates, key=lambda c: c.candidate_id):
        result = evaluate(candidate)
        if result.candidate_id != candidate.candidate_id or result.basis != basis:
            raise ValueError("evaluation identity or common basis mismatch")
        if (
            _unique(
                tuple(c.constraint_id for c in result.constraints), "constraint IDs"
            )
            != required
        ):
            raise ValueError("evaluation must disposition every required constraint")
        for constraint in result.constraints:
            if not isinstance(constraint.disposition, Disposition):
                raise ValueError("invalid constraint disposition")
            _nonempty(constraint.reason, "constraint reason")
            _nonempty(constraint.evidence_id, "constraint evidence ID")
        passes = all(c.disposition is Disposition.PASS for c in result.constraints)
        if result.metrics is not None:
            m = result.metrics
            _finite(m.net_aep_gwh, "net AEP")
            _finite(m.capex, "CAPEX")
            _finite(m.project_npv, "project NPV")
            if m.net_aep_gwh < 0 or m.capex < 0:
                raise ValueError("negative AEP or CAPEX")
        if passes and result.metrics is None:
            raise ValueError("eligible candidate has no comparable metrics")
        if passes:
            feasible.append(result)
        else:
            excluded.append(result)
        # A proven failure removes the candidate even if another check is blocked.
        if not any(c.disposition is Disposition.FAIL for c in result.constraints):
            blocked |= any(
                c.disposition is Disposition.BLOCKED for c in result.constraints
            )
        by_id[candidate.candidate_id] = result

    def ranking_key(result: Evaluation) -> tuple[float, str]:
        if result.metrics is None:
            raise ValueError("ranked candidate missing metrics")
        return (-result.metrics.project_npv, result.candidate_id)

    ranked = tuple(sorted(feasible, key=ranking_key))
    return RankedResult(
        ranked=ranked,
        excluded=tuple(excluded),
        baseline=by_id[baseline_id],
        best=ranked[0] if ranked and not blocked else None,
        complete=not blocked,
    )
