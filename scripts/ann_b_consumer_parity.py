"""Opt-in ANN-B native consumer parity for one closed output bundle.

This verifier compares existing output bytes. It does not run the model,
recalculate formulas, establish producer authenticity or confer reliance.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import zipfile
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from openpyxl import load_workbook
from pydantic import ValidationError

from analytics.executive_workbook import (
    _RATIO_COVENANT_KEYS,
    _RATIO_KPI_KEYS,
    EQUITY_IRR_CAVEAT_LABEL,
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
)
from analytics.run_identity import RUN_IDENTITY_FIELDS

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        ReceiptRunIdentity,
        _identity,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        ReceiptRunIdentity,
        _identity,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )

ReceiptOrigin = Literal["retained", "retrospective"]
SCHEMA: Literal["dutchbay.ann-b.consumer-parity.v1"] = (
    "dutchbay.ann-b.consumer-parity.v1"
)
_FILES = ("summary.json", "kpis.json", "annual_rows.csv", "executive_workbook.xlsx")
_LIMIT = 64 * 1024 * 1024
_MAX_ROWS = 10000
_MAX_COLS = 256  # arch01: operational worksheet column scan cap for parity guard


@dataclass(frozen=True)
class ConsumerParityResult:
    """Bounded literal comparison, never an execution or reliance receipt."""

    schema: Literal["dutchbay.ann-b.consumer-parity.v1"]
    receipt_sha256: str
    receipt_origin: ReceiptOrigin
    run_identity: ReceiptRunIdentity
    invocation_config_sha256: str
    summary_kpis: int
    ratio_kpis: int
    annual_rows: int
    annual_workbook_cells: int
    annual_csv_cells: int
    excluded_ratio_disclosures: tuple[str, ...]
    finance_eligible: Literal[False] = False

    def to_json(self) -> str:
        """Serialize only the scoped comparison result; no file is written."""
        return json.dumps(
            asdict(self) | {"run_identity": self.run_identity.model_dump()},
            sort_keys=True,
            allow_nan=False,
        )


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ArtifactReceiptError(label)


def _scalar(value: Any) -> bool:
    return value is None or type(value) in (bool, int, float, str)


def _literal_equal(expected: Any, actual: Any) -> bool:
    if expected is None or type(expected) in (bool, str):
        return type(actual) is type(expected) and actual == expected
    if type(expected) is int:
        # Excel stores numbers as doubles; do not round large integer identities.
        return type(actual) in (int, float) and actual == expected
    if type(expected) is float and type(actual) in (int, float):
        return (
            math.isfinite(expected)
            and math.isfinite(actual)
            and math.isclose(expected, actual, rel_tol=1e-12, abs_tol=1e-8)
        )
    return False


def _year(value: Any) -> int | None:
    # Native annual rows may serialize an integral year as 1.0. Never use
    # approximate numeric tolerance for an identifier.
    if type(value) is int or (type(value) is float and value.is_integer()):
        return int(value) if abs(value) <= 2**53 else None
    return None


def _csv_year_equal(expected: Any, text: str) -> bool:
    try:
        value = Decimal(text)
        return value.is_finite() and value == _year(expected)
    except InvalidOperation:
        return False


def _csv_equal(expected: Any, text: str) -> bool:
    if expected is None:
        return text == ""
    if type(expected) is str:
        return text == expected
    if type(expected) is bool:
        return text == str(expected)
    if type(expected) is int:
        return bool(re.fullmatch(r"-?(0|[1-9][0-9]*)", text)) and int(text) == expected
    if type(expected) is float:
        try:
            return _literal_equal(expected, float(text))
        except (ValueError, OverflowError):
            return False
    return False


def _sheet_rows(workbook: Any, name: str) -> list[tuple[Any, ...]]:
    _require(name in workbook.sheetnames, f"missing workbook sheet: {name}")
    sheet = workbook[name]
    _require(
        sheet.sheet_state == "visible"
        and type(sheet.max_row) is int
        and type(sheet.max_column) is int
        and 1 <= sheet.max_row <= _MAX_ROWS
        and 1 <= sheet.max_column <= _MAX_COLS,
        f"unsupported workbook sheet dimensions or visibility: {name}",
    )
    rows: list[tuple[Any, ...]] = []
    for row in sheet.iter_rows():
        _require(
            len(rows) < _MAX_ROWS and len(row) <= _MAX_COLS,
            f"workbook sheet exceeds bound: {name}",
        )
        _require(
            not any(cell.data_type in ("f", "e") for cell in row),
            f"formula or error in literal workbook scope: {name}",
        )
        rows.append(tuple(cell.value for cell in row))
    return rows


def _metrics(rows: list[tuple[Any, ...]], name: str) -> dict[str, Any]:
    _require(bool(rows) and rows[0] == ("Metric", "Value"), f"invalid {name} header")
    values: dict[str, Any] = {}
    for row in rows[1:]:
        _require(len(row) == 2, f"invalid {name} metric row")
        key, value = row
        _require(
            type(key) is str and key not in values,
            f"duplicate or invalid {name} metric",
        )
        values[key] = value
    return values


def _verify_workbook(
    raw: bytes,
    expected: ArtifactExpectation,
    kpis: dict[str, Any],
    annual: list[dict[str, Any]],
) -> tuple[int, int, int, tuple[str, ...]]:
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        _require(
            len(entries) <= 1000
            and sum(e.file_size for e in entries) <= 4 * _LIMIT
            and len({e.filename for e in entries}) == len(entries),
            "workbook archive exceeds bounded unique inventory",
        )
    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=False)
    try:
        manifest = _sheet_rows(workbook, "Manifest")
        _require(manifest[0] == ("Field", "Value"), "invalid workbook manifest header")
        identity: dict[str, Any] = {}
        for row in manifest[1:]:
            _require(len(row) == 2, "invalid workbook manifest row")
            key, value = row
            _require(
                type(key) is str and key in RUN_IDENTITY_FIELDS and key not in identity,
                "unknown or duplicate workbook identity",
            )
            if key == "seed" and type(value) is str:
                _require(
                    bool(re.fullmatch(r"0|-?[1-9][0-9]*", value)),
                    "invalid manifest seed",
                )
                value = int(value)
            identity[key] = value
        _require(
            set(identity) == set(RUN_IDENTITY_FIELDS), "workbook run identity mismatch"
        )
        try:
            actual_identity = _identity(identity)
        except ValidationError as exc:
            raise ArtifactReceiptError("workbook run identity mismatch") from exc
        _require(
            actual_identity == expected.run_identity, "workbook run identity mismatch"
        )
        rows = _sheet_rows(workbook, "Summary")
        _require(
            len(rows) >= 4
            and rows[0] == (EXECUTIVE_WORKBOOK_F5_CAVEAT, None)
            and rows[1] == (None, None),
            "workbook HOLD notice or layout mismatch",
        )
        summary = _metrics(rows[2:], "Summary")
        scalar = {k: v for k, v in kpis.items() if _scalar(v)}
        _require(bool(scalar), "empty scalar KPI population")
        _require(
            set(summary) - {EQUITY_IRR_CAVEAT_LABEL} == set(scalar),
            "Summary scalar KPI population mismatch",
        )
        for key, value in scalar.items():
            _require(
                _literal_equal(value, summary[key]), f"Summary KPI mismatch: {key}"
            )
        ratios = _metrics(_sheet_rows(workbook, "Ratios"), "Ratios")
        ratio_keys = set(_RATIO_KPI_KEYS) & set(kpis)
        _require(
            ratio_keys <= set(ratios) <= ratio_keys | set(_RATIO_COVENANT_KEYS),
            "Ratios KPI population mismatch",
        )
        for key in ratio_keys:
            _require(
                _literal_equal(kpis[key], ratios[key]), f"Ratios KPI mismatch: {key}"
            )
        annual_cells = _sheet_rows(workbook, "Cashflow")
        headers = annual_cells[0]
        _require(
            len(headers) == len(set(headers)) and set(headers) == set(annual[0]),
            "Cashflow column population mismatch",
        )
        _require(
            len(annual_cells) == len(annual) + 1, "Cashflow row population mismatch"
        )
        for i, (reference, row) in enumerate(
            zip(annual, annual_cells[1:], strict=True), 1
        ):
            for key, value in zip(headers, row, strict=True):
                _require(
                    (
                        _year(reference[key]) == _year(value)
                        if key == "year"
                        else _literal_equal(reference[key], value)
                    ),
                    f"Cashflow mismatch: row {i}, {key}",
                )
        return (
            len(scalar),
            len(ratio_keys),
            len(annual) * len(headers),
            tuple(sorted(set(ratios) - ratio_keys)),
        )
    finally:
        workbook.close()


def verify_consumer_parity(
    root: Path,
    raw_receipt: bytes,
    *,
    trusted_sha256: str,
    expected: ArtifactExpectation,
    receipt_origin: ReceiptOrigin,
) -> ConsumerParityResult:
    """Verify a caller-pinned receipt and literal native output cells.

    The caller must establish the independent expectation and digest channel;
    retrospective capture is not an original execution receipt. All compared
    bytes are re-read through the canonical bounded descriptor reader and
    checked against the verified receipt before parsing.
    """
    _require(receipt_origin in ("retained", "retrospective"), "invalid receipt origin")
    verified = verify_closed_native(
        root, raw_receipt, trusted_sha256=trusted_sha256, expected=expected
    )
    inventory = {a.path: a for a in verified.native.artifacts}
    _require(set(_FILES) <= set(inventory), "required native consumer artifacts absent")
    workbook_plan = next(
        e for e in expected.emitters if e.flag == "emit_executive_workbook"
    )
    _require(
        workbook_plan.planned_status == "run"
        and "executive_workbook.xlsx" in workbook_plan.artifact_paths,
        "executive workbook not owned by a successful native emitter",
    )
    fd = _root_fd(root)
    payloads: dict[str, bytes] = {}
    try:
        for name in _FILES:
            observed, raw, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            if observed != inventory[name] or raw is None:
                raise ArtifactReceiptError(f"consumer artifact bytes changed: {name}")
            payloads[name] = raw
    finally:
        os.close(fd)
    summary = _json(payloads["summary.json"])
    kpis = _json(payloads["kpis.json"])
    _require(
        isinstance(kpis, dict)
        and isinstance(summary, dict)
        and json.dumps(kpis, sort_keys=True)
        == json.dumps(summary.get("kpis"), sort_keys=True),
        "native KPI JSON population or values mismatch",
    )
    annual = summary.get("annual_rows")
    _require(
        isinstance(annual, list) and 0 < len(annual) < _MAX_ROWS,
        "unsupported native annual row population",
    )
    _require(
        all(isinstance(row, dict) and bool(row) for row in annual), "invalid annual row"
    )
    keys = set(annual[0])
    _require(
        "year" in keys
        and len(keys) <= _MAX_COLS
        and all(
            set(row) == keys
            and all(_scalar(v) for v in row.values())
            and _year(row["year"]) is not None
            for row in annual
        ),
        "unsupported annual row fields",
    )
    _require(
        len({row["year"] for row in annual}) == len(annual), "duplicate annual year"
    )
    reader = csv.reader(
        StringIO(payloads["annual_rows.csv"].decode("utf-8"), newline=""), strict=True
    )
    header = next(reader, [])
    _require(
        len(header) == len(keys) and set(header) == keys,
        "annual CSV column population mismatch",
    )
    count = 0
    for i, row in enumerate(reader):
        _require(
            i < len(annual) and len(row) == len(header),
            "annual CSV row population mismatch",
        )
        for key, text in zip(header, row, strict=True):
            _require(
                (
                    _csv_year_equal(annual[i][key], text)
                    if key == "year"
                    else _csv_equal(annual[i][key], text)
                ),
                f"annual CSV mismatch: row {i + 1}, {key}",
            )
        count += 1
    _require(count == len(annual), "annual CSV row population mismatch")
    n_summary, n_ratio, n_workbook, excluded = _verify_workbook(
        payloads["executive_workbook.xlsx"], expected, kpis, annual
    )
    return ConsumerParityResult(
        schema=SCHEMA,
        receipt_sha256=trusted_sha256,
        receipt_origin=receipt_origin,
        run_identity=expected.run_identity,
        invocation_config_sha256=expected.invocation_config_sha256,
        summary_kpis=n_summary,
        ratio_kpis=n_ratio,
        annual_rows=count,
        annual_workbook_cells=n_workbook,
        annual_csv_cells=count * len(header),
        excluded_ratio_disclosures=excluded,
    )


def main() -> None:
    """Run the verifier against explicit caller-owned paths; emit JSON to stdout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--expectation", type=Path, required=True)
    parser.add_argument("--trusted-sha256", required=True)
    parser.add_argument(
        "--receipt-origin", choices=("retained", "retrospective"), required=True
    )
    args = parser.parse_args()
    result = verify_consumer_parity(
        args.root,
        args.receipt.read_bytes(),
        trusted_sha256=args.trusted_sha256,
        expected=ArtifactExpectation.model_validate_json(args.expectation.read_bytes()),
        receipt_origin=args.receipt_origin,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
