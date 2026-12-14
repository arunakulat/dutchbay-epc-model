"""Generated native accounting surface checks; no stored report artifacts."""

import hashlib
import json
from dataclasses import replace
from datetime import date
from fractions import Fraction

import pytest

from app.reports.dbpl import render_dbpl_pdf
from app.reports.independent_entity_accounting_emit import (
    emit_independent_accounts,
    verify_independent_accounts,
    verify_independent_visible_tables,
)
from tests.finance.test_independent_entity_accounting_2249 import case


@pytest.mark.parametrize("years", [3, 4])
def test_visible_parity(tmp_path, years):
    out = tmp_path / "native"
    plan = case(years)
    if years == 4:
        plan = replace(plan, shared=tuple(reversed(plan.shared)))
    draws = (("a", Fraction(0)), ("b", Fraction(1, 100)))
    emit_independent_accounts(
        plan,
        draws,
        out,
        issue_date=date(2026, 12, 14),
    )
    result = json.loads((out / "independent_accounts.json").read_bytes())
    counts = verify_independent_visible_tables(result, out)
    assert counts["tables"] == 13
    assert counts["rows"] > 30
    html = out / "independent_accounts.html"
    original = html.read_text()
    html.write_text(original.replace("Total LKR", "Total USD", 1))
    with pytest.raises(ValueError, match="HTML table parity"):
        verify_independent_visible_tables(result, out)

    html.write_text(original)
    if years == 3:
        # A producer can hash a wrong PDF; independent visible semantics must still refuse it.
        pdf = out / "independent_accounts.pdf"
        altered = original.replace("<td>140,000.00</td>", "<td>140,001.00</td>", 1)
        assert altered != original
        pdf.write_bytes(render_dbpl_pdf(altered).pdf)
        receipt = out / "independent_accounts.receipt.json"
        data = json.loads(receipt.read_bytes())
        data["files"][pdf.name] = hashlib.sha256(pdf.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="PDF table parity"):
            verify_independent_accounts(
                plan,
                draws,
                out,
                trusted_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),
            )
