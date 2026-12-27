"""Read-only verification of the held DFI workbook foundation.

Expected metadata, input records, registry (if retained), execution records and
workbook digest must come from independently retained producer inputs/evidence,
not from the workbook being checked. No Excel calculation or reliance promotion.
"""

from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from analytics.dfi_workbook import (
    CellRegistry,
    DfiWorkbookMetadata,
    WorkbookInputItem,
    project_module_execution_ledger,
    validate_ledger_against_execution_records,
)
from analytics.dfi_workbook.foundation import (
    CANONICAL_LEDGER_STATUSES,
    DFI_WORKBOOK_F5_CAVEAT,
    SCENARIO_NOTE_ROW_LABEL,
)
from app.reports.module_ledger import ModuleExecutionLedger, ModuleExecutionRecord


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ValueError(f"DFI workbook consumer: {label}")


def _literal(cell: Any, value: Any) -> bool:
    if value == "" or value is None:
        # OOXML empty inline strings reopen as None; no formula/error accepted.
        return cell.value in (None, "") and cell.data_type not in ("f", "e")
    if type(value) is bool:
        return cell.data_type == "b" and cell.value is value
    if type(value) in (int, float):
        return (
            cell.data_type == "n"
            and type(cell.value) in (int, float)
            and cell.value == value
        )
    return cell.data_type == "s" and type(cell.value) is str and cell.value == value


