"""Clean-room GeoJSON & IEC 61400 site setback and directional wake-spacing screening.

Implements slice ``GEO-SYN-1`` using pure-Python local-tangent-plane East-North-Up
(ENU) equirectangular projection with Haversine great-circle cross-checking, exact
Shoelace polygon areas, ray-casting containment, exact point-to-segment clearances,
and directional prevailing-wind elliptical wake-spacing verification.

Directional wake-spacing convention:
    Prevailing wind direction ``prevailing_wind_from_deg`` uses the standard
    meteorological convention (degrees clockwise from true North indicating the
    azimuth *from* which the wind blows: ``0`` = North wind blowing South,
    ``90`` = East wind blowing West, ``180`` = South wind blowing North,
    ``270`` = West wind blowing East). For any unordered turbine pair ``(i, j)``
    with ENU displacement ``(dE, dN)`` and conservative reference rotor diameter
    ``D_pair = max(D_i, D_j)``, the orthogonal downwind and crosswind separations are:

    * ``u_down = (-sin(theta), -cos(theta))``
    * ``dx_down = abs(dE * u_down_e + dN * u_down_n)``
    * ``dx_cross = abs(-dE * u_down_n + dN * u_down_e)``

    Semi-axes ``a = min_downwind_spacing_rotor_d * D_pair`` and
    ``b = min_crosswind_spacing_rotor_d * D_pair`` define the normalized IEC wake
    ellipse index ``sqrt((dx_down / a)^2 + (dx_cross / b)^2)``, which must be
    ``>= 1.0`` for screening clearance.

Non-reliance & data hygiene:
    Carries zero confidential or site-specific project coordinates and enforces
    ``bankable=False``, ``release_authorized=False``, and active ``HOLD_UNION``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GEO_FIXTURE_PATH = REPO_ROOT / "conf" / "geo_synthetic_fixture.yaml"

GEO_FIXTURE_SCHEMA_ID = "dutchbay.geo_site_screening_fixture.v1"
GEO_REPORT_SCHEMA_ID = "dutchbay.geo_site_screening_report.v1"

_PROHIBITED_TOKENS: tuple[str, ...] = ("solargis", "grdc")
_LON_MIN_DEG = -180.0  # arch01: WGS-84 west antimeridian bound in degrees
_LON_MAX_DEG = 180.0  # arch01: WGS-84 east antimeridian bound in degrees
_LAT_POLE_DEG = 90.0  # arch01: WGS-84 geographic pole bound in degrees
_COMPASS_CIRCLE_DEG = 360.0  # arch01: full meteorological compass circle in degrees
_MAX_SPAN_CAP_DEG = (
    10.0  # arch01: hard upper bound on local tangent-plane span in degrees
)
_M2_PER_KM2 = 1_000_000.0  # arch01: exact square meters per square kilometer
_MIN_RING_POSITIONS = 4  # arch01: GeoJSON closed linear ring minimum coordinate count
_COORD_PAIR_LEN = 2  # arch01: 2D WGS-84 [lon_deg, lat_deg] coordinate pair arity
_MAX_TURBINE_CAP = 2000  # arch01: hard O(N^2) pairwise wake-screening DoS cap
_MAX_VERTEX_CAP = 50000  # arch01: hard GeoJSON polygon vertex count DoS cap
_MAX_FIXTURE_BYTES = 10_000_000  # arch01: 10 MB YAML fixture file-size DoS cap
_REF_EARTH_RADIUS_M = (
    6371008.8  # arch01: IUGG mean Earth radius for GeoJSON topology check
)
_DEGENERATE_AREA_TOL_M2 = 1e-6  # arch01: degenerate zero-area polygon numerical floor
_POINT_ON_EDGE_TOL_M = 1e-9  # arch01: point-on-segment geometric coincidence tolerance
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

DataClassification = Literal[
    "LABELLED_SYNTHETIC_FIXTURE",
    "USER_SUPPLIED_SCREENING_GEOMETRY",
]
RelianceTier = Literal["SCREENING_ONLY"]
ViolationCode = Literal[
    "OUTSIDE_SITE_BOUNDARY",
    "BOUNDARY_SETBACK_BREACH",
    "INSIDE_EXCLUSION_ZONE",
    "EXCLUSION_BUFFER_BREACH",
    "WAKE_SPACING_ELLIPSE_BREACH",
    "TERRAIN_SLOPE_EXCEEDED",
]

Point2D = tuple[float, float]
Ring2D = tuple[Point2D, ...]
PolygonRings2D = tuple[Ring2D, ...]


def _require_finite_float(value: Any, field_name: str) -> float:
    """Validate that ``value`` is a finite real number and not a boolean."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{field_name} must be a finite float, not {type(value).__name__}"
        )
    as_float = float(value)
    if not math.isfinite(as_float):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return as_float


def _require_strict_int(value: Any, field_name: str) -> int:
    """Validate that ``value`` is an integer and not a boolean or float."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, not {type(value).__name__}")
    return int(value)


def _check_clean_text(value: str, field_name: str) -> str:
    """Ensure text is non-empty and free of prohibited upstream vendor tokens."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty string")
    lowered = cleaned.casefold()
    for token in _PROHIBITED_TOKENS:
        if token in lowered:
            raise ValueError(
                f"{field_name} references prohibited source token {token!r}"
            )
    return cleaned


def _enforce_non_reliance_contract(
    *,
    hold_union: Sequence[str],
    non_reliance_notice: str,
    bankable: bool,
    release_authorized: bool,
    surface: str,
) -> None:
    """Fail closed if any governance hold or non-reliance flag is weakened."""
    if tuple(hold_union) != HOLD_UNION:
        raise ValueError(f"{surface}: hold_union must match {HOLD_UNION!r}")
    check_no_hold_withdrawal(non_reliance_notice, surface)
    if non_reliance_notice != F5_NON_RELIANCE_NOTICE:
        raise ValueError(
            f"{surface}: non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
        )
    if bankable:
        raise ValueError(f"{surface}: bankable=True is forbidden for site screening")
    if release_authorized:
        raise ValueError(
            f"{surface}: release_authorized=True is forbidden for site screening"
        )


