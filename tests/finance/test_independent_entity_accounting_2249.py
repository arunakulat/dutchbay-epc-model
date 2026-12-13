"""Synthetic independent-entity contract, cash and source conservation oracles."""

from dataclasses import replace
from fractions import Fraction as F

import pytest

from finance.independent_entity_accounting import (
    EnergyYear,
    ImpairmentCase,
    PairPlan,
    PartyTerms,
    SharedTerms,
    execute_independent_pair,
    paired_execution,
)


def case(years=3):
    a = PartyTerms(
        "A",
        90_000_000,
        10_000,
        3,
        10_000_000,
        2000,
        5_000_000,
        5000,
        (6_000_000,) * 3,
        F(7, 100),
        F(3, 10),
        F(1, 5),
        False,
        F(13, 10),
        "synthetic A",
    )
    b = PartyTerms(
        "B",
        10_000_000,
        0,
        5,
        5_000_000,
        2500,
        1_000_000,
        0,
        (1_000_000,) * 2,
        F(1, 10),
        F(1, 4),
        F(1, 10),
        True,
        F(3, 2),
        "synthetic B",
    )
    bess = SharedTerms(
        "battery",
        "BESS",
        "direct_interests",
        14_000_000,
        0,
        4,
        (("A", F(3, 4)), ("B", F(1, 4))),
        (("A", F(2, 3)), ("B", F(1, 3))),
        1_000_000,
        "",
        (),
        (),
        "synthetic direct contractual rights",
    )
    grid = SharedTerms(
        "line",
        "GRID",
        "owner_service",
        5_000_000,
        0,
        5,
        (("A", F(0)), ("B", F(1))),
        (("A", F(0)), ("B", F(1))),
        500_000,
        "B",
        (1_200_000, 1_000_000, 800_000) + (800_000,) * (years - 3),
        (600_000, 1_400_000, 1_000_000) + (800_000,) * (years - 3),
        "synthetic service: no right to control use",
    )
    energy = tuple(
        EnergyYear(e, y, g, c, d, losses, 100_000, g + d - c - 200_000, 100_000, 0, 0)
        for y in range(2030, 2030 + years)
        for e, g, c, d, losses in (
            ("A", 40_000_000, 2_000_000, 1_800_000, 200_000),
            ("B", 8_000_000, 500_000, 450_000, 50_000),
        )
    )
    return PairPlan(
        (a, b),
        (bess, grid),
        energy,
        (
            ImpairmentCase(
                "A",
                "wind",
                2030,
                50_000_000,
                45_000_000,
                "synthetic stress; no individual floors",
            ),
        ),
        2030,
        years,
        5_000_000,
        F(300),
        F(0),
        F(1, 10),
        "synthetic generic two independent businesses",
    )


def test_exact_balances_and_independent_recognition():
    p = case()
    r = execute_independent_pair(p)
    assert r["statutory_consolidation"] is False
    assert r["allocated_cost_cents"] == {
        "battery": {"A": 10_500_000, "B": 3_500_000},
        "line": {"A": 0, "B": 5_000_000},
    }
    assert r["opening"]["A"]["capital_cost_cents"] == 103_500_000
    assert r["opening"]["B"]["capital_cost_cents"] == 18_500_000
    first = r["years"][0]
    a, b = (first["entities"][x] for x in ("A", "B"))
    assert a["income_statement"]["energy_revenue_cents"] == 79_200_000
    assert b["income_statement"]["energy_revenue_cents"] == 19_375_000
    assert a["income_statement"]["impairment_cents"] == 12_000_000
    assert (
        a["balance_sheet"]["payable_cents"]
        == b["balance_sheet"]["receivable_cents"]
        == 600_000
    )
    assert b["income_statement"]["shared_revenue_cents"] == 1_200_000
    assert a["income_statement"]["shared_revenue_cents"] == 0
    assert a["tax"]["taxable_cents"] != b["tax"]["taxable_cents"]
    assert r["years"][1]["settlements"][0]["closing_cents"] == 200_000
    assert r["years"][2]["settlements"][0]["closing_cents"] == 0
    assert r["years"][1]["settlements"][0]["applications"] == [
        {"invoice": "line-2030", "cents": 600_000},
        {"invoice": "line-2031", "cents": 800_000},
    ]
    assert (
        next(
            x
            for x in r["years"][1]["entities"]["A"]["components"]
            if x["asset_id"] == "wind"
        )["depreciation_cents"]
        == 25_000_000
    )
    assert all(
        r["years"][-1]["entities"][e]["debt"]["closing_cents"] == 0 for e in ("A", "B")
    )
    for y in r["years"]:
        for x in y["entities"].values():
            assert (
                x["balance_sheet"]["balance_difference_cents"]
                == x["cashflow"]["difference_cents"]
                == 0
            )
            assert (
                x["equity"]["opening_cents"] + x["equity"]["profit_cents"]
                == x["equity"]["closing_cents"]
            )
        assert y["management"]["external_operating_cash_cents"] == sum(
            x["cashflow"]["operating_cents"] for x in y["entities"].values()
        )
    assert r["management"]["cash_npv_lkr"] == pytest.approx(
        sum(r["management"]["entity_cash_npv_lkr"].values())
    )
    assert execute_independent_pair(p) == r


