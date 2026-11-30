"""Source-independent R05 paired-population oracle."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

from analytics.mc.correlation import CorrelationSpec, apply_correlation_structure


@dataclass(frozen=True)
class Driver:
    name: str
    owner: str


@dataclass(frozen=True)
class JointPopulation:
    columns: tuple[Driver, ...]
    rows: tuple[tuple[float, ...], ...]
    a: tuple[tuple[tuple[str, float], ...], ...]
    b: tuple[tuple[tuple[str, float], ...], ...]
    digest: str


def bind(
    samples: NDArray[np.float64],
    columns: Sequence[Driver],
    bindings: Mapping[str, Mapping[str, str]],
) -> JointPopulation:
    matrix = np.asarray(samples)
    names = [c.name for c in columns]
    if (
        matrix.ndim != 2
        or matrix.shape[0] == 0
        or matrix.shape[1] != len(columns)
        or matrix.dtype.kind not in "fiu"
        or not np.isfinite(matrix).all()
    ):
        raise ValueError("invalid driver matrix")
    if len(set(names)) != len(names) or any(
        not c.name or c.owner not in ("shared", "A", "B") for c in columns
    ):
        raise ValueError("invalid driver ownership")
    if set(bindings) != {"A", "B"}:
        raise ValueError("missing SPV binding")
    ownership = {c.name: c.owner for c in columns}
    used: dict[str, set[str]] = {n: set() for n in names}
    for spv, mapping in bindings.items():
        if not mapping or len(set(mapping.values())) != len(mapping):
            raise ValueError("ambiguous binding")
        for field, column in mapping.items():
            if (
                not field
                or column not in ownership
                or ownership[column] not in ("shared", spv)
            ):
                raise ValueError("cross-owner driver binding")
            used[column].add(spv)
    for col in columns:
        if used[col.name] != ({"A", "B"} if col.owner == "shared" else {col.owner}):
            raise ValueError("unbound or partially shared driver")
    rows = tuple(tuple(float(v) for v in row) for row in matrix)

    def project(spv: str) -> tuple[tuple[tuple[str, float], ...], ...]:
        return tuple(
            tuple(
                (field, row[names.index(col)])
                for field, col in sorted(bindings[spv].items())
            )
            for row in rows
        )

    payload = {
        "columns": [(c.name, c.owner) for c in columns],
        "rows": rows,
        "bindings": {k: dict(v) for k, v in bindings.items()},
    }
    identity = hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()
    return JointPopulation(tuple(columns), rows, project("A"), project("B"), identity)


def correlate(
    samples: NDArray[np.float64], target: NDArray[np.float64], *, seed: int
) -> NDArray[np.float64]:
    if (
        target.ndim != 2
        or target.shape[0] != target.shape[1]
        or not np.isfinite(target).all()
        or np.any(np.abs(target) > 1)
        or not np.allclose(target, target.T, rtol=0, atol=1e-12)
        or not np.allclose(np.diag(target), 1, rtol=0, atol=1e-12)
    ):
        raise ValueError("invalid target correlation")
    if np.min(np.linalg.eigvalsh(target)) <= 1e-10:
        raise ValueError(
            "strict positive definite target required; shared exact factors use one column"
        )
    result = apply_correlation_structure(
        lhs_samples=samples,
        correlation=CorrelationSpec(
            enabled=True, method="gaussian_copula", matrix=target, repair=False
        ),
        seed=seed,
    )
    return np.asarray(result, dtype=np.float64)


@dataclass(frozen=True)
class Outcome:
    digest: str
    rows: tuple[tuple[int, bool], ...]


def paired_counts(pop: JointPopulation, a: Outcome, b: Outcome) -> dict[str, int]:
    for view in (a, b):
        if (
            view.digest != pop.digest
            or tuple(i for i, _ in view.rows) != tuple(range(len(pop.rows)))
            or any(type(i) is not int or type(v) is not bool for i, v in view.rows)
        ):
            raise ValueError("incomplete or unbound joint outcome")
    x, y = [v for _, v in a.rows], [v for _, v in b.rows]
    return {
        "n": len(x),
        "a": sum(x),
        "b": sum(y),
        "union": sum(u or v for u, v in zip(x, y, strict=True)),
        "intersection": sum(u and v for u, v in zip(x, y, strict=True)),
    }
