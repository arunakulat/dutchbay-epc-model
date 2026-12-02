"""Opt-in trade-finance comparison and reproducible presentation outputs (#2060)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, Mapping

import yaml
from jinja2 import Environment, FileSystemLoader

from analytics.reproducible_workbook import (
    freeze_workbook_reproducible,
    normalize_xlsx_reproducible,
)
from analytics.trade_finance_assessment import assess, simulate
from app.reports.dbpl.print_core import render_dbpl_pdf
from finance.trade_finance import evaluate_synthetic_quote, load_synthetic_quote
from finance.trade_finance_structures import back_to_back, from_security, funded_credit

NOTICE = (
    "OWNER_AUTHORIZED_SYNTHETIC — screening only; no authenticated bank offer. "
    "Fixed senior debt, construction-only trade settlement, unchanged operating tax and "
    "depreciation. Not for lender, covenant, IC or Board reliance; F-5/#1110 HOLD unchanged."
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _strict(raw: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError(f"unexpected config fields; expected {sorted(keys)}")
    return dict(raw)


def compute(config_path: Path, *, repo_root: Path) -> dict[str, Any]:
    """Run an explicit synthetic comparison; canonical config remains unchanged."""
    from analytics.evaluation_v14 import evaluate_with_overrides
    from analytics.run_manifest import git_sha

    cfg = _strict(
        yaml.safe_load(config_path.read_text()),
        {
            "scenario",
            "quote",
            "as_of",
            "wbs_key",
            "existing_fee_overlap_usd",
            "back_to_back",
            "funded_credit",
            "monte_carlo",
        },
    )
    bt = _strict(
        cfg["back_to_back"],
        {
            "upstream_fee_usd",
            "downstream_fee_usd",
            "intermediary_margin_usd",
            "release_day",
        },
    )
    fc = _strict(
        cfg["funded_credit"],
        {"draw_usd", "annual_interest_pct", "maturity_day", "funding_fee_usd"},
    )
    mc = _strict(cfg["monte_carlo"], {"trials", "seed", "fee_multiplier_bounds"})
    bounds = mc["fee_multiplier_bounds"]
    if not isinstance(bounds, list) or len(bounds) != 2:
        raise ValueError("two fee bounds required")
    scenario = repo_root / cfg["scenario"]
    quote_path = repo_root / cfg["quote"]
    quote = load_synthetic_quote(quote_path)
    base = from_security(
        evaluate_synthetic_quote(quote, as_of=date.fromisoformat(cfg["as_of"]))
    )
    alternatives = (base, back_to_back(base, **bt), funded_credit(base, **fc))
    result = evaluate_with_overrides(scenario, return_full_result=True)
    common = {
        "wbs_key": cfg["wbs_key"],
        "existing_fee_overlap_usd": cfg["existing_fee_overlap_usd"],
    }
    baseline = assess(result, None, **common)
    cases = [assess(result, option, **common) for option in alternatives]
    populations = {
        option.name: simulate(
            result,
            option,
            **common,
            trials=mc["trials"],
            seed=mc["seed"],
            fee_multiplier_bounds=tuple(bounds),
        )
        for option in alternatives
    }

    def q(values: list[float], p: float) -> float:
        ordered = sorted(values)
        pos = (len(ordered) - 1) * p
        low = int(pos)
        return ordered[low] + (
            ordered[min(low + 1, len(ordered) - 1)] - ordered[low]
        ) * (pos - low)

    summaries = {}
    for name, population in populations.items():
        costs = [v.incremental_buyer_cost_usd for v in population]
        summaries[name] = {
            "count": len(costs),
            "cost_p10_usd": q(costs, 0.1),
            "cost_p50_usd": q(costs, 0.5),
            "cost_p90_usd": q(costs, 0.9),
        }
    return {
        "schema": "dutchbay.trade_finance_assessment.v1",
        "notice": NOTICE,
        "evidence_kind": "OWNER_AUTHORIZED_SYNTHETIC",
        "eligibility_verified": False,
        "quote_id": quote.quote_id,
        "as_of": cfg["as_of"],
        "scenario": cfg["scenario"],
        "config_sha256": _sha(config_path),
        "quote_sha256": _sha(quote_path),
        "scenario_sha256": _sha(scenario),
        "git_sha": git_sha(),
        "settings": cfg,
        "baseline": asdict(baseline),
        "cases": [asdict(case) for case in cases],
        "transfers": {s.name: [asdict(t) for t in s.transfers] for s in alternatives},
        "contingent_faces_usd": {s.name: s.contingent_faces_usd for s in alternatives},
        "monte_carlo": {
            "seed": mc["seed"],
            "requested": mc["trials"],
            "distribution": "uniform fee multiplier; common random numbers across alternatives",
            "bounds": bounds,
            "summary": summaries,
            "population": {
                name: [asdict(v) for v in pop] for name, pop in populations.items()
            },
        },
    }


_METRICS = (
    ("project_irr", "Project IRR", "%"),
    ("equity_irr", "Equity IRR", "%"),
    ("min_dscr", "Fixed senior min DSCR", "x"),
    ("project_npv_usd", "Project NPV", "USD"),
    ("incremental_buyer_cost_usd", "Incremental buyer cost", "USD"),
    ("peak_transaction_liquidity_usd", "Gross transaction liquidity", "USD"),
    ("peak_incremental_liquidity_usd", "Incremental liquidity vs baseline", "USD"),
    ("peak_refundable_margin_usd", "Refundable margin", "USD"),
)


def _display(value: float | None, unit: str) -> str:
    if value is None:
        return "Undefined"
    if unit == "%":
        return f"{value:.3%}"
    if unit == "x":
        return f"{value:.3f}"
    return f"{value:,.0f}"


def emit(data: Mapping[str, Any], output_dir: Path) -> dict[str, str]:
    """Emit JSON-first, DBPL PDF and engine-valued XLSX from one result."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    if (
        data["evidence_kind"] != "OWNER_AUTHORIZED_SYNTHETIC"
        or data["eligibility_verified"] is not False
    ):
        raise ValueError("only synthetic assessments supported")
    output_dir.mkdir(parents=True, exist_ok=False)
    json_path = output_dir / "trade_finance.json"
    json_path.write_text(
        json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    records = [data["baseline"], *data["cases"]]
    names = [r["name"] for r in records]
    rows = [
        {
            "cells": [
                label + " (" + unit + ")",
                *[_display(r[key], unit) for r in records],
            ]
        }
        for key, label, unit in _METRICS
    ]
    mc = data["monte_carlo"]
    sections = [
        {
            "heading": "Fixed-financing alternatives",
            "table": {
                "caption": "Common baseline and synthetic alternatives",
                "columns": ["Metric", *names],
                "rows": rows,
                "numeric_indices": list(range(1, len(names) + 1)),
                "notes": [
                    "IRRs use annual buckets; undefined values are not zero.",
                    "Gross liquidity is not incremental cost. Collateral is refundable.",
                    "Senior DSCR is unchanged by construction-only events.",
                ],
                "source": "Engine-computed; quote " + data["quote_id"],
            },
        },
        {
            "heading": "Synthetic Monte Carlo fee stress",
            "intro": f"Seed {mc['seed']}; {mc['requested']} draws per alternative. Fee multiplier only; no calibrated market distribution.",
            "table": {
                "columns": ["Alternative", "P10 USD", "P50 USD", "P90 USD"],
                "rows": [
                    {
                        "cells": [
                            name,
                            *[
                                _display(s[k], "USD")
                                for k in (
                                    "cost_p10_usd",
                                    "cost_p50_usd",
                                    "cost_p90_usd",
                                )
                            ],
                        ]
                    }
                    for name, s in mc["summary"].items()
                ],
                "numeric_indices": [1, 2, 3],
            },
        },
        {
            "heading": "Reliance boundary",
            "points": [
                "No post-COD credit or tax/levy recalculation.",
                "No actual bank commitment. No default or legal-structure modelling.",
                "Full transfer and trial populations are available in JSON and workbook.",
            ],
        },
    ]
    doc = {
        "title": "Trade finance alternatives — synthetic assessment",
        "language": "en",
        "banner": "DUTCHBAY | ENGINEERING SCREENING",
        "document_id": data["quote_id"],
        "version": "Draft",
        "issue_date": data["as_of"],
        "status": "For technical review only",
        "headline_caveat": NOTICE,
        "section_caveat": (
            "Synthetic screening only — fixed senior debt; no bank commitment, "
            "lender reliance or HOLD exit."
        ),
        "control": [
            ("Scenario", data["scenario"]),
            ("Quote SHA-256", data["quote_sha256"]),
            ("Engine commit", str(data["git_sha"])),
            ("JSON SHA-256", _sha(json_path)),
        ],
        "revisions": [
            {
                "rev": "0",
                "date": data["as_of"],
                "status": "Draft for R3 review",
                "prepared": "Native ChatGPT",
                "checked": "Pending",
                "reviewed": "Pending",
                "approved": "Not approved",
            }
        ],
        "first_section_number": 1,
        "sections": sections,
    }
    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "dbpl/templates"),
        autoescape=True,
    )
    html = env.get_template("dbpl_base.html.j2").render(doc=doc)
    # Keep the first comparison heading with its table on the next page,
    # rather than orphaning it at the foot of document control.
    pdf = render_dbpl_pdf(
        html, extra_css="h2.dbpl-section:nth-of-type(2) { break-before: page; }"
    )
    pdf_path = output_dir / "trade_finance_dbpl.pdf"
    pdf_path.write_bytes(pdf.pdf)
    wb = freeze_workbook_reproducible(Workbook())
    control = wb.active
    assert control is not None
    control.title = "Control"
    control.append(["Field", "Value"])
    for key, value in [
        ("Notice", NOTICE),
        ("Quote", data["quote_id"]),
        ("Scenario", data["scenario"]),
        ("As of", data["as_of"]),
        ("Engine commit", str(data["git_sha"])),
        ("JSON SHA-256", _sha(json_path)),
        ("MC seed", mc["seed"]),
        ("Trials per case", mc["requested"]),
        ("Distribution", mc["distribution"]),
    ]:
        control.append([key, value])
    summary = wb.create_sheet("Comparison")
    summary.append(["Metric", "Unit", *names])
    for key, label, unit in _METRICS:
        summary.append([label, unit, *[r[key] for r in records]])
        for cell in summary[summary.max_row][2:]:
            cell.number_format = (
                "0.000%" if unit == "%" else "0.000" if unit == "x" else "#,##0.00"
            )
    transfers = wb.create_sheet("Transfers")
    transfers.append(["Alternative", "Day", "Payer", "Payee", "Type", "USD"])
    for name, items in data["transfers"].items():
        for item in items:
            transfers.append(
                [name, *[item[k] for k in ("day", "payer", "payee", "kind", "usd")]]
            )
    annual = wb.create_sheet("Annual cashflows")
    annual.append(["Alternative", "Annual bucket", "Project USD", "Equity USD"])
    for r in records:
        for i, (p, e) in enumerate(
            zip(r["project_cashflows_usd"], r["equity_cashflows_usd"], strict=True)
        ):
            annual.append([r["name"], i, p, e])
    trials = wb.create_sheet("MC population")
    trials.append(
        [
            "Alternative",
            "Trial",
            "Incremental cost USD",
            "Project IRR",
            "Equity IRR",
            "Gross liquidity USD",
        ]
    )
    for name, items in mc["population"].items():
        for i, r in enumerate(items):
            trials.append(
                [
                    name,
                    i,
                    r["incremental_buyer_cost_usd"],
                    r["project_irr"],
                    r["equity_irr"],
                    r["peak_transaction_liquidity_usd"],
                ]
            )
    for ws in wb.worksheets:
        ws.freeze_panes = "C2"
        ws.auto_filter.ref = ws.dimensions
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="244361")
        for col in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(col)].width = 30 if col == 1 else 23
    control.column_dimensions["B"].width = 90
    control["B2"].alignment = Alignment(wrap_text=True)
    control.row_dimensions[2].height = 70
    for row in trials.iter_rows(min_row=2, min_col=4, max_col=5):
        for c in row:
            c.number_format = "0.000%"
    xlsx_path = output_dir / "trade_finance.xlsx"
    wb.save(xlsx_path)
    normalize_xlsx_reproducible(xlsx_path)
    return {
        "json_sha256": _sha(json_path),
        "pdf_sha256": _sha(pdf_path),
        "xlsx_sha256": _sha(xlsx_path),
        "pdf_font_provenance": str(pdf.provenance_lines()),
    }
