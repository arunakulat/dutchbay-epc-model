from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from analytics.mc.report_population import cohort_content_id
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.ann_c_joint_emit import FILES, RECEIPT, verify_joint_ann_report
from scripts.ann_b_joint_risk_parity import main, verify_joint_risk_parity
from scripts.verify_native_artifact_receipt import ArtifactReceiptError

METRICS = ("plant_project_npv_usd", "group_project_npv_usd", "group_equity_npv_usd")
COLS = (
    "trial_index",
    *METRICS,
    "input_binding_sha256",
    "funding_register_sha256",
    "spv_register_sha256",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, sort_keys=True))


def repin(root: Path) -> dict[str, str]:
    path = root / RECEIPT
    rec = json.loads(path.read_bytes())
    rec["files"] = {name: _sha(root / name) for name in FILES}
    _write(path, rec)
    return {
        "trusted_receipt_sha256": _sha(path),
        "expected_binding_sha256": rec["input_binding_sha256"],
        "expected_cohort": rec["canonical_cohort_content_id"],
    }


def fixture(root: Path) -> dict[str, str]:
    root.mkdir()
    binding = {"fictional": True}
    digest = config_sha256(binding)
    manifest = {"git_sha": "a" * 40}
    native = {"project_npv": [100.0, 200.0]}
    cohort = cohort_content_id(
        SimpleNamespace(trials=native, iterations=2, metadata={"toy_fallback_count": 0})
    )
    trials = []
    rows = []
    for i in range(2):
        tb = {"fictional_trial": i}
        x = {
            "trial_index": i,
            "plant_project_npv_usd": 100.0 + i * 100,
            "group_project_npv_usd": 110.0 + i * 100,
            "group_equity_npv_usd": 50.0 + i * 100,
            "input_binding_sha256": config_sha256(tb),
            "funding_register_sha256": "b" * 64,
            "spv_register_sha256": "c" * 64,
        }
        rows.append(x)
        trials.append(
            x
            | {
                "input_binding": tb,
                "synthetic_only": True,
                "finance_eligible": False,
                "funding": {"register_sha256": "b" * 64},
                "spv": {"scope": {"register_sha256": "c" * 64}},
            }
        )
    bands = {
        key: {f"raw_p{level}": rows[0][key] + level for level in (10, 50, 90)}
        for key in METRICS
    }
    pop_pin = config_sha256({"cohort": cohort, "joint_population": rows})
    data = {
        "schema": "dutchbay.ann_c.joint_report.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "baseline": {
            "input_binding_sha256": digest,
            "input_binding": binding,
            "plant_run_manifest": manifest,
        },
        "mc": {
            "iterations": 2,
            "canonical_cohort_content_id": cohort,
            "joint_population_sha256": pop_pin,
            "joint_population": rows,
            "native_trials": native,
            "trial_receipts": trials,
            "bands": bands,
        },
    }
    _write(root / FILES[0], data)
    (root / FILES[1]).write_text("held synthetic fixture")
    (root / FILES[2]).write_bytes(b"byte ownership only")
    w = Workbook()
    a = w.active
    assert a is not None
    a.title = "Joint MC population"
    a.append([F5_NON_RELIANCE_NOTICE])
    a.append(list(COLS))
    for row in rows:
        a.append([row[k] for k in COLS])
    b = w.create_sheet("Joint MC bands")
    b.append([F5_NON_RELIANCE_NOTICE])
    b.append(["Metric", "Raw P10 USD", "Raw P50 USD", "Raw P90 USD"])
    for k in METRICS:
        b.append([k, *(bands[k][f"raw_p{p}"] for p in (10, 50, 90))])
    w.save(root / FILES[3])
    w.close()
    _write(
        root / RECEIPT,
        {
            "schema": "dutchbay.ann_c.joint_report_receipt.v1",
            "finance_eligible": False,
            "synthetic_only": True,
            "input_binding_sha256": digest,
            "run_manifest": manifest,
            "canonical_cohort_content_id": cohort,
            "joint_population_sha256": pop_pin,
            "n_trials": 2,
        },
    )
    return repin(root)


