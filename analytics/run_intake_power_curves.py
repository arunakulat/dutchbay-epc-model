"""Power-curve choices for the run-intake turbine selector (#2541)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

from wind_resource.power_curve_sourcing import (
    PowerCurve,
    add_curve_to_store,
    fetch_oedb_power_curve,
    manual_power_curve,
)

DEFAULT_CURVES = (
    Path(__file__).resolve().parents[1]
    / "wind_resource"
    / "config"
    / "power_curves.yaml"
)


def list_power_curve_catalog(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Labels for every curve in ``power_curves.yaml``."""
    store = Path(path or DEFAULT_CURVES)
    raw = yaml.safe_load(store.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        return []
    rows: List[Dict[str, Any]] = []
    for key, block in raw.items():
        if not isinstance(block, Mapping) or "power_curve" not in block:
            continue
        manufacturer = str(block.get("manufacturer") or "")
        model = str(block.get("model") or key)
        rated = block.get("rated_capacity_kw")
        rows.append(
            {
                "key": str(key),
                "manufacturer": manufacturer,
                "model": model,
                "rated_capacity_kw": rated,
                "label": f"{manufacturer} {model} ({rated} kW) [{key}]".strip(),
            }
        )
    return rows


def add_manual_curve(
    payload: Mapping[str, Any], *, store_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Validate and append a curve supplied as wind-speed and power lists."""
    pc = manual_power_curve(
        str(payload["key"]).strip(),
        str(payload.get("manufacturer") or "").strip(),
        str(payload.get("model") or "").strip(),
        float(payload["rated_capacity_kw"]),
        list(payload["wind_speeds_ms"]),
        list(payload["power_kw"]),
        hub_heights_m=list(payload.get("hub_heights_m") or []),
    )
    add_curve_to_store(pc, store_path=Path(store_path or DEFAULT_CURVES))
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
    """Append a private EN-206 CSV to a power-curve store.

    The path is an argument or ``DUTCHBAY_EN206_CURVE_CSV``. The numeric table
    is not stored in this repository.
    """
    import os

    raw = (
        str(csv_path)
        if csv_path is not None
        else os.environ.get("DUTCHBAY_EN206_CURVE_CSV", "")
    )
    src = Path(raw)
    if not src.is_file():
        raise FileNotFoundError(
            "Envision EN-206 CSV not found. Pass csv_path or set "
            "DUTCHBAY_EN206_CURVE_CSV to the extract outside this repository."
        )
    from wind_resource import power_curve_sourcing as sourcing

    loader = getattr(sourcing, "envision_en206_10p5_from_oem_csv", None)
    if not callable(loader):
        raise RuntimeError(
            "EN-206 loader is not on this checkout "
            "(wind_resource.power_curve_sourcing.envision_en206_10p5_from_oem_csv)"
        )
    pc = loader(src)
    add_curve_to_store(
        pc, store_path=Path(store_path or DEFAULT_CURVES), overwrite=overwrite
    )
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
        "source_csv": str(src),
    }


def add_library_curve(
    payload: Mapping[str, Any], *, store_path: Optional[Path] = None
) -> Dict[str, Any]:
    """Fetch one oedb/windpowerlib curve and append it to the store."""
    turbine_type = str(payload.get("turbine_type") or "").strip()
    if not turbine_type:
        raise ValueError("turbine_type is required when mode is library")
    pc: PowerCurve = fetch_oedb_power_curve(
        turbine_type,
        hub_height_m=float(payload.get("hub_height_m") or 100.0),
        manufacturer=str(payload.get("manufacturer") or ""),
        key=(str(payload["key"]).strip() if payload.get("key") else None),
    )
    add_curve_to_store(pc, store_path=Path(store_path or DEFAULT_CURVES))
    return {
        "key": pc.key,
        "label": f"{pc.manufacturer} {pc.model} ({pc.rated_capacity_kw} kW) [{pc.key}]",
    }
