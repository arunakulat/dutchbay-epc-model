"""Independent synthetic fixture oracles for the separate transmission project."""

import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
)
from analytics.contracts.ann_c_transmission_preview import (
    AssetProject,
    ReceiptDeclaration,
    preview_transmission,
)
from tests.contracts.test_ann_c_cost_2226 import line as fixture_line

D = Decimal
DAY = date(2030, 1, 1)
PAY = date(2032, 1, 1)
TX = "fixture-project-T"
ASSET = "fixture-corridor"
OTHER = "fixture-project-G"
PARTITION = (AssetProject(ASSET, TX), AssetProject("fixture-asset", OTHER))
DECL = ReceiptDeclaration(
    "receipt", "fixture-agreement", "external-payer", TX, DAY, PAY
)
INV_RAW = b"synthetic invoice for independent project only"
INV_SHA = hashlib.sha256(INV_RAW).hexdigest()
RECEIPT_RAW = json.dumps(
    {
        "kind": "synthetic_transmission_receipt.v1",
        "line_id": "receipt",
        "asset_id": ASSET,
        "component_id": "recovery",
        "event_id": "payment",
        "event_date": "2032-01-01",
        "currency": "USD",
        "amount_native": "600",
        "price_vintage_date": "2030-01-01",
        "price_basis_id": "fixture-basis",
        "adjustment_basis_id": "none-declared",
        "agreement_id": "fixture-agreement",
        "payer_id": "external-payer",
        "recipient_project_id": TX,
        "sending_interface": "sending",
        "receiving_interface": "receiving",
        "in_service_date": "2030-01-01",
        "payment_trigger_date": "2032-01-01",
    },
    sort_keys=True,
    separators=(",", ":"),
).encode()
RECEIPT_SHA = hashlib.sha256(RECEIPT_RAW).hexdigest()


def investment():
    return replace(
        fixture_line(),
        line_id="investment",
        package=12,
        ledger=Ledger.TRANSMISSION_CAPEX,
        physical_asset_id=ASSET,
        component_id="corridor",
        event_id="invoice",
        coverage_ids=("dedicated-corridor",),
        quantity=D("120"),
        quantity_unit=QuantityUnit.KM,
        native_rate=D("8"),
        rate_unit=QuantityUnit.KM,
        amount_native=D("960"),
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, INV_SHA, DAY, "invoice-row"),
        native_wbs=None,
    )


def receipt():
    return replace(
        investment(),
        line_id="receipt",
        ledger=Ledger.ANNUITY_RECEIPT,
        component_id="recovery",
        event_id="payment",
        coverage_ids=("recovery-event",),
        event_year=2032,
        event_date=PAY,
        quantity=D("1"),
        quantity_unit=QuantityUnit.ITEM,
        native_rate=D("600"),
        rate_unit=QuantityUnit.ITEM,
        amount_native=D("600"),
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, RECEIPT_SHA, DAY, "receipt-row"),
    )


def inputs(lines=None):
    if lines is None:
        lines = (investment(), receipt(), fixture_line())
    coverage = tuple(
        CoverageKey(row.physical_asset_id, row.event_year, key)
        for row in lines
        for key in row.coverage_ids
    )
    raw = {INV_SHA: INV_RAW, RECEIPT_SHA: RECEIPT_RAW}
    from tests.contracts.test_ann_c_cost_2226 import RAW, SHA

    raw[SHA] = RAW
    ids = {row.evidence.source_sha256 for row in lines}
    return dict(
        register=AnnCCostRegister(SCHEMA_VERSION, coverage, lines),
        source_bytes={key: val for key, val in raw.items() if key in ids},
        approvals={
            row.line_id: SyntheticApproval(
                "fixture", line_sha256(row), row.evidence.source_sha256
            )
            for row in lines
            if row.status is CostStatus.SYNTHETIC
        },
        project_id=TX,
        sending_interface="sending",
        receiving_interface="receiving",
        asset_partition=PARTITION,
        expected_investment_ids=("investment",),
        expected_receipt_ids=("receipt",),
        receipt_declarations=(DECL,),
        mode="synthetic_only",
    )


def run(lines=None, **overrides):
    kwargs = inputs(lines)
    kwargs.update(overrides)
    return preview_transmission(**kwargs)


def test_exact_separate_native_totals_and_no_generation_booking():
    out = run()
    assert out.project_id == TX
    assert out.investment_by_currency == (("USD", Fraction(10 * 2 * 3 * 2 * 8)),)
    assert out.receipt_by_currency == (("USD", Fraction(600)),)
    assert out.investments[0].line_sha256 == line_sha256(investment())
    assert out.receipts[0].receipt == DECL
    assert out.excluded_line_ids == ("fixture-line",)
    assert out.finance_eligible is False
    with localcontext() as ctx:
        ctx.prec = 1
        assert run() == out


