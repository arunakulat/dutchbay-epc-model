from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from scripts.geo_native_ann_b import run_geo_native

rasterio = pytest.importorskip("rasterio")
SCENARIO = Path("scenarios/example_a.yaml").resolve()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source(path: Path) -> dict:
    return {
        "path": str(path),
        "sha256": digest(path),
        "identity": "fictional",
        "revision": "test-v1",
        "classification": "synthetic",
    }


@pytest.fixture
def request_data(tmp_path):
    from rasterio.transform import from_bounds

    raster = tmp_path / "input.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_bounds(0, 0, 2, 2, 2, 2),
    ) as ds:
        ds.write(np.array([[10, 30], [50, 80]], dtype="uint8"), 1)
    wind = tmp_path / "wind.tif"
    with rasterio.open(
        wind,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_bounds(0, 0, 2, 2, 2, 2),
    ) as ds:
        ds.write(np.array([[10.0, 30.0], [50.0, 80.0]], dtype="float32"), 1)
    polygon = tmp_path / "polygon.geojson"
    polygon.write_text(
        json.dumps(
            {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            }
        )
    )
    return {
        "schema_version": "geo-native-ann-b.v1",
        "scenario_sha256": digest(SCENARIO),
        "resolved_config_sha256": config_sha256(
            evaluated_scenario_config(load_scenario_config(str(SCENARIO)))
        ),
        "boundary": {
            "raster": source(wind),
            "polygon": source(polygon),
            "variable": "fictional",
            "crs": "EPSG:4326",
        },
        "gwa": {
            "raster": source(wind),
            "variable": "fictional",
            "height_m": 100.0,
            "units": "m/s",
            "bbox": [0.0, 0.0, 2.0, 2.0],
        },
        "roughness": {
            "raster": source(raster),
            "z0_metres": {"10": 0.1, "30": 0.03, "50": 1.0, "80": 0.001},
        },
    }


def run(tmp_path, data):
    p = tmp_path / "request.json"
    p.write_text(json.dumps(data))
    return run_geo_native(SCENARIO, p, tmp_path / "out")


def test_all_three_native_producers_and_receipt(tmp_path, request_data):
    before = digest(SCENARIO)
    receipt = run(tmp_path, request_data)
    assert not receipt["effective_use"]
    assert len(receipt["ledger"]["records"]) == 8
    assert [x["status"] for x in receipt["ledger"]["records"]] == ["executed"] * 3 + [
        "skipped_missing_inputs"
    ] * 5
    assert len(receipt["files"]) == 6
    for name, expected in receipt["files"].items():
        assert digest(tmp_path / "out" / name) == expected
    with rasterio.open(tmp_path / "out/boundary.tif") as ds:
        assert ds.read(1).tolist() == [[50.0]]
    with rasterio.open(tmp_path / "out/roughness.tif") as ds:
        np.testing.assert_allclose(ds.read(1), [[0.1, 0.03], [1.0, 0.001]])
    assert digest(SCENARIO) == before


def test_partial_producer_records_missing(tmp_path, request_data):
    del request_data["gwa"]
    del request_data["roughness"]
    result = run(tmp_path, request_data)
    assert [r["status"] for r in result["ledger"]["records"]] == [
        "executed",
        "skipped_missing_inputs",
        "skipped_missing_inputs",
    ] + ["skipped_missing_inputs"] * 5


@pytest.mark.parametrize(
    "bad", ["source", "scenario", "resolved", "bbox", "class", "admission"]
)
def test_invalid_request_does_not_publish(tmp_path, request_data, bad):
    if bad == "source":
        request_data["boundary"]["raster"]["sha256"] = "0" * 64
    elif bad == "scenario":
        request_data["scenario_sha256"] = "0" * 64
    elif bad == "resolved":
        request_data["resolved_config_sha256"] = "0" * 64
    elif bad == "bbox":
        request_data["gwa"]["bbox"] = [-1.0, 0.0, 2.0, 2.0]
    elif bad == "class":
        del request_data["roughness"]["z0_metres"]["80"]
    elif bad == "admission":
        request_data["boundary"]["polygon"]["classification"] = "bankable"
    with pytest.raises(ValueError):
        run(tmp_path, request_data)
    assert not (tmp_path / "out").exists()


