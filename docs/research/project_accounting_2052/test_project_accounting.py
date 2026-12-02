from dataclasses import replace
from datetime import date
from fractions import Fraction as F

import pytest

from finance.project_shared_accounting import (
    Allocation,
    Component,
    InvoiceLine,
    ProjectPolicy,
    TransactionFX,
    allocate_invoice,
    allocate_register,
    country_baskets,
    derecognize,
    impairment_loss,
    ordinary_deferred_tax,
    pre_use_sales,
    prospective_estimate_change,
    restoration_initial,
    specific_borrowing_cost,
    split_minor,
)


def policies():
    return tuple(
        ProjectPolicy(
            p,
            e,
            "LK",
            "full SLFRS research",
            "synthetic edition reference",
            "LKR",
            "LK research only",
            "synthetic project evidence",
        )
        for p, e in (("wind", "E1"), ("solar", "E1"), ("bess", "E2"))
    )


def fixture():
    day = date(2027, 1, 1)
    line = InvoiceLine(
        "substation-invoice-1",
        "shared-substation",
        "substation",
        day,
        "USD",
        2,
        10000,
        1000,
        1800,
        "acquisition",
        "synthetic invoice",
    )
    ps = policies()
    weights = (
        (F(4, 10), F(7, 10), F(5, 10)),
        (F(3, 10), F(2, 10), F(3, 10)),
        (F(3, 10), F(1, 10), F(2, 10)),
    )
    shares = tuple(
        Allocation(
            p.project,
            b,
            f,
            r,
            r,
            "ppe",
            "declared synthetic rights",
            "direct acquisition",
            F(1, 2),
            "synthetic tax recovery",
        )
        for p, (b, f, r) in zip(ps, weights, strict=True)
    )
    fx = tuple(
        TransactionFX(p.project, day, "USD", "LKR", F(300), "synthetic dated FX")
        for p in ps
    )
    return line, ps, shares, fx


def test_three_project_shared_substation_independent_dimensions():
    line, ps, shares, fx = fixture()
    rows = allocate_invoice(line, ps, shares, fx)
    by = {r.project: r for r in rows}
    assert sum(r.funded_gross_native_minor for r in rows) == 12800
    assert sum(r.book_gross_native_minor for r in rows) == 12800
    assert sum(r.benefit_gross_native_minor for r in rows) == 12800
    assert sum(r.vat_receivable_native_minor for r in rows) == 900
    assert by["wind"].accounting_ppe == 17850
    assert by["wind"].funding_cash == 26880
    assert by["wind"].beneficiary_cost == 15360
    assert by["wind"].unsettled_funding_difference == -7680
    assert sum(r.accounting_ppe for r in rows) == 35700
    assert sum(r.vat_receivable for r in rows) == 2700
    assert sum(r.unsettled_funding_difference for r in rows) == 0
    baskets = country_baskets(ps, rows)
    assert set(baskets) == {("LK", "E1", "LKR"), ("LK", "E2", "LKR")}
    assert set(baskets["LK", "E1", "LKR"]) == {"wind", "solar"}
    assert baskets["LK", "E2", "LKR"]["bess"]["accounting_ppe"] == 7140


def test_grid_connection_and_om_not_inferred_as_ppe():
    line, ps, shares, fx = fixture()
    unresolved = tuple(
        replace(s, treatment="unresolved", rights_weight=F(0), rights_reference=None)
        for s in shares
    )
    r = allocate_invoice(
        replace(line, category="utility-owned grid connection"), ps, unresolved, fx
    )
    assert all(
        x.accounting_ppe == 0 and x.accounting_expense == 0 and x.unresolved_cost > 0
        for x in r
    )
    exp = tuple(replace(s, treatment="expense") for s in unresolved)
    with pytest.raises(ValueError, match="unresolved"):
        allocate_invoice(line, ps, exp, fx)
    r = allocate_invoice(
        replace(line, kind="routine_service", category="shared O&M"), ps, exp, fx
    )
    assert sum(x.accounting_expense for x in r) == 35700
    with pytest.raises(ValueError, match="PPE requires"):
        allocate_invoice(replace(line, kind="general_admin"), ps, shares, fx)
    with pytest.raises(ValueError, match="PPE requires"):
        allocate_invoice(
            line, ps, (replace(shares[0], rights_reference=None), *shares[1:]), fx
        )


def test_rounding_duplicates_and_dated_fx():
    line, ps, shares, fx = fixture()
    assert split_minor(2, {"c": F(1, 3), "b": F(1, 3), "a": F(1, 3)}) == {
        "c": 0,
        "b": 1,
        "a": 1,
    }
    with pytest.raises(ValueError, match="sum"):
        split_minor(10, {"a": F(1, 2)})
    with pytest.raises(ValueError, match="transaction-date"):
        allocate_invoice(
            line, ps, shares, (replace(fx[0], day=date(2026, 12, 31)), *fx[1:])
        )
    with pytest.raises(ValueError, match="duplicate invoice"):
        allocate_register(
            ps, [(line, shares, fx), (replace(line, day=date(2028, 1, 1)), shares, fx)]
        )
    with pytest.raises(ValueError, match="inconsistent entity policy"):
        country_baskets((ps[0], replace(ps[1], functional_currency="USD"), ps[2]), [])
    with pytest.raises(ValueError, match="PPE requires"):
        allocate_invoice(
            line, ps, (replace(shares[0], rights_weight=F(7, 10)), *shares[1:]), fx
        )


