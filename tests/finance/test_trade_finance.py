"""Closed-form and conservation checks for the advisory trade-finance ledger."""

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from finance.trade_finance import (
    EvidenceKind,
    Instrument,
    Terms,
    evaluate,
    evaluate_synthetic_quote,
    load_synthetic_quote,
    sensitivity,
)
from finance.trade_finance_evidence_guard import GATE_ID as TF_GATE_ID
from finance.trade_finance_evidence_guard import (
    REQUIRED_QUOTE_CATEGORIES,
    BankQuotationEvidence,
    TradeFinanceCandidateInput,
    evaluate_trade_finance_evidence_guard,
)
from tests._audit_evidence import use_evidence_repository


def reference() -> Terms:
    """Synthetic $20m transaction; rates are not market quotations."""
    return Terms(
        Instrument.CONFIRMED_LC,
        20_000_000,
        180,
        180,
        365,
        370,
        100,
        20,
        0.5,
        2,
        0.25,
        10_000,
        0,
        300,
        320,
        330,
    )


def test_closed_form_and_conservation() -> None:
    result = evaluate(reference())
    assert result.face_security_usd == 20_000_000
    assert result.peak_restricted_cash_usd == 4_000_000
    assert result.fees_usd == pytest.approx(560_000)
    assert result.incremental_cost_usd == pytest.approx(560_000)
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-20_560_000)
    assert sum(event.cash_lkr for event in result.events) == pytest.approx(
        -560_000 * 300 - 20_000_000 * 320 + 4_000_000 * (330 - 300)
    )
    assert not result.eligibility_verified


@pytest.mark.parametrize(
    "instrument", [i for i in Instrument if i is not Instrument.SUPPLIER_CREDIT]
)
def test_security_does_not_create_funding(instrument: Instrument) -> None:
    result = evaluate(replace(reference(), instrument=instrument))
    assert (
        len([event for event in result.events if event.kind == "supplier_principal"])
        == 1
    )
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-20_560_000)


def test_supplier_credit() -> None:
    result = evaluate(
        replace(
            reference(),
            instrument=Instrument.SUPPLIER_CREDIT,
            shipment_day=0,
            settlement_day=365,
            security_pct=0,
            margin_pct=0,
            confirmation_fee_annual_pct=0,
            issuance_fee_pct=0,
            intermediary_fee_pct=0,
            fixed_fee_usd=0,
            supplier_interest_annual_pct=5,
        )
    )
    assert result.supplier_interest_usd == pytest.approx(1_000_000)
    assert result.face_security_usd == 0
    assert sum(event.cash_usd for event in result.events) == pytest.approx(-21_000_000)


