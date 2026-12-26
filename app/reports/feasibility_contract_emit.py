"""Opt-in emitter adapter for Dolphin 3C/3D feasibility contracts & LiteParse shadow (#2899).

Imports and orchestrates the four final quarantined governance/contract modules read-only
without weakening any charter invariant or lifting active HOLDs:

1. ``analytics.feasibility_result_projection`` (D3C-1a pure projection)
2. ``analytics.feasibility_report_contract.context_binding`` (D3C-1b candidate binding)
3. ``analytics.feasibility_report_contract.editorial_knowledge_register`` (knowledge bundle)
4. ``analytics.contracts.liteparse_shadow_adapter`` (quarantined shadow OCR gate)

All surfaces stay default-off and fail-closed: ``report_go=False``,
``board_release_ready=False``, ``release_authorized=False``,
``allow_production_index_write=False``, ``ocria_commercial_licence_gated=True``, and
active ``HOLD_UNION`` preserved unconditionally.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from analytics.contracts.liteparse_shadow_adapter import (
    DEFAULT_ENABLED,
    OCRIA_COMMERCIAL_LICENCE_GATED,
    LiteParseShadowConfig,
    ShadowExtractionEnvelope,
    evaluate_dual_backend_discrepancy,
    validate_shadow_extraction,
)
from analytics.contracts_v14 import D3BExecutionSuccess
from analytics.feasibility_report_contract import EvaluationRequest, ProjectCase
from analytics.feasibility_report_contract.context_binding import (
    BlockedD3CContextBinding,
    D3CContextBindingCandidate,
    GovernedArtifactPayload,
    bind_d3c_context,
)
from analytics.feasibility_report_contract.editorial_knowledge_register import (
    IterationRegister,
    KnowledgeInventory,
    verify_knowledge_and_iteration_bundle,
)
from analytics.feasibility_result_projection import project_d3b_result
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION


class FeasibilityContractEmitError(ValueError):
    """Raised when feasibility contract emitter inputs violate fail-closed invariants."""


_ALLOWED_SURFACES_KEYS = frozenset(
    {
        "enabled",
        "allow_release",
        "dolphin_3c3d",
        "editorial_knowledge",
        "liteparse_shadow",
    }
)


def _is_allowed_host_mount_symlink(ancestor: Path) -> bool:
    """Allow macOS /private firmlinks and direct /Users/<user>/<mount> -> /Volumes/... symlinks."""
    try:
        resolved = ancestor.resolve()
    except (OSError, RuntimeError):
        return False
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    return (
        ancestor.parent.parent == Path("/Users")
        and ancestor.is_dir()
        and resolved.parts[:2] == ("/", "Volumes")
        and resolved != Path("/Volumes")
    )


def _reject_symlinked_repo_root(repo_root: Path) -> None:
    if not isinstance(repo_root, Path):
        raise FeasibilityContractEmitError(
            f"repo_root must be a Path or None; got {type(repo_root).__name__}"
        )
    if os.path.islink(repo_root) or repo_root.is_symlink():
        raise FeasibilityContractEmitError(
            f"repo_root must not be a symlink: {repo_root}"
        )
    for ancestor in repo_root.parents:
        if ancestor.is_symlink() and not _is_allowed_host_mount_symlink(ancestor):
            raise FeasibilityContractEmitError(
                f"repo_root ancestor must not be a symlink: {ancestor}"
            )


def _refuse_release_flag(allow_release: Any) -> None:
    if type(allow_release) is not bool or allow_release is not False:
        raise FeasibilityContractEmitError(
            "release authorization cannot be enabled via feasibility_contract_emit "
            f"(got allow_release={allow_release!r})"
        )


def _base_hold_envelope() -> dict[str, Any]:
    return {
        "report_go": False,
        "board_release_ready": False,
        "release_authorized": False,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
    }


def evaluate_dolphin_3c3d_projection_and_binding(
    *,
    d3b_success: D3BExecutionSuccess | None = None,
    project_case: ProjectCase | None = None,
    request: EvaluationRequest | None = None,
    authority_id: str | None = None,
    artifact_payloads: Sequence[GovernedArtifactPayload] | None = None,
    allow_release: bool = False,
) -> dict[str, Any]:
    """Evaluate D3C-1a projection and optional D3C-1b context binding read-only.

    Returns an honest ``not_configured`` envelope when ``d3b_success`` is omitted. When
    any D3C-1b binding argument is provided, all four binding arguments are required so
    partial context bindings are never silently skipped.
    """
    _refuse_release_flag(allow_release)
    if d3b_success is None:
        if any(
            arg is not None
            for arg in (project_case, request, authority_id, artifact_payloads)
        ):
            raise FeasibilityContractEmitError(
                "d3b_success is required whenever D3C-1b binding arguments are supplied"
            )
        return {
            "status": "not_configured",
            "projection_status": "not_configured",
            "binding_status": "not_configured",
            **_base_hold_envelope(),
        }

    projection = project_d3b_result(d3b_success)
    out: dict[str, Any] = {
        "status": "projected",
        "projection_status": "projected",
        "binding_status": "not_configured",
        "projection_schema": projection.schema_id,
        **_base_hold_envelope(),
    }

    binding_args = (project_case, request, authority_id, artifact_payloads)
    if any(arg is not None for arg in binding_args):
        if any(arg is None for arg in binding_args):
            raise FeasibilityContractEmitError(
                "D3C-1b context binding requires all four of project_case, request, "
                "authority_id, and artifact_payloads together"
            )
        assert project_case is not None
        assert request is not None
        assert authority_id is not None
        assert artifact_payloads is not None
        outcome = bind_d3c_context(
            project_case=project_case,
            request=request,
            success=d3b_success,
            projection=projection,
            authority_id=authority_id,
            artifact_payloads=tuple(artifact_payloads),
        )
        if isinstance(outcome, BlockedD3CContextBinding):
            out["status"] = "binding_blocked"
            out["binding_status"] = "blocked"
            out["block_code"] = str(outcome.code)
            out["block_pointer"] = outcome.pointer
            out["block_detail"] = outcome.detail
        elif isinstance(outcome, D3CContextBindingCandidate):
            out["status"] = "candidate_bound"
            out["binding_status"] = "candidate_bound"
            out["d3b_success_content_digest"] = str(
                outcome.d3b_execution_success_content_digest
            )
            out["achieved_grade"] = str(outcome.achieved_grade)
            out["contract_release_status"] = str(outcome.release_status)
        else:
            raise FeasibilityContractEmitError(
                f"unexpected bind_d3c_context outcome type: {type(outcome).__name__}"
            )
    return out


def evaluate_editorial_knowledge_register(
    *,
    inventory: KnowledgeInventory | None = None,
    iteration_register: IterationRegister | None = None,
    repo_root: Path | None = None,
    allow_release: bool = False,
) -> dict[str, Any]:
    """Validate an editorial knowledge inventory and iteration register bundle read-only."""
    _refuse_release_flag(allow_release)
    if repo_root is not None:
        _reject_symlinked_repo_root(repo_root)
    if inventory is None and iteration_register is None:
        return {
            "status": "not_configured",
            "report_writer_go": False,
            **_base_hold_envelope(),
        }
    if inventory is None or iteration_register is None:
        raise FeasibilityContractEmitError(
            "both inventory and iteration_register are required together"
        )
    receipt = verify_knowledge_and_iteration_bundle(
        inventory, iteration_register, repo_root=repo_root
    )
    return {
        "status": "verified",
        "knowledge_total": receipt.knowledge_total,
        "canonical_module_count": receipt.canonical_module_count,
        "canonical_doc_count": receipt.canonical_doc_count,
        "private_pointer_count": receipt.private_pointer_count,
        "superseded_count": receipt.superseded_count,
        "iteration_count": receipt.iteration_count,
        "converged": receipt.converged,
        "qualification": receipt.qualification,
        "report_writer_go": False,
        **_base_hold_envelope(),
    }


def evaluate_liteparse_shadow_quarantine(
    *,
    config: Mapping[str, Any] | LiteParseShadowConfig | None = None,
    baseline_config: Mapping[str, Any] | LiteParseShadowConfig | None = None,
    baseline_kwargs: Mapping[str, Any] | None = None,
    candidate_kwargs: Mapping[str, Any] | None = None,
    baseline_envelope: ShadowExtractionEnvelope | None = None,
    candidate_envelope: ShadowExtractionEnvelope | None = None,
    allow_release: bool = False,
) -> dict[str, Any]:
    """Evaluate quarantined dual-backend LiteParse shadow extraction (default-off)."""
    _refuse_release_flag(allow_release)
    if config is None:
        return {
            "status": "disabled_default_off",
            "default_enabled": DEFAULT_ENABLED,
            "allow_production_index_write": False,
            "ocria_commercial_licence_gated": OCRIA_COMMERCIAL_LICENCE_GATED,
            **_base_hold_envelope(),
        }
    if isinstance(config, LiteParseShadowConfig):
        shadow_cfg = config
    elif isinstance(config, Mapping):
        raw_cfg = dict(config)
        if "enabled" in raw_cfg and type(raw_cfg["enabled"]) is not bool:
            raise FeasibilityContractEmitError(
                f"liteparse_shadow.enabled must be a boolean; got {raw_cfg['enabled']!r}"
            )
        shadow_cfg = LiteParseShadowConfig(**raw_cfg)
    else:
        raise FeasibilityContractEmitError(
            "liteparse_shadow config must be a mapping, LiteParseShadowConfig, or None"
        )

    if not shadow_cfg.enabled:
        return {
            "status": "disabled_default_off",
            "default_enabled": DEFAULT_ENABLED,
            "allow_production_index_write": False,
            "ocria_commercial_licence_gated": OCRIA_COMMERCIAL_LICENCE_GATED,
            **_base_hold_envelope(),
        }

    have_envelopes = baseline_envelope is not None or candidate_envelope is not None
    have_kwargs = baseline_kwargs is not None or candidate_kwargs is not None
    if have_envelopes and have_kwargs:
        raise FeasibilityContractEmitError(
            "pass either envelopes or extraction kwargs, not both"
        )
    if have_envelopes:
        if baseline_envelope is None or candidate_envelope is None:
            raise FeasibilityContractEmitError(
                "both baseline_envelope and candidate_envelope are required"
            )
        base_env = baseline_envelope
        cand_env = candidate_envelope
    elif have_kwargs:
        if baseline_kwargs is None or candidate_kwargs is None:
            raise FeasibilityContractEmitError(
                "both baseline_kwargs and candidate_kwargs are required"
            )
        if baseline_config is None:
            base_cfg = LiteParseShadowConfig(enabled=True, backend="tesseract")
        elif isinstance(baseline_config, LiteParseShadowConfig):
            base_cfg = baseline_config
        elif isinstance(baseline_config, Mapping):
            base_cfg = LiteParseShadowConfig(**dict(baseline_config))
        else:
            raise FeasibilityContractEmitError(
                "baseline_config must be a mapping, LiteParseShadowConfig, or None"
            )
        base_env = validate_shadow_extraction(config=base_cfg, **dict(baseline_kwargs))
        cand_env = validate_shadow_extraction(
            config=shadow_cfg, **dict(candidate_kwargs)
        )
    else:
        raise FeasibilityContractEmitError(
            "enabled liteparse_shadow requires envelopes or extraction kwargs"
        )

    gate = evaluate_dual_backend_discrepancy(base_env, cand_env)
    return {
        "status": "shadow_evaluated",
        "gate_passed": gate.passed,
        "reason_code": gate.reason_code,
        "baseline_backend": gate.baseline_backend,
        "candidate_backend": gate.candidate_backend,
        "baseline_table_cells": gate.baseline_table_cells,
        "candidate_table_cells": gate.candidate_table_cells,
        "baseline_blocks": gate.baseline_blocks,
        "candidate_blocks": gate.candidate_blocks,
        "missing_pages": list(gate.missing_pages),
        "missing_table_cells": gate.missing_table_cells,
        "missing_covered_chars": gate.missing_covered_chars,
        "default_enabled": DEFAULT_ENABLED,
        "allow_production_index_write": False,
        "ocria_commercial_licence_gated": OCRIA_COMMERCIAL_LICENCE_GATED,
        **_base_hold_envelope(),
    }


def evaluate_feasibility_contract_surfaces(
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Evaluate all three opt-in feasibility-contract surfaces for ``bankability_pack_emit``.

    Returns ``None`` when ``config`` is omitted or ``enabled`` is ``False`` so existing
    bankability pack receipts remain byte-identical.
    """
    if config is None:
        return None
    if not isinstance(config, Mapping):
        raise FeasibilityContractEmitError(
            f"feasibility_contract_surfaces must be a mapping; got {type(config).__name__}"
        )
    non_str = [k for k in config if not isinstance(k, str)]
    if non_str:
        raise FeasibilityContractEmitError(
            "feasibility_contract_surfaces keys must be strings; got: "
            f"{', '.join(sorted(repr(k) for k in non_str))}"
        )
    unknown = set(config) - _ALLOWED_SURFACES_KEYS
    if unknown:
        raise FeasibilityContractEmitError(
            "feasibility_contract_surfaces unexpected key(s): "
            f"{', '.join(sorted(str(k) for k in unknown))}"
        )
    enabled = config.get("enabled", False)
    if type(enabled) is not bool:
        raise FeasibilityContractEmitError(
            f"feasibility_contract_surfaces.enabled must be a boolean; got {enabled!r}"
        )
    allow_release = config.get("allow_release", False)
    _refuse_release_flag(allow_release)
    if not enabled:
        return None

    d3c_raw = config.get("dolphin_3c3d")
    d3c_kwargs = dict(d3c_raw) if isinstance(d3c_raw, Mapping) else {}
    if d3c_raw is not None and not isinstance(d3c_raw, Mapping):
        raise FeasibilityContractEmitError(
            "feasibility_contract_surfaces.dolphin_3c3d must be a mapping"
        )
    ek_raw = config.get("editorial_knowledge")
    ek_kwargs = dict(ek_raw) if isinstance(ek_raw, Mapping) else {}
    if ek_raw is not None and not isinstance(ek_raw, Mapping):
        raise FeasibilityContractEmitError(
            "feasibility_contract_surfaces.editorial_knowledge must be a mapping"
        )
    lp_raw = config.get("liteparse_shadow")
    lp_kwargs = dict(lp_raw) if isinstance(lp_raw, Mapping) else {}
    if lp_raw is not None and not isinstance(lp_raw, Mapping):
        raise FeasibilityContractEmitError(
            "feasibility_contract_surfaces.liteparse_shadow must be a mapping"
        )

    return {
        "dolphin_3c3d": evaluate_dolphin_3c3d_projection_and_binding(**d3c_kwargs),
        "editorial_knowledge": evaluate_editorial_knowledge_register(**ek_kwargs),
        "liteparse_shadow": evaluate_liteparse_shadow_quarantine(**lp_kwargs),
        "allow_production_index_write": False,
        "ocria_commercial_licence_gated": OCRIA_COMMERCIAL_LICENCE_GATED,
        **_base_hold_envelope(),
    }


__all__ = [
    "FeasibilityContractEmitError",
    "evaluate_dolphin_3c3d_projection_and_binding",
    "evaluate_editorial_knowledge_register",
    "evaluate_feasibility_contract_surfaces",
    "evaluate_liteparse_shadow_quarantine",
]
