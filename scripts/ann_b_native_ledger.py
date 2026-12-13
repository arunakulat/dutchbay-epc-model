"""Project verified native emitter evidence into the existing ANN-B ledger.

Only the directly evidenced emitter roots are credited. A closed receipt
does not prove invocation of transitive imports, economic correctness,
project applicability, or effective-use authority. Directory annexures
and paired MC receipts need their own existing verification routes.
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

from analytics.emit_selection import EMIT_FLAGS
from app.reports.module_ledger import (
    ModuleCoverageReconciliation,
    ModuleExecutionRecord,
    ModuleExecutionStatus,
    ModuleRoleRegistry,
    load_module_role_registry,
    reconcile_module_execution_coverage,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    verify_closed_native,
)

EMITTER_MODULES = MappingProxyType(
    {
        "emit_executive_workbook": "analytics.executive_workbook",
        "emit_capital_risk_report": "app.reports.capital_risk_emit",
        "emit_lender_report": "app.reports.lender_report_emit",
        "emit_interaction_grid": "app.reports.interaction_grid_emit",
        "emit_tech_comparison": "app.reports.tech_comparison_emit",
        "emit_grid_screen": "app.reports.grid_screening_emit",
        "emit_project_accounting": "app.reports.project_accounting_emit",
        "emit_risk_debt": "app.reports.risk_debt_emit",
        "emit_joint_spv": "app.reports.joint_spv_emit",
        "emit_shared_bess": "app.reports.shared_bess_emit",
    }
)


def reconcile_verified_native_emitters(
    root: Path,
    raw: bytes,
    *,
    trusted_sha256: str,
    expected: ArtifactExpectation,
    registry: ModuleRoleRegistry | None = None,
) -> ModuleCoverageReconciliation:
    """Verify retained exact bytes before emitting bounded module records.

    The caller must supply a previously retained trusted digest and an
    independently established expectation. The receipt's existing verifier
    enforces run identity, invocation, emitter outcome and inventory parity.
    Off/not-run flags are not module-wide applicability findings.
    """
    if set(EMITTER_MODULES) != set(EMIT_FLAGS) or len(
        set(EMITTER_MODULES.values())
    ) != len(EMITTER_MODULES):
        raise ValueError("ANN-B emitter root mapping differs from canonical flags")

    verified = verify_closed_native(
        root, raw, trusted_sha256=trusted_sha256, expected=expected
    )
    native = verified.native
    roles = registry if registry is not None else load_module_role_registry()
    files = {entry.path: entry.sha256 for entry in native.artifacts}
    identity = native.expectation.run_identity
    records: list[ModuleExecutionRecord] = []
    for emitter in native.expectation.emitters:
        if emitter.planned_status != "run":
            continue
        spec = roles.get(EMITTER_MODULES[emitter.flag])
        records.append(
            ModuleExecutionRecord(
                module_path=spec.module_path,
                pipeline_stage=spec.pipeline_stage,
                role_description=spec.role_description,
                excel_representation=spec.excel_representation,
                status=ModuleExecutionStatus.EXECUTED,
                reason="Direct successful emitter root; native files verified",
                key_outputs=emitter.artifact_paths,
                provenance_refs=(
                    f"closed-native:sha256:{trusted_sha256}",
                    f"resolved-config:sha256:{identity.config_sha256}",
                    f"invocation-config:sha256:{native.expectation.invocation_config_sha256}",
                    f"git:{identity.git_sha}",
                    *(
                        f"{name}:sha256:{files[name]}"
                        for name in emitter.artifact_paths
                    ),
                ),
                caveat="Emitter artifact evidence only; no transitive execution or financial reliance",
            )
        )
    return reconcile_module_execution_coverage(
        profile=f"closed-native:sha256:{trusted_sha256}",
        actual_records=records,
        registry=roles,
    )
