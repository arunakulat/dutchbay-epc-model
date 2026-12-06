"""Oracle tests for the fail-closed guards of ``finance.project_shared_accounting`` (#2057)."""

from __future__ import annotations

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

D = date(2027, 3, 1)


def policy(project: str = "A", **kw: object) -> ProjectPolicy:
    base = dict(
        project=project,
        reporting_entity=f"entity-{project}",
        jurisdiction="LK",
        framework="IFRS",
        edition_reference="ed1",
        functional_currency="LKR",
        tax_pack_reference="tax1",
        project_evidence="ev",
    )
    base.update(kw)
    return ProjectPolicy(**base)  # type: ignore[arg-type]


def invoice(**kw: object) -> InvoiceLine:
    base = dict(
        event_id="e1",
        asset_id="asset",
        category="cat",
        day=D,
        currency="USD",
        minor_digits=2,
        acquisition_minor=1000,
        other_levies_minor=100,
        vat_minor=200,
        kind="acquisition",
        source="inv-1",
    )
    base.update(kw)
    return InvoiceLine(**base)  # type: ignore[arg-type]


def alloc(project: str, w: F, **kw: object) -> Allocation:
    base = dict(
        project=project,
        beneficiary_weight=w,
        funding_weight=w,
        accounting_weight=w,
        rights_weight=w,
        treatment="ppe",
        rights_reference="rights",
        classification_reference="cls",
        vat_recovery_fraction=F(1, 2),
        vat_evidence="vat",
    )
    base.update(kw)
    return Allocation(**base)  # type: ignore[arg-type]


def fx(project: str, rate: F = F(300), **kw: object) -> TransactionFX:
    base = dict(
        project=project,
        day=D,
        invoice_currency="USD",
        functional_currency="LKR",
        functional_per_invoice=rate,
        source="fxsrc",
    )
    base.update(kw)
    return TransactionFX(**base)  # type: ignore[arg-type]


POLICIES = [policy("A"), policy("B", reporting_entity="entity-B")]
HALF = F(1, 2)


def two() -> tuple[list[Allocation], list[TransactionFX]]:
    return [alloc("A", HALF), alloc("B", HALF)], [fx("A"), fx("B")]