def test_two_scenario_identities_cli(tmp_path, request_data):
    import subprocess
    import sys

    scenario = tmp_path / "alternative.yaml"
    original = SCENARIO.read_text()
    variant = original.replace("capacity_mw: 100", "capacity_mw: 101", 1)
    assert variant != original
    scenario.write_text(variant)
    request_data["scenario_sha256"] = digest(scenario)
    request_data["resolved_config_sha256"] = config_sha256(
        evaluated_scenario_config(load_scenario_config(str(scenario)))
    )
    p = tmp_path / "variant-request.json"
    p.write_text(json.dumps(request_data))
    output = tmp_path / "variant-output"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.geo_native_ann_b",
            "--scenario",
            str(scenario),
            "--request",
            str(p),
            "--output",
            str(output),
        ],
        check=True,
    )
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["scenario_sha256"] == digest(scenario)
    assert receipt["scenario_sha256"] != digest(SCENARIO)
    assert [r["status"] for r in receipt["ledger"]["records"]] == ["executed"] * 3 + [
        "skipped_missing_inputs"
    ] * 5


def test_existing_destination_untouched(tmp_path, request_data):
    run(tmp_path, request_data)
    before = digest(tmp_path / "out/receipt.json")
    with pytest.raises(FileExistsError):
        run(tmp_path, request_data)
    assert digest(tmp_path / "out/receipt.json") == before


