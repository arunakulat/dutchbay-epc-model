"""Regression tests for Dolphin P2 (#3033): report PDF/HTML formatting, FX split candor, bankability name, and GIS visual plate layout."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
import pytest
from PIL import Image
from pydantic import ValidationError

from analytics.contracts_v14 import MonteCarloResult
from analytics.fx.fx_history import FXHistorySeries
from analytics.gis.visual_emitter import (
    GisPadPoint,
    GisVisualEmitSpec,
    _fit_footer_text,
    _LabelSpec,
    _place_non_overlapping_annotations,
    _rect_intersection_area,
    emit_gis_visual_plates,
)
from analytics.run_manifest import config_sha256
from app.api.responses import CaseResult
from app.reports.bankability_pack_emit import emit_bankability_pack
from app.reports.dbpl.print_core import dbpl_stylesheet, render_dbpl_pdf
from app.reports.fx_report_emit import (
    CurrencyExposureRow,
    FXReportPayload,
    build_fx_report,
    verify_fx_report,
)
from app.reports.lender_report_emit import (
    DbplFurniture,
    emit_lender_report_from_pipeline,
    to_dbpl_print_html,
)
from app.reports.renderer import render_report_html
from app.reports.report_config import load_report_config
from app.reports.report_model import (
    TechComparisonBlock,
    TechComparisonRow,
    build_report_context,
    fmt_usd,
    format_kpi_value,
)
from app.reports.report_orchestration import compute_report_sensitivity
from app.reports.what_if_lender_risk_section import (
    WhatIfLenderRiskSettings,
    build_what_if_lender_risk_section,
)


def _synthetic_history() -> FXHistorySeries:
    return FXHistorySeries(
        provider="BIS",
        frequency="daily",
        unit="LKR per 1 USD",
        dates=(
            "2023-01-02",
            "2023-01-09",
            "2023-01-16",
            "2023-01-23",
            "2023-01-30",
            "2023-02-06",
        ),
        rates=(330.0, 332.0, 331.0, 335.0, 338.0, 340.0),
        fetched_as_of="2026-06-27",
        source_endpoint="offline://synthetic",
    )


def _fx_manifest(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "config_sha256": config_sha256(cfg),
        "engine_version": "16.0.0",
        "git_sha": "a" * 40,
        "generated_at": "2026-12-28T00:00:00Z",
        "manifest_schema_version": "1.0",
        "validation_mode": "strict",
        "seed": None,
    }


def _sample_case_result() -> CaseResult:
    return CaseResult.model_validate(
        {
            "scenario_variant": "synthetic_audit",
            "status": "completed",
            "kpis": {
                "project_irr": 0.08,
                "equity_irr": 0.09,
                "min_dscr": 1.30,
                "avg_dscr": 1.45,
                "llcr": 1.60,
                "plcr": 1.75,
                "project_npv": 1_000_000.0,
                "equity_npv": 500_000.0,
                "total_cfads_usd": 50_000_000.0,
                "max_debt_usd": 40_000_000.0,
            },
            "debt_result": {
                "max_debt_usd": 40_000_000.0,
                "min_dscr": 1.30,
                "avg_dscr": 1.45,
                "llcr": 1.60,
                "plcr": 1.75,
                "total_idc_usd": 2_000_000.0,
            },
        }
    )


def test_f10_fmt_usd_and_literal_none_and_tech_comparison_copy() -> None:
    """fmt_usd never emits $-0 or -$0; report HTML avoids literal None and stale copy."""
    assert fmt_usd(-0.0) == "$0"
    assert fmt_usd(-0.49) == "$0"
    assert fmt_usd(0.49) == "$0"
    assert fmt_usd(-0.51) == "-$1"
    assert format_kpi_value(-0.0, "usd") == "$0"
    assert format_kpi_value(-0.4, "usd") == "$0"
    assert format_kpi_value(-1_250.0, "usd") == "-$1,250"

    case = _sample_case_result()
    tc = TechComparisonBlock(
        rows=[
            TechComparisonRow(
                label="Amortizing Wind",
                project_irr=0.08,
                equity_irr=0.09,
                min_dscr=1.30,
                project_npv=1_000_000.0,
                total_cfads_usd=50_000_000.0,
                gearing=0.60,
                balloon_treatment="amortize",
                balloon_at_maturity_usd=0.0,
            ),
            TechComparisonRow(
                label="Unpublished Case",
                project_irr=0.07,
                equity_irr=None,
                min_dscr=1.25,
                project_npv=-100_000.0,
                total_cfads_usd=45_000_000.0,
                gearing=None,
                balloon_treatment=None,
                balloon_at_maturity_usd=None,
            ),
        ]
    )
    ctx = build_report_context(
        case,
        config=load_report_config(),
        generated_at="2026-12-28T00:00:00+00:00",
        scenario_config={"project": {"capacity_mw": 10.0, "life_years": 20}},
        debt_result={
            "max_debt_usd": 40_000_000.0,
            "min_dscr": 1.30,
            "avg_dscr": 1.45,
            "llcr": 1.60,
            "plcr": 1.75,
            "funding": {
                "fund_at_close": False,
                "initial_dsra_usd": None,
                "sources_and_uses": {
                    "uses": {"capex_usd": 60_000_000.0, "idc_usd": 2_000_000.0},
                    "sources": {
                        "senior_debt_usd": 40_000_000.0,
                        "equity_usd": 22_000_000.0,
                    },
                    "uses_total_usd": 62_000_000.0,
                    "sources_total_usd": 62_000_000.0,
                    "balanced": True,
                },
            },
        },
        annual_rows=[
            {
                "year": 1,
                "gross_kwh": 1_000_000.0,
                "net_kwh": 1_000_000.0,
                "revenue_usd": 1_000_000.0,
                "opex_usd": 100_000.0,
                "cfads_usd": 900_000.0,
                "debt_service_total": 600_000.0,
                "cf_after_debt": 300_000.0,
                "fx_rate": 333.79,
            }
        ],
        tech_comparison=tc,
    ).model_copy(
        update={
            "manifest": {"run_id": "test-run", "seed": None},
        }
    )
    html = render_report_html(ctx)
    assert ">None<" not in html
    assert "$-0" not in html
    assert "-$0" not in html
    assert "do not yet exist" not in html
    assert "<td>seed</td><td>&mdash;</td>" in html
    assert '<tr><td>DSRA funded at close</td><td class="num">&mdash;</td></tr>' in html


def test_f06_bankability_pack_resolves_project_name_and_kpis_name(
    tmp_path: Path,
) -> None:
    """bankability_pack_emit resolves scenario_name from project.name and kpis.scenario_name."""
    cfg_project = {"project": {"name": "Synthetic South Basin Wind"}}
    r1 = emit_bankability_pack(
        scenario_config=cfg_project,
        output_path=tmp_path / "bp_project.json",
        config_sha256_hex=config_sha256(cfg_project),
        engine_ver="16.0.0",
    )
    assert r1.scenario_name == "Synthetic South Basin Wind"

    cfg_empty: dict[str, Any] = {}
    r2 = emit_bankability_pack(
        scenario_config=cfg_empty,
        output_path=tmp_path / "bp_kpis.json",
        pipeline_result={"kpis": {"scenario_name": "KPI Fallback Scenario"}},
        config_sha256_hex=config_sha256(cfg_empty),
        engine_ver="16.0.0",
    )
    assert r2.scenario_name == "KPI Fallback Scenario"

    cfg_explicit = {
        "scenario_name": "Explicit Name",
        "project": {"name": "Ignored Project"},
    }
    r3 = emit_bankability_pack(
        scenario_config=cfg_explicit,
        output_path=tmp_path / "bp_explicit.json",
        config_sha256_hex=config_sha256(cfg_explicit),
        engine_ver="16.0.0",
    )
    assert r3.scenario_name == "Explicit Name"


def test_f07_fx_report_emits_null_and_status_when_splits_undeclared() -> None:
    """Undeclared capex/opex currency splits emit None (JSON null) and explicit status."""
    hist = _synthetic_history()
    cfg_none = {"project": {"capacity_mw": 20.0, "capacity_factor": 0.35}}
    rep_none, rec_none = build_fx_report(
        {"run_manifest": _fx_manifest(cfg_none)},
        cfg_none,
        history_series=hist,
    )
    verify_fx_report(rep_none, rec_none)
    assert rep_none.currency_split_status == "undeclared"
    assert all(r.capex_share_pct is None for r in rep_none.currency_exposures)
    assert all(r.opex_share_pct is None for r in rep_none.currency_exposures)
    dumped = json.loads(rep_none.model_dump_json())
    assert dumped["currency_split_status"] == "undeclared"
    assert all(row["capex_share_pct"] is None for row in dumped["currency_exposures"])
    assert all(row["opex_share_pct"] is None for row in dumped["currency_exposures"])

    # Mixed null/float across rows must fail validation.
    with pytest.raises(ValidationError, match="uniformly null or numeric"):
        FXReportPayload(
            **{
                **dumped,
                "currency_exposures": [
                    {**dumped["currency_exposures"][0], "capex_share_pct": 100.0},
                    *dumped["currency_exposures"][1:],
                ],
            }
        )

    # One declared + one undeclared -> partial.
    cfg_part = {"capex": {"currency_split": {"usd_share": 0.8}}}
    rep_part, rec_part = build_fx_report(
        {"run_manifest": _fx_manifest(cfg_part)},
        cfg_part,
        history_series=hist,
    )
    verify_fx_report(rep_part, rec_part)
    assert rep_part.currency_split_status == "partial"
    assert all(r.capex_share_pct is not None for r in rep_part.currency_exposures)
    assert all(r.opex_share_pct is None for r in rep_part.currency_exposures)

    # Direct CurrencyExposureRow accepts explicit None shares.
    row = CurrencyExposureRow(
        currency_code="USD",
        capex_share_pct=None,
        opex_share_pct=None,
        revenue_share_pct=0.0,
        debt_share_pct=0.0,
        debt_principal_usd_equiv=0.0,
        year1_revenue_usd_equiv=0.0,
        net_mismatch_usd=0.0,
    )
    assert row.capex_share_pct is None


def _assert_source_code_pro_pdf_fonts(pdf_bytes: bytes) -> list[str]:
    """Extract embedded PDF /BaseFont names independently of poppler ``pdffonts``."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf_doc:
        basefonts = sorted(
            {
                str(font[3])
                for page in pdf_doc
                for font in page.get_fonts(full=True)
                if len(font) > 3 and font[3]
            }
        )
    joined_fonts = " ".join(basefonts)
    assert any(
        token in joined_fonts for token in ("Source-Code-Pro", "SourceCodePro")
    ), f"Expected bundled Source Code Pro in embedded PDF fonts, got {basefonts}"
    assert "Andale" not in joined_fonts
    assert "Courier" not in joined_fonts
    return basefonts


