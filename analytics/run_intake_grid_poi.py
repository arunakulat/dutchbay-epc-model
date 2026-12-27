"""Grid POI (project.grid_poi) catalog for run intake (#2541)."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "config" / "sri_lanka_grid_poi_catalog.yaml"
USER_CATALOG = ROOT / "outputs" / "run_intake" / "grid_poi_user.yaml"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "poi"


def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"Grid POI catalog {path.name} must contain a YAML mapping")
    return {str(key): item for key, item in raw.items()}


def list_grid_poi_catalog(
    *,
    base_path: Optional[Path] = None,
    user_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Merge canonical NSO/DutchBay POI labels with user-added entries."""
    rows: List[Dict[str, Any]] = []
    seen_labels: set[str] = set()
    seen_keys: set[str] = set()

    def _append(block: Mapping[str, Any]) -> None:
        label = str(block.get("label") or "").strip()
        key = str(block.get("key") or "").strip() or _slugify(label)
        if not label or label.lower() in seen_labels or key.lower() in seen_keys:
            return
        seen_labels.add(label.lower())
        seen_keys.add(key.lower())
        voltage = block.get("voltage_kv")
        fault = block.get("fault_current_ka")
        if fault is None:
            fault = block.get("fault_ka_33kv")
        bess_capacity = block.get("bess_capacity")
        parts = [label]
        if voltage not in (None, ""):
            parts.append(f"{voltage} kV")
        if fault not in (None, ""):
            parts.append(f"Ifault {fault} kA")
        if bess_capacity:
            parts.append(str(bess_capacity))
        rows.append(
            {
                "key": key,
                "label": label,
                "display": " — ".join(parts),
                "voltage_kv": voltage,
                "fault_current_ka": fault,
                "fault_ka_33kv": fault,
                "bess_capacity": bess_capacity,
                "latitude": block.get("latitude"),
                "longitude": block.get("longitude"),
                "technical_note": block.get("technical_note"),
                "jurisdiction": block.get("jurisdiction") or "Sri Lanka",
            }
        )

    for path in (Path(base_path or DEFAULT_CATALOG), Path(user_path or USER_CATALOG)):
        data = _load_yaml(path)
        subs = data.get("substations") or []
        if isinstance(subs, list):
            for item in subs:
                if isinstance(item, Mapping):
                    _append(item)

    def _sort_voltage(row: Mapping[str, Any]) -> float:
        raw_v = row.get("voltage_kv")
        if (
            raw_v is None
            or isinstance(raw_v, bool)
            or not isinstance(raw_v, (int, float))
        ):
            return 0.0
        val = float(raw_v)
        return val if val == val and abs(val) != float("inf") else 0.0

    rows.sort(
        key=lambda r: (
            -_sort_voltage(r),
            r["label"].lower(),
        )
    )
    return rows


def add_grid_poi_entry(
    payload: Mapping[str, Any],
    *,
    user_path: Optional[Path] = None,
    user_catalog_path: Optional[Path] = None,
    base_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Append one POI label to an explicit untracked user catalog file."""
    target = user_path if user_path is not None else user_catalog_path
    if target is None:
        raise ValueError("user_catalog_path is required for add_grid_poi_entry")
    label = str(payload.get("label") or "").strip()
    if not label:
        raise ValueError("label is required")
    key = str(payload.get("key") or "").strip() or _slugify(label)
    voltage = payload.get("voltage_kv")
    voltage_kv: Optional[float]
    if voltage in (None, ""):
        voltage_kv = None
    elif isinstance(voltage, bool):
        raise ValueError("voltage_kv must be a positive finite number")
    elif isinstance(voltage, (int, float, str)):
        try:
            voltage_kv = float(voltage)
        except ValueError as exc:
            raise ValueError("voltage_kv must be a positive finite number") from exc
        if not math.isfinite(voltage_kv) or voltage_kv <= 0.0:
            raise ValueError("voltage_kv must be a positive finite number")
    else:
        raise ValueError("voltage_kv must be a positive finite number")

    store = Path(target)
    base_data = _load_yaml(Path(base_path or DEFAULT_CATALOG))
    data = _load_yaml(store)
    subs = data.get("substations")
    if subs is None:
        subs = []
        data["substations"] = subs
    elif not isinstance(subs, list):
        raise ValueError(f"substations in {store.name} must be a list")

    existing_items = [
        item
        for src in (base_data.get("substations") or [], subs)
        if isinstance(src, list)
        for item in src
        if isinstance(item, Mapping)
    ]
    for item in existing_items:
        if str(item.get("label") or "").strip().lower() == label.lower():
            raise KeyError(f"Grid POI label {label!r} already in catalog")
        if str(item.get("key") or "").strip().lower() == key.lower():
            raise KeyError(f"Grid POI key {key!r} already in catalog")

    entry: Dict[str, Any] = {
        "key": key,
        "label": label,
        "jurisdiction": str(payload.get("jurisdiction") or "Sri Lanka"),
        "source": "run_intake_user",
    }
    if voltage_kv is not None:
        entry["voltage_kv"] = voltage_kv
    subs.append(entry)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    display = f"{label} ({voltage_kv} kV)" if voltage_kv else label
    return {"key": key, "label": label, "display": display}