def test_duplicate_request_key_refused(tmp_path, request_data):
    p = tmp_path / "request.json"
    p.write_text(json.dumps(request_data)[:-1] + ', "scenario_sha256": "duplicate"}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        run_geo_native(SCENARIO, p, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_integer_wind_raster_refused(tmp_path, request_data):
    request_data["boundary"]["raster"] = request_data["roughness"]["raster"]
    with pytest.raises(ValueError, match="floating-point"):
        run(tmp_path, request_data)
    assert not (tmp_path / "out").exists()


@pytest.fixture
def extended(tmp_path, request_data):
    from datetime import datetime, timedelta, timezone

    import yaml
    from rasterio.transform import from_bounds

    def tif(name, array, crs, bounds):
        p = tmp_path / name
        with rasterio.open(
            p,
            "w",
            driver="GTiff",
            width=array.shape[1],
            height=array.shape[0],
            count=1,
            dtype=array.dtype,
            crs=crs,
            transform=from_bounds(*bounds, array.shape[1], array.shape[0]),
        ) as ds:
            ds.write(array, 1)
        return source(p)

    mask = tif(
        "mask.tif", np.array([[1, 0], [0, 0]], dtype="uint8"), "EPSG:4326", (0, 0, 2, 2)
    )
    wind = request_data["gwa"]["raster"]
    request_data["mcdm"] = {
        "criteria": {"wind": wind, "cost": wind},
        "directions": {"wind": "benefit", "cost": "cost"},
        "breakpoints": {"wind": [0.0, 100.0], "cost": [0.0, 100.0]},
        "pairwise_matrix": [[1.0, 1.0], [1.0, 1.0]],
        "criterion_order": ["wind", "cost"],
        "exclusion": mask,
    }
    slope = np.zeros((7, 7), dtype="float32")
    slope[:, 4:] = 30.0
    request_data["rix"] = {
        "slope": tif(
            "slope.tif", slope, "EPSG:32644", (500000, 1000000, 500070, 1000070)
        ),
        "reference": [3, 2],
        "turbines": {"T1": [3, 5]},
        "radius_m": 10.0,
        "critical_slope_deg": 20.0,
        "delta_threshold": 0.05,
    }
    # #2541: the lender case's EN-206/10.5 curve is external_only (PMD-004447 rows stay
    # outside git), so hosted CI without DUTCHBAY_EN206_CURVE_CSV cannot resolve it. Run
    # the producers on a tmp copy re-pointed at the public IEA reference curve, as
    # tests/wind/test_arco_assessment_coverage.py does; the committed YAML is untouched.
    lender = yaml.safe_load(
        Path("scenarios/dutchbay_lendercase_2025Q4.yaml").read_text(encoding="utf-8")
    )
    lender["resource"]["power_curve"]["curve_key"] = "iea_reference_10mw"
    lender["resource"]["power_curve"]["source_id"] = "IEA_REFERENCE_10MW_198_PC"
    lender["resource"]["power_curve"]["source_type"] = "REFERENCE"
    scenario = tmp_path / "extended_scenario.yaml"
    scenario.write_text(yaml.safe_dump(lender, sort_keys=False), encoding="utf-8")
    request_data["scenario_sha256"] = digest(scenario)
    request_data["resolved_config_sha256"] = config_sha256(
        evaluated_scenario_config(load_scenario_config(str(scenario)))
    )
    csv = tmp_path / "wind.csv"
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    values = np.random.default_rng(19).weibull(2.665, 8760) * 8.199
    csv.write_text(
        "timestamp,ws\n"
        + "".join(
            f"{(start+timedelta(hours=i)).isoformat()},{v}\n"
            for i, v in enumerate(values)
        )
    )
    request_data["arco"] = {
        "series": source(csv),
        "timestamp_column": "timestamp",
        "wind_speed_column": "ws",
        "start_utc": start.isoformat(),
        "end_utc": (start + timedelta(hours=8759)).isoformat(),
        "height_m": 150.0,
        "drift_tolerance_pct": 10.0,
    }
    curve = tmp_path / "curve.csv"
    curve.write_text("wind_speed_ms,power_kw\n0,0\n3,0\n7,500\n12,1000\n25,1000\n")
    request_data["power_curve"] = {
        "table": source(curve),
        "key": "fictional",
        "manufacturer": "fictional",
        "model": "fictional",
        "rated_capacity_kw": 1000.0,
        "hub_heights_m": [100.0],
        "cut_in_ms": 3.0,
        "cut_out_ms": 25.0,
    }
    reference = tmp_path / "reference.json"
    reference.write_text('{"classification":"synthetic"}')
    cfg = yaml.safe_load(Path("conf/synthetic_mcp_measurement.yaml").read_text())
    cfg["source"] = {
        "scenario_sha256": digest(scenario),
        "era5_summary_sha256": digest(reference),
    }
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps(cfg))
    request_data["synthetic_mcp"] = {
        "config": source(config),
        "reference_summary": source(reference),
        "generated_at_utc": "2026-12-14T00:00:00Z",
    }
    return scenario, request_data


def run_extended(tmp_path, extended):
    scenario, data = extended
    p = tmp_path / "extended-request.json"
    p.write_text(json.dumps(data))
    return run_geo_native(scenario, p, tmp_path / "all")


def test_all_eight_producers(tmp_path, extended):
    scenario, data = extended
    before = digest(scenario)
    result = run_extended(tmp_path, extended)
    assert len(result["ledger"]["records"]) == 8
    assert all(x["status"] == "executed" for x in result["ledger"]["records"])
    assert len(result["files"]) == 13
    for name, expected in result["files"].items():
        assert digest(tmp_path / "all" / name) == expected
    with rasterio.open(tmp_path / "all/mcdm.tif") as ds:
        np.testing.assert_allclose(ds.read(1), [[0.0, 0.5], [0.5, 0.5]])
    rix = json.loads((tmp_path / "all/rix.json").read_text())
    assert rix["reference_rix"] == 0.0 and rix["any_exceeds_threshold"]
    arco = json.loads((tmp_path / "all/arco.json").read_text())
    assert arco["mode"] == "validate" and arco["vintage"]["count"] == 8760
    mcp = json.loads((tmp_path / "all/synthetic-mcp.json").read_text())
    assert not mcp["canonical_finance_eligible"] and not mcp["observed_measurement"]
    assert digest(scenario) == before


