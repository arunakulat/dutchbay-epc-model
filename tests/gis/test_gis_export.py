"""End-to-end GIS export with an injected synthetic source (no network). Issue #20."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("rasterio")  # the writer needs the [gis] extra

from analytics.gis.gis_export import default_era5_source, run_gis_export  # noqa: E402
from wind_resource.era5_grid import CellResult, GridSpec  # noqa: E402


def _synthetic_source(spec: GridSpec):
    """Stand-in for the live ERA5 fetch: a smooth west→east gradient per cell."""
    west = spec.center_lon - spec.span_deg / 2.0
    return [
        CellResult(lat, lon, 7.0 + (lon - west) * 1.5, 0.30, 17.5)
        for lat, lon in spec.cell_centers()
    ]


def _cfg(tmp_path):
    out = tmp_path / "gis"
    return {
        "crs": "EPSG:4326",
        "out_dir": str(out),
        "manifest_path": str(out / "DataLake_Manifest_All.json"),
        "center_lat": 8.27,
        "center_lon": 79.75,
        "grids": [
            {"name": "coarse", "n": 3, "cell_deg": 0.25, "mode": "native"},
            {
                "name": "fine",
                "n": 3,
                "cell_deg": 0.05,
                "mode": "interpolated",
                "source": "coarse",
            },
        ],
    }


def test_run_gis_export_writes_coarse_and_fine(tmp_path):
    import rasterio

    summary = run_gis_export(_cfg(tmp_path), source=_synthetic_source)
    assert set(summary["grids"]) == {"coarse", "fine"}

    out_dir = Path(summary["grids"]["coarse"]["files"]["ws150_mean"]).parent
    assert len(sorted(out_dir.glob("*.tif"))) == 6  # 2 grids × 3 variables

    with rasterio.open(summary["grids"]["fine"]["files"]["ws150_mean"]) as src:
        assert src.crs.to_string() == "EPSG:4326"
        assert src.shape == (3, 3)

    doc = json.loads(Path(summary["manifest_path"]).read_text())
    names = {d["name"] for d in doc["datasets"]}
    assert names == {"DutchBay/GIS/coarse", "DutchBay/GIS/fine"}

    fine = next(d for d in doc["datasets"] if d["name"].endswith("fine"))
    assert fine["gis"]["resolution_deg"] == 0.05
    assert fine["provenance"]["method"] == "bilinear_downscale_of_injected"

    coarse = next(d for d in doc["datasets"] if d["name"].endswith("coarse"))
    assert coarse["gis"]["resolution_deg"] == 0.25
    assert coarse["provenance"]["method"] == "injected_native_point_sample"


def test_run_gis_export_manifest_idempotent(tmp_path):
    cfg = _cfg(tmp_path)
    run_gis_export(cfg, source=_synthetic_source)
    summary = run_gis_export(cfg, source=_synthetic_source)  # re-run
    doc = json.loads(Path(summary["manifest_path"]).read_text())
    assert len(doc["datasets"]) == 2  # no duplication
    # Re-run keeps exactly ONE representativeness verdict per grid — no accumulation.
    for d in doc["datasets"]:
        assert isinstance(d["spatial_representativeness"], dict)
        assert d["spatial_representativeness"]["assessed"] is True


# ── WIND-10 (#484): spatial representativeness wired into the export + manifest ──


def _representative_source(spec: GridSpec):
    """A gentle west→east gradient — within tolerance, so representative == True."""
    west = spec.center_lon - spec.span_deg / 2.0
    return [
        CellResult(lat, lon, 8.0 + (lon - west) * 0.2, 0.30, 17.5)
        for lat, lon in spec.cell_centers()
    ]


def _non_representative_source(spec: GridSpec):
    """A steep west→east gradient — the site cell is NOT representative (spread fires)."""
    west = spec.center_lon - spec.span_deg / 2.0
    return [
        CellResult(lat, lon, 5.0 + (lon - west) * 12.0, 0.33, 18.0)
        for lat, lon in spec.cell_centers()
    ]


def test_representative_neighbourhood_flows_to_summary_and_manifest(tmp_path):
    summary = run_gis_export(_cfg(tmp_path), source=_representative_source)

    # Attached to the returned per-grid summary (native + interpolated inherit).
    coarse_sr = summary["grids"]["coarse"]["spatial_representativeness"]
    assert coarse_sr["assessed"] is True
    assert coarse_sr["representative"] is True
    assert coarse_sr["grid"] == "coarse"
    # A fine grid carries its native source's verdict.
    assert summary["grids"]["fine"]["spatial_representativeness"]["grid"] == "coarse"

    # And to the DataLake manifest entry.
    doc = json.loads(Path(summary["manifest_path"]).read_text())
    coarse = next(d for d in doc["datasets"] if d["name"].endswith("coarse"))
    assert coarse["spatial_representativeness"]["assessed"] is True
    assert coarse["spatial_representativeness"]["representative"] is True


def test_non_representative_neighbourhood_is_flagged_in_manifest(tmp_path):
    summary = run_gis_export(_cfg(tmp_path), source=_non_representative_source)

    coarse_sr = summary["grids"]["coarse"]["spatial_representativeness"]
    assert coarse_sr["assessed"] is True
    assert coarse_sr["spread_pct"] > coarse_sr["spread_tol_pct"]
    assert coarse_sr["representative"] is False

    doc = json.loads(Path(summary["manifest_path"]).read_text())
    coarse = next(d for d in doc["datasets"] if d["name"].endswith("coarse"))
    assert coarse["spatial_representativeness"]["representative"] is False


def test_even_n_native_grid_records_explicit_unassessed(tmp_path):
    """An even-n native grid has no centre cell — explicit assessed:False, not a silent skip."""
    cfg = _cfg(tmp_path)
    cfg["grids"] = [{"name": "coarse", "n": 2, "cell_deg": 0.25, "mode": "native"}]
    summary = run_gis_export(cfg, source=_representative_source)

    sr = summary["grids"]["coarse"]["spatial_representativeness"]
    assert sr["assessed"] is False
    assert "even n=2" in sr["reason"]

    doc = json.loads(Path(summary["manifest_path"]).read_text())
    coarse = next(d for d in doc["datasets"] if d["name"].endswith("coarse"))
    assert coarse["spatial_representativeness"]["assessed"] is False


# ── ARCH-01 / CESSPIT: gis.era5 turbine/site identity is config-required ─────────

_VALID_ERA5 = {
    "start_year": 2020,
    "end_year": 2024,
    "hub_height_m": 150,
    "turbine_model": "iea_reference_10mw",
    "num_turbines": 15,
    "losses": {"availability_pct": 97.0},
}


def test_default_era5_source_builds_from_complete_block():
    """A complete gis.era5 block yields a usable source provider (no fetch yet)."""
    src = default_era5_source(dict(_VALID_ERA5))
    assert callable(src)


@pytest.mark.parametrize(
    "missing", ["hub_height_m", "turbine_model", "num_turbines", "losses"]
)
def test_default_era5_source_requires_turbine_identity(missing):
    """Omitting any turbine/site identity field must raise — no EN-171/23/150 fallback."""
    bad = {k: v for k, v in _VALID_ERA5.items() if k != missing}
    with pytest.raises(KeyError, match=missing):
        default_era5_source(bad)


@pytest.mark.parametrize("losses", [{}, {"availability": 97.0}])
def test_default_era5_source_refuses_unusable_losses_before_any_download(losses):
    """Empty or misnamed losses are refused when the source is built, not after a fetch."""
    with pytest.raises(ValueError, match="the wind losses"):
        default_era5_source({**_VALID_ERA5, "losses": losses})


@pytest.mark.parametrize(
    ("kind", "error", "message"),
    [
        ("duplicate", ValueError, "duplicate grid"),
        ("unknown", KeyError, "unknown native source"),
        ("non_native", KeyError, "unknown native source"),
        ("mode", ValueError, "mode must be"),
    ],
)
def test_invalid_grid_identity_preflight_has_no_side_effects(
    tmp_path, monkeypatch, kind, error, message
):
    from analytics.gis import gis_export

    cfg = _cfg(tmp_path)
    cfg.update(center_lat=0.0, center_lon=0.0)
    native, fine = cfg["grids"]
    if kind == "duplicate":
        cfg["grids"].append(dict(native, cell_deg=0.5))
    elif kind == "unknown":
        fine["source"] = "missing"
    elif kind == "non_native":
        cfg["grids"].append(dict(fine, name="finer", source="fine"))
    else:
        fine["mode"] = "typo"

    calls = []

    def source(spec):
        calls.append("fetch")
        return _synthetic_source(spec)

    def export(*args, **kwargs):
        calls.append("raster")
        return {}

    def manifest(*args, **kwargs):
        calls.append("manifest")
        return Path(cfg["manifest_path"])

    monkeypatch.setattr(gis_export, "export_grid_rasters", export)
    monkeypatch.setattr(gis_export, "build_manifest_entry", lambda **kwargs: {})
    monkeypatch.setattr(gis_export, "append_manifest", manifest)
    with pytest.raises(error, match=message):
        run_gis_export(cfg, source=source)
    assert calls == []
    assert not Path(cfg["out_dir"]).exists()


def test_grid_preflight_preserves_default_source_and_forward_reference(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.update(center_lat=0.0, center_lon=0.0)
    native, fine = cfg["grids"]
    del fine["source"]
    cfg["grids"] = [fine, native]
    calls = []

    def source(spec):
        calls.append(spec.name)
        return _synthetic_source(spec)

    summary = run_gis_export(cfg, source=source)
    assert calls == ["coarse"]
    assert list(summary["grids"]) == ["fine", "coarse"]
    assert len(list(Path(cfg["out_dir"]).glob("*.tif"))) == 6


@pytest.mark.parametrize(
    "crs",
    ["EPSG:32644", "EPSG:3857", "epsg:5234", "4326", 4326, None, ""],
)
def test_non_degree_crs_is_refused_before_any_side_effect(tmp_path, monkeypatch, crs):
    """#2248 increment A: degree bounds must never be labelled with another CRS."""
    from analytics.gis import gis_export

    cfg = _cfg(tmp_path)
    cfg["crs"] = crs
    calls = []

    def source(spec):
        calls.append("fetch")
        return _synthetic_source(spec)

    def no_live_provider(era5_cfg):
        calls.append("provider")
        return source

    monkeypatch.setattr(gis_export, "default_era5_source", no_live_provider)
    monkeypatch.setattr(
        gis_export, "export_grid_rasters", lambda *a, **k: calls.append("raster")
    )
    monkeypatch.setattr(
        gis_export, "append_manifest", lambda *a, **k: calls.append("manifest")
    )
    with pytest.raises(ValueError, match="not supported by the GIS export"):
        run_gis_export(cfg)  # default provider path: must not even be built
    with pytest.raises(ValueError, match="not supported by the GIS export"):
        run_gis_export(cfg, source=source)
    assert calls == []
    assert not Path(cfg["out_dir"]).exists()


