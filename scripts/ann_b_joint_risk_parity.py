"""Read-only held joint ANN-C population and raw-band consumer verification."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import zipfile
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from openpyxl import load_workbook

from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports.ann_c_joint_emit import FILES, RECEIPT, verify_joint_ann_report

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
    )

SCHEMA: Literal["dutchbay.ann-b.joint-risk-parity.v1"] = (
    "dutchbay.ann-b.joint-risk-parity.v1"
)
_METRICS = ("plant_project_npv_usd", "group_project_npv_usd", "group_equity_npv_usd")
_DIGESTS = ("input_binding_sha256", "funding_register_sha256", "spv_register_sha256")
_COLUMNS = ("trial_index", *_METRICS, *_DIGESTS)
_LEVELS = (10, 50, 90)
_LIMIT = 64 * 1024 * 1024


@dataclass(frozen=True)
class JointRiskParityResult:
    schema: Literal["dutchbay.ann-b.joint-risk-parity.v1"]
    receipt_sha256: str
    binding_sha256: str
    cohort_content_id: str
    trials: int
    population_cells: int
    raw_json_band_values: int
    raw_workbook_band_values: int
    finance_eligible: Literal[False] = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, allow_nan=False)


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ArtifactReceiptError(label)


def _object(value: Any, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"invalid object: {label}")
    return dict(value)


def _number(value: Any, label: str) -> float:
    _require(type(value) in (float, int), f"invalid numeric value: {label}")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ArtifactReceiptError(f"invalid numeric value: {label}") from exc
    _require(math.isfinite(result), f"nonfinite numeric value: {label}")
    return result


def _close(a: Any, b: Any, label: str) -> None:
    _require(
        math.isclose(_number(a, label), _number(b, label), rel_tol=1e-12, abs_tol=1e-7),
        f"joint risk parity mismatch: {label}",
    )


def _raw_percentile(values: list[float], level: int) -> float:
    """Independent linear interpolation, not the producer's NumPy percentile."""
    ordered = sorted(values)
    low, remainder = divmod((len(ordered) - 1) * level, 100)
    high = min(low + 1, len(ordered) - 1)
    return math.fsum(
        (ordered[low] * ((100 - remainder) / 100), ordered[high] * (remainder / 100))
    )


def _read_bundle(root: Path, pin: str) -> dict[str, bytes]:
    # Apply canonical no-follow bounded reader before delegating to the
    # existing joint verifier. Require a quiescent caller-controlled root.
    fd = _root_fd(root)
    try:
        _require(
            set(os.listdir(fd)) == set((*FILES, RECEIPT)),
            "joint report inventory mismatch",
        )
        receipt, raw, _ = _read_artifact(fd, RECEIPT, retain_limit=_LIMIT)
        _require(
            raw is not None and receipt.sha256 == pin, "joint receipt digest mismatch"
        )
        assert raw is not None
        declared = _object(_json(raw), "joint receipt")
        hashes = _object(declared.get("files"), "joint receipt files")
        _require(set(hashes) == set(FILES), "joint receipt file inventory mismatch")
        result = {RECEIPT: raw}
        for name in FILES:
            artifact, raw, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            if raw is None or artifact.sha256 != hashes[name]:
                raise ArtifactReceiptError(f"joint artifact digest mismatch: {name}")
            if name in (FILES[0], FILES[3]):
                result[name] = raw
        return result
    finally:
        os.close(fd)


def _workbook_rows(
    workbook: Any, name: str, nrows: int, ncols: int
) -> list[tuple[Any, ...]]:
    _require(name in workbook.sheetnames, f"missing joint workbook sheet: {name}")
    sheet = workbook[name]
    _require(
        sheet.sheet_state == "visible"
        and sheet.max_row == nrows
        and sheet.max_column == ncols,
        f"joint workbook shape mismatch: {name}",
    )
    rows = []
    for row in sheet.iter_rows():
        _require(
            not any(c.data_type in ("f", "e") for c in row),
            f"nonliteral joint workbook cell: {name}",
        )
        rows.append(tuple(c.value for c in row))
    _require(
        len(rows) == nrows and all(len(r) == ncols for r in rows),
        f"joint workbook row mismatch: {name}",
    )
    _require(
        rows[0] == (F5_NON_RELIANCE_NOTICE, *((None,) * (ncols - 1))),
        f"joint workbook HOLD notice mismatch: {name}",
    )
    return rows


