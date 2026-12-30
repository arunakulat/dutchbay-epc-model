"""Independent geometric TEST-01 verification suite for GEO-SYN-1 site screening.

Covers:
1. Committed labelled synthetic fixture (`conf/geo_synthetic_fixture.yaml`) SHA-256
   provenance, closed-form rectangular Shoelace area, Haversine vs local-ENU
   consistency, zero violations, and non-reliance governance stamps.
2. Closed-form Euclidean / Pythagorean pairwise spacing and exact rotated directional
   wake-ellipse projections at meteorological azimuths 0, 45, 90, and 270 degrees.
3. Exact boundary containment & interior setback pass/breach thresholds, Polygon
   interior holes, MultiPolygon disjoint parcels, exclusion-zone containment & buffer
   clearances, and terrain-slope screening thresholds.
4. Hostile-input fail-closed validation (NaN, Inf, bool-as-number, unclosed rings,
   <4 ring positions, degenerate zero-area polygons/holes, duplicate IDs, vertex/span/
   turbine caps, prohibited vendor tokens, and weakened HOLD_UNION / bankable flags).
"""

from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from analytics.geo_site_screening import (
    DEFAULT_GEO_FIXTURE_PATH,
    GEO_FIXTURE_SCHEMA_ID,
    GEO_REPORT_SCHEMA_ID,
    ExclusionZoneSpec,
    GeoJsonPolygonGeometry,
    GeoScreeningRules,
    GeoSiteScreeningInput,
    GeoSiteScreeningReport,
    TurbineCandidate,
    directional_wake_components_m,
    evaluate_geo_site_screening,
    haversine_distance_m,
    load_geo_screening_fixture,
    project_lonlat_to_enu_m,
    screen_geo_fixture_file,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

REPO_ROOT = Path(__file__).resolve().parents[2]


def _default_rules(**overrides: Any) -> GeoScreeningRules:
    fixture, _ = load_geo_screening_fixture()
    payload = fixture.screening_rules.model_dump()
    payload.update(overrides)
    return GeoScreeningRules.model_validate(payload)


def _deg_from_meters_at_equator(meters: float, earth_radius_m: float) -> float:
    """Exact inverse of local ENU projection at origin (0.0 deg, 0.0 deg)."""
    return math.degrees(meters / earth_radius_m)


def _equatorial_square_box_input(
    *,
    half_side_m: float,
    turbines: list[dict[str, Any]],
    prevailing_wind_from_deg: float = 270.0,
    exclusion_zones: list[dict[str, Any]] | None = None,
    rules_overrides: dict[str, Any] | None = None,
) -> GeoSiteScreeningInput:
    rules = _default_rules(**(rules_overrides or {}))
    d_deg = _deg_from_meters_at_equator(half_side_m, rules.earth_radius_m)
    ring = [
        [-d_deg, -d_deg],
        [d_deg, -d_deg],
        [d_deg, d_deg],
        [-d_deg, d_deg],
        [-d_deg, -d_deg],
    ]
    return GeoSiteScreeningInput.model_validate(
        {
            "schema": GEO_FIXTURE_SCHEMA_ID,
            "fixture_id": "closed-form-equatorial-square",
            "description": "Closed-form centered equatorial square geometric oracle.",
            "data_classification": "LABELLED_SYNTHETIC_FIXTURE",
            "reliance_tier": "SCREENING_ONLY",
            "synthetic_fixture": True,
            "bankable": False,
            "release_authorized": False,
            "screening_rules": rules.model_dump(),
            "prevailing_wind_from_deg": prevailing_wind_from_deg,
            "site_boundary": {"type": "Polygon", "coordinates": [ring]},
            "exclusion_zones": exclusion_zones or [],
            "turbines": turbines,
        }
    )


def test_committed_synthetic_fixture_passes_and_preserves_governance() -> None:
    """Committed conf/geo_synthetic_fixture.yaml passes all checks with exact SHA-256."""
    raw_bytes = DEFAULT_GEO_FIXTURE_PATH.read_bytes()
    expected_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    fixture, loaded_bytes = load_geo_screening_fixture()
    assert loaded_bytes == raw_bytes
    assert fixture.schema_id == GEO_FIXTURE_SCHEMA_ID
    assert fixture.data_classification == "LABELLED_SYNTHETIC_FIXTURE"
    assert fixture.synthetic_fixture is True
    assert fixture.bankable is False
    assert fixture.release_authorized is False

    report = screen_geo_fixture_file()
    assert report.schema_id == GEO_REPORT_SCHEMA_ID
    assert report.fixture_sha256 == expected_sha256
    assert report.feasible_for_screening is True
    assert report.violations == ()
    assert len(report.turbine_checks) == 6
    assert all(tc.passed for tc in report.turbine_checks)
    assert report.bankable is False
    assert report.release_authorized is False
    assert tuple(report.hold_union) == HOLD_UNION
    assert report.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert report.max_haversine_enu_discrepancy_m < 0.05

    # Independent closed-form rectangular area oracle for [0, 0.045] x [0, 0.036]:
    r_m = fixture.screening_rules.earth_radius_m
    lat0_rad = math.radians(0.018)
    width_m = r_m * math.radians(0.045) * math.cos(lat0_rad)
    height_m = r_m * math.radians(0.036)
    expected_area_m2 = width_m * height_m
    assert report.site_area_m2 == pytest.approx(expected_area_m2, rel=1e-12)
    assert report.site_area_km2 == pytest.approx(
        expected_area_m2 / 1_000_000.0, rel=1e-12
    )
    assert 0.0 < report.buildable_area_indicator.estimated_buildable_fraction < 1.0


def test_clean_room_data_hygiene_on_fixture_and_module() -> None:
    """Ensure zero restricted site names, coordinates, or prohibited vendor tokens."""
    banned_tokens = (
        "solargis",
        "grdc",
        "F-5",
        "kalpitiya",
        "mannar",
        "puttalam",
        "617725",
    )
    for rel_path in (
        "conf/geo_synthetic_fixture.yaml",
        "analytics/geo_site_screening.py",
        "changelog.d/geo-syn-1-site-screening.added.md",
    ):
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        for tok in banned_tokens:
            if tok == "F-5":
                assert tok not in text, f"{rel_path} contains retired token {tok!r}"
            else:
                # Module enforces solargis/grdc rejection via _PROHIBITED_TOKENS tuple;
                # conf and changelog must have zero matches of any banned token.
                if rel_path != "analytics/geo_site_screening.py" or tok not in (
                    "solargis",
                    "grdc",
                ):
                    assert tok not in text.casefold(), f"{rel_path} contains {tok!r}"


def test_closed_form_square_area_pythagorean_distance_and_in_memory_hash() -> None:
    """Exact 2000 m x 2000 m square area = 4.0 km^2 and 3-4-5 triangle spacing = 500 m."""
    rules = _default_rules()
    r_m = rules.earth_radius_m
    # Place 2 turbines at (-300 m, -200 m) and (+300 m, +250 m): dE=600, dN=450 -> dist=750 m.
    t1_lon = _deg_from_meters_at_equator(-300.0, r_m)
    t1_lat = _deg_from_meters_at_equator(-200.0, r_m)
    t2_lon = _deg_from_meters_at_equator(300.0, r_m)
    t2_lat = _deg_from_meters_at_equator(250.0, r_m)

    inp = _equatorial_square_box_input(
        half_side_m=1000.0,
        turbines=[
            {
                "turbine_id": "T1",
                "lon_deg": t1_lon,
                "lat_deg": t1_lat,
                "rotor_diameter_m": 100.0,
            },
            {
                "turbine_id": "T2",
                "lon_deg": t2_lon,
                "lat_deg": t2_lat,
                "rotor_diameter_m": 100.0,
            },
        ],
    )
    report = evaluate_geo_site_screening(inp)
    assert len(report.fixture_sha256) == 64
    assert report.site_area_m2 == pytest.approx(4_000_000.0, rel=1e-12)
    assert report.site_area_km2 == pytest.approx(4.0, rel=1e-12)
    assert report.buildable_area_indicator.site_perimeter_m == pytest.approx(
        8_000.0, rel=1e-12
    )
    assert report.feasible_for_screening is True
    c1, c2 = report.turbine_checks
    assert c1.min_pairwise_distance_m == pytest.approx(750.0, rel=1e-12)
    assert c1.min_pairwise_rotor_d == pytest.approx(7.5, rel=1e-12)
    assert c1.nearest_turbine_id == "T2"
    assert c2.nearest_turbine_id == "T1"
    # T1 is at (-300, -200) inside [-1000, 1000]^2 -> nearest edge is x=-1000 at 700 m.
    assert c1.distance_to_boundary_m == pytest.approx(700.0, rel=1e-12)
    # T2 is at (+300, +250) inside [-1000, 1000]^2 -> nearest edge is x=+1000 at 700 m.
    assert c2.distance_to_boundary_m == pytest.approx(700.0, rel=1e-12)
    assert c1.distance_to_exclusion_m is None


@pytest.mark.parametrize(
    ("wind_from_deg", "de_m", "dn_m", "exp_down_m", "exp_cross_m"),
    [
        # North wind (0 deg) blows due South (0, -1):
        (0.0, 0.0, -500.0, 500.0, 0.0),
        (0.0, 300.0, 0.0, 0.0, 300.0),
        # Northeast wind (45 deg) blows Southwest (-1/sqrt2, -1/sqrt2):
        (45.0, -400.0, -400.0, 400.0 * math.sqrt(2.0), 0.0),
        (45.0, -300.0, 300.0, 0.0, 300.0 * math.sqrt(2.0)),
        # East wind (90 deg) blows due West (-1, 0):
        (90.0, -600.0, 250.0, 600.0, 250.0),
        # West wind (270 deg) blows due East (+1, 0):
        (270.0, 500.0, -300.0, 500.0, 300.0),
    ],
)
def test_directional_wake_projection_closed_form_angles(
    wind_from_deg: float,
    de_m: float,
    dn_m: float,
    exp_down_m: float,
    exp_cross_m: float,
) -> None:
    """Verify exact orthogonal downwind/crosswind decomposition at 0/45/90/270 deg."""
    down_m, cross_m = directional_wake_components_m(
        0.0,
        0.0,
        de_m,
        dn_m,
        prevailing_wind_from_deg=wind_from_deg,
    )
    assert down_m == pytest.approx(exp_down_m, abs=1e-9)
    assert cross_m == pytest.approx(exp_cross_m, abs=1e-9)
    assert math.hypot(down_m, cross_m) == pytest.approx(
        math.hypot(de_m, dn_m), abs=1e-9
    )


def test_directional_wake_ellipse_anisotropy_and_shortfall_oracle() -> None:
    """400 m separation with D=100 m (3D=300 m crosswind, 5D=500 m downwind):
    - Passes when perpendicular to wind (wind from 0 deg, turbines East-West: 400 >= 300 m).
    - Fails when aligned with wind (wind from 270 deg, turbines East-West: 400 < 500 m,
      exact shortfall = 100.0 m).
    - Coincident turbines (0 m separation) fail closed with shortfall = 500.0 m.
    """
    rules = _default_rules()
    r_m = rules.earth_radius_m
    lon_a = _deg_from_meters_at_equator(-200.0, r_m)
    lon_b = _deg_from_meters_at_equator(200.0, r_m)
    turbs = [
        {
            "turbine_id": "A",
            "lon_deg": lon_a,
            "lat_deg": 0.0,
            "rotor_diameter_m": 100.0,
        },
        {
            "turbine_id": "B",
            "lon_deg": lon_b,
            "lat_deg": 0.0,
            "rotor_diameter_m": 100.0,
        },
    ]

    rep_cross = evaluate_geo_site_screening(
        _equatorial_square_box_input(
            half_side_m=1500.0, turbines=turbs, prevailing_wind_from_deg=0.0
        )
    )
    assert rep_cross.feasible_for_screening is True
    assert rep_cross.turbine_checks[0].min_wake_ellipse_index == pytest.approx(
        400.0 / 300.0, rel=1e-12
    )

    rep_down = evaluate_geo_site_screening(
        _equatorial_square_box_input(
            half_side_m=1500.0, turbines=turbs, prevailing_wind_from_deg=270.0
        )
    )
    assert rep_down.feasible_for_screening is False
    assert len(rep_down.violations) == 1
    v = rep_down.violations[0]
    assert v.code == "WAKE_SPACING_ELLIPSE_BREACH"
    assert v.turbine_id == "A"
    assert v.peer_turbine_id == "B"
    assert v.measured_m == pytest.approx(400.0, rel=1e-12)
    assert v.required_m == pytest.approx(500.0, rel=1e-12)
    assert v.shortfall_m == pytest.approx(100.0, rel=1e-12)

    # Coincident duplicate coordinates trigger ellipse_idx == 0 branch cleanly:
    rep_coincident = evaluate_geo_site_screening(
        _equatorial_square_box_input(
            half_side_m=1500.0,
            turbines=[
                {
                    "turbine_id": "A",
                    "lon_deg": 0.0,
                    "lat_deg": 0.0,
                    "rotor_diameter_m": 100.0,
                },
                {
                    "turbine_id": "B",
                    "lon_deg": 0.0,
                    "lat_deg": 0.0,
                    "rotor_diameter_m": 100.0,
                },
            ],
            prevailing_wind_from_deg=270.0,
        )
    )
    assert rep_coincident.feasible_for_screening is False
    assert rep_coincident.violations[0].shortfall_m == pytest.approx(500.0, rel=1e-12)


def test_boundary_setback_outside_exclusion_and_slope_violations() -> None:
    """Verify exact meter/degree shortfalls across all 5 single-turbine violation codes."""
    rules = _default_rules()
    r_m = rules.earth_radius_m
    # Exclusion box [200 m, 400 m] x [200 m, 400 m] inside [-1000 m, 1000 m]^2:
    e_min = _deg_from_meters_at_equator(200.0, r_m)
    e_max = _deg_from_meters_at_equator(400.0, r_m)
    excl = [
        {
            "zone_id": "EXCL-BOX",
            "category": "wetland_buffer",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [e_min, e_min],
                        [e_max, e_min],
                        [e_max, e_max],
                        [e_min, e_max],
                        [e_min, e_min],
                    ]
                ],
            },
        }
    ]

    # 1. Outside site boundary at x = 1100 m (100 m outside + 150 m setback = 250 m shortfall)
    # 2. Inside site boundary but 90 m from West edge x = -910 m (150 - 90 = 60 m shortfall)
    # 3. Inside exclusion box at (250 m, 300 m) (50 m inside + 150 m buffer = 200 m shortfall)
    # 4. Outside exclusion box at (100 m, 300 m) (100 m from x=200 edge -> 50 m buffer shortfall)
    # 5. Excessive terrain slope 18.5 deg > 15.0 deg (excess_deg = 3.5 deg) at (-400 m, 400 m)
    inp = _equatorial_square_box_input(
        half_side_m=1000.0,
        exclusion_zones=excl,
        turbines=[
            {
                "turbine_id": "T-OUT",
                "lon_deg": _deg_from_meters_at_equator(1100.0, r_m),
                "lat_deg": 0.0,
                "rotor_diameter_m": 100.0,
            },
            {
                "turbine_id": "T-SETBACK",
                "lon_deg": _deg_from_meters_at_equator(-910.0, r_m),
                "lat_deg": 0.0,
                "rotor_diameter_m": 100.0,
            },
            {
                "turbine_id": "T-IN-EXCL",
                "lon_deg": _deg_from_meters_at_equator(250.0, r_m),
                "lat_deg": _deg_from_meters_at_equator(300.0, r_m),
                "rotor_diameter_m": 100.0,
            },
            {
                "turbine_id": "T-BUF-EXCL",
                "lon_deg": _deg_from_meters_at_equator(100.0, r_m),
                "lat_deg": _deg_from_meters_at_equator(300.0, r_m),
                "rotor_diameter_m": 100.0,
            },
            {
                "turbine_id": "T-SLOPE",
                "lon_deg": _deg_from_meters_at_equator(-400.0, r_m),
                "lat_deg": _deg_from_meters_at_equator(400.0, r_m),
                "rotor_diameter_m": 100.0,
                "slope_deg": 18.5,
            },
        ],
    )
    rep = evaluate_geo_site_screening(inp)
    assert rep.feasible_for_screening is False
    by_code = {(v.turbine_id, v.code): v for v in rep.violations}

    assert by_code[("T-OUT", "OUTSIDE_SITE_BOUNDARY")].shortfall_m == pytest.approx(
        250.0, abs=1e-6
    )
    assert by_code[
        ("T-SETBACK", "BOUNDARY_SETBACK_BREACH")
    ].shortfall_m == pytest.approx(60.0, abs=1e-6)
    assert by_code[("T-IN-EXCL", "INSIDE_EXCLUSION_ZONE")].shortfall_m == pytest.approx(
        200.0, abs=1e-6
    )
    assert by_code[
        ("T-BUF-EXCL", "EXCLUSION_BUFFER_BREACH")
    ].shortfall_m == pytest.approx(50.0, abs=1e-6)
    slope_v = by_code[("T-SLOPE", "TERRAIN_SLOPE_EXCEEDED")]
    assert slope_v.excess_deg == pytest.approx(3.5, abs=1e-9)
    assert slope_v.shortfall_m == 0.0


