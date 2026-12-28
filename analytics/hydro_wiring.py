"""Native v14 evaluation wiring for ``hydro_resource`` (#3015)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from analytics.contracts_v14 import HydroConfig
from hydro_resource.cashflow_adapter import (
    build_hydro_cashflow_export,
    hydro_export_to_scenario_patch,
)
from hydro_resource.hydro_producer import compute_hydro_assessment

_EXCEEDANCE_FIELD_MAP: dict[str, tuple[str, str]] = {
    "P50": ("net_aep_p50_gwh", "capacity_factor_p50_decimal"),
    "P75": ("net_aep_p75_gwh", "capacity_factor_p75_decimal"),
    "P90": ("net_aep_p90_gwh", "capacity_factor_p90_decimal"),
}


def parse_hydro_config(config: Mapping[str, Any]) -> HydroConfig | None:
    """Parse and strictly validate a scenario's ``hydro`` block when present."""
    if not isinstance(config, Mapping):
        raise ValueError(
            f"scenario configuration must be a mapping; got {type(config).__name__}"
        )
    raw_hydro = config.get("hydro")
    if raw_hydro is None:
        if config.get("generation_tech") == "hydro":
            raise ValueError(
                "generation_tech='hydro' requires a non-empty 'hydro' configuration block (#3015)"
            )
        return None
    if not isinstance(raw_hydro, Mapping):
        raise ValueError(
            f"hydro configuration block must be a mapping; got {type(raw_hydro).__name__}"
        )
    try:
        return HydroConfig.model_validate(dict(raw_hydro))
    except (ValidationError, ValueError) as exc:
        raise ValueError(f"invalid hydro configuration: {exc}") from exc


def evaluate_hydro_config(
    hydro_cfg: HydroConfig,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run ``hydro_resource`` assessment and build the verified cashflow export."""
    upstream = compute_hydro_assessment(
        hydro_cfg.to_plant_spec(),
        hydro_cfg.to_hydrology_input(),
        allow_authenticated_gauge=hydro_cfg.allow_authenticated_gauge,
    )
    upstream_dict = upstream.model_dump(mode="json")
    cashflow_export = build_hydro_cashflow_export(
        upstream_dict,
        scenario=hydro_cfg.exceedance_level,
    )
    return upstream_dict, cashflow_export


def apply_hydro_resource_with_assessment(
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Evaluate a declared ``hydro`` block once, returning ``(patched_cfg, assessment)``."""
    hydro_cfg = parse_hydro_config(config)
    if hydro_cfg is None:
        return dict(config), None
    upstream_dict, cashflow_export = evaluate_hydro_config(hydro_cfg)
    patched = hydro_export_to_scenario_patch(
        config,
        cashflow_export,
        adapter_mode=hydro_cfg.adapter_mode,
        tolerance_pct=hydro_cfg.tolerance_pct,
        tech_key=hydro_cfg.tech_key,
        scenario=hydro_cfg.exceedance_level,
        upstream_export=upstream_dict,
    )
    aep_key, cf_key = _EXCEEDANCE_FIELD_MAP[hydro_cfg.exceedance_level]
    assessment = {
        **upstream_dict,
        "exceedance_level": hydro_cfg.exceedance_level,
        "tech_key": hydro_cfg.tech_key,
        "adapter_mode": hydro_cfg.adapter_mode,
        "selected_aep_gwh": cashflow_export[aep_key],
        "selected_capacity_factor": cashflow_export[cf_key],
        "cashflow_export_sha256": cashflow_export["cashflow_export_sha256"],
    }
    return patched, assessment


def apply_hydro_resource_option(config: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a declared ``hydro`` block and patch v14 generation/CF inputs."""
    patched, _ = apply_hydro_resource_with_assessment(config)
    return patched


def validate_hydro_block_for_schema_guard(config: Mapping[str, Any]) -> None:
    """Fail-closed validation entry point for ``analytics.schema_guard``."""
    hydro_cfg = parse_hydro_config(config)
    if hydro_cfg is None:
        return
    evaluate_hydro_config(hydro_cfg)
