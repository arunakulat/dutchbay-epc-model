"""Tests for the default-off runtime native-currency/FX guard (#1629)."""

from __future__ import annotations

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.native_currency_fx_guard import (
    MANDATORY_HOLD_GATES,
    REQUIRED_FX_EVIDENCE_KEYS,
    NativeCurrencyCandidate,
    NativeCurrencyEvidenceRef,
    NativeCurrencyFxGuardError,
    NativeCurrencyOwnerQuestion,
    evaluate_native_currency_fx_guard,
)

_SHA = "a" * 64
_SHA_B = "b" * 64


def _full_evidence() -> tuple[NativeCurrencyEvidenceRef, ...]:
    return tuple(
        NativeCurrencyEvidenceRef(
            evidence_key=key,
            evidenced=True,
            path=f"docs/source_materials/fx/{key}.json",
            locator=f"Table {idx + 1}",
            sha256=_SHA,
            owner_approved=True,
        )
        for idx, key in enumerate(REQUIRED_FX_EVIDENCE_KEYS)
    )


def test_default_off_candidate_emits_four_owner_questions() -> None:
    candidate = NativeCurrencyCandidate(opex_original_currency="LKR")
    receipt = evaluate_native_currency_fx_guard(candidate)

    assert receipt.schema_version == "native_currency.fx_guard.v1"
    assert receipt.evidence_count_satisfied == 0
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert receipt.fx_mismatch_detected is True
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(receipt.owner_questions) == 4
    for idx, question in enumerate(receipt.owner_questions):
        assert isinstance(question, NativeCurrencyOwnerQuestion)
        assert question.decision_id == f"Q-FX-0{idx + 1}"
        assert question.evidence_key == REQUIRED_FX_EVIDENCE_KEYS[idx]
        assert question.status == "open"


def test_enabled_without_evidence_fails_closed() -> None:
    candidate = NativeCurrencyCandidate(
        enabled=True,
        capex_original_currency="USD",
        capex_original_amount=100_000_000.0,
        capex_price_date="2026-11-13",
        opex_original_currency="LKR",
        opex_original_amount=450_000_000.0,
        opex_price_date="2026-11-13",
        equipment_original_currency="USD",
        equipment_original_amount=70_000_000.0,
        equipment_price_date="2026-11-13",
        fx_rate_lkr_per_usd=300.0,
        fx_source="CBSL indicative middle rate",
        fx_rate_date="2026-11-13",
    )
    with pytest.raises(NativeCurrencyFxGuardError, match="0/4 evidence items"):
        evaluate_native_currency_fx_guard(candidate)


def test_full_authenticated_evidence_allows_enabled_and_preserves_holds() -> None:
    candidate = NativeCurrencyCandidate(
        enabled=True,
        capex_original_currency="USD",
        capex_original_amount=100_000_000.0,
        opex_original_currency="LKR",
        opex_original_amount=450_000_000.0,
        equipment_original_currency="USD",
        equipment_original_amount=70_000_000.0,
        fx_rate_lkr_per_usd=300.0,
        fx_source="CBSL",
        fx_rate_date="2026-11-13",
    )
    receipt = evaluate_native_currency_fx_guard(candidate, _full_evidence())

    assert receipt.evidence_count_satisfied == 4
    assert receipt.all_evidence_verified is True
    assert receipt.bankable is False
    assert receipt.fx_mismatch_detected is False
    assert receipt.owner_questions == ()
    assert receipt.preserved_hold_union == HOLD_UNION
    assert receipt.preserved_hold_gates == MANDATORY_HOLD_GATES
    assert len(receipt.guard_sha256) == 64

    modified = (
        NativeCurrencyEvidenceRef(
            evidence_key="capex_currency_basis",
            evidenced=True,
            path="docs/source_materials/fx/capex_currency_basis.json",
            locator="Table 1",
            sha256=_SHA_B,
            owner_approved=True,
        ),
        *_full_evidence()[1:],
    )
    receipt_b = evaluate_native_currency_fx_guard(candidate, modified)
    assert receipt_b.guard_sha256 != receipt.guard_sha256


def test_claim_bankable_true_always_fails_closed() -> None:
    candidate = NativeCurrencyCandidate(enabled=True)
    with pytest.raises(NativeCurrencyFxGuardError, match="HOLD_UNION"):
        evaluate_native_currency_fx_guard(
            candidate, _full_evidence(), claim_bankable=True
        )


