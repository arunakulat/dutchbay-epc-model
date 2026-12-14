"""Fresh native report comparison; separate content and execution identity."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest

from app.reports.ann_c_joint_emit import emit_joint_ann_report
from app.reports.ann_c_lifecycle_emit import emit_lifecycle_accounting
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from scripts.ann_c_run_identity_consumer import (
    ReportExpectation,
    compare_ann_c_report_identity,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case


def test_native_report_identity(tmp_path):
    cfg, plan = case()
    j = tmp_path / "joint"
    life = tmp_path / "life"
    jr = emit_joint_ann_report(cfg, plan, j, n_trials=2, seed=2249)
    lr = emit_lifecycle_accounting(
        cfg,
        replace(plan, accounting_stress=SyntheticAccountingStress()),
        life,
        trials=2,
        seed=2249,
    )
    je = ReportExpectation(
        jr["receipt_sha256"],
        jr["input_binding_sha256"],
        jr["canonical_cohort_content_id"],
    )
    le = ReportExpectation(
        lr["receipt_sha256"], lr["source_binding_sha256"], lr["cohort"]
    )
    result = compare_ann_c_report_identity(
        j, life, expected_joint=je, expected_lifecycle=le
    )
    assert result["checks"]["baseline_source_binding_match"]
    assert result["checks"]["cohort_content_match"]
    # Stress plan changes the trial funding parent-plan pin, not the MC content.
    assert not result["checks"]["ordered_trial_bindings_match"]
    assert not result["matching_baseline_and_ordered_population_bindings"]
    assert result["same_financial_run"] is False
    assert result["finance_eligible"] is False
    assert result["common_execution_authority"] == "NOT_ESTABLISHED"
    # Identical source and population do not create a common execution receipt.
    other = tmp_path / "other"
    rr = emit_lifecycle_accounting(
        cfg,
        replace(plan, accounting_stress=SyntheticAccountingStress()),
        other,
        trials=3,
        seed=2250,
    )
    oe = ReportExpectation(
        rr["receipt_sha256"], rr["source_binding_sha256"], rr["cohort"]
    )
    different = compare_ann_c_report_identity(
        j, other, expected_joint=je, expected_lifecycle=oe
    )
    assert different["checks"]["baseline_source_binding_match"]
    assert not different["checks"]["trial_count_match"]
    assert not different["checks"]["cohort_content_match"]
    assert not different["same_financial_run"]
    with pytest.raises(ValueError, match="cohort"):
        compare_ann_c_report_identity(
            j, life, expected_joint=je, expected_lifecycle=replace(le, cohort=oe.cohort)
        )
    with pytest.raises(ValueError):
        compare_ann_c_report_identity(
            j,
            life,
            expected_joint=je,
            expected_lifecycle=replace(le, receipt_sha256="0" * 64),
        )
    # Native lifecycle only compares trial pin with accounting pin. Rehash both
    # and the enclosing population: the independent raw binding check refuses.
    from analytics.run_manifest import config_sha256

    p = life / "lifecycle_accounting.json"
    r = life / "lifecycle_accounting.receipt.json"
    data = json.loads(p.read_bytes())
    rec = json.loads(r.read_bytes())
    t = data["mc"]["population"][0]
    t["input_binding_sha256"] = "0" * 64
    t["accounting"]["source_binding_sha256"] = "0" * 64
    raw = json.dumps(data).encode()
    p.write_bytes(raw)
    rec["files"][p.name] = sha256(raw).hexdigest()
    rec["population_sha256"] = config_sha256({"population": data["mc"]["population"]})
    r.write_text(json.dumps(rec))
    with pytest.raises(ValueError, match="invalid native trial binding"):
        compare_ann_c_report_identity(
            j,
            life,
            expected_joint=je,
            expected_lifecycle=replace(
                le, receipt_sha256=sha256(r.read_bytes()).hexdigest()
            ),
        )


@pytest.mark.parametrize("bad", ["", "x" * 64, "A" * 64])
def test_expectation_refuses_invalid_pins(bad):
    with pytest.raises(ValueError):
        ReportExpectation(
            bad, "a" * 64, "dutchbay.mc.cohort-content.v1:sha256:" + "b" * 64
        )
