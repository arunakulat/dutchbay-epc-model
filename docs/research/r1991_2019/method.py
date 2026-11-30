"""Source-independent R04 reference oracle, not a production debt optimizer."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import numpy as np
from scipy.stats import beta

from analytics.core.covenant_breach import prob_breach


@dataclass(frozen=True)
class Trial:
    identity: str
    drivers: tuple[float, ...]


def number(x: float) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError("nonfinite or nonnumeric input")
    return float(x)


def population(rows: Sequence[Trial]) -> str:
    ids = [r.identity for r in rows]
    if not ids or len(set(ids)) != len(ids) or any(not i for i in ids):
        raise ValueError("invalid cohort identities")
    widths = {len(r.drivers) for r in rows}
    if len(widths) != 1 or 0 in widths:
        raise ValueError("inconsistent driver width")
    data = [(r.identity, [number(v) for v in r.drivers]) for r in rows]
    return hashlib.sha256(
        json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Candidate:
    key: str
    debt: float
    schedule_digest: str
    cohort_digest: str
    observations: tuple[tuple[str, float], ...]
    toy_count: int


@dataclass(frozen=True)
class Score:
    candidate: Candidate
    probability: float
    count: int
    feasible: bool


def assess(
    rows: Sequence[Trial], candidate: Candidate, floor: float, cap: float
) -> Score:
    floor, cap = number(floor), number(cap)
    if floor <= 0 or not 0 <= cap <= 1 or number(candidate.debt) < 0:
        raise ValueError("invalid declared constraint or debt")
    if (
        not candidate.key
        or len(candidate.schedule_digest) != 64
        or any(c not in "0123456789abcdef" for c in candidate.schedule_digest)
    ):
        raise ValueError("invalid schedule identity")
    if (
        type(candidate.toy_count) is not int
        or candidate.toy_count != 0
        or candidate.cohort_digest != population(rows)
    ):
        raise ValueError("candidate cohort or toy evaluation mismatch")
    if tuple(i for i, _ in candidate.observations) != tuple(r.identity for r in rows):
        raise ValueError("incomplete or reordered candidate cohort")
    vals = np.array([number(v) for _, v in candidate.observations])
    p = prob_breach(vals, floor)
    return Score(candidate, p, len(vals), p <= cap)


def select(
    rows: Sequence[Trial], candidates: Sequence[Candidate], floor: float, cap: float
) -> tuple[Score | None, tuple[Score, ...]]:
    if not candidates or len({c.key for c in candidates}) != len(candidates):
        raise ValueError("empty or duplicate candidate lattice")
    scores = tuple(assess(rows, c, floor, cap) for c in candidates)
    feasible = [s for s in scores if s.feasible]
    # Deterministic tie-breaker; no claim of a continuous/global optimum.
    return (
        (
            max(feasible, key=lambda s: (s.candidate.debt, s.candidate.key))
            if feasible
            else None
        ),
        scores,
    )


def iid_upper_bound(breaches: int, total: int, confidence: float) -> float:
    """One-sided exact binomial bound for a declared IID holdout ONLY."""
    if (
        type(breaches) is not int
        or type(total) is not int
        or total <= 0
        or not 0 <= breaches <= total
        or not 0 < number(confidence) < 1
    ):
        raise ValueError("invalid binomial inputs")
    if breaches == total:
        return 1.0
    return float(beta.ppf(confidence, breaches + 1, total - breaches))


def validate_frozen(
    selection_rows: Sequence[Trial],
    selected: Candidate,
    holdout_rows: Sequence[Trial],
    holdout: Candidate,
    *,
    floor: float,
    cap: float,
    confidence: float,
    sampling_design: str,
) -> tuple[Score, float, bool]:
    """Holdout independence is an explicit external assumption, not authenticated by a digest."""
    if sampling_design != "declared_iid_holdout":
        raise ValueError("binomial bound not licensed for this sampling design")
    if not assess(selection_rows, selected, floor, cap).feasible:
        raise ValueError("selection is not empirically feasible")
    if {r.identity for r in selection_rows} & {r.identity for r in holdout_rows}:
        raise ValueError("overlapping holdout identities")
    if population(selection_rows) == population(holdout_rows) or Counter(
        r.drivers for r in selection_rows
    ) == Counter(r.drivers for r in holdout_rows):
        raise ValueError("holdout reuses selection realizations")
    if (selected.key, selected.debt, selected.schedule_digest) != (
        holdout.key,
        holdout.debt,
        holdout.schedule_digest,
    ):
        raise ValueError("holdout schedule differs from frozen choice")
    result = assess(holdout_rows, holdout, floor, cap)
    k = round(result.probability * result.count)
    upper = iid_upper_bound(k, result.count, confidence)
    return result, upper, upper <= cap
