"""Hostile-input guards of risk-constrained and native debt search (#2057 coverage)."""

from dataclasses import replace
from datetime import date
from fractions import Fraction

import pytest
from scipy.stats import beta

from analytics.capital_structure_optimizer_v14 import CovenantConstraint
from analytics.mc.risk_constrained_debt import (
    Cohort,
    Constraint,
    DeterministicCheck,
    Driver,
    GearingAlternative,
    Realization,
    _check_deterministic,
    _finite,
    iid_upper_bound,
    replay_native_schedule,
    search_model_debt,
    search_native_debt,
)
from analytics.scenario_loader import load_scenario_config
from finance.cashflow_v14 import OperatingCashAdjustment
from tests.analytics.test_shared_bess_funding_r11 import config, native_schedule

C = Constraint(1.3, Fraction(1, 4))


def cohort(columns=None, values=None):
    columns = columns or (Driver("fx.annual_depr", "fraction", "realized"),)
    values = values or [(0.05,), (0.06,)]
    return Cohort(
        tuple(columns),
        tuple(Realization(f"s{i}", tuple(v)) for i, v in enumerate(values)),
        "d" * 64,
        "stream",
        "iid",
    )


# ------------------------------------------------------------------ _finite
@pytest.mark.parametrize(
    "value,message",
    [
        (True, "numeric observation required"),
        ("1", "numeric observation required"),
        (None, "numeric observation required"),
        (float("nan"), "finite observation required"),
        (float("inf"), "finite observation required"),
        (10**400, "finite observation required"),
    ],
)
def test_finite_refuses_non_numeric_and_nonfinite(value, message):
    with pytest.raises(ValueError, match=message):
        _finite(value)


def test_finite_passes_numbers_through_as_float():
    assert _finite(3) == 3.0 and isinstance(_finite(3), float)


# --------------------------------------------------------- iid_upper_bound
def test_iid_upper_bound_matches_clopper_pearson_closed_forms():
    # Zero breaches in n trials: upper limit is 1 - (1 - confidence) ** (1 / n).
    assert iid_upper_bound(0, 10, 0.95) == pytest.approx(1 - 0.05 ** (1 / 10))
    # All trials breached: the bound is exactly one.
    assert iid_upper_bound(4, 4, 0.9) == 1.0
    assert iid_upper_bound(2, 10, 0.9) == pytest.approx(float(beta.ppf(0.9, 3, 8)))


@pytest.mark.parametrize(
    "args",
    [
        (True, 10, 0.9),
        (1, True, 0.9),
        (1.0, 10, 0.9),
        (1, 0, 0.9),
        (-1, 10, 0.9),
        (11, 10, 0.9),
        (1, 10, 0.0),
        (1, 10, 1.0),
        (1, 10, 1.5),
    ],
)
def test_iid_upper_bound_refuses_invalid_arguments(args):
    with pytest.raises(ValueError, match="invalid binomial arguments"):
        iid_upper_bound(*args)


def test_iid_upper_bound_nonfinite_confidence_refused():
    with pytest.raises(ValueError, match="finite observation required"):
        iid_upper_bound(1, 10, float("nan"))


# ---------------------------------------------------- _check_deterministic
def test_check_deterministic_refusals_and_verdicts():
    ok = DeterministicCheck(CovenantConstraint("min_dscr", minimum=1.2), 1.5)
    bad = DeterministicCheck(CovenantConstraint("min_dscr", minimum=1.2), 1.0)
    assert _check_deterministic((ok,)) is True
    assert _check_deterministic((bad,)) is False
    assert _check_deterministic(()) is True
    with pytest.raises(ValueError, match="invalid deterministic checks"):
        _check_deterministic([ok])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid deterministic checks"):
        _check_deterministic((ok, "x"))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="duplicate deterministic constraints"):
        _check_deterministic((ok, bad))
    with pytest.raises(ValueError, match="finite observation required"):
        _check_deterministic((replace(ok, value=float("nan")),))
    with pytest.raises(ValueError, match="minimum is non-finite"):
        _check_deterministic(
            (
                DeterministicCheck(
                    CovenantConstraint("min_dscr", minimum=float("inf")), 1.0
                ),
            )
        )


# --------------------------------------------------------- search_model_debt
def search(alternatives, config=None, **kwargs):
    return search_model_debt(
        (
            config
            if config is not None
            else load_scenario_config("scenarios/good_unit_test.yaml")
        ),
        cohort(),
        alternatives,
        kwargs.pop("constraint", C),
        **kwargs,
    )


@pytest.mark.parametrize(
    "alternatives,message",
    [
        ([], "empty or duplicate gearing lattice"),
        (
            [GearingAlternative("a", 0.5), GearingAlternative("a", 0.6)],
            "empty or duplicate gearing lattice",
        ),
        ([GearingAlternative("", 0.5)], "invalid positive gearing cap"),
        ([GearingAlternative("a", 0.0)], "invalid positive gearing cap"),
        ([GearingAlternative("a", 1.5)], "invalid positive gearing cap"),
        (
            [GearingAlternative("a", 0.5), GearingAlternative("b", 0.5)],
            "duplicate gearing cap",
        ),
    ],
)
def test_gearing_lattice_refusals(alternatives, message):
    with pytest.raises(ValueError, match=message):
        search(alternatives)