def test_sensitivity_and_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Unverified mock evidence_ref string without bound TradeFinanceEvidenceReceipt fails closed (#2679).
    with pytest.raises(ValueError, match="TradeFinanceEvidenceReceipt"):
        replace(
            reference(),
            eligibility_verified=True,
            evidence_ref="mock-external-assertion-test-only",
            evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
        )

    repo = use_evidence_repository(monkeypatch, tmp_path)
    quotes: list[BankQuotationEvidence] = []
    for cat in REQUIRED_QUOTE_CATEGORIES:
        path, digest = repo.add_record(
            gate=TF_GATE_ID,
            evidence_key=cat,
            claims={
                "category": cat,
                "institution_name": "Bank A",
                "locator": "clause_1",
            },
        )
        quotes.append(
            BankQuotationEvidence(
                category=cat,  # type: ignore[arg-type]
                institution_name="Bank A",
                path=path,
                locator="clause_1",
                sha256=digest,
                authenticated=True,
                owner_approved=True,
            )
        )
    tf_receipt = evaluate_trade_finance_evidence_guard(
        TradeFinanceCandidateInput(
            confirming_bank_name="Bank A",
            lc_tenor_days=180,
            lc_confirmation_fee_bps=200.0,
            procurement_security_pct=20.0,
            synthetic_only=False,
        ),
        tuple(quotes),
    )

    terms = replace(
        reference(),
        eligibility_verified=True,
        evidence_ref=tf_receipt.guard_sha256,
        evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
        verification_receipt=tf_receipt,
    )
    assert evaluate(terms, require_verified=True).eligibility_verified
    grid = sensitivity(terms, [1, 2], [0, 20], [180, 365])
    assert len(grid) == 8
    assert all(not case.eligibility_verified for case in grid)
    assert grid[-1].fees_usd > grid[0].fees_usd
    assert grid[-1].peak_restricted_cash_usd == 4_000_000
    assert grid[-1].events[-1].day == 370
    with pytest.raises(ValueError, match="not verified"):
        evaluate(reference(), require_verified=True)


@pytest.mark.parametrize(
    "change",
    [
        {"principal_usd": float("nan")},
        {"margin_pct": 101},
        {"settlement_day": 181},
        {"expiry_day": 179},
        {"release_day": 364},
        {"fx_issue_lkr_per_usd": 0},
        {"eligibility_verified": True},
        {"supplier_interest_annual_pct": 1},
        {"security_pct": 0},
        {"fixed_fee_usd": -1},
    ],
)
def test_invalid_terms(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        replace(reference(), **change)  # type: ignore[arg-type]


QUOTE_PATH = (
    Path(__file__).resolve().parents[2] / "conf/trade_finance_synthetic_2060.json"
)


def test_owner_authorized_quote() -> None:
    quote = load_synthetic_quote(QUOTE_PATH)
    result = evaluate_synthetic_quote(quote, as_of=date(2026, 12, 2))
    assert result.scenario_eligible
    assert not result.eligibility_verified
    assert result.evidence_kind is EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC
    assert result.evidence_ref == "TF-SYN-2060-001"
    assert result.fees_usd == pytest.approx(560_000)
    assert result.peak_restricted_cash_usd == 4_000_000
    assert sum(e.cash_usd for e in result.events) == pytest.approx(-20_560_000)
    with pytest.raises(ValueError, match="not verified"):
        evaluate(quote.terms, require_verified=True)
    with pytest.raises(ValueError, match="authenticated external"):
        replace(quote.terms, eligibility_verified=True)
    with pytest.raises(ValueError, match="authenticated external"):
        replace(
            quote.terms,
            eligibility_verified=True,
            evidence_kind=EvidenceKind.EXTERNAL_BANK_AUTHENTICATED,
        )
    grid = sensitivity(quote.terms, [1, 2], [0, 20], [180, 365])
    assert all(
        not case.scenario_eligible and not case.eligibility_verified for case in grid
    )


@pytest.mark.parametrize("as_of", [date(2026, 12, 1), date(2027, 1, 2)])
def test_quote_outside_validity(as_of: date) -> None:
    with pytest.raises(ValueError, match="validity"):
        evaluate_synthetic_quote(load_synthetic_quote(QUOTE_PATH), as_of=as_of)


def test_declined_synthetic_eligibility() -> None:
    quote = replace(load_synthetic_quote(QUOTE_PATH), assumed_eligible=False)
    with pytest.raises(ValueError, match="not assumed"):
        evaluate_synthetic_quote(quote, as_of=quote.quote_date)


def test_fixture_cannot_declare_actual_bank_evidence(tmp_path: Path) -> None:
    raw = json.loads(QUOTE_PATH.read_text())
    raw["evidence_kind"] = EvidenceKind.EXTERNAL_BANK_AUTHENTICATED.value
    path = tmp_path / "quote.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="explicitly synthetic"):
        load_synthetic_quote(path)
    raw["evidence_kind"] = EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC.value
    raw["terms"]["eligibility_verified"] = True
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="invalid synthetic quote terms"):
        load_synthetic_quote(path)


@pytest.mark.parametrize(
    "change,message",
    [
        ({"instrument": "confirmed_lc"}, "instrument must be an Instrument"),
        ({"eligibility_verified": 1}, "eligibility_verified must be boolean"),
        ({"principal_usd": True}, "principal_usd must be numeric"),
        ({"shipment_day": 1.5}, "days must be non-negative integers"),
        ({"instrument": Instrument.SUPPLIER_CREDIT}, "unsecured supplier credit"),
        ({"evidence_ref": 1}, "evidence_ref must be a string"),
        ({"evidence_kind": "synthetic"}, "invalid evidence kind"),
        (
            {
                "evidence_kind": EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC,
                "evidence_ref": "not-synthetic",
            },
            "synthetic evidence requires",
        ),
    ],
)
def test_rejects_invalid_typed_terms_2060(
    change: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(reference(), **change)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fees,margins,expiries", [([], [20], [365]), ([2], [], [365]), ([2], [20], [])]
)
def test_sensitivity_rejects_empty_axes_2060(
    fees: list[float], margins: list[float], expiries: list[int]
) -> None:
    with pytest.raises(ValueError, match="sensitivity axes must be non-empty"):
        sensitivity(reference(), fees, margins, expiries)


@pytest.mark.parametrize(
    "change,message",
    [
        ({"quote_id": "not-synthetic"}, "synthetic quote ID"),
        ({"valid_until": date(2026, 1, 1)}, "quote validity precedes issuance"),
        ({"assumed_eligible": 1}, "assumed eligibility must be boolean"),
        ({"authorization_ref": " "}, "owner authorization reference required"),
        ({"terms": reference()}, "synthetic quote provenance mismatch"),
    ],
)
def test_rejects_invalid_synthetic_quote_2060(
    change: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(load_synthetic_quote(QUOTE_PATH), **change)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change,message",
    [
        ({"unexpected": True}, "invalid synthetic quote fields"),
        ({"authorization_ref": ""}, "authorization_ref must be a nonempty string"),
        (
            {"issuing_bank": "Not labelled hypothetical"},
            "synthetic parties must be marked hypothetical",
        ),
    ],
)
def test_rejects_invalid_synthetic_fixture_2060(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    raw = json.loads(QUOTE_PATH.read_text())
    raw.update(change)
    path = tmp_path / "quote.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match=message):
        load_synthetic_quote(path)
