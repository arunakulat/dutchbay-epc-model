"""Hydra composition, execution-ledger parity & emit-all tests for CAMP-03F.

Covers ``analytics.hub_height_orchestration`` and ``conf/hub_height_orchestration.yaml``:
- Actual Hydra composition (zero argparse) & default-off parity
- Enabled-but-missing prerequisite refusal across typed opt-in stages
- Static module-role registry vs. actual execution-outcome receipt reconciliation
  (proving static registry count != executed count)
- Separation of finance ``emit_all`` (``plan_emitters``) from the full wind-resource
  producer graph (including retrieval, crossval, mast, MCP, shear/density, wake,
  trend, layout, shadow flicker, and hub-height optimization)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from analytics.emit_selection import EMIT_FLAGS, plan_emitters
from analytics.hub_height_orchestration import (
    FULL_WIND_PIPELINE_MODULES,
    ExecutionOutcome,
    ModuleExecutionReceipt,
    compose_orchestration_config,
    reconcile_orchestration_ledger,
    validate_opt_in_prerequisites,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF_DIR = REPO_ROOT / "conf"


def _full_wind_receipts() -> tuple[ModuleExecutionReceipt, ...]:
    return tuple(
        ModuleExecutionReceipt(
            module=mod,
            outcome=ExecutionOutcome.EXECUTED,
            reason="executed in synthetic verification",
            artifact_sha256="a" * 64,
            output_paths=(f"outputs/{mod.replace('.', '_')}.json",),
        )
        for mod in FULL_WIND_PIPELINE_MODULES
    )


def test_actual_hydra_composition_preserves_default_off_parity() -> None:
    """Default conf/hub_height_orchestration.yaml composes cleanly and stays disabled."""
    cfg = compose_orchestration_config(CONF_DIR)
    assert validate_opt_in_prerequisites(cfg) == ()

    report = reconcile_orchestration_ledger(config=cfg, repo_root=REPO_ROOT)
    assert report.enabled is False
    assert report.executed_module_count == 0
    assert report.registry_execution_parity_verified is False
    assert report.evidence_grade == "SCREENING_ONLY"
    assert report.finance_eligible is False

    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["enabled"] is False


def test_enabled_but_missing_prerequisites_fail_loud() -> None:
    """Enabling orchestration or dependent stages without prerequisites must raise."""
    # Enabled without run_id
    cfg_no_run = compose_orchestration_config(
        CONF_DIR, overrides=["orchestration.enabled=true"]
    )
    with pytest.raises(ValueError, match="orchestration.run_id"):
        validate_opt_in_prerequisites(cfg_no_run)

    # Financial ranking enabled without engineering_constraints stage
    cfg_missing_eng = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_01",
            "orchestration.wind_export_scenario=P50",
            "orchestration.stages.financial_ranking.enabled=true",
            "orchestration.stages.financial_ranking.valuation_basis_id=WACC_10PCT",
        ],
    )
    with pytest.raises(ValueError, match="requires engineering_constraints"):
        validate_opt_in_prerequisites(cfg_missing_eng)

    # Joint risk enabled without financial_ranking stage
    cfg_missing_fin = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_01",
            "orchestration.wind_export_scenario=P90",
            "orchestration.stages.joint_risk.enabled=true",
            "orchestration.stages.joint_risk.committed_receipt_json=receipt.json",
        ],
    )
    with pytest.raises(ValueError, match="requires financial_ranking"):
        validate_opt_in_prerequisites(cfg_missing_fin)


def test_static_registry_never_masquerades_as_actual_execution() -> None:
    """Static module registry count is distinct from actual runtime execution receipts."""
    cfg = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_02",
            "orchestration.wind_export_scenario=P50",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.stages.wind_pipeline.enabled=true",
        ],
    )
    # Missing actual execution receipts must fail loudly when full producer graph is required
    with pytest.raises(ValueError, match="missing actual execution receipts"):
        reconcile_orchestration_ledger(
            config=cfg, repo_root=REPO_ROOT, execution_receipts=()
        )

    # Supplying full wind-pipeline receipts succeeds and distinguishes registered vs executed
    report = reconcile_orchestration_ledger(
        config=cfg, repo_root=REPO_ROOT, execution_receipts=_full_wind_receipts()
    )
    assert report.registered_module_count > 0
    assert report.executed_module_count == len(FULL_WIND_PIPELINE_MODULES)
    assert report.registered_module_count != report.executed_module_count
    assert report.wind_pipeline_missing == ()
    assert report.registry_execution_parity_verified is True


def test_finance_emit_all_reconciliation_is_distinct_from_wind_producer_graph() -> None:
    """Canonical plan_emitters coverage reconciles independently of wind producer graph."""
    scenario = yaml.safe_load((REPO_ROOT / "scenarios/example_a.yaml").read_text())
    assert isinstance(scenario, dict)
    finance_cfg = {"emit_all": True, "write_artifacts": True}

    auto = {**finance_cfg, **{flag: None for flag in EMIT_FLAGS}, "emit_all": True}
    expected_applicable = tuple(
        sorted(
            k
            for k, d in plan_emitters(auto, scenario, write_artifacts=True).items()
            if d.run
        )
    )
    assert len(expected_applicable) > 0

    cfg = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_03",
            "orchestration.wind_export_scenario=P75",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.scenario_path=scenarios/example_a.yaml",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.finance_emitters.enabled=true",
            "orchestration.stages.finance_emitters.emit_all=true",
            "orchestration.stages.finance_emitters.write_artifacts=true",
        ],
    )

    # Missing executed emitters leaves parity unverified
    partial_report = reconcile_orchestration_ledger(
        config=cfg,
        repo_root=REPO_ROOT,
        execution_receipts=_full_wind_receipts(),
        finance_cfg=finance_cfg,
        scenario_cfg=scenario,
        executed_emitters=(),
    )
    assert partial_report.emitter_coverage is not None
    assert partial_report.emitter_coverage.applicable_emitters == expected_applicable
    assert (
        partial_report.emitter_coverage.missing_applicable_emitters
        == expected_applicable
    )
    assert (
        partial_report.emitter_coverage.finance_emit_all_distinct_from_wind_graph
        is True
    )
    assert partial_report.registry_execution_parity_verified is False

    # Supplying all applicable executed emitters verifies parity
    full_report = reconcile_orchestration_ledger(
        config=cfg,
        repo_root=REPO_ROOT,
        execution_receipts=_full_wind_receipts(),
        finance_cfg=finance_cfg,
        scenario_cfg=scenario,
        executed_emitters=expected_applicable,
    )
    assert full_report.emitter_coverage is not None
    assert full_report.emitter_coverage.missing_applicable_emitters == ()
    assert full_report.registry_execution_parity_verified is True
