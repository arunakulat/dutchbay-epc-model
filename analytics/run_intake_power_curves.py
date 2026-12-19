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

DEFAULT_RAG_ROOT = Path("/Volumes/Data backup/github copilot repos/DutchBay_RAG")
DEFAULT_EN206_RAG_CSV = (
    DEFAULT_RAG_ROOT
    / "corpus/kalpitiya_60mw_2026_envision_wind/extracted/power_curve_en206_10.5_rho1.148.csv"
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
    """One-shot: append Kalpitiya EN-206/10.5 OEM curve to ``power_curves.yaml``."""
    src = Path(csv_path or DEFAULT_EN206_RAG_CSV)
    if not src.is_file():
        raise FileNotFoundError(
            f"Envision EN-206 CSV not found at {src}. "
            "Set csv_path or place DutchBay_RAG at the default volume path."
        )
    from wind_resource.power_curve_sourcing import envision_en206_10p5_from_oem_csv

    pc = envision_en206_10p5_from_oem_csv(src)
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