def verify_dfi_workbook(
    path: Path,
    *,
    trusted_sha256: str,
    metadata: DfiWorkbookMetadata | Mapping[str, object],
    inputs: Sequence[WorkbookInputItem | Mapping[str, object]],
    execution_records: (
        ModuleExecutionLedger | Sequence[ModuleExecutionRecord | Mapping[str, object]]
    ),
    registry: CellRegistry | None = None,
) -> dict[str, Any]:
    """Check all populated cells and formula expressions against source records.

    A workbook digest authenticates the bytes, not their financial meaning.
    Independently count the declared status population, without reading cached
    formula results. The execution records themselves are caller-trusted evidence.
    Only the three-sheet foundation contract is supported, not augmented books.
    """
    _require(
        path.suffix.lower() == ".xlsx" and path.is_file() and not path.is_symlink(),
        "unsupported artifact",
    )
    raw = path.read_bytes()
    _require(
        sha256(raw).hexdigest() == trusted_sha256, "trusted workbook digest mismatch"
    )
    meta = DfiWorkbookMetadata.model_validate(metadata)
    items = tuple(WorkbookInputItem.model_validate(i) for i in inputs)
    _require(
        bool(items) and len({i.key for i in items}) == len(items),
        "invalid input population",
    )
    projected = project_module_execution_ledger(execution_records)
    validate_ledger_against_execution_records(projected, execution_records)
    expected: dict[str, dict[str, Any]] = {
        name: {} for name in ("Control_Provenance", "Inputs", "Module_Ledger")
    }
    formulas: dict[str, str] = {}
    formats: dict[str, str] = {}

    def row(
        sheet: str,
        index: int,
        values: Sequence[Any],
        start: int = 1,  # arch01: 1-based Excel column start index
    ) -> None:
        for col, value in enumerate(values, start):
            expected[sheet][f"{get_column_letter(col)}{index}"] = value

    row("Control_Provenance", 1, (DFI_WORKBOOK_F5_CAVEAT,))
    row("Control_Provenance", 3, ("Field", "Value"))
    keys = (
        "project_name",
        "scenario_name",
        "run_mode",
        "config_sha256",
        "engine_version",
        "generated_at",
        "formula_boundary_note",
        "scenario_note",
    )
    for idx, key in enumerate(keys, 4):
        row(
            "Control_Provenance",
            idx,
            (
                SCENARIO_NOTE_ROW_LABEL if key == "scenario_note" else key,
                getattr(meta, key),
            ),
        )
    row(
        "Inputs",
        1,
        ("Key", "Section", "Label", "Value", "Unit", "Provenance", "Excel_Ref"),
    )
    if registry is not None:
        _require(
            registry.keys() == tuple(i.key for i in items),
            "CellRegistry key census mismatch",
        )
    for idx, item in enumerate(items, 2):
        ref = f"Inputs!$D${idx}"
        if registry is not None:
            cell_ref = registry.get(item.key)
            _require(
                (
                    cell_ref.sheet,
                    cell_ref.column,
                    cell_ref.row,
                    cell_ref.unit,
                    cell_ref.number_format,
                    cell_ref.provenance,
                    cell_ref.formula_ref(),
                )
                == (
                    "Inputs",
                    "D",
                    idx,
                    item.unit,
                    item.number_format,
                    item.provenance,
                    ref,
                ),
                "CellRegistry binding mismatch",
            )
        row(
            "Inputs",
            idx,
            (
                item.key,
                item.section,
                item.label,
                item.value,
                item.unit,
                item.provenance,
                ref,
            ),
        )
        formats[f"D{idx}"] = item.number_format
    row(
        "Module_Ledger",
        1,
        (
            "Module",
            "Stage",
            "Role",
            "Status",
            "Excel_Representation",
            "Reason",
            "Provenance_Ref",
        ),
    )
    row("Module_Ledger", 1, ("Status", "Count"), 9)
    for idx, entry in enumerate(projected, 2):
        row(
            "Module_Ledger",
            idx,
            (
                entry.module_path,
                entry.pipeline_stage,
                entry.role_description,
                entry.status,
                entry.excel_representation,
                entry.reason,
                entry.provenance_ref,
            ),
        )
    end = max(2, len(projected) + 1)
    for idx, status in enumerate(CANONICAL_LEDGER_STATUSES, 2):
        row("Module_Ledger", idx, (status,), 9)
        formulas[f"J{idx}"] = f"=COUNTIF(Module_Ledger!$D$2:$D${end}, I{idx})"
    total = len(CANONICAL_LEDGER_STATUSES) + 2
    row("Module_Ledger", total, ("Total",), 9)
    formulas[f"J{total}"] = f"=SUM(Module_Ledger!$J$2:$J${total-1})"
    wb = load_workbook(BytesIO(raw), data_only=False, read_only=False, keep_links=False)
    try:
        _require(wb.sheetnames == list(expected), "sheet inventory mismatch")
        for name, cells in expected.items():
            ws = wb[name]
            _require(ws.sheet_state == "visible", "hidden sheet")
            allowed_formulas = formulas if name == "Module_Ledger" else {}
            for addr, value in cells.items():
                _require(_literal(ws[addr], value), f"literal mismatch {name}!{addr}")
            for addr, formula in allowed_formulas.items():
                _require(
                    ws[addr].data_type == "f"
                    and ws[addr].value == formula
                    and ws[addr].number_format == "#,##0",
                    f"formula mismatch {name}!{addr}",
                )
            if name == "Inputs":
                for addr, fmt in formats.items():
                    _require(
                        ws[addr].number_format == fmt, f"format mismatch {name}!{addr}"
                    )
            # Bound iteration by the authored expected extent, refusing expanded sheets.
            extent = [ws[a] for a in (*cells, *allowed_formulas)]
            _require(
                ws.max_row <= max(c.row for c in extent)
                and ws.max_column <= max(c.column for c in extent),
                f"unexpected sheet extent {name}",
            )
            for cells_row in ws.iter_rows():
                for c in cells_row:
                    if c.value is not None:
                        _require(
                            c.coordinate in cells or c.coordinate in allowed_formulas,
                            f"unexpected cell {name}!{c.coordinate}",
                        )
            _require(
                not any(d.hidden for d in ws.row_dimensions.values())
                and not any(d.hidden for d in ws.column_dimensions.values()),
                f"hidden row or column {name}",
            )
        _require(
            set(str(x) for x in wb["Control_Provenance"].merged_cells.ranges)
            == {"A1:B1"}
            and not wb["Inputs"].merged_cells.ranges
            and not wb["Module_Ledger"].merged_cells.ranges,
            "merged cell layout mismatch",
        )
    finally:
        wb.close()
    count = Counter(e.status for e in projected)
    return {
        "workbook_sha256": trusted_sha256,
        "inputs": len(items),
        "ledger_rows": len(projected),
        "literal_cells": sum(map(len, expected.values())),
        "formula_cells": len(formulas),
        "registry_checked": registry is not None,
        "expected_status_counts": {s: count[s] for s in CANONICAL_LEDGER_STATUSES},
        "formula_recalculation_verified": False,
        "finance_eligible": False,
    }
