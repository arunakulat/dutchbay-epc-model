"""Independent finite-lattice, exact fraction and hostile cohort controls."""

from dataclasses import replace
from fractions import Fraction

import pytest

from analytics.mc.risk_constrained_debt import (
    Candidate,
    Cohort,
    Constraint,
    Driver,
    Realization,
    assess,
    iid_upper_bound,
    select,
    validate_frozen,
)


def cohort(prefix="s", values=(1.0, 2.0, 3.0, 4.0), design="iid"):
    return Cohort(
        (Driver("cfads", "USD", "realized"),),
        tuple(Realization(f"{prefix}{i}", (v,)) for i, v in enumerate(values)),
        "d" * 64,
        prefix,
        design,
    )


def candidate(c, key, debt, dscr, digest="a"):
    return Candidate(
        key,
        debt,
        digest * 64,
        c.identity(),
        tuple((r.identity, v) for r, v in zip(c.rows, dscr, strict=True)),
        0,
    )


C = Constraint(1.3, Fraction(1, 4))


def test_nonmonotonic_lattice_and_no_optimum():
    c = cohort()
    a = candidate(c, "a", 100, (1.4, 1.4, 1.4, 1.4))
    b = candidate(c, "b", 200, (1.1, 1.2, 1.4, 1.4), "b")
    d = candidate(c, "d", 300, (1.2, 1.4, 1.4, 1.4), "c")
    e = candidate(c, "e", 400, (1.0, 1.1, 1.2, 1.4), "e")
    result = select(c, [e, b, a, d], C)
    assert result.selected.candidate == d
    assert [s.empirical_risk for s in result.scores] == [
        Fraction(3, 4),
        Fraction(1, 2),
        Fraction(0),
        Fraction(1, 4),
    ]
    assert select(c, [b, e], C).selected is None


def test_tie_and_noise():
    c = cohort()
    a = candidate(c, "a", 100, (1.3 - 1e-12, 1.4, 1.29, 1.5))
    b = candidate(c, "b", 100, (1.4, 1.4, 1.4, 1.4), "b")
    assert assess(c, a, C).breaches == 1
    assert select(c, [b, a], C).selected.candidate == a


def test_bad_candidate():
    c = cohort()
    a = candidate(c, "a", 100, (1.4,) * 4)
    for bad in (
        replace(a, debt_usd_cents=0),
        replace(a, debt_usd_cents=True),
        replace(a, toy_count=1),
        replace(a, toy_count=False),
        replace(a, schedule_digest="x" * 64),
        replace(a, cohort_digest="b" * 64),
        replace(a, observations=a.observations[:-1]),
        replace(a, observations=a.observations[::-1]),
        replace(a, observations=(("s0", float("nan")), *a.observations[1:])),
        replace(a, observations=(("s0", True), *a.observations[1:])),
    ):
        with pytest.raises(ValueError):
            assess(c, bad, C)
    with pytest.raises(ValueError):
        select(c, [a, replace(a, key="other")], C)
    with pytest.raises(ValueError):
        assess(c, a, Constraint(1.3, Fraction(-1)))


def test_bad_cohort():
    c = cohort()
    for bad in (
        replace(c, rows=()),
        replace(c, rows=(c.rows[0],) * 4),
        replace(c, rows=(replace(c.rows[0], drivers=(float("inf"),)), *c.rows[1:])),
        replace(c, rows=(replace(c.rows[0], drivers=()), *c.rows[1:])),
        replace(c, distribution_digest="not-digest"),
        replace(c, columns=(Driver("cfads", "", "realized"),)),
    ):
        with pytest.raises(ValueError):
            bad.identity()


def test_iid_bound_and_frozen_holdout():
    c = cohort()
    a = candidate(c, "a", 100, (1.4,) * 4)
    s = select(c, [a], C)
    h = cohort("h", tuple(float(i) for i in range(20, 60)))
    obs = candidate(h, "a", 100, (1.4,) * 40)
    result = validate_frozen(c, s, h, obs, confidence=0.95)
    assert result.upper_bound == pytest.approx(1 - 0.05 ** (1 / 40))
    assert result.passes_bound
    small = cohort("tiny", (10.0, 11.0, 12.0, 13.0))
    small_obs = candidate(small, "a", 100, (1.4,) * 4)
    assert not validate_frozen(c, s, small, small_obs, confidence=0.95).passes_bound
    assert iid_upper_bound(4, 4, 0.95) == 1
    # For a single breach in two trials, CDF = 1-p^2.
    assert iid_upper_bound(1, 2, 0.95) == pytest.approx(0.95**0.5)


def test_invalid_holdout():
    c = cohort()
    a = candidate(c, "a", 100, (1.4,) * 4)
    s = select(c, [a], C)
    h = cohort("h", (10.0, 11.0, 12.0, 13.0))
    obs = candidate(h, "a", 100, (1.4,) * 4)
    for bad_h in (
        replace(h, sampling_design="sobol"),
        replace(h, stream_identity="s"),
        replace(h, distribution_digest="e" * 64),
        cohort("h", (4.0, 3.0, 2.0, 1.0)),
        c,
    ):
        with pytest.raises(ValueError):
            validate_frozen(c, s, bad_h, obs, confidence=0.95)
    for bad_obs in (
        replace(obs, schedule_digest="b" * 64),
        replace(obs, debt_usd_cents=101),
    ):
        with pytest.raises(ValueError):
            validate_frozen(c, s, h, bad_obs, confidence=0.95)
    with pytest.raises(ValueError):
        validate_frozen(c, replace(s, selected=None), h, obs, confidence=0.95)


def test_actual_model_search_uses_frozen_schedules():
    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.mc.fixed_debt_coverage import (
        committed_interest_fixed_debt_min_dscr,
        freeze_committed_model_schedule,
    )
    from analytics.mc.risk_constrained_debt import GearingAlternative, search_model_debt
    from analytics.scenario_loader import load_scenario_config

    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    rows = (Realization("low", (0.03,)), Realization("high", (0.08,)))
    c = Cohort(
        (Driver("fx.annual_depr", "fraction", "realized"),),
        rows,
        "d" * 64,
        "test",
        "iid",
    )
    alternatives = (GearingAlternative("low", 0.15), GearingAlternative("high", 0.25))
    result = search_model_debt(cfg, c, alternatives, Constraint(1.3, Fraction(1)))
    assert (
        result.financing_basis
        == "committed_model_usd_equivalent_not_authenticated_native"
    )
    assert result.selection.selected is not None
    for alt, score in zip(alternatives, result.selection.scores, strict=True):
        base = {"Financing_Terms.debt_ratio": alt.maximum_gearing}
        full = evaluate_with_overrides(
            raw_config=cfg, overrides=base, return_full_result=True
        )
        schedule = freeze_committed_model_schedule(full)
        assert score.candidate.debt_usd_cents == round(
            full["kpis"]["max_debt_usd"] * 100
        )
        for row, (identity, observed) in zip(
            rows, score.candidate.observations, strict=True
        ):
            overrides = {**base, "fx.annual_depr": row.drivers[0]}
            trial = evaluate_with_overrides(
                raw_config=cfg, overrides=overrides, return_full_result=True
            )
            expected = committed_interest_fixed_debt_min_dscr(
                schedule,
                full["debt_result"],
                trial,
                resolved_trial_config(cfg, overrides, trial),
            )
            assert identity == row.identity
            assert observed == expected
    assert result.selection.selected.candidate.debt_usd_cents == max(
        s.candidate.debt_usd_cents for s in result.selection.scores
    )
