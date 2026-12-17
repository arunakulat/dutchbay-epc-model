"""Actual source-bound 22-year books and additional accounting scenarios."""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction as F

import pytest

from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id
from analytics.run_manifest import config_sha256
from finance.ann_c_accounting_fixture import project_ann_c_books
from finance.ann_c_accounting_risk import SyntheticAccountingStress, stress_schedules
from finance.ann_c_accounting_stress_books import (
    consolidated_stress_books,
    impairment_snapshot,
)
from finance.ann_c_lifecycle_books import lifecycle_books
from finance.ann_c_statement_schedules import statement_schedules
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture(scope="module")
def fixture():
    cfg, plan = case()
    joint = execute_joint_ann(cfg, plan.request)
    base = lifecycle_books(joint)
    initial = project_ann_c_books(joint)
    stress = stress_schedules(initial, SyntheticAccountingStress())
    return joint, base, initial, stress


def test_lifecycle_preserves_initial_and_terminal(fixture):
    joint, b, initial, _ = fixture
    assert (
        b["years"][:3] == initial["years"]
        and b["ledger_inputs"][:3] == initial["ledger_inputs"]
    )
    assert [y["scope"]["year"] for y in b["years"]] == list(range(2030, 2052))
    for i, y in enumerate(b["years"]):
        g = y["group"]
        assert g["balance_sheet"]["balance_check_cents"] == 0
        if i:
            assert (
                y["opening_group"]["balance_sheet"]
                == b["years"][i - 1]["group"]["balance_sheet"]
            )
    assert b["events"] == [
        {
            "year": 2034,
            "kind": "augment",
            "cash_capex_cents": 16882632150,
            "retired_net_cents": 0,
        },
        {
            "year": 2036,
            "kind": "replace",
            "cash_capex_cents": 57314510233,
            "retired_net_cents": 40443649368,
        },
    ]
    assert b["years"][-1]["group"]["balance_sheet"]["total_liabilities_cents"] == 0
    assert (
        b["years"][-1]["group"]["balance_sheet"]["total_assets_cents"] == 18519895143470
    )
    s = statement_schedules(b)
    assert len(s["cashflow"]) == 22 and all(
        x["difference_cents"] == 0 for x in s["cashflow"]
    )
    assert (
        sum(
            x["cash_lines_cents"].get("bess_augmentation", 0)
            + x["cash_lines_cents"].get("bess_replacement", 0)
            for x in s["cashflow"]
        )
        == -74197142383
    )
    assert [
        y["group"]["income_statement"]["operating"]["revenue"] for y in b["years"][3:]
    ] == [round(F(str(r["revenue_lkr"])) * 100) for r in joint["plant_annual_rows"][1:]]


def test_stress_and_impairment_exact(fixture):
    _, b, _, s = fixture
    before = deepcopy(b)
    assert (
        s["restoration_initial_cents"]
        == round(F(300_000_000) * 100 / F(108, 100) ** 20)
        == 6436446222
    )
    assert (
        s["lease_initial_cents"] == 912854567 and s["note_initial_cents"] == 920145799
    )
    assert s["journal_count"] == 115
    assert all(x["trial_balance_cents"] == 0 for x in s["rows"])
    assert all(
        s["terminal_balances"][k] == 0
        for k in (
            "restoration_ppe",
            "restoration_provision",
            "rou_asset",
            "lease_liability",
            "note_liability",
        )
    )
    assert s["impairment"]["loss_cents"] == 189070825387
    # Scenario tax.corporate_tax_rate is 24% in the example_a fixture.
    assert s["impairment"]["tax_credit_cents"] == 45376998093
    x = consolidated_stress_books(b, s)
    i = impairment_snapshot(b, s)
    assert b == before
    assert len(x["years"]) == 22
    assert all(
        z["group"]["balance_sheet"]["balance_check_cents"] == 0 for z in x["years"]
    )
    assert all(z["difference_cents"] == 0 for z in x["statement_schedules"]["cashflow"])
    assert (
        x["years"][-1]["group"]["balance_sheet"]["total_equity_cents"]
        == b["years"][-1]["group"]["balance_sheet"]["total_equity_cents"] - 35379854201
    )
    assert (
        i["statements"]["group"]["balance_sheet"]["balance_check_cents"] == 0
        and i["after_tax_loss_cents"] == 143693827294
    )


@pytest.mark.parametrize("kind", ["rate", "cash", "revision", "tamper"])
def test_refusals(fixture, kind):
    _, b, initial, s = fixture
    t = SyntheticAccountingStress()
    if kind == "rate":
        t = replace(t, debt_eir=F(1, 100))
    elif kind == "cash":
        t = replace(t, annual_additional_lease_lkr=0)
    elif kind == "revision":
        t = replace(t, revision_year=2051)
    else:
        bad = deepcopy(s)
        bad["rows"][0]["restoration_unwind_cents"] += 1
        with pytest.raises(ValueError, match="stress schedule replay"):
            consolidated_stress_books(b, bad)
        return
    with pytest.raises(ValueError):
        stress_schedules(initial, t)