@pytest.mark.parametrize("crs", ["EPSG:4326", " epsg:4326 ", None])
def test_degree_crs_and_default_are_accepted(tmp_path, crs):
    import rasterio

    cfg = _cfg(tmp_path)
    if crs is None:
        del cfg["crs"]
    else:
        cfg["crs"] = crs
    summary = run_gis_export(cfg, source=_synthetic_source)
    with rasterio.open(summary["grids"]["coarse"]["files"]["ws150_mean"]) as src:
        assert src.crs.to_string() == "EPSG:4326"
    doc = json.loads(Path(summary["manifest_path"]).read_text())
    assert {d["gis"]["crs"] for d in doc["datasets"]} == {"EPSG:4326"}


@pytest.mark.parametrize("reverse", [False, True])
def test_invalid_fine_footprint_fails_before_provider_or_writes(
    tmp_path, monkeypatch, reverse
):
    from analytics.gis import gis_export

    cfg = _cfg(tmp_path)
    native, fine = cfg["grids"]
    fine["cell_deg"] = native["cell_deg"] * 2
    if reverse:
        cfg["grids"] = [fine, native]
    calls = []

    def provider(*args, **kwargs):
        calls.append("provider")
        return _synthetic_source

    def source(spec):
        calls.append("fetch")
        return _synthetic_source(spec)

    monkeypatch.setattr(gis_export, "default_era5_source", provider)
    monkeypatch.setattr(
        gis_export, "export_grid_rasters", lambda *a, **k: calls.append("raster")
    )
    monkeypatch.setattr(
        gis_export, "append_manifest", lambda *a, **k: calls.append("manifest")
    )
    with pytest.raises(ValueError, match="footprint lies outside"):
        run_gis_export(cfg)
    with pytest.raises(ValueError, match="footprint lies outside"):
        run_gis_export(cfg, source=source)
    assert calls == []
    assert not Path(cfg["out_dir"]).exists()