def verify_joint_risk_parity(
    root: Path,
    *,
    trusted_receipt_sha256: str,
    expected_binding_sha256: str,
    expected_cohort: str,
) -> JointRiskParityResult:
    """Verify pinned held report, trial identities, raw bands and literal cells.

    A trusted receipt is required from an independent channel; this does not
    certify the producer, source applicability, model calculation or reliance.
    """
    payload = _read_bundle(root, trusted_receipt_sha256)
    receipt = verify_joint_ann_report(
        root,
        trusted_receipt_sha256=trusted_receipt_sha256,
        expected_binding_sha256=expected_binding_sha256,
        expected_cohort=expected_cohort,
    )
    # Verify canonical reader and independently captured bytes agree.
    _require(
        json.dumps(receipt, sort_keys=True)
        == json.dumps(_json(payload[RECEIPT]), sort_keys=True),
        "joint receipt changed",
    )
    data = _object(_json(payload[FILES[0]]), "joint report")
    _require(
        data.get("schema") == "dutchbay.ann_c.joint_report.v1"
        and data.get("synthetic_only") is True
        and data.get("finance_eligible") is False,
        "joint report not held synthetic",
    )
    mc = _object(data.get("mc"), "mc")
    count = receipt.get("n_trials")
    _require(
        type(count) is int
        and 2 <= count <= 200
        and type(mc.get("iterations")) is int
        and mc["iterations"] == count,
        "joint trial count mismatch",
    )
    assert type(count) is int
    pop, trials = mc.get("joint_population"), mc.get("trial_receipts")
    _require(
        isinstance(pop, list)
        and isinstance(trials, list)
        and len(pop) == len(trials) == count,
        "joint population census mismatch",
    )
    native = _object(mc.get("native_trials"), "native trials").get("project_npv")
    _require(
        isinstance(native, list) and len(native) == count,
        "native project population mismatch",
    )
    assert (
        isinstance(pop, list) and isinstance(trials, list) and isinstance(native, list)
    )
    columns: dict[str, list[float]] = {key: [] for key in _METRICS}
    for i, (raw, trial_raw) in enumerate(zip(pop, trials, strict=True)):
        row, trial = _object(raw, "population row"), _object(trial_raw, "trial receipt")
        _require(
            set(row) == set(_COLUMNS)
            and type(row["trial_index"]) is int
            and row["trial_index"] == i
            and type(trial.get("trial_index")) is int
            and trial["trial_index"] == i,
            "joint trial identity mismatch",
        )
        _require(
            trial.get("synthetic_only") is True
            and trial.get("finance_eligible") is False,
            "joint trial not held synthetic",
        )
        funding = _object(trial.get("funding"), "trial funding")
        spv = _object(
            _object(trial.get("spv"), "trial spv").get("scope"), "trial spv scope"
        )
        pins = (
            trial.get("input_binding_sha256"),
            funding.get("register_sha256"),
            spv.get("register_sha256"),
        )
        for key, pin in zip(_DIGESTS, pins, strict=True):
            _require(
                type(row[key]) is str
                and bool(re.fullmatch(r"[0-9a-f]{64}", row[key]))
                and row[key] == pin,
                "joint trial source identity mismatch",
            )
        for key in _METRICS:
            value = _number(row[key], key)
            _require(
                value == _number(trial.get(key), key),
                "joint trial metric identity mismatch",
            )
            columns[key].append(value)
        _require(
            columns[_METRICS[0]][-1] == _number(native[i], "native project NPV"),
            "native project metric identity mismatch",
        )
    bands = _object(mc.get("bands"), "bands")
    _require(set(bands) == set(_METRICS), "joint raw band metric inventory mismatch")
    derived = {}
    for metric in _METRICS:
        band = _object(bands[metric], "raw band")
        _require(
            set(band) == {f"raw_p{level}" for level in _LEVELS},
            "joint raw band level inventory mismatch",
        )
        values = tuple(_raw_percentile(columns[metric], level) for level in _LEVELS)
        for level, value in zip(_LEVELS, values, strict=True):
            _close(band[f"raw_p{level}"], value, f"{metric} raw P{level}")
        derived[metric] = values
    raw = payload[FILES[3]]
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        _require(
            len(entries) <= 1000
            and sum(e.file_size for e in entries) <= 4 * _LIMIT
            and len({e.filename for e in entries}) == len(entries),
            "joint workbook archive bound exceeded",
        )
    book = load_workbook(BytesIO(raw), read_only=True, data_only=False)
    try:
        rows = _workbook_rows(book, "Joint MC population", count + 2, len(_COLUMNS))
        headers = rows[1]
        _require(
            len(set(headers)) == len(_COLUMNS) and set(headers) == set(_COLUMNS),
            "joint workbook column inventory mismatch",
        )
        for ref, workbook_row in zip(pop, rows[2:], strict=True):
            for key, cell_value in zip(headers, workbook_row, strict=True):
                if key in _METRICS:
                    _close(cell_value, ref[key], f"workbook population {key}")
                else:
                    _require(
                        type(cell_value) is type(ref[key]) and cell_value == ref[key],
                        f"workbook population identity mismatch: {key}",
                    )
        rows = _workbook_rows(book, "Joint MC bands", len(_METRICS) + 2, 4)
        _require(
            rows[1] == ("Metric", "Raw P10 USD", "Raw P50 USD", "Raw P90 USD"),
            "joint raw workbook band header mismatch",
        )
        seen = set()
        for metric, *workbook_values in rows[2:]:
            _require(
                metric in derived and metric not in seen,
                "joint workbook band metric mismatch",
            )
            seen.add(metric)
            for cell_value, expected in zip(
                workbook_values, derived[metric], strict=True
            ):
                _close(cell_value, expected, f"workbook raw band {metric}")
    finally:
        book.close()
    return JointRiskParityResult(
        SCHEMA,
        trusted_receipt_sha256,
        expected_binding_sha256,
        expected_cohort,
        count,
        count * len(_COLUMNS),
        len(_METRICS) * len(_LEVELS),
        len(_METRICS) * len(_LEVELS),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--trusted-receipt-sha256", required=True)
    parser.add_argument("--expected-binding-sha256", required=True)
    parser.add_argument("--expected-cohort", required=True)
    args = parser.parse_args()
    print(
        verify_joint_risk_parity(
            args.root,
            trusted_receipt_sha256=args.trusted_receipt_sha256,
            expected_binding_sha256=args.expected_binding_sha256,
            expected_cohort=args.expected_cohort,
        ).to_json()
    )


if __name__ == "__main__":
    main()