@pytest.mark.parametrize(
    "bad",
    [
        "mcdm_grid",
        "mcdm_identity",
        "rix_edge",
        "rix_degrees",
        "arco_gap",
        "arco_height",
        "curve_rating",
        "mcp_pin",
    ],
)
def test_extended_negative_controls(tmp_path, extended, bad):
    _, data = extended
    if bad == "mcdm_grid":
        data["mcdm"]["criteria"]["cost"] = data["rix"]["slope"]
    elif bad == "mcdm_identity":
        data["mcdm"]["criterion_order"] = ["wind", "wind"]
    elif bad == "rix_edge":
        data["rix"]["reference"] = [0, 0]
    elif bad == "rix_degrees":
        data["rix"]["slope"] = data["gwa"]["raster"]
    elif bad == "arco_gap":
        data["arco"]["start_utc"] = "2020-01-01T01:00:00+00:00"
    elif bad == "arco_height":
        data["arco"]["height_m"] = 151.0
    elif bad == "curve_rating":
        data["power_curve"]["rated_capacity_kw"] = 2000.0
    elif bad == "mcp_pin":
        data["synthetic_mcp"]["reference_summary"] = data["power_curve"]["table"]
    with pytest.raises(ValueError):
        run_extended(tmp_path, extended)
    assert not (tmp_path / "all").exists()


def test_example_scenario_financial_kpis_unchanged(tmp_path, request_data):
    from analytics.evaluation_v14 import evaluate_scenario_from_dict

    before = evaluate_scenario_from_dict(load_scenario_config(str(SCENARIO)))
    run(tmp_path, request_data)
    after = evaluate_scenario_from_dict(load_scenario_config(str(SCENARIO)))
    assert before and before == after


def test_external_raster_sidecar_refused(tmp_path, request_data):
    raster = Path(request_data["boundary"]["raster"]["path"])
    Path(str(raster) + ".msk").write_bytes(b"unsupported sidecar")
    with pytest.raises(ValueError, match="external raster sidecars"):
        run(tmp_path, request_data)
    assert not (tmp_path / "out").exists()


