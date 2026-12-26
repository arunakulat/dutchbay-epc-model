"""Independent TEST-01 suite for generic inland GIS visual emission & verification (#2879)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import analytics.gis.visual_emitter as ve
from analytics.gis.visual_emitter import (
    GisCorridorWaypoint,
    GisPadPoint,
    GisVisualEmitSpec,
    emit_gis_visual_plates,
)
from app.reports.visual_provenance_verify import (
    VisualProvenanceError,
    verify_gis_visual_bundle,
)

_CONFIG_DIGEST = "b" * 64


def _inland_spec(
    *,
    jetty_lat_deg: float | None = None,
    jetty_lon_deg: float | None = None,
) -> GisVisualEmitSpec:
    return GisVisualEmitSpec(
        scenario_name="synthetic_high_plains_01",
        pads=(
            GisPadPoint(
                pad_id="WTG-01",
                entity="Project Co",
                lat_deg=41.210,
                lon_deg=-104.820,
                wake_loss_pct=3.5,
                net_aep_gwh=28.4,
            ),
            GisPadPoint(
                pad_id="WTG-02",
                entity="Project Co",
                lat_deg=41.222,
                lon_deg=-104.805,
                wake_loss_pct=6.1,
                net_aep_gwh=26.9,
            ),
            GisPadPoint(
                pad_id="WTG-03",
                entity="Phase B",
                lat_deg=41.235,
                lon_deg=-104.790,
                wake_loss_pct=4.8,
                net_aep_gwh=27.6,
            ),
        ),
        jetty_lat_deg=jetty_lat_deg,
        jetty_lon_deg=jetty_lon_deg,
        corridor_waypoints=(
            GisCorridorWaypoint(name="Collector Sub", lat_deg=41.215, lon_deg=-104.835),
            GisCorridorWaypoint(name="HV POI", lat_deg=41.240, lon_deg=-104.760),
        ),
        config_sha256=_CONFIG_DIGEST,
    )


def test_inland_scenario_omits_jetty_and_verifies_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[tuple[str, str]] = []
    orig_prepare = ve._prepare_figure

    def _spy_prepare(*args: object, **kwargs: object) -> object:
        captured.append((str(kwargs["title"]), str(kwargs["subtitle"])))
        return orig_prepare(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ve, "_prepare_figure", _spy_prepare)
    out_dir = tmp_path / "inland_bundle"
    receipt = emit_gis_visual_plates(_inland_spec(), out_dir)

    assert set(receipt.plate_paths) == {
        "pad_layout",
        "pywake_deficit_map",
        "transmission_corridor_map",
        "safety_and_buffer_map",
    }
    assert Path(receipt.plate_paths["pad_layout"]).name == "pad_layout.png"
    assert len(captured) == 4
    assert captured[0][0] == "Turbine pad layout"
    assert captured[0][1].endswith("| 3 declared pads")
    assert captured[2][1] == (
        "Ordered corridor polyline across 2 declared waypoints "
        "(turbine pads shown for spatial context)"
    )

    for title, subtitle in captured:
        for forbidden in ("jetty", "kalpitiya", "blue_whale"):
            assert forbidden not in title.lower()
            assert forbidden not in subtitle.lower()

    cat_text = Path(receipt.catalogue_path).read_text(encoding="utf-8")
    manifest_text = Path(receipt.manifest_path).read_text(encoding="utf-8")
    for text in (cat_text, manifest_text):
        lower = text.lower()
        assert "jetty" not in lower
        assert "kalpitiya" not in lower
        assert "blue_whale" not in lower

    v_receipt = verify_gis_visual_bundle(Path(receipt.manifest_path))
    assert v_receipt.manifest_sha256 == receipt.manifest_sha256
    assert v_receipt.catalogue_sha256 == receipt.catalogue_sha256
    assert v_receipt.asset_count == 4
    assert v_receipt.report_qa_required is True
    assert v_receipt.lender_acceptance_granted is False
    assert verify_gis_visual_bundle(out_dir) == v_receipt


def test_coastal_scenario_preserves_jetty_and_expands_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_bounds: list[tuple[float, float, float, float]] = []
    captured_titles: list[tuple[str, str]] = []
    orig_prepare = ve._prepare_figure

    def _spy_prepare(*args: object, **kwargs: object) -> object:
        captured_titles.append((str(kwargs["title"]), str(kwargs["subtitle"])))
        captured_bounds.append(kwargs["bounds"])  # type: ignore[arg-type]
        return orig_prepare(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ve, "_prepare_figure", _spy_prepare)
    inland_dir = tmp_path / "inland"
    coastal_dir = tmp_path / "coastal"
    emit_gis_visual_plates(_inland_spec(), inland_dir)
    inland_pad_bounds = captured_bounds[0]

    captured_bounds.clear()
    captured_titles.clear()
    coastal_receipt = emit_gis_visual_plates(
        _inland_spec(jetty_lat_deg=41.150, jetty_lon_deg=-104.900), coastal_dir
    )
    coastal_pad_bounds = captured_bounds[0]

    assert "pad_layout_and_jetty" in coastal_receipt.plate_paths
    assert captured_titles[0][0] == "Turbine pad layout and jetty access"
    assert "jetty reference" in captured_titles[0][1]
    assert "and jetty shown" in captured_titles[2][1]
    # Jetty lies southwest of all pads, so coastal bounds strictly expand west and south.
    assert coastal_pad_bounds[0] < inland_pad_bounds[0]
    assert coastal_pad_bounds[2] < inland_pad_bounds[2]
    assert (
        verify_gis_visual_bundle(Path(coastal_receipt.manifest_path)).asset_count == 4
    )


def test_partial_jetty_and_invalid_coords_fail_closed() -> None:
    with pytest.raises(ValidationError, match="both be provided or both be omitted"):
        _inland_spec(jetty_lat_deg=41.200, jetty_lon_deg=None)

    with pytest.raises(ValidationError, match="both be provided or both be omitted"):
        _inland_spec(jetty_lat_deg=None, jetty_lon_deg=-104.800)

    for bad_lat in (-91.0, 91.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError, match="lat_deg"):
            _inland_spec(jetty_lat_deg=bad_lat, jetty_lon_deg=-104.800)

    for bad_lon in (-181.0, 181.0, float("nan"), float("-inf")):
        with pytest.raises(ValidationError, match="lon_deg"):
            _inland_spec(jetty_lat_deg=41.200, jetty_lon_deg=bad_lon)

    with pytest.raises(ValidationError):
        _inland_spec(jetty_lat_deg=True, jetty_lon_deg=-104.800)  # type: ignore[arg-type]


def test_verify_gis_visual_bundle_rejects_tampering_and_is_auto_invoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "tamper"
    receipt = emit_gis_visual_plates(_inland_spec(), out_dir)
    manifest_path = Path(receipt.manifest_path)

    # Extra orphan file fails closed.
    orphan = out_dir / "unlisted.txt"
    orphan.write_text("stray", encoding="utf-8")
    with pytest.raises(VisualProvenanceError, match="inventory mismatch"):
        verify_gis_visual_bundle(manifest_path)
    orphan.unlink()

    # Tampered PNG byte fails closed.
    pad_png = Path(receipt.plate_paths["pad_layout"])
    orig_bytes = pad_png.read_bytes()
    pad_png.write_bytes(orig_bytes + b"\x00")
    with pytest.raises(VisualProvenanceError, match="SHA-256 mismatch"):
        verify_gis_visual_bundle(manifest_path)
    pad_png.write_bytes(orig_bytes)

    # Symlinked manifest path fails closed.
    link_manifest = tmp_path / "MANIFEST.sha256"
    link_manifest.symlink_to(manifest_path)
    with pytest.raises(VisualProvenanceError, match="symlink"):
        verify_gis_visual_bundle(link_manifest)

    # Duplicate JSON key inside catalogue fails closed even if manifest hash updated.
    cat_path = Path(receipt.catalogue_path)
    orig_cat = cat_path.read_text(encoding="utf-8")
    dup_cat = '{"schema_version": "1.0", ' + orig_cat.lstrip("{")
    cat_path.write_text(dup_cat, encoding="utf-8")
    lines = []
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", maxsplit=1)
        if name == cat_path.name:
            import hashlib

            digest = hashlib.sha256(cat_path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {name}")
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(VisualProvenanceError, match="duplicate JSON key"):
        verify_gis_visual_bundle(manifest_path)

    # Confirm invalid JSON is caught cleanly even with a direct call check above.
    assert json.loads(orig_cat)["schema_version"] == "1.0"

    # Confirm emit_gis_visual_plates propagates post-emission verification failure.
    import app.reports.visual_provenance_verify as vpv

    def _boom(*args: object, **kwargs: object) -> None:
        raise VisualProvenanceError("injected verifier failure")

    monkeypatch.setattr(vpv, "verify_gis_visual_bundle", _boom)
    with pytest.raises(VisualProvenanceError, match="injected verifier failure"):
        emit_gis_visual_plates(_inland_spec(), tmp_path / "auto_verify_fail")
