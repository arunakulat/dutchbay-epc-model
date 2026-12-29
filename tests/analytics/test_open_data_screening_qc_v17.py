"""Tests and analytical TEST-01 oracles for open-data screening & BYO measurement QA/QC (#3050)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from analytics.measurement_qc import (
    InstrumentBounds,
    InstrumentKind,
    MeasurementQcConfig,
    MeasurementQcReceipt,
    load_measurement_qc_config,
    run_measurement_qc,
)
from analytics.open_data_screening import (
    CoverageStatus,
    OpenDataSourceSpec,
    SiteScreeningBadge,
    SiteScreeningPortfolio,
    evaluate_site_screening_badges,
    load_open_data_registry,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION


def _make_csv_bytes(
    rows: list[tuple[str, str]],
    *,
    col_ts: str = "timestamp_utc",
    col_val: str = "value",
) -> bytes:
    lines = [f"{col_ts},{col_val}"]
    lines.extend(f"{ts},{val}" for ts, val in rows)
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_registry_loads_five_sovereign_sources_and_blocks_solargis_grdc(
    tmp_path: Path,
) -> None:
    registry = load_open_data_registry()
    assert set(registry) == {
        "arco_era5_zarr",
        "pvgis_sarah",
        "nsrdb",
        "gwa_250m",
        "hydrosheds_glofas",
    }
    assert all(spec.commercial_safe for spec in registry.values())
    assert "Zero GRDC ingestion" in registry["hydrosheds_glofas"].limitations

    # Prohibited upstream source (solargis / grdc) fails closed
    bad_yaml = tmp_path / "bad_solargis.yaml"
    bad_yaml.write_text(
        """
schema: test
prohibited_upstream_sources:
  - solargis
  - grdc
