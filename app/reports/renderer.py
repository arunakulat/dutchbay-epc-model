"""Render a :class:`ReportContext` to HTML (Jinja2) and PDF (WeasyPrint).

The HTML path uses Jinja2 (a core dependency) and is fully unit-testable. The PDF
path lazily imports WeasyPrint — an **optional** extra (``pip install -e
'.[report]'``) that also needs system libraries (pango/cairo). When WeasyPrint is
absent the renderer raises :class:`ReportDependencyError` (CESSPIT — fail loud, no
silent stub), so a caller can map it to an HTTP 503 cleanly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from jinja2 import Environment, FileSystemLoader

from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports.assembly_provenance import (
    ASSEMBLY_PROVENANCE_ATTACHMENT,
    ASSEMBLY_PROVENANCE_CONTRACT,
    assembly_provenance_script_json,
    canonical_assembly_provenance,
    sha256_bytes,
)
from app.reports.pdf_sources import pdf_sources
from app.reports.report_model import (
    ReportContext,
    fmt_decimal,
    fmt_delta_x,
    fmt_gwh,
    fmt_pct,
    fmt_pp,
    fmt_ratio_pct,
    fmt_ratio_pct_or_undefined,
    fmt_scalar,
    fmt_usd,
    fmt_usd_or_undefined,
    fmt_x,
    fmt_x_or_undefined,
)

#: Template directory shipped alongside this module.
_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
_TEMPLATE_NAME = "report.html.j2"


class ReportDependencyError(RuntimeError):
    """Raised when the optional PDF backend (WeasyPrint) is not installed."""


def _load_pdf_renderer() -> Any:
    """Load and return WeasyPrint's HTML renderer, or fail predictably."""
    try:
        from weasyprint import HTML
    except (ImportError, OSError) as exc:  # CESSPIT: fail loud, never a silent stub
        raise ReportDependencyError(
            "PDF rendering requires WeasyPrint. Install the optional extra: "
            "pip install -e '.[report]' (also needs the pango/cairo system "
            "libraries). The HTML report is available without it."
        ) from exc
    return HTML


def require_pdf_backend() -> None:
    """Verify that the optional PDF renderer can be imported.

    API callers use this guard before finance or sensitivity work so a missing
    optional backend returns immediately and deterministically.
    """
    _load_pdf_renderer()


def _environment() -> Environment:
    """Build the Jinja2 environment.

    Autoescaping is forced on (this environment renders one HTML template, whose
    ``.j2`` extension would otherwise defeat ``select_autoescape``) so any
    user-supplied value — e.g. a site name — is HTML-escaped (no injection).
    """
    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    # Finance-table formatters (None -> em-dash), kept in Python so the formatting is
    # unit-tested rather than embedded as fragile inline Jinja (RPT-1).
    env.globals.update(
        F5_NON_RELIANCE_NOTICE=F5_NON_RELIANCE_NOTICE,
        fmt_decimal=fmt_decimal,
        fmt_scalar=fmt_scalar,
        fmt_usd=fmt_usd,
        fmt_usd_or_undefined=fmt_usd_or_undefined,
        fmt_gwh=fmt_gwh,
        fmt_x=fmt_x,
        fmt_delta_x=fmt_delta_x,
        fmt_x_or_undefined=fmt_x_or_undefined,
        fmt_ratio_pct=fmt_ratio_pct,
        fmt_ratio_pct_or_undefined=fmt_ratio_pct_or_undefined,
        fmt_pct=fmt_pct,
        fmt_pp=fmt_pp,
    )
    return env


def render_report_html(context: ReportContext, *, visual_anchors: bool = False) -> str:
    """Render the report context to a standalone HTML document string."""
    if context.f5_notice is not None and not context.f5_notice.strip():
        context = context.model_copy(update={"f5_notice": F5_NON_RELIANCE_NOTICE})
    template = _environment().get_template(_TEMPLATE_NAME)
    if context.assembly_provenance is not None:
        payload = canonical_assembly_provenance(context.assembly_provenance)
        return template.render(
            ctx=context,
            visual_anchors=visual_anchors,
            provenance_contract=ASSEMBLY_PROVENANCE_CONTRACT,
            provenance_sha256=sha256_bytes(payload),
            provenance_script_json=assembly_provenance_script_json(payload),
        )
    return template.render(ctx=context, visual_anchors=visual_anchors)


def render_report_pdf(context: ReportContext) -> bytes:
    """Render the report context to PDF bytes via WeasyPrint.

    Args:
        context: The assembled report context.

    Returns:
        The PDF document as bytes.

    Raises:
        ReportDependencyError: WeasyPrint (the optional ``[report]`` extra) is
            not installed.
        PdfSourceError: the document names anything outside itself.
    """
    html_renderer = _load_pdf_renderer()
    html = render_report_html(context)
    print_options = {}
    if context.assembly_provenance is not None:
        from weasyprint import Attachment

        attachment = Attachment(
            string=canonical_assembly_provenance(context.assembly_provenance),
            name=ASSEMBLY_PROVENANCE_ATTACHMENT,
        )
        print_options["attachments"] = [attachment]
    with pdf_sources() as fetcher:
        document = html_renderer(string=html, url_fetcher=fetcher)
        # write_pdf() returns Any (WeasyPrint is untyped); narrow to bytes.
        return cast(bytes, document.write_pdf(**print_options))
