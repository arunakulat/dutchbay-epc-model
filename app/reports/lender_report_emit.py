"""Command-line route for the combined lender report, as HTML and a DBPL PDF (#1752).

``POST /v1/cases/report.pdf`` builds the combined lender report through
:mod:`app.reports.report_orchestration`. Nothing on the ``run_full_pipeline_v14.py`` path reached
it: the capital-risk emitter renders the core sections plus the Monte Carlo block, and leaves the
sensitivity sections out. This module gives the batch CLI the same report:

* the finance result the CLI already computed becomes a
  :class:`~app.reports.report_orchestration.ReportCaseData` (no second finance run);
* the tornado, Morris and PAWN sections are computed by
  :func:`~app.reports.report_orchestration.compute_report_sensitivity` under the production
  profile, exactly as the API route computes them;
* the capital-risk (Monte Carlo) section is the capital-risk emitter's report when that emitter
  ran in the same run, or else a run through
  :func:`~app.reports.capital_risk_emit.build_capital_risk_report_for_scenario`, so the lender
  guards apply either way: the toy fallback is forced off and the run has at least
  :data:`~app.reports.capital_risk_emit.LENDER_GRADE_MIN_TRIALS` trials;
* the scenario's site analyses get one section each (#1824), built by
  :func:`~app.reports.site_analysis_sections.build_site_analyses_block` on the run's effective
  scenario; an analysis that fails is listed inside that block, and a builder that cannot run
  at all is listed with the other sections left out;
* every section left out is listed on the report with its reason (``sections_not_run``);
* the report is printed to PDF through
  :func:`app.reports.dbpl.print_core.render_dbpl_pdf` with the house stylesheet (``DBPL-01``).

The report carries the F-5 non-reliance notice on its cover, as every report built through
``report_orchestration`` does (#1818).

GWTF:
    - FRAMEWORK-03: one orchestrator and one payload type. This module adds neither: it feeds
      ``report_orchestration`` and renders ``ReportContext``.
    - FRAMEWORK-02: a section that cannot run is listed with its reason; nothing is filled in.
      A missing DBPL print stack is raised when the report was switched on by name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analytics.mc.risk_constrained_debt import Holdout, ModelDebtSearch, Score

import base64
import copy
import dataclasses
import hashlib
import hmac
import html as _html
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Union

from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.contracts_v14 import MonteCarloResult, TwoFactorInteractionGrid
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.reproducible_workbook import (
    write_regular_file_bytes,
    write_regular_file_text,
)
from analytics.run_identity import HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from app.reports.aep_resource_sensitivity import (
    SECTION_AEP_RESOURCE,
    build_aep_resource_sensitivity,
)
from app.reports.capital_structure_section import (
    DEFAULT_CAPITAL_STRUCTURE_SETTINGS,
    SECTION_CAPITAL_STRUCTURE,
    CapitalStructureSettings,
    build_capital_structure_section,
)
from app.reports.capital_structure_section import (
    settings_from_config as capital_structure_settings_from_config,
)
from app.reports.cost_storage_section import (
    DEFAULT_COST_STORAGE_SETTINGS,
    SECTION_COST_STORAGE,
    CostStorageSettings,
    build_cost_storage_section,
)
from app.reports.cost_storage_section import (
    settings_from_config as cost_storage_settings_from_config,
)
from app.reports.dbpl_ann_c import AnnCDbplInput, render_ann_c_annex_html
from app.reports.dbpl_evidence_readiness import (
    DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS,
    DbplEvidenceReadinessAnnex,
    DbplEvidenceReadinessError,
    DbplEvidenceReadinessInput,
    DbplEvidenceReadinessSettings,
    build_dbpl_evidence_readiness_annex,
    dbpl_settings_from_config,
    enrich_annex_with_report_context,
    render_dbpl_evidence_readiness_annex_html,
)
from app.reports.dbpl_evidence_readiness import (
    settings_from_config as dbpl_evidence_readiness_settings_from_config,
)
from app.reports.lender_sensitivity_section import (
    DEFAULT_SENSITIVITY_SETTINGS,
    SECTION_LENDER_SENSITIVITIES,
    LenderSensitivitySettings,
    build_lender_sensitivity_section,
)
from app.reports.lender_sensitivity_section import (
    settings_from_config as lender_sensitivity_settings_from_config,
)
from app.reports.recomputed_p90_section import (
    SECTION_RECOMPUTED_P90,
    RecomputedP90Block,
    build_recomputed_p90_block,
)
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    AepResourceSensitivityBlock,
    CapitalStructureBlock,
    CostStorageBlock,
    LenderSensitivityBlock,
    LimitationRow,
    ReportContext,
    ResourceTrendBlock,
    SectionNotRun,
    TariffLegalStatusBlock,
    TechComparisonBlock,
    WhatIfLenderRiskBlock,
)
from app.reports.report_orchestration import (
    PRODUCTION_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    ReportSensitivityProfile,
    build_report_context_from_case,
    compute_report_sensitivity,
    global_sa_driver_count,
    report_case_from_pipeline_result,
    tornado_not_computed_reason,
)
from app.reports.site_analysis_model import SiteAnalysesBlock
from app.reports.tariff_status_section import build_tariff_status, label_site_analyses
from app.reports.what_if_lender_risk_section import (
    DEFAULT_WHAT_IF_LENDER_RISK_SETTINGS,
    SECTION_WHAT_IF_LENDER_RISK,
    WhatIfLenderRiskSettings,
    build_what_if_lender_risk_section,
)
from app.reports.what_if_lender_risk_section import (
    settings_from_config as what_if_lender_risk_settings_from_config,
)
from wind_resource.resource_assurance import build_wake_provenance_summary

logger = logging.getLogger(__name__)

__all__ = [
    "LENDER_REPORT_FILES_DIR",
    "LENDER_REPORT_HTML_NAME",
    "LENDER_REPORT_PDF_NAME",
    "DOCUMENT_STATUS",
    "DbplFurniture",
    "LenderReportOutput",
    "dbpl_furniture_for",
    "build_default_evidence_readiness_input",
    "emit_lender_report_from_pipeline",
    "capital_structure_settings_from_config",
    "cost_storage_settings_from_config",
    "dbpl_evidence_readiness_settings_from_config",
    "dbpl_settings_from_config",
    "lender_sensitivity_settings_from_config",
    "what_if_lender_risk_settings_from_config",
    "sections_not_run",
    "to_dbpl_print_html",
]

#: Default file names under the run's export directory.
LENDER_REPORT_HTML_NAME = "lender_report.html"
LENDER_REPORT_PDF_NAME = "lender_report.pdf"
#: Directory beside the HTML for the report's own Monte Carlo chart, used only when the
#: capital-risk emitter did not run in the same run.
LENDER_REPORT_FILES_DIR = "lender_report_files"

#: Section titles as the report prints them, for the "sections not run" list.
SECTION_TORNADO = "Sensitivity tornado"
SECTION_MORRIS = "Global sensitivity: Morris screening"
SECTION_PAWN = "Global sensitivity: PAWN"
SECTION_CAPITAL_RISK = "Capital risk: Monte Carlo distribution"
SECTION_SITE_ANALYSES = "Site analyses (screening)"
SECTION_TARIFF_STATUS = "Tariff legal status"

NO_MONTE_CARLO_PARAMETERS = "the scenario declares no monte_carlo.parameters to sample"

SensitivityComputer = Callable[..., ReportSensitivityBundle]
CapitalRiskBuilder = Callable[..., CapitalRiskReport]
#: Returns the section block, or a "not run: ..." reason (#1615 step B).
AepResourceBuilder = Callable[
    [Mapping[str, Any], Mapping[str, Any]], Union[AepResourceSensitivityBlock, str]
]
#: Returns the section block, or a "not run: ..." reason (#1825 slice i).
CapitalStructureBuilder = Callable[..., Union[CapitalStructureBlock, str]]
#: Returns the section block, or a "not run: ..." reason (#1825 slice ii).
LenderSensitivityBuilder = Callable[..., Union[LenderSensitivityBlock, str]]
#: Returns the section block, or a "not run: ..." reason (#1825 slice iii).
CostStorageBuilder = Callable[..., Union[CostStorageBlock, str]]
#: Returns the section block, or a "not run: ..." reason (#1825 slice iv).
WhatIfLenderRiskBuilder = Callable[..., Union[WhatIfLenderRiskBlock, str]]
SiteAnalysesBuilder = Callable[..., Optional[SiteAnalysesBlock]]
RecomputedP90Builder = Callable[..., Union[RecomputedP90Block, str]]


@dataclass(frozen=True)
class LenderReportOutput:
    """What the lender report emitter wrote, and what it left out."""

    html_path: Path
    pdf_path: Optional[Path]
    pdf_not_written: Optional[str]
    sections_not_run: tuple[SectionNotRun, ...]
    pdf_provenance: tuple[str, ...] = field(default_factory=tuple)
    mc_object_ids: tuple[str, ...] = field(default_factory=tuple)
    visuals: Optional[Dict[str, Any]] = None
    evidence_readiness: Optional[Dict[str, Any]] = None
    wake_provenance: Optional[Dict[str, Any]] = None

    def as_dict(self) -> Dict[str, Any]:
        """Return a JSON-ready record for the run's ``summary.json``."""
        out: Dict[str, Any] = {
            "html_path": str(self.html_path),
            "pdf_path": None if self.pdf_path is None else str(self.pdf_path),
            "sections_not_run": [
                {"section": s.section, "reason": s.reason}
                for s in self.sections_not_run
            ],
        }
        if self.pdf_not_written is not None:
            out["pdf_not_written"] = self.pdf_not_written
        if self.pdf_provenance:
            out["pdf_provenance"] = list(self.pdf_provenance)
        if self.visuals is not None:
            out["visuals"] = self.visuals
        if self.evidence_readiness is not None:
            out["evidence_readiness"] = self.evidence_readiness
        if self.wake_provenance is not None:
            out["wake_provenance"] = self.wake_provenance
        return out


def _outcome(bundle: ReportSensitivityBundle, method: str) -> str:
    for entry in bundle.methods:
        if entry.method == method:
            return entry.outcome
    return "degraded"


