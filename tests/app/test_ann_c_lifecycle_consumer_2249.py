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


@pytest.mark.parametrize("bad", [True, 1.0, "1"])
def test_lifecycle_exact_cents(bad):
    from scripts.ann_c_lifecycle_consumer import verify_compact_statements

    rows = [
        {
            "year": bad,
            "balance_sheet": {},
            "cashflow": {},
            "equity": {},
            "income_statement": {},
        }
        for _ in range(22)
    ]
    with pytest.raises(ValueError, match="exact integer cents"):
        verify_compact_statements(rows)


def test_lifecycle_year_census():
    from scripts.ann_c_lifecycle_consumer import verify_compact_statements

    with pytest.raises(ValueError, match="year population mismatch"):
        verify_compact_statements([])


def test_lifecycle_feedback_scope_and_post_verification_change(tmp_path, monkeypatch):
    import scripts.ann_c_lifecycle_consumer as consumer

    cfg, plan = case()
    out = tmp_path / "native"
    receipt = emit_lifecycle_accounting(
        cfg,
        replace(plan, accounting_stress=SyntheticAccountingStress()),
        out,
        trials=2,
        seed=2249,
    )
    path = out / "lifecycle_accounting.json"
    rec_path = out / "lifecycle_accounting.receipt.json"
    original, original_rec = path.read_bytes(), rec_path.read_bytes()
    data = json.loads(original)
    assert "accounting_feedback" not in data
    data["mc"]["population"][0]["accounting"]["feedback"] = {}
    raw = json.dumps(data, sort_keys=True).encode()
    path.write_bytes(raw)
    rec = json.loads(original_rec)
    rec["files"][path.name] = sha256(raw).hexdigest()
    rec["population_sha256"] = config_sha256({"population": data["mc"]["population"]})
    rb = json.dumps(rec, sort_keys=True).encode()
    rec_path.write_bytes(rb)
    with pytest.raises(ValueError, match="feedback scope mismatch"):
        verify_lifecycle_consumer(
            out,
            trusted_receipt_sha256=sha256(rb).hexdigest(),
            expected_binding=receipt["source_binding_sha256"],
        )
    path.write_bytes(original)
    rec_path.write_bytes(original_rec)
    native_verify = consumer.verify_lifecycle_accounting

    def change_after_verify(*args, **kwargs):
        result = native_verify(*args, **kwargs)
        path.write_bytes(original + b" ")
        return result

    monkeypatch.setattr(consumer, "verify_lifecycle_accounting", change_after_verify)
    with pytest.raises(ValueError, match="source changed after verification"):
        verify_lifecycle_consumer(
            out,
            trusted_receipt_sha256=receipt["receipt_sha256"],
            expected_binding=receipt["source_binding_sha256"],
        )
