"""Generated native claims and rehashed hostile semantic changes."""

import json
from hashlib import sha256

import pytest

from analytics.run_manifest import config_sha256
from app.reports.ann_c_joint_emit import emit_joint_ann_report
from scripts.ann_c_producer_consumer import verify_joint_producer_consumer
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.mark.parametrize("seed", [2249, 2250])
def test_producer_consumer(tmp_path, seed):
    cfg, plan = case()
    out = tmp_path / "native"
    r = emit_joint_ann_report(cfg, plan, out, n_trials=3, seed=seed)
    kwargs = {
        "expected_binding_sha256": r["input_binding_sha256"],
        "expected_cohort": r["canonical_cohort_content_id"],
    }
    checked = verify_joint_producer_consumer(
        out, trusted_receipt_sha256=r["receipt_sha256"], **kwargs
    )
    assert checked["trials"] == 3 and checked["producer_receipts"] == 27
    assert checked["risk_references"] == 63 and checked["finance_eligible"] is False
    p = out / "joint_ann.json"
    rec = out / "joint_ann.receipt.json"
    original, original_receipt = p.read_bytes(), rec.read_bytes()
    for kind in ("amount", "duplicate", "sample", "risk", "fixed", "spv"):
        d = json.loads(original)
        t = d["mc"]["trial_receipts"][0]
        b = t["input_binding"]
        a = b["plant"]["producer_receipts"]
        if kind == "amount":
            a[0]["claims"][0]["amount_native"] = "1"
        elif kind == "duplicate":
            a[0]["claims"].append(a[0]["claims"][0])
        elif kind == "sample":
            t["realized_rate_multipliers"]["tower"] = "0.01"
        elif kind == "risk":
            b["broad_risk"]["rows"][0]["line_sha256"] = "0" * 64
        elif kind == "fixed":
            b["development"]["register_sha256"] = "0" * 64
        else:
            b["spv"]["line_hashes"][0][1] = "0" * 64
        t["input_binding_sha256"] = config_sha256(b)
        d["mc"]["joint_population"][0]["input_binding_sha256"] = t[
            "input_binding_sha256"
        ]
        digest = config_sha256(
            {
                "cohort": kwargs["expected_cohort"],
                "joint_population": d["mc"]["joint_population"],
            }
        )
        d["mc"]["joint_population_sha256"] = digest
        raw = json.dumps(d, sort_keys=True).encode()
        p.write_bytes(raw)
        rr = json.loads(original_receipt)
        rr["files"][p.name] = sha256(raw).hexdigest()
        rr["joint_population_sha256"] = digest
        rb = json.dumps(rr, sort_keys=True).encode()
        rec.write_bytes(rb)
        with pytest.raises(ValueError, match="joint producer consumer"):
            verify_joint_producer_consumer(
                out, trusted_receipt_sha256=sha256(rb).hexdigest(), **kwargs
            )
