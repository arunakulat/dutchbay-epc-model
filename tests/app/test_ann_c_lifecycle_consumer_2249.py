"""Native lifecycle consumer: runtime fixtures and rehashed corrupt statements."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest

from analytics.run_manifest import config_sha256
from app.reports.ann_c_lifecycle_emit import emit_lifecycle_accounting
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from scripts.ann_c_lifecycle_consumer import verify_lifecycle_consumer
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.mark.parametrize("feedback", [False, True])
def test_lifecycle_consumer(tmp_path, feedback):
    cfg, plan = case()
    plan = replace(
        plan,
        accounting_stress=SyntheticAccountingStress(),
        accounting_feedback=feedback,
    )
    out = tmp_path / "native"
    r = emit_lifecycle_accounting(
        cfg, plan, out, trials=2, seed=2249 if feedback else 2250
    )
    result = verify_lifecycle_consumer(
        out,
        trusted_receipt_sha256=r["receipt_sha256"],
        expected_binding=r["source_binding_sha256"],
    )
    assert result["baseline_statements"] == (88 if feedback else 44)
    assert result["trial_statements"] == (176 if feedback else 88)
    assert result["finance_eligible"] is False
    p = out / "lifecycle_accounting.json"
    rec = out / "lifecycle_accounting.receipt.json"
    original = p.read_bytes()
    original_receipt = rec.read_bytes()
    for k in ("total_assets_cents", "cash", "opening_cash_cents"):
        d = json.loads(original)
        a = d["mc"]["population"][0]["accounting"]
        row = a["feedback"]["tax_statements"][0] if feedback else a["years"][0]
        if k == "cash":
            row["balance_sheet"]["current_assets"][k] += 1
        elif k == "opening_cash_cents":
            row["cashflow"][k] += 1
        else:
            row["balance_sheet"][k] += 1
        raw = json.dumps(d, sort_keys=True).encode()
        p.write_bytes(raw)
        rr = json.loads(original_receipt)
        rr["files"][p.name] = sha256(raw).hexdigest()
        rr["population_sha256"] = config_sha256({"population": d["mc"]["population"]})
        rb = json.dumps(rr, sort_keys=True).encode()
        rec.write_bytes(rb)
        with pytest.raises(ValueError, match="lifecycle consumer arithmetic mismatch"):
            verify_lifecycle_consumer(
                out,
                trusted_receipt_sha256=sha256(rb).hexdigest(),
                expected_binding=r["source_binding_sha256"],
            )
