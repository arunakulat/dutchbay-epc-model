"""Automated BYO site-measurement QA/QC engine (#3050)."""

from __future__ import annotations

import csv
import hashlib
import io
import math
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from statistics import median
from typing import Any, Literal, Mapping, Optional

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.open_data_screening import DEFAULT_OPEN_DATA_CONFIG_PATH
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

_MISSING_TOKENS = frozenset({"", "na", "n/a", "nan", "null", "none", "-9999"})
_SHA256_MIN_LEN = 64  # arch01: SHA-256 hex digest length
_MIN_FLATLINE_RUN = 2  # arch01: minimum consecutive readings for flatline threshold


class InstrumentKind(str, Enum):
    """Supported field-measurement instrument families."""

    MET_MAST = "met_mast"
    LIDAR = "lidar"
    PYRANOMETER = "pyranometer"
    RIVER_GAUGE = "river_gauge"


class InstrumentBounds(BaseModel):
    """Physical range and spike threshold for one instrument family."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    unit: str
    min_valid: float
    max_valid: float
    max_step_change: float

    @model_validator(mode="after")
    def _validate_bounds(self) -> "InstrumentBounds":
        if not self.unit.strip():
            raise ValueError("unit must be non-empty")
        for val in (self.min_valid, self.max_valid, self.max_step_change):
            if not math.isfinite(val):
                raise ValueError("instrument bounds must be finite")
        if self.min_valid > self.max_valid:
            raise ValueError("min_valid must not exceed max_valid")
        if self.max_step_change <= 0:
            raise ValueError("max_step_change must be > 0")
        return self


class MeasurementQcConfig(BaseModel):
    """Config-first QA/QC thresholds loaded from ``conf/open_data_screening.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_completeness_ratio: float
    max_gap_hours: float
    flatline_run_length: int
    instruments: dict[InstrumentKind, InstrumentBounds]

    @model_validator(mode="after")
    def _validate_thresholds(self) -> "MeasurementQcConfig":
        if not (0.0 < self.min_completeness_ratio <= 1.0):
            raise ValueError("min_completeness_ratio must lie in (0, 1]")
        if not math.isfinite(self.max_gap_hours) or self.max_gap_hours <= 0:
            raise ValueError("max_gap_hours must be finite and > 0")
        if self.flatline_run_length < _MIN_FLATLINE_RUN:
            raise ValueError(f"flatline_run_length must be >= {_MIN_FLATLINE_RUN}")
        return self


