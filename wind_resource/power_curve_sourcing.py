"""Power-curve sourcing for any turbine (issue #181).

Two ways to bring a turbine power curve into the project's store
(``wind_resource/config/power_curves.yaml``, consumed by :class:`EnergyCalculator`):

1. **Fetch** from the open turbine library (oedb, via ``windpowerlib``) for turbines that
   are in it -- legacy/mid machines (Vestas, Enercon, Siemens SWT, GE, Nordex).
2. **Manual** entry of a manufacturer / spec-sheet curve for turbines that are NOT in the
   open DB -- the latest large machines (Envision EN-171, Siemens Gamesa SG 8-14 MW,
   Goldwind). The curve points come from the OEM's certified spec; this tool validates and
   records them with provenance (it never fabricates curve data).

Both paths validate the curve (length, monotonicity, rated consistency) and write a block
with a ``provenance`` stamp. GWTF: typed, config-first, no hardcoded turbine constants;
``windpowerlib`` is an optional (lazy) import needed only for the fetch path.
"""

from __future__ import annotations

import csv
import logging
import math
import os
import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence

import yaml

if TYPE_CHECKING:
    import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_STORE = Path(__file__).parent / "config" / "power_curves.yaml"


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _is_bool_like(value: Any) -> bool:
    """Return True for Python ``bool`` or NumPy ``bool_``/``bool`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _parse_strict_finite_float(
    raw: Any,
    *,
    context: str,
    allow_negative: bool = False,
) -> float:
    """Parse ``raw`` as a strict finite float (rejecting booleans, NaN, +/-inf, and bad strings)."""
    if _is_bool_like(raw) or raw is None:
        raise ValueError(f"{context}: expected finite number, got {raw!r}")
    if isinstance(raw, str):
        token = raw.strip()
        if not token or token.lower() in {
            "true",
            "false",
            "nan",
            "+nan",
            "-nan",
            "inf",
            "+inf",
            "-inf",
            "infinity",
            "+infinity",
            "-infinity",
            "null",
            "none",
            "na",
            "n/a",
        }:
            raise ValueError(f"{context}: invalid numeric cell {raw!r}")
        try:
            val = float(token)
        except ValueError as exc:
            raise ValueError(f"{context}: non-numeric cell {raw!r}") from exc
    elif isinstance(raw, (int, float)) or (
        hasattr(raw, "__float__") and type(raw).__module__.startswith("numpy")
    ):
        val = float(raw)
    else:
        raise ValueError(f"{context}: expected finite number, got {raw!r}")

    if not math.isfinite(val):
        raise ValueError(f"{context}: value must be finite, got {raw!r}")
    if not allow_negative and val < 0.0:
        raise ValueError(f"{context}: wind speeds must be non-negative (got {val})")
    return val


def _rated_wind_speed(
    wind_speeds_ms: Sequence[float], power_kw: Sequence[float], rated_kw: float
) -> Optional[float]:
    """First wind speed at which the curve reaches ~rated power."""
    for w, p in zip(wind_speeds_ms, power_kw, strict=False):
        if rated_kw > 0 and p >= 0.99 * rated_kw:
            return float(w)
    return None


def _infer_cut_in_ms(
    wind_speeds_ms: Sequence[float], power_kw: Sequence[float]
) -> float:
    """Infer cut-in wind speed from leading zero-power knots when present."""
    first_pos = next((idx for idx, val in enumerate(power_kw) if val > 10.0**-9), None)
    if first_pos is not None and first_pos > 0:
        return float(wind_speeds_ms[first_pos - 1])
    if not wind_speeds_ms:
        raise ValueError("the power curve has no points, so it gives no cut-in speed")
    return float(wind_speeds_ms[0])


def _infer_cut_out_ms(
    wind_speeds_ms: Sequence[float], power_kw: Sequence[float]
) -> float:
    """Return the wind speed at which the curve's own points end production.

    That is the zero-power knot after the last producing one, or the last producing knot
    when none follows: the mirror of :func:`_infer_cut_in_ms`. No speed is assumed, because
    turbines differ (22.5 and 25 m/s both stand in committed scenarios).
    """
    producing = [idx for idx, val in enumerate(power_kw) if val > 10.0**-9]
    if not producing or producing[-1] >= len(wind_speeds_ms):
        raise ValueError("the power curve gives no power, so it gives no cut-out speed")
    end = min(producing[-1] + 1, len(wind_speeds_ms) - 1)
    return float(wind_speeds_ms[end])


def _linear_interp_at(
    wind_speeds_ms: Sequence[float], power_kw: Sequence[float], target_ws: float
) -> float:
    """Piecewise-linear interpolation with zero fill outside the curve domain."""
    if (
        not wind_speeds_ms
        or target_ws < wind_speeds_ms[0]
        or target_ws > wind_speeds_ms[-1]
    ):
        return 0.0
    for w0, w1, p0, p1 in zip(
        wind_speeds_ms, wind_speeds_ms[1:], power_kw, power_kw[1:], strict=False
    ):
        if w0 <= target_ws <= w1:
            if w1 == w0:
                return float(p1)
            return float(p0 + (p1 - p0) * (target_ws - w0) / (w1 - w0))
    return 0.0


@dataclass
class PowerCurve:
    """A turbine power curve in the project's store schema (+ provenance)."""

    key: str
    manufacturer: str
    model: str
    rated_capacity_kw: float
    wind_speeds_ms: List[float]
    power_kw: List[float]
    cut_in_ms: float
    cut_out_ms: float
    hub_heights_m: List[float] = field(default_factory=list)
    rated_ms: Optional[float] = None
    # IEC thrust-coefficient curve (Ct), aligned to ``wind_speeds_ms``. Populated
    # only when the source provides it (e.g. IEA/DTU reference designs); ``None``
    # for sources that ship power-only. Captured for the oem-parser thrust path (#166).
    thrust_coeffs: Optional[List[float]] = None
    source: str = "manual"
    provenance: Dict[str, Any] = field(default_factory=dict)

    def to_yaml_block(self) -> Dict[str, Any]:
        """Render as a ``{key: {...}}`` block matching power_curves.yaml."""
        block: Dict[str, Any] = {
            "manufacturer": self.manufacturer,
            "model": self.model,
            "rated_capacity_kw": self.rated_capacity_kw,
            "hub_heights": list(self.hub_heights_m),
            "cut_in": self.cut_in_ms,
            "rated": self.rated_ms,
            "cut_out": self.cut_out_ms,
            "power_curve": {
                "ws": [float(x) for x in self.wind_speeds_ms],
                "power": [float(x) for x in self.power_kw],
            },
        }
        if self.thrust_coeffs is not None:
            # Additive: existing consumers read only power_curve.{ws,power}; this
            # surfaces the source's thrust curve (Ct) for the #166 oem-parser path.
            block["thrust_curve"] = {
                "ws": [float(x) for x in self.wind_speeds_ms],
                "ct": [float(x) for x in self.thrust_coeffs],
            }
        block["provenance"] = {"source": self.source, **self.provenance}
        return {self.key: block}


