from dataclasses import replace
from datetime import date
from fractions import Fraction as F

import pytest

from finance.lk_statutory_ledger import (
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ProjectTaxScope,
    TaxAsset,
    TaxYear,
    assess,
    financial_cost_ledger,
    import_ledger,
)


def scope():
    return ProjectTaxScope(
        "wind",
        "SPV-A",
        "LK",
        "LK 1.1 research",
        "synthetic applicability",
        "complete synthetic opening zero",
        True,
    )


def cost(year, amount=0, instruments=0, capital=0):
    return FinancialCostYear(
        year,
        F(amount),
        F(instruments),
        F(capital),
        "synthetic instruments and reserves",
    )


def asset(key="plant", cls=3, amount=1000, year=2026):
    return TaxAsset(
        key,
        cls,
        F(amount),
        year,
        "synthetic statutory class",
        "declared owned and used through population",
    )


def income(year, amount):
    return TaxYear(cost(year), F(amount), "synthetic single taxable business")


def test_cost_cap_carry_forward_and_zero_cost_proviso():
    rows = financial_cost_ledger(
        [cost(2026, 100, 800, 100), cost(2027, 20, 100, 100), cost(2028)]
    )
    assert (
        rows[0].current_limit,
        rows[0].current_deduction,
        rows[0].current_denial,
    ) == (50, 50, 50)
    assert rows[1].current_limit == 80 and rows[1].prior_deduction == 50
    assert rows[2].current_limit == 80 and rows[2].closing_vintages == ()
    rows = financial_cost_ledger([cost(2026, 100, 800, 100), cost(2027), cost(2028)])
    assert rows[1].current_deduction == 0 and rows[1].prior_deduction == 50
    assert rows[2].current_limit == 50
    with pytest.raises(ValueError, match="consecutive"):
        financial_cost_ledger([cost(2026), cost(2028)])


def test_disallowed_cost_expires_after_six_succeeding_years():
    rows = financial_cost_ledger(
        [
            cost(2026, 100, 100, 0),
            *(cost(y, 1, 100, 0) for y in range(2027, 2033)),
            cost(2033, 10, 100, 100),
        ]
    )
    assert rows[-2].closing_vintages[0] == (2026, F(100))
    assert rows[-1].expired == 100
    assert rows[-1].prior_deduction == 6
    assert rows[-1].closing_vintages == ()


def test_ordinary_asset_classes_and_staggered_in_service():
    plant = asset()
    civil = asset("foundation", 4, 2000, 2027)
    rows = assess(scope(), [income(y, 1000) for y in range(2026, 2047)], [plant, civil])
    assert (
        rows[0].ordinary_allowance == 200
        and rows[0].ordinary_tax_basis_remaining == 800
    )
    assert rows[1].ordinary_allowance == 300 and rows[1].current_tax == 210
    assert sum(r.ordinary_allowance for r in rows) == 3000
    assert rows[5].ordinary_allowance == 100
    assert rows[-1].ordinary_tax_basis_remaining == 0
    with pytest.raises(ValueError, match="unique asset"):
        assess(scope(), [income(2026, 1000)], [plant, plant])


