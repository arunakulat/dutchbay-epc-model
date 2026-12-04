"""Tests for CAMP-06 separated report assembly provenance vs run identity (#2029)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import openpyxl
import pytest
from pydantic import ValidationError

from analytics.run_manifest import config_sha256
from app.api.responses import CaseResult
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    ProvenanceMismatchError,
    RunIdentity,
    build_assembly_provenance,
    sha256_bytes,
    verify_surface_provenance_alignment,
    workbook_provenance_metadata,
)
from app.reports.renderer import render_report_html, render_report_pdf
from app.reports.report_model import build_report_context


def _scenario() -> Dict[str, Any]:
    return {
        "project": {"name": "Synthetic 50MW Wind + BESS", "capacity_mw": 50.0},
        "fx": {
            "mode": "deterministic",
            "start_lkr_per_usd": 300.0,
            "annual_depr": 0.04,
        },
        "tax": {"corporate_tax_rate": 0.30},
    }


def _case(scenario: Dict[str, Any], *, variant: str = "synthetic_50mw") -> CaseResult:
    sha = config_sha256(scenario)
    return CaseResult(
        scenario_variant=variant,
        status="ok",
        kpis={
            "project_irr": 0.040481,
            "equity_irr": 0.009479,
            "project_npv": -26_989_000.0,
            "min_dscr": 0.82849,
            "discount_rate_used": 0.085,
            "balloon_pct": 0.0,
        },
        run_manifest={
            "run_id": "run-20261130-orig",
            "computed_at": "2026-11-30T10:15:00Z",
            "config_sha256": sha,
            "model_version": "15.37.0",
        },
    )


def _orig_run(
    scenario: Dict[str, Any], *, variant: str = "synthetic_50mw"
) -> RunIdentity:
    return RunIdentity(
        run_id="run-20261130-orig",
        computed_at="2026-11-30T10:15:00Z",
        config_sha256=config_sha256(scenario),
        scenario_variant=variant,
        model_version="15.37.0",
        source_digest=sha256_bytes(b"source-snapshot-v1"),
    )


def test_same_case_replay_preserves_run_identity_and_aligns_surfaces(
    tmp_path: Path,
) -> None:
    """Same-case replay keeps original run metadata immutable, discloses replay time/method, and aligns HTML/PDF/workbook."""
    scenario = _scenario()
    case = _case(scenario)
    orig = _orig_run(scenario)
    summary_bytes = b'{"project_irr": 0.040481}'
    summary_sha = sha256_bytes(summary_bytes)

    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-replay-01",
        assembled_at="2026-12-01T14:22:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": summary_sha},
        annexure_manifests={
            "capital_risk": {
                "run_id": orig.run_id,
                "config_sha256": orig.config_sha256,
                "scenario_variant": orig.scenario_variant,
            }
        },
        artifact_bytes={"summary.json": summary_bytes},
    )

    ctx = build_report_context(
        case,
        generated_at="2026-12-01T14:22:00Z",
        scenario_config=scenario,
        assembly_provenance=prov,
    ).model_copy(
        update={"f5_notice": "F-5 HOLD active — non-reliance screening output."}
    )

    html = render_report_html(ctx)
    wb_meta = workbook_provenance_metadata(prov)

    # Write actual Excel workbook Provenance sheet and reload via openpyxl (no self-tautology).
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Provenance"
    ws.append(["Key", "Value"])
    for key, value in wb_meta.items():
        ws.append([key, value])
    xlsx_path = tmp_path / "provenance.xlsx"
    wb.save(xlsx_path)

    loaded_wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        reloaded_meta = {
            str(row[0]): str(row[1])
            for row in loaded_wb["Provenance"].iter_rows(min_row=2, values_only=True)
            if row[0] is not None
        }
    finally:
        loaded_wb.close()

    assert "run-20261130-orig" in html
    assert "2026-11-30T10:15:00Z" in html
    assert "asm-20261201-replay-01" in html
    assert "2026-12-01T14:22:00Z" in html
    assert "replay (replay)" in html
    assert summary_sha in html
    assert "F-5 HOLD active" in html

    # KPIs remain identical to the original computational run.
    kpi_map = {row.key: row.value for row in ctx.kpi_rows}
    assert kpi_map["project_irr"] == pytest.approx(0.040481)
    assert kpi_map["min_dscr"] == pytest.approx(0.82849)

    verify_surface_provenance_alignment(
        prov, html_text=html, workbook_meta=reloaded_meta
    )

    # Mutating a reloaded workbook cell must fail closed.
    tampered_meta = {**reloaded_meta, "run_id": "run-tampered"}
    with pytest.raises(ProvenanceMismatchError, match="workbook metadata 'run_id'"):
        verify_surface_provenance_alignment(prov, workbook_meta=tampered_meta)

    # Check PDF surface alignment if WeasyPrint + PyMuPDF are available.
    weasyprint = pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    assert weasyprint is not None
    pdf_bytes = render_report_pdf(ctx)
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        pdf_text = " ".join(page.get_text() for page in doc)
    verify_surface_provenance_alignment(
        prov, html_text=html, pdf_text=pdf_text, workbook_meta=reloaded_meta
    )


def test_stale_or_mixed_variant_rejected_fail_closed() -> None:
    """Mixing a scenario variant or mutated scenario config with another run's provenance fails closed."""
    scenario = _scenario()
    orig = _orig_run(scenario, variant="synthetic_50mw")
    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-replay-02",
        assembled_at="2026-12-01T14:25:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": sha256_bytes(b"ok")},
    )

    # Wrong variant name
    wrong_variant_case = _case(scenario, variant="other_project_100mw")
    with pytest.raises(ProvenanceMismatchError, match="scenario_variant"):
        build_report_context(
            wrong_variant_case,
            generated_at="2026-12-01T14:25:00Z",
            scenario_config=scenario,
            assembly_provenance=prov,
        )

    # Mutated scenario config (stale/mixed config SHA-256)
    mutated = _scenario()
    mutated["project"]["capacity_mw"] = 75.0
    with pytest.raises(ProvenanceMismatchError, match="scenario_config SHA-256"):
        build_report_context(
            _case(scenario),
            generated_at="2026-12-01T14:25:00Z",
            scenario_config=mutated,
            assembly_provenance=prov,
        )