def list_oedb_turbines(manufacturer: Optional[str] = None) -> pd.DataFrame:
    """List turbines with either curve, preserving windpowerlib's outer merge.

    Missing cells become False with explicit dtype inference. Separate selections
    retain duplicate-key contributions and upstream errors for malformed flags.
    The optional manufacturer expression keeps its case-insensitive regex meaning.
    """
    import pandas as pd
    from windpowerlib import get_turbine_types

    raw: pd.DataFrame = get_turbine_types(print_out=False, filter_=False)
    cp_flags = raw["has_cp_curve"]
    cp_curves = raw.loc[
        cp_flags.where(cp_flags.notna(), False).infer_objects(copy=False)
    ][["manufacturer", "turbine_type", "has_cp_curve"]]
    power_flags = raw["has_power_curve"]
    power_curves = raw.loc[
        power_flags.where(power_flags.notna(), False).infer_objects(copy=False)
    ][["manufacturer", "turbine_type", "has_power_curve"]]
    df = pd.merge(power_curves, cp_curves, how="outer", sort=True)
    df = df.where(df.notna(), False).infer_objects(copy=False)
    if manufacturer:
        mask = (
            df["manufacturer"]
            .astype(str)
            .str.contains(manufacturer, case=False, na=False)
        )
        df = df[mask]
    return df


def fetch_oedb_power_curve(
    turbine_type: str,
    *,
    hub_height_m: float,
    manufacturer: str = "",
    key: Optional[str] = None,
) -> PowerCurve:
    """Fetch a turbine power curve from the oedb library via ``windpowerlib``.

    Raises ``ImportError`` if windpowerlib is absent, ``ValueError`` if the turbine has no
    power curve in the library.
    """
    turbine_type = str(turbine_type).strip()
    if not turbine_type:
        raise ValueError("turbine_type is required for oedb library fetch")

    try:
        from windpowerlib import WindTurbine
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "Fetching curves needs windpowerlib: pip install windpowerlib"
        ) from exc

    turbine = WindTurbine(turbine_type=turbine_type, hub_height=hub_height_m)
    if turbine.power_curve is None:
        raise ValueError(f"No power curve in the oedb library for {turbine_type!r}")
    ws = [float(x) for x in turbine.power_curve["wind_speed"]]
    power = [float(v) / 1000.0 for v in turbine.power_curve["value"]]  # W -> kW
    rated_kw = float(turbine.nominal_power) / 1000.0
    return PowerCurve(
        key=key or _slugify(f"{manufacturer}_{turbine_type}"),
        manufacturer=manufacturer or "unknown",
        model=turbine_type,
        rated_capacity_kw=rated_kw,
        wind_speeds_ms=ws,
        power_kw=power,
        hub_heights_m=[hub_height_m],
        cut_in_ms=_infer_cut_in_ms(ws, power),
        cut_out_ms=_infer_cut_out_ms(ws, power),
        rated_ms=_rated_wind_speed(ws, power, rated_kw),
        source="oedb_windpowerlib",
        provenance={
            "dataset": "OpenEnergy Platform (oedb) turbine library",
            "turbine_type": turbine_type,
            "read_from_points": ["cut_in_ms", "cut_out_ms"],
        },
    )


