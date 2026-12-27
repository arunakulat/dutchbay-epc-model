#!/usr/bin/env python3
"""
Excel export script for DutchBay EPC Model analysis results.

Exports complete analysis to Excel with multiple sheets:
- Annual Cashflow: P&L with debt service components
- Debt Service Detail: Interest vs Principal breakdown
- Debt Covenants: DSCR against the scenario's own target, and tenor
- KPI Summary: Financial metrics

Every figure is the engine's own. A figure that the result does not carry stops the export;
it is never replaced by zero or by an assumed one (#2697).
"""

import logging
import math
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Canonical pipeline (#456): this script reads the finance result contract
# (annual_rows / debt_result / kpis), which is produced by pipeline_v14_enhanced —
# the legacy wind-only pipeline_v14 never returned those keys.
from analytics.pipeline_v14_enhanced import DSCR_COVENANT_EPSILON, run_v14_pipeline

_OPENPYXL_IMPORT_ERROR: ImportError | None = None
if TYPE_CHECKING:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
else:
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError as _exc:  # pragma: no cover - optional dependency guard
        openpyxl = None
        _OPENPYXL_IMPORT_ERROR = _exc

logger = logging.getLogger(__name__)

#: Rounding left when the engine's interest is taken off its debt service, in USD.
_PRINCIPAL_TOL_USD = 1e-6  # arch01: arithmetic rounding tolerance, not a model input

# Styles for Excel
if TYPE_CHECKING or openpyxl is not None:
    HEADER_FILL = PatternFill(
        start_color="1F4E78", end_color="1F4E78", fill_type="solid"
    )
    HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
    SUBHEADER_FILL = PatternFill(
        start_color="D9E1F2", end_color="D9E1F2", fill_type="solid"
    )
    SUBHEADER_FONT = Font(bold=True, size=10)
    TOTAL_FILL = PatternFill(
        start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"
    )
    TOTAL_FONT = Font(bold=True, size=10)
    BORDER = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )
else:  # pragma: no cover - optional dependency guard
    HEADER_FILL = None
    HEADER_FONT = None
    SUBHEADER_FILL = None
    SUBHEADER_FONT = None
    TOTAL_FILL = None
    TOTAL_FONT = None
    BORDER = None


def _figure(source: Mapping[Any, Any], key: Any, where: str) -> float:
    """``source[key]`` as a number, refused when the result does not carry one."""
    value = source.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} carries no number for {key!r}, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{where}.{key} is not finite: {value!r}")
    return float(value)


def debt_by_year(results: Mapping[str, Any]) -> list[dict[str, float | None]]:
    """Scheduled debt service, interest, principal and covenant DSCR per operating year.

    The service and interest are those of the engine's yearly rows, in which the first year
    carries the bridge period. The DSCR is the engine's ``dscr_by_year``, the one that the
    covenant is tested on; it is None in a year without scheduled debt service. A balloon
    settled after the tenor is not scheduled service and is not in these figures.
    """
    by_year = results["debt_result"]["dscr_by_year"]
    out: list[dict[str, float | None]] = []
    for row in results["annual_rows"]:
        year = _figure(row, "year", "annual_rows")
        if year not in by_year:
            raise ValueError(
                f"debt_result.dscr_by_year carries no operating year {year:g}"
            )
        service = _figure(row, "debt_service_total", "annual_rows")
        interest = _figure(row, "interest_usd", "annual_rows")
        dscr = by_year[year]
        out.append(
            {
                "year": year,
                "service": service,
                "interest": interest,
                "principal": service - interest,
                "dscr": (
                    None if dscr is None else _figure(by_year, year, "dscr_by_year")
                ),
            }
        )
    return out