def test_independent_loss_no_tax_pool():
    p = case()
    a, b = p.parties
    # Loss in B, still funded; A's current tax must be exactly unchanged.
    q = replace(
        p,
        parties=(
            a,
            replace(
                b, opening_cash_cents=200_000_000, annual_opex_lkr_cents=30_000_000
            ),
        ),
    )
    r = execute_independent_pair(q)
    original = execute_independent_pair(p)
    for y, z in zip(r["years"], original["years"], strict=True):
        assert y["entities"]["B"]["tax"]["current_cents"] == 0
        assert y["entities"]["A"]["tax"] == z["entities"]["A"]["tax"]


@pytest.mark.parametrize("mode", ["unresolved", "lease", "joint_venture", "concession"])
def test_fail_closed_contract(mode):
    p = case()
    s, g = p.shared
    with pytest.raises(ValueError, match="classification not admitted"):
        execute_independent_pair(replace(p, shared=(replace(s, mode=mode), g)))


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate_energy",
        "physical",
        "storage",
        "overpayment",
        "bad_shares",
        "false_control",
        "wrong_impairment",
        "unfunded",
        "duplicate_draw",
    ],
)
def test_refusal(kind):
    p = case()
    s, g = p.shared
    r = p.energy[0]
    a, b = p.parties
    if kind == "duplicate_energy":
        p = replace(p, energy=p.energy + (r,))
    elif kind == "physical":
        p = replace(p, energy=(replace(r, export_wh=r.export_wh + 1),) + p.energy[1:])
    elif kind == "storage":
        p = replace(
            p,
            energy=(
                replace(
                    r,
                    discharge_wh=0,
                    closing_storage_wh=r.discharge_wh,
                    export_wh=r.export_wh - r.discharge_wh,
                ),
            )
            + p.energy[1:],
            storage_capacity_wh=1,
        )
    elif kind == "overpayment":
        p = replace(p, shared=(s, replace(g, annual_payments_cents=(2_000_000, 0, 0))))
    elif kind == "bad_shares":
        p = replace(p, shared=(replace(s, ownership=(("A", F(1)), ("B", F(1)))), g))
    elif kind == "false_control":
        p = replace(p, shared=(s, replace(g, service_owner="A")))
    elif kind == "wrong_impairment":
        p = replace(
            p, impairments=(replace(p.impairments[0], entity="B", asset_id="absent"),)
        )
    elif kind == "unfunded":
        p = replace(p, parties=(replace(a, annual_opex_lkr_cents=900_000_000), b))
    else:
        with pytest.raises(ValueError, match="unique common"):
            paired_execution(p, (("x", F(0)), ("x", F(1, 100))))
        return
    with pytest.raises(ValueError):
        execute_independent_pair(p)


def test_twenty_year_common_draws():
    p = case(20)
    draws = (("zero", F(0)), ("up", F(3, 100)), ("down", F(-1, 100)))
    a = paired_execution(p, draws)
    b = paired_execution(p, draws)
    assert a == b
    assert [x["draw_id"] for x in a["draws"]] == ["zero", "up", "down"]
    assert (
        a["draws"][1]["entity_cash_npv_lkr"]["A"]
        < a["draws"][0]["entity_cash_npv_lkr"]["A"]
    )
    # B has no USD operating exposure and no wind/shared USD CAPEX.
    assert (
        a["draws"][1]["entity_cash_npv_lkr"]["B"]
        == a["draws"][0]["entity_cash_npv_lkr"]["B"]
    )
    assert len(execute_independent_pair(p)["years"]) == 20


def test_shared_grid_and_storage_can_have_different_contract_directions():
    p = case()
    s, g = p.shared
    # Reverse the grid service provider, and use independent fixed shares on BESS.
    new_grid = replace(
        g,
        service_owner="A",
        ownership=(("A", F(1)), ("B", F(0))),
        operating_obligations=(("A", F(1)), ("B", F(0))),
    )
    r = execute_independent_pair(replace(p, shared=(s, new_grid)))
    a = r["years"][0]["entities"]["A"]
    b = r["years"][0]["entities"]["B"]
    assert r["allocated_cost_cents"]["line"] == {"A": 5_000_000, "B": 0}
    assert (
        a["balance_sheet"]["receivable_cents"]
        == b["balance_sheet"]["payable_cents"]
        == 600_000
    )
    assert a["income_statement"]["shared_revenue_cents"] == 1_200_000
    assert (
        r["years"][0]["management"]["internal_cash_inflow_cents"]
        == r["years"][0]["management"]["internal_cash_outflow_cents"]
        == 600_000
    )


def test_both_direct_interests_no_internal_invoice_or_owner_inference():
    p = case()
    s, g = p.shared
    direct = replace(
        g,
        mode="direct_interests",
        service_owner="",
        ownership=(("A", F(1, 2)), ("B", F(1, 2))),
        operating_obligations=(("A", F(3, 4)), ("B", F(1, 4))),
        annual_fees_cents=(),
        annual_payments_cents=(),
    )
    r = execute_independent_pair(replace(p, shared=(s, direct)))
    assert r["allocated_cost_cents"]["line"] == {"A": 2_500_000, "B": 2_500_000}
    assert all(not y["settlements"] for y in r["years"])
    assert all(y["management"]["internal_cash_inflow_cents"] == 0 for y in r["years"])
