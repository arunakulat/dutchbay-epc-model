"""Pure-dict frozen-export adapter bridging mini-hydro outputs to v14 scenarios (#2634).

Deliberately imports NO physics producer module (neither ``hydro_resource.hydro_producer``
nor ``hydro_resource.contracts``), mirroring ``solar_resource.cashflow_adapter``. Only
stdlib, ``yaml``, ``pydantic`` and ``finance.tech_types.is_storage_type`` are imported.
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from finance.tech_types import is_storage_type

__all__ = [
    "HydroAdapterDriftError",
    "HydroAdapterMode",
    "HydroCashflowExport",
    "HydroScenarioLevel",
    "build_hydro_cashflow_export",
    "hydro_export_to_scenario_patch",
]

HydroAdapterMode = Literal["overwrite", "fill_if_absent", "validate_only"]
HydroScenarioLevel = Literal["P50", "P75", "P90"]

_DEFAULTS_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "hydro" / "physical_defaults.yaml"
)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_MODES = frozenset({"overwrite", "fill_if_absent", "validate_only"})
_VALID_SCENARIOS = frozenset({"P50", "P75", "P90"})


@lru_cache(maxsize=1)
def _load_adapter_defaults() -> dict[str, float]:
    raw = yaml.safe_load(_DEFAULTS_PATH.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"invalid hydro defaults YAML: {_DEFAULTS_PATH}")
    return {
        "default_tolerance_pct": float(raw["default_tolerance_pct"]),
        "capacity_identity_tol": float(raw["capacity_identity_tol"]),
        "pct_scale": float(raw["pct_scale"]),
    }


def _is_finite_real(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


class HydroAdapterDriftError(ValueError):
    """Raised when a frozen hydro export disagrees with a scenario beyond tolerance."""

    def __init__(
        self,
        field: str,
        hydro_value: float | None,
        scenario_value: float | None,
        drift_pct: float | None,
        tolerance_pct: float,
        mode: str,
    ) -> None:
        self.field = field
        self.hydro_value = hydro_value
        self.scenario_value = scenario_value
        self.drift_pct = drift_pct
        self.tolerance_pct = tolerance_pct
        self.mode = mode
        if drift_pct is None:
            msg = (
                f"[{mode}] field '{field}': scenario value missing "
                f"(hydro_value={hydro_value!r}, scenario_value={scenario_value!r})"
            )
        else:
            msg = (
                f"[{mode}] field '{field}': drift {drift_pct:.3f}% exceeds "
                f"tolerance {tolerance_pct:.3f}% "
                f"(hydro_value={hydro_value!r}, scenario_value={scenario_value!r})"
            )
        super().__init__(msg)


class HydroCashflowExport(BaseModel):
    """Typed boundary contract for a frozen mini-hydro cashflow export JSON."""

    model_config = ConfigDict(extra="allow", frozen=True)

    rated_capacity_mw: float
    net_aep_p50_gwh: float
    net_aep_p75_gwh: float
    net_aep_p90_gwh: float
    capacity_factor_p50_decimal: float
    capacity_factor_p75_decimal: float
    capacity_factor_p90_decimal: float
    export_sha256: StrictStr
    bankable: StrictBool
    data_mode: Literal["synthetic_screening", "authenticated_gauge"]
    scenario: HydroScenarioLevel = "P50"

    @field_validator(
        "rated_capacity_mw",
        "net_aep_p50_gwh",
        "net_aep_p75_gwh",
        "net_aep_p90_gwh",
        "capacity_factor_p50_decimal",
        "capacity_factor_p75_decimal",
        "capacity_factor_p90_decimal",
        mode="before",
    )
    @classmethod
    def _validate_real(cls, value: Any) -> float:
        if not _is_finite_real(value):
            raise ValueError("hydro export numeric field must be finite and non-bool")
        return float(value)

    @field_validator("export_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _HEX64_RE.fullmatch(value):
            raise ValueError(
                "export_sha256 must be a 64-character lowercase hex SHA-256"
            )
        return value

    @model_validator(mode="after")
    def _validate_bounds(self) -> HydroCashflowExport:
        if self.rated_capacity_mw <= 0:
            raise ValueError("rated_capacity_mw must be > 0")
        if (
            not 0
            <= self.net_aep_p90_gwh
            <= self.net_aep_p75_gwh
            <= self.net_aep_p50_gwh
        ):
            raise ValueError("AEP must satisfy 0 <= P90 <= P75 <= P50")
        for cf in (
            self.capacity_factor_p50_decimal,
            self.capacity_factor_p75_decimal,
            self.capacity_factor_p90_decimal,
        ):
            if not 0 <= cf <= 1:
                raise ValueError("capacity_factor_*_decimal must lie in [0, 1]")
        expected_bankable = self.data_mode == "authenticated_gauge"
        if self.bankable is not expected_bankable:
            raise ValueError(
                f"bankable ({self.bankable}) disagrees with data_mode ({self.data_mode!r})"
            )
        return self


def build_hydro_cashflow_export(
    export: Mapping[str, Any],
    *,
    scenario: HydroScenarioLevel = "P50",
) -> dict[str, Any]:
    """Extract a minimal validated cashflow-export dict from a hydro assessment export."""
    if scenario not in _VALID_SCENARIOS:
        raise ValueError(f"unsupported scenario level: {scenario!r}")
    if not isinstance(export, Mapping):
        raise ValueError("export must be a mapping")
    payload = {
        "rated_capacity_mw": export.get("rated_capacity_mw"),
        "net_aep_p50_gwh": export.get("net_aep_p50_gwh"),
        "net_aep_p75_gwh": export.get("net_aep_p75_gwh"),
        "net_aep_p90_gwh": export.get("net_aep_p90_gwh"),
        "capacity_factor_p50_decimal": export.get("capacity_factor_p50_decimal"),
        "capacity_factor_p75_decimal": export.get("capacity_factor_p75_decimal"),
        "capacity_factor_p90_decimal": export.get("capacity_factor_p90_decimal"),
        "export_sha256": export.get("export_sha256"),
        "bankable": export.get("bankable"),
        "data_mode": export.get("data_mode"),
        "scenario": scenario,
    }
    try:
        validated = HydroCashflowExport.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"invalid hydro assessment export: {exc}") from exc
    return validated.model_dump(mode="json")


def _symmetric_drift_pct(
    hydro_val: float, scenario_val: float, pct_scale: float
) -> float:
    denom = max(abs(hydro_val), abs(scenario_val))
    if denom == 0.0:
        return 0.0
    return abs(hydro_val - scenario_val) / denom * pct_scale


def _selected_aep_and_cf(
    parsed: HydroCashflowExport, scenario: HydroScenarioLevel
) -> tuple[float, float]:
    if scenario == "P50":
        return parsed.net_aep_p50_gwh, parsed.capacity_factor_p50_decimal
    if scenario == "P75":
        return parsed.net_aep_p75_gwh, parsed.capacity_factor_p75_decimal
    return parsed.net_aep_p90_gwh, parsed.capacity_factor_p90_decimal


def _reblend_project_capacity_factor(cfg: dict[str, Any]) -> None:
    generation = cfg.get("generation")
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if not isinstance(techs, Mapping):
        return
    weighted_sum = 0.0
    total_cap = 0.0
    for name, block in techs.items():
        if not isinstance(block, Mapping) or is_storage_type(block.get("type")):
            continue
        cap = block.get("capacity_mw")
        cf = block.get("capacity_factor")
        if cap is None or cf is None:
            continue
        if not (_is_finite_real(cap) and _is_finite_real(cf)):
            raise ValueError(
                f"generation.technologies.{name} capacity_mw/capacity_factor must be finite"
            )
        weighted_sum += float(cap) * float(cf)
        total_cap += float(cap)
    if total_cap > 0.0:
        proj = cfg.setdefault("project", {})
        if isinstance(proj, dict):
            proj["capacity_factor"] = weighted_sum / total_cap


def hydro_export_to_scenario_patch(
    scenario_config: Mapping[str, Any],
    hydro_export: Mapping[str, Any],
    *,
    adapter_mode: HydroAdapterMode = "fill_if_absent",
    tolerance_pct: float | None = None,
    tech_key: str = "hydro",
    scenario: HydroScenarioLevel = "P50",
) -> dict[str, Any]:
    """Patch ``generation.technologies.<tech_key>`` from a frozen hydro export."""
    if not isinstance(scenario_config, Mapping):
        raise ValueError("scenario_config must be a mapping")
    if not isinstance(hydro_export, Mapping):
        raise ValueError("hydro_export must be a mapping")
    if adapter_mode not in _VALID_MODES:
        raise ValueError(f"unsupported adapter_mode: {adapter_mode!r}")
    if scenario not in _VALID_SCENARIOS:
        raise ValueError(f"unsupported scenario level: {scenario!r}")
    if not isinstance(tech_key, str) or not tech_key.strip():
        raise ValueError("tech_key must be a non-empty string")

    defaults = _load_adapter_defaults()
    tol = (
        defaults["default_tolerance_pct"]
        if tolerance_pct is None
        else float(tolerance_pct)
    )
    if isinstance(tolerance_pct, bool) or not math.isfinite(tol) or tol < 0.0:
        raise ValueError("tolerance_pct must be finite and non-negative")

    try:
        parsed = HydroCashflowExport.model_validate(dict(hydro_export))
    except ValidationError as exc:
        raise ValueError(f"invalid hydro_export payload: {exc}") from exc
    if parsed.scenario != scenario:
        raise ValueError(
            f"hydro_export scenario ({parsed.scenario!r}) disagrees with requested "
            f"scenario ({scenario!r})"
        )

    patched = copy.deepcopy(dict(scenario_config))
    gen_raw = patched.get("generation")
    if gen_raw is None:
        if adapter_mode == "validate_only":
            raise HydroAdapterDriftError(
                f"generation.technologies.{tech_key}.capacity_mw",
                parsed.rated_capacity_mw,
                None,
                None,
                tol,
                adapter_mode,
            )
        gen_block: dict[str, Any] = {}
        patched["generation"] = gen_block
    elif isinstance(gen_raw, dict):
        gen_block = gen_raw
    else:
        raise ValueError("scenario_config['generation'] must be a mapping")

    techs_raw = gen_block.get("technologies")
    if techs_raw is None:
        if adapter_mode == "validate_only":
            raise HydroAdapterDriftError(
                f"generation.technologies.{tech_key}.capacity_mw",
                parsed.rated_capacity_mw,
                None,
                None,
                tol,
                adapter_mode,
            )
        techs_block: dict[str, Any] = {}
        gen_block["technologies"] = techs_block
    elif isinstance(techs_raw, dict):
        techs_block = techs_raw
    else:
        raise ValueError("generation.technologies must be a mapping")

    existing_raw = techs_block.get(tech_key)
    if existing_raw is None:
        if adapter_mode == "validate_only":
            raise HydroAdapterDriftError(
                f"generation.technologies.{tech_key}.capacity_mw",
                parsed.rated_capacity_mw,
                None,
                None,
                tol,
                adapter_mode,
            )
        tech_block: dict[str, Any] = {}
        techs_block[tech_key] = tech_block
    elif isinstance(existing_raw, dict):
        tech_block = existing_raw
    else:
        raise ValueError(f"generation.technologies.{tech_key} must be a mapping")

    # Capacity is a committed commercial nameplate: refuse real mismatch in every mode.
    if "capacity_mw" in tech_block and tech_block["capacity_mw"] is not None:
        scen_cap_raw = tech_block["capacity_mw"]
        if not _is_finite_real(scen_cap_raw):
            raise ValueError(
                f"generation.technologies.{tech_key}.capacity_mw must be finite"
            )
        scen_cap = float(scen_cap_raw)
        cap_tol = max(
            defaults["capacity_identity_tol"],
            defaults["capacity_identity_tol"] * parsed.rated_capacity_mw,
        )
        if abs(scen_cap - parsed.rated_capacity_mw) > cap_tol:
            drift = _symmetric_drift_pct(
                parsed.rated_capacity_mw, scen_cap, defaults["pct_scale"]
            )
            raise HydroAdapterDriftError(
                f"generation.technologies.{tech_key}.capacity_mw",
                parsed.rated_capacity_mw,
                scen_cap,
                drift,
                tol,
                adapter_mode,
            )

    exp_aep, exp_cf = _selected_aep_and_cf(parsed, scenario)
    target_fields = (
        ("capacity_mw", parsed.rated_capacity_mw),
        ("capacity_factor", exp_cf),
        ("aep_gwh", exp_aep),
    )

    wrote = False
    for field_name, hydro_val in target_fields:
        dotted = f"generation.technologies.{tech_key}.{field_name}"
        present = field_name in tech_block and tech_block[field_name] is not None
        if adapter_mode == "overwrite":
            tech_block[field_name] = hydro_val
            wrote = True
        elif adapter_mode == "fill_if_absent":
            if present:
                scen_val_raw = tech_block[field_name]
                if not _is_finite_real(scen_val_raw):
                    raise ValueError(f"{dotted} must be finite and non-boolean")
                scen_val = float(scen_val_raw)
                drift = _symmetric_drift_pct(hydro_val, scen_val, defaults["pct_scale"])
                if drift > tol:
                    raise HydroAdapterDriftError(
                        dotted, hydro_val, scen_val, drift, tol, adapter_mode
                    )
            else:
                tech_block[field_name] = hydro_val
                wrote = True
        else:
            if not present:
                raise HydroAdapterDriftError(
                    dotted, hydro_val, None, None, tol, adapter_mode
                )
            scen_val_raw = tech_block[field_name]
            if not _is_finite_real(scen_val_raw):
                raise ValueError(f"{dotted} must be finite and non-boolean")
            scen_val = float(scen_val_raw)
            drift = _symmetric_drift_pct(hydro_val, scen_val, defaults["pct_scale"])
            if drift > tol:
                raise HydroAdapterDriftError(
                    dotted, hydro_val, scen_val, drift, tol, adapter_mode
                )

    if wrote:
        tech_block["type"] = "hydro"
        tech_block["allow_unvalidated_flat_cf"] = True
        _reblend_project_capacity_factor(patched)

    return patched
