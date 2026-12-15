"""Held joint MC downside-exceedance table parity against native trial vectors."""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import zipfile
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from openpyxl import load_workbook

from analytics.core.covenant_breach import PROB_BREACH_RTOL
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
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

SCHEMA: Literal["dutchbay.ann-b.mc-downside-parity.v1"] = (
    "dutchbay.ann-b.mc-downside-parity.v1"
)
_LIMIT = 64 * 1024 * 1024
_METRICS = {
    "DSCR (min)": "dscr_min",
    "LLCR": "llcr",
    "PLCR": "plcr",
    "Project IRR": "project_irr",
    "Project NPV": "project_npv",
}
_HEADER = (
    "metric",
    "P50",
    "P90",
    "P95",
    "mean",
    "std",
    "defined_trials",
    "total_trials",
    "unavailable_trials",
    "mean_basis",
    "mean_count",
    "percentile_basis",
    "percentile_population_count",
    "percentile_direction",
    "defined_toy_count",
)
_RISK_NOTICE = "Trial-resized financing; P90/P95 are downside exceedance. Fixed-debt stress is separate."
_POP_NOTICE = "Raw engine statistics and population evidence; fixed-debt stress and capital-risk report tails retain their own bases."


@dataclass(frozen=True)
class MCDownsideParity:
    schema: Literal["dutchbay.ann-b.mc-downside-parity.v1"]
    receipt_sha256: str
    binding_sha256: str
    cohort_content_id: str
    trials: int
    dscr_floor: float
    risk_cells: int
    run_disclosure_cells: int
    scoped_vectors: tuple[str, ...]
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
    _require(type(value) in (int, float), f"invalid numeric observation: {label}")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ArtifactReceiptError(f"invalid numeric observation: {label}") from exc
    _require(math.isfinite(result), f"nonfinite observation: {label}")
    return result


def _pct(values: list[float], p: int) -> float:
    """Independent linear percentile oracle (not the export implementation)."""
    ordered = sorted(values)
    i, r = divmod((len(ordered) - 1) * p, 100)
    return math.fsum(
        (ordered[i] * (100 - r) / 100, ordered[min(i + 1, len(ordered) - 1)] * r / 100)
    )


def _same(actual: Any, expected: Any, label: str) -> None:
    if type(expected) is float:
        valid = math.isclose(
            _number(actual, label), expected, rel_tol=1e-12, abs_tol=1e-8
        )
    else:
        valid = type(actual) is type(expected) and actual == expected
    _require(valid, f"MC downside parity mismatch: {label}")


def _read(root: Path, pin: str) -> dict[str, bytes]:
    fd = _root_fd(root)
    try:
        _require(
            set(os.listdir(fd)) == set((*FILES, RECEIPT)), "joint inventory mismatch"
        )
        receipt, raw, _ = _read_artifact(fd, RECEIPT, retain_limit=_LIMIT)
        _require(
            raw is not None and receipt.sha256 == pin, "joint receipt digest mismatch"
        )
        assert raw is not None
        declared = _object(_json(raw), "receipt")
        hashes = _object(declared.get("files"), "receipt files")
        _require(set(hashes) == set(FILES), "joint receipt inventory mismatch")
        result = {RECEIPT: raw}
        for name in FILES:
            observed, raw, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            if raw is None or observed.sha256 != hashes[name]:
                raise ArtifactReceiptError(f"joint artifact digest mismatch: {name}")
            if name in (FILES[0], FILES[3]):
                result[name] = raw
        return result
    finally:
        os.close(fd)


def _sheet(
    book: Any, name: str, cols: int, max_rows: int, notice: str
) -> list[tuple[Any, ...]]:
    _require(name in book.sheetnames, f"missing sheet: {name}")
    sheet = book[name]
    _require(
        sheet.sheet_state == "visible"
        and type(sheet.max_row) is int
        and 4 <= sheet.max_row <= max_rows
        and sheet.max_column == cols,
        f"invalid sheet shape: {name}",
    )
    result: list[tuple[Any, ...]] = []
    for row in sheet.iter_rows():
        _require(len(result) < max_rows and len(row) == cols, f"sheet bound: {name}")
        _require(
            not any(c.data_type in ("f", "e") for c in row), f"nonliteral cell: {name}"
        )
        result.append(tuple(c.value for c in row))
    _require(
        len(result) >= 4
        and result[0] == (EXECUTIVE_WORKBOOK_F5_CAVEAT, *((None,) * (cols - 1)))
        and result[1] == (notice, *((None,) * (cols - 1)))
        and result[2] == (None,) * cols,
        f"MC HOLD or convention disclosure mismatch: {name}",
    )
    return result