def test_same_footprint_fine_grid_discloses_edge_policy(tmp_path):
    cfg = _cfg(tmp_path)
    native, fine = cfg["grids"]
    fine["n"] = 6
    fine["cell_deg"] = native["cell_deg"] / 2
    summary = run_gis_export(cfg, source=_synthetic_source)
    manifest = json.loads(Path(summary["manifest_path"]).read_text())
    entry = next(d for d in manifest["datasets"] if d["name"] == "DutchBay/GIS/fine")
    assert (
        entry["provenance"]["edge_policy"]
        == "clamp_to_cell_center_hull_within_source_footprint"
    )


# ── #2248 increment C: native cell-result identity before any artifact ──────────


def _read_band(path):
    import rasterio

    with rasterio.open(path) as src:
        return src.read(1)


def test_reordered_native_results_write_the_same_rasters(tmp_path):
    """A provider that returns the right cells in another order maps by coordinate."""
    ordered = run_gis_export(_cfg(tmp_path / "a"), source=_synthetic_source)
    shuffled = run_gis_export(
        _cfg(tmp_path / "b"),
        source=lambda spec: list(reversed(_synthetic_source(spec))),
    )
    for grid in ("coarse", "fine"):  # native and interpolated paths
        for var, path in ordered["grids"][grid]["files"].items():
            np.testing.assert_array_equal(
                _read_band(path), _read_band(shuffled["grids"][grid]["files"][var])
            )
    assert (
        shuffled["grids"]["coarse"]["spatial_representativeness"]
        == ordered["grids"]["coarse"]["spatial_representativeness"]
    )