def test_book_tax_and_prospective_estimate_and_derecognition():
    c = Component(
        "equipment",
        F(10000000),
        F(0),
        date(2026, 7, 1),
        date(2027, 1, 1),
        date(2037, 1, 1),
        "synthetic life",
    )
    assert c.accumulated_depreciation(date(2026, 12, 31)) == 0
    mid = date(2032, 1, 1)
    carrying = F(10000000) * (
        1 - F((mid - c.available_on).days, (c.useful_end - c.available_on).days)
    )
    assert c.carrying_amount(mid) == carrying
    t = ordinary_deferred_tax(
        carrying,
        F(0),
        F(3, 10),
        exception_review="ordinary case reviewed",
        asset_recovery_probable=True,
        recovery_evidence="synthetic",
    )
    assert (
        t["deferred_tax_liability"] == carrying * F(3, 10)
        and t["deferred_tax_cash_effect"] == 0
    )
    d = ordinary_deferred_tax(
        F(10),
        F(20),
        F(3, 10),
        exception_review="ordinary",
        asset_recovery_probable=False,
        recovery_evidence="not probable",
    )
    assert d["deferred_tax_asset"] == 0 and d["unrecognized_deferred_tax_asset"] == 3
    new = prospective_estimate_change(
        c, mid, F(100000), date(2040, 1, 1), "synthetic updated estimate"
    )
    assert new.cost == carrying and new.carrying_amount(date(2040, 1, 1)) == 100000
    assert (
        derecognize(c, mid, F(0), evidence="replacement")["disposal_gain_loss"]
        == -carrying
    )


def test_idc_provisions_impairment_and_pre_use_no_offset():
    flags = dict(
        qualifying=True,
        expenditures_incurred=True,
        active_preparation=True,
        before_available=True,
        evidence="synthetic",
    )
    assert (
        specific_borrowing_cost(F(100), F(10), **flags)["capitalized_borrowing_cost"]
        == 90
    )
    assert (
        specific_borrowing_cost(
            F(100), F(10), **{**flags, "active_preparation": False}
        )["capitalized_borrowing_cost"]
        == 0
    )
    assert (
        specific_borrowing_cost(F(100), F(10), **{**flags, "before_available": False})[
            "noncapitalized_net_cost"
        ]
        == 90
    )
    assert (
        restoration_initial(
            F(121),
            F(1, 10),
            2,
            obligation_confirmed=True,
            probable=True,
            evidence="synthetic",
        )
        == 100
    )
    with pytest.raises(ValueError):
        restoration_initial(
            F(121),
            F(1, 10),
            2,
            obligation_confirmed=False,
            probable=True,
            evidence="unconfirmed",
        )
    assert impairment_loss(F(100), F(75), F(80), cgu_evidence="synthetic") == 20
    assert pre_use_sales(
        F(30), F(12), amended_edition_reference="synthetic amended edition"
    ) == {
        "revenue": F(30),
        "associated_cost": F(12),
        "profit_loss": F(18),
        "ppe_offset": F(0),
    }


def test_many_infrastructure_types_and_currency_baskets():
    line, ps, shares, fx = fixture()
    # Same projects may share multiple independent infrastructure components.
    entries = [
        (
            replace(
                line, event_id=f"invoice-{i}", asset_id=f"asset-{i}", category=category
            ),
            shares,
            fx,
        )
        for i, category in enumerate(
            (
                "substation",
                "transmission",
                "grid protection",
                "road",
                "jetty",
                "SCADA",
                "BESS",
                "metering",
            )
        )
    ]
    rows = allocate_register(ps, entries)
    assert len(rows) == 24
    assert sum(r.accounting_ppe for r in rows) == 8 * 35700
    assert len({r.event_id for r in rows}) == 8
    # Country basket must not aggregate functional currencies indiscriminately.
    ps2 = (*ps[:2], replace(ps[2], functional_currency="USD"))
    fx2 = (
        *fx[:2],
        replace(fx[2], functional_currency="USD", functional_per_invoice=F(1)),
    )
    r = allocate_invoice(line, ps2, shares, fx2)
    b = country_baskets(ps2, r)
    assert b["LK", "E2", "USD"]["bess"]["accounting_ppe"] == F(238, 10)
    assert ("LK", "E2", "LKR") not in b
    assert all(
        row.invoice_source == "synthetic invoice" and row.transaction_day == line.day
        for row in r
    )


def test_component_cip_and_residual():
    c = Component(
        "substation",
        F(1000),
        F(100),
        date(2026, 1, 1),
        date(2027, 1, 1),
        date(2028, 1, 1),
        "synthetic",
    )
    assert c.carrying_amount(date(2025, 12, 31)) == 0
    assert c.carrying_amount(date(2026, 6, 1)) == 1000
    assert c.accumulated_depreciation(date(2027, 1, 1)) == 0
    assert c.carrying_amount(date(2028, 1, 1)) == 100
    with pytest.raises(ValueError):
        replace(c, recognized_on=date(2027, 2, 1))
