"""Standalone Hydra CLI for cross-technology yield-consistency checking (#2631)."""

from __future__ import annotations

import csv
import io
import json
import math
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import hydra
from omegaconf import DictConfig

from analytics.scenario_loader import load_scenario_config
from analytics.yield_consistency import (
    YieldConsistencyError,
    build_yield_consistency_certificate,
    load_strict_json_object,
    read_regular_file_bytes,
    validate_hex64,
)
from app.reports.yield_consistency_emit import write_certificate_json

_ENERGY_CSV_COLUMNS = frozenset(
    {
        "net_energy_gwh",
        "net_production_gwh",
        "production_gwh",
        "net_kwh",
        "energy_kwh",
    }
)


def _optional_path_override(value: Any, label: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise YieldConsistencyError(f"{label} must be a non-empty string or null")
    return Path(value)


def _load_annual_rows_csv(path: Path) -> list[dict[str, Any]]:
    raw, _ = read_regular_file_bytes(path, label="annual_rows.csv")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise YieldConsistencyError(
            f"annual_rows.csv is not valid UTF-8: {path}"
        ) from exc
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        raise YieldConsistencyError(f"annual_rows.csv is empty: {path}")
    seen_headers: set[str] = set()
    for col in header:
        if not col or not col.strip():
            raise YieldConsistencyError(
                f"annual_rows.csv contains blank header: {path}"
            )
        if col in seen_headers:
            raise YieldConsistencyError(
                f"annual_rows.csv contains duplicate header {col!r}: {path}"
            )
        seen_headers.add(col)

    rows: list[dict[str, Any]] = []
    for row_idx, raw_row in enumerate(reader, start=1):
        if len(raw_row) != len(header):
            raise YieldConsistencyError(
                f"annual_rows.csv row {row_idx} has {len(raw_row)} columns; "
                f"expected {len(header)}"
            )
        parsed: dict[str, Any] = {}
        for col, cell in zip(header, raw_row, strict=True):
            if cell == "":
                parsed[col] = None
                continue
            try:
                num = float(cell)
            except ValueError:
                if col in _ENERGY_CSV_COLUMNS:
                    raise YieldConsistencyError(
                        f"annual_rows.csv row {row_idx} column {col!r} has malformed "
                        f"numeric value {cell!r}"
                    ) from None
                parsed[col] = cell
                continue
            if not math.isfinite(num):
                raise YieldConsistencyError(
                    f"annual_rows.csv row {row_idx} column {col!r} contains "
                    f"non-finite value {cell!r}"
                )
            parsed[col] = num
        rows.append(parsed)
    return rows


def run_check(cfg: DictConfig) -> tuple[int, dict[str, Any]]:
    """Execute the yield-consistency check and return ``(exit_code, payload)``."""
    raw_config_path = cfg.get("config")
    if not isinstance(raw_config_path, str) or not raw_config_path.strip():
        raise YieldConsistencyError("config=<scenario.yaml> is required")
    scenario_path = Path(raw_config_path)
    scenario_bytes, _ = read_regular_file_bytes(scenario_path, label="scenario config")
    scenario_cfg = load_scenario_config(scenario_path, verified_bytes=scenario_bytes)

    strict_req = cfg.get("strict_require_reference", False)
    if type(strict_req) is not bool:
        raise YieldConsistencyError("strict_require_reference must be a strict bool")

    annual_rows: list[dict[str, Any]] | None = None
    expected_manifest_sha: str | None = None
    run_dir = _optional_path_override(cfg.get("run_dir"), "run_dir")
    if run_dir is not None:
        if not run_dir.is_dir() or run_dir.is_symlink():
            raise YieldConsistencyError(f"run_dir must be a real directory: {run_dir}")
        summary_path = run_dir / "summary.json"
        if summary_path.exists() or summary_path.is_symlink():
            summary, _ = load_strict_json_object(summary_path, label="summary.json")
            if "run_manifest" in summary:
                manifest = summary["run_manifest"]
                if not isinstance(manifest, Mapping):
                    raise YieldConsistencyError(
                        "summary.json run_manifest must be a JSON object"
                    )
                if "config_sha256" not in manifest:
                    raise YieldConsistencyError(
                        "summary.json run_manifest is missing config_sha256"
                    )
                expected_manifest_sha = validate_hex64(
                    manifest["config_sha256"],
                    "summary.json run_manifest.config_sha256",
                )
            if "annual_rows" in summary and summary["annual_rows"] is not None:
                maybe_rows = summary["annual_rows"]
                if not isinstance(maybe_rows, list) or not all(
                    isinstance(item, dict) for item in maybe_rows
                ):
                    raise YieldConsistencyError(
                        "summary.json annual_rows must be a list of JSON objects"
                    )
                annual_rows = maybe_rows
        rows_csv = run_dir / "annual_rows.csv"
        if annual_rows is None and (rows_csv.exists() or rows_csv.is_symlink()):
            annual_rows = _load_annual_rows_csv(rows_csv)

    wind_path = _optional_path_override(
        cfg.get("wind_assessment_json"), "wind_assessment_json"
    )
    solar_path = _optional_path_override(
        cfg.get("solar_assessment_json"), "solar_assessment_json"
    )

    cert = build_yield_consistency_certificate(
        scenario_cfg,
        config_path=scenario_path,
        annual_rows=annual_rows,
        wind_export_path=wind_path,
        solar_export_path=solar_path,
    )
    if (
        expected_manifest_sha is not None
        and cert.config_sha256 != expected_manifest_sha
    ):
        raise YieldConsistencyError(
            f"summary.json run_manifest.config_sha256 ({expected_manifest_sha}) "
            f"does not match scenario config_sha256 ({cert.config_sha256})"
        )

    out_path = _optional_path_override(cfg.get("output_path"), "output_path")
    if out_path is not None:
        write_certificate_json(out_path, cert)

    payload = cert.model_dump(mode="json")
    if cert.overall_status == "FAILED":
        return 1, payload
    if strict_req and cert.overall_status != "VERIFIED":
        return 1, payload
    return 0, payload


@hydra.main(
    version_base="1.3",
    config_path="../conf",
    config_name="check_yield_consistency",
)
def main(cfg: DictConfig) -> None:
    """Emit JSON-first yield-consistency certificate to stdout and set exit status."""
    try:
        code, payload = run_check(cfg)
    except (YieldConsistencyError, ValueError, OSError, json.JSONDecodeError) as exc:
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
