"""Native DBPL statutory-format synthetic forecast annex, exact ledger source."""

import json
from hashlib import sha256
from html import escape
from pathlib import Path
from typing import Any, Mapping

from analytics.contracts.ann_c_joint_pipeline import (
    SyntheticAnnJointRequest,
    execute_joint_ann,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf
from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html
from finance.ann_c_accounting_fixture import project_ann_c_books
from finance.ann_c_statement_schedules import statement_schedules
from finance.group_financial_statements import replay_statement_ledger

FILES = ("statutory_forecast.json", "statutory_forecast.html", "statutory_forecast.pdf")
RECEIPT = "statutory_forecast.receipt.json"


def _digest(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _json(p: Path, data: Any) -> None:
    p.write_text(
        json.dumps(data, sort_keys=True, indent=2, allow_nan=False, default=str) + "\n",
        encoding="utf-8",
    )


def _money(n: int) -> str:
    return f"{n/100:,.2f}" if n >= 0 else f"({-n/100:,.2f})"


def _table(title: str, head: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
    return (
        "<h2>"
        + escape(title)
        + "</h2><table><thead><tr>"
        + "".join("<th>" + escape(x) + "</th>" for x in head)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join("<td>" + escape(str(x)) + "</td>" for x in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table>"
    )


def emit_ann_c_accounting_statements(
    config: Mapping[str, Any],
    request: SyntheticAnnJointRequest,
    output_dir: Path,
    *,
    include_schedules: bool = False,
) -> dict[str, Any]:
    """Run the same actual joint coordinator, then project source-bound books."""
    if output_dir.exists() or type(request) is not SyntheticAnnJointRequest:
        raise ValueError("new dedicated accounting output directory required")
    if type(include_schedules) is not bool:
        raise ValueError("explicit schedule mode required")
    joint = execute_joint_ann(config, request)
    r = project_ann_c_books(joint)
    if include_schedules:
        r["statement_schedules"] = statement_schedules(r)
    years = r["years"]
    bs = [y["group"]["balance_sheet"] for y in years]
    pl = [y["group"]["income_statement"] for y in years]

    # All native report figures come from exact integer-cent statement outputs.
    # No KPI-to-account conversion or computation by the reporting template.
    def detail(title: str, values: list[int]) -> tuple[str, ...]:
        return (title, *map(_money, values))

    def b(label: str, key: str) -> tuple[str, ...]:
        return detail(label, [x[key] for x in bs])

    def a(label: str, category: str, key: str) -> tuple[str, ...]:
        return detail(label, [x[category][key] for x in bs])

    def p(label: str, key: str) -> tuple[str, ...]:
        return detail(label, [x[key] for x in pl])

    def q(label: str, category: str, key: str) -> tuple[str, ...]:
        return detail(label, [x[category][key] for x in pl])

    bsrows = [
        a("Cash and cash equivalents", "current_assets", "cash"),
        a("Recoverable VAT", "current_assets", "vat_receivable"),
        a("External trade receivables", "current_assets", "trade_receivables"),
        b("Total current assets", "total_current_assets_cents"),
        detail(
            "Property, plant and equipment, net",
            [
                x["noncurrent_assets"]["ppe_cost"]
                + x["noncurrent_assets"]["accumulated_depreciation"]
                for x in bs
            ],
        ),
        a("Construction in progress", "noncurrent_assets", "cip"),
        detail(
            "Right-of-use assets, net",
            [
                x["noncurrent_assets"]["rou_cost"]
                + x["noncurrent_assets"]["rou_accumulated_depreciation"]
                for x in bs
            ],
        ),
        a("Deferred tax assets", "noncurrent_assets", "deferred_tax_asset"),
        b("Total non-current assets", "total_noncurrent_assets_cents"),
        b("TOTAL ASSETS", "total_assets_cents"),
        a("Current senior borrowings", "current_liabilities", "debt_current"),
        a("VAT bridge loan", "current_liabilities", "vat_bridge_current"),
        a("Trade payables", "current_liabilities", "trade_payables"),
        a("Current income tax payable", "current_liabilities", "current_tax_payable"),
        a("Current lease liabilities", "current_liabilities", "lease_current"),
        b("Total current liabilities", "total_current_liabilities_cents"),
        a("Non-current senior borrowings", "noncurrent_liabilities", "debt_noncurrent"),
        a(
            "Non-current lease liabilities",
            "noncurrent_liabilities",
            "lease_noncurrent",
        ),
        a(
            "Deferred tax liabilities",
            "noncurrent_liabilities",
            "deferred_tax_liability",
        ),
        b("Total non-current liabilities", "total_noncurrent_liabilities_cents"),
        b("Total liabilities", "total_liabilities_cents"),
        b("Parent share capital", "share_capital_cents"),
        b("Retained earnings attributable to parent", "retained_earnings_cents"),
        b("Other comprehensive income reserve", "oci_reserve_cents"),
        b("Non-controlling interests", "nci_cents"),
        b("Total equity", "total_equity_cents"),
        b("TOTAL EQUITY AND LIABILITIES", "total_equity_and_liabilities_cents"),
        b("Balance check", "balance_check_cents"),
    ]
    plrows = [
        q("Revenue from external customers", "operating", "revenue"),
        q("Operating expenses", "operating", "operating_expense"),
        q("Depreciation", "operating", "depreciation"),
        q("ROU depreciation", "operating", "rou_depreciation"),
        p("Operating profit / (loss)", "operating_profit_cents"),
        detail(
            "Net investing result",
            [
                x["profit_before_financing_and_income_tax_cents"]
                - x["operating_profit_cents"]
                for x in pl
            ],
        ),
        p(
            "Profit before financing and income tax",
            "profit_before_financing_and_income_tax_cents",
        ),
        q("Finance expenses", "financing", "finance_expense"),
        q("Exchange differences on financing liabilities", "financing", "fx_financing"),
        p("Profit / (loss) before income tax", "profit_before_tax_cents"),
        q("Current income tax", "tax", "current_tax"),
        q("Deferred income tax", "tax", "deferred_tax"),
        p("PROFIT / (LOSS) FOR THE YEAR", "profit_cents"),
        p(
            "Attributable to owners of the parent",
            "profit_attributable_to_parent_cents",
        ),
        p(
            "Attributable to non-controlling interests",
            "profit_attributable_to_nci_cents",
        ),
        p("Other comprehensive income", "total_oci_cents"),
        p("TOTAL COMPREHENSIVE INCOME", "total_comprehensive_income_cents"),
        p(
            "Comprehensive income attributable to parent",
            "comprehensive_income_parent_cents",
        ),
        p("Comprehensive income attributable to NCI", "comprehensive_income_nci_cents"),
    ]
    # Refuse a new nonzero account outside the explicit report rows: no silent
    # omission of a future liability or expense from the statutory format.
    shown = {
        "current_assets": {"cash", "vat_receivable", "trade_receivables"},
        "noncurrent_assets": {
            "ppe_cost",
            "accumulated_depreciation",
            "cip",
            "rou_cost",
            "rou_accumulated_depreciation",
            "deferred_tax_asset",
        },
        "current_liabilities": {
            "debt_current",
            "vat_bridge_current",
            "trade_payables",
            "current_tax_payable",
            "lease_current",
        },
        "noncurrent_liabilities": {
            "debt_noncurrent",
            "lease_noncurrent",
            "deferred_tax_liability",
        },
        "operating": {
            "revenue",
            "operating_expense",
            "depreciation",
            "rou_depreciation",
        },
        "financing": {"finance_expense", "fx_financing"},
        "tax": {"current_tax", "deferred_tax"},
    }
    for vals in (*bs, *pl):
        for cat, keys in shown.items():
            if cat in vals and any(v for k, v in vals[cat].items() if k not in keys):
                raise ValueError("unpresented nonzero statutory forecast account")
    output_dir.mkdir(parents=True, exist_ok=False)
    _json(output_dir / FILES[0], r)
    digest = _digest(output_dir / FILES[0])
    head = ("LKR", *(str(x["scope"]["year"]) for x in years))
    body = [
        "<html><body><h1>Consolidated financial statement forecasts</h1><p>Illustrative synthetic group. Three annual periods ending 31 December, LKR. Statements use declared accounting assumptions, not authenticated legal entity ledgers. Not statutory accounts or a statement of SLFRS compliance.</p>",
        _table("Consolidated statement of financial position", head, bsrows),
        _table(
            "Consolidated statement of profit or loss and other comprehensive income",
            head,
            plrows,
        ),
    ]
    equity = [
        detail(
            "Opening total equity",
            [y["equity_rollforward_cents"]["opening"] for y in years],
        ),
        detail(
            "Total comprehensive income",
            [y["equity_rollforward_cents"]["comprehensive_income"] for y in years],
        ),
        detail(
            "Closing total equity",
            [y["equity_rollforward_cents"]["closing"] for y in years],
        ),
        b("Closing NCI", "nci_cents"),
    ]
    body.append(_table("Equity reconciliation", head, equity))
    if include_schedules:
        schedules = r["statement_schedules"]
        cf = schedules["cashflow"]

        def cfrow(label: str, key: str) -> tuple[str, ...]:
            return detail(label, [x[key] for x in cf])

        cash_rows = [cfrow("Opening cash", "opening_cash_cents")]
        for category in ("operating", "investing", "financing"):
            from finance.ann_c_statement_schedules import CASH_RULES

            for line in sorted({v[1] for v in CASH_RULES.values() if v[0] == category}):
                cash_rows.append(
                    detail(
                        line.replace("_", " ").capitalize(),
                        [x["cash_lines_cents"].get(line, 0) for x in cf],
                    )
                )
            cash_rows.append(
                cfrow("Net " + category + " cash flows", category + "_cents")
            )
        cash_rows.extend(
            [
                cfrow("Net change in cash", "net_change_cents"),
                cfrow("Closing cash", "closing_cash_cents"),
                cfrow("Cash reconciliation difference", "difference_cents"),
            ]
        )
        body.append(
            _table(
                "Consolidated statement of cash flows (direct method)", head, cash_rows
            )
        )
        body.append("<p>" + escape(schedules["policy"]) + "</p>")
        body.append(
            _table(
                "Operating cash reconciliation from profit",
                head,
                [cfrow("Profit for the year", "profit_cents")]
                + [
                    detail(
                        key.replace("-", " ").capitalize(),
                        [x["operating_bridge_cents"].get(key, 0) for x in cf],
                    )
                    for key in sorted(
                        {k for x in cf for k in x["operating_bridge_cents"]}
                    )
                ]
                + [cfrow("Net operating cash flows", "operating_cents")],
            )
        )
        body.append(
            _table(
                "Senior debt cash and noncash movements",
                head,
                [
                    detail(
                        k.replace("_cents", "").replace("_", " ").capitalize(),
                        [x["senior_debt"][k] for x in cf],
                    )
                    for k in (
                        "opening_cents",
                        "draw_cents",
                        "repayment_cents",
                        "capitalized_idc_cents",
                        "fx_cents",
                        "closing_cents",
                    )
                ],
            )
        )
        eq = schedules["equity"]
        body.append(
            _table(
                "Consolidated statement of changes in equity",
                head,
                [
                    detail(
                        k.replace("_cents", "").replace("_", " ").capitalize(),
                        [x[k] for x in eq],
                    )
                    for k in eq[0]
                    if k != "year"
                ],
            )
        )

    body.append(
        _table(
            "Consolidation elimination journal",
            ("Year", "Entity", "Counterparty / elimination", "LKR"),
            [
                (
                    y["scope"]["year"],
                    x["entity"],
                    x.get("counterparty", "Parent investment"),
                    _money(x.get("cents", x.get("investment_cents", 0))),
                )
                for y in years
                for x in y["eliminations"]
            ],
        )
    )
    body.append(
        _table(
            "Accounting policies and forecast assumptions",
            ("Policy", "Declared basis"),
            [
                (k.replace("_", " ").capitalize(), v)
                for k, v in r["book_policy"].items()
                if not k.endswith("_cents")
            ],
        )
    )
    body.append(
        "<h2>Standards and limitations</h2><p>SLFRS 10 paragraphs 5–7, 19–22 and B86–B88: direct control, consistent policies, elimination and NCI. SLFRS 18 presentation effective 2027; operating, investing, financing and income tax. LKAS 16 and 23: incurred qualifying cost and component depreciation; LKAS 12: current tax and temporary differences; LKAS 21: monetary retranslation. SLFRS 9, 15, 16 and IFRIC 12 remain subject to actual contract and measurement evidence.</p><p>"
        + escape(r["limitations"])
        + "</p><p>Not a complete statutory financial statement set: a statutory cash flow statement, full changes-in-equity disclosures, notes and independently reviewed legal/tax facts remain outside this annex.</p><p>Source: CA Sri Lanka SLFRS 10 and accounting standards index; IFRS Foundation issued standards index. Full source URLs in repository research note.</p></body></html>"
    )
    if include_schedules:
        body[-1] = body[-1].replace(
            "a statutory cash flow statement, full changes-in-equity disclosures, notes and independently reviewed legal/tax facts remain outside this annex.",
            "full notes, recognition assessments and independently reviewed legal/tax facts remain outside this annex. Cash flow and equity schedules are bounded synthetic forecasts.",
        )
    m = r["source_run_manifest"]
    f = DbplFurniture(
        document_id="ANN-ACCOUNTING-" + r["source_binding_sha256"][:12],
        version="v1",
        issue_date=m["generated_at"][:10],
        status="Draft - synthetic statutory-format forecast",
        banner="HOLD - internal engineering forecast",
        title="Consolidated financial statement forecasts",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(),
        revisions=(),
        provenance_lines=dbpl_render_provenance(),
        table_source="Executed ledger JSON SHA-256 " + digest,
    )
    html = to_dbpl_print_html("".join(body), f)
    (output_dir / FILES[1]).write_text(html, encoding="utf-8")
    (output_dir / FILES[2]).write_bytes(render_dbpl_pdf(html).pdf)
    rec = {
        "schema": "dutchbay.ann_c.accounting_annex_receipt.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": r["source_binding_sha256"],
        "source_run_manifest": m,
        "ledger_sha256": config_sha256({"ledger_inputs": r["ledger_inputs"]}),
        "statement_years": [y["scope"]["year"] for y in years],
        "files": {name: _digest(output_dir / name) for name in FILES},
    }
    if include_schedules:
        rec["statement_schedules_sha256"] = config_sha256(r["statement_schedules"])
    _json(output_dir / RECEIPT, rec)
    return {"receipt_sha256": _digest(output_dir / RECEIPT), **rec}


def verify_ann_c_accounting_statements(
    output_dir: Path, *, trusted_receipt_sha256: str, expected_binding_sha256: str
) -> dict[str, Any]:
    files = {x.name: x for x in output_dir.iterdir()}
    if (
        set(files) != set((*FILES, RECEIPT))
        or any(p.is_symlink() or not p.is_file() for p in files.values())
        or _digest(files[RECEIPT]) != trusted_receipt_sha256
    ):
        raise ValueError("annex inventory/receipt mismatch")
    rec = json.loads(files[RECEIPT].read_bytes())
    r = json.loads(files[FILES[0]].read_bytes())
    years = r["years"]
    if (
        rec.get("finance_eligible") is not False
        or rec.get("source_binding_sha256") != expected_binding_sha256
        or r["source_binding_sha256"] != expected_binding_sha256
        or r["source_run_manifest"] != rec["source_run_manifest"]
        or rec["files"] != {name: _digest(files[name]) for name in FILES}
        or rec["ledger_sha256"] != config_sha256({"ledger_inputs": r["ledger_inputs"]})
        or rec["statement_years"] != [y["scope"]["year"] for y in years]
        or any(y["group"]["balance_sheet"]["balance_check_cents"] for y in years)
    ):
        raise ValueError("annex source, ledger or artifact mismatch")
    if len(r["ledger_inputs"]) != len(years):
        raise ValueError("incomplete ledger year population")
    for ledger, year in zip(r["ledger_inputs"], years, strict=True):
        replay = replay_statement_ledger(ledger)
        if config_sha256(replay) != config_sha256(year):
            raise ValueError("exact statement ledger replay mismatch")
    if ("statement_schedules" in r) != ("statement_schedules_sha256" in rec):
        raise ValueError("schedule receipt missing")
    if "statement_schedules" in r:
        calculated = statement_schedules(r)
        if config_sha256(calculated) != config_sha256(r["statement_schedules"]) or rec[
            "statement_schedules_sha256"
        ] != config_sha256(calculated):
            raise ValueError("statement schedule replay mismatch")
    return dict(rec)
