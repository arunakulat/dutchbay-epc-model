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


def test_paired_gateway_and_fail_closed(monkeypatch):
    from analytics import evaluation_v14
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.mc.joint_population import Field, evaluate_paired_resized

    ca = {"project": {"capacity_factor": 0.3}}
    cb = {"project": {"capacity_factor": 0.4}}
    path = "project.capacity_factor"
    p = bind_population(
        np.array([[0.2, 0.4], [0.4, 0.2]]),
        (
            Driver("a", "A", "fraction", "realized", "test"),
            Driver("b", "B", "fraction", "realized", "test"),
        ),
        (
            Binding("A", resolved_config_sha256(ca), ((path, "a"),)),
            Binding("B", resolved_config_sha256(cb), ((path, "b"),)),
        ),
        source="synthetic",
    )
    fields = (
        Field("A", path, "fraction", 0.0, 1.0),
        Field("B", path, "fraction", 0.0, 1.0),
    )
    calls = []

    def gateway(*, raw_config, overrides, return_full_result):
        assert return_full_result
        calls.append((raw_config["project"]["capacity_factor"], overrides[path]))
        dscr = 4 * overrides[path]
        return {"debt_result": {"dscr_by_year": {1: dscr, 2: None}, "min_dscr": dscr}}

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", gateway)
    for bad_config, bad_fields in (
        ({"project": {"capacity_factor": 0.31}}, fields),
        (ca, fields[:1]),
        (ca, (replace(fields[0], upper=0.3), fields[1])),
        (ca, (replace(fields[0], unit="MW"), fields[1])),
    ):
        with pytest.raises(ValueError):
            evaluate_paired_resized(
                p, bad_config, cb, bad_fields, floor_a=1.0, floor_b=1.0
            )
    assert not calls
    result = evaluate_paired_resized(p, ca, cb, fields, floor_a=1.0, floor_b=1.0)
    assert result.basis == "trial_resized"
    assert calls == [(0.3, 0.2), (0.3, 0.4), (0.4, 0.4), (0.4, 0.2)]
    assert result.counts == PairedCounts(2, 1, 1, 2, 0)
    monkeypatch.setattr(
        evaluation_v14,
        "evaluate_with_overrides",
        lambda **kw: {"debt_result": {"dscr_by_year": {1: None}, "min_dscr": 0.0}},
    )
    with pytest.raises(ValueError, match="undefined"):
        evaluate_paired_resized(p, ca, cb, fields, floor_a=1.0, floor_b=1.0)


def test_real_paired_gateway_matches_standalone():
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.mc.joint_population import Field, evaluate_paired_resized
    from analytics.scenario_loader import load_scenario_config

    ca = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    cb = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    path = "fx.annual_depr"
    p = bind_population(
        np.array([[0.04], [0.06]]),
        (Driver("fx", "shared", "fraction", "realized", "test"),),
        (
            Binding("A", resolved_config_sha256(ca), ((path, "fx"),)),
            Binding("B", resolved_config_sha256(cb), ((path, "fx"),)),
        ),
        source="synthetic realized FX",
    )
    fields = (
        Field("A", path, "fraction", 0.0, 0.2),
        Field("B", path, "fraction", 0.0, 0.2),
    )
    result = evaluate_paired_resized(p, ca, cb, fields, floor_a=1.3, floor_b=1.3)
    for a, b, x in zip(result.a, result.b, [0.04, 0.06], strict=True):
        full = evaluate_with_overrides(
            raw_config=ca, overrides={path: x}, return_full_result=True
        )
        assert a.min_dscr == b.min_dscr == full["debt_result"]["min_dscr"]
    assert (
        result.counts.a
        == result.counts.b
        == result.counts.intersection
        == result.counts.union
    )


def test_committed_dependence_and_receipt_actual():
    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.mc.fixed_debt_coverage import (
        committed_interest_fixed_debt_min_dscr,
        freeze_committed_model_schedule,
    )
    from analytics.mc.joint_population import (
        Field,
        evaluate_paired_committed,
        paired_receipt,
    )
    from analytics.scenario_loader import load_scenario_config

    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    path = "fx.annual_depr"
    digest = resolved_config_sha256(cfg)
    drivers = (
        Driver("a", "A", "fraction", "realized", "test"),
        Driver("b", "B", "fraction", "realized", "test"),
    )
    bindings = (
        Binding("A", digest, ((path, "a"),)),
        Binding("B", digest, ((path, "b"),)),
    )
    fields = tuple(Field(e, path, "fraction", 0.02, 0.12) for e in ("A", "B"))
    evidence = {
        "monte_carlo.fixed_debt_stress": True,
        "monte_carlo.fixed_debt_tax_basis": "committed_model_interest",
    }
    base = evaluate_with_overrides(
        raw_config=cfg, overrides=evidence, return_full_result=True
    )
    schedule = freeze_committed_model_schedule(base)
    oracle = []
    for x in (0.03, 0.10):
        o = {**evidence, path: x}
        raw = evaluate_with_overrides(
            raw_config=cfg, overrides=o, return_full_result=True
        )
        oracle.append(
            committed_interest_fixed_debt_min_dscr(
                schedule, base["debt_result"], raw, resolved_trial_config(cfg, o, raw)
            )
        )
    assert oracle[0] != oracle[1]
    floor = sum(oracle) / 2
    for x, expected in (
        (
            np.array([[0.03, 0.03], [0.03, 0.10], [0.10, 0.03], [0.10, 0.10]]),
            PairedCounts(4, 2, 2, 3, 1),
        ),
        (np.array([[0.03, 0.10], [0.10, 0.03]]), PairedCounts(2, 1, 1, 2, 0)),
    ):
        p = bind_population(x, drivers, bindings, source="balanced synthetic controls")
        r = evaluate_paired_committed(p, cfg, cfg, fields, floor_a=floor, floor_b=floor)
        assert r.counts == expected
        assert r.a[0].min_dscr == oracle[0]
        assert r.schedule_digests[0] == r.schedule_digests[1]
        receipt = paired_receipt(p, r)
        assert receipt["counts"]["n"] == len(x)
        with pytest.raises(ValueError):
            paired_receipt(p, replace(r, a=r.a[:-1]))
    common = bind_population(
        np.array([[0.03], [0.10]]),
        (Driver("common", "shared", "fraction", "realized", "test"),),
        tuple(Binding(e, digest, ((path, "common"),)) for e in ("A", "B")),
        source="common",
    )
    result = evaluate_paired_committed(
        common, cfg, cfg, fields, floor_a=floor, floor_b=floor
    )
    assert result.counts == PairedCounts(2, 1, 1, 1, 1)