def test_wrong_assembly_identity_and_missing_evidence_rejected() -> None:
    """Replay reusing run_id, claiming canonical_cli, or missing artifact digests fails closed."""
    scenario = _scenario()
    orig = _orig_run(scenario)
    good_sha = sha256_bytes(b"payload")

    # Replay reusing computational run_id
    with pytest.raises(
        ProvenanceMismatchError, match="distinct from computational run_id"
    ):
        build_assembly_provenance(
            original_run=orig,
            assembly_id=orig.run_id,
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
        )

    # Replay masquerading as canonical_cli
    with pytest.raises(ProvenanceMismatchError, match="canonical_cli"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-method",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="canonical_cli",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
        )

    # Missing input artifact digests
    with pytest.raises(
        ProvenanceMismatchError, match="at least one verified input artifact"
    ):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-no-digests",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={},
        )

    # Mismatched annexure run_id
    with pytest.raises(ProvenanceMismatchError, match="annexure 'mc' run_id"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-annex",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            annexure_manifests={
                "mc": {
                    "run_id": "run-different",
                    "config_sha256": orig.config_sha256,
                }
            },
        )

    # Corrupted artifact bytes
    with pytest.raises(ProvenanceMismatchError, match="SHA-256 mismatch"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-bytes",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            artifact_bytes={"summary.json": b"tampered"},
        )


