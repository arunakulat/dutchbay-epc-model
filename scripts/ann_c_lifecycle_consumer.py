"""Opt-in independent exact-cent arithmetic for held ANN-C lifecycle reports.

Call verify_lifecycle_consumer on a native emit_lifecycle_accounting output
using its independently retained receipt hash and expected input binding.
No financial revaluation, output generation, or reliance promotion occurs.
"""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.reports.ann_c_lifecycle_emit import FILES, verify_lifecycle_accounting


def _integer(value: Any) -> int:
    if type(value) is not int:
        raise ValueError("lifecycle consumer requires exact integer cents")
    return value


def _get(row: Mapping[str, Any], key: str) -> int:
    return _integer(row[key])


def _sum(row: Mapping[str, Any]) -> int:
    return sum(_integer(v) for v in row.values())


def _equal(*values: int) -> None:
    if any(v != values[0] for v in values[1:]):
        raise ValueError("lifecycle consumer arithmetic mismatch")


def verify_compact_statements(rows: Sequence[Mapping[str, Any]]) -> int:
    """Check each published annual identity without trusting residual flags.

    Scope is the current closed 2030–2051 ANN-C synthetic contract. This checks
    internal statement arithmetic, not the provenance of omitted MC journals.
    Returns the number of annual statements checked.
    """
    if len(rows) != 22:
        raise ValueError("lifecycle consumer year population mismatch")
    prior: Mapping[str, Any] | None = None
    for year, row in zip(range(2030, 2052), rows, strict=True):
        b, c, e, p = (
            row[k] for k in ("balance_sheet", "cashflow", "equity", "income_statement")
        )
        _equal(year, _get(row, "year"), _get(c, "year"), _get(e, "year"))
        for k in (
            "current_assets",
            "noncurrent_assets",
            "current_liabilities",
            "noncurrent_liabilities",
        ):
            _equal(_sum(b[k]), _get(b, f"total_{k}_cents"))
        assets = _get(b, "total_current_assets_cents") + _get(
            b, "total_noncurrent_assets_cents"
        )
        liabilities = _get(b, "total_current_liabilities_cents") + _get(
            b, "total_noncurrent_liabilities_cents"
        )
        equity = sum(
            _get(b, k)
            for k in (
                "share_capital_cents",
                "retained_earnings_cents",
                "oci_reserve_cents",
                "nci_cents",
            )
        )
        _equal(
            assets,
            _get(b, "total_assets_cents"),
            liabilities + equity,
            _get(b, "total_equity_and_liabilities_cents"),
        )
        _equal(liabilities, _get(b, "total_liabilities_cents"))
        _equal(equity, _get(b, "total_equity_cents"))
        _equal(0, _get(b, "balance_check_cents"), _get(c, "difference_cents"))
        net = sum(
            _get(c, k)
            for k in ("operating_cents", "investing_cents", "financing_cents")
        )
        _equal(net, _get(c, "net_change_cents"), _sum(c["cash_lines_cents"]))
        _equal(
            _get(c, "opening_cash_cents") + net,
            _get(c, "closing_cash_cents"),
            _get(b["current_assets"], "cash"),
        )
        _equal(_get(c, "profit_cents"), _get(p, "profit_cents"))
        _equal(
            _get(c, "profit_cents") + _sum(c["operating_bridge_cents"]),
            _get(c, "operating_cents"),
        )
        for key, delta, balance in (
            ("parent_capital", None, "share_capital_cents"),
            ("retained", "parent_profit_cents", "retained_earnings_cents"),
            ("oci", "parent_oci_cents", "oci_reserve_cents"),
            ("nci", "nci_comprehensive_cents", "nci_cents"),
        ):
            opening = _get(e, f"opening_{key}_cents")
            _equal(
                opening + (_get(e, delta) if delta else 0),
                _get(e, f"closing_{key}_cents"),
                _get(b, balance),
            )
            if prior is not None:
                _equal(opening, _get(prior["balance_sheet"], balance))
        if prior is not None:
            _equal(
                _get(c, "opening_cash_cents"),
                _get(prior["cashflow"], "closing_cash_cents"),
            )
        debt = c["senior_debt"]
        _equal(
            sum(
                _get(debt, k)
                for k in (
                    "opening_cents",
                    "draw_cents",
                    "repayment_cents",
                    "capitalized_idc_cents",
                    "fx_cents",
                )
            ),
            _get(debt, "closing_cents"),
            _get(b["current_liabilities"], "debt_current")
            + _get(b["noncurrent_liabilities"], "debt_noncurrent"),
        )
        if prior is not None:
            _equal(
                _get(debt, "opening_cents"),
                _get(prior["cashflow"]["senior_debt"], "closing_cents"),
            )
        prior = row
    return len(rows)


def _full_rows(
    books: Mapping[str, Any], schedules: Mapping[str, Any]
) -> list[dict[str, Any]]:
    return [
        {
            "year": y["scope"]["year"],
            "balance_sheet": y["group"]["balance_sheet"],
            "income_statement": y["group"]["income_statement"],
            "cashflow": c,
            "equity": e,
        }
        for y, c, e in zip(
            books["years"], schedules["cashflow"], schedules["equity"], strict=True
        )
    ]


def verify_lifecycle_consumer(
    out: Path, *, trusted_receipt_sha256: str, expected_binding: str
) -> dict[str, Any]:
    """Extend the native verifier with opt-in arithmetic over its bound JSON."""
    receipt = verify_lifecycle_accounting(
        out,
        trusted_receipt_sha256=trusted_receipt_sha256,
        expected_binding=expected_binding,
    )
    raw = (out / FILES[0]).read_bytes()
    if sha256(raw).hexdigest() != receipt["files"][FILES[0]]:
        raise ValueError("lifecycle consumer source changed after verification")
    d = json.loads(raw)
    base, stress = d["base_books"], d["stress_books"]
    baseline_count = verify_compact_statements(
        _full_rows(base, d["base_schedules"])
    ) + verify_compact_statements(_full_rows(stress, stress["statement_schedules"]))
    feedback = "accounting_feedback" in d
    if feedback:
        ext = d["accounting_feedback"]
        for books in (ext["impairment_books"], ext["tax_finance"]["books"]):
            baseline_count += verify_compact_statements(
                _full_rows(books, books["statement_schedules"])
            )
    trial_count = 0
    for trial in d["mc"]["population"]:
        a = trial["accounting"]
        trial_count += verify_compact_statements(
            a["years"]
        ) + verify_compact_statements(a["stress_years"])
        if ("feedback" in a) != feedback:
            raise ValueError("lifecycle consumer feedback scope mismatch")
        if feedback:
            trial_count += verify_compact_statements(
                a["feedback"]["impairment_statements"]
            ) + verify_compact_statements(a["feedback"]["tax_statements"])
    return {
        "receipt_sha256": trusted_receipt_sha256,
        "source_binding_sha256": expected_binding,
        "baseline_statements": baseline_count,
        "trial_statements": trial_count,
        "feedback": feedback,
        "finance_eligible": False,
    }