def _normalize_geojson_coordinates(
    raw_type: str, raw_coords: Any
) -> tuple[PolygonRings2D, ...]:
    """Validate and normalize GeoJSON Polygon/MultiPolygon rings into immutable tuples."""
    if not isinstance(raw_coords, (list, tuple)) or len(raw_coords) == 0:
        raise ValueError("GeoJSON coordinates must be a non-empty sequence")

    poly_sources: Sequence[Any]
    if raw_type == "Polygon":
        poly_sources = (raw_coords,)
    elif raw_type == "MultiPolygon":
        poly_sources = raw_coords
    else:
        raise ValueError(f"Unsupported GeoJSON geometry type {raw_type!r}")

    normalized_polys: list[PolygonRings2D] = []
    for p_idx, raw_poly in enumerate(poly_sources):
        if not isinstance(raw_poly, (list, tuple)) or len(raw_poly) == 0:
            raise ValueError(f"Polygon[{p_idx}] must contain at least an exterior ring")
        rings: list[Ring2D] = []
        for r_idx, raw_ring in enumerate(raw_poly):
            if not isinstance(raw_ring, (list, tuple)):
                raise ValueError(f"Polygon[{p_idx}] ring[{r_idx}] must be a sequence")
            if len(raw_ring) < _MIN_RING_POSITIONS:
                raise ValueError(
                    f"Polygon[{p_idx}] ring[{r_idx}] must have at least "
                    f"{_MIN_RING_POSITIONS} positions (closed linear ring)"
                )
            pts: list[Point2D] = []
            for v_idx, pos in enumerate(raw_ring):
                if not isinstance(pos, (list, tuple)) or len(pos) != _COORD_PAIR_LEN:
                    raise ValueError(
                        f"Polygon[{p_idx}] ring[{r_idx}] vertex[{v_idx}] must be a "
                        "[lon_deg, lat_deg] pair"
                    )
                lon = _require_finite_float(
                    pos[0], f"Polygon[{p_idx}].ring[{r_idx}][{v_idx}].lon_deg"
                )
                lat = _require_finite_float(
                    pos[1], f"Polygon[{p_idx}].ring[{r_idx}][{v_idx}].lat_deg"
                )
                if lon < _LON_MIN_DEG or lon > _LON_MAX_DEG:
                    raise ValueError(
                        f"Longitude {lon} outside [{_LON_MIN_DEG}, {_LON_MAX_DEG}]"
                    )
                if abs(lat) > _LAT_POLE_DEG:
                    raise ValueError(
                        f"Latitude {lat} outside [-{_LAT_POLE_DEG}, {_LAT_POLE_DEG}]"
                    )
                pts.append((lon, lat))
            if pts[0] != pts[-1]:
                raise ValueError(
                    f"Polygon[{p_idx}] ring[{r_idx}] is not closed "
                    f"(first={pts[0]!r}, last={pts[-1]!r})"
                )
            rings.append(tuple(pts))
        normalized_polys.append(tuple(rings))
    return tuple(normalized_polys)


class GeoScreeningRules(BaseModel):
    """Config-driven IEC 61400 geometric setback, spacing, and projection bounds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_crosswind_spacing_rotor_d: float
    min_downwind_spacing_rotor_d: float
    boundary_setback_rotor_d: float
    exclusion_buffer_m: float
    max_terrain_slope_deg: float
    max_polygon_vertices: int
    max_turbines: int
    max_abs_latitude_deg: float
    max_projection_span_deg: float
    earth_radius_m: float

    @field_validator(
        "min_crosswind_spacing_rotor_d",
        "min_downwind_spacing_rotor_d",
        "boundary_setback_rotor_d",
        "exclusion_buffer_m",
        "max_terrain_slope_deg",
        "max_abs_latitude_deg",
        "max_projection_span_deg",
        "earth_radius_m",
        mode="before",
    )
    @classmethod
    def _validate_float_fields(cls, value: Any, info: Any) -> float:
        return _require_finite_float(value, str(info.field_name))

    @field_validator("max_polygon_vertices", "max_turbines", mode="before")
    @classmethod
    def _validate_int_fields(cls, value: Any, info: Any) -> int:
        return _require_strict_int(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_rule_ranges(self) -> GeoScreeningRules:
        if self.min_crosswind_spacing_rotor_d <= 0.0:
            raise ValueError("min_crosswind_spacing_rotor_d must be > 0")
        if self.min_downwind_spacing_rotor_d < self.min_crosswind_spacing_rotor_d:
            raise ValueError(
                "min_downwind_spacing_rotor_d must be >= min_crosswind_spacing_rotor_d"
            )
        if self.boundary_setback_rotor_d < 0.0:
            raise ValueError("boundary_setback_rotor_d must be >= 0")
        if self.exclusion_buffer_m < 0.0:
            raise ValueError("exclusion_buffer_m must be >= 0")
        if (
            self.max_terrain_slope_deg <= 0.0
            or self.max_terrain_slope_deg >= _LAT_POLE_DEG
        ):
            raise ValueError("max_terrain_slope_deg must lie strictly within (0, 90)")
        if (
            self.max_polygon_vertices < _MIN_RING_POSITIONS
            or self.max_polygon_vertices > _MAX_VERTEX_CAP
        ):
            raise ValueError(
                f"max_polygon_vertices must lie within "
                f"[{_MIN_RING_POSITIONS}, {_MAX_VERTEX_CAP}]"
            )
        if self.max_turbines < 1 or self.max_turbines > _MAX_TURBINE_CAP:
            raise ValueError(f"max_turbines must lie within [1, {_MAX_TURBINE_CAP}]")
        if (
            self.max_abs_latitude_deg <= 0.0
            or self.max_abs_latitude_deg >= _LAT_POLE_DEG
        ):
            raise ValueError("max_abs_latitude_deg must lie strictly within (0, 90)")
        if (
            self.max_projection_span_deg <= 0.0
            or self.max_projection_span_deg > _MAX_SPAN_CAP_DEG
        ):
            raise ValueError(
                f"max_projection_span_deg must lie within (0, {_MAX_SPAN_CAP_DEG}]"
            )
        if self.earth_radius_m <= 0.0:
            raise ValueError("earth_radius_m must be > 0")
        return self


class GeoJsonPolygonGeometry(BaseModel):
    """Strict GeoJSON ``Polygon`` or ``MultiPolygon`` WGS-84 geometry contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["Polygon", "MultiPolygon"]
    coordinates: Any

    @model_validator(mode="after")
    def _validate_structure(self) -> GeoJsonPolygonGeometry:
        polys_lonlat = _normalize_geojson_coordinates(self.type, self.coordinates)
        ext_lons = [lon for poly in polys_lonlat for lon, _ in poly[0]]
        ext_lats = [lat for poly in polys_lonlat for _, lat in poly[0]]
        origin_lon = (min(ext_lons) + max(ext_lons)) / 2.0
        origin_lat = (min(ext_lats) + max(ext_lats)) / 2.0
        _project_and_validate_polygons_to_enu(
            polys_lonlat,
            origin_lon_deg=origin_lon,
            origin_lat_deg=origin_lat,
            earth_radius_m=_REF_EARTH_RADIUS_M,
            label=f"GeoJSON {self.type}",
        )
        return self

    def normalized_polygons(self) -> tuple[PolygonRings2D, ...]:
        """Return validated ``tuple[polygon_rings, ...]`` in ``(lon_deg, lat_deg)``."""
        return _normalize_geojson_coordinates(self.type, self.coordinates)

    def vertex_count(self) -> int:
        """Count total coordinate positions across all rings."""
        return sum(len(ring) for poly in self.normalized_polygons() for ring in poly)