def sections_not_run(
    sensitivity: ReportSensitivityBundle,
    scenario_config: Mapping[str, Any],
    *,
    capital_risk_not_run: Optional[str],
    aep_resource_not_run: Optional[str] = None,
    capital_structure_not_run: Optional[str] = None,
    lender_sensitivities_not_run: Optional[str] = None,
    cost_storage_not_run: Optional[str] = None,
    what_if_lender_risk_not_run: Optional[str] = None,
) -> List[SectionNotRun]:
    """List the sections the report will not render, each with its reason.

    The template renders the tornado only with rows, and each global-SA section only with
    drivers, so a section is listed exactly when the template would leave it out.

    Args:
        sensitivity: The computed sensitivity bundle.
        scenario_config: The scenario the sensitivities ran on.
        capital_risk_not_run: Why the capital-risk section has no report, or ``None`` when it has
            one.
        aep_resource_not_run: Why the wind-resource AEP sensitivity (#1615 step B) was not
            built, or ``None`` when it was.
        capital_structure_not_run: Why the capital-structure screening (#1825 slice i) was not
            built, or ``None`` when it was.
        lender_sensitivities_not_run: Why the lender sensitivities (#1825 slice ii) were not
            built, or ``None`` when they were.
        cost_storage_not_run: Why the cost and storage section (#1825 slice iii) was not
            built, or ``None`` when it was.
        what_if_lender_risk_not_run: Why the what-if and lender-risk section (#1825 slice iv)
            was not built, or ``None`` when it was.

    Returns:
        The left-out sections, in report order.
    """
    out: List[SectionNotRun] = []
    if capital_structure_not_run is not None:
        out.append(
            SectionNotRun(
                section=SECTION_CAPITAL_STRUCTURE, reason=capital_structure_not_run
            )
        )
    tornado_reason = tornado_not_computed_reason(sensitivity)
    if tornado_reason is not None:
        out.append(SectionNotRun(section=SECTION_TORNADO, reason=tornado_reason))
    if aep_resource_not_run is not None:
        out.append(
            SectionNotRun(section=SECTION_AEP_RESOURCE, reason=aep_resource_not_run)
        )
    no_drivers = global_sa_driver_count(scenario_config) == 0
    for section, method, block in (
        (SECTION_MORRIS, "morris", sensitivity.morris),
        (SECTION_PAWN, "pawn", sensitivity.pawn),
    ):
        if block is not None and block.drivers:
            continue
        reason = (
            f"not computed: {NO_MONTE_CARLO_PARAMETERS} with finite bounds"
            if no_drivers
            else (
                "not computed: the screening returned no usable drivers "
                f"(outcome: {_outcome(sensitivity, method)})"
            )
        )
        out.append(SectionNotRun(section=section, reason=reason))
    if lender_sensitivities_not_run is not None:
        out.append(
            SectionNotRun(
                section=SECTION_LENDER_SENSITIVITIES,
                reason=lender_sensitivities_not_run,
            )
        )
    if cost_storage_not_run is not None:
        out.append(
            SectionNotRun(section=SECTION_COST_STORAGE, reason=cost_storage_not_run)
        )
    if capital_risk_not_run is not None:
        out.append(
            SectionNotRun(section=SECTION_CAPITAL_RISK, reason=capital_risk_not_run)
        )
    if what_if_lender_risk_not_run is not None:
        out.append(
            SectionNotRun(
                section=SECTION_WHAT_IF_LENDER_RISK,
                reason=what_if_lender_risk_not_run,
            )
        )
    return out


# Tags the DBPL house stylesheet styles only through its own classes.
_DBPL_TAG_CLASSES = {
    "h1": "dbpl-title",
    "h2": "dbpl-section",
    "h3": "dbpl-subsection",
    "table": "dbpl",
}
_STYLE_BLOCK = re.compile(r"<style\b[^>]*>.*?</style>\s*", re.DOTALL | re.IGNORECASE)
_OPEN_TAG = re.compile(r"<(h1|h2|h3|table)(\s[^>]*)?>", re.IGNORECASE)
_CLASS_ATTR = re.compile(r"""\bclass\s*=\s*"([^"]*)\"""", re.IGNORECASE)
_BODY = re.compile(r"<body\b[^>]*>(.*)</body>", re.DOTALL | re.IGNORECASE)
_COVER_SECTION = re.compile(
    r'<section\b[^>]*class\s*=\s*"[^"]*\bcover\b[^"]*"[^>]*>.*?</section>\s*',
    re.DOTALL | re.IGNORECASE,
)
_FIRST_H1 = re.compile(r"<h1\b[^>]*>.*?</h1>\s*", re.DOTALL | re.IGNORECASE)
_H2_ELEMENT = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.DOTALL | re.IGNORECASE)
#: A numeric cell or header: the report's screen rule for ``.num`` is dropped with its
#: stylesheet, so the house ``dbpl-num`` class carries the right alignment in print.
_NUM_CELL = re.compile(
    r'<(td|th)\b([^>]*?)\bclass\s*=\s*"([^"]*\bnum\b[^"]*)"', re.IGNORECASE
)
#: The headings a table's source note names, and the table ends it is put after.
_TABLE_ANCHOR = re.compile(
    r"<(h2|h3)\b[^>]*>(.*?)</\1>|</table>", re.DOTALL | re.IGNORECASE
)
_TAGS = re.compile(r"<[^>]+>")
_PROVENANCE_OPEN = '<div class="dbpl-provenance">'
_DBPL_TEMPLATE_DIR = Path(__file__).resolve().parent / "dbpl" / "templates"
_METADATA_PROBE_TIMEOUT_SECONDS = (
    10  # arch01: bounded subprocess timeout for ls/xattr metadata checks
)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

#: Status / reason for issue of every command-line lender report. A model run issues a draft:
#: nobody has checked, reviewed or approved it, and active HOLDs (#1110, v15.6.1) hold.
DOCUMENT_STATUS = f"Draft - model output for screening; not reviewed; no lender reliance ({', '.join(HOLD_UNION)})"


@dataclass(frozen=True)
class DbplFurniture:
    """The DBPL structural furniture of one printed lender report (``DBPL-01``).

    The house base template (``dbpl_base.html.j2``) renders all of it: the running banner and
    doc-line on every page, the title with its headline caveat, the document-control block
    (control table and revision history with the four-eyes chain) and the print provenance.
    ``caveat`` is also put under every section heading of the report body, un-suppressibly.
    """

    document_id: str
    version: str
    issue_date: str
    status: str
    banner: str
    title: str
    caveat: str
    control: tuple[tuple[str, str], ...]
    revisions: tuple[Mapping[str, str], ...]
    provenance_lines: tuple[str, ...] = ()
    #: The documentary source printed under every table (``DBPL-01``: "a documentary source
    #: for every table"): the model run that produced the figures, by commit and scenario
    #: digest. Each note also names the section the table sits in.
    table_source: str = ""

    def as_doc(self) -> Dict[str, Any]:
        """Return the ``doc`` mapping the DBPL base template reads (no body sections)."""
        return {
            "language": "en",
            "banner": self.banner,
            "document_id": self.document_id,
            "version": self.version,
            "issue_date": self.issue_date,
            "status": self.status,
            "title": self.title,
            "headline_caveat": self.caveat,
            "section_caveat": self.caveat,
            "control_section_number": 0,
            "control": list(self.control),
            "revisions": list(self.revisions),
            "revision_source": (
                "Generated by run_full_pipeline_v14 (emit_lender_report); no human sign-off "
                "is recorded on a model run."
            ),
            "sections": [],
            "first_section_number": 1,
            "provenance_lines": list(self.provenance_lines),
        }


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").upper() or "SCENARIO"


def dbpl_furniture_for(context: ReportContext) -> DbplFurniture:
    """Build the document identity and control furniture for one lender report."""
    issue_date = context.generated_at[:10]
    document_id = (
        f"DBAY-LR-{_slug(context.scenario_variant)}-{issue_date.replace('-', '')}"
    )
    manifest = context.manifest or {}
    control: list[tuple[str, str]] = [
        ("Document ID", document_id),
        ("Title", context.meta.title),
        ("Scenario", context.scenario_variant),
        ("Report version", str(context.meta.version)),
        ("Generated", context.generated_at),
        ("Status / Reason for issue", DOCUMENT_STATUS),
        ("Classification", context.meta.confidentiality),
    ]
    for key, label in (
        ("git_sha", "Model commit"),
        ("config_sha256", "Scenario config SHA-256"),
    ):
        value = manifest.get(key)
        if value:
            control.append((label, str(value)))
    run_identity = [f"run_full_pipeline_v14 on scenario {context.scenario_variant}"]
    if manifest.get("git_sha"):
        run_identity.append(f"model commit {str(manifest['git_sha'])[:12]}")
    if manifest.get("config_sha256"):
        run_identity.append(
            f"scenario config SHA-256 {str(manifest['config_sha256'])[:16]}"
        )
    table_source = (
        f"{document_id}, model output of {', '.join(run_identity)}; "
        f"generated {context.generated_at}"
    )
    return DbplFurniture(
        document_id=document_id,
        table_source=table_source,
        version=f"v{context.meta.version}",
        issue_date=issue_date,
        status="Draft",
        banner=(
            f"{context.meta.confidentiality} | Model output: no lender reliance ({', '.join(HOLD_UNION)})"
        ),
        title=context.meta.title,
        caveat=EXECUTIVE_WORKBOOK_F5_CAVEAT,
        control=tuple(control),
        revisions=(
            {
                "rev": "P01",
                "date": issue_date,
                "status": DOCUMENT_STATUS,
                "prepared": "Model run (automated)",
            },
        ),
    )


