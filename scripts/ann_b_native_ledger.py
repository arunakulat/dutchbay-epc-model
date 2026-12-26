"""Project verified native emitter evidence into the existing ANN-B ledger.

Only the directly evidenced emitter roots are credited. A closed receipt
does not prove invocation of transitive imports, economic correctness,
project applicability, or effective-use authority. Directory annexures
use a separate pinned flat-manifest route. Paired MC uses the closed-pair verifier.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from analytics.emit_selection import EMIT_FLAGS
from app.reports.module_ledger import (
    ModuleCoverageReconciliation,
    ModuleExecutionRecord,
    ModuleExecutionStatus,
    ModuleRoleRegistry,
    load_module_role_registry,
    reconcile_module_execution_coverage,
)

# The scripts CI gate checks these modules by basename (scripts is not a package).
# At runtime use the canonical importable namespace so receipt types have one identity.
if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactBytes,
        ArtifactExpectation,
        ClosedPairExpectation,
        _json,
        _open_at,
        _read_artifact,
        _root_fd,
        _stat_key,
        verify_closed_native,
        verify_closed_pair,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactBytes,
        ArtifactExpectation,
        ClosedPairExpectation,
        _json,
        _open_at,
        _read_artifact,
        _root_fd,
        _stat_key,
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
        "emit_ann_c_joint": "app.reports.ann_c_shared_run",
        "emit_yield_consistency": "app.reports.yield_consistency_emit",
        "emit_feasibility_contract_projection": (
            "app.reports.feasibility_contract_projection_emit"
        ),
        "emit_fx_report": "app.reports.fx_report_emit",
        "emit_feasibility_annexures": "app.reports.feasibility_annexures_emit",
        "emit_bankability_pack": "app.reports.bankability_pack_emit",
        "emit_gis_visual_plates": "analytics.gis.visual_emitter",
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


# Flat directory contracts actually emitted by the four existing emitters.
# Nested integrated-portfolio evidence is deliberately not admitted here.
DIRECTORY_PAYLOADS = MappingProxyType(
    {
        "emit_project_accounting": (
            "accounting-casper.json",
            "accounting.html",
            "accounting.json",
            "accounting.pdf",
            "accounting.xlsx",
        ),
        "emit_risk_debt": (
            "risk-debt-casper.json",
            "risk-debt.html",
            "risk-debt.pdf",
            "risk-debt.xlsx",
        ),
        "emit_joint_spv": (
            "joint-spv-casper.json",
            "joint-spv.html",
            "joint-spv.json",
            "joint-spv.pdf",
            "joint-spv.xlsx",
        ),
        "emit_shared_bess": (
            "shared-bess-casper.json",
            "shared-bess.html",
            "shared-bess.json",
            "shared-bess.pdf",
            "shared-bess.xlsx",
        ),
    }
)


def reconcile_verified_directory_emitter(
    root: Path,
    *,
    emitter_flag: str,
    trusted_manifest_sha256: str,
    expected_receipt_sha256: str,
    registry: ModuleRoleRegistry | None = None,
) -> ModuleCoverageReconciliation:
    """Credit one flat annexure emitter using independently retained pins.

    This is byte/inventory evidence, not a new run-identity or accounting
    verifier. The historical manifest does not carry a full canonical run
    identity; callers must not join this profile to a different run. The
    directory must be quiescent. Nested portfolio annexures are unsupported.
    """
    if emitter_flag not in DIRECTORY_PAYLOADS:
        raise ValueError("unsupported directory emitter")
    if not all(
        re.fullmatch(r"[0-9a-f]{64}", h)
        for h in (trusted_manifest_sha256, expected_receipt_sha256)
    ):
        raise ValueError("invalid directory evidence pin")
    names = DIRECTORY_PAYLOADS[emitter_flag]
    inventory = set(names) | {"manifest.json"}
    fd = _root_fd(root)
    try:
        if set(os.listdir(fd)) != inventory:
            raise ValueError("directory inventory differs from emitter contract")
        manifest, raw, manifest_key = _read_artifact(
            fd, "manifest.json", retain_limit=1024 * 1024
        )
        if raw is None or manifest.sha256 != trusted_manifest_sha256:
            raise ValueError("directory manifest digest mismatch")
        data = _json(raw)
        if not isinstance(data, dict):
            raise ValueError("directory manifest must be an object")
        if emitter_flag == "emit_project_accounting":
            if (
                set(data) != {"schema", "receipt_sha256", "files"}
                or data["schema"] != "private-project-accounting-annexure-v1"
            ):
                raise ValueError("unexpected accounting manifest schema")
        elif (
            set(data) != {"non_reliance_notice", "receipt_sha256", "files"}
            or not isinstance(data["non_reliance_notice"], str)
            or not data["non_reliance_notice"].strip()
        ):
            raise ValueError("unexpected directory manifest schema")
        if data["receipt_sha256"] != expected_receipt_sha256:
            raise ValueError("directory receipt identity mismatch")
        files = data["files"]
        if not isinstance(files, dict) or set(files) != set(names):
            raise ValueError("directory manifest payload differs from contract")
        keys = {"manifest.json": manifest_key}
        for name in names:
            artifact, _, key = _read_artifact(fd, name)
            if artifact.sha256 != files[name]:
                raise ValueError("directory artifact digest mismatch")
            keys[name] = key
        # Reuse the canonical no-follow readers and identity check. This is
        # not an atomic snapshot or substitute for exclusive writer custody.
        for name, key in keys.items():
            reopened = _open_at(fd, name)
            try:
                if _stat_key(os.fstat(reopened)) != key:
                    raise ValueError("directory artifact changed during capture")
            finally:
                os.close(reopened)
        if set(os.listdir(fd)) != inventory:
            raise ValueError("directory inventory changed during capture")
        reopened = _root_fd(root)
        try:
            if _stat_key(os.fstat(reopened))[:2] != _stat_key(os.fstat(fd))[:2]:
                raise ValueError("directory root changed during capture")
        finally:
            os.close(reopened)
    finally:
        os.close(fd)
    roles = registry if registry is not None else load_module_role_registry()
    spec = roles.get(EMITTER_MODULES[emitter_flag])
    record = ModuleExecutionRecord(
        module_path=spec.module_path,
        pipeline_stage=spec.pipeline_stage,
        role_description=spec.role_description,
        excel_representation=spec.excel_representation,
        status=ModuleExecutionStatus.EXECUTED,
        reason="Caller-pinned flat annexure manifest and exact inventory verified",
        key_outputs=tuple(sorted(inventory)),
        provenance_refs=(
            f"directory-manifest:sha256:{trusted_manifest_sha256}",
            f"directory-receipt:sha256:{expected_receipt_sha256}",
            *(f"{name}:sha256:{files[name]}" for name in names),
        ),
        caveat="Directory evidence only; no full run identity, transitive execution, or financial reliance",
    )
    return reconcile_module_execution_coverage(
        profile=f"directory:{emitter_flag}:sha256:{trusted_manifest_sha256}",
        actual_records=[record],
        registry=roles,
    )
