"""Explicit, diagnostic-only native GEO producer entry point.

Uses the existing producer and module-ledger contracts; does not alter a scenario
or call finance. Generated files belong in the caller's private run directory.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import shutil
import stat
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.module_ledger import (
    ModuleExecutionRecord,
    ModuleExecutionStatus,
    build_module_execution_ledger,
    load_module_role_registry,
)

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MODULES = {
    "boundary": "analytics.gis.boundary_clip",
    "gwa": "analytics.gis.gwa_ingest",
    "roughness": "analytics.gis.landcover_roughness",
    "mcdm": "analytics.gis.mcdm_suitability",
    "rix": "analytics.gis.rix",
    "arco": "wind_resource.arco_assessment",
    "power_curve": "wind_resource.power_curve_sourcing",
    "synthetic_mcp": "wind_resource.synthetic_mcp_measurement",
}
NOTICE = "Diagnostic only; no source admission, AEP change, or financial reliance."


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Source(StrictModel):
    path: Text
    sha256: Digest
    identity: Text
    revision: Text
    classification: Literal["synthetic", "reference_only"]


class Boundary(StrictModel):
    raster: Source
    polygon: Source
    variable: Text
    crs: Literal["EPSG:4326"]


class Gwa(StrictModel):
    raster: Source
    variable: Text
    height_m: Annotated[float, Field(gt=0)]
    units: Text
    bbox: Annotated[list[float], Field(min_length=4, max_length=4)]


class Roughness(StrictModel):
    raster: Source
    z0_metres: dict[str, Annotated[float, Field(gt=0)]]


class MCDM(StrictModel):
    criteria: dict[Text, Source]
    directions: dict[Text, Literal["benefit", "cost"]]
    breakpoints: dict[Text, Annotated[list[float], Field(min_length=2, max_length=2)]]
    pairwise_matrix: list[list[float]]
    criterion_order: list[Text]
    exclusion: Source


class RIX(StrictModel):
    slope: Source
    reference: Annotated[list[int], Field(min_length=2, max_length=2)]
    turbines: dict[Text, Annotated[list[int], Field(min_length=2, max_length=2)]]
    radius_m: Annotated[float, Field(gt=0)]
    critical_slope_deg: Annotated[float, Field(gt=0, lt=90)]
    delta_threshold: Annotated[float, Field(gt=0, le=1)]


class ARCO(StrictModel):
    series: Source
    timestamp_column: Text
    wind_speed_column: Text
    start_utc: Text
    end_utc: Text
    height_m: Annotated[float, Field(gt=0)]
    drift_tolerance_pct: Annotated[float, Field(gt=0)]


class Curve(StrictModel):
    table: Source
    key: Text
    manufacturer: Text
    model: Text
    rated_capacity_kw: Annotated[float, Field(gt=0)]
    hub_heights_m: Annotated[list[Annotated[float, Field(gt=0)]], Field(min_length=1)]
    cut_in_ms: Annotated[float, Field(ge=0)]
    cut_out_ms: Annotated[float, Field(gt=0)]


class SyntheticMCP(StrictModel):
    config: Source
    reference_summary: Source
    generated_at_utc: Text


class Request(StrictModel):
    schema_version: Literal["geo-native-ann-b.v1"]
    scenario_sha256: Digest
    resolved_config_sha256: Digest
    boundary: Boundary | None = None
    gwa: Gwa | None = None
    roughness: Roughness | None = None
    mcdm: MCDM | None = None
    rix: RIX | None = None
    arco: ARCO | None = None
    power_curve: Curve | None = None
    synthetic_mcp: SyntheticMCP | None = None


def _sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = val
    return result


def _load_request(raw: bytes) -> Request:
    return Request.model_validate(json.loads(raw, object_pairs_hook=_unique_pairs))


def _snapshot(source: Source, destination: Path) -> Path:
    p = Path(source.path)
    if not p.is_absolute() or p.is_symlink() or not p.is_file():
        raise ValueError("source must be an absolute regular local file")
    if destination.suffix == ".tif" and p.suffix.lower() not in (".tif", ".tiff"):
        raise ValueError("raster requires GeoTIFF extension")
    if destination.suffix == ".tif":
        for suffix in (".msk", ".aux.xml", ".ovr"):
            if Path(str(p) + suffix).exists():
                raise ValueError("external raster sidecars are not supported")
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream, destination.open("xb") as out:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("source must be regular")
        shutil.copyfileobj(stream, out)
        after = os.fstat(stream.fileno())
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("source changed during snapshot")
    if _sha(destination) != source.sha256:
        raise ValueError("source digest mismatch")
    return destination


def _raster(
    path: Path, *, complete: bool = False, continuous: bool = False
) -> tuple[float, float, float, float]:
    import numpy as np
    import rasterio

    with rasterio.open(path) as ds:
        t = ds.transform
        if (
            ds.driver != "GTiff"
            or ds.count != 1
            or ds.crs is None
            or ds.crs.to_epsg() != 4326
            or t.b != 0
            or t.d != 0
            or t.a <= 0
            or t.e >= 0
        ):
            raise ValueError("expected single-band north-up EPSG:4326 raster")
        if (
            complete
            and not continuous
            and np.dtype(ds.dtypes[0]).kind not in ("i", "u")
        ):
            raise ValueError("landcover source requires integer class codes")
        if continuous and np.dtype(ds.dtypes[0]).kind != "f":
            raise ValueError("continuous source requires floating-point raster")
        data = ds.read(1, masked=True)
        values = data.compressed()
        if not values.size or not np.isfinite(values).all():
            raise ValueError("empty or nonfinite valid raster cells")
        if complete and data.count() != data.size:
            raise ValueError("masked source requires qualified nodata handling")
        w, s, e, n = ds.bounds
        if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
            raise ValueError("raster bounds outside WGS84")
        return (w, s, e, n)


def _json_output(stage: Path, name: str, value: Any) -> None:
    (stage / name).write_text(
        json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _utc(value: str) -> datetime:
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.utcoffset() != timedelta(0):
        raise ValueError("explicit UTC timestamp required")
    return instant.astimezone(timezone.utc)


def _extended(
    task: MCDM | RIX | ARCO | Curve | SyntheticMCP,
    root: Path,
    stage: Path,
    scenario: dict[str, Any],
    request: Request,
) -> tuple[tuple[str, ...], dict[str, Any]]:
    """Each adapter uses the existing producer; no writeback to scenario or stores."""
    from dataclasses import asdict

    metadata: dict[str, Any] = {}

    def pin(label: str, source: Source, suffix: str) -> Path:
        metadata[label] = source.model_dump(exclude={"path"})
        return _snapshot(
            source, root / f"{type(task).__name__}-{len(metadata)}{suffix}"
        )

    if isinstance(task, MCDM):
        import numpy as np
        import rasterio

        from analytics.gis.mcdm_suitability import export_suitability_surface

        order = task.criterion_order
        if (
            not order
            or len(order) != len(set(order))
            or any(
                set(order) != set(m)
                for m in (task.criteria, task.directions, task.breakpoints)
            )
        ):
            raise ValueError("MCDM criterion identity mismatch")
        arrays = {}
        grid = None
        for key in order + ["__exclusion__"]:
            if "__exclusion__" in task.criteria:
                raise ValueError("reserved MCDM criterion")
            mask = key == "__exclusion__"
            path = pin(key, task.exclusion if mask else task.criteria[key], ".tif")
            bbox = _raster(path, complete=True, continuous=not mask)
            with rasterio.open(path) as ds:
                signature = (ds.crs, ds.transform, ds.shape)
                if grid is not None and signature != grid:
                    raise ValueError("MCDM inputs not co-registered")
                grid = signature
                data = ds.read(1)
                if mask:
                    if not np.isin(data, [0, 1]).all():
                        raise ValueError("exclusion raster must be binary")
                    exclusion = data.astype(bool)
                else:
                    arrays[key] = data
        result = export_suitability_surface(
            arrays,
            task.directions,
            {k: (v[0], v[1]) for k, v in task.breakpoints.items()},
            np.asarray(task.pairwise_matrix),
            order,
            bbox,
            stage / "mcdm.tif",
            exclusion_mask=exclusion,
        )
        if not result["consistency_ok"]:
            raise ValueError("MCDM pairwise consistency failed")
        with rasterio.open(stage / "mcdm.tif") as ds:
            output = ds.read(1)
            if not (output[exclusion] == 0.0).all():
                raise ValueError("MCDM exclusion veto failed")
        _json_output(
            stage,
            "mcdm.json",
            {k: result[k] for k in ("weights", "consistency_ratio", "criterion_order")},
        )
        outputs: tuple[str, ...] = ("mcdm.tif", "mcdm.tif.prov.json", "mcdm.json")
    elif isinstance(task, RIX):
        import numpy as np
        import rasterio

        from analytics.gis.rix import build_rix_report

        path = pin("slope", task.slope, ".tif")
        with rasterio.open(path) as ds:
            t = ds.transform
            if (
                ds.driver != "GTiff"
                or ds.count != 1
                or ds.crs is None
                or not ds.crs.is_projected
                or ds.crs.linear_units_factor[1] != 1.0
                or t.b != 0
                or t.d != 0
                or t.a <= 0
                or t.e >= 0
            ):
                raise ValueError("RIX requires north-up projected metre grid")
            slope = ds.read(1, masked=True)
            if (
                slope.count() != slope.size
                or not np.isfinite(slope).all()
                or not ((slope >= 0) & (slope <= 90)).all()
            ):
                raise ValueError("RIX requires complete slope in degrees")
            points = [task.reference, *task.turbines.values()]
            if not task.turbines:
                raise ValueError("RIX requires turbine points")
            dr, dc = -t.e, t.a
            for row, col in points:
                if not (0 <= row < ds.height and 0 <= col < ds.width):
                    raise ValueError("RIX point outside grid")
                if (
                    min(
                        row * dr,
                        (ds.height - 1 - row) * dr,
                        col * dc,
                        (ds.width - 1 - col) * dc,
                    )
                    < task.radius_m
                ):
                    raise ValueError("RIX neighbourhood exceeds source coverage")
            report = build_rix_report(
                np.asarray(slope),
                (task.reference[0], task.reference[1]),
                [(v[0], v[1]) for v in task.turbines.values()],
                turbine_labels=list(task.turbines),
                radius=task.radius_m,
                critical_slope=task.critical_slope_deg,
                threshold=task.delta_threshold,
                pixel_size=(dr, dc),
                critical_slope_is_degrees=True,
            )
        _json_output(stage, "rix.json", report.as_dict())
        outputs = ("rix.json",)
    elif isinstance(task, ARCO):
        import pandas as pd

        from wind_resource.arco_assessment import build_arco_assessment

        path = pin("series", task.series, ".csv")
        frame = pd.read_csv(path)
        if task.timestamp_column == task.wind_speed_column or set(frame.columns) != {
            task.timestamp_column,
            task.wind_speed_column,
        }:
            raise ValueError("ARCO requires exactly timestamp and wind-speed columns")
        start, end = _utc(task.start_utc), _utc(task.end_utc)
        times = [_utc(str(v)) for v in frame[task.timestamp_column]]
        if (
            not times
            or times[0] != start
            or times[-1] != end
            or any(
                b - a != timedelta(hours=1)
                for a, b in zip(times, times[1:], strict=False)
            )
            or any(t.minute or t.second or t.microsecond for t in times)
        ):
            raise ValueError("ARCO requires complete ordered UTC hourly chronology")
        values = pd.to_numeric(frame[task.wind_speed_column], errors="raise")
        if not all(math.isfinite(v) and v >= 0 for v in values):
            raise ValueError("invalid ARCO wind speed")
        frame[task.wind_speed_column] = values
        from wind_resource.arco_assessment import era5_config_from_scenario

        if task.height_m != era5_config_from_scenario(scenario).hub_height_m:
            raise ValueError("ARCO height differs from scenario reference")
        before = copy.deepcopy(scenario)
        result = build_arco_assessment(
            frame,
            scenario,
            task.wind_speed_column,
            drift_tolerance_pct=task.drift_tolerance_pct,
            vintage={
                "declared_source": metadata["series"],
                "height_m": task.height_m,
                "start_utc": task.start_utc,
                "end_utc": task.end_utc,
                "count": len(times),
                "non_reliance_notice": NOTICE,
            },
        )
        if scenario != before or result["mode"] != "validate":
            raise ValueError("ARCO attempted baseline change")
        _json_output(stage, "arco.json", result)
        outputs = ("arco.json",)
    elif isinstance(task, Curve):
        import pandas as pd

        from wind_resource.power_curve_sourcing import (
            manual_power_curve,
            validate_power_curve,
        )

        path = pin("table", task.table, ".csv")
        frame = pd.read_csv(path)
        if list(frame.columns) != ["wind_speed_ms", "power_kw"]:
            raise ValueError("curve requires wind_speed_ms,power_kw columns")
        ws = pd.to_numeric(frame["wind_speed_ms"], errors="raise").tolist()
        power = pd.to_numeric(frame["power_kw"], errors="raise").tolist()
        if (
            not all(math.isfinite(v) and v >= 0 for v in ws + power)
            or task.cut_in_ms >= task.cut_out_ms
        ):
            raise ValueError("invalid power curve points or operating range")
        curve = manual_power_curve(
            task.key,
            task.manufacturer,
            task.model,
            task.rated_capacity_kw,
            ws,
            power,
            hub_heights_m=task.hub_heights_m,
            cut_in_ms=task.cut_in_ms,
            cut_out_ms=task.cut_out_ms,
        )
        issues = validate_power_curve(curve)
        if issues:
            raise ValueError("power curve validation failed: " + "; ".join(issues))
        _json_output(
            stage,
            "power-curve.json",
            {
                "curve": curve.to_yaml_block(),
                "notice": NOTICE,
                "source": metadata["table"],
            },
        )
        outputs = ("power-curve.json",)
    else:
        from wind_resource.synthetic_mcp_measurement import (
            build_synthetic_mcp_measurement,
        )

        if task.config.classification != "synthetic":
            raise ValueError("MCP generator config must be synthetic")
        path = pin("config", task.config, ".json")
        pin("reference_summary", task.reference_summary, ".json")
        cfg = json.loads(path.read_bytes(), object_pairs_hook=_unique_pairs)
        if cfg.get("source") != {
            "scenario_sha256": request.scenario_sha256,
            "era5_summary_sha256": task.reference_summary.sha256,
        }:
            raise ValueError("synthetic MCP source pins differ from request")
        _utc(task.generated_at_utc)
        record = build_synthetic_mcp_measurement(
            cfg, generated_at_utc=task.generated_at_utc
        )
        if record.canonical_finance_eligible or record.observed_measurement:
            raise ValueError("synthetic MCP fence failed")
        _json_output(stage, "synthetic-mcp.json", asdict(record))
        outputs = ("synthetic-mcp.json",)
    for name in outputs:
        if not (stage / name).is_file():
            raise ValueError("missing native output")
    return outputs, metadata


def run_geo_native(
    scenario_path: Path, request_path: Path, output_dir: Path
) -> dict[str, Any]:
    """Generate private files and canonical ledger records for one explicit request.

    Only synthetic/reference inputs are supported. Identity pins are not authority.
    The output directory must be new; any failed request leaves no published bundle.
    """
    request_bytes = request_path.read_bytes()
    request = _load_request(request_bytes)
    request_digest = hashlib.sha256(request_bytes).hexdigest()
    if _sha(scenario_path) != request.scenario_sha256:
        raise ValueError("scenario bytes differ from request")
    scenario = evaluated_scenario_config(load_scenario_config(str(scenario_path)))
    resolved = config_sha256(scenario)
    if resolved != request.resolved_config_sha256:
        raise ValueError("resolved scenario differs from request")
    if all(getattr(request, name) is None for name in MODULES):
        raise ValueError("at least one GEO producer must be requested")
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError("GEO output directory already exists")
    registry = load_module_role_registry()
    records: list[ModuleExecutionRecord] = []
    sources: dict[str, Any] = {}
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as tmp:
        root = Path(tmp)
        stage = root / "outputs"
        stage.mkdir()
        for name, module in MODULES.items():
            spec = registry.get(module)
            task = getattr(request, name)
            refs: tuple[str, ...] = (
                f"request:sha256:{request_digest}",
                f"resolved-config:sha256:{resolved}",
            )
            if task is None:
                records.append(
                    ModuleExecutionRecord(
                        module_path=module,
                        pipeline_stage=spec.pipeline_stage,
                        role_description=spec.role_description,
                        excel_representation=spec.excel_representation,
                        status=ModuleExecutionStatus.SKIPPED_MISSING_INPUTS,
                        reason="producer not requested in diagnostic profile",
                        provenance_refs=refs,
                        caveat=NOTICE,
                    )
                )
                continue
            if not isinstance(task, (Boundary, Gwa, Roughness)):
                outputs, metadata = _extended(task, root, stage, scenario, request)
                sources[name] = metadata
                records.append(
                    ModuleExecutionRecord(
                        module_path=module,
                        pipeline_stage=spec.pipeline_stage,
                        role_description=spec.role_description,
                        excel_representation=spec.excel_representation,
                        status=ModuleExecutionStatus.EXECUTED,
                        key_outputs=outputs,
                        provenance_refs=refs
                        + tuple(f"{p}:sha256:{_sha(stage / p)}" for p in outputs),
                        caveat=NOTICE,
                    )
                )
                continue
            sources[name] = {"raster": task.raster.model_dump(exclude={"path"})}
            raster = _snapshot(task.raster, root / f"{name}-source.tif")
            bounds = _raster(raster, complete=True, continuous=name != "roughness")
            target = stage / f"{name}.tif"
            refs += (f"raster:sha256:{task.raster.sha256}",)
            if isinstance(task, Boundary):
                from analytics.gis.boundary_clip import clip_to_polygon, load_polygon

                sources[name]["polygon"] = task.polygon.model_dump(exclude={"path"})
                polygon = _snapshot(task.polygon, root / "boundary.geojson")
                raw = json.loads(
                    polygon.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs
                )
                # RFC 7946 uses lon/lat WGS84. No implicit CRS conversion.
                if not isinstance(raw, dict) or "crs" in raw:
                    raise ValueError(
                        "boundary must be RFC 7946 GeoJSON without legacy CRS"
                    )
                geometry = load_polygon(polygon)
                result = clip_to_polygon(
                    raster,
                    geometry,
                    target,
                    crs=task.crs,
                    variable=task.variable,
                    provenance={
                        "classification": task.polygon.classification,
                        "non_reliance_notice": NOTICE,
                    },
                )
                if not result["stats"]["count"]:
                    raise ValueError("empty clipped domain")
                refs += (f"polygon:sha256:{task.polygon.sha256}",)
            elif isinstance(task, Gwa):
                from analytics.gis.gwa_ingest import ingest_gwa_layer

                w, s, e, n = task.bbox
                if not (
                    bounds[0] <= w < e <= bounds[2] and bounds[1] <= s < n <= bounds[3]
                ):
                    raise ValueError("GWA bbox outside source coverage")
                ingest_gwa_layer(
                    raster,
                    task.variable,
                    (w, s, e, n),
                    target,
                    extra_provenance={
                        "classification": task.raster.classification,
                        "height_m": task.height_m,
                        "units": task.units,
                        "non_reliance_notice": NOTICE,
                    },
                )
            elif isinstance(task, Roughness):
                from analytics.gis.landcover_roughness import export_roughness_raster

                result = export_roughness_raster(
                    raster, target, z0_table=task.z0_metres
                )
                if result["unmapped_codes"]:
                    raise ValueError("unmapped landcover classes")
            else:
                raise TypeError("unsupported producer")
            _raster(target)
            outputs = (target.name, f"{target.name}.prov.json")
            for filename in outputs:
                if not (stage / filename).is_file():
                    raise ValueError("missing native output or provenance")
            records.append(
                ModuleExecutionRecord(
                    module_path=module,
                    pipeline_stage=spec.pipeline_stage,
                    role_description=spec.role_description,
                    excel_representation=spec.excel_representation,
                    status=ModuleExecutionStatus.EXECUTED,
                    key_outputs=outputs,
                    provenance_refs=refs
                    + tuple(f"{p}:sha256:{_sha(stage / p)}" for p in outputs),
                    caveat=NOTICE,
                )
            )
        if (
            _sha(scenario_path) != request.scenario_sha256
            or _sha(request_path) != request_digest
        ):
            raise ValueError("scenario or request changed during execution")
        ledger = build_module_execution_ledger(
            f"geo-native-ann-b:sha256:{request_digest}", records, registry
        )
        receipt = {
            "schema_version": "geo-native-ann-b-receipt.v1",
            "scenario_sha256": request.scenario_sha256,
            "resolved_config_sha256": resolved,
            "request_sha256": request_digest,
            "effective_use": False,
            "notice": NOTICE,
            "ledger": ledger.model_dump(mode="json"),
            "sources": sources,
            "files": {p.name: _sha(p) for p in sorted(stage.iterdir())},
        }
        (stage / "receipt.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        if output_dir.exists() or output_dir.is_symlink():
            raise FileExistsError("GEO output directory already exists")
        stage.rename(output_dir)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run_geo_native(args.scenario, args.request, args.output)


if __name__ == "__main__":
    main()
