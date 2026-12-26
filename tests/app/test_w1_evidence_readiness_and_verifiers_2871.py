"""Independent TEST-01 verification suite for W1 (#2871).

Covers:
1. Default honest DbplEvidenceReadinessInput wiring for lender_report.dbpl.evidence_readiness.enabled=true.
2. Fail-closed post-emission self-verification hooks for project_accounting_emit and VIS-01 visual bundles.
3. Coverage-map classification of analytics.grid._pandapower_worker, project_accounting_verify, and visual_provenance_verify.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import app.reports.lender_report_emit as lender_report_emit
import app.reports.project_accounting_emit as project_accounting_emit
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_identity import HOLD_UNION
from analytics.run_manifest import build_run_manifest
from analytics.scenario_loader import load_scenario_config
from app.reports.assembly_provenance import verify_surface_provenance_alignment
from app.reports.dbpl_evidence_readiness import (
    ANNEX_HEADING,
    DbplEvidenceReadinessError,
)
from app.reports.lender_report_emit import (
    build_default_evidence_readiness_input,
    emit_lender_report_from_pipeline,
)
from app.reports.project_accounting_verify import (
    ProjectAccountingVerificationError,
    verify_project_accounting_annexure,
)
from app.reports.report_orchestration import (
    ReportSensitivityBundle,
    ReportSensitivityMethodMetadata,
)
from app.reports.visual_provenance_verify import (
    VisualProvenanceError,
    verify_visual_bundle,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _stub_sensitivity(*args: Any, **kwargs: Any) -> ReportSensitivityBundle:
    del args, kwargs
    return ReportSensitivityBundle(
        profile="production",
        methods=(
            ReportSensitivityMethodMetadata(
                method="tornado",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
            ReportSensitivityMethodMetadata(
                method="morris",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
            ReportSensitivityMethodMetadata(
                method="pawn",
                requested_evaluations=0,
                effective_evaluations=0,
                outcome="completed",
            ),
        ),
        requested_evaluations=0,
        effective_evaluations=0,
    )


def _synthetic_pipeline_inputs(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    scenario_cfg = {
        "project": {
            "name": "W1 Synthetic Screening Case",
            "capacity_mw": 10.0,
            "life_years": 15,
        },
        "generation": {"capacity_factor": 0.30, "degradation_pct": 0.5},
        "capex": {"usd_total": 10_000_000.0},
        "opex": {"usd_per_year": 250_000.0, "escalation_pct": 2.0},
        "tariff": {"usd_per_kwh": 0.08},
        "fx": {"start_lkr_per_usd": 300.0, "depreciation_pct": 0.0},
        "tax": {"corporate_tax_rate": 0.30, "depreciation_years": 15},
        "Financing_Terms": {
            "debt_ratio": 0.70,
            "interest_rate": 0.08,
            "tenor_years": 10,
        },
    }
    cfg_path = tmp_path / "w1_synthetic.yaml"
    cfg_path.write_text(yaml.safe_dump(scenario_cfg, sort_keys=True), encoding="utf-8")
    norm_cfg = evaluated_scenario_config(dict(load_scenario_config(str(cfg_path))))
    manifest = build_run_manifest(
        norm_cfg,
        validation_mode="strict",
        generated_at="2026-12-26T00:00:00+00:00",
    ).as_dict()
    manifest["run_id"] = "run-w1-2871"
    result: dict[str, Any] = {
        "project_irr": 0.09,
        "equity_irr": 0.12,
        "min_dscr": 1.35,
        "avg_dscr": 1.50,
        "dscr_min": 1.35,
        "npv_usd": 1_500_000.0,
        "debt_usd": 7_000_000.0,
        "equity_usd": 3_000_000.0,
        "net_aep_gwh": 26.28,
        "p50_gwh": 26.28,
        "annual_rows": [
            {
                "year": 1.0,
                "net_kwh": 26_280_000.0,
                "revenue_usd": 2_102_400.0,
                "cfads_usd": 1_500_000.0,
                "dscr": 1.35,
                "debt_service_usd": 1_111_111.0,
            }
        ],
        "run_manifest": manifest,
    }
    return cfg_path, result


def test_default_evidence_readiness_input_honest_and_fail_closed(
    tmp_path: Path,
) -> None:
    cfg_path, result = _synthetic_pipeline_inputs(tmp_path)

    with pytest.raises(DbplEvidenceReadinessError, match="run_manifest"):
        build_default_evidence_readiness_input({}, cfg_path)
    with pytest.raises(DbplEvidenceReadinessError, match="config_sha256"):
        build_default_evidence_readiness_input({"run_manifest": {}}, cfg_path)

    er_input = build_default_evidence_readiness_input(result, cfg_path)
    assert er_input.case_id == "w1_synthetic"
    assert er_input.run_id == "run-w1-2871"
    assert er_input.hold_state is not None
    assert er_input.hold_state.hold_active is True
    assert set(HOLD_UNION).issubset(set(er_input.hold_state.surviving_holds))
    assert er_input.hold_state.achieved_grade.value == "ungraded"
    assert er_input.hold_state.release_status.value == "hold"
    assert er_input.hold_state.approval_resolved is False
    assert er_input.review_state is not None
    assert er_input.review_state.overall_status.value == "not_reviewed"
    assert er_input.distribution is not None
    assert er_input.distribution.distributable is True
    assert er_input.distribution.distribution_class.value == "internal"
    assert "no lender reliance" in er_input.distribution.permitted_reliance.lower()
    assert len(er_input.section_bindings) == 20
    assert all(b.status == "missing" for b in er_input.section_bindings)
    assert all(b.has_substantive_evidence is False for b in er_input.section_bindings)

    out_html = tmp_path / "lender_report.html"
    written = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        out_html,
        require_pdf=False,
        dbpl_evidence_readiness={"enabled": True},
        evidence_readiness_input=er_input,
        sensitivity_computer=_stub_sensitivity,
    )
    assert out_html.exists()
    assert written.pdf_path is not None and written.pdf_path.exists()
    html_text = out_html.read_text(encoding="utf-8")
    pdf_bytes = written.pdf_path.read_bytes()
    verify_surface_provenance_alignment(
        er_input.assembly_provenance,
        html_text=html_text,
        pdf_bytes=pdf_bytes,
    )
    import fitz

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        pdf_text = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()
    assert ANNEX_HEADING in pdf_text
    assert "#1110" in pdf_text
    assert "v15.6.1" in pdf_text
    assert written.evidence_readiness is not None
    assert written.evidence_readiness["hold_active"] is True
    assert written.evidence_readiness["release_status"] == "hold"
    assert written.evidence_readiness["achieved_grade"] == "ungraded"
    assert written.evidence_readiness["overall_review_status"] == "not_reviewed"
    assert set(HOLD_UNION).issubset(set(written.evidence_readiness["surviving_holds"]))
    assert written.evidence_readiness["section_counts"]["missing"] == 20
    assert written.evidence_readiness["section_counts"]["complete"] == 0

    # Default-off path produces no evidence_readiness receipt.
    out_off = tmp_path / "lender_report_off.html"
    written_off = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        out_off,
        require_pdf=False,
        sensitivity_computer=_stub_sensitivity,
    )
    assert written_off.evidence_readiness is None


def test_project_accounting_post_emission_verifier_and_tamper_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.finance.test_project_accounting_schedules_2052 import (
        accounting_request,
        bridge_case,
    )

    args = bridge_case()
    cfg = args[0]
    request = accounting_request(cfg, args)
    cfg_path = tmp_path / "acct_scenario.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=True), encoding="utf-8")
    req_path = tmp_path / "acct_request.json"
    req_path.write_text(json.dumps(request, sort_keys=True), encoding="utf-8")
    out_dir = tmp_path / "acct_out"

    summary = project_accounting_emit.emit_project_accounting_from_pipeline(
        {"run_manifest": {"config_sha256": request["scenario_sha256"]}},
        cfg_path,
        req_path,
        out_dir,
    )
    assert "verification" in summary
    assert summary["verification"]["lender_reliance_granted"] is False
    assert summary["verification"]["independent_r3_approved"] is False
    assert summary["verification"]["receipt_sha256"] == summary["receipt_sha256"]

    # Tampering with an emitted file fails verify_project_accounting_annexure closed.
    acct_json = out_dir / "accounting.json"
    acct_json.write_bytes(acct_json.read_bytes() + b"\n")
    with pytest.raises(ProjectAccountingVerificationError, match="SHA-256 mismatch"):
        verify_project_accounting_annexure(out_dir)

    # A verifier failure inside emit_project_accounting_from_pipeline propagates fail-closed.
    def _boom_verify(_path: Path) -> Any:
        raise ProjectAccountingVerificationError("simulated tamper")

    monkeypatch.setattr(
        "app.reports.project_accounting_verify.verify_project_accounting_annexure",
        _boom_verify,
    )
    with pytest.raises(ProjectAccountingVerificationError, match="simulated tamper"):
        project_accounting_emit.emit_project_accounting_from_pipeline(
            {"run_manifest": {"config_sha256": request["scenario_sha256"]}},
            cfg_path,
            req_path,
            tmp_path / "acct_out_tampered",
        )


def test_visual_bundle_post_emission_verifier_and_tamper_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.reports.visual_augmentation import canonical_json, sha
    from tests.app.test_visual_provenance_verify_2156 import _emit_sample_bundle

    # Emit a real sample VIS-01 bundle and verify clean + tampered behaviour.
    bundle, docs = _emit_sample_bundle(tmp_path)
    receipt = verify_visual_bundle(bundle.manifest_path, documents=docs)
    assert receipt.documents_verified is True
    assert receipt.report_qa_required is True
    assert receipt.lender_acceptance_granted is False

    # Build a synthetic visual policy wired into emit_lender_report_from_pipeline.
    cfg_path, result = _synthetic_pipeline_inputs(tmp_path)
    cfg_sha = result["run_manifest"]["config_sha256"]
    policy = {
        "schema_version": "1.0",
        "policy_id": "w1-visual-policy",
        "config_sha256": cfg_sha,
        "scenario_variant": "w1_synthetic",
        "scope": "synthetic w1 check",
        "audience": "public",
        "catalogues": [],
        "requests": [
            {
                "document_id": "combined",
                "section_id": "section-executive",
                "volume": "executive",
                "slot": "executive",
                "diagrams": ["wake"],
                "required": True,
            }
        ],
    }
    vis_root = tmp_path / "vis_root"
    vis_root.mkdir()
    policy_bytes = canonical_json(policy)
    (vis_root / "policy.json").write_bytes(policy_bytes)
    vis_settings = {
        "enabled": True,
        "root": str(vis_root),
        "policy_path": "policy.json",
        "policy_sha256": sha(policy_bytes),
    }

    out_html = tmp_path / "vis_out" / "lender_report.html"
    out_html.parent.mkdir()
    written = emit_lender_report_from_pipeline(
        result,
        cfg_path,
        out_html,
        require_pdf=False,
        visual_settings=vis_settings,
        sensitivity_computer=_stub_sensitivity,
    )
    assert written.visuals is not None
    pv = written.visuals["provenance_verification"]
    assert pv["documents_verified"] is True
    assert pv["report_qa_required"] is True
    assert pv["lender_acceptance_granted"] is False
    assert pv["manifest_sha256"] == written.visuals["manifest_sha256"]

    # Tampering with an emitted asset fails verify_visual_bundle closed.
    manifest_path = Path(written.visuals["manifest_path"])
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest_data["figures"]:
        asset_path = manifest_path.parent / manifest_data["figures"][0]["asset_name"]
        asset_path.write_bytes(asset_path.read_bytes() + b"x")
        with pytest.raises(VisualProvenanceError):
            verify_visual_bundle(manifest_path)

    # Verifier failure inside emit_lender_report_from_pipeline propagates fail-closed.
    def _boom_vis(*_args: Any, **_kwargs: Any) -> Any:
        raise VisualProvenanceError("simulated visual tamper")

    monkeypatch.setattr(
        "app.reports.visual_provenance_verify.verify_visual_bundle",
        _boom_vis,
    )
    with pytest.raises(VisualProvenanceError, match="simulated visual tamper"):
        lender_report_emit.emit_lender_report_from_pipeline(
            result,
            cfg_path,
            tmp_path / "vis_tampered" / "lender_report.html",
            require_pdf=False,
            visual_settings=vis_settings,
            sensitivity_computer=_stub_sensitivity,
        )


def test_coverage_map_classifies_all_three_modules_as_reached() -> None:
    coverage_text = (REPO_ROOT / "docs" / "MODULE_COVERAGE_MAP.md").read_text(
        encoding="utf-8"
    )
    for mod in (
        "analytics.grid._pandapower_worker",
        "app.reports.project_accounting_verify",
        "app.reports.visual_provenance_verify",
    ):
        matches = [
            line for line in coverage_text.splitlines() if f"| `{mod}` |" in line
        ]
        assert len(matches) == 1, f"expected 1 row for {mod}, got {matches}"
        assert "| unreached |" not in matches[0], matches[0]
