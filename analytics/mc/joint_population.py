"""Opt-in paired realized-driver population contract; not calibrated valuation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal, Sequence

import numpy as np
from numpy.typing import NDArray

from analytics.mc.correlation import CorrelationSpec, apply_correlation_structure

Entity = Literal["A", "B"]
Owner = Literal["A", "B", "shared"]


def _identity(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _label(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


@dataclass(frozen=True)
class Driver:
    name: str
    owner: Owner
    unit: str
    transformation: str
    source: str


@dataclass(frozen=True)
class Binding:
    entity: Entity
    scenario_digest: str
    fields: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Trial:
    index: int
    identity: str
    overrides: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class Population:
    identity: str
    columns: tuple[Driver, ...]
    rows: tuple[tuple[float, ...], ...]
    bindings: tuple[Binding, ...]
    source: str

    def trials(self, entity: Entity) -> tuple[Trial, ...]:
        matches = [b for b in self.bindings if b.entity == entity]
        if len(matches) != 1:
            raise ValueError("unknown or ambiguous entity")
        binding = matches[0]
        indices = {c.name: i for i, c in enumerate(self.columns)}
        return tuple(
            Trial(
                i,
                _identity([self.identity, entity, binding.scenario_digest, i]),
                tuple((field, row[indices[name]]) for field, name in binding.fields),
            )
            for i, row in enumerate(self.rows)
        )


def bind_population(
    samples: NDArray[np.float64],
    columns: Sequence[Driver],
    bindings: Sequence[Binding],
    *,
    source: str,
) -> Population:
    """Bind one realized matrix; source is provenance, not authentication."""
    matrix = np.asarray(samples)
    cols = tuple(columns)
    names = [c.name for c in cols]
    if (
        not _label(source)
        or matrix.ndim != 2
        or not matrix.shape[0]
        or not cols
        or matrix.shape[1] != len(cols)
        or matrix.dtype.kind != "f"
        or matrix.dtype.itemsize > 8
        or not np.isfinite(matrix).all()
    ):
        raise ValueError("invalid realized driver matrix or source")
    if len(set(names)) != len(names) or any(
        c.owner not in ("A", "B", "shared")
        or not all(_label(s) for s in (c.name, c.unit, c.transformation, c.source))
        for c in cols
    ):
        raise ValueError("invalid driver ownership or metadata")
    if len(bindings) != 2 or {b.entity for b in bindings} != {"A", "B"}:
        raise ValueError("exactly two distinct entity bindings required")
    ownership = {c.name: c.owner for c in cols}
    used: dict[str, set[str]] = {name: set() for name in names}
    normalized: list[Binding] = []
    for b in bindings:
        if (
            len(b.scenario_digest) != 64
            or any(c not in "0123456789abcdef" for c in b.scenario_digest)
            or not b.fields
            or len({f for f, _ in b.fields}) != len(b.fields)
            or len({n for _, n in b.fields}) != len(b.fields)
        ):
            raise ValueError("invalid scenario digest or ambiguous field mapping")
        for field, name in b.fields:
            if not _label(field) or ownership.get(name) not in ("shared", b.entity):
                raise ValueError("unknown or cross-owner driver mapping")
            used[name].add(b.entity)
        normalized.append(Binding(b.entity, b.scenario_digest, tuple(sorted(b.fields))))
    for c in cols:
        expected = {"A", "B"} if c.owner == "shared" else {c.owner}
        if used[c.name] != expected:
            raise ValueError("unbound or partially shared driver")
    rows = tuple(tuple(float(v) for v in row) for row in matrix)
    ordered = tuple(sorted(normalized, key=lambda b: b.entity))
    digest = _identity(
        [
            "joint-realized-v1",
            source,
            [(c.name, c.owner, c.unit, c.transformation, c.source) for c in cols],
            rows,
            [(b.entity, b.scenario_digest, b.fields) for b in ordered],
        ]
    )
    return Population(digest, cols, rows, ordered, source)


def correlate(
    samples: NDArray[np.float64],
    target: NDArray[np.float64],
    *,
    seed: int,
    method: str,
) -> NDArray[np.float64]:
    """Reuse canonical rank reordering; no repair or singular shared factors."""
    x, t = np.asarray(samples), np.asarray(target)
    if (
        type(seed) is not int
        or seed < 0
        or x.ndim != 2
        or not x.shape[0]
        or not x.shape[1]
        or x.dtype.kind != "f"
        or not np.isfinite(x).all()
        or t.shape != (x.shape[1], x.shape[1])
        or t.dtype.kind not in "fiu"
        or not np.isfinite(t).all()
        or np.any(np.abs(t) > 1)
        or not np.allclose(t, t.T, atol=1e-12, rtol=0)
        or not np.allclose(np.diag(t), 1, atol=1e-12, rtol=0)
        or np.min(np.linalg.eigvalsh(t)) <= 1e-10
    ):
        raise ValueError(
            "invalid dependence inputs; use one column for exact shared factors"
        )
    return np.asarray(
        apply_correlation_structure(
            lhs_samples=x,
            correlation=CorrelationSpec(
                enabled=True, method=method, matrix=t, repair=False
            ),
            seed=seed,
        ),
        dtype=np.float64,
    )


@dataclass(frozen=True)
class Breach:
    trial_identity: str
    breached: bool


@dataclass(frozen=True)
class Outcomes:
    population_identity: str
    entity: Entity
    rows: tuple[Breach, ...]


@dataclass(frozen=True)
class PairedCounts:
    n: int
    a: int
    b: int
    union: int
    intersection: int


def paired_counts(population: Population, a: Outcomes, b: Outcomes) -> PairedCounts:
    """Reject wrong entities and incomplete, reordered or foreign populations."""
    rebound = bind_population(
        np.asarray(population.rows, dtype=np.float64),
        population.columns,
        population.bindings,
        source=population.source,
    )
    if rebound != population:
        raise ValueError("population identity or contents changed")
    pairs: tuple[tuple[Entity, Outcomes], ...] = (("A", a), ("B", b))
    for entity, outcomes in pairs:
        expected = population.trials(entity)
        if (
            outcomes.entity != entity
            or outcomes.population_identity != population.identity
            or tuple(row.trial_identity for row in outcomes.rows)
            != tuple(row.identity for row in expected)
            or any(type(row.breached) is not bool for row in outcomes.rows)
        ):
            raise ValueError("incomplete or unbound entity outcome")
    x = tuple(r.breached for r in a.rows)
    y = tuple(r.breached for r in b.rows)
    return PairedCounts(
        len(x),
        sum(x),
        sum(y),
        sum(u or v for u, v in zip(x, y, strict=True)),
        sum(u and v for u, v in zip(x, y, strict=True)),
    )
