"""Standalone Hydra JSON-first CLI for offline mini-hydro assessments (#2634)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import hydra
from omegaconf import DictConfig
from pydantic import ValidationError

from hydro_resource.cashflow_adapter import (
    HydroScenarioLevel,
    build_hydro_cashflow_export,
)
from hydro_resource.contracts import (
    HydroError,
    HydrologySeriesInput,
    HydroPlantSpec,
    parse_strict_json_object,
    read_regular_file_bytes,
    write_regular_file_bytes,
)
from hydro_resource.hydro_producer import (
    compute_hydro_assessment,
    verify_hydro_assessment_export,
)

_ALLOWED_CLI_KEYS = frozenset(
    {
        "plant_json",
        "hydrology_json",
        "output_export_json",
        "output_cashflow_json",
        "scenario",
        "allow_authenticated_gauge",
    }
)
_VALID_SCENARIOS = frozenset({"P50", "P75", "P90"})


def _optional_path(value: Any, label: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise HydroError(f"{label} must be a non-empty string or null")
    return Path(value)


def run_hydro_cli(cfg: DictConfig) -> tuple[int, dict[str, Any]]:
    """Run offline mini-hydro assessment and return ``(exit_code, payload)``."""
    unknown = sorted(str(k) for k in cfg.keys() if str(k) not in _ALLOWED_CLI_KEYS)
    if unknown:
        raise HydroError(f"unknown CLI config keys: {unknown}")

    plant_path = _optional_path(cfg.get("plant_json"), "plant_json")
    hydrology_path = _optional_path(cfg.get("hydrology_json"), "hydrology_json")
    if plant_path is None or hydrology_path is None:
        raise HydroError("plant_json=<path> and hydrology_json=<path> are required")

    scenario_raw = cfg.get("scenario", "P50")
    if not isinstance(scenario_raw, str) or scenario_raw not in _VALID_SCENARIOS:
        raise HydroError(f"scenario must be one of P50/P75/P90; got {scenario_raw!r}")
    scenario: HydroScenarioLevel = scenario_raw  # type: ignore[assignment]

    allow_auth_raw = cfg.get("allow_authenticated_gauge", False)
    if not isinstance(allow_auth_raw, bool):
        raise HydroError(
            f"allow_authenticated_gauge must be a bool; got {allow_auth_raw!r}"
        )

    plant_data = parse_strict_json_object(
        read_regular_file_bytes(plant_path, label="plant_json"), label="plant_json"
    )
    hydro_data = parse_strict_json_object(
        read_regular_file_bytes(hydrology_path, label="hydrology_json"),
        label="hydrology_json",
    )
    try:
        plant = HydroPlantSpec.model_validate(plant_data)
        hydrology = HydrologySeriesInput.model_validate(hydro_data)
    except ValidationError as exc:
        raise HydroError(f"invalid hydro CLI input: {exc}") from exc

    export = verify_hydro_assessment_export(
        compute_hydro_assessment(
            plant, hydrology, allow_authenticated_gauge=allow_auth_raw
        ),
        allow_authenticated_gauge=allow_auth_raw,
    )
    export_payload = export.model_dump(mode="json")
    cashflow_payload = build_hydro_cashflow_export(export_payload, scenario=scenario)

    out_export = _optional_path(cfg.get("output_export_json"), "output_export_json")
    if out_export is not None:
        write_regular_file_bytes(
            out_export,
            (
                json.dumps(export_payload, sort_keys=True, indent=2, allow_nan=False)
                + "\n"
            ).encode("utf-8"),
        )
    out_cf = _optional_path(cfg.get("output_cashflow_json"), "output_cashflow_json")
    if out_cf is not None:
        write_regular_file_bytes(
            out_cf,
            (
                json.dumps(cashflow_payload, sort_keys=True, indent=2, allow_nan=False)
                + "\n"
            ).encode("utf-8"),
        )

    return 0, {"export": export_payload, "cashflow_export": cashflow_payload}


@hydra.main(
    version_base="1.3", config_path="../conf", config_name="run_hydro_assessment"
)
def main(cfg: DictConfig) -> None:
    """Emit JSON-first mini-hydro assessment output to stdout."""
    try:
        code, payload = run_hydro_cli(cfg)
    except (HydroError, ValueError, OSError) as exc:
        print(
            json.dumps({"status": "ERROR", "error": str(exc)}, sort_keys=True),
            flush=True,
        )
        sys.exit(1)
    print(json.dumps(payload, sort_keys=True, indent=2, allow_nan=False), flush=True)
    if code != 0:
        sys.exit(code)


if __name__ == "__main__":
    main()
