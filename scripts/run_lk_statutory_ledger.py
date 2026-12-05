"""Explicit internal Sri Lanka statutory ledger runner; never reprices scenarios."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, fields
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, TypeVar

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

T = TypeVar("T")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate JSON field: {k}")
        result[k] = v
    return result


def _rational(x: Any) -> Fraction:
    if (
        not isinstance(x, str)
        or len(x) > 100
        or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+|/[1-9][0-9]*)?", x)
    ):
        raise ValueError("exact rational string required")
    return Fraction(x)


def _record(cls: type[T], value: Any, amounts: tuple[str, ...] = (), **extra: Any) -> T:
    expected = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    if (
        not isinstance(value, dict)
        or set(value) | set(extra) != expected
        or set(value) & set(extra)
    ):
        raise ValueError(f"exact {cls.__name__} fields required")
    data = dict(value)
    for name in amounts:
        data[name] = _rational(data[name])
    return cls(**data, **extra)


def _list(x: Any) -> list[Any]:
    if not isinstance(x, list):
        raise ValueError("explicit list required")
    return x


def _default(x: Any) -> str:
    if isinstance(x, Fraction):
        return str(x)
    if type(x) is date:
        return x.isoformat()
    raise TypeError(type(x).__name__)


def run_request(raw: bytes) -> dict[str, Any]:
    """Parse and evaluate a strict Sri Lanka statutory ledger JSON request.

    Args:
        raw: UTF-8 JSON request bytes with exact top-level schema keys.

    Returns:
        Canonical JSON-safe receipt dictionary including ``receipt_sha256``.

    Raises:
        ValueError: On malformed JSON, duplicate keys, invalid types, or domain failures.
    """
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
    """CLI entrypoint reading a JSON request file and writing a new receipt file.

    Raises:
        FileExistsError: If the target receipt path already exists.
        ValueError: If the request payload fails strict validation.
    """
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