class ExclusionZoneSpec(BaseModel):
    """Exclusion polygon requiring exterior clearance ``>= exclusion_buffer_m``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    zone_id: str
    category: str = "generic_exclusion"
    geometry: GeoJsonPolygonGeometry

    @field_validator("zone_id", "category")
    @classmethod
    def _validate_labels(cls, value: str, info: Any) -> str:
        return _check_clean_text(value, str(info.field_name))


class TurbineCandidate(BaseModel):
    """Candidate wind turbine location, rotor geometry, and optional local terrain slope."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turbine_id: str
    lon_deg: float
    lat_deg: float
    rotor_diameter_m: float
    hub_height_m: Optional[float] = None
    slope_deg: Optional[float] = None

    @field_validator("turbine_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _check_clean_text(value, "turbine_id")

    @field_validator("lon_deg", "lat_deg", "rotor_diameter_m", mode="before")
    @classmethod
    def _validate_required_floats(cls, value: Any, info: Any) -> float:
        return _require_finite_float(value, str(info.field_name))

    @field_validator("hub_height_m", "slope_deg", mode="before")
    @classmethod
    def _validate_optional_floats(cls, value: Any, info: Any) -> Optional[float]:
        if value is None:
            return None
        return _require_finite_float(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_physical_bounds(self) -> TurbineCandidate:
        if self.lon_deg < _LON_MIN_DEG or self.lon_deg > _LON_MAX_DEG:
            raise ValueError(
                f"turbine {self.turbine_id}: lon_deg outside [{_LON_MIN_DEG}, {_LON_MAX_DEG}]"
            )
        if abs(self.lat_deg) > _LAT_POLE_DEG:
            raise ValueError(
                f"turbine {self.turbine_id}: lat_deg outside [-{_LAT_POLE_DEG}, {_LAT_POLE_DEG}]"
            )
        if self.rotor_diameter_m <= 0.0:
            raise ValueError(f"turbine {self.turbine_id}: rotor_diameter_m must be > 0")
        if self.hub_height_m is not None and self.hub_height_m <= 0.0:
            raise ValueError(f"turbine {self.turbine_id}: hub_height_m must be > 0")
        if self.slope_deg is not None and (
            self.slope_deg < 0.0 or self.slope_deg >= _LAT_POLE_DEG
        ):
            raise ValueError(
                f"turbine {self.turbine_id}: slope_deg must lie within [0, 90)"
            )
        return self


class GeoSiteScreeningInput(BaseModel):
    """Complete config-bound geospatial screening fixture or candidate site input."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_id: str = Field(default=GEO_FIXTURE_SCHEMA_ID, alias="schema")
    fixture_id: str
    description: str = ""
    data_classification: DataClassification
    reliance_tier: RelianceTier = "SCREENING_ONLY"
    synthetic_fixture: StrictBool
    bankable: StrictBool = False
    release_authorized: StrictBool = False
    screening_rules: GeoScreeningRules
    prevailing_wind_from_deg: float
    site_boundary: GeoJsonPolygonGeometry
    exclusion_zones: tuple[ExclusionZoneSpec, ...] = ()
    turbines: tuple[TurbineCandidate, ...]

    @field_validator("schema_id")
    @classmethod
    def _validate_schema_id(cls, value: str) -> str:
        cleaned = _check_clean_text(value, "schema")
        if cleaned != GEO_FIXTURE_SCHEMA_ID:
            raise ValueError(
                f"Unsupported schema {cleaned!r}; expected {GEO_FIXTURE_SCHEMA_ID!r}"
            )
        return cleaned

    @field_validator("fixture_id")
    @classmethod
    def _validate_fixture_id(cls, value: str) -> str:
        return _check_clean_text(value, "fixture_id")

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        lowered = value.casefold()
        for token in _PROHIBITED_TOKENS:
            if token in lowered:
                raise ValueError(f"description references prohibited token {token!r}")
        check_no_hold_withdrawal(value, "GeoSiteScreeningInput.description")
        return value

    @field_validator("prevailing_wind_from_deg", mode="before")
    @classmethod
    def _validate_wind_azimuth(cls, value: Any) -> float:
        deg = _require_finite_float(value, "prevailing_wind_from_deg")
        if deg < 0.0 or deg >= _COMPASS_CIRCLE_DEG:
            raise ValueError("prevailing_wind_from_deg must lie within [0.0, 360.0)")
        return deg

    @model_validator(mode="after")
    def _validate_fixture_invariants(self) -> GeoSiteScreeningInput:
        if self.bankable:
            raise ValueError("GeoSiteScreeningInput: bankable=True is forbidden")
        if self.release_authorized:
            raise ValueError(
                "GeoSiteScreeningInput: release_authorized=True is forbidden"
            )
        expected_synthetic = self.data_classification == "LABELLED_SYNTHETIC_FIXTURE"
        if self.synthetic_fixture != expected_synthetic:
            raise ValueError(
                f"synthetic_fixture={self.synthetic_fixture} incompatible with "
                f"data_classification={self.data_classification!r} "
                f"(expected synthetic_fixture={expected_synthetic})"
            )

        rules = self.screening_rules
        if len(self.turbines) == 0:
            raise ValueError("turbines must contain at least 1 candidate turbine")
        if len(self.turbines) > rules.max_turbines:
            raise ValueError(
                f"turbines count {len(self.turbines)} exceeds max_turbines={rules.max_turbines}"
            )

        seen_turbines: set[str] = set()
        for turb in self.turbines:
            if turb.turbine_id in seen_turbines:
                raise ValueError(f"Duplicate turbine_id {turb.turbine_id!r}")
            seen_turbines.add(turb.turbine_id)
            if abs(turb.lat_deg) > rules.max_abs_latitude_deg:
                raise ValueError(
                    f"turbine {turb.turbine_id}: |lat_deg|={abs(turb.lat_deg)} exceeds "
                    f"max_abs_latitude_deg={rules.max_abs_latitude_deg}"
                )

        seen_zones: set[str] = set()
        total_vertices = self.site_boundary.vertex_count()
        for zone in self.exclusion_zones:
            if zone.zone_id in seen_zones:
                raise ValueError(f"Duplicate exclusion zone_id {zone.zone_id!r}")
            seen_zones.add(zone.zone_id)
            total_vertices += zone.geometry.vertex_count()

        if total_vertices > rules.max_polygon_vertices:
            raise ValueError(
                f"Total polygon vertices {total_vertices} exceeds "
                f"max_polygon_vertices={rules.max_polygon_vertices}"
            )

        all_lons: list[float] = [t.lon_deg for t in self.turbines]
        all_lats: list[float] = [t.lat_deg for t in self.turbines]
        for geom in (self.site_boundary, *(z.geometry for z in self.exclusion_zones)):
            for poly in geom.normalized_polygons():
                for ring in poly:
                    for lon, lat in ring:
                        if abs(lat) > rules.max_abs_latitude_deg:
                            raise ValueError(
                                f"Polygon vertex |lat_deg|={abs(lat)} exceeds "
                                f"max_abs_latitude_deg={rules.max_abs_latitude_deg}"
                            )
                        all_lons.append(lon)
                        all_lats.append(lat)

        lon_span = max(all_lons) - min(all_lons)
        lat_span = max(all_lats) - min(all_lats)
        if (
            lon_span > rules.max_projection_span_deg
            or lat_span > rules.max_projection_span_deg
        ):
            raise ValueError(
                f"Bounding span ({lon_span:.4f} deg lon, {lat_span:.4f} deg lat) exceeds "
                f"local tangent-plane limit max_projection_span_deg={rules.max_projection_span_deg}"
            )
        return self


class BuildableAreaIndicator(BaseModel):
    """First-order screening indicator of net buildable area after exclusions and setbacks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gross_site_area_m2: float
    gross_site_area_km2: float
    site_perimeter_m: float
    exclusion_zones_area_m2: float
    exclusion_zones_area_km2: float
    net_unbuffered_area_m2: float
    net_unbuffered_area_km2: float
    estimated_setback_and_buffer_deduction_m2: float
    estimated_buildable_area_m2: float
    estimated_buildable_area_km2: float
    estimated_buildable_fraction: float


class TurbineScreeningCheck(BaseModel):
    """Per-turbine containment, setback, exclusion, wake-ellipse, and slope diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turbine_id: str
    east_m: float
    north_m: float
    rotor_diameter_m: float
    required_boundary_setback_m: float
    inside_site_boundary: StrictBool
    distance_to_boundary_m: float
    boundary_setback_ok: StrictBool
    outside_exclusion_zones: StrictBool
    distance_to_exclusion_m: Optional[float] = None
    exclusion_buffer_ok: StrictBool
    nearest_turbine_id: Optional[str] = None
    min_pairwise_distance_m: Optional[float] = None
    min_pairwise_haversine_m: Optional[float] = None
    min_pairwise_rotor_d: Optional[float] = None
    min_wake_ellipse_index: Optional[float] = None
    wake_spacing_ok: StrictBool
    slope_deg: Optional[float] = None
    terrain_slope_ok: StrictBool
    passed: StrictBool


class GeoScreeningViolation(BaseModel):
    """Structured geometric or terrain violation with exact meter or degree shortfall."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: ViolationCode
    turbine_id: str
    peer_turbine_id: Optional[str] = None
    zone_id: Optional[str] = None
    measured_m: Optional[float] = None
    required_m: Optional[float] = None
    shortfall_m: float
    measured_deg: Optional[float] = None
    max_allowed_deg: Optional[float] = None
    excess_deg: float = 0.0
    detail: str


class GeoSiteScreeningReport(BaseModel):
    """Deterministic IEC 61400 site-screening report stamped with non-reliance governance."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: str = GEO_REPORT_SCHEMA_ID
    fixture_id: str
    fixture_sha256: str
    projection_origin_lon_deg: float
    projection_origin_lat_deg: float
    prevailing_wind_from_deg: float
    site_area_m2: float
    site_area_km2: float
    buildable_area_indicator: BuildableAreaIndicator
    max_haversine_enu_discrepancy_m: float
    turbine_checks: tuple[TurbineScreeningCheck, ...]
    violations: tuple[GeoScreeningViolation, ...]
    feasible_for_screening: StrictBool
    data_classification: DataClassification
    reliance_tier: RelianceTier = "SCREENING_ONLY"
    synthetic_fixture: StrictBool
    bankable: StrictBool = False
    release_authorized: StrictBool = False
    hold_union: list[str] = Field(default_factory=lambda: list(HOLD_UNION))
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE

    @model_validator(mode="after")
    def _validate_governance(self) -> GeoSiteScreeningReport:
        if not _SHA256_HEX_RE.fullmatch(self.fixture_sha256):
            raise ValueError(
                "fixture_sha256 must be a lowercase 64-character hexadecimal SHA-256 digest"
            )
        expected_synthetic = self.data_classification == "LABELLED_SYNTHETIC_FIXTURE"
        if self.synthetic_fixture != expected_synthetic:
            raise ValueError(
                f"GeoSiteScreeningReport: synthetic_fixture={self.synthetic_fixture} "
                f"incompatible with data_classification={self.data_classification!r}"
            )
        _enforce_non_reliance_contract(
            hold_union=self.hold_union,
            non_reliance_notice=self.non_reliance_notice,
            bankable=self.bankable,
            release_authorized=self.release_authorized,
            surface="GeoSiteScreeningReport",
        )
        expected_feasible = len(self.violations) == 0
        if self.feasible_for_screening != expected_feasible:
            raise ValueError("feasible_for_screening must equal (len(violations) == 0)")
        return self


def haversine_distance_m(
    lon1_deg: float,
    lat1_deg: float,
    lon2_deg: float,
    lat2_deg: float,
    earth_radius_m: float,
) -> float:
    """Compute great-circle distance in meters on a sphere of radius ``earth_radius_m``."""
    phi1 = math.radians(lat1_deg)
    phi2 = math.radians(lat2_deg)
    dphi = math.radians(lat2_deg - lat1_deg)
    dlambda = math.radians(lon2_deg - lon1_deg)
    sin_half_phi = math.sin(dphi / 2.0)
    sin_half_lambda = math.sin(dlambda / 2.0)
    a = (
        sin_half_phi * sin_half_phi
        + math.cos(phi1) * math.cos(phi2) * sin_half_lambda * sin_half_lambda
    )
    clamped = min(1.0, max(0.0, a))
    return 2.0 * earth_radius_m * math.asin(math.sqrt(clamped))


def project_lonlat_to_enu_m(
    lon_deg: float,
    lat_deg: float,
    *,
    origin_lon_deg: float,
    origin_lat_deg: float,
    earth_radius_m: float,
) -> Point2D:
    """Project WGS-84 ``(lon_deg, lat_deg)`` to local tangent-plane ``(east_m, north_m)``."""
    cos_lat0 = math.cos(math.radians(origin_lat_deg))
    east_m = earth_radius_m * math.radians(lon_deg - origin_lon_deg) * cos_lat0
    north_m = earth_radius_m * math.radians(lat_deg - origin_lat_deg)
    return (east_m, north_m)


def _ring_signed_area_m2(ring_xy: Ring2D) -> float:
    """Compute signed planar ring area in ``m^2`` via the Shoelace formula."""
    acc = 0.0
    for idx in range(len(ring_xy) - 1):
        x1, y1 = ring_xy[idx]
        x2, y2 = ring_xy[idx + 1]
        acc += x1 * y2 - x2 * y1
    return acc / 2.0


def _ring_perimeter_m(ring_xy: Ring2D) -> float:
    """Compute closed planar ring perimeter in meters."""
    total = 0.0
    for idx in range(len(ring_xy) - 1):
        x1, y1 = ring_xy[idx]
        x2, y2 = ring_xy[idx + 1]
        total += math.hypot(x2 - x1, y2 - y1)
    return total


def _point_to_segment_distance_m(pt: Point2D, a: Point2D, b: Point2D) -> float:
    """Compute exact Euclidean distance in meters from ``pt`` to segment ``a -> b``."""
    px, py = pt
    ax, ay = a
    bx, by = b
    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq == 0.0:
        return math.hypot(px - ax, py - ay)
    proj = ((px - ax) * dx + (py - ay) * dy) / seg_len_sq
    t = max(0.0, min(1.0, proj))
    cx = ax + t * dx
    cy = ay + t * dy
    return math.hypot(px - cx, py - cy)


def _min_distance_to_ring_m(pt: Point2D, ring_xy: Ring2D) -> float:
    """Compute minimum Euclidean distance from ``pt`` to any edge of ``ring_xy``."""
    best = math.inf
    for idx in range(len(ring_xy) - 1):
        d = _point_to_segment_distance_m(pt, ring_xy[idx], ring_xy[idx + 1])
        if d < best:
            best = d
    return best


def _point_in_ring_status(pt: Point2D, ring_xy: Ring2D) -> tuple[bool, bool, float]:
    """Return ``(inside_or_on_edge, on_edge, min_edge_distance_m)`` for ``ring_xy``."""
    min_dist = _min_distance_to_ring_m(pt, ring_xy)
    if min_dist <= _POINT_ON_EDGE_TOL_M:
        return (True, True, 0.0)
    px, py = pt
    inside = False
    for idx in range(len(ring_xy) - 1):
        x1, y1 = ring_xy[idx]
        x2, y2 = ring_xy[idx + 1]
        if (y1 > py) != (y2 > py):
            x_intersect = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_intersect:
                inside = not inside
    return (inside, False, min_dist)


def _cross2d(origin: Point2D, u: Point2D, v: Point2D) -> float:
    """Return 2D signed cross product ``(u - origin) x (v - origin)``."""
    return (u[0] - origin[0]) * (v[1] - origin[1]) - (u[1] - origin[1]) * (
        v[0] - origin[0]
    )


def _segments_intersect_xy(a: Point2D, b: Point2D, c: Point2D, d: Point2D) -> bool:
    """Return ``True`` if closed segments ``a->b`` and ``c->d`` cross, touch, or overlap."""
    tol = _POINT_ON_EDGE_TOL_M
    if (
        max(a[0], b[0]) + tol < min(c[0], d[0])
        or max(c[0], d[0]) + tol < min(a[0], b[0])
        or max(a[1], b[1]) + tol < min(c[1], d[1])
        or max(c[1], d[1]) + tol < min(a[1], b[1])
    ):
        return False
    if (
        _point_to_segment_distance_m(a, c, d) <= tol
        or _point_to_segment_distance_m(b, c, d) <= tol
        or _point_to_segment_distance_m(c, a, b) <= tol
        or _point_to_segment_distance_m(d, a, b) <= tol
    ):
        return True
    o1 = _cross2d(a, b, c)
    o2 = _cross2d(a, b, d)
    o3 = _cross2d(c, d, a)
    o4 = _cross2d(c, d, b)
    return (o1 > 0.0) != (o2 > 0.0) and (o3 > 0.0) != (o4 > 0.0)


def _validate_simple_ring_xy(ring_xy: Ring2D, label: str) -> None:
    """Fail closed if ``ring_xy`` has repeated vertices, fold-backs, or self-intersections."""
    n_edges = len(ring_xy) - 1
    tol = _POINT_ON_EDGE_TOL_M
    for idx in range(n_edges):
        p1 = ring_xy[idx]
        p2 = ring_xy[idx + 1]
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= tol:
            raise ValueError(f"{label} has zero-length edge at vertex[{idx}]")

    for i in range(n_edges):
        for j in range(i + 1, n_edges):
            if (
                math.hypot(
                    ring_xy[j][0] - ring_xy[i][0],
                    ring_xy[j][1] - ring_xy[i][1],
                )
                <= tol
            ):
                raise ValueError(
                    f"{label} is self-intersecting (repeated vertex at {i} and {j})"
                )

    for i in range(n_edges):
        j_next = (i + 1) % n_edges
        p_prev = ring_xy[i]
        q_shared = ring_xy[i + 1]
        r_next = ring_xy[j_next + 1]
        if (
            _point_to_segment_distance_m(r_next, p_prev, q_shared) <= tol
            or _point_to_segment_distance_m(p_prev, q_shared, r_next) <= tol
        ):
            raise ValueError(
                f"{label} is self-intersecting (collinear 180-degree fold-back at vertex[{i + 1}])"
            )

    for i in range(n_edges):
        for j in range(i + 1, n_edges):
            if j == i + 1 or (i == 0 and j == n_edges - 1):
                continue
            if _segments_intersect_xy(
                ring_xy[i],
                ring_xy[i + 1],
                ring_xy[j],
                ring_xy[j + 1],
            ):
                raise ValueError(
                    f"{label} is self-intersecting between edge[{i}] and edge[{j}]"
                )


def _rings_edges_intersect_xy(ring_a: Ring2D, ring_b: Ring2D) -> bool:
    """Return ``True`` if any edge of ``ring_a`` crosses, touches, or overlaps ``ring_b``."""
    for i in range(len(ring_a) - 1):
        a1, a2 = ring_a[i], ring_a[i + 1]
        for j in range(len(ring_b) - 1):
            if _segments_intersect_xy(a1, a2, ring_b[j], ring_b[j + 1]):
                return True
    return False


def _project_and_validate_polygons_to_enu(
    polys_lonlat: tuple[PolygonRings2D, ...],
    *,
    origin_lon_deg: float,
    origin_lat_deg: float,
    earth_radius_m: float,
    label: str,
) -> tuple[tuple[PolygonRings2D, ...], float, float]:
    """Project rings to ENU meters and enforce simple-polygon & RFC 7946 §3.1.6 topology."""
    projected_polys: list[PolygonRings2D] = []
    total_area_m2 = 0.0
    total_perimeter_m = 0.0

    for p_idx, poly in enumerate(polys_lonlat):
        rings_xy: list[Ring2D] = []
        for ring in poly:
            rings_xy.append(
                tuple(
                    project_lonlat_to_enu_m(
                        lon,
                        lat,
                        origin_lon_deg=origin_lon_deg,
                        origin_lat_deg=origin_lat_deg,
                        earth_radius_m=earth_radius_m,
                    )
                    for lon, lat in ring
                )
            )
        ext_xy = rings_xy[0]
        ext_area = abs(_ring_signed_area_m2(ext_xy))
        if ext_area <= _DEGENERATE_AREA_TOL_M2:
            raise ValueError(
                f"{label} polygon[{p_idx}] exterior ring has zero/degenerate area"
            )
        _validate_simple_ring_xy(ext_xy, f"{label} polygon[{p_idx}] exterior ring")

        holes_xy = rings_xy[1:]
        holes_area = 0.0
        for h_idx, hole_xy in enumerate(holes_xy, start=1):
            h_area = abs(_ring_signed_area_m2(hole_xy))
            if h_area <= _DEGENERATE_AREA_TOL_M2:
                raise ValueError(
                    f"{label} polygon[{p_idx}] hole[{h_idx}] has zero/degenerate area"
                )
            _validate_simple_ring_xy(hole_xy, f"{label} polygon[{p_idx}] hole[{h_idx}]")
            if _rings_edges_intersect_xy(hole_xy, ext_xy):
                raise ValueError(
                    f"{label} polygon[{p_idx}] hole[{h_idx}] intersects or touches exterior ring"
                )
            for v_pt in hole_xy[:-1]:
                in_ext, on_ext, _ = _point_in_ring_status(v_pt, ext_xy)
                if not in_ext or on_ext:
                    raise ValueError(
                        f"{label} polygon[{p_idx}] hole[{h_idx}] lies outside exterior ring"
                    )
            holes_area += h_area

        for idx_a in range(len(holes_xy)):
            for idx_b in range(idx_a + 1, len(holes_xy)):
                ha = holes_xy[idx_a]
                hb = holes_xy[idx_b]
                if _rings_edges_intersect_xy(ha, hb):
                    raise ValueError(
                        f"{label} polygon[{p_idx}] holes {idx_a + 1} and {idx_b + 1} "
                        "intersect or touch"
                    )
                if (
                    _point_in_ring_status(ha[0], hb)[0]
                    or _point_in_ring_status(hb[0], ha)[0]
                ):
                    raise ValueError(
                        f"{label} polygon[{p_idx}] holes {idx_a + 1} and {idx_b + 1} "
                        "overlap or are nested"
                    )

        net_poly_area = ext_area - holes_area
        if net_poly_area <= _DEGENERATE_AREA_TOL_M2:
            raise ValueError(
                f"{label} polygon[{p_idx}] net area after holes must be > 0"
            )
        total_area_m2 += net_poly_area
        total_perimeter_m += sum(_ring_perimeter_m(r) for r in rings_xy)
        projected_polys.append(tuple(rings_xy))

    for p_a in range(len(projected_polys)):
        for p_b in range(p_a + 1, len(projected_polys)):
            poly_a = projected_polys[p_a]
            poly_b = projected_polys[p_b]
            for r_a in poly_a:
                for r_b in poly_b:
                    if _rings_edges_intersect_xy(r_a, r_b):
                        raise ValueError(
                            f"{label} MultiPolygon components {p_a} and {p_b} "
                            "intersect or touch"
                        )
            if (
                _multipolygon_containment_and_distance_m(poly_b[0][0], (poly_a,))[0]
                or _multipolygon_containment_and_distance_m(poly_a[0][0], (poly_b,))[0]
            ):
                raise ValueError(
                    f"{label} MultiPolygon components {p_a} and {p_b} overlap"
                )

    return (tuple(projected_polys), total_area_m2, total_perimeter_m)


def _project_multipolygon_to_enu(
    geom: GeoJsonPolygonGeometry,
    *,
    origin_lon_deg: float,
    origin_lat_deg: float,
    earth_radius_m: float,
    label: str,
) -> tuple[tuple[PolygonRings2D, ...], float, float]:
    """Project validated GeoJSON geometry to ENU meters and validate topology."""
    return _project_and_validate_polygons_to_enu(
        geom.normalized_polygons(),
        origin_lon_deg=origin_lon_deg,
        origin_lat_deg=origin_lat_deg,
        earth_radius_m=earth_radius_m,
        label=label,
    )


def _multipolygon_containment_and_distance_m(
    pt: Point2D,
    polys_xy: tuple[PolygonRings2D, ...],
) -> tuple[bool, float]:
    """Return ``(inside_multipolygon, distance_to_nearest_boundary_m)``."""
    best_outside_dist = math.inf
    for poly_xy in polys_xy:
        in_ext, on_ext, ext_dist = _point_in_ring_status(pt, poly_xy[0])
        min_poly_dist = ext_dist
        strictly_in_hole = False
        on_hole_edge = False
        for hole_xy in poly_xy[1:]:
            in_hole, on_hole, hole_dist = _point_in_ring_status(pt, hole_xy)
            if hole_dist < min_poly_dist:
                min_poly_dist = hole_dist
            if on_hole:
                on_hole_edge = True
            elif in_hole:
                strictly_in_hole = True

        if in_ext and not strictly_in_hole:
            if on_ext or on_hole_edge:
                return (True, 0.0)
            return (True, min_poly_dist)

        if min_poly_dist < best_outside_dist:
            best_outside_dist = min_poly_dist

    return (False, best_outside_dist)


def directional_wake_components_m(
    east1_m: float,
    north1_m: float,
    east2_m: float,
    north2_m: float,
    *,
    prevailing_wind_from_deg: float,
) -> tuple[float, float]:
    """Decompose planar displacement into ``(downwind_sep_m, crosswind_sep_m)``.

    Args:
        east1_m: Turbine 1 East coordinate in meters.
        north1_m: Turbine 1 North coordinate in meters.
        east2_m: Turbine 2 East coordinate in meters.
        north2_m: Turbine 2 North coordinate in meters.
        prevailing_wind_from_deg: Meteorological wind-from azimuth in ``[0, 360)``.

    Returns:
        Non-negative ``(downwind_sep_m, crosswind_sep_m)`` orthogonal components.
    """
    theta_rad = math.radians(prevailing_wind_from_deg)
    u_down_e = -math.sin(theta_rad)
    u_down_n = -math.cos(theta_rad)
    de = east2_m - east1_m
    dn = north2_m - north1_m
    downwind_sep_m = abs(de * u_down_e + dn * u_down_n)
    crosswind_sep_m = abs(-de * u_down_n + dn * u_down_e)
    return (downwind_sep_m, crosswind_sep_m)


def _canonical_input_sha256(
    screening_input: GeoSiteScreeningInput,
    raw_bytes: Optional[bytes],
) -> str:
    """Compute SHA-256 hex digest of source YAML bytes or canonical serialized input."""
    if raw_bytes is not None:
        return hashlib.sha256(raw_bytes).hexdigest()
    canonical_json = json.dumps(
        screening_input.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical_json).hexdigest()


def evaluate_geo_site_screening(
    screening_input: GeoSiteScreeningInput,
    *,
    source_bytes: Optional[bytes] = None,
) -> GeoSiteScreeningReport:
    """Evaluate all candidate turbines against site boundary, exclusions, wake, and slope."""
    rules = screening_input.screening_rules
    site_polys_lonlat = screening_input.site_boundary.normalized_polygons()
    ext_lons = [lon for poly in site_polys_lonlat for lon, _ in poly[0]]
    ext_lats = [lat for poly in site_polys_lonlat for _, lat in poly[0]]
    origin_lon_deg = (min(ext_lons) + max(ext_lons)) / 2.0
    origin_lat_deg = (min(ext_lats) + max(ext_lats)) / 2.0

    site_polys_xy, site_area_m2, site_perimeter_m = _project_multipolygon_to_enu(
        screening_input.site_boundary,
        origin_lon_deg=origin_lon_deg,
        origin_lat_deg=origin_lat_deg,
        earth_radius_m=rules.earth_radius_m,
        label="site_boundary",
    )

    projected_exclusions: list[
        tuple[ExclusionZoneSpec, tuple[PolygonRings2D, ...], float, float]
    ] = []
    exclusion_area_m2 = 0.0
    exclusion_perimeter_m = 0.0
    for zone in screening_input.exclusion_zones:
        z_polys_xy, z_area_m2, z_perim_m = _project_multipolygon_to_enu(
            zone.geometry,
            origin_lon_deg=origin_lon_deg,
            origin_lat_deg=origin_lat_deg,
            earth_radius_m=rules.earth_radius_m,
            label=f"exclusion_zone[{zone.zone_id}]",
        )
        projected_exclusions.append((zone, z_polys_xy, z_area_m2, z_perim_m))
        exclusion_area_m2 += z_area_m2
        exclusion_perimeter_m += z_perim_m

    turbines = screening_input.turbines
    turb_enu: list[Point2D] = [
        project_lonlat_to_enu_m(
            t.lon_deg,
            t.lat_deg,
            origin_lon_deg=origin_lon_deg,
            origin_lat_deg=origin_lat_deg,
            earth_radius_m=rules.earth_radius_m,
        )
        for t in turbines
    ]

    rep_rotor_d_m = max(t.rotor_diameter_m for t in turbines)
    rep_setback_m = rules.boundary_setback_rotor_d * rep_rotor_d_m
    net_unbuffered_m2 = max(0.0, site_area_m2 - exclusion_area_m2)
    setback_buffer_deduction_m2 = min(
        net_unbuffered_m2,
        site_perimeter_m * rep_setback_m
        + exclusion_perimeter_m * rules.exclusion_buffer_m,
    )
    est_buildable_m2 = max(0.0, net_unbuffered_m2 - setback_buffer_deduction_m2)
    buildable_indicator = BuildableAreaIndicator(
        gross_site_area_m2=site_area_m2,
        gross_site_area_km2=site_area_m2 / _M2_PER_KM2,
        site_perimeter_m=site_perimeter_m,
        exclusion_zones_area_m2=exclusion_area_m2,
        exclusion_zones_area_km2=exclusion_area_m2 / _M2_PER_KM2,
        net_unbuffered_area_m2=net_unbuffered_m2,
        net_unbuffered_area_km2=net_unbuffered_m2 / _M2_PER_KM2,
        estimated_setback_and_buffer_deduction_m2=setback_buffer_deduction_m2,
        estimated_buildable_area_m2=est_buildable_m2,
        estimated_buildable_area_km2=est_buildable_m2 / _M2_PER_KM2,
        estimated_buildable_fraction=est_buildable_m2 / site_area_m2,
    )

    n_turb = len(turbines)
    nearest_peer: list[Optional[str]] = [None] * n_turb
    min_pair_dist_m: list[Optional[float]] = [None] * n_turb
    min_pair_hav_m: list[Optional[float]] = [None] * n_turb
    min_pair_rotor_d: list[Optional[float]] = [None] * n_turb
    min_ellipse_idx: list[Optional[float]] = [None] * n_turb
    wake_ok_flags: list[bool] = [True] * n_turb
    pairwise_violations: list[GeoScreeningViolation] = []
    max_hav_enu_diff_m = 0.0

    for i in range(n_turb):
        ei, ni = turb_enu[i]
        for j in range(i + 1, n_turb):
            ej, nj = turb_enu[j]
            enu_dist_m = math.hypot(ej - ei, nj - ni)
            hav_dist_m = haversine_distance_m(
                turbines[i].lon_deg,
                turbines[i].lat_deg,
                turbines[j].lon_deg,
                turbines[j].lat_deg,
                rules.earth_radius_m,
            )
            discrepancy_m = abs(hav_dist_m - enu_dist_m)
            if discrepancy_m > max_hav_enu_diff_m:
                max_hav_enu_diff_m = discrepancy_m

            d_pair_m = max(turbines[i].rotor_diameter_m, turbines[j].rotor_diameter_m)
            dist_rotor_d = enu_dist_m / d_pair_m
            down_m, cross_m = directional_wake_components_m(
                ei,
                ni,
                ej,
                nj,
                prevailing_wind_from_deg=screening_input.prevailing_wind_from_deg,
            )
            semi_down_m = rules.min_downwind_spacing_rotor_d * d_pair_m
            semi_cross_m = rules.min_crosswind_spacing_rotor_d * d_pair_m
            ellipse_idx = math.hypot(down_m / semi_down_m, cross_m / semi_cross_m)

            for idx_self, idx_other in ((i, j), (j, i)):
                cur_min = min_pair_dist_m[idx_self]
                if cur_min is None or enu_dist_m < cur_min:
                    min_pair_dist_m[idx_self] = enu_dist_m
                    min_pair_hav_m[idx_self] = hav_dist_m
                    min_pair_rotor_d[idx_self] = dist_rotor_d
                    nearest_peer[idx_self] = turbines[idx_other].turbine_id
                cur_ell = min_ellipse_idx[idx_self]
                if cur_ell is None or ellipse_idx < cur_ell:
                    min_ellipse_idx[idx_self] = ellipse_idx

            if ellipse_idx < 1.0:
                wake_ok_flags[i] = False
                wake_ok_flags[j] = False
                if ellipse_idx > 0.0:
                    req_ray_m = enu_dist_m / ellipse_idx
                    shortfall_m = req_ray_m - enu_dist_m
                else:
                    req_ray_m = semi_down_m
                    shortfall_m = semi_down_m
                pairwise_violations.append(
                    GeoScreeningViolation(
                        code="WAKE_SPACING_ELLIPSE_BREACH",
                        turbine_id=turbines[i].turbine_id,
                        peer_turbine_id=turbines[j].turbine_id,
                        measured_m=enu_dist_m,
                        required_m=req_ray_m,
                        shortfall_m=shortfall_m,
                        detail=(
                            f"Pair ({turbines[i].turbine_id}, {turbines[j].turbine_id}) "
                            f"wake ellipse index {ellipse_idx:.4f} < 1.0 "
                            f"(downwind={down_m:.1f} m vs {semi_down_m:.1f} m, "
                            f"crosswind={cross_m:.1f} m vs {semi_cross_m:.1f} m)"
                        ),
                    )
                )

    violations: list[GeoScreeningViolation] = []
    turbine_checks: list[TurbineScreeningCheck] = []

    for idx, turb in enumerate(turbines):
        pt_xy = turb_enu[idx]
        req_setback_m = rules.boundary_setback_rotor_d * turb.rotor_diameter_m
        inside_site, boundary_dist_m = _multipolygon_containment_and_distance_m(
            pt_xy, site_polys_xy
        )
        if not inside_site:
            setback_ok = False
            shortfall_m = boundary_dist_m + req_setback_m
            violations.append(
                GeoScreeningViolation(
                    code="OUTSIDE_SITE_BOUNDARY",
                    turbine_id=turb.turbine_id,
                    measured_m=-boundary_dist_m,
                    required_m=req_setback_m,
                    shortfall_m=shortfall_m,
                    detail=(
                        f"Turbine {turb.turbine_id} lies {boundary_dist_m:.2f} m outside "
                        f"site boundary (requires {req_setback_m:.2f} m interior setback)"
                    ),
                )
            )
        elif boundary_dist_m < req_setback_m:
            setback_ok = False
            shortfall_m = req_setback_m - boundary_dist_m
            violations.append(
                GeoScreeningViolation(
                    code="BOUNDARY_SETBACK_BREACH",
                    turbine_id=turb.turbine_id,
                    measured_m=boundary_dist_m,
                    required_m=req_setback_m,
                    shortfall_m=shortfall_m,
                    detail=(
                        f"Turbine {turb.turbine_id} interior boundary clearance "
                        f"{boundary_dist_m:.2f} m < required {req_setback_m:.2f} m"
                    ),
                )
            )
        else:
            setback_ok = True

        outside_exclusions = True
        exclusion_buffer_ok = True
        min_excl_dist: Optional[float] = None
        for zone_spec, zone_polys_xy, _, _ in projected_exclusions:
            in_zone, z_dist_m = _multipolygon_containment_and_distance_m(
                pt_xy, zone_polys_xy
            )
            if in_zone:
                outside_exclusions = False
                exclusion_buffer_ok = False
                min_excl_dist = 0.0
                shortfall_m = z_dist_m + rules.exclusion_buffer_m
                violations.append(
                    GeoScreeningViolation(
                        code="INSIDE_EXCLUSION_ZONE",
                        turbine_id=turb.turbine_id,
                        zone_id=zone_spec.zone_id,
                        measured_m=-z_dist_m,
                        required_m=rules.exclusion_buffer_m,
                        shortfall_m=shortfall_m,
                        detail=(
                            f"Turbine {turb.turbine_id} lies inside exclusion zone "
                            f"{zone_spec.zone_id} ({z_dist_m:.2f} m from zone edge)"
                        ),
                    )
                )
            else:
                if min_excl_dist is None or z_dist_m < min_excl_dist:
                    min_excl_dist = z_dist_m
                if z_dist_m < rules.exclusion_buffer_m:
                    exclusion_buffer_ok = False
                    shortfall_m = rules.exclusion_buffer_m - z_dist_m
                    violations.append(
                        GeoScreeningViolation(
                            code="EXCLUSION_BUFFER_BREACH",
                            turbine_id=turb.turbine_id,
                            zone_id=zone_spec.zone_id,
                            measured_m=z_dist_m,
                            required_m=rules.exclusion_buffer_m,
                            shortfall_m=shortfall_m,
                            detail=(
                                f"Turbine {turb.turbine_id} clearance {z_dist_m:.2f} m to "
                                f"exclusion zone {zone_spec.zone_id} < required "
                                f"{rules.exclusion_buffer_m:.2f} m"
                            ),
                        )
                    )

        slope_ok = True
        if turb.slope_deg is not None and turb.slope_deg > rules.max_terrain_slope_deg:
            slope_ok = False
            excess_deg = turb.slope_deg - rules.max_terrain_slope_deg
            violations.append(
                GeoScreeningViolation(
                    code="TERRAIN_SLOPE_EXCEEDED",
                    turbine_id=turb.turbine_id,
                    shortfall_m=0.0,
                    measured_deg=turb.slope_deg,
                    max_allowed_deg=rules.max_terrain_slope_deg,
                    excess_deg=excess_deg,
                    detail=(
                        f"Turbine {turb.turbine_id} terrain slope {turb.slope_deg:.2f} deg "
                        f"> max_terrain_slope_deg {rules.max_terrain_slope_deg:.2f} deg"
                    ),
                )
            )

        wake_ok = wake_ok_flags[idx]
        passed = (
            inside_site
            and setback_ok
            and outside_exclusions
            and exclusion_buffer_ok
            and wake_ok
            and slope_ok
        )
        turbine_checks.append(
            TurbineScreeningCheck(
                turbine_id=turb.turbine_id,
                east_m=pt_xy[0],
                north_m=pt_xy[1],
                rotor_diameter_m=turb.rotor_diameter_m,
                required_boundary_setback_m=req_setback_m,
                inside_site_boundary=inside_site,
                distance_to_boundary_m=boundary_dist_m,
                boundary_setback_ok=setback_ok,
                outside_exclusion_zones=outside_exclusions,
                distance_to_exclusion_m=min_excl_dist,
                exclusion_buffer_ok=exclusion_buffer_ok,
                nearest_turbine_id=nearest_peer[idx],
                min_pairwise_distance_m=min_pair_dist_m[idx],
                min_pairwise_haversine_m=min_pair_hav_m[idx],
                min_pairwise_rotor_d=min_pair_rotor_d[idx],
                min_wake_ellipse_index=min_ellipse_idx[idx],
                wake_spacing_ok=wake_ok,
                slope_deg=turb.slope_deg,
                terrain_slope_ok=slope_ok,
                passed=passed,
            )
        )

    violations.extend(pairwise_violations)
    digest = _canonical_input_sha256(screening_input, source_bytes)

    return GeoSiteScreeningReport(
        fixture_id=screening_input.fixture_id,
        fixture_sha256=digest,
        projection_origin_lon_deg=origin_lon_deg,
        projection_origin_lat_deg=origin_lat_deg,
        prevailing_wind_from_deg=screening_input.prevailing_wind_from_deg,
        site_area_m2=site_area_m2,
        site_area_km2=site_area_m2 / _M2_PER_KM2,
        buildable_area_indicator=buildable_indicator,
        max_haversine_enu_discrepancy_m=max_hav_enu_diff_m,
        turbine_checks=tuple(turbine_checks),
        violations=tuple(violations),
        feasible_for_screening=len(violations) == 0,
        data_classification=screening_input.data_classification,
        reliance_tier=screening_input.reliance_tier,
        synthetic_fixture=screening_input.synthetic_fixture,
        bankable=False,
        release_authorized=False,
        hold_union=list(HOLD_UNION),
        non_reliance_notice=F5_NON_RELIANCE_NOTICE,
    )


def _reject_yaml_anchors_and_aliases(raw_text: str) -> None:
    """Scan raw YAML token stream in O(1) memory and refuse anchors or aliases."""
    for token in yaml.scan(raw_text, Loader=yaml.SafeLoader):
        if isinstance(token, yaml.AnchorToken):
            raise ValueError(
                f"YAML anchors (&{token.value}) are forbidden in geospatial screening fixtures"
            )
        if isinstance(token, yaml.AliasToken):
            raise ValueError(
                f"YAML aliases (*{token.value}) are forbidden in geospatial screening fixtures"
            )


def load_geo_screening_fixture(
    path: Optional[Path] = None,
) -> tuple[GeoSiteScreeningInput, bytes]:
    """Load and validate a YAML geospatial screening fixture and return raw bytes."""
    fixture_path = DEFAULT_GEO_FIXTURE_PATH if path is None else Path(path)
    file_size = fixture_path.stat().st_size
    if file_size > _MAX_FIXTURE_BYTES:
        raise ValueError(
            f"{fixture_path}: file size {file_size} bytes exceeds "
            f"limit {_MAX_FIXTURE_BYTES} bytes"
        )
    raw_bytes = fixture_path.read_bytes()
    if len(raw_bytes) > _MAX_FIXTURE_BYTES:
        raise ValueError(
            f"{fixture_path}: payload size {len(raw_bytes)} bytes exceeds "
            f"limit {_MAX_FIXTURE_BYTES} bytes"
        )
    raw_text = raw_bytes.decode("utf-8")
    _reject_yaml_anchors_and_aliases(raw_text)
    parsed = yaml.safe_load(raw_text)
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{fixture_path}: expected top-level YAML mapping")
    return (GeoSiteScreeningInput.model_validate(dict(parsed)), raw_bytes)


def screen_geo_fixture_file(path: Optional[Path] = None) -> GeoSiteScreeningReport:
    """Load and screen ``conf/geo_synthetic_fixture.yaml`` (or explicit ``path``)."""
    fixture, raw_bytes = load_geo_screening_fixture(path)
    return evaluate_geo_site_screening(fixture, source_bytes=raw_bytes)


__all__ = [
    "BuildableAreaIndicator",
    "DEFAULT_GEO_FIXTURE_PATH",
    "DataClassification",
    "ExclusionZoneSpec",
    "GEO_FIXTURE_SCHEMA_ID",
    "GEO_REPORT_SCHEMA_ID",
    "GeoJsonPolygonGeometry",
    "GeoScreeningRules",
    "GeoScreeningViolation",
    "GeoSiteScreeningInput",
    "GeoSiteScreeningReport",
    "TurbineCandidate",
    "TurbineScreeningCheck",
    "ViolationCode",
    "directional_wake_components_m",
    "evaluate_geo_site_screening",
    "haversine_distance_m",
    "load_geo_screening_fixture",
    "project_lonlat_to_enu_m",
    "screen_geo_fixture_file",
]

if __name__ == "__main__":  # pragma: no cover
    print(screen_geo_fixture_file().model_dump_json(indent=2))
