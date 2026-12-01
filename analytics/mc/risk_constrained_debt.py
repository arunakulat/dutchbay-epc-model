"""Empirical finite-lattice debt selection over admitted fixed-financing observations.

This opt-in kernel does not reconstruct schedules, generate drivers or certify risk.
The caller must independently admit actual committed-financing results and sampling
lineage. An empirical optimum is not a continuous optimum or lender approval.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from typing import Sequence

import numpy as np
from scipy.stats import beta

from analytics.core.covenant_breach import prob_breach


def _label(x: str) -> bool:
    return isinstance(x, str) and bool(x.strip()) and x == x.strip()


def _digest(x: str) -> bool:
    return (
        isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdef" for c in x)
    )


def _finite(x: float) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise ValueError("numeric observation required")
    try:
        result = float(x)
    except OverflowError as exc:
        raise ValueError("finite observation required") from exc
    if not math.isfinite(result):
        raise ValueError("finite observation required")
    return result


@dataclass(frozen=True)
class Driver:
    name: str
    unit: str
    transformation: str


@dataclass(frozen=True)
class Realization:
    identity: str
    drivers: tuple[float, ...]


@dataclass(frozen=True)
class Cohort:
    """Realized values, ordered row identities and declared stream provenance."""

    columns: tuple[Driver, ...]
    rows: tuple[Realization, ...]
    distribution_digest: str
    stream_identity: str
    sampling_design: str

    def identity(self) -> str:
        if (
            not isinstance(self.columns, tuple)
            or not self.columns
            or len({c.name for c in self.columns}) != len(self.columns)
            or any(
                not all(_label(v) for v in (c.name, c.unit, c.transformation))
                for c in self.columns
            )
            or not _digest(self.distribution_digest)
            or not _label(self.stream_identity)
            or self.sampling_design not in ("iid", "lhs", "sobol")
            or not isinstance(self.rows, tuple)
            or not self.rows
            or len({r.identity for r in self.rows}) != len(self.rows)
            or any(
                not _label(r.identity)
                or not isinstance(r.drivers, tuple)
                or len(r.drivers) != len(self.columns)
                for r in self.rows
            )
        ):
            raise ValueError("invalid cohort metadata or realization identities")
        payload = [
            "risk-debt-cohort-v1",
            [(c.name, c.unit, c.transformation) for c in self.columns],
            self.distribution_digest,
            self.stream_identity,
            self.sampling_design,
            [(r.identity, [_finite(v) for v in r.drivers]) for r in self.rows],
        ]
        return hashlib.sha256(
            json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Candidate:
    key: str
    debt_usd_cents: int
    schedule_digest: str
    cohort_digest: str
    # Each value must be minimum DSCR over all positive-service periods from
    # an independently admitted committed-interest CFADS evaluation.
    observations: tuple[tuple[str, float], ...]
    toy_count: int


@dataclass(frozen=True)
class Constraint:
    dscr_floor: float
    maximum_breach_fraction: Fraction

    def validate(self) -> None:
        if (
            _finite(self.dscr_floor) <= 0
            or not isinstance(self.maximum_breach_fraction, Fraction)
            or not 0 <= self.maximum_breach_fraction <= 1
        ):
            raise ValueError("positive floor and exact risk fraction in [0,1] required")


@dataclass(frozen=True)
class Score:
    candidate: Candidate
    breaches: int
    n: int
    feasible: bool

    @property
    def empirical_risk(self) -> Fraction:
        return Fraction(self.breaches, self.n)


@dataclass(frozen=True)
class Selection:
    cohort_digest: str
    constraint: Constraint
    selected: Score | None
    scores: tuple[Score, ...]


def assess(cohort: Cohort, candidate: Candidate, constraint: Constraint) -> Score:
    """Refuse incomplete, foreign, nonfinite or toy populations."""
    constraint.validate()
    if (
        not _label(candidate.key)
        or type(candidate.debt_usd_cents) is not int
        or candidate.debt_usd_cents <= 0
        or not _digest(candidate.schedule_digest)
        or candidate.cohort_digest != cohort.identity()
        or type(candidate.toy_count) is not int
        or candidate.toy_count != 0
        or not isinstance(candidate.observations, tuple)
        or any(not isinstance(r, tuple) or len(r) != 2 for r in candidate.observations)
        or tuple(i for i, _ in candidate.observations)
        != tuple(r.identity for r in cohort.rows)
    ):
        raise ValueError("invalid candidate schedule, debt or complete cohort binding")
    values = np.asarray([_finite(v) for _, v in candidate.observations])
    n = len(values)
    # Canonical noise policy; reconstruct integral count from mean of booleans.
    count = round(prob_breach(values, constraint.dscr_floor) * n)
    return Score(
        candidate, count, n, Fraction(count, n) <= constraint.maximum_breach_fraction
    )


def select(
    cohort: Cohort, candidates: Sequence[Candidate], constraint: Constraint
) -> Selection:
    """Exhaustive declared finite lattice; reject duplicate candidate identities."""
    if (
        not candidates
        or len({c.key for c in candidates}) != len(candidates)
        or len({c.schedule_digest for c in candidates}) != len(candidates)
    ):
        raise ValueError("empty or duplicate candidate lattice")
    scores = tuple(assess(cohort, c, constraint) for c in candidates)
    feasible = [s for s in scores if s.feasible]
    chosen = (
        min(feasible, key=lambda s: (-s.candidate.debt_usd_cents, s.candidate.key))
        if feasible
        else None
    )
    return Selection(cohort.identity(), constraint, chosen, scores)


def iid_upper_bound(breaches: int, n: int, confidence: float) -> float:
    """One-sided Clopper-Pearson upper limit, conditional on genuine IID trials."""
    if (
        type(breaches) is not int
        or type(n) is not int
        or n <= 0
        or not 0 <= breaches <= n
        or not 0 < _finite(confidence) < 1
    ):
        raise ValueError("invalid binomial arguments")
    if breaches == n:
        return 1.0
    bound = float(beta.ppf(confidence, breaches + 1, n - breaches))
    if not math.isfinite(bound):
        raise ValueError("undefined binomial bound")
    return bound


@dataclass(frozen=True)
class Holdout:
    score: Score
    confidence: float
    upper_bound: float
    passes_bound: bool


def validate_frozen(
    selection_cohort: Cohort,
    selection: Selection,
    holdout_cohort: Cohort,
    observation: Candidate,
    *,
    confidence: float,
) -> Holdout:
    """Check frozen selection on declared IID holdout; no independence attestation."""
    # Recompute selection; do not trust a caller-constructed selected score.
    if (
        selection
        != select(
            selection_cohort,
            [s.candidate for s in selection.scores],
            selection.constraint,
        )
        or selection.selected is None
    ):
        raise ValueError("invalid or infeasible frozen selection")
    selected = selection.selected.candidate
    if (
        holdout_cohort.sampling_design != "iid"
        or selection_cohort.columns != holdout_cohort.columns
        or selection_cohort.distribution_digest != holdout_cohort.distribution_digest
        or selection_cohort.stream_identity == holdout_cohort.stream_identity
        or {r.identity for r in selection_cohort.rows}
        & {r.identity for r in holdout_cohort.rows}
        or Counter(r.drivers for r in selection_cohort.rows)
        == Counter(r.drivers for r in holdout_cohort.rows)
        or (observation.key, observation.debt_usd_cents, observation.schedule_digest)
        != (selected.key, selected.debt_usd_cents, selected.schedule_digest)
    ):
        raise ValueError("holdout design, lineage or frozen schedule mismatch")
    score = assess(holdout_cohort, observation, selection.constraint)
    bound = iid_upper_bound(score.breaches, score.n, confidence)
    return Holdout(
        score,
        confidence,
        bound,
        Fraction.from_float(bound) <= selection.constraint.maximum_breach_fraction,
    )
