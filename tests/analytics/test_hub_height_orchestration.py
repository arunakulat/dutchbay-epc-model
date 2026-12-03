"""Hydra composition, execution-ledger parity & emit-all tests for CAMP-03F.

Covers ``analytics.hub_height_orchestration`` and ``conf/hub_height_orchestration.yaml``
with independent registry/filesystem oracles, negative controls, and CLI tests.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from omegaconf import OmegaConf

from analytics.emit_selection import STATUS_SUCCEEDED, plan_emitters
from analytics.hub_height_orchestration import (
    FULL_WIND_PIPELINE_MODULES,
    ExecutionOutcome,
    ModuleExecutionReceipt,
    compose_orchestration_config,
)
from analytics.hub_height_orchestration import main as cli_main
from analytics.hub_height_orchestration import (
    reconcile_orchestration_ledger,
    validate_opt_in_prerequisites,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONF_DIR = REPO_ROOT / "conf"


def _full_wind_receipts(
    *, artifact_sha256: str = "a" * 64
) -> tuple[ModuleExecutionReceipt, ...]:
    return tuple(
        ModuleExecutionReceipt(
            module=mod,
            outcome=ExecutionOutcome.EXECUTED,
            reason="executed in verification",
            artifact_sha256=artifact_sha256,
            output_paths=(f"outputs/{mod.replace('.', '_')}.json",),
        )
        for mod in FULL_WIND_PIPELINE_MODULES
    )


def test_full_wind_pipeline_modules_exist_in_registry_and_repo() -> None:
    """Independent oracle: every module in FULL_WIND_PIPELINE_MODULES exists on disk and in YAML."""
    raw_roles = yaml.safe_load((REPO_ROOT / "config/module_roles.yaml").read_text())
    registered = {entry["module_path"] for entry in raw_roles["modules"]}
    assert len(FULL_WIND_PIPELINE_MODULES) > 0
    for mod in FULL_WIND_PIPELINE_MODULES:
        assert mod in registered, f"{mod} missing from config/module_roles.yaml"
        rel = Path(*mod.split("."))
        assert (REPO_ROOT / f"{rel}.py").is_file() or (
            REPO_ROOT / rel / "__init__.py"
        ).is_file(), f"{mod} missing from repository tree"


def test_actual_hydra_composition_and_cli_default_off_parity(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Default conf/hub_height_orchestration.yaml composes cleanly and CLI emits JSON."""
    cfg = compose_orchestration_config(CONF_DIR)
    assert validate_opt_in_prerequisites(cfg) == ()

    report = reconcile_orchestration_ledger(config=cfg, repo_root=REPO_ROOT)
    assert report.enabled is False
    assert report.executed_module_count == 0
    assert report.wind_pipeline_missing == ()
    assert report.registry_execution_parity_verified is False
    assert report.evidence_grade == "SCREENING_ONLY"
    assert report.finance_eligible is False

    # GlobalHydra guard: repeated composition does not fail
    cfg_again = compose_orchestration_config(CONF_DIR)
    assert cfg_again == cfg

    # End-to-end Hydra CLI default-off invocation
    cli_main.__wrapped__(OmegaConf.create(cfg))
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "success"
    assert payload["enabled"] is False
    assert payload["finance_eligible"] is False