def test_replay_flag_agreement_and_strict_manifest_binding_and_immutability() -> None:
    """Enforce is_replay/assembly_method agreement, strict run_manifest keys, and frozen digests."""
    scenario = _scenario()
    orig = _orig_run(scenario)
    good_sha = sha256_bytes(b"payload")

    # assembly_method='replay' with is_replay=False fails closed
    with pytest.raises(ProvenanceMismatchError, match="must agree"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-disagree",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=False,
            input_artifact_digests={"summary.json": good_sha},
        )

    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-valid",
        assembled_at="2026-12-01T15:00:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": good_sha},
    )

    # input_artifact_digests is immutable and JSON-serializable
    with pytest.raises(TypeError):
        prov.input_artifact_digests["tamper"] = good_sha  # type: ignore[index]
    dumped = prov.model_dump(mode="json")
    assert dumped["input_artifact_digests"] == {"summary.json": good_sha}

    from app.reports.assembly_provenance import verify_scenario_and_manifest_binding

    # Empty/keyless run_manifest fails closed
    with pytest.raises(ProvenanceMismatchError, match="non-empty config_sha256"):
        verify_scenario_and_manifest_binding(
            prov, scenario_variant=orig.scenario_variant, run_manifest={}
        )

    # Mismatched engine_version fails closed
    with pytest.raises(ProvenanceMismatchError, match="engine_version"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant=orig.scenario_variant,
            run_manifest={
                "config_sha256": orig.config_sha256,
                "engine_version": "0.0.0-wrong",
            },
        )

    # Mismatched generated_at fails closed
    with pytest.raises(ProvenanceMismatchError, match="generated_at"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant=orig.scenario_variant,
            run_manifest={
                "config_sha256": orig.config_sha256,
                "generated_at": "1999-01-01T00:00:00Z",
            },
        )


def test_direct_model_validation_unbound_manifest_and_html_escaping_f2077() -> None:
    """F-2077-01/02/03: direct model checks, unbound binding refusal, and HTML escaping."""
    from app.reports.assembly_provenance import verify_scenario_and_manifest_binding

    scenario = _scenario()
    cfg_sha = config_sha256(scenario)
    good_sha = "e" * 64
    orig = RunIdentity(
        run_id="run&id<1>",
        computed_at="2026-12-01T10:00:00Z",
        config_sha256=cfg_sha,
        scenario_variant="base",
        model_version="15.37.0",
    )

    # F-2077-01: direct AssemblyProvenance(...) enforces replay & digest invariants.
    with pytest.raises(
        (ProvenanceMismatchError, ValidationError), match="at least one verified"
    ):
        AssemblyProvenance(
            assembly_id="asm-1",
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="canonical_cli",
            is_replay=False,
            input_artifact_digests={},
            original_run=orig,
        )
    with pytest.raises(
        (ProvenanceMismatchError, ValidationError), match="canonical_cli"
    ):
        AssemblyProvenance(
            assembly_id="asm-1",
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="canonical_cli",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            original_run=orig,
        )
    with pytest.raises((ProvenanceMismatchError, ValidationError), match="distinct"):
        AssemblyProvenance(
            assembly_id=orig.run_id,
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            original_run=orig,
        )

    prov = AssemblyProvenance(
        assembly_id='asm"2"',
        assembled_at="2026-12-01T11:00:00Z",
        assembler_version="15.37.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": good_sha},
        original_run=orig,
    )

    # F-2077-02: unbound (both run_manifest and scenario_config None) fails closed.
    with pytest.raises(ProvenanceMismatchError, match="at least one of"):
        verify_scenario_and_manifest_binding(prov, scenario_variant="base")

    # F-2077-02: model_version and computed_at mismatches fail closed.
    with pytest.raises(ProvenanceMismatchError, match="model_version"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant="base",
            run_manifest={"config_sha256": cfg_sha, "model_version": "0.0.1"},
        )
    with pytest.raises(ProvenanceMismatchError, match="computed_at"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant="base",
            run_manifest={"config_sha256": cfg_sha, "computed_at": "1999-01-01Z"},
        )

    # F-2077-03: HTML-escaped tokens in rendered HTML still verify cleanly.
    case = CaseResult(
        scenario_variant="base",
        status="success",
        kpis={"project_irr": 0.04, "min_dscr": 0.82},
        run_manifest={
            "config_sha256": cfg_sha,
            "engine_version": "15.37.0",
            "generated_at": "2026-12-01T10:00:00Z",
        },
    )
    ctx = build_report_context(
        case,
        scenario_config=scenario,
        generated_at="2026-12-01T11:00:00Z",
        assembly_provenance=prov,
    )
    html_text = render_report_html(ctx)
    assert "run&amp;id&lt;1&gt;" in html_text
    verify_surface_provenance_alignment(prov, html_text=html_text)