def add_annual_cashflow_sheet(wb: openpyxl.Workbook, results: dict[str, Any]) -> None:
    """Add Annual Cashflow sheet with complete P&L and debt service."""
    ws = wb.create_sheet("Annual Cashflow", 0)

    annual_rows = results["annual_rows"]

    # Headers
    headers = [
        "Year",
        "Revenue (LKR)",
        "EBITDA (LKR)",
        "CFADS (LKR)",
        "Debt Service (USD)",
        "Interest (USD)",
        "Principal (USD)",
        "DSCR",
    ]

    ws.append(headers)
    header_row = ws[1]
    for cell in header_row:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Data rows
    for row_data, debt in zip(annual_rows, debt_by_year(results), strict=True):
        ws.append(
            [
                debt["year"],
                _figure(row_data, "revenue_lkr", "annual_rows"),
                _figure(row_data, "ebitda_lkr", "annual_rows"),
                _figure(row_data, "cfads_final_lkr", "annual_rows"),
                debt["service"],
                debt["interest"],
                debt["principal"],
                debt["dscr"],
            ]
        )

    # Format columns
    ws.column_dimensions["A"].width = 8
    for col in ["B", "C", "D", "E", "F", "G"]:
        ws.column_dimensions[col].width = 16
    ws.column_dimensions["H"].width = 10

    # Format cells
    for row_idx in range(2, len(annual_rows) + 2):
        ws[f"A{row_idx}"].alignment = Alignment(horizontal="center")
        for col in ["B", "C", "D", "E", "F", "G"]:
            cell = ws[f"{col}{row_idx}"]
            cell.number_format = "#,##0"
            cell.alignment = Alignment(horizontal="right")
            cell.border = BORDER
        ws[f"H{row_idx}"].number_format = "0.00"
        ws[f"H{row_idx}"].alignment = Alignment(horizontal="center")
        ws[f"H{row_idx}"].border = BORDER

    logger.info("Added Annual Cashflow sheet with %d rows", len(annual_rows))


def add_debt_service_detail_sheet(
    wb: openpyxl.Workbook, results: dict[str, Any]
) -> None:
    """Add Debt Service Detail sheet focusing on interest breakdown."""
    ws = wb.create_sheet("Debt Service Detail", 1)

    years = debt_by_year(results)

    # Title
    ws["A1"] = "DEBT SERVICE ANALYSIS - Interest vs Principal Breakdown"
    ws["A1"].font = HEADER_FONT
    ws["A1"].fill = HEADER_FILL
    ws.merge_cells("A1:H1")

    # Headers
    headers = [
        "Year",
        "Debt Service (USD)",
        "Interest (USD)",
        "Interest %",
        "Principal (USD)",
        "Principal %",
        "DSCR",
        "Status",
    ]
    ws.append([])  # Blank row
    ws.append(headers)

    header_row = ws[3]
    for cell in header_row:
        cell.fill = SUBHEADER_FILL
        cell.font = SUBHEADER_FONT
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Data rows
    for debt in years:
        service, interest, principal = (
            debt["service"] or 0.0,
            debt["interest"] or 0.0,
            debt["principal"] or 0.0,
        )
        if service <= 0.0:
            status = "No scheduled service"
        elif principal <= _PRINCIPAL_TOL_USD:
            status = "Interest-Only"
        else:
            status = "Amortizing"
        ws.append(
            [
                debt["year"],
                service,
                interest,
                interest / service if service > 0.0 else None,
                principal,
                principal / service if service > 0.0 else None,
                debt["dscr"],
                status,
            ]
        )

    # Format columns
    ws.column_dimensions["A"].width = 8
    for col in ["B", "C", "D", "E", "F"]:
        ws.column_dimensions[col].width = 16
    ws.column_dimensions["G"].width = 10
    ws.column_dimensions["H"].width = 15

    # Format cells
    for row_idx in range(4, len(years) + 4):
        ws[f"A{row_idx}"].alignment = Alignment(horizontal="center")
        ws[f"B{row_idx}"].number_format = '"$"#,##0'
        ws[f"C{row_idx}"].number_format = '"$"#,##0'
        ws[f"D{row_idx}"].number_format = "0.0%"
        ws[f"E{row_idx}"].number_format = '"$"#,##0'
        ws[f"F{row_idx}"].number_format = "0.0%"
        ws[f"G{row_idx}"].number_format = "0.00"
        ws[f"H{row_idx}"].alignment = Alignment(horizontal="left")

        for col in ["A", "B", "C", "D", "E", "F", "G", "H"]:
            ws[f"{col}{row_idx}"].border = BORDER

    logger.info("Added Debt Service Detail sheet")


