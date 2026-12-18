"""Run intake questionnaire checked on every ``run_full_pipeline_v14.py`` run (#2541)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.run_intake import (
    build_intake_record,
    load_intake_catalog,
    synthetic_submission,
)
from tests.app.test_pipeline_native_receipt_2170 import _cli

ROOT = Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"
LENDER_PATH = str(ROOT / "scenarios" / LENDER)


def _record(tmp_path: Path, scenario_file: str | None = LENDER, **answers: Any) -> Path:
    cat = load_intake_catalog()
    sub = synthetic_submission(cat, scenario_file)
    for fid, answer in answers.items():
        sub["answers"][fid] = answer
    config = yaml.safe_load(Path(LENDER_PATH).read_text(encoding="utf-8"))
    record = build_intake_record(sub, catalog=cat, scenario_config=config)
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _status(block: Any, config: str = LENDER_PATH) -> dict[str, Any]:
    return rfp._run_intake_status(OmegaConf.create({"run_intake": block}), config)


def test_conf_default_reports_not_submitted() -> None:
    conf = OmegaConf.load(ROOT / "conf" / "run_full_pipeline_v14.yaml")
    assert OmegaConf.to_container(conf.run_intake) == {
        "record": None,
        "required": False,
    }
    for cfg in (OmegaConf.create({}), conf):
        status = rfp._run_intake_status(cfg, LENDER_PATH)
        assert status["status"] == "not_submitted"
        assert status["catalog_sha256"] == load_intake_catalog().sha256
        assert "scripts/run_intake.py render" in status["how"]
        assert status["applied"] is False and status["finance_eligible"] is False


def test_required_refuses_a_run_without_record() -> None:
    with pytest.raises(ValueError, match="required is true"):
        _status({"record": None, "required": True})


def test_submitted_record_is_reported_not_applied(tmp_path: Path) -> None:
    path = _record(
        tmp_path,
        **{
            "group_cash.vat_recovery_fx": {"status": "from_scenario", "value": 333.79},
            "group_cash.valuation_year": {"status": "provided", "value": 2026},
        },
    )
    record = json.loads(path.read_text(encoding="utf-8"))
    status = _status({"record": str(path), "required": True})
    assert status["status"] == "submitted"
    assert status["record_sha256"] == record["record_sha256"]
    assert status["scenario"] == {"mode": "existing", "file": LENDER}
    assert status["counts"]["from_scenario"] == 1
    assert status["counts"]["provided"] == 1
    assert status["deferred_answers"] == ["group_cash.valuation_year"]
    assert status["scenario_physical_applied"] == []
    assert status["applied"] is False and status["finance_eligible"] is False


def test_scenario_physical_era5_applies_on_pipeline_path(tmp_path: Path) -> None:
    path = _record(
        tmp_path,
        **{"wind_era5.alpha_min": {"status": "provided", "value": 0.06}},
    )
    patched, applied = rfp._apply_run_intake_scenario_physical(LENDER_PATH, str(path))
    assert applied == ["wind_era5.alpha_min"]
    assert patched != LENDER_PATH
    loaded = yaml.safe_load(Path(patched).read_text(encoding="utf-8"))
    assert loaded["resource"]["era5"]["alpha_min"] == 0.06
    Path(patched).unlink(missing_ok=True)


def test_new_scenario_record_is_accepted_for_any_file(tmp_path: Path) -> None:
    path = _record(tmp_path, scenario_file=None)
    assert _status({"record": str(path)})["scenario"] == {"mode": "new"}


def test_refusals(tmp_path: Path) -> None:
    good = _record(tmp_path)
    tampered = tmp_path / "tampered.json"
    body = json.loads(good.read_text(encoding="utf-8"))
    body["answers"]["mc_bounds.tower"]["value"] = [0.95, 1.05]
    tampered.write_text(json.dumps(body), encoding="utf-8")
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    other = tmp_path / "other.yaml"
    config = yaml.safe_load(Path(LENDER_PATH).read_text(encoding="utf-8"))
    config["fx"]["start_lkr_per_usd"] = 300.0
    (tmp_path / LENDER).write_text(yaml.safe_dump(config), encoding="utf-8")
    from_scenario = _record(
        tmp_path,
        **{"group_cash.vat_recovery_fx": {"status": "from_scenario", "value": 333.79}},
    )
    refused: dict[str, tuple[Any, str]] = {
        "mapping": ("record.json", LENDER_PATH),
        "unknown key": ({"record": None, "extra": 1}, LENDER_PATH),
        "true or false": ({"required": "yes"}, LENDER_PATH),
        "non-empty path": ({"record": " "}, LENDER_PATH),
        "absolute path": ({"record": "record.json"}, LENDER_PATH),
        "readable JSON": ({"record": str(tmp_path / "bad.json")}, LENDER_PATH),
        "JSON object": ({"record": str(tmp_path / "list.json")}, LENDER_PATH),
        "not intact": ({"record": str(tampered)}, LENDER_PATH),
        "made for scenario": ({"record": str(good)}, str(other)),
        "no longer match": (
            {"record": str(from_scenario)},
            str(tmp_path / LENDER),
        ),
    }
    for match, (block, config_path) in refused.items():
        with pytest.raises(ValueError, match=match):
            _status(block, config_path)


def test_cli_reports_intake_on_every_run(tmp_path: Path) -> None:
    code, result = _cli()
    assert code == 0, result
    assert result["run_intake"]["status"] == "not_submitted"
    code, result = _cli("run_intake.required=true")
    assert code == 1
    assert "required is true" in result["error"]