def _swapped(spec):
    return [
        CellResult(c.lon, c.lat, c.ws150_mean, c.capacity_factor, c.aep_per_turbine_gwh)
        for c in _synthetic_source(spec)
    ]


def _shifted(spec):
    return [
        CellResult(c.lat - spec.cell_deg / 2, c.lon, c.ws150_mean, 0.30, 17.5)
        for c in _synthetic_source(spec)
    ]


def _duplicated(spec):
    cells = _synthetic_source(spec)
    return cells[:-1] + cells[:1]


def _non_finite(spec):
    cells = _synthetic_source(spec)
    c = cells[4]
    cells[4] = CellResult(c.lat, c.lon, float("nan"), 0.30, 17.5)
    return cells


def _all_at_origin(spec):
    # The shape the pre-#2248 assembly accepted: right count, no real coordinates.
    return [CellResult(0.0, 0.0, 8.0, 0.30, 17.5) for _ in spec.cell_centers()]


@pytest.mark.parametrize(
    ("bad_source", "message"),
    [
        (_swapped, "not a requested cell centre"),
        (_shifted, "not a requested cell centre"),
        (_duplicated, "more than one result"),
        (lambda spec: _synthetic_source(spec)[:-1], "expected 9 cell results"),
        (lambda spec: _synthetic_source(spec) * 2, "expected 9 cell results"),
        (_non_finite, "ws150_mean"),
        (_all_at_origin, "not a requested cell centre"),
    ],
    ids=["swapped", "shifted", "duplicate", "missing", "extra", "nan", "origin"],
)
def test_hostile_native_results_fail_before_any_artifact(
    tmp_path, monkeypatch, bad_source, message
):
    """Every native grid is validated before the first raster or manifest write.

    The hostile grid is the SECOND native grid, so a good first grid must not be
    written either.
    """
    from analytics.gis import gis_export

    cfg = _cfg(tmp_path)
    cfg["grids"].append({"name": "wide", "n": 3, "cell_deg": 0.5, "mode": "native"})
    calls = []

    def source(spec):
        calls.append(f"fetch:{spec.name}")
        return bad_source(spec) if spec.name == "wide" else _synthetic_source(spec)

    monkeypatch.setattr(
        gis_export, "export_grid_rasters", lambda *a, **k: calls.append("raster")
    )
    monkeypatch.setattr(
        gis_export, "append_manifest", lambda *a, **k: calls.append("manifest")
    )
    with pytest.raises(ValueError, match=message):
        run_gis_export(cfg, source=source)
    assert calls == ["fetch:coarse", "fetch:wide"]
    assert not Path(cfg["out_dir"]).exists()


