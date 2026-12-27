"""Private accounting annexure from a manifest-bound canonical scenario."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

from analytics.casper.casper_payload import build_casper_payload
from analytics.reproducible_workbook import (
    save_openpyxl_workbook_regular,
    write_exclusive_regular_file_bytes,
    write_regular_file_bytes,
    write_regular_file_text,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.scenario_loader import load_scenario_config
from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf
from app.reports.lender_report_emit import DbplFurniture, _escape, to_dbpl_print_html
from finance.project_accounting_bridge import run_request


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n"
    write_exclusive_regular_file_bytes(
        path, text.encode("utf-8"), label="project_accounting_json"
    )


_DETERMINATION_COLUMNS = (
    ("Determination", "id"),
    ("Subject", "label"),
    ("Legal entity", "entity"),
    ("Jurisdiction", "jurisdiction"),
    ("Status", "source_text"),
    ("Treatment in the main results", "treatment_in_use"),
)


def _workbook(
    r: dict[str, Any], path: Path, determinations: dict[str, Any] | None
) -> None:
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "Control"

    def append(sh: Any, values: Sequence[Any]) -> None:
        sh.append(list(values))
        for c in sh[sh.max_row]:
            if isinstance(c.value, str):
                c.data_type = "s"

    append(overview, [F5_NON_RELIANCE_NOTICE])
    for key in ("schema", "scenario_sha256", "request_sha256", "receipt_sha256"):
        append(overview, [key, r[key]])
    append(overview, ["Authority", r["accounting"]["authority"]])
    append(overview, ["Limits", r["accounting"]["limitations"]])
    annual = wb.create_sheet("AssessmentBridge")
    rows = r["accounting"]["rows"]
    columns = [k for k, v in rows[0].items() if not isinstance(v, (dict, list))]
    append(annual, columns)
    for row in rows:
        append(annual, [row[k] for k in columns])
    for title, key in (
        ("TaxAssessment", "tax_assessment"),
        ("PPE", "asset_rollforward"),
        ("Loan", "loan"),
        ("Lease", "lease"),
    ):
        sh = wb.create_sheet(title)
        cols = list(rows[0][key])
        append(sh, ["assessment_year", *cols])
        for row in rows:
            append(
                sh,
                [
                    row["assessment_year"],
                    *[
                        (
                            json.dumps(
                                row[key][k], sort_keys=True, separators=(",", ":")
                            )
                            if isinstance(row[key][k], (dict, list))
                            else row[key][k]
                        )
                        for k in cols
                    ],
                ],
            )
    sh = wb.create_sheet("TemporaryDifferences")
    cols = list(rows[0]["component_temporary_differences"][0])
    append(sh, ["assessment_year", *cols])
    for row in rows:
        for item in row["component_temporary_differences"]:
            append(sh, [row["assessment_year"], *[item[k] for k in cols]])
    for title, key in (
        ("SharedInvoices", "shared_rows"),
        ("PrivateImports", "private_imports"),
    ):
        sh = wb.create_sheet(title)
        if r[key]:
            cols = list(r[key][0])
            append(sh, cols)
            for row in r[key]:
                append(sh, [row[k] for k in cols])
    sh = wb.create_sheet("CountryBaskets")
    append(
        sh,
        ["Country", "Reporting entity", "Currency", "Project", "Line", "Exact amount"],
    )
    for b in r["country_baskets"]:
        for project, totals in b["projects"].items():
            for k, v in totals.items():
                append(
                    sh,
                    [
                        b["jurisdiction"],
                        b["reporting_entity"],
                        b["currency"],
                        project,
                        k,
                        v,
                    ],
                )
    if "financing_search" in r:
        sh = wb.create_sheet("FinancingAlternatives")
        append(
            sh,
            [
                "Basis",
                r["financing_search"]["basis"],
                "Selected",
                r["financing_search"]["selected"],
            ],
        )
        append(
            sh,
            [
                "Alternative",
                "Gross principal LKR",
                "Transaction cost LKR",
                "Minimum DSCR",
                "Feasible",
            ],
        )
        for candidate in r["financing_search"]["alternatives"]:
            append(
                sh,
                [
                    candidate[k]
                    for k in (
                        "key",
                        "gross_principal_lkr",
                        "eligible_transaction_cost_lkr",
                        "minimum_dscr",
                        "feasible",
                    )
                ],
            )
        sh = wb.create_sheet("AlternativeTaxRows")
        append(
            sh,
            [
                "Alternative",
                "Assessment year",
                "Current tax LKR",
                "CFADS LKR",
                "Debt service LKR",
                "DSCR",
            ],
        )
        for candidate in r["financing_search"]["alternatives"]:
            for row in candidate["evaluation"]["rows"]:
                append(
                    sh,
                    [
                        candidate["key"],
                        *[
                            row[k]
                            for k in (
                                "assessment_year",
                                "current_tax_lkr",
                                "cfads_after_current_tax_and_risk_lkr",
                                "held_loan_payment_lkr",
                                "held_loan_dscr",
                            )
                        ],
                    ],
                )
    if determinations is not None:
        sh = wb.create_sheet("Determinations")
        append(sh, [title for title, _ in _DETERMINATION_COLUMNS])
        for row in determinations["determinations"]:
            append(sh, [row[key] for _, key in _DETERMINATION_COLUMNS])
    for sh in wb:
        sh.freeze_panes = "B2"
        for index in range(1, sh.max_column + 1):
            sh.column_dimensions[get_column_letter(index)].width = 27
    overview.column_dimensions["B"].width = 100
    save_openpyxl_workbook_regular(
        wb, path, normalize=True, label="project_accounting_workbook"
    )


def _pdf(
    r: dict[str, Any], output_dir: Path, determinations: dict[str, Any] | None
) -> None:
    identity = r["receipt_sha256"]
    first_year = int(r["accounting"]["rows"][0]["assessment_year"])
    day = f"{first_year:04d}-04-01"
    scope = r["accounting"]["scope"]
    furniture = DbplFurniture(
        document_id=f"ACC-{identity[:16]}",
        version="v1",
        issue_date=day,
        status="Draft",
        banner="Internal accounting screening | No lender reliance",
        title="Project accounting and statutory reconciliation",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(
            ("Project", scope["project_id"]),
            ("Reporting entity", scope["reporting_entity"]),
            ("Functional currency", scope["functional_currency"]),
            ("Receipt SHA-256", identity),
            ("Scenario SHA-256", r["scenario_sha256"]),
            ("Review", "Independent R3 not approved"),
        ),
        revisions=(
            {
                "rev": "P01",
                "date": day,
                "status": "Internal model draft",
                "prepared": "Automated model",
            },
        ),
        table_source=f"Internal accounting receipt SHA-256 {identity}",
    )
    h = "<html><body><h1>Project accounting and statutory reconciliation</h1>"
    h += f"<p>{_escape(r['accounting']['limitations'])}</p>"
    h += "<p>Accounting carrying amounts, statutory tax bases and fixed financing schedules are separate. Deferred tax is not cash tax. Held-loan DSCR is a screening observation, not debt sizing or a covenant representation.</p>"
    h += "<h2>Assessment-year operating cash bridge</h2><table><thead><tr><th>Assessment year</th><th>Current tax LKR</th><th>Book PPE LKR</th><th>Tax base LKR</th><th>CFADS LKR</th></tr></thead><tbody>"

    def fmt(value: Any) -> str:
        return f"{float(Fraction(value)):,.2f}"

    for row in r["accounting"]["rows"]:
        h += f"<tr><td>{row['assessment_year']}</td><td>{fmt(row['current_tax_lkr'])}</td><td>{fmt(row['book_ppe_closing_lkr'])}</td><td>{fmt(row['statutory_ppe_tax_base_lkr'])}</td><td>{fmt(row['cfads_after_current_tax_and_risk_lkr'])}</td></tr>"
    h += "</tbody></table><h2>Shared infrastructure and private imports</h2>"
    h += "<p>Funding, beneficiary allocation and declared rights do not establish each other. Country baskets retain legal entity and currency. Recoverable VAT is excluded from admitted acquisition costs. Unresolved shared service or rights classifications are refused in the selected accounting evaluation.</p>"
    h += f"<p>Shared allocation rows: {len(r['shared_rows'])}; private import invoices: {len(r['private_imports'])}; country/entity/currency baskets: {len(r['country_baskets'])}.</p>"
    if "financing_search" in r:
        search = r["financing_search"]
        h += "<h2>Finite declared financing alternatives</h2><p>Each alternative recomputes its own statutory deduction limits, cash tax and held loan coverage. No continuous debt optimisation or contractual acceptance.</p>"
        h += f"<p>Selected alternative: {_escape(str(search['selected']))}; DSCR floor: {fmt(search['floor'])}.</p>"
        h += "<table><thead><tr><th>Alternative</th><th>Gross principal LKR</th><th>Minimum DSCR</th><th>Feasible</th></tr></thead><tbody>"
        for a in search["alternatives"]:
            h += f"<tr><td>{_escape(a['key'])}</td><td>{fmt(a['gross_principal_lkr'])}</td><td>{fmt(a['minimum_dscr'])}</td><td>{a['feasible']}</td></tr>"
        h += "</tbody></table>"
    if determinations is not None:
        h += "<h2>Accounting and tax decisions</h2>"
        h += f"<p>Signed: {determinations['signed']}; placeholders: {determinations['placeholders']}. A signed decision is supplied and not authenticated. The treatments are those of the scenario's main results. The schedules in this document follow the accounting request instead.</p>"
        h += "<table><thead><tr>"
        h += "".join(f"<th>{title}</th>" for title, _ in _DETERMINATION_COLUMNS)
        h += "</tr></thead><tbody>"
        for row in determinations["determinations"]:
            cells = (_escape(str(row[key])) for _, key in _DETERMINATION_COLUMNS)
            h += "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"
        h += "</tbody></table>"
        h += "".join(f"<p>{_escape(note)}</p>" for note in determinations["notes"])
    h += "<h2>Standards and admission gates</h2><p>LKAS 16 / IAS 16, LKAS 12 / IAS 12, LKAS 23 / IAS 23, LKAS 21 / IAS 21, SLFRS 9 / IFRS 9 and SLFRS 16 / IFRS 16: bounded declared accounting arithmetic. LKAS 8, LKAS 36, LKAS 37 and SLFRS 11 remain separate applicability controls. No assertion of statutory eligibility, actual project rights, current standard edition admission or complete financial statements. Review and source admission remain outstanding.</p></body></html>"
    rendered = to_dbpl_print_html(
        h,
        dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance()),
    )
    pdf = render_dbpl_pdf(rendered)
    write_regular_file_text(
        output_dir / "accounting.html", rendered, label="project_accounting_html"
    )
    write_regular_file_bytes(
        output_dir / "accounting.pdf", pdf.pdf, label="project_accounting_pdf"
    )


def emit_project_accounting_from_pipeline(
    result: dict[str, Any],
    config_path: str | Path,
    request_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Emit manifest-bound private JSON, XLSX, DBPL PDF, and CASPER accounting files."""
    manifest = result.get("run_manifest")
    if not isinstance(manifest, dict) or not isinstance(
        manifest.get("config_sha256"), str
    ):
        raise ValueError("binding canonical run manifest required")
    r = run_request(
        request_path.read_bytes(),
        load_scenario_config(config_path),
        expected_config_sha256=manifest["config_sha256"],
    )
    # Never overwrite a prior private evidence directory. Failures leave no
    # successful manifest; the partial directory is retained for diagnosis.
    output_dir.mkdir(parents=True, exist_ok=False)
    _write_json(output_dir / "accounting.json", r)
    # #2052: the signed or placeholder decisions, when the run lists them.
    determinations = result.get("accounting_determinations")
    _workbook(r, output_dir / "accounting.xlsx", determinations)
    _pdf(r, output_dir, determinations)
    summary = {
        "receipt_sha256": r["receipt_sha256"],
        "scenario_sha256": r["scenario_sha256"],
        "assessment_years": len(r["accounting"]["rows"]),
        "shared_rows": len(r["shared_rows"]),
        "private_imports": len(r["private_imports"]),
        "authority": r["accounting"]["authority"],
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
    }
    _write_json(
        output_dir / "accounting-casper.json",
        build_casper_payload(
            scenario=str(config_path), metadata={"internal_project_accounting": summary}
        ),
    )
    files = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(output_dir.iterdir())
        if p.is_file()
    }
    _write_json(
        output_dir / "manifest.json",
        {
            "schema": "private-project-accounting-annexure-v1",
            "receipt_sha256": r["receipt_sha256"],
            "files": files,
        },
    )
    from app.reports.project_accounting_verify import verify_project_accounting_annexure

    verification = verify_project_accounting_annexure(output_dir)
    # Omit manifest_sha256 from summary because PDF metadata timestamps vary per run,
    # while verify_project_accounting_annexure still checks manifest.json and every hash.
    summary["verification"] = {
        "schema": verification.schema,
        "receipt_sha256": verification.receipt_sha256,
        "scenario_sha256": verification.scenario_sha256,
        "verified_files": list(verification.verified_files),
        "assessment_years": verification.assessment_years,
        "lender_reliance_granted": verification.lender_reliance_granted,
        "independent_r3_approved": verification.independent_r3_approved,
    }
    return summary
