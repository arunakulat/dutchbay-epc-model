"""Explicit internal Sri Lanka statutory ledger runner; never reprices scenarios."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from finance.lk_statutory_ledger import (
    EnhancedClaim,
    FinancialCostYear,
    ImportInvoice,
    ProjectTaxScope,
    TaxAsset,
    TaxYear,
    assess,
    import_ledger,
)
from finance.lk_statutory_ledger import json_default as _default
from finance.lk_statutory_ledger import json_pairs as _pairs
from finance.lk_statutory_ledger import parse_record as _record
from finance.lk_statutory_ledger import require_list as _list


def run_request(raw: bytes) -> dict[str, Any]:
    r = json.loads(raw, object_pairs_hook=_pairs)
    if not isinstance(r, dict) or set(r) != {
        "scope",
        "years",
        "assets",
        "claims",
        "invoices",
    }:
        raise ValueError("exact statutory ledger request fields required")
    scope = _record(ProjectTaxScope, r["scope"])
    years = []
    for row in _list(r["years"]):
        if not isinstance(row, dict) or set(row) != {
            "financial_cost",
            "taxable_operating_income_before_allowances_and_finance",
            "income_evidence",
        }:
            raise ValueError("exact tax year fields required")
        cost = _record(
            FinancialCostYear,
            row["financial_cost"],
            ("cost", "instrument_value", "issued_capital_and_eligible_reserves"),
        )
        years.append(
            _record(
                TaxYear,
                {k: v for k, v in row.items() if k != "financial_cost"},
                ("taxable_operating_income_before_allowances_and_finance",),
                financial_cost=cost,
            )
        )
    assets = [_record(TaxAsset, x, ("cost_lkr",)) for x in _list(r["assets"])]
    claims = []
    for row in _list(r["claims"]):
        if not isinstance(row, dict) or not all(
            isinstance(x, str) for x in _list(row.get("eligible_asset_ids"))
        ):
            raise ValueError("explicit ECA asset list required")
        claims.append(
            _record(
                EnhancedClaim,
                {k: v for k, v in row.items() if k != "eligible_asset_ids"},
                (
                    "investment_usd",
                    "eligible_expenditure_lkr",
                    "investment_lkr_per_usd",
                ),
                eligible_asset_ids=tuple(row["eligible_asset_ids"]),
            )
        )
    invoices = []
    for row in _list(r["invoices"]):
        if not isinstance(row, dict) or not isinstance(row.get("day"), str):
            raise ValueError("explicit invoice ISO date required")
        day = date.fromisoformat(row["day"])
        if day.isoformat() != row["day"]:
            raise ValueError("canonical invoice ISO date required")
        invoices.append(
            _record(
                ImportInvoice,
                {k: v for k, v in row.items() if k != "day"},
                (
                    "cif_lkr",
                    "duty_lkr",
                    "cess_lkr",
                    "pal_lkr",
                    "excise_lkr",
                    "surcharge_lkr",
                    "vat_rate",
                    "sscl_rate",
                    "recoverable_vat_fraction",
                ),
                day=day,
            )
        )
    results = assess(scope, years, assets, claims)
    receipt = {
        "schema": "lk-statutory-ledger-v1",
        "authority": "declared_scope_internal_screening_not_authenticated",
        "source_request_sha256": hashlib.sha256(raw).hexdigest(),
        "scope": asdict(scope),
        "assessment_rows": [asdict(x) for x in results],
        "import_rows": [asdict(x) for x in import_ledger(scope, invoices)],
        "limitations": "No active tax pack migration, canonical CFADS substitution, legal opinion or release authority.",
    }
    canonical = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        default=_default,
        allow_nan=False,
    )
    decoded: dict[str, Any] = json.loads(canonical)
    return decoded | {"receipt_sha256": hashlib.sha256(canonical.encode()).hexdigest()}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("request", type=Path)
    p.add_argument("receipt", type=Path)
    args = p.parse_args()
    result = run_request(args.request.read_bytes())
    with args.receipt.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
