"""Project verified native emitter evidence into the existing ANN-B ledger.

Only the directly evidenced emitter roots are credited. A closed receipt
does not prove invocation of transitive imports, economic correctness,
project applicability, or effective-use authority. Directory annexures
need their own existing verification routes. Paired MC uses the closed-pair verifier.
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
    ArtifactBytes,
    ArtifactExpectation,
    ClosedPairExpectation,
    verify_closed_native,
    verify_closed_pair,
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
    verified = verify_closed_native(
        root, raw, trusted_sha256=trusted_sha256, expected=expected
    )
    native = verified.native
    return _reconcile_plan(
        native.expectation,
        native.artifacts,
        trusted_sha256=trusted_sha256,
        receipt_kind="closed-native",
        registry=registry,
    )


def reconcile_verified_paired_emitters(
    root: Path,
    raw: bytes,
    *,
    trusted_sha256: str,
    expected: ClosedPairExpectation,
    registry: ModuleRoleRegistry | None = None,
) -> ModuleCoverageReconciliation:
    """Use the canonical closed paired verifier before crediting direct roots.

    The expected plan must contain the current canonical emitter population.
    Historical plans are not upgraded or padded to bypass validation. The
    capital-risk plot is credited only after its ownership is verified.
    """
    verified = verify_closed_pair(
        root, raw, trusted_sha256=trusted_sha256, expected=expected
    )
    return _reconcile_plan(
        verified.expectation.native,
        verified.artifacts,
        trusted_sha256=trusted_sha256,
        receipt_kind="closed-pair",
        registry=registry,
        capital_plot=verified.expectation.plot_path,
    )


def _reconcile_plan(
    expected: ArtifactExpectation,
    artifacts: tuple[ArtifactBytes, ...],
    *,
    trusted_sha256: str,
    receipt_kind: str,
    registry: ModuleRoleRegistry | None,
    capital_plot: str | None = None,
) -> ModuleCoverageReconciliation:
    if set(EMITTER_MODULES) != set(EMIT_FLAGS) or len(
        set(EMITTER_MODULES.values())
    ) != len(EMITTER_MODULES):
        raise ValueError("ANN-B emitter root mapping differs from canonical flags")
    roles = registry if registry is not None else load_module_role_registry()
    files = {entry.path: entry.sha256 for entry in artifacts}
    identity = expected.run_identity
    records: list[ModuleExecutionRecord] = []
    for emitter in expected.emitters:
        if emitter.planned_status != "run":
            continue
        spec = roles.get(EMITTER_MODULES[emitter.flag])
        outputs = emitter.artifact_paths
        if (
            capital_plot is not None
            and emitter.flag == "emit_capital_risk_report"
            and capital_plot not in outputs
        ):
            outputs = tuple(sorted((*outputs, capital_plot)))
        cohort = (
            (f"cohort:{expected.cohort_content_id}",)
            if expected.cohort_content_id is not None
            else ()
        )
        records.append(
            ModuleExecutionRecord(
                module_path=spec.module_path,
                pipeline_stage=spec.pipeline_stage,
                role_description=spec.role_description,
                excel_representation=spec.excel_representation,
                status=ModuleExecutionStatus.EXECUTED,
                reason="Direct successful emitter root; native files verified",
                key_outputs=outputs,
                provenance_refs=(
                    f"{receipt_kind}:sha256:{trusted_sha256}",
                    f"resolved-config:sha256:{identity.config_sha256}",
                    f"invocation-config:sha256:{expected.invocation_config_sha256}",
                    f"git:{identity.git_sha}",
                    *cohort,
                    *(f"{name}:sha256:{files[name]}" for name in outputs),
                ),
                caveat="Emitter artifact evidence only; no transitive execution or financial reliance",
            )
        )
    return reconcile_module_execution_coverage(
        profile=f"{receipt_kind}:sha256:{trusted_sha256}",
        actual_records=records,
        registry=roles,
    )
