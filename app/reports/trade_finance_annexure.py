"""Opt-in trade-finance comparison and reproducible presentation outputs (#2060)."""

from __future__ import annotations

import hashlib
import json
import logging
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
from analytics.trade_finance_assessment import assess, shipment_reference, simulate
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
    from finance.debt.terms import (
        placeholder_construction_schedule,
        placeholder_debt_drawdown_pct,
    )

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
    mc = _strict(
        cfg["monte_carlo"],
        {"trials", "seed", "fee_multiplier_bounds", "interest_multiplier_bounds"},
    )
    bounds = mc["fee_multiplier_bounds"]
    if not isinstance(bounds, list) or len(bounds) != 2:
        raise ValueError("two fee bounds required")
    ibounds = mc["interest_multiplier_bounds"]
    if not isinstance(ibounds, list) or len(ibounds) != 2:
        raise ValueError("two interest bounds required")
    scenario = repo_root / cfg["scenario"]
    quote_path = repo_root / cfg["quote"]
    quote = load_synthetic_quote(quote_path)
    base = from_security(
        evaluate_synthetic_quote(quote, as_of=date.fromisoformat(cfg["as_of"]))
    )
    alternatives = (base, back_to_back(base, **bt), funded_credit(base, **fc))
    warnings: list[str] = []

    class WarningCapture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append(record.name + ": " + record.getMessage())

    handler = WarningCapture(level=logging.WARNING)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    try:
        result: Any = evaluate_with_overrides(scenario, return_full_result=True)
    finally:
        root_logger.removeHandler(handler)
    warnings.extend(
        str(v) for v in result.get("metrics", {}).get("validation_warnings", [])
    )
    # Placeholder warnings are process-deduplicated by the canonical engine.
    # Record per-run absence from the resolved input, not from log frequency.
    resolved = result["scenario_result"]["config"]
    sections = {str(k).lower(): v for k, v in resolved.items()}
    debt_cfg = (
        sections.get("financing_terms")
        or sections.get("financing")
        or sections.get("debt")
        or {}
    )
    periods = int(result["debt_result"]["construction_periods"])
    # Replace the canonical warn-once messages with equivalent per-run evidence.
    warnings = [
        w
        for w in warnings
        if not (
            "placeholder" in w
            and ("construction_schedule absent" in w or "debt_drawdown_pct" in w)
        )
    ]
    fallbacks = {
        "construction_schedule": placeholder_construction_schedule(periods),
        "debt_drawdown_pct": placeholder_debt_drawdown_pct(periods),
    }
    for key, label in (
        ("construction_schedule", "CAPEX phasing"),
        ("debt_drawdown_pct", "debt draw schedule"),
    ):
        if debt_cfg.get(key) is None and not (
            key == "debt_drawdown_pct" and debt_cfg.get("drawdown_pct") is not None
        ):
            warnings.append(
                f"Canonical {label}: missing explicit {key}; placeholder substitution {fallbacks[key]}; not lender-grade."
            )
    warnings = sorted(set(warnings))
    common = {
        "wbs_key": cfg["wbs_key"],
        "existing_fee_overlap_usd": cfg["existing_fee_overlap_usd"],
    }
    baseline = assess(result, None, **common)
    reference = shipment_reference(
        result, base, **common, shipment_reference_day=quote.terms.shipment_day
    )
    cases = [
        assess(
            result, option, **common, shipment_reference_day=quote.terms.shipment_day
        )
        for option in alternatives
    ]
    populations = {
        option.name: simulate(
            result,
            option,
            **common,
            trials=mc["trials"],
            seed=mc["seed"],
            fee_multiplier_bounds=tuple(bounds),
            interest_multiplier_bounds=tuple(ibounds),
            shipment_reference_day=quote.terms.shipment_day,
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

    summaries: dict[str, Any] = {}
    for name, population in populations.items():
        costs = [v.incremental_buyer_cost_usd for v in population]
        summaries[name] = {
            "count": len(costs),
            "requested": mc["trials"],
            "below_baseline_overlap_count": sum(
                v.economic_fees_usd < v.existing_fee_overlap_usd for v in population
            ),
            "cost_p10_usd": q(costs, 0.1),
            "cost_p50_usd": q(costs, 0.5),
            "cost_p90_usd": q(costs, 0.9),
        }
        for metric in ("project_irr", "equity_irr", "project_npv_usd"):
            defined = [
                float(v) for a in population if (v := getattr(a, metric)) is not None
            ]
            key = metric.removesuffix("_usd")
            summaries[name][key + "_effective_count"] = len(defined)
            summaries[name][key + "_undefined_count"] = len(population) - len(defined)
            for suffix, p in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9)):
                summaries[name][
                    key + "_" + suffix + ("_usd" if metric.endswith("_usd") else "")
                ] = (q(defined, p) if defined else None)
    return {
        "schema": "dutchbay.trade_finance_assessment.v2",
        "shipment_reference": asdict(reference),
        "canonical_warnings": warnings,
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
            "distribution": "independent uniform fee and interest multipliers; common random numbers across alternatives; fixed baseline overlap",
            "bounds": bounds,
            "interest_multiplier_bounds": ibounds,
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
    ("project_npv_delta_vs_shipment_usd", "NPV delta vs shipment", "USD"),
    ("project_irr_delta_vs_shipment", "Project IRR delta vs shipment", "%"),
    ("equity_irr_delta_vs_shipment", "Equity IRR delta vs shipment", "%"),
    ("economic_fees_usd", "Economic fees", "USD"),
    ("financing_cost_usd", "Funding charges (equity only)", "USD"),
    ("gross_contingent_faces_usd", "Gross contingent faces (not debt)", "USD"),
    ("incremental_buyer_cost_usd", "Incremental buyer cost", "USD"),
    ("peak_transaction_liquidity_usd", "Gross transaction liquidity", "USD"),
    ("peak_incremental_liquidity_usd", "Incremental liquidity vs baseline", "USD"),
    ("peak_refundable_margin_usd", "Refundable margin", "USD"),
)


