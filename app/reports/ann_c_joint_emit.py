"""Native, held ANN-C joint report bundle from a single actual joint MC run."""

import json
from hashlib import sha256
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Mapping

import numpy as np

from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.executive_workbook import emit_executive_workbook_from_pipeline
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id
from analytics.reproducible_workbook import normalize_xlsx_reproducible
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf
from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html

if TYPE_CHECKING:
    from app.reports.ann_c_shared_run import SharedJointExecution

FILES = ("joint_ann.json", "joint_ann.html", "joint_ann.pdf", "executive_workbook.xlsx")
RECEIPT = "joint_ann.receipt.json"


def _json(data: Any) -> bytes:
    return (
        json.dumps(data, sort_keys=True, indent=2, default=str, allow_nan=False) + "\n"
    ).encode()


def _hash(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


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


def emit_joint_ann_report(
    config: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    output_dir: Path,
    *,
    n_trials: int,
    seed: int,
    shared: "SharedJointExecution | None" = None,
) -> dict[str, Any]:
    """Execute the typed fixture, canonical MC and native report writers.

    One actual MC object drives the native workbook; the DBPL annex reads its
    validated trial vectors and derived joint receipts. No external group KPI
    or alternative MC cohort is admitted. The receipt closes this four-file
    bundle only, not the generic Hydra emitter inventory.
    """
    if (
        type(plan) is not SyntheticJointMcPlan
        or type(n_trials) is not int
        or not 2 <= n_trials <= 200
        or type(seed) is not int
        or output_dir.exists()
    ):
        raise ValueError(
            "bounded joint report requires a fresh output and explicit MC population"
        )
    if shared is None:
        r = execute_joint_ann(config, plan.request)
        mc = run_monte_carlo_analysis(
            base_config=config, n_trials=n_trials, seed=seed, ann_joint_plan=plan
        )
    else:
        # Opt-in: consume one shared execution (app/reports/ann_c_shared_run.py).
        r, mc = shared.take(config, plan, n_trials=n_trials, seed=seed)
    cohort = cohort_content_id(mc)
    trials = mc.metadata["ann_c_synthetic_trials"]
    if (
        mc.iterations != n_trials
        or mc.metadata["toy_fallback_count"]
        or mc.metadata["evaluation_exception_count"]
        or len(trials) != n_trials
        or any(
            x["trial_index"] != i
            or tuple(x["package_ids"]) != tuple(range(1, 16))
            or x["finance_eligible"] is not False
            or x["input_binding_sha256"] != config_sha256(x["input_binding"])
            or x["plant_project_npv_usd"] != mc.trials["project_npv"][i]
            for i, x in enumerate(trials)
        )
    ):
        raise ValueError("joint report population incomplete or mismatched")
    group = r["group_cash_projection"]
    population = [
        {
            "trial_index": i,
            "plant_project_npv_usd": x["plant_project_npv_usd"],
            "group_project_npv_usd": x["group_project_npv_usd"],
            "group_equity_npv_usd": x["group_equity_npv_usd"],
            "input_binding_sha256": x["input_binding_sha256"],
            "funding_register_sha256": x["funding"]["register_sha256"],
            "spv_register_sha256": x["spv"]["scope"]["register_sha256"],
        }
        for i, x in enumerate(trials)
    ]
    population_id = config_sha256({"cohort": cohort, "joint_population": population})
    metrics = ("plant_project_npv_usd", "group_project_npv_usd", "group_equity_npv_usd")
    bands = {
        k: {
            f"raw_p{p}": float(np.percentile([x[k] for x in population], p))
            for p in (10, 50, 90)
        }
        for k in metrics
    }
    data: dict[str, Any] = {
        "schema": "dutchbay.ann_c.joint_report.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "baseline": {k: v for k, v in r.items() if k != "plant_scenario_result"},
        "mc": {
            "iterations": n_trials,
            "seed": seed,
            "canonical_cohort_content_id": cohort,
            "joint_population_sha256": population_id,
            "joint_population": population,
            "native_trials": mc.trials,
            "trial_receipts": trials,
            "bands": bands,
            "sampling_scope": "Nine native priced rate drivers; all 15 packages executed per trial. Development, import, transmission and VAT terms remain declared fixed inputs. Funding and SPV derived on sampled subject.",
        },
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    j = output_dir / FILES[0]
    j.write_bytes(_json(data))
    json_sha = _hash(j)
    # Canonical executive finance and MC sheets are emitted by the landed writer.
    path = output_dir / FILES[3]
    finance = {
        "kpis": r["plant_kpis"],
        "annual_rows": r["plant_annual_rows"],
        "debt_result": r["plant_debt_result"],
        "scenario_result": r["plant_scenario_result"],
        "equity_distribution": r["plant_equity_distribution"],
        "run_manifest": r["plant_run_manifest"],
    }
    emit_executive_workbook_from_pipeline(
        finance,
        path,
        mc_result=mc,
        mc_dscr_floor=float(config["constraints"]["min_dscr_covenant"]),
    )
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = load_workbook(path)

    def sheet(name: str, headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        ws = wb.create_sheet(name)
        ws.append([F5_NON_RELIANCE_NOTICE])
        ws.append(list(headers))
        for values in rows:
            ws.append(list(values))
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                elif isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0.00;(#,##0.00);–"
        for cell in ws[2]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="234B5E")
            cell.alignment = Alignment(wrap_text=True)
        ws.row_dimensions[2].height = 30
        ws.freeze_panes = "B3"
        ws.auto_filter.ref = f"A2:{get_column_letter(len(headers))}{ws.max_row}"
        for n, h in enumerate(headers, 1):
            ws.column_dimensions[get_column_letter(n)].width = min(
                68, max(19, len(h) + 2, 66 if "SHA" in h or h == "Value" else 0)
            )

    overview = [
        ("Input binding SHA-256", r["input_binding_sha256"]),
        ("Baseline config SHA-256", r["plant_run_manifest"]["config_sha256"]),
        ("Canonical MC cohort", cohort),
        ("Joint population SHA-256", population_id),
        ("Evidence JSON SHA-256", json_sha),
        ("Trial count", n_trials),
        ("Package count", 15),
        ("Plant CAPEX USD", r["plant_capex_usd"]),
        ("Plant annual OPEX USD", r["plant_annual_opex_usd"]),
        ("Plant funding uses USD", r["funding"]["uses_cents"] / 100),
        ("Group project NPV USD", group["common_rate_project_npv_usd"]),
        ("Group equity NPV USD", group["common_rate_equity_npv_usd"]),
        (
            "Eliminated internal reimbursement USD",
            group["eliminated_reimbursements_usd"],
        ),
    ]
    sheet("Joint ANN", ("Metric", "Value"), overview)
    keys = tuple(group["rows"][0])
    sheet("Group cash", keys, [tuple(x[k] for k in keys) for x in group["rows"]])
    keys = tuple(population[0])
    sheet("Joint MC population", keys, [tuple(x[k] for k in keys) for x in population])
    sheet(
        "Joint MC bands",
        ("Metric", "Raw P10 USD", "Raw P50 USD", "Raw P90 USD"),
        [
            (k, bands[k]["raw_p10"], bands[k]["raw_p50"], bands[k]["raw_p90"])
            for k in metrics
        ],
    )
    claims = [
        (
            x["package"],
            x["register_sha256"],
            c["line_id"],
            c["line_sha256"],
            c["currency"],
            c["amount_native"],
        )
        for x in r["input_binding"]["plant"]["producer_receipts"]
        for c in x["claims"]
    ]
    sheet(
        "Native plant claims",
        (
            "Package",
            "Register SHA-256",
            "Line ID",
            "Line SHA-256",
            "Currency",
            "Native amount (exact)",
        ),
        claims,
    )
    wb.save(path)
    normalize_xlsx_reproducible(path)

    def money(x: Any) -> str:
        return f"{float(x):,.2f}"

    # A held native report, not a new lender-eligibility assertion.
    body = [
        "<html><body><h1>ANN-C joint synthetic execution</h1><p>All 15 packages executed; synthetic fixture only. Plant and transmission remain separate financing scopes. Group cash projection uses a common valuation-period basis, not statutory financial statements.</p>"
    ]
    body.append(
        _table(
            "Joint financial results",
            ("Metric", "USD"),
            [(k, money(v)) for k, v in overview[7:]],
        )
    )
    body.append(
        _table(
            "Package 13 funding",
            ("Metric", "USD"),
            [
                (k.replace("_cents", "").replace("_", " "), money(v / 100))
                for k, v in r["funding"].items()
                if k.endswith("_cents") and type(v) is int
            ],
        )
    )
    body.append(
        _table(
            "Canonical joint Monte Carlo population",
            ("Metric", "Raw P10 USD", "Raw P50 USD", "Raw P90 USD"),
            [
                (k, *[money(bands[k][f"raw_p{p}"]) for p in (10, 50, 90)])
                for k in metrics
            ],
        )
    )
    body.append(
        f"<p>{n_trials} actual trials; zero toy fallback and evaluation exceptions. Nine native rate drivers vary; all 15 producers execute in each trial. No calibrated distributions.</p>"
    )
    body.append(
        _table(
            "Bound output identities",
            ("Field", "Identity"),
            [(k, v) for k, v in overview[:5]],
        )
    )
    body.append(
        _table(
            "Package evidence",
            ("Package", "Scope", "Register or evidence identity"),
            [
                (str(x["package"]), "Native plant producer", x["register_sha256"])
                for x in r["input_binding"]["plant"]["producer_receipts"]
            ]
            + [
                (
                    "10",
                    "Development",
                    r["input_binding"]["development"]["register_sha256"],
                ),
                (
                    "11",
                    "Statutory imports",
                    r["input_binding"]["imports"]["register_sha256"],
                ),
                (
                    "12",
                    "Transmission finance",
                    r["input_binding"]["transmission"]["admission"][
                        "register_manifest_sha256"
                    ],
                ),
                ("13", "Construction funding", r["funding"]["register_sha256"]),
                (
                    "14",
                    "Native escalation and QRA",
                    config_sha256(
                        {
                            "tower": r["input_binding"]["risk"],
                            "broader": r["input_binding"]["broad_risk"],
                        }
                    ),
                ),
                ("15", "SPV allocation", r["spv"]["scope"]["register_sha256"]),
            ],
        )
    )
    body.append(
        "<p>"
        + escape(data["mc"]["sampling_scope"])
        + "</p><p>"
        + escape(group["limitations"])
        + "</p></body></html>"
    )
    furniture = DbplFurniture(
        document_id="ANN-C-JOINT-" + r["input_binding_sha256"][:12],
        version="v1",
        issue_date=r["plant_run_manifest"]["generated_at"][:10],
        status="Draft - synthetic non-reliance",
        banner="HOLD - internal engineering evidence",
        title="ANN-C joint synthetic execution",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(),
        revisions=(),
        provenance_lines=dbpl_render_provenance(),
        table_source="Executed evidence JSON SHA-256 " + json_sha,
    )
    html = to_dbpl_print_html("".join(body), furniture)
    (output_dir / FILES[1]).write_text(html)
    (output_dir / FILES[2]).write_bytes(render_dbpl_pdf(html).pdf)
    receipt = {
        "schema": "dutchbay.ann_c.joint_report_receipt.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "input_binding_sha256": r["input_binding_sha256"],
        "run_manifest": r["plant_run_manifest"],
        "canonical_cohort_content_id": cohort,
        "joint_population_sha256": population_id,
        "n_trials": n_trials,
        "files": {name: _hash(output_dir / name) for name in FILES},
    }
    (output_dir / RECEIPT).write_bytes(_json(receipt))
    return {"receipt_sha256": _hash(output_dir / RECEIPT), **receipt}


def verify_joint_ann_report(
    output_dir: Path,
    *,
    trusted_receipt_sha256: str,
    expected_binding_sha256: str,
    expected_cohort: str,
) -> dict[str, Any]:
    paths = {p.name: p for p in output_dir.iterdir()}
    if (
        set(paths) != set((*FILES, RECEIPT))
        or any(p.is_symlink() or not p.is_file() for p in paths.values())
        or _hash(paths[RECEIPT]) != trusted_receipt_sha256
    ):
        raise ValueError("joint report inventory or trusted receipt mismatch")
    r = json.loads(paths[RECEIPT].read_bytes())
    if (
        r.get("schema") != "dutchbay.ann_c.joint_report_receipt.v1"
        or r.get("finance_eligible") is not False
        or r.get("input_binding_sha256") != expected_binding_sha256
        or r.get("canonical_cohort_content_id") != expected_cohort
        or r.get("files") != {name: _hash(paths[name]) for name in FILES}
    ):
        raise ValueError("joint report artifact identity mismatch")
    d = json.loads(paths[FILES[0]].read_bytes())
    mc = d["mc"]
    baseline = d["baseline"]
    if (
        baseline["input_binding_sha256"] != expected_binding_sha256
        or config_sha256(baseline["input_binding"]) != expected_binding_sha256
        or baseline["plant_run_manifest"] != r["run_manifest"]
        or mc["canonical_cohort_content_id"] != expected_cohort
        or mc["joint_population_sha256"] != r["joint_population_sha256"]
        or config_sha256(
            {"cohort": expected_cohort, "joint_population": mc["joint_population"]}
        )
        != r["joint_population_sha256"]
        or len(mc["joint_population"]) != r["n_trials"]
    ):
        raise ValueError("joint report population/source binding mismatch")
    native = SimpleNamespace(
        trials=mc["native_trials"],
        iterations=r["n_trials"],
        metadata={"toy_fallback_count": 0},
    )
    if cohort_content_id(native) != expected_cohort:
        raise ValueError("native trial content identity mismatch")
    if len(mc["trial_receipts"]) != r["n_trials"] or any(
        t["trial_index"] != i
        or t["input_binding_sha256"] != config_sha256(t["input_binding"])
        or t["plant_project_npv_usd"] != mc["native_trials"]["project_npv"][i]
        or t["group_project_npv_usd"]
        != mc["joint_population"][i]["group_project_npv_usd"]
        or t["group_equity_npv_usd"]
        != mc["joint_population"][i]["group_equity_npv_usd"]
        for i, t in enumerate(mc["trial_receipts"])
    ):
        raise ValueError("joint trial receipt parity mismatch")
    return dict(r)
