"""Standalone Hydra JSON-first CLI for pluggable tax-regime assessments (#2633)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import hydra
from omegaconf import DictConfig

from finance.tax_regime_registry import (
    DEFAULT_REGIMES_DIR,
    TaxRegimeError,
    get_tax_regime,
    list_available_tax_regime_ids,
    load_tax_regime_metadata,
    parse_strict_json_object,
    read_regular_file_bytes,
    tax_regime_input_from_dict,
    verify_tax_schedule_result,
    write_regular_file_bytes,
)

_ALLOWED_CLI_KEYS = frozenset(
    {"regime_id", "regimes_dir", "request_json", "output_json", "list_only"}
)


def _optional_path(value: Any, label: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise TaxRegimeError(f"{label} must be a non-empty string or null")
    return Path(value)


def run_tax_regime_cli(cfg: DictConfig) -> tuple[int, dict[str, Any]]:
    """Run the tax-regime Hydra CLI and return ``(exit_code, payload)``."""
    unknown_keys = sorted(str(k) for k in cfg.keys() if str(k) not in _ALLOWED_CLI_KEYS)
    if unknown_keys:
        raise TaxRegimeError(f"unknown CLI config keys: {unknown_keys}")
    list_only = cfg.get("list_only", False)
    if type(list_only) is not bool:
        raise TaxRegimeError("list_only must be a strict bool")

    regimes_dir_override = _optional_path(cfg.get("regimes_dir"), "regimes_dir")
    regimes_dir = (
        DEFAULT_REGIMES_DIR if regimes_dir_override is None else regimes_dir_override
    )

    if list_only:
        ids = list_available_tax_regime_ids(regimes_dir)
        regimes = [
            load_tax_regime_metadata(rid, regimes_dir=regimes_dir).to_canonical_dict()
            for rid in ids
        ]
        return 0, {"schema_id": "dutchbay.tax_regime_list.v1", "regimes": regimes}

    regime_id = cfg.get("regime_id")
    if not isinstance(regime_id, str) or not regime_id.strip():
        raise TaxRegimeError("regime_id must be a non-empty string")
    request_path = _optional_path(cfg.get("request_json"), "request_json")
    if request_path is None:
        raise TaxRegimeError("request_json=<path> is required when list_only=false")

    raw_request = read_regular_file_bytes(request_path, label="request_json")
    req_data = parse_strict_json_object(raw_request, label="request_json")
    tax_input = tax_regime_input_from_dict(req_data)
    regime = get_tax_regime(regime_id, regimes_dir=regimes_dir)
    result = verify_tax_schedule_result(regime.assess_tax_schedule(tax_input))
    payload = result.to_canonical_dict()

    output_path = _optional_path(cfg.get("output_json"), "output_json")
    if output_path is not None:
        encoded = (
            json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n"
        ).encode("utf-8")
        write_regular_file_bytes(output_path, encoded)
    return 0, payload


@hydra.main(version_base="1.3", config_path="../conf", config_name="run_tax_regime")
def main(cfg: DictConfig) -> None:
    """Emit JSON-first tax-regime assessment or catalog listing to stdout."""
    try:
        code, payload = run_tax_regime_cli(cfg)
    except (TaxRegimeError, ValueError, OSError) as exc:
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