def _labelled_provenance_case() -> tuple[AssemblyProvenance, str]:
    scenario = _scenario()
    prov = build_assembly_provenance(
        original_run=_orig_run(scenario),
        assembly_id="asm-labelled-provenance",
        assembled_at="2026-12-01T14:22:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={
            "summary.json": sha256_bytes(b"summary"),
            "annual.csv": sha256_bytes(b"annual"),
        },
    )
    ctx = build_report_context(
        _case(scenario),
        generated_at=prov.assembled_at,
        scenario_config=scenario,
        assembly_provenance=prov,
    )
    return prov, render_report_html(ctx)


def test_surface_verification_requires_evidence() -> None:
    prov, _ = _labelled_provenance_case()
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov)


@pytest.mark.parametrize(
    "field",
    [
        "Computational run ID",
        "Model version",
        "Source digest",
        "Assembler version",
        "Input artifact (annual.csv)",
    ],
)
def test_html_provenance_checks_labelled_value_not_stale_tokens(field: str) -> None:
    import re

    prov, rendered = _labelled_provenance_case()
    pattern = r"(<tr><td>" + re.escape(field) + r"</td><td>)([^<]+)(</td></tr>)"
    match = re.search(pattern, rendered)
    assert match is not None
    altered = rendered[: match.start(2)] + "wrong-value" + rendered[match.end(2) :]
    altered += "<p>" + match.group(2) + "</p>"
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, html_text=altered)


def test_unlabelled_html_tokens_cannot_substitute_for_provenance_table() -> None:
    prov, _ = _labelled_provenance_case()
    text = " ".join(workbook_provenance_metadata(prov).values())
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, html_text="<p>" + text + "</p>")


def test_workbook_provenance_includes_and_checks_each_artifact_digest() -> None:
    prov, _ = _labelled_provenance_case()
    meta = workbook_provenance_metadata(prov)
    assert (
        meta["input_artifact_sha256:annual.csv"]
        == prov.input_artifact_digests["annual.csv"]
    )
    meta["input_artifact_sha256:annual.csv"] = "0" * 64
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, workbook_meta=meta)


def test_duplicate_normalized_artifact_names_refused() -> None:
    prov, _ = _labelled_provenance_case()
    with pytest.raises((ProvenanceMismatchError, ValidationError)):
        build_assembly_provenance(
            original_run=prov.original_run,
            assembly_id=prov.assembly_id,
            assembled_at=prov.assembled_at,
            assembler_version=prov.assembler_version,
            assembly_method=prov.assembly_method,
            is_replay=prov.is_replay,
            input_artifact_digests={"annual.csv": "a" * 64, " annual.csv ": "b" * 64},
        )


def test_native_pdf_provenance_rows_and_hostile_replacement() -> None:
    pymupdf = pytest.importorskip("pymupdf")
    pytest.importorskip("weasyprint")
    prov, _ = _labelled_provenance_case()
    scenario = _scenario()
    ctx = build_report_context(
        _case(scenario),
        generated_at=prov.assembled_at,
        scenario_config=scenario,
        assembly_provenance=prov,
    )
    with pymupdf.open(stream=render_report_pdf(ctx), filetype="pdf") as doc:
        text = " ".join(page.get_text() for page in doc)
    verify_surface_provenance_alignment(prov, pdf_text=text)
    digest = prov.input_artifact_digests["annual.csv"]
    assert digest in text
    altered = text.replace(digest, "0" * 64) + " " + digest
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, pdf_text=altered)


def test_duplicate_provenance_html_row_refused() -> None:
    prov, rendered = _labelled_provenance_case()
    row = f"<tr><td>Assembly ID</td><td>{prov.assembly_id}</td></tr>"
    assert row in rendered
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(
            prov, html_text=rendered.replace(row, row + row)
        )


def test_undeclared_workbook_artifact_digest_refused() -> None:
    prov, _ = _labelled_provenance_case()
    meta = workbook_provenance_metadata(prov)
    meta["input_artifact_sha256:unknown.csv"] = "a" * 64
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(prov, workbook_meta=meta)