def test_snapshot_raster_utc_and_main_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover _snapshot, _raster, _utc, and main() CLI entry guards."""
    import sys

    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    from scripts.geo_native_ann_b import Source, _raster, _snapshot, _utc, main

    with pytest.raises(ValueError, match="absolute regular local file"):
        _snapshot(
            Source(
                path="relative.tif",
                sha256="a" * 64,
                identity="x",
                revision="r1",
                classification="synthetic",
            ),
            tmp_path / "out.tif",
        )

    txt = tmp_path / "plain.txt"
    txt.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="GeoTIFF extension"):
        _snapshot(
            Source(
                path=str(txt),
                sha256="a" * 64,
                identity="x",
                revision="r1",
                classification="synthetic",
            ),
            tmp_path / "out.tif",
        )

    with pytest.raises(ValueError, match="explicit UTC timestamp"):
        _utc("2026-01-01T00:00:00+05:30")

    t_ok = from_origin(79.8, 9.0, 0.01, 0.01)
    flt_tif = tmp_path / "flt.tif"
    with rasterio.open(
        flt_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=t_ok,
    ) as ds:
        ds.write(np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float32"), 1)
    with pytest.raises(ValueError, match="integer class codes"):
        _raster(flt_tif, complete=True, continuous=False)

    nan_tif = tmp_path / "nan.tif"
    with rasterio.open(
        nan_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=t_ok,
    ) as ds:
        ds.write(np.array([[1.0, np.nan], [3.0, 4.0]], dtype="float32"), 1)
    with pytest.raises(ValueError, match="nonfinite"):
        _raster(nan_tif)

    masked_tif = tmp_path / "masked.tif"
    with rasterio.open(
        masked_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=t_ok,
        nodata=-9999,
    ) as ds:
        ds.write(np.array([[1, -9999], [2, 3]], dtype="int16"), 1)
    with pytest.raises(ValueError, match="nodata"):
        _raster(masked_tif, complete=True)

    oob_tif = tmp_path / "oob.tif"
    t_oob = from_origin(190.0, 9.0, 0.01, 0.01)
    with rasterio.open(
        oob_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=t_oob,
    ) as ds:
        ds.write(np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float32"), 1)
    with pytest.raises(ValueError, match="outside WGS84"):
        _raster(oob_tif)

    monkeypatch.setattr(sys, "argv", ["geo_native_ann_b"])
    with pytest.raises(SystemExit):
        main()


def test_snapshot_race_and_main_happy_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover _snapshot fstat race/non-regular guards and main() dispatch."""
    import os
    import stat
    import sys

    import scripts.geo_native_ann_b as mod

    tif = tmp_path / "a.tif"
    tif.write_bytes(b"1234")
    src = mod.Source(
        path=str(tif),
        sha256="a" * 64,
        identity="x",
        revision="r1",
        classification="synthetic",
    )

    monkeypatch.setattr(stat, "S_ISREG", lambda _m: False)
    with pytest.raises(ValueError, match="source must be regular"):
        mod._snapshot(src, tmp_path / "out1.tif")
    monkeypatch.undo()

    real_fstat = os.fstat
    calls = {"n": 0}

    def _fake_fstat(fd: int) -> os.stat_result:
        res = real_fstat(fd)
        calls["n"] += 1
        if calls["n"] == 2:
            return os.stat_result(
                (
                    res.st_mode,
                    res.st_ino,
                    res.st_dev,
                    res.st_nlink,
                    res.st_uid,
                    res.st_gid,
                    res.st_size + 1,
                    res.st_atime,
                    res.st_mtime,
                    res.st_ctime,
                )
            )
        return res

    monkeypatch.setattr(os, "fstat", _fake_fstat)
    with pytest.raises(ValueError, match="changed during snapshot"):
        mod._snapshot(src, tmp_path / "out2.tif")
    monkeypatch.undo()

    called: list[tuple[Path, Path, Path]] = []
    monkeypatch.setattr(
        mod, "run_geo_native", lambda s, r, o: called.append((s, r, o)) or {}
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "geo_native_ann_b",
            "--scenario",
            "s.yaml",
            "--request",
            "r.json",
            "--output",
            "o",
        ],
    )
    mod.main()
    assert len(called) == 1