def test_provider_provenance_and_artifact_population(tmp_path):
    import rasterio

    cfg = _cfg(tmp_path)
    # Injected callbacks cannot obtain ERA5 provenance by supplying an ERA5 block.
    cfg["era5"] = dict(_VALID_ERA5)
    summary = run_gis_export(cfg, source=_synthetic_source)
    doc = json.loads(Path(summary["manifest_path"]).read_text())
    for entry in doc["datasets"]:
        grid = summary["grids"][entry["name"].split("/")[-1]]
        prov = grid["provenance"]
        assert prov == entry["provenance"]
        assert prov["provider_route"] == "injected"
        assert prov["origin_status"] == "not_authenticated"
        assert "era5" not in prov["method"]
        assert set(entry["artifacts"]) == set(entry["variables"]) == set(entry["files"])
        assert grid["artifacts"] == entry["artifacts"]
        for var, name in entry["files"].items():
            path = Path(name)
            sidecar = Path(f"{path}.prov.json")
            assert json.loads(sidecar.read_text()) == {**prov, "variable": var}
            assert entry["artifacts"][var] == {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "provenance_sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest(),
            }
            with rasterio.open(path) as raster:
                assert raster.tags()["variable"] == var
                assert (
                    raster.tags()["source_population_sha256"]
                    == prov["source_population_sha256"]
                )
    coarse, fine = [summary["grids"][n]["provenance"] for n in ("coarse", "fine")]
    assert coarse["source_population_sha256"] == fine["source_population_sha256"]
    assert coarse["source_request_sha256"] == fine["source_request_sha256"]
    assert coarse["grid_spec_sha256"] != fine["grid_spec_sha256"]


def test_default_request_route_is_not_source_authentication(tmp_path, monkeypatch):
    from analytics.gis import gis_export

    calls = []

    def fetch(spec, request):
        calls.append((spec.name, request.start_year, request.hub_height_m))
        return _synthetic_source(spec)

    monkeypatch.setattr(gis_export, "fetch_cell_results", fetch)
    cfg = _cfg(tmp_path)
    cfg["era5"] = dict(_VALID_ERA5)
    first = run_gis_export(cfg)
    prov = first["grids"]["coarse"]["provenance"]
    assert calls == [("coarse", 2020, 150)]
    assert prov["provider_route"] == "default_era5_request"
    assert prov["origin_status"] == "not_authenticated"
    assert prov["method"] == "era5_request_native_point_sample"
    assert (
        first["grids"]["fine"]["provenance"]["method"]
        == "bilinear_downscale_of_era5_request"
    )
    cfg["era5"]["hub_height_m"] = 130
    second = run_gis_export(cfg)
    newer = second["grids"]["coarse"]["provenance"]
    assert newer["source_request_sha256"] != prov["source_request_sha256"]
    assert newer["source_population_sha256"] == prov["source_population_sha256"]


