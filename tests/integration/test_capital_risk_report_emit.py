"""End-to-end: the #779 opt-in caller runs the CANONICAL MC and renders the capital-risk section.

#776 wired build_report_context to render a CapitalRiskBlock render-when-present, but nothing
supplied one in production, so the section never appeared for a lender. #779 adds the "separate
call" (app.reports.capital_risk_emit) that runs the canonical MC engine (LHS + Iman-Conover) with
monte_carlo.allow_toy_fallback forced false over a bounded n and renders a lender report carrying
the section.

These tests drive the REAL lender scenario through the canonical MC (the gate #776 could not have:
its render test fed a synthetic report). They assert the section renders with the actual MC
provenance (rank correlation — proving the canonical, correlated engine ran, not a toy), leaks no
server path, and that a scenario without sampled drivers fails loud (CESSPIT).

GWTF:
    - CESSPIT: the missing-parameters guard asserts a raise.
    - CCCDIR: consumes the canonical engine + the build_report_context gateway.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from app.reports import capital_risk_emit
from app.reports.capital_risk_emit import (
    LENDER_GRADE_MIN_TRIALS,
    build_capital_risk_report_for_scenario,
    emit_capital_risk_report_from_pipeline,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"

# Bounded trial count for a fast integration run: clears the engine's VaR/CVaR crash-floor (20)
# while keeping the per-trial full-evaluation cost low. Mirrors
# tests/integration/test_mc_canonical_scenario.py, which pins that this scenario runs 24 canonical
# trials with zero toy fallback. This is a deliberately SUB-lender-grade WIRING smoke — it is NOT a
# statistically adequate sample, so the tests below must explicitly lower ``min_trials`` past the
# LENDER_GRADE_MIN_TRIALS (1000) production floor (which a separate test pins is enforced).
_N_TRIALS = 24
_SEED = 42


def test_build_report_for_scenario_runs_the_canonical_mc(tmp_path: Path) -> None:
    """The report is built from the real canonical MC (correlated LHS), not a toy fallback."""
    pytest.importorskip("matplotlib")
    report = build_capital_risk_report_for_scenario(
        LENDER_SCENARIO, tmp_path, n_trials=_N_TRIALS, min_trials=_N_TRIALS, seed=_SEED
    )
    assert report.n_trials == _N_TRIALS
    assert report.scenario == LENDER_SCENARIO.stem
    # The method is derived from the canonical result's metadata: the lender scenario enables the
    # Iman-Conover correlation block, so a faithful provenance string names it. A toy/fallback run
    # (or a non-correlated engine) could not produce this — it is the proof the real MC ran.
    assert report.method == "lhs sampling, rank correlation"
    # The NPV-distribution PNG was written under the output dir.
    assert Path(report.npv_distribution_png).exists()


def test_emit_renders_capital_risk_section_through_real_mc(tmp_path: Path) -> None:
    """The full caller: finance run + canonical MC → a rendered report carrying the section."""
    pytest.importorskip("matplotlib")
    result = run_v14_pipeline(config=str(LENDER_SCENARIO), validation_mode="strict")
    assert isinstance(result, dict) and result.get("kpis")

    out_html = tmp_path / "capital_risk_report.html"
    written = emit_capital_risk_report_from_pipeline(
        result,
        LENDER_SCENARIO,
        out_html,
        n_trials=_N_TRIALS,
        min_trials=_N_TRIALS,  # sub-lender-grade wiring smoke (see module note)
        seed=_SEED,
        generated_at="2026-07-04T00:00:00+00:00",
    )
    assert written == out_html and out_html.exists()
    assert not list(tmp_path.glob("*.json"))

    html = out_html.read_text(encoding="utf-8")
    assert "Capital Risk — Monte-Carlo Distribution" in html
    assert f"over {_N_TRIALS} trials" in html
    assert "Covenant-breach probability" in html
    assert "Value at Risk" in html
    # The methodology string is the ACTUAL MC provenance (correlated canonical engine), not a
    # hardcoded claim — the strongest signal the lender-grade MC path really ran.
    assert "lhs sampling, rank correlation" in html
    # The NPV chart is embedded as a self-contained data URI — no absolute server path leaks.
    assert 'src="data:image/png;base64,' in html
    assert str(tmp_path) not in html
    # #1760 (domain review F-3): every capital-risk report carries the F-5 non-reliance notice
    # on its cover, once, ahead of the Important Notice, in the workbook's exact words.
    assert html.count(EXECUTIVE_WORKBOOK_F5_CAVEAT) == 1
    assert html.index(EXECUTIVE_WORKBOOK_F5_CAVEAT) < html.index("Important Notice")
    assert '<p class="f5-notice"><strong>F-5 non-reliance notice:</strong>' in html


def test_scenario_without_mc_parameters_fails_loud(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """CESSPIT: opting in on a scenario with no monte_carlo.parameters raises, not renders empty."""
    stub: Dict[str, Any] = {"monte_carlo": {"enabled": True}}  # no parameters list
    monkeypatch.setattr(capital_risk_emit, "load_scenario_config", lambda _p: stub)
    with pytest.raises(ValueError, match="monte_carlo.parameters"):
        # min_trials lowered so the floor guard does not mask the parameters guard under test.
        build_capital_risk_report_for_scenario(
            "no_mc.yaml", tmp_path, n_trials=_N_TRIALS, min_trials=_N_TRIALS
        )


def test_below_lender_grade_floor_fails_loud(tmp_path: Path) -> None:
    """CESSPIT: at the DEFAULT floor, a thin sample refuses to build a lender-grade report.

    Guards the sample-adequacy floor (LENDER_GRADE_MIN_TRIALS = 1000): with the default min_trials,
    a small n_trials must raise BEFORE running the (heavy) MC — so no lender ever sees a VaR/CVaR
    number computed off a statistically inadequate tail. Fast: it raises before any evaluation.
    """
    assert LENDER_GRADE_MIN_TRIALS >= 1000
    with pytest.raises(ValueError, match=r"lender-grade VaR/CVaR tail"):
        build_capital_risk_report_for_scenario(
            LENDER_SCENARIO, tmp_path, n_trials=LENDER_GRADE_MIN_TRIALS - 1
        )


def test_invalid_npv_metric_fails_fast_before_mc(tmp_path: Path) -> None:
    """CESSPIT pre-flight: a mistyped npv_metric raises BEFORE the bounded MC is wasted.

    The downstream renderer already guards the NPV_METRICS set, but only after the full run; this
    hoists the check so an operator misconfiguration fails immediately (fast, no evaluation).
    """
    with pytest.raises(ValueError, match=r"npv_metric must be one of"):
        build_capital_risk_report_for_scenario(
            LENDER_SCENARIO,
            tmp_path,
            n_trials=_N_TRIALS,
            min_trials=_N_TRIALS,
            npv_metric="ebitda_npv",  # not in NPV_METRICS
        )


def test_native_producer_receipt_binds_actual_mc_and_html(tmp_path: Path) -> None:
    import hashlib
    import json

    from analytics.contracts_v14 import MonteCarloResult
    from analytics.mc.report_population import cohort_content_id

    pytest.importorskip("matplotlib")
    result = run_v14_pipeline(config=str(LENDER_SCENARIO), validation_mode="strict")
    captured: list[MonteCarloResult] = []
    html = tmp_path / "capital_risk_report.html"
    receipt = tmp_path / "capital_risk_receipt.json"
    written = emit_capital_risk_report_from_pipeline(
        result,
        LENDER_SCENARIO,
        html,
        n_trials=_N_TRIALS,
        min_trials=_N_TRIALS,
        seed=_SEED,
        on_mc_result=captured.append,
        artifact_receipt_path=receipt,
    )
    assert written == html
    assert len(captured) == 1
    data = json.loads(receipt.read_bytes())
    assert data["cohort_content_id"] == cohort_content_id(captured[0])
    assert data["mc_seed"] == captured[0].metadata["seed"] == _SEED
    assert data["mc_engine_config_hash"] == captured[0].metadata["config_hash"]
    assert data["requested_trials"] == data["effective_trials"] == _N_TRIALS
    assert (
        data["resolved_run_identity"]["config_sha256"]
        == result["run_manifest"]["config_sha256"]
    )
    assert data["artifact"] == {
        "path": html.name,
        "size": html.stat().st_size,
        "sha256": hashlib.sha256(html.read_bytes()).hexdigest(),
    }
    assert EXECUTIVE_WORKBOOK_F5_CAVEAT in html.read_text()
    assert str(tmp_path) not in receipt.read_text()
    with pytest.raises(ValueError, match="fresh distinct"):
        emit_capital_risk_report_from_pipeline(
            result,
            LENDER_SCENARIO,
            html,
            artifact_receipt_path=receipt,
        )


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "wrong_config",
        "wrong_mode",
        "bool_seed",
        "existing_html",
        "existing_receipt",
    ],
)
def test_receipt_preflight_refuses_before_mc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.run_manifest import build_run_manifest
    from analytics.scenario_loader import load_scenario_config

    scenario = evaluated_scenario_config(load_scenario_config(str(LENDER_SCENARIO)))
    result = {
        "run_manifest": build_run_manifest(scenario, validation_mode="strict").as_dict()
    }
    html = tmp_path / "out.html"
    receipt = tmp_path / "receipt.json"
    if kind == "missing":
        result.clear()
    elif kind == "wrong_config":
        result["run_manifest"]["config_sha256"] = "0" * 64
    elif kind == "wrong_mode":
        result["run_manifest"]["validation_mode"] = "permissive"
    elif kind == "bool_seed":
        result["run_manifest"]["seed"] = True
    elif kind == "existing_html":
        html.write_bytes(b"prior")
    elif kind == "existing_receipt":
        receipt.write_bytes(b"prior")

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("MC must not run after failed receipt preflight")

    monkeypatch.setattr(
        capital_risk_emit, "build_capital_risk_report_for_scenario", forbidden
    )
    with pytest.raises(ValueError):
        emit_capital_risk_report_from_pipeline(
            result, LENDER_SCENARIO, html, artifact_receipt_path=receipt
        )
    assert (html.read_bytes() if html.exists() else None) == (
        b"prior" if kind == "existing_html" else None
    )
    assert (receipt.read_bytes() if receipt.exists() else None) == (
        b"prior" if kind == "existing_receipt" else None
    )


@pytest.mark.parametrize("mutation", ["cohort", "metadata", "seed"])
def test_receipt_rejects_callback_or_engine_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    from analytics.contracts_v14 import MonteCarloResult
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.mc.engine import _stable_config_hash
    from analytics.run_manifest import build_run_manifest
    from analytics.scenario_loader import load_scenario_config

    scenario = load_scenario_config(str(LENDER_SCENARIO))
    base = {
        **scenario,
        "monte_carlo": {**scenario["monte_carlo"], "allow_toy_fallback": False},
    }
    result = {
        "run_manifest": build_run_manifest(
            evaluated_scenario_config(scenario), validation_mode="strict"
        ).as_dict()
    }
    mc = MonteCarloResult(
        iterations=24,
        trials={"dscr_min": [1.5] * 24},
        metadata={
            "seed": 42 if mutation != "seed" else 43,
            "n_trials_requested": 24,
            "n_trials_effective": 24,
            "config_hash": _stable_config_hash(base),
            "allow_toy_fallback": False,
        },
    )
    monkeypatch.setattr(
        capital_risk_emit, "run_lender_grade_monte_carlo", lambda *a, **k: mc
    )

    def alter(value: MonteCarloResult) -> None:
        if mutation == "cohort":
            value.trials["dscr_min"][0] = 0.1
        elif mutation == "metadata":
            value.metadata["seed"] = 11

    html = tmp_path / "out.html"
    receipt = tmp_path / "receipt.json"
    with pytest.raises(ValueError, match="cohort|metadata"):
        emit_capital_risk_report_from_pipeline(
            result,
            LENDER_SCENARIO,
            html,
            n_trials=24,
            min_trials=24,
            seed=42,
            on_mc_result=alter,
            artifact_receipt_path=receipt,
        )
    assert not html.exists() and not receipt.exists()


def test_receipt_pair_refuses_partial_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = tmp_path / "out.html"
    receipt = tmp_path / "receipt.json"
    original = capital_risk_emit.os.fsync
    calls = 0

    def fail_second(fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic failure")
        original(fd)

    monkeypatch.setattr(capital_risk_emit.os, "fsync", fail_second)
    with pytest.raises(OSError, match="synthetic failure"):
        capital_risk_emit._publish_receipt_pair(html, receipt, b"html", b"receipt")
    assert not html.exists() and not receipt.exists()


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_trials": 0},
        {"min_trials": -1},
        {"n_trials": 0, "min_trials": 0},
        {"n_trials": 23, "min_trials": 24},
        {"min_trials": True},
        {"generated_at": "2026-12-04T12:00:00"},
        {"generated_at": ""},
        {"generated_at": "not a timestamp"},
        {"generated_at": 42},
    ],
)
def test_receipt_rejects_unusable_contract_before_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any]
) -> None:
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.run_manifest import build_run_manifest
    from analytics.scenario_loader import load_scenario_config

    scenario = evaluated_scenario_config(load_scenario_config(str(LENDER_SCENARIO)))
    result = {
        "run_manifest": build_run_manifest(scenario, validation_mode="strict").as_dict()
    }
    html = tmp_path / "out.html"
    receipt = tmp_path / "receipt.json"
    calls = []

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        calls.append(True)
        raise RuntimeError("engine reached with invalid receipt contract")

    monkeypatch.setattr(
        capital_risk_emit, "build_capital_risk_report_for_scenario", forbidden
    )
    kwargs = {"n_trials": 24, "min_trials": 24, "seed": 42, **overrides}
    with pytest.raises(ValueError):
        emit_capital_risk_report_from_pipeline(
            result, LENDER_SCENARIO, html, artifact_receipt_path=receipt, **kwargs
        )
    assert not calls and not list(tmp_path.iterdir())
