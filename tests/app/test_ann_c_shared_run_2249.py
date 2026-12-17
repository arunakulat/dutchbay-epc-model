"""Opt-in shared ANN-C execution: one baseline and one MC feed both bundles."""

import json
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256

import pytest

from app.reports.ann_c_joint_emit import verify_joint_ann_report
from app.reports.ann_c_lifecycle_emit import verify_lifecycle_accounting
from app.reports.ann_c_shared_run import (
    RECEIPT,
    emit_shared_ann_c_run,
    execute_shared_joint_run,
)
from finance.ann_c_accounting_risk import SyntheticAccountingStress
from scripts.ann_c_run_identity_consumer import verify_shared_ann_c_run
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    cfg, plan = case()
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())
    root = tmp_path_factory.mktemp("shared") / "run"
    result = emit_shared_ann_c_run(cfg, plan, root, n_trials=2, seed=2249)
    return cfg, plan, root, result


def test_shared_run_establishes_common_execution(shared):
    _, _, root, result = shared
    out = verify_shared_ann_c_run(root, trusted_receipt_sha256=result["receipt_sha256"])
    assert all(out["checks"].values())
    assert out["different_run_identity_fields"] == []
    assert out["common_execution_authority"] == "SHARED_INVOCATION_RECEIPT"
    assert out["same_financial_run"] is True
    assert out["finance_eligible"] is False
    # Each bundle still passes its own native verifier unchanged.
    verify_joint_ann_report(
        root / "joint",
        trusted_receipt_sha256=result["joint"]["receipt_sha256"],
        expected_binding_sha256=result["joint"]["input_binding_sha256"],
        expected_cohort=result["joint"]["cohort"],
    )
    life = verify_lifecycle_accounting(
        root / "lifecycle",
        trusted_receipt_sha256=result["lifecycle"]["receipt_sha256"],
        expected_binding=result["lifecycle"]["source_binding_sha256"],
    )
    assert life["cohort"] == result["joint"]["cohort"]


def test_shared_run_refuses_untrusted_or_changed_receipt(shared, tmp_path):
    _, _, root, result = shared
    with pytest.raises(ValueError, match="digest"):
        verify_shared_ann_c_run(root, trusted_receipt_sha256="0" * 64)
    with pytest.raises(ValueError, match="digest"):
        verify_shared_ann_c_run(root, trusted_receipt_sha256="not-a-digest")
    # A rewritten receipt with a matching digest still has to match the bundles.
    import shutil

    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    data = json.loads((copy / RECEIPT).read_text())
    data["seed"] = 1
    raw = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    (copy / RECEIPT).write_bytes(raw)
    with pytest.raises(ValueError, match="seed or manifest"):
        verify_shared_ann_c_run(copy, trusted_receipt_sha256=sha256(raw).hexdigest())
    (copy / "extra").mkdir()
    with pytest.raises(ValueError, match="census"):
        verify_shared_ann_c_run(copy, trusted_receipt_sha256=sha256(raw).hexdigest())


def test_shared_execution_refuses_mismatched_emitter_inputs():
    cfg, plan = case()
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())
    run = execute_shared_joint_run(cfg, plan, n_trials=2, seed=2249)
    with pytest.raises(ValueError, match="differ"):
        run.take(cfg, plan, n_trials=2, seed=2250)
    with pytest.raises(ValueError, match="differ"):
        run.take(cfg, plan, n_trials=3, seed=2249)
    other = dict(cfg, project_name="changed")
    with pytest.raises(ValueError, match="differ"):
        run.take(other, plan, n_trials=2, seed=2249)
    joint, mc = run.take(cfg, plan, n_trials=2, seed=2249)
    joint["mutated"] = True
    again, _ = run.take(cfg, plan, n_trials=2, seed=2249)
    assert "mutated" not in again and mc is not run.mc


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"n_trials": 1, "seed": 1}, "trials"),
        ({"n_trials": 201, "seed": 1}, "trials"),
        ({"n_trials": 2, "seed": 1.0}, "seed"),
    ],
)
def test_shared_execution_bounds(kwargs, match):
    cfg, plan = case()
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())
    with pytest.raises(ValueError, match=match):
        execute_shared_joint_run(cfg, plan, **kwargs)


def test_shared_execution_requires_default_accounting_stress():
    cfg, plan = case()
    with pytest.raises(ValueError, match="accounting stress"):
        execute_shared_joint_run(cfg, plan, n_trials=2, seed=2249)


def test_shared_output_directory_must_be_fresh(tmp_path):
    cfg, plan = case()
    plan = replace(plan, accounting_stress=SyntheticAccountingStress())
    with pytest.raises(ValueError, match="fresh"):
        emit_shared_ann_c_run(cfg, plan, tmp_path, n_trials=2, seed=2249)


def test_shared_run_books_non_default_stress(tmp_path):
    """Run intake answers (#2541) reach both bundles; the notes state the terms used."""
    from app.reports.ann_c_lifecycle_emit import FILES

    cfg, plan = case()
    stress = replace(
        SyntheticAccountingStress(),
        lease_rate=Fraction(95, 1000),
        revised_terminal_lkr=350_000_000,
        revision_year=2038,
        cgu_viu_fraction=Fraction(85, 100),
    )
    root = tmp_path / "run"
    result = emit_shared_ann_c_run(
        cfg, replace(plan, accounting_stress=stress), root, n_trials=2, seed=2249
    )
    out = verify_shared_ann_c_run(root, trusted_receipt_sha256=result["receipt_sha256"])
    assert out["common_execution_authority"] == "SHARED_INVOCATION_RECEIPT"
    data = json.loads((root / "lifecycle" / FILES[0]).read_text())
    assert data["stress"]["terms"]["revision_year"] == 2038
    notes = data["notes"]
    assert "end-2038 remeasurement to revised 350m" in notes["restoration"]
    assert "9.5% discount" in notes["lease"]
    assert "VIU at 85%" in notes["impairment"]
    with pytest.raises(ValueError, match="explicit accounting stress"):
        emit_shared_ann_c_run(cfg, plan, tmp_path / "none", n_trials=2, seed=2249)
