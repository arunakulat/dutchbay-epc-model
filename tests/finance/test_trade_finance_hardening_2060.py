"""Positive and hostile negative controls for trade-finance quote custody and bounds (#2060)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from finance.trade_finance import (
    MAX_SYNTHETIC_QUOTE_BYTES,
    EvidenceKind,
    Instrument,
    SyntheticQuote,
    evaluate_synthetic_quote,
    load_synthetic_quote,
)


def _valid_quote_payload() -> dict[str, Any]:
    return {
        "quote_id": "TF-SYN-2060-001",
        "quote_date": "2026-12-01",
        "valid_until": "2026-12-31",
        "assumed_eligible": True,
        "authorization_ref": "OWNER-AUTH-2060",
        "evidence_kind": EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC.value,
        "issuing_bank": "HYPOTHETICAL: Local Issuing Bank",
        "confirming_bank": "HYPOTHETICAL: Global Confirming Bank",
        "beneficiary": "HYPOTHETICAL: Turbine OEM",
        "terms": {
            "instrument": Instrument.CONFIRMED_LC.value,
            "principal_usd": 10_000_000.0,
            "shipment_day": 180,
            "settlement_day": 180,
            "expiry_day": 210,
            "release_day": 225,
            "security_pct": 100.0,
            "margin_pct": 15.0,
            "issuance_fee_pct": 0.5,
            "confirmation_fee_annual_pct": 2.0,
            "intermediary_fee_pct": 0.0,
            "fixed_fee_usd": 5_000.0,
            "supplier_interest_annual_pct": 0.0,
            "fx_issue_lkr_per_usd": 300.0,
            "fx_settle_lkr_per_usd": 305.0,
            "fx_release_lkr_per_usd": 310.0,
        },
    }


def test_load_and_evaluate_valid_synthetic_quote(tmp_path: Path) -> None:
    quote_path = tmp_path / "quote.json"
    quote_path.write_text(json.dumps(_valid_quote_payload()), encoding="utf-8")
    quote = load_synthetic_quote(quote_path)
    screen = evaluate_synthetic_quote(quote, as_of=date(2026, 12, 15))
    assert screen.scenario_eligible is True
    assert screen.eligibility_verified is False
    assert screen.evidence_kind is EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC


def test_rejects_datetime_subclass_on_quote_dates_and_as_of(tmp_path: Path) -> None:
    quote_path = tmp_path / "quote.json"
    quote_path.write_text(json.dumps(_valid_quote_payload()), encoding="utf-8")
    quote = load_synthetic_quote(quote_path)

    with pytest.raises(ValueError, match="strict date"):
        evaluate_synthetic_quote(quote, as_of=datetime(2026, 12, 15, 12, 0))

    with pytest.raises(ValueError, match="strict date"):
        SyntheticQuote(
            quote_id="TF-SYN-2060-001",
            quote_date=datetime(2026, 12, 1, 0, 0),
            valid_until=date(2026, 12, 31),
            assumed_eligible=True,
            authorization_ref="OWNER-AUTH-2060",
            terms=quote.terms,
        )


def test_rejects_duplicate_json_keys_and_nonfinite_constants(tmp_path: Path) -> None:
    raw_text = json.dumps(_valid_quote_payload())
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(raw_text[:-1] + ',"assumed_eligible":false}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_synthetic_quote(dup_path)

    nan_path = tmp_path / "nan.json"
    nan_path.write_text(raw_text.replace("5000.0", "NaN"), encoding="utf-8")
    with pytest.raises(ValueError, match="non-finite JSON constant"):
        load_synthetic_quote(nan_path)


def test_rejects_symlink_and_oversized_quote_fixture(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text(json.dumps(_valid_quote_payload()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        load_synthetic_quote(link)

    big = tmp_path / "big.json"
    big.write_bytes(b" " * (MAX_SYNTHETIC_QUOTE_BYTES + 1))
    with pytest.raises(ValueError, match="byte limit"):
        load_synthetic_quote(big)


@pytest.mark.parametrize("field", ["issuing_bank", "confirming_bank", "beneficiary"])
def test_rejects_bare_hypothetical_party_prefix(tmp_path: Path, field: str) -> None:
    payload = _valid_quote_payload()
    payload[field] = "HYPOTHETICAL:   "
    path = tmp_path / "bare.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty party label"):
        load_synthetic_quote(path)


def test_rejects_non_canonical_iso_date_format(tmp_path: Path) -> None:
    payload = _valid_quote_payload()
    payload["quote_date"] = "20261201"
    path = tmp_path / "compact_date.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        load_synthetic_quote(path)


def test_rejects_non_string_instrument_cleanly(tmp_path: Path) -> None:
    payload = _valid_quote_payload()
    payload["terms"]["instrument"] = 123
    path = tmp_path / "bad_inst.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="instrument must be a string"):
        load_synthetic_quote(path)