def test_multipolygon_and_polygon_with_interior_hole_containment() -> None:
    """Verify GeoJSON MultiPolygon and Polygon interior-hole containment & area subtraction."""
    rules = _default_rules()
    r_m = rules.earth_radius_m
    outer = _deg_from_meters_at_equator(1000.0, r_m)
    hole = _deg_from_meters_at_equator(200.0, r_m)
    east_min = _deg_from_meters_at_equator(1500.0, r_m)
    east_max = _deg_from_meters_at_equator(2500.0, r_m)

    # Parcel 1: [-1000, 1000]^2 (4.0 km^2) minus [-200, 200]^2 hole (0.16 km^2) = 3.84 km^2
    # Parcel 2: [1500, 2500] x [-500, 500] (1000 x 1000 m = 1.0 km^2) -> total = 4.84 km^2
    half500 = _deg_from_meters_at_equator(500.0, r_m)
    mp_geom = {
        "type": "MultiPolygon",
        "coordinates": [
            [
                [
                    [-outer, -outer],
                    [outer, -outer],
                    [outer, outer],
                    [-outer, outer],
                    [-outer, -outer],
                ],
                [
                    [-hole, -hole],
                    [hole, -hole],
                    [hole, hole],
                    [-hole, hole],
                    [-hole, -hole],
                ],
            ],
            [
                [
                    [east_min, -half500],
                    [east_max, -half500],
                    [east_max, half500],
                    [east_min, half500],
                    [east_min, -half500],
                ]
            ],
        ],
    }

    # Turbine 1 at (0, 0) is strictly inside the hole -> OUTSIDE_SITE_BOUNDARY!
    # Turbine 2 at (200, 0) sits right on the hole edge -> inside_site_boundary=True, dist=0 -> BOUNDARY_SETBACK_BREACH!
    # Turbine 3 at (2000, 0) is centered in Parcel 2 (500 m from all Parcel 2 edges) -> passes!
    inp = GeoSiteScreeningInput.model_validate(
        {
            "schema": GEO_FIXTURE_SCHEMA_ID,
            "fixture_id": "multipolygon-with-hole",
            "data_classification": "USER_SUPPLIED_SCREENING_GEOMETRY",
            "synthetic_fixture": False,
            "screening_rules": rules.model_dump(),
            "prevailing_wind_from_deg": 0.0,
            "site_boundary": mp_geom,
            "turbines": [
                {
                    "turbine_id": "IN-HOLE",
                    "lon_deg": 0.0,
                    "lat_deg": 0.0,
                    "rotor_diameter_m": 100.0,
                },
                {
                    "turbine_id": "ON-HOLE-EDGE",
                    "lon_deg": hole,
                    "lat_deg": 0.0,
                    "rotor_diameter_m": 100.0,
                },
                {
                    "turbine_id": "PARCEL-2-OK",
                    "lon_deg": _deg_from_meters_at_equator(2000.0, r_m),
                    "lat_deg": 0.0,
                    "rotor_diameter_m": 100.0,
                },
            ],
        }
    )
    rep = evaluate_geo_site_screening(inp)
    assert rep.site_area_km2 == pytest.approx(4.84, rel=1e-6)
    checks = {c.turbine_id: c for c in rep.turbine_checks}
    assert checks["IN-HOLE"].inside_site_boundary is False
    assert checks["ON-HOLE-EDGE"].inside_site_boundary is True
    assert checks["ON-HOLE-EDGE"].distance_to_boundary_m == 0.0
    assert checks["ON-HOLE-EDGE"].boundary_setback_ok is False
    assert checks["PARCEL-2-OK"].passed is True