def test_cli_main_emits_structured_json_error_on_missing_prereqs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI main() emits CLI-03 structured JSON error and exits 1 on invalid config."""
    cfg = compose_orchestration_config(
        CONF_DIR, overrides=["orchestration.enabled=true"]
    )
    with pytest.raises(SystemExit) as exc_info:
        cli_main.__wrapped__(OmegaConf.create(cfg))
    assert exc_info.value.code == 1
    err = json.loads(capsys.readouterr().out)
    assert err["status"] == "error"
    assert err["error_type"] == "ValueError"
    assert "orchestration.run_id" in err["error"]


def test_enabled_but_missing_prerequisites_and_causal_dag_fail_loud() -> None:
    """Enabling orchestration or downstream stages without upstream DAG stages fails."""
    # Whitespace-only run_id rejected
    cfg_ws = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            'orchestration.run_id="   "',
        ],
    )
    with pytest.raises(ValueError, match="orchestration.run_id"):
        validate_opt_in_prerequisites(cfg_ws)

    # hub_height_screening without wind_pipeline
    cfg_hh_no_wind = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_01",
            "orchestration.wind_export_scenario=P50",
            "orchestration.stages.hub_height_screening.enabled=true",
            "orchestration.stages.hub_height_screening.candidates_json=cands.json",
        ],
    )
    with pytest.raises(ValueError, match="requires wind_pipeline"):
        validate_opt_in_prerequisites(cfg_hh_no_wind)

    # engineering_constraints without hub_height_screening
    cfg_eng_no_hh = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_01",
            "orchestration.wind_export_scenario=P50",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.engineering_constraints.enabled=true",
            "orchestration.stages.engineering_constraints.engineering_spec_json=spec.json",
        ],
    )
    with pytest.raises(ValueError, match="requires hub_height_screening"):
        validate_opt_in_prerequisites(cfg_eng_no_hh)

    # financial_ranking without engineering_constraints (even with wind + hh on)
    cfg_fin_no_eng = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_01",
            "orchestration.wind_export_scenario=P50",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.hub_height_screening.enabled=true",
            "orchestration.stages.hub_height_screening.candidates_json=cands.json",
            "orchestration.stages.financial_ranking.enabled=true",
            "orchestration.stages.financial_ranking.valuation_basis_id=WACC_10PCT",
        ],
    )
    with pytest.raises(ValueError, match="requires engineering_constraints"):
        validate_opt_in_prerequisites(cfg_fin_no_eng)

    # joint_risk without financial_ranking
    cfg_jr_no_fin = compose_orchestration_config(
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
        validate_opt_in_prerequisites(cfg_jr_no_fin)


def test_execution_ledger_parity_and_negative_controls() -> None:
    """Validates canonical module_ledger integration, stage parity, and negative controls."""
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
    # Missing actual execution receipts must fail loudly
    with pytest.raises(ValueError, match="missing actual execution receipts"):
        reconcile_orchestration_ledger(
            config=cfg, repo_root=REPO_ROOT, execution_receipts=()
        )

    # Unregistered module rejected
    with pytest.raises(ValueError, match="unregistered module"):
        reconcile_orchestration_ledger(
            config=cfg,
            repo_root=REPO_ROOT,
            execution_receipts=(
                ModuleExecutionReceipt(
                    module="not.a.real.module",
                    outcome=ExecutionOutcome.EXECUTED,
                    reason="bogus",
                    artifact_sha256="a" * 64,
                    output_paths=("out.json",),
                ),
            ),
        )

    # FAILED and BLOCKED outcomes rejected
    for bad_outcome in (ExecutionOutcome.FAILED, ExecutionOutcome.BLOCKED):
        with pytest.raises(ValueError, match=f"module execution {bad_outcome.value}"):
            reconcile_orchestration_ledger(
                config=cfg,
                repo_root=REPO_ROOT,
                execution_receipts=(
                    ModuleExecutionReceipt(
                        module=FULL_WIND_PIPELINE_MODULES[0],
                        outcome=bad_outcome,
                        reason="synthetic failure",
                    ),
                ),
            )

    # EXECUTED without valid 64-hex sha256 or output_paths rejected
    with pytest.raises(ValueError, match="64-character hex artifact_sha256"):
        reconcile_orchestration_ledger(
            config=cfg,
            repo_root=REPO_ROOT,
            execution_receipts=(
                ModuleExecutionReceipt(
                    module=FULL_WIND_PIPELINE_MODULES[0],
                    outcome=ExecutionOutcome.EXECUTED,
                    reason="no digest",
                    artifact_sha256=None,
                    output_paths=("out.json",),
                ),
            ),
        )
    with pytest.raises(ValueError, match="at least one output_paths"):
        reconcile_orchestration_ledger(
            config=cfg,
            repo_root=REPO_ROOT,
            execution_receipts=(
                ModuleExecutionReceipt(
                    module=FULL_WIND_PIPELINE_MODULES[0],
                    outcome=ExecutionOutcome.EXECUTED,
                    reason="no outputs",
                    artifact_sha256="b" * 64,
                    output_paths=(),
                ),
            ),
        )

    # Valid full wind receipts pass via canonical module_ledger
    report = reconcile_orchestration_ledger(
        config=cfg, repo_root=REPO_ROOT, execution_receipts=_full_wind_receipts()
    )
    assert report.registered_module_count > 0
    assert report.executed_module_count == len(FULL_WIND_PIPELINE_MODULES)
    assert report.registered_module_count != report.executed_module_count
    assert report.wind_pipeline_missing == ()
    assert report.registry_execution_parity_verified is True

    # Non-wind stage enabled without stage-tagged receipt fails; with receipt and wind off succeeds
    cfg_hh_only = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_02B",
            "orchestration.wind_export_scenario=P50",
            "orchestration.stages.hub_height_screening.enabled=true",
            "orchestration.stages.hub_height_screening.candidates_json=cands.json",
            "orchestration.stages.hub_height_screening.requires_wind_pipeline=false",
        ],
    )
    with pytest.raises(ValueError, match="hub_height_screening"):
        reconcile_orchestration_ledger(
            config=cfg_hh_only, repo_root=REPO_ROOT, execution_receipts=()
        )
    hh_report = reconcile_orchestration_ledger(
        config=cfg_hh_only,
        repo_root=REPO_ROOT,
        execution_receipts=(
            ModuleExecutionReceipt(
                module="wind_resource.aep_summary",
                outcome=ExecutionOutcome.EXECUTED,
                reason="screening completed",
                artifact_sha256="c" * 64,
                output_paths=("outputs/hh_screening.json",),
                stage="hub_height_screening",
            ),
        ),
    )
    assert hh_report.wind_pipeline_missing == ()
    assert hh_report.registry_execution_parity_verified is True


def test_finance_emitters_reconciliation_and_negative_controls() -> None:
    """Canonical reconcile_emitter_outcomes enforces artifacts, flags, and non-vacuity."""
    scenario = yaml.safe_load((REPO_ROOT / "scenarios/example_a.yaml").read_text())
    assert isinstance(scenario, dict)

    # emit_all=true with write_artifacts=false must refuse vacuous pass
    cfg_vacuous = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_03_VAC",
            "orchestration.wind_export_scenario=P75",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.scenario_path=scenarios/example_a.yaml",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.finance_emitters.enabled=true",
            "orchestration.stages.finance_emitters.emit_all=true",
            "orchestration.stages.finance_emitters.write_artifacts=false",
        ],
    )
    with pytest.raises(ValueError, match="refusing vacuous emitter plan"):
        reconcile_orchestration_ledger(
            config=cfg_vacuous,
            repo_root=REPO_ROOT,
            execution_receipts=_full_wind_receipts(),
            scenario_cfg=scenario,
        )

    # emit_all=false with zero flags enabled refuses empty applicable plan
    cfg_empty_emit = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_03_EMPTY",
            "orchestration.wind_export_scenario=P75",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.scenario_path=scenarios/example_a.yaml",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.finance_emitters.enabled=true",
            "orchestration.stages.finance_emitters.emit_all=false",
            "orchestration.stages.finance_emitters.write_artifacts=true",
        ],
    )
    with pytest.raises(ValueError, match="zero emitters are applicable"):
        reconcile_orchestration_ledger(
            config=cfg_empty_emit,
            repo_root=REPO_ROOT,
            execution_receipts=_full_wind_receipts(),
            finance_cfg={},
            scenario_cfg=scenario,
        )

    # Missing scenario file on disk fails loudly when scenario_cfg is omitted
    cfg_bad_scen = compose_orchestration_config(
        CONF_DIR,
        overrides=[
            "orchestration.enabled=true",
            "orchestration.run_id=RUN_03_NOSCEN",
            "orchestration.wind_export_scenario=P75",
            "orchestration.wind_assessment_json=wind.json",
            "orchestration.scenario_path=scenarios/does_not_exist.yaml",
            "orchestration.stages.wind_pipeline.enabled=true",
            "orchestration.stages.finance_emitters.enabled=true",
            "orchestration.stages.finance_emitters.emit_all=true",
            "orchestration.stages.finance_emitters.write_artifacts=true",
        ],
    )
    with pytest.raises(ValueError, match="scenario file not found"):
        reconcile_orchestration_ledger(
            config=cfg_bad_scen,
            repo_root=REPO_ROOT,
            execution_receipts=_full_wind_receipts(),
        )

    # Canonical emit_all=true + write_artifacts=true with scenario loaded from disk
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
    expected_applicable = tuple(
        sorted(
            k
            for k, d in plan_emitters(
                {"emit_all": True}, scenario, write_artifacts=True
            ).items()
            if d.run
        )
    )
    assert len(expected_applicable) > 0

    # Excluded/unplanned emitter in executed_emitters fails loudly
    excluded_flags = tuple(
        sorted(
            k
            for k, d in plan_emitters(
                {"emit_all": True}, scenario, write_artifacts=True
            ).items()
            if not d.run
        )
    )
    if excluded_flags:
        with pytest.raises(ValueError, match="unplanned/excluded"):
            reconcile_orchestration_ledger(
                config=cfg,
                repo_root=REPO_ROOT,
                execution_receipts=_full_wind_receipts(),
                executed_emitters=(excluded_flags[0],),
            )

    # Reconciling via canonical reconcile_emitter_outcomes with missing artifact_paths fails
    bad_outcomes = {
        flag: {"status": STATUS_SUCCEEDED, "artifact_paths": []}
        for flag in expected_applicable
    }
    with pytest.raises(ValueError, match="artifact_paths"):
        reconcile_orchestration_ledger(
            config=cfg,
            repo_root=REPO_ROOT,
            execution_receipts=_full_wind_receipts(),
            emitter_outcomes=bad_outcomes,
        )

    # Complete emitter_outcomes with shared mc_object_id verifies parity
    valid_outcomes = {
        flag: {
            "status": STATUS_SUCCEEDED,
            "artifact_paths": [f"outputs/{flag}.html"],
            "mc_object_id": "mc-obj-1",
        }
        for flag in expected_applicable
    }
    full_report = reconcile_orchestration_ledger(
        config=cfg,
        repo_root=REPO_ROOT,
        execution_receipts=_full_wind_receipts(),
        emitter_outcomes=valid_outcomes,
    )
    assert full_report.emitter_coverage is not None
    assert full_report.emitter_coverage.applicable_emitters == expected_applicable
    assert full_report.emitter_coverage.missing_applicable_emitters == ()
    assert (
        full_report.emitter_coverage.finance_emit_all_distinct_from_wind_graph is True
    )
    assert full_report.registry_execution_parity_verified is True