def manual_power_curve(
    key: str,
    manufacturer: str,
    model: str,
    rated_capacity_kw: float,
    wind_speeds_ms: Sequence[float],
    power_kw: Sequence[float],
    *,
    hub_heights_m: Optional[Sequence[float]] = None,
    cut_in_ms: Optional[float] = None,
    cut_out_ms: Optional[float] = None,
    certificate: Optional[str] = None,
) -> PowerCurve:
    """Build a curve from manufacturer / spec-sheet points (e.g. Envision EN-171, SG models).

    A cut-in or cut-out speed that is not given is read from the points, and
    ``provenance["read_from_points"]`` names it.
    """
    ws = [
        _parse_strict_finite_float(x, context="manual_power_curve.wind_speeds_ms")
        for x in wind_speeds_ms
    ]
    power = [
        _parse_strict_finite_float(
            x, context="manual_power_curve.power_kw", allow_negative=True
        )
        for x in power_kw
    ]
    rated_kw = _parse_strict_finite_float(
        rated_capacity_kw,
        context="manual_power_curve.rated_capacity_kw",
        allow_negative=True,
    )
    heights = [
        _parse_strict_finite_float(
            h, context="manual_power_curve.hub_heights_m", allow_negative=True
        )
        for h in (hub_heights_m or [])
    ]
    ci_val = (
        _infer_cut_in_ms(ws, power)
        if cut_in_ms is None
        else _parse_strict_finite_float(
            cut_in_ms, context="manual_power_curve.cut_in_ms", allow_negative=True
        )
    )
    co_val = (
        _infer_cut_out_ms(ws, power)
        if cut_out_ms is None
        else _parse_strict_finite_float(
            cut_out_ms, context="manual_power_curve.cut_out_ms", allow_negative=True
        )
    )
    prov: Dict[str, Any] = {"entry": "manual"}
    read = [
        name
        for name, value in (("cut_in_ms", cut_in_ms), ("cut_out_ms", cut_out_ms))
        if value is None
    ]
    if read:
        prov["read_from_points"] = read
    if certificate:
        prov["certificate"] = certificate
    return PowerCurve(
        key=key,
        manufacturer=manufacturer,
        model=model,
        rated_capacity_kw=rated_kw,
        wind_speeds_ms=ws,
        power_kw=power,
        hub_heights_m=heights,
        cut_in_ms=ci_val,
        rated_ms=_rated_wind_speed(ws, power, rated_kw),
        cut_out_ms=co_val,
        source="manual",
        provenance=prov,
    )


def validate_power_curve(pc: PowerCurve, *, rated_tol_pct: float = 5.0) -> List[str]:
    """Sanity / IEC-style checks; returns a list of issues (empty == valid)."""
    issues: List[str] = []
    ws, power = pc.wind_speeds_ms, pc.power_kw
    for name, values in (
        ("rated_capacity_kw", [pc.rated_capacity_kw]),
        ("cut_in_ms", [pc.cut_in_ms]),
        ("cut_out_ms", [pc.cut_out_ms]),
        ("rated_ms", [] if pc.rated_ms is None else [pc.rated_ms]),
        ("hub_heights_m", pc.hub_heights_m),
        ("wind_speeds_ms", ws),
        ("power_kw", power),
        ("thrust_coeffs", pc.thrust_coeffs or []),
    ):
        if any(_is_bool_like(value) for value in values) or not all(
            isinstance(value, (int, float)) and math.isfinite(float(value))
            for value in values
        ):
            issues.append(f"{name} must contain only finite values")
    if len(ws) != len(power):
        issues.append(f"ws/power length mismatch ({len(ws)} vs {len(power)})")
    if len(ws) < 3:
        issues.append("need at least 3 curve points")
    if any(b <= a for a, b in zip(ws, ws[1:], strict=False)):
        issues.append("wind speeds must be strictly increasing")
    if any(w < 0.0 for w in ws):
        issues.append("wind speeds must be non-negative")
    if any(w > 100.0 for w in ws):
        issues.append("wind speeds must not exceed 100 m/s")
    if pc.cut_in_ms < 1.5 or pc.cut_out_ms <= pc.cut_in_ms:
        issues.append(
            "cut_in_ms must be at least 1.5 m/s and strictly less than cut_out_ms"
        )
    if any(h <= 0.0 for h in pc.hub_heights_m):
        issues.append("hub_heights_m must be positive")
    zero_tol = 10.0**-9
    calm_knot = any(
        p > zero_tol
        for w, p in zip(ws, power, strict=False)
        if w <= 1.5 or w < pc.cut_in_ms
    )
    calm_ramp = any(
        p_next > zero_tol
        for w, p_next in zip(ws, power[1:], strict=False)
        if w < 1.5 or w < pc.cut_in_ms
    )
    if calm_knot or calm_ramp:
        issues.append("power must be zero below 1.5 m/s and below cut_in_ms")
    if any(p < -1e-9 for p in power):
        issues.append("power must be non-negative")
    if pc.rated_capacity_kw <= 0:
        issues.append("rated_capacity_kw must be positive")
    elif power:
        peak = max(power)
        if peak > pc.rated_capacity_kw * (1 + rated_tol_pct / 100.0):
            issues.append(
                f"peak power {peak:.0f} kW exceeds rated {pc.rated_capacity_kw:.0f} kW "
                f"by >{rated_tol_pct:.0f}%"
            )
        if peak < pc.rated_capacity_kw * (1 - rated_tol_pct / 100.0):
            issues.append(
                f"peak power {peak:.0f} kW never reaches rated {pc.rated_capacity_kw:.0f} kW"
            )
    if pc.thrust_coeffs is not None:
        if len(pc.thrust_coeffs) != len(ws):
            issues.append(
                f"thrust_coeffs length {len(pc.thrust_coeffs)} != ws length {len(ws)}"
            )
        elif any((c < -1e-9 or c > 1.2) for c in pc.thrust_coeffs):
            issues.append("thrust coefficients must be within [0, 1.2]")
    return issues