def test_invalid_constraint_refused_before_lattice():
    with pytest.raises(ValueError, match="positive floor and exact risk fraction"):
        search(
            [GearingAlternative("a", 0.5)], constraint=Constraint(0.0, Fraction(1, 4))
        )
    with pytest.raises(ValueError, match="positive floor and exact risk fraction"):
        search([GearingAlternative("a", 0.5)], constraint=Constraint(1.3, 0.25))


def test_external_adjustments_cannot_be_combined_with_deterministic_kpis():
    adjustment = OperatingCashAdjustment(1, 1.0, 0.0, "a" * 64)

    with pytest.raises(
        ValueError, match="cannot certify external operating settlement"
    ):
        search(
            [GearingAlternative("a", 0.5)],
            deterministic_constraints=[CovenantConstraint("min_dscr", minimum=1.2)],
            operating_adjustments=[adjustment],
        )


@pytest.mark.parametrize(
    "mutator",
    [
        lambda c: c.pop("Financing_Terms"),
        lambda c: c["Financing_Terms"].pop("debt_ratio"),
        lambda c: c.pop("fx"),
        lambda c: c["fx"].pop("annual_depr"),
    ],
)
def test_explicit_model_financing_and_fx_required(mutator):
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    cfg.setdefault("Financing_Terms", {"debt_ratio": 0.7})
    mutator(cfg)
    with pytest.raises(ValueError, match="explicit model financing and FX inputs"):
        search([GearingAlternative("a", 0.5)], config=cfg)


@pytest.mark.parametrize(
    "columns,message",
    [
        (
            (Driver("fx.annual_depr", "percent", "realized"),),
            "unsupported realized driver or unit",
        ),
        (
            (Driver("fx.annual_depr", "fraction", "scaled"),),
            "unsupported realized driver or unit",
        ),
        (
            (Driver("project.life_years", "fraction", "realized"),),
            "unsupported realized driver or unit",
        ),
        (
            (Driver("project.capacity_factor", "fraction", "realized"),),
            "admitted driver absent from scenario",
        ),
    ],
)
def test_unsupported_or_absent_drivers_refused(columns, message):
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    cfg["Financing_Terms"] = {"debt_ratio": 0.7}
    with pytest.raises(ValueError, match=message):
        search_model_debt(
            cfg,
            cohort(columns, [(0.05,)] if columns else None),
            [GearingAlternative("a", 0.5)],
            C,
        )


def test_realization_outside_driver_domain_refused():
    cfg = config()
    cfg["Financing_Terms"] = {"debt_ratio": 0.7}
    for column, value in (
        (Driver("fx.annual_depr", "fraction", "realized"), -1.0),
        (Driver("project.capacity_factor", "fraction", "realized"), 1.5),
        (Driver("project.capacity_factor", "fraction", "realized"), 0.0),
    ):
        with pytest.raises(ValueError, match="outside admitted driver domain"):
            search_model_debt(
                cfg, cohort((column,), [(value,)]), [GearingAlternative("a", 0.5)], C
            )


# ------------------------------------------------------------ native search
def test_native_alternative_identity_and_cent_oracle():
    alt = native_schedule()
    cents, digest = alt.financing_identity()
    # 1,900,000 USD + 300,000,000 LKR at 300 LKR/USD = 2,900,000 USD = 290,000,000 cents.
    assert cents == 290000000
    assert len(digest) == 64
    # The digest ignores the label and the order of principal declarations.
    relabelled = replace(
        alt, key="other", principal_by_tranche=alt.principal_by_tranche[::-1]
    )
    assert relabelled.financing_identity() == (cents, digest)


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda a: replace(a, key=""), "invalid native candidate identity"),
        (
            lambda a: replace(a, financial_close="2025-01-01"),
            "invalid native candidate identity",
        ),
        (
            lambda a: replace(a, schedule="x"),
            "explicit native financing schedule required",
        ),
        (
            lambda a: replace(a, close_fx_lkr_per_usd=0.0),
            "financial-close FX must be positive",
        ),
        (
            lambda a: replace(a, close_fx_lkr_per_usd=-3.0),
            "financial-close FX must be positive",
        ),
        (
            lambda a: replace(a, principal_by_tranche=a.principal_by_tranche[:1]),
            "declared principal must exactly cover native tranches",
        ),
        (
            lambda a: replace(a, principal_by_tranche=(("U", 1.0), ("U", 1.0))),
            "declared principal must exactly cover native tranches",
        ),
        (
            lambda a: replace(a, financial_close=date(2027, 6, 1)),
            "native event predates financial close",
        ),
        (
            lambda a: replace(
                a, principal_by_tranche=(("U", 1900001.0), ("L", 300000000.0))
            ),
            "declared native principal does not reconcile",
        ),
        (
            lambda a: replace(a, principal_by_tranche=(("U", 0.0), ("L", 300000000.0))),
            "declared native principal does not reconcile",
        ),
    ],
)
def test_native_alternative_refusals(change, message):
    with pytest.raises(ValueError, match=message):
        change(native_schedule()).financing_identity()


