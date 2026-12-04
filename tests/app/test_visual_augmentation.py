"""Synthetic VIS-01 WHALE contracts, evidence gates and actual print seam tests."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from analytics.emit_selection import validate_emitter_config_placement
from api.pipeline_api import (
    AepBlock,
    CostBlock,
    DebtBlock,
    DebtScheduleRow,
    FinanceReportBlocks,
    FundingBlock,
    KpiBlock,
)
from app.reports.report_model import ReportContext
from app.reports.visual_augmentation import (
    VisualAugmentationError,
    VisualManifest,
    VisualSettings,
    anchor,
    augment_documents,
    canonical_json,
    sha,
)

CONFIG = "a" * 64
RUN = {
    "config_sha256": CONFIG,
    "generated_at": "2026-01-01T00:00:00+00:00",
    "engine_version": "synthetic-fixture",
    "git_sha": "b" * 40,
}
ROLES = ("executive", "engineering", "energy_capital", "returns_risk", "esg")


def _context(*, missing: bool = False) -> ReportContext:
    return ReportContext.model_construct(
        manifest=dict(RUN),
        scenario_variant="synthetic",
        site_name="Synthetic fixture",
        report_grade="screening",
        status="success",
        finance=FinanceReportBlocks(
            aep=AepBlock(
                net_p50_gwh=100.0,
                net_p75_gwh=90.0,
                net_p90_gwh=None if missing else 80.0,
            ),
            kpis=KpiBlock(project_irr=0.11, equity_irr=0.16),
            debt=DebtBlock.model_construct(
                schedule=[
                    DebtScheduleRow(year=1, dscr=1.25),
                    DebtScheduleRow(year=2, dscr=1.5),
                    DebtScheduleRow(year=3, dscr=1.4),
                ]
            ),
            cost=CostBlock.model_construct(),
            funding=FundingBlock.model_construct(),
        ),
    )


def _write(root: Path, name: str, data: bytes) -> dict[str, str]:
    (root / name).write_bytes(data)
    return {"path": name, "sha256": sha(data)}


def _source(root: Path, **changes: Any) -> dict[str, Any]:
    stream = io.BytesIO()
    Image.new("RGB", (32, 32), (28, 80, 110)).save(stream, format="PNG")
    asset = _write(root, "asset.png", stream.getvalue())
    original = _write(root, "original.txt", b"synthetic source; no real evidence")
    return {
        "visual_id": "fixture-map",
        "kind": "evidence_map",
        "title": "Synthetic map fixture",
        "alt_text": "Synthetic blue rectangle, not a real map",
        "source_id": "fixture",
        "source_version": "test",
        "locator": "page 1",
        "original": original,
        "asset": asset,
        "reviewed_asset_sha256": asset["sha256"],
        "admission": "admitted",
        "visual_review": "verified",
        "rights": "permitted",
        "confidentiality": "public",
        "sensitivity": "clear",
        "applicability": "historical_reference",
        "tags": ["map"],
        **changes,
    }


def _request(role: str, **extras: Any) -> dict[str, Any]:
    return {
        "document_id": role,
        "section_id": f"section-{role}",
        "volume": role,
        "slot": role,
        **extras,
    }


def _settings(
    root: Path,
    requests: list[dict[str, Any]],
    *,
    assets: list[dict[str, Any]] | None = None,
    audience: str = "private",
) -> VisualSettings:
    catalogues = []
    if assets is not None:
        catalogues = [
            _write(
                root,
                "catalogue.json",
                canonical_json({"schema_version": "1.0", "assets": assets}),
            )
        ]
    policy = {
        "schema_version": "1.0",
        "policy_id": "synthetic-policy",
        "config_sha256": CONFIG,
        "scenario_variant": "synthetic",
        "scope": "synthetic fixture, no project reliance",
        "audience": audience,
        "catalogues": catalogues,
        "requests": requests,
    }
    ref = _write(root, "policy.json", canonical_json(policy))
    return VisualSettings(
        enabled=True,
        root=str(root),
        policy_path=ref["path"],
        policy_sha256=ref["sha256"],
    )


def _documents(*roles: str) -> dict[str, str]:
    return {
        role: f"<!doctype html><html><body><h1>Synthetic {role}</h1>{anchor(role)}</body></html>"
        for role in roles
    }


def test_integrated_five_volume_bundle_preserves_values_and_provenance(
    tmp_path: Path,
) -> None:
    settings = _settings(
        tmp_path,
        [
            _request("executive", tags=["map"], required=True),
            _request(
                "engineering",
                diagrams=["hub_height", "wake", "shadow_flicker"],
                required=True,
            ),
            _request("energy_capital", charts=["net_aep"], required=True),
            _request(
                "returns_risk",
                charts=["annual_dscr", "project_equity_irr"],
                required=True,
            ),
            _request("esg", diagrams=["esms", "bess_safety"], required=True),
        ],
        assets=[_source(tmp_path)],
    )
    context = _context()
    before = context.finance.model_dump(mode="json")  # type: ignore[union-attr]
    documents = _documents(*ROLES)
    bundle = augment_documents(documents, context, settings, tmp_path, run_manifest=RUN)
    assert len(bundle.manifest.figures) == 9
    assert {f.volume for f in bundle.manifest.figures} == set(ROLES)
    assert context.finance.model_dump(mode="json") == before  # type: ignore[union-attr]
    assert bundle.manifest.run_manifest_sha256 == sha(canonical_json(RUN))
    assert bundle.manifest.assembly_id != bundle.manifest.run_manifest_sha256
    assert (
        VisualManifest.model_validate_json(bundle.manifest_path.read_bytes())
        == bundle.manifest
    )
    charts = {
        f.candidate_id: f
        for f in bundle.manifest.figures
        if f.kind == "model_derived_chart"
    }
    assert charts["chart-net_aep"].chart_values == (
        ("P50", 100.0),
        ("P75", 90.0),
        ("P90", 80.0),
    )
    assert charts["chart-annual_dscr"].chart_values == (
        ("1", 1.25),
        ("2", 1.5),
        ("3", 1.4),
    )
    assert charts["chart-project_equity_irr"].chart_values == (
        ("Project IRR", 0.11),
        ("Equity IRR", 0.16),
    )
    assert charts["chart-net_aep"].chart_unit == "GWh"
    assert "not fold-corrected" in (charts["chart-annual_dscr"].chart_basis or "")
    assert "HISTORICAL REFERENCE ONLY" in bundle.documents["executive"]
    assert "ILLUSTRATIVE ONLY" in bundle.documents["engineering"]
    for figure in bundle.manifest.figures:
        data = (bundle.manifest_path.parent / figure.asset_name).read_bytes()
        assert sha(data) == figure.asset_sha256
        assert (
            base64.b64encode(data).decode("ascii")
            in bundle.documents[figure.document_id]
        )
        assert figure.alt_text and figure.caption
    assert all("<!--VIS-01:" not in doc for doc in bundle.documents.values())
    repeat = augment_documents(documents, context, settings, tmp_path, run_manifest=RUN)
    assert repeat.manifest == bundle.manifest
    assert repeat.manifest_path == bundle.manifest_path


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"admission": "candidate"}, "not admitted"),
        ({"visual_review": "unreviewed"}, "not admitted"),
        ({"rights": "unknown"}, "rights"),
        ({"sensitivity": "personal_data"}, "sensitivity"),
        ({"confidentiality": "restricted"}, "confidentiality"),
        ({"reviewed_asset_sha256": "c" * 64}, "review does not bind"),
        ({"applicability": "current", "config_sha256": "c" * 64}, "current effective"),
    ],
)
def test_admission_negative_controls(
    tmp_path: Path, change: dict[str, Any], reason: str
) -> None:
    settings = _settings(
        tmp_path,
        [_request("executive", tags=["map"])],
        assets=[_source(tmp_path, **change)],
    )
    bundle = augment_documents(
        _documents("executive"), _context(), settings, tmp_path, run_manifest=RUN
    )
    assert not bundle.manifest.figures
    assert any(
        d.status == "blocked" and reason in d.reason for d in bundle.manifest.decisions
    )
    assert "data:image" not in bundle.documents["executive"]


def test_public_output_rejects_private_asset(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        [_request("executive", tags=["map"])],
        assets=[_source(tmp_path, confidentiality="private")],
        audience="public",
    )
    bundle = augment_documents(
        _documents("executive"), _context(), settings, tmp_path, run_manifest=RUN
    )
    assert not bundle.manifest.figures
    assert any(d.status == "blocked" for d in bundle.manifest.decisions)


@pytest.mark.parametrize("mutation", ["digest", "traversal", "symlink", "bad_raster"])
def test_source_integrity_fail_closed(tmp_path: Path, mutation: str) -> None:
    asset = _source(tmp_path)
    if mutation == "digest":
        (tmp_path / "asset.png").write_bytes(b"tampered")
    elif mutation == "traversal":
        asset["asset"]["path"] = "../asset.png"
    elif mutation == "symlink":
        (tmp_path / "alias.png").symlink_to(tmp_path / "asset.png")
        asset["asset"]["path"] = "alias.png"
    else:
        asset["asset"] = _write(tmp_path, "bad.png", b"not a PNG")
        asset["reviewed_asset_sha256"] = asset["asset"]["sha256"]
    settings = _settings(
        tmp_path, [_request("executive", tags=["map"])], assets=[asset]
    )
    bundle = augment_documents(
        _documents("executive"), _context(), settings, tmp_path, run_manifest=RUN
    )
    assert not bundle.manifest.figures
    assert any(d.status == "failed" for d in bundle.manifest.decisions)


def test_policy_and_run_mismatch_refused(tmp_path: Path) -> None:
    settings = _settings(tmp_path, [_request("engineering", diagrams=["wake"])])
    with pytest.raises(VisualAugmentationError, match="disagree"):
        augment_documents(
            _documents("engineering"),
            _context(),
            settings,
            tmp_path,
            run_manifest={**RUN, "config_sha256": "c" * 64},
        )
    (tmp_path / "policy.json").write_text("{}")
    with pytest.raises(VisualAugmentationError, match="digest"):
        augment_documents(
            _documents("engineering"), _context(), settings, tmp_path, run_manifest=RUN
        )


def test_missing_chart_no_zero_and_required_refusal(tmp_path: Path) -> None:
    settings = _settings(tmp_path, [_request("energy_capital", charts=["net_aep"])])
    bundle = augment_documents(
        _documents("energy_capital"),
        _context(missing=True),
        settings,
        tmp_path,
        run_manifest=RUN,
    )
    assert not bundle.manifest.figures
    assert any(d.status == "failed" for d in bundle.manifest.decisions)
    required = _settings(
        tmp_path, [_request("energy_capital", charts=["net_aep"], required=True)]
    )
    with pytest.raises(VisualAugmentationError, match="required section"):
        augment_documents(
            _documents("energy_capital"),
            _context(missing=True),
            required,
            tmp_path,
            run_manifest=RUN,
        )


def test_cross_reference_and_missing_anchor(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        [
            _request("executive", diagrams=["wake"]),
            _request("engineering", diagrams=["wake"], required=True),
            _request("esg", diagrams=["esms"]),
        ],
    )
    bundle = augment_documents(
        _documents("executive", "engineering"),
        _context(),
        settings,
        tmp_path,
        run_manifest=RUN,
    )
    assert len(bundle.manifest.figures) == 1
    assert "See VIS-001 in executive" in bundle.documents["engineering"]
    assert any(
        d.status == "not_applicable" and d.document_id == "esg"
        for d in bundle.manifest.decisions
    )
    with pytest.raises(VisualAugmentationError, match="ambiguous"):
        augment_documents(
            {"executive": anchor("executive") * 2},
            _context(),
            settings,
            tmp_path,
            run_manifest=RUN,
        )


def test_settings_emit_all_and_strict_preflight(tmp_path: Path) -> None:
    settings = _settings(tmp_path, [_request("engineering", diagrams=["wake"])])
    cfg = settings.model_dump()
    assert settings.active(False)
    assert VisualSettings.model_validate({**cfg, "enabled": None}).active(True)
    assert not VisualSettings.model_validate({**cfg, "enabled": None}).active(False)
    assert not VisualSettings.model_validate({**cfg, "enabled": False}).active(True)
    assert not VisualSettings().active(True)
    with pytest.raises(ValueError, match="requires root"):
        VisualSettings(enabled=True)
    with pytest.raises(ValueError, match="requires an active"):
        validate_emitter_config_placement(
            {"emit_lender_report": False, "lender_report": {"visuals": cfg}}, {}
        )
    with pytest.raises(ValueError, match="boolean"):
        VisualSettings.model_validate({**cfg, "enabled": "yes"})
    validate_emitter_config_placement(
        {"emit_lender_report": True, "lender_report": {"visuals": cfg}}, {}
    )


def test_canonical_dbpl_print_of_synthetic_visual(tmp_path: Path) -> None:
    from app.reports.dbpl.print_core import render_dbpl_pdf

    settings = _settings(
        tmp_path,
        [_request("engineering", diagrams=["hub_height", "wake"], required=True)],
    )
    bundle = augment_documents(
        _documents("engineering"), _context(), settings, tmp_path, run_manifest=RUN
    )
    result = render_dbpl_pdf(bundle.documents["engineering"])
    assert result.pdf.startswith(b"%PDF")
    assert len(result.pdf) > 1000
    import pymupdf

    with pymupdf.open(stream=result.pdf, filetype="pdf") as document:
        text = "\n".join(page.get_text() for page in document)
        assert "Hub height" in text
        assert "ILLUSTRATIVE ONLY" in text
        assert len(document) >= 1
