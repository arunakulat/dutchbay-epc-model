import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_erection_boq as m
from analytics.contracts.ann_c_cost import (
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal
DAY = date(2030, 1, 1)
VINTAGE = date(2026, 1, 1)


def pin(p, s, c, r):
    sources = {}

    def digest(x):
        raw = m.fixture_payload(x)
        h = hashlib.sha256(raw).hexdigest()
        sources[h] = raw
        return h

    return m.ErectionInputs(
        replace(
            p, schedule_sha256=digest(s), crane_sha256=digest(c), rates_sha256=digest(r)
        ),
        s,
        c,
        r,
        sources,
    )


def inputs():
    s = m.ErectionSchedule(
        "candidate",
        "T01",
        "layout",
        "fixture-crane",
        D(8),
        (
            m.LiftGroup("tower", 3, D(40), D(2), D(20), D(80), D(3), 4),
            m.LiftGroup("nacelle", 1, D(70), D(3), D(25), D(120), D(4), 6),
        ),
        (m.CommissioningGroup("electromechanical-test", 2, D(5), 3),),
    )
    c = m.CraneFixture(
        "fixture-crane",
        (m.CapacityPoint(D(20), D(80), D(50)), m.CapacityPoint(D(25), D(120), D(80))),
    )
    rates = (4000, 1500, 30, 10000)
    r = m.ErectionRates(
        tuple(
            m.ErectionRate(k, u, "LKR" if idx == 1 else "USD", D(rate))
            for idx, ((k, u), rate) in enumerate(zip(m.UNITS, rates, strict=True))
        ),
        VINTAGE,
        "fixture",
        D(300),
    )
    p = m.ErectionPlan(
        "candidate",
        "T01",
        "layout",
        "spv",
        "",
        "",
        "",
        ("tower", "nacelle"),
        ("electromechanical-test",),
        tuple(k for k, u in m.UNITS),
        DAY,
    )
    return pin(p, s, c, r)


def request(i):
    prepared = m.prepare_erection(i)
    reg = prepared.register
    approvals = {
        x.line_id: SyntheticApproval(
            "fixture", line_sha256(x), x.evidence.source_sha256
        )
        for x in reg.lines
    }
    manifest = validate_ann_c_register(
        reg, source_bytes=prepared.source_bytes, approvals=approvals
    ).manifest_sha256
    plan = CoveragePlan(
        manifest,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), m.CONSUMER) for x in reg.lines
        ),
    )
    return m.ErectionRequest(i, approvals, plan)


def test_actual_erection_a06():
    out = m.execute_erection(request(inputs()))
    assert out.finance_eligible is False
    assert out.prepared.quantities == m.ErectionQuantities(
        4, D(13), 2, D(16), D(60), D(30), D(199)
    )
    assert out.physical.pre_levy_capex_usd == 19200
    assert {x.currency: x.candidate_amount for x in out.physical.native.deltas} == {
        "USD": 18900,
        "LKR": 90000,
    }
    assert len(out.coverage.claims) == 4
    assert all(x.package == 4 for x in out.prepared.register.lines)


def test_whole_task_shift_boundary():
    i = inputs()
    # Four 5-hour lifts cannot fit two per eight-hour shift; do not use ceil(20/8).
    s = replace(
        i.schedule, lifts=tuple(replace(x, hours_each=D(5)) for x in i.schedule.lifts)
    )
    o = m.execute_erection(request(pin(i.plan, s, i.crane, i.rates)))
    assert o.prepared.quantities.active_crane_hours == 20
    assert o.prepared.quantities.crane_hire_days == 4
    assert o.prepared.quantities.paid_crane_hours == 32


def test_default_off(monkeypatch):
    def fail(*a, **kw):
        raise AssertionError("disabled producer invoked")

    monkeypatch.setattr(m, "preview_ann_c_physical_year", fail)
    assert m.execute_erection() is None


