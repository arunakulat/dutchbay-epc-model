"""Tests for CAMP-04 actual module execution and applicability coverage reconciliation (#2031)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

import pytest

from app.reports.module_ledger import (
    UNASSESSED_STATUS,
    ModuleCoverageReconciliation,
    ModuleExecutionRecord,
    ModuleExecutionStatus,
    ModuleRoleSpec,
    load_module_role_registry,
    reconcile_module_execution_coverage,
)


def _record_from_spec(
    spec: ModuleRoleSpec,
    status: ModuleExecutionStatus,
    *,
    reason: str | None = None,
    key_outputs: tuple[str, ...] = (),
    provenance_refs: tuple[str, ...] = (),
) -> ModuleExecutionRecord:
    return ModuleExecutionRecord(
        module_path=spec.module_path,
        pipeline_stage=spec.pipeline_stage,
        role_description=spec.role_description,
        status=status,
        excel_representation=spec.excel_representation,
        reason=reason,
        key_outputs=key_outputs,
        provenance_refs=provenance_refs,
    )


def test_partial_run_with_failures_and_skips_accounts_for_all_305_modules() -> None:
    """Actual records reconcile cleanly against the full canonical registry; omitted modules are explicitly unassessed."""
    registry = load_module_role_registry()
    specs = registry.modules
    assert len(specs) >= 300

    records = [
        _record_from_spec(
            specs[0],
            ModuleExecutionStatus.EXECUTED,
            key_outputs=("summary.json",),
        ),
        _record_from_spec(
            specs[1],
            ModuleExecutionStatus.DEGRADED,
            reason="optional chart degraded",
            provenance_refs=("sha256:abc123",),
        ),
        _record_from_spec(
            specs[2],
            ModuleExecutionStatus.SKIPPED_MISSING_INPUTS,
            reason="no interaction_grid block declared",
        ),
        _record_from_spec(
            specs[3],
            ModuleExecutionStatus.FAILED,
            reason="emitter raised ValueError",
        ),
    ]

    result = reconcile_module_execution_coverage(
        "camp_partial_run", records, registry=registry
    )

    assert result.registry_total == len(specs)
    assert result.assessed_count == 4
    assert result.unassessed_count == len(specs) - 4
    assert sum(result.coverage_counts.values()) == result.registry_total
    assert result.coverage_counts["executed"] == 1
    assert result.coverage_counts["degraded"] == 1
    assert result.coverage_counts["skipped_missing_inputs"] == 1
    assert result.coverage_counts["failed"] == 1
    assert result.coverage_counts[UNASSESSED_STATUS] == len(specs) - 4
    assert result.is_complete_coverage is False
    # Exact parity with underlying ledger summary counts.
    for status in ModuleExecutionStatus:
        assert (
            result.coverage_counts[status.value]
            == result.ledger.summary_counts[status.value]
        )

    # by_stage_counts is frozen and sums to coverage_counts across all stages.
    assert isinstance(result.coverage_counts, MappingProxyType)
    assert isinstance(result.by_stage_counts, MappingProxyType)
    for stage_map in result.by_stage_counts.values():
        assert isinstance(stage_map, MappingProxyType)
    for key in (*[s.value for s in ModuleExecutionStatus], UNASSESSED_STATUS):
        assert (
            sum(stage_map[key] for stage_map in result.by_stage_counts.values())
            == result.coverage_counts[key]
        )

    # Pydantic v2 model_dump / model_dump_json / model_validate_json round-trip.
    dumped = result.model_dump()
    assert isinstance(dumped["coverage_counts"], dict)
    assert isinstance(dumped["by_stage_counts"], dict)
    assert all(isinstance(v, dict) for v in dumped["by_stage_counts"].values())
    json_payload = result.model_dump_json()
    rehydrated = ModuleCoverageReconciliation.model_validate_json(json_payload)
    assert isinstance(rehydrated.coverage_counts, MappingProxyType)
    assert isinstance(rehydrated.by_stage_counts, MappingProxyType)
    assert dict(rehydrated.coverage_counts) == dict(result.coverage_counts)
    assert {k: dict(v) for k, v in rehydrated.by_stage_counts.items()} == {
        k: dict(v) for k, v in result.by_stage_counts.items()
    }


def test_synthetic_complete_run_achieves_complete_coverage() -> None:
    """When every registered module has a verified actual disposition and zero failures, coverage is complete."""
    registry = load_module_role_registry()
    records = [
        _record_from_spec(
            spec,
            (
                ModuleExecutionStatus.EXECUTED
                if idx % 2 == 0
                else ModuleExecutionStatus.NOT_APPLICABLE
            ),
            reason=(
                None
                if idx % 2 == 0
                else "not applicable to synthetic wind+BESS profile"
            ),
            key_outputs=(f"artifact_{idx}.json",) if idx % 2 == 0 else (),
        )
        for idx, spec in enumerate(registry.modules)
    ]

    result = reconcile_module_execution_coverage(
        "camp_synthetic_complete", records, registry=registry
    )
    assert result.unassessed_count == 0
    assert result.unassessed_modules == ()
    assert result.is_complete_coverage is True
    assert sum(result.coverage_counts.values()) == result.registry_total


def test_executed_without_artifact_evidence_rejected_fail_closed() -> None:
    """Claiming EXECUTED without key_outputs, provenance_refs, or observed_artifacts fails closed."""
    registry = load_module_role_registry()
    spec = registry.modules[0]
    bare_record = _record_from_spec(spec, ModuleExecutionStatus.EXECUTED)

    with pytest.raises(ValueError, match="requires artifact or provenance evidence"):
        reconcile_module_execution_coverage(
            "camp_no_evidence", [bare_record], registry=registry
        )

    # Providing externally verified observed_artifacts satisfies the evidence gate
    # and retains the auditable reference on the reconciliation result.
    ok = reconcile_module_execution_coverage(
        "camp_with_observed_artifact",
        [bare_record],
        registry=registry,
        observed_artifacts={
            spec.module_path: "  outputs/summary.json#sha256:deadbeef  "
        },
    )
    assert ok.coverage_counts["executed"] == 1
    assert isinstance(ok.observed_artifacts, MappingProxyType)
    assert (
        ok.observed_artifacts[spec.module_path]
        == "outputs/summary.json#sha256:deadbeef"
    )
    rehydrated = ModuleCoverageReconciliation.model_validate_json(ok.model_dump_json())
    assert dict(rehydrated.observed_artifacts) == dict(ok.observed_artifacts)

    # DEGRADED without evidence also fails closed; require_artifact_evidence=False allows it.
    bare_degraded = _record_from_spec(
        spec, ModuleExecutionStatus.DEGRADED, reason="degraded without output"
    )
    with pytest.raises(ValueError, match="requires artifact or provenance evidence"):
        reconcile_module_execution_coverage(
            "camp_degraded_no_evidence", [bare_degraded], registry=registry
        )

    opt_out = reconcile_module_execution_coverage(
        "camp_evidence_opt_out",
        [bare_degraded],
        registry=registry,
        require_artifact_evidence=False,
    )
    assert opt_out.coverage_counts["degraded"] == 1


def test_observed_artifacts_validation_rejects_bad_keys_and_values() -> None:
    """Invalid observed_artifacts keys or non-string/empty values fail closed with ValueError."""
    registry = load_module_role_registry()
    spec0, spec1 = registry.modules[0], registry.modules[1]
    rec0 = _record_from_spec(
        spec0, ModuleExecutionStatus.EXECUTED, key_outputs=("out.json",)
    )

    with pytest.raises(
        ValueError, match="Unregistered module_path in observed_artifacts"
    ):
        reconcile_module_execution_coverage(
            "bad_unregistered_artifact",
            [rec0],
            registry=registry,
            observed_artifacts={"analytics.phantom_mod": "ref.json"},
        )

    with pytest.raises(ValueError, match="has no matching actual execution record"):
        reconcile_module_execution_coverage(
            "bad_unassessed_artifact",
            [rec0],
            registry=registry,
            observed_artifacts={spec1.module_path: "ref.json"},
        )

    with pytest.raises(ValueError, match="must be a non-empty string"):
        reconcile_module_execution_coverage(
            "bad_non_str_artifact",
            [rec0],
            registry=registry,
            observed_artifacts={spec0.module_path: 123},  # type: ignore[dict-item]
        )

    with pytest.raises(ValueError, match="must be a non-empty string"):
        reconcile_module_execution_coverage(
            "bad_blank_artifact",
            [rec0],
            registry=registry,
            observed_artifacts={spec0.module_path: "   "},
        )


def test_reconciliation_model_validator_enforces_invariants() -> None:
    """Direct ModuleCoverageReconciliation construction enforces F-01/F-02 invariants."""
    registry = load_module_role_registry()
    spec = registry.modules[0]
    rec = _record_from_spec(
        spec, ModuleExecutionStatus.EXECUTED, key_outputs=("out.json",)
    )
    valid = reconcile_module_execution_coverage("camp_valid", [rec], registry=registry)

    def _build(
        *,
        profile: str = valid.profile,
        registry_total: int = valid.registry_total,
        assessed_count: int = valid.assessed_count,
        unassessed_count: int = valid.unassessed_count,
        unassessed_modules: tuple[str, ...] = valid.unassessed_modules,
        coverage_counts: Mapping[str, int] = valid.coverage_counts,
        by_stage_counts: Mapping[str, Mapping[str, int]] = valid.by_stage_counts,
    ) -> ModuleCoverageReconciliation:
        return ModuleCoverageReconciliation(
            profile=profile,
            registry_total=registry_total,
            assessed_count=assessed_count,
            unassessed_count=unassessed_count,
            unassessed_modules=unassessed_modules,
            coverage_counts=coverage_counts,
            by_stage_counts=by_stage_counts,
            ledger=valid.ledger,
        )

    with pytest.raises(ValueError, match="does not match ledger profile"):
        _build(profile="other_profile")

    with pytest.raises(ValueError, match="greater than or equal to 0"):
        _build(unassessed_count=-1)

    with pytest.raises(ValueError, match="!= registry_total"):
        _build(registry_total=valid.registry_total + 1)

    with pytest.raises(ValueError, match="must be disjoint from ledger records"):
        _build(unassessed_modules=(spec.module_path, *valid.unassessed_modules[1:]))

    bad_coverage = dict(valid.coverage_counts)
    bad_coverage["executed"] += 1
    with pytest.raises(ValueError, match="coverage_counts do not match"):
        _build(coverage_counts=bad_coverage)

    bad_stages = {k: dict(v) for k, v in valid.by_stage_counts.items()}
    first_stage = next(iter(bad_stages))
    bad_stages[first_stage]["executed"] += 1
    with pytest.raises(ValueError, match="by_stage_counts totals do not match"):
        _build(by_stage_counts=bad_stages)


def test_duplicate_and_unknown_modules_rejected_fail_closed() -> None:
    """Duplicate module paths and unregistered modules fail closed."""
    registry = load_module_role_registry()
    spec = registry.modules[0]
    rec = _record_from_spec(
        spec, ModuleExecutionStatus.EXECUTED, key_outputs=("out.json",)
    )

    with pytest.raises(ValueError, match="Duplicate module_path"):
        reconcile_module_execution_coverage("dup", [rec, rec], registry=registry)

    unknown = ModuleExecutionRecord(
        module_path="analytics.nonexistent_phantom_module",
        pipeline_stage=spec.pipeline_stage,
        role_description="Phantom unregistered module for negative control",
        status=ModuleExecutionStatus.EXECUTED,
        excel_representation=spec.excel_representation,
        key_outputs=("phantom.json",),
    )
    with pytest.raises(ValueError, match="Unregistered module_path"):
        reconcile_module_execution_coverage("unknown", [unknown], registry=registry)