def test_hostile_inputs_and_governance_tampering_fail_closed() -> None:
    """Reject NaN/Inf, bool-as-number, unclosed/degenerate rings, caps, and governance tampering."""
    fixture, raw_bytes = load_geo_screening_fixture()
    base = yaml.safe_load(raw_bytes.decode("utf-8"))

    # 1. Non-bool / bool-as-float rejections
    with pytest.raises((ValidationError, ValueError), match="finite float"):
        bad = copy.deepcopy(base)
        bad["turbines"][0]["lon_deg"] = True
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="finite"):
        bad = copy.deepcopy(base)
        bad["turbines"][0]["lat_deg"] = float("nan")
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="integer"):
        bad = copy.deepcopy(base)
        bad["screening_rules"]["max_turbines"] = True
        GeoSiteScreeningInput.model_validate(bad)

    # 2. Unclosed ring, <4 ring vertices, bad coordinate pair, and out-of-range lon/lat
    with pytest.raises((ValidationError, ValueError), match="not closed"):
        GeoJsonPolygonGeometry.model_validate(
            {
                "type": "Polygon",
                "coordinates": [[[0.0, 0.0], [0.01, 0.0], [0.01, 0.01], [0.0, 0.01]]],
            }
        )

    with pytest.raises((ValidationError, ValueError), match="at least 4 positions"):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [0.01, 0.0], [0.0, 0.0]]]}
        )

    with pytest.raises((ValidationError, ValueError), match=r"\[lon_deg, lat_deg\]"):
        GeoJsonPolygonGeometry.model_validate(
            {
                "type": "Polygon",
                "coordinates": [
                    [
                        [0.0, 0.0, 10.0],
                        [0.01, 0.0, 10.0],
                        [0.01, 0.01, 10.0],
                        [0.0, 0.0, 10.0],
                    ]
                ],
            }
        )

    with pytest.raises((ValidationError, ValueError), match="Longitude"):
        GeoJsonPolygonGeometry.model_validate(
            {
                "type": "Polygon",
                "coordinates": [
                    [[190.0, 0.0], [191.0, 0.0], [191.0, 1.0], [190.0, 0.0]]
                ],
            }
        )

    # 3. Degenerate zero-area collinear polygon
    with pytest.raises(ValueError, match="zero/degenerate area"):
        bad = copy.deepcopy(base)
        bad["site_boundary"] = {
            "type": "Polygon",
            "coordinates": [
                [[0.0, 0.0], [0.01, 0.01], [0.02, 0.02], [0.03, 0.03], [0.0, 0.0]]
            ],
        }
        evaluate_geo_site_screening(GeoSiteScreeningInput.model_validate(bad))

    # 4. Duplicate IDs, max_turbines cap, max_polygon_vertices cap, and projection span cap
    with pytest.raises((ValidationError, ValueError), match="Duplicate turbine_id"):
        bad = copy.deepcopy(base)
        bad["turbines"][1]["turbine_id"] = bad["turbines"][0]["turbine_id"]
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="exceeds max_turbines"):
        bad = copy.deepcopy(base)
        bad["screening_rules"]["max_turbines"] = 2
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises(
        (ValidationError, ValueError), match="exceeds max_polygon_vertices"
    ):
        bad = copy.deepcopy(base)
        bad["screening_rules"]["max_polygon_vertices"] = 6
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="max_projection_span_deg"):
        bad = copy.deepcopy(base)
        bad["screening_rules"]["max_projection_span_deg"] = 0.01
        GeoSiteScreeningInput.model_validate(bad)

    # 5. Prohibited vendor tokens and governance tampering
    with pytest.raises((ValidationError, ValueError), match="prohibited"):
        bad = copy.deepcopy(base)
        bad["description"] = "Derived from Solargis raster"
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="bankable=True"):
        bad = copy.deepcopy(base)
        bad["bankable"] = True
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="release_authorized=True"):
        bad = copy.deepcopy(base)
        bad["release_authorized"] = True
        GeoSiteScreeningInput.model_validate(bad)

    with pytest.raises((ValidationError, ValueError), match="synthetic_fixture=True"):
        bad = copy.deepcopy(base)
        bad["synthetic_fixture"] = False
        GeoSiteScreeningInput.model_validate(bad)

    report = evaluate_geo_site_screening(fixture, source_bytes=raw_bytes)
    rep_dict = report.model_dump()
    with pytest.raises((ValidationError, ValueError), match="hold_union"):
        tampered = copy.deepcopy(rep_dict)
        tampered["hold_union"] = []
        GeoSiteScreeningReport.model_validate(tampered)

    with pytest.raises((ValidationError, ValueError), match="bankable=True"):
        tampered = copy.deepcopy(rep_dict)
        tampered["bankable"] = True
        GeoSiteScreeningReport.model_validate(tampered)


