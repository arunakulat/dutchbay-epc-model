"""The command-line lender report: API section parity, sections not run, DBPL PDF (#1752)."""

from __future__ import annotations

import copy
import json
import os
import re
from html import unescape as _html_unescape
from pathlib import Path
from typing import Any, Dict, List, Mapping

import pytest
import yaml
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.run_manifest import config_sha256
from app.models.inputs import WindFarmInputs
from app.reports import lender_report_emit as lre
from app.reports.aep_resource_sensitivity import SECTION_AEP_RESOURCE
from app.reports.capital_risk_emit import build_capital_risk_report_for_scenario
from app.reports.capital_structure_section import SECTION_CAPITAL_STRUCTURE
from app.reports.cost_storage_section import SECTION_COST_STORAGE
from app.reports.dbpl import DbplDependencyError
from app.reports.lender_report_emit import (
    DOCUMENT_STATUS,
    SECTION_CAPITAL_RISK,
    SECTION_MORRIS,
    SECTION_PAWN,
    SECTION_TORNADO,
    DbplFurniture,
    dbpl_furniture_for,
    emit_lender_report_from_pipeline,
    to_dbpl_print_html,
)
from app.reports.lender_sensitivity_section import SECTION_LENDER_SENSITIVITIES
from app.reports.renderer import render_report_html
from app.reports.report_model import technology_subtitle
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    ReportSensitivityBundle,
    build_report_context_from_case,
    compute_report_sensitivity,
    run_report_case,
)
from app.reports.what_if_lender_risk_section import SECTION_WHAT_IF_LENDER_RISK
from app.services.report_global_sa import GlobalSABlock, GlobalSADriver
from app.services.report_tornado import TornadoBlock, TornadoRow

GENERATED_AT = "2026-11-21T00:00:00+00:00"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_LENDER_CFG = _REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
_H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.DOTALL)


def _inputs() -> WindFarmInputs:
    return WindFarmInputs(
        scenario_variant="lendercase",
        site_name="Report seam",
        capacity_mw=147.0,  # 14 x 10.638 MW, reconciles with the frozen AEP (tests/app/test_api.py)
        capacity_factor=0.324,
        project_life_years=20,
        ppa_price_lkr_per_kwh=20.30,
        ppa_term_years=20,
        capex_total_usd=159_600_000.0,
        opex_annual_usd=5_000_000.0,
        fx_start_lkr_per_usd=333.79,
    )


def _tornado() -> TornadoBlock:
    return TornadoBlock(
        metric="project_irr",
        rows=[
            TornadoRow(label=f"driver-{i}", impact_abs=0.01 * (i + 1)) for i in range(7)
        ],
    )


def _global_sa(method: str, n_runs: int) -> GlobalSABlock:
    return GlobalSABlock(
        method=method,
        metric="project_irr",
        n_runs=n_runs,
        drivers=[GlobalSADriver(name="capex", mu_star=0.02, median_ks=0.3)],
    )


def _bundle(
    scenario: Mapping[str, Any], *, empty: bool = False
) -> ReportSensitivityBundle:
    """A typed sensitivity bundle from injected computers (no live sweep)."""
    return compute_report_sensitivity(
        scenario,
        profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
        tornado_computer=lambda _s: None if empty else _tornado(),
        morris_computer=lambda _s, *, n_trajectories: (
            None if empty else _global_sa("morris", 28)
        ),
        pawn_computer=lambda _s, *, n, s: None if empty else _global_sa("pawn", 128),
    )


def _h2s(html: str) -> List[str]:
    return [re.sub(r"\s+", " ", h).strip() for h in _H2.findall(html)]


@pytest.fixture(scope="module")
def api_case() -> Any:
    """The API route's own finance seam on a wizard submission (one finance run)."""
    return run_report_case(_inputs(), generated_at=GENERATED_AT)


