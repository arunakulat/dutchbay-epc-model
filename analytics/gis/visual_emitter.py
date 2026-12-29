"""Config-first DBPL-02 geospatial visual plate emitter with VIS-01 catalogue sealing.

Generates four deterministic, single-panel RGB PNG maps from an explicit
:class:`GisVisualEmitSpec` without embedding any site coordinates or names:

1. ``pad_layout.png`` (or ``pad_layout_and_jetty.png`` when optional jetty coordinates
   are supplied) — turbine pads grouped by entity, plus optional jetty marker.
2. ``pywake_deficit_map.png`` — monochromatic wake-loss and net P50 yield map (or an
   honest placeholder annotation when wake inputs are omitted).
3. ``transmission_corridor_map.png`` — ordered corridor polyline and waypoints with
   subordinate pad context (and optional jetty marker when supplied).
4. ``safety_and_buffer_map.png`` — geodesic-scaled safety-radius rings around each pad.

Outputs are sealed with a schema-validated ``VIS-01`` ``Catalogue`` JSON whose entries
default to ``admission="candidate"``, ``visual_review="unreviewed"``,
``rights="unknown"``, ``confidentiality="private"``, and ``sensitivity="unknown"`` so
automated generation never self-admits visuals without independent review, alongside a
``MANIFEST.sha256`` digest file verified fail-closed via
``app.reports.visual_provenance_verify.verify_gis_visual_bundle``.

Optional plotting and reporting libraries (``matplotlib``, ``Pillow``,
``app.reports.dbpl.style``, and ``app.reports.visual_augmentation``) are imported lazily
at call time so importing this module stays lightweight and dependency-safe.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULTS_PATH = _REPO_ROOT / "config" / "gis" / "visual_emitter_defaults.yaml"

_SHA256_HEX_RE = re.compile(r"\A[a-f0-9]{64}\Z")
_IDENTIFIER_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")

_LAT_MIN_DEG = -90.0  # arch01: WGS-84 geographic latitude lower bound
_LAT_MAX_DEG = 90.0  # arch01: WGS-84 geographic latitude upper bound
_LON_MIN_DEG = -180.0  # arch01: WGS-84 geographic longitude lower bound
_LON_MAX_DEG = 180.0  # arch01: WGS-84 geographic longitude upper bound
_PCT_MIN = 0.0  # arch01: percentage lower bound
_PCT_MAX = 100.0  # arch01: percentage upper bound
_ZERO = 0.0  # arch01: mathematical zero boundary
_HALF = 0.5  # arch01: midpoint interpolation constant
_METRES_PER_KM = 1000.0  # arch01: SI unit conversion (m per km)
_PT_PER_INCH = 72.0  # arch01: typographic points per inch
_MIN_FOOTER_PT = 4.5  # arch01: minimum readable footer font size in points
_FOOTER_WRAP_Y = 0.024  # arch01: wrapped two-line footer vertical anchor
_FOOTER_LINESPACING = 1.15  # arch01: wrapped footer line spacing multiplier
_FOOTER_SAFETY_SHRINK = 0.96  # arch01: horizontal margin safety shrink factor
_LABEL_PAD_X_PX = 3.0  # arch01: horizontal bounding-box clearance between labels (px)
_LABEL_PAD_Y_PX = 2.5  # arch01: vertical bounding-box clearance between labels (px)
_AXES_INSET_PX = 4.0  # arch01: inner axes frame clearance for placed labels (px)
_OBSTACLE_PAD_PX = (
    5.0  # arch01: bounding-box clearance around legend and text boxes (px)
)
_LEADER_DIST_PT = 12.5  # arch01: offset threshold (pt) above which leader lines draw
_ADJACENT_DX_PT = 9.0  # arch01: adjacent label horizontal offset (pt)
_ADJACENT_DY_PT = 7.0  # arch01: adjacent label vertical stagger (pt)
_LEADER_RING_RADII_PT: tuple[float, ...] = (
    16.0,
    24.0,
    34.0,
    46.0,
    60.0,
    76.0,
    96.0,
)  # arch01: concentric collision-avoidance search radii (pt)
_RIGHT_FAN_DEG: tuple[float, ...] = (
    0.0,
    25.0,
    -25.0,
    50.0,
    -50.0,
    75.0,
    -75.0,
    180.0,
    155.0,
    -155.0,
    130.0,
    -130.0,
    105.0,
    -105.0,
)  # arch01: deterministic outward-right angular search order (degrees)
_LEFT_FAN_DEG: tuple[float, ...] = (
    180.0,
    155.0,
    -155.0,
    130.0,
    -130.0,
    105.0,
    -105.0,
    0.0,
    25.0,
    -25.0,
    50.0,
    -50.0,
    75.0,
    -75.0,
)  # arch01: deterministic outward-left angular search order (degrees)

_PLATE_SPECS_WITH_JETTY: tuple[tuple[str, str, str, str], ...] = (
    (
        "pad_layout_and_jetty",
        "pad_layout_and_jetty.png",
        "Turbine pad layout and jetty access",
        "Single-panel site layout showing turbine pads grouped by entity and jetty reference point.",
    ),
    (
        "pywake_deficit_map",
        "pywake_deficit_map.png",
        "Spatial wake deficit and net P50 yield",
        "Single-panel spatial map of turbine wake loss percentage and net P50 energy yield.",
    ),
    (
        "transmission_corridor_map",
        "transmission_corridor_map.png",
        "Transmission corridor alignment and waypoints",
        "Single-panel map plotting ordered transmission corridor waypoints with turbine pad and jetty context.",
    ),
    (
        "safety_and_buffer_map",
        "safety_and_buffer_map.png",
        "Turbine pad safety-radius buffers",
        "Single-panel map showing scaled circular safety-radius buffers around every declared turbine pad.",
    ),
)

_PLATE_SPECS_INLAND: tuple[tuple[str, str, str, str], ...] = (
    (
        "pad_layout",
        "pad_layout.png",
        "Turbine pad layout",
        "Single-panel site layout showing declared turbine pads grouped by entity.",
    ),
    (
        "pywake_deficit_map",
        "pywake_deficit_map.png",
        "Spatial wake deficit and net P50 yield",
        "Single-panel spatial map of turbine wake loss percentage and net P50 energy yield.",
    ),
    (
        "transmission_corridor_map",
        "transmission_corridor_map.png",
        "Transmission corridor alignment and waypoints",
        "Single-panel map plotting ordered transmission corridor waypoints with turbine pad context.",
    ),
    (
        "safety_and_buffer_map",
        "safety_and_buffer_map.png",
        "Turbine pad safety-radius buffers",
        "Single-panel map showing scaled circular safety-radius buffers around every declared turbine pad.",
    ),
)


def _plate_specs_for(
    spec: GisVisualEmitSpec,
) -> tuple[tuple[str, str, str, str], ...]:
    if spec.jetty_lat_deg is not None and spec.jetty_lon_deg is not None:
        return _PLATE_SPECS_WITH_JETTY
    return _PLATE_SPECS_INLAND


class _UniqueSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that fails loudly on duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key in visual emitter defaults: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True)
class _EmitterDefaults:
    """Typed container loaded from ``config/gis/visual_emitter_defaults.yaml``."""

    plate_width_px: int
    plate_height_px: int
    plate_dpi: int
    mm_per_inch: float
    max_image_pixels: int
    png_compress_level: int
    default_safety_radius_m: float
    earth_radius_m: float
    min_cos_lat: float
    circle_segments: int
    axis_padding_fraction: float
    min_axis_span_deg: float
    font_family_priority: tuple[str, ...]
    entity_palette_roles: tuple[str, ...]
    typography_pt: Mapping[str, float]
    layout: Mapping[str, float]
    scale_bar_target_fraction: float
    scale_bar_candidates_m: tuple[float, ...]
    marker_sizes: Mapping[str, float]
    line_widths: Mapping[str, float]
    alpha: Mapping[str, float]
    catalogue_schema_version: str
    catalogue_filename: str
    manifest_filename: str
    default_priority: int


def _load_defaults(path: Path = _DEFAULTS_PATH) -> _EmitterDefaults:
    raw = yaml.load(
        path.read_text(encoding="utf-8"), Loader=_UniqueSafeLoader
    )  # nosec B506
    if not isinstance(raw, Mapping):
        raise ValueError("GIS visual emitter defaults YAML must be a mapping")
    if raw.get("schema_id") != "dutchbay.gis.visual_emitter_defaults.v1":
        raise ValueError(
            f"Unsupported GIS visual emitter defaults schema_id: {raw.get('schema_id')!r}"
        )
    return _EmitterDefaults(
        plate_width_px=int(raw["plate_width_px"]),
        plate_height_px=int(raw["plate_height_px"]),
        plate_dpi=int(raw["plate_dpi"]),
        mm_per_inch=float(raw["mm_per_inch"]),
        max_image_pixels=int(raw["max_image_pixels"]),
        png_compress_level=int(raw["png_compress_level"]),
        default_safety_radius_m=float(raw["default_safety_radius_m"]),
        earth_radius_m=float(raw["earth_radius_m"]),
        min_cos_lat=float(raw["min_cos_lat"]),
        circle_segments=int(raw["circle_segments"]),
        axis_padding_fraction=float(raw["axis_padding_fraction"]),
        min_axis_span_deg=float(raw["min_axis_span_deg"]),
        font_family_priority=tuple(str(v) for v in raw["font_family_priority"]),
        entity_palette_roles=tuple(str(v) for v in raw["entity_palette_roles"]),
        typography_pt={str(k): float(v) for k, v in raw["typography_pt"].items()},
        layout={str(k): float(v) for k, v in raw["layout"].items()},
        scale_bar_target_fraction=float(raw["scale_bar_target_fraction"]),
        scale_bar_candidates_m=tuple(float(v) for v in raw["scale_bar_candidates_m"]),
        marker_sizes={str(k): float(v) for k, v in raw["marker_sizes"].items()},
        line_widths={str(k): float(v) for k, v in raw["line_widths"].items()},
        alpha={str(k): float(v) for k, v in raw["alpha"].items()},
        catalogue_schema_version=str(raw["catalogue_schema_version"]),
        catalogue_filename=str(raw["catalogue_filename"]),
        manifest_filename=str(raw["manifest_filename"]),
        default_priority=int(raw["default_priority"]),
    )


_DEFAULTS = _load_defaults()


def _validate_non_empty_text(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be non-empty")
    return stripped


def _validate_lat(value: float) -> float:
    if not math.isfinite(value) or not (_LAT_MIN_DEG <= value <= _LAT_MAX_DEG):
        raise ValueError(f"lat_deg must be finite and within [-90, 90]; got {value!r}")
    return float(value)


def _validate_lon(value: float) -> float:
    if not math.isfinite(value) or not (_LON_MIN_DEG <= value <= _LON_MAX_DEG):
        raise ValueError(
            f"lon_deg must be finite and within [-180, 180]; got {value!r}"
        )
    return float(value)


class GisPadPoint(BaseModel):
    """One turbine pad coordinate with optional wake and net P50 yield diagnostics."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    pad_id: str
    entity: str
    lat_deg: float
    lon_deg: float
    wake_loss_pct: float | None = None
    net_aep_gwh: float | None = None

    @field_validator("pad_id")
    @classmethod
    def _check_pad_id(cls, value: str) -> str:
        return _validate_non_empty_text(value, "pad_id")

    @field_validator("entity")
    @classmethod
    def _check_entity(cls, value: str) -> str:
        return _validate_non_empty_text(value, "entity")

    @field_validator("lat_deg")
    @classmethod
    def _check_lat(cls, value: float) -> float:
        return _validate_lat(value)

    @field_validator("lon_deg")
    @classmethod
    def _check_lon(cls, value: float) -> float:
        return _validate_lon(value)

    @field_validator("wake_loss_pct")
    @classmethod
    def _check_wake_loss_pct(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or not (_PCT_MIN <= value <= _PCT_MAX):
            raise ValueError(
                f"wake_loss_pct must be finite and within [0, 100]; got {value!r}"
            )
        return float(value)

    @field_validator("net_aep_gwh")
    @classmethod
    def _check_net_aep_gwh(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or value < _ZERO:
            raise ValueError(
                f"net_aep_gwh must be finite and non-negative; got {value!r}"
            )
        return float(value)


class GisCorridorWaypoint(BaseModel):
    """One ordered transmission corridor waypoint in WGS-84 degrees."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str
    lat_deg: float
    lon_deg: float

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _validate_non_empty_text(value, "name")

    @field_validator("lat_deg")
    @classmethod
    def _check_lat(cls, value: float) -> float:
        return _validate_lat(value)

    @field_validator("lon_deg")
    @classmethod
    def _check_lon(cls, value: float) -> float:
        return _validate_lon(value)


class GisVisualEmitSpec(BaseModel):
    """Config-first input specification for emitting four DBPL-02 geospatial plates."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    scenario_name: str
    pads: tuple[GisPadPoint, ...]
    jetty_lat_deg: float | None = None
    jetty_lon_deg: float | None = None
    corridor_waypoints: tuple[GisCorridorWaypoint, ...] = ()
    safety_radius_m: float = Field(default=_DEFAULTS.default_safety_radius_m)
    width_px: int = Field(default=_DEFAULTS.plate_width_px)
    height_px: int = Field(default=_DEFAULTS.plate_height_px)
    dpi: int = Field(default=_DEFAULTS.plate_dpi)
    config_sha256: str | None = None

    @field_validator("scenario_name")
    @classmethod
    def _check_scenario_name(cls, value: str) -> str:
        return _validate_non_empty_text(value, "scenario_name")

    @field_validator("jetty_lat_deg")
    @classmethod
    def _check_jetty_lat(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return _validate_lat(value)

    @field_validator("jetty_lon_deg")
    @classmethod
    def _check_jetty_lon(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return _validate_lon(value)

    @field_validator("safety_radius_m")
    @classmethod
    def _check_safety_radius_m(cls, value: float) -> float:
        if not math.isfinite(value) or value <= _ZERO:
            raise ValueError(
                f"safety_radius_m must be finite and positive; got {value!r}"
            )
        return float(value)

    @field_validator("width_px", "height_px", "dpi")
    @classmethod
    def _check_positive_int(cls, value: int, info: Any) -> int:
        if value <= 0:
            raise ValueError(f"{info.field_name} must be positive; got {value!r}")
        return int(value)

    @field_validator("config_sha256")
    @classmethod
    def _check_config_sha256(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SHA256_HEX_RE.fullmatch(value):
            raise ValueError(
                f"config_sha256 must be a 64-character lowercase hex digest; got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _check_bundle_invariants(self) -> GisVisualEmitSpec:
        if (self.jetty_lat_deg is None) != (self.jetty_lon_deg is None):
            raise ValueError(
                "jetty_lat_deg and jetty_lon_deg must either both be provided or both be omitted"
            )
        if not self.pads:
            raise ValueError("pads must contain at least one turbine pad")
        seen_ids: set[str] = set()
        for pad in self.pads:
            if pad.pad_id in seen_ids:
                raise ValueError(f"Duplicate pad_id detected: {pad.pad_id!r}")
            seen_ids.add(pad.pad_id)
        if self.width_px * self.height_px > _DEFAULTS.max_image_pixels:
            raise ValueError(
                f"Requested plate dimensions {self.width_px}x{self.height_px} exceed "
                f"max_image_pixels={_DEFAULTS.max_image_pixels}"
            )
        return self


class GisVisualBundleReceipt(BaseModel):
    """Sealed output receipt for a DBPL-02 geospatial plate bundle and VIS-01 catalogue."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_id: Literal["dutchbay.gis.visual_bundle.v1"] = (
        "dutchbay.gis.visual_bundle.v1"
    )
    catalogue_path: str
    catalogue_sha256: str
    manifest_path: str
    manifest_sha256: str
    plate_paths: dict[str, str]
    plate_sha256: dict[str, str]
    plate_dimensions_px: dict[str, tuple[int, int]]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    release_authorized: Literal[False] = False


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    clean = hex_color.lstrip("#")
    return (
        int(clean[0:2], 16) / 255.0,  # arch01: 8-bit RGB channel normalization
        int(clean[2:4], 16) / 255.0,  # arch01: 8-bit RGB channel normalization
        int(clean[4:6], 16) / 255.0,  # arch01: 8-bit RGB channel normalization
    )


def _interpolate_rgb(
    low_hex: str, high_hex: str, t: float
) -> tuple[float, float, float]:
    low = _hex_to_rgb(low_hex)
    high = _hex_to_rgb(high_hex)
    clamped = max(_ZERO, min(1.0, t))  # arch01: unit interpolation interval [0, 1]
    return (
        low[0] + (high[0] - low[0]) * clamped,
        low[1] + (high[1] - low[1]) * clamped,
        low[2] + (high[2] - low[2]) * clamped,
    )


def _atomic_write_regular_file(directory: Path, filename: str, data: bytes) -> Path:
    target = directory / filename
    if target.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked output file: {target}")
    if target.is_dir():
        raise ValueError(f"Refusing to overwrite directory output path: {target}")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{filename}.", suffix=".tmp", dir=directory
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if target.is_symlink():
            raise ValueError(f"Refusing to replace symlinked output file: {target}")
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def _cos_lat(lat_deg: float) -> float:
    return max(math.cos(math.radians(lat_deg)), _DEFAULTS.min_cos_lat)


def _degree_offsets_for_metres(radius_m: float, lat_deg: float) -> tuple[float, float]:
    dlat_deg = math.degrees(radius_m / _DEFAULTS.earth_radius_m)
    dlon_deg = math.degrees(radius_m / (_DEFAULTS.earth_radius_m * _cos_lat(lat_deg)))
    return dlon_deg, dlat_deg


def _compute_bounds(
    lons: Sequence[float],
    lats: Sequence[float],
    *,
    extra_dlon_deg: float = _ZERO,
    extra_dlat_deg: float = _ZERO,
) -> tuple[float, float, float, float]:
    min_lon = min(lons) - extra_dlon_deg
    max_lon = max(lons) + extra_dlon_deg
    min_lat = min(lats) - extra_dlat_deg
    max_lat = max(lats) + extra_dlat_deg

    span_lon = max(max_lon - min_lon, _DEFAULTS.min_axis_span_deg)
    span_lat = max(max_lat - min_lat, _DEFAULTS.min_axis_span_deg)
    pad_lon = span_lon * _DEFAULTS.axis_padding_fraction
    pad_lat = span_lat * _DEFAULTS.axis_padding_fraction

    mid_lon = (min_lon + max_lon) * _HALF
    mid_lat = (min_lat + max_lat) * _HALF
    return (
        mid_lon - span_lon * _HALF - pad_lon,
        mid_lon + span_lon * _HALF + pad_lon,
        mid_lat - span_lat * _HALF - pad_lat,
        mid_lat + span_lat * _HALF + pad_lat,
    )


def _choose_scale_bar_m(span_lon_deg: float, mean_lat_deg: float) -> float:
    total_width_m = (
        math.radians(span_lon_deg) * _DEFAULTS.earth_radius_m * _cos_lat(mean_lat_deg)
    )
    target_m = total_width_m * _DEFAULTS.scale_bar_target_fraction
    best = _DEFAULTS.scale_bar_candidates_m[0]
    for candidate in _DEFAULTS.scale_bar_candidates_m:
        if candidate <= target_m:
            best = candidate
    return best


def _load_plotting_deps() -> tuple[Any, Any, Any, Mapping[str, str]]:
    """Lazily import optional plotting and DBPL style dependencies."""
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise ImportError(
            "analytics.gis.visual_emitter requires matplotlib to emit PNG plates"
        ) from exc
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            "analytics.gis.visual_emitter requires Pillow (PIL) to serialize RGB PNG plates"
        ) from exc
    try:
        from app.reports.dbpl.style import DBPL_PALETTE
    except ImportError as exc:
        raise ImportError(
            "analytics.gis.visual_emitter requires app.reports.dbpl.style for DBPL-02 palette tokens"
        ) from exc
    return Figure, FigureCanvasAgg, Image, DBPL_PALETTE


def _prepare_figure(
    spec: GisVisualEmitSpec,
    *,
    figure_cls: Any,
    canvas_cls: Any,
    palette: Mapping[str, str],
    title: str,
    subtitle: str,
    mean_lat_deg: float,
    bounds: tuple[float, float, float, float],
) -> tuple[Any, Any, Any]:
    fig_w_in = spec.width_px / float(spec.dpi)
    fig_h_in = spec.height_px / float(spec.dpi)
    fig = figure_cls(
        figsize=(fig_w_in, fig_h_in), dpi=spec.dpi, facecolor=palette["paper"]
    )
    canvas = canvas_cls(fig)
    layout = _DEFAULTS.layout
    ax = fig.add_axes(
        (
            layout["left"],
            layout["bottom"],
            layout["right"] - layout["left"],
            layout["top"] - layout["bottom"],
        ),
        facecolor=palette["paper"],
    )

    typo = _DEFAULTS.typography_pt
    font_list = list(_DEFAULTS.font_family_priority)
    x_min, x_max, y_min, y_max = bounds
    ax_w_in = fig_w_in * (layout["right"] - layout["left"])
    ax_h_in = fig_h_in * (layout["top"] - layout["bottom"])
    cos_lat = _cos_lat(mean_lat_deg)
    span_x = x_max - x_min
    span_y = y_max - y_min
    target_span_x = span_y * (ax_w_in / ax_h_in) / cos_lat
    if target_span_x > span_x:
        mid_x = (x_min + x_max) * _HALF
        x_min = mid_x - target_span_x * _HALF
        x_max = mid_x + target_span_x * _HALF
    else:
        target_span_y = span_x * cos_lat * (ax_h_in / ax_w_in)
        mid_y = (y_min + y_max) * _HALF
        y_min = mid_y - target_span_y * _HALF
        y_max = mid_y + target_span_y * _HALF
    ax.set_xlim(x_min, x_max)
    ax.set_ylim(y_min, y_max)
    ax.set_aspect(
        1.0 / cos_lat, adjustable="box"
    )  # arch01: equirectangular aspect ratio

    ax.grid(
        True,
        linewidth=_DEFAULTS.line_widths["grid"],
        color=palette["rule_section"],
        alpha=_DEFAULTS.alpha["grid"],
        linestyle="--",
    )
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(palette["rule_body"])
    ax.spines["bottom"].set_color(palette["rule_body"])
    ax.spines["left"].set_linewidth(_DEFAULTS.line_widths["spine"])
    ax.spines["bottom"].set_linewidth(_DEFAULTS.line_widths["spine"])
    ax.tick_params(
        axis="both",
        labelsize=typo["tick"],
        colors=palette["meta"],
        labelrotation=_ZERO,
    )
    ax.set_xlabel(
        "Longitude (degrees east)",
        fontsize=typo["axis_label"],
        color=palette["ink"],
        fontfamily=font_list,
    )
    ax.set_ylabel(
        "Latitude (degrees north)",
        fontsize=typo["axis_label"],
        color=palette["ink"],
        fontfamily=font_list,
    )

    fig.text(
        layout["left"],
        0.93,  # arch01: title vertical anchor in figure fraction
        title,
        fontsize=typo["title"],
        fontweight="bold",
        color=palette["ink"],
        fontfamily=font_list,
        va="top",
    )
    fig.text(
        layout["left"],
        0.87,  # arch01: subtitle vertical anchor in figure fraction
        subtitle,
        fontsize=typo["subtitle"],
        color=palette["meta"],
        fontfamily=font_list,
        va="top",
    )

    hold_str = ", ".join(HOLD_UNION)
    source_line = (
        f"Source: scenario={spec.scenario_name} | WGS-84 equirectangular local view | "
        f"Candidate unreviewed visual | Active HOLD ({hold_str})"
    )
    footer_artist = fig.text(
        layout["left"],
        0.04,  # arch01: source footer vertical anchor in figure fraction
        source_line,
        fontsize=typo["source"],
        color=palette["meta"],
        fontfamily=font_list,
        va="bottom",
    )
    _fit_footer_text(
        canvas,
        footer_artist,
        source_line=source_line,
        max_x_px=float(layout["right"]) * float(spec.width_px),
        base_fontsize=float(typo["source"]),
    )

    ax.apply_aspect()
    visible_x_min, visible_x_max = ax.get_xlim()
    visible_y_min, visible_y_max = ax.get_ylim()
    _draw_scale_bar(
        ax,
        (visible_x_min, visible_x_max, visible_y_min, visible_y_max),
        mean_lat_deg,
        palette,
        font_list,
    )
    return fig, canvas, ax


def _fit_footer_text(
    canvas: Any,
    footer_artist: Any,
    *,
    source_line: str,
    max_x_px: float,
    base_fontsize: float,
) -> None:
    """Wrap and/or downsize the source footer so it never clips past the right margin."""
    canvas.draw()
    renderer = canvas.get_renderer()
    bbox = footer_artist.get_window_extent(renderer=renderer)
    if bbox.x1 <= max_x_px:
        return
    if " | " in source_line:
        parts = source_line.split(" | ")
        mid = len(source_line) * _HALF
        best_idx = 1  # arch01: fallback split after first pipe segment
        best_diff = float("inf")
        for idx in range(1, len(parts)):
            left_len = len(" | ".join(parts[:idx]))
            diff = abs(left_len - mid)
            if diff < best_diff:
                best_diff = diff
                best_idx = idx
        wrapped = f"{' | '.join(parts[:best_idx])}\n{' | '.join(parts[best_idx:])}"
        footer_artist.set_text(wrapped)
        footer_artist.set_y(_FOOTER_WRAP_Y)
        footer_artist.set_linespacing(_FOOTER_LINESPACING)
        canvas.draw()
        renderer = canvas.get_renderer()
        bbox = footer_artist.get_window_extent(renderer=renderer)
    cur_fs = base_fontsize
    while bbox.x1 > max_x_px and cur_fs > _MIN_FOOTER_PT:
        span_px = max(1.0, float(bbox.x1 - bbox.x0))  # arch01: guard zero width
        avail_px = max(
            1.0, max_x_px - float(bbox.x0)
        )  # arch01: guard zero target width
        next_fs = max(
            _MIN_FOOTER_PT, cur_fs * (avail_px / span_px) * _FOOTER_SAFETY_SHRINK
        )
        if next_fs >= cur_fs:
            break
        cur_fs = next_fs
        footer_artist.set_fontsize(cur_fs)
        canvas.draw()
        renderer = canvas.get_renderer()
        bbox = footer_artist.get_window_extent(renderer=renderer)
    if bbox.x1 > max_x_px:
        avail_px = max(1.0, max_x_px - float(bbox.x0))  # arch01: guard zero width
        span_px = max(1.0, float(bbox.x1 - bbox.x0))  # arch01: guard zero width
        max_line_chars = max(
            1, max(len(line) for line in footer_artist.get_text().splitlines())
        )
        wrap_width = max(
            24,
            int(max_line_chars * (avail_px / span_px) * _FOOTER_SAFETY_SHRINK),
        )  # arch01: minimum readable wrapped footer width in characters
        wrapped_lines: list[str] = []
        for raw_line in footer_artist.get_text().splitlines():
            wrapped_lines.extend(
                textwrap.wrap(raw_line, width=wrap_width, break_on_hyphens=False)
                or [raw_line]
            )
        footer_artist.set_text("\n".join(wrapped_lines))
        footer_artist.set_y(_FOOTER_WRAP_Y)
        footer_artist.set_linespacing(_FOOTER_LINESPACING)
        canvas.draw()


@dataclass(frozen=True)
class _LabelSpec:
    x: float
    y: float
    text: str
    color: Any
    fontweight: str = "normal"
    marker_radius_pt: float = (
        5.5  # arch01: default scatter marker exclusion radius (pt)
    )


def _rect_intersection_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return _ZERO
    return (ix1 - ix0) * (iy1 - iy0)


def _rect_outside_area(
    rect: tuple[float, float, float, float],
    bounds: tuple[float, float, float, float],
) -> float:
    total = max(_ZERO, rect[2] - rect[0]) * max(_ZERO, rect[3] - rect[1])
    inside = _rect_intersection_area(rect, bounds)
    return max(_ZERO, total - inside)


def _candidate_offsets(prefer_right: bool) -> list[tuple[float, float, str, str]]:
    right_adj = [
        (_ADJACENT_DX_PT, _ZERO, "left", "center"),
        (_ADJACENT_DX_PT, _ADJACENT_DY_PT, "left", "bottom"),
        (_ADJACENT_DX_PT, -_ADJACENT_DY_PT, "left", "top"),
    ]
    left_adj = [
        (-_ADJACENT_DX_PT, _ZERO, "right", "center"),
        (-_ADJACENT_DX_PT, _ADJACENT_DY_PT, "right", "bottom"),
        (-_ADJACENT_DX_PT, -_ADJACENT_DY_PT, "right", "top"),
    ]
    vert_adj = [
        (
            _ZERO,
            _ADJACENT_DX_PT + 1.0,
            "center",
            "bottom",
        ),  # arch01: vertical stagger clearance
        (
            _ZERO,
            -(_ADJACENT_DX_PT + 1.0),
            "center",
            "top",
        ),  # arch01: vertical stagger clearance
    ]
    out: list[tuple[float, float, str, str]] = (
        [*right_adj, *left_adj, *vert_adj]
        if prefer_right
        else [*left_adj, *right_adj, *vert_adj]
    )
    angles = _RIGHT_FAN_DEG if prefer_right else _LEFT_FAN_DEG
    for dist in _LEADER_RING_RADII_PT:
        for deg in angles:
            rad = math.radians(deg)
            dx = dist * math.cos(rad)
            dy = dist * math.sin(rad)
            ha = (
                "left" if dx > 2.0 else ("right" if dx < -2.0 else "center")
            )  # arch01: alignment deadband (pt)
            va = (
                "center" if abs(dy) < 4.0 else ("bottom" if dy > _ZERO else "top")
            )  # arch01: vertical alignment deadband (pt)
            out.append((dx, dy, ha, va))
    return out


def _place_non_overlapping_annotations(
    ax: Any,
    canvas: Any,
    items: Sequence[_LabelSpec],
    *,
    dpi: int,
    fontsize: float,
    font_list: list[str],
    leader_color: Any,
) -> None:
    """Place deterministic collision-avoiding marker annotations inside plot bounds."""
    if not items:
        return
    canvas.draw()
    renderer = canvas.get_renderer()
    ax_bb = ax.get_window_extent(renderer=renderer)
    inner_bounds = (
        float(ax_bb.x0) + _AXES_INSET_PX,
        float(ax_bb.y0) + _AXES_INSET_PX,
        float(ax_bb.x1) - _AXES_INSET_PX,
        float(ax_bb.y1) - _AXES_INSET_PX,
    )

    obstacles: list[tuple[float, float, float, float]] = []
    legend = ax.get_legend()
    if legend is not None:
        lb = legend.get_window_extent(renderer=renderer)
        obstacles.append(
            (
                float(lb.x0) - _OBSTACLE_PAD_PX,
                float(lb.y0) - _OBSTACLE_PAD_PX,
                float(lb.x1) + _OBSTACLE_PAD_PX,
                float(lb.y1) + _OBSTACLE_PAD_PX,
            )
        )
    for txt_artist in ax.texts:
        tb = txt_artist.get_window_extent(renderer=renderer)
        obstacles.append(
            (
                float(tb.x0) - _OBSTACLE_PAD_PX,
                float(tb.y0) - _OBSTACLE_PAD_PX,
                float(tb.x1) + _OBSTACLE_PAD_PX,
                float(tb.y1) + _OBSTACLE_PAD_PX,
            )
        )

    px_per_pt = float(dpi) / _PT_PER_INCH
    marker_boxes: list[tuple[float, float, float, float]] = []
    for it in items:
        mx, my = ax.transData.transform((it.x, it.y))
        r_px = it.marker_radius_pt * px_per_pt + _LABEL_PAD_X_PX
        marker_boxes.append(
            (float(mx) - r_px, float(my) - r_px, float(mx) + r_px, float(my) + r_px)
        )

    sorted_xs = sorted(it.x for it in items)
    mid_x = sorted_xs[len(sorted_xs) // 2]  # arch01: median index
    ordered = sorted(items, key=lambda it: (-it.y, it.x, it.text))
    placed_boxes: list[tuple[float, float, float, float]] = []

    for it in ordered:
        prefer_right = True if len(items) == 1 else (it.x >= mid_x)
        candidates = _candidate_offsets(prefer_right)
        ann = ax.annotate(
            it.text,
            (it.x, it.y),
            xytext=(candidates[0][0], candidates[0][1]),
            textcoords="offset points",
            ha=candidates[0][2],
            va=candidates[0][3],
            fontsize=fontsize,
            fontweight=it.fontweight,
            color=it.color,
            fontfamily=font_list,
            zorder=5,  # arch01: matplotlib draw order for direct labels
        )
        best_choice = candidates[0]
        best_rect = (0.0, 0.0, 0.0, 0.0)
        best_penalty = float("inf")

        for dx, dy, ha, va in candidates:
            ann.set_position((dx, dy))
            ann.set_ha(ha)
            ann.set_va(va)
            bb = ann.get_window_extent(renderer=renderer)
            rect = (
                float(bb.x0) - _LABEL_PAD_X_PX,
                float(bb.y0) - _LABEL_PAD_Y_PX,
                float(bb.x1) + _LABEL_PAD_X_PX,
                float(bb.y1) + _LABEL_PAD_Y_PX,
            )
            outside = _rect_outside_area(rect, inner_bounds)
            lbl_overlap = sum(_rect_intersection_area(rect, pb) for pb in placed_boxes)
            obs_overlap = sum(_rect_intersection_area(rect, ob) for ob in obstacles)
            mrk_overlap = sum(_rect_intersection_area(rect, mb) for mb in marker_boxes)
            penalty = (
                outside * 100.0  # arch01: heavy penalty for clipping outside axes
                + lbl_overlap * 10.0  # arch01: penalty weight for label-label collision
                + obs_overlap * 5.0  # arch01: penalty weight for obstacle overlap
                + mrk_overlap * 5.0  # arch01: penalty weight for marker overlap
            )
            if penalty < best_penalty:
                best_penalty = penalty
                best_choice = (dx, dy, ha, va)
                best_rect = rect
            if penalty == _ZERO:
                break

        dx, dy, ha, va = best_choice
        if math.hypot(dx, dy) > _LEADER_DIST_PT:
            ann.remove()
            ax.annotate(
                it.text,
                (it.x, it.y),
                xytext=(dx, dy),
                textcoords="offset points",
                ha=ha,
                va=va,
                fontsize=fontsize,
                fontweight=it.fontweight,
                color=it.color,
                fontfamily=font_list,
                arrowprops={
                    "arrowstyle": "-",
                    "color": leader_color,
                    "linewidth": _DEFAULTS.line_widths["grid"],
                    "alpha": 0.75,  # arch01: subtle leader line opacity
                    "shrinkA": 2.0,  # arch01: leader tail pad (pt)
                    "shrinkB": it.marker_radius_pt,
                },
                zorder=5,  # arch01: matplotlib draw order for direct labels
            )
        else:
            ann.set_position((dx, dy))
            ann.set_ha(ha)
            ann.set_va(va)
        placed_boxes.append(best_rect)


def _draw_scale_bar(
    ax: Any,
    bounds: tuple[float, float, float, float],
    mean_lat_deg: float,
    palette: Mapping[str, str],
    font_list: list[str],
) -> None:
    x_min, x_max, y_min, y_max = bounds
    span_x = x_max - x_min
    span_y = y_max - y_min
    bar_m = _choose_scale_bar_m(span_x, mean_lat_deg)
    bar_dlon_deg, _ = _degree_offsets_for_metres(bar_m, mean_lat_deg)
    x_end = x_max - span_x * 0.04  # arch01: scale-bar right margin fraction
    x_start = x_end - bar_dlon_deg
    y_pos = y_min + span_y * 0.06  # arch01: scale-bar bottom margin fraction
    ax.plot(
        [x_start, x_end],
        [y_pos, y_pos],
        color=palette["ink"],
        linewidth=_DEFAULTS.line_widths["scale_bar"],
        solid_capstyle="butt",
        zorder=6,  # arch01: matplotlib draw order above grid and rings
    )
    label = (
        f"{bar_m / _METRES_PER_KM:.1f} km"
        if bar_m >= _METRES_PER_KM
        else f"{int(bar_m)} m"
    )
    ax.text(
        (x_start + x_end) * _HALF,
        y_pos + span_y * 0.02,  # arch01: scale-bar label vertical offset fraction
        label,
        ha="center",
        va="bottom",
        fontsize=_DEFAULTS.typography_pt["source"],
        color=palette["ink"],
        fontfamily=font_list,
        zorder=6,  # arch01: matplotlib draw order above grid and rings
    )


def _render_rgb_png(
    fig: Any,
    canvas: Any,
    image_mod: Any,
    spec: GisVisualEmitSpec,
) -> tuple[bytes, tuple[int, int]]:
    canvas.draw()
    raw_buf = io.BytesIO()
    canvas.print_png(raw_buf)
    raw_buf.seek(0)
    with image_mod.open(raw_buf) as parsed:
        rgb = parsed.convert("RGB")
        if rgb.size != (spec.width_px, spec.height_px):
            raise ValueError(
                f"Rendered plate size {rgb.size} does not match requested "
                f"({spec.width_px}, {spec.height_px})"
            )
        out_buf = io.BytesIO()
        rgb.save(
            out_buf,
            format="PNG",
            dpi=(spec.dpi, spec.dpi),
            optimize=False,
            compress_level=_DEFAULTS.png_compress_level,
        )
        size = rgb.size
    return out_buf.getvalue(), (int(size[0]), int(size[1]))


def _draw_pad_layout_plate(
    spec: GisVisualEmitSpec,
    deps: tuple[Any, Any, Any, Mapping[str, str]],
) -> tuple[bytes, tuple[int, int]]:
    figure_cls, canvas_cls, image_mod, palette = deps
    jetty_lat = spec.jetty_lat_deg
    jetty_lon = spec.jetty_lon_deg
    has_jetty = jetty_lat is not None and jetty_lon is not None
    lons = [p.lon_deg for p in spec.pads]
    lats = [p.lat_deg for p in spec.pads]
    if jetty_lat is not None and jetty_lon is not None:
        lons.append(jetty_lon)
        lats.append(jetty_lat)
    mean_lat = sum(lats) / len(lats)
    bounds = _compute_bounds(lons, lats)
    plate_title = _plate_specs_for(spec)[0][2]
    dims_note = (
        f"{spec.width_px} x {spec.height_px} px "
        f"({spec.width_px / spec.dpi * _DEFAULTS.mm_per_inch:.0f} mm x "
        f"{spec.height_px / spec.dpi * _DEFAULTS.mm_per_inch:.0f} mm @ {spec.dpi} DPI)"
    )
    subtitle = (
        f"{dims_note} | {len(spec.pads)} declared pads and jetty reference"
        if has_jetty
        else f"{dims_note} | {len(spec.pads)} declared pads"
    )
    fig, canvas, ax = _prepare_figure(
        spec,
        figure_cls=figure_cls,
        canvas_cls=canvas_cls,
        palette=palette,
        title=plate_title,
        subtitle=subtitle,
        mean_lat_deg=mean_lat,
        bounds=bounds,
    )
    font_list = list(_DEFAULTS.font_family_priority)
    entities = sorted({p.entity for p in spec.pads})
    roles = _DEFAULTS.entity_palette_roles
    entity_color = {
        entity: palette[roles[idx % len(roles)]] for idx, entity in enumerate(entities)
    }

    label_items: list[_LabelSpec] = []
    pad_radius_pt = math.sqrt(_DEFAULTS.marker_sizes["pad"] / math.pi)
    for entity in entities:
        pts = [p for p in spec.pads if p.entity == entity]
        ax.scatter(
            [p.lon_deg for p in pts],
            [p.lat_deg for p in pts],
            s=_DEFAULTS.marker_sizes["pad"],
            color=entity_color[entity],
            edgecolors=palette["paper"],
            linewidths=0.8,  # arch01: marker outline width in points
            label=entity,
            zorder=4,  # arch01: matplotlib draw order for turbine markers
        )
        for p in pts:
            label_items.append(
                _LabelSpec(
                    x=p.lon_deg,
                    y=p.lat_deg,
                    text=p.pad_id,
                    color=palette["ink"],
                    marker_radius_pt=pad_radius_pt,
                )
            )

    if jetty_lat is not None and jetty_lon is not None:
        jetty_radius_pt = math.sqrt(_DEFAULTS.marker_sizes["jetty"] / math.pi)
        ax.scatter(
            [jetty_lon],
            [jetty_lat],
            s=_DEFAULTS.marker_sizes["jetty"],
            marker="D",
            color=palette["warn_rule"],
            edgecolors=palette["paper"],
            linewidths=0.9,  # arch01: marker outline width in points
            label="Jetty",
            zorder=5,  # arch01: matplotlib draw order for jetty marker
        )
        label_items.append(
            _LabelSpec(
                x=jetty_lon,
                y=jetty_lat,
                text="Jetty",
                color=palette["warn_rule"],
                fontweight="bold",
                marker_radius_pt=jetty_radius_pt,
            )
        )
    ax.legend(
        loc="upper left",
        frameon=True,
        facecolor=palette["paper"],
        edgecolor=palette["rule_section"],
        fontsize=_DEFAULTS.typography_pt["legend"],
    )
    _place_non_overlapping_annotations(
        ax,
        canvas,
        label_items,
        dpi=spec.dpi,
        fontsize=_DEFAULTS.typography_pt["label"],
        font_list=font_list,
        leader_color=palette["meta"],
    )
    return _render_rgb_png(fig, canvas, image_mod, spec)


def _draw_wake_deficit_plate(
    spec: GisVisualEmitSpec,
    deps: tuple[Any, Any, Any, Mapping[str, str]],
) -> tuple[bytes, tuple[int, int]]:
    figure_cls, canvas_cls, image_mod, palette = deps
    lons = [p.lon_deg for p in spec.pads]
    lats = [p.lat_deg for p in spec.pads]
    mean_lat = sum(lats) / len(lats)
    bounds = _compute_bounds(lons, lats)

    wake_vals = [p.wake_loss_pct for p in spec.pads if p.wake_loss_pct is not None]
    aep_vals = [p.net_aep_gwh for p in spec.pads if p.net_aep_gwh is not None]
    if wake_vals and aep_vals:
        subtitle = "Wake loss (%) encoded by monochromatic DBPL tint; marker area scales with net P50 yield (GWh)"
    elif wake_vals:
        subtitle = "Wake loss (%) encoded by monochromatic DBPL tint (net P50 yield not supplied)"
    elif aep_vals:
        subtitle = "Net P50 yield (GWh) encoded by monochromatic DBPL tint and marker area (wake loss not supplied)"
    else:
        subtitle = "Wake deficit and net P50 yield inputs not supplied in specification"

    fig, canvas, ax = _prepare_figure(
        spec,
        figure_cls=figure_cls,
        canvas_cls=canvas_cls,
        palette=palette,
        title=_plate_specs_for(spec)[1][2],
        subtitle=subtitle,
        mean_lat_deg=mean_lat,
        bounds=bounds,
    )
    font_list = list(_DEFAULTS.font_family_priority)

    if not wake_vals and not aep_vals:
        pad_radius_pt = math.sqrt(_DEFAULTS.marker_sizes["pad"] / math.pi)
        ax.scatter(
            lons,
            lats,
            s=_DEFAULTS.marker_sizes["pad"],
            color=palette["meta"],
            edgecolors=palette["paper"],
            linewidths=0.8,  # arch01: marker outline width in points
            zorder=4,  # arch01: matplotlib draw order for turbine markers
        )
        ax.text(
            _HALF,
            _HALF,
            "Wake deficit and net P50 yield not supplied in specification",
            transform=ax.transAxes,
            ha="center",
            va="center",
            fontsize=_DEFAULTS.typography_pt["annotation"],
            color=palette["warn_text"],
            fontfamily=font_list,
            bbox={
                "boxstyle": "round,pad=0.4",
                "facecolor": palette["warn_bg"],
                "edgecolor": palette["warn_bar"],
                "linewidth": _DEFAULTS.line_widths["spine"],
            },
        )
        _place_non_overlapping_annotations(
            ax,
            canvas,
            [
                _LabelSpec(
                    x=p.lon_deg,
                    y=p.lat_deg,
                    text=p.pad_id,
                    color=palette["meta"],
                    marker_radius_pt=pad_radius_pt,
                )
                for p in spec.pads
            ],
            dpi=spec.dpi,
            fontsize=_DEFAULTS.typography_pt["label"],
            font_list=font_list,
            leader_color=palette["meta"],
        )
        return _render_rgb_png(fig, canvas, image_mod, spec)

    color_basis = wake_vals if wake_vals else aep_vals
    c_min = min(color_basis)
    c_max = max(color_basis)
    c_span = c_max - c_min

    a_min = min(aep_vals) if aep_vals else _ZERO
    a_max = max(aep_vals) if aep_vals else _ZERO
    a_span = a_max - a_min
    s_min = _DEFAULTS.marker_sizes["wake_min"]
    s_max = _DEFAULTS.marker_sizes["wake_max"]

    wake_label_items: list[_LabelSpec] = []
    for p in spec.pads:
        metric = p.wake_loss_pct if wake_vals else p.net_aep_gwh
        if metric is None:
            color: Any = palette["meta"]
        else:
            frac = _HALF if c_span == _ZERO else (metric - c_min) / c_span
            color = _interpolate_rgb(palette["rule_section"], palette["ink"], frac)

        if p.net_aep_gwh is None or not aep_vals:
            size = _DEFAULTS.marker_sizes["pad"]
        else:
            a_frac = _HALF if a_span == _ZERO else (p.net_aep_gwh - a_min) / a_span
            size = s_min + (s_max - s_min) * a_frac

        ax.scatter(
            [p.lon_deg],
            [p.lat_deg],
            s=size,
            color=color,
            edgecolors=palette["ink"],
            linewidths=0.7,  # arch01: marker outline width in points
            zorder=4,  # arch01: matplotlib draw order for turbine markers
        )
        parts = [p.pad_id]
        if p.wake_loss_pct is not None:
            parts.append(f"{p.wake_loss_pct:.1f}% wake")
        if p.net_aep_gwh is not None:
            parts.append(f"{p.net_aep_gwh:.2f} GWh")
        wake_label_items.append(
            _LabelSpec(
                x=p.lon_deg,
                y=p.lat_deg,
                text=" | ".join(parts),
                color=palette["ink"],
                marker_radius_pt=math.sqrt(size / math.pi),
            )
        )

    _place_non_overlapping_annotations(
        ax,
        canvas,
        wake_label_items,
        dpi=spec.dpi,
        fontsize=_DEFAULTS.typography_pt["label"],
        font_list=font_list,
        leader_color=palette["meta"],
    )
    return _render_rgb_png(fig, canvas, image_mod, spec)


def _draw_transmission_corridor_plate(
    spec: GisVisualEmitSpec,
    deps: tuple[Any, Any, Any, Mapping[str, str]],
) -> tuple[bytes, tuple[int, int]]:
    figure_cls, canvas_cls, image_mod, palette = deps
    jetty_lat = spec.jetty_lat_deg
    jetty_lon = spec.jetty_lon_deg
    has_jetty = jetty_lat is not None and jetty_lon is not None
    lons = [p.lon_deg for p in spec.pads] + [w.lon_deg for w in spec.corridor_waypoints]
    lats = [p.lat_deg for p in spec.pads] + [w.lat_deg for w in spec.corridor_waypoints]
    if jetty_lat is not None and jetty_lon is not None:
        lons.append(jetty_lon)
        lats.append(jetty_lat)
    mean_lat = sum(lats) / len(lats)
    bounds = _compute_bounds(lons, lats)
    wp_count = len(spec.corridor_waypoints)
    context_note = (
        "(turbine pads and jetty shown for spatial context)"
        if has_jetty
        else "(turbine pads shown for spatial context)"
    )
    subtitle = (
        f"Ordered corridor polyline across {wp_count} declared waypoints {context_note}"
    )
    fig, canvas, ax = _prepare_figure(
        spec,
        figure_cls=figure_cls,
        canvas_cls=canvas_cls,
        palette=palette,
        title=_plate_specs_for(spec)[2][2],
        subtitle=subtitle,
        mean_lat_deg=mean_lat,
        bounds=bounds,
    )
    font_list = list(_DEFAULTS.font_family_priority)

    ax.scatter(
        [p.lon_deg for p in spec.pads],
        [p.lat_deg for p in spec.pads],
        s=_DEFAULTS.marker_sizes["pad_context"],
        color=palette["rule_section"],
        alpha=_DEFAULTS.alpha["context_pad"],
        edgecolors=palette["rule_footer"],
        linewidths=0.5,  # arch01: marker outline width in points
        label="Turbine pads (context)",
        zorder=2,  # arch01: matplotlib draw order for background context
    )
    if jetty_lat is not None and jetty_lon is not None:
        ax.scatter(
            [jetty_lon],
            [jetty_lat],
            s=_DEFAULTS.marker_sizes["jetty"],
            marker="D",
            color=palette["warn_rule"],
            edgecolors=palette["paper"],
            linewidths=0.8,  # arch01: marker outline width in points
            label="Jetty",
            zorder=3,  # arch01: matplotlib draw order for jetty reference
        )

    if wp_count >= 2:  # arch01: minimum vertices required to draw a polyline
        wp_lons = [w.lon_deg for w in spec.corridor_waypoints]
        wp_lats = [w.lat_deg for w in spec.corridor_waypoints]
        ax.plot(
            wp_lons,
            wp_lats,
            color=palette["ink"],
            linewidth=_DEFAULTS.line_widths["corridor"],
            label="Transmission corridor",
            zorder=4,  # arch01: matplotlib draw order for primary series
        )
    wp_label_items: list[_LabelSpec] = []
    if wp_count >= 1:
        wp_radius_pt = math.sqrt(_DEFAULTS.marker_sizes["waypoint"] / math.pi)
        ax.scatter(
            [w.lon_deg for w in spec.corridor_waypoints],
            [w.lat_deg for w in spec.corridor_waypoints],
            s=_DEFAULTS.marker_sizes["waypoint"],
            marker="s",
            color=palette["rule_title"],
            edgecolors=palette["paper"],
            linewidths=0.8,  # arch01: marker outline width in points
            zorder=5,  # arch01: matplotlib draw order for waypoint markers
        )
        for wp in spec.corridor_waypoints:
            wp_label_items.append(
                _LabelSpec(
                    x=wp.lon_deg,
                    y=wp.lat_deg,
                    text=wp.name,
                    color=palette["ink"],
                    marker_radius_pt=wp_radius_pt,
                )
            )
    else:
        ax.text(
            _HALF,
            _HALF,
            "No transmission corridor waypoints supplied",
            transform=ax.transAxes,
            ha="center",
            va="center",
            fontsize=_DEFAULTS.typography_pt["annotation"],
            color=palette["warn_text"],
            fontfamily=font_list,
            bbox={
                "boxstyle": "round,pad=0.4",
                "facecolor": palette["warn_bg"],
                "edgecolor": palette["warn_bar"],
                "linewidth": _DEFAULTS.line_widths["spine"],
            },
        )

    ax.legend(
        loc="upper left",
        frameon=True,
        facecolor=palette["paper"],
        edgecolor=palette["rule_section"],
        fontsize=_DEFAULTS.typography_pt["legend"],
    )
    _place_non_overlapping_annotations(
        ax,
        canvas,
        wp_label_items,
        dpi=spec.dpi,
        fontsize=_DEFAULTS.typography_pt["label"],
        font_list=font_list,
        leader_color=palette["meta"],
    )
    return _render_rgb_png(fig, canvas, image_mod, spec)


def _draw_safety_buffer_plate(
    spec: GisVisualEmitSpec,
    deps: tuple[Any, Any, Any, Mapping[str, str]],
) -> tuple[bytes, tuple[int, int]]:
    figure_cls, canvas_cls, image_mod, palette = deps
    lons = [p.lon_deg for p in spec.pads]
    lats = [p.lat_deg for p in spec.pads]
    mean_lat = sum(lats) / len(lats)
    pad_dlon, pad_dlat = _degree_offsets_for_metres(spec.safety_radius_m, mean_lat)
    bounds = _compute_bounds(
        lons, lats, extra_dlon_deg=pad_dlon, extra_dlat_deg=pad_dlat
    )
    subtitle = (
        f"Geodesic-scaled safety buffer radius: {spec.safety_radius_m:.1f} m "
        f"around {len(spec.pads)} turbine pads"
    )
    fig, canvas, ax = _prepare_figure(
        spec,
        figure_cls=figure_cls,
        canvas_cls=canvas_cls,
        palette=palette,
        title=_plate_specs_for(spec)[3][2],
        subtitle=subtitle,
        mean_lat_deg=mean_lat,
        bounds=bounds,
    )
    font_list = list(_DEFAULTS.font_family_priority)
    segments = _DEFAULTS.circle_segments
    angles = [
        2.0 * math.pi * i / segments for i in range(segments + 1)
    ]  # arch01: full circle radians

    for idx, p in enumerate(spec.pads):
        dlon_deg, dlat_deg = _degree_offsets_for_metres(spec.safety_radius_m, p.lat_deg)
        ring_lons = [p.lon_deg + dlon_deg * math.cos(a) for a in angles]
        ring_lats = [p.lat_deg + dlat_deg * math.sin(a) for a in angles]
        ax.fill(
            ring_lons,
            ring_lats,
            facecolor=palette["warn_bg"],
            alpha=_DEFAULTS.alpha["safety_fill"],
            edgecolor=palette["warn_bar"],
            linewidth=_DEFAULTS.line_widths["safety_edge"],
            label=f"Safety ring ({spec.safety_radius_m:.0f} m)" if idx == 0 else None,
            zorder=3,  # arch01: matplotlib draw order for buffer rings
        )

    ax.scatter(
        lons,
        lats,
        s=_DEFAULTS.marker_sizes["pad_context"],
        color=palette["ink"],
        edgecolors=palette["paper"],
        linewidths=0.6,  # arch01: marker outline width in points
        label="Turbine pad centre",
        zorder=4,  # arch01: matplotlib draw order for pad centres
    )

    ax.legend(
        loc="upper left",
        frameon=True,
        facecolor=palette["paper"],
        edgecolor=palette["rule_section"],
        fontsize=_DEFAULTS.typography_pt["legend"],
    )
    pad_ctx_radius_pt = math.sqrt(_DEFAULTS.marker_sizes["pad_context"] / math.pi)
    _place_non_overlapping_annotations(
        ax,
        canvas,
        [
            _LabelSpec(
                x=p.lon_deg,
                y=p.lat_deg,
                text=p.pad_id,
                color=palette["ink"],
                marker_radius_pt=pad_ctx_radius_pt,
            )
            for p in spec.pads
        ],
        dpi=spec.dpi,
        fontsize=_DEFAULTS.typography_pt["label"],
        font_list=font_list,
        leader_color=palette["meta"],
    )
    return _render_rgb_png(fig, canvas, image_mod, spec)


def _validate_output_dir(output_dir: Path) -> Path:
    if output_dir.is_symlink():
        raise ValueError(f"Refusing symlinked output_dir: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    if output_dir.is_symlink() or not output_dir.is_dir():
        raise ValueError(f"output_dir must be a regular directory: {output_dir}")
    return output_dir.resolve(strict=True)


def emit_gis_visual_plates(
    spec: GisVisualEmitSpec,
    output_dir: Path,
    *,
    source_id: str = "analytics.gis.visual_emitter",
    source_version: str = "1.0",
) -> GisVisualBundleReceipt:
    """Emit four DBPL-02 geospatial PNG plates, a VIS-01 catalogue, and MANIFEST.sha256.

    All generated assets are recorded with fail-closed unreviewed governance flags
    (``admission="candidate"``, ``visual_review="unreviewed"``, ``rights="unknown"``,
    ``confidentiality="private"``, ``sensitivity="unknown"``) so automated emission
    never grants visual or lender reliance authority.

    Args:
        spec: Validated config-first geospatial visual specification.
        output_dir: Destination directory for PNGs, catalogue JSON, and manifest.
            Symlinked directories are refused.
        source_id: VIS-01 identifier naming the producing module or pipeline.
        source_version: Non-empty version string recorded on every catalogue asset.

    Returns:
        :class:`GisVisualBundleReceipt` binding paths, SHA-256 digests, pixel
        dimensions, active ``HOLD_UNION``, and ``release_authorized=False``.

    Raises:
        ValueError: Invalid identifier/version, symlinked output path, or pixel
            dimension mismatch.
        ImportError: Optional plotting or DBPL style dependencies are unavailable.
    """
    if not isinstance(spec, GisVisualEmitSpec):
        raise TypeError(f"spec must be a GisVisualEmitSpec; got {type(spec).__name__}")
    if not _IDENTIFIER_RE.fullmatch(source_id):
        raise ValueError(f"Invalid VIS-01 source_id: {source_id!r}")
    clean_version = _validate_non_empty_text(source_version, "source_version")
    plate_specs = _plate_specs_for(spec)
    catalogue_filename = _DEFAULTS.catalogue_filename
    manifest_filename = _DEFAULTS.manifest_filename
    all_filenames = tuple(filename for _, filename, _, _ in plate_specs) + (
        catalogue_filename,
        manifest_filename,
    )
    resolved_out = _preflight_output_dir(output_dir, all_filenames)

    deps = _load_plotting_deps()
    try:
        from app.reports.visual_augmentation import Catalogue
    except ImportError as exc:
        raise ImportError(
            "analytics.gis.visual_emitter requires app.reports.visual_augmentation.Catalogue"
        ) from exc
    try:
        from app.reports.visual_provenance_verify import verify_gis_visual_bundle
    except ImportError as exc:
        raise ImportError(
            "analytics.gis.visual_emitter requires "
            "app.reports.visual_provenance_verify.verify_gis_visual_bundle"
        ) from exc

    resolved_out = _validate_output_dir(Path(output_dir))
    for fname in all_filenames:
        candidate = resolved_out / fname
        if candidate.is_symlink():
            raise ValueError(
                f"Refusing to overwrite symlinked output file: {candidate}"
            )
        if candidate.is_dir():
            raise ValueError(
                f"Refusing to overwrite directory output path: {candidate}"
            )

    drawers = {
        "pad_layout": _draw_pad_layout_plate,
        "pad_layout_and_jetty": _draw_pad_layout_plate,
        "pywake_deficit_map": _draw_wake_deficit_plate,
        "transmission_corridor_map": _draw_transmission_corridor_plate,
        "safety_and_buffer_map": _draw_safety_buffer_plate,
    }

    plate_paths: dict[str, str] = {}
    plate_sha256: dict[str, str] = {}
    plate_dimensions_px: dict[str, tuple[int, int]] = {}
    manifest_entries: dict[str, str] = {}
    assets_payload: list[dict[str, Any]] = []
    pending_writes: list[tuple[str, bytes]] = []
    applicability = "current" if spec.config_sha256 is not None else "illustrative"

    for plate_key, filename, title, alt_text in plate_specs:
        png_bytes, dims = drawers[plate_key](spec, deps)
        digest = _sha256_hex(png_bytes)
        pending_writes.append((filename, png_bytes))
        plate_paths[plate_key] = str(resolved_out / filename)
        plate_sha256[plate_key] = digest
        plate_dimensions_px[plate_key] = dims
        manifest_entries[filename] = digest
        assets_payload.append(
            {
                "visual_id": f"gis.{plate_key}",
                "kind": "evidence_map",
                "title": title,
                "alt_text": alt_text,
                "source_id": source_id,
                "source_version": clean_version,
                "locator": f"scenario={spec.scenario_name};plate={filename}",
                "original": {"path": filename, "sha256": digest},
                "asset": {"path": filename, "sha256": digest},
                "reviewed_asset_sha256": None,
                "admission": "candidate",
                "visual_review": "unreviewed",
                "rights": "unknown",
                "confidentiality": "private",
                "sensitivity": "unknown",
                "applicability": applicability,
                "config_sha256": spec.config_sha256,
                "tags": ("gis", "dbpl-02", plate_key),
                "priority": _DEFAULTS.default_priority,
            }
        )

    catalogue_obj = Catalogue.model_validate(
        {
            "schema_version": _DEFAULTS.catalogue_schema_version,
            "assets": tuple(assets_payload),
        }
    )
    catalogue_bytes = (
        json.dumps(
            catalogue_obj.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")
    catalogue_sha256 = _sha256_hex(catalogue_bytes)
    manifest_entries[catalogue_filename] = catalogue_sha256
    pending_writes.append((catalogue_filename, catalogue_bytes))

    manifest_lines = [
        f"{manifest_entries[name]}  {name}" for name in sorted(manifest_entries)
    ]
    manifest_bytes = ("\n".join(manifest_lines) + "\n").encode("utf-8")
    manifest_sha256 = _sha256_hex(manifest_bytes)
    pending_writes.append((manifest_filename, manifest_bytes))

    written_paths: dict[str, str] = {}
    for fname, payload in pending_writes:
        written_paths[fname] = str(
            _atomic_write_regular_file(resolved_out, fname, payload)
        )

    verify_gis_visual_bundle(
        Path(written_paths[manifest_filename]),
        manifest_filename=manifest_filename,
        catalogue_filename=catalogue_filename,
    )

    return GisVisualBundleReceipt(
        catalogue_path=written_paths[catalogue_filename],
        catalogue_sha256=catalogue_sha256,
        manifest_path=written_paths[manifest_filename],
        manifest_sha256=manifest_sha256,
        plate_paths={
            key: written_paths[filename] for key, filename, _, _ in plate_specs
        },
        plate_sha256=plate_sha256,
        plate_dimensions_px=plate_dimensions_px,
    )


DEFAULT_GIS_VISUAL_DIR_NAME = "gis_visual_plates"
DEFAULT_GIS_VISUAL_FILENAMES: tuple[str, ...] = tuple(
    dict.fromkeys(
        tuple(filename for _, filename, _, _ in _PLATE_SPECS_INLAND)
        + tuple(filename for _, filename, _, _ in _PLATE_SPECS_WITH_JETTY)
        + (_DEFAULTS.catalogue_filename, _DEFAULTS.manifest_filename)
    )
)
_CONTROL_KEYS = frozenset({"enabled", "path"})
_SPEC_KEYS = frozenset(GisVisualEmitSpec.model_fields)


def _preflight_output_dir(output_dir: Path | str, all_filenames: Sequence[str]) -> Path:
    """Validate output directory and existing targets read-only before mkdir/imports."""
    raw = os.fspath(output_dir)
    if isinstance(raw, bytes) or not str(raw).strip():
        raise ValueError(f"output_dir must be a non-empty path; got {output_dir!r}")
    target = Path(raw)
    _assert_no_symlink_ancestors(target)
    if target.exists() and not target.is_dir():
        raise ValueError(f"output_dir must be a regular directory: {target}")
    resolved_candidate = target.resolve(strict=False)
    if target.exists():
        for fname in all_filenames:
            candidate = resolved_candidate / fname
            if candidate.is_symlink():
                raise ValueError(
                    f"Refusing to overwrite symlinked output file: {candidate}"
                )
            if candidate.is_dir():
                raise ValueError(
                    f"Refusing to overwrite directory output path: {candidate}"
                )
    return resolved_candidate


def _is_allowed_host_mount_symlink(ancestor: Path) -> bool:
    """Allow macOS /private firmlinks and direct /Users/<user>/<mount> -> /Volumes/... symlinks."""
    try:
        resolved = ancestor.resolve()
    except (OSError, RuntimeError):
        return False
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    return (
        ancestor.parent.parent == Path("/Users")
        and ancestor.is_dir()
        and resolved.parts[:2] == ("/", "Volumes")
        and resolved != Path("/Volumes")
    )


def _assert_no_symlink_ancestors(output_dir: Path) -> None:
    """Reject symlinked target or ancestor paths without creating directories."""
    target = Path(output_dir)
    if target.is_symlink():
        raise ValueError(f"Refusing symlinked output_dir: {target}")
    for ancestor in target.parents:
        if ancestor.is_symlink() and not _is_allowed_host_mount_symlink(ancestor):
            raise ValueError(f"output_dir ancestor must not be a symlink: {ancestor}")


def _extract_gis_block(raw: Any, source_name: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"{source_name}.gis_visual_emitter must be a mapping; got {type(raw).__name__}"
        )
    out: dict[str, Any] = {}
    for key, val in raw.items():
        if type(key) is not str:
            raise ValueError(
                f"{source_name}.gis_visual_emitter keys must be strings; got {key!r}"
            )
        out[key] = val
    if source_name == "scenario" and "path" in out:
        raise ValueError(
            "gis_visual_emitter.path must be set in run config, not in scenario YAML"
        )
    if "enabled" in out and out["enabled"] is not None:
        if type(out["enabled"]) is not bool:
            raise ValueError(
                f"gis_visual_emitter.enabled must be a boolean; got {out['enabled']!r}"
            )
    return out


def build_gis_visual_spec_from_configs(
    scenario_cfg: Mapping[str, Any],
    *,
    run_config: Mapping[str, Any] | None = None,
    config_sha256: str | None = None,
) -> GisVisualEmitSpec:
    """Build a strictly validated :class:`GisVisualEmitSpec` from scenario and run configs.

    Merges ``scenario_cfg["gis_visual_emitter"]`` (base) with ``run_config`` (overlay),
    injecting ``scenario_name`` from ``project.name`` or ``scenario_name`` when omitted
    from the emitter block. Never embeds site defaults or swallows validation errors.
    """
    if not isinstance(scenario_cfg, Mapping):
        raise TypeError(
            f"scenario_cfg must be a mapping; got {type(scenario_cfg).__name__}"
        )
    if run_config is not None and not isinstance(run_config, Mapping):
        raise TypeError(
            f"run_config must be a mapping or None; got {type(run_config).__name__}"
        )
    base = _extract_gis_block(scenario_cfg.get("gis_visual_emitter"), "scenario")
    overlay = (
        _extract_gis_block(run_config, "run_config") if run_config is not None else {}
    )
    merged = {**base, **overlay}
    unknown = sorted(set(merged) - _CONTROL_KEYS - _SPEC_KEYS)
    if unknown:
        raise ValueError(f"Unknown gis_visual_emitter field(s): {', '.join(unknown)}")

    spec_kwargs: dict[str, Any] = {
        k: v for k, v in merged.items() if k not in _CONTROL_KEYS
    }
    if "scenario_name" not in spec_kwargs or spec_kwargs["scenario_name"] is None:
        project_block = scenario_cfg.get("project")
        project_name = (
            project_block.get("name") if isinstance(project_block, Mapping) else None
        )
        fallback_name = (
            project_name
            if isinstance(project_name, str) and project_name.strip()
            else scenario_cfg.get("scenario_name")
        )
        if isinstance(fallback_name, str) and fallback_name.strip():
            spec_kwargs["scenario_name"] = fallback_name.strip()
        else:
            raise ValueError(
                "gis_visual_emitter requires scenario_name (or project.name / scenario_name)"
            )

    raw_pads = spec_kwargs.get("pads")
    if isinstance(raw_pads, (str, bytes, bytearray, Mapping)) or not isinstance(
        raw_pads, Sequence
    ):
        raise ValueError("gis_visual_emitter.pads must be a sequence of pad mappings")
    parsed_pads: list[GisPadPoint] = []
    for idx, entry in enumerate(raw_pads):
        if isinstance(entry, GisPadPoint):
            parsed_pads.append(entry)
        elif isinstance(entry, Mapping):
            parsed_pads.append(GisPadPoint.model_validate(dict(entry)))
        else:
            raise ValueError(
                f"gis_visual_emitter.pads[{idx}] must be a mapping; got {type(entry).__name__}"
            )
    spec_kwargs["pads"] = tuple(parsed_pads)

    if "corridor_waypoints" in spec_kwargs:
        raw_wps = spec_kwargs["corridor_waypoints"]
        if raw_wps is None:
            spec_kwargs["corridor_waypoints"] = ()
        elif isinstance(raw_wps, (str, bytes, bytearray, Mapping)) or not isinstance(
            raw_wps, Sequence
        ):
            raise ValueError(
                "gis_visual_emitter.corridor_waypoints must be a sequence of waypoint mappings"
            )
        else:
            parsed_wps: list[GisCorridorWaypoint] = []
            for idx, entry in enumerate(raw_wps):
                if isinstance(entry, GisCorridorWaypoint):
                    parsed_wps.append(entry)
                elif isinstance(entry, Mapping):
                    parsed_wps.append(GisCorridorWaypoint.model_validate(dict(entry)))
                else:
                    raise ValueError(
                        f"gis_visual_emitter.corridor_waypoints[{idx}] must be a mapping; "
                        f"got {type(entry).__name__}"
                    )
            spec_kwargs["corridor_waypoints"] = tuple(parsed_wps)

    if config_sha256 is not None:
        spec_kwargs["config_sha256"] = config_sha256

    return GisVisualEmitSpec.model_validate(spec_kwargs)


def emit_gis_visual_plates_from_pipeline(
    pipeline_result: Mapping[str, Any],
    scenario_cfg: Mapping[str, Any],
    output_dir: Path,
    *,
    emitter_config: Mapping[str, Any] | None = None,
    config_sha256: str | None = None,
) -> tuple[GisVisualBundleReceipt | None, dict[str, Any]]:
    """Emit DBPL-02 GIS visual plates from pipeline outputs and scenario config.

    Validates the :class:`GisVisualEmitSpec` and rejects symlinked output paths before
    attempting optional plotting imports, so malformed specs always fail loudly while
    missing optional plotting dependencies return an honest ``unavailable`` receipt.
    """
    if not isinstance(pipeline_result, Mapping):
        raise TypeError(
            f"pipeline_result must be a mapping; got {type(pipeline_result).__name__}"
        )
    if not isinstance(scenario_cfg, Mapping):
        raise TypeError(
            f"scenario_cfg must be a mapping; got {type(scenario_cfg).__name__}"
        )
    manifest_sha: str | None = None
    manifest = pipeline_result.get("run_manifest")
    if isinstance(manifest, Mapping) and "config_sha256" in manifest:
        candidate = manifest["config_sha256"]
        if candidate is not None:
            if type(candidate) is not str or not _SHA256_HEX_RE.fullmatch(candidate):
                raise ValueError(
                    "run_manifest.config_sha256 must be a 64-character lowercase hex "
                    f"digest; got {candidate!r}"
                )
            manifest_sha = candidate

    resolved_sha = config_sha256 if config_sha256 is not None else manifest_sha
    if (
        config_sha256 is not None
        and manifest_sha is not None
        and config_sha256 != manifest_sha
    ):
        raise ValueError("config_sha256 disagrees with run_manifest.config_sha256")

    pre_spec = build_gis_visual_spec_from_configs(
        scenario_cfg, run_config=emitter_config, config_sha256=None
    )
    if (
        pre_spec.config_sha256 is not None
        and resolved_sha is not None
        and pre_spec.config_sha256 != resolved_sha
    ):
        raise ValueError(
            "gis_visual_emitter.config_sha256 disagrees with run_manifest.config_sha256"
        )
    spec = (
        build_gis_visual_spec_from_configs(
            scenario_cfg, run_config=emitter_config, config_sha256=resolved_sha
        )
        if resolved_sha is not None
        else pre_spec
    )
    target = Path(output_dir)
    _assert_no_symlink_ancestors(target)

    try:
        receipt = emit_gis_visual_plates(spec, target)
    except ImportError as exc:
        return None, {
            "status": "unavailable",
            "reason": f"{type(exc).__name__}: {exc}",
            "admission": "candidate",
            "visual_review": "unreviewed",
            "hold_union": list(HOLD_UNION),
            "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            "release_authorized": False,
        }

    return receipt, {
        "status": "ok",
        "catalogue_path": receipt.catalogue_path,
        "catalogue_sha256": receipt.catalogue_sha256,
        "manifest_path": receipt.manifest_path,
        "manifest_sha256": receipt.manifest_sha256,
        "plate_paths": dict(receipt.plate_paths),
        "plate_sha256": dict(receipt.plate_sha256),
        "plate_dimensions_px": {
            k: list(v) for k, v in receipt.plate_dimensions_px.items()
        },
        "admission": "candidate",
        "visual_review": "unreviewed",
        "hold_union": list(receipt.hold_union),
        "non_reliance_notice": receipt.non_reliance_notice,
        "release_authorized": False,
    }


__all__ = [
    "DEFAULT_GIS_VISUAL_DIR_NAME",
    "DEFAULT_GIS_VISUAL_FILENAMES",
    "GisCorridorWaypoint",
    "GisPadPoint",
    "GisVisualBundleReceipt",
    "GisVisualEmitSpec",
    "build_gis_visual_spec_from_configs",
    "emit_gis_visual_plates",
    "emit_gis_visual_plates_from_pipeline",
]
