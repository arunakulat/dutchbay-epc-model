"""Tests for analytics.gis.visual_emitter (DBPL-02 plates & VIS-01 catalogue)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from analytics.gis.visual_emitter import (
    GisCorridorWaypoint,
    GisPadPoint,
    GisVisualBundleReceipt,
    GisVisualEmitSpec,
    emit_gis_visual_plates,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.reports.visual_augmentation import Catalogue

_EXPECTED_KEYS = {
    "pad_layout_and_jetty",
    "pywake_deficit_map",
    "transmission_corridor_map",
    "safety_and_buffer_map",
}
_CONFIG_DIGEST = "a" * 64


def _sample_spec(
    *,
    with_wake: bool = True,
    with_aep: bool = True,
    with_corridor: bool = True,
    config_sha256: str | None = None,
    width_px: int = 2007,
    height_px: int = 1122,
    dpi: int = 300,
    safety_radius_m: float = 253.0,
) -> GisVisualEmitSpec:
    pads = (
        GisPadPoint(
            pad_id="P1",
            entity="Entity Alpha",
            lat_deg=12.100,
            lon_deg=45.100,
            wake_loss_pct=4.2 if with_wake else None,
            net_aep_gwh=31.5 if with_aep else None,
        ),
        GisPadPoint(
            pad_id="P2",
            entity="Entity Alpha",
            lat_deg=12.110,
            lon_deg=45.112,
            wake_loss_pct=7.8 if with_wake else None,
            net_aep_gwh=29.1 if with_aep else None,
        ),
        GisPadPoint(
            pad_id="P3",
            entity="Entity Beta",
            lat_deg=12.120,
            lon_deg=45.104,
            wake_loss_pct=5.5 if with_wake else None,
            net_aep_gwh=30.4 if with_aep else None,
        ),
    )
    corridor = (
        (
            GisCorridorWaypoint(name="Substation A", lat_deg=12.105, lon_deg=45.095),
            GisCorridorWaypoint(name="Junction B", lat_deg=12.115, lon_deg=45.118),
            GisCorridorWaypoint(name="Grid Tie C", lat_deg=12.128, lon_deg=45.125),
        )
        if with_corridor
        else ()
    )
    return GisVisualEmitSpec(
        scenario_name="synthetic_site_01",
        pads=pads,
        jetty_lat_deg=12.095,
        jetty_lon_deg=45.092,
        corridor_waypoints=corridor,
        safety_radius_m=safety_radius_m,
        width_px=width_px,
        height_px=height_px,
        dpi=dpi,
        config_sha256=config_sha256,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_emit_four_plates_catalogue_and_manifest(tmp_path: Path) -> None:
    out_dir = tmp_path / "bundle"
    spec = _sample_spec(config_sha256=_CONFIG_DIGEST)
    receipt = emit_gis_visual_plates(spec, out_dir)

    assert isinstance(receipt, GisVisualBundleReceipt)
    assert receipt.schema_id == "dutchbay.gis.visual_bundle.v1"
    assert receipt.hold_union == HOLD_UNION
    assert receipt.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert receipt.release_authorized is False
    assert set(receipt.plate_paths) == _EXPECTED_KEYS
    assert set(receipt.plate_sha256) == _EXPECTED_KEYS
    assert set(receipt.plate_dimensions_px) == _EXPECTED_KEYS

    for key in _EXPECTED_KEYS:
        plate_path = Path(receipt.plate_paths[key])
        assert plate_path.is_file()
        assert plate_path.stat().st_size > 0
        assert _sha256(plate_path) == receipt.plate_sha256[key]
        assert receipt.plate_dimensions_px[key] == (2007, 1122)
        with Image.open(plate_path) as img:
            assert img.format == "PNG"
            assert img.mode == "RGB"
            assert img.size == (2007, 1122)
            dpi_x, dpi_y = img.info["dpi"]
            assert round(dpi_x) == 300
            assert round(dpi_y) == 300

    catalogue_path = Path(receipt.catalogue_path)
    assert catalogue_path.name == "admitted-gis-catalogue.json"
    assert _sha256(catalogue_path) == receipt.catalogue_sha256

    catalogue_raw = catalogue_path.read_text(encoding="utf-8")
    catalogue = Catalogue.model_validate_json(catalogue_raw)
    assert catalogue.schema_version == "1.0"
    assert len(catalogue.assets) == 4
    for asset in catalogue.assets:
        assert asset.kind == "evidence_map"
        assert asset.admission == "candidate"
        assert asset.visual_review == "unreviewed"
        assert asset.reviewed_asset_sha256 is None
        assert asset.rights == "unknown"
        assert asset.confidentiality == "private"
        assert asset.sensitivity == "unknown"
        assert asset.applicability == "current"
        assert asset.config_sha256 == _CONFIG_DIGEST
        assert asset.source_id == "analytics.gis.visual_emitter"
        assert asset.source_version == "1.0"
        assert asset.original == asset.asset
        assert _sha256(out_dir / asset.asset.path) == asset.asset.sha256

    manifest_path = Path(receipt.manifest_path)
    assert manifest_path.name == "MANIFEST.sha256"
    assert _sha256(manifest_path) == receipt.manifest_sha256
    manifest_lines = manifest_path.read_text(encoding="utf-8").splitlines()
    assert len(manifest_lines) == 5
    seen_files: set[str] = set()
    for line in manifest_lines:
        digest, name = line.split("  ", maxsplit=1)
        assert len(digest) == 64
        assert _sha256(out_dir / name) == digest
        seen_files.add(name)
    assert seen_files == {
        "admitted-gis-catalogue.json",
        "pad_layout_and_jetty.png",
        "pywake_deficit_map.png",
        "safety_and_buffer_map.png",
        "transmission_corridor_map.png",
    }


def test_emit_is_byte_deterministic(tmp_path: Path) -> None:
    spec = _sample_spec()
    receipt_a = emit_gis_visual_plates(spec, tmp_path / "run_a")
    receipt_b = emit_gis_visual_plates(spec, tmp_path / "run_b")

    assert receipt_a.plate_sha256 == receipt_b.plate_sha256
    assert receipt_a.catalogue_sha256 == receipt_b.catalogue_sha256
    assert receipt_a.manifest_sha256 == receipt_b.manifest_sha256

    cat = json.loads(Path(receipt_a.catalogue_path).read_text(encoding="utf-8"))
    for asset in cat["assets"]:
        assert asset["applicability"] == "illustrative"
        assert asset["config_sha256"] is None


def test_emit_handles_missing_wake_aep_and_corridor(tmp_path: Path) -> None:
    spec = _sample_spec(with_wake=False, with_aep=False, with_corridor=False)
    receipt = emit_gis_visual_plates(spec, tmp_path / "sparse")
    for key in _EXPECTED_KEYS:
        assert Path(receipt.plate_paths[key]).stat().st_size > 0
        assert receipt.plate_dimensions_px[key] == (2007, 1122)


def test_emit_handles_partial_metrics_and_single_waypoint(tmp_path: Path) -> None:
    spec = GisVisualEmitSpec(
        scenario_name="partial_case",
        pads=(
            GisPadPoint(
                pad_id="P1",
                entity="Single Entity",
                lat_deg=12.10,
                lon_deg=45.10,
                wake_loss_pct=None,
                net_aep_gwh=25.0,
            ),
            GisPadPoint(
                pad_id="P2",
                entity="Single Entity",
                lat_deg=12.11,
                lon_deg=45.11,
                wake_loss_pct=None,
                net_aep_gwh=25.0,
            ),
        ),
        jetty_lat_deg=12.09,
        jetty_lon_deg=45.09,
        corridor_waypoints=(
            GisCorridorWaypoint(name="Only Point", lat_deg=12.12, lon_deg=45.12),
        ),
        width_px=1000,
        height_px=600,
        dpi=200,
    )
    receipt = emit_gis_visual_plates(spec, tmp_path / "partial")
    for key in _EXPECTED_KEYS:
        assert receipt.plate_dimensions_px[key] == (1000, 600)


def test_validation_rejects_hostile_and_invalid_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="at least one turbine pad"):
        GisVisualEmitSpec(
            scenario_name="empty",
            pads=(),
            jetty_lat_deg=12.0,
            jetty_lon_deg=45.0,
        )

    dup_pad = GisPadPoint(pad_id="P1", entity="E", lat_deg=12.0, lon_deg=45.0)
    with pytest.raises(ValidationError, match="Duplicate pad_id"):
        GisVisualEmitSpec(
            scenario_name="dup",
            pads=(dup_pad, dup_pad),
            jetty_lat_deg=12.0,
            jetty_lon_deg=45.0,
        )

    for bad_lat in (-90.1, 90.1, float("nan"), float("inf")):
        with pytest.raises(ValidationError, match="lat_deg"):
            GisPadPoint(pad_id="P1", entity="E", lat_deg=bad_lat, lon_deg=45.0)

    for bad_lon in (-180.1, 180.1, float("nan"), float("-inf")):
        with pytest.raises(ValidationError, match="lon_deg"):
            GisPadPoint(pad_id="P1", entity="E", lat_deg=12.0, lon_deg=bad_lon)

    for bad_wake in (-0.1, 100.1, float("nan")):
        with pytest.raises(ValidationError, match="wake_loss_pct"):
            GisPadPoint(
                pad_id="P1",
                entity="E",
                lat_deg=12.0,
                lon_deg=45.0,
                wake_loss_pct=bad_wake,
            )

    for bad_aep in (-1.0, float("inf")):
        with pytest.raises(ValidationError, match="net_aep_gwh"):
            GisPadPoint(
                pad_id="P1", entity="E", lat_deg=12.0, lon_deg=45.0, net_aep_gwh=bad_aep
            )

    for bad_radius in (0.0, -10.0, float("nan")):
        with pytest.raises(ValidationError, match="safety_radius_m"):
            _sample_spec(safety_radius_m=bad_radius)

    with pytest.raises(ValidationError, match="width_px"):
        _sample_spec(width_px=0)
    with pytest.raises(ValidationError, match="height_px"):
        _sample_spec(height_px=-5)
    with pytest.raises(ValidationError, match="dpi"):
        _sample_spec(dpi=0)
    with pytest.raises(ValidationError, match="max_image_pixels"):
        _sample_spec(width_px=5000, height_px=5000)
    with pytest.raises(ValidationError, match="config_sha256"):
        _sample_spec(config_sha256="A" * 64)
    with pytest.raises(ValidationError, match="non-empty"):
        GisPadPoint(pad_id="   ", entity="E", lat_deg=12.0, lon_deg=45.0)
    with pytest.raises(ValidationError, match="non-empty"):
        GisCorridorWaypoint(name="", lat_deg=12.0, lon_deg=45.0)
    with pytest.raises(ValidationError):
        GisPadPoint(
            pad_id="P1",
            entity="E",
            lat_deg=12.0,
            lon_deg=45.0,
            unexpected_extra=123,  # type: ignore[call-arg]
        )

    spec = _sample_spec()
    with pytest.raises(ValueError, match="source_id"):
        emit_gis_visual_plates(spec, tmp_path / "bad_src", source_id="bad id!")
    with pytest.raises(ValueError, match="source_version"):
        emit_gis_visual_plates(spec, tmp_path / "bad_ver", source_version="  ")
    with pytest.raises(TypeError, match="GisVisualEmitSpec"):
        emit_gis_visual_plates({}, tmp_path / "bad_type")  # type: ignore[arg-type]

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlinked output_dir"):
        emit_gis_visual_plates(spec, link_dir)

    target_dir = tmp_path / "file_symlink"
    target_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    (target_dir / "pad_layout_and_jetty.png").symlink_to(secret)
    with pytest.raises(ValueError, match="symlinked output file"):
        emit_gis_visual_plates(spec, target_dir)
    assert secret.read_text(encoding="utf-8") == "keep"


def test_trailing_newline_prewrite_guards_and_bool_rejections(tmp_path: Path) -> None:
    """A2647-01: trailing newlines, sealed-file symlinks, dirs, and bools fail before writes."""
    with pytest.raises(ValidationError, match="config_sha256"):
        _sample_spec(config_sha256="a" * 64 + "\n")

    spec = _sample_spec()
    bad_src_dir = tmp_path / "trailing_nl_src"
    with pytest.raises(ValueError, match="source_id"):
        emit_gis_visual_plates(
            spec, bad_src_dir, source_id="analytics.gis.visual_emitter\n"
        )
    assert not bad_src_dir.exists()

    for sealed_name in ("admitted-gis-catalogue.json", "MANIFEST.sha256"):
        out = tmp_path / f"symlink_{sealed_name}"
        out.mkdir()
        target = tmp_path / f"keep_{sealed_name}"
        target.write_text("unchanged", encoding="utf-8")
        (out / sealed_name).symlink_to(target)
        with pytest.raises(ValueError, match="symlinked output file"):
            emit_gis_visual_plates(spec, out)
        assert [p.name for p in out.iterdir()] == [sealed_name]
        assert target.read_text(encoding="utf-8") == "unchanged"

    dir_collision = tmp_path / "dir_collision"
    dir_collision.mkdir()
    (dir_collision / "MANIFEST.sha256").mkdir()
    with pytest.raises(ValueError, match="directory output path"):
        emit_gis_visual_plates(spec, dir_collision)
    assert [p.name for p in dir_collision.iterdir()] == ["MANIFEST.sha256"]

    with pytest.raises(ValidationError):
        _sample_spec(width_px=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _sample_spec(height_px=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _sample_spec(dpi=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        GisPadPoint(
            pad_id="P1",
            entity="E",
            lat_deg=True,  # type: ignore[arg-type]
            lon_deg=45.0,
        )


def test_wake_only_subtitle_omits_net_aep_area_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1-D-02: wake-only plates must not claim marker area scales with net P50 yield."""
    import analytics.gis.visual_emitter as ve

    captured_subtitles: list[str] = []
    orig_prepare = ve._prepare_figure

    def _spy_prepare(*args: object, **kwargs: object) -> object:
        captured_subtitles.append(str(kwargs["subtitle"]))
        return orig_prepare(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ve, "_prepare_figure", _spy_prepare)
    wake_only = _sample_spec(with_wake=True, with_aep=False)
    receipt = emit_gis_visual_plates(wake_only, tmp_path / "wake_only")
    assert Path(receipt.plate_paths["pywake_deficit_map"]).is_file()
    wake_sub = captured_subtitles[1]
    assert wake_sub == (
        "Wake loss (%) encoded by monochromatic DBPL tint (net P50 yield not supplied)"
    )
    assert "marker area scales" not in wake_sub


