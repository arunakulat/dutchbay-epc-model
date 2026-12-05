"""HH04b1 research consumer of the pending committed paired-risk receipt.

No Monte Carlo producer, source admission, consolidated cashflow calculation,
or canonical project optimization. Expected identities must be bound upstream
independently of the receipt; a digest is not evidence authentication.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from math import isclose, isfinite
from typing import Any, Literal

import numpy as np

from analytics.core.covenant_breach import prob_breach
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.sensitivity.optimizer import ObjectiveSpec, ParetoPoint, pareto_frontier


@dataclass(frozen=True)
class Expected:
    """Separately bound identities for one candidate's exact paired evaluation."""

    population: str
    scenarios: tuple[str, str]
    schedules: tuple[str, str]
    receipt: str
    trials: tuple[tuple[str, str], ...]
    floors: tuple[float, float]


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    valuation_basis: str
    realization_basis: str
    engineering_status: Literal["pass", "fail", "blocked"]
    engineering_evidence: str
    consolidated_npv_usd: float | None = None
    npv_evidence: str | None = None
    expected: Expected | None = None
    receipt: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Risk:
    n: int
    a: int
    b: int
    union: int
    intersection: int

    @property
    def union_fraction(self) -> float:
        return self.union / self.n


@dataclass(frozen=True)
class Score:
    candidate_id: str
    npv_usd: float
    risk: Risk
    receipt_sha256: str


@dataclass(frozen=True)
class Screen:
    scores: tuple[Score, ...]
    rejected: tuple[str, ...]
    blocked: tuple[str, ...]
    frontier: tuple[str, ...]
    best: str | None
    complete: bool


def _id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {label}")
    return value


def _digest(value: Any) -> str:
    result = _id(value, "digest")
    if len(result) != 64 or any(c not in "0123456789abcdef" for c in result):
        raise ValueError("invalid digest")
    return result


def _number(value: Any, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ValueError(f"invalid {label}")
    return float(value)


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"missing {label}")
    return value


def _same(value: Any, expected: float, label: str) -> None:
    if not isclose(_number(value, label), expected, rel_tol=1e-10, abs_tol=1e-12):
        raise ValueError(f"{label} mismatch")


def _array(value: Any, label: str) -> tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"missing {label}")
    return tuple(value)