def add_debt_covenants_sheet(wb: openpyxl.Workbook, results: dict[str, Any]) -> None:
    """Add Debt Covenants sheet tracking DSCR and tenor."""
    ws = wb.create_sheet("Debt Covenants", 2)

    debt_result = results["debt_result"]
    covenants = results["scenario_result"]["debt_covenants"]
    years = debt_by_year(results)

    # Summary stats
    ws["A1"] = "DEBT COVENANT COMPLIANCE"
    ws["A1"].font = HEADER_FONT
    ws["A1"].fill = HEADER_FILL
    ws.merge_cells("A1:D1")

    min_dscr = _figure(debt_result, "min_dscr", "debt_result")
    tenor_years = _figure(debt_result, "tenor_years", "debt_result")
    construction_years = _figure(debt_result, "construction_years", "debt_result")
    # The scenario's own Financing_Terms.target_dscr, as the pipeline tested it.
    target_dscr = _figure(covenants, "dscr_threshold", "debt_covenants")

    ws["A3"] = "Metric"
    ws["B3"] = "Value"
    for cell in [ws["A3"], ws["B3"]]:
        cell.fill = SUBHEADER_FILL
        cell.font = SUBHEADER_FONT
        cell.border = BORDER

    ws["A4"] = "Minimum DSCR"
    ws["B4"] = min_dscr
    ws["B4"].number_format = "0.00"

    ws["A5"] = "Tenor (years)"
    ws["B5"] = tenor_years

    ws["A6"] = "Construction Period (years)"
    ws["B6"] = construction_years

    ws["A7"] = "Result"
    ws["B7"] = f"{covenants['audit_status']}: {covenants['notes']}"

    # DSCR detail
    ws["A9"] = "Year-by-Year DSCR Analysis"
    ws["A9"].font = HEADER_FONT
    ws["A9"].fill = HEADER_FILL
    ws.merge_cells("A9:C9")

    headers = ["Year", "DSCR", "Target", "Status"]
    ws.append([])
    ws.append(headers)

    header_row = ws[11]
    for cell in header_row:
        cell.fill = SUBHEADER_FILL
        cell.font = SUBHEADER_FONT
        cell.border = BORDER

    for debt in years:
        dscr = debt["dscr"]
        if dscr is None:
            status = "No scheduled service"
        elif dscr >= target_dscr - DSCR_COVENANT_EPSILON:
            status = "✓ PASS"
        else:
            status = "✗ FAIL"
        ws.append([debt["year"], dscr, target_dscr, status])

    # Format
    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 12
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 12

    for row_idx in range(12, len(years) + 12):
        ws[f"B{row_idx}"].number_format = "0.00"
        ws[f"C{row_idx}"].number_format = "0.00"
        for col in ["A", "B", "C", "D"]:
            ws[f"{col}{row_idx}"].border = BORDER

    logger.info("Added Debt Covenants sheet")


