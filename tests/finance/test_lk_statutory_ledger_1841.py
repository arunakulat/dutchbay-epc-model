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


def test_loss_offset_earliest_expiry_partial_eca_and_financial_cost_in_assess():
    """F-2055-03: loss_offset>0, (expiry, origin) ordering, partial ECA, and cost deductions."""
    # Year 2026: ordinary=60M, op_inc=50M, fin_cost=10M -> pre=-20M; ECA=300M ->
    #   ordinary_loss=20M (exp 2032), enhanced_loss=300M (exp 2036).
    # Year 2027: partial ECA absorption: op_inc=220M, ord=120M -> pre=100M, ECA=300M ->
    #   taxable=0, ordinary_loss=0, enhanced_loss=200M (exp 2037).
    # Year 2028: op_inc=300M, fin_cost=30M (deductible=30M), ord=120M -> pre=150M, ECA=0 ->
    #   taxable before offset=150M; consumes 20M from (2026, exp 2032) then 130M from (2026, exp 2036).
    big26 = TaxAsset("big26", 1, F(300_000_000), 2026, "class 1", "placed 2026")
    big27 = TaxAsset("big27", 1, F(300_000_000), 2027, "class 1", "placed 2027")
    years = [
        TaxYear(
            FinancialCostYear(2026, F(10_000_000), F(100), F(100), "c26"),
            F(50_000_000),
            "inc26",
        ),
        TaxYear(
            FinancialCostYear(2027, F(0), F(100), F(100), "c27"),
            F(220_000_000),
            "inc27",
        ),
        TaxYear(
            FinancialCostYear(2028, F(30_000_000), F(100), F(100), "c28"),
            F(300_000_000),
            "inc28",
        ),
    ]
    c26 = EnhancedClaim(
        2026,
        ("big26",),
        F(1_000_000),
        F(300_000_000),
        False,
        "elig",
        "comp",
        F(300),
        "fx",
        "loss",
    )
    c27 = EnhancedClaim(
        2027,
        ("big27",),
        F(1_000_000),
        F(300_000_000),
        False,
        "elig",
        "comp",
        F(300),
        "fx",
        "loss",
    )
    rows = assess(scope(), years, [big26, big27], [c26, c27])
    assert rows[0].financial_cost.total_deduction == F(10_000_000)
    assert rows[0].closing_losses == (
        (2026, 2032, F(20_000_000)),
        (2026, 2036, F(300_000_000)),
    )
    # 2027 partial ECA absorption: pre=100M < enhanced=300M -> taxable=0, +200M ECA loss (exp 2037)
    assert rows[1].taxable_income == 0
    assert rows[1].loss_offset == 0
    assert rows[1].closing_losses == (
        (2026, 2032, F(20_000_000)),
        (2026, 2036, F(300_000_000)),
        (2027, 2037, F(200_000_000)),
    )
    # 2028: earliest expiry (2032) exhausted first (20M), then 130M from (2026, 2036)
    assert rows[2].financial_cost.total_deduction == F(30_000_000)
    assert rows[2].loss_offset == F(150_000_000)
    assert rows[2].taxable_income == 0
    assert rows[2].current_tax == 0
    assert rows[2].closing_losses == (
        (2026, 2036, F(170_000_000)),
        (2027, 2037, F(200_000_000)),
    )
    # Multi-input conservation invariant across all years
    prev_total = F(0)
    for r in rows:
        closing_total = sum((v for _, _, v in r.closing_losses), F(0))
        assert prev_total >= r.loss_expired + r.loss_offset
        assert closing_total >= prev_total - r.loss_expired - r.loss_offset
        prev_total = closing_total


def test_enhanced_claim_1bn_cap_import_guards_and_cli_main(tmp_path, monkeypatch):
    """F-2055-03: $1bn ECA cap, ImportInvoice validation guards, and main() CLI."""
    import json
    import sys
    from dataclasses import asdict
    from datetime import date

    from scripts.run_lk_statutory_ledger import main

    # EnhancedClaim > $1bn refused; <= $1bn admitted
    with pytest.raises(ValueError, match="25-year ECA loss"):
        EnhancedClaim(
            2026,
            ("a1",),
            F(1_000_000_001),
            F(300_000_000_300),
            False,
            "elig",
            "comp",
            F(300),
            "fx",
            "loss",
        )
    ok_claim = EnhancedClaim(
        2026,
        ("a1",),
        F(1_000_000_000),
        F(300_000_000_000),
        False,
        "elig",
        "comp",
        F(300),
        "fx",
        "loss",
    )
    assert ok_claim.rate() == F(3, 2)

    # ImportInvoice guards: pre-2024 date and >1 tax/recovery fraction refused
    base_inv = invoice()
    with pytest.raises(ValueError, match="admitted valuation formula"):
        replace(base_inv, day=date(2023, 12, 31))
    with pytest.raises(ValueError, match="invalid tax or recovery fraction"):
        replace(base_inv, vat_rate=F(11, 10))
    with pytest.raises(ValueError, match="nonnegative"):
        replace(base_inv, cif_lkr=F(-1))

    # main() CLI execution + exclusive-create refusal
    req_path = tmp_path / "req.json"
    out_path = tmp_path / "receipt.json"
    req_path.write_text(
        json.dumps(
            {
                "scope": asdict(scope()),
                "years": [asdict(income(2026, 1000))],
                "assets": [asdict(asset())],
                "claims": [],
                "invoices": [asdict(base_inv)],
            },
            default=str,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys, "argv", ["run_lk_statutory_ledger.py", str(req_path), str(out_path)]
    )
    main()
    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt["schema"] == "lk-statutory-ledger-v1"
    with pytest.raises(FileExistsError):
        main()