def test_canonical_mc_accounting_population():
    cfg, p = case()
    p = replace(p, accounting_stress=SyntheticAccountingStress())
    a = run_monte_carlo_analysis(
        base_config=cfg, n_trials=16, seed=2249, ann_joint_plan=p
    )
    z = run_monte_carlo_analysis(
        base_config=cfg, n_trials=16, seed=2249, ann_joint_plan=p
    )
    assert a.trials == z.trials and cohort_content_id(a) == cohort_content_id(z)
    assert (
        a.metadata["toy_fallback_count"]
        == a.metadata["evaluation_exception_count"]
        == 0
    )
    for x, y in zip(
        a.metadata["ann_c_synthetic_trials"],
        z.metadata["ann_c_synthetic_trials"],
        strict=True,
    ):
        ax = x["accounting"]
        ay = y["accounting"]
        assert ax == ay
        assert ax["source_binding_sha256"] == x["input_binding_sha256"]
        assert len(ax["years"]) == len(ax["stress_years"]) == 22
        assert all(
            r["balance_sheet"]["balance_check_cents"]
            == r["cashflow"]["difference_cents"]
            == 0
            for r in ax["years"] + ax["stress_years"]
        )
        assert ax["impairment_snapshot"]["balance_sheet"]["balance_check_cents"] == 0


def test_lifecycle_and_stress_negative_controls(fixture):
    joint = fixture[0]
    bad_rows = deepcopy(joint)
    bad_rows["plant_annual_rows"] = bad_rows["plant_annual_rows"][:19]
    bad_rows["plant_annual_rows_sha256"] = config_sha256(
        {"rows": bad_rows["plant_annual_rows"]}
    )
    with pytest.raises(ValueError, match="twenty-year"):
        lifecycle_books(bad_rows)

    bad_sched = deepcopy(joint)
    bad_sched["plant_debt_result"]["debt_schedules"]["USD"] = (
        bad_sched["plant_debt_result"]["debt_schedules"]["USD"] + [(0.0, 0.0, 0.0)] * 5
    )
    bad_sched["plant_debt_result_sha256"] = config_sha256(
        {"debt": bad_sched["plant_debt_result"]}
    )
    with pytest.raises(ValueError, match="debt maturity"):
        lifecycle_books(bad_sched)

    bad_prin = deepcopy(joint)
    usd = bad_prin["plant_debt_result"]["debt_schedules"]["USD"]
    usd[-1] = (usd[-1][0], usd[-1][1] + 999.0, usd[-1][2])
    bad_prin["plant_debt_result_sha256"] = config_sha256(
        {"debt": bad_prin["plant_debt_result"]}
    )
    with pytest.raises(ValueError, match="principal mismatch"):
        lifecycle_books(bad_prin)

    bad_cells = deepcopy(joint)
    bad_cells["input_binding"]["broad_risk"]["rows"] = [
        x
        for x in bad_cells["input_binding"]["broad_risk"]["rows"]
        if x["line_id"] != "bess06-battery_container_supply"
    ]
    bad_cells["input_binding_sha256"] = config_sha256(bad_cells["input_binding"])
    with pytest.raises(ValueError, match="battery container"):
        lifecycle_books(bad_cells)

    initial = project_ann_c_books(joint)
    downward = stress_schedules(
        initial,
        SyntheticAccountingStress(revision_year=2032, revised_terminal_lkr=150_000_000),
    )
    assert downward["schema"] == "dutchbay.ann_c.accounting_stress.v1"
    bad_reg = deepcopy(joint)
    bad_reg["funding"]["register_sha256"] = "a" * 64
    with pytest.raises(ValueError, match="source binding parity"):
        project_ann_c_books(bad_reg)

    base = fixture[1]
    stress = downward
    with pytest.raises(ValueError, match="matching bounded"):
        consolidated_stress_books({**base, "schema": "bad"}, stress)
    for bad_stress in (
        SyntheticAccountingStress(restoration_terminal_lkr=0),
        SyntheticAccountingStress(restoration_rate=0.08),  # type: ignore[arg-type]
        SyntheticAccountingStress(revised_terminal_lkr=100_000_000),
        SyntheticAccountingStress(tax_rate=F(1, 5)),
        SyntheticAccountingStress(debt_face_lkr=0),
    ):
        with pytest.raises(ValueError):
            stress_schedules(initial, bad_stress)
