"""Power-curve choices for the run-intake turbine selector (#2541)."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

from wind_resource.power_curve_sourcing import (
    PowerCurve,
    add_curve_to_store,
    fetch_oedb_power_curve,
    manual_power_curve,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CURVES = REPO_ROOT / "wind_resource" / "config" / "power_curves.yaml"


def _require_external_store(
    store_path: Optional[Path], *, allow_env_fallback: bool = False
) -> Path:
    """Resolve a writable curve store outside the repository."""
    candidate: Optional[Path] = Path(store_path) if store_path is not None else None
    if candidate is None and allow_env_fallback:
        raw_env = os.environ.get("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", "").strip()
        if raw_env:
            candidate = Path(raw_env)
    if candidate is None:
        raise ValueError(
            "An explicit store_path outside this repository is required for writes"
        )
    resolved = candidate.resolve()
    if resolved.is_relative_to(REPO_ROOT.resolve()):
        raise ValueError("Power-curve writes require a store outside this repository")
    return resolved


def _catalog_row(key: str, block: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    external = bool(block.get("external_only"))
    if not external and "power_curve" not in block:
        return None
    manufacturer = str(block.get("manufacturer") or "")
    model = str(block.get("model") or key)
    rated = block.get("rated_capacity_kw")
    ws = [] if external else ((block.get("power_curve") or {}).get("ws") or [])
    row: Dict[str, Any] = {
        "key": key,
        "manufacturer": manufacturer,
        "model": model,
        "rated_capacity_kw": rated,
        "label": f"{manufacturer} {model} ({rated} kW) [{key}]".strip(),
        "external_only": external,
        "points": 0 if external else len(ws),
        "air_density_kgm3": block.get("air_density_kgm3"),
    }
    if external:
        for meta in ("certificate", "handling_id", "env_csv"):
            if block.get(meta) is not None:
                row[meta] = block.get(meta)
    return row


def list_power_curve_catalog(
    store_path: Optional[Path] = None,
    *,
    extra_store_path: Optional[Path] = None,
    path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return catalog entries for public and ``external_only`` curves (no OEM rows)."""
    sources: List[Path] = [Path(store_path or path or DEFAULT_CURVES)]
    if extra_store_path is not None and Path(extra_store_path).is_file():
        sources.append(Path(extra_store_path))
    by_key: Dict[str, Dict[str, Any]] = {}
    for src in sources:
        if not src.is_file():
            continue
        raw = yaml.safe_load(src.read_text(encoding="utf-8"))
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise ValueError(f"Power-curve store {src.name} must be a YAML mapping")
        for key, block in raw.items():
            if not isinstance(block, Mapping):
                continue
            row = _catalog_row(str(key), block)
            if row is not None:
                by_key[str(key)] = row
    return list(by_key.values())


def _optional_float(value: Any, name: str) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be a finite number")
    return num


def add_manual_curve(
    payload: Mapping[str, Any], *, store_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Validate and append a manual curve to an explicit store outside the repo."""
    target = _require_external_store(store_path)
    cut_in = _optional_float(payload.get("cut_in_ms"), "cut_in_ms")
    cut_out = _optional_float(payload.get("cut_out_ms"), "cut_out_ms")
    cert_raw = payload.get("certificate")
    certificate = str(cert_raw).strip() if cert_raw else None
    ws = list(payload["wind_speeds_ms"])
    power = list(payload["power_kw"])
    raw_cap = payload["rated_capacity_kw"]
    if (
        isinstance(raw_cap, bool)
        or not isinstance(raw_cap, (int, float))
        or not (
            float(raw_cap) == float(raw_cap) and 0.0 < float(raw_cap) < float("inf")
        )
    ):
        raise ValueError(
            f"rated_capacity_kw must be a finite positive number, got {raw_cap!r}"
        )
    pc = manual_power_curve(
        str(payload["key"]).strip(),
        str(payload.get("manufacturer") or "").strip(),
        str(payload.get("model") or "").strip(),
        float(raw_cap),
        ws,
        power,
        hub_heights_m=list(payload.get("hub_heights_m") or []),
        cut_in_ms=cut_in,
        cut_out_ms=cut_out,
        certificate=certificate,
    )
    raw_ct = payload.get("thrust_coeffs")
    if raw_ct is not None:
        ct: list[float] = []
        for x in raw_ct:
            if (
                isinstance(x, bool)
                or not isinstance(x, (int, float))
                or not (float(x) == float(x) and abs(float(x)) != float("inf"))
            ):
                raise ValueError(
                    f"thrust_coeffs entries must be finite numbers, got {x!r}"
                )
            ct.append(float(x))
        if len(ct) != len(pc.wind_speeds_ms):
            raise ValueError("thrust_coeffs length must match wind_speeds_ms")
        pc.thrust_coeffs = ct
    raw_overwrite = payload.get("overwrite", False)
    if type(raw_overwrite) is not bool:
        raise ValueError(f"overwrite must be a boolean, got {raw_overwrite!r}")
    add_curve_to_store(pc, store_path=target, overwrite=raw_overwrite)
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
    }


def import_en206_from_rag(
    *,
    csv_path: Optional[Path] = None,
    store_path: Optional[Path] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Append a private EN-206 CSV to an external store outside this repository."""
    target = _require_external_store(store_path, allow_env_fallback=True)
    raw = (
        str(csv_path)
        if csv_path is not None
        else os.environ.get("DUTCHBAY_EN206_CURVE_CSV", "")
    ).strip()
    if not raw or not Path(raw).is_file():
        raise FileNotFoundError(
            "Envision EN-206 CSV not found. Pass csv_path or set "
            "DUTCHBAY_EN206_CURVE_CSV to the extract outside this repository."
        )
    src = Path(raw)
    from wind_resource import power_curve_sourcing as sourcing

    loader = getattr(sourcing, "envision_en206_10p5_from_oem_csv", None)
    if not callable(loader):
        raise RuntimeError(
            "EN-206 loader is not on this checkout "
            "(wind_resource.power_curve_sourcing.envision_en206_10p5_from_oem_csv)"
        )
    pc: PowerCurve = loader(src)
    add_curve_to_store(pc, store_path=target, overwrite=overwrite)
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
        "source_csv_name": src.name,
    }


def add_library_curve(
    payload: Mapping[str, Any], *, store_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Fetch one oedb/windpowerlib curve and append it to an external store."""
    target = _require_external_store(store_path)
    turbine_type = str(payload.get("turbine_type") or "").strip()
    if not turbine_type:
        raise ValueError("turbine_type is required when mode is library")
    hub_height = _optional_float(payload.get("hub_height_m"), "hub_height_m")
    if hub_height is None or hub_height <= 0.0:
        raise ValueError("hub_height_m must be explicitly provided and positive")
    pc: PowerCurve = fetch_oedb_power_curve(
        turbine_type,
        hub_height_m=hub_height,
        manufacturer=str(payload.get("manufacturer") or ""),
        key=(str(payload["key"]).strip() if payload.get("key") else None),
    )
    add_curve_to_store(
        pc, store_path=target, overwrite=bool(payload.get("overwrite", False))
    )
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
    }
