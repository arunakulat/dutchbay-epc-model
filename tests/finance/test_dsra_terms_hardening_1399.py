"""Hardening tests for DSRA terms evidence register and key strictness (#1399)."""

from __future__ import annotations

from typing import Any

import pytest

from finance.debt.dsra_terms import (
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_terms_basis,
)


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
