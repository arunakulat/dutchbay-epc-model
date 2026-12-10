"""Synthetic package 10 independent native and physical receipt oracles."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from hashlib import sha256

import pytest

from analytics.contracts import ann_c_development_cost as module
from analytics.contracts.ann_c_cost import (
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan
from analytics.contracts.ann_c_development_cost import (
    CONSUMER,
    DevelopmentCost,
    DevelopmentInputs,
    DevelopmentKind,
    DevelopmentPlan,
    DevelopmentRequest,
    DevelopmentSchedule,
    DevelopmentScope,
    execute_development_cost,
    fixture_payload,
    prepare_development_cost,
)
from wind_resource.hub_height_engineering import CostCategory

D = Decimal
K = DevelopmentKind
U = QuantityUnit


def bind(plan, schedule):
    raw = fixture_payload(schedule)
    digest = sha256(raw).hexdigest()
    return DevelopmentInputs(
        replace(plan, schedule_sha256=digest), schedule, {digest: raw}
    )


def fixture():
    def entry(name, kind, quantity, unit, rate, currency):
        return DevelopmentCost(
            DevelopmentScope(name, kind, (f"atom-{name}",)),
            D(quantity),
            unit,
            D(rate),
            currency,
        )

    schedule = DevelopmentSchedule(
        "fixture-group",
        "fixture-owner",
        date(2030, 1, 1),
        date(2029, 1, 1),
        "fixture-vintage",
        D("300"),
        (
            entry("dev", K.DEVELOPMENT_CAPITAL, "20", U.HOUR, "500", "USD"),
            entry("purchase", K.LAND_ACQUISITION, "1000", U.M2, "300", "LKR"),
            entry("lease", K.LAND_LEASE, "1000", U.M2, "30", "LKR"),
            entry("build-ins", K.CONSTRUCTION_INSURANCE, "1", U.LOT, "2000", "USD"),
            entry("operate-ins", K.OPERATING_INSURANCE, "1", U.YEAR, "1200", "USD"),
            entry("esg-init", K.ESG_CAPITAL, "1", U.LOT, "600000", "LKR"),
            entry("esg-year", K.ESG_OPERATING, "10", U.DAY, "100", "USD"),
        ),
    )
    plan = DevelopmentPlan(
        schedule.asset_id, schedule.owner, "", tuple(e.scope for e in schedule.entries)
    )
    return bind(plan, schedule)


def request(inputs):
    prep = prepare_development_cost(inputs)
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), prep.source_sha256)
        for x in prep.register.lines
    }
    manifest = validate_ann_c_register(
        prep.register, source_bytes=prep.source_bytes, approvals=approvals
    ).manifest_sha256
    coverage = CoveragePlan(
        manifest,
        tuple(
            CoverageAssignment(x.line_id, line_sha256(x), CONSUMER)
            for x in prep.register.lines
        ),
    )
    return DevelopmentRequest(inputs, approvals, coverage)


def test_actual_native_capex_opex_and_receipts():
    result = execute_development_cost(request(fixture()))
    assert result is not None and result.finance_eligible is False
    assert result.physical.pre_levy_capex_usd == pytest.approx(15000)
    assert result.physical.annual_opex_usd == pytest.approx(2300)
    assert {
        (d.cost_category, d.currency): d.candidate_amount
        for d in result.physical.native.deltas
    } == {
        (CostCategory.CAPEX, "USD"): D("12000"),
        (CostCategory.CAPEX, "LKR"): D("900000"),
        (CostCategory.OPEX_ANNUAL, "USD"): D("2200"),
        (CostCategory.OPEX_ANNUAL, "LKR"): D("30000"),
    }
    lines = result.prepared.register.lines
    assert all(x.package == 10 for x in lines)
    assert {x.line_id for x in lines if x.ledger is Ledger.PHYSICAL_CAPEX} == {
        "dev",
        "purchase",
        "build-ins",
        "esg-init",
    }
    assert len(result.coverage.claims) == 7
    assert result.coverage.register_sha256 == result.physical.register_manifest_sha256
    assert {c.line_sha256 for c in result.coverage.claims} == {
        line_sha256(x) for x in lines
    }


@pytest.mark.parametrize("rounding", [ROUND_DOWN, ROUND_UP])
def test_hostile_decimal_context(rounding):
    req = request(fixture())
    expected = execute_development_cost(req)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = rounding
        actual = execute_development_cost(req)
    assert actual == expected


def test_default_off_and_effective_refusal():
    assert execute_development_cost() is None
    with pytest.raises(ValueError, match="synthetic-only"):
        execute_development_cost(request(fixture()), mode="effective")


@pytest.mark.parametrize(
    "mutation", ["missing", "duplicate", "class", "atom", "owner", "vintage", "fx"]
)
def test_closed_scope_and_schedule_refusals(mutation):
    inputs = fixture()
    p, s = inputs.plan, inputs.schedule
    first = s.entries[0]
    if mutation == "missing":
        s = replace(s, entries=s.entries[1:])
    elif mutation == "duplicate":
        s = replace(s, entries=s.entries + (first,))
    elif mutation == "class":
        s = replace(
            s,
            entries=(replace(first, scope=replace(first.scope, kind=K.ESG_CAPITAL)),)
            + s.entries[1:],
        )
    elif mutation == "atom":
        s = replace(
            s,
            entries=(
                replace(
                    first,
                    scope=replace(
                        first.scope, coverage_ids=s.entries[1].scope.coverage_ids
                    ),
                ),
            )
            + s.entries[1:],
        )
    elif mutation == "owner":
        s = replace(s, owner="wrong-owner")
    elif mutation == "vintage":
        s = replace(s, vintage=date(2031, 1, 1))
    else:
        s = replace(s, fx_lkr_per_usd=D("0"))
    with pytest.raises(ValueError):
        prepare_development_cost(bind(p, s))


@pytest.mark.parametrize(
    "change",
    [
        {"quantity": D("NaN")},
        {"quantity": D("0")},
        {"rate": D("-1")},
        {"rate": D("0.000001")},
        {"currency": "EUR"},
        {"unit": U.MWH},
    ],
)
def test_invalid_quantity_rate_or_unit(change):
    i = fixture()
    schedule = replace(
        i.schedule,
        entries=(replace(i.schedule.entries[0], **change),) + i.schedule.entries[1:],
    )
    with pytest.raises(ValueError):
        prepare_development_cost(bind(i.plan, schedule))


def test_source_approval_and_consumption_mismatch():
    i = fixture()
    with pytest.raises(ValueError, match="source bytes"):
        prepare_development_cost(
            replace(i, source_bytes={i.plan.schedule_sha256: b"bad"})
        )
    r = request(i)
    with pytest.raises(ValueError):
        execute_development_cost(replace(r, approvals={}))
    with pytest.raises(ValueError):
        execute_development_cost(
            replace(
                r, coverage=replace(r.coverage, assignments=r.coverage.assignments[:-1])
            )
        )


@pytest.mark.parametrize("capital", [True, False])
def test_capex_only_and_opex_only(capital):
    i = fixture()
    kinds = {
        K.DEVELOPMENT_CAPITAL,
        K.LAND_ACQUISITION,
        K.CONSTRUCTION_INSURANCE,
        K.ESG_CAPITAL,
    }
    entries = tuple(e for e in i.schedule.entries if (e.scope.kind in kinds) == capital)
    i = bind(
        replace(i.plan, expected_scope=tuple(e.scope for e in entries)),
        replace(i.schedule, entries=entries),
    )
    r = execute_development_cost(request(i))
    assert r is not None
    assert r.physical.pre_levy_capex_usd == pytest.approx(15000 if capital else 0)
    assert r.physical.annual_opex_usd == pytest.approx(0 if capital else 2300)


def test_refuse_wrong_physical_receipt(monkeypatch):
    actual = module.preview_ann_c_physical_year

    def corrupt(*args, **kwargs):
        return replace(actual(*args, **kwargs), annual_opex_usd=1)

    monkeypatch.setattr(module, "preview_ann_c_physical_year", corrupt)
    with pytest.raises(ValueError, match="USD cost conservation"):
        execute_development_cost(request(fixture()))
