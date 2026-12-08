import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_tower_boq as m
from analytics.contracts.ann_c_cost import (
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal
DAY = date(2030, 1, 1)
VINTAGE = date(2026, 1, 1)


def inputs(mass="40", rate="1500", currency="USD"):
    design = m.TowerDesign(
        "candidate",
        "tower-1",
        "tower-config",
        "layout-fixture",
        D(120),
        (m.TowerSection("lower", 2, D(mass)), m.TowerSection("upper", 1, D(20))),
    )
    pricing = m.TowerRate("tower-config", currency, D(rate), VINTAGE, "fixture-basis")
    fx = m.FixtureFx(D(300), VINTAGE)
    sources = {}

    def digest(r):
        raw = m.fixture_payload(r)
        sha = hashlib.sha256(raw).hexdigest()
        sources[sha] = raw
        return sha

    plan = m.TowerBoqPlan(
        "candidate",
        "tower-1",
        ("lower", "upper"),
        digest(design),
        digest(pricing),
        digest(fx),
        "cost-line",
        "construction",
        DAY,
        "spv",
    )
    return m.TowerBoqInputs(plan, design, pricing, fx, sources)


def request(i):
    prepared = m.prepare_tower_boq(i)
    line = prepared.register.lines[0]
    approval = SyntheticApproval(
        "fixture-approval", line_sha256(line), prepared.source_sha256
    )
    manifest = validate_ann_c_register(
        prepared.register,
        source_bytes={prepared.source_sha256: prepared.source_bytes},
        approvals={line.line_id: approval},
    ).manifest_sha256
    plan = CoveragePlan(
        manifest, (CoverageAssignment("cost-line", line_sha256(line), m.CONSUMER),)
    )
    return m.TowerBoqRequest(i, approval, plan)


def test_default_off(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("producer called when disabled")

    monkeypatch.setattr(m, "preview_synthetic_native_wbs", forbidden)
    assert m.execute_tower_boq() is None


@pytest.mark.parametrize(
    "mass,rate,currency,expected_mass,expected_native,expected_usd",
    [
        ("40", "1500", "USD", 100, 150000, 150000),
        ("50", "1500", "USD", 120, 180000, 180000),
        ("40", "1800", "USD", 100, 180000, 180000),
        ("40", "450000", "LKR", 100, 45000000, 150000),
    ],
)
def test_actual_quantity_cost_a06(
    mass, rate, currency, expected_mass, expected_native, expected_usd
):
    result = m.execute_tower_boq(request(inputs(mass, rate, currency)))
    assert result.prepared.mass_t == expected_mass
    assert result.prepared.register.lines[0].amount_native == expected_native
    assert result.pre_levy_capex_usd == expected_usd
    assert result.annual_opex_usd == 0
    assert result.coverage.claims[0].amount_native == expected_native
    assert result.coverage.claims[0].currency == currency
    assert result.finance_eligible is False


@pytest.mark.parametrize(
    "change",
    [
        "stale_design",
        "missing_section",
        "duplicate_section",
        "negative",
        "float",
        "bad_rate",
        "wrong_fx",
        "extra_source",
        "wrong_asset",
        "missing_bytes",
    ],
)
def test_bad_inputs(change):
    i = inputs()
    d = i.design
    if change == "stale_design":
        i = replace(i, design=replace(d, hub_height_m=D(130)))
    elif change == "missing_section":
        i = replace(i, design=replace(d, sections=d.sections[:1]))
    elif change == "duplicate_section":
        i = replace(i, design=replace(d, sections=(d.sections[0], d.sections[0])))
    elif change == "negative":
        i = replace(
            i,
            design=replace(
                d, sections=(replace(d.sections[0], mass_each_t=D(-1)), d.sections[1])
            ),
        )
    elif change == "float":
        i = replace(
            i,
            design=replace(
                d, sections=(replace(d.sections[0], mass_each_t=40.0), d.sections[1])
            ),
        )
    elif change == "bad_rate":
        i = replace(i, rate=replace(i.rate, rate_per_t=D("NaN")))
    elif change == "wrong_fx":
        i = replace(i, fx=replace(i.fx, vintage=DAY))
    elif change == "extra_source":
        i = replace(i, source_bytes={**i.source_bytes, "extra": b"x"})
    elif change == "wrong_asset":
        i = replace(i, design=replace(d, asset_id="wrong"))
    else:
        i = replace(i, source_bytes={})
    with pytest.raises(ValueError):
        m.prepare_tower_boq(i)


@pytest.mark.parametrize(
    "change", ["approval", "coverage", "destination", "duplicate", "producer"]
)
def test_refusal(change, monkeypatch):
    r = request(inputs())
    if change == "approval":
        r = replace(r, approval=replace(r.approval, line_sha256="0" * 64))
    elif change == "coverage":
        r = replace(r, coverage=replace(r.coverage, register_sha256="0" * 64))
    elif change == "destination":
        r = replace(
            r,
            coverage=replace(
                r.coverage,
                assignments=(replace(r.coverage.assignments[0], consumer_id="wrong"),),
            ),
        )
    elif change == "duplicate":
        r = replace(
            r, coverage=replace(r.coverage, assignments=r.coverage.assignments * 2)
        )
    else:
        original = m.preview_synthetic_native_wbs

        def bad(**kw):
            a, b, c = original(**kw)
            return a, b + 1, c

        monkeypatch.setattr(m, "preview_synthetic_native_wbs", bad)
    with pytest.raises(ValueError):
        m.execute_tower_boq(r)
