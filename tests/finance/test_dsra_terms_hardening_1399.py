"""Hardening tests for DSRA terms evidence register and key strictness (#1399)."""

from __future__ import annotations

from typing import Any

import pytest

from finance.debt.dsra_terms import (
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_terms_basis,
)
from finance.debt.funding import resolve_dsra_target_months


def _with_entries(entries: Any) -> dict[str, Any]:
    return {
        "Financing_Terms": {"reserves": {"dsra_months": 6}},
        "evidence_register": {"entries": entries},
    }


def test_list_entries_reject_duplicate_assumption_keys() -> None:
    cfg = _with_entries(
        [
            {"assumption": "debt_terms", "tier": "assumption"},
            {
                "assumption": "debt_terms",
                "tier": "contracted",
                "evidence_ref": "TS-OVERWRITE",
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicates assumption"):
        resolve_dsra_terms_basis(cfg)


def test_list_entries_reject_case_and_whitespace_duplicate_assumption_keys() -> None:
    cfg = _with_entries(
        [
            {"assumption": "debt_terms", "tier": "assumption"},
            {
                "assumption": " DEBT_TERMS ",
                "tier": "contracted",
                "evidence_ref": "TS-OVERWRITE",
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicates assumption"):
        resolve_dsra_terms_basis(cfg)


def test_list_entries_reject_blank_assumption_name() -> None:
    cfg = _with_entries([{"assumption": "   ", "tier": "assumption"}])
    with pytest.raises(ValueError, match="non-empty string 'assumption'"):
        resolve_dsra_terms_basis(cfg)


def test_mapping_entries_reject_non_canonical_debt_terms_key() -> None:
    cfg = _with_entries(
        {" DEBT_TERMS ": {"tier": "contracted", "evidence_ref": "TS-01"}}
    )
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_terms_basis(cfg)


@pytest.mark.parametrize(
    "bad_dsra",
    [
        {"Funding_Form": "cash_at_close"},
        {" fund_at_close ": True},
        {"LC_FEE_PCT": 0.015},
    ],
)
def test_dsra_block_rejects_non_canonical_keys(bad_dsra: dict[str, Any]) -> None:
    cfg: dict[str, Any] = {
        "Financing_Terms": {"reserves": {"dsra_months": 6}, "dsra": bad_dsra}
    }
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_funding_form(cfg)


def test_lc_fee_rate_rejects_overflow_and_nonfinite_strings() -> None:
    for raw_fee in (10**400, "nan", "inf", "-inf", "   "):
        cfg: dict[str, Any] = {
            "Financing_Terms": {
                "dsra": {"funding_form": "letter_of_credit", "lc_fee_pct": raw_fee}
            }
        }
        with pytest.raises(ValueError):
            resolve_dsra_lc_fee_rate(cfg)


@pytest.mark.parametrize("bad_assumption", [" DEBT_TERMS ", "Debt_Terms"])
def test_list_form_non_canonical_debt_terms_assumption_rejected(
    bad_assumption: str,
) -> None:
    """Single non-canonical list-form debt_terms assumption must be refused."""
    config = {
        "evidence_register": {
            "entries": [
                {
                    "assumption": bad_assumption,
                    "tier": "contracted",
                    "evidence_ref": "TS-01",
                }
            ]
        }
    }
    with pytest.raises(
        ValueError,
        match=r"evidence_register\.entries contains non-canonical key",
    ):
        resolve_dsra_terms_basis(config)


@pytest.mark.parametrize(
    ("config", "expected_pattern"),
    [
        (
            {"Financing_Terms": {"DSRA": {"funding_form": "cash_at_close"}}},
            r"Financing_Terms contains non-canonical key 'DSRA'; use 'dsra'\.",
        ),
        (
            {"Financing_Terms": {" dsra ": {"funding_form": "cash_at_close"}}},
            r"Financing_Terms contains non-canonical key ' dsra '; use 'dsra'\.",
        ),
        (
            {"DSRA": {"funding_form": "cash_at_close"}},
            r"config contains non-canonical key 'DSRA'; use 'dsra'\.",
        ),
    ],
)
def test_non_canonical_dsra_container_keys_rejected(
    config: dict[str, object],
    expected_pattern: str,
) -> None:
    """Non-canonical dsra container keys must be refused instead of defaulting."""
    with pytest.raises(ValueError, match=expected_pattern):
        resolve_dsra_funding_form(config)


@pytest.mark.parametrize(
    ("config", "expected_pattern"),
    [
        (
            {"Evidence_Register": {"entries": []}},
            r"config contains non-canonical key 'Evidence_Register'; "
            r"use 'evidence_register'\.",
        ),
        (
            {"evidence_register": {"Entries": []}},
            r"evidence_register contains non-canonical key 'Entries'; "
            r"use 'entries'\.",
        ),
        (
            {"evidence_register": {" entries ": []}},
            r"evidence_register contains non-canonical key ' entries '; "
            r"use 'entries'\.",
        ),
    ],
)
def test_non_canonical_evidence_register_container_keys_rejected(
    config: dict[str, object],
    expected_pattern: str,
) -> None:
    """Non-canonical evidence_register / entries container keys must be refused."""
    with pytest.raises(ValueError, match=expected_pattern):
        resolve_dsra_terms_basis(config)


@pytest.mark.parametrize("section", ["Financing_Terms", "financing", "debt"])
@pytest.mark.parametrize("key", ["top_up_policy", "release", "lc_fee_pctx", 7])
def test_unsupported_contract_terms_rejected_at_engine_and_preflight(
    section: str,
    key: str | int,
) -> None:
    cfg = {section: {"dsra_months": 6, "dsra": {key: "unmodelled"}}}
    for resolver in (
        resolve_dsra_funding_form,
        resolve_dsra_lc_fee_rate,
        resolve_dsra_target_months,
    ):
        with pytest.raises(ValueError, match="unsupported key"):
            resolver(cfg)


def test_supported_target_months_retains_precedence_and_funding_form() -> None:
    cfg = {
        "Financing_Terms": {
            "reserves": {"dsra_months": 6},
            "dsra": {
                "target_months": 3,
                "funding_form": "letter_of_credit",
                "fund_at_close": False,
                "lc_fee_pct": 0.015,
            },
        }
    }
    assert resolve_dsra_target_months(cfg) == (
        3.0,
        "Financing_Terms.dsra.target_months",
    )
    assert resolve_dsra_funding_form(cfg)[0] == "letter_of_credit"
    assert resolve_dsra_lc_fee_rate(cfg)[0] == 0.015


def test_misspelled_target_months_cannot_silently_fall_back() -> None:
    cfg = {"Financing_Terms": {"dsra_months": 6, "dsra": {"Target_Months": 3}}}
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_target_months(cfg)