def _render_base(furniture: DbplFurniture) -> str:
    from jinja2 import Environment, FileSystemLoader

    env = Environment(
        loader=FileSystemLoader(str(_DBPL_TEMPLATE_DIR)),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    return env.get_template("dbpl_base.html.j2").render(doc=furniture.as_doc())


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def to_dbpl_print_html(
    html: str,
    furniture: DbplFurniture,
    *,
    evidence_readiness_annex: Optional[DbplEvidenceReadinessAnnex] = None,
    compact_automated_missing: bool = True,
    ann_c_annex: Optional[AnnCDbplInput] = None,
) -> str:
    """Print the lender report through the DBPL base template (``DBPL-01``).

    The report body is carried into the house base template, which is extended, not forked:
    the base renders the running banner and doc-line (document ID on every page), the title
    and its headline caveat, the document-control block and the print provenance. Into that
    skeleton goes the report body, re-dressed for print: its screen stylesheet (literal colours
    and sizes) is dropped, its own title is dropped (the base prints it), the house classes are
    added to headings and tables, and the F-5 caveat band is put under every section heading,
    so no section, the capital-risk pages included, prints without it. When
    ``evidence_readiness_annex`` is supplied (opt-in #2120), that validated annex is appended
    to the print body before house styling so it receives the same DBPL classes, caveat band,
    and table source notes; omitted keeps print HTML byte-identical. The text, figures and
    section order of the base report are unchanged.

    Args:
        html: The rendered lender report.
        furniture: The document identity, control and provenance furniture.
        evidence_readiness_annex: Optional validated feasibility evidence-readiness annex.
        ann_c_annex: Explicit synthetic A01 input; revalidated at the print edge.
            Omission preserves the existing report. Not a full producer receipt.

    Returns:
        HTML ready for :func:`app.reports.dbpl.print_core.render_dbpl_pdf`.

    Raises:
        ValueError: the report HTML has no ``<body>`` element.
    """

    def add_class(match: "re.Match[str]") -> str:
        tag, attrs = match.group(1), match.group(2) or ""
        house = _DBPL_TAG_CLASSES[tag.lower()]
        existing = _CLASS_ATTR.search(attrs)
        if existing is None:
            return f'<{tag} class="{house}"{attrs}>'
        classes = " ".join(c for c in (house, existing.group(1).strip()) if c)
        merged = f'class="{classes}"'
        return f"<{tag}{attrs[: existing.start()]}{merged}{attrs[existing.end() :]}>"

    body_match = _BODY.search(_STYLE_BLOCK.sub("", html, count=1))
    if body_match is None:
        raise ValueError("the lender report HTML has no <body> element")
    raw_body = body_match.group(1)
    # Screen HTML renders a dedicated cover <section class="page cover">; DBPL
    # replaces that cover with the Document control / headline HOLD block on
    # Page 1, so strip the redundant screen cover when present (falling back
    # to stripping only the first <h1> for plain HTML fragments).
    body, cover_count = _COVER_SECTION.subn("", raw_body, count=1)
    if cover_count == 0:
        body = _FIRST_H1.sub("", raw_body, count=1)
    if evidence_readiness_annex is not None:
        body = (
            body
            + "\n"
            + render_dbpl_evidence_readiness_annex_html(
                evidence_readiness_annex,
                compact_automated_missing=compact_automated_missing,
            )
        )
    caveat_div = f'<div class="dbpl-caveat">{_escape(furniture.caveat)}</div>'

    def _inject_caveat(match: "re.Match[str]") -> str:
        heading = " ".join(_html.unescape(_TAGS.sub(" ", match.group(1))).split())
        if furniture.caveat and heading.casefold() == "important notice":
            return match.group(0)
        return f"{match.group(0)}\n{caveat_div}"

    def dress(fragment: str, source: str) -> str:
        fragment = _H2_ELEMENT.sub(_inject_caveat, fragment)
        fragment = _OPEN_TAG.sub(add_class, fragment)
        fragment = _NUM_CELL.sub(
            lambda m: f'<{m.group(1)}{m.group(2)}class="{m.group(3)} dbpl-num"',
            fragment,
        )
        return _add_table_sources(fragment, source)

    body = dress(body, furniture.table_source)
    if ann_c_annex is not None:
        annex, annex_source = render_ann_c_annex_html(ann_c_annex)
        body += "\n" + dress(annex, annex_source)

    base = _render_base(furniture)
    at = base.find(_PROVENANCE_OPEN)
    if at < 0:
        at = base.rfind("</body>")
    return base[:at] + body + "\n" + base[at:]


def _add_table_sources(body: str, source: str) -> str:
    """Put a DBPL source note under every table, naming the section it sits in.

    The note uses the house note block (``dbpl-tablenotes`` / ``dbpl-source``), placed
    immediately below the table as the ADB order requires. The section is the nearest
    preceding ``<h3>``, or ``<h2>`` when no ``<h3>`` follows it.
    """
    section = ""
    out: List[str] = []
    last = 0
    for m in _TABLE_ANCHOR.finditer(body):
        if m.group(1):
            # The heading comes from rendered HTML, so its entities are already escaped;
            # unescape it here so the note below is escaped exactly once.
            text = " ".join(_html.unescape(_TAGS.sub(" ", m.group(2))).split())
            section = text
            continue
        out.append(body[last : m.end()])
        where = f"; section: {section}" if section else ""
        out.append(
            '\n<div class="dbpl-tablenotes"><div class="dbpl-source">'
            f'<span class="dbpl-label">Source:</span> {_escape(source + where)}.</div></div>'
        )
        last = m.end()
    out.append(body[last:])
    return "".join(out)


def _render_pdf(
    context: ReportContext,
    html: str,
    pdf_path: Path,
    *,
    evidence_readiness_annex: Optional[DbplEvidenceReadinessAnnex] = None,
    compact_automated_missing: bool = True,
) -> tuple[str, ...]:
    """Print the PDF once, with the print core's provenance stamped into it.

    The provenance does not depend on the document, so it is probed up front rather than
    read from a throwaway first print (#2041).
    """
    from app.reports.assembly_provenance import verify_surface_provenance_alignment
    from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf

    furniture = dbpl_furniture_for(context)
    stamped = dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance())
    result = render_dbpl_pdf(
        to_dbpl_print_html(
            html,
            stamped,
            evidence_readiness_annex=evidence_readiness_annex,
            compact_automated_missing=compact_automated_missing,
        ),
        assembly_provenance=context.assembly_provenance,
    )
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if pdf_path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {pdf_path}")
    if pdf_path.parent.name.startswith(".dbpl-publish-"):
        # _publish_report_pair stages into an exclusively created regular file inside a
        # private mkdtemp directory and relies on Path.write_bytes for I/O failure tests.
        info = os.lstat(pdf_path)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"pdf target is not a regular file: {pdf_path}")
        pdf_path.write_bytes(result.pdf)
    else:
        write_regular_file_bytes(pdf_path, result.pdf, label="pdf")
    staged_pdf = pdf_path.read_bytes()
    if staged_pdf != result.pdf:
        raise OSError("Staged DBPL PDF differs from the rendered bytes")
    if context.assembly_provenance is not None:
        verify_surface_provenance_alignment(
            context.assembly_provenance,
            html_text=html,
            pdf_bytes=staged_pdf,
            exclusive_pdf_attachment=True,
        )
    return result.provenance_lines()


def _validate_report_destinations(html_path: Path, pdf_path: Path) -> None:
    resolved = []
    for path in (html_path, pdf_path):
        ancestor = path.parent
        while ancestor != ancestor.parent:
            if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
                raise ValueError(
                    "refusing to write lender report through symlinked ancestor directory"
                )
            ancestor = ancestor.parent
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(
                    f"Report destination {path} must be a regular file with one link or absent"
                )
        # Treat case and Unicode spelling variants as aliases even before a file
        # exists. The parent resolution also catches aliases through directories.
        resolved.append(
            tuple(
                unicodedata.normalize("NFC", part).casefold()
                for part in path.resolve().parts
            )
        )
    first, second = resolved
    common_length = min(len(first), len(second))
    if first[:common_length] == second[:common_length]:
        raise ValueError(
            "HTML and PDF destinations must be distinct, non-overlapping files"
        )


def _is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    if sys.platform != "darwin":  # pragma: no cover - host OS platform branch
        return False
    resolved = ancestor.resolve(strict=False)
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    return ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    )


