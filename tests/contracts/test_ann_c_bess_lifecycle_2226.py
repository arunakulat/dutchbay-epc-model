"""Independent dated lifecycle, native cost and canonical consumer checks."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest

from analytics.contracts.ann_c_bess_lifecycle import (
    CONSUMER,
    LifecycleEvent,
    LifecycleInputs,
    LifecyclePlan,
    LifecycleRequest,
    LifecycleSchedule,
    execute_lifecycle,
    fixture_payload,
    prepare_lifecycle,
)
from analytics.contracts.ann_c_cost import (
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal


def bind(plan, schedule):
    raw = fixture_payload(schedule)
    digest = sha256(raw).hexdigest()
    return LifecycleInputs(
        replace(plan, schedule_sha256=digest), schedule, {digest: raw}
    )


def fixture():
    schedule = LifecycleSchedule(
        "fixture-bess",
        2030,
        6,
        D("20"),
        D("0.1"),
        D("0.7"),
        (
            LifecycleEvent(
                "augment",
                "augmentation",
                3,
                date(2032, 7, 1),
                D("5"),
                D("100000"),
                D("0.95"),
            ),
            LifecycleEvent(
                "replace",
                "replacement",
                5,
                date(2034, 7, 1),
                D("20"),
                D("80000"),
                D("1"),
            ),
        ),
        tuple(D(x) for x in ("300", "310", "320", "330", "340", "350")),
        date(2029, 1, 1),
        "fixture-price",
        "fixture-annual-fx",
    )
    return bind(
        LifecyclePlan("fixture-bess", "", ("augment", "replace"), ("a", "b"), 3333),
        schedule,
    )


def request(inputs):
    prep = prepare_lifecycle(inputs)
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), prep.source_sha256)
        for x in prep.register.lines
    }
    digest = validate_ann_c_register(
        prep.register,
        source_bytes=prep.source_bytes,
        approvals=approvals,
    ).manifest_sha256
    coverage = CoveragePlan(
        digest,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), CONSUMER)
            for x in prep.register.lines
        ),
    )
    return LifecycleRequest(inputs, approvals, coverage)


def test_canonical_dated_lifecycle():
    receipt = execute_lifecycle(request(fixture()))
    assert receipt is not None and receipt.finance_eligible is False
    assert [x.soh for x in receipt.years] == pytest.approx(
        [1, 0.9, 0.95, 0.855, 1, 0.9]
    )
    assert [x.native_usd for x in receipt.years] == [0, 0, 500000, 0, 1600000, 0]
    assert [x.canonical_lkr for x in receipt.years] == [
        0,
        0,
        160000000,
        0,
        544000000,
        0,
    ]
    assert [x.calendar_year for x in receipt.years] == list(range(2030, 2036))
    assert (
        receipt.coverage.register_sha256 == receipt.allocation.register_manifest_sha256
    )
    for line in receipt.prepared.register.lines:
        assert line.ledger is Ledger.LIFECYCLE_CAPEX and line.native_wbs is None
    for row in receipt.allocation.rows:
        ev = row.allocation.event
        assert row.allocation.a_minor_units == Fraction(ev.minor_units * 3333, 10000)
        assert (
            row.allocation.a_minor_units + row.allocation.b_minor_units
            == ev.minor_units
        )


@pytest.mark.parametrize("rounding", [ROUND_DOWN, ROUND_UP])
def test_low_precision(rounding):
    inp = fixture()
    req = request(inp)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = rounding
        assert request(inp).coverage == req.coverage
        result = execute_lifecycle(req)
        assert result is not None
        assert result.years[2].native_usd == D("500000")


@pytest.mark.parametrize(
    "case",
    [
        "scope",
        "year",
        "date",
        "duplicate",
        "full_augmentation",
        "partial_replacement",
        "restore",
        "fx",
        "nan",
        "fractional_cent",
        "source",
        "extra_source",
        "owner",
        "horizon",
    ],
)
def test_refuses_invalid_schedule(case):
    f = fixture()
    p, s = f.plan, f.schedule
    a, b = s.events
    if case == "scope":
        p = replace(p, expected_event_ids=("augment",))
    elif case == "year":
        s = replace(s, events=(replace(a, operating_year=1), b))
    elif case == "date":
        s = replace(s, events=(replace(a, event_date=date(2033, 1, 1)), b))
    elif case == "duplicate":
        s = replace(
            s, events=(a, replace(b, operating_year=3, event_date=a.event_date))
        )
    elif case == "full_augmentation":
        s = replace(s, events=(replace(a, quantity_mwh=D("20")), b))
    elif case == "partial_replacement":
        s = replace(s, events=(a, replace(b, quantity_mwh=D("19"))))
    elif case == "restore":
        s = replace(s, events=(replace(a, restore_to_soh=D("0.5")), b))
    elif case == "fx":
        s = replace(s, annual_fx_lkr_per_usd=s.annual_fx_lkr_per_usd[:-1])
    elif case == "nan":
        s = replace(s, annual_fade=D("NaN"))
    elif case == "fractional_cent":
        s = replace(s, events=(replace(a, usd_per_mwh=D("1.0001")), b))
    elif case == "owner":
        p = replace(p, owner_a_bps=True)
    elif case == "horizon":
        s = replace(s, life_years=101)
    inp = bind(p, s)
    if case == "source":
        inp = replace(inp, source_bytes={})
    elif case == "extra_source":
        inp = replace(inp, source_bytes={**inp.source_bytes, "extra": b"extra"})
    with pytest.raises(ValueError):
        prepare_lifecycle(inp)


def test_restoration_must_not_reduce_actual_canonical_soh():
    f = fixture()
    a, b = f.schedule.events
    inp = bind(
        f.plan, replace(f.schedule, events=(replace(a, restore_to_soh=D("0.8")), b))
    )
    with pytest.raises(ValueError, match="reduces"):
        execute_lifecycle(request(inp))


def test_default_off_and_approval_binding():
    req = request(fixture())
    assert execute_lifecycle() is None
    with pytest.raises(ValueError):
        execute_lifecycle(req, mode="actual")
    with pytest.raises(ValueError):
        execute_lifecycle(replace(req, approvals={}))
    with pytest.raises(ValueError):
        execute_lifecycle(replace(req, coverage=replace(req.coverage, assignments=())))


def test_fx_and_quantity_sensitivity():
    f = fixture()
    a, b = f.schedule.events
    fx = list(f.schedule.annual_fx_lkr_per_usd)
    fx[2] = D("400")
    inp = bind(
        f.plan,
        replace(
            f.schedule,
            events=(replace(a, quantity_mwh=D("6")), b),
            annual_fx_lkr_per_usd=tuple(fx),
        ),
    )
    receipt = execute_lifecycle(request(inp))
    assert receipt is not None
    assert receipt.years[2].native_usd == D("600000")
    assert receipt.years[2].canonical_lkr == 240000000
    assert receipt.years[4].canonical_lkr == 544000000


def test_canonical_cash_drift_is_refused(monkeypatch):
    from finance import bess_revenue

    req = request(fixture())
    original = bess_revenue.bess_augmentation_capex_lkr_for_year

    def wrong(specs, year_index, fx_rate_lkr_per_usd):
        return original(specs, year_index, fx_rate_lkr_per_usd) + 1

    monkeypatch.setattr(bess_revenue, "bess_augmentation_capex_lkr_for_year", wrong)
    with pytest.raises(ValueError, match="reconciliation failed"):
        execute_lifecycle(req)
