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
    rows = (Realization("low", (0.03, 0.30)), Realization("high", (0.08, 0.36)))
    c = Cohort(
        (
            Driver("fx.annual_depr", "fraction", "realized"),
            Driver("project.capacity_factor", "fraction", "realized"),
        ),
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
            overrides = {
                **base,
                **dict(zip((col.name for col in c.columns), row.drivers, strict=True)),
            }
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


def test_model_search_refuses_unsupported_driver_before_gateway(monkeypatch):
    from analytics import evaluation_v14
    from analytics.mc.risk_constrained_debt import GearingAlternative, search_model_debt

    def forbidden(**kw):
        pytest.fail("invalid cohort reached evaluator")

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", forbidden)
    cfg = {
        "Financing_Terms": {"debt_ratio": 0.3},
        "fx": {"annual_depr": 0.04},
        "project": {"capacity_factor": 0.3},
    }
    for name, unit, value in [
        ("fx.annual_depr", "percent", 5.0),
        ("project.capacity_factor", "fraction", 1.1),
        ("Financing_Terms.debt_ratio", "fraction", 0.4),
        ("fx.start_lkr_per_usd", "LKR/USD", 330.0),
    ]:
        c = Cohort(
            (Driver(name, unit, "realized"),),
            (Realization("r", (value,)),),
            "d" * 64,
            "test",
            "iid",
        )
        with pytest.raises(ValueError):
            search_model_debt(cfg, c, (GearingAlternative("a", 0.2),), C)


def test_deterministic_constraints_conjoin_with_empirical_feasibility():
    from analytics.contracts_v14 import CovenantConstraint
    from analytics.mc.risk_constrained_debt import DeterministicCheck

    c = cohort()
    bound = CovenantConstraint("llcr", minimum=1.2)
    a = replace(
        candidate(c, "a", 100, (1.4,) * 4),
        deterministic_checks=(DeterministicCheck(bound, 1.3),),
    )
    b = replace(
        candidate(c, "b", 200, (1.4,) * 4, "b"),
        deterministic_checks=(DeterministicCheck(bound, 1.1),),
    )
    result = select(c, [a, b], C)
    assert result.selected.candidate == a
    assert not result.scores[1].deterministic_feasible
    assert result.scores[1].empirical_risk == 0
    assert not result.scores[1].feasible
    with pytest.raises(ValueError):
        select(c, [a, replace(b, deterministic_checks=())], C)
    with pytest.raises(ValueError):
        assess(
            c,
            replace(a, deterministic_checks=(DeterministicCheck(bound, float("nan")),)),
            C,
        )


def test_internal_annexures_preserve_receipt_and_refuse_foreign_holdout(tmp_path):
    from openpyxl import load_workbook

    from analytics.casper.casper_payload import (
        build_casper_payload,
        build_internal_risk_debt_casper,
    )
    from analytics.executive_workbook import emit_model_risk_debt_workbook
    from analytics.mc.risk_constrained_debt import (
        ModelDebtSearch,
        model_search_summary,
    )

    c = cohort()
    a = candidate(c, "=1+2", 12345678901234567, (1.4,) * 4)
    search = ModelDebtSearch(
        "c" * 64,
        "committed_model_usd_equivalent_not_authenticated_native",
        select(c, [a], C),
    )
    h = cohort("h", (10.0, 11.0, 12.0, 13.0))
    holdout = validate_frozen(
        c,
        search.selection,
        h,
        candidate(h, a.key, a.debt_usd_cents, (1.4,) * 4),
        confidence=0.95,
    )
    summary = model_search_summary(search, holdout)
    assert summary["holdout"]["passes_bound"] is False
    assert summary["holdout"]["denominator"] == 4
    assert "observations" not in summary["candidates"][0]
    assert "internal_risk_debt" not in build_casper_payload(scenario="s")["metadata"]
    casper = build_internal_risk_debt_casper(search, holdout, scenario="s")
    assert casper["metadata"]["internal_risk_debt"] == summary
    wb = load_workbook(
        emit_model_risk_debt_workbook(search, holdout, tmp_path / "risk.xlsx")
    )
    assert wb["Candidates"]["B2"].value == a.key
    assert wb["Candidates"]["B2"].data_type == "s"
    assert wb["Candidates"]["C2"].value == str(a.debt_usd_cents)
    assert wb["Observations"].max_row == 9
    assert wb["RiskDebt"]["B3"].value == summary["receipt_sha256"]
    assert all(cell.data_type != "f" for sheet in wb for row in sheet for cell in row)
    foreign = replace(
        holdout,
        score=replace(
            holdout.score,
            candidate=replace(holdout.score.candidate, schedule_digest="b" * 64),
        ),
    )
    with pytest.raises(ValueError, match="selected schedule"):
        model_search_summary(search, foreign)
    rejected = ModelDebtSearch(
        "c" * 64,
        search.financing_basis,
        select(c, [candidate(c, "bad", 1, (0.5,) * 4)], C),
    )
    no_selection = model_search_summary(rejected)
    assert no_selection["selected_key"] is None and no_selection["holdout"] is None


def test_native_event_date_replay_actual_canonical_tax():
    from datetime import date

    from analytics.evaluation_v14 import evaluate_with_overrides, resolved_trial_config
    from analytics.mc.risk_constrained_debt import (
        NativeAlternative,
        replay_native_holdout,
        replay_native_schedule,
        search_native_debt,
    )
    from analytics.scenario_loader import load_scenario_config
    from finance.cashflow_v14 import (
        CovenantInterestInput,
        build_covenant_cfads_on_interest,
    )
    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

    cfg = load_scenario_config("scenarios/dutchbay_lendercase_2025Q4.yaml")
    overrides = {"fx.annual_depr": 0.06}
    full = evaluate_with_overrides(
        raw_config=cfg, overrides=overrides, return_full_result=True
    )
    n = len(full["annual_rows"])
    periods = tuple(
        NativeCalendarPeriod(i, date(2030 + i, 1, 1), date(2030 + i, 12, 31), i + 1)
        for i in range(n)
    )
    keys = (
        NativeEventKey(0, date(2030, 3, 15), "USD"),
        NativeEventKey(0, date(2030, 9, 15), "LKR"),
        NativeEventKey(1, date(2031, 2, 15), "USD"),
    )
    pay = (
        NativePayment(keys[0], 100, 1000, 5, 0, 0, 0),
        NativePayment(keys[1], 20000, 300000, 300, 0, 0, 0),
        NativePayment(keys[2], 80, 900, 3, 0, 0, 0),
    )
    schedule = NativeFinancingSchedule(
        periods,
        (
            NativeTranche("USD", "USD", "synthetic USD agreement"),
            NativeTranche("LKR", "LKR", "synthetic LKR agreement"),
        ),
        keys,
        pay,
        "synthetic dated calendar",
    )
    fx = {keys[0].event_date: 300.0, keys[2].event_date: 400.0}
    result = replay_native_schedule(cfg, schedule, overrides=overrides, fx_by_date=fx)
    # Independent arithmetic in LKR; use the canonical tax builder on explicit hand-calculated interest.
    expected_interest = [50000.0, 32000.0] + [0.0] * (n - 2)
    rebuilt = build_covenant_cfads_on_interest(
        resolved_trial_config(cfg, overrides, full),
        [CovenantInterestInput(i, v, v) for i, v in enumerate(expected_interest, 1)],
    )
    expected_service = [650000.0, 392000.0]
    expected_fee = [1800.0, 1200.0]
    assert result.authority == "declared_native_schedule_not_authenticated"
    for i in range(2):
        r = result.periods[i]
        assert r.deductible_interest_lkr == expected_interest[i]
        assert r.service_lkr == expected_service[i]
        assert r.fee_lkr == expected_fee[i]
        assert r.dscr == pytest.approx(
            (rebuilt[i].covenant_cfads_usd * rebuilt[i].fx_rate - expected_fee[i])
            / expected_service[i]
        )
    assert result.minimum_dscr == min(
        r.dscr for r in result.periods if r.dscr is not None
    )
    assert all(r.dscr is None for r in result.periods[2:])
    with pytest.raises(ValueError, match="exactly cover"):
        replay_native_schedule(
            cfg, schedule, overrides=overrides, fx_by_date={keys[0].event_date: 300.0}
        )
    with pytest.raises(ValueError, match="exactly cover"):
        replay_native_schedule(
            cfg,
            schedule,
            overrides=overrides,
            fx_by_date={**fx, keys[1].event_date: 310.0},
        )
    with pytest.raises(ValueError, match="outside domain"):
        replay_native_schedule(
            cfg, schedule, overrides={"fx.annual_depr": -1.0}, fx_by_date=fx
        )

    native = NativeAlternative(
        "a", schedule, date(2029, 12, 31), 300.0, (("USD", 1900.0), ("LKR", 300000.0))
    )
    assert native.financing_identity()[0] == 290000
    assert (
        native.financing_identity()
        == replace(
            native, principal_by_tranche=native.principal_by_tranche[::-1]
        ).financing_identity()
    )
    with pytest.raises(ValueError, match="does not reconcile"):
        replace(
            native, principal_by_tranche=(("USD", 1800.0), ("LKR", 300000.0))
        ).financing_identity()
    columns = (
        Driver("fx.annual_depr", "fraction", "realized"),
        Driver("native.fx.2030-03-15", "LKR/USD", "realized"),
        Driver("native.fx.2031-02-15", "LKR/USD", "realized"),
    )
    c = Cohort(
        columns,
        (
            Realization("s1", (0.06, 300.0, 400.0)),
            Realization("s2", (0.04, 320.0, 390.0)),
        ),
        "d" * 64,
        "selection",
        "iid",
    )
    selected = search_native_debt(cfg, c, (native,), Constraint(1.3, Fraction(1)))
    assert (
        selected.selection.selected.candidate.observations[0][1] == result.minimum_dscr
    )
    assert selected.financing_basis == "declared_native_event_date_not_authenticated"
    h = replace(
        c, rows=(Realization("h1", (0.05, 310.0, 410.0)),), stream_identity="holdout"
    )
    hold = replay_native_holdout(cfg, c, selected, (native,), h, confidence=0.95)
    assert (
        hold.score.n == 1
        and hold.score.candidate.schedule_digest
        == selected.selection.selected.candidate.schedule_digest
    )
    with pytest.raises(ValueError, match="common financial-close"):
        search_native_debt(
            cfg, c, (native, replace(native, key="b", close_fx_lkr_per_usd=301.0)), C
        )
    incomplete = replace(
        c,
        columns=columns[:-1],
        rows=tuple(Realization(r.identity, r.drivers[:-1]) for r in c.rows),
    )
    with pytest.raises(ValueError, match="cover all alternative"):
        search_native_debt(cfg, incomplete, (native,), C)
    with pytest.raises(ValueError, match="selected schedule differs"):
        replay_native_holdout(
            cfg,
            c,
            selected,
            (replace(native, close_fx_lkr_per_usd=301.0),),
            h,
            confidence=0.95,
        )