@pytest.mark.parametrize(
    "bad",
    [
        "load",
        "chart",
        "chart_duplicate",
        "chart_extra",
        "radius",
        "shift",
        "long_task",
        "count_bool",
        "crew_zero",
        "negative",
        "float",
        "nan",
        "missing_lift",
        "duplicate_lift",
        "commission_overlap",
        "missing_commission",
        "wrong_layout",
        "wrong_crane",
        "wrong_unit",
        "missing_rate",
        "duplicate_rate",
        "scope",
        "stale",
        "extra_source",
    ],
)
def test_invalid_inputs(bad):
    i = inputs()
    p, s, c, r = i.plan, i.schedule, i.crane, i.rates
    if bad == "load":
        s = replace(s, lifts=(s.lifts[0], replace(s.lifts[1], rigging_mass_t=D(11))))
    elif bad == "chart":
        c = replace(c, points=c.points[:-1])
    elif bad == "chart_duplicate":
        c = replace(c, points=(c.points[0], c.points[0]))
    elif bad == "chart_extra":
        c = replace(c, points=(*c.points, m.CapacityPoint(D(2), D(3), D(4))))
    elif bad == "radius":
        s = replace(s, lifts=(replace(s.lifts[0], radius_m=D(21)), s.lifts[1]))
    elif bad == "shift":
        s = replace(s, shift_hours=D(25))
    elif bad == "long_task":
        s = replace(s, lifts=(replace(s.lifts[0], hours_each=D(9)), s.lifts[1]))
    elif bad == "count_bool":
        s = replace(s, lifts=(replace(s.lifts[0], count=True), s.lifts[1]))
    elif bad == "crew_zero":
        s = replace(s, lifts=(replace(s.lifts[0], nonoperator_crew=0), s.lifts[1]))
    elif bad == "negative":
        s = replace(s, lifts=(replace(s.lifts[0], rigging_mass_t=D(-1)), s.lifts[1]))
    elif bad == "float":
        s = replace(s, lifts=(replace(s.lifts[0], component_mass_t=40.0), s.lifts[1]))
    elif bad == "nan":
        s = replace(s, lifts=(replace(s.lifts[0], hours_each=D("NaN")), s.lifts[1]))
    elif bad == "missing_lift":
        s = replace(s, lifts=s.lifts[:-1])
    elif bad == "duplicate_lift":
        s = replace(s, lifts=(s.lifts[0], s.lifts[0]))
    elif bad == "commission_overlap":
        s = replace(s, commissioning=(replace(s.commissioning[0], task_id="tower"),))
        p = replace(p, expected_commissioning_ids=("tower",))
    elif bad == "missing_commission":
        s = replace(s, commissioning=())
    elif bad == "wrong_layout":
        s = replace(s, layout_id="other")
    elif bad == "wrong_crane":
        c = replace(c, config_id="other")
    elif bad == "wrong_unit":
        r = replace(
            r, entries=(replace(r.entries[0], unit=QuantityUnit.HOUR), *r.entries[1:])
        )
    elif bad == "missing_rate":
        r = replace(r, entries=r.entries[:-1])
    elif bad == "duplicate_rate":
        r = replace(r, entries=(r.entries[0], *r.entries[:-1]))
    elif bad == "scope":
        p = replace(p, expected_components=p.expected_components[:-1])
    elif bad == "stale":
        with pytest.raises(ValueError):
            m.prepare_erection(replace(i, schedule=replace(s, shift_hours=D(9))))
        return
    else:
        with pytest.raises(ValueError):
            m.prepare_erection(
                replace(i, source_bytes={**i.source_bytes, "other": b"x"})
            )
        return
    with pytest.raises(ValueError):
        m.prepare_erection(pin(p, s, c, r))


@pytest.mark.parametrize(
    "bad",
    ["approval", "coverage", "producer_cost", "producer_scope", "producer_identity"],
)
def test_invalid_consumption(bad, monkeypatch):
    req = request(inputs())
    if bad == "approval":
        req = replace(req, approvals={})
    elif bad == "coverage":
        req = replace(
            req,
            coverage=replace(req.coverage, assignments=req.coverage.assignments[:-1]),
        )
    else:
        original = m.preview_ann_c_physical_year

        def drift(*a, **kw):
            result = original(*a, **kw)
            if bad == "producer_cost":
                return replace(result, pre_levy_capex_usd=result.pre_levy_capex_usd + 1)
            if bad == "producer_scope":
                return replace(result, expected_scope=result.expected_scope[:-1])
            return replace(
                result,
                projections=(
                    replace(result.projections[0], event_id="other"),
                    *result.projections[1:],
                ),
            )

        monkeypatch.setattr(m, "preview_ann_c_physical_year", drift)
    with pytest.raises(ValueError):
        m.execute_erection(req)
