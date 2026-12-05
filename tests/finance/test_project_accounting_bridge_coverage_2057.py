"""Fail-closed request parsing and financing-selection guards of the project
accounting bridge (#2057 coverage)."""

import copy
import json
from fractions import Fraction as F

import pytest

from finance.project_accounting_bridge import (
    FinancingAlternative,
    run_request,
    select_declared_financing,
)
from finance.project_accounting_schedules import FixedPayment
from tests.finance.test_project_accounting_schedules_2052 import (
    accounting_request,
    bridge_case,
)

CASE = bridge_case()
CFG = CASE[0]
BASE = accounting_request(CFG, CASE)


def run(mutator=None, raw=None):
    request = copy.deepcopy(BASE)
    if mutator is not None:
        mutator(request)
    return run_request(raw if raw is not None else json.dumps(request).encode(), CFG)


def test_unmutated_request_is_accepted():
    assert len(run()["accounting"]["rows"]) == 5


@pytest.mark.parametrize(
    "mutator,raw,message",
    [
        (None, b"[]", "exact accounting request fields"),
        (None, b'{"a": 1, "a": 2}', "duplicate JSON field: a"),
        (lambda r: r.update(extra=1), None, "exact accounting request fields"),
        (lambda r: r.pop("claims"), None, "exact accounting request fields"),
        (
            lambda r: r.update(scenario_sha256="0" * 64),
            None,
            "canonical scenario identity differ",
        ),
        (lambda r: r["scope"].update(zz=1), None, "exact BridgeScope fields"),
        (
            lambda r: r.update(assessment_calendar={"x": 1}),
            None,
            "exact AssessmentCalendar fields",
        ),
        (
            lambda r: r.update(shared_policies="x"),
            None,
            "explicit list required",
        ),
        (
            lambda r: r["shared_policies"].__setitem__(
                1, copy.deepcopy(r["shared_policies"][0])
            ),
            None,
            "shared project, country, reporting entity",
        ),
        (
            lambda r: r["shared_policies"][0].update(jurisdiction="IN"),
            None,
            "shared project, country, reporting entity",
        ),
        (
            lambda r: r["shared_invoices"][0].update(zz=1),
            None,
            "exact accounting request fields",
        ),
        (
            lambda r: r["shared_invoices"][0]["line"].pop("day"),
            None,
            "explicit dated record required",
        ),
        (
            lambda r: r["shared_invoices"][0]["line"].update(day=5),
            None,
            "explicit ISO date required",
        ),
        (
            lambda r: r["shared_invoices"][0]["line"].update(day="20270401"),
            None,
            "canonical ISO date required",
        ),
        (
            lambda r: r["shared_invoices"][0]["fx"][0].pop("day"),
            None,
            "explicit dated record required",
        ),
        (
            lambda r: r["shared_invoices"][0]["allocations"][0].update(zz=1),
            None,
            "exact Allocation fields",
        ),
        (
            lambda r: r["import_invoices"][0].update(event_id="substation"),
            None,
            "duplicate event across shared and private",
        ),
        (
            lambda r: r.update(import_component_bindings=[]),
            None,
            "one exact book component binding",
        ),
        (
            lambda r: r.update(import_component_bindings={}),
            None,
            "one exact book component binding",
        ),
        (
            lambda r: r.update(import_component_bindings={"private-invoice": "nope"}),
            None,
            "private import cost not reconciled",
        ),
        (
            lambda r: r["components"][1].update(cost="1"),
            None,
            "private import cost not reconciled",
        ),
        (
            lambda r: r["components"][1].update(recognized_on="2027-04-02"),
            None,
            "invalid component dates or residual",
        ),
        (
            lambda r: r["controls"][0].update(zz=1),
            None,
            "exact accounting request fields",
        ),
        (lambda r: r.update(claims=[{"x": 1}]), None, "explicit list required"),
        (
            lambda r: r.update(claims=[{"eligible_asset_ids": [1]}]),
            None,
            "explicit ECA asset list required",
        ),
        (lambda r: r["loan"].update(zz=1), None, "exact accounting request fields"),
        (lambda r: r["lease"].update(zz=1), None, "exact accounting request fields"),
        (
            lambda r: r.update(financing_search={"floor": "1"}),
            None,
            "exact accounting request fields",
        ),
        (
            lambda r: r.update(
                financing_search={"floor": "1", "alternatives": [{"key": "a"}]}
            ),
            None,
            "exact accounting request fields",
        ),
    ],
)
def test_request_refusals(mutator, raw, message):
    with pytest.raises(ValueError, match=message):
        run(mutator, raw)