def test_valid_complete(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    kw = fixture(root)
    r = verify_joint_risk_parity(root, **kw)
    assert r.trials == 2 and r.population_cells == 14
    assert r.raw_json_band_values == r.raw_workbook_band_values == 9
    assert r.finance_eligible is False
    assert json.loads(r.to_json())["cohort_content_id"] == kw["expected_cohort"]


@pytest.mark.parametrize(
    ("kind", "match"),
    [
        ("band", "raw P10"),
        ("missing_band", "metric inventory"),
        ("bad_level", "level inventory"),
        ("trial_hold", "trial not held"),
        ("source_pin", "source identity"),
        ("trial_bool", "trial identity"),
        ("scope", "not held synthetic"),
        ("iterations", "trial count"),
    ],
)
def test_rehashed_json_mismatch(tmp_path: Path, kind: str, match: str) -> None:
    root = tmp_path.resolve() / "out"
    kw = fixture(root)
    p = root / FILES[0]
    d = json.loads(p.read_bytes())
    mc = d["mc"]
    if kind == "band":
        mc["bands"][METRICS[0]]["raw_p10"] += 20
    elif kind == "missing_band":
        del mc["bands"][METRICS[0]]
    elif kind == "bad_level":
        del mc["bands"][METRICS[0]]["raw_p50"]
    elif kind == "trial_hold":
        mc["trial_receipts"][0]["finance_eligible"] = True
    elif kind == "source_pin":
        mc["trial_receipts"][0]["funding"]["register_sha256"] = "d" * 64
    elif kind == "trial_bool":
        mc["trial_receipts"][0]["trial_index"] = False
    elif kind == "scope":
        d["synthetic_only"] = False
    elif kind == "iterations":
        mc["iterations"] = 3
    _write(p, d)
    kw = repin(root)
    # Prove existing receipt verifier authenticates the bytes but does not enforce these semantic checks.
    assert verify_joint_ann_report(root, **kw)["n_trials"] == 2
    with pytest.raises(ArtifactReceiptError, match=match):
        verify_joint_risk_parity(root, **kw)


@pytest.mark.parametrize(
    ("sheet", "cell", "value", "match"),
    [
        ("Joint MC population", "A3", 1, "population identity"),
        ("Joint MC population", "B3", 101.0, "workbook population"),
        ("Joint MC population", "E3", "d" * 64, "population identity"),
        ("Joint MC population", "A1", "bad", "HOLD notice"),
        ("Joint MC population", "B3", "=1+1", "nonliteral"),
        ("Joint MC population", "B2", "trial_index", "column inventory"),
        ("Joint MC bands", "B3", 111.0, "workbook raw band"),
        ("Joint MC bands", "B2", "P90", "band header"),
        ("Joint MC bands", "A3", "unknown", "band metric"),
    ],
)
def test_rehashed_workbook_mismatch(
    tmp_path: Path, sheet: str, cell: str, value: Any, match: str
) -> None:
    root = tmp_path.resolve() / "out"
    fixture(root)
    p = root / FILES[3]
    w = load_workbook(p)
    w[sheet][cell] = value
    w.save(p)
    w.close()
    kw = repin(root)
    assert verify_joint_ann_report(root, **kw)["n_trials"] == 2
    with pytest.raises(ArtifactReceiptError, match=match):
        verify_joint_risk_parity(root, **kw)


def test_wrong_pin_and_unpinned_tamper(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    kw = fixture(root)
    with pytest.raises(ArtifactReceiptError, match="receipt digest"):
        verify_joint_risk_parity(root, **(kw | {"trusted_receipt_sha256": "0" * 64}))
    (root / FILES[1]).write_text("changed")
    with pytest.raises(ArtifactReceiptError, match="artifact digest"):
        verify_joint_risk_parity(root, **kw)


def test_extra_file(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "out"
    kw = fixture(root)
    (root / "extra").write_text("extra")
    with pytest.raises(ArtifactReceiptError, match="inventory mismatch"):
        verify_joint_risk_parity(root, **kw)


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path.resolve() / "out"
    kw = fixture(root)
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_joint_risk_parity",
            "--root",
            str(root),
            "--trusted-receipt-sha256",
            kw["trusted_receipt_sha256"],
            "--expected-binding-sha256",
            kw["expected_binding_sha256"],
            "--expected-cohort",
            kw["expected_cohort"],
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["finance_eligible"] is False
