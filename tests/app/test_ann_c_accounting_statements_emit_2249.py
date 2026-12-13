"""Native DBPL statements, exact ledger replay and artifact refusals."""

import json
from pathlib import Path

import pymupdf
import pytest

from app.reports.ann_c_accounting_statements_emit import (
    emit_ann_c_accounting_statements,
    verify_ann_c_accounting_statements,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_actual_native_statements(tmp_path: Path):
    cfg, p = case()
    out = tmp_path / "statements"
    r = emit_ann_c_accounting_statements(cfg, p.request, out)
    kwargs = {
        "trusted_receipt_sha256": r["receipt_sha256"],
        "expected_binding_sha256": r["source_binding_sha256"],
    }
    v = verify_ann_c_accounting_statements(out, **kwargs)
    assert v["statement_years"] == [2030, 2031, 2032]
    data = json.loads((out / "statutory_forecast.json").read_text())
    b = data["years"][-1]["group"]["balance_sheet"]
    pl = data["years"][-1]["group"]["income_statement"]
    assert b["balance_check_cents"] == 0
    with pymupdf.open(out / "statutory_forecast.pdf") as pdf:
        txt = "\n".join(page.get_text() for page in pdf)
        assert all("HOLD" in page.get_text() for page in pdf)
        assert (
            f'{b["total_assets_cents"]/100:,.2f}' in txt
            and f'{pl["profit_cents"]/100:,.2f}' in txt
        )
    with pytest.raises(ValueError):
        verify_ann_c_accounting_statements(
            out, **(kwargs | {"expected_binding_sha256": "bad"})
        )
    extra = out / "unexpected"
    extra.write_text("x")
    with pytest.raises(ValueError):
        verify_ann_c_accounting_statements(out, **kwargs)
    extra.unlink()
    f = out / "statutory_forecast.html"
    f.write_bytes(f.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        verify_ann_c_accounting_statements(out, **kwargs)