def add_curve_to_store(
    pc: PowerCurve, *, store_path: Path = DEFAULT_STORE, overwrite: bool = False
) -> Path:
    """Validate and append the curve to power_curves.yaml (preserving existing entries).

    Raises ``ValueError`` on validation failure and ``KeyError`` if the key already exists
    and ``overwrite`` is False.
    """
    store_path = Path(store_path).resolve()
    issues = validate_power_curve(pc)
    if issues:
        raise ValueError(f"Curve {pc.key!r} failed validation: {issues}")

    existing: Dict[str, Any] = {}
    if store_path.exists():
        loaded = yaml.safe_load(store_path.read_text())
        if loaded is not None and not isinstance(loaded, dict):
            raise ValueError(
                f"Power-curve store {store_path.name} must contain a YAML mapping"
            )
        existing = loaded or {}
    restricted = (
        pc.provenance.get("handling_id")
        or pc.source == "envision_oem_csv"
        or (existing.get(pc.key) or {}).get("external_only")
    )
    if restricted and store_path.resolve().is_relative_to(
        Path(__file__).resolve().parents[1]
    ):
        raise ValueError("Restricted curves require a store outside the repository")
    if pc.key in existing and not overwrite:
        raise KeyError(
            f"Curve {pc.key!r} already in {store_path.name}; choose a new key or pass "
            "overwrite=True (which rewrites the file)."
        )

    if overwrite and pc.key in existing:
        existing.update(pc.to_yaml_block())
        store_path.write_text(yaml.safe_dump(existing, sort_keys=False))
    else:
        block = yaml.safe_dump(
            pc.to_yaml_block(), sort_keys=False, default_flow_style=False
        )
        with open(store_path, "a") as f:
            f.write(
                f"\n# Added via power_curve_sourcing (source: {pc.source})\n{block}"
            )
    logger.info("Added power curve %r (%s) to %s", pc.key, pc.source, store_path)
    return store_path


# ---------------------------------------------------------------------------
# Additional sources (issue #181 follow-up; see the deep-research shortlist):
#   - NREL `turbine-models` package: free, BSD-3 REFERENCE designs (IEA/NREL/DTU 5-18 MW).
#   - WAsP `.wtg` and tabular `.dat`/`.csv` parsers for OEM curves mined from permit/EIA
#     portals or exported from WAsP/EMD (the practical route to real large-turbine curves).
# ---------------------------------------------------------------------------


def _turbine_models_data_dir() -> Path:
    try:
        import turbine_models
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "Reference curves need the turbine-models package: pip install turbine-models"
        ) from exc
    return Path(turbine_models.__file__).parent / "data"


def list_turbine_models() -> List[str]:
    """List reference turbines available in the NREL ``turbine-models`` package (BSD-3)."""
    return sorted(
        p.stem
        for p in _turbine_models_data_dir().rglob("*.csv")
        if "Validation" not in p.stem
    )