def _display(value: float | None, unit: str) -> str:
    if value is None:
        return "Undefined"
    if abs(value) < 1e-9:
        value = 0.0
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
    records = [data["baseline"], data["shipment_reference"], *data["cases"]]
    names = [r["name"] for r in records]
    short_names = [
        "Canonical",
        "Shipment",
        "Confirmed LC",
        "Back-to-back",
        "Funded credit",
    ]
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
                "columns": ["Metric", *short_names],
                "rows": rows,
                "numeric_indices": list(range(1, len(names) + 1)),
                "notes": [
                    "ACT/365 dated valuation; annual vectors reconcile only; undefined IRRs are not zero.",
                    "Compare instruments against ordinary shipment-date payment; canonical time-zero baseline is separate.",
                    "USD-only cost excludes margin LKR FX drift and collateral opportunity cost. Funding interest/fees affect equity only; unchanged canonical CAPEX retains other financing charges.",
                    "Gross liquidity is not incremental cost. Collateral is refundable.",
                    "Senior DSCR is unchanged by construction-only events.",
                ],
                "source": "Engine-computed; quote " + data["quote_id"],
            },
        },
        {
            "heading": "Synthetic Monte Carlo fee and interest stress",
            "intro": f"Seed {mc['seed']}; {mc['requested']} draws per alternative. Independent fee and credit-interest multipliers; no calibrated market distribution.",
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
            "heading": "Population and KPI quantiles",
            "table": {
                "columns": [
                    "Alternative",
                    "Metric",
                    "Effective / undefined",
                    "P10",
                    "P50",
                    "P90",
                ],
                "rows": [
                    {
                        "cells": [
                            name,
                            metric,
                            str(v[metric + "_effective_count"])
                            + " / "
                            + str(v[metric + "_undefined_count"]),
                            *[
                                _display(
                                    v[
                                        metric
                                        + "_"
                                        + q
                                        + ("_usd" if metric == "project_npv" else "")
                                    ],
                                    "USD" if metric == "project_npv" else "%",
                                )
                                for q in ("p10", "p50", "p90")
                            ],
                        ]
                    }
                    for name, v in mc["summary"].items()
                    for metric in ("project_npv", "project_irr", "equity_irr")
                ],
            },
        },
        {
            "heading": "Canonical model warnings",
            "points": data["canonical_warnings"]
            or ["No captured warnings; not proof of lender-grade evidence."],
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
        html,
        extra_css="h2.dbpl-section:nth-of-type(2), h2.dbpl-section:nth-of-type(3), h2.dbpl-section:nth-of-type(5) { break-before: page; } li { hyphens: none; }",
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
        (
            "Cost basis",
            "USD-only; excludes margin LKR FX drift and collateral opportunity cost.",
        ),
        (
            "Financing treatment",
            "Funding fees and interest are equity cash flows; no tax or debt resizing.",
        ),
    ]:
        control.append([key, value])
    for warning in data["canonical_warnings"]:
        control.append(["Canonical warning", warning])
    summary = wb.create_sheet("Comparison")
    summary.append(["Metric", "Unit", *names])
    for key, label, unit in _METRICS:
        summary.append([label, unit, *[r[key] for r in records]])
        for cell in summary[summary.max_row][2:]:
            cell.number_format = (
                "0.000%" if unit == "%" else "0.000" if unit == "x" else "#,##0.00"
            )
    quantiles = wb.create_sheet("MC summary")
    keys = list(next(iter(mc["summary"].values())))
    quantiles.append(["Alternative", *keys])
    for name, v in mc["summary"].items():
        quantiles.append([name, *[v[k] for k in keys]])
    dated = wb.create_sheet("Dated cashflows")
    dated.append(["Alternative", "Day", "Cashflow type", "USD"])
    for r in records:
        for key in ("dated_project", "dated_equity"):
            for day, value in r[key]:
                dated.append([r["name"], day, key, value])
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
            "Project NPV USD",
            "Fee multiplier",
            "Interest multiplier",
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
                    r["project_npv_usd"],
                    r["fee_multiplier"],
                    r["interest_multiplier"],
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
