"""Independent annual service cost and non-additive allocation oracles."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest

from analytics.contracts import ann_c_service_opex as module
from analytics.contracts.ann_c_cost import (
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from analytics.contracts.ann_c_service_opex import (
    CONSUMER,
    ServiceCost,
    ServiceInputs,
    ServicePlan,
    ServiceRequest,
    ServiceSchedule,
    execute_service_opex,
    fixture_payload,
    prepare_service_opex,
)

D = Decimal


def bind(plan, schedule):
    raw = fixture_payload(schedule)
    digest = sha256(raw).hexdigest()
    return ServiceInputs(replace(plan, schedule_sha256=digest), schedule, {digest: raw})


def fixture(package=8):
    schedule = ServiceSchedule(
        "fixture-asset",
        package,
        date(2030, 1, 1),
        date(2029, 1, 1),
        "fixture-price",
        D("300"),
        (
            ServiceCost(
                "ltsa",
                "ltsa",
                ("scheduled", "monitoring"),
                D("10"),
                QuantityUnit.ITEM,
                D("10000"),
                "USD",
            ),
            ServiceCost(
                "spares",
                "residual",
                ("excluded-spares",),
                D("1"),
                QuantityUnit.YEAR,
                D("9000000"),
                "LKR",
            ),
            ServiceCost(
                "inspection",
                "residual",
                ("inspection",),
                D("20"),
                QuantityUnit.HOUR,
                D("100"),
                "USD",
            ),
        ),
    )
    owners = ("wind-owner",) if package == 8 else ("owner-a", "owner-b")
    plan = ServicePlan(
        schedule.asset_id,
        package,
        "",
        ("ltsa", "spares", "inspection"),
        ("scheduled", "monitoring", "excluded-spares", "inspection"),
        owners,
        10000 if package == 8 else 3333,
    )
    return bind(plan, schedule)


def request(inputs):
    prep = prepare_service_opex(inputs)
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), prep.source_sha256)
        for x in prep.register.lines
    }
    digest = validate_ann_c_register(
        prep.register, source_bytes=prep.source_bytes, approvals=approvals
    ).manifest_sha256
    coverage = CoveragePlan(
        digest,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), CONSUMER)
            for x in prep.register.lines
        ),
    )
    return ServiceRequest(inputs, approvals, coverage)


@pytest.mark.parametrize("package", [8, 9])
def test_actual_annual_opex_and_attribution(package):
    result = execute_service_opex(request(fixture(package)))
    assert result is not None and result.finance_eligible is False
    assert result.physical.annual_opex_usd == pytest.approx(132000)
    assert result.physical.pre_levy_capex_usd == 0
    assert len(result.coverage.claims) == 3
    assert all(
        x.ledger is Ledger.PHYSICAL_OPEX and x.package == package
        for x in result.prepared.register.lines
    )
    assert {d.currency: d.candidate_amount for d in result.physical.native.deltas} == {
        "USD": D("102000"),
        "LKR": D("9000000"),
    }
    assert result.physical.register_manifest_sha256 == result.coverage.register_sha256
    if package == 8:
        assert result.bess_attribution is None
    else:
        attribution = result.bess_attribution
        assert attribution is not None
        assert attribution.register_manifest_sha256 == result.coverage.register_sha256
        for row in attribution.rows:
            ev = row.allocation.event
            assert row.allocation.a_minor_units == Fraction(
                ev.minor_units * 3333, 10000
            )
            assert (
                row.allocation.a_minor_units + row.allocation.b_minor_units
                == ev.minor_units
            )


@pytest.mark.parametrize("rounding", [ROUND_DOWN, ROUND_UP])
def test_hostile_decimal_context(rounding):
    inp = fixture(9)
    req = request(inp)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = rounding
        assert request(inp).coverage == req.coverage
        r = execute_service_opex(req)
        assert r is not None and r.physical.annual_opex_usd == pytest.approx(132000)
        assert r.bess_attribution is not None


@pytest.mark.parametrize(
    "case",
    [
        "duplicate_coverage",
        "missing_coverage",
        "extra_coverage",
        "duplicate_line",
        "missing_line",
        "bad_kind",
        "wrong_unit",
        "year_count",
        "bad_rate",
        "currency",
        "fractional_cent",
        "fx",
        "date",
        "owner",
        "package",
        "source",
    ],
)
def test_refuses_invalid_scope(case):
    f = fixture()
    p, s = f.plan, f.schedule
    a, b, c = s.entries
    if case == "duplicate_coverage":
        s = replace(s, entries=(a, replace(b, coverage_ids=("scheduled",)), c))
    elif case == "missing_coverage":
        p = replace(p, expected_coverage=p.expected_coverage[:-1])
    elif case == "extra_coverage":
        p = replace(p, expected_coverage=(*p.expected_coverage, "other"))
    elif case == "duplicate_line":
        s = replace(s, entries=(a, replace(b, line_id=a.line_id), c))
    elif case == "missing_line":
        p = replace(p, expected_line_ids=p.expected_line_ids[:-1])
    elif case == "bad_kind":
        s = replace(s, entries=(replace(a, kind="warranty"), b, c))
    elif case == "wrong_unit":
        s = replace(s, entries=(replace(a, unit=QuantityUnit.M3), b, c))
    elif case == "year_count":
        s = replace(s, entries=(a, replace(b, quantity=D("2")), c))
    elif case == "bad_rate":
        s = replace(s, entries=(replace(a, rate=D("NaN")), b, c))
    elif case == "currency":
        s = replace(s, entries=(replace(a, currency="EUR"), b, c))
    elif case == "fractional_cent":
        s = replace(s, entries=(replace(a, rate=D("1.0001")), b, c))
    elif case == "fx":
        s = replace(s, fx_lkr_per_usd=D("0"))
    elif case == "date":
        s = replace(s, vintage=date(2031, 1, 1))
    elif case == "owner":
        p = replace(p, owner_a_bps=3333)
    elif case == "package":
        p = replace(p, package=10)
    inp = bind(p, s)
    if case == "source":
        inp = replace(inp, source_bytes={})
    with pytest.raises(ValueError):
        prepare_service_opex(inp)


def test_default_off_stale_and_corrupt_physical(monkeypatch):
    req = request(fixture())
    assert execute_service_opex() is None
    with pytest.raises(ValueError):
        execute_service_opex(req, mode="actual")
    with pytest.raises(ValueError):
        execute_service_opex(replace(req, approvals={}))
    with pytest.raises(ValueError):
        execute_service_opex(
            replace(req, coverage=replace(req.coverage, assignments=()))
        )
    original = module.preview_ann_c_physical_year

    def wrong(*args, **kwargs):
        result = original(*args, **kwargs)
        return replace(result, annual_opex_usd=result.annual_opex_usd + 1)

    monkeypatch.setattr(module, "preview_ann_c_physical_year", wrong)
    with pytest.raises(ValueError, match="conservation"):
        execute_service_opex(req)


def test_corrupt_allocation_refused(monkeypatch):
    req = request(fixture(9))
    original = module.preview_ann_c_bess_allocation

    def wrong(*args, **kwargs):
        result = original(*args, **kwargs)
        row = result.rows[0]
        return replace(
            result,
            rows=(
                replace(
                    row, allocation=replace(row.allocation, a_minor_units=Fraction(0))
                ),
                *result.rows[1:],
            ),
        )

    monkeypatch.setattr(module, "preview_ann_c_bess_allocation", wrong)
    with pytest.raises(ValueError, match="conservation"):
        execute_service_opex(req)
