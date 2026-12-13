"""Actual feedback report and closed receipt replay."""

from dataclasses import replace

import pymupdf
import pytest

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
    path = out / "lifecycle_accounting.html"
    path.write_bytes(path.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        verify_lifecycle_accounting(
            out,
            trusted_receipt_sha256=r["receipt_sha256"],
            expected_binding=r["source_binding_sha256"],
        )
