from dataclasses import replace

import numpy as np
import pytest

from analytics.mc.joint_population import (
    Binding,
    Breach,
    Driver,
    Outcomes,
    PairedCounts,
    bind_population,
    correlate,
    paired_counts,
)

COLUMNS = (
    Driver("fx", "shared", "LKR/USD", "realized", "synthetic"),
    Driver("wa", "A", "fraction", "realized", "synthetic"),
    Driver("wb", "B", "fraction", "realized", "synthetic"),
)
BINDINGS = (
    Binding("A", "a" * 64, (("fx", "fx"), ("wind", "wa"))),
    Binding("B", "b" * 64, (("fx", "fx"), ("wind", "wb"))),
)
X = np.array([[1.0, 0.0, 0.0], [2.0, 0.0, 1.0], [3.0, 1.0, 0.0], [4.0, 1.0, 1.0]])


def population(x=X, bindings=BINDINGS):
    return bind_population(x, COLUMNS, bindings, source="synthetic:fixture")


def outcome(p, entity, bits):
    return Outcomes(
        p.identity,
        entity,
        tuple(
            Breach(t.identity, flag)
            for t, flag in zip(p.trials(entity), bits, strict=True)
        ),
    )


@pytest.mark.parametrize(
    "b, union, intersection",
    [
        ((False, True, False, True), 3, 1),
        ((False, False, True, True), 2, 2),
        ((True, True, False, False), 4, 0),
    ],
)
def test_exact_limits(b, union, intersection):
    p = population()
    a = outcome(p, "A", (False, False, True, True))
    assert paired_counts(p, a, outcome(p, "B", b)) == PairedCounts(
        4, 2, 2, union, intersection
    )


def test_reject_swapped_incomplete_foreign_reordered_and_nonbool():
    p = population()
    a = outcome(p, "A", (False,) * 4)
    b = outcome(p, "B", (True,) * 4)
    foreign = population(X[::-1])
    for bad in (
        a,
        replace(b, entity="A"),
        replace(b, rows=b.rows[:-1]),
        replace(b, rows=b.rows[::-1]),
        replace(b, rows=(b.rows[0],) * 4),
        outcome(foreign, "B", (True,) * 4),
        replace(b, rows=(replace(b.rows[0], breached=1), *b.rows[1:])),
    ):
        with pytest.raises(ValueError):
            paired_counts(p, a, bad)


def test_bindings_metadata_and_immutable_snapshot():
    x = X.copy()
    p = population(x)
    x[0, 0] = 99.0
    assert p.rows[0][0] == 1.0
    assert p.identity == population().identity
    assert p.identity != population(X[::-1]).identity
    assert (
        p.identity
        != population(
            bindings=(replace(BINDINGS[0], scenario_digest="c" * 64), BINDINGS[1])
        ).identity
    )
    assert [dict(t.overrides)["fx"] for t in p.trials("A")] == [
        dict(t.overrides)["fx"] for t in p.trials("B")
    ]
    assert p.trials("A")[0].identity != p.trials("B")[0].identity
    for bindings in (
        (BINDINGS[0], replace(BINDINGS[1], fields=(("wind", "wa"), ("fx", "fx")))),
        (BINDINGS[0], replace(BINDINGS[1], fields=(("wind", "wb"),))),
        (BINDINGS[0], replace(BINDINGS[1], fields=(("wind", "wb"), ("wind", "fx")))),
    ):
        with pytest.raises(ValueError):
            population(bindings=bindings)


@pytest.mark.parametrize("method", ["iman_conover", "gaussian_copula"])
def test_1000_trial_empirical_marginal_and_repeatability(method):
    rng = np.random.default_rng(17)
    x = rng.random((1000, 3))
    target = np.array([[1.0, 0.4, 0.2], [0.4, 1.0, -0.3], [0.2, -0.3, 1.0]])
    a = correlate(x, target, seed=42, method=method)
    b = correlate(x, target, seed=42, method=method)
    assert np.array_equal(a, b)
    assert np.array_equal(np.sort(a, axis=0), np.sort(x, axis=0))
    p = population(a)
    flags_a = tuple(float(row[1]) < 0.4 for row in a)
    flags_b = tuple(float(row[2]) < 0.4 for row in a)
    counts = paired_counts(p, outcome(p, "A", flags_a), outcome(p, "B", flags_b))
    sa, sb = {i for i, v in enumerate(flags_a) if v}, {
        i for i, v in enumerate(flags_b) if v
    }
    assert counts == PairedCounts(1000, len(sa), len(sb), len(sa | sb), len(sa & sb))


@pytest.mark.parametrize(
    "target", [np.ones((3, 3)), np.eye(2), np.full((3, 3), np.nan)]
)
def test_bad_dependence(target):
    with pytest.raises(ValueError):
        correlate(X, target, seed=42, method="gaussian_copula")


def test_tampered_population_rejected():
    p = population()
    a = outcome(p, "A", (False,) * 4)
    b = outcome(p, "B", (True,) * 4)
    bad = replace(p, rows=((999.0, 0.0, 0.0), *p.rows[1:]))
    with pytest.raises(ValueError, match="contents changed"):
        paired_counts(bad, a, b)


@pytest.mark.parametrize("method", ["iman_conover", "gaussian_copula"])
def test_rank_direction_and_magnitude(method):
    rng = np.random.default_rng(91)
    x = rng.random((1000, 3))
    t = np.array([[1.0, 0.6, 0.0], [0.6, 1.0, -0.4], [0.0, -0.4, 1.0]])
    y = correlate(x, t, seed=33, method=method)
    ranks = np.argsort(np.argsort(y, axis=0), axis=0)
    observed = np.corrcoef(ranks.T)
    expected = 6 / np.pi * np.arcsin(t / 2)
    assert np.max(np.abs(observed - expected)) < 0.12
