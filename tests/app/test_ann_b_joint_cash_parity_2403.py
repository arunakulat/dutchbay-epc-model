from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from analytics.run_manifest import config_sha256
from app.reports.ann_c_joint_emit import (
    FILES,
    RECEIPT,
    emit_joint_ann_report,
    verify_joint_ann_report,
)
from scripts.ann_b_joint_cash_parity import main, verify_joint_cash_parity
from scripts.verify_native_artifact_receipt import ArtifactReceiptError
from tests.analytics.test_ann_c_joint_mc_2249 import case


@pytest.fixture(scope="module")
def native(tmp_path_factory: pytest.TempPathFactory) -> Path:
    cfg, plan = case()
    root = tmp_path_factory.mktemp("joint-cash").resolve() / "out"
    emit_joint_ann_report(cfg, plan, root, n_trials=2, seed=2249)
    return root


def repin(root: Path) -> dict[str, str]:
    p = root / RECEIPT
    r = json.loads(p.read_bytes())
    r["files"] = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in FILES
    }
    p.write_text(json.dumps(r, sort_keys=True))
    return {
        "trusted_receipt_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        "expected_binding_sha256": r["input_binding_sha256"],
        "expected_cohort": r["canonical_cohort_content_id"],
    }


@pytest.fixture
def bundle(tmp_path: Path, native: Path) -> Path:
    root = tmp_path.resolve() / "report"
    shutil.copytree(native, root)
    return root


def test_native(bundle: Path) -> None:
    r = verify_joint_cash_parity(bundle, **repin(bundle))
    assert r.trials == 2 and r.funding_receipts == 3
    assert (
        r.idc_periods > 0
        and r.vat_events > 0
        and r.broad_risk_rows > 0
        and r.baseline_group_periods > 0
    )
    assert r.finance_eligible is False


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("funding_residual", "presentation residual"),
        ("idc_allocation", "IDC period residual"),
        ("funding_bool", "invalid integer"),
        ("original", "funding cents projection"),
        ("group_period", "invalid integer: period"),
        ("group_npv", "group project NPV"),
        ("group_cash", "plant_project_cash_usd"),
        ("group_vat", "vat_bridge_interest_cash_usd"),
        ("vat_mismatch", "VAT binding"),
        ("trial_funding", "funding register parity"),
    ],
)
def test_rehashed_tamper(bundle: Path, kind: str, message: str) -> None:
    p = bundle / FILES[0]
    d = json.loads(p.read_bytes())
    b = d["baseline"]
    t = d["mc"]["trial_receipts"][0]
    if kind == "funding_residual":
        b["funding_rounding_receipt"]["presentation_residuals_cents"]["idc"] += 1
    elif kind == "idc_allocation":
        b["funding_rounding_receipt"]["period_allocation_cents"][0] += 1
    elif kind == "funding_bool":
        b["funding"]["funded_dsra_cents"] = False
    elif kind == "original":
        b["funding_rounding_receipt"]["original_published_cents"]["fee"] += 1
    elif kind == "group_period":
        b["group_cash_projection"]["rows"][0]["valuation_period"] = True
    elif kind == "group_npv":
        b["group_cash_projection"]["common_rate_project_npv_usd"] += 1
    elif kind == "group_cash":
        b["group_cash_projection"]["rows"][0]["plant_project_cash_usd"] += 1
    elif kind == "group_vat":
        b["group_cash_projection"]["rows"][0]["vat_bridge_interest_cash_usd"] += 1
    elif kind == "vat_mismatch":
        b["vat_bridge"]["total_interest_lkr"] = "0"
    elif kind == "trial_funding":
        t["funding"]["uses_cents"] += 1
    p.write_text(json.dumps(d))
    pins = repin(bundle)
    assert verify_joint_ann_report(bundle, **pins)["n_trials"] == 2
    with pytest.raises(ArtifactReceiptError, match=message):
        verify_joint_cash_parity(bundle, **pins)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("vat_cash", "VAT cash conservation"),
        ("vat_interest", "VAT interest identity"),
        ("vat_liability", "VAT liability closure"),
        ("risk", "risk additive total"),
    ],
)
def test_rebound_baseline_binding(bundle: Path, kind: str, message: str) -> None:
    p = bundle / FILES[0]
    d = json.loads(p.read_bytes())
    b = d["baseline"]
    v = b["vat_bridge"]
    if kind == "vat_cash":
        v["events"][0]["cash_events"][-1]["closing_bridge_lkr"] = "1"
    elif kind == "vat_interest":
        v["events"][0]["interest_lkr"] = "1"
    elif kind == "vat_liability":
        v["events"][0]["liability"][0]["closing"] = "1"
    else:
        b["input_binding"]["broad_risk"]["qra_usd"] = "0"
    b["input_binding"]["vat_bridge"] = v
    b["input_binding_sha256"] = config_sha256(b["input_binding"])
    p.write_text(json.dumps(d))
    r = bundle / RECEIPT
    rec = json.loads(r.read_bytes())
    rec["input_binding_sha256"] = b["input_binding_sha256"]
    r.write_text(json.dumps(rec))
    pins = repin(bundle)
    assert verify_joint_ann_report(bundle, **pins)["n_trials"] == 2
    with pytest.raises(ArtifactReceiptError, match=message):
        verify_joint_cash_parity(bundle, **pins)


def test_cli_and_bad_pin(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pins = repin(bundle)
    with pytest.raises(ArtifactReceiptError, match="receipt digest"):
        verify_joint_cash_parity(
            bundle, **(pins | {"trusted_receipt_sha256": "0" * 64})
        )
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_joint_cash_parity",
            "--root",
            str(bundle),
            "--trusted-receipt-sha256",
            pins["trusted_receipt_sha256"],
            "--expected-binding-sha256",
            pins["expected_binding_sha256"],
            "--expected-cohort",
            pins["expected_cohort"],
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["finance_eligible"] is False