def test_eca_and_ordinary_loss_pools_separate():
    a = asset(amount=900000000)
    c = EnhancedClaim(
        2026,
        ("plant",),
        F(3000000),
        F(900000000),
        True,
        "synthetic new undertaking",
        "same-year completion",
        F(300),
        "synthetic conversion only",
        "synthetic incremental attribution policy",
    )
    r = assess(
        scope(),
        [
            income(2026, 90000000),
            *(income(y, 0) for y in range(2027, 2037)),
            income(2037, 1800000000),
        ],
        [a],
        [c],
    )
    assert r[0].ordinary_allowance == 180000000 and r[0].enhanced_allowance == 900000000
    assert r[0].closing_losses == (
        (2026, 2032, F(90000000)),
        (2026, 2036, F(900000000)),
    )
    assert r[7].loss_expired == 90000000
    assert r[-1].loss_expired == 1080000000 and r[-1].current_tax == 540000000
    assert sum(x.ordinary_allowance for x in r) == 900000000
    assert sum(x.enhanced_allowance for x in r) == 900000000
    assert (
        replace(
            c, investment_usd=F(3000001), eligible_expenditure_lkr=F(3000001 * 300)
        ).rate()
        == 2
    )
    assert (
        replace(
            c,
            investment_usd=F(100000000),
            eligible_expenditure_lkr=F(100000000 * 300),
            northern=False,
        ).rate()
        == 1
    )
    assert replace(
        c,
        investment_usd=F(100000001),
        eligible_expenditure_lkr=F(100000001 * 300),
        northern=False,
    ).rate() == F(3, 2)
    with pytest.raises(ValueError, match="band"):
        replace(
            c, investment_usd=F(250000), eligible_expenditure_lkr=F(250000 * 300)
        ).rate()
    with pytest.raises(ValueError, match="band"):
        replace(c, year=2025).rate()
    with pytest.raises(ValueError, match="reconcile"):
        assess(
            scope(),
            [income(2026, 90000000)],
            [a],
            [
                replace(
                    c, eligible_expenditure_lkr=F(899999700), investment_usd=F(2999999)
                )
            ],
        )
    with pytest.raises(ValueError, match="stacked"):
        assess(scope(), [income(2026, 90000000)], [a], [c, c])


def invoice():
    return ImportInvoice(
        "battery-1",
        "wind",
        date(2026, 12, 2),
        "85076090",
        "declared country",
        F(1000),
        F(100),
        F(40),
        F(50),
        F(0),
        F(0),
        F(18, 100),
        F(25, 1000),
        F(1, 2),
        "synthetic HS tariff payable lines",
        "synthetic partial recovery",
        True,
    )


def test_invoice_levies_recoverable_vat_and_identity():
    i = invoice()
    row = import_ledger(scope(), [i])[0]
    assert row.tax_value_lkr == 1290
    assert row.vat_lkr == F(1161, 5) and row.sscl_lkr == F(129, 4)
    assert row.recoverable_vat_lkr == F(1161, 10)
    assert row.gross_cash_lkr - row.recoverable_vat_lkr == row.net_acquisition_cost_lkr
    with pytest.raises(ValueError, match="duplicate"):
        import_ledger(scope(), [i, i])
    with pytest.raises(ValueError, match="project mismatch"):
        import_ledger(scope(), [replace(i, project_id="other")])
    with pytest.raises(ValueError, match="HS code"):
        replace(i, hs_code="battery")
    with pytest.raises(ValueError, match="unsuspended"):
        replace(i, ordinary_valuation_no_suspension=False)
    with pytest.raises(ValueError, match="explicitly declared"):
        replace(scope(), ordinary_single_business_no_relief=False)


def test_internal_json_runner_receipt_and_exact_schema():
    import hashlib
    import json
    from dataclasses import asdict

    from scripts.run_lk_statutory_ledger import run_request

    request = {
        "scope": asdict(scope()),
        "years": [asdict(income(2026, 1000))],
        "assets": [asdict(asset())],
        "claims": [],
        "invoices": [asdict(invoice())],
    }
    raw = json.dumps(request, default=str).encode()
    r = run_request(raw)
    assert r["assessment_rows"][0]["current_tax"] == "240"
    assert r["source_request_sha256"] == hashlib.sha256(raw).hexdigest()
    digest = r.pop("receipt_sha256")
    assert (
        digest
        == hashlib.sha256(
            json.dumps(r, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    request["assets"][0]["cost_lkr"] = 1000.0
    with pytest.raises(ValueError, match="rational"):
        run_request(json.dumps(request, default=str).encode())
    with pytest.raises(ValueError, match="duplicate"):
        run_request(b'{"scope":{},"scope":{}}')