class MeasurementQcFinding(BaseModel):
    """One structured QA/QC finding with severity and exact count."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: Literal[
        "non_monotonic_timestamp",
        "duplicate_timestamp",
        "missing_value",
        "out_of_range",
        "flatline_run",
        "spike_step",
        "low_completeness",
    ]
    severity: Literal["warning", "error"]
    count: int
    detail: str


class MeasurementQcReceipt(BaseModel):
    """Cryptographically hashed, non-bankable QA/QC receipt for a BYO CSV upload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_filename: str
    sha256: str
    size_bytes: int
    instrument: InstrumentKind
    value_column: str
    unit: str
    total_rows: int
    valid_rows: int
    missing_rows: int
    duplicate_timestamps: int
    non_monotonic_timestamps: int
    out_of_range_count: int
    flatline_point_count: int
    spike_count: int
    start_utc: Optional[str]
    end_utc: Optional[str]
    expected_interval_seconds: Optional[float]
    completeness_ratio: float
    qc_status: Literal["PASS_SCREENING", "WARN_SCREENING", "FAIL_QC"]
    findings: tuple[MeasurementQcFinding, ...]
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False

    @field_validator("source_filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        if (
            not value
            or value != value.strip()
            or "/" in value
            or "\\" in value
            or ".." in value
            or "\x00" in value
            or value in (".", "..")
            or Path(value).name != value
        ):
            raise ValueError(
                "source_filename must be a clean basename without path separators or '..'"
            )
        return value

    @field_validator("bankable", "release_authorized", mode="before")
    @classmethod
    def _strict_bool(cls, value: Any, info: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be a strict bool")
        return value

    @model_validator(mode="after")
    def _validate_receipt(self) -> "MeasurementQcReceipt":
        if len(self.sha256) != _SHA256_MIN_LEN:
            raise ValueError("sha256 must be a 64-char hex digest")
        if self.hold_union != HOLD_UNION:
            raise ValueError(f"hold_union must match active HOLD_UNION {HOLD_UNION!r}")
        check_no_hold_withdrawal(
            self.non_reliance_notice, "MeasurementQcReceipt.non_reliance_notice"
        )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        if HOLD_UNION:
            if self.bankable:
                raise ValueError(
                    f"bankable=True forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
            if self.release_authorized:
                raise ValueError(
                    f"release_authorized=True forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
        return self


def load_measurement_qc_config(
    path: Optional[Path] = None,
) -> MeasurementQcConfig:
    """Load QA/QC bounds and thresholds from ``conf/open_data_screening.yaml``."""
    config_path = path if path is not None else DEFAULT_OPEN_DATA_CONFIG_PATH
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or "measurement_qc" not in raw:
        raise ValueError("Config must declare 'measurement_qc' section")
    qc_raw = raw["measurement_qc"]
    if not isinstance(qc_raw, Mapping):
        raise ValueError("'measurement_qc' must be a mapping")
    instruments_raw = qc_raw.get("instruments")
    if not isinstance(instruments_raw, Mapping):
        raise ValueError("'measurement_qc.instruments' must be a mapping")
    instruments = {
        InstrumentKind(str(k)): InstrumentBounds(**dict(v))
        for k, v in instruments_raw.items()
    }
    return MeasurementQcConfig(
        min_completeness_ratio=float(qc_raw["min_completeness_ratio"]),
        max_gap_hours=float(qc_raw["max_gap_hours"]),
        flatline_run_length=int(qc_raw["flatline_run_length"]),
        instruments=instruments,
    )


def _parse_utc_timestamp(raw: str) -> datetime:
    text = raw.strip()
    if not text:
        raise ValueError("Empty timestamp cell")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _count_flatlines(
    ordered_values: list[float],
    run_threshold: int,
) -> int:
    if len(ordered_values) < run_threshold:
        return 0
    total_flagged = 0
    run_len = 1
    for idx in range(1, len(ordered_values)):
        curr = ordered_values[idx]
        prev = ordered_values[idx - 1]
        if curr != 0.0 and curr == prev:
            run_len += 1
        else:
            if run_len >= run_threshold:
                total_flagged += run_len
            run_len = 1
    if run_len >= run_threshold:
        total_flagged += run_len
    return total_flagged


def run_measurement_qc(
    raw_bytes: bytes,
    *,
    filename: str,
    instrument: InstrumentKind,
    timestamp_column: str = "timestamp_utc",
    value_column: str = "value",
    expected_interval_seconds: Optional[float] = None,
    config: Optional[MeasurementQcConfig] = None,
) -> MeasurementQcReceipt:
    """Run deterministic QA/QC checks on raw BYO measurement CSV bytes."""
    if not raw_bytes:
        raise ValueError("Measurement CSV payload is empty")
    if expected_interval_seconds is not None and (
        isinstance(expected_interval_seconds, bool)
        or not math.isfinite(expected_interval_seconds)
        or expected_interval_seconds <= 0
    ):
        raise ValueError("expected_interval_seconds must be finite and > 0")

    active_cfg = config if config is not None else load_measurement_qc_config()
    if instrument not in active_cfg.instruments:
        raise ValueError(f"Instrument {instrument.value!r} not configured in QC config")
    bounds = active_cfg.instruments[instrument]

    digest = hashlib.sha256(raw_bytes).hexdigest()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Measurement CSV must be valid UTF-8") from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("Measurement CSV has no header row")
    if (
        timestamp_column not in reader.fieldnames
        or value_column not in reader.fieldnames
    ):
        raise ValueError(
            f"Measurement CSV must contain columns {timestamp_column!r} and {value_column!r}"
        )

    total_rows = 0
    valid_rows = 0
    missing_rows = 0
    duplicate_timestamps = 0
    non_monotonic_timestamps = 0
    out_of_range_count = 0

    seen_ts: set[datetime] = set()
    all_ts: list[datetime] = []
    valid_series: list[tuple[datetime, float]] = []
    prev_ts: Optional[datetime] = None

    for row in reader:
        total_rows += 1
        ts = _parse_utc_timestamp(str(row.get(timestamp_column) or ""))
        if ts in seen_ts:
            duplicate_timestamps += 1
        seen_ts.add(ts)
        if prev_ts is not None and ts < prev_ts:
            non_monotonic_timestamps += 1
        prev_ts = ts
        all_ts.append(ts)

        raw_val = str(row.get(value_column) or "").strip()
        if raw_val.casefold() in _MISSING_TOKENS:
            missing_rows += 1
            continue
        try:
            numeric = float(raw_val)
        except ValueError:
            missing_rows += 1
            continue

        if (
            not math.isfinite(numeric)
            or numeric < bounds.min_valid
            or numeric > bounds.max_valid
        ):
            out_of_range_count += 1
            continue

        valid_rows += 1
        valid_series.append((ts, numeric))

    if total_rows == 0:
        raise ValueError("Measurement CSV contains no data rows")

    # Sort valid samples chronologically for spike and flatline evaluation
    ordered_valid = sorted(valid_series, key=lambda item: item[0])
    flatline_point_count = _count_flatlines(
        [val for _, val in ordered_valid],
        active_cfg.flatline_run_length,
    )
    spike_count = 0
    for idx in range(1, len(ordered_valid)):
        ts_prev, v_prev = ordered_valid[idx - 1]
        ts_curr, v_curr = ordered_valid[idx]
        if ts_curr > ts_prev and abs(v_curr - v_prev) > bounds.max_step_change:
            spike_count += 1

    start_ts = min(all_ts)
    end_ts = max(all_ts)
    unique_sorted_ts = sorted(seen_ts)
    inferred_interval = expected_interval_seconds
    if inferred_interval is None and len(unique_sorted_ts) >= 2:
        deltas = [
            (unique_sorted_ts[i] - unique_sorted_ts[i - 1]).total_seconds()
            for i in range(1, len(unique_sorted_ts))
            if unique_sorted_ts[i] > unique_sorted_ts[i - 1]
        ]
        if deltas:
            inferred_interval = float(median(deltas))

    unique_valid_ts = {ts for ts, _ in valid_series}
    if inferred_interval is not None and inferred_interval > 0 and end_ts > start_ts:
        expected_steps = (
            int(round((end_ts - start_ts).total_seconds() / inferred_interval)) + 1
        )
        completeness_ratio = min(1.0, len(unique_valid_ts) / max(1, expected_steps))
    else:
        completeness_ratio = min(1.0, len(unique_valid_ts) / max(1, len(seen_ts)))

    findings: list[MeasurementQcFinding] = []
    if non_monotonic_timestamps:
        findings.append(
            MeasurementQcFinding(
                category="non_monotonic_timestamp",
                severity="error",
                count=non_monotonic_timestamps,
                detail=f"{non_monotonic_timestamps} timestamp(s) decrease relative to prior row.",
            )
        )
    if duplicate_timestamps:
        findings.append(
            MeasurementQcFinding(
                category="duplicate_timestamp",
                severity="warning",
                count=duplicate_timestamps,
                detail=f"{duplicate_timestamps} duplicate timestamp row(s) detected.",
            )
        )
    if missing_rows:
        findings.append(
            MeasurementQcFinding(
                category="missing_value",
                severity="warning",
                count=missing_rows,
                detail=f"{missing_rows} missing or non-numeric measurement row(s).",
            )
        )
    if out_of_range_count:
        findings.append(
            MeasurementQcFinding(
                category="out_of_range",
                severity="error",
                count=out_of_range_count,
                detail=(
                    f"{out_of_range_count} reading(s) outside [{bounds.min_valid}, {bounds.max_valid}] {bounds.unit}."
                ),
            )
        )
    if flatline_point_count:
        findings.append(
            MeasurementQcFinding(
                category="flatline_run",
                severity="warning",
                count=flatline_point_count,
                detail=f"{flatline_point_count} point(s) in consecutive identical non-zero flatline runs.",
            )
        )
    if spike_count:
        findings.append(
            MeasurementQcFinding(
                category="spike_step",
                severity="warning",
                count=spike_count,
                detail=(
                    f"{spike_count} step change(s) exceeding {bounds.max_step_change} {bounds.unit}."
                ),
            )
        )
    if completeness_ratio < active_cfg.min_completeness_ratio:
        findings.append(
            MeasurementQcFinding(
                category="low_completeness",
                severity="error",
                count=1,
                detail=(
                    f"Completeness {completeness_ratio:.4f} is below required screening floor "
                    f"{active_cfg.min_completeness_ratio:.4f}."
                ),
            )
        )

    if valid_rows == 0 or any(f.severity == "error" for f in findings):
        qc_status: Literal["PASS_SCREENING", "WARN_SCREENING", "FAIL_QC"] = "FAIL_QC"
    elif findings:
        qc_status = "WARN_SCREENING"
    else:
        qc_status = "PASS_SCREENING"

    return MeasurementQcReceipt(
        source_filename=filename,
        sha256=digest,
        size_bytes=len(raw_bytes),
        instrument=instrument,
        value_column=value_column,
        unit=bounds.unit,
        total_rows=total_rows,
        valid_rows=valid_rows,
        missing_rows=missing_rows,
        duplicate_timestamps=duplicate_timestamps,
        non_monotonic_timestamps=non_monotonic_timestamps,
        out_of_range_count=out_of_range_count,
        flatline_point_count=flatline_point_count,
        spike_count=spike_count,
        start_utc=start_ts.isoformat(),
        end_utc=end_ts.isoformat(),
        expected_interval_seconds=inferred_interval,
        completeness_ratio=completeness_ratio,
        qc_status=qc_status,
        findings=tuple(findings),
    )


if __name__ == "__main__":  # pragma: no cover
    print(load_measurement_qc_config().model_dump_json(indent=2))