def test_extended_mcdm_and_rix_guards(tmp_path: Path) -> None:
    """Cover _extended MCDM reserved key and RIX turbine/grid/slope guards."""
    import hashlib

    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    import scripts.geo_native_ann_b as mod

    stage = tmp_path / "stage"
    stage.mkdir()

    # RIX: projected metre grid with out-of-range slope (>90)
    slope_tif = tmp_path / "slope.tif"
    with rasterio.open(
        slope_tif,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float32",
        crs="EPSG:32644",
        transform=from_origin(400000.0, 1000000.0, 100.0, 100.0),
    ) as ds:
        ds.write(np.full((4, 4), 120.0, dtype="float32"), 1)
    slope_src = mod.Source(
        path=str(slope_tif),
        sha256=hashlib.sha256(slope_tif.read_bytes()).hexdigest(),
        identity="slope",
        revision="r1",
        classification="synthetic",
    )
    rix_bad_slope = mod.RIX(
        slope=slope_src,
        reference=[1, 1],
        turbines={"t1": [1, 1]},
        radius_m=50.0,
        critical_slope_deg=15.0,
        delta_threshold=0.5,
    )
    with pytest.raises(ValueError, match="complete slope in degrees"):
        mod._extended(rix_bad_slope, tmp_path, stage, "a" * 64, "b" * 64)

    # RIX: valid slope, empty turbines
    with rasterio.open(
        slope_tif,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype="float32",
        crs="EPSG:32644",
        transform=from_origin(400000.0, 1000000.0, 100.0, 100.0),
    ) as ds:
        ds.write(np.full((4, 4), 5.0, dtype="float32"), 1)
    slope_src2 = mod.Source(
        path=str(slope_tif),
        sha256=hashlib.sha256(slope_tif.read_bytes()).hexdigest(),
        identity="slope",
        revision="r1",
        classification="synthetic",
    )
    rix_no_turbines = mod.RIX(
        slope=slope_src2,
        reference=[1, 1],
        turbines={},
        radius_m=50.0,
        critical_slope_deg=15.0,
        delta_threshold=0.5,
    )
    r2 = tmp_path / "r2"
    r2.mkdir()
    s2 = stage / "s2"
    s2.mkdir()
    with pytest.raises(ValueError, match="requires turbine points"):
        mod._extended(rix_no_turbines, r2, s2, "a" * 64, "b" * 64)

    # RIX: point outside grid
    rix_oob = mod.RIX(
        slope=slope_src2,
        reference=[1, 1],
        turbines={"t1": [99, 99]},
        radius_m=50.0,
        critical_slope_deg=15.0,
        delta_threshold=0.5,
    )
    r3 = tmp_path / "r3"
    r3.mkdir()
    s3 = stage / "s3"
    s3.mkdir()
    with pytest.raises(ValueError, match="RIX point outside grid"):
        mod._extended(rix_oob, r3, s3, "a" * 64, "b" * 64)

    # MCDM: reserved __exclusion__ criterion
    mcdm_reserved = mod.MCDM(
        criteria={"__exclusion__": slope_src2},
        exclusion=slope_src2,
        directions={"__exclusion__": "benefit"},
        breakpoints={"__exclusion__": [0.0, 1.0]},
        pairwise_matrix=[[1.0]],
        criterion_order=["__exclusion__"],
    )
    r4 = tmp_path / "r4"
    r4.mkdir()
    s4 = stage / "s4"
    s4.mkdir()
    with pytest.raises(ValueError, match="reserved MCDM criterion"):
        mod._extended(mcdm_reserved, r4, s4, "a" * 64, "b" * 64)

    # MCDM: non-binary exclusion raster
    wgs_tif = tmp_path / "wgs.tif"
    with rasterio.open(
        wgs_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(79.8, 9.0, 0.01, 0.01),
    ) as ds:
        ds.write(np.full((2, 2), 2, dtype="int16"), 1)
    wgs_src = mod.Source(
        path=str(wgs_tif),
        sha256=hashlib.sha256(wgs_tif.read_bytes()).hexdigest(),
        identity="wgs",
        revision="r1",
        classification="synthetic",
    )
    c1_tif = tmp_path / "c1.tif"
    with rasterio.open(
        c1_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(79.8, 9.0, 0.01, 0.01),
    ) as ds:
        ds.write(np.full((2, 2), 1.0, dtype="float32"), 1)
    c1_src = mod.Source(
        path=str(c1_tif),
        sha256=hashlib.sha256(c1_tif.read_bytes()).hexdigest(),
        identity="c1",
        revision="r1",
        classification="synthetic",
    )
    mcdm_nonbin = mod.MCDM(
        criteria={"c1": c1_src},
        exclusion=wgs_src,
        directions={"c1": "benefit"},
        breakpoints={"c1": [0.0, 1.0]},
        pairwise_matrix=[[1.0]],
        criterion_order=["c1"],
    )
    r5 = tmp_path / "r5"
    r5.mkdir()
    s5 = stage / "s5"
    s5.mkdir()
    with pytest.raises(ValueError, match="exclusion raster must be binary"):
        mod._extended(mcdm_nonbin, r5, s5, "a" * 64, "b" * 64)