def test_native_population_digest_tracks_values_not_provider_order(tmp_path):
    first = run_gis_export(_cfg(tmp_path / "a"), source=_synthetic_source)
    reversed_result = run_gis_export(
        _cfg(tmp_path / "b"),
        source=lambda spec: list(reversed(_synthetic_source(spec))),
    )
    different = run_gis_export(_cfg(tmp_path / "c"), source=_representative_source)

    def prov(result):
        return result["grids"]["coarse"]["provenance"]

    assert (
        prov(first)["source_population_sha256"]
        == prov(reversed_result)["source_population_sha256"]
    )
    assert (
        prov(first)["source_population_sha256"]
        != prov(different)["source_population_sha256"]
    )
    assert (
        prov(first)["source_request_sha256"] == prov(different)["source_request_sha256"]
    )


@pytest.mark.parametrize(
    "damage", ["missing", "extra", "path", "sidecar", "value", "tag"]
)
def test_bad_output_population_refused_before_manifest(tmp_path, monkeypatch, damage):
    import rasterio

    from analytics.gis import gis_export

    original = gis_export.export_grid_rasters
    cfg = _cfg(tmp_path)
    manifest = Path(cfg["manifest_path"])

    def damaged(*args, **kwargs):
        paths = original(*args, **kwargs)
        if kwargs["prefix"].endswith("fine"):
            var = "capacity_factor"
            p = Path(paths[var])
            if damage == "missing":
                del paths[var]
            elif damage == "extra":
                paths["extra"] = str(p)
            elif damage == "path":
                paths[var] = paths["ws150_mean"]
            elif damage == "sidecar":
                Path(f"{p}.prov.json").write_text("{}")
            elif damage == "value":
                with rasterio.open(p, "r+") as raster:
                    raster.write(np.zeros(raster.shape, dtype="float32"), 1)
            else:
                with rasterio.open(p, "r+") as raster:
                    raster.update_tags(variable="wrong")
        return paths

    monkeypatch.setattr(gis_export, "export_grid_rasters", damaged)
    with pytest.raises(ValueError, match="GIS raster"):
        run_gis_export(cfg, source=_synthetic_source)
    assert not manifest.exists()


def test_manifest_keeps_unrelated_datasets_and_replaces_same_names(tmp_path):
    cfg = _cfg(tmp_path)
    path = Path(cfg["manifest_path"])
    path.parent.mkdir(parents=True)
    existing = {"name": "unrelated", "opaque": [1, 2]}
    path.write_text(
        json.dumps({"schema": "DataLake_Manifest_All", "datasets": [existing]})
    )
    run_gis_export(cfg, source=_synthetic_source)
    result = run_gis_export(cfg, source=_representative_source)
    doc = json.loads(path.read_text())
    assert doc["datasets"][0] == existing
    assert len(doc["datasets"]) == 3
    for entry in doc["datasets"][1:]:
        assert (
            entry["artifacts"]
            == result["grids"][entry["name"].split("/")[-1]]["artifacts"]
        )


@pytest.mark.parametrize("kind", ["casefold", "manifest", "unsafe_name"])
def test_output_population_alias_preflight(tmp_path, kind):
    cfg = _cfg(tmp_path)
    if kind == "casefold":
        cfg["grids"].append({**cfg["grids"][0], "name": "COARSE"})
    elif kind == "manifest":
        cfg["manifest_path"] = str(
            Path(cfg["out_dir"]) / "dutchbay_coarse_ws150_mean.tif"
        )
    else:
        cfg["grids"][0]["name"] = "unsafe/name"
        cfg["grids"] = cfg["grids"][:1]
    calls = []
    with pytest.raises(ValueError, match="collision|invalid GIS grid name"):
        run_gis_export(cfg, source=lambda spec: calls.append(spec))
    assert calls == []
    assert not Path(cfg["out_dir"]).exists()


