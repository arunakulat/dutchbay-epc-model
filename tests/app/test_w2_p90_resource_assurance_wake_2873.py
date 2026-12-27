"""Independent TEST-01 suite for W2 (#2873): P90 derivation, resource assurance & wake warnings."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from statistics import NormalDist
from typing import Any, Mapping

import numpy as np
import pytest

from analytics.finance.p90_recomputed_downside import (
    recomputed_p90_downside,
    resolve_p90_basis,
)
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from app.reports import lender_report_emit as lre
from app.reports.dbpl import DbplDependencyError
from app.reports.lender_report_emit import emit_lender_report_from_pipeline
from app.reports.recomputed_p90_section import (
    RecomputedP90Block,
    build_recomputed_p90_block,
)
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    compute_report_sensitivity,
)
from wind_resource import resource_assurance as ra_mod
from wind_resource.resource_assurance import (
    ResourceEvidenceStatus,
    assess_scenario_resource_assurance,
    build_wake_provenance_summary,
    is_screening_grade_resource,
)

ROOT = Path(__file__).resolve().parents[2]
LENDER = ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
T15 = ROOT / "scenarios" / "dutchbay_spv_t15_10mw_2032.yaml"
GENERATED_AT = "2026-12-26T00:00:00+00:00"


def _empty_bundle(
    scenario: Mapping[str, Any], *, profile: Any
) -> ReportSensitivityBundle:
    del profile
    return compute_report_sensitivity(
        scenario,
        profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
        tornado_computer=lambda _s: None,
        morris_computer=lambda _s, *, n_trajectories: None,
        pawn_computer=lambda _s, *, n, s: None,
    )


@pytest.fixture
def _html_only(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_print(*_args: Any, **_kwargs: Any) -> Any:
        raise DbplDependencyError("PDF disabled in unit test")

    monkeypatch.setattr(lre, "_render_pdf", _no_print)


def test_normal_exceedance_closed_form_and_monotonic_dscr_response() -> None:
    t15 = dict(load_scenario_config(str(T15)))
    t15_no_er = copy.deepcopy(t15)
    t15_no_er.pop("expected_results", None)
    t15_no_er.pop("storage_options", None)
    t15_no_er["resource"] = {
        **dict(t15_no_er.get("resource") or {}),
        "uncertainty": {"total_uncertainty_pct": 10.0},
    }
    z90 = NormalDist().inv_cdf(0.90)
    basis_10 = resolve_p90_basis(t15_no_er)
    assert basis_10 is not None
    assert basis_10["source"] == "resource.uncertainty.total_uncertainty_pct"
    assert basis_10["ratio"] == pytest.approx(1.0 - z90 * 0.10, rel=1e-12)

    low_sig = copy.deepcopy(t15_no_er)
    low_sig["resource"]["uncertainty"]["total_uncertainty_pct"] = 6.0
    high_sig = copy.deepcopy(t15_no_er)
    high_sig["resource"]["uncertainty"]["total_uncertainty_pct"] = 14.0

    r_low = recomputed_p90_downside(low_sig)
    r_high = recomputed_p90_downside(high_sig)
    assert r_low["status"] == "ok" and r_high["status"] == "ok"
    assert (
        r_high["cases"]["recomputed"]["min_dscr"]
        < r_low["cases"]["recomputed"]["min_dscr"]
    )
    assert r_high["screening_grade_hold"] is True
    assert "SCREENING-GRADE / HOLD" in r_high["label"]
    assert "NormalDist().inv_cdf(0.90)" in r_high["label"]
    assert "1-year net-AEP" in r_high["label"]
    assert "resource.uncertainty.total_uncertainty_pct" in r_high["label"]

    # T15 natively carries storage_options.uncertainty.wind_yield_sigma: 0.126533.
    t15_result = run_v14_pipeline(config=copy.deepcopy(t15))
    t15_block = build_recomputed_p90_block(t15, t15_result)
    assert isinstance(t15_block, RecomputedP90Block)
    assert t15_block.p90_over_p50 == pytest.approx(1.0 - z90 * 0.126533, rel=1e-9)
    assert "SCREENING-GRADE / HOLD" in t15_block.label


def test_fail_closed_when_no_p90_pair_and_no_uncertainty() -> None:
    cfg = dict(load_scenario_config(str(T15)))
    stripped = copy.deepcopy(cfg)
    stripped.pop("expected_results", None)
    if isinstance(stripped.get("resource"), dict):
        stripped["resource"].pop("uncertainty", None)
    if isinstance(stripped.get("wind_resource"), dict):
        stripped["wind_resource"].pop("uncertainty_pct", None)
    if isinstance(stripped.get("monte_carlo"), dict):
        stripped["monte_carlo"].pop("weibull_uncertainty_pct", None)
    if isinstance(stripped.get("storage_options"), dict):
        stripped["storage_options"].pop("uncertainty", None)

    assert resolve_p90_basis(stripped) is None
    out = recomputed_p90_downside(stripped)
    assert out["status"] == "unavailable"
    assert "no declared resource uncertainty" in out["reason"]

    block = build_recomputed_p90_block(stripped, {})
    assert isinstance(block, str) and block.startswith("not run:")

    # Non-positive / extreme sigma fails closed rather than fabricating a ratio.
    bad = copy.deepcopy(stripped)
    bad["wind_resource"] = {
        **dict(bad.get("wind_resource") or {}),
        "uncertainty_pct": 95.0,
    }
    bad_out = recomputed_p90_downside(bad)
    assert bad_out["status"] == "unavailable"
    ra_bad = assess_scenario_resource_assurance(bad)
    assert ra_bad["has_declared_uncertainty"] is False


def test_weibull_excluded_pct_scale_guard_and_conflict_rejection() -> None:
    cfg = dict(load_scenario_config(str(T15)))
    base = copy.deepcopy(cfg)
    base.pop("expected_results", None)
    if isinstance(base.get("resource"), dict):
        base["resource"].pop("uncertainty", None)
    if isinstance(base.get("wind_resource"), dict):
        base["wind_resource"].pop("uncertainty_pct", None)
    if isinstance(base.get("storage_options"), dict):
        base["storage_options"].pop("uncertainty", None)

    # C1-D-01: monte_carlo.weibull_uncertainty_pct is NOT net-AEP yield uncertainty.
    weibull_only = copy.deepcopy(base)
    weibull_only["monte_carlo"] = {"weibull_uncertainty_pct": 10.0}
    assert resolve_p90_basis(weibull_only) is None
    assert (
        assess_scenario_resource_assurance(weibull_only)["has_declared_uncertainty"]
        is False
    )

    # C1-D-01: ambiguous decimal fraction in (0, 1.0] on *_pct raises ValueError.
    for val in (0.10, 1.0):
        amb = copy.deepcopy(base)
        amb["wind_resource"] = {
            **dict(amb.get("wind_resource") or {}),
            "uncertainty_pct": val,
        }
        with pytest.raises(ValueError, match="percentage points"):
            resolve_p90_basis(amb)
        assert (
            assess_scenario_resource_assurance(amb)["has_declared_uncertainty"] is False
        )

    # A2873-R3: bool and np.bool_ rejected.
    for bad_bool in (True, np.bool_(True)):
        b_cfg = copy.deepcopy(base)
        b_cfg["wind_resource"] = {
            **dict(b_cfg.get("wind_resource") or {}),
            "uncertainty_pct": bad_bool,
        }
        with pytest.raises(ValueError, match="finite positive number"):
            resolve_p90_basis(b_cfg)

    # A2873-03: conflicting co-declared sources raise ValueError; agreeing sources pass.
    conflict = copy.deepcopy(base)
    conflict["wind_resource"] = {
        **dict(conflict.get("wind_resource") or {}),
        "uncertainty_pct": 12.0,
    }
    conflict["storage_options"] = {"uncertainty": {"wind_yield_sigma": 0.08}}
    with pytest.raises(ValueError, match="Conflicting declared net-AEP"):
        resolve_p90_basis(conflict)
    with pytest.raises(ValueError, match="Conflicting declared net-AEP"):
        assess_scenario_resource_assurance(conflict)

    agree = copy.deepcopy(base)
    agree["wind_resource"] = {
        **dict(agree.get("wind_resource") or {}),
        "uncertainty_pct": 12.0,
    }
    agree["storage_options"] = {"uncertainty": {"wind_yield_sigma": 0.12}}
    resolved = resolve_p90_basis(agree)
    assert resolved is not None
    assert resolved["sigma_pct"] == pytest.approx(12.0, rel=1e-12)


def test_screening_blank_provenance_word_boundaries_and_wake_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A2873-02: missing/blank data_confidence or data_source -> screening hold!
    base: dict[str, Any] = {
        "generation": {"technologies": {"wind": {"type": "wind"}}},
        "wake_basis": {
            "study_output": "docs/wind/dutchbay_14_pad_150m_wake_study.json"
        },
        "wind_resource": {
            "data_confidence": "bankable",
            "data_source": "met_mast_12m_calibrated",
            "uncertainty_pct": 10.0,
        },
    }
    assert is_screening_grade_resource(base) is False
    assert (
        assess_scenario_resource_assurance(base)["evidence_status"]
        == ResourceEvidenceStatus.PROVISIONAL_CALIBRATED.value
    )
    for field in ("data_confidence", "data_source"):
        blank_cfg = copy.deepcopy(base)
        blank_cfg["wind_resource"][field] = "   "
        assert is_screening_grade_resource(blank_cfg) is True
        assert (
            assess_scenario_resource_assurance(blank_cfg)["evidence_status"]
            == ResourceEvidenceStatus.LABELLED_FIXTURE.value
        )
        missing_cfg = copy.deepcopy(base)
        missing_cfg["wind_resource"].pop(field)
        assert is_screening_grade_resource(missing_cfg) is True

    # A2873-R2: "threshold" / "stakeholder" must NOT false-match \bhold\b.
    word_cfg = copy.deepcopy(base)
    word_cfg["wind_resource"]["data_confidence"] = "below threshold uncertainty"
    word_cfg["wind_resource"]["data_source"] = "stakeholder met mast calibrated"
    assert is_screening_grade_resource(word_cfg) is False

    # A2873-01: strict types for multi_model_sensitivity and study_output.
    bad_mm = copy.deepcopy(base)
    bad_mm["wake_basis"]["multi_model_sensitivity"] = "false"
    with pytest.raises(ValueError, match="multi_model_sensitivity must be a boolean"):
        build_wake_provenance_summary(bad_mm)

    bad_out = copy.deepcopy(base)
    bad_out["wake_basis"]["study_output"] = True
    with pytest.raises(ValueError, match="study_output must be a string"):
        build_wake_provenance_summary(bad_out)

    # A2873-01: absolute path, symlink traversal, and oversized file refused.
    monkeypatch.setattr(ra_mod, "_REPO_ROOT", tmp_path)
    real_json = tmp_path / "study.json"
    real_json.write_text(json.dumps({"min_spacing_d": 3.2}), encoding="utf-8")
    link_dir = tmp_path / "linkdir"
    link_dir.symlink_to(tmp_path)
    assert ra_mod._read_study_spacing_d({"study_output": str(real_json)}) is None
    assert ra_mod._read_study_spacing_d({"study_output": "linkdir/study.json"}) is None
    assert ra_mod._read_study_spacing_d(
        {"study_output": "study.json"}
    ) == pytest.approx(3.2)

    monkeypatch.setattr(ra_mod, "_MAX_STUDY_BYTES", 8)
    assert ra_mod._read_study_spacing_d({"study_output": "study.json"}) is None


def test_resource_assurance_preserves_hold_and_never_certifies_bankable() -> None:
    t15 = dict(load_scenario_config(str(T15)))
    ra_t15 = assess_scenario_resource_assurance(t15)
    assert ra_t15["applicable"] is True
    assert ra_t15["evidence_status"] == ResourceEvidenceStatus.LABELLED_FIXTURE.value
    assert ra_t15["screening_grade_hold"] is True
    assert ra_t15["lender_reliance_granted"] is False
    assert ra_t15["evidence_status"] != ResourceEvidenceStatus.CERTIFIED_BANKABLE.value
    assert len(ra_t15["strands"]) == 5
    assert "EV-REQ-01" in ra_t15["open_evidence_requests"]

    lender = dict(load_scenario_config(str(LENDER)))
    ra_lender = assess_scenario_resource_assurance(lender)
    assert ra_lender["evidence_status"] == ResourceEvidenceStatus.LABELLED_FIXTURE.value
    assert ra_lender["wake_provenance"]["wake_basis_declared"] is False


@pytest.mark.usefixtures("_html_only")
def test_lender_report_wake_warnings_and_kpi_neutrality(tmp_path: Path) -> None:
    # Legacy lender case has NO wake_basis -> loud warning + KPIs untouched.
    lender_cfg = dict(load_scenario_config(str(LENDER)))
    lender_res = run_v14_pipeline(config=copy.deepcopy(lender_cfg))
    out_lender = emit_lender_report_from_pipeline(
        lender_res,
        LENDER,
        tmp_path / "lender" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=_empty_bundle,
    )
    html_lender = out_lender.html_path.read_text(encoding="utf-8")
    assert out_lender.wake_provenance is not None
    assert out_lender.wake_provenance["wake_basis_declared"] is False
    assert "WAKE PROVENANCE WARNING" in html_lender
    assert out_lender.as_dict()["wake_provenance"]["wake_basis_declared"] is False
    scen_res = lender_res["scenario_result"]
    assert scen_res["project_irr"] == pytest.approx(-0.00580971, abs=1e-5)
    assert scen_res["min_dscr"] == pytest.approx(1.30, abs=0.01)

    # T15 declares wake_basis -> surfaces study reference and tight-spacing warning (< 4D).
    t15_cfg = dict(load_scenario_config(str(T15)))
    t15_summary = build_wake_provenance_summary(t15_cfg)
    assert t15_summary["wake_basis_declared"] is True
    assert "dutchbay_14_pad_150m_wake_study.json" in str(t15_summary["study_output"])
    assert t15_summary["min_spacing_d"] is not None
    assert t15_summary["min_spacing_d"] < 4.0
    assert t15_summary["tight_spacing_warning"] is not None

    t15_res = run_v14_pipeline(config=copy.deepcopy(t15_cfg))
    out_t15 = emit_lender_report_from_pipeline(
        t15_res,
        T15,
        tmp_path / "t15" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=_empty_bundle,
    )
    html_t15 = out_t15.html_path.read_text(encoding="utf-8")
    assert "dutchbay_14_pad_150m_wake_study.json" in html_t15
    assert "Tight turbine spacing" in html_t15
    assert "WAKE PROVENANCE WARNING" not in html_t15


def test_resource_assurance_unreadable_reread_records_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    import run_full_pipeline_v14 as rfp
    from tests.analytics.test_emit_selection import (
        _install_recording_emitters,
        _run_cli,
    )

    calls: list[str] = []
    _install_recording_emitters(monkeypatch, calls)

    def _unreadable(_path: Any) -> Any:
        raise OSError("scenario gone")

    monkeypatch.setattr(rfp, "load_scenario_config", _unreadable)
    _run_cli(tmp_path, {"scenario_name": "t"}, emit_grid_screen=False)
    out = json.loads(capsys.readouterr().out)
    ra = out["resource_assurance"]
    assert ra["status"] == "unavailable"
    assert ra["lender_reliance_granted"] is False
    assert "OSError: scenario gone" in ra["reason"]
