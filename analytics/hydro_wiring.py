"""Native v14 evaluation wiring for ``hydro_resource`` (#3015)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

_EXCEEDANCE_FIELD_MAP: dict[str, tuple[str, str]] = {
    "P50": ("net_aep_p50_gwh", "capacity_factor_p50_decimal"),
    "P75": ("net_aep_p75_gwh", "capacity_factor_p75_decimal"),
    "P90": ("net_aep_p90_gwh", "capacity_factor_p90_decimal"),
}


class HydroConfig(BaseModel):
    """Strict fail-closed v14 scenario ``hydro:`` configuration block (#3015)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scheme_type: Literal["run_of_river", "pondage"]
    series_mode: Literal["monthly_flow_m3s", "daily_flow_m3s", "fdc_quantiles_m3s"]
    gross_head_m: Any
    penstock_head_loss_pct: Any
    design_flow_m3s: Any
    min_turbine_flow_m3s: Any
    ecological_residual_flow_m3s: Any
    rated_capacity_mw: Any
    turbine_efficiency_pct: Any
    generator_efficiency_pct: Any
    transformer_availability_pct: Any
    pondage_active_storage_m3: Any = None
    initial_pondage_storage_m3: Any = 0.0
    monthly_inflow_m3s: Any = None
    daily_inflow_m3s: Any = None
    fdc_quantiles_m3s: Any = None
    p75_multiplier: Any = None
    p90_multiplier: Any = None
    source_locator: StrictStr
    hydrology_sha256: StrictStr
    data_mode: Literal["synthetic_screening", "authenticated_gauge"]
    exceedance_level: Literal["P50", "P75", "P90"] = "P50"
    tech_key: StrictStr = "hydro"
    adapter_mode: Literal["overwrite", "fill_if_absent", "validate_only"] = "overwrite"
    tolerance_pct: float | None = None
    allow_authenticated_gauge: StrictBool = False
    respect_explicit_cf_override: StrictBool = False

    @field_validator("tech_key")
    @classmethod
    def _validate_tech_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("hydro.tech_key must be non-empty")
        return stripped

    @field_validator("tolerance_pct", mode="before")
    @classmethod
    def _validate_tolerance_pct(cls, value: Any) -> float | None:
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise ValueError("hydro.tolerance_pct must be a finite non-boolean number")
        num = float(value)
        if num < 0.0:
            raise ValueError("hydro.tolerance_pct must be non-negative")
        return num

    def to_plant_spec(self) -> Any:
        """Build the validated ``HydroPlantSpec`` from this scenario block."""
        from hydro_resource.contracts import HydroPlantSpec

        return HydroPlantSpec(
            gross_head_m=self.gross_head_m,
            penstock_head_loss_pct=self.penstock_head_loss_pct,
            design_flow_m3s=self.design_flow_m3s,
            min_turbine_flow_m3s=self.min_turbine_flow_m3s,
            ecological_residual_flow_m3s=self.ecological_residual_flow_m3s,
            rated_capacity_mw=self.rated_capacity_mw,
            turbine_efficiency_pct=self.turbine_efficiency_pct,
            generator_efficiency_pct=self.generator_efficiency_pct,
            transformer_availability_pct=self.transformer_availability_pct,
            scheme_type=self.scheme_type,
            pondage_active_storage_m3=self.pondage_active_storage_m3,
            initial_pondage_storage_m3=self.initial_pondage_storage_m3,
        )

    def to_hydrology_input(self) -> Any:
        """Build the validated ``HydrologySeriesInput`` from this scenario block."""
        from hydro_resource.contracts import HydrologySeriesInput

        return HydrologySeriesInput(
            series_mode=self.series_mode,
            monthly_inflow_m3s=self.monthly_inflow_m3s,
            daily_inflow_m3s=self.daily_inflow_m3s,
            fdc_quantiles_m3s=self.fdc_quantiles_m3s,
            p75_multiplier=self.p75_multiplier,
            p90_multiplier=self.p90_multiplier,
            source_locator=self.source_locator,
            hydrology_sha256=self.hydrology_sha256,
            data_mode=self.data_mode,
        )

    @model_validator(mode="after")
    def _validate_hydro_subcontracts(self) -> HydroConfig:
        self.to_plant_spec()
        self.to_hydrology_input()
        return self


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
    from hydro_resource.cashflow_adapter import build_hydro_cashflow_export
    from hydro_resource.hydro_producer import compute_hydro_assessment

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


def with_hydro_cf_override_precedence(
    merged: Mapping[str, Any],
    expanded: Mapping[str, Any],
) -> dict[str, Any]:
    """Honor explicit coupled CF overrides when the caller did not override ``hydro``."""
    out = dict(merged)
    hydro_raw = out.get("hydro")
    if not isinstance(hydro_raw, Mapping) or "hydro" in expanded:
        return out
    proj_exp = expanded.get("project")
    gen_exp = expanded.get("generation")
    techs_exp = gen_exp.get("technologies") if isinstance(gen_exp, Mapping) else None
    cf_overridden = (
        isinstance(proj_exp, Mapping)
        and any(k in proj_exp for k in ("capacity_factor", "capacity_factor_pct"))
    ) or (
        isinstance(techs_exp, Mapping)
        and any(
            isinstance(block, Mapping)
            and any(k in block for k in ("capacity_factor", "capacity_factor_pct"))
            for block in techs_exp.values()
        )
    )
    if cf_overridden:
        hydro_copy = dict(hydro_raw)
        hydro_copy["respect_explicit_cf_override"] = True
        out["hydro"] = hydro_copy
    return out


def apply_hydro_resource_with_assessment(
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Evaluate a declared ``hydro`` block once, returning ``(patched_cfg, assessment)``."""
    hydro_cfg = parse_hydro_config(config)
    if hydro_cfg is None:
        return dict(config), None
    upstream_dict, cashflow_export = evaluate_hydro_config(hydro_cfg)
    if hydro_cfg.respect_explicit_cf_override:
        patched = dict(config)
    else:
        from hydro_resource.cashflow_adapter import hydro_export_to_scenario_patch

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
