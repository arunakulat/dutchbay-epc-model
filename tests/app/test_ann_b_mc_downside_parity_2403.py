from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import load_workbook

from analytics.mc.report_population import cohort_content_id
from analytics.run_manifest import config_sha256
from app.reports.ann_c_joint_emit import (
    FILES,
    RECEIPT,
    emit_joint_ann_report,
    verify_joint_ann_report,
)
from scripts.ann_b_mc_downside_parity import main, verify_mc_downside_parity
from scripts.verify_native_artifact_receipt import ArtifactReceiptError
from tests.analytics.test_ann_c_joint_mc_2249 import case


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repin(root: Path, floor: float) -> dict[str, Any]:
    p = root / RECEIPT
    rec = json.loads(p.read_bytes())
    rec["files"] = {name: _sha(root / name) for name in FILES}
    p.write_text(json.dumps(rec, sort_keys=True))
    return {
        "trusted_receipt_sha256": _sha(p),
        "expected_binding_sha256": rec["input_binding_sha256"],
        "expected_cohort": rec["canonical_cohort_content_id"],
        "expected_dscr_floor": floor,
    }


@pytest.fixture(scope="module")
def canonical_bundle(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, float]:
    cfg, plan = case()
    root = tmp_path_factory.mktemp("joint-downside").resolve() / "report"
    emit_joint_ann_report(cfg, plan, root, n_trials=4, seed=2249)
    return root, float(cfg["constraints"]["min_dscr_covenant"])


@pytest.fixture
def bundle(
    tmp_path: Path, canonical_bundle: tuple[Path, float]
) -> tuple[Path, dict[str, Any]]:
    source, floor = canonical_bundle
    root = tmp_path.resolve() / "out"
    shutil.copytree(source, root)
    return root, repin(root, floor)


def test_actual_producer(bundle: tuple[Path, dict[str, Any]]) -> None:
    root, pins = bundle
    result = verify_mc_downside_parity(root, **pins)
    assert (
        result.trials == 4
        and result.risk_cells == 105
        and result.run_disclosure_cells == 4
    )
    assert len(result.scoped_vectors) == 5 and result.finance_eligible is False


@pytest.mark.parametrize(
    ("sheet", "cell", "value", "message"),
    [
        ("MC_Risk", "C5", 999.0, "P90"),
        ("MC_Risk", "D5", 999.0, "P95"),
        ("MC_Risk", "F5", 999.0, "std"),
        ("MC_Risk", "G5", 3, "defined_trials"),
        ("MC_Risk", "N5", "raw", "percentile_direction"),
        ("MC_Risk", "O5", 1, "defined_toy_count"),
        ("MC_Risk", "E6", 0.123, "mean"),
        ("MC_Risk", "B6", 1, "P50"),
        ("MC_Risk", "B5", "=1+1", "nonliteral"),
        ("MC_Risk", "A2", "wrong convention", "convention"),
        ("MC_Risk", "A5", "fake metric", "census"),
    ],
)
def test_rehashed_risk_mismatch(
    bundle: tuple[Path, dict[str, Any]], sheet: str, cell: str, value: Any, message: str
) -> None:
    root, pins = bundle
    path = root / FILES[3]
    book = load_workbook(path)
    book[sheet][cell] = value
    book.save(path)
    book.close()
    pins = repin(root, pins["expected_dscr_floor"])
    assert (
        verify_joint_ann_report(
            root, **{k: v for k, v in pins.items() if k != "expected_dscr_floor"}
        )["n_trials"]
        == 4
    )
    with pytest.raises(ArtifactReceiptError, match=message):
        verify_mc_downside_parity(root, **pins)


@pytest.mark.parametrize(
    "field", ["iterations", "dscr_floor", "failed_iterations", "toy_fallback_count"]
)
def test_rehashed_run_disclosure(
    bundle: tuple[Path, dict[str, Any]], field: str
) -> None:
    root, pins = bundle
    path = root / FILES[3]
    book = load_workbook(path)
    for row in book["MC_Population"].iter_rows():
        if row[0].value == "Run" and row[1].value == field:
            row[2].value = 999
            break
    else:
        pytest.fail("missing fixture disclosure")
    book.save(path)
    book.close()
    with pytest.raises(ArtifactReceiptError, match=field):
        verify_mc_downside_parity(root, **repin(root, pins["expected_dscr_floor"]))


def test_rebound_undefined_irr_refuses(bundle: tuple[Path, dict[str, Any]]) -> None:
    root, pins = bundle
    p = root / FILES[0]
    data = json.loads(p.read_bytes())
    mc = data["mc"]
    mc["native_trials"]["project_irr"][0] = None
    new = cohort_content_id(
        SimpleNamespace(
            trials=mc["native_trials"], iterations=4, metadata={"toy_fallback_count": 0}
        )
    )
    mc["canonical_cohort_content_id"] = new
    pop = config_sha256({"cohort": new, "joint_population": mc["joint_population"]})
    mc["joint_population_sha256"] = pop
    p.write_text(json.dumps(data))
    r = root / RECEIPT
    rec = json.loads(r.read_bytes())
    rec["canonical_cohort_content_id"] = new
    rec["joint_population_sha256"] = pop
    r.write_text(json.dumps(rec))
    pins = repin(root, pins["expected_dscr_floor"])
    with pytest.raises(ArtifactReceiptError, match="project_irr"):
        verify_mc_downside_parity(root, **pins)


def test_explicit_wrong_floor(bundle: tuple[Path, dict[str, Any]]) -> None:
    root, pins = bundle
    with pytest.raises(ArtifactReceiptError, match="census"):
        verify_mc_downside_parity(
            root, **(pins | {"expected_dscr_floor": pins["expected_dscr_floor"] + 0.1})
        )
    with pytest.raises(ArtifactReceiptError, match="positive"):
        verify_mc_downside_parity(root, **(pins | {"expected_dscr_floor": 0.0}))
    with pytest.raises(ArtifactReceiptError, match="invalid numeric"):
        verify_mc_downside_parity(root, **(pins | {"expected_dscr_floor": True}))


def test_cli(
    bundle: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, pins = bundle
    monkeypatch.setattr(
        "sys.argv",
        [
            "ann_b_mc_downside_parity",
            "--root",
            str(root),
            "--trusted-receipt-sha256",
            pins["trusted_receipt_sha256"],
            "--expected-binding-sha256",
            pins["expected_binding_sha256"],
            "--expected-cohort",
            pins["expected_cohort"],
            "--expected-dscr-floor",
            str(pins["expected_dscr_floor"]),
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["finance_eligible"] is False
