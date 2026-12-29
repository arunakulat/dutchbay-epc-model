"""Focused regression tests for DBPL PDF and report cosmetic polish (#3045)."""

from __future__ import annotations

import re

import pymupdf
import pytest

from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.run_identity import HOLD_UNION
from app.api.responses import CaseResult
from app.models.inputs import WindFarmInputs
from app.reports.dbpl.print_core import dbpl_stylesheet, render_dbpl_pdf
from app.reports.lender_report_emit import dbpl_furniture_for, to_dbpl_print_html
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    ReportContext,
    WhatIfCaseBlock,
    WhatIfKpiRow,
    WhatIfLenderRiskBlock,
    WhatIfVariantBlock,
    build_report_context,
    fmt_delta_x,
    fmt_pp,
)

GENERATED_AT = "2026-12-29T08:50:00+00:00"

_KPIS: dict[str, float | None] = {
    "project_irr": 0.0422,
    "equity_irr": -0.0246,
    "project_npv": -57994285.93,
    "min_dscr": 1.30,
    "discount_rate_used": 0.0854,
    "balloon_pct": 0.3467,
}


def _context(*, what_if: WhatIfLenderRiskBlock | None = None) -> ReportContext:
    inputs = WindFarmInputs(
        scenario_variant="lendercase",
        site_name="Dutch Bay",
        location="Kalpitiya",
        capacity_mw=150.0,
        capacity_factor=0.339,
        project_life_years=20,
        ppa_price_lkr_per_kwh=26.0,
        ppa_term_years=20,
        capex_total_usd=195_000_000,
        opex_annual_usd=6_000_000,
        fx_start_lkr_per_usd=333.79,
    )
    case = CaseResult(
        status="success",
        scenario_variant="lendercase",
        kpis=_KPIS,
        run_manifest=None,
    )
    ctx = build_report_context(case, generated_at=GENERATED_AT, inputs=inputs)
    if what_if is not None:
        return ctx.model_copy(update={"what_if_lender_risk": what_if})
    return ctx


def test_page1_important_notice_does_not_duplicate_hold_callout() -> None:
    """Important Notice keeps headline caveat without a duplicate band directly beneath it."""
    ctx = _context()
    screen_html = render_report_html(ctx)
    furniture = dbpl_furniture_for(ctx)
    printed = to_dbpl_print_html(screen_html, furniture)

    assert '<h2 class="dbpl-section">Important Notice</h2>' in printed
    assert (
        re.search(
            r'<h2\b[^>]*>\s*Important Notice\s*</h2>\s*<div class="dbpl-caveat">',
            printed,
            re.IGNORECASE,
        )
        is None
    )
    assert (
        re.search(
            r'<h2\b[^>]*>\s*Executive Summary\s*</h2>\s*<div class="dbpl-caveat">',
            printed,
        )
        is not None
    )
    assert (
        re.search(
            r'<h2\b[^>]*>\s*Covenant Assessment\s*</h2>\s*<div class="dbpl-caveat">',
            printed,
        )
        is not None
    )
    for token in HOLD_UNION:
        assert token in printed
    assert EXECUTIVE_WORKBOOK_F5_CAVEAT in printed
    assert "F-5" not in printed


def test_important_notice_dedup_handles_whitespace_and_case() -> None:
    """Variant casing/whitespace in Important Notice is deduplicated; other H2s keep bands."""
    ctx = _context()
    furniture = dbpl_furniture_for(ctx)
    fragment = (
        "<html><body><h1>Title</h1>"
        "<section><h2>  important \n notice </h2><p>Notice body.</p></section>"
        "<section><h2>Executive Summary</h2><p>Summary body.</p></section>"
        "<section><h2>Capital Risk</h2><p>Risk body.</p></section>"
        "</body></html>"
    )
    printed = to_dbpl_print_html(fragment, furniture)

    assert (
        re.search(
            r'<h2\b[^>]*>\s*important\s+notice\s*</h2>\s*<div class="dbpl-caveat">',
            printed,
            re.IGNORECASE,
        )
        is None
    )
    bands = re.findall(r'</h2>\s*<div class="dbpl-caveat">', printed)
    assert len(bands) == 2


def test_footer_hairline_spans_continuously_on_portrait_and_landscape() -> None:
    """Running footer hairline has zero center gap and bundles only house fonts."""
    sheet = dbpl_stylesheet()
    assert "@bottom-center" in sheet
    assert "width: 100%;" in sheet

    html = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Footer Hairline Test</title></head>