def verify_mc_downside_parity(
    root: Path,
    *,
    trusted_receipt_sha256: str,
    expected_binding_sha256: str,
    expected_cohort: str,
    expected_dscr_floor: float,
) -> MCDownsideParity:
    """Verify only a complete finite held joint cohort and its literal MC_Risk table."""
    floor = _number(expected_dscr_floor, "caller DSCR floor")
    _require(floor > 0, "caller DSCR floor must be positive")
    raw = _read(root, trusted_receipt_sha256)
    receipt = verify_joint_ann_report(
        root,
        trusted_receipt_sha256=trusted_receipt_sha256,
        expected_binding_sha256=expected_binding_sha256,
        expected_cohort=expected_cohort,
    )
    _require(
        json.dumps(receipt, sort_keys=True)
        == json.dumps(_json(raw[RECEIPT]), sort_keys=True),
        "joint receipt changed",
    )
    data = _object(_json(raw[FILES[0]]), "joint report")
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
    native = _object(mc.get("native_trials"), "native trials")
    vectors: dict[str, list[float]] = {}
    for key in _METRICS.values():
        values = native.get(key)
        _require(
            isinstance(values, list) and len(values) == count,
            f"incomplete finite scope: {key}",
        )
        assert isinstance(values, list)
        vectors[key] = [_number(v, key) for v in values]
    dscr = vectors["dscr_min"]
    # Independent count with the canonical representation-noise tolerance;
    # strict x < floor alone would count sculpt-pinned roundoff as a breach.
    breach = (
        sum(v < floor and abs(v - floor) > PROB_BREACH_RTOL * abs(floor) for v in dscr)
        / count
    )
    breach_label = f"Prob(DSCR < {floor:.2f})"
    worst_label = "Worst-year DSCR (P95 downside)"
    expected_rows: dict[str, tuple[Any, ...]] = {}
    for label, key in _METRICS.items():
        vec = vectors[key]
        expected_rows[label] = (
            label,
            _pct(vec, 50),
            _pct(vec, 10),
            _pct(vec, 5),
            float(statistics.mean(vec)),
            float(statistics.stdev(vec)),
            count,
            count,
            0,
            "defined_trials",
            count,
            "defined_trials",
            count,
            "exceedance",
            0,
        )
    expected_rows[breach_label] = (
        breach_label,
        None,
        None,
        None,
        breach,
        None,
        count,
        count,
        0,
        "breach_probability_defined_trials",
        count,
        None,
        None,
        None,
        0,
    )
    expected_rows[worst_label] = (
        worst_label,
        None,
        None,
        None,
        _pct(dscr, 5),
        None,
        count,
        count,
        0,
        "p95_exceedance_defined_trials",
        count,
        "defined_trials",
        count,
        "exceedance",
        0,
    )
    expected_order = (
        "DSCR (min)",
        breach_label,
        worst_label,
        "LLCR",
        "PLCR",
        "Project IRR",
        "Project NPV",
    )
    wb_raw = raw[FILES[3]]
    with zipfile.ZipFile(BytesIO(wb_raw)) as archive:
        entries = archive.infolist()
        _require(
            len(entries) <= 1000
            and sum(e.file_size for e in entries) <= 4 * _LIMIT
            and len({e.filename for e in entries}) == len(entries),
            "workbook archive bound exceeded",
        )
    book = load_workbook(BytesIO(wb_raw), read_only=True, data_only=False)
    try:
        rows = _sheet(book, "MC_Risk", len(_HEADER), 11, _RISK_NOTICE)
        _require(
            rows[3] == _HEADER and tuple(r[0] for r in rows[4:]) == expected_order,
            "MC_Risk column or metric census mismatch",
        )
        for row in rows[4:]:
            for field, actual, wanted in zip(
                _HEADER, row, expected_rows[row[0]], strict=True
            ):
                _same(actual, wanted, f"{row[0]} {field}")
        pop = _sheet(book, "MC_Population", 3, 10000, _POP_NOTICE)
        _require(
            pop[3] == ("Section", "Field", "Value"), "MC_Population header mismatch"
        )
        fields = {
            "iterations": count,
            "failed_iterations": 0,
            "toy_fallback_count": 0,
            "dscr_floor": floor,
        }
        seen: set[str] = set()
        for section, field, value in pop[4:]:
            if section == "Run" and field in fields:
                _require(field not in seen, "duplicate MC run disclosure")
                _same(value, fields[field], f"MC run {field}")
                seen.add(field)
        _require(seen == set(fields), "missing MC run disclosure")
    finally:
        book.close()
    return MCDownsideParity(
        SCHEMA,
        trusted_receipt_sha256,
        expected_binding_sha256,
        expected_cohort,
        count,
        floor,
        len(expected_rows) * len(_HEADER),
        len(fields),
        tuple(vectors),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--trusted-receipt-sha256", required=True)
    parser.add_argument("--expected-binding-sha256", required=True)
    parser.add_argument("--expected-cohort", required=True)
    parser.add_argument("--expected-dscr-floor", type=float, required=True)
    args = parser.parse_args()
    print(
        verify_mc_downside_parity(
            args.root,
            trusted_receipt_sha256=args.trusted_receipt_sha256,
            expected_binding_sha256=args.expected_binding_sha256,
            expected_cohort=args.expected_cohort,
            expected_dscr_floor=args.expected_dscr_floor,
        ).to_json()
    )


if __name__ == "__main__":
    main()