def test_rule_and_candidate_boundary_validators_and_projection_helpers(
    tmp_path: Path,
) -> None:
    """Exercise remaining rule/candidate boundary validators and helper functions."""
    assert haversine_distance_m(0.0, 0.0, 0.0, 0.0, 6371008.8) == 0.0
    e_m, n_m = project_lonlat_to_enu_m(
        0.0, 0.0, origin_lon_deg=0.0, origin_lat_deg=0.0, earth_radius_m=6371008.8
    )
    assert (e_m, n_m) == (0.0, 0.0)

    for bad_rule in (
        {"min_crosswind_spacing_rotor_d": 0.0},
        {"min_downwind_spacing_rotor_d": 2.0, "min_crosswind_spacing_rotor_d": 3.0},
        {"boundary_setback_rotor_d": -0.1},
        {"exclusion_buffer_m": -1.0},
        {"max_terrain_slope_deg": 90.0},
        {"max_polygon_vertices": 3},
        {"max_turbines": 0},
        {"max_abs_latitude_deg": 90.0},
        {"max_projection_span_deg": 12.0},
        {"earth_radius_m": 0.0},
    ):
        with pytest.raises((ValidationError, ValueError)):
            _default_rules(**bad_rule)

    for bad_turb in (
        {
            "turbine_id": "   ",
            "lon_deg": 0.0,
            "lat_deg": 0.0,
            "rotor_diameter_m": 100.0,
        },
        {
            "turbine_id": "T1",
            "lon_deg": 0.0,
            "lat_deg": 95.0,
            "rotor_diameter_m": 100.0,
        },
        {"turbine_id": "T1", "lon_deg": 0.0, "lat_deg": 0.0, "rotor_diameter_m": 0.0},
        {
            "turbine_id": "T1",
            "lon_deg": 0.0,
            "lat_deg": 0.0,
            "rotor_diameter_m": 100.0,
            "hub_height_m": -5.0,
        },
        {
            "turbine_id": "T1",
            "lon_deg": 0.0,
            "lat_deg": 0.0,
            "rotor_diameter_m": 100.0,
            "slope_deg": -1.0,
        },
    ):
        with pytest.raises((ValidationError, ValueError)):
            TurbineCandidate.model_validate(bad_turb)

    with pytest.raises((ValidationError, ValueError)):
        ExclusionZoneSpec.model_validate(
            {
                "zone_id": "GRDC-ZONE",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[0.0, 0.0], [0.01, 0.0], [0.01, 0.01], [0.0, 0.01], [0.0, 0.0]]
                    ],
                },
            }
        )

    bad_yaml = tmp_path / "not_a_mapping.yaml"
    bad_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected top-level YAML mapping"):
        load_geo_screening_fixture(bad_yaml)