def _ensure_safe_output_dir(output_dir: Path, *, label: str) -> Path:
    if output_dir.is_symlink():
        raise ValueError(f"refusing to write {label} through symlinked directory")
    ancestor = output_dir.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
            raise ValueError(
                f"refusing to write {label} through symlinked ancestor directory"
            )
        ancestor = ancestor.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def _plain_report_file_metadata(path: Path) -> tuple[os.stat_result, bytes | None]:
    """Refuse metadata the publisher cannot safely reproduce on a new inode."""
    info = path.lstat()
    provenance = None
    if sys.platform == "darwin":
        # Darwin's ls reports extended ACLs with -e and extended attributes
        # with -@. The OS may label even freshly created files with provenance.
        try:
            result = (
                subprocess.run(  # noqa: S603 - fixed system binary and an absolute path
                    ["/bin/ls", "-lde@b", str(path.absolute())],
                    capture_output=True,
                    check=True,
                    env={"LC_ALL": "C"},
                    timeout=_METADATA_PROBE_TIMEOUT_SECONDS,
                )
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError(
                f"Timed out probing report security metadata for {path}"
            ) from exc
        lines = result.stdout.splitlines()
        mode = lines[0].split(maxsplit=1)[0] if lines and lines[0] else b""
        if (
            not result.stderr
            and len(mode) == 11
            and mode.endswith(b"@")
            and len(lines) == 2
            and lines[1].startswith(b"\tcom.apple.provenance\t")
        ):
            # Compare the native label on the new inode before publication.
            try:
                provenance = (
                    subprocess.check_output(  # noqa: S603 - fixed system binary
                        [
                            "/usr/bin/xattr",
                            "-px",
                            "com.apple.provenance",
                            str(path.absolute()),
                        ],
                        timeout=_METADATA_PROBE_TIMEOUT_SECONDS,
                    )
                )
            except subprocess.TimeoutExpired as exc:
                raise OSError(
                    f"Timed out reading com.apple.provenance xattr for {path}"
                ) from exc
            extended = False
        else:
            extended = len(lines) != 1 or len(mode) != 10 or bool(result.stderr)
    elif sys.platform == "linux":
        extended = bool(os.listxattr(path, follow_symlinks=False))
    else:
        raise OSError(f"Cannot verify report security metadata on {sys.platform}")
    special_mode = stat.S_ISREG(info.st_mode) and bool(info.st_mode & 0o7000)
    if extended or bool(getattr(info, "st_flags", None)) or special_mode:
        raise OSError(f"Cannot safely preserve report security metadata for {path}")
    return info, provenance


def _replace_staged_reports(
    pair: tuple[tuple[Path, Path], ...], recovery_dirs: set[Path]
) -> None:
    # Complete both metadata checks and retain the original inodes before
    # replacing either output. Staging directories are private to this writer.
    backups: dict[Path, Path] = {}
    for staged, destination in pair:
        staged_info, staged_label = _plain_report_file_metadata(staged)
        if destination.exists():
            prior, prior_label = _plain_report_file_metadata(destination)
            if prior_label != staged_label:
                raise OSError(
                    f"Cannot safely preserve report security metadata for {destination}"
                )
            if (prior.st_uid, prior.st_gid) != (staged_info.st_uid, staged_info.st_gid):
                os.chown(staged, prior.st_uid, prior.st_gid)
            staged.chmod(stat.S_IMODE(prior.st_mode))
            prepared, prepared_label = _plain_report_file_metadata(staged)
            if (
                prepared.st_uid,
                prepared.st_gid,
                stat.S_IMODE(prepared.st_mode),
                prepared_label,
            ) != (prior.st_uid, prior.st_gid, stat.S_IMODE(prior.st_mode), prior_label):
                raise OSError(
                    f"Cannot safely preserve report security metadata for {destination}"
                )
            backup_path = staged.with_name("previous")
            backup_path.hardlink_to(destination)
            backups[destination] = backup_path

    recovery_dirs.update(staged.parent for staged, _ in pair)
    committed = False
    try:
        for staged, destination in pair:
            staged.replace(destination)
        committed = True
    finally:
        if committed:
            recovery_dirs.clear()
        else:
            issues: list[str] = []
            for staged, destination in reversed(pair):
                backup = backups.get(destination)
                consumed = False
                try:
                    # A successful rename consumes the stage. Inspect it even
                    # when an interrupt arrived before replace() could return.
                    consumed = not staged.exists()
                    if consumed:
                        if backup is not None:
                            backup.replace(destination)
                        else:
                            destination.unlink(missing_ok=True)
                except OSError as restore_error:
                    detail = f"{destination}: {restore_error}; recovery directory {staged.parent}"
                    if consumed and backup is not None:
                        try:
                            destination.unlink(missing_ok=True)
                        except OSError as remove_error:
                            detail += (
                                f"; unable to withdraw the replacement: {remove_error}"
                            )
                    issues.append(detail)
                else:
                    recovery_dirs.discard(staged.parent)
            if issues:
                raise OSError(
                    "DBPL publication failed and requires manual recovery: "
                    + " | ".join(issues)
                )


def _publish_report_pair(
    context: ReportContext,
    html: str,
    html_path: Path,
    pdf_path: Path,
    annex: Optional[DbplEvidenceReadinessAnnex],
    *,
    compact_automated_missing: bool = True,
) -> tuple[str, ...]:
    """Stage both files and recover their original inodes on failed publication.

    Each rename is atomic on its destination filesystem. The pair requires
    exclusive destination custody and has no cross-file crash or reader atomicity.
    Before the commit point, an exception triggers rollback; an interrupted
    rollback retains any original inodes still needed for manual recovery.
    """
    from app.reports.dbpl import DbplDependencyError

    directories: list[Path] = []
    recovery_dirs: set[Path] = set()
    try:
        for destination in (html_path, pdf_path):
            destination.parent.mkdir(parents=True, exist_ok=True)
            directories.append(
                Path(tempfile.mkdtemp(prefix=".dbpl-publish-", dir=destination.parent))
            )
            _plain_report_file_metadata(directories[-1])
        html_stage, pdf_stage = (directory / "next" for directory in directories)
        for stage in (html_stage, pdf_stage):
            stage.touch(mode=0o600, exist_ok=False)
            _plain_report_file_metadata(stage)
        html_bytes = html.encode("utf-8")
        html_stage.write_bytes(html_bytes)
        staged_html = html_stage.read_bytes()
        if staged_html != html_bytes:
            raise OSError("Staged DBPL HTML differs from the rendered bytes")
        try:
            provenance = _render_pdf(
                context,
                staged_html.decode("utf-8"),
                pdf_stage,
                evidence_readiness_annex=annex,
                compact_automated_missing=compact_automated_missing,
            )
        except DbplDependencyError:
            # Preserve the ordinary HTML-only fallback when there is no PDF to supersede.
            _validate_report_destinations(html_path, pdf_path)
            if annex is None and not pdf_path.exists():
                _replace_staged_reports(((html_stage, html_path),), recovery_dirs)
            raise

        _validate_report_destinations(html_path, pdf_path)
        _replace_staged_reports(
            ((html_stage, html_path), (pdf_stage, pdf_path)), recovery_dirs
        )
        return provenance
    except BaseException as exc:
        if recovery_dirs:
            exc.add_note(
                "Retained DBPL recovery directories: "
                + ", ".join(str(path) for path in sorted(recovery_dirs))
            )
        raise
    finally:
        for directory in directories:
            if directory not in recovery_dirs:
                shutil.rmtree(directory, ignore_errors=True)


def _site_analyses_for(
    scenario: Mapping[str, Any],
    scenario_path: Path,
    builder: Optional[SiteAnalysesBuilder],
) -> tuple[Optional[SiteAnalysesBlock], Optional[str]]:
    """Build the scenario's site-analysis sections, or say why they could not be built.

    Each analysis's own failure is listed inside the block it returns. Only a failure of the
    builder itself (a malformed sections config, say) leaves the whole block out, and it is
    then listed with the other sections not run (FRAMEWORK-02).
    """
    if builder is None:
        from app.reports.site_analysis_sections import build_site_analyses_block

        builder = build_site_analyses_block
    try:
        return builder(scenario, scenario_path), None
    except Exception as exc:  # noqa: BLE001 - listed with its reason, never silent
        return None, (
            "not run: the site-analysis sections could not be built "
            f"({type(exc).__name__}: {exc})"
        )


def build_default_evidence_readiness_input(
    result: Mapping[str, Any],
    scenario_config_path: str | Path,
    *,
    scenario_variant: Optional[str] = None,
) -> DbplEvidenceReadinessInput:
    """Build a strictly honest default ``DbplEvidenceReadinessInput`` for a live run.

    Uses only immutable run-manifest identity and the canonical feasibility-section
    taxonomy. Never fabricates section artifacts, independent reviews, approvals, or
    grade upgrades: every section is marked ``missing`` unless an upstream caller
    supplies a validated package/bindings, review status is ``not_reviewed``,
    distribution is non-distributable internal screening, and all active HOLDs
    (``#1110``, ``v15.6.1``) remain in force.
    """
    from datetime import datetime, timezone

    from analytics.feasibility_report_contract.vocabulary import (
        AchievedGrade,
        AssessmentGrade,
        ConfidentialityClass,
        PackageReleaseStatus,
        ReviewStatus,
    )
    from analytics.feasibility_sections import (
        SectionArtifactBinding,
        load_feasibility_taxonomy,
    )
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
    from analytics.run_manifest import engine_version
    from app.reports.assembly_provenance import AssemblyProvenance, RunIdentity
    from app.reports.dbpl_evidence_readiness import (
        DeclaredDistributionControl,
        DeclaredHoldAndGradeState,
        DeclaredReviewState,
    )

    raw_manifest = result.get("run_manifest")
    if not isinstance(raw_manifest, Mapping):
        raise DbplEvidenceReadinessError(
            "run_manifest must be a mapping to construct evidence_readiness_input"
        )
    raw_sha = raw_manifest.get("config_sha256")
    if not isinstance(raw_sha, str) or not raw_sha.strip():
        raise DbplEvidenceReadinessError(
            "run_manifest.config_sha256 is required to construct evidence_readiness_input"
        )
    cfg_sha = raw_sha.strip().lower()
    raw_run_id = raw_manifest.get("run_id")
    run_id = (
        str(raw_run_id).strip()
        if raw_run_id is not None and str(raw_run_id).strip()
        else f"run-{cfg_sha[:16]}"
    )
    raw_ts = raw_manifest.get("generated_at") or raw_manifest.get("computed_at")
    computed_at = (
        str(raw_ts).strip()
        if raw_ts is not None and str(raw_ts).strip()
        else datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    raw_ver = raw_manifest.get("engine_version") or raw_manifest.get("model_version")
    model_version = (
        str(raw_ver).strip()
        if raw_ver is not None and str(raw_ver).strip()
        else engine_version()
    )
    active_variant = scenario_variant or Path(str(scenario_config_path)).stem
    provenance = AssemblyProvenance(
        assembly_id=f"assembly-{run_id}",
        assembled_at=computed_at,
        assembler_version=model_version,
        assembly_method="canonical_cli",
        is_replay=False,
        input_artifact_digests={"scenario_config": cfg_sha},
        original_run=RunIdentity(
            run_id=run_id,
            computed_at=computed_at,
            config_sha256=cfg_sha,
            scenario_variant=active_variant,
            model_version=model_version,
        ),
    )
    taxonomy = load_feasibility_taxonomy()
    section_bindings = tuple(
        SectionArtifactBinding(
            section=section,
            status="missing",
            has_substantive_evidence=False,
            reason=(
                "No section artifact or independent review package was supplied "
                "by the automated pipeline run."
            ),
        )
        for section in taxonomy.section_names
    )
    return DbplEvidenceReadinessInput(
        case_id=active_variant,
        run_id=run_id,
        config_sha256=cfg_sha,
        assembly_provenance=provenance,
        section_bindings=section_bindings,
        review_state=DeclaredReviewState(
            overall_status=ReviewStatus.NOT_REVIEWED,
            declared_by="pipeline:run_full_pipeline_v14",
            summary=(
                "Automated pipeline run without supplied section artifacts or "
                "independent reviews; active HOLDs (#1110, v15.6.1) remain in force."
            ),
            open_blocking_findings=0,
            open_non_blocking_findings=0,
            section_reviews=(),
        ),
        hold_state=DeclaredHoldAndGradeState(
            hold_active=True,
            surviving_holds=HOLD_UNION,
            target_grade=AssessmentGrade.SCREENING,
            achieved_grade=AchievedGrade.UNGRADED,
            release_status=PackageReleaseStatus.HOLD,
            approval_resolved=False,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
        ),
        distribution=DeclaredDistributionControl(
            distribution_id=f"dist-{run_id}",
            distributable=True,
            distribution_class=ConfidentialityClass.INTERNAL,
            intended_audience="Internal model reviewers and technical advisors",
            permitted_reliance=(
                "Non-reliance screening projection only; no lender reliance granted."
            ),
            redaction_policy="Restricted third-party source references excluded.",
        ),
    )


_VIS01_ANCHOR_RE = re.compile(r"<!--VIS-01:[A-Za-z0-9_.-]+-->")
_GIS_ESG_PLATE_TAGS = frozenset({"safety_and_buffer_map"})


def _embed_verified_gis_plates_html(
    html: str,
    *,
    gis_visual_bundle: Any,
    run_manifest: Optional[Mapping[str, Any]],
) -> tuple[str, Dict[str, Any]]:
    """Verify a same-run GIS visual bundle fail-closed and embed base64 figures (#3039)."""
    from analytics.run_identity import HOLD_UNION
    from app.reports.visual_augmentation import Catalogue
    from app.reports.visual_provenance_verify import (
        MAX_FILE_BYTES,
        MAX_POLICY_BYTES,
        VisualProvenanceError,
        _open_dir_for_manifest,
        _read_regular_child,
        verify_gis_visual_bundle,
    )

    if gis_visual_bundle is None:
        raise ValueError(
            "lender_report.embed_gis_plates=True requires a same-run GIS visual bundle "
            "(enable gis_visual_emitter.enabled=true)"
        )
    if not isinstance(run_manifest, Mapping):
        raise VisualProvenanceError(
            "lender_report.embed_gis_plates=True requires a mapping run_manifest"
        )
    expected_cfg_sha = run_manifest.get("config_sha256")
    if (
        type(expected_cfg_sha) is not str
        or len(expected_cfg_sha) != 64  # arch01: 64-hex SHA-256 digest length
    ):
        raise VisualProvenanceError(
            "run_manifest.config_sha256 is required to embed GIS visual plates"
        )

    if isinstance(gis_visual_bundle, (str, Path)):
        manifest_or_dir = Path(gis_visual_bundle)
    elif isinstance(gis_visual_bundle, Mapping):
        raw_mp = gis_visual_bundle.get("manifest_path")
        if not isinstance(raw_mp, str) or not raw_mp.strip():
            raise ValueError(
                "gis_visual_bundle mapping must provide a non-empty manifest_path"
            )
        manifest_or_dir = Path(raw_mp)
    else:
        raw_mp = getattr(gis_visual_bundle, "manifest_path", None)
        if not isinstance(raw_mp, str) or not raw_mp.strip():
            raise ValueError("gis_visual_bundle must expose a non-empty manifest_path")
        manifest_or_dir = Path(raw_mp)

    verified = verify_gis_visual_bundle(manifest_or_dir)
    _bundle_dir, dir_fd = _open_dir_for_manifest(manifest_or_dir, "MANIFEST.sha256")
    try:
        raw_catalogue = _read_regular_child(
            dir_fd, verified.catalogue_name, limit=MAX_POLICY_BYTES
        )
        if hashlib.sha256(raw_catalogue).hexdigest() != verified.catalogue_sha256:
            raise VisualProvenanceError(
                "GIS catalogue changed after verify_gis_visual_bundle"
            )
        catalogue = Catalogue.model_validate_json(raw_catalogue.decode("utf-8"))
        if not catalogue.assets:
            raise VisualProvenanceError(
                "GIS visual catalogue contains zero assets to embed"
            )
        holds_str = ", ".join(HOLD_UNION)
        slot_blocks: dict[str, list[str]] = {
            "engineering": [],
            "esg": [],
            "executive": [],
        }
        embedded_ids: list[str] = []
        for idx, asset in enumerate(catalogue.assets, start=1):
            if asset.config_sha256 != expected_cfg_sha:
                raise VisualProvenanceError(
                    f"GIS asset {asset.visual_id!r} config_sha256={asset.config_sha256!r} "
                    f"disagrees with active run_manifest.config_sha256={expected_cfg_sha!r}"
                )
            png_bytes = _read_regular_child(
                dir_fd, asset.asset.path, limit=MAX_FILE_BYTES
            )
            actual_sha = hashlib.sha256(png_bytes).hexdigest()
            if actual_sha != asset.asset.sha256:
                raise VisualProvenanceError(
                    f"GIS asset {asset.asset.path!r} SHA-256 mismatch during embedding"
                )
            fig_id = f"GIS-PLATE-{idx:03d}"
            encoded = base64.b64encode(png_bytes).decode("ascii")
            caption = (
                f"{asset.title}. CANDIDATE / UNREVIEWED GIS PLATE "
                f"(admission={asset.admission}, visual_review={asset.visual_review}, "
                f"release_authorized=false; surviving HOLDs: {holds_str}; "
                f"config SHA-256: {expected_cfg_sha[:12]}; "
                f"plate SHA-256: {actual_sha[:12]})."
            )
            markup = (
                f'<figure id="{_escape(fig_id)}" class="vis01-figure">'
                f'<img width="600" src="data:image/png;base64,{encoded}" '
                f'alt="{_escape(asset.alt_text)}"/>'
                f"<figcaption>{_escape(fig_id)} &mdash; {_escape(caption)}</figcaption>"
                "</figure>"
            )
            preferred_slot = (
                "esg"
                if any(tag in _GIS_ESG_PLATE_TAGS for tag in asset.tags)
                else "engineering"
            )
            target_slot = (
                preferred_slot
                if f"<!--VIS-01:{preferred_slot}-->" in html
                else "executive"
            )
            slot_blocks[target_slot].append(markup)
            embedded_ids.append(fig_id)
    finally:
        os.close(dir_fd)

    updated = html
    for slot_name, blocks in slot_blocks.items():
        if not blocks:
            continue
        marker = f"<!--VIS-01:{slot_name}-->"
        if marker not in updated:
            raise VisualProvenanceError(
                f"VIS-01 anchor {marker} missing from rendered lender report HTML"
            )
        updated = updated.replace(marker, "".join(blocks), 1)

    updated = _VIS01_ANCHOR_RE.sub("", updated)
    if "<!--VIS-01:" in updated:
        raise VisualProvenanceError(
            "unreplaced VIS-01 anchor marker remained after GIS plate embedding"
        )

    receipt: Dict[str, Any] = {
        "status": "gis_plates_embedded",
        "figure_count": len(embedded_ids),
        "embedded_figure_ids": embedded_ids,
        "manifest_sha256": verified.manifest_sha256,
        "catalogue_name": verified.catalogue_name,
        "catalogue_sha256": verified.catalogue_sha256,
        "verified_assets": list(verified.verified_assets),
        "config_sha256": expected_cfg_sha,
        "admission": "candidate",
        "visual_review": "unreviewed",
        "hold_union": list(HOLD_UNION),
        "report_qa_required": True,
        "lender_acceptance_granted": False,
        "release_authorized": False,
    }
    return updated, receipt


def emit_lender_report_from_pipeline(
    result: Mapping[str, Any],
    scenario_config_path: str | Path,
    output_html_path: str | Path,
    *,
    output_pdf_path: Optional[str | Path] = None,
    capital_risk: Optional[CapitalRiskReport] = None,
    capital_risk_not_run: Optional[str] = None,
    interaction_grid: Optional[TwoFactorInteractionGrid] = None,
    tech_comparison: Optional[TechComparisonBlock] = None,
    grid_screen: Optional[Any] = None,
    resource_trend: Optional[Union[ResourceTrendBlock, Mapping[str, Any]]] = None,
    n_trials: Optional[int] = None,
    seed: Optional[int] = None,
    npv_metric: str = "equity_npv",
    require_pdf: bool = True,
    scenario_variant: Optional[str] = None,
    generated_at: Optional[str] = None,
    profile: ReportSensitivityProfile = PRODUCTION_REPORT_SENSITIVITY_PROFILE,
    sensitivity_computer: SensitivityComputer = compute_report_sensitivity,
    capital_risk_builder: Optional[CapitalRiskBuilder] = None,
    aep_resource_builder: AepResourceBuilder = build_aep_resource_sensitivity,
    capital_structure: CapitalStructureSettings = DEFAULT_CAPITAL_STRUCTURE_SETTINGS,
    capital_structure_builder: CapitalStructureBuilder = build_capital_structure_section,
    sensitivities: LenderSensitivitySettings = DEFAULT_SENSITIVITY_SETTINGS,
    sensitivities_builder: LenderSensitivityBuilder = build_lender_sensitivity_section,
    cost_storage: CostStorageSettings = DEFAULT_COST_STORAGE_SETTINGS,
    cost_storage_builder: CostStorageBuilder = build_cost_storage_section,
    what_if_lender_risk: WhatIfLenderRiskSettings = DEFAULT_WHAT_IF_LENDER_RISK_SETTINGS,
    what_if_lender_risk_builder: WhatIfLenderRiskBuilder = build_what_if_lender_risk_section,
    mc_result: Optional[MonteCarloResult] = None,
    site_analyses_builder: Optional[SiteAnalysesBuilder] = None,
    recomputed_p90_builder: RecomputedP90Builder = build_recomputed_p90_block,
    visual_settings: Optional[Mapping[str, Any]] = None,
    visual_emit_all: bool = False,
    embed_gis_plates: bool = False,
    gis_visual_bundle: Optional[Any] = None,
    dbpl_evidence_readiness: (
        DbplEvidenceReadinessSettings | Mapping[str, Any]
    ) = DEFAULT_DBPL_EVIDENCE_READINESS_SETTINGS,
    evidence_readiness_input: Optional[
        DbplEvidenceReadinessInput | Mapping[str, Any]
    ] = None,
) -> LenderReportOutput:
    """Write the combined lender report for a finance run, as HTML and a DBPL PDF (#1752).

    Args:
        result: The finance result ``run_v14_pipeline`` returned for this scenario.
        scenario_config_path: The effective scenario the run used.
        output_html_path: Where to write the HTML (parents created).
        output_pdf_path: Where to write the PDF; defaults to the HTML path with ``.pdf``.
        capital_risk: The capital-risk report the same run already built, if any. It is used
            as is, so the Monte Carlo runs once per run.
        capital_risk_not_run: Why the capital-risk section is left out (for example, that
            emitter failed in this run). Takes precedence over running the Monte Carlo here.
        n_trials: Trial count when this emitter runs the Monte Carlo itself; defaults to the
            capital-risk emitter's default. The lender floor applies and cannot be lowered here.
        seed: Monte Carlo seed; defaults to the scenario's ``monte_carlo.seed``.
        npv_metric: NPV bucket for the distribution chart.
        require_pdf: Raise when the DBPL print stack is incomplete. When false the HTML is still
            written and the reason the PDF was not is recorded.
        scenario_variant: Report label; defaults to the scenario file stem.
        generated_at: Timestamp stamped on the report; defaults to now (UTC).
        profile: Sensitivity profile; the CLI uses the production profile, as the API does.
        sensitivity_computer: Seam for tests; production uses
            :func:`~app.reports.report_orchestration.compute_report_sensitivity`.
        visual_settings: Optional source-bound visual augmentation settings.
        visual_emit_all: Whether unset visual opt-in follows the run emit-all flag.
        capital_risk_builder: Seam for tests; production uses
            :func:`~app.reports.capital_risk_emit.build_capital_risk_report_for_scenario`.
        aep_resource_builder: Seam for tests; production uses
            :func:`~app.reports.aep_resource_sensitivity.build_aep_resource_sensitivity`, the
            wind-resource AEP tornado and Monte Carlo (#1615 step B).
        capital_structure: The capital-structure screening settings
            (``lender_report.capital_structure``); off by default (#1825 slice i).
        capital_structure_builder: Seam for tests; production uses
            :func:`~app.reports.capital_structure_section.build_capital_structure_section`.
        sensitivities: The lender sensitivities settings (``lender_report.sensitivities``);
            off by default (#1825 slice ii).
        sensitivities_builder: Seam for tests; production uses
            :func:`~app.reports.lender_sensitivity_section.build_lender_sensitivity_section`.
        cost_storage: The cost and storage settings (``lender_report.cost_storage``); off by
            default (#1825 slice iii).
        cost_storage_builder: Seam for tests; production uses
            :func:`~app.reports.cost_storage_section.build_cost_storage_section`.
        what_if_lender_risk: The what-if and CASPER lender-risk settings
            (``lender_report.what_if_lender_risk``); off by default (#1825 slice iv).
        what_if_lender_risk_builder: Seam for tests; production uses
            :func:`~app.reports.what_if_lender_risk_section.build_what_if_lender_risk_section`.
        mc_result: Pre-computed lender-grade :class:`MonteCarloResult` from this run, if any.
        site_analyses_builder: Seam for tests; production uses
            :func:`~app.reports.site_analysis_sections.build_site_analyses_block`.
        recomputed_p90_builder: Seam for tests; production uses
            :func:`~app.reports.recomputed_p90_section.build_recomputed_p90_block`, the
            recomputed P90 cover of the committed debt (#1895).
        dbpl_evidence_readiness: Strict opt-in switch
            (``lender_report.dbpl.evidence_readiness``); defaults to ``enabled=False``
            (#2120). Non-Boolean ``enabled`` values raise.
        evidence_readiness_input: Validated producer/section/run/assembly readiness input
            bound to the active run; required and verified before any emission when
            ``dbpl_evidence_readiness.enabled`` is ``True``.

    Returns:
        The paths written, the sections left out, and the PDF's print provenance.

    Raises:
        app.reports.dbpl.DbplDependencyError: ``require_pdf`` is true and the ``[report]`` extra
            is incomplete, or a missing stack would leave an older PDF beside replacement
            HTML. An ordinary HTML-only report can still be written when no PDF exists.
        ProvenanceMismatchError: The opted-in PDF verifier is unavailable or the
            staged report fails provenance verification.
    """
    if type(embed_gis_plates) is not bool:
        raise ValueError(
            "lender_report.embed_gis_plates must be a strict Boolean "
            f"(true/false); got {embed_gis_plates!r}"
        )
    if isinstance(dbpl_evidence_readiness, DbplEvidenceReadinessSettings):
        er_settings = dbpl_evidence_readiness
    elif isinstance(dbpl_evidence_readiness, Mapping):
        er_settings = dbpl_evidence_readiness_settings_from_config(
            dbpl_evidence_readiness
        )
    else:
        raise DbplEvidenceReadinessError(
            "dbpl_evidence_readiness must be DbplEvidenceReadinessSettings or a "
            f"mapping; got {type(dbpl_evidence_readiness).__name__}"
        )

    html_path = Path(output_html_path)
    pdf_path = (
        Path(output_pdf_path)
        if output_pdf_path is not None
        else html_path.with_suffix(".pdf")
    )
    _validate_report_destinations(html_path, pdf_path)
    if er_settings.enabled:
        from app.reports.assembly_provenance import require_pdf_provenance_verifier

        require_pdf_provenance_verifier()

    scenario = dict(load_scenario_config(str(scenario_config_path)))
    active_variant = scenario_variant or Path(str(scenario_config_path)).stem
    raw_manifest = result.get("run_manifest")
    if (
        "run_manifest" in result
        and raw_manifest is not None
        and not isinstance(raw_manifest, Mapping)
    ):
        raise DbplEvidenceReadinessError(
            "run_manifest in pipeline result must be a mapping when present"
        )
    if (
        isinstance(raw_manifest, Mapping)
        and raw_manifest.get("config_sha256") is not None
    ):
        from analytics.evaluation_v14 import evaluated_scenario_config
        from analytics.finance.p90_cover import priced_config
        from analytics.run_manifest import config_sha256

        manifest_cfg_sha = raw_manifest["config_sha256"]
        if type(manifest_cfg_sha) is not str or not _SHA256_HEX_RE.fullmatch(
            manifest_cfg_sha
        ):
            raise ValueError(
                "run_manifest.config_sha256 must be a 64-character lowercase hex SHA-256 digest"
            )
        debt_res = result.get("debt_result")
        p90_cover_block = (
            debt_res.get("p90_cover") if isinstance(debt_res, Mapping) else None
        )
        scenario_variants: list[dict[str, Any]] = [dict(scenario)]
        if isinstance(p90_cover_block, Mapping):
            scenario_variants.append(priced_config(scenario, p90_cover_block))
        abs_cfg_path = Path(str(scenario_config_path)).resolve(strict=False)
        for base_var in list(scenario_variants):
            if isinstance(base_var.get("meta"), Mapping) and base_var["meta"].get(
                "source_path"
            ) != str(abs_cfg_path):
                with_abs_meta = copy.deepcopy(base_var)
                with_abs_meta["meta"] = {
                    **dict(with_abs_meta["meta"]),
                    "source_path": str(abs_cfg_path),
                }
                scenario_variants.append(with_abs_meta)
        candidate_shas = set()
        for var in scenario_variants:
            candidate_shas.add(config_sha256(evaluated_scenario_config(dict(var))))
            candidate_shas.add(config_sha256(dict(var)))
        if not any(
            hmac.compare_digest(manifest_cfg_sha, c_sha) for c_sha in candidate_shas
        ):
            eval_sha_sample = config_sha256(evaluated_scenario_config(dict(scenario)))
            raise ValueError(
                f"scenario_config_path SHA-256 ({eval_sha_sample}) disagrees with "
                f"run_manifest.config_sha256 ({manifest_cfg_sha})"
            )

    evidence_annex: Optional[DbplEvidenceReadinessAnnex] = None
    if er_settings.enabled:
        if evidence_readiness_input is None:
            raise DbplEvidenceReadinessError(
                "lender_report.dbpl.evidence_readiness.enabled is True but "
                "evidence_readiness_input was not supplied"
            )
        from analytics.evaluation_v14 import evaluated_scenario_config

        evidence_annex = build_dbpl_evidence_readiness_annex(
            evidence_readiness_input,
            scenario_variant=active_variant,
            run_manifest=raw_manifest if isinstance(raw_manifest, Mapping) else None,
            scenario_config=evaluated_scenario_config(dict(scenario)),
        )
    captured_mc: list[MonteCarloResult] = []
    observed_mc_objects: list[MonteCarloResult] = []
    if capital_risk is not None and mc_result is not None:
        observed_mc_objects.append(mc_result)

    if capital_risk is None and capital_risk_not_run is None:
        mc = scenario.get("monte_carlo")
        if not (isinstance(mc, Mapping) and mc.get("parameters")):
            capital_risk_not_run = f"not run: {NO_MONTE_CARLO_PARAMETERS}"
        else:
            from app.reports.capital_risk_emit import (
                DEFAULT_CAPITAL_RISK_N_TRIALS,
                build_capital_risk_report_for_scenario,
            )

            builder = capital_risk_builder or build_capital_risk_report_for_scenario
            try:
                cr_kwargs: Dict[str, Any] = {
                    "n_trials": (
                        DEFAULT_CAPITAL_RISK_N_TRIALS if n_trials is None else n_trials
                    ),
                    "seed": seed,
                    "npv_metric": npv_metric,
                }
                if (
                    mc_result is None
                    and builder is build_capital_risk_report_for_scenario
                ):
                    cr_kwargs["on_mc_result"] = captured_mc.append
                capital_risk = builder(
                    scenario_config_path,
                    html_path.parent / LENDER_REPORT_FILES_DIR,
                    **cr_kwargs,
                )
            except (
                Exception
            ) as exc:  # noqa: BLE001 - listed with its reason, never silent
                capital_risk_not_run = (
                    "not run: the Monte Carlo could not run under the lender guards "
                    f"({type(exc).__name__}: {exc})"
                )

    if captured_mc:
        observed_mc_objects.extend(captured_mc)
    active_mc_result = (
        mc_result
        if mc_result is not None
        else (captured_mc[0] if captured_mc else None)
    )

    sensitivity = sensitivity_computer(scenario, profile=profile)
    aep_built = aep_resource_builder(scenario, result)
    aep_resource = (
        aep_built if isinstance(aep_built, AepResourceSensitivityBlock) else None
    )
    try:
        cs_built: Union[CapitalStructureBlock, str] = capital_structure_builder(
            scenario_config_path, scenario, capital_structure
        )
    except Exception as exc:  # noqa: BLE001 - an opt-in section never sinks the report
        # #1859 domain D-4: listed under "Sections not run", as the capital-risk builder's
        # failures are.
        logger.exception("Capital-structure screening could not be built")
        cs_built = f"not run: could not be built ({type(exc).__name__}: {exc})"
    cs_block = cs_built if isinstance(cs_built, CapitalStructureBlock) else None
    try:
        ls_built: Union[LenderSensitivityBlock, str] = sensitivities_builder(
            scenario_config_path, scenario, sensitivities
        )
    except Exception as exc:  # noqa: BLE001 - an opt-in section never sinks the report
        logger.exception("Lender sensitivities could not be built")
        ls_built = f"not run: could not be built ({type(exc).__name__}: {exc})"
    ls_block = ls_built if isinstance(ls_built, LenderSensitivityBlock) else None
    try:
        csx_built: Union[CostStorageBlock, str] = cost_storage_builder(
            scenario_config_path, scenario, result, cost_storage
        )
    except Exception as exc:  # noqa: BLE001 - an opt-in section never sinks the report
        logger.exception("Cost and storage section could not be built")
        csx_built = f"not run: could not be built ({type(exc).__name__}: {exc})"
    csx_block = csx_built if isinstance(csx_built, CostStorageBlock) else None
    try:
        wi_kwargs: Dict[str, Any] = {"mc_result": active_mc_result}
        if what_if_lender_risk_builder is build_what_if_lender_risk_section:
            wi_kwargs["on_mc_result"] = observed_mc_objects.append
        wi_built: Union[WhatIfLenderRiskBlock, str] = what_if_lender_risk_builder(
            scenario_config_path,
            scenario,
            what_if_lender_risk,
            **wi_kwargs,
        )
    except (ValueError, FileNotFoundError):
        if what_if_lender_risk.enabled:
            raise
        logger.exception("What-if and lender-risk section could not be built")
        wi_built = "not run: could not be built (misconfigured while disabled)"
    except Exception as exc:  # noqa: BLE001 - an opt-in section never sinks the report
        logger.exception("What-if and lender-risk section could not be built")
        wi_built = f"not run: could not be built ({type(exc).__name__}: {exc})"
    wi_block = wi_built if isinstance(wi_built, WhatIfLenderRiskBlock) else None
    left_out = sections_not_run(
        sensitivity,
        scenario,
        capital_risk_not_run=capital_risk_not_run,
        aep_resource_not_run=None if aep_resource is not None else str(aep_built),
        capital_structure_not_run=None if cs_block is not None else str(cs_built),
        lender_sensitivities_not_run=None if ls_block is not None else str(ls_built),
        cost_storage_not_run=None if csx_block is not None else str(csx_built),
        what_if_lender_risk_not_run=None if wi_block is not None else str(wi_built),
    )
    site_analyses, site_analyses_not_run = _site_analyses_for(
        scenario, Path(str(scenario_config_path)), site_analyses_builder
    )
    if site_analyses_not_run is not None:
        left_out.append(
            SectionNotRun(section=SECTION_SITE_ANALYSES, reason=site_analyses_not_run)
        )
    tariff_status: Optional[TariffLegalStatusBlock] = None
    try:
        resolved, tariff_status = build_tariff_status(
            scenario, Path(str(scenario_config_path)).stem
        )
        site_analyses = label_site_analyses(site_analyses, resolved)
    except Exception as exc:  # noqa: BLE001 - listed with its reason, never silent
        # #1837: a malformed registry leaves the status out and says so; the site-analysis
        # figures it would have labelled are then left out too, so no figure on an
        # unpublished rate reaches the report without its label.
        logger.exception("Tariff legal status could not be built")
        left_out.append(
            SectionNotRun(
                section=SECTION_TARIFF_STATUS,
                reason=f"not run: could not be built ({type(exc).__name__}: {exc})",
            )
        )
        if site_analyses is not None:
            left_out.append(
                SectionNotRun(
                    section=SECTION_SITE_ANALYSES,
                    reason=(
                        "not run: the tariff legal status that labels these figures "
                        "could not be built"
                    ),
                )
            )
            site_analyses = None
    try:
        p90_built: Union[RecomputedP90Block, str] = recomputed_p90_builder(
            scenario, result
        )
    except Exception as exc:  # noqa: BLE001 - listed with its reason, never silent
        logger.exception("Recomputed P90 cover could not be built")
        p90_built = f"not run: could not be built ({type(exc).__name__}: {exc})"
    p90_block = p90_built if isinstance(p90_built, RecomputedP90Block) else None
    if p90_block is None:
        left_out.append(
            SectionNotRun(section=SECTION_RECOMPUTED_P90, reason=str(p90_built))
        )
    case = report_case_from_pipeline_result(
        result,
        scenario_config=scenario,
        scenario_variant=active_variant,
        generated_at=generated_at
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    wake_prov = build_wake_provenance_summary(scenario)
    wake_limitations: list[LimitationRow] = []
    if wake_prov["applicable"]:
        if wake_prov["wake_basis_declared"]:
            parts = [
                f"Declared wake_basis study: {wake_prov['study_output'] or wake_prov['study_settings']}."
            ]
            if wake_prov["turbines"]:
                parts.append(f"Turbines: {', '.join(wake_prov['turbines'])}.")
            if wake_prov["min_spacing_d"] is not None:
                parts.append(f"Min spacing: {float(wake_prov['min_spacing_d']):.2f} D.")
            if wake_prov["tight_spacing_warning"]:
                parts.append(str(wake_prov["tight_spacing_warning"]))
            wake_detail = " ".join(parts)
        else:
            wake_detail = str(wake_prov["warning"])
        wake_limitations.append(
            LimitationRow(topic="Wake provenance", detail=wake_detail)
        )
    context = build_report_context_from_case(
        case,
        sensitivity,
        capital_risk=capital_risk,
        interaction_grid=interaction_grid,
        tech_comparison=tech_comparison,
        grid_screen=grid_screen,
        resource_trend=resource_trend,
        sections_not_run=left_out,
        aep_resource_sensitivity=aep_resource,
        capital_structure=cs_block,
        lender_sensitivities=ls_block,
        cost_storage=csx_block,
        what_if_lender_risk=wi_block,
        assembly_provenance=(
            evidence_annex.assembly_provenance if evidence_annex is not None else None
        ),
    ).model_copy(
        update={
            "site_analyses": site_analyses,
            "tariff_legal_status": tariff_status,
            "recomputed_p90": p90_block,
        }
    )
    if wake_limitations:
        context = context.model_copy(
            update={
                "model_limitations": [*context.model_limitations, *wake_limitations]
            }
        )
    html = render_report_html(context, visual_anchors=embed_gis_plates)
    visual_receipt: Optional[Dict[str, Any]] = (
        {"status": "not_applicable", "reason": "no admitted visual policy configured"}
        if visual_emit_all and visual_settings is None
        else None
    )
    visual_explicit = False
    visual_bundle: Any = None
    if visual_settings is not None:
        raw_enabled = visual_settings.get("enabled")
        if raw_enabled is not None and not isinstance(raw_enabled, bool):
            raise ValueError("visuals.enabled must be a boolean or null")
        if raw_enabled is not False and (raw_enabled is True or visual_emit_all):
            from app.reports.visual_augmentation import (
                VisualAugmentationError,
                VisualSettings,
                augment_documents,
            )

            visual_explicit = raw_enabled is True
            try:
                visual_config = VisualSettings.model_validate(dict(visual_settings))
                if visual_config.active(visual_emit_all):
                    origin = result.get("run_manifest")
                    if not isinstance(origin, Mapping):
                        raise VisualAugmentationError(
                            "originating run manifest unavailable"
                        )
                    visual_bundle = augment_documents(
                        {"combined": render_report_html(context, visual_anchors=True)},
                        context,
                        visual_config,
                        html_path.parent,
                        run_manifest=origin,
                    )
                    html = visual_bundle.documents["combined"]
                    visual_receipt = visual_bundle.receipt()
                else:
                    visual_receipt = {
                        "status": "not_applicable",
                        "reason": "visual policy not enabled or not supplied",
                    }
            except (VisualAugmentationError, OSError, ValueError) as exc:
                if visual_explicit:
                    raise VisualAugmentationError(
                        "explicit VIS-01 augmentation failed"
                    ) from exc
                visual_receipt = {
                    "status": "failed",
                    "reason": "VIS-01 validation or assembly failed; no augmented output",
                }
        else:
            visual_receipt = {
                "status": "off",
                "reason": "visual policy not enabled or not supplied",
            }
    if visual_bundle is not None:
        from app.reports.visual_provenance_verify import verify_visual_bundle

        verified_visuals = verify_visual_bundle(
            visual_bundle.manifest_path,
            documents=visual_bundle.documents,
        )
        if visual_receipt is None:
            visual_receipt = {}
        visual_receipt["provenance_verification"] = {
            "assembly_id": verified_visuals.assembly_id,
            "manifest_sha256": verified_visuals.manifest_sha256,
            "policy_id": verified_visuals.policy_id,
            "audience": verified_visuals.audience,
            "figure_count": verified_visuals.figure_count,
            "decision_count": verified_visuals.decision_count,
            "verified_assets": list(verified_visuals.verified_assets),
            "documents_verified": verified_visuals.documents_verified,
            "report_qa_required": verified_visuals.report_qa_required,
            "lender_acceptance_granted": verified_visuals.lender_acceptance_granted,
        }
    if embed_gis_plates:
        if visual_bundle is not None:
            raise ValueError(
                "lender_report.embed_gis_plates=True cannot be combined with an active "
                "lender_report.visuals policy bundle in the same assembly"
            )
        raw_manifest_for_gis = result.get("run_manifest")
        html, gis_embed_receipt = _embed_verified_gis_plates_html(
            html,
            gis_visual_bundle=gis_visual_bundle,
            run_manifest=(
                raw_manifest_for_gis
                if isinstance(raw_manifest_for_gis, Mapping)
                else None
            ),
        )
        if visual_receipt is None or visual_receipt.get("status") in {
            "not_applicable",
            "off",
        }:
            visual_receipt = gis_embed_receipt
        else:
            visual_receipt["gis_plates_verification"] = gis_embed_receipt
    if evidence_annex is not None:
        evidence_annex = enrich_annex_with_report_context(
            evidence_annex,
            context,
            html_text=html,
        )

    from app.reports.dbpl import DbplDependencyError

    observed_mc_ids = tuple(dict.fromkeys(str(id(obj)) for obj in observed_mc_objects))
    er_receipt = evidence_annex.receipt() if evidence_annex is not None else None
    try:
        provenance = _publish_report_pair(
            context,
            html,
            html_path,
            pdf_path,
            evidence_annex,
            compact_automated_missing=er_settings.compact_automated_missing,
        )
    except DbplDependencyError as exc:
        if (
            require_pdf
            or visual_explicit
            or embed_gis_plates
            or er_settings.enabled
            or pdf_path.exists()
        ):
            raise
        return LenderReportOutput(
            html_path=html_path,
            pdf_path=None,
            pdf_not_written=f"the DBPL print stack is incomplete: {exc}",
            sections_not_run=tuple(left_out),
            mc_object_ids=observed_mc_ids,
            visuals=visual_receipt,
            evidence_readiness=er_receipt,
            wake_provenance=wake_prov,
        )
    return LenderReportOutput(
        html_path=html_path,
        pdf_path=pdf_path,
        pdf_not_written=None,
        sections_not_run=tuple(left_out),
        pdf_provenance=provenance,
        mc_object_ids=observed_mc_ids,
        visuals=visual_receipt,
        evidence_readiness=er_receipt,
        wake_provenance=wake_prov,
    )


def emit_internal_risk_debt_dbpl(
    search: "ModelDebtSearch",
    holdout: "Holdout | None",
    *,
    scenario: str,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Render the opt-in risk-debt annexure through canonical DBPL, with no new computation."""
    from datetime import datetime, timezone

    from analytics.mc.risk_constrained_debt import model_search_summary
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE
    from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf

    summary = model_search_summary(search, holdout)
    receipt = str(summary["receipt_sha256"])
    date = datetime.now(timezone.utc).date().isoformat()
    active_holds = ", ".join(HOLD_UNION)
    furniture = DbplFurniture(
        document_id=f"RISK-DEBT-{receipt[:16]}",
        version="v1",
        issue_date=date,
        status="Draft",
        banner=f"Internal engineering screening | No lender reliance ({active_holds})",
        title="Risk-constrained debt screening",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(
            ("Scenario", scenario),
            ("Model config SHA-256", search.base_config_digest),
            ("Selection cohort SHA-256", search.selection.cohort_digest),
            ("Result receipt SHA-256", receipt),
            ("Financing basis", search.financing_basis),
            ("Review", "Not independently approved"),
        ),
        revisions=(
            {
                "rev": "P01",
                "date": date,
                "status": "Internal engineering screening",
                "prepared": "Automated optimizer",
            },
        ),
        table_source=f"Canonical model risk debt receipt SHA-256 {receipt}",
    )
    cap = search.selection.constraint.maximum_breach_fraction
    selected = search.selection.selected

    def row(score: "Score") -> str:
        c = score.candidate
        return (
            "<tr>"
            + "".join(
                f"<td>{_escape(str(v))}</td>"
                for v in (
                    c.key,
                    c.debt_usd_cents,
                    f"{score.breaches}/{score.n}",
                    "pass" if score.deterministic_feasible else "fail",
                    "pass" if score.feasible else "fail",
                )
            )
            + "</tr>"
        )

    html = (
        "<html><body><h1>Risk-constrained debt screening</h1>"
        "<h2>Selection on declared realized cohort</h2>"
        f"<p>Minimum DSCR floor: {search.selection.constraint.dscr_floor}; risk cap: {cap}. "
        + (
            "Declared native schedule, debt valued at financial-close FX; event-date FX for service and interest. Not authenticated obligations. "
            if search.financing_basis == "declared_native_event_date_not_authenticated"
            else "Model USD-equivalent debt, not authenticated native obligations. "
        )
        + "Empirical breach frequency is not certified risk. </p>"
        f"<p>Selected candidate: {_escape(selected.candidate.key) if selected else 'None feasible'}.</p>"
        "<table><thead><tr><th>Candidate</th><th>Debt USD cents</th><th>Breaches / N</th>"
        "<th>Deterministic</th><th>Combined feasibility</th></tr></thead><tbody>"
        + "".join(row(s) for s in search.selection.scores)
        + "</tbody></table>"
        "<h2>Independent holdout status</h2>"
    )
    if holdout is None:
        html += "<p>Not computed. No statistical validation is claimed.</p>"
    else:
        html += (
            f"<p>Selected-only replay: {_escape(holdout.score.candidate.key)}; "
            f"breaches / N: {holdout.score.breaches}/{holdout.score.n}; "
            f"one-sided upper bound: {holdout.upper_bound:.10g}; "
            f"confidence: {holdout.confidence:.10g}; bound criterion: "
            f"{'pass' if holdout.passes_bound else 'fail'}. "
            "IID is declared, not authenticated. No lender reliance.</p>"
            f"<p>Holdout cohort SHA-256: {holdout.score.candidate.cohort_digest}</p>"
        )
    html += "</body></html>"
    stamped = dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance())
    rendered_html = to_dbpl_print_html(html, stamped)
    result = render_dbpl_pdf(rendered_html)
    _ensure_safe_output_dir(output_dir, label="risk_debt_dbpl")
    hp = output_dir / "risk-debt.html"
    pp = output_dir / "risk-debt.pdf"
    write_regular_file_text(hp, rendered_html, label="risk_debt_html")
    write_regular_file_bytes(pp, result.pdf, label="risk_debt_pdf")
    return hp, pp


def emit_internal_joint_spv_dbpl(
    receipt: dict[str, Any], *, scenario: str, output_dir: Path
) -> tuple[Path, Path]:
    """Render paired covenant risk through the canonical DBPL renderer."""
    from datetime import datetime, timezone

    from analytics.run_identity import F5_NON_RELIANCE_NOTICE
    from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf

    identity = receipt["receipt_sha256"]
    date = datetime.now(timezone.utc).date().isoformat()
    active_holds = ", ".join(HOLD_UNION)
    furniture = DbplFurniture(
        document_id=f"JOINT-SPV-{identity[:16]}",
        version="v1",
        issue_date=date,
        status="Draft",
        banner=f"Internal engineering screening | No lender reliance ({active_holds})",
        title="Joint SPV covenant risk",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(
            ("Scenario", scenario),
            ("Result receipt SHA-256", identity),
            ("Population SHA-256", receipt["population_identity"]),
            ("Financing basis", receipt["basis"]),
            ("A schedule", receipt["schedule_digests"][0]),
            ("B schedule", receipt["schedule_digests"][1]),
            ("Review", "Not independently approved"),
        ),
        revisions=(
            {
                "rev": "P01",
                "date": date,
                "status": "Internal engineering screening",
                "prepared": "Automated model",
            },
        ),
        table_source=f"Canonical paired receipt SHA-256 {identity}",
    )
    counts = receipt["counts"]
    html = (
        "<html><body><h1>Joint SPV covenant risk</h1>"
        "<p>Held model USD-equivalent schedules, not authenticated native obligations. "
        "Empirical breach frequencies on declared realized inputs, not certified probabilities. "
        "Weakest normalized DSCR is the minimum of entity DSCR divided by its own floor; "
        "not pooled cash flow, consolidated NPV or a cross-guarantee.</p>"
        f"<p>Paired denominator: {counts['n']}. A floor: {receipt['floors'][0]}; B floor: {receipt['floors'][1]}.</p>"
        "<table><thead><tr><th>Event</th><th>Breaches / N</th><th>Empirical fraction</th></tr></thead><tbody>"
    )
    for key, label in (
        ("a", "A breaches"),
        ("b", "B breaches"),
        ("union", "Either breaches"),
        ("intersection", "Both breach"),
    ):
        html += f"<tr><td>{label}</td><td>{counts[key]}/{counts['n']}</td><td>{receipt['empirical_probabilities'][key]:.8g}</td></tr>"
    html += "</tbody></table><h2>Weakest normalized covenant downside</h2>"
    for key, value in receipt["weakest_normalized_dscr_quantiles"].items():
        html += f"<p>Quantile {_escape(key)}: {value:.8g}</p>"
    if "operating_adjustments_digests" in receipt:
        html += "<h2>External shared storage operating settlement</h2><p>Declared annual grid-only operating settlement enters canonical tax and CFADS in LKR equivalent; model debt service held. Any separate funded capital or native debt basis is disclosed in the integrated portfolio receipt. Unlisted years no increment.</p>"
        for entity, i in (("A", 0), ("B", 1)):
            html += f"<p>SPV {entity} operating adjustment SHA-256: {_escape(receipt['operating_adjustments_digests'][i])}</p>"
    html += "</body></html>"
    stamped = dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance())
    rendered_html = to_dbpl_print_html(html, stamped)
    result = render_dbpl_pdf(rendered_html)
    _ensure_safe_output_dir(output_dir, label="joint_spv_dbpl")
    hp = output_dir / "joint-spv.html"
    pp = output_dir / "joint-spv.pdf"
    write_regular_file_text(hp, rendered_html, label="joint_spv_html")
    write_regular_file_bytes(pp, result.pdf, label="joint_spv_pdf")
    return hp, pp


def emit_internal_shared_bess_dbpl(
    receipt: dict[str, Any], *, scenario: str, output_dir: Path
) -> tuple[Path, Path]:
    """Render the internal shared-BESS allocation annexure as HTML and DBPL PDF."""
    from datetime import datetime, timezone
    from fractions import Fraction

    from analytics.run_identity import F5_NON_RELIANCE_NOTICE
    from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf

    identity = receipt["receipt_sha256"]
    date = datetime.now(timezone.utc).date().isoformat()
    active_holds = ", ".join(HOLD_UNION)
    furniture = DbplFurniture(
        document_id=f"SHARED-BESS-{identity[:16]}",
        version="v1",
        issue_date=date,
        status="Draft",
        banner=f"Internal engineering screening | No lender reliance ({active_holds})",
        title="Shared BESS dispatch and settlement",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(
            ("Scenario", scenario),
            ("Result receipt SHA-256", identity),
            ("Dispatch input SHA-256", receipt["input_sha256"]),
            ("Asset", receipt["asset_identity"]),
            ("Settlement basis", receipt["revenue_basis"]),
            ("Review", "Not independently approved"),
        ),
        revisions=(
            {
                "rev": "P01",
                "date": date,
                "status": "Internal engineering screening",
                "prepared": "Automated model",
            },
        ),
        table_source=f"Canonical shared-asset receipt SHA-256 {identity}",
    )
    html = (
        "<html><body><h1>Shared BESS dispatch and settlement</h1>"
        "<p>One physical battery; no allocation-created capacity or energy. Simulated hourly instructions and declared external prices, not authenticated contractual entitlements. "
        "Fixed SoH; endpoint reserve and interval power/POC budgets, not instantaneous activation proof. No auxiliary load in the underlying hourly model. No SPV tax/debt or consolidated NPV claims.</p>"
        f"<p>Hours: {receipt['hours']}; instruction/final-SOC feasibility: {'pass' if receipt['feasible'] else 'fail'}.</p>"
        "<h2>Physical conservation (MWh)</h2><table><thead><tr><th>Quantity</th><th>MWh</th></tr></thead><tbody>"
    )
    for key, value in receipt["energy"].items():
        html += (
            f"<tr><td>{_escape(key)}</td><td>{float(Fraction(value)):.10g}</td></tr>"
        )
    html += "</tbody></table><h2>External settlements (integer minor units)</h2><p>Signed sum of supplied dated events; no currency aggregation. A rounded half-even, B receives remainder.</p><table><thead><tr><th>Currency</th><th>External net</th><th>SPV A</th><th>SPV B</th></tr></thead><tbody>"
    for currency, totals in receipt["currency_totals"].items():
        html += f"<tr><td>{_escape(currency)}</td><td>{totals['external_net_minor']}</td><td>{totals['a_net_minor']}</td><td>{totals['b_net_minor']}</td></tr>"
    html += "</tbody></table>"
    if "canonical_lcos_benchmark" in receipt:
        b = receipt["canonical_lcos_benchmark"]["result"]
        html += "<h2>Canonical modelled lifetime LCOS benchmark</h2><p>Separate model assumptions; not derived from the interval settlement or allocated twice.</p>"
        value = b["lcos_usd_per_mwh"]
        html += (
            f"<p>USD/MWh: {value:.8g}</p>"
            if value is not None
            else "<p>Undefined: zero discounted discharge.</p>"
        )
    html += "</body></html>"
    stamped = dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance())
    rendered_html = to_dbpl_print_html(html, stamped)
    result = render_dbpl_pdf(rendered_html)
    _ensure_safe_output_dir(output_dir, label="shared_bess_dbpl")
    hp = output_dir / "shared-bess.html"
    pp = output_dir / "shared-bess.pdf"
    write_regular_file_text(hp, rendered_html, label="shared_bess_html")
    write_regular_file_bytes(pp, result.pdf, label="shared_bess_pdf")
    return hp, pp


def emit_integrated_portfolio_dbpl(
    receipt: dict[str, Any], *, scenario: str, output_dir: Path
) -> tuple[Path, Path]:
    """One internal successor annexure; basis and unresolved approval gates explicit."""
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE
    from app.reports.dbpl import dbpl_render_provenance, render_dbpl_pdf

    identity = receipt["receipt_sha256"]
    date = datetime.now(timezone.utc).date().isoformat()
    active_holds = ", ".join(HOLD_UNION)
    furniture = DbplFurniture(
        document_id=f"R11-{identity[:16]}",
        version="v1",
        issue_date=date,
        status="Draft",
        banner=f"Internal engineering screening | No lender reliance ({active_holds})",
        title="Integrated R03-R06 portfolio engineering",
        caveat=F5_NON_RELIANCE_NOTICE,
        control=(
            ("Scenario", scenario),
            ("Receipt SHA-256", identity),
            ("Population SHA-256", receipt["population_identity"]),
            ("Review", "Independent R3 not approved"),
        ),
        revisions=(
            {
                "rev": "P01",
                "date": date,
                "status": "Internal engineering draft",
                "prepared": "Automated model",
            },
        ),
        table_source=f"Canonical integrated receipt SHA-256 {identity}",
    )
    h = "<html><body><h1>Integrated R03-R06 portfolio engineering</h1>"
    h += f"<p>{_escape(receipt['limitations'])}</p>"
    h += "<p>Model and declared native debt bases are distinct. No calibrated probabilities, signed source admission, pooled cashflow, or independent R3 acceptance.</p>"
    h += "<h2>Operating settlement</h2><table><thead><tr><th>SPV</th><th>Year</th><th>Revenue LKR</th><th>Cost LKR</th></tr></thead><tbody>"
    for entity, rows in receipt["operating_adjustments"].items():
        for row in rows:
            h += f"<tr><td>{_escape(entity)}</td><td>{row['operating_year']}</td><td>{row['revenue_lkr']:,.2f}</td><td>{row['cost_lkr']:,.2f}</td></tr>"
    h += "</tbody></table>"
    if "capital" in receipt:
        c = receipt["capital"]
        h += "<h2>Allocated capital and canonical financing changes</h2><p>Full-project sources and uses, not attribution of a dedicated asset loan. Depreciation uses the declared compatible straight-line life. The model sizes debt before incremental storage operating income.</p>"
        h += "<table><thead><tr><th>SPV</th><th>Basis</th><th>Line</th><th>Change USD</th></tr></thead><tbody>"
        for entity, f in c["funding"].items():
            for basis in ("uses_delta_usd", "sources_delta_usd"):
                for k, v in f[basis].items():
                    h += f"<tr><td>{_escape(entity)}</td><td>{_escape(basis)}</td><td>{_escape(k)}</td><td>{v:,.2f}</td></tr>"
        h += "</tbody></table>"
        h += "<p>Import levies are included within gross CAPEX, not added again to sources and uses. Cent-rounded funding residuals are disclosed in the workbook.</p>"
        if "component_funding" in c:
            h += "<h3>Component WBS and capitalised indirect levies</h3><p>Explicit imported-cost fractions and plant/civil classifications; inherited SPV levy/relief policy. No authenticated eligibility. Component funding is a pro-rata attribution of signed full-project changes, not a dedicated loan.</p>"
            h += "<table><thead><tr><th>SPV / WBS</th><th>Class / life</th><th>Pre-levy USD</th><th>Levies USD</th><th>Gross USD</th><th>Tax base LKR</th></tr></thead><tbody>"
            from fractions import Fraction

            for entity, detail in c["allocation"]["entities"].items():
                for r in detail["components"]:
                    h += f"<tr><td>{_escape(entity)} / {_escape(r['wbs_key'])}</td><td>{_escape(r['tax_class'])} / {r['depreciation_years']}</td><td>{float(Fraction(r['pre_levy_usd'])):,.2f}</td><td>{r['levies_usd']['total_usd']:,.2f}</td><td>{r['gross_usd']:,.2f}</td><td>{r['depreciable_lkr']:,.2f}</td></tr>"
            h += "</tbody></table>"
        h += f"<p>Capital receipt: {_escape(c['allocation']['receipt_sha256'])}</p>"
    h += "<h2>Held-model paired covenant and debt selection</h2>"
    p = receipt["paired"]
    n = p["counts"]["n"]
    h += f"<p>Complete paired denominator: {n}. A breaches: {p['counts']['a']}; B breaches: {p['counts']['b']}; either: {p['counts']['union']}; both: {p['counts']['intersection']}.</p>"
    h += "<table><thead><tr><th>Candidate</th><th>Model debt USD</th><th>Breaches / N</th><th>Feasible</th></tr></thead><tbody>"
    for c in receipt["debt_search"]["candidates"]:
        h += f"<tr><td>{_escape(c['key'])}</td><td>{c['debt_usd_cents'] / 100:,.2f}</td><td>{c['breaches']}/{c['denominator']}</td><td>{c['feasible']}</td></tr>"
    h += "</tbody></table>"
    if "native_pair" in receipt:
        n = receipt["native_pair"]
        c = n["counts"]
        h += "<h2>Declared native contractual replay</h2><p>Native service and held interest valued at explicit event-date FX; not authenticated loan terms or the canonical model funding ledger.</p>"
        h += f"<p>Complete paired denominator: {c['n']}. A breaches: {c['a']}; B breaches: {c['b']}; either: {c['union']}; both: {c['intersection']}.</p>"
        h += f"<p>Native receipt: {_escape(n['receipt_sha256'])}</p>"
        h += "<p>Every tranche-period, dated payment, principal roll-forward and zero-service period reconciles to a separately declared source register. The supplied document/extract identities are not authentication or proof of agreement completeness.</p>"
        for entity, control in n["source_controls"].items():
            h += f"<p>SPV {_escape(entity)}: {control['control_count']} controls, {control['event_count']} payment events; source control receipt {_escape(control['receipt_sha256'])}.</p>"

    h += (
        "<h2>Qualification and release gates</h2><p>Empirical screening only. "
        "Independent R3, exact-head CI, source and rights admission, DOC-02 and owner "
        f"release approvals remain required. Active HOLDs ({active_holds}) remain "
        "unchanged. The complete observations, event FX and funding/depreciation "
        "ledgers are retained in the integrated receipt and workbook.</p></body></html>"
    )
    stamped = dataclasses.replace(furniture, provenance_lines=dbpl_render_provenance())
    rendered = to_dbpl_print_html(h, stamped)
    result = render_dbpl_pdf(rendered)
    _ensure_safe_output_dir(output_dir, label="integrated_portfolio_dbpl")
    hp = output_dir / "integrated-portfolio.html"
    pp = output_dir / "integrated-portfolio.pdf"
    write_regular_file_text(hp, rendered, label="integrated_portfolio_html")
    write_regular_file_bytes(pp, result.pdf, label="integrated_portfolio_pdf")
    return hp, pp
