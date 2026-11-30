from dataclasses import replace

import numpy as np
import pytest
from scipy.stats import qmc

from docs.research.r1991_2020.method import (
    Driver,
    Outcome,
    bind,
    correlate,
    paired_counts,
)

COLS = (Driver("fx", "shared"), Driver("wa", "A"), Driver("wb", "B"))
BIND = {"A": {"fx": "fx", "wind": "wa"}, "B": {"fx": "fx", "wind": "wb"}}
SAMPLES = np.array([[0.1, 0.2, 0.3], [0.2, 0.3, 0.1], [0.3, 0.1, 0.4], [0.4, 0.4, 0.2]])


@pytest.mark.parametrize(
    "a,b,u,i",
    [
        ([False, False, True, True], [False, True, False, True], 3, 1),
        ([False, False, True, True], [False, False, True, True], 2, 2),
        ([False, False, True, True], [True, True, False, False], 4, 0),
    ],
)
def test_joint_limits(a: list[bool], b: list[bool], u: int, i: int) -> None:
    p = bind(SAMPLES, COLS, BIND)
    x = Outcome(p.digest, tuple(enumerate(a)))
    y = Outcome(p.digest, tuple(enumerate(b)))
    assert paired_counts(p, x, y) == {
        "n": 4,
        "a": 2,
        "b": 2,
        "union": u,
        "intersection": i,
    }


@pytest.mark.parametrize("fault", ["same_seed", "missing", "reordered", "wrong_matrix"])
def test_identity(fault: str) -> None:
    p = bind(SAMPLES, COLS, BIND)
    a = Outcome(p.digest, tuple(enumerate([False] * 4)))
    b = {
        "same_seed": replace(a, digest="seed42"),
        "missing": replace(a, rows=a.rows[:-1]),
        "reordered": replace(a, rows=a.rows[::-1]),
        "wrong_matrix": replace(a, digest=bind(SAMPLES[::-1], COLS, BIND).digest),
    }[fault]
    with pytest.raises(ValueError):
        paired_counts(p, a, b)


@pytest.mark.parametrize(
    "bindings",
    [
        {"A": {"fx": "fx", "wind": "wa"}, "B": {"fx": "fx", "wind": "wa"}},
        {"A": {"fx": "fx", "wind": "wa"}, "B": {"wind": "wb"}},
        {
            "A": {"fx": "fx", "wind": "wa", "other": "wa"},
            "B": {"fx": "fx", "wind": "wb"},
        },
    ],
)
def test_ownership(bindings: dict[str, dict[str, str]]) -> None:
    with pytest.raises(ValueError):
        bind(SAMPLES, COLS, bindings)


def test_canonical_correlation_and_marginals() -> None:
    x = qmc.LatinHypercube(d=3, seed=91).random(128)
    t = np.array([[1.0, 0.4, 0.0], [0.4, 1.0, 0.0], [0.0, 0.0, 1.0]])
    a = correlate(x, t, seed=42)
    b = correlate(x, t, seed=42)
    assert np.array_equal(a, b)
    assert np.array_equal(np.sort(a, axis=0), np.sort(x, axis=0))
    p = bind(a, COLS, BIND)
    assert [dict(r)["fx"] for r in p.a] == [dict(r)["fx"] for r in p.b] == list(a[:, 0])
    assert [dict(r)["wind"] for r in p.a] == list(a[:, 1])
    assert [dict(r)["wind"] for r in p.b] == list(a[:, 2])
    assert p.digest == bind(b, COLS, BIND).digest
    assert p.digest != bind(b[::-1], COLS, BIND).digest


@pytest.mark.parametrize(
    "t",
    [
        np.array([[1.0, 1.0], [1.0, 1.0]]),
        np.array([[1.0, 1.1], [1.1, 1.0]]),
        np.array([[1.0, 0.1], [0.2, 1.0]]),
    ],
)
def test_no_silent_repair(t: np.ndarray) -> None:
    with pytest.raises(ValueError):
        correlate(SAMPLES[:, :2], t, seed=1)
