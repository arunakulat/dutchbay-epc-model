"""The short construction-margin report for a construction-only scenario (#2698).

A construction-only scenario (``finance.epc_margin.is_epc_only_scenario``) has no operating
cashflow, so no other report applies to it. This one shows the margin, the cash the contractor
must fund and what a cost overrun does, through the same partial template the lender report's
EPC section uses. It reads the computed result and calculates nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from analytics.reproducible_workbook import write_regular_file_text
from app.reports.cost_storage_section import epc_margin_summary
from app.reports.renderer import _environment

REPORT_NAME = "epc_margin_report.html"
_TEMPLATE = "epc_margin_report.html.j2"


def render_epc_margin_report(result: Mapping[str, Any], title: str) -> str:
    """Render the report for a successful ``finance.epc_margin.epc_only_result``.

    Args:
        result: The construction-only result, with its ``run_manifest`` when stamped.
        title: What the report is about, from the scenario.

    Returns:
        A standalone HTML document.

    Raises:
        ValueError: The result carries no computed margin.
    """
    if result.get("status") != "success":
        raise ValueError(
            f"no construction margin to report: {result.get('error', 'the run failed')}"
        )
    entry = result["epc_margin"]
    manifest = result.get("run_manifest") or {}
    return (
        _environment()
        .get_template(_TEMPLATE)
        .render(
            title=title,
            basis=entry["basis"],
            e=epc_margin_summary(entry),
            blocks_not_evaluated=result.get("blocks_not_evaluated", []),
            config_path=result["config_path"],
            config_sha256=manifest.get("config_sha256"),
        )
    )


def write_epc_margin_report(
    result: Mapping[str, Any], title: str, export_dir: Path
) -> Path:
    """Write the report into ``export_dir`` as ``epc_margin_report.html``; return its path."""
    path = export_dir / REPORT_NAME
    return write_regular_file_text(
        path, render_epc_margin_report(result, title), label="epc_margin_report"
    )


__all__ = ["REPORT_NAME", "render_epc_margin_report", "write_epc_margin_report"]
