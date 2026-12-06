"""Fail-closed model-schedule freezing refusals with exact messages (#2057 coverage)."""

from __future__ import annotations

import copy
from typing import Any, Callable

import pytest

from finance.debt.committed_schedule import freeze_model_schedule
from tests.finance.test_committed_schedule_2009 import _fixture

Mutator = Callable[[dict[str, Any], list[dict[str, Any]]], None]


def freeze(mutator: Mutator | None = None, treatment: Any = "historical_fold"):
    debt, rows = copy.deepcopy(_fixture())
    if mutator is not None:
        mutator(debt, rows)
    return freeze_model_schedule(debt, rows, bridge_treatment=treatment)


def test_unmutated_fixture_freezes_with_hand_computed_obligations():
    schedule = freeze()
    first, second = schedule.operating_rows
    # Bridge period 1 (interest 5, service 5) folds into the first operating row.
    assert (first.scheduled_interest_usd, first.scheduled_service_usd) == (10, 20)
    assert (second.scheduled_interest_usd, second.scheduled_service_usd) == (0, 0)
    assert [p.kind for p in schedule.periods] == [
        "construction",
        "bridge",
        "operating",
        "operating",
    ]


@pytest.mark.parametrize(
    "mutator,treatment,message",
    [
        (None, "other", "unsupported bridge treatment"),
        (
            lambda d, r: d.update(timeline_periods=0),
            "historical_fold",
            "invalid debt timeline",
        ),
        (
            lambda d, r: d.update(construction_periods=9),
            "historical_fold",
            "invalid debt timeline",
        ),
        (
            lambda d, r: d.pop("bridge_debt_period"),
            "historical_fold",
            "missing bridge period",
        ),
        (
            lambda d, r: d.update(bridge_debt_period=2),
            "historical_fold",
            "invalid bridge period",
        ),
        (
            lambda d, r: d.update(bridge_debt_period=4),
            "historical_fold",
            "invalid bridge period",
        ),
        (
            lambda d, r: d.update(first_operating_period=3),
            "historical_fold",
            "inconsistent first operating period",
        ),
        (
            lambda d, r: d.update(
                annual_row_debt_period_map=d["annual_row_debt_period_map"][:1]
            ),
            "historical_fold",
            "incomplete operating row map",
        ),
        (
            lambda d, r: d["annual_row_debt_period_map"].__setitem__(0, "x"),
            "historical_fold",
            "invalid row map entry",
        ),
        (
            lambda d, r: d["annual_row_debt_period_map"][0].update(debt_period=2),
            "historical_fold",
            "duplicate, missing or misaligned operating row",
        ),
        (
            lambda d, r: d["annual_row_debt_period_map"][0].update(year=0),
            "historical_fold",
            "duplicate, missing or misaligned operating row",
        ),
        (
            lambda d, r: d["annual_row_debt_period_map"][0].update(annual_row_index=5),
            "historical_fold",
            "duplicate, missing or misaligned operating row",
        ),
        (
            lambda d, r: r.__setitem__(1, "x"),
            "historical_fold",
            "invalid annual row",
        ),
        (
            lambda d, r: r[1].update(year=5.0),
            "historical_fold",
            "annual row year disagrees with debt map",
        ),
        (
            lambda d, r: r[0].update(bridge_period_treatment="equity_cfads_match"),
            "historical_fold",
            "bridge treatment disagrees with annual row",
        ),
        (
            lambda d, r: d["annual_row_debt_period_map"][0].update(year=3),
            "historical_fold",
            "annual row year disagrees|unsupported operating-year calendar",
        ),
        (
            lambda d, r: d["interest_total"].pop(),
            "historical_fold",
            "interest_total: incomplete period vector",
        ),
        (
            lambda d, r: d.update(senior_fee_deferred_usd=[None, None]),
            "historical_fold",
            "incomplete deferred fee vector",
        ),
        (
            lambda d, r: d.update(debt_schedules={"LKR": [], "USD": []}),
            "historical_fold",
            "incomplete model tranche schedules",
        ),
        (
            lambda d, r: d.update(tenor_years=9),
            "historical_fold",
            "scheduled tenor exceeds published timeline",
        ),
        (
            lambda d, r: d["debt_schedules"]["LKR"].pop(),
            "historical_fold",
            "LKR: incomplete scheduled tenor",
        ),
        (
            lambda d, r: d["debt_schedules"]["LKR"].__setitem__(1, (1, 2)),
            "historical_fold",
            "LKR: invalid schedule triple",
        ),
        (
            lambda d, r: d["debt_schedules"]["LKR"].__setitem__(1, (3, 0, 99)),
            "historical_fold",
            "LKR service",
        ),
        (
            lambda d, r: d["interest_total"].__setitem__(1, 99),
            "historical_fold",
            "aggregate scheduled interest",
        ),
        (
            lambda d, r: d["debt_service_total"].__setitem__(1, 99),
            "historical_fold",
            "aggregate scheduled service",
        ),
        (
            lambda d, r: d["balloon_interest_paid"].__setitem__(3, 9),
            "historical_fold",
            "balloon paid interest exceeds payment or accrued liability",
        ),
        (
            lambda d, r: d["senior_fee_usd"].__setitem__(1, 1),
            "historical_fold",
            "unallocated bridge fees or balloon obligation",
        ),
        (
            lambda d, r: d.update(balloon_treatment="mystery"),
            "historical_fold",
            "unsupported balloon treatment",
        ),
        (
            lambda d, r: d.update(balloon_treatment="legacy_ignore"),
            "historical_fold",
            "legacy-ignore balloon treatment has no committed schedule",
        ),
        (
            lambda d, r: r[0].update(interest_usd=11),
            "historical_fold",
            "interest_usd",
        ),
        (
            lambda d, r: r[1].update(balloon_resolution=1),
            "historical_fold",
            "balloon_resolution",
        ),
    ],
)
def test_freeze_refusals(mutator, treatment, message):
    with pytest.raises(ValueError, match=message):
        freeze(mutator, treatment)


def test_unmapped_construction_period_with_obligation_refused():
    def mutate(d, r):
        d["senior_fee_usd"][0] = 1

    with pytest.raises(ValueError, match="unmapped positive debt obligation"):
        freeze(mutate)


def test_equity_cfads_match_treatment_accepts_matching_row_label():
    def mutate(d, r):
        r[0]["bridge_period_treatment"] = "equity_cfads_match"

    schedule = freeze(mutate, "equity_cfads_match")
    assert schedule.bridge_treatment == "equity_cfads_match"
