"""Standalone Hydra CLI for cross-technology yield-consistency checking (#2631)."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

import hydra
from omegaconf import DictConfig

from analytics.scenario_loader import load_scenario_config
from analytics.yield_consistency import (
    YieldConsistencyError,
    build_yield_consistency_certificate,
    read_regular_file_bytes,
)
from app.reports.yield_consistency_emit import write_certificate_json


def _load_annual_rows_csv(path: Path) -> list[dict[str, Any]]:
    raw, _ = read_regular_file_bytes(path, label="annual_rows.csv")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
    rows: list[dict[str, Any]] = []
    for row in reader:
        parsed: dict[str, Any] = {}
        for k, v in row.items():
            if v is None or v == "":
                parsed[k] = None
                continue
            try:
                parsed[k] = float(v)
            except ValueError:
                parsed[k] = v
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
    raw_run_dir = cfg.get("run_dir")
    if raw_run_dir is not None:
        if not isinstance(raw_run_dir, str) or not raw_run_dir.strip():
            raise YieldConsistencyError("run_dir must be a non-empty string or null")
        run_dir = Path(raw_run_dir)
        if not run_dir.is_dir() or run_dir.is_symlink():
            raise YieldConsistencyError(f"run_dir must be a real directory: {run_dir}")
        summary_path = run_dir / "summary.json"
        if summary_path.exists() or summary_path.is_symlink():
            summary_raw, _ = read_regular_file_bytes(summary_path, label="summary.json")
            summary = json.loads(summary_raw.decode("utf-8"))
            if isinstance(summary, dict):
                manifest = summary.get("run_manifest")
                if isinstance(manifest, dict) and manifest.get("config_sha256"):
                    expected_manifest_sha = str(manifest["config_sha256"])
                maybe_rows = summary.get("annual_rows")
                if isinstance(maybe_rows, list):
                    annual_rows = maybe_rows
        rows_csv = run_dir / "annual_rows.csv"
        if annual_rows is None and (rows_csv.exists() or rows_csv.is_symlink()):
            annual_rows = _load_annual_rows_csv(rows_csv)

    raw_wind = cfg.get("wind_assessment_json")
    raw_solar = cfg.get("solar_assessment_json")
    wind_path = (
        Path(raw_wind) if isinstance(raw_wind, str) and raw_wind.strip() else None
    )
    solar_path = (
        Path(raw_solar) if isinstance(raw_solar, str) and raw_solar.strip() else None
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

    raw_out = cfg.get("output_path")
    if raw_out is not None:
        if not isinstance(raw_out, str) or not raw_out.strip():
            raise YieldConsistencyError(
                "output_path must be a non-empty string or null"
            )
        write_certificate_json(Path(raw_out), cert)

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
