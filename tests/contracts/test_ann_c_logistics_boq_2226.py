import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_logistics_boq as m
from analytics.contracts.ann_c_cost import (
    Incoterm,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal
DAY = date(2030, 1, 1)
VINTAGE = date(2026, 1, 1)


def pin(p, s, r):
    sources = {}

    def digest(x):
        b = m.fixture_payload(x)
        h = hashlib.sha256(b).hexdigest()
        sources[h] = b
        return h

    return m.LogisticsInputs(
        replace(p, schedule_sha256=digest(s), rates_sha256=digest(r)), s, r, sources
    )


def inputs(term=Incoterm.CIF):
    covered = {
        Incoterm.CIF: ("origin", "ocean"),
        Incoterm.FOB: ("origin",),
        Incoterm.EXW: (),
    }[term]
    buyer = tuple(x for x in m.STAGES if x not in covered)
    cargo = m.Cargo("tower-section", 5, D(40), (D(20), D(4), D(4)))
    legs = tuple(
        m.Leg(
            stage, "route-" + stage, D(distance), D(payload), (D(22), D(5), D(5)), slots
        )
        for stage, distance, payload, slots in zip(
            m.STAGES, (50, 3000, 20, 10), (80, 400, 120, 80), (2, 10, 2, 2), strict=True
        )
    )
    schedule = m.LogisticsSchedule("candidate", "t01", cargo, legs)
    rates = m.LogisticsRates(
        tuple(
            m.TripRate(
                stage,
                "LKR" if stage == "inland" else "USD",
                D(300000 if stage == "inland" else 2000),
            )
            for stage in buyer
        ),
        VINTAGE,
        "fixture",
        D(300),
    )
    plan = m.LogisticsPlan(
        "candidate",
        "t01",
        m.STAGES,
        covered,
        buyer,
        term,
        "fixture port",
        "",
        "",
        DAY,
        "spv",
    )
    return pin(plan, schedule, rates)


def request(i):
    prepared = m.prepare_logistics(i)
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
    return m.LogisticsRequest(i, approvals, plan)


def test_default_off(monkeypatch):
    def fail(*a, **kw):
        raise AssertionError("disabled called producer")

    monkeypatch.setattr(m, "preview_synthetic_native_wbs", fail)
    assert m.execute_logistics() is None


@pytest.mark.parametrize(
    "term,expected,n",
    [(Incoterm.CIF, 9000, 2), (Incoterm.FOB, 11000, 3), (Incoterm.EXW, 17000, 4)],
)
def test_actual_native_and_a06(term, expected, n):
    out = m.execute_logistics(request(inputs(term)))
    assert out.finance_eligible is False
    assert out.pre_levy_capex_usd == expected
    assert len(out.coverage.claims) == n
    q = {x.stage: x for x in out.prepared.quantities}
    assert q["marine"].trips == 3 and q["ocean"].trips == 1
    assert q["marine"].cargo_mass_t == 200 and q["marine"].tonne_km == 4000
    assert q["marine"].loaded_trip_km == 60
    if term is Incoterm.CIF:
        assert q["ocean"].supplier_covered is True
        assert {c.currency: c.amount_native for c in out.coverage.claims} == {
            "USD": 6000,
            "LKR": 900000,
        }
        assert {x.line_id for x in out.prepared.register.lines} == {
            "logistics_marine",
            "logistics_inland",
        }


@pytest.mark.parametrize(
    "bad",
    [
        "overlap",
        "missing",
        "cif_ocean",
        "extra_rate",
        "missing_rate",
        "duplicate_rate",
        "payload",
        "envelope",
        "slots",
        "negative_distance",
        "duplicate_leg",
        "missing_leg",
        "cargo_bool",
        "currency",
        "stale",
        "extra_bytes",
    ],
)
def test_invalid_inputs(bad):
    i = inputs()
    p, s, r = i.plan, i.schedule, i.rates
    if bad == "overlap":
        p = replace(p, buyer_priced=(*p.buyer_priced, "ocean"))
    elif bad == "missing":
        p = replace(p, buyer_priced=("marine",))
    elif bad == "cif_ocean":
        p = replace(
            p, supplier_covered=("origin",), buyer_priced=("ocean", "marine", "inland")
        )
    elif bad == "extra_rate":
        r = replace(r, rates=(*r.rates, m.TripRate("ocean", "USD", D(1))))
    elif bad == "missing_rate":
        r = replace(r, rates=r.rates[:-1])
    elif bad == "duplicate_rate":
        r = replace(r, rates=(r.rates[0], r.rates[0]))
    elif bad == "payload":
        s = replace(
            s, legs=(*s.legs[:2], replace(s.legs[2], payload_t=D(39)), s.legs[3])
        )
    elif bad == "envelope":
        s = replace(
            s,
            legs=(
                *s.legs[:2],
                replace(s.legs[2], envelope_m=(D(19), D(5), D(5))),
                s.legs[3],
            ),
        )
    elif bad == "slots":
        s = replace(s, legs=(replace(s.legs[0], slots=0), *s.legs[1:]))
    elif bad == "negative_distance":
        s = replace(s, legs=(replace(s.legs[0], distance_km=D(-1)), *s.legs[1:]))
    elif bad == "duplicate_leg":
        s = replace(s, legs=(*s.legs[:3], s.legs[2]))
    elif bad == "missing_leg":
        s = replace(s, legs=s.legs[:-1])
    elif bad == "cargo_bool":
        s = replace(s, cargo=replace(s.cargo, count=True))
    elif bad == "currency":
        r = replace(r, rates=(replace(r.rates[0], currency="EUR"), r.rates[1]))
    elif bad == "stale":
        with pytest.raises(ValueError):
            m.prepare_logistics(replace(i, schedule=replace(s, candidate_id="other")))
        return
    elif bad == "extra_bytes":
        with pytest.raises(ValueError):
            m.prepare_logistics(
                replace(i, source_bytes={**i.source_bytes, "extra": b"x"})
            )
        return
    with pytest.raises(ValueError):
        m.prepare_logistics(pin(p, s, r))


@pytest.mark.parametrize("bad", ["approval", "coverage", "producer"])
def test_integration_refusal(bad, monkeypatch):
    req = request(inputs())
    if bad == "approval":
        req = replace(req, approvals={})
    elif bad == "coverage":
        req = replace(
            req,
            coverage=replace(req.coverage, assignments=req.coverage.assignments[:-1]),
        )
    else:
        original = m.preview_synthetic_native_wbs

        def changed(**kw):
            a, b, c = original(**kw)
            return a, b + 1, c

        monkeypatch.setattr(m, "preview_synthetic_native_wbs", changed)
    with pytest.raises(ValueError):
        m.execute_logistics(req)
