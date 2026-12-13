"""Native actual lifecycle report and ledger replay."""

from dataclasses import replace

import pymupdf
import pytest

from app.reports.ann_c_lifecycle_emit import (
    emit_lifecycle_accounting,
    verify_lifecycle_accounting,
)
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_native_lifecycle_report(tmp_path):
    cfg, p = case()
    p = replace(p, accounting_stress=SyntheticAccountingStress())
    out = tmp_path / "lifecycle"
    r = emit_lifecycle_accounting(cfg, p, out, trials=2, seed=2249)
    kwargs = {
        "trusted_receipt_sha256": r["receipt_sha256"],
        "expected_binding": r["source_binding_sha256"],
    }
    assert verify_lifecycle_accounting(out, **kwargs)["trials"] == 2
    with pymupdf.open(out / "lifecycle_accounting.pdf") as pdf:
        text = "\n".join(x.get_text() for x in pdf)
        assert all("HOLD" in x.get_text() for x in pdf)
        assert (
            "2051" in text
            and "Separate 2032 impairment case" in text
            and "1,890,708,253.87" in text
        )
    f = out / "lifecycle_accounting.html"
    f.write_bytes(f.read_bytes() + b"tamper")
    with pytest.raises(ValueError):
        verify_lifecycle_accounting(out, **kwargs)