def fetch_turbine_models_curve(
    name: str, *, key: Optional[str] = None, manufacturer: str = "reference"
) -> PowerCurve:
    """Load a power curve from the NREL ``turbine-models`` package by name.

    These are institutional REFERENCE designs (e.g. ``IEA_Reference_15MW_240``,
    ``2020ATB_NREL_Reference_18MW_263``, ``DTU_Reference_v1_10MW_178``), NOT commercial OEM
    curves -- use them as defaults/fallbacks for the 5-18 MW band. Exact stem match first,
    then case-insensitive substring.
    """
    import pandas as pd

    csvs = list(_turbine_models_data_dir().rglob("*.csv"))
    matches = [p for p in csvs if p.stem == name]
    if not matches:
        matches = [
            p
            for p in csvs
            if name.lower() in p.stem.lower() and "Validation" not in p.stem
        ]
    if not matches:
        raise ValueError(
            f"No turbine-models curve named {name!r}; see list_turbine_models()"
        )
    curve_csv = matches[0]
    df = pd.read_csv(curve_csv, dtype=str, keep_default_na=False)
    ws_col = next((c for c in df.columns if "wind speed" in str(c).lower()), None)
    power_col = next(
        (c for c in df.columns if str(c).lower().startswith("power")), None
    )
    if ws_col is None or power_col is None:
        raise ValueError(
            f"{curve_csv.name} missing wind-speed/power columns: {list(df.columns)}"
        )
    ct_col = next(
        (
            c
            for c in df.columns
            if str(c).strip().lower() in ("ct [-]", "ct", "thrust coefficient")
        ),
        None,
    )

    ws: List[float] = []
    power: List[float] = []
    thrust: Optional[List[float]] = [] if ct_col is not None else None

    for row_idx, row in df.iterrows():
        # Skip completely blank trailing lines while failing closed on partial/corrupt rows (#2913).
        if all(not str(val).strip() for val in row.tolist()):
            continue
        line_label = f"{curve_csv.name}:row {int(row_idx) + 2}"  # type: ignore[call-overload]
        w_val = _parse_strict_finite_float(
            row[ws_col], context=f"{line_label} ({ws_col})", allow_negative=False
        )
        p_val = _parse_strict_finite_float(
            row[power_col], context=f"{line_label} ({power_col})", allow_negative=True
        )
        if p_val < -1e-9:
            raise ValueError(
                f"{line_label} ({power_col}): power must be non-negative, got {p_val}"
            )
        ws.append(w_val)
        power.append(p_val)
        if thrust is not None and ct_col is not None:
            ct_val = _parse_strict_finite_float(
                row[ct_col], context=f"{line_label} ({ct_col})", allow_negative=True
            )
            thrust.append(ct_val)

    if not ws:
        raise ValueError(f"{curve_csv.name} contains no curve data rows")
    rated = max(power)
    prov: Dict[str, Any] = {
        "dataset": "NREL turbine-models (BSD-3, reference design)",
        "file": curve_csv.name,
        "read_from_points": ["cut_in_ms", "cut_out_ms"],
    }
    if thrust is not None:
        prov["has_thrust_coefficient"] = True
    return PowerCurve(
        key=key or _slugify(curve_csv.stem),
        manufacturer=manufacturer,
        model=curve_csv.stem,
        rated_capacity_kw=round(rated, 1),
        wind_speeds_ms=ws,
        power_kw=power,
        thrust_coeffs=thrust,
        cut_in_ms=_infer_cut_in_ms(ws, power),
        cut_out_ms=_infer_cut_out_ms(ws, power),
        rated_ms=_rated_wind_speed(ws, power, rated),
        source="nrel_turbine_models",
        provenance=prov,
    )


def from_wasp_wtg(
    path: Any,
    *,
    air_density_kgm3: float = 1.225,  # arch01: ISO 2533 / IEC 61400-12-1 standard sea-level air density (kg/m3)
    manufacturer: str = "",
    key: Optional[str] = None,
) -> PowerCurve:
    """Parse a WAsP ``.wtg`` (XML) turbine file -- the format OEMs / permit portals distribute.

    Multi-mode files carry several ``PerformanceTable`` blocks (one per air density); the one
    nearest ``air_density_kgm3`` is used. ``PowerOutput`` (W) is converted to kW.
    """
    # Local operator-supplied .wtg turbine file, not untrusted network input.
    root = ElementTree.parse(str(path)).getroot()  # nosec B314
    desc = (
        root.get("Description") or root.get("ManufacturerName") or Path(str(path)).stem
    )
    rotor = root.get("RotorDiameter")
    tables = root.findall(".//PerformanceTable")
    if not tables:
        raise ValueError(f"No <PerformanceTable> in WAsP file {path}")

    if (
        _is_bool_like(air_density_kgm3)
        or not math.isfinite(float(air_density_kgm3))
        or float(air_density_kgm3) <= 0.0
    ):
        raise ValueError(
            f"air_density_kgm3 must be finite and > 0; got {air_density_kgm3!r}"
        )

    def _density(table: Any) -> float:
        try:
            return float(table.get("AirDensity"))
        except (TypeError, ValueError):
            return 1.225

    table = min(tables, key=lambda t: abs(_density(t) - air_density_kgm3))
    points = table.findall(".//DataPoint")
    ws: list[float] = []
    power: list[float] = []
    for p in points:
        raw_ws = p.get("WindSpeed")
        raw_po = p.get("PowerOutput")
        if raw_ws is None and raw_po is None:
            continue
        if raw_ws is None or raw_po is None:
            raise ValueError(
                f"Malformed <DataPoint> in WAsP file {path}: missing WindSpeed or PowerOutput"
            )
        ws_val = float(raw_ws)
        po_val = float(raw_po) / 1000.0
        if not (math.isfinite(ws_val) and math.isfinite(po_val)):
            raise ValueError(
                f"Malformed <DataPoint> in WAsP file {path}: non-finite WindSpeed or PowerOutput"
            )
        ws.append(ws_val)
        power.append(po_val)
    rated = max(power) if power else 0.0
    strat = table.find(".//StartStopStrategy")
    cut_in = (
        float(_ci)
        if (strat is not None and (_ci := strat.get("LowSpeedCutIn")))
        else _infer_cut_in_ms(ws, power)
    )
    cut_out = (
        float(_co)
        if (strat is not None and (_co := strat.get("HighSpeedCutOut")))
        else _infer_cut_out_ms(ws, power)
    )
    read = [
        name
        for name, attribute in (
            ("cut_in_ms", "LowSpeedCutIn"),
            ("cut_out_ms", "HighSpeedCutOut"),
        )
        if strat is None or not strat.get(attribute)
    ]
    return PowerCurve(
        key=key or _slugify(str(desc)),
        manufacturer=manufacturer or "unknown",
        model=str(desc),
        rated_capacity_kw=round(rated, 1),
        wind_speeds_ms=ws,
        power_kw=power,
        cut_in_ms=cut_in,
        cut_out_ms=cut_out,
        rated_ms=_rated_wind_speed(ws, power, rated),
        source="wasp_wtg",
        provenance={
            "file": Path(str(path)).name,
            **({"read_from_points": read} if read else {}),
            "air_density_kgm3": _density(table),
            "rotor_diameter_m": float(rotor) if rotor else None,
        },
    )


