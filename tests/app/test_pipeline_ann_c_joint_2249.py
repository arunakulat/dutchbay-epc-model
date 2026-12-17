"""Opt-in shared ANN-C joint run from ``run_full_pipeline_v14.py`` (#2249)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.emit_selection import plan_emitters
from analytics.run_intake import (
    IntakeNotWiredError,
    build_intake_record,
    load_intake_catalog,
    synthetic_submission,
)
from tests.app.test_pipeline_native_receipt_2170 import _cli

ROOT = Path(__file__).resolve().parents[2]
PLAN = "tests.analytics.test_ann_c_joint_mc_2249:case"
NOT_SUBMITTED: dict[str, Any] = {"status": "not_submitted"}


def _cfg(tmp_path: Path, **block: Any) -> Any:
    base = {"plan": PLAN, "directory": str(tmp_path / "ann"), "n_trials": 2}
    base.update(block)
    return OmegaConf.create({"ann_c_joint": base})


def test_conf_default_is_off_and_emit_all_does_not_run_it() -> None:
    conf = OmegaConf.load(ROOT / "conf" / "run_full_pipeline_v14.yaml")
    assert conf.emit_ann_c_joint is None
    assert OmegaConf.to_container(conf.ann_c_joint) == {
        "plan": None,
        "directory": None,
        "n_trials": 2,
        "seed": 2249,
    }
    decision = plan_emitters(conf, {}, write_artifacts=True)["emit_ann_c_joint"]
    assert decision.run is False and "ann_c_joint.plan" in str(decision.reason)


def test_refusals(tmp_path: Path) -> None:
    (tmp_path / "exists").mkdir()
    out = tmp_path / "out"
    refused = {
        "unknown key": {"extra": 1},
        "module:function": {"plan": "os:system"},
        "non-empty path": {"directory": " "},
        "absolute and not exist": {"directory": "ann"},
        "not exist yet": {"directory": str(tmp_path / "exists")},
        "outside export_dir": {"directory": str(out / "ann")},
    }
    for match, block in refused.items():
        with pytest.raises(ValueError, match=match):
            rfp._run_ann_c_joint(_cfg(tmp_path, **block), NOT_SUBMITTED, out)
    assert not (tmp_path / "ann").exists()


def test_intake_record_with_unwired_answer_is_refused(tmp_path: Path) -> None:
    cat = load_intake_catalog()
    sub = synthetic_submission(cat)
    sub["answers"]["accounting_stress.tax_rate"] = {"status": "provided", "value": 0.3}
    record = build_intake_record(sub, catalog=cat)
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    status = {"status": "submitted", "path": str(path)}
    with pytest.raises(IntakeNotWiredError, match="accounting_stress.tax_rate"):
        rfp._run_ann_c_joint(_cfg(tmp_path), status, tmp_path / "out")
    assert not (tmp_path / "ann").exists()


def test_cli_runs_and_verifies_one_shared_execution(tmp_path: Path) -> None:
    directory = tmp_path / "ann"
    code, result = _cli(
        "emit_ann_c_joint=true",
        f"ann_c_joint.plan={PLAN}",
        f"ann_c_joint.directory={directory}",
    )
    assert code == 0, result
    ann = result["ann_c_joint"]
    assert ann["verification"] == "SHARED_INVOCATION_RECEIPT"
    assert ann["finance_eligible"] is False and ann["synthetic_only"] is True
    assert ann["run_intake_record_sha256"] is None
    assert sorted(p.name for p in directory.iterdir()) == [
        "joint",
        "lifecycle",
        "shared_run.receipt.json",
    ]
    assert result["emitters"]["emit_ann_c_joint"]["status"] == "run"
