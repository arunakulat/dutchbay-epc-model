"""Real unstubbed integration tests for internal risk-debt, joint-SPV, and shared-BESS emitters."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from omegaconf import OmegaConf

from analytics.contracts_v14 import CovenantConstraint
from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.mc.risk_constrained_debt import replay_native_schedule
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.jobs.analysis_runner import default_analysis
from app.reports.joint_spv_emit import run_internal_joint_spv
from app.reports.risk_debt_emit import _parse_constraints, _run_model_risk_debt
from app.reports.shared_bess_emit import run_internal_shared_bess
from finance.debt.committed_schedule import (
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
)
from tests.analytics.test_shared_bess_ledger_2021 import hourly_inputs

SCENARIO_PATH = "scenarios/dutchbay_lendercase_2025Q4.yaml"


def _manifest_sha256() -> str:
    from analytics.evaluation_v14 import evaluated_scenario_config

    return config_sha256(evaluated_scenario_config(load_scenario_config(SCENARIO_PATH)))


def _assert_manifest_parity(
    directory: Path, expected_receipt: str
) -> dict[str, object]:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["receipt_sha256"] == expected_receipt
    assert manifest["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    files = manifest["files"]
    assert isinstance(files, dict) and files
    for name, digest in files.items():
        target = directory / name
        assert target.exists(), f"missing manifest file {name}"
        assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    return manifest


def test_risk_debt_emitter_writes_annexures_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    """_run_model_risk_debt evaluates selection + holdout and writes verified annexures."""
    dist_digest = "a" * 64
    req_path = tmp_path / "risk_request.json"
    req_path.write_text(
        json.dumps(
            {
                "dscr_floor": 1.15,
                "risk_cap": {"numerator": 1, "denominator": 2},
                "confidence": 0.90,
                "alternatives": [
                    {"key": "g50", "maximum_gearing": 0.50},
                ],
                "cohort": {
                    "columns": [
                        {
                            "name": "project.capacity_factor",
                            "unit": "fraction",
                            "transformation": "realized",
                        }
                    ],
                    "rows": [
                        {"identity": "sel-1", "drivers": [0.33]},
                        {"identity": "sel-2", "drivers": [0.35]},
                    ],
                    "distribution_digest": dist_digest,
                    "stream_identity": "stream-sel",
                    "sampling_design": "iid",
                },
                "holdout": {
                    "columns": [
                        {
                            "name": "project.capacity_factor",
                            "unit": "fraction",
                            "transformation": "realized",
                        }
                    ],
                    "rows": [
                        {"identity": "ho-1", "drivers": [0.32]},
                        {"identity": "ho-2", "drivers": [0.34]},
                    ],
                    "distribution_digest": dist_digest,
                    "stream_identity": "stream-ho",
                    "sampling_design": "iid",
                },
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "risk_debt_out"
    constraints = _parse_constraints(
        OmegaConf.create([{"key": "llcr", "minimum": 1.0, "maximum": None}])
    )
    assert constraints == [CovenantConstraint(key="llcr", minimum=1.0, maximum=None)]

    payload = _run_model_risk_debt(
        SCENARIO_PATH,
        str(req_path),
        constraints,
        out_dir,
        expected_manifest_config_sha256=_manifest_sha256(),
    )
    assert (
        payload["financing_basis"]
        == "committed_model_usd_equivalent_not_authenticated_native"
    )
    assert payload["selected"]["key"] == "g50"
    assert payload["holdout"]["score"]["key"] == payload["selected"]["key"]
    assert payload["internal_annexures"] == str(out_dir)

    manifest = _assert_manifest_parity(out_dir, payload["receipt_sha256"])
    files = manifest["files"]
    assert "risk-debt.xlsx" in files
    assert "risk-debt-casper.json" in files
    assert any(name.endswith(".pdf") for name in files)
    assert any(name.endswith(".html") for name in files)

    with pytest.raises(FileExistsError):
        _run_model_risk_debt(
            SCENARIO_PATH,
            str(req_path),
            constraints,
            out_dir,
            expected_manifest_config_sha256=_manifest_sha256(),
        )


def _write_joint_request(path: Path) -> None:
    cfg = load_scenario_config(SCENARIO_PATH)
    digest = resolved_config_sha256(cfg)
    path.write_text(
        json.dumps(
            {
                "config_b": SCENARIO_PATH,
                "columns": [
                    {
                        "name": "cf",
                        "owner": "shared",
                        "unit": "fraction",
                        "transformation": "realized",
                        "source": "synthetic",
                    }
                ],
                "bindings": [
                    {
                        "entity": "A",
                        "scenario_digest": digest,
                        "fields": [["project.capacity_factor", "cf"]],
                    },
                    {
                        "entity": "B",
                        "scenario_digest": digest,
                        "fields": [["project.capacity_factor", "cf"]],
                    },
                ],
                "fields": [
                    {
                        "entity": e,
                        "path": "project.capacity_factor",
                        "unit": "fraction",
                        "lower": 0.28,
                        "upper": 0.38,
                    }
                    for e in ("A", "B")
                ],
                "rows": [[0.33], [0.35]],
                "source": "declared synthetic joint matrix",
                "floor_a": 1.10,
                "floor_b": 1.10,
                "dependence": None,
            }
        ),
        encoding="utf-8",
    )


def test_joint_spv_emitter_writes_annexures_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    """run_internal_joint_spv evaluates paired screening and writes verified annexures."""
    req_path = tmp_path / "joint_request.json"
    _write_joint_request(req_path)
    out_dir = tmp_path / "joint_spv_out"

    summary = run_internal_joint_spv(
        SCENARIO_PATH,
        str(req_path),
        out_dir,
        expected_manifest_config_sha256=_manifest_sha256(),
    )
    assert summary["basis"] == "committed_model_usd_equivalent"
    assert summary["directory"] == str(out_dir)

    manifest = _assert_manifest_parity(out_dir, summary["receipt_sha256"])
    files = manifest["files"]
    assert "joint-spv-casper.json" in files
    assert any(name.endswith(".pdf") for name in files)
    assert any(name.endswith(".html") for name in files)

    with pytest.raises(FileExistsError):
        run_internal_joint_spv(
            SCENARIO_PATH,
            str(req_path),
            out_dir,
            expected_manifest_config_sha256=_manifest_sha256(),
        )


def _write_shared_bess_request(path: Path) -> None:
    n = 8760
    data = hourly_inputs(n).model_dump()
    start = datetime(2027, 1, 1, tzinfo=timezone.utc)
    data["timestamps_utc"] = [
        (start + timedelta(hours=i)).isoformat() for i in range(n)
    ]
    data["wind_generation_mwh"] = [0.0] * n
    data["solar_generation_mwh"] = [0.0] * n
    data["charge_source"] = ["grid" if i % 2 == 0 else "none" for i in range(n)]
    path.write_text(
        json.dumps(
            {
                "asset_identity": "external_storage",
                "dispatch": data,
                "reserves": [
                    {
                        "firming_dc_mwh": "1",
                        "frequency_dc_mwh": "1",
                        "absorption_dc_mwh": "1",
                    }
                    for _ in range(n)
                ],
                "terms": {
                    "source": "synthetic",
                    "currency": "LKR",
                    "model": "energy_tariff",
                    "export_rate": "45",
                    "grid_charge_rate": "10",
                    "renewable_charge_rate": "0",
                    "revenue_a_bps": 3000,
                    "charge_a_bps": 7000,
                },
                "external_costs": [],
                "operating_year": None,
                "benchmark": None,
            }
        ),
        encoding="utf-8",
    )


def test_shared_bess_emitter_with_and_without_integrated_portfolio(
    tmp_path: Path,
) -> None:
    """run_internal_shared_bess writes shared-BESS and integrated-portfolio annexures."""
    bess_req = tmp_path / "bess_request.json"
    _write_shared_bess_request(bess_req)
    standalone_dir = tmp_path / "bess_standalone"

    standalone = run_internal_shared_bess(
        SCENARIO_PATH,
        str(bess_req),
        standalone_dir,
        expected_manifest_config_sha256=_manifest_sha256(),
    )
    assert "integrated_portfolio_receipt_sha256" not in standalone
    standalone_manifest = _assert_manifest_parity(
        standalone_dir, standalone["receipt_sha256"]
    )
    assert "shared-bess-casper.json" in standalone_manifest["files"]

    joint_req = tmp_path / "joint_request.json"
    _write_joint_request(joint_req)
    integrated_req = tmp_path / "integrated_request.json"
    integrated_req.write_text(
        json.dumps(
            {
                "joint_request": str(joint_req),
                "calendar_years": [2027],
                "declared_nonoverlap": True,
                "alternatives": [{"key": "g65", "maximum_gearing": 0.65}],
                "risk_cap": {"numerator": 1, "denominator": 2},
            }
        ),
        encoding="utf-8",
    )
    integrated_dir = tmp_path / "bess_integrated"
    integrated = run_internal_shared_bess(
        SCENARIO_PATH,
        str(bess_req),
        integrated_dir,
        expected_manifest_config_sha256=_manifest_sha256(),
        integrated_request_path=str(integrated_req),
    )
    assert len(integrated["integrated_portfolio_receipt_sha256"]) == 64
    integrated_manifest = _assert_manifest_parity(
        integrated_dir, integrated["receipt_sha256"]
    )
    assert "integrated/integrated-casper.json" in integrated_manifest["files"]
    assert "integrated/integrated-portfolio.pdf" in integrated_manifest["files"]
    assert "shared-bess-casper.json" in integrated_manifest["files"]

    with pytest.raises(FileExistsError):
        run_internal_shared_bess(
            SCENARIO_PATH,
            str(bess_req),
            integrated_dir,
            expected_manifest_config_sha256=_manifest_sha256(),
        )


def test_replay_native_schedule_unconditionally_refuses_hedged_fx() -> None:
    """replay_native_schedule refuses nonzero hedge_ratio even with empty adjustments."""
    cfg = load_scenario_config(SCENARIO_PATH)
    cfg.setdefault("fx", {})["hedge_ratio"] = 0.25
    schedule = NativeFinancingSchedule(
        periods=(NativeCalendarPeriod(0, date(2027, 1, 1), date(2027, 12, 31), 1),),
        tranches=(NativeTranche("t1", "LKR", "fixed_lkr"),),
        expected_events=(NativeEventKey(0, date(2027, 6, 30), "t1"),),
        payments=(
            NativePayment(
                NativeEventKey(0, date(2027, 6, 30), "t1"),
                1000,
                500,
                500,
                0,
                0,
                0,
            ),
        ),
        calendar_source_reference="test",
    )
    with pytest.raises(ValueError, match="FX hedge not admitted"):
        replay_native_schedule(
            cfg,
            schedule,
            overrides={},
            fx_by_date={},
            operating_adjustments=(),
        )


def test_analysis_runner_blocks_internal_risk_debt_annexure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Web job runner refuses internal_risk_debt_annexure in engine_result."""

    class _FakeMC:
        def model_dump(self) -> dict[str, object]:
            return {
                "metadata": {},
                "internal_risk_debt_annexure": {"receipt_sha256": "a" * 64},
            }

    monkeypatch.setattr(
        "app.jobs.analysis_runner.run_monte_carlo_analysis",
        lambda *args, **kwargs: _FakeMC(),
    )
    req = SimpleNamespace(
        analysis_type="mc",
        n_trials=10,
        seed=42,
    )
    with pytest.raises(ValueError, match="internal fixed-financing metadata"):
        default_analysis(req, {"monte_carlo": {}}, lambda *_: None)
