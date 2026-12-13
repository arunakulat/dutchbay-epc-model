"""Native independent accounts report, exact replay and tampering refusal."""

import hashlib
import json
from datetime import date
from fractions import Fraction as F

import pymupdf
import pytest

from analytics.run_manifest import config_sha256
from app.reports.independent_entity_accounting_emit import (
    emit_independent_accounts,
    verify_independent_accounts,
)
from tests.finance.test_independent_entity_accounting_2249 import case


def test_report(tmp_path):
    p = case()
    draws = (("a", F(0)), ("b", F(1, 100)))
    out = tmp_path / "report"
    r = emit_independent_accounts(p, draws, out, issue_date=date(2026, 12, 13))
    assert (
        verify_independent_accounts(
            p, draws, out, trusted_receipt_sha256=r["receipt_sha256"]
        )["population_sha256"]
        == r["population_sha256"]
    )
    with pymupdf.open(out / "independent_accounts.pdf") as pdf:
        txt = "\n".join(page.get_text() for page in pdf)
        assert all("HOLD" in page.get_text() for page in pdf)
        assert (
            "Management-only combined economics" in txt
            and "Separate contract recognition" in txt
            and "6,000.00" in txt
        )
    path = out / "independent_accounts.json"
    data = json.loads(path.read_bytes())
    data["base"]["years"][0]["entities"]["A"]["balance_sheet"]["cash_cents"] += 1
    path.write_text(json.dumps(data))
    receipt = out / "independent_accounts.receipt.json"
    d = json.loads(receipt.read_bytes())
    d["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    d["result_sha256"] = config_sha256(data)
    receipt.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="numerical replay"):
        verify_independent_accounts(
            p,
            draws,
            out,
            trusted_receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest(),
        )