@pytest.fixture()
def scenario_file(api_case: Any, tmp_path: Path) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(dict(api_case.scenario_config)), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _html_only(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the slow PDF print except in the tests that are about it."""
    if "pdf" in request.node.name or "print_stack" in request.node.name:
        return

    def _no_print(*_args: Any, **_kwargs: Any) -> Any:
        raise DbplDependencyError("PDF print not exercised by this test")

    monkeypatch.setattr(lre, "_render_pdf", _no_print)


def _not_called(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("the capital-risk Monte Carlo must not run here")


# ── parity with POST /v1/cases/report.pdf ─────────────────────────────────────


@pytest.mark.skipif(
    not os.environ.get("DUTCHBAY_EN206_CURVE_CSV"),
    reason="EN-206 curve is external_only in CI",
)
def test_cli_report_has_the_api_report_sections(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    bundle = _bundle(api_case.scenario_config)
    api_html = render_report_html(build_report_context_from_case(api_case, bundle))

    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "out" / "lender_report.html",
        capital_risk_not_run="not run: switched off for this test",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: bundle,
        capital_risk_builder=_not_called,
    )
    cli_html = out.html_path.read_text(encoding="utf-8")

    # The CLI report is the API report plus the wind-resource AEP sensitivity (#1615 step
    # B) and the tariff legal status (#1837), which only the CLI builds.
    cli_only = ("Wind Resource Sensitivity", "Tariff Basis and Legal Status")
    cli_h2s = _h2s(cli_html)
    for title in cli_only:
        assert any(h.startswith(title) for h in cli_h2s), title
    assert [h for h in cli_h2s if not h.startswith(cli_only)] == _h2s(api_html)
    for section in ("Sensitivity Tornado", "Morris Screening", "PAWN"):
        assert any(section in h for h in _h2s(cli_html)), section
    # The #1825 opt-in analytics sections (slices i to iv) are off by default.
    assert [s.section for s in out.sections_not_run] == [
        SECTION_CAPITAL_STRUCTURE,
        SECTION_LENDER_SENSITIVITIES,
        SECTION_COST_STORAGE,
        SECTION_CAPITAL_RISK,
        SECTION_WHAT_IF_LENDER_RISK,
    ]


def test_the_cli_report_runs_the_production_profile(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    seen: Dict[str, Any] = {}

    def _record(
        scenario: Mapping[str, Any], *, profile: Any
    ) -> ReportSensitivityBundle:
        seen["profile"] = profile.name
        return _bundle(scenario)

    emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "lender_report.html",
        capital_risk_not_run="not run: test",
        require_pdf=False,
        sensitivity_computer=_record,
    )
    assert seen["profile"] == "production_full"


def test_the_api_report_is_unchanged_without_a_not_run_list(api_case: Any) -> None:
    html = render_report_html(
        build_report_context_from_case(api_case, _bundle(api_case.scenario_config))
    )
    assert "Sections not run" not in html
    assert "sections-not-run" not in html


# ── sections not run ──────────────────────────────────────────────────────────


def test_every_section_left_out_is_listed_with_its_reason(
    api_case: Any, tmp_path: Path
) -> None:
    scenario = {
        k: v for k, v in dict(api_case.scenario_config).items() if k != "monte_carlo"
    }
    no_mc = tmp_path / "no_mc.yaml"
    no_mc.write_text(yaml.safe_dump(scenario), encoding="utf-8")
    no_mc_result = {
        **dict(api_case.run_result),
        "run_manifest": {
            **dict(api_case.run_result["run_manifest"]),
            "config_sha256": config_sha256(dict(lre.load_scenario_config(str(no_mc)))),
        },
    }
    out = emit_lender_report_from_pipeline(
        no_mc_result,
        no_mc,
        tmp_path / "lender_report.html",
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario, empty=True),
        capital_risk_builder=_not_called,
    )
    listed = {s.section: s.reason for s in out.sections_not_run}
    assert list(listed) == [
        SECTION_CAPITAL_STRUCTURE,
        SECTION_TORNADO,
        SECTION_AEP_RESOURCE,
        SECTION_MORRIS,
        SECTION_PAWN,
        SECTION_LENDER_SENSITIVITIES,
        SECTION_COST_STORAGE,
        SECTION_CAPITAL_RISK,
        SECTION_WHAT_IF_LENDER_RISK,
    ]
    assert "outcome: degraded" in listed[SECTION_TORNADO]
    assert "switched off" in listed[SECTION_CAPITAL_STRUCTURE]
    assert "switched off" in listed[SECTION_LENDER_SENSITIVITIES]
    assert "switched off" in listed[SECTION_COST_STORAGE]
    assert "switched off" in listed[SECTION_WHAT_IF_LENDER_RISK]
    # The scenario declares no Monte Carlo block, so neither screening nor the
    # capital-risk Monte Carlo has anything to sample (and the builder is never called).
    assert "monte_carlo.parameters" in listed[SECTION_MORRIS]
    assert "monte_carlo.parameters" in listed[SECTION_CAPITAL_RISK]
    assert "monte_carlo.weibull_uncertainty_pct" in listed[SECTION_AEP_RESOURCE]
    html = out.html_path.read_text(encoding="utf-8")
    block = html.split("<h3>Sections not run</h3>", 1)[1].split("</ul>", 1)[0]
    for section in listed:
        assert f"<strong>{section}</strong>" in block
    # Since #1818 the tornado heading stays, with a "not computed" line and no table.
    assert "Not computed." in html.split("<h2>Sensitivity Tornado</h2>", 1)[1]
    record = json.loads(json.dumps(out.as_dict()))
    assert [r["section"] for r in record["sections_not_run"]] == list(listed)


def test_the_report_carries_the_f5_notice(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "lender_report.html",
        capital_risk_not_run="not run: test",
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
    )
    html = out.html_path.read_text(encoding="utf-8")
    assert "Non-reliance notice:" in html
    assert "no quarterly CFADS or intra-year" in html


# ── the capital-risk section and the lender guards ────────────────────────────


@pytest.fixture()
def lender_run() -> Dict[str, Any]:
    """One strict lender-case pipeline run per test.

    Function-scoped on purpose (#2183). The run takes about 1 s, but each consuming
    test spends 35-50 s under CI coverage building the report. A module-scoped
    fixture made the hosted shard scheduler (``--hosted-scope-grouping``) and xdist
    ``loadscope`` pin all ten consumers to one worker, so this ~444 s block set the
    floor for the slowest shard.
    """
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    result: Dict[str, Any] = run_v14_pipeline(
        config=str(_LENDER_CFG), validation_mode="strict"
    )
    return result


# One deliberately sub-lender-grade (40-trial) capital-risk report per worker process.
# Building it takes ~6.5 s locally and far longer under CI coverage, and eight tests
# below only need a finished, read-only report to hand to the emitter. The fixture
# stays function-scoped so the hosted shard scheduler and xdist ``loadscope`` keep
# spreading these tests exactly as before (#2183); only the build is reused, and each
# test gets its own deep copy so no test can see another's mutation.
_SHARED_CAPITAL_RISK: Dict[str, CapitalRiskReport] = {}


@pytest.fixture()
def shared_capital_risk(tmp_path_factory: pytest.TempPathFactory) -> CapitalRiskReport:
    if "report" not in _SHARED_CAPITAL_RISK:
        _SHARED_CAPITAL_RISK["report"] = build_capital_risk_report_for_scenario(
            _LENDER_CFG,
            tmp_path_factory.mktemp("shared_capital_risk"),
            n_trials=40,
            min_trials=20,
        )
    report = copy.deepcopy(_SHARED_CAPITAL_RISK["report"])
    assert report.npv_distribution_png.is_file()
    return report


def test_the_report_runs_the_guarded_monte_carlo_when_none_is_shared(
    lender_run: Dict[str, Any], tmp_path: Path
) -> None:
    calls: Dict[str, Any] = {}

    def _builder(path: Any, out_dir: Path, **kwargs: Any) -> Any:
        calls.update(kwargs)
        # A deliberately sub-lender-grade smoke: the CLI path never lowers the floor.
        return build_capital_risk_report_for_scenario(
            path,
            out_dir,
            n_trials=40,
            min_trials=20,
            seed=kwargs["seed"],
            npv_metric=kwargs["npv_metric"],
        )

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_builder,
    )
    assert calls["n_trials"] == 2000  # the capital-risk emitter's lender default
    assert SECTION_CAPITAL_RISK not in {s.section for s in out.sections_not_run}
    html = out.html_path.read_text(encoding="utf-8")
    assert any("Capital Risk" in h for h in _h2s(html))
    assert (tmp_path / lre.LENDER_REPORT_FILES_DIR).is_dir()


def test_a_monte_carlo_that_fails_the_guards_is_listed_not_rendered(
    lender_run: Dict[str, Any], tmp_path: Path
) -> None:
    def _refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("capital-risk report needs >= 1000 trials")

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_refuse,
    )
    reason = {s.section: s.reason for s in out.sections_not_run}[SECTION_CAPITAL_RISK]
    assert "could not run under the lender guards" in reason
    assert "1000 trials" in reason
    assert not any(
        "Capital Risk" in h for h in _h2s(out.html_path.read_text(encoding="utf-8"))
    )


@pytest.mark.skipif(
    not os.environ.get("DUTCHBAY_EN206_CURVE_CSV"),
    reason="EN-206 curve is external_only in CI",
)
def test_a_shared_capital_risk_report_is_used_as_is(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    shared = shared_capital_risk
    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
    )
    # Only the opt-in #1825 sections (slices i to iv, off by default) are left out.
    assert [s.section for s in out.sections_not_run] == [
        SECTION_CAPITAL_STRUCTURE,
        SECTION_LENDER_SENSITIVITIES,
        SECTION_COST_STORAGE,
        SECTION_WHAT_IF_LENDER_RISK,
    ]
    html = out.html_path.read_text(encoding="utf-8")
    assert f"{shared.n_trials}" in html


def test_a_capital_structure_builder_failure_is_listed_not_raised(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1859 domain D-4: an opt-in section that raises never sinks the report."""
    shared = shared_capital_risk

    def _raises(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("breakdown mismatch")

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        capital_structure_builder=_raises,
    )
    listed = {s.section: s.reason for s in out.sections_not_run}
    assert listed[SECTION_CAPITAL_STRUCTURE] == (
        "not run: could not be built (RuntimeError: breakdown mismatch)"
    )
    assert out.html_path.exists()


def test_a_lender_sensitivities_builder_failure_is_listed_not_raised(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1825 slice ii: the opt-in sensitivities section never sinks the report either."""
    shared = shared_capital_risk

    def _raises(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("fx block malformed")

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        sensitivities_builder=_raises,
    )
    listed = {s.section: s.reason for s in out.sections_not_run}
    assert listed[SECTION_LENDER_SENSITIVITIES] == (
        "not run: could not be built (RuntimeError: fx block malformed)"
    )
    assert out.html_path.exists()


def test_a_cost_storage_builder_failure_is_listed_not_raised(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1825 slice iii: the opt-in cost and storage section never sinks the report."""
    shared = shared_capital_risk

    def _raises(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("capex block malformed")

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        cost_storage_builder=_raises,
    )
    listed = {s.section: s.reason for s in out.sections_not_run}
    assert listed[SECTION_COST_STORAGE] == (
        "not run: could not be built (RuntimeError: capex block malformed)"
    )
    assert out.html_path.exists()


def test_a_built_cost_storage_block_reaches_the_report(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1825 slice iii: switched on, the built section is rendered, not listed as not run."""
    from app.reports.cost_storage_section import CostStorageSettings
    from app.reports.report_model import CostStorageBlock, EstimateClassBand

    shared = shared_capital_risk
    seen: List[Any] = []
    block = CostStorageBlock(
        estimate_class=EstimateClassBand(
            estimate_class=3,
            low_pct=-15.0,
            high_pct=22.0,
            implied_sigma_pct=9.25,
            declared=True,
        ),
        parts_not_run=["LCOS: not run: the scenario has no battery"],
    )

    def _builder(path: Any, scenario: Any, result: Any, settings: Any) -> Any:
        seen.append((dict(result.get("kpis") or {}), settings))
        return block

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        cost_storage=CostStorageSettings(enabled=True),
        cost_storage_builder=_builder,
    )
    # The builder sees the run's own result, so the section sits beside the committed case.
    assert seen and seen[0][1].enabled is True
    assert seen[0][0] == dict(lender_run["kpis"])
    assert SECTION_COST_STORAGE not in {s.section for s in out.sections_not_run}
    html = out.html_path.read_text(encoding="utf-8")
    assert "<h2>Cost and Storage</h2>" in html
    assert "LCOS: not run: the scenario has no battery" in html


def test_a_what_if_lender_risk_builder_failure_is_listed_not_raised(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1825 slice iv: an unexpected builder failure never sinks the report."""
    shared = shared_capital_risk

    def _raises(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("what-if block malformed")

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        what_if_lender_risk_builder=_raises,
    )
    listed = {s.section: s.reason for s in out.sections_not_run}
    assert listed[SECTION_WHAT_IF_LENDER_RISK] == (
        "not run: could not be built (RuntimeError: what-if block malformed)"
    )
    assert out.html_path.exists()


def test_a_built_what_if_lender_risk_block_reaches_the_report(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1825 slice iv: switched on, the built section renders, not listed as not run."""
    from app.reports.report_model import (
        CasperCovenantSummary,
        CasperLenderRiskBlock,
        WhatIfLenderRiskBlock,
    )
    from app.reports.what_if_lender_risk_section import WhatIfLenderRiskSettings

    shared = shared_capital_risk
    block = WhatIfLenderRiskBlock(
        casper_lender_risk=CasperLenderRiskBlock(
            scenario="DutchBay Wind Farm",
            method="lhs sampling",
            n_trials=1000,
            seed=42,
            allow_toy_fallback=False,
            covenant=CasperCovenantSummary(
                dscr_floor=1.30,
                prob_breach=0.0,
                floor_pinned=True,
                worst_year_dscr_p95_downside=1.30,
                n_trials=1000,
                n_total_trials=1000,
                unavailable_trials=0,
            ),
        ),
        parts_not_run=["What-if cases (#1403): not run: test reason"],
    )

    def _builder(
        _path: Any, _scenario: Any, settings: Any, *, mc_result: Any = None
    ) -> Any:
        assert settings.enabled is True
        return block

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        what_if_lender_risk=WhatIfLenderRiskSettings(enabled=True),
        what_if_lender_risk_builder=_builder,
    )
    assert SECTION_WHAT_IF_LENDER_RISK not in {s.section for s in out.sections_not_run}
    html = out.html_path.read_text(encoding="utf-8")
    assert "<h2>What-If Cases &amp; Lender Risk</h2>" in html
    assert "What-if cases (#1403): not run: test reason" in html


def test_a_built_capital_structure_block_reaches_the_report(
    lender_run: Dict[str, Any],
    tmp_path: Path,
    shared_capital_risk: CapitalRiskReport,
) -> None:
    """#1859 assurance M25: switched on, the built section is rendered, not listed as not run."""
    from app.reports.capital_structure_section import CapitalStructureSettings
    from app.reports.report_model import CapitalStructureBlock, CapitalStructureSearch

    shared = shared_capital_risk
    seen: List[Any] = []
    block = CapitalStructureBlock(
        objective_key="equity_npv",
        covenants=["min_dscr_period >= 1.3 (constraints.min_dscr_covenant)"],
        covenant_keys=["min_dscr_period"],
        searches=[
            CapitalStructureSearch(
                kind="Gearing ceiling",
                searched="Financing_Terms.debt_ratio 30%-80%, 2 steps",
                candidates=[],
                n_evaluated=0,
                n_feasible=0,
            )
        ],
    )

    def _builder(path: Any, scenario: Any, settings: Any) -> Any:
        seen.append(settings)
        return block

    out = emit_lender_report_from_pipeline(
        lender_run,
        _LENDER_CFG,
        tmp_path / "lender_report.html",
        capital_risk=shared,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        capital_risk_builder=_not_called,
        capital_structure=CapitalStructureSettings(enabled=True),
        capital_structure_builder=_builder,
    )
    assert seen and seen[0].enabled is True
    assert SECTION_CAPITAL_STRUCTURE not in {s.section for s in out.sections_not_run}
    html = out.html_path.read_text(encoding="utf-8")
    assert "<h2>Capital Structure Screening</h2>" in html
    assert "Financing_Terms.debt_ratio 30%-80%, 2 steps" in html


# ── the DBPL print ────────────────────────────────────────────────────────────


def _furniture(**overrides: Any) -> DbplFurniture:
    fields: Dict[str, Any] = dict(
        document_id="DBAY-LR-TEST-20261121",
        version="v1",
        issue_date="2026-11-21",
        status="Draft",
        banner="A & B",
        title="Lender report",
        caveat=EXECUTIVE_WORKBOOK_F5_CAVEAT,
        control=(("Document ID", "DBAY-LR-TEST-20261121"),),
        revisions=({"rev": "P01", "date": "2026-11-21", "status": DOCUMENT_STATUS},),
    )
    fields.update(overrides)
    return DbplFurniture(**fields)


_SCREEN_HTML = (
    '<!DOCTYPE html><html lang="en"><head><title>t</title>'
    "<style>body { color: #1c2733; }</style></head><body>"
    '<h1>Title</h1><h2>Section</h2><h3>Sub</h3><table class="heatmap">'
    "<tr><td>x</td></tr></table><h2>Capital Risk</h2>"
    "<table><tr><td>y</td></tr></table></body></html>"
)


def test_dbpl_print_html_drops_the_screen_style_and_adds_house_classes() -> None:
    printed = to_dbpl_print_html(_SCREEN_HTML, _furniture())
    assert "#1c2733" not in printed
    assert ">Title</h1>" not in printed  # the base prints the title, once
    assert '<h1 class="dbpl-title">Lender report</h1>' in printed
    assert '<h2 class="dbpl-section">Section</h2>' in printed
    assert '<h3 class="dbpl-subsection">Sub</h3>' in printed
    assert '<table class="dbpl heatmap">' in printed
    assert '<table class="dbpl">' in printed
    assert '<div class="dbpl-banner">A &amp; B</div>' in printed
    # The running doc-line itself carries the document ID (DBPL-01 furniture), not only the
    # control table further down the page.
    assert (
        '<div class="dbpl-docline">DBAY-LR-TEST-20261121 | v1 | 2026-11-21 | Draft</div>'
        in printed
    )
    assert '<html lang="en">' in printed  # PDF/UA needs lang on <html>


def test_every_section_heading_carries_the_f5_caveat_band() -> None:
    printed = to_dbpl_print_html(_SCREEN_HTML, _furniture())
    body = printed.split('<h2 class="dbpl-section">Section</h2>', 1)[1]
    h2_count = len(re.findall(r"</h2>", body)) + 1
    bands = re.findall(r'</h2>\s*<div class="dbpl-caveat">', printed)
    assert len(bands) >= h2_count == 2
    assert (
        '<h2 class="dbpl-section">Capital Risk</h2>\n<div class="dbpl-caveat">'
        in printed
    )


def test_the_document_control_block_and_provenance_are_printed() -> None:
    printed = to_dbpl_print_html(
        _SCREEN_HTML, _furniture(provenance_lines=("DBPL print core 1", "pdf/ua-1"))
    )
    assert "Document control" in printed
    assert "Revision history" in printed
    assert DOCUMENT_STATUS in printed
    for role in ("Prepared", "Checked", "Reviewed", "Approved"):
        assert role in printed
    provenance = printed.split('<div class="dbpl-provenance">', 1)[1]
    assert "DBPL print core 1" in provenance and "pdf/ua-1" in provenance
    # The report body sits between the control block and the provenance.
    assert printed.index("Document control") < printed.index(">Section</h2>")
    assert printed.index(">Capital Risk</h2>") < printed.index(
        'class="dbpl-provenance"'
    )


def test_the_furniture_names_the_document_and_its_status(api_case: Any) -> None:
    context = build_report_context_from_case(
        api_case, _bundle(api_case.scenario_config)
    )
    furniture = dbpl_furniture_for(context)
    assert furniture.document_id.startswith("DBAY-LR-")
    assert furniture.caveat == EXECUTIVE_WORKBOOK_F5_CAVEAT
    labels = dict(furniture.control)
    assert labels["Document ID"] == furniture.document_id
    assert labels["Status / Reason for issue"] == DOCUMENT_STATUS
    assert [r["status"] for r in furniture.revisions] == [DOCUMENT_STATUS]
    assert furniture.document_id in furniture.table_source
    assert "run_full_pipeline_v14" in furniture.table_source


def test_every_table_carries_a_source_note_naming_its_section() -> None:
    printed = to_dbpl_print_html(
        _SCREEN_HTML, _furniture(table_source="DBAY-LR-TEST-20261121, model output")
    )
    body = printed.split('<h2 class="dbpl-section">Section</h2>', 1)[1]
    ends = [m.end() for m in re.finditer(r"</table>", body)]
    assert len(ends) == 2
    for end in ends:
        assert (
            body[end:]
            .lstrip()
            .startswith(
                '<div class="dbpl-tablenotes"><div class="dbpl-source">'
                '<span class="dbpl-label">Source:</span> DBAY-LR-TEST-20261121, model output'
            )
        )
    assert "model output; section: Sub.</div>" in body
    assert "model output; section: Capital Risk.</div>" in body


def test_a_heading_with_an_entity_is_escaped_once_in_its_source_note() -> None:
    html = _SCREEN_HTML.replace(
        "<h3>Sub</h3>",
        "<h3>Debt Structure &amp; DSCR Profile &mdash; Base &lt;case&gt;</h3>",
    )
    assert html != _SCREEN_HTML
    printed = to_dbpl_print_html(html, _furniture(table_source="DOC, model output"))
    notes = re.findall(r'<div class="dbpl-source">(.*?)</div>', printed)
    sub = [n for n in notes if "Debt Structure" in n]
    assert sub, notes
    for note in notes:
        # Escaped once: the browser shows the text, never a literal entity.
        shown = _html_unescape(note)
        assert not re.search(r"&(?:[a-zA-Z]+|#[0-9]+|#x[0-9a-fA-F]+);", shown), note
    assert _html_unescape(sub[0]).endswith(
        "section: Debt Structure & DSCR Profile \u2014 Base <case>."
    )


def test_numeric_cells_keep_their_right_alignment_in_print() -> None:
    html = _SCREEN_HTML.replace(
        "<td>y</td>", '<th class="num">h</th><td class="num warn">1.0</td>'
    )
    printed = to_dbpl_print_html(html, _furniture())
    assert '<th class="num dbpl-num">h</th>' in printed
    assert '<td class="num warn dbpl-num">1.0</td>' in printed
    assert "<td>x</td>" in printed  # a text cell is left alone


def test_dbpl_print_html_refuses_a_document_without_a_body() -> None:
    with pytest.raises(ValueError, match="no <body>"):
        to_dbpl_print_html("<html></html>", _furniture())


def test_the_pdf_is_printed_through_the_dbpl_core(
    api_case: Any,
    scenario_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.reports.dbpl as dbpl

    real_render = dbpl.render_dbpl_pdf
    printed: List[str] = []

    def _counting_render(html: str, **kwargs: Any) -> Any:
        printed.append(html)
        return real_render(html, **kwargs)

    monkeypatch.setattr(dbpl, "render_dbpl_pdf", _counting_render)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "lender_report.html",
        capital_risk_not_run="not run: test",
        require_pdf=True,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
    )
    assert out.pdf_path == tmp_path / "lender_report.pdf"
    assert out.pdf_path.read_bytes()[:5] == b"%PDF-"
    assert out.pdf_not_written is None
    assert any(line.startswith("DBPL print core") for line in out.pdf_provenance)
    assert any("pdf/ua-1" in line for line in out.pdf_provenance)
    # #2041: one print, not a throwaway first pass, and the stamped lines are the probe's.
    assert len(printed) == 1
    assert out.pdf_provenance == dbpl.dbpl_render_provenance()
    assert all(line in printed[0] for line in out.pdf_provenance)

    # DBPL-01 furniture, read back from the printed PDF's text.
    from pdfminer.high_level import extract_text

    text = " ".join(extract_text(str(out.pdf_path)).split())
    assert "Document control" in text
    assert "Revision history" in text
    assert "DBAY-LR-" in text
    assert "Status / Reason for issue" in text
    assert "DBPL print core" in text
    assert "pdf/ua-1" in text
    caveat_head = " ".join(EXECUTIVE_WORKBOOK_F5_CAVEAT.split())[:60]
    html_h2 = len(_h2s(out.html_path.read_text(encoding="utf-8")))
    # Headline caveat plus one band under every section heading.
    assert text.count(caveat_head) >= html_h2 + 1
    # DBPL-01: a documentary source under every table (the revision history has its own).
    html_tables = out.html_path.read_text(encoding="utf-8").count("</table>")
    match = re.search(r"DBAY-LR-[A-Z0-9-]+", text)
    assert match is not None
    assert text.count(f"Source: {match.group(0)}, model output") >= html_tables
    # No note prints a literal HTML entity (the heading text is escaped once).
    assert not re.search(r"&(?:amp|mdash|lt|gt|quot|#[0-9]+);", text)


def _missing_stack(*_args: Any, **_kwargs: Any) -> Any:
    raise DbplDependencyError("not installed: weasyprint")


def test_a_missing_print_stack_fails_loud_when_required(
    api_case: Any, scenario_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lre, "_render_pdf", _missing_stack)
    with pytest.raises(DbplDependencyError):
        emit_lender_report_from_pipeline(
            api_case.run_result,
            scenario_file,
            tmp_path / "lender_report.html",
            capital_risk_not_run="not run: test",
            require_pdf=True,
            sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
        )
    assert (tmp_path / "lender_report.html").is_file()
    assert not (tmp_path / "lender_report.pdf").exists()


def test_a_missing_print_stack_is_recorded_when_not_required(
    api_case: Any, scenario_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lre, "_render_pdf", _missing_stack)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "lender_report.html",
        capital_risk_not_run="not run: test",
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: _bundle(scenario),
    )
    assert out.pdf_path is None
    assert out.pdf_not_written is not None
    assert "weasyprint" in out.pdf_not_written
    assert out.as_dict()["pdf_not_written"] == out.pdf_not_written


# ── the CLI wiring ────────────────────────────────────────────────────────────


def _run_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Mapping[str, Any] | None = None,
    **overrides: Any,
) -> Dict[str, Any]:
    """Run the CLI with the finance engine and both Monte Carlo emitters stubbed."""
    import app.reports.capital_risk_emit as cr

    calls: Dict[str, Any] = {}
    sentinel = object()

    def _engine(*, config: Any, validation_mode: Any, validation_modules: Any) -> Any:
        return {"status": "success", "kpis": {"project_irr": 0.1}}

    def _capital_risk(result: Any, *args: Any, **kwargs: Any) -> Path:
        kwargs["on_report"](sentinel)
        return Path(str(args[-1]))

    def _lender(result: Any, *args: Any, **kwargs: Any) -> Any:
        calls.update(kwargs)
        return lre.LenderReportOutput(
            html_path=Path(str(args[-1])),
            pdf_path=None,
            pdf_not_written="stub",
            sections_not_run=(),
        )

    monkeypatch.setattr(rfp, "run_v14_pipeline", _engine)
    monkeypatch.setattr(cr, "emit_capital_risk_report_from_pipeline", _capital_risk)
    monkeypatch.setattr(lre, "emit_lender_report_from_pipeline", _lender)
    path = tmp_path / "scenario.yaml"
    if scenario is None:
        scenario = {
            "scenario_name": "t",
            "monte_carlo": {"parameters": [{"name": "capex", "low": 0.9, "high": 1.1}]},
        }
    path.write_text(yaml.safe_dump(dict(scenario)), encoding="utf-8")
    base: Dict[str, Any] = {
        "config": str(path),
        "validation_mode": "off",
        "validation_modules": None,
        "export_dir": str(tmp_path / "run"),
        "write_artifacts": True,
        "wind_assessment_json": None,
        "wind_auto_orchestrate": False,
        "solar_assessment_json": None,
        "emit_executive_workbook": False,
    }
    base.update(overrides)
    rfp.cli.__wrapped__(OmegaConf.create(base))
    calls["sentinel"] = sentinel
    return calls


def test_cli_hands_the_capital_risk_report_to_the_lender_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _run_cli(tmp_path, monkeypatch)
    out = json.loads(capsys.readouterr().out)
    assert calls["capital_risk"] is calls["sentinel"]
    assert calls["capital_risk_not_run"] is None
    assert calls["require_pdf"] is False  # under emit_all a missing stack is recorded
    assert out["emitters"]["emit_lender_report"] == {
        "status": "run",
        "source": "emit_all",
        "pdf_not_written": "stub",  # a PDF left unwritten is noted on the emitter entry
    }
    assert out["lender_report"]["html_path"].endswith("lender_report.html")


def test_cli_reuses_the_capital_risk_not_run_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _run_cli(tmp_path, monkeypatch, scenario={"scenario_name": "t"})
    out = json.loads(capsys.readouterr().out)
    cr_entry = out["emitters"]["emit_capital_risk_report"]
    assert cr_entry["status"] == "not_run"
    assert calls["capital_risk"] is None
    # The lender report does not attempt the Monte Carlo the run declined: it lists why.
    assert calls["capital_risk_not_run"] == f"not run: {cr_entry['reason']}"


def test_cli_switched_on_by_name_requires_the_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _run_cli(tmp_path, monkeypatch, emit_all=False, emit_lender_report=True)
    capsys.readouterr()
    assert calls["require_pdf"] is True
    assert calls["capital_risk"] is None  # the capital-risk emitter did not run


def test_cli_passes_the_capital_structure_settings_to_the_lender_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1859 review F-B: lender_report.capital_structure reaches the report unchanged."""
    calls = _run_cli(
        tmp_path,
        monkeypatch,
        lender_report={
            "capital_structure": {
                "enabled": True,
                "gearing_bounds": [0.4, 0.7],
                "gearing_steps": 4,
            }
        },
    )
    capsys.readouterr()
    settings = calls["capital_structure"]
    assert settings.enabled is True
    assert settings.gearing_bounds == (0.4, 0.7)
    assert settings.gearing_steps == 4


def test_cli_leaves_the_capital_structure_section_off_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _run_cli(tmp_path, monkeypatch)
    capsys.readouterr()
    assert calls["capital_structure"].enabled is False
    assert calls["what_if_lender_risk"].enabled is False


def test_cli_passes_the_what_if_lender_risk_settings_to_the_lender_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1825 slice iv: lender_report.what_if_lender_risk reaches the report."""
    calls = _run_cli(
        tmp_path,
        monkeypatch,
        lender_report={
            "what_if_lender_risk": {
                "enabled": True,
                "mc": {"trials": 1200, "seed": 77},
            }
        },
    )
    capsys.readouterr()
    settings = calls["what_if_lender_risk"]
    assert settings.enabled is True
    assert settings.mc_trials == 1200
    assert settings.mc_seed == 77


# ── a technology-neutral subtitle (A-4) ───────────────────────────────────────


@pytest.mark.parametrize(
    "scenario, expected",
    [
        (None, "Wind"),
        ({"wind_resource": {"weibull_a": 8.0}}, "Wind"),
        # #1844 domain D2: no technologies block is the engine's wind path.
        ({}, "Wind"),
        ({"project": {"technology": "wind"}}, "Wind"),
        ({"project": {"technology": "solar"}}, "Solar"),
        (
            {"generation": {"technologies": {"solar": {"capacity_factor": 0.2}}}},
            "Solar",
        ),
        (
            {"generation": {"technologies": {"bess_unit": {"type": "bess"}}}},
            "Battery Storage",
        ),
        (
            {
                "generation": {
                    "technologies": {
                        "wind": {"type": "wind"},
                        "battery": {"type": "bess"},
                        "wind_b": {"type": "wind"},
                    }
                }
            },
            "Wind + Battery Storage",
        ),
        ({"generation": {"technologies": {"run_of_river": {}}}}, "Run Of River"),
    ],
)
def test_the_subtitle_follows_the_scenario_technology(
    scenario: Any, expected: str
) -> None:
    subtitle = "Utility-Scale {technology} — Project-Finance Summary"
    assert technology_subtitle(subtitle, scenario) == (
        f"Utility-Scale {expected} — Project-Finance Summary"
    )
    assert technology_subtitle("Fixed subtitle", scenario) == "Fixed subtitle"


def test_the_wind_reports_keep_their_subtitle(api_case: Any) -> None:
    html = render_report_html(
        build_report_context_from_case(api_case, _bundle(api_case.scenario_config))
    )
    assert "Utility-Scale Wind — Project-Finance Summary" in html
    assert "{technology}" not in html


@pytest.mark.parametrize(
    "scenario_file",
    ["dutchbay_basecase_2025Q4.yaml", "dutchbay_lendercase_2025Q4.yaml"],
)
def test_the_dutchbay_wind_cases_read_wind(scenario_file: str) -> None:
    """#1844 domain D2: a committed wind case without a technologies block reads "Wind"."""
    import yaml

    path = Path(__file__).resolve().parents[2] / "scenarios" / scenario_file
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert technology_subtitle("{technology}", scenario) == "Wind"


def test_vis01_actual_lender_html_augmentation(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    """The live combined report emitter places admitted synthetic visuals before print."""
    from app.reports.visual_augmentation import canonical_json, sha

    origin = api_case.run_result["run_manifest"]
    policy = canonical_json(
        {
            "schema_version": "1.0",
            "policy_id": "synthetic-fixture",
            "config_sha256": origin["config_sha256"],
            "scenario_variant": scenario_file.stem,
            "scope": "synthetic fixture only",
            "audience": "private",
            "requests": [
                {
                    "document_id": "combined",
                    "section_id": "executive-fixture",
                    "volume": "executive",
                    "slot": "executive",
                    "diagrams": ["shared_infrastructure"],
                    "required": True,
                }
            ],
        }
    )
    (tmp_path / "policy.json").write_bytes(policy)
    bundle = _bundle(api_case.scenario_config)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "out" / "lender_report.html",
        capital_risk_not_run="not run: synthetic fixture",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: bundle,
        capital_risk_builder=_not_called,
        visual_emit_all=True,
        visual_settings={
            "enabled": None,
            "root": str(tmp_path),
            "policy_path": "policy.json",
            "policy_sha256": sha(policy),
        },
    )
    text = out.html_path.read_text()
    assert out.visuals is not None
    assert out.visuals["status"] == "completed"
    assert '<figure id="VIS-001"' in text
    assert "ILLUSTRATIVE ONLY" in text
    assert "<!--VIS-01:" not in text
    assert Path(out.visuals["manifest_path"]).is_file()
    assert out.visuals["placement_volumes"] == ["executive"]


def test_vis01_actual_lender_pdf_augmentation(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    """End-to-end VIS-01 lender report PDF emission renders charts and DBPL CSS rules."""
    import pymupdf

    from app.reports.visual_augmentation import canonical_json, sha

    css_text = (
        Path(__file__).resolve().parents[2]
        / "app"
        / "reports"
        / "dbpl"
        / "templates"
        / "dbpl.css"
    ).read_text(encoding="utf-8")
    assert ".vis01-figure" in css_text
    assert ".vis01-figure img" in css_text
    assert ".vis01-figure figcaption" in css_text
    assert "break-inside: avoid" in css_text

    origin = api_case.run_result["run_manifest"]
    policy = canonical_json(
        {
            "schema_version": "1.0",
            "policy_id": "synthetic-pdf-fixture",
            "config_sha256": origin["config_sha256"],
            "scenario_variant": scenario_file.stem,
            "scope": "synthetic pdf fixture only",
            "audience": "private",
            "requests": [
                {
                    "document_id": "combined",
                    "section_id": "returns-fixture",
                    "volume": "returns_risk",
                    "slot": "returns",
                    "charts": ["net_aep", "annual_dscr", "project_equity_irr"],
                    "required": True,
                }
            ],
        }
    )
    (tmp_path / "policy.json").write_bytes(policy)
    bundle = _bundle(api_case.scenario_config)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "out" / "lender_report.html",
        capital_risk_not_run="not run: synthetic fixture",
        generated_at=GENERATED_AT,
        require_pdf=True,
        sensitivity_computer=lambda scenario, *, profile: bundle,
        capital_risk_builder=_not_called,
        visual_emit_all=True,
        visual_settings={
            "enabled": True,
            "root": str(tmp_path),
            "policy_path": "policy.json",
            "policy_sha256": sha(policy),
        },
    )
    assert out.pdf_path is not None and out.pdf_path.is_file()
    pdf_bytes = out.pdf_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        pdf_text = "\n".join(page.get_text() for page in document)
    assert "Net AEP exceedance cases" in pdf_text
    assert "Published debt schedule DSCR profile" in pdf_text
    assert "Project and equity IRR" in pdf_text
    assert out.visuals is not None
    assert Path(out.visuals["manifest_path"]).is_file()


@pytest.mark.parametrize(
    "settings",
    [
        {"enabled": None, "root": "/synthetic/missing"},
        {
            "enabled": None,
            "root": "/synthetic",
            "policy_path": "policy.json",
            "policy_sha256": "invalid",
        },
    ],
)
def test_vis01_auto_invalid_policy_preserves_parent_report(
    api_case: Any, scenario_file: Path, tmp_path: Path, settings: dict[str, Any]
) -> None:
    """Optional invalid policy is a VIS failure, not a parent-report failure."""
    bundle = _bundle(api_case.scenario_config)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "out" / "report.html",
        capital_risk_not_run="synthetic fixture",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: bundle,
        capital_risk_builder=_not_called,
        visual_emit_all=True,
        visual_settings=settings,
    )
    assert out.visuals is not None and out.visuals["status"] == "failed"
    html = out.html_path.read_text()
    assert (
        "Executive Summary" in html
        and "VIS-01:" not in html
        and 'id="VIS-001"' not in html
    )


def test_vis01_explicit_invalid_policy_refused(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    from app.reports.visual_augmentation import VisualAugmentationError

    bundle = _bundle(api_case.scenario_config)
    path = tmp_path / "out" / "report.html"
    with pytest.raises(VisualAugmentationError, match="explicit VIS-01"):
        emit_lender_report_from_pipeline(
            api_case.run_result,
            scenario_file,
            path,
            capital_risk_not_run="synthetic fixture",
            generated_at=GENERATED_AT,
            require_pdf=False,
            sensitivity_computer=lambda scenario, *, profile: bundle,
            capital_risk_builder=_not_called,
            visual_emit_all=True,
            visual_settings={"enabled": True, "root": "/synthetic/missing"},
        )
    assert not path.exists()


def test_vis01_explicit_off_ignores_invalid_policy(
    api_case: Any, scenario_file: Path, tmp_path: Path
) -> None:
    bundle = _bundle(api_case.scenario_config)
    out = emit_lender_report_from_pipeline(
        api_case.run_result,
        scenario_file,
        tmp_path / "out" / "report.html",
        capital_risk_not_run="synthetic fixture",
        generated_at=GENERATED_AT,
        require_pdf=False,
        sensitivity_computer=lambda scenario, *, profile: bundle,
        capital_risk_builder=_not_called,
        visual_emit_all=True,
        visual_settings={
            "enabled": False,
            "root": "/synthetic/missing",
            "policy_sha256": "invalid",
        },
    )
    assert out.visuals is not None and out.visuals["status"] == "off"
    assert out.html_path.is_file()
