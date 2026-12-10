"""Independent synthetic initial BESS equipment and native allocation oracles."""

from dataclasses import replace
from datetime import date
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from fractions import Fraction
from hashlib import sha256

import pytest

from analytics.contracts import ann_c_bess_boq as module
from analytics.contracts.ann_c_bess_boq import (
    COMPONENTS,
    CONSUMER,
    BessEquipmentSchedule,
    BessInputs,
    BessPlan,
    BessRate,
    BessRates,
    BessRequest,
    execute_bess_boq,
    fixture_payload,
    prepare_bess_boq,
)
from analytics.contracts.ann_c_cost import (
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import CoverageAssignment, CoveragePlan

D = Decimal


def fixture():
    schedule = BessEquipmentSchedule(
        "synthetic",
        "storage-fixture",
        D("10"),
        D("2"),
        D("20"),
        "container-5mwh",
        D("5"),
        ("c1", "c2", "c3", "c4"),
        "pcs-5mw",
        D("5"),
        ("p1", "p2"),
    )
    rates = BessRates(
        (
            BessRate(COMPONENTS[0], "container-5mwh", "USD", D("400000")),
            BessRate(COMPONENTS[1], "pcs-5mw", "USD", D("150000")),
            BessRate(
                COMPONENTS[2],
                "container_and_pcs_item_installation",
                "LKR",
                D("3000000"),
            ),
        ),
        date(2029, 1, 1),
        "synthetic-price",
    )
    plan = BessPlan(
        "synthetic",
        "storage-fixture",
        "",
        "",
        ("c1", "c2", "c3", "c4"),
        ("p1", "p2"),
        COMPONENTS,
        date(2030, 1, 1),
        ("owner-a", "owner-b"),
        4000,
    )
    return inputs(plan, schedule, rates)


def inputs(plan, schedule, rates):
    s, r = fixture_payload(schedule), fixture_payload(rates)
    sd, rd = sha256(s).hexdigest(), sha256(r).hexdigest()
    return BessInputs(
        replace(plan, schedule_sha256=sd, rates_sha256=rd),
        schedule,
        rates,
        {sd: s, rd: r},
    )


def request(inp):
    prepared = prepare_bess_boq(inp)
    approvals = {
        line.line_id: SyntheticApproval(
            "synthetic", line_sha256(line), prepared.source_sha256
        )
        for line in prepared.register.lines
    }
    digest = validate_ann_c_register(
        prepared.register,
        source_bytes=prepared.source_bytes,
        approvals=approvals,
    ).manifest_sha256
    coverage = CoveragePlan(
        digest,
        tuple(
            CoverageAssignment(line.line_id, line_sha256(line), CONSUMER)
            for line in prepared.register.lines
        ),
    )
    return BessRequest(inp, approvals, coverage)


def test_actual_bess_consumers():
    receipt = execute_bess_boq(request(fixture()))
    assert receipt is not None and receipt.finance_eligible is False
    assert receipt.prepared.sizing.energy_mwh == 20
    assert receipt.prepared.sizing.power_mw == 10
    assert dict(receipt.prepared.quantities) == dict(
        zip(COMPONENTS, (4, 2, 6), strict=True)
    )
    assert dict(receipt.native_totals) == {"USD": D("1900000"), "LKR": D("18000000")}
    assert (
        receipt.allocation.register_manifest_sha256 == receipt.coverage.register_sha256
    )
    for row in receipt.allocation.rows:
        assert row.allocation.a_minor_units == Fraction(
            row.allocation.event.minor_units * 2, 5
        )
        assert (
            row.allocation.a_minor_units + row.allocation.b_minor_units
            == row.allocation.event.minor_units
        )
    assert len(receipt.coverage.claims) == 3
    assert (
        receipt.allocation.finance_eligible is False
        and receipt.coverage.finance_eligible is False
    )


def test_sensitivity():
    f = fixture()
    s = replace(
        f.schedule,
        power_mw=D("15"),
        energy_mwh=D("30"),
        container_ids=("c1", "c2", "c3", "c4", "c5", "c6"),
        pcs_ids=("p1", "p2", "p3"),
    )
    p = replace(
        f.plan, expected_container_ids=s.container_ids, expected_pcs_ids=s.pcs_ids
    )
    result = execute_bess_boq(request(inputs(p, s, f.rates)))
    assert result is not None
    assert dict(result.native_totals) == {"USD": D("2850000"), "LKR": D("27000000")}


@pytest.mark.parametrize(
    "case",
    [
        "energy",
        "duration",
        "pcs",
        "missing",
        "duplicate",
        "cross",
        "extra",
        "rate_missing",
        "rate_duplicate",
        "rate_spec",
        "rate_currency",
        "fractional_cent",
        "nan",
        "bool",
        "ownership",
        "coverage",
        "source",
        "stale_vintage",
    ],
)
def test_refuses_invalid_scope(case):
    f = fixture()
    p, s, r = f.plan, f.schedule, f.rates
    if case == "energy":
        s = replace(s, energy_mwh=D("20.01"))
    elif case == "duration":
        s = replace(s, duration_h=D("3"))
    elif case == "pcs":
        s = replace(s, pcs_mw=D("6"))
    elif case == "missing":
        s = replace(s, container_ids=("c1", "c2", "c3"))
    elif case == "duplicate":
        s = replace(s, container_ids=("c1", "c2", "c3", "c3"))
    elif case == "cross":
        s = replace(s, pcs_ids=("c1", "p2"))
        p = replace(p, expected_pcs_ids=s.pcs_ids)
    elif case == "extra":
        p = replace(p, expected_pcs_ids=("p1", "p2", "p3"))
    elif case == "rate_missing":
        r = replace(r, entries=r.entries[:-1])
    elif case == "rate_duplicate":
        r = replace(r, entries=(*r.entries, r.entries[0]))
    elif case == "rate_spec":
        r = replace(r, entries=(replace(r.entries[0], spec="wrong"), *r.entries[1:]))
    elif case == "rate_currency":
        r = replace(r, entries=(replace(r.entries[0], currency="EUR"), *r.entries[1:]))
    elif case == "fractional_cent":
        r = replace(
            r, entries=(replace(r.entries[0], rate=D("1.0001")), *r.entries[1:])
        )
    elif case == "nan":
        s = replace(s, container_mwh=D("NaN"))
    elif case == "bool":
        p = replace(p, owner_a_bps=True)
    elif case == "ownership":
        p = replace(p, owners=("owner-a", "owner-a"))
    elif case == "coverage":
        p = replace(p, expected_components=COMPONENTS[:-1])
    elif case == "stale_vintage":
        r = replace(r, vintage=date(2031, 1, 1))
    f = inputs(p, s, r)
    if case == "source":
        f = replace(f, source_bytes={})
    with pytest.raises(ValueError):
        prepare_bess_boq(f)


def test_default_off_and_stale_admission(monkeypatch):
    req = request(fixture())
    assert execute_bess_boq() is None
    with pytest.raises(ValueError):
        execute_bess_boq(req, mode="actual")
    with pytest.raises(ValueError):
        execute_bess_boq(replace(req, approvals={}))
    with pytest.raises(ValueError):
        execute_bess_boq(replace(req, coverage=replace(req.coverage, assignments=())))
    original = module.preview_ann_c_bess_allocation

    def corrupt(*args, **kwargs):
        result = original(*args, **kwargs)
        first = result.rows[0]
        return replace(
            result,
            rows=(
                replace(
                    first,
                    allocation=replace(first.allocation, a_minor_units=Fraction(1)),
                ),
                *result.rows[1:],
            ),
        )

    monkeypatch.setattr(module, "preview_ann_c_bess_allocation", corrupt)
    with pytest.raises(ValueError):
        execute_bess_boq(req)


@pytest.mark.parametrize("rounding", [ROUND_DOWN, ROUND_UP])
def test_nonround_owner_shares_ignore_caller_context(rounding):
    f = fixture()
    inp = replace(f, plan=replace(f.plan, owner_a_bps=3333))
    baseline = request(inp)
    expected = (("owner-a", D("0.3333")), ("owner-b", D("0.6667")))
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = rounding
        prepared = prepare_bess_boq(inp)
        assert all(
            line.owner_allocations == expected for line in prepared.register.lines
        )
        low_precision_request = request(inp)
        assert low_precision_request.coverage == baseline.coverage
        for req in (baseline, low_precision_request):
            result = execute_bess_boq(req)
            assert result is not None
            assert dict(result.native_totals) == {
                "USD": D("1900000"),
                "LKR": D("18000000"),
            }
            for row in result.allocation.rows:
                event = row.allocation.event
                assert (event.a_bps, event.b_bps) == (3333, 6667)
                assert row.allocation.a_minor_units == Fraction(
                    event.minor_units * 3333, 10000
                )
                assert (
                    row.allocation.a_minor_units + row.allocation.b_minor_units
                    == event.minor_units
                )
