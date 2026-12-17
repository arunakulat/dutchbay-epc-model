"""Independent exact-cent cash and equity oracles for the ANN fixture."""

from copy import deepcopy

import pytest

from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from finance.ann_c_accounting_fixture import project_ann_c_books
from finance.ann_c_statement_schedules import statement_schedules
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture
def subject():
    cfg, p = case()
    return project_ann_c_books(execute_joint_ann(cfg, p.request))


def test_source_cash_equity_and_debt(subject):
    before = deepcopy(subject)
    r = statement_schedules(subject)
    assert subject == before
    assert [
        (
            x["opening_cash_cents"],
            x["operating_cents"],
            x["investing_cents"],
            x["financing_cents"],
            x["closing_cash_cents"],
        )
        for x in r["cashflow"]
    ] == [
        (917516172300, -3483000, -2197009541400, 1650921073200, 371424221100),
        (371424221100, 20169000, -1464653827800, 1100985174333, 7775736633),
        (7775736633, 1621126022580, 0, -666953106531, 961948652682),
    ]
    assert [x["closing_retained_cents"] for x in r["equity"]] == [
        -600000000,
        -86644991464,
        # 2032 deferred tax at the fixture scenario's tax.corporate_tax_rate (24%).
        741615452196,
    ]
    assert [x["closing_nci_cents"] for x in r["equity"]] == [2880000, 2548260, 2800801]
    for row in r["cashflow"]:
        d = row["senior_debt"]
        assert (
            d["opening_cents"]
            + d["draw_cents"]
            + d["repayment_cents"]
            + d["capitalized_idc_cents"]
            + d["fx_cents"]
            == d["closing_cents"]
        )
        assert (
            row["profit_cents"] + sum(row["operating_bridge_cents"].values())
            == row["operating_cents"]
        )


@pytest.mark.parametrize(
    "kind", ["year", "ledger", "profit", "balance", "eligible", "opening"]
)
def test_refuses_invalid_subject(subject, kind):
    if kind == "year":
        subject["years"].pop()
    elif kind == "ledger":
        subject["ledger_inputs"][0]["books"][1]["journals"][0]["postings"][0][
            "cents"
        ] += 1
    elif kind == "profit":
        subject["years"][0]["group"]["income_statement"]["profit_cents"] += 1
    elif kind == "balance":
        subject["years"][0]["group"]["balance_sheet"]["current_assets"]["cash"] += 1
    elif kind == "eligible":
        subject["finance_eligible"] = True
    else:
        subject["years"][1]["opening_group"]["balance_sheet"]["current_assets"][
            "cash"
        ] += 1
    with pytest.raises(ValueError):
        statement_schedules(subject)


def test_refuses_unclassified_but_balanced_cash(subject):
    from finance.group_financial_statements import replay_statement_ledger

    ledger = subject["ledger_inputs"][0]
    j = ledger["books"][1]["journals"][0]
    j["journal_id"] = "2030-PlantCo-unknown"
    subject["years"][0] = replay_statement_ledger(ledger)
    with pytest.raises(ValueError, match="unclassified cash"):
        statement_schedules(subject)