def test_projection_scale_bar_and_post_aspect_placement() -> None:
    """C1-D-01: independent spherical oracle, scale-bar selection, and post-aspect anchor."""
    import math

    import analytics.gis.visual_emitter as ve

    earth_r_m = 6_371_000.0
    for radius_m, lat_deg in ((253.0, 12.0), (500.0, 45.0), (1000.0, 0.0)):
        dlon, dlat = ve._degree_offsets_for_metres(radius_m, lat_deg)
        expected_dlat = (radius_m / earth_r_m) * (180.0 / math.pi)
        expected_dlon = expected_dlat / math.cos(math.radians(lat_deg))
        assert dlat == pytest.approx(expected_dlat, rel=1e-12)
        assert dlon == pytest.approx(expected_dlon, rel=1e-12)

    dlon_eq, _ = ve._degree_offsets_for_metres(253.0, 0.0)
    dlon_hi, _ = ve._degree_offsets_for_metres(253.0, 60.0)
    assert dlon_hi == pytest.approx(2.0 * dlon_eq, rel=1e-12)

    # Tall latitude span forces apply_aspect() to widen xlim beyond raw bounds.
    bar_narrow = ve._choose_scale_bar_m(0.05, 12.0)
    bar_wide = ve._choose_scale_bar_m(0.50, 12.0)
    assert bar_wide > bar_narrow

    spec = GisVisualEmitSpec(
        scenario_name="tall_aspect",
        pads=(
            GisPadPoint(pad_id="P1", entity="E", lat_deg=12.00, lon_deg=45.000),
            GisPadPoint(pad_id="P2", entity="E", lat_deg=12.20, lon_deg=45.005),
        ),
        jetty_lat_deg=11.98,
        jetty_lon_deg=45.002,
    )
    deps = ve._load_plotting_deps()
    raw_bounds = ve._compute_bounds([45.000, 45.005, 45.002], [12.00, 12.20, 11.98])
    _fig, _canvas, ax = ve._prepare_figure(
        spec,
        figure_cls=deps[0],
        canvas_cls=deps[1],
        palette=deps[3],
        title="Aspect test",
        subtitle="Post-aspect scale bar check",
        mean_lat_deg=12.06,
        bounds=raw_bounds,
    )
    vis_x_min, vis_x_max = ax.get_xlim()
    vis_y_min, vis_y_max = ax.get_ylim()
    assert (vis_x_max - vis_x_min) > (raw_bounds[1] - raw_bounds[0])
    assert vis_y_min <= raw_bounds[2]
    assert vis_y_max >= raw_bounds[3]
    scale_line = ax.lines[0]
    x_start, x_end = scale_line.get_xdata()
    expected_x_end = vis_x_max - (vis_x_max - vis_x_min) * 0.04
    assert x_end == pytest.approx(expected_x_end, rel=1e-9)
    assert vis_x_min < x_start < x_end < vis_x_max
    expected_bar_m = ve._choose_scale_bar_m(vis_x_max - vis_x_min, 12.06)
    expected_dlon, _ = ve._degree_offsets_for_metres(expected_bar_m, 12.06)
    assert (x_end - x_start) == pytest.approx(expected_dlon, rel=1e-9)
