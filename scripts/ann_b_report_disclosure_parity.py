"""Supplemental held workbook disclosure parity for closed native outputs.

No debt/valuation calculations or covenant conclusions are recomputed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import zipfile
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from openpyxl import load_workbook

from analytics.equity_irr_caveat import equity_irr_caveat_from_run
from analytics.executive_workbook import (
    _DEBT_PERIOD_SERIES,
    _RATIO_COVENANT_KEYS,
    _RATIO_KPI_KEYS,
    _SCENARIO_SUMMARY_KEYS,
    EQUITY_IRR_CAVEAT_LABEL,
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
)

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )
else:
    from verify_native_artifact_receipt import (
        ArtifactExpectation,
        ArtifactReceiptError,
        _json,
        _read_artifact,
        _root_fd,
        verify_closed_native,
    )

SCHEMA: Literal["dutchbay.ann-b.report-disclosure-parity.v1"] = (
    "dutchbay.ann-b.report-disclosure-parity.v1"
)
_LIMIT = 64 * 1024 * 1024
_MAX_PERIODS = 9999  # arch01: operational safety bound on parsed table period count


@dataclass(frozen=True)
class ReportDisclosureParity:
    schema: Literal["dutchbay.ann-b.report-disclosure-parity.v1"]
    receipt_sha256: str
    receipt_origin: Literal["retained", "retrospective"]
    config_sha256: str
    invocation_config_sha256: str
    debt_periods: int
    debt_cells: int
    scenario_cells: int
    covenant_cells: int
    caveat_present: bool
    excluded_unaligned_debt_series: tuple[str, ...]
    finance_eligible: Literal[False] = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, allow_nan=False)


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ArtifactReceiptError(label)


def _object(value: Any, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"invalid native object: {label}")
    return dict(value)


def _same(actual: Any, expected: Any, label: str) -> None:
    if expected is None or type(expected) in (bool, str):
        valid = type(actual) is type(expected) and actual == expected
    elif type(expected) is int:
        valid = type(actual) in (int, float) and actual == expected
    elif type(expected) is float and type(actual) in (int, float):
        try:
            valid = (
                math.isfinite(expected)
                and math.isfinite(actual)
                and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-8)
            )
        except OverflowError:
            valid = False
    else:
        valid = False
    _require(valid, f"report disclosure mismatch: {label}")


def _rows(book: Any, name: str, nrows: int, ncols: int) -> list[tuple[Any, ...]]:
    _require(name in book.sheetnames, f"missing sheet: {name}")
    sheet = book[name]
    _require(
        sheet.sheet_state == "visible"
        and sheet.max_row == nrows
        and sheet.max_column == ncols,
        f"sheet shape or visibility mismatch: {name}",
    )
    result: list[tuple[Any, ...]] = []
    for row in sheet.iter_rows():
        _require(len(result) < nrows and len(row) == ncols, f"sheet row bound: {name}")
        _require(
            not any(c.data_type in ("f", "e") for c in row), f"formula or error: {name}"
        )
        result.append(tuple(c.value for c in row))
    _require(len(result) == nrows, f"sheet row population mismatch: {name}")
    return result


def _verify_sheets(
    raw: bytes, summary: dict[str, Any]
) -> tuple[int, int, int, int, bool, tuple[str, ...]]:
    kpis = _object(summary.get("kpis"), "kpis")
    debt = _object(summary.get("debt_result"), "debt_result")
    scenario = _object(summary.get("scenario_result"), "scenario_result")
    covenants = _object(scenario.get("debt_covenants"), "debt_covenants")
    equity = _object(summary.get("equity_distribution"), "equity_distribution")
    eq = _object(equity.get("equity_summary"), "equity_summary")
    if "equity_irr_ranks_reliably" in eq:
        _require(
            type(eq["equity_irr_ranks_reliably"]) is bool,
            "invalid ranking disclosure flag",
        )
    caveat = equity_irr_caveat_from_run(summary)
    _require(caveat is None or "equity_irr" in kpis, "caveat without equity IRR")
    periods = debt.get("timeline_periods")
    _require(
        type(periods) is int and 1 <= periods <= _MAX_PERIODS,
        "unsupported debt timeline",
    )
    assert type(periods) is int
    present = {k: debt[k] for k in _DEBT_PERIOD_SERIES if k in debt}
    _require(all(isinstance(v, list) for v in present.values()), "invalid debt series")
    aligned = {k: v for k, v in present.items() if len(v) == periods}
    excluded = tuple(sorted(set(present) - set(aligned)))
    _require(bool(aligned), "no aligned debt series")
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        _require(
            len(entries) <= 1000
            and sum(x.file_size for x in entries) <= 4 * _LIMIT
            and len({x.filename for x in entries}) == len(entries),
            "workbook archive bound exceeded",
        )
    book = load_workbook(BytesIO(raw), read_only=True, data_only=False)
    try:
        header = ("period", *aligned)
        rows = _rows(book, "DebtService", periods + 1, len(header))
        _require(rows[0] == header, "DebtService header mismatch")
        for i, row in enumerate(rows[1:]):
            _require(
                type(row[0]) is int and row[0] == i,
                "DebtService period identity mismatch",
            )
            for key, cell in zip(header[1:], row[1:], strict=True):
                _same(cell, aligned[key][i], f"DebtService period {i} {key}")
        scenario_expected = {"scenario_name": kpis.get("scenario_name")}
        for key in _SCENARIO_SUMMARY_KEYS:
            scenario_expected[key] = kpis.get(key)
            if key == "equity_irr":
                scenario_expected[EQUITY_IRR_CAVEAT_LABEL] = caveat
        rows = _rows(book, "ScenarioSummary", 2, len(scenario_expected))
        _require(rows[0] == tuple(scenario_expected), "ScenarioSummary header mismatch")
        for key, cell in zip(scenario_expected, rows[1], strict=True):
            _same(cell, scenario_expected[key], f"ScenarioSummary {key}")
        ratio_keys = tuple(k for k in _RATIO_KPI_KEYS if k in kpis)
        covenant_keys = tuple(k for k in _RATIO_COVENANT_KEYS if k in covenants)
        _require(bool(covenant_keys), "no covenant disclosure population")
        rows = _rows(book, "Ratios", 1 + len(ratio_keys) + len(covenant_keys), 2)
        _require(
            rows[0] == ("Metric", "Value")
            and tuple(r[0] for r in rows[1:]) == ratio_keys + covenant_keys,
            "Ratios disclosure population mismatch",
        )
        for key, cell in rows[1 + len(ratio_keys) :]:
            _same(cell, covenants[key], f"Ratios {key}")
        # Verify the presentation-only caveat is present exactly when the canonical
        # flag calls for it, and immediately follows the equity IRR row.
        scalar_keys = [
            k for k in sorted(kpis) if not isinstance(kpis[k], (list, tuple, dict))
        ]
        expected_keys = list(scalar_keys)
        if caveat is not None:
            expected_keys.insert(
                expected_keys.index("equity_irr") + 1, EQUITY_IRR_CAVEAT_LABEL
            )
        rows = _rows(book, "Summary", 3 + len(expected_keys), 2)
        _require(
            rows[0] == (EXECUTIVE_WORKBOOK_F5_CAVEAT, None)
            and rows[1] == (None, None)
            and rows[2] == ("Metric", "Value"),
            "Summary HOLD or layout mismatch",
        )
        _require(
            tuple(r[0] for r in rows[3:]) == tuple(expected_keys),
            "Summary caveat or key population mismatch",
        )
        if caveat is not None:
            _same(
                dict(rows[3:])[EQUITY_IRR_CAVEAT_LABEL],
                caveat,
                "Summary equity IRR caveat",
            )
    finally:
        book.close()
    return (
        periods,
        periods * len(header),
        len(scenario_expected),
        len(covenant_keys),
        caveat is not None,
        excluded,
    )


def verify_report_disclosure_parity(
    root: Path,
    raw_receipt: bytes,
    *,
    trusted_sha256: str,
    expected: ArtifactExpectation,
    receipt_origin: Literal["retained", "retrospective"],
) -> ReportDisclosureParity:
    """Verify the supplemental literal disclosures against pinned summary bytes."""
    _require(receipt_origin in ("retained", "retrospective"), "invalid receipt origin")
    receipt = verify_closed_native(
        root, raw_receipt, trusted_sha256=trusted_sha256, expected=expected
    )
    inventory = {a.path: a for a in receipt.native.artifacts}
    names = ("summary.json", "executive_workbook.xlsx")
    _require(set(names) <= set(inventory), "required report artifacts absent")
    plan = next(e for e in expected.emitters if e.flag == "emit_executive_workbook")
    _require(
        plan.planned_status == "run" and names[1] in plan.artifact_paths,
        "workbook emitter ownership absent",
    )
    payload: dict[str, bytes] = {}
    fd = _root_fd(root)
    try:
        for name in names:
            observed, raw, _ = _read_artifact(fd, name, retain_limit=_LIMIT)
            if raw is None or observed != inventory[name]:
                raise ArtifactReceiptError(f"report artifact bytes changed: {name}")
            payload[name] = raw
    finally:
        os.close(fd)
    summary = _object(_json(payload[names[0]]), "summary")
    periods, debt, scenario, covenants, caveat, excluded = _verify_sheets(
        payload[names[1]], summary
    )
    return ReportDisclosureParity(
        SCHEMA,
        trusted_sha256,
        receipt_origin,
        expected.run_identity.config_sha256,
        expected.invocation_config_sha256,
        periods,
        debt,
        scenario,
        covenants,
        caveat,
        excluded,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--expectation", type=Path, required=True)
    parser.add_argument("--trusted-sha256", required=True)
    parser.add_argument(
        "--receipt-origin", choices=("retained", "retrospective"), required=True
    )
    args = parser.parse_args()
    result = verify_report_disclosure_parity(
        args.root,
        args.receipt.read_bytes(),
        trusted_sha256=args.trusted_sha256,
        expected=ArtifactExpectation.model_validate_json(args.expectation.read_bytes()),
        receipt_origin=args.receipt_origin,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
