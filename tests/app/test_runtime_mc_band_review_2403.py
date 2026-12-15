from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from analytics.run_manifest import config_sha256
from scripts.runtime_mc_band_review import ReviewPins, main, review_mc_bands
from scripts.verify_native_artifact_receipt import ArtifactReceiptError


def fixture(tmp_path: Path, defect: str = "") -> tuple[Path, ReviewPins]:
    cfg: dict[str, Any] = {
        "project": {"cf": 0.4, "edge": 0.0, "bad": True},
        "fx": {"start_lkr_per_usd": 300},
        "monte_carlo": {
            "n_scenarios": 123,
            "parameters": [
                {"name": "project.cf", "low": 0.2, "high": 0.3},
                {"name": "project.edge", "low": 0, "high": 1},
                {"name": "missing", "low": 0, "high": 1},
                {"name": "project.bad", "low": 0, "high": 1},
                {"name": "fx.start_lkr_per_usd", "distribution": "fx_calibrated"},
            ],
        },
    }
    ps = cfg["monte_carlo"]["parameters"]
    if defect == "duplicate":
        ps.append(ps[0].copy())
    elif defect == "reverse":
        ps[0]["low"] = 0.6
    elif defect == "implicit":
        del ps[0]["low"]
    elif defect == "boolean":
        ps[0]["low"] = False
    elif defect == "string":
        ps[0]["low"] = "0.1"
    elif defect == "shape":
        ps[0]["distribution"] = "unavailable"
    elif defect == "ambiguous":
        ps[0].update(distribution="uniform", kind="uniform")
    elif defect == "fxbound":
        ps[-1]["low"] = 0
    elif defect == "fxsource":
        ps[0]["name"] = "fx.annual_depr"
    elif defect == "alias":
        cfg["monte_carlo"]["params"] = ps.copy()
    h = config_sha256(cfg)
    summary = {
        "status": "success",
        "scenario_result": {"config": cfg},
        "run_manifest": {"config_sha256": h},
    }
    if defect == "failed":
        summary["status"] = "failure"
    if defect == "manifest":
        summary["run_manifest"]["config_sha256"] = "0" * 64
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(summary))
    return path, ReviewPins(
        summary_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        resolved_config_sha256=h,
    )


def test_review(tmp_path: Path) -> None:
    path, pins = fixture(tmp_path)
    r = review_mc_bands(path, pins=pins)
    assert [x["disposition"] for x in r["parameters"]] == [
        "REVISE_RECONFIRM",
        "WITHIN_AUTHORED_BAND",
        "UNRESOLVED_DRIVER",
        "NONNUMERIC_BASE",
        "FX_TRANSFORM_REQUIRES_SEPARATE_QUALIFICATION",
    ]
    assert r["base_outside_bounds"] == ["project.cf"]
    assert r["parameters"][-1]["authored_band"] is None
    assert r["range_changes"] == r["effective_values_admitted"] == 0
    assert (
        r["trial_execution_established"]
        is r["fx_population_binding_established"]
        is False
    )
    assert r["release"] == "HOLD"


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("duplicate", "duplicate"),
        ("reverse", "well-ordered"),
        ("implicit", "explicit finite"),
        ("boolean", "explicit finite"),
        ("string", "explicit finite"),
        ("shape", "unsupported distribution"),
        ("ambiguous", "ambiguous distribution"),
        ("fxbound", "not an authored"),
        ("fxsource", "must declare"),
        ("alias", "explicit parameter list"),
        ("failed", "unsuccessful"),
        ("manifest", "resolved config digest"),
    ],
)
def test_refuse(tmp_path: Path, defect: str, message: str) -> None:
    path, pins = fixture(tmp_path, defect)
    with pytest.raises((ArtifactReceiptError, ValueError), match=message):
        review_mc_bands(path, pins=pins)


def test_digest(tmp_path: Path) -> None:
    path, pins = fixture(tmp_path)
    path.write_text("{}")
    with pytest.raises(ArtifactReceiptError, match="summary digest"):
        review_mc_bands(path, pins=pins)


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, pins = fixture(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [
            "runtime_mc_band_review",
            "--summary",
            str(path),
            "--summary-sha256",
            pins.summary_sha256,
            "--resolved-config-sha256",
            pins.resolved_config_sha256,
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["release"] == "HOLD"