def _csv_fields(line: str, delimiter: str = ",") -> list[str]:
    try:
        return next(csv.reader([line], delimiter=delimiter, strict=True))
    except csv.Error as exc:
        raise ValueError("Malformed curve CSV record") from exc


def _power_unit(unit: str) -> str:
    name = unit.strip().lower()
    if name in {"kw", "kilowatt", "kilowatts"}:
        return "kw"
    if name in {"w", "watt", "watts"}:
        return "w"
    raise ValueError("Curve power unit must be W or kW")


def _curve_columns(
    header: list[str], unit: str, *, require_explicit_units: bool
) -> list[int]:
    names = [" ".join(cell.lower().split()) for cell in header]
    if not all(names) or len(set(names)) != len(names):
        raise ValueError("Blank or duplicate curve column")
    if require_explicit_units and unit != "kw":
        raise ValueError("External curves require kW")
    speed: list[int] = []
    power: list[int] = []
    thrust: list[int] = []
    power_units = r"(?:kw|kilowatts?)" if unit == "kw" else r"(?:w|watts?)"
    power_pattern = (
        r"(?:(?:rotor[_ ])?electrical[_ ]?power|power|electrical)"
        rf"(?:[_ ]*{power_units}| ?\({power_units}\)| ?\[{power_units}\])"
    )
    for i, h in enumerate(names):
        if re.fullmatch(
            r"(?:wind[_ ]?speed|ws)(?:[_ ]*(?:ms|m_s|mps)| ?\((?:m/s|m/sec|m s-1)\)| ?\[(?:m/s|m/sec|m s-1)\])",
            h,
        ) or (
            not require_explicit_units
            and h in {"wind speed", "wind_speed", "windspeed", "speed", "ws"}
        ):
            speed.append(i)
        elif re.fullmatch(power_pattern, h) or (
            not require_explicit_units
            and h
            in {
                "power",
                "electrical power",
                "electrical_power",
                "rotor electrical power",
                "electrical",
            }
        ):
            power.append(i)
        elif h in {
            "thrust_coefficient",
            "thrust coefficient",
            "thrust_coeff",
            "thrust",
            "ct",
            "ct [-]",
            "ct (-)",
            "thrust_coefficient [-]",
            "thrust coefficient [-]",
        }:
            thrust.append(i)
        elif re.search(
            r"wind|speed|ws|power|electrical|thrust|(?<![a-z0-9])ct(?![a-z0-9])", h
        ):
            raise ValueError(f"Unsupported curve measurement or unit in column {i+1}")
    if len(speed) != 1 or len(power) != 1 or len(thrust) > 1:
        raise ValueError(
            "Could not find ws/power columns with distinct, unambiguous roles"
        )
    return speed + power + thrust


