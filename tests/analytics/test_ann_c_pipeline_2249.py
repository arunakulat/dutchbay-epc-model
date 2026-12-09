from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from analytics.contracts import ann_c_pipeline as m
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    run_v14_pipeline_enhanced,
)
from analytics.run_manifest import config_sha256
from tests.contracts.test_ann_c_tower_boq_2226 import inputs, request


@pytest.fixture
def cfg():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )


def req(cfg, mass="40"):
    return m.SyntheticAnnPipelineRequest(
        m.FIXTURE_SHA256, config_sha256(cfg), 150000, request(inputs(mass=mass))
    )


def run(cfg, req=None):
    return run_v14_pipeline_enhanced(
        cfg,
        validation_mode="strict",
        enable_monitoring=False,
        ann_synthetic_request=req,
    )


def test_default_off_parity(cfg, monkeypatch):
    baseline = run_v14_pipeline_enhanced(cfg, enable_monitoring=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("ANN producer called when off")

    monkeypatch.setattr(m, "execute_tower_boq", forbidden)
    off = run(cfg)
    assert "ann_c_synthetic_receipt" not in off
    assert baseline["kpis"] == off["kpis"]
    assert baseline["annual_rows"] == off["annual_rows"]
    assert (
        baseline["run_manifest"]["config_sha256"]
        == off["run_manifest"]["config_sha256"]
    )


def test_actual_paired_gateway(cfg):
    original = deepcopy(cfg)
    a = run(cfg, req(cfg))
    b = run(cfg, req(cfg, "50"))
    x, y = a["ann_c_synthetic_receipt"], b["ann_c_synthetic_receipt"]
    assert x["finance_eligible"] is y["finance_eligible"] is False
    assert x["pre_levy_capex_usd"] == 120000000
    assert y["pre_levy_capex_usd"] == 120030000
    assert x["run_manifest"] == a["run_manifest"]
    assert y["run_manifest"] == b["run_manifest"]
    assert x["a01_manifest_sha256"] != y["a01_manifest_sha256"]
    assert x["run_manifest"]["config_sha256"] != y["run_manifest"]["config_sha256"]
    assert a["debt_result"]["debt_total"] == pytest.approx(90000000)
    assert b["debt_result"]["debt_total"] == pytest.approx(90022500)
    assert b["kpis"]["project_npv"] < a["kpis"]["project_npv"]
    assert cfg == original


@pytest.mark.parametrize(
    "kind",
    [
        "source",
        "hash",
        "config",
        "approval",
        "replacement",
        "scope",
        "off",
        "marker",
        "untyped",
    ],
)
def test_refuses_invalid_request(cfg, kind):
    r = req(cfg)
    if kind == "source":
        r = replace(r, fixture_sha256="0" * 64)
    elif kind == "hash":
        r = replace(r, base_config_sha256="0" * 64)
    elif kind == "config":
        cfg["project"]["capacity_mw"] = 150
    elif kind == "approval":
        r = replace(
            r,
            tower=replace(
                r.tower, approval=replace(r.tower.approval, line_sha256="0" * 64)
            ),
        )
    elif kind == "replacement":
        r = replace(r, replaced_tower_usd=0)
    elif kind == "scope":
        r = replace(
            r,
            tower=replace(r.tower, coverage=replace(r.tower.coverage, assignments=())),
        )
    elif kind == "off":
        with pytest.raises(PipelineValidationError, match="strict"):
            run_v14_pipeline_enhanced(
                cfg, validation_mode="off", ann_synthetic_request=r
            )
        return
    elif kind == "marker":
        cfg[m.BINDING_KEY] = {"synthetic_only": True}
        r = None
    else:
        r = {}
    with pytest.raises(PipelineValidationError):
        run(cfg, r)


def test_receipt_drift_refused(cfg):
    r = req(cfg)
    projected, binding = m.prepare_synthetic_ann_config(cfg, r)
    actual = run(cfg, r)
    actual["run_manifest"]["config_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="receipt mismatch"):
        m.bind_synthetic_ann_result(projected, binding, actual)