<body>
  <div class="dbpl-banner">Confidential | Model output: no lender reliance (#1110, v15.6.1)</div>
  <div class="dbpl-docline">DBAY-TEST-3045 | v16.0.0 | 2026-12-29 | Draft</div>
  <h1 class="dbpl-title">Portrait Title</h1>
  <p>Portrait body copy with <code>inline_identifier</code>.</p>
  <div class="dbpl-landscape">
    <h2 class="dbpl-section">Landscape Section</h2>
    <p>Landscape body copy.</p>
  </div>
</body>
</html>"""
    result = render_dbpl_pdf(html)
    assert result.house_fonts_embedded is not False

    with pymupdf.open(stream=result.pdf, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        assert len(doc) == 2
        for page in doc:
            footer_boxes = [
                d["rect"]
                for d in page.get_drawings()
                if d["rect"].y0 > page.rect.height * 0.85 and d["rect"].width > 10.0
            ]
            assert footer_boxes, "Expected footer border drawings"
            min_x = min(r.x0 for r in footer_boxes)
            max_x = max(r.x1 for r in footer_boxes)
            center_x = page.rect.width / 2.0
            assert any(
                r.x0 <= min_x + 0.5 and r.x1 >= max_x - 0.5 and r.x0 < center_x < r.x1
                for r in footer_boxes
            ), f"Footer hairline has a center gap on {page.rect}: {footer_boxes}"

            font_names = [
                str(font[3]) for font in page.get_fonts(full=True) if len(font) > 3
            ]
            assert any(
                "Source-Serif" in name
                or "SourceSerif" in name
                or "Source-Sans" in name
                or "SourceSans" in name
                for name in font_names
            ), f"Expected bundled DBPL Source fonts, got {font_names}"
            fonts = " ".join(font_names)
            assert "Andale" not in fonts
            assert "Courier" not in fonts


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "\u2014"),
        (float("nan"), "\u2014"),
        (float("inf"), "\u2014"),
        (float("-inf"), "\u2014"),
        (-1e-16, "+0.00x"),
        (-0.004, "+0.00x"),
        (-0.0, "+0.00x"),
        (0.0, "+0.00x"),
        (0.004, "+0.00x"),
        (0.15, "+0.15x"),
        (-0.23, "-0.23x"),
    ],
)
def test_fmt_delta_x_normalizes_signed_zero(value: float | None, expected: str) -> None:
    """fmt_delta_x maps None/non-finite to em-dash and negative-zero to +0.00x."""
    assert fmt_delta_x(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "\u2014"),
        (float("nan"), "\u2014"),
        (float("inf"), "\u2014"),
        (-1e-16, "+0.00 pp"),
        (-0.00004, "+0.00 pp"),
        (-0.0, "+0.00 pp"),
        (0.0, "+0.00 pp"),
        (0.012, "+1.20 pp"),
        (-0.012, "-1.20 pp"),
    ],
)
def test_fmt_pp_normalizes_signed_zero(value: float | None, expected: str) -> None:
    """fmt_pp maps None/non-finite to em-dash and negative-zero to +0.00 pp."""
    assert fmt_pp(value) == expected


def test_what_if_lender_risk_renders_normalized_zero_deltas() -> None:
    """Rendered What-If template uses fmt_delta_x and never emits -0.00x or -0.00 pp."""
    what_if = WhatIfLenderRiskBlock(
        what_if_cases=[
            WhatIfCaseBlock(
                case_id="zero_delta_check",
                kind="tariff",
                label="Zero Delta Check",
                base_scenario="lendercase",
                source="unit test",
                variants=[
                    WhatIfVariantBlock(
                        label="Near-zero negative delta",
                        kpis=[
                            WhatIfKpiRow(
                                kpi="min_dscr",
                                label="Minimum DSCR",
                                unit="ratio",
                                base=1.30,
                                case=1.30,
                                delta=-1e-16,
                            ),
                            WhatIfKpiRow(
                                kpi="avg_dscr",
                                label="Average DSCR",
                                unit="ratio",
                                base=1.45,
                                case=1.446,
                                delta=-0.004,
                            ),
                            WhatIfKpiRow(
                                kpi="llcr",
                                label="LLCR",
                                unit="ratio",
                                base=1.50,
                                case=None,
                                delta=None,
                            ),
                            WhatIfKpiRow(
                                kpi="project_irr",
                                label="Project IRR",
                                unit="pct",
                                base=0.08,
                                case=0.08,
                                delta=-1e-16,
                            ),
                        ],
                    )
                ],
            )
        ]
    )
    html = render_report_html(_context(what_if=what_if))
    assert "+0.00x" in html
    assert "+0.00 pp" in html
    assert "-0.00x" not in html
    assert "-0.00 pp" not in html
    assert ">\u2014<" in html
