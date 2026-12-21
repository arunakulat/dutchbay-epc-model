"""Native held report of independent entity accounts and paired economic results."""

import json
from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Sequence

from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf
from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html
from finance.independent_entity_accounting import (
    PairPlan,
    execute_independent_pair,
    paired_execution,
)

FILES = (
    "independent_accounts.json",
    "independent_accounts.html",
    "independent_accounts.pdf",
)
RECEIPT = "independent_accounts.receipt.json"


def _hash(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _table(title: str, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    return (
        '<div class="dbpl-keep"><h2>'
        + escape(title)
        + "</h2><table><thead><tr>"
        + "".join("<th>" + escape(x) + "</th>" for x in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join("<td>" + escape(str(x)) + "</td>" for x in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def _money(cents: int) -> str:
    return f"{cents/100:,.2f}"


def emit_independent_accounts(
    plan: PairPlan,
    draws: tuple[tuple[str, Fraction], ...],
    out: Path,
    *,
    issue_date: date,
) -> dict[str, Any]:
    """Generate separate statements and a management-only external cash report."""
    if type(issue_date) is not date or out.exists() or out.is_symlink():
        raise ValueError("fresh output directory required")
    base = execute_independent_pair(plan)
    paired = paired_execution(plan, draws)
    result = {
        "schema": "dutchbay.independent_entity_report.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "statutory_consolidation": False,
        "base": base,
        "paired": paired,
    }
    out.mkdir(parents=True)
    (out / FILES[0]).write_text(
        json.dumps(result, sort_keys=True, indent=2, allow_nan=False) + "\n"
    )
    body = [
        "<html><body><p>Independent synthetic reporting entities, not a parent-subsidiary group. LKR unless otherwise specified. The shared infrastructure classifications are explicitly assumed for this test, not authenticated contractual rights. No storage capacity revenue is assumed.</p>"
    ]
    body.append(
        _table(
            "Separate contract recognition",
            ("Physical asset", "Accounting treatment", "Declared source"),
            [
                (k, v["mode"], v["rights_source"])
                for k, v in sorted(base["recognition_modes"].items())
            ],
        )
    )
    body.append(
        _table(
            "Single physical asset investment",
            ("Asset", "Total LKR", *sorted(base["opening"])),
            [
                (
                    k,
                    _money(v),
                    *(
                        _money(base["allocated_cost_cents"][k][e])
                        for e in sorted(base["opening"])
                    ),
                )
                for k, v in sorted(base["shared_asset_cost_cents"].items())
            ],
        )
    )
    for e in sorted(base["opening"]):
        ys = [(y["year"], y["entities"][e]) for y in base["years"]]
        body.append(
            _table(
                e + " — annual financial position (LKR)",
                ("Year", "Assets", "Liabilities", "Equity", "Cash"),
                [
                    (
                        y,
                        *(
                            _money(x["balance_sheet"][k])
                            for k in (
                                "assets_cents",
                                "liabilities_cents",
                                "equity_cents",
                                "cash_cents",
                            )
                        ),
                    )
                    for y, x in ys
                ],
            )
        )
        body.append(
            _table(
                e + " — annual income statement (LKR)",
                (
                    "Year",
                    "Energy revenue",
                    "Shared revenue",
                    "Depreciation",
                    "Impairment",
                    "Profit",
                ),
                [
                    (
                        y,
                        *(
                            _money(x["income_statement"][k])
                            for k in (
                                "energy_revenue_cents",
                                "shared_revenue_cents",
                                "depreciation_cents",
                                "impairment_cents",
                                "profit_cents",
                            )
                        ),
                    )
                    for y, x in ys
                ],
            )
        )
        body.append(
            _table(
                e + " — cashflow and equity reconciliation (LKR)",
                (
                    "Year",
                    "Operating cash",
                    "Financing cash",
                    "Closing cash",
                    "Opening equity",
                    "Closing equity",
                ),
                [
                    (
                        y,
                        _money(x["cashflow"]["operating_cents"]),
                        _money(x["cashflow"]["financing_cents"]),
                        _money(x["cashflow"]["closing_cents"]),
                        _money(x["equity"]["opening_cents"]),
                        _money(x["equity"]["closing_cents"]),
                    )
                    for y, x in ys
                ],
            )
        )
        body.append(
            _table(
                e + " — standalone debt and tax (LKR)",
                (
                    "Year",
                    "Debt service",
                    "Closing debt",
                    "Cash coverage",
                    "Current tax",
                    "Deferred liability",
                ),
                [
                    (
                        y,
                        _money(x["debt"]["service_cents"]),
                        _money(x["debt"]["closing_cents"]),
                        (
                            f'{float(Fraction(x["debt"]["cash_service_coverage"])):.3f}x'
                            if x["debt"]["cash_service_coverage"] is not None
                            else "N/A"
                        ),
                        _money(x["tax"]["current_cents"]),
                        _money(x["tax"]["dtl_cents"]),
                    )
                    for y, x in ys
                ],
            )
        )
    body.append(
        _table(
            "Reciprocal infrastructure settlement (LKR)",
            ("Year", "Contract", "Owner", "Customer", "Invoice", "Paid", "Outstanding"),
            [
                (
                    y["year"],
                    s["contract"],
                    s["owner"],
                    s["customer"],
                    *(
                        _money(s[k])
                        for k in ("invoice_cents", "paid_cents", "closing_cents")
                    ),
                )
                for y in base["years"]
                for s in y["settlements"]
            ],
        )
    )
    body.append(
        _table(
            "Management-only combined economics",
            (
                "Year",
                "External energy revenue",
                "External operating cash",
                "Reciprocal cash cancelled",
            ),
            [
                (
                    y["year"],
                    *(
                        _money(y["management"][k])
                        for k in (
                            "external_energy_revenue_cents",
                            "external_operating_cash_cents",
                            "reciprocal_cash_removed_once_cents",
                        )
                    ),
                )
                for y in base["years"]
            ],
        )
    )
    body.append("<p>" + escape(base["management"]["policy"]) + "</p>")
    body.append(
        _table(
            "Paired common FX input replay",
            ("Metric", "Result"),
            [
                ("Exact draw identities", len(draws)),
                ("Pair accounting statements", len(draws) * len(base["years"]) * 2),
                (
                    "Combined cash NPV, LKR",
                    f'{base["management"]["cash_npv_lkr"]:,.2f}',
                ),
                ("Population SHA-256", paired["population_sha256"]),
            ],
        )
    )
    body.append(
        "<p>"
        + escape(paired["limitations"])
        + "</p><h2>Limitations and basis</h2><p>"
        + escape(base["limitations"])
        + "</p><p>Detailed balance-sheet lines, expense and tax components, debt cashflows, component rollforwards, source-tagged energy and every journal are in the bound JSON. No consolidated balance sheet, group tax, combined covenant or legal ownership is inferred.</p></body></html>"
    )
    furniture = DbplFurniture(
        document_id="INDEPENDENT-ACCOUNTS-" + base["source_sha256"][:12],
        version="v1",
        issue_date=issue_date.isoformat(),
        status="Synthetic qualification only",
        banner="HOLD - independent entity accounting",
        title="Independent entity accounts and shared infrastructure",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(),
        revisions=(),
        provenance_lines=dbpl_render_provenance(),
        table_source="Source plan SHA-256 "
        + base["source_sha256"]
        + "; result JSON SHA-256 "
        + _hash(out / FILES[0]),
    )
    html = to_dbpl_print_html("".join(body), furniture)
    (out / FILES[1]).write_text(html)
    (out / FILES[2]).write_bytes(render_dbpl_pdf(html).pdf)
    receipt = {
        "schema": "dutchbay.independent_entity_receipt.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_sha256": base["source_sha256"],
        "issue_date": issue_date.isoformat(),
        "population_sha256": paired["population_sha256"],
        "result_sha256": config_sha256(result),
        "files": {n: _hash(out / n) for n in FILES},
    }
    (out / RECEIPT).write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
    return {**receipt, "receipt_sha256": _hash(out / RECEIPT)}


def _visible_rows(result: dict[str, Any]) -> list[list[list[str]]]:
    """Independent presentation oracle, based on integer cents and native result fields."""
    base, paired = result["base"], result["paired"]
    tables: list[list[list[str]]] = []

    def money(value: int) -> str:
        return f"{Decimal(value) / 100:,.2f}"

    def add(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
        tables.append([list(headers), *[[str(v) for v in row] for row in rows]])

    parties = sorted(base["opening"])
    add(
        ("Physical asset", "Accounting treatment", "Declared source"),
        [
            (k, v["mode"], v["rights_source"])
            for k, v in sorted(base["recognition_modes"].items())
        ],
    )
    add(
        ("Asset", "Total LKR", *parties),
        [
            (k, money(v), *(money(base["allocated_cost_cents"][k][e]) for e in parties))
            for k, v in sorted(base["shared_asset_cost_cents"].items())
        ],
    )
    for e in parties:
        years = [(y["year"], y["entities"][e]) for y in base["years"]]
        for section, headers, keys in (
            (
                "balance_sheet",
                ("Year", "Assets", "Liabilities", "Equity", "Cash"),
                ("assets_cents", "liabilities_cents", "equity_cents", "cash_cents"),
            ),
            (
                "income_statement",
                (
                    "Year",
                    "Energy revenue",
                    "Shared revenue",
                    "Depreciation",
                    "Impairment",
                    "Profit",
                ),
                (
                    "energy_revenue_cents",
                    "shared_revenue_cents",
                    "depreciation_cents",
                    "impairment_cents",
                    "profit_cents",
                ),
            ),
        ):
            add(headers, [(y, *(money(x[section][k]) for k in keys)) for y, x in years])
        add(
            (
                "Year",
                "Operating cash",
                "Financing cash",
                "Closing cash",
                "Opening equity",
                "Closing equity",
            ),
            [
                (
                    y,
                    *(
                        money(x["cashflow"][k])
                        for k in ("operating_cents", "financing_cents", "closing_cents")
                    ),
                    *(
                        money(x["equity"][k])
                        for k in ("opening_cents", "closing_cents")
                    ),
                )
                for y, x in years
            ],
        )
        add(
            (
                "Year",
                "Debt service",
                "Closing debt",
                "Cash coverage",
                "Current tax",
                "Deferred liability",
            ),
            [
                (
                    y,
                    money(x["debt"]["service_cents"]),
                    money(x["debt"]["closing_cents"]),
                    (
                        f'{float(Fraction(x["debt"]["cash_service_coverage"])):.3f}x'
                        if x["debt"]["cash_service_coverage"] is not None
                        else "N/A"
                    ),
                    money(x["tax"]["current_cents"]),
                    money(x["tax"]["dtl_cents"]),
                )
                for y, x in years
            ],
        )
    add(
        ("Year", "Contract", "Owner", "Customer", "Invoice", "Paid", "Outstanding"),
        [
            (
                y["year"],
                x["contract"],
                x["owner"],
                x["customer"],
                *(
                    money(x[k])
                    for k in ("invoice_cents", "paid_cents", "closing_cents")
                ),
            )
            for y in base["years"]
            for x in y["settlements"]
        ],
    )
    add(
        (
            "Year",
            "External energy revenue",
            "External operating cash",
            "Reciprocal cash cancelled",
        ),
        [
            (
                y["year"],
                *(
                    money(y["management"][k])
                    for k in (
                        "external_energy_revenue_cents",
                        "external_operating_cash_cents",
                        "reciprocal_cash_removed_once_cents",
                    )
                ),
            )
            for y in base["years"]
        ],
    )
    add(
        ("Metric", "Result"),
        [
            ("Exact draw identities", len(paired["draws"])),
            (
                "Pair accounting statements",
                len(paired["draws"]) * len(base["years"]) * len(parties),
            ),
            (
                "Combined cash NPV, LKR",
                f'{Decimal(str(base["management"]["cash_npv_lkr"])):,.2f}',
            ),
            ("Population SHA-256", paired["population_sha256"]),
        ],
    )
    return tables


class _VisibleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.table: list[list[str]] | None = None
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            if self.table is not None:
                raise ValueError("nested accounting HTML table")
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("th", "td") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None and self.table is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def verify_independent_visible_tables(
    result: dict[str, Any], out: Path
) -> dict[str, int]:
    """Compare native displayed cells; caller must separately authenticate result and files.

    PDF columns use header geometry rather than merged body-cell detection. Refuse
    unsupported layouts instead of searching for a matching number elsewhere on a page.
    This is a text parity check, not visual QA or an independent financial calculation.
    """
    try:
        import pymupdf
    except ImportError as exc:
        raise ValueError("visible accounting verification requires PyMuPDF") from exc
    expected = _visible_rows(result)
    parser = _VisibleTableParser()
    parser.feed((out / FILES[1]).read_text(encoding="utf-8"))
    parser.close()
    if parser.table is not None or parser.tables != expected:
        raise ValueError("independent accounting HTML table parity mismatch")
    observed: list[list[list[str]]] = []
    open_pdf: Any = pymupdf.open
    rectangle: Any = pymupdf.Rect
    with open_pdf(out / FILES[2]) as pdf:
        for page in pdf:
            if "HOLD" not in page.get_text():
                raise ValueError("independent accounting PDF missing HOLD")
            for table in page.find_tables().tables:
                header = [" ".join(str(v).split()) for v in table.header.names]
                cells = table.header.cells
                if not cells or any(c is None for c in cells) or table.header.external:
                    raise ValueError("unsupported accounting PDF header geometry")
                if (
                    observed
                    and len(observed) <= len(expected)
                    and header == observed[-1][0]
                    and len(observed[-1]) < len(expected[len(observed) - 1])
                ):
                    rows = observed[-1]
                else:
                    rows = [header]
                    observed.append(rows)
                for row in table.rows[1:]:
                    values: list[str] = []
                    for cell in cells:
                        rect = rectangle(cell[0], row.bbox[1], cell[2], row.bbox[3])
                        value = " ".join(page.get_textbox(rect).split())
                        if (
                            rows[0] == ["Metric", "Result"]
                            and len(values) == 1
                            and values[0] == "Population SHA-256"
                        ):
                            value = "".join(value.split())
                        values.append(value)
                    rows.append(values)
        pages = len(pdf)
    if observed != expected or not pages:
        raise ValueError("independent accounting PDF table parity mismatch")
    return {
        "tables": len(expected),
        "rows": sum(len(t) - 1 for t in expected),
        "cells": sum(len(r) for t in expected for r in t[1:]),
        "pdf_pages": pages,
    }


def verify_independent_accounts(
    plan: PairPlan,
    draws: tuple[tuple[str, Fraction], ...],
    out: Path,
    *,
    trusted_receipt_sha256: str,
) -> dict[str, Any]:
    """Verify exact inventory, bytes and full reexecution from explicit inputs."""
    paths = {p.name: p for p in out.iterdir()}
    if (
        set(paths) != set((*FILES, RECEIPT))
        or any(p.is_symlink() or not p.is_file() for p in paths.values())
        or _hash(paths[RECEIPT]) != trusted_receipt_sha256
    ):
        raise ValueError("independent report inventory mismatch")
    r = json.loads(paths[RECEIPT].read_bytes())
    d = json.loads(paths[FILES[0]].read_bytes())
    base = execute_independent_pair(plan)
    paired = paired_execution(plan, draws)
    expected = {
        "schema": "dutchbay.independent_entity_report.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "statutory_consolidation": False,
        "base": base,
        "paired": paired,
    }
    if (
        r["finance_eligible"] is not False
        or r["files"] != {n: _hash(paths[n]) for n in FILES}
        or r["source_sha256"] != base["source_sha256"]
        or r["population_sha256"] != paired["population_sha256"]
        or r["result_sha256"] != config_sha256(expected)
        or config_sha256(d) != config_sha256(expected)
    ):
        raise ValueError("independent report numerical replay mismatch")
    verify_independent_visible_tables(expected, out)
    return dict(r)
