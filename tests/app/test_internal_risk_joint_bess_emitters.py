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
from app.reports.risk_debt_emit import parse_constraints, run_model_risk_debt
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


def _assert_pdf(path: Path) -> None:
    assert path.read_bytes().startswith(b"%PDF-")


def _assert_sheet(path: Path, name: str) -> None:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        assert name in wb.sheetnames
    finally:
        wb.close()


def _assert_manifest_parity(
    directory: Path,
    expected_receipt: str,
    expected_files: set[str] | None = None,
) -> dict[str, object]:
    if expected_files is not None:
        assert {p.name for p in directory.iterdir()} == expected_files
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["receipt_sha256"] == expected_receipt
    assert manifest["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    files = manifest["files"]
    assert isinstance(files, dict) and files
    for name, digest in files.items():
        target = directory / name
        assert target.exists(), f"missing manifest file {name}"
        assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    if expected_files is not None:
        flat = {n for n in expected_files if (directory / n).is_file()}
        assert {n for n in files if "/" not in n} == flat - {"manifest.json"}
    return manifest


def test_risk_debt_emitter_writes_annexures_and_refuses_overwrite(
    tmp_path: Path,
) -> None:
    """run_model_risk_debt evaluates selection + holdout and writes verified annexures."""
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
    constraints = parse_constraints(
        OmegaConf.create([{"key": "llcr", "minimum": 1.0, "maximum": None}])
    )
    assert constraints == [CovenantConstraint(key="llcr", minimum=1.0, maximum=None)]

    payload = run_model_risk_debt(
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

    manifest = _assert_manifest_parity(
        out_dir,
        payload["receipt_sha256"],
        {
            "risk-debt.xlsx",
            "risk-debt-casper.json",
            "risk-debt.html",
            "risk-debt.pdf",
            "manifest.json",
        },
    )
    _assert_pdf(out_dir / "risk-debt.pdf")
    files = manifest["files"]
    assert "risk-debt.xlsx" in files
    assert "risk-debt-casper.json" in files
    assert any(name.endswith(".pdf") for name in files)
    assert any(name.endswith(".html") for name in files)

    with pytest.raises(FileExistsError):
        run_model_risk_debt(
            SCENARIO_PATH,
            str(req_path),
            constraints,
            out_dir,
            expected_manifest_config_sha256=_manifest_sha256(),
        )
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run_model_risk_debt(
            SCENARIO_PATH,
            str(req_path),
            constraints,
            tmp_path / "risk_bad",
            expected_manifest_config_sha256="0" * 64,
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

    manifest = _assert_manifest_parity(
        out_dir,
        summary["receipt_sha256"],
        {
            "joint-spv.xlsx",
            "joint-spv.json",
            "joint-spv-casper.json",
            "joint-spv.html",
            "joint-spv.pdf",
            "manifest.json",
        },
    )
    _assert_pdf(out_dir / "joint-spv.pdf")
    _assert_sheet(out_dir / "joint-spv.xlsx", "JointSPV")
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
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run_internal_joint_spv(
            SCENARIO_PATH,
            str(req_path),
            tmp_path / "joint_bad",
            expected_manifest_config_sha256="0" * 64,
        )


def _write_shared_bess_request(path: Path, *, hours: int = 8760) -> None:
    n = hours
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
    bess_req_short = tmp_path / "bess_request_24h.json"
    _write_shared_bess_request(bess_req_short, hours=24)
    standalone_dir = tmp_path / "bess_standalone"

    standalone = run_internal_shared_bess(
        SCENARIO_PATH,
        str(bess_req_short),
        standalone_dir,
        expected_manifest_config_sha256=_manifest_sha256(),
    )
    assert "integrated_portfolio_receipt_sha256" not in standalone
    standalone_manifest = _assert_manifest_parity(
        standalone_dir,
        standalone["receipt_sha256"],
        {
            "shared-bess.xlsx",
            "shared-bess.json",
            "shared-bess-casper.json",
            "shared-bess.html",
            "shared-bess.pdf",
            "manifest.json",
        },
    )
    _assert_pdf(standalone_dir / "shared-bess.pdf")
    _assert_sheet(standalone_dir / "shared-bess.xlsx", "SharedBESS")
    assert "shared-bess-casper.json" in standalone_manifest["files"]

    bess_req = tmp_path / "bess_request.json"
    _write_shared_bess_request(bess_req, hours=8760)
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
        integrated_dir,
        integrated["receipt_sha256"],
        {
            *{
                "shared-bess.xlsx",
                "shared-bess.json",
                "shared-bess-casper.json",
                "shared-bess.html",
                "shared-bess.pdf",
                "manifest.json",
            },
            "integrated",
        },
    )
    _assert_pdf(integrated_dir / "shared-bess.pdf")
    _assert_pdf(integrated_dir / "integrated" / "integrated-portfolio.pdf")
    assert "integrated/integrated-casper.json" in integrated_manifest["files"]
    assert "integrated/integrated-portfolio.pdf" in integrated_manifest["files"]
    assert "shared-bess-casper.json" in integrated_manifest["files"]
    import openpyxl

    from analytics.hub_height_joint_risk import canonical_receipt_sha256

    sub = integrated_dir / "integrated"
    full = json.loads((sub / "integrated-portfolio.json").read_text(encoding="utf-8"))
    identity = full["receipt_sha256"]
    assert identity == canonical_receipt_sha256(full)
    assert identity == integrated["integrated_portfolio_receipt_sha256"]
    assert identity == integrated_manifest["integrated_portfolio_receipt_sha256"]
    paired = full["paired"]
    assert paired["receipt_sha256"] == canonical_receipt_sha256(paired)
    casper = json.loads((sub / "integrated-casper.json").read_text(encoding="utf-8"))
    summary = casper["metadata"]["internal_integrated_portfolio"]
    assert summary["receipt_sha256"] == identity
    assert summary["paired_receipt_sha256"] == paired["receipt_sha256"]
    assert summary["population_identity"] == full["population_identity"]
    assert summary["entity_a_cohort_digest"] == full["entity_a_cohort_digest"]
    for file, sheet, digest in (
        ("integrated-portfolio.xlsx", "Integrated", identity),
        ("joint-spv.xlsx", "JointSPV", paired["receipt_sha256"]),
    ):
        workbook = openpyxl.load_workbook(sub / file, read_only=True, data_only=True)
        try:
            values = {
                r[0]: r[1]
                for r in workbook[sheet].iter_rows(values_only=True)
                if len(r) > 1
            }
            assert values["receipt_sha256"] == digest
            assert values["population_identity"] == full["population_identity"]
        finally:
            workbook.close()
    assert identity in (sub / "integrated-portfolio.html").read_text(encoding="utf-8")
    manifest_files = integrated_manifest["files"]
    assert isinstance(manifest_files, dict)
    assert set(manifest_files) == {
        p.relative_to(integrated_dir).as_posix()
        for p in integrated_dir.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }

    with pytest.raises(FileExistsError):
        run_internal_shared_bess(
            SCENARIO_PATH,
            str(bess_req_short),
            integrated_dir,
            expected_manifest_config_sha256=_manifest_sha256(),
        )
    with pytest.raises(ValueError, match="differs from pipeline manifest"):
        run_internal_shared_bess(
            SCENARIO_PATH,
            str(bess_req_short),
            tmp_path / "bess_bad",
            expected_manifest_config_sha256="0" * 64,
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


def test_unstubbed_pipeline_emit_joint_spv_and_shared_bess_error_and_manifest_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pipeline CLI runs the internal emitters through ``_run_emitter`` (#2039)."""
    import run_full_pipeline_v14 as rfp

    digest = _manifest_sha256()

    def _fake_engine(
        *, config: object, validation_mode: object, validation_modules: object
    ) -> dict[str, object]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "run_manifest": {"config_sha256": digest},
        }

    monkeypatch.setattr(rfp, "run_v14_pipeline", _fake_engine)

    def _cfg(name: str, **extra: object) -> object:
        return OmegaConf.create(
            {
                "config": SCENARIO_PATH,
                "validation_mode": "off",
                "validation_modules": None,
                "export_dir": str(tmp_path / name),
                "write_artifacts": True,
                "emit_all": False,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
                "emit_executive_workbook": False,
                **extra,
            }
        )

    # Error path: switched on without a request or annexure directory.
    with pytest.raises(SystemExit) as exc:
        rfp.cli.__wrapped__(_cfg("run_err", emit_shared_bess=True))
    assert exc.value.code == 1
    assert (
        "explicit shared BESS request and private directory required"
        in json.loads(capsys.readouterr().out)["error"]
    )

    # Success path: real manifest-bound execution through _run_emitter.
    req_path = tmp_path / "bess_req.json"
    _write_shared_bess_request(req_path, hours=24)
    annexure_dir = tmp_path / "bess_cli_out"
    rfp.cli.__wrapped__(
        _cfg(
            "run_ok",
            emit_shared_bess=True,
            shared_bess_request=str(req_path),
            shared_bess_annexure_dir=str(annexure_dir),
        )
    )
    ok_out = json.loads(capsys.readouterr().out)
    summary = ok_out["internal_shared_bess_annexure"]
    assert summary["directory"] == str(annexure_dir)
    _assert_manifest_parity(annexure_dir, summary["receipt_sha256"])
    receipt = ok_out["emitter_receipt"]["outcomes"]["emit_shared_bess"]
    assert receipt["actual_status"] == "succeeded"
    assert receipt["artifact_paths"] == [str(annexure_dir)]

    # Joint SPV error path.
    with pytest.raises(SystemExit) as exc2:
        rfp.cli.__wrapped__(_cfg("run_joint_err", emit_joint_spv=True))
    assert exc2.value.code == 1
    assert (
        "explicit joint SPV request and private directory required"
        in json.loads(capsys.readouterr().out)["error"]
    )

    # Joint SPV success path.
    joint_req = tmp_path / "joint_req.json"
    _write_joint_request(joint_req)
    joint_dir = tmp_path / "joint_cli_out"
    rfp.cli.__wrapped__(
        _cfg(
            "run_joint_ok",
            emit_joint_spv=True,
            joint_spv_request=str(joint_req),
            joint_spv_annexure_dir=str(joint_dir),
        )
    )
    joint_out = json.loads(capsys.readouterr().out)
    assert joint_out["internal_joint_spv_annexure"]["directory"] == str(joint_dir)
    joint_receipt = joint_out["emitter_receipt"]["outcomes"]["emit_joint_spv"]
    assert joint_receipt["actual_status"] == "succeeded"
    assert joint_receipt["artifact_paths"] == [str(joint_dir)]


def test_unstubbed_pipeline_risk_debt_and_project_accounting_return_artifact_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``_emit_risk_debt`` / ``_emit_project_accounting`` report non-empty artifact_paths."""
    import yaml

    import run_full_pipeline_v14 as rfp
    from tests.app.test_risk_debt_emit_2040 import _write_model_risk_request
    from tests.finance.test_project_accounting_schedules_2052 import (
        accounting_request,
        bridge_case,
    )

    state: dict[str, str] = {}

    def _fake_engine(
        *, config: object, validation_mode: object, validation_modules: object
    ) -> dict[str, object]:
        return {
            "status": "success",
            "kpis": {"project_irr": 0.1},
            "run_manifest": {"config_sha256": state["digest"]},
        }

    monkeypatch.setattr(rfp, "run_v14_pipeline", _fake_engine)

    def _cfg(name: str, config: str, **extra: object) -> object:
        return OmegaConf.create(
            {
                "config": config,
                "validation_mode": "off",
                "validation_modules": None,
                "export_dir": str(tmp_path / name),
                "write_artifacts": True,
                "emit_all": False,
                "wind_assessment_json": None,
                "wind_auto_orchestrate": False,
                "solar_assessment_json": None,
                "emit_executive_workbook": False,
                **extra,
            }
        )

    # Risk debt through _run_emitter.
    state["digest"] = _manifest_sha256()
    risk_req = _write_model_risk_request(tmp_path / "risk_req.json")
    risk_dir = tmp_path / "risk_cli_out"
    rfp.cli.__wrapped__(
        _cfg(
            "run_risk",
            SCENARIO_PATH,
            emit_risk_debt=True,
            risk_debt_request=str(risk_req),
            risk_debt_annexure_dir=str(risk_dir),
        )
    )
    risk_out = json.loads(capsys.readouterr().out)
    risk_receipt = risk_out["emitter_receipt"]["outcomes"]["emit_risk_debt"]
    assert risk_receipt["actual_status"] == "succeeded"
    assert risk_receipt["artifact_paths"] == [str(risk_dir)]
    assert risk_out["internal_risk_debt_annexure"]["directory"] == str(risk_dir)

    # Project accounting through _run_emitter.
    args = bridge_case()
    acct_cfg = args[0]
    request = accounting_request(acct_cfg, args)
    cfg_path = tmp_path / "scenario.yaml"
    cfg_path.write_text(yaml.safe_dump(acct_cfg, sort_keys=True), encoding="utf-8")
    acct_req = tmp_path / "acct_req.json"
    acct_req.write_text(json.dumps(request, sort_keys=True), encoding="utf-8")
    acct_dir = tmp_path / "acct_cli_out"
    state["digest"] = request["scenario_sha256"]
    rfp.cli.__wrapped__(
        _cfg(
            "run_acct",
            str(cfg_path),
            emit_project_accounting=True,
            project_accounting_request=str(acct_req),
            project_accounting_annexure_dir=str(acct_dir),
        )
    )
    acct_out = json.loads(capsys.readouterr().out)
    acct_receipt = acct_out["emitter_receipt"]["outcomes"]["emit_project_accounting"]
    assert acct_receipt["actual_status"] == "succeeded"
    assert acct_receipt["artifact_paths"] == [str(acct_dir)]
    assert acct_dir.is_dir() and (acct_dir / "manifest.json").exists()
