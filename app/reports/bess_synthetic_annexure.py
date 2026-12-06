"""Synthetic BESS evidence outputs using canonical workbook and DBPL emitters."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from analytics.executive_workbook import emit_executive_workbook_from_pipeline


def synthetic_document(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Project the same annual settlement numbers into the house print contract."""
    if payload.get("evidence_kind") != "SYNTHETIC_NOT_CONTRACTUAL":
        raise ValueError("Synthetic annexure requires explicit synthetic evidence")
    settlement = payload["settlement"]
    caveat = "SYNTHETIC_NOT_CONTRACTUAL. Hypothetical observations and interpretations. F-5 and all contractual, release, lender and Board HOLDs remain."
    annual = settlement["annual"]
    return {
        "title": "BESS synthetic settlement verification",
        "banner": "DUTCHBAY | SYNTHETIC - NOT CONTRACTUAL",
        "document_id": "BESS-2064-SYNTHETIC",
        "version": "Draft 1",
        "issue_date": payload["assessment_spec"]["issue_date"],
        "status": "DRAFT / synthetic verification only",
        "headline_caveat": caveat,
        "section_caveat": caveat,
        "first_section_number": 1,
        "control": [
            ("Policy", settlement["policy_id"]),
            ("Source profile", settlement["source_profile_id"]),
            ("Rate", f"{settlement['rate_lkr_per_mw_month']:,.2f} LKR/MW/month"),
            ("Calculation identity", settlement["computation_sha256"]),
            ("Approval", "No issuer interpretation or reliance approval"),
        ],
        "revisions": [
            {
                "rev": "1",
                "date": payload["assessment_spec"]["issue_date"],
                "status": "Synthetic draft",
                "prepared": "Codex implementation",
                "checked": "Automated reconciliation",
                "reviewed": "Separate exact-head records",
                "approved": "Not approved for reliance",
            }
        ],
        "revision_source": "Issue #2064; independent review records are separate and bind code objects, not issuer authority.",
        "sections": [
            {
                "heading": "Annual payment and availability",
                "table": {
                    "caption": "Engine settlement ledger",
                    "unit": "Payments in LKR; availability in percent",
                    "columns": [
                        "Year",
                        "Availability %",
                        "Before refund",
                        "Refund",
                        "Net payment",
                    ],
                    "numeric_indices": [0, 1, 2, 3, 4],
                    "rows": [
                        {
                            "cells": [
                                str(row["contract_year"]),
                                f"{100 * row['annual_availability_fraction']:.4f}",
                                f"{row['monthly_net_before_refund_lkr']:,.2f}",
                                f"{row['availability_refund_lkr']:,.2f}",
                                f"{row['net_payment_lkr']:,.2f}",
                            ]
                        }
                        for row in annual
                    ],
                    "source": "Exact synthetic engine annual rows; also reconciled against both finance revenue consumers.",
                },
            },
            {"heading": "Assumed gap resolutions", "points": settlement["assumptions"]},
            {
                "heading": "Finite downside population and boundaries",
                "points": [
                    f"Seed {payload['risk']['seed']}; {payload['risk']['trial_count']} completed synthetic trials.",
                    f"Revenue lower 5% quantile: LKR {payload['risk']['revenue_q05_lkr']:,.2f}; lower-tail mean: LKR {payload['risk']['lower_tail_mean_lkr']:,.2f}.",
                    payload["risk"]["limitations"],
                    "Repeated closed daily blocks are artificial inputs. Charging tariff, equipment cost, FX, debt phasing, degradation, taxes and operating cost remain illustrative scenario assumptions; these results are not a project valuation.",
                    "Physical degradation and augmentation remain separate from prior-year contractual storage ratios. Source defects and unresolved issuer questions remain in the canonical source register.",
                    "Historical workbook, DOCX and PDF remain unchanged. This annexure supersedes them only as a synthetic demonstration.",
                ],
            },
        ],
    }


def write_synthetic_outputs(
    payload: Mapping[str, Any], pipeline: Mapping[str, Any], output_dir: Path
) -> dict[str, str]:
    """Write reconciled JSON, existing executive workbook and genuine DBPL PDF."""
    from jinja2 import Environment, FileSystemLoader

    from app.reports.dbpl.print_core import render_dbpl_pdf

    doc = synthetic_document(payload)
    if not str(pipeline["kpis"].get("scenario_name", "")).startswith(
        "SYNTHETIC_NOT_CONTRACTUAL"
    ):
        raise ValueError("Workbook pipeline has lost the synthetic scenario label")
    expected = [row["net_payment_lkr"] for row in payload["settlement"]["annual"]]
    actual = [row["bess_revenue_lkr"] for row in pipeline["annual_rows"]]
    if expected != actual:
        raise ValueError("Output finance ledger does not match settlement")
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "synthetic-settlement.json"
    json_path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    workbook = emit_executive_workbook_from_pipeline(
        pipeline, output_dir / "SYNTHETIC-executive-workbook.xlsx"
    )
    template_dir = Path(__file__).parent / "dbpl/templates"
    environment = Environment(
        loader=FileSystemLoader(str(template_dir)), autoescape=True
    )
    html = environment.get_template("dbpl_base.html.j2").render(doc=doc)
    rendered = render_dbpl_pdf(
        html,
        extra_css="h2.dbpl-section { break-before: page; } h2.dbpl-section:first-of-type { break-before: auto; }",
    )
    pdf = output_dir / "SYNTHETIC-settlement-annexure.pdf"
    pdf.write_bytes(rendered.pdf)
    receipt = {
        "evidence_kind": "SYNTHETIC_NOT_CONTRACTUAL",
        "computation_sha256": payload["settlement"]["computation_sha256"],
        "fonts": [asdict(font) for font in rendered.fonts],
        "embedded_families": rendered.embedded_families,
        "substituted_fonts": rendered.substituted_fonts,
        "files": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (json_path, workbook, pdf)
        },
        "limitations": "Workbook contains canonical annual finance values, not an editable monthly formula calculator. Independent visual inspection recorded separately.",
    }
    manifest = output_dir / "output-manifest.json"
    manifest.write_text(json.dumps(receipt, indent=2) + "\n")
    return {
        "json": str(json_path),
        "workbook": str(workbook),
        "pdf": str(pdf),
        "manifest": str(manifest),
    }