def add_kpi_summary_sheet(wb: openpyxl.Workbook, results: dict[str, Any]) -> None:
    """Add KPI Summary sheet with financial metrics."""
    ws = wb.create_sheet("KPI Summary", 3)

    kpis = results["kpis"]
    debt_result = results["debt_result"]

    ws["A1"] = "KEY PERFORMANCE INDICATORS"
    ws["A1"].font = HEADER_FONT
    ws["A1"].fill = HEADER_FILL
    ws.merge_cells("A1:C1")

    ws["A3"] = "Metric"
    ws["B3"] = "Value"
    ws["C3"] = "Unit"
    for cell in [ws["A3"], ws["B3"], ws["C3"]]:
        cell.fill = SUBHEADER_FILL
        cell.font = SUBHEADER_FONT
        cell.border = BORDER

    row = 4
    total_interest = sum(debt["interest"] or 0.0 for debt in debt_by_year(results))
    # Without a solved rate the engine gives none or a 0.0 stand-in; its status says why.
    irr_status = str(kpis["project_irr_status"]).replace("_", " ")
    irr = (
        _figure(kpis, "project_irr", "kpis") if irr_status == "computed" else irr_status
    )

    metrics = [
        ("Project NPV", _figure(kpis, "project_npv", "kpis"), "USD"),
        ("Project IRR", irr, "% p.a."),
        ("Min DSCR", _figure(debt_result, "min_dscr", "debt_result"), "ratio"),
        ("Max Debt", _figure(kpis, "max_debt_usd", "kpis"), "USD"),
        ("Total Interest on Scheduled Service", total_interest, "USD"),
    ]

    for metric_name, value, unit in metrics:
        ws[f"A{row}"] = metric_name
        ws[f"B{row}"] = value
        ws[f"C{row}"] = unit

        ws[f"A{row}"].border = BORDER
        ws[f"B{row}"].border = BORDER
        ws[f"C{row}"].border = BORDER

        if isinstance(value, (int, float)):
            if "USD" in unit or "Debt" in metric_name or "Interest" in metric_name:
                ws[f"B{row}"].number_format = '"$"#,##0'
            elif "%" in unit:
                ws[f"B{row}"].number_format = "0.00%"
            else:
                ws[f"B{row}"].number_format = "0.00"

        row += 1

    ws.column_dimensions["A"].width = 25
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 12

    logger.info("Added KPI Summary sheet")


def export_to_excel(config_path: str, output_path: str) -> None:
    """Run complete analysis and export to Excel.

    Parameters
    ----------
    config_path : str
        Path to scenario YAML config
    output_path : str
        Path for output Excel file
    """
    if openpyxl is None:
        raise ImportError(
            "openpyxl is required for Excel export. Install with: pip install openpyxl"
        ) from _OPENPYXL_IMPORT_ERROR

    logger.info("Starting export: config=%s, output=%s", config_path, output_path)

    # Run pipeline
    logger.info("Running pipeline...")
    results = run_v14_pipeline(
        config_path,
        validation_mode="strict",
    )

    # Create workbook
    wb = openpyxl.Workbook()
    default_ws = wb.active  # a fresh Workbook always has one, but it is typed Optional
    if default_ws is not None:
        wb.remove(default_ws)  # Remove default sheet

    # Add sheets
    add_annual_cashflow_sheet(wb, results)
    add_debt_service_detail_sheet(wb, results)
    add_debt_covenants_sheet(wb, results)
    add_kpi_summary_sheet(wb, results)

    # Save workbook
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_file)

    logger.info("✅ Excel export complete: %s", output_file)
    print(f"\n✅ Analysis exported to: {output_file}")
    print("   - Annual Cashflow sheet with full P&L")
    print("   - Debt Service Detail with interest breakdown")
    print("   - Debt Covenants tracking")
    print("   - KPI Summary")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    if len(sys.argv) < 3:
        print("Usage: python export_to_excel.py <config_yaml> <output_xlsx>")
        print("\nExample:")
        print("  python export_to_excel.py scenarios/example.yaml out/analysis.xlsx")
        sys.exit(1)

    config_path = sys.argv[1]
    output_path = sys.argv[2]

    try:
        export_to_excel(config_path, output_path)
    except Exception as e:
        logger.error("Export failed: %s", e, exc_info=True)
        sys.exit(1)