def test_multicurrency_investment_kept_separate():
    other = replace(
        investment(),
        line_id="investment-lkr",
        component_id="bay",
        event_id="bay",
        coverage_ids=("bay",),
        currency="LKR",
        evidence=replace(investment().evidence, locator="bay-row"),
    )
    out = run(
        (investment(), other, receipt(), fixture_line()),
        expected_investment_ids=("investment", "investment-lkr"),
    )
    assert out.investment_by_currency == (
        ("LKR", Fraction(960)),
        ("USD", Fraction(960)),
    )
    assert out.receipt_by_currency == (("USD", Fraction(600)),)


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "actual"},
        {"project_id": ASSET},
        {"sending_interface": "receiving"},
        {"asset_partition": ()},
        {"asset_partition": PARTITION + (AssetProject(ASSET, OTHER),)},
        {"asset_partition": (AssetProject(ASSET, TX),)},
        {
            "asset_partition": (
                AssetProject(ASSET, OTHER),
                AssetProject("fixture-asset", TX),
            )
        },
        {"expected_investment_ids": ()},
        {"expected_receipt_ids": ("investment",)},
        {"expected_receipt_ids": ("receipt", "receipt")},
        {"receipt_declarations": ()},
        {"receipt_declarations": (DECL, DECL)},
        {"receipt_declarations": (replace(DECL, payer_id=OTHER),)},
        {"receipt_declarations": (replace(DECL, recipient_project_id=OTHER),)},
        {"receipt_declarations": (replace(DECL, agreement_id="unbound"),)},
        {"receipt_declarations": (replace(DECL, in_service_date=date(2033, 1, 1)),)},
        {
            "receipt_declarations": (
                replace(DECL, payment_trigger_date=date(2033, 1, 1)),
            )
        },
        {"receiving_interface": "other-interface"},
        {"approvals": {}},
    ],
)
def test_fail_closed_scope_and_terms(changes):
    with pytest.raises(ValueError):
        run(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"currency": "LKR"},
        {"native_rate": D("601"), "amount_native": D("601")},
        {"event_date": date(2032, 2, 1)},
        {"price_basis_id": "other"},
        {"ledger": Ledger.FINANCING},
        {"status": CostStatus.HELD, "amount_native": None},
    ],
)
def test_receipt_metadata_cannot_drift_from_exact_source(changes):
    with pytest.raises(ValueError):
        run((investment(), replace(receipt(), **changes), fixture_line()))


def test_held_investment_and_missing_receipt_refuse():
    with pytest.raises(ValueError, match="held or incompatible"):
        run(
            (
                replace(investment(), status=CostStatus.HELD, amount_native=None),
                receipt(),
                fixture_line(),
            )
        )
    with pytest.raises(ValueError, match="coverage incomplete"):
        run((investment(), fixture_line()))


def test_cross_project_coverage_overlap_and_duplicate_invoice_refuse():
    other = replace(fixture_line(), coverage_ids=("dedicated-corridor",))
    with pytest.raises(ValueError, match="overlaps another project"):
        run((investment(), receipt(), other))
    duplicate = replace(
        investment(),
        line_id="duplicate",
        component_id="bay",
        event_id="bay",
        coverage_ids=("bay",),
    )
    with pytest.raises(ValueError, match="duplicate transmission source row"):
        run(
            (investment(), duplicate, receipt(), fixture_line()),
            expected_investment_ids=("investment", "duplicate"),
        )


def test_tampered_raw_receipt_refuses():
    kwargs = inputs()
    kwargs["source_bytes"][RECEIPT_SHA] = RECEIPT_RAW + b" "
    with pytest.raises(ValueError, match="source bytes/hash mismatch"):
        preview_transmission(**kwargs)


def test_same_investment_coverage_cannot_be_booked_to_two_transmission_assets():
    duplicate = replace(
        investment(),
        line_id="second-asset-invoice",
        physical_asset_id="other-tx-asset",
        evidence=replace(investment().evidence, locator="other-invoice-row"),
    )
    with pytest.raises(ValueError, match="coverage across assets"):
        run(
            (investment(), duplicate, receipt(), fixture_line()),
            expected_investment_ids=("investment", "second-asset-invoice"),
            asset_partition=PARTITION + (AssetProject("other-tx-asset", TX),),
        )