sources:
  solargis_pro:
    display_name: Solargis Pro
    provider: Solargis
    license_id: Commercial
    commercial_safe: true
    technologies: [solar]
    spatial_resolution_desc: 250 m
    temporal_resolution_desc: 15-min
    period_desc: 2007-present
    lat_min: -60.0
    lat_max: 60.0
    lon_min: -180.0
    lon_max: 180.0
    uncertainty_band_pct: 3.0
    limitations: prohibited
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="prohibited"):
        load_open_data_registry(bad_yaml)

    bad_missing_ban = tmp_path / "bad_no_ban.yaml"
    bad_missing_ban.write_text(
        "schema: test\nprohibited_upstream_sources: [solargis]\nsources: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="grdc"):
        load_open_data_registry(bad_missing_ban)

    bad_root = tmp_path / "bad_root.yaml"
    bad_root.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        load_open_data_registry(bad_root)

    bad_empty_sources = tmp_path / "bad_empty_sources.yaml"
    bad_empty_sources.write_text(
        "schema: test\nprohibited_upstream_sources: [solargis, grdc]\nsources: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-empty"):
        load_open_data_registry(bad_empty_sources)

    bad_source_entry = tmp_path / "bad_source_entry.yaml"
    bad_source_entry.write_text(
        "schema: test\nprohibited_upstream_sources: [solargis, grdc]\nsources:\n  s1: not-a-map\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="mapping"):
        load_open_data_registry(bad_source_entry)


def test_site_screening_coverage_masks_and_byo_badges() -> None:
    # South Asia (Sri Lanka / Mannar): all 3 solar sources + BYO pyranometer
    lk_solar = evaluate_site_screening_badges(
        latitude=8.98,
        longitude=79.91,
        technology="solar",
        known_byo_sources=["kalpitiya_pyranometer.csv"],
    )
    assert isinstance(lk_solar, SiteScreeningPortfolio)
    assert lk_solar.known_count == 1
    assert lk_solar.modelled_count == 3
    assert lk_solar.missing_count == 0
    assert lk_solar.bankable is False
    assert lk_solar.release_authorized is False
    assert lk_solar.hold_union == HOLD_UNION
    assert lk_solar.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert "F-5" not in lk_solar.non_reliance_notice

    # Americas (Texas): PVGIS SARAH is missing while ARCO-ERA5 and NSRDB are modelled
    us_solar = evaluate_site_screening_badges(
        latitude=31.0,
        longitude=-100.0,
        technology="solar",
    )
    by_id = {b.source_id: b for b in us_solar.badges}
    assert by_id["pvgis_sarah"].coverage_status == CoverageStatus.MISSING
    assert by_id["nsrdb"].coverage_status == CoverageStatus.MODELLED
    assert by_id["arco_era5_zarr"].coverage_status == CoverageStatus.MODELLED
    assert us_solar.known_count == 0
    assert us_solar.modelled_count == 2
    assert us_solar.missing_count == 1

    # Nepal mini-hydro hits HydroSHEDS/GloFAS
    np_hydro = evaluate_site_screening_badges(
        latitude=28.2,
        longitude=83.9,
        technology="mini_hydro",
    )
    assert [b.source_id for b in np_hydro.badges] == ["hydrosheds_glofas"]
    assert np_hydro.modelled_count == 1

    # Standalone BESS has 0 resource sources unless BYO added
    bess = evaluate_site_screening_badges(
        latitude=8.98, longitude=79.91, technology="bess"
    )
    assert bess.badges == ()
    assert bess.modelled_count == 0

    # Prohibited BYO source name rejected
    with pytest.raises(ValueError, match="prohibited"):
        evaluate_site_screening_badges(
            latitude=8.98,
            longitude=79.91,
            technology="solar",
            known_byo_sources=["grdc_station_123.csv"],
        )


def test_screening_and_qc_models_forbid_bankable_or_hold_withdrawal() -> None:
    kwargs = dict(
        latitude=8.98,
        longitude=79.91,
        technology="wind",
        source_id="gwa_250m",
        provider="DTU",
        license_id="CC-BY-4.0",
        coverage_status=CoverageStatus.MODELLED,
        spatial_resolution_desc="250 m",
        temporal_resolution_desc="climatology",
        period_desc="2008-2017",
        uncertainty_band_pct=10.0,
        caveats=("screening",),
    )
    for bad in (
        {"bankable": True},
        {"release_authorized": True},
        {"hold_union": ()},
        {"non_reliance_notice": "Approved for lender reliance."},
    ):
        with pytest.raises(ValidationError):
            SiteScreeningBadge(**kwargs, **bad)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        SiteScreeningPortfolio(
            latitude=8.98,
            longitude=79.91,
            technology="wind",
            badges=(),
            known_count=0,
            modelled_count=0,
            missing_count=0,
            bankable=True,
        )

    with pytest.raises(ValidationError):
        MeasurementQcReceipt(
            source_filename="mast.csv",
            sha256="a" * 64,
            size_bytes=10,
            instrument=InstrumentKind.MET_MAST,
            value_column="value",
            unit="m/s",
            total_rows=1,
            valid_rows=1,
            missing_rows=0,
            duplicate_timestamps=0,
            non_monotonic_timestamps=0,
            out_of_range_count=0,
            flatline_point_count=0,
            spike_count=0,
            start_utc="2026-01-01T00:00:00+00:00",
            end_utc="2026-01-01T00:00:00+00:00",
            expected_interval_seconds=None,
            completeness_ratio=1.0,
            qc_status="PASS_SCREENING",
            findings=(),
            bankable=True,
        )


def test_measurement_qc_analytical_oracle_synthetic_anomalies() -> None:
    """TEST-01 oracle: inject exact counts of each anomaly and assert exact recovery."""
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    # 20-hour grid (0..19) with:
    # - 1 missing value (hour 2 = "")
    # - 1 non-numeric missing value (hour 3 = "NaN")
    # - 1 out-of-range reading (hour 4 = "92.0" > 75.0 m/s)
    # - 4-point non-zero flatline run (hours 6,7,8,9 = 8.25) -> 4 flatline points
    # - 1 step spike (hour 11 jumps from 8.5 to 30.0, delta 21.5 > 15.0; then hour 12 back to 9.0, delta 21.0 > 15.0 -> 2 spikes)
    # - 1 duplicate timestamp (extra row at hour 14)
    # - 1 non-monotonic timestamp (row at hour 16 placed after hour 17)
    rows: list[tuple[str, str]] = []
    for h in range(20):
        ts = (t0 + timedelta(hours=h)).isoformat()
        if h == 2:
            val = ""
        elif h == 3:
            val = "NaN"
        elif h == 4:
            val = "92.0"
        elif h in (6, 7, 8, 9):
            val = "8.25"
        elif h == 10:
            val = "8.5"
        elif h == 11:
            val = "30.0"
        elif h == 12:
            val = "9.0"
        else:
            val = f"{6.0 + 0.1 * h:.2f}"
        rows.append((ts, val))

    # Swap hours 16 and 17 to inject exactly 1 non-monotonic step (ts[17] < ts[16])
    rows[16], rows[17] = rows[17], rows[16]
    # Append 1 duplicate of hour 14 -> ts decreases once more from h19 to h14 (total 2 non-monotonic)!
    rows.append(((t0 + timedelta(hours=14)).isoformat(), "7.40"))

    raw = _make_csv_bytes(rows)
    expected_sha = hashlib.sha256(raw).hexdigest()

    receipt = run_measurement_qc(
        raw,
        filename="mannar_80m_mast.csv",
        instrument=InstrumentKind.MET_MAST,
        expected_interval_seconds=3600.0,
    )
    assert receipt.sha256 == expected_sha
    assert receipt.size_bytes == len(raw)
    assert receipt.unit == "m/s"
    assert receipt.total_rows == 21
    assert receipt.missing_rows == 2
    assert receipt.out_of_range_count == 1
    assert receipt.valid_rows == 18  # 21 - 2 missing - 1 out_of_range
    assert receipt.duplicate_timestamps == 1
    assert receipt.non_monotonic_timestamps == 2
    assert receipt.flatline_point_count == 4
    assert receipt.spike_count == 2
    # 17 unique valid hours out of 20 expected hourly steps = 0.85 < 0.90
    assert receipt.completeness_ratio == pytest.approx(17 / 20)
    assert receipt.qc_status == "FAIL_QC"
    assert receipt.bankable is False
    assert receipt.release_authorized is False
    assert receipt.hold_union == HOLD_UNION
    assert json.loads(receipt.model_dump_json())["sha256"] == expected_sha


@pytest.mark.parametrize(
    ("instrument", "unit", "clean_values", "warn_flatline"),
    [
        (InstrumentKind.MET_MAST, "m/s", [6.2, 6.5, 6.8, 7.1, 7.0], False),
        (InstrumentKind.LIDAR, "m/s", [8.0, 8.2, 8.4, 8.1, 7.9], False),
        # Nighttime zero irradiance (4 zeros) MUST NOT trigger flatline warning
        (InstrumentKind.PYRANOMETER, "W/m2", [0.0, 0.0, 0.0, 0.0, 120.0], False),
        (InstrumentKind.RIVER_GAUGE, "m3/s", [14.5, 14.5, 14.5, 14.5, 15.0], True),
    ],
)
def test_measurement_qc_all_instruments_clean_and_warn(
    instrument: InstrumentKind,
    unit: str,
    clean_values: list[float],
    warn_flatline: bool,
) -> None:
    t0 = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    rows = [
        ((t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ"), f"{v}")
        for i, v in enumerate(clean_values)
    ]
    raw = _make_csv_bytes(rows)
    receipt = run_measurement_qc(
        raw,
        filename=f"{instrument.value}_sample.csv",
        instrument=instrument,
    )
    assert receipt.unit == unit
    assert receipt.expected_interval_seconds == pytest.approx(3600.0)
    assert receipt.completeness_ratio == pytest.approx(1.0)
    if warn_flatline:
        assert receipt.qc_status == "WARN_SCREENING"
        assert receipt.flatline_point_count == 4
    else:
        assert receipt.qc_status == "PASS_SCREENING"
        assert receipt.flatline_point_count == 0


def test_measurement_qc_hostile_inputs() -> None:
    cfg: MeasurementQcConfig = load_measurement_qc_config()
    assert cfg.flatline_run_length == 4

    with pytest.raises(ValueError, match="empty"):
        run_measurement_qc(b"", filename="a.csv", instrument=InstrumentKind.MET_MAST)

    with pytest.raises(ValueError, match="UTF-8"):
        run_measurement_qc(
            b"\xff\xfe", filename="a.csv", instrument=InstrumentKind.MET_MAST
        )

    with pytest.raises(ValueError, match="columns"):
        run_measurement_qc(
            b"ts,ws\n2026-01-01T00:00:00Z,5.0\n",
            filename="a.csv",
            instrument=InstrumentKind.MET_MAST,
        )

    with pytest.raises(ValueError, match="no data rows"):
        run_measurement_qc(
            b"timestamp_utc,value\n",
            filename="a.csv",
            instrument=InstrumentKind.MET_MAST,
        )

    for bad_name in ("../secret.csv", "dir/a.csv", r"dir\a.csv", ".."):
        with pytest.raises(ValidationError):
            run_measurement_qc(
                b"timestamp_utc,value\n2026-01-01T00:00:00Z,5.0\n",
                filename=bad_name,
                instrument=InstrumentKind.MET_MAST,
            )

    # Bad non-numeric token counted as missing; -inf counted as out_of_range
    raw = _make_csv_bytes(
        [
            ("2026-01-01T00:00:00", "oops"),
            ("2026-01-01T01:00:00", "-inf"),
        ]
    )
    receipt = run_measurement_qc(
        raw, filename="bad_vals.csv", instrument=InstrumentKind.LIDAR
    )
    assert receipt.missing_rows == 1
    assert receipt.out_of_range_count == 1
    assert receipt.valid_rows == 0
    assert receipt.qc_status == "FAIL_QC"

    # Single-row CSV + trailing flatline run + invalid bounds/config branches
    single_row = _make_csv_bytes([("2026-01-01T00:00:00Z", "5.5")])
    single_rcpt = run_measurement_qc(
        single_row, filename="single.csv", instrument=InstrumentKind.MET_MAST
    )
    assert single_rcpt.expected_interval_seconds is None
    assert single_rcpt.completeness_ratio == pytest.approx(1.0)

    trailing_flat = _make_csv_bytes(
        [
            ("2026-01-01T00:00:00Z", "1.0"),
            ("2026-01-01T01:00:00Z", "4.2"),
            ("2026-01-01T02:00:00Z", "4.2"),
            ("2026-01-01T03:00:00Z", "4.2"),
            ("2026-01-01T04:00:00Z", "4.2"),
        ]
    )
    flat_rcpt = run_measurement_qc(
        trailing_flat, filename="flat_end.csv", instrument=InstrumentKind.MET_MAST
    )
    assert flat_rcpt.flatline_point_count == 4
    assert flat_rcpt.qc_status == "WARN_SCREENING"

    with pytest.raises(ValueError, match="expected_interval_seconds"):
        run_measurement_qc(
            single_row,
            filename="s.csv",
            instrument=InstrumentKind.MET_MAST,
            expected_interval_seconds=-10.0,
        )
    with pytest.raises(ValueError, match="Empty timestamp"):
        run_measurement_qc(
            _make_csv_bytes([("", "5.0")]),
            filename="empty_ts.csv",
            instrument=InstrumentKind.MET_MAST,
        )
    with pytest.raises(ValueError, match="not configured"):
        run_measurement_qc(
            single_row,
            filename="s.csv",
            instrument=InstrumentKind.PYRANOMETER,
            config=MeasurementQcConfig(
                min_completeness_ratio=0.9,
                max_gap_hours=24.0,
                flatline_run_length=4,
                instruments={
                    InstrumentKind.MET_MAST: cfg.instruments[InstrumentKind.MET_MAST]
                },
            ),
        )
    for bad_bounds in (
        {"unit": "   ", "min_valid": 0.0, "max_valid": 10.0, "max_step_change": 1.0},
        {
            "unit": "m/s",
            "min_valid": float("nan"),
            "max_valid": 10.0,
            "max_step_change": 1.0,
        },
        {"unit": "m/s", "min_valid": 20.0, "max_valid": 10.0, "max_step_change": 1.0},
        {"unit": "m/s", "min_valid": 0.0, "max_valid": 10.0, "max_step_change": 0.0},
    ):
        with pytest.raises(ValidationError):
            InstrumentBounds(**bad_bounds)  # type: ignore[arg-type]
    for comp, gap, flat in (
        (1.5, 24.0, 4),
        (0.9, 0.0, 4),
        (0.9, 24.0, 1),
    ):
        with pytest.raises(ValidationError):
            MeasurementQcConfig(
                min_completeness_ratio=comp,
                max_gap_hours=gap,
                flatline_run_length=flat,
                instruments=cfg.instruments,
            )

    # Screening registry & coordinate validation edge cases
    with pytest.raises(ValueError, match="numeric"):
        evaluate_site_screening_badges(latitude=True, longitude=80.0, technology="wind")
    with pytest.raises(ValueError, match="latitude"):
        evaluate_site_screening_badges(latitude=95.0, longitude=80.0, technology="wind")
    with pytest.raises(ValueError, match="longitude"):
        evaluate_site_screening_badges(latitude=8.0, longitude=185.0, technology="wind")
    with pytest.raises(ValueError, match="non-empty"):
        evaluate_site_screening_badges(
            latitude=8.0, longitude=80.0, technology="wind", known_byo_sources=["  "]
        )
    with pytest.raises(ValidationError):
        OpenDataSourceSpec(
            source_id="ok",
            display_name="OK",
            provider="Open",
            license_id="CC-BY-4.0",
            commercial_safe=False,
            technologies=("wind",),
            spatial_resolution_desc="1 km",
            temporal_resolution_desc="hourly",
            period_desc="2020+",
            lat_min=10.0,
            lat_max=0.0,
            lon_min=0.0,
            lon_max=10.0,
            uncertainty_band_pct=5.0,
            limitations="none",
        )
    with pytest.raises(ValidationError):
        OpenDataSourceSpec(
            source_id="ok",
            display_name="OK",
            provider="Open",
            license_id="CC-BY-4.0",
            commercial_safe=True,
            technologies=(),
            spatial_resolution_desc="1 km",
            temporal_resolution_desc="hourly",
            period_desc="2020+",
            lat_min=10.0,
            lat_max=0.0,
            lon_min=0.0,
            lon_max=10.0,
            uncertainty_band_pct=-1.0,
            limitations="none",
        )
