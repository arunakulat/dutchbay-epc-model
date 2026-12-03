"""Production Hydra orchestration, execution-ledger parity & emit-all reconciliation (CAMP-03F).

Promotes research preflight #2084 into a canonical, Hydra-composed, JSON-first
production orchestration interface (zero ``argparse``).

Key invariants:
1. Actual Hydra composition over ``conf/hub_height_orchestration.yaml`` with
   strict default-off parity (``orchestration.enabled: false``).
2. Typed opt-in controls and prerequisite dependency graph: any enabled stage
   with a missing prerequisite or disabled upstream dependency fails loudly.
3. Strict separation between the static module-role registry
   (``config/module_roles.yaml`` via :func:`app.reports.module_ledger.load_module_role_registry`)
   and actual runtime execution-outcome receipts (``EXECUTED``, ``SKIPPED``,
   ``FAILED``, ``BLOCKED``, ``NOT_APPLICABLE``). Static registration is never
   reported as execution.
4. Strict separation between finance ``emit_all``
   (:func:`analytics.emit_selection.plan_emitters` / ``EMIT_FLAGS``) and the
   full wind-resource producer graph (resource retrieval, cross-validation,
   mast transfer, MCP, shear/density, wake, long-term trend, layout, shadow
   flicker, and hub-height optimization).

All outputs remain ``SCREENING_ONLY`` and carry ``execution_authorized = False``
unless actual runtime invocation receipts are explicitly supplied and verified.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import hydra
from hydra import compose, initialize_config_dir
from omegaconf import DictConfig, OmegaConf

from analytics.emit_selection import EMIT_FLAGS, plan_emitters
from app.reports.module_ledger import load_module_role_registry

#: Complete canonical wind-resource & hub-height producer graph (distinct from
#: finance ``emit_all``).
FULL_WIND_PIPELINE_MODULES: tuple[str, ...] = (
    "wind_resource.era5_retrieval",
    "wind_resource.crossval",
    "analytics.wind.met_mast_transfer",
    "wind_resource.mcp",
    "wind_resource.bankable_aep",
    "wind_resource.layout_optimizer",
    "wind_resource.long_term_trend",
    "wind_resource.aep_summary",
    "wind_resource.wind_pipeline",
    "wind_resource.cashflow_adapter",
    "analytics.gis.shadow_flicker",
    "wind_resource.hub_height_engineering",
    "analytics.hub_height_finance",
    "analytics.hub_height_joint_risk",
)


class ExecutionOutcome(str, Enum):
    """Actual runtime outcome of a module or emitter invocation."""

    EXECUTED = "executed"
    SKIPPED = "skipped"
    FAILED = "failed"
    BLOCKED = "blocked"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class ModuleExecutionReceipt:
    """Actual invocation outcome receipt for one module (never static registration)."""

    module: str
    outcome: ExecutionOutcome
    reason: str
    artifact_sha256: str | None = None
    output_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "module": self.module,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "artifact_sha256": self.artifact_sha256,
            "output_paths": list(self.output_paths),
        }


@dataclass(frozen=True)
class EmitterCoverageSummary:
    """Reconciled canonical finance emitter plan vs. actual emitter receipts."""

    applicable_emitters: tuple[str, ...]
    excluded_emitters: tuple[str, ...]
    executed_emitters: tuple[str, ...]
    missing_applicable_emitters: tuple[str, ...]
    finance_emit_all_distinct_from_wind_graph: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "applicable_emitters": list(self.applicable_emitters),
            "excluded_emitters": list(self.excluded_emitters),
            "executed_emitters": list(self.executed_emitters),
            "missing_applicable_emitters": list(self.missing_applicable_emitters),
            "finance_emit_all_distinct_from_wind_graph": (
                self.finance_emit_all_distinct_from_wind_graph
            ),
        }


@dataclass(frozen=True)
class OrchestrationLedgerReport:
    """Hydra-composed orchestration, registry-vs-execution parity, and emitter report."""

    enabled: bool
    config_sha256: str
    registry_sha256: str | None
    registered_module_count: int
    executed_module_count: int
    wind_pipeline_executed: tuple[str, ...]
    wind_pipeline_missing: tuple[str, ...]
    enabled_stages: tuple[str, ...]
    execution_receipts: tuple[ModuleExecutionReceipt, ...]
    emitter_coverage: EmitterCoverageSummary | None
    registry_execution_parity_verified: bool
    evidence_grade: str = "SCREENING_ONLY"
    finance_eligible: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "enabled": self.enabled,
            "config_sha256": self.config_sha256,
            "registry_sha256": self.registry_sha256,
            "registered_module_count": self.registered_module_count,
            "executed_module_count": self.executed_module_count,
            "wind_pipeline_executed": list(self.wind_pipeline_executed),
            "wind_pipeline_missing": list(self.wind_pipeline_missing),
            "enabled_stages": list(self.enabled_stages),
            "execution_receipts": [r.to_dict() for r in self.execution_receipts],
            "emitter_coverage": (
                self.emitter_coverage.to_dict()
                if self.emitter_coverage is not None
                else None
            ),
            "registry_execution_parity_verified": self.registry_execution_parity_verified,
            "evidence_grade": self.evidence_grade,
            "finance_eligible": self.finance_eligible,
        }


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label}: expected mapping")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label}: must be a boolean")
    return value


def _require_nonempty(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: missing non-empty string prerequisite")
    return value


def canonical_json_sha256(value: Any) -> str:
    """Compute canonical SHA-256 digest of a JSON-serializable payload."""
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compose_orchestration_config(
    config_dir: Path | str,
    overrides: list[str] | tuple[str, ...] = (),
    config_name: str = "hub_height_orchestration",
) -> dict[str, Any]:
    """Compose the canonical Hydra orchestration config into a plain dict."""
    resolved_dir = Path(config_dir).resolve()
    if not resolved_dir.is_dir():
        raise ValueError(f"Hydra config directory not found: {resolved_dir}")
    with initialize_config_dir(version_base=None, config_dir=str(resolved_dir)):
        cfg = compose(config_name=config_name, overrides=list(overrides))
    raw = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(raw, dict):
        raise ValueError("Hydra composition did not produce a mapping")
    return dict(raw)


def validate_opt_in_prerequisites(config: Mapping[str, Any]) -> tuple[str, ...]:
    """Validate typed opt-in controls and fail loud on missing prerequisites.

    Returns the sorted tuple of enabled stage names when ``orchestration.enabled``
    is ``True``; returns an empty tuple when disabled (default-off parity).
    """
    orch = _require_mapping(config.get("orchestration"), "orchestration")
    enabled = _require_bool(orch.get("enabled", False), "orchestration.enabled")
    if not enabled:
        return ()

    _require_nonempty(orch.get("run_id"), "orchestration.run_id")
    _require_nonempty(orch.get("registry_path"), "orchestration.registry_path")
    p_level = orch.get("wind_export_scenario")
    if p_level not in ("P50", "P75", "P90"):
        raise ValueError(
            "orchestration.wind_export_scenario must be explicitly set to P50, P75, or P90"
        )

    stages = _require_mapping(orch.get("stages"), "orchestration.stages")
    enabled_stages: list[str] = []

    def _stage_enabled(name: str) -> tuple[bool, Mapping[str, Any]]:
        block = _require_mapping(stages.get(name), f"orchestration.stages.{name}")
        flag = _require_bool(
            block.get("enabled", False), f"orchestration.stages.{name}.enabled"
        )
        if flag:
            enabled_stages.append(name)
        return flag, block

    wind_on, _ = _stage_enabled("wind_pipeline")
    hh_on, hh_block = _stage_enabled("hub_height_screening")
    eng_on, eng_block = _stage_enabled("engineering_constraints")
    fin_on, fin_block = _stage_enabled("financial_ranking")
    jr_on, jr_block = _stage_enabled("joint_risk")
    emit_on, _ = _stage_enabled("finance_emitters")

    if not enabled_stages:
        raise ValueError(
            "orchestration.enabled is True but no orchestration stage is enabled"
        )

    if hh_on:
        _require_nonempty(
            hh_block.get("candidates_json"),
            "orchestration.stages.hub_height_screening.candidates_json",
        )
    if eng_on:
        _require_nonempty(
            eng_block.get("engineering_spec_json"),
            "orchestration.stages.engineering_constraints.engineering_spec_json",
        )
    if fin_on:
        _require_nonempty(
            fin_block.get("valuation_basis_id"),
            "orchestration.stages.financial_ranking.valuation_basis_id",
        )
        if (
            _require_bool(
                fin_block.get("requires_engineering_pass", True),
                "orchestration.stages.financial_ranking.requires_engineering_pass",
            )
            and not eng_on
        ):
            raise ValueError(
                "financial_ranking requires engineering_constraints stage to be enabled"
            )
    if jr_on:
        _require_nonempty(
            jr_block.get("committed_receipt_json"),
            "orchestration.stages.joint_risk.committed_receipt_json",
        )
        if (
            _require_bool(
                jr_block.get("requires_financial_ranking", True),
                "orchestration.stages.joint_risk.requires_financial_ranking",
            )
            and not fin_on
        ):
            raise ValueError(
                "joint_risk requires financial_ranking stage to be enabled"
            )
    if emit_on:
        _require_nonempty(orch.get("scenario_path"), "orchestration.scenario_path")
    if wind_on:
        _require_nonempty(
            orch.get("wind_assessment_json"), "orchestration.wind_assessment_json"
        )

    return tuple(sorted(enabled_stages))


def reconcile_orchestration_ledger(
    *,
    config: Mapping[str, Any],
    repo_root: Path | str,
    execution_receipts: tuple[ModuleExecutionReceipt, ...] = (),
    finance_cfg: Mapping[str, Any] | None = None,
    scenario_cfg: Mapping[str, Any] | None = None,
    executed_emitters: tuple[str, ...] = (),
) -> OrchestrationLedgerReport:
    """Reconcile Hydra orchestration config, module-role registry, execution receipts, and emitters.

    Never equates static module registration with actual execution, and never
    treats finance ``emit_all`` as a substitute for the full wind-resource
    producer graph.
    """
    cfg_digest = canonical_json_sha256(config)
    enabled_stages = validate_opt_in_prerequisites(config)
    if not enabled_stages:
        return OrchestrationLedgerReport(
            enabled=False,
            config_sha256=cfg_digest,
            registry_sha256=None,
            registered_module_count=0,
            executed_module_count=0,
            wind_pipeline_executed=(),
            wind_pipeline_missing=FULL_WIND_PIPELINE_MODULES,
            enabled_stages=(),
            execution_receipts=(),
            emitter_coverage=None,
            registry_execution_parity_verified=False,
            evidence_grade="SCREENING_ONLY",
            finance_eligible=False,
        )

    orch = _require_mapping(config.get("orchestration"), "orchestration")
    registry_rel = _require_nonempty(
        orch.get("registry_path"), "orchestration.registry_path"
    )
    registry_path = Path(repo_root) / registry_rel
    if not registry_path.is_file():
        raise ValueError(f"module role registry file not found: {registry_path}")

    registry = load_module_role_registry(registry_path)
    registered_modules = sorted(spec.module_path for spec in registry.modules)
    registry_digest = hashlib.sha256(registry_path.read_bytes()).hexdigest()

    seen_receipts: dict[str, ModuleExecutionReceipt] = {}
    for rec in execution_receipts:
        _require_nonempty(rec.module, "ModuleExecutionReceipt.module")
        _require_nonempty(rec.reason, "ModuleExecutionReceipt.reason")
        if not isinstance(rec.outcome, ExecutionOutcome):
            raise ValueError(f"invalid execution outcome for {rec.module!r}")
        if rec.module in seen_receipts:
            raise ValueError(f"duplicate execution receipt for module: {rec.module!r}")
        if rec.outcome is ExecutionOutcome.FAILED:
            raise ValueError(f"module execution failed: {rec.module!r}: {rec.reason}")
        if rec.outcome is ExecutionOutcome.BLOCKED:
            raise ValueError(f"module execution blocked: {rec.module!r}: {rec.reason}")
        seen_receipts[rec.module] = rec

    executed_set = {
        mod
        for mod, rec in seen_receipts.items()
        if rec.outcome is ExecutionOutcome.EXECUTED
    }
    wind_executed = tuple(
        sorted(mod for mod in FULL_WIND_PIPELINE_MODULES if mod in executed_set)
    )
    wind_missing = tuple(
        sorted(mod for mod in FULL_WIND_PIPELINE_MODULES if mod not in executed_set)
    )

    stages = _require_mapping(orch.get("stages"), "orchestration.stages")
    wind_stage = _require_mapping(stages.get("wind_pipeline"), "stages.wind_pipeline")
    if (
        "wind_pipeline" in enabled_stages
        and _require_bool(
            wind_stage.get("require_full_producer_graph", True),
            "stages.wind_pipeline.require_full_producer_graph",
        )
        and wind_missing
    ):
        raise ValueError(
            "wind_pipeline enabled with require_full_producer_graph=True, but "
            f"missing actual execution receipts for: {', '.join(wind_missing)}"
        )

    emitter_summary: EmitterCoverageSummary | None = None
    if "finance_emitters" in enabled_stages:
        if finance_cfg is None or scenario_cfg is None:
            raise ValueError(
                "finance_emitters enabled but finance_cfg or scenario_cfg is missing"
            )
        emit_block = _require_mapping(
            stages.get("finance_emitters"), "stages.finance_emitters"
        )
        write_artifacts = _require_bool(
            emit_block.get("write_artifacts", False),
            "stages.finance_emitters.write_artifacts",
        )
        auto_cfg = {
            **finance_cfg,
            **{flag: None for flag in EMIT_FLAGS},
            "emit_all": True,
        }
        planned = plan_emitters(
            auto_cfg, dict(scenario_cfg), write_artifacts=write_artifacts
        )
        applicable = tuple(sorted(k for k, dec in planned.items() if dec.run))
        excluded = tuple(sorted(k for k, dec in planned.items() if not dec.run))
        exec_emit_set = set(executed_emitters)
        unknown_emitters = exec_emit_set - set(EMIT_FLAGS)
        if unknown_emitters:
            raise ValueError(
                f"unknown executed emitter flags: {', '.join(sorted(unknown_emitters))}"
            )
        missing_emitters = tuple(sorted(set(applicable) - exec_emit_set))
        emitter_summary = EmitterCoverageSummary(
            applicable_emitters=applicable,
            excluded_emitters=excluded,
            executed_emitters=tuple(sorted(exec_emit_set)),
            missing_applicable_emitters=missing_emitters,
            finance_emit_all_distinct_from_wind_graph=True,
        )

    # Static registry coverage alone never proves execution parity; every executed
    # receipt must be explicitly recorded and no enabled wind/emitter gaps may remain.
    emitters_complete = (
        emitter_summary is None or len(emitter_summary.missing_applicable_emitters) == 0
    )
    parity_verified = (
        len(executed_set) > 0 and len(wind_missing) == 0 and emitters_complete
    )

    return OrchestrationLedgerReport(
        enabled=True,
        config_sha256=cfg_digest,
        registry_sha256=registry_digest,
        registered_module_count=len(registered_modules),
        executed_module_count=len(executed_set),
        wind_pipeline_executed=wind_executed,
        wind_pipeline_missing=wind_missing,
        enabled_stages=enabled_stages,
        execution_receipts=tuple(seen_receipts[k] for k in sorted(seen_receipts)),
        emitter_coverage=emitter_summary,
        registry_execution_parity_verified=parity_verified,
        evidence_grade="SCREENING_ONLY",
        finance_eligible=False,
    )


@hydra.main(
    version_base=None,
    config_path="../conf",
    config_name="hub_height_orchestration",
)
def main(cfg: DictConfig) -> None:
    """Canonical Hydra CLI entrypoint emitting JSON-first orchestration preflight."""
    raw = OmegaConf.to_container(cfg, resolve=True)
    if not isinstance(raw, dict):
        raise ValueError("Hydra configuration must resolve to a mapping")
    config_map: dict[str, Any] = {str(k): v for k, v in raw.items()}
    repo_root = Path(__file__).resolve().parents[1]
    report = reconcile_orchestration_ledger(config=config_map, repo_root=repo_root)
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()


__all__ = [
    "EmitterCoverageSummary",
    "ExecutionOutcome",
    "FULL_WIND_PIPELINE_MODULES",
    "ModuleExecutionReceipt",
    "OrchestrationLedgerReport",
    "canonical_json_sha256",
    "compose_orchestration_config",
    "reconcile_orchestration_ledger",
    "validate_opt_in_prerequisites",
]
