"""Native report output, exact replay, and rehashed numerical tamper refusal."""

import hashlib
import json
from pathlib import Path

import pymupdf
import pytest

from analytics.run_manifest import config_sha256
from app.reports.ann_c_accounting_statements_emit import (
    emit_ann_c_accounting_statements,
    verify_ann_c_accounting_statements,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_native_extended_report(tmp_path: Path):
    cfg, p = case()
    out = tmp_path / "statements"
    r = emit_ann_c_accounting_statements(cfg, p.request, out, include_schedules=True)
    args = {
        "trusted_receipt_sha256": r["receipt_sha256"],
        "expected_binding_sha256": r["source_binding_sha256"],
    }
    assert (
        verify_ann_c_accounting_statements(out, **args)["statement_schedules_sha256"]
        == r["statement_schedules_sha256"]
    )
    path = out / "statutory_forecast.json"
    d = json.loads(path.read_bytes())
    with pymupdf.open(out / "statutory_forecast.pdf") as pdf:
        text = "\n".join(p.get_text() for p in pdf)
        assert all("HOLD" in p.get_text() for p in pdf)
        assert "9,619,486,526.82" in text
        assert "Consolidated statement of cash flows" in text
        assert "Consolidated statement of changes in equity" in text
    # Even if changed JSON and a receipt are rehashed, independent source replay rejects.
    d["statement_schedules"]["cashflow"][0]["operating_cents"] += 1
    path.write_text(json.dumps(d))
    receipt = out / "statutory_forecast.receipt.json"
    rec = json.loads(receipt.read_bytes())
    rec["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    rec["statement_schedules_sha256"] = config_sha256(d["statement_schedules"])
    receipt.write_text(json.dumps(rec))
    args["trusted_receipt_sha256"] = hashlib.sha256(receipt.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="schedule replay mismatch"):
        verify_ann_c_accounting_statements(out, **args)