def from_tabular_file(
    path: Any,
    *,
    key: str,
    manufacturer: str,
    model: str,
    rated_capacity_kw: Optional[float] = None,
    power_unit: str = "kW",
    hub_heights_m: Optional[Sequence[float]] = None,
    _external_spec: Optional[Mapping[str, Any]] = None,
    certificate: Optional[str] = None,
) -> PowerCurve:
    """Parse a ws/power table from a ``.dat``/``.tsv``/``.csv`` file.

    For IEA reference ``.dat`` performance files or a curve extracted from a permit-portal
    PDF. Delimiter is sniffed from the extension; the wind-speed and power columns are found
    by header keyword. ``power_unit`` may be ``kW`` (default) or ``W``.
    """
    unit = _power_unit(power_unit)
    delimiter = "\t" if Path(path).suffix.lower() in {".dat", ".tsv"} else ","
    metadata = []
    header: list[str] = []
    columns: list[int] = []
    ws: list[float] = []
    power: list[float] = []
    thrust_coeffs: Optional[List[float]] = None
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        for number, line in enumerate(stream, 1):
            if line.lstrip().startswith("#"):
                if header:
                    raise ValueError(f"Comment after curve header at line {number}")
                metadata.append(line.lstrip()[1:].strip())
                continue
            row = _csv_fields(line, delimiter)
            if all(not cell.strip() for cell in row):
                continue
            if not header:
                header = row
                columns = _curve_columns(
                    header, unit, require_explicit_units=_external_spec is not None
                )
                if len(columns) == 3:
                    thrust_coeffs = []
                continue
            if len(row) != len(header):
                raise ValueError(f"Wrong curve field count at line {number}")
            values = [
                _parse_strict_finite_float(
                    row[col_i],
                    context=f"Curve cell at line {number}",
                    allow_negative=True,
                )
                for col_i in columns
            ]
            ws.append(values[0])
            power.append(values[1] / 1000 if unit == "w" else values[1])
            if thrust_coeffs is not None:
                thrust_coeffs.append(values[2])
    if not header:
        raise ValueError("Missing curve header")
    rated = (
        float(rated_capacity_kw)
        if rated_capacity_kw is not None
        else (max(power) if power else 0.0)
    )
    prov: Dict[str, Any] = {"file": Path(str(path)).name, "power_unit": power_unit}
    if certificate:
        prov["certificate"] = certificate
    if thrust_coeffs is not None:
        prov["has_thrust_coefficient"] = True
    pc = PowerCurve(
        key=key,
        manufacturer=manufacturer,
        model=model,
        rated_capacity_kw=round(rated, 1),
        wind_speeds_ms=ws,
        power_kw=power,
        hub_heights_m=[float(h) for h in (hub_heights_m or [])],
        cut_in_ms=_infer_cut_in_ms(ws, power),
        cut_out_ms=ws[-1],
        thrust_coeffs=thrust_coeffs,
        rated_ms=_rated_wind_speed(ws, power, rated),
        source="tabular_import",
        provenance=prov,
    )
    if _external_spec is not None:
        _validate_external_curve(metadata, len(header), _external_spec, pc)
    return pc


def _validate_external_curve(
    metadata: list[str], width: int, spec: Mapping[str, Any], pc: PowerCurve
) -> None:
    if width != (2 if pc.thrust_coeffs is None else 3):
        raise ValueError("Unexpected external curve columns")
    aliases = {"source": "certificate", "turbine": "model"}
    allowed = {
        "certificate",
        "model",
        "air_density_kgm3",
        "turbulence_intensity",
        "extraction",
        "handling_id",
    }
    slots: dict[str, str] = {}
    for line in metadata:
        fields = _csv_fields(line)
        if len(fields) == 1 and ":" in fields[0]:
            fields = fields[0].split(":", 1)
        if len(fields) != 2 or not fields[1].strip():
            raise ValueError("Expected a metadata key and value")
        name = fields[0].strip().lower()
        slot = aliases.get(name, name)
        if slot not in allowed or slot in slots:
            raise ValueError("Unknown or duplicate curve metadata key")
        slots[slot] = fields[1].strip()
    segments = [part.strip() for part in slots.get("certificate", "").split(",")]
    if not all(segments) or segments[0] != str(spec.get("certificate") or "").strip():
        raise ValueError("Missing or mismatched certificate in curve metadata")
    seen: set[str] = set()
    for segment in segments[1:]:
        if segment.lower() == "released":
            category = "status"
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", segment):
            date.fromisoformat(segment)
            category = "date"
        elif re.fullmatch(r"Table \d+(?:-\d+)*", segment):
            category = "table"
        else:
            raise ValueError("Unsupported certificate qualifier")
        if category in seen:
            raise ValueError(f"Repeated certificate {category}")
        seen.add(category)
    if (
        "handling_id" in slots
        and slots["handling_id"] != str(spec.get("handling_id") or "").strip()
    ):
        raise ValueError("Mismatched handling ID")
    decimal = r"\d+(?:\.\d+)?"
    if "turbulence_intensity" in slots:
        ti = slots["turbulence_intensity"]
        if not re.fullmatch(decimal, ti) or not 0 <= float(ti) <= 1:
            raise ValueError("Invalid turbulence intensity")
    if "extraction" in slots:
        extraction = slots["extraction"]
        if not extraction.isprintable() or re.search(
            r"(?i)\b(?:revok\w*|supersed\w*|withdrawn|draft|invalid|unreleased|expired|cancel\w*|pmd-\d+|rev\s+[a-z0-9]+)\b",
            extraction,
        ):
            raise ValueError("Invalid extraction metadata")
    if spec.get("model"):
        model = str(spec["model"]).strip()
        manufacturer = str(spec.get("manufacturer") or "").strip()
        if slots.get("model") not in {model, f"{manufacturer} {model}".strip()}:
            raise ValueError("Missing or mismatched model in curve metadata")
    if spec.get("air_density_kgm3") is not None:
        raw_density = slots.get("air_density_kgm3", "")
        if not re.fullmatch(decimal, raw_density) or not math.isclose(
            float(raw_density),
            float(spec["air_density_kgm3"]),
            rel_tol=0.0,
            abs_tol=10.0**-6,
        ):
            raise ValueError("Missing or mismatched air density in curve metadata")
    issues = validate_power_curve(pc)
    if issues:
        raise ValueError(f"Invalid external curve: {issues}")
    if pc.rated_ms is None:
        raise ValueError("External curve must reach rated wind speed")
    if pc.cut_in_ms < 1.5 or pc.cut_in_ms > 4.0:
        raise ValueError("External curve cut_in_ms must lie within [1.5, 4.0] m/s")
    if pc.wind_speeds_ms[0] > 4.0 or pc.wind_speeds_ms[-1] < 20.0:
        raise ValueError("External curve must span at least 4 to 20 m/s")
    power = pc.power_kw
    low_wind_knot = any(
        p * 4.0 > pc.rated_capacity_kw
        for w, p in zip(pc.wind_speeds_ms, power, strict=False)
        if w <= 4.0
    )
    if (
        low_wind_knot
        or _linear_interp_at(pc.wind_speeds_ms, power, 4.0) * 4.0 > pc.rated_capacity_kw
    ):
        raise ValueError(
            "Low-wind power at or below 4 m/s exceeds a quarter of rated capacity"
        )
    peak = max(power)
    last_peak = max(i for i, p in enumerate(power) if p >= peak - 10.0**-6)
    if any(power[i + 1] < power[i] - 10.0**-6 for i in range(last_peak)):
        raise ValueError("External curve power must not decrease before the final peak")