def test_self_intersecting_bowtie_and_foldback_rings_fail_closed() -> None:
    """Reject asymmetric non-zero-area bowties, shared vertices, and 180-deg fold-backs."""
    _, raw_bytes = load_geo_screening_fixture()
    base = yaml.safe_load(raw_bytes.decode("utf-8"))

    # 1. Asymmetric bowtie site boundary (non-zero signed area!)
    asymmetric_bowtie = [
        [0.0, 0.0],
        [0.04, 0.04],
        [0.04, 0.0],
        [0.0, 0.02],
        [0.0, 0.0],
    ]
    with pytest.raises((ValidationError, ValueError), match="self-intersecting"):
        bad = copy.deepcopy(base)
        bad["site_boundary"] = {"type": "Polygon", "coordinates": [asymmetric_bowtie]}
        GeoSiteScreeningInput.model_validate(bad)

    # 2. Asymmetric bowtie exclusion zone
    excl_bowtie = [
        [0.030, 0.020],
        [0.040, 0.032],
        [0.040, 0.020],
        [0.030, 0.026],
        [0.030, 0.020],
    ]
    with pytest.raises((ValidationError, ValueError), match="self-intersecting"):
        bad = copy.deepcopy(base)
        bad["exclusion_zones"][0]["geometry"] = {
            "type": "Polygon",
            "coordinates": [excl_bowtie],
        }
        GeoSiteScreeningInput.model_validate(bad)

    # 3. Repeated non-closing pinch vertex (figure-8 touching at [0.02, 0.02])
    pinch_ring = [
        [0.0, 0.0],
        [0.02, 0.0],
        [0.02, 0.02],
        [0.04, 0.02],
        [0.04, 0.04],
        [0.02, 0.02],
        [0.0, 0.02],
        [0.0, 0.0],
    ]
    with pytest.raises((ValidationError, ValueError), match="repeated vertex"):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [pinch_ring]}
        )

    # 4. Collinear 180-degree spike fold-back with non-zero triangle area
    spike_ring = [
        [0.0, 0.0],
        [0.03, 0.0],
        [0.04, 0.0],
        [0.02, 0.0],
        [0.02, 0.03],
        [0.0, 0.0],
    ]
    with pytest.raises((ValidationError, ValueError), match="fold-back"):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [spike_ring]}
        )

    # 5. Zero-length consecutive duplicate vertex
    dup_edge_ring = [
        [0.0, 0.0],
        [0.03, 0.0],
        [0.03, 0.0],
        [0.03, 0.03],
        [0.0, 0.0],
    ]
    with pytest.raises((ValidationError, ValueError), match="zero-length edge"):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [dup_edge_ring]}
        )