def test_f04_f09_dbpl_css_fonts_and_casper_landscape_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DBPL stylesheet binds mono elements to Source Code Pro and renders CASPER landscape cleanly."""
    sheet = dbpl_stylesheet()
    assert "code, pre, kbd, samp" in sheet
    assert "font-family: var(--dbpl-font-mono);" in sheet
    assert "casper-lender-risk-table" in sheet

    # Direct render_dbpl_pdf with <code> (ASCII and Unicode U+2010 hyphens) must not embed Andale/Courier.
    html = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'></head><body>"
        "<div class='dbpl-banner'>INTERNAL</div><div class='dbpl-docline'>DOC</div>"
        "<p>Code check: <code>allow_toy_fallback=false</code> and <code>test\u2010hyphen</code>.</p>"
        "</body></html>"
    )
    pdf_res = render_dbpl_pdf(html)
    assert "Source Code Pro" in pdf_res.font_tiers.get("mono", "")
    _assert_source_code_pro_pdf_fonts(pdf_res.pdf)
    if pdf_res.embedded_families:
        joined = " ".join(pdf_res.embedded_families)
        assert "Source-Code-Pro" in joined
        assert "Andale" not in joined
        assert "Courier" not in joined

    # Also verify environments without poppler `pdffonts` (such as Linux CI runners) still embed Source Code Pro.
    with monkeypatch.context() as mp:
        mp.setattr("app.reports.dbpl.print_core.shutil.which", lambda _cmd: None)
        ci_pdf_res = render_dbpl_pdf(html)
    assert ci_pdf_res.embedded_families == ()
    assert "Source Code Pro" in ci_pdf_res.font_tiers.get("mono", "")
    _assert_source_code_pro_pdf_fonts(ci_pdf_res.pdf)

    # End-to-end CASPER section wraps the 7-column table in .dbpl-landscape and renders cleanly to PDF.
    scen_path = (
        Path(__file__).resolve().parents[2]
        / "scenarios"
        / "dutchbay_lendercase_2025Q4.yaml"
    )
    rng = np.random.default_rng(7)
    n = 1000
    mc = MonteCarloResult(
        scenario_name="Audit Check",
        iterations=n,
        failed_iterations=0,
        trials={
            "dscr_min": rng.uniform(0.95, 1.45, size=n).tolist(),
            "project_irr": rng.normal(0.08, 0.015, size=n).tolist(),
            "equity_irr": rng.normal(0.09, 0.02, size=n).tolist(),
            "project_npv": rng.normal(1_000_000.0, 500_000.0, size=n).tolist(),
            "equity_npv": rng.normal(500_000.0, 400_000.0, size=n).tolist(),
            "llcr": rng.uniform(1.3, 1.8, size=n).tolist(),
            "plcr": rng.uniform(1.4, 2.0, size=n).tolist(),
        },
        metadata={
            "sampler": "lhs",
            "correlation_enabled": False,
            "seed": 7,
            "toy_fallback_count": 0,
        },
    )
    case_res = {
        "kpis": _sample_case_result().kpis,
        "debt_result": {
            "max_debt_usd": 40_000_000.0,
            "min_dscr": 1.30,
            "avg_dscr": 1.45,
            "llcr": 1.60,
            "plcr": 1.75,
            "total_idc_usd": 2_000_000.0,
        },
        "annual_rows": [],
        "equity_distribution": {},
    }
    out = emit_lender_report_from_pipeline(
        case_res,
        scen_path,
        tmp_path / "out" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=True,
        sensitivity_computer=lambda s, *, profile: compute_report_sensitivity(
            s,
            profile=profile,
            tornado_computer=lambda _s: None,
            morris_computer=lambda _s, *, n_trajectories: None,
            pawn_computer=lambda _s, *, n, s: None,
        ),
        what_if_lender_risk=WhatIfLenderRiskSettings(enabled=True, what_if_dir=None),
        what_if_lender_risk_builder=lambda p, sc, st, **kw: build_what_if_lender_risk_section(
            p, sc, st, mc_result=mc
        ),
    )
    assert (
        out.html_path.is_file() and out.pdf_path is not None and out.pdf_path.is_file()
    )
    html_text = out.html_path.read_text(encoding="utf-8")
    assert 'class="dbpl-landscape casper-lender-risk-landscape"' in html_text
    assert 'class="casper-lender-risk-table"' in html_text

    # Verify to_dbpl_print_html preserves .dbpl-landscape and merges .dbpl on table.
    print_html = to_dbpl_print_html(
        html_text,
        DbplFurniture(
            document_id="DBAY-TEST-01",
            table_source="unit test",
            version="v16.0.0",
            issue_date="2026-12-28",
            status="Draft",
            banner="TEST BANNER",
            title="Test Report",
            caveat="Test caveat",
            control=(),
            revisions=(),
        ),
    )
    assert 'class="dbpl-landscape casper-lender-risk-landscape"' in print_html
    assert 'class="dbpl casper-lender-risk-table"' in print_html


def test_f05_gis_visual_plates_footer_margin_and_non_overlapping_labels(
    tmp_path: Path,
) -> None:
    """GIS plates never clip the right-edge footer and avoid colliding pad labels."""
    # Dense two-column synthetic pad array mirroring closely spaced multi-row wind pads.
    pads = tuple(
        GisPadPoint(
            pad_id=f"P{i + 1}",
            entity="Entity A" if i < 2 else "Entity B",
            lat_deg=8.10 + (13 - i) * 0.0028,
            lon_deg=79.80 + (0.006 if i % 2 == 0 else 0.0),
            wake_loss_pct=10.0 + (i * 1.4),
            net_aep_gwh=35.0 - (i * 0.5),
        )
        for i in range(14)
    )
    spec = GisVisualEmitSpec(
        scenario_name="Long Synthetic Multi-Column Offshore Wind Screening Scenario Name",
        pads=pads,
        config_sha256="b" * 64,
    )
    out_dir = tmp_path / "gis_plates"
    receipt = emit_gis_visual_plates(spec, out_dir)
    assert Path(receipt.catalogue_path).is_file()
    pngs = sorted(out_dir.glob("*.png"))
    assert len(pngs) == 4
    for png in pngs:
        with Image.open(png) as im:
            arr = np.asarray(im.convert("RGB"))
            bg = arr[0, 0]
            right_edge_non_bg = int(np.any(arr[:, -2:] != bg, axis=-1).sum())
            assert right_edge_non_bg == 0, f"{png.name} clipped right margin"

    # Direct verification of annotation bounding-box separation on dense wake labels.
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=(2007 / 300.0, 1122 / 300.0), dpi=300)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes((0.10, 0.18, 0.86, 0.62))
    ax.set_xlim(79.75, 79.86)
    ax.set_ylim(8.09, 8.15)
    items = [
        _LabelSpec(
            x=p.lon_deg,
            y=p.lat_deg,
            text=f"{p.pad_id} | {p.wake_loss_pct:.1f}% wake | {p.net_aep_gwh:.2f} GWh",
            color="#102030",
            marker_radius_pt=math.sqrt(120.0 / math.pi),
        )
        for p in pads
    ]
    _place_non_overlapping_annotations(
        ax,
        canvas,
        items,
        dpi=300,
        fontsize=7.2,
        font_list=["DejaVu Sans"],
        leader_color="#556677",
    )
    canvas.draw()
    renderer = canvas.get_renderer()
    boxes = []
    for txt in ax.texts:
        bb = txt.get_window_extent(renderer=renderer)
        boxes.append((float(bb.x0), float(bb.y0), float(bb.x1), float(bb.y1)))
    assert len(boxes) == len(pads)
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            assert _rect_intersection_area(boxes[i], boxes[j]) == 0.0

    # Verify _fit_footer_text covers short non-wrapping text and ultra-long downscaling.
    short_artist = fig.text(0.10, 0.04, "Short footer", fontsize=6.5, va="bottom")
    _fit_footer_text(
        canvas,
        short_artist,
        source_line="Short footer",
        max_x_px=1920.0,
        base_fontsize=6.5,
    )
    assert short_artist.get_text() == "Short footer"

    ultra_long = (
        "Source: scenario="
        + ("LongSegment " * 18).strip()
        + " | Active HOLD (#1110, v15.6.1)"
    )
    long_artist = fig.text(0.10, 0.04, ultra_long, fontsize=8.5, va="bottom")
    _fit_footer_text(
        canvas,
        long_artist,
        source_line=ultra_long,
        max_x_px=1920.0,
        base_fontsize=8.5,
    )
    assert long_artist.get_fontsize() < 8.5
    canvas.draw()
    long_bb = long_artist.get_window_extent(renderer=canvas.get_renderer())
    assert float(long_bb.x1) <= 1920.0