def alternative_payload(key="a", principal="100", transaction_cost="0"):
    return {
        "key": key,
        "gross_principal": principal,
        "eligible_transaction_cost": transaction_cost,
        "rate": "1/10",
        "payments": BASE["loan"]["payments"],
        "controls": BASE["controls"],
        "source": "synthetic alternative",
    }


def test_financing_search_selects_largest_feasible_alternative():
    def add(request):
        request["financing_search"] = {
            "floor": "1/1000",
            "alternatives": [alternative_payload("a")],
        }

    result = run(add)["financing_search"]
    assert result["selected"] == "a"
    assert result["basis"] == "finite_declared_financing_not_continuous_debt_sizing"
    (row,) = result["alternatives"]
    assert row["key"] == "a" and row["feasible"] is True
    # Minimum DSCR must equal the smallest per-row held-loan DSCR of its replay.
    dscrs = [
        F(r["held_loan_dscr"])
        for r in row["evaluation"]["rows"]
        if r["held_loan_dscr"] is not None
    ]
    assert F(row["minimum_dscr"]) == min(dscrs)


def test_financing_search_with_unreachable_floor_selects_nothing():
    def add(request):
        request["financing_search"] = {
            "floor": "1000000000",
            "alternatives": [alternative_payload("a")],
        }

    result = run(add)["financing_search"]
    assert result["selected"] is None
    assert result["alternatives"][0]["feasible"] is False


def declared(key="a", principal=F(100), cost=F(0), payments=None):
    return FinancingAlternative(
        key,
        principal,
        cost,
        F(1, 10),
        tuple(payments if payments is not None else CASE[7]),
        tuple(CASE[3]),
        "synthetic alternative",
    )


def select(alternatives, floor=F(1, 1000)):
    return select_declared_financing(
        CFG,
        CASE[1],
        CASE[2],
        CASE[4],
        CASE[5],
        CASE[6],
        CASE[11],
        CASE[12],
        alternatives,
        floor,
    )


def test_selection_tie_break_prefers_larger_principal_then_key():
    result = select([declared("b"), declared("a")])
    assert result["selected"] in {"a", "b"}
    # Equal principal: key order decides, so "a" is chosen deterministically.
    assert result["selected"] == "a"


@pytest.mark.parametrize(
    "alternatives,floor",
    [
        ([], F(1)),
        ([declared("a"), declared("a")], F(1)),
        ([declared("a")], F(0)),
        ([declared("a")], F(-1)),
        ([declared("a")], 1),
    ],
)
def test_selection_refuses_incomplete_inputs(alternatives, floor):
    with pytest.raises(ValueError, match="unique complete financing alternatives"):
        select(alternatives, floor)


def test_selection_refuses_alternative_without_positive_terminal_payment():
    # The loan schedule itself refuses a zero terminal payment, so the later
    # "no positive service periods" guard in the selector is not reachable here.
    zero = [FixedPayment(2027 + i, F(0)) for i in range(5)]
    with pytest.raises(ValueError, match="positive terminal payment required"):
        select([declared("a", payments=zero)])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"key": ""},
        {"key": " "},
        {"key": 1},
        {"source": ""},
        {"source": None},
    ],
)
def test_alternative_identity_and_evidence_required(kwargs):
    base = dict(
        key="a",
        gross_principal=F(100),
        eligible_transaction_cost=F(0),
        rate=F(1, 10),
        payments=(),
        controls=(),
        source="s",
    )
    with pytest.raises(ValueError, match="explicit alternative identity"):
        FinancingAlternative(**{**base, **kwargs})


@pytest.mark.parametrize(
    "kwargs",
    [
        {"gross_principal": F(-1)},
        {"eligible_transaction_cost": F(-1)},
        {"rate": F(-1, 10)},
        {"gross_principal": 100},
        {"eligible_transaction_cost": F(100)},
        {"eligible_transaction_cost": F(101)},
    ],
)
def test_alternative_principal_costs_and_rate_validated(kwargs):
    base = dict(
        key="a",
        gross_principal=F(100),
        eligible_transaction_cost=F(0),
        rate=F(1, 10),
        payments=(),
        controls=(),
        source="s",
    )
    with pytest.raises(ValueError, match="invalid declared principal"):
        FinancingAlternative(**{**base, **kwargs})