def test_invalid_holes_and_overlapping_multipolygons_fail_closed() -> None:
    """Enforce RFC 7946 §3.1.6 hole containment/disjointness and MultiPolygon non-overlap."""
    ext = [[0.0, 0.0], [0.04, 0.0], [0.04, 0.04], [0.0, 0.04], [0.0, 0.0]]

    # 1. Hole completely outside exterior ring
    hole_outside = [
        [0.05, 0.01],
        [0.06, 0.01],
        [0.06, 0.02],
        [0.05, 0.02],
        [0.05, 0.01],
    ]
    with pytest.raises((ValidationError, ValueError), match="outside exterior ring"):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [ext, hole_outside]}
        )

    # 2. Hole crossing exterior ring edge
    hole_crossing = [
        [0.03, 0.01],
        [0.05, 0.01],
        [0.05, 0.02],
        [0.03, 0.02],
        [0.03, 0.01],
    ]
    with pytest.raises(
        (ValidationError, ValueError), match="intersects or touches exterior ring"
    ):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [ext, hole_crossing]}
        )

    # 3. Overlapping sibling holes (crossing edges)
    hole_a = [[0.01, 0.01], [0.025, 0.01], [0.025, 0.025], [0.01, 0.025], [0.01, 0.01]]
    hole_b_cross = [
        [0.02, 0.015],
        [0.035, 0.015],
        [0.035, 0.03],
        [0.02, 0.03],
        [0.02, 0.015],
    ]
    with pytest.raises(
        (ValidationError, ValueError), match="holes 1 and 2 intersect or touch"
    ):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [ext, hole_a, hole_b_cross]}
        )

    # 4. Nested sibling holes (hole_inner strictly inside hole_a)
    hole_inner = [
        [0.012, 0.012],
        [0.020, 0.012],
        [0.020, 0.020],
        [0.012, 0.020],
        [0.012, 0.012],
    ]
    with pytest.raises(
        (ValidationError, ValueError), match="holes 1 and 2 overlap or are nested"
    ):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "Polygon", "coordinates": [ext, hole_a, hole_inner]}
        )

    # 5. Overlapping MultiPolygon components (crossing & nested)
    ext_cross = [
        [0.02, 0.02],
        [0.06, 0.02],
        [0.06, 0.06],
        [0.02, 0.06],
        [0.02, 0.02],
    ]
    with pytest.raises(
        (ValidationError, ValueError),
        match="MultiPolygon components 0 and 1 intersect or touch",
    ):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "MultiPolygon", "coordinates": [[ext], [ext_cross]]}
        )

    ext_nested = [
        [0.01, 0.01],
        [0.02, 0.01],
        [0.02, 0.02],
        [0.01, 0.02],
        [0.01, 0.01],
    ]
    with pytest.raises(
        (ValidationError, ValueError), match="MultiPolygon components 0 and 1 overlap"
    ):
        GeoJsonPolygonGeometry.model_validate(
            {"type": "MultiPolygon", "coordinates": [[ext], [ext_nested]]}
        )


