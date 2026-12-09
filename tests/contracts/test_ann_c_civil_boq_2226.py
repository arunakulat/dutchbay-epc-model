import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_civil_boq as m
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


def pin(p, g, r):
    sources = {}

    def digest(x):
        b = m.fixture_payload(x)
        h = hashlib.sha256(b).hexdigest()
        sources[h] = b
        return h

    return m.CivilInputs(
        replace(p, geometry_sha256=digest(g), rates_sha256=digest(r)), g, r, sources
    )


def inputs():
    g = m.CivilGeometry(
        "candidate",
        "T01",
        "layout",
        tuple(map(D, (10, 10, 2))),
        tuple(map(D, (12, 12, 3))),
        tuple(map(D, ("100", "5", "0.2"))),
        tuple(map(D, ("20", "20", "0.3"))),
        (
            m.BarGroup("lower", 100, D(12), D("2.5")),
            m.BarGroup("upper", 50, D(10), D(2)),
        ),
    )
    rates = (100, 20, 1200, 15000, 18000)
    r = m.CivilRates(
        tuple(
            m.CivilRate(c, u, "USD" if idx < 3 else "LKR", D(rate))
            for idx, ((c, u), rate) in enumerate(zip(m.UNITS, rates, strict=True))
        ),
        VINTAGE,
        "fixture",
        D(300),
    )
    p = m.CivilPlan(
        "candidate",
        "T01",
        "spv",
        "layout",
        "",
        "",
        ("lower", "upper"),
        tuple(c for c, u in m.UNITS),
        DAY,
    )
    return pin(p, g, r)


def request(i):
    prepared = m.prepare_civil(i)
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
    return m.CivilRequest(i, approvals, plan)


def test_actual_civil_physical_year_a06():
    out = m.execute_civil(request(inputs()))
    assert out.finance_eligible is False
    assert {c: q for c, u, q in out.prepared.quantities} == {
        "foundation_concrete": 200,
        "foundation_excavation": 432,
        "foundation_reinforcement": 4,
        "local_road_aggregate": 100,
        "crane_pad_aggregate": 120,
    }
    assert out.physical.pre_levy_capex_usd == 45640
    assert out.physical.annual_opex_usd == 0
    assert {d.currency: d.candidate_amount for d in out.physical.native.deltas} == {
        "USD": 33440,
        "LKR": 3660000,
    }
    assert len(out.coverage.claims) == 5
    assert all(x.package == 3 for x in out.prepared.register.lines)


def test_geometry_sensitivity():
    i = inputs()
    g = replace(i.geometry, foundation_m=(D(10), D(10), D("2.5")))
    a = m.execute_civil(request(i))
    b = m.execute_civil(request(pin(i.plan, g, i.rates)))
    assert b.physical.pre_levy_capex_usd - a.physical.pre_levy_capex_usd == 5000
    assert a.physical.register_manifest_sha256 != b.physical.register_manifest_sha256


def test_default_off(monkeypatch):
    def bad(*a, **kw):
        raise AssertionError("off invoked producer")

    monkeypatch.setattr(m, "preview_ann_c_physical_year", bad)
    assert m.execute_civil() is None


@pytest.mark.parametrize(
    "bad",
    [
        "excavation",
        "negative",
        "nonfinite",
        "float",
        "zero",
        "bar_bool",
        "missing_bar",
        "duplicate_bar",
        "wrong_layout",
        "wrong_units",
        "missing_rate",
        "duplicate_rate",
        "currency",
        "scope",
        "stale",
        "extra_bytes",
    ],
)
def test_invalid_inputs(bad):
    i = inputs()
    p, g, r = i.plan, i.geometry, i.rates
    if bad == "excavation":
        g = replace(g, excavation_m=(D(9), D(12), D(3)))
    elif bad == "negative":
        g = replace(g, road_layer_m=(D(-1), D(5), D(".2")))
    elif bad == "nonfinite":
        g = replace(g, pad_layer_m=(D("NaN"), D(20), D(".3")))
    elif bad == "float":
        g = replace(g, pad_layer_m=(20.0, D(20), D(".3")))
    elif bad == "zero":
        g = replace(g, pad_layer_m=(D(0), D(20), D(".3")))
    elif bad == "bar_bool":
        g = replace(
            g,
            reinforcement=(replace(g.reinforcement[0], count=True), g.reinforcement[1]),
        )
    elif bad == "missing_bar":
        g = replace(g, reinforcement=g.reinforcement[:1])
    elif bad == "duplicate_bar":
        g = replace(g, reinforcement=(g.reinforcement[0], g.reinforcement[0]))
    elif bad == "wrong_layout":
        g = replace(g, layout_id="other")
    elif bad == "wrong_units":
        r = replace(
            r, entries=(replace(r.entries[0], unit=QuantityUnit.T), *r.entries[1:])
        )
    elif bad == "missing_rate":
        r = replace(r, entries=r.entries[:-1])
    elif bad == "duplicate_rate":
        r = replace(r, entries=(r.entries[0], *r.entries[:-1]))
    elif bad == "currency":
        r = replace(r, entries=(replace(r.entries[0], currency="EUR"), *r.entries[1:]))
    elif bad == "scope":
        p = replace(p, expected_components=p.expected_components[:-1])
    elif bad == "stale":
        with pytest.raises(ValueError):
            m.prepare_civil(
                replace(i, geometry=replace(g, foundation_m=(D(10), D(10), D("2.5"))))
            )
        return
    else:
        with pytest.raises(ValueError):
            m.prepare_civil(replace(i, source_bytes={**i.source_bytes, "extra": b"x"}))
        return
    with pytest.raises(ValueError):
        m.prepare_civil(pin(p, g, r))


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
                return replace(result, excluded_line_ids=("other",))
            return replace(
                result,
                projections=(
                    replace(result.projections[0], event_id="other"),
                    *result.projections[1:],
                ),
            )

        monkeypatch.setattr(m, "preview_ann_c_physical_year", drift)
    with pytest.raises(ValueError):
        m.execute_civil(req)
