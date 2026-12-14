"""SLFRS 10 exact journal consolidation and actual ANN book projection."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from fractions import Fraction as F

import pytest

from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from finance.ann_c_accounting_fixture import project_ann_c_books
from finance.group_financial_statements import (
    ConsolidationScope,
    EntityBook,
    Journal,
)
from finance.group_financial_statements import Posting as P
from finance.group_financial_statements import (
    Subsidiary,
    consolidate,
    replay_statement_ledger,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case


def books():
    d = date(2032, 12, 31)
    policy = "synthetic common policy"
    scope = ConsolidationScope(
        "P",
        (Subsidiary("S", F(4, 5), "control throughout", "formed at cost"),),
        2032,
        policy,
        "a" * 64,
    )

    def j(k, *p):
        return Journal(k, d, "fixture journal " + k, p)

    parent = EntityBook(
        "P",
        "LKR",
        policy,
        (
            P("cash", 20000),
            P("investment_subsidiary", 8000, "S"),
            P("share_capital", -28000),
        ),
        (
            j(
                "p-loan",
                P("interco_receivable_noncurrent", 4000, "S"),
                P("cash", -4000),
            ),
            j(
                "p-service",
                P("interco_service_expense", 1000, "S"),
                P("interco_payable_current", -1000, "S"),
            ),
            j("p-interest", P("cash", 400), P("interco_interest_income", -400, "S")),
        ),
        "opening P",
    )
    sub = EntityBook(
        "S",
        "LKR",
        policy,
        (P("cash", 10000), P("share_capital", -10000)),
        (
            j("s-loan", P("cash", 4000), P("interco_payable_noncurrent", -4000, "P")),
            j(
                "s-service",
                P("interco_receivable_current", 1000, "P"),
                P("interco_service_revenue", -1000, "P"),
            ),
            j("s-interest", P("interco_interest_expense", 400, "P"), P("cash", -400)),
            j("s-ppe", P("ppe_cost", 10000), P("cash", -10000)),
            j("s-rev", P("cash", 7000), P("revenue", -7000)),
            j("s-dep", P("depreciation", 500), P("accumulated_depreciation", -500)),
            j("s-exp", P("operating_expense", 2000), P("cash", -2000)),
            j("s-tax", P("current_tax", 800), P("current_tax_payable", -800)),
            j("s-oci", P("ppe_cost", 1000), P("oci_nonreclassifiable", -1000)),
        ),
        "opening S",
    )
    return scope, (parent, sub)


def test_exact_slfrs10_formation_and_nci():
    s, b = books()
    r = consolidate(s, b)
    bs = r["group"]["balance_sheet"]
    pl = r["group"]["income_statement"]
    assert bs["balance_check_cents"] == 0
    assert (
        bs["total_assets_cents"] == 35500
        and bs["total_liabilities_cents"] == 800
        and bs["total_equity_cents"] == 34700
    )
    assert (
        pl["operating_profit_cents"] == 4500
        and pl["profit_cents"] == 3700
        and pl["total_oci_cents"] == 1000
    )
    # Subsidiary profit 4300, including actual internal service and loan interest.
    assert (
        pl["profit_attributable_to_nci_cents"] == 860
        and pl["comprehensive_income_nci_cents"] == 1060
    )
    assert (
        bs["nci_cents"] == 3060
        and bs["share_capital_cents"] == 28000
        and bs["retained_earnings_cents"] == 2840
        and bs["oci_reserve_cents"] == 800
    )
    assert (
        sum(
            x["cents"]
            for x in r["eliminations"]
            if x["kind"] == "reciprocal_elimination"
        )
        == 6400
    )
    assert all(
        not v
        for cat in (
            "current_assets",
            "noncurrent_assets",
            "current_liabilities",
            "noncurrent_liabilities",
        )
        for a, v in bs[cat].items()
        if a.startswith("interco_") or a == "investment_subsidiary"
    )
    assert r["equity_rollforward_cents"] == {
        "opening": 30000,
        "comprehensive_income": 4700,
        "closing": 34700,
    }


@pytest.mark.parametrize(
    "kind",
    [
        "currency",
        "policy",
        "missing_entity",
        "unbalanced",
        "pair",
        "wrong_cost",
        "direct_equity",
        "old_presentation",
        "duplicate_journal",
        "unknown_account",
    ],
)
def test_refuses_invalid_scope(kind):
    s, (p, q) = books()
    if kind == "currency":
        q = replace(q, functional_currency="USD")
    elif kind == "policy":
        q = replace(q, policy_ref="different")
    elif kind == "missing_entity":
        with pytest.raises(ValueError):
            consolidate(s, (p,))
        return
    elif kind == "unbalanced":
        q = replace(
            q,
            journals=q.journals
            + (
                Journal(
                    "bad", date(2032, 12, 31), "bad", (P("cash", 10), P("revenue", -9))
                ),
            ),
        )
    elif kind == "pair":
        q = replace(
            q,
            journals=q.journals[:1]
            + (
                replace(
                    q.journals[1],
                    postings=(
                        P("interco_receivable_current", 999, "P"),
                        P("interco_service_revenue", -999, "P"),
                    ),
                ),
            )
            + q.journals[2:],
        )
    elif kind == "wrong_cost":
        s = replace(s, subsidiaries=(replace(s.subsidiaries[0], ownership=F(7, 10)),))
    elif kind == "direct_equity":
        q = replace(
            q,
            journals=q.journals
            + (
                Journal(
                    "bad",
                    date(2032, 12, 31),
                    "bad",
                    (P("cash", 1), P("share_capital", -1)),
                ),
            ),
        )
    elif kind == "old_presentation":
        s = replace(s, year=2026)
    elif kind == "duplicate_journal":
        q = replace(q, journals=q.journals + (q.journals[0],))
    else:
        q = replace(
            q,
            journals=q.journals
            + (
                Journal(
                    "bad",
                    date(2032, 12, 31),
                    "bad",
                    (P("cash", 1), P("unclassified", -1)),
                ),
            ),
        )
    with pytest.raises(ValueError):
        consolidate(s, (p, q))


def test_actual_ann_projection_three_years():
    cfg, p = case()
    joint = execute_joint_ann(cfg, p.request)
    before = deepcopy(joint)
    r = project_ann_c_books(joint)
    assert joint == before and r["finance_eligible"] is False
    assert (
        len(r["years"]) == 3
        and r["source_binding_sha256"] == joint["input_binding_sha256"]
    )
    for i, y in enumerate(r["years"]):
        b = y["group"]["balance_sheet"]
        pl = y["group"]["income_statement"]
        assert (
            b["balance_check_cents"] == 0
            and b["total_assets_cents"] == b["total_equity_and_liabilities_cents"]
        )
        assert (
            b["total_equity_cents"]
            == b["share_capital_cents"]
            + b["retained_earnings_cents"]
            + b["oci_reserve_cents"]
            + b["nci_cents"]
        )
        assert (
            pl["profit_cents"]
            == pl["profit_attributable_to_parent_cents"]
            + pl["profit_attributable_to_nci_cents"]
        )
        if i:
            assert (
                y["opening_group"]["balance_sheet"]
                == r["years"][i - 1]["group"]["balance_sheet"]
            )
    y0, y1, y2 = r["years"]
    b0 = y0["group"]["balance_sheet"]
    b2 = y2["group"]["balance_sheet"]
    p2 = y2["group"]["income_statement"]
    assert (
        b0["current_assets"]["vat_receivable"]
        == b0["current_liabilities"]["vat_bridge_current"]
        == 3483000
    )
    assert (
        y1["group"]["balance_sheet"]["current_assets"]["vat_receivable"] == 0
        and y1["group"]["balance_sheet"]["current_liabilities"]["vat_bridge_current"]
        == 0
    )
    assert (
        r["book_policy"]["unspent_contingency_usd_cents"] == 25908400
        and r["book_policy"]["nonintegral_service_fee_usd_cents"] == 2000000
    )
    assert (
        b2["noncurrent_assets"]["cip"] == 0
        and b2["noncurrent_liabilities"]["deferred_tax_liability"] > 0
        and b2["noncurrent_assets"]["investment_subsidiary"] == 0
    )
    assert p2["operating"]["revenue"] == round(
        joint["plant_annual_rows"][0]["revenue_lkr"] * 100
    ) + round(600 * 318.27 * 100)
    assert (
        p2["operating"]["interco_service_revenue"]
        == p2["operating"]["interco_service_expense"]
        == 0
    )
    assert p2["operating"]["depreciation"] < 0 and p2["financing"]["fx_financing"] < 0
    assert y2["entities"]["PlantCo"]["income_statement"]["operating"][
        "revenue"
    ] == round(joint["plant_annual_rows"][0]["revenue_lkr"] * 100)
    bad = deepcopy(joint)
    bad["plant_annual_rows"][0]["revenue_lkr"] += 1
    with pytest.raises(ValueError):
        project_ann_c_books(bad)
    for mutate in (
        lambda d: d["transmission_finance"]["operating"][0].__setitem__(
            "receipt_usd", 9999
        ),
        lambda d: d["funding"].__setitem__(
            "equity_cents", d["funding"]["equity_cents"] + 1000
        ),
        lambda d: (
            d.__setitem__("plant_capex_usd", d["plant_capex_usd"] + 1000),
            d["funding"].__setitem__(
                "gross_capex_cents", d["funding"]["gross_capex_cents"] + 100000
            ),
        ),
        lambda d: (
            d["funding"].__setitem__(
                "debt_before_idc_cents", d["funding"]["debt_before_idc_cents"] + 500000
            ),
            d["funding"].__setitem__(
                "senior_debt_cents", d["funding"]["senior_debt_cents"] + 500000
            ),
            d["funding"].__setitem__(
                "equity_cents", d["funding"]["equity_cents"] - 500000
            ),
        ),
        lambda d: d["funding"].__setitem__("register_sha256", "0" * 64),
        lambda d: d["plant_annual_rows"][0].__setitem__("opex_usd", 1.0),
    ):
        tampered = deepcopy(joint)
        mutate(tampered)
        with pytest.raises(ValueError):
            project_ann_c_books(tampered)
    for bad_owner in (True, 0.5, 1, ""):
        bad_ledger = {
            "scope": {
                "parent": "HoldCo",
                "subsidiaries": [
                    {
                        "name": "SubCo",
                        "ownership": bad_owner,
                        "parent": "HoldCo",
                        "investment_cost_ref": "at-cost",
                    }
                ],
                "year": 2030,
                "currency": "LKR",
                "policy_ref": "p",
                "synthetic_only": True,
                "opening_group": None,
            },
            "books": [],
        }
        with pytest.raises(ValueError, match="ownership"):
            replay_statement_ledger(bad_ledger)