@pytest.mark.parametrize("leaf", ["raster", "sidecar", "manifest", "hardlink"])
def test_existing_output_alias_preserves_target_before_fetch(tmp_path, leaf):
    cfg = _cfg(tmp_path)
    out = Path(cfg["out_dir"])
    out.mkdir()
    target = tmp_path / "sentinel"
    target.write_bytes(b"synthetic sentinel")
    path = out / "dutchbay_coarse_ws150_mean.tif"
    if leaf == "sidecar":
        path = Path(f"{path}.prov.json")
    elif leaf == "manifest":
        path = Path(cfg["manifest_path"])
    if leaf == "hardlink":
        path.hardlink_to(target)
    else:
        path.symlink_to(target)
    calls = []
    with pytest.raises(ValueError, match="unaliased regular file"):
        run_gis_export(cfg, source=lambda spec: calls.append(spec))
    assert calls == []
    assert target.read_bytes() == b"synthetic sentinel"


def test_retained_dataset_alias_refused_before_fetch(tmp_path):
    cfg = _cfg(tmp_path)
    path = Path(cfg["manifest_path"])
    path.parent.mkdir(parents=True)
    retained = {"datasets": [{"name": "DutchBay/GIS/COARSE", "files": {}}]}
    path.write_text(json.dumps(retained))
    calls = []
    with pytest.raises(ValueError, match="retained dataset name collision"):
        run_gis_export(cfg, source=lambda spec: calls.append(spec))
    assert not calls
    assert json.loads(path.read_text()) == retained
    retained = {
        "datasets": [
            {
                "name": "other",
                "files": {"v": str(path.parent / "dutchbay_coarse_ws150_mean.tif")},
            }
        ]
    }
    path.write_text(json.dumps(retained))
    with pytest.raises(ValueError, match="retained dataset path collision"):
        run_gis_export(cfg, source=lambda spec: calls.append(spec))
    assert not calls
    assert json.loads(path.read_text()) == retained


def test_native_digest_accepts_equivalent_numpy_numeric_types(tmp_path):
    from dataclasses import replace

    def values(spec):
        return [
            replace(cell, ws150_mean=8, capacity_factor=0.5, aep_per_turbine_gwh=17)
            for cell in _synthetic_source(spec)
        ]

    def numpy_values(spec):
        return [
            replace(
                cell,
                ws150_mean=np.int64(8),
                capacity_factor=np.float32(0.5),
                aep_per_turbine_gwh=np.float64(17),
            )
            for cell in values(spec)
        ]

    a = run_gis_export(_cfg(tmp_path / "a"), source=values)
    b = run_gis_export(_cfg(tmp_path / "b"), source=numpy_values)
    assert (
        a["grids"]["coarse"]["provenance"]["source_population_sha256"]
        == b["grids"]["coarse"]["provenance"]["source_population_sha256"]
    )


def test_later_grid_overwrite_refused_before_manifest(tmp_path, monkeypatch):
    from analytics.gis import gis_export

    cfg = _cfg(tmp_path)
    original = gis_export.export_grid_rasters

    def damaged(*args, **kwargs):
        paths = original(*args, **kwargs)
        if kwargs["prefix"].endswith("fine"):
            Path(cfg["out_dir"], "dutchbay_coarse_ws150_mean.tif.prov.json").write_text(
                "{}"
            )
        return paths

    monkeypatch.setattr(gis_export, "export_grid_rasters", damaged)
    with pytest.raises(ValueError, match="changed before manifest publication"):
        run_gis_export(cfg, source=_synthetic_source)
    assert not Path(cfg["manifest_path"]).exists()