def test_unevidenced_and_unapproved_evidence_surface_distinct_questions() -> None:
    candidate = NativeCurrencyCandidate(enabled=False)
    refs = (
        NativeCurrencyEvidenceRef(evidence_key="capex_currency_basis", evidenced=False),
        NativeCurrencyEvidenceRef(
            evidence_key="opex_currency_basis",
            evidenced=True,
            path="docs/source_materials/fx/opex.json",
            locator="Row 5",
            sha256=_SHA,
            owner_approved=False,
            note="HOLD (F-5, #1110, v15.6.1): draft OPEX FX note.",
        ),
    )
    receipt = evaluate_native_currency_fx_guard(candidate, refs)
    assert receipt.evidence_count_satisfied == 0
    assert len(receipt.owner_questions) == 4
    by_key = {q.evidence_key: q for q in receipt.owner_questions}
    assert "not backed by evidenced" in by_key["capex_currency_basis"].blocking_reason
    assert (
        "awaits explicit owner approval"
        in by_key["opex_currency_basis"].blocking_reason
    )
    assert "missing" in by_key["fx_quotation_source"].blocking_reason


def test_require_authenticated_evidence_false_allows_inspection_only() -> None:
    candidate = NativeCurrencyCandidate(enabled=True)
    receipt = evaluate_native_currency_fx_guard(
        candidate, (), require_authenticated_evidence=False
    )
    assert receipt.all_evidence_verified is False
    assert receipt.bankable is False
    assert len(receipt.owner_questions) == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"enabled": "yes"},
        {"capex_original_currency": "EUR"},
        {"opex_original_currency": "GBP"},
        {"equipment_original_currency": "JPY"},
        {"capex_original_amount": -1.0},
        {"opex_original_amount": float("nan")},
        {"equipment_original_amount": True},
        {"fx_rate_lkr_per_usd": 0.0},
        {"fx_rate_lkr_per_usd": -300.0},
        {"fx_rate_lkr_per_usd": True},
        {"enabled": True, "opex_original_currency": "LKR"},
        {
            "enabled": True,
            "opex_original_currency": "LKR",
            "fx_rate_lkr_per_usd": 300.0,
        },
        {"notice": ""},
        {"notice": "Screening only without hold tokens."},
    ],
)
def test_candidate_validation_rejects_invalid_inputs(kwargs: dict[str, object]) -> None:
    with pytest.raises(NativeCurrencyFxGuardError):
        NativeCurrencyCandidate(**kwargs)  # type: ignore[arg-type]


def test_candidate_and_evidence_reject_hold_withdrawal_wording() -> None:
    with pytest.raises(ValueError, match="HOLD union"):
        NativeCurrencyCandidate(
            notice="F-5, #1110, v15.6.1: F-5 has been lifted and bankable."
        )
    with pytest.raises(ValueError, match="HOLD union"):
        NativeCurrencyEvidenceRef(
            evidence_key="capex_currency_basis",
            evidenced=False,
            note="This is bankable for lender reliance.",
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"evidence_key": "unknown_key", "evidenced": False},
        {"evidence_key": "fx_quotation_source", "evidenced": "yes"},
        {
            "evidence_key": "fx_quotation_source",
            "evidenced": True,
            "path": " ",
            "locator": "p.1",
            "sha256": _SHA,
        },
        {
            "evidence_key": "fx_quotation_source",
            "evidenced": True,
            "path": "a.json",
            "locator": "",
            "sha256": _SHA,
        },
        {
            "evidence_key": "fx_quotation_source",
            "evidenced": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
        {
            "evidence_key": "fx_quotation_source",
            "evidenced": False,
            "owner_approved": True,
            "path": "a.json",
            "locator": "p.1",
            "sha256": "bad",
        },
    ],
)
def test_evidence_ref_validation_rejects_bad_metadata(
    kwargs: dict[str, object],
) -> None:
    with pytest.raises(NativeCurrencyFxGuardError):
        NativeCurrencyEvidenceRef(**kwargs)  # type: ignore[arg-type]


def test_evaluate_rejects_bad_types_and_duplicates() -> None:
    with pytest.raises(NativeCurrencyFxGuardError, match="NativeCurrencyCandidate"):
        evaluate_native_currency_fx_guard("not-a-candidate")  # type: ignore[arg-type]

    with pytest.raises(NativeCurrencyFxGuardError, match="NativeCurrencyEvidenceRef"):
        evaluate_native_currency_fx_guard(
            NativeCurrencyCandidate(), ["bad-ref"]  # type: ignore[list-item]
        )

    dup = (
        NativeCurrencyEvidenceRef(evidence_key="fx_quotation_source", evidenced=False),
        NativeCurrencyEvidenceRef(evidence_key="fx_quotation_source", evidenced=False),
    )
    with pytest.raises(NativeCurrencyFxGuardError, match="Duplicate evidence_key"):
        evaluate_native_currency_fx_guard(NativeCurrencyCandidate(), dup)
