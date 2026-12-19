"""Grid POI (project.grid_poi) catalog for run intake (#2541)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "config" / "sri_lanka_grid_poi_catalog.yaml"
USER_CATALOG = ROOT / "config" / "run_intake" / "grid_poi_user.yaml"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "poi"


def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, Mapping):
        return {}
    return {str(key): item for key, item in raw.items()}


def list_grid_poi_catalog(
    *,
    base_path: Optional[Path] = None,
    user_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Merge canonical NSO/DutchBay POI labels with user-added entries."""
    rows: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def _append(block: Mapping[str, Any]) -> None:
        key = str(block.get("key") or "").strip()
        label = str(block.get("label") or "").strip()
        if not label or label in seen:
            return
        seen.add(label)
        voltage = block.get("voltage_kv")
        fault = block.get("fault_ka_33kv")
        parts = [label]
        if voltage not in (None, ""):
            parts.append(f"{voltage} kV")
        if fault not in (None, ""):
            parts.append(f"Ifault {fault} kA")
        if block.get("bess_capacity"):
            parts.append(str(block["bess_capacity"]))
        rows.append(
            {
                "key": key or _slugify(label),
                "label": label,
                "display": " — ".join(parts),
                "voltage_kv": voltage,
                "fault_ka_33kv": fault,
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
    rows.sort(key=lambda r: (r.get("voltage_kv") or 0, r["label"]), reverse=True)
    return rows


def add_grid_poi_entry(
    payload: Mapping[str, Any],
    *,
    user_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Append one POI label to the user catalog file."""
    label = str(payload.get("label") or "").strip()
    if not label:
        raise ValueError("label is required")
    key = str(payload.get("key") or "").strip() or _slugify(label)
    voltage = payload.get("voltage_kv")
    voltage_kv: Optional[float]
    if isinstance(voltage, bool) or voltage in (None, ""):
        voltage_kv = None
    elif isinstance(voltage, (int, float)):
        voltage_kv = float(voltage)
    elif isinstance(voltage, str):
        voltage_kv = float(voltage)
    else:
        raise ValueError("voltage_kv must be a number")
    store = Path(user_path or USER_CATALOG)
    data = _load_yaml(store)
    subs = data.get("substations")
    if not isinstance(subs, list):
        subs = []
        data["substations"] = subs
    for item in subs:
        if isinstance(item, Mapping) and str(item.get("label")) == label:
            raise KeyError(f"Grid POI {label!r} already in user catalog")
    subs.append(
        {
            "key": key,
            "label": label,
            "jurisdiction": str(payload.get("jurisdiction") or "Sri Lanka"),
            **({"voltage_kv": voltage_kv} if voltage_kv is not None else {}),
            "source": "run_intake_user",
        }
    )
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    display = f"{label} ({voltage_kv} kV)" if voltage_kv else label
    return {"key": key, "label": label, "display": display}
