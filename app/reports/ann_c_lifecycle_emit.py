"""Native held lifecycle accounting evidence: actual base, stress and canonical MC."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.mc.engine import run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.ann_c_accounting_statements_emit import _money, _table
from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf
from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html
from finance.ann_c_accounting_risk import SyntheticAccountingStress, stress_schedules
from finance.ann_c_accounting_stress_books import (
    consolidated_stress_books,
    impairment_snapshot,
)
from finance.ann_c_lifecycle_books import lifecycle_books
from finance.ann_c_statement_schedules import statement_schedules

FILES = (
    "lifecycle_accounting.json",
    "lifecycle_accounting.html",
    "lifecycle_accounting.pdf",
)
RECEIPT = "lifecycle_accounting.receipt.json"


def _hash(p: Path) -> str:
    return sha256(p.read_bytes()).hexdigest()


def _json(p: Path, data: Any) -> None:
    p.write_text(
        json.dumps(data, sort_keys=True, indent=2, default=str, allow_nan=False) + "\n"
    )


def emit_lifecycle_accounting(
    config: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    out: Path,
    *,
    trials: int,
    seed: int,
) -> dict[str, Any]:
    if (
        type(plan) is not SyntheticJointMcPlan
        or plan.accounting_stress != SyntheticAccountingStress()
        or out.exists()
        or type(trials) is not int
        or not 2 <= trials <= 200
    ):
        raise ValueError(
            "explicit bounded lifecycle accounting plan and fresh directory required"
        )
    joint = execute_joint_ann(config, plan.request)
    base = lifecycle_books(joint)
    bs = statement_schedules(base)
    first = {
        **base,
        "schema": "dutchbay.ann_c.accounting_fixture.v1",
        "years": base["years"][:3],
        "ledger_inputs": base["ledger_inputs"][:3],
    }
    stress = stress_schedules(first, plan.accounting_stress)
    scenario = consolidated_stress_books(base, stress)
    imp = impairment_snapshot(base, stress)
    mc = run_monte_carlo_analysis(
        base_config=config, n_trials=trials, seed=seed, ann_joint_plan=plan
    )
    cohort = cohort_content_id(mc)
    population = mc.metadata["ann_c_synthetic_trials"]
    if (
        mc.iterations != trials
        or mc.metadata["toy_fallback_count"]
        or mc.metadata["evaluation_exception_count"]
        or len(population) != trials
    ):
        raise ValueError("incomplete canonical accounting MC")
    for n, r in enumerate(population):
        a = r["accounting"]
        if (
            r["trial_index"] != n
            or a["source_binding_sha256"] != r["input_binding_sha256"]
            or len(a["years"]) != 22
            or len(a["stress_years"]) != 22
            or any(
                y["balance_sheet"]["balance_check_cents"]
                or y["cashflow"]["difference_cents"]
                for y in a["years"] + a["stress_years"]
            )
        ):
            raise ValueError("trial accounting population mismatch")
    debt = joint["plant_debt_result"]["debt_schedules"]["USD"]
    maturities = [
        {
            "year": 2032 + i - 3,
            "currency": "USD",
            "cash_interest": r[0],
            "cash_principal": r[1],
            "cash_total": r[2],
        }
        for i, r in enumerate(debt)
        if i >= 4 and r[2]
    ]
    notes = {
        "basis": "Synthetic LKR consolidated forecast; original 2030–32 journals preserved, 20 operating years through 2051. Actual entity control, legal agreements and accounting assurance remain unverified.",
        "PPE_and_BESS": base["lifecycle_policy"],
        "restoration": "Recognized additional synthetic present obligation at 1 January 2032, cost model, initial 8% discount rate, end-2036 remeasurement to revised 330m terminal amount and 7%; settlement end 2051. Separate from actual EIA cost and original CAPEX.",
        "lease": "Additional identified-site 20-year synthetic lease at LKR 1m annual arrears and 9% discount; initial ROU equals liability. Not a replacement for unverified source land rent. No options, variable payments or lease reassessment.",
        "effective_interest": "Separate hypothetical five-year LKR 10m face note, 6% coupon and 8% EIR; proceeds equal exact contractual present value, no unverified fees. Senior debt remains original source schedule; bank service classification remains provisional.",
        "impairment": "Separate end-2032 owned-plant PPE sensitivity, hypothetical single CGU; VIU at 95% and FVLCD at 90% of carrying. Tax-base held fixed, inferred from rounded source DTL at 30%; no actual recoverable-amount evidence, no subsequent component depreciation restatement.",
        "financial_risks": "Undiscounted remaining senior cash amounts shown in contractual USD at end-2032; note and lease cash maturity shown in LKR, without conversion to a combined maturity bucket. FX retranslation and cash/noncash debt movements in annual schedules; no actual liquidity, ECL, interest sensitivity, guarantees or covenant assessment.",
        "tax": "Baseline current tax comes from source finance scenario. Synthetic tax depreciation and 30% rate; actual entitlement and VAT recovery not verified. Additional restoration, lease and note tax bases not supplied: no incremental tax recognition or savings assumed. Impairment tax release is a distinct scenario.",
        "group": "Formed-at-cost direct subsidiary assumptions, 100% PlantCo and 80% TransmissionCo; original internal consumed-service balance eliminated. No dividends, new shareholders, concession reclassification or authenticated NCI facts.",
        "cashflows": "Direct-method synthetic schedules; restoration settlement assumed operating; coupon and principal financing; senior bank service classification provisional. Forecast cash accumulates without distributions; not cash available for actual investment or lender reliance.",
        "limits": "No actual statutory compliance assertion. Full SLFRS 7/12/18 and LKAS 24/36/37 disclosures, contract evidence and independent accounting review still required. MC financial KPIs remain the base finance case; accounting stress does not recalculate tariff, tax, funding or DSCR.",
    }
    data = {
        "schema": "dutchbay.ann_c.lifecycle_report.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "base_books": base,
        "base_schedules": bs,
        "stress": stress,
        "stress_books": scenario,
        "impairment": imp,
        "senior_maturities_at_2032": maturities,
        "notes": notes,
        "mc": {
            "cohort": cohort,
            "trials": trials,
            "seed": seed,
            "native_trials": mc.trials,
            "population": population,
        },
    }
    out.mkdir(parents=True)
    _json(out / FILES[0], data)
    body = [
        "<html><body><h1>Lifecycle consolidated accounting forecast</h1><p>22 reporting years, 2030–2051. LKR million unless indicated. All outputs are synthetic; not statutory accounts. Baseline and additional contractual stress are distinct; impairment is a separate 2032 assessment.</p>"
    ]

    def mm(v: int) -> str:
        return f"{v/100_000_000:,.3f}"

    for title, b, s in (
        ("Baseline annual financial position and performance", base, bs),
        (
            "Additional contractual stress — consolidated annual results",
            scenario,
            scenario["statement_schedules"],
        ),
    ):
        vals = []
        for y, c in zip(b["years"], s["cashflow"], strict=True):
            z = y["group"]["balance_sheet"]
            p = y["group"]["income_statement"]
            vals.append(
                (
                    y["scope"]["year"],
                    mm(z["total_assets_cents"]),
                    mm(z["total_liabilities_cents"]),
                    mm(z["total_equity_cents"]),
                    mm(p["profit_cents"]),
                    mm(c["closing_cash_cents"]),
                )
            )
        body.append(
            _table(
                title,
                ("Year", "Assets", "Liabilities", "Equity", "Profit", "Cash"),
                vals,
            )
        )
        body.append(
            _table(
                title + " — cash movements",
                ("Year", "Operating", "Investing", "Financing", "Net cash"),
                [
                    (
                        c["year"],
                        mm(c["operating_cents"]),
                        mm(c["investing_cents"]),
                        mm(c["financing_cents"]),
                        mm(c["net_change_cents"]),
                    )
                    for c in s["cashflow"]
                ],
            )
        )
    body.append(
        _table(
            "Additional obligations and right of use",
            ("Year", "Restoration", "Lease", "Note", "ROU", "Incremental cash"),
            [
                (
                    r["year"],
                    mm(r["restoration_closing_cents"]),
                    mm(r["lease_closing_cents"]),
                    mm(r["note_closing_cents"]),
                    mm(r["rou_closing_cents"]),
                    mm(r["incremental_cash_cents"]),
                )
                for r in stress["rows"]
            ],
        )
    )
    body.append(
        _table(
            "Separate 2032 impairment case",
            ("Item", "LKR"),
            [
                (k.replace("_cents", "").replace("_", " ").capitalize(), _money(v))
                for k, v in stress["impairment"].items()
                if k.endswith("_cents")
            ],
        )
    )
    body.append(
        _table(
            "Senior contractual maturity at end-2032 (USD)",
            ("Year", "Interest", "Principal", "Total"),
            [
                (
                    r["year"],
                    f'{r["cash_interest"]:,.2f}',
                    f'{r["cash_principal"]:,.2f}',
                    f'{r["cash_total"]:,.2f}',
                )
                for r in maturities
            ],
        )
    )
    body.append(
        _table(
            "Accounting policy and disclosure notes",
            ("Topic", "Synthetic basis / limitation"),
            [(k.replace("_", " "), v) for k, v in notes.items()],
        )
    )
    body.append(
        _table(
            "Canonical MC accounting qualification",
            ("Metric", "Result"),
            [
                ("Actual trials", trials),
                ("Annual statements per scenario per trial", 22),
                ("Base and stress annual balance checks", trials * 44),
                ("Fallbacks / exceptions", "0 / 0"),
                ("Finance cohort", cohort),
                (
                    "Accounting population identity",
                    config_sha256({"population": population}),
                ),
                ("Detailed ledger / statement evidence", _hash(out / FILES[0])),
            ],
        )
    )
    body.append("</body></html>")
    f = DbplFurniture(
        document_id="ANN-LIFECYCLE-" + base["source_binding_sha256"][:12],
        version="v1",
        issue_date=base["source_run_manifest"]["generated_at"][:10],
        status="Draft synthetic lifecycle accounts",
        banner="HOLD - synthetic accounting forecast",
        title="Lifecycle consolidated accounting forecast",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(),
        revisions=(),
        provenance_lines=dbpl_render_provenance(),
        table_source="Executed JSON SHA-256 " + _hash(out / FILES[0]),
    )
    html = to_dbpl_print_html("".join(body), f)
    (out / FILES[1]).write_text(html)
    (out / FILES[2]).write_bytes(render_dbpl_pdf(html).pdf)
    rec = {
        "schema": "dutchbay.ann_c.lifecycle_report_receipt.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "source_binding_sha256": base["source_binding_sha256"],
        "source_run_manifest": base["source_run_manifest"],
        "cohort": cohort,
        "trials": trials,
        "population_sha256": config_sha256({"population": population}),
        "base_ledger_sha256": bs["source_ledger_sha256"],
        "stress_ledger_sha256": scenario["statement_schedules"]["source_ledger_sha256"],
        "files": {name: _hash(out / name) for name in FILES},
    }
    _json(out / RECEIPT, rec)
    return {"receipt_sha256": _hash(out / RECEIPT), **rec}


def verify_lifecycle_accounting(
    out: Path, *, trusted_receipt_sha256: str, expected_binding: str
) -> dict[str, Any]:
    paths = {p.name: p for p in out.iterdir()}
    if (
        set(paths) != set((*FILES, RECEIPT))
        or any(p.is_symlink() or not p.is_file() for p in paths.values())
        or _hash(paths[RECEIPT]) != trusted_receipt_sha256
    ):
        raise ValueError("lifecycle report inventory mismatch")
    r = json.loads(paths[RECEIPT].read_bytes())
    d = json.loads(paths[FILES[0]].read_bytes())
    b = d["base_books"]
    s = d["stress_books"]
    if (
        r["finance_eligible"] is not False
        or r["source_binding_sha256"] != expected_binding
        or b["source_binding_sha256"] != expected_binding
        or r["files"] != {n: _hash(paths[n]) for n in FILES}
        or r["population_sha256"]
        != config_sha256({"population": d["mc"]["population"]})
    ):
        raise ValueError("lifecycle report identity mismatch")
    for obj, key, expected in (
        (b, "base_ledger_sha256", d["base_schedules"]),
        (s, "stress_ledger_sha256", s["statement_schedules"]),
    ):
        replay = statement_schedules(obj)
        if replay["source_ledger_sha256"] != r[key] or config_sha256(
            replay
        ) != config_sha256(expected):
            raise ValueError("lifecycle statement replay mismatch")
    if config_sha256(consolidated_stress_books(b, d["stress"])) != config_sha256(
        s
    ) or config_sha256(impairment_snapshot(b, d["stress"])) != config_sha256(
        d["impairment"]
    ):
        raise ValueError("stress ledger replay mismatch")
    mc = d["mc"]
    if (
        d["schema"] != "dutchbay.ann_c.lifecycle_report.v1"
        or d["finance_eligible"] is not False
        or b["source_run_manifest"] != r["source_run_manifest"]
        or mc["trials"] != r["trials"]
        or mc["cohort"] != r["cohort"]
        or len(mc["population"]) != r["trials"]
        or cohort_content_id(
            SimpleNamespace(
                trials=mc["native_trials"],
                iterations=r["trials"],
                metadata={"toy_fallback_count": 0},
            )
        )
        != r["cohort"]
    ):
        raise ValueError("lifecycle canonical cohort mismatch")
    for n, t in enumerate(mc["population"]):
        a = t["accounting"]
        if (
            t["trial_index"] != n
            or t["input_binding_sha256"] != a["source_binding_sha256"]
            or t["plant_project_npv_usd"] != mc["native_trials"]["project_npv"][n]
            or len(a["years"]) != 22
            or len(a["stress_years"]) != 22
            or any(
                y["balance_sheet"]["balance_check_cents"]
                or y["cashflow"]["difference_cents"]
                for y in a["years"] + a["stress_years"]
            )
        ):
            raise ValueError("lifecycle canonical trial mismatch")
    return dict(r)
