"""Actual feedback report and closed receipt replay."""

import json
from dataclasses import replace
from hashlib import sha256

import pymupdf
import pytest

from analytics.run_manifest import config_sha256
from app.reports.ann_c_lifecycle_emit import (
    emit_lifecycle_accounting,
    verify_lifecycle_accounting,
)
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_native_feedback(tmp_path):
    cfg, p = case()
    p = replace(
        p, accounting_stress=SyntheticAccountingStress(), accounting_feedback=True
    )
    out = tmp_path / "report"
    r = emit_lifecycle_accounting(cfg, p, out, trials=2, seed=2249)
    assert (
        verify_lifecycle_accounting(
            out,
            trusted_receipt_sha256=r["receipt_sha256"],
            expected_binding=r["source_binding_sha256"],
        )["accounting_feedback_sha256"]
        == r["accounting_feedback_sha256"]
    )
    with pymupdf.open(out / "lifecycle_accounting.pdf") as doc:
        txt = "\n".join(x.get_text() for x in doc)
        assert (
            "Prospective impairment rollforward" in txt
            and "Paired cash valuation feedback" in txt
            and all("HOLD" in x.get_text() for x in doc)
        )
    data_path = out / "lifecycle_accounting.json"
    receipt_path = out / "lifecycle_accounting.receipt.json"
    orig_data = data_path.read_bytes()
    orig_receipt = receipt_path.read_bytes()
    for target_key in ("impairment_books", "tax_finance"):
        d = json.loads(orig_data)
        d["accounting_feedback"][target_key]["synthetic_only"] = False
        encoded = json.dumps(d, sort_keys=True).encode("utf-8")
        data_path.write_bytes(encoded)
        rec = json.loads(orig_receipt)
        rec["files"]["lifecycle_accounting.json"] = sha256(encoded).hexdigest()
        rec["accounting_feedback_sha256"] = config_sha256(d["accounting_feedback"])
        rec_bytes = json.dumps(rec, sort_keys=True).encode("utf-8")
        receipt_path.write_bytes(rec_bytes)
        with pytest.raises(ValueError, match="feedback numerical replay mismatch"):
            verify_lifecycle_accounting(
                out,
                trusted_receipt_sha256=sha256(rec_bytes).hexdigest(),
                expected_binding=r["source_binding_sha256"],
            )
    data_path.write_bytes(orig_data)
    receipt_path.write_bytes(orig_receipt)
    path = out / "lifecycle_accounting.html"
    path.write_bytes(path.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        verify_lifecycle_accounting(
            out,
            trusted_receipt_sha256=r["receipt_sha256"],
            expected_binding=r["source_binding_sha256"],
        )
