import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_electrical_boq as m
from analytics.contracts.ann_c_cost import (
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal


def pin(p, g, r):
    sources = {}

    def digest(x):
        b = m.fixture_payload(x)
        h = hashlib.sha256(b).hexdigest()
        sources[h] = b
        return h

    return m.ElectricalInputs(
        replace(p, schedule_sha256=digest(g), rates_sha256=digest(r)), g, r, sources
    )


def inputs():
    cable = m.ElectricalSpec("cable33", "single_core_cable", D(33), D(400), "mm2")
    transformer = m.ElectricalSpec("tr33", "transformer", D(33), D(50), "MVA")
    bay = m.ElectricalSpec("bay33", "bay", D(33), D(1250), "A")
    g = m.ElectricalSchedule(
        "fixture",
        "collector",
        "layout",
        (cable, transformer, bay),
        (m.CableRoute("route01", "corridor01", "cable33", D(1000), 2, D("1.1")),),
        (
            m.EquipmentGroup("transformers", "tr33", ("TR1", "TR2")),
            m.EquipmentGroup("bays", "bay33", ("B1", "B2", "B3")),
        ),
    )
    r = m.ElectricalRates(
        (
            m.ElectricalRate(cable, QuantityUnit.M, "USD", D(20)),
            m.ElectricalRate(transformer, QuantityUnit.ITEM, "USD", D(100000)),
            m.ElectricalRate(bay, QuantityUnit.ITEM, "LKR", D(6000000)),
        ),
        date(2026, 1, 1),
        "fixture-rates",
        D(300),
    )
    p = m.ElectricalPlan(
        "fixture",
        "collector",
        "spv",
        "layout",
        "",
        "",
        ("route01", "transformers", "bays"),
        ("corridor01",),
        ("TR1", "TR2", "B1", "B2", "B3"),
        date(2030, 1, 1),
    )
    return pin(p, g, r)


def request(i):
    prepared = m.prepare_electrical(i)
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
    return m.ElectricalRequest(i, approvals, plan)


def test_electrical_actual_consumers():
    out = m.execute_electrical(request(inputs()))
    assert out is not None and out.finance_eligible is False
    assert dict((c, q) for c, u, q in out.prepared.quantities) == {
        "route01": D(6600),
        "transformers": D(2),
        "bays": D(3),
    }
    assert out.physical.pre_levy_capex_usd == 392000
    assert out.physical.annual_opex_usd == 0
    assert {d.currency: d.candidate_amount for d in out.physical.native.deltas} == {
        "USD": D(332000),
        "LKR": D(18000000),
    }
    assert len(out.coverage.claims) == 3
    assert all(x.package == 5 for x in out.prepared.register.lines)


def test_route_sensitivity():
    i = inputs()
    a = m.execute_electrical(request(i))
    g = replace(i.schedule, routes=(replace(i.schedule.routes[0], length_m=D(1100)),))
    b = m.execute_electrical(request(pin(i.plan, g, i.rates)))
    assert b.physical.pre_levy_capex_usd - a.physical.pre_levy_capex_usd == 13200
    assert a.physical.register_manifest_sha256 != b.physical.register_manifest_sha256


def test_default_off(monkeypatch):
    def fail(*a, **kw):
        raise AssertionError("producer invoked while off")

    monkeypatch.setattr(m, "prepare_electrical", fail)
    assert m.execute_electrical() is None


@pytest.mark.parametrize(
    "case",
    (
        "duplicate_corridor",
        "wrong_corridor",
        "duplicate_equipment",
        "missing_equipment",
        "wrong_kind",
        "zero_route",
        "float_route",
        "bool_circuits",
        "negative_multiplier",
        "nonfinite",
        "rating_mismatch",
        "unit_mismatch",
        "currency",
        "extra_rate",
        "duplicate_rate",
        "wrong_scope",
        "stale_source",
        "extra_source",
        "wrong_layout",
    ),
)
def test_refuses_invalid_schedule(case):
    i = inputs()
    p, g, r = i.plan, i.schedule, i.rates
    x = g.routes[0]
    t, b = g.equipment
    if case == "duplicate_corridor":
        g = replace(g, routes=(x, replace(x, route_id="route02")))
        p = replace(p, expected_components=(*p.expected_components, "route02"))
    elif case == "wrong_corridor":
        g = replace(g, routes=(replace(x, corridor_id="other"),))
    elif case == "duplicate_equipment":
        g = replace(g, equipment=(t, replace(b, equipment_ids=("TR1", "B2", "B3"))))
    elif case == "missing_equipment":
        g = replace(g, equipment=(t, replace(b, equipment_ids=("B1", "B2"))))
    elif case == "wrong_kind":
        g = replace(g, routes=(replace(x, spec_id="tr33"),))
    elif case == "zero_route":
        g = replace(g, routes=(replace(x, length_m=D(0)),))
    elif case == "float_route":
        g = replace(g, routes=(replace(x, length_m=1000.0),))
    elif case == "bool_circuits":
        g = replace(g, routes=(replace(x, circuits=True),))
    elif case == "negative_multiplier":
        g = replace(g, routes=(replace(x, length_multiplier=D(".9")),))
    elif case == "nonfinite":
        g = replace(g, routes=(replace(x, length_m=D("NaN")),))
    elif case == "rating_mismatch":
        r = replace(
            r,
            entries=(
                replace(r.entries[0], spec=replace(r.entries[0].spec, rating=D(500))),
                *r.entries[1:],
            ),
        )
    elif case == "unit_mismatch":
        r = replace(
            r, entries=(replace(r.entries[0], unit=QuantityUnit.KM), *r.entries[1:])
        )
    elif case == "currency":
        r = replace(r, entries=(replace(r.entries[0], currency="EUR"), *r.entries[1:]))
    elif case == "extra_rate":
        r = replace(r, entries=(*r.entries, r.entries[0]))
    elif case == "duplicate_rate":
        r = replace(r, entries=(r.entries[0], r.entries[0], r.entries[2]))
    elif case == "wrong_scope":
        p = replace(p, expected_components=("other", "transformers", "bays"))
    elif case == "wrong_layout":
        g = replace(g, layout_id="other")
    elif case == "stale_source":
        with pytest.raises(ValueError):
            m.prepare_electrical(
                replace(i, schedule=replace(g, routes=(replace(x, length_m=D(1200)),)))
            )
        return
    elif case == "extra_source":
        with pytest.raises(ValueError):
            m.prepare_electrical(
                replace(i, source_bytes={**i.source_bytes, "extra": b"x"})
            )
        return
    with pytest.raises(ValueError):
        m.prepare_electrical(pin(p, g, r))


def test_stale_approval_and_coverage_refused():
    req = request(inputs())
    with pytest.raises(ValueError):
        m.execute_electrical(replace(req, approvals={}))
    with pytest.raises(ValueError):
        m.execute_electrical(
            replace(
                req,
                coverage=replace(
                    req.coverage, assignments=req.coverage.assignments[:-1]
                ),
            )
        )