def verify_receipt(receipt: Mapping[str, Any], expected: Expected) -> Risk:
    """Check serialized receipt against independent exact expected identities."""
    for value in (
        expected.population,
        expected.receipt,
        *expected.scenarios,
        *expected.schedules,
    ):
        _digest(value)
    if (
        len(expected.scenarios) != 2
        or len(expected.schedules) != 2
        or len(expected.floors) != 2
        or not all(_number(f, "covenant floor") > 0 for f in expected.floors)
        or not expected.trials
        or any(len(pair) != 2 for pair in expected.trials)
    ):
        raise ValueError("invalid expected paired identity or floors")
    flat_ids = tuple(_digest(i) for pair in expected.trials for i in pair)
    if len(set(flat_ids)) != len(flat_ids):
        raise ValueError("duplicate expected trial identity")
    actual_hash = _digest(receipt.get("receipt_sha256"))
    body = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    calculated = hashlib.sha256(
        json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    if actual_hash != expected.receipt or actual_hash != calculated:
        raise ValueError("receipt digest mismatch")
    if (
        receipt.get("schema") != "joint-spv-committed-v1"
        or receipt.get("basis") != "committed_model_usd_equivalent"
        or receipt.get("population_identity") != expected.population
        or _array(receipt.get("scenario_digests"), "scenarios") != expected.scenarios
        or _array(receipt.get("schedule_digests"), "schedules") != expected.schedules
        or receipt.get("downside_basis")
        != "minimum_entity_dscr_over_own_floor_not_pooled_cashflow"
        or receipt.get("non_reliance_notice") != F5_NON_RELIANCE_NOTICE
    ):
        raise ValueError("receipt basis or identity mismatch")
    floors = _array(receipt.get("floors"), "floors")
    if len(floors) != 2:
        raise ValueError("floor coverage mismatch")
    for a, b in zip(floors, expected.floors, strict=True):
        _same(a, b, "covenant floor")
    rows = _array(receipt.get("rows"), "paired rows")
    if len(rows) != len(expected.trials):
        raise ValueError("incomplete paired trial coverage")
    xs: list[float] = []
    ys: list[float] = []
    for index, (raw, identities) in enumerate(zip(rows, expected.trials, strict=True)):
        row = _mapping(raw, "paired row")
        if (
            type(row.get("index")) is not int
            or row["index"] != index
            or (row.get("a_trial_identity"), row.get("b_trial_identity")) != identities
        ):
            raise ValueError("paired trial identity or order mismatch")
        a = _number(row.get("a_min_dscr"), "A DSCR")
        b = _number(row.get("b_min_dscr"), "B DSCR")
        xs.append(a)
        ys.append(b)
        _same(
            row.get("weakest_normalized_dscr"),
            min(a / expected.floors[0], b / expected.floors[1]),
            "normalized headroom",
        )
    # Use the canonical noise-tolerant breach definition, including floor pins.
    a_flags = tuple(bool(prob_breach(np.array([v]), expected.floors[0])) for v in xs)
    b_flags = tuple(bool(prob_breach(np.array([v]), expected.floors[1])) for v in ys)
    risk = Risk(
        len(rows),
        sum(a_flags),
        sum(b_flags),
        sum(a or b for a, b in zip(a_flags, b_flags, strict=True)),
        sum(a and b for a, b in zip(a_flags, b_flags, strict=True)),
    )
    counts = _mapping(receipt.get("counts"), "counts")
    probabilities = _mapping(receipt.get("empirical_probabilities"), "probabilities")
    for k, n in (
        ("n", risk.n),
        ("a", risk.a),
        ("b", risk.b),
        ("union", risk.union),
        ("intersection", risk.intersection),
    ):
        if type(counts.get(k)) is not int or counts[k] != n:
            raise ValueError("paired count mismatch")
        if k != "n":
            _same(probabilities.get(k), n / risk.n, "empirical probability")
    weakest = np.minimum(
        np.array(xs) / expected.floors[0], np.array(ys) / expected.floors[1]
    )
    quantiles = _mapping(receipt.get("weakest_normalized_dscr_quantiles"), "quantiles")
    for q in (0.05, 0.1, 0.5):
        _same(
            quantiles.get(str(q)), float(np.quantile(weakest, q)), "headroom quantile"
        )
    return risk


def screen(
    candidates: tuple[Candidate, ...],
    *,
    expected_candidates: tuple[str, ...],
    valuation_basis: str,
    realization_basis: str,
    trial_count: int,
    floors: tuple[float, float],
    max_union_fraction: float,
) -> Screen:
    """Only rank a complete comparable finite set; any blocked case withholds best.

    A common realization identity is a caller-bound prerequisite, not proof of
    matched actual driver matrices. The upstream producer must establish that.
    """
    _id(valuation_basis, "valuation basis")
    _digest(realization_basis)
    ids = tuple(_id(c.candidate_id, "candidate ID") for c in candidates)
    if (
        not expected_candidates
        or len(set(expected_candidates)) != len(expected_candidates)
        or len(set(ids)) != len(ids)
        or set(ids) != set(expected_candidates)
    ):
        raise ValueError("incomplete or duplicate candidate population")
    if type(trial_count) is not int or trial_count <= 0:
        raise ValueError("invalid trial count")
    if len(floors) != 2 or not all(_number(f, "floor") > 0 for f in floors):
        raise ValueError("invalid floors")
    if not 0 <= _number(max_union_fraction, "risk ceiling") <= 1:
        raise ValueError("invalid risk ceiling")
    scores: list[Score] = []
    rejected: list[str] = []
    blocked: list[str] = []
    for c in sorted(candidates, key=lambda x: x.candidate_id):
        if (c.valuation_basis, c.realization_basis) != (
            valuation_basis,
            realization_basis,
        ):
            raise ValueError("incomparable valuation or realization basis")
        _id(c.engineering_evidence, "engineering disposition evidence")
        if c.engineering_status == "fail":
            rejected.append(c.candidate_id)
            continue
        if c.engineering_status == "blocked":
            blocked.append(c.candidate_id)
            continue
        if c.engineering_status != "pass":
            raise ValueError("invalid engineering disposition")
        if c.expected is None or c.receipt is None:
            raise ValueError("missing committed paired receipt")
        if len(c.expected.trials) != trial_count or c.expected.floors != floors:
            raise ValueError("incomparable trial coverage or floors")
        risk = verify_receipt(c.receipt, c.expected)
        npv = _number(c.consolidated_npv_usd, "consolidated NPV")
        _id(c.npv_evidence, "consolidated cashflow valuation evidence")
        score = Score(c.candidate_id, npv, risk, c.expected.receipt)
        scores.append(score)
        if risk.union_fraction > max_union_fraction:
            rejected.append(c.candidate_id)
    eligible = [s for s in scores if s.candidate_id not in rejected]
    points = [
        ParetoPoint(
            s.candidate_id, {}, {"npv": s.npv_usd, "union": s.risk.union_fraction}, {}
        )
        for s in eligible
    ]
    frontier = pareto_frontier(
        points, (ObjectiveSpec("npv", "max"), ObjectiveSpec("union", "min"))
    )
    ordered = tuple(
        p.label
        for p in sorted(
            frontier,
            key=lambda p: (-p.objectives["npv"], p.objectives["union"], p.label),
        )
    )
    return Screen(
        tuple(scores),
        tuple(sorted(rejected)),
        tuple(blocked),
        ordered,
        ordered[0] if ordered and not blocked else None,
        not blocked,
    )