@pytest.mark.parametrize(
    "kw",
    [
        {"project": " "},
        {"jurisdiction": "lk"},
        {"jurisdiction": "LKA"},
        {"jurisdiction": "L1"},
        {"functional_currency": "lkr"},
        {"functional_currency": "LK"},
    ],
)
def test_policy_rejects_invalid_identity_codes(kw: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        policy(**kw)


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"day": "2027-03-01"}, "calendar date"),
        ({"minor_digits": 5}, "minor-unit scale"),
        ({"minor_digits": True}, "minor-unit scale"),
        ({"vat_minor": -1}, "nonnegative integer"),
        ({"acquisition_minor": 1.5}, "nonnegative integer"),
        ({"kind": "other"}, "unsupported invoice"),
        ({"currency": "usd"}, "currency code"),
        ({"source": ""}, "nonempty"),
    ],
)
def test_invoice_line_validation(kw: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        invoice(**kw)


def test_gross_minor_is_sum() -> None:
    assert invoice().gross_minor == 1300


def test_split_minor_largest_remainder_and_ties() -> None:
    # 10 across thirds: floors 3,3,3 and one unit to the first key on a tie.
    third = F(1, 3)
    assert split_minor(10, {"b": third, "a": third, "c": third}) == {
        "a": 4,
        "b": 3,
        "c": 3,
    }
    assert split_minor(0, {"a": F(1)}) == {"a": 0}


@pytest.mark.parametrize(
    ("total", "weights", "match"),
    [
        (-1, {"a": F(1)}, "nonnegative integer total"),
        (1.0, {"a": F(1)}, "nonnegative integer total"),
        (1, {}, "nonnegative integer total"),
        (1, {"a": F(1, 2)}, "sum exactly to one"),
        (1, {"a": 0.5, "b": 0.5}, "nonnegative rational"),
        (1, {"a": F(-1), "b": F(2)}, "nonnegative rational"),
        (1, {" ": F(1)}, "nonempty"),
    ],
)
def test_split_minor_refuses(
    total: object, weights: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        split_minor(total, weights)  # type: ignore[arg-type]


def test_allocate_invoice_exact_conservation_and_fx() -> None:
    allocs, quotes = two()
    rows = allocate_invoice(invoice(), POLICIES, allocs, quotes)
    assert [r.project for r in rows] == ["A", "B"]
    for r in rows:
        assert r.benefit_gross_native_minor == 650
        assert r.funded_gross_native_minor == 650
        # cost 1100/2 = 550, vat 100 -> book 650, recovery round(100/2)=50.
        assert r.book_gross_native_minor == 650
        assert r.vat_receivable_native_minor == 50
        # net (650-50)=600 minor -> 6.00 USD * 300.
        assert r.accounting_ppe == F(1800)
        assert r.accounting_expense == 0 and r.unresolved_cost == 0
        assert r.vat_receivable == F(50, 100) * 300
        assert r.unsettled_funding_difference == 0
        assert r.rights_weight == HALF


def test_allocate_invoice_expense_treatment() -> None:
    allocs = [
        alloc(
            "A", HALF, treatment="expense", rights_weight=F(0), rights_reference=None
        ),
        alloc(
            "B", HALF, treatment="unresolved", rights_weight=F(0), rights_reference=None
        ),
    ]
    rows = allocate_invoice(
        invoice(kind="routine_service"), POLICIES, allocs, [fx("A"), fx("B")]
    )
    assert rows[0].accounting_expense == F(1800) and rows[0].accounting_ppe == 0
    assert rows[1].unresolved_cost == F(1800) and rows[1].accounting_expense == 0


@pytest.mark.parametrize(
    "mutate", ["dup_policy", "dup_alloc", "dup_fx", "mismatch", "unknown"]
)
def test_allocate_invoice_population_refusals(mutate: str) -> None:
    allocs, quotes = two()
    pols = list(POLICIES)
    if mutate == "dup_policy":
        pols = pols + [policy("A")]
    elif mutate == "dup_alloc":
        allocs = allocs + [alloc("A", F(0))]
    elif mutate == "dup_fx":
        quotes = quotes + [fx("A")]
    elif mutate == "mismatch":
        quotes = quotes[:1]
    else:
        pols = pols[:1]
    with pytest.raises(ValueError, match="unique exact allocation"):
        allocate_invoice(invoice(), pols, allocs, quotes)
    with pytest.raises(ValueError, match="unique exact allocation"):
        allocate_invoice(invoice(), POLICIES, [], [])


@pytest.mark.parametrize(
    ("alloc_kw", "line_kw", "match"),
    [
        ({"vat_recovery_fraction": F(3, 2)}, {}, "invalid VAT recovery"),
        (
            {"rights_weight": F(3, 2), "accounting_weight": F(3, 2)},
            {},
            "invalid VAT recovery",
        ),
        ({"classification_reference": " "}, {}, "nonempty"),
        ({"vat_evidence": ""}, {}, "nonempty"),
        ({}, {"kind": "routine_service"}, "PPE requires"),
        ({"accounting_weight": F(1, 4)}, {}, "PPE requires"),
        ({"rights_reference": None}, {}, "PPE requires"),
        ({"rights_reference": "  "}, {}, "PPE requires"),
        ({"treatment": "expense"}, {"kind": "routine_service"}, "cannot claim"),
        (
            {"treatment": "expense", "rights_weight": F(0)},
            {"kind": "acquisition"},
            "do not infer expense",
        ),
        ({"treatment": "other"}, {}, "unsupported recognition"),
        ({"beneficiary_weight": F(-1, 2)}, {}, "nonnegative rational"),
    ],
)
def test_allocate_invoice_allocation_refusals(
    alloc_kw: dict[str, object], line_kw: dict[str, object], match: str
) -> None:
    allocs = [alloc("A", HALF, **alloc_kw), alloc("B", HALF)]
    if line_kw.get("kind") == "routine_service" and not alloc_kw:
        allocs = [alloc("A", HALF), alloc("B", HALF)]
    with pytest.raises(ValueError, match=match):
        allocate_invoice(invoice(**line_kw), POLICIES, allocs, [fx("A"), fx("B")])


def test_duplicate_asset_rights_refused() -> None:
    allocs = [
        alloc("A", HALF, rights_weight=F(3, 4), accounting_weight=F(3, 4)),
        alloc("B", HALF, rights_weight=F(3, 4), accounting_weight=F(3, 4)),
    ]
    with pytest.raises(ValueError, match="duplicate asset rights"):
        allocate_invoice(invoice(), POLICIES, allocs, [fx("A"), fx("B")])


@pytest.mark.parametrize(
    "quote",
    [
        {"day": date(2027, 3, 2)},
        {"day": "2027-03-01"},
        {"invoice_currency": "EUR"},
        {"functional_currency": "USD"},
        {"functional_per_invoice": 300.0},
        {"functional_per_invoice": F(0)},
        {"invoice_currency": "LKR", "functional_per_invoice": F(2)},
    ],
)
def test_fx_refusals(quote: dict[str, object]) -> None:
    allocs, quotes = two()
    quotes[0] = replace(quotes[0], **quote)
    if quote.get("invoice_currency") == "LKR":
        with pytest.raises(ValueError, match="transaction-date FX"):
            allocate_invoice(invoice(currency="LKR"), POLICIES, allocs, quotes)
    else:
        with pytest.raises(ValueError, match="transaction-date FX"):
            allocate_invoice(invoice(), POLICIES, allocs, quotes)


def test_fx_source_label_and_same_entity_inconsistency() -> None:
    allocs, quotes = two()
    quotes[0] = replace(quotes[0], source=" ")
    with pytest.raises(ValueError, match="nonempty"):
        allocate_invoice(invoice(), POLICIES, allocs, quotes)
    # Two projects of one reporting entity must share the FX rate.
    same = [policy("A"), policy("B")]
    same = [
        replace(same[0], reporting_entity="E"),
        replace(same[1], reporting_entity="E"),
    ]
    allocs, _ = two()
    with pytest.raises(ValueError, match="inconsistent same-invoice FX"):
        allocate_invoice(invoice(), same, allocs, [fx("A", F(300)), fx("B", F(301))])


def test_country_baskets_totals_and_refusals() -> None:
    allocs, quotes = two()
    rows = allocate_invoice(invoice(), POLICIES, allocs, quotes)
    baskets = country_baskets(POLICIES, rows)
    assert set(baskets) == {
        ("LK", "entity-A", "LKR"),
        ("LK", "entity-B", "LKR"),
    }
    assert baskets[("LK", "entity-A", "LKR")]["A"]["accounting_ppe"] == F(1800)
    with pytest.raises(ValueError, match="duplicate project policy"):
        country_baskets(POLICIES + [policy("A")], rows)
    with pytest.raises(ValueError, match="duplicate invoice event/project"):
        country_baskets(POLICIES, list(rows) + [rows[0]])
    with pytest.raises(ValueError, match="project policy/basket mismatch"):
        country_baskets([POLICIES[0]], rows)
    wrong = replace(rows[0], functional_currency="USD")
    with pytest.raises(ValueError, match="project policy/basket mismatch"):
        country_baskets(POLICIES, [wrong])
    conflicting = [
        policy("A"),
        policy("C", framework="GAAP", reporting_entity="entity-A"),
    ]
    with pytest.raises(ValueError, match="inconsistent entity policy"):
        country_baskets(conflicting, [])


def test_allocate_register_duplicates_and_rights_consistency() -> None:
    allocs, quotes = two()
    e1 = (invoice(event_id="e1"), allocs, quotes)
    e2 = (invoice(event_id="e2"), allocs, quotes)
    rows = allocate_register(POLICIES, [e1, e2])
    assert len(rows) == 4
    with pytest.raises(ValueError, match="duplicate invoice event across register"):
        allocate_register(POLICIES, [e1, e1])
    other = [
        alloc("A", F(1, 4), rights_weight=F(1, 4), accounting_weight=F(1, 4)),
        alloc("B", F(3, 4), rights_weight=F(3, 4), accounting_weight=F(3, 4)),
    ]
    with pytest.raises(ValueError, match="inconsistent asset rights"):
        allocate_register(POLICIES, [e1, (invoice(event_id="e3"), other, quotes)])


def component(**kw: object) -> Component:
    base = dict(
        component_id="c1",
        cost=F(1000),
        residual=F(100),
        recognized_on=date(2027, 1, 1),
        available_on=date(2027, 1, 1),
        useful_end=date(2027, 1, 11),
        evidence="ev",
    )
    base.update(kw)
    return Component(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kw",
    [
        {"residual": F(2000)},
        {"useful_end": date(2027, 1, 1)},
        {"recognized_on": date(2027, 2, 1)},
        {"cost": 1000},
        {"component_id": " "},
        {"available_on": "x"},
    ],
)
def test_component_validation(kw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        component(**kw)


def test_component_depreciation_oracle() -> None:
    c = component()
    # 900 depreciable over 10 days; 4 days elapsed = 360.
    assert c.accumulated_depreciation(date(2027, 1, 5)) == F(360)
    assert c.carrying_amount(date(2027, 1, 5)) == F(640)
    assert c.accumulated_depreciation(date(2026, 12, 1)) == 0
    assert c.accumulated_depreciation(date(2030, 1, 1)) == F(900)
    assert c.carrying_amount(date(2026, 12, 1)) == 0
    with pytest.raises(ValueError, match="calendar date"):
        c.accumulated_depreciation("2027-01-05")  # type: ignore[arg-type]


def test_prospective_estimate_change_and_derecognize() -> None:
    c = component()
    new = prospective_estimate_change(
        c, date(2027, 1, 5), F(50), date(2027, 1, 15), "rev"
    )
    assert new.cost == F(640) and new.residual == F(50)
    assert new.recognized_on == new.available_on == date(2027, 1, 5)
    for bad in (date(2026, 12, 31), date(2027, 1, 11)):
        with pytest.raises(ValueError, match="outside depreciating period"):
            prospective_estimate_change(c, bad, F(0), date(2027, 2, 1), "rev")
    out = derecognize(c, date(2027, 1, 5), F(700), evidence="sale")
    assert out == {
        "removed_carrying_amount": F(640),
        "proceeds": F(700),
        "disposal_gain_loss": F(60),
    }
    with pytest.raises(ValueError, match="pre-use disposal"):
        derecognize(c, date(2026, 12, 1), F(0), evidence="e")
    with pytest.raises(ValueError, match="nonnegative"):
        derecognize(c, date(2027, 1, 5), F(-1), evidence="e")


def test_ordinary_deferred_tax_oracle() -> None:
    kw = dict(exception_review="r", recovery_evidence="e")
    dtl = ordinary_deferred_tax(
        F(100), F(40), F(1, 4), asset_recovery_probable=True, **kw
    )
    assert dtl["temporary_difference"] == 60
    assert dtl["deferred_tax_liability"] == 15
    assert dtl["deferred_tax_asset"] == 0
    assert dtl["deferred_tax_cash_effect"] == 0
    dta = ordinary_deferred_tax(
        F(40), F(100), F(1, 4), asset_recovery_probable=True, **kw
    )
    assert (
        dta["deferred_tax_asset"] == 15 and dta["unrecognized_deferred_tax_asset"] == 0
    )
    unrec = ordinary_deferred_tax(
        F(40), F(100), F(1, 4), asset_recovery_probable=False, **kw
    )
    assert unrec["deferred_tax_asset"] == 0
    assert unrec["unrecognized_deferred_tax_asset"] == 15
    with pytest.raises(ValueError, match="enacted reversal rate"):
        ordinary_deferred_tax(F(1), F(1), F(2), asset_recovery_probable=True, **kw)
    with pytest.raises(ValueError, match="enacted reversal rate"):
        ordinary_deferred_tax(F(1), F(1), F(1, 2), asset_recovery_probable=1, **kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="nonempty"):
        ordinary_deferred_tax(
            F(1),
            F(1),
            F(1, 2),
            exception_review=" ",
            recovery_evidence="e",
            asset_recovery_probable=True,
        )


def test_specific_borrowing_cost_oracle_and_refusals() -> None:
    ok = dict(
        qualifying=True,
        expenditures_incurred=True,
        active_preparation=True,
        before_available=True,
        evidence="e",
    )
    out = specific_borrowing_cost(F(100), F(30), **ok)
    assert out["capitalized_borrowing_cost"] == 70
    assert out["noncapitalized_net_cost"] == 0
    # Investment income above cost: nothing capitalised, negative net cost.
    over = specific_borrowing_cost(F(10), F(30), **ok)
    assert over["capitalized_borrowing_cost"] == 0
    assert over["noncapitalized_net_cost"] == -20
    off = specific_borrowing_cost(F(100), F(30), **{**ok, "active_preparation": False})
    assert off["capitalized_borrowing_cost"] == 0
    assert off["noncapitalized_net_cost"] == 70
    with pytest.raises(ValueError, match="explicit capitalization"):
        specific_borrowing_cost(F(1), F(0), **{**ok, "qualifying": 1})  # type: ignore[arg-type]


def test_restoration_impairment_and_pre_use() -> None:
    assert restoration_initial(
        F(121), F(1, 10), 2, obligation_confirmed=True, probable=True, evidence="e"
    ) == F(100)
    for kw in (
        {"obligation_confirmed": False, "probable": True},
        {"obligation_confirmed": True, "probable": False},
    ):
        with pytest.raises(ValueError, match="present obligation"):
            restoration_initial(F(1), F(0), 1, evidence="e", **kw)
    for years in (0, 1.5):
        with pytest.raises(ValueError, match="present obligation"):
            restoration_initial(
                F(1), F(0), years, obligation_confirmed=True, probable=True, evidence="e"  # type: ignore[arg-type]
            )
    assert impairment_loss(F(100), F(60), F(70), cgu_evidence="e") == 30
    assert impairment_loss(F(100), F(120), F(70), cgu_evidence="e") == 0
    with pytest.raises(ValueError, match="nonempty"):
        impairment_loss(F(1), F(1), F(1), cgu_evidence="")
    assert pre_use_sales(F(10), F(4), amended_edition_reference="ed") == {
        "revenue": F(10),
        "associated_cost": F(4),
        "profit_loss": F(6),
        "ppe_offset": F(0),
    }
    with pytest.raises(ValueError, match="nonnegative"):
        pre_use_sales(F(-1), F(0), amended_edition_reference="ed")