def resolve_external_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a store entry, loading a private curve when the entry is external-only.

    Numeric OEM rows stay out of the repository. The entry names an environment
    variable; that variable must point at the extract on the machine that runs
    the calculation.
    """
    resolved = dict(entry)
    if not resolved.get("external_only"):
        return resolved
    if "power_curve" in resolved or "thrust_curve" in resolved:
        raise ValueError(
            "external_only power-curve entry must not embed power or thrust rows"
        )
    env_name = str(resolved.get("env_csv") or "").strip()
    raw_path = os.environ.get(env_name, "").strip() if env_name else ""
    if not raw_path or not Path(raw_path).is_file():
        handling = resolved.get("handling_id", "private curve")
        raise FileNotFoundError(
            f"Power curve {resolved.get('model', '')} is not in the public store "
            f"({handling}). Set {env_name or 'the entry env_csv'} to the extract "
            "outside this repository."
        )
    rated = resolved.get("rated_capacity_kw")
    pc = from_tabular_file(
        raw_path,
        key="external",
        manufacturer=str(resolved.get("manufacturer") or "unknown"),
        model=str(resolved.get("model") or "unknown"),
        rated_capacity_kw=float(rated) if rated is not None else None,
        certificate=(
            str(resolved["certificate"]) if resolved.get("certificate") else None
        ),
        _external_spec=resolved,
    )
    resolved["power_curve"] = {"ws": pc.wind_speeds_ms, "power": pc.power_kw}
    if pc.thrust_coeffs is not None:
        resolved["thrust_curve"] = {
            "ws": list(pc.wind_speeds_ms),
            "ct": pc.thrust_coeffs,
        }
    resolved["cut_in"] = pc.cut_in_ms
    resolved["cut_out"] = pc.cut_out_ms
    resolved["rated"] = pc.rated_ms
    return resolved


def envision_en206_10p5_from_oem_csv(
    path: Path,
    *,
    key: str = "envision_en206_10p5_rho1148",
    hub_heights_m: Optional[Sequence[float]] = None,
    extra_provenance: Optional[Mapping[str, Any]] = None,
) -> PowerCurve:
    """Load Envision EN-206/10.5 from a caller-supplied private CSV.

    Ratings and the certificate label are read from the external-only store
    entry. This function does not embed a host path or the curve table.
    """
    store = yaml.safe_load(DEFAULT_STORE.read_text(encoding="utf-8"))
    spec = store[key] if isinstance(store, dict) else None
    if not isinstance(spec, dict):
        raise KeyError(key)
    pc = from_tabular_file(
        path,
        key=key,
        manufacturer=str(spec.get("manufacturer") or "Envision"),
        model=str(spec.get("model") or key),
        rated_capacity_kw=(
            float(spec["rated_capacity_kw"])
            if spec.get("rated_capacity_kw") is not None
            else None
        ),
        hub_heights_m=hub_heights_m or [],
        certificate=str(spec["certificate"]) if spec.get("certificate") else None,
        _external_spec=spec,
    )
    prov = dict(pc.provenance)
    if spec.get("air_density_kgm3") is not None:
        prov.setdefault("air_density_kgm3", spec["air_density_kgm3"])
    if spec.get("handling_id"):
        prov.setdefault("handling_id", spec["handling_id"])
    if extra_provenance:
        prov.update(dict(extra_provenance))
    return PowerCurve(
        key=pc.key,
        manufacturer=pc.manufacturer,
        model=pc.model,
        rated_capacity_kw=pc.rated_capacity_kw,
        wind_speeds_ms=pc.wind_speeds_ms,
        power_kw=pc.power_kw,
        hub_heights_m=pc.hub_heights_m,
        cut_in_ms=pc.cut_in_ms,
        rated_ms=pc.rated_ms,
        cut_out_ms=pc.cut_out_ms,
        thrust_coeffs=pc.thrust_coeffs,
        source="envision_oem_csv",
        provenance=prov,
    )