def test_native_lattice_refusals():
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    a = native_schedule()
    c = cohort(
        (Driver("native.fx.2027-03-15", "LKR/USD", "realized"),), [(300.0,), (310.0,)]
    )
    with pytest.raises(
        ValueError, match="empty or duplicate native alternative lattice"
    ):
        search_native_debt(cfg, c, [], C)
    with pytest.raises(
        ValueError, match="empty or duplicate native alternative lattice"
    ):
        search_native_debt(cfg, c, [a, a], C)
    with pytest.raises(ValueError, match="common financial-close date and FX"):
        search_native_debt(
            cfg, c, [a, replace(a, key="b", close_fx_lkr_per_usd=310.0)], C
        )
    shifted = replace(
        a,
        key="b",
        schedule=replace(a.schedule, periods=a.schedule.periods[:-1]),
    )
    with pytest.raises(ValueError, match="identical declared covenant calendar"):
        search_native_debt(cfg, c, [a, shifted], C)
    with pytest.raises(ValueError, match="duplicate native financing schedules"):
        search_native_debt(cfg, c, [a, replace(a, key="same-schedule")], C)
    with pytest.raises(ValueError, match="positive floor and exact risk fraction"):
        search_native_debt(cfg, c, [a], Constraint(-1.0, Fraction(1, 4)))


@pytest.mark.parametrize(
    "columns,message",
    [
        (
            (Driver("native.fx.2027-03-15", "LKR/USD", "scaled"),),
            "native replay requires realized drivers",
        ),
        (
            (Driver("native.fx.2027-3-15", "LKR/USD", "realized"),),
            "Invalid isoformat string",
        ),
        (
            (Driver("native.fx.2027-03-15", "fraction", "realized"),),
            "invalid native event FX driver",
        ),
        (
            (Driver("tariff.lkr_per_kwh", "LKR/kWh", "realized"),),
            "unsupported native cohort driver",
        ),
        (
            (Driver("fx.annual_depr", "fraction", "realized"),),
            "must cover all alternative foreign event dates",
        ),
    ],
)
def test_native_cohort_driver_refusals(columns, message):
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    rows = [tuple(0.05 for _ in columns)]
    with pytest.raises(ValueError, match=message):
        search_native_debt(cfg, cohort(columns, rows), [native_schedule()], C)


def test_native_cohort_nonpositive_fx_refused():
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    c = cohort(
        (
            Driver("native.fx.2027-03-15", "LKR/USD", "realized"),
            Driver("native.fx.2028-02-15", "LKR/USD", "realized"),
        ),
        [(0.0, 300.0)],
    )
    with pytest.raises(ValueError, match="native cohort FX must be positive"):
        search_native_debt(cfg, c, [native_schedule()], C)


# ------------------------------------------------------- replay_native_schedule
@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"schedule": "x"}, "explicit native schedule required"),
        (
            {"overrides": {"tariff.lkr_per_kwh": 1.0}},
            "unsupported native replay override",
        ),
        (
            {"overrides": {"project.absent": 1.0}},
            "unsupported native replay override",
        ),
        ({"overrides": {"fx.annual_depr": float("nan")}}, "finite observation"),
        ({"overrides": {"fx.annual_depr": -1.0}}, "outside domain"),
        ({"overrides": {"fx.start_lkr_per_usd": 0.0}}, "outside domain"),
        ({"overrides": {"project.capacity_factor": 0.0}}, "outside domain"),
        ({"overrides": {"project.capacity_factor": 1.5}}, "outside domain"),
    ],
)
def test_native_replay_input_refusals(kwargs, message):
    cfg = config()
    call = {
        "schedule": native_schedule().schedule,
        "overrides": {},
        "fx_by_date": {date(2027, 3, 15): 300.0},
    }
    call.update(kwargs)
    with pytest.raises(ValueError, match=message):
        replay_native_schedule(cfg, call.pop("schedule"), **call)


def test_native_replay_override_absent_from_scenario_refused():
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    cfg["fx"].pop("annual_depr")
    with pytest.raises(ValueError, match="override absent from scenario"):
        replay_native_schedule(
            cfg,
            native_schedule().schedule,
            overrides={"fx.annual_depr": 0.05},
            fx_by_date={date(2027, 3, 15): 300.0},
        )


def test_native_replay_requires_exact_foreign_fx_dates():
    cfg = load_scenario_config("scenarios/good_unit_test.yaml")
    with pytest.raises(ValueError):
        replay_native_schedule(
            cfg, native_schedule().schedule, overrides={}, fx_by_date={}
        )