def test_dos_caps_file_size_and_yaml_alias_bomb_fail_closed(tmp_path: Path) -> None:
    """Enforce hard upper DoS caps, 10 MB file-size ceiling, and YAML anchor/alias block."""
    with pytest.raises((ValidationError, ValueError), match="max_turbines"):
        _default_rules(max_turbines=10_000_000)

    with pytest.raises((ValidationError, ValueError), match="max_polygon_vertices"):
        _default_rules(max_polygon_vertices=10_000_000)

    # YAML billion-laughs anchor/alias bomb rejected in O(1) at compose time
    alias_bomb = tmp_path / "alias_bomb.yaml"
    alias_bomb.write_text(
        "a: &a [1, 1, 1, 1, 1]\n"
        "b: &b [*a, *a, *a, *a, *a]\n"
        "c: &c [*b, *b, *b, *b, *b]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="YAML anchors"):
        load_geo_screening_fixture(alias_bomb)

    bare_alias = tmp_path / "bare_alias.yaml"
    bare_alias.write_text("site_boundary: *undefined_anchor\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML aliases"):
        load_geo_screening_fixture(bare_alias)

    # Oversized (>10 MB) fixture rejected before read_bytes / YAML parse
    huge_yaml = tmp_path / "oversized_fixture.yaml"
    with huge_yaml.open("wb") as fh:
        fh.seek(10_000_001)
        fh.write(b"\n")
    with pytest.raises(ValueError, match="exceeds limit"):
        load_geo_screening_fixture(huge_yaml)


def test_symmetric_provenance_and_strict_hex_sha256_validation() -> None:
    """Enforce bidirectional synthetic_fixture <-> data_classification and ^[0-9a-f]{64}$."""
    fixture, raw_bytes = load_geo_screening_fixture()
    base = yaml.safe_load(raw_bytes.decode("utf-8"))

    # USER_SUPPLIED_SCREENING_GEOMETRY cannot claim synthetic_fixture=True
    with pytest.raises((ValidationError, ValueError), match="incompatible"):
        bad = copy.deepcopy(base)
        bad["data_classification"] = "USER_SUPPLIED_SCREENING_GEOMETRY"
        bad["synthetic_fixture"] = True
        GeoSiteScreeningInput.model_validate(bad)

    report = evaluate_geo_site_screening(fixture, source_bytes=raw_bytes)
    rep_dict = report.model_dump()

    with pytest.raises((ValidationError, ValueError), match="incompatible"):
        tampered = copy.deepcopy(rep_dict)
        tampered["data_classification"] = "USER_SUPPLIED_SCREENING_GEOMETRY"
        tampered["synthetic_fixture"] = True
        GeoSiteScreeningReport.model_validate(tampered)

    for bad_sha in ("A" * 64, "z" * 64, "deadbeef"):
        with pytest.raises(
            (ValidationError, ValueError), match="lowercase 64-character"
        ):
            tampered = copy.deepcopy(rep_dict)
            tampered["fixture_sha256"] = bad_sha
            GeoSiteScreeningReport.model_validate(tampered)
