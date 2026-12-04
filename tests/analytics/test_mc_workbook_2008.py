"""The workbook consumes the shared cohort and discloses distinct estimators."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from openpyxl import load_workbook

from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.contracts_v14 import MonteCarloResult
from analytics.executive_workbook import (
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    build_executive_workbook,
)


def _emit(path: Path, **kwargs: Any) -> Path:
    frame = pd.DataFrame({"Metric": ["project_irr"], "Value": [0.1]})
    return build_executive_workbook(frame, frame, frame, frame, frame, path, **kwargs)


def _result() -> MonteCarloResult:
    return MonteCarloResult(
        iterations=5,
        trials={
            "project_irr": [0.1, None, 0.3, None, None],
            "dscr_min": [1.1, 1.4, 1.3, None, 1.5],
        },
        metadata={
            "trial_population": {
                "schema": "dutchbay.mc.trial_population.v1",
                "requested_count": 3,
                "effective_count": 5,
                "toy_count": 0,
                "nondegraded_count": 5,
                "failed_or_degraded_count": 0,
                "invalid_trial_count": 0,
                "partial_trial_count": 3,
            },
            "statistic_population_schema": "dutchbay.mc.statistic_population.v1",
            "statistic_population": {
                "project_irr": {
                    "mean_count": 2,
                    "percentile_population_count": 5,
                    "defined_toy_count": 0,
                    "percentile_basis": "excluded_trials_ranked_worst",
                    "percentile_direction": "raw",
                },
                "dscr_min": {
                    "mean_count": 4,
                    "percentile_population_count": 4,
                    "defined_toy_count": 0,
                    "percentile_basis": "defined_trials",
                    "percentile_direction": "raw",
                },
            },
            "fixed_debt_stress": {
                "status": "unavailable",
                "reason": "incomplete_coverage",
                "effective_trial_count": 5,
                "complete_coverage_count": 4,
                "breach_denominator_count": 4,
                "breach_probability": 0.0,
            },
        },
    )


def test_workbook_population_contract(tmp_path: Path) -> None:
    result = _result()
    wb = load_workbook(_emit(tmp_path / "mc.xlsx", mc_result=result, mc_dscr_floor=1.3))
    ws = wb["MC_Risk"]
    assert ws["A1"].value == EXECUTIVE_WORKBOOK_F5_CAVEAT
    records = [
        dict(zip([c.value for c in ws[4]], row, strict=True))
        for row in ws.iter_rows(min_row=5, values_only=True)
    ]
    rows = {r["metric"]: r for r in records}
    irr = rows["Project IRR"]
    assert irr["mean"] == pytest.approx(0.2)
    assert irr["P90"] is None
    assert irr["mean_count"] == 2
    assert irr["percentile_population_count"] == 5
    assert irr["percentile_direction"] == "exceedance"
    assert rows["Prob(DSCR < 1.30)"]["mean"] == pytest.approx(0.25)
    assert rows["Prob(DSCR < 1.30)"]["mean_count"] == 4
    pop = wb["MC_Population"]
    assert pop["A1"].value == EXECUTIVE_WORKBOOK_F5_CAVEAT
    facts = {(a, b): c for a, b, c in pop.iter_rows(min_row=5, values_only=True)}
    assert facts["Engine population", "trial_population.requested_count"] == 3
    assert facts["Engine population", "trial_population.effective_count"] == 5
    assert (
        facts[
            "Engine population", "statistic_population.project_irr.percentile_direction"
        ]
        == "raw"
    )
    assert (
        facts["Engine population", "fixed_debt_stress.breach_denominator_count"] is None
    )
    assert facts["Engine population", "fixed_debt_stress.breach_probability"] is None
    assert result.metadata["fixed_debt_stress"]["breach_probability"] == 0.0
    wb.close()


def test_absent_population_is_explicit_and_literal(tmp_path: Path) -> None:
    wb = load_workbook(_emit(tmp_path / "absent.xlsx", mc_not_run_reason="=not run"))
    assert wb["MC_Risk"]["B5"].value == "=not run"
    assert wb["MC_Risk"]["B5"].data_type == "s"
    wb.close()


def test_default_unchanged_and_invalid_population_rejected(tmp_path: Path) -> None:
    a = _emit(tmp_path / "a.xlsx")
    b = _emit(tmp_path / "b.xlsx", mc_result=None, mc_not_run_reason=None)
    assert a.read_bytes() == b.read_bytes()
    wb = load_workbook(a)
    assert "MC_Risk" not in wb.sheetnames
    wb.close()
    result = _result()
    result.metadata["trial_population"]["effective_count"] = 6
    with pytest.raises(ValueError, match="population disagrees"):
        _emit(tmp_path / "bad.xlsx", mc_result=result, mc_dscr_floor=1.3)


def test_capital_risk_without_cohort_is_refused(tmp_path: Path) -> None:
    # A report cannot silently be accepted when the MC result is unavailable.
    with pytest.raises(ValueError, match="matching Monte Carlo cohort"):
        _emit(
            tmp_path / "orphan-report.xlsx",
            mc_not_run_reason="capital risk emitter was not run",
            capital_risk=object(),
        )


def test_real_canonical_monte_carlo_feeds_existing_workbook(tmp_path: Path) -> None:
    """Use the real full v14 trial evaluator, not fabricated MonteCarloResult."""
    import logging

    import yaml

    from analytics.mc.engine import run_monte_carlo_analysis

    scenario = (
        Path(__file__).resolve().parents[2]
        / "scenarios/dutchbay_lendercase_2025Q4.yaml"
    )
    config = yaml.safe_load(scenario.read_text(encoding="utf-8"))
    assert config["monte_carlo"]["allow_toy_fallback"] is False
    # This verifies source-independent real-MC routing, not lender tail precision.
    config["monte_carlo"]["fixed_debt_stress"] = False
    logging.disable(logging.WARNING)
    try:
        result = run_monte_carlo_analysis(base_config=config, n_trials=4, seed=2127)
    finally:
        logging.disable(logging.NOTSET)

    assert result.failed_iterations == 0
    assert result.metadata["toy_fallback_count"] == 0
    assert result.metadata["trial_population"]["effective_count"] == result.iterations
    wb = load_workbook(
        _emit(tmp_path / "real-mc.xlsx", mc_result=result, mc_dscr_floor=1.3)
    )
    try:
        assert {"MC_Risk", "MC_Population"} <= set(wb.sheetnames)
        facts = {
            (section, field): value
            for section, field, value in wb["MC_Population"].iter_rows(
                min_row=5, values_only=True
            )
        }
        assert facts[("Engine population", "trial_population.effective_count")] == 4
        assert facts[("Run", "source")] == "shared_canonical_mc_result"
        assert facts[("Run", "iterations")] == result.iterations
    finally:
        wb.close()


def _paired_result() -> MonteCarloResult:
    # Synthetic full metric cohort: 12/60 DSCR breaches and 20 missing IRRs.
    trials: dict[str, list[float | None]] = {
        "project_irr": [None] * 20 + [0.1] * 40,
        "equity_irr": [0.15] * 60,
        "project_npv": [10.0] * 60,
        "equity_npv": [5.0] * 60,
        "dscr_min": [1.1 if i < 12 else 1.5 for i in range(60)],
        "llcr": [1.6] * 60,
        "plcr": [1.7] * 60,
    }
    return MonteCarloResult(iterations=60, trials=trials)


def _paired_report(result: MonteCarloResult, path: Path) -> CapitalRiskReport:
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )
    from analytics.core.risk_metrics import RiskConfig

    return build_capital_risk_report_from_mc_result(
        result,
        path,
        risk_config=RiskConfig(
            confidence_level=0.95,
            target_return=0.14,
            min_dscr=1.3,
            min_llcr=1.3,
            min_plcr=1.3,
        ),
    )


def test_unbound_report_refuses_before_output(tmp_path: Path) -> None:
    from dataclasses import replace

    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    report = replace(report, cohort_content_id=None)
    target = tmp_path / "must-not-exist.xlsx"
    with pytest.raises(ValueError, match="cohort content|cohort-content"):
        _emit(target, mc_result=result, mc_dscr_floor=1.3, capital_risk=report)
    assert not target.exists()
    target.write_bytes(b"existing workbook sentinel")
    with pytest.raises(ValueError, match="cohort content|cohort-content"):
        _emit(target, mc_result=result, mc_dscr_floor=1.3, capital_risk=report)
    assert target.read_bytes() == b"existing workbook sentinel"


@pytest.mark.parametrize(
    "change", ["substitution", "permutation", "null_position", "extra_metric"]
)
def test_paired_workbook_content_contract(tmp_path: Path, change: str) -> None:
    import copy

    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    good = _emit(
        tmp_path / "good.xlsx", mc_result=result, mc_dscr_floor=1.3, capital_risk=report
    )
    data = good.read_bytes()
    same = _emit(
        tmp_path / "same.xlsx",
        mc_result=copy.deepcopy(result),
        mc_dscr_floor=1.3,
        capital_risk=report,
    )
    assert same.read_bytes() == data
    wb = load_workbook(good, data_only=True)
    facts = {
        (a, b): c
        for a, b, c in wb["MC_Population"].iter_rows(min_row=5, values_only=True)
    }
    assert facts["Run", "cohort_content_id"] == report.cohort_content_id
    ws = wb["MC_Risk"]
    headers = [c.value for c in ws[4]]
    rows = {
        row[0]: dict(zip(headers, row, strict=True))
        for row in ws.iter_rows(min_row=5, values_only=True)
    }
    assert rows["Prob(DSCR < 1.30)"]["mean"] == pytest.approx(0.2)
    wb.close()
    hostile = copy.deepcopy(result)
    if change == "substitution":
        hostile.trials["dscr_min"] = [1.5] * 60
    elif change == "permutation":
        hostile.trials["dscr_min"].reverse()
    elif change == "null_position":
        hostile.trials["project_irr"][0], hostile.trials["project_irr"][-1] = (
            hostile.trials["project_irr"][-1],
            hostile.trials["project_irr"][0],
        )
    else:
        hostile.trials["new_metric"] = [1.0] * 60
    target = tmp_path / "hostile.xlsx"
    for path in (target, good):
        with pytest.raises(ValueError, match="cohort content"):
            _emit(path, mc_result=hostile, mc_dscr_floor=1.3, capital_risk=report)
    assert not target.exists()
    assert good.read_bytes() == data


@pytest.mark.parametrize("floor", [1.0, 1.5, None, True, float("nan")])
def test_paired_workbook_refuses_different_or_invalid_floor_before_output(
    tmp_path: Path,
    floor: Any,
) -> None:
    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    assert (
        report.tail_report.covenant_breaches.dscr_breach_probability
        == pytest.approx(0.2)
    )
    target = tmp_path / "wrong-floor.xlsx"
    with pytest.raises(ValueError, match="covenant floor"):
        _emit(target, mc_result=result, mc_dscr_floor=floor, capital_risk=report)
    assert not target.exists()
    target.write_bytes(b"valid existing workbook sentinel")
    with pytest.raises(ValueError, match="covenant floor"):
        _emit(target, mc_result=result, mc_dscr_floor=floor, capital_risk=report)
    assert target.read_bytes() == b"valid existing workbook sentinel"


def test_paired_workbook_refuses_inconsistent_breach_probability_before_output(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    altered = report.tail_report.covenant_breaches.model_copy(
        update={"dscr_breach_probability": 0.0}
    )
    report = replace(
        report,
        tail_report=report.tail_report.model_copy(
            update={"covenant_breaches": altered}
        ),
    )
    target = tmp_path / "wrong-breach.xlsx"
    with pytest.raises(ValueError, match="breach probability"):
        _emit(target, mc_result=result, mc_dscr_floor=1.3, capital_risk=report)
    assert not target.exists()
    target.write_bytes(b"valid existing workbook sentinel")
    with pytest.raises(ValueError, match="breach probability"):
        _emit(target, mc_result=result, mc_dscr_floor=1.3, capital_risk=report)
    assert target.read_bytes() == b"valid existing workbook sentinel"


def test_paired_workbook_uses_same_noise_tolerant_covenant_estimator(
    tmp_path: Path,
) -> None:
    result = _paired_result()
    result.trials["dscr_min"] = [1.3 - 1e-12 if i < 12 else 1.5 for i in range(60)]
    report = _paired_report(result, tmp_path / "risk")
    assert report.tail_report.covenant_breaches.dscr_breach_probability == 0.0
    out = _emit(
        tmp_path / "noise.xlsx",
        mc_result=result,
        mc_dscr_floor=1.3,
        capital_risk=report,
    )
    wb = load_workbook(out, data_only=True)
    try:
        ws = wb["MC_Risk"]
        headers = [c.value for c in ws[4]]
        rows = {
            row[0]: dict(zip(headers, row, strict=True))
            for row in ws.iter_rows(min_row=5, values_only=True)
        }
        assert rows["Prob(DSCR < 1.30)"]["mean"] == 0.0
    finally:
        wb.close()


@pytest.mark.parametrize(
    "change",
    [
        "toy",
        "duplicate_store",
        "boolean",
        "length",
        "floor",
        "blank_reason",
        "both",
        "duplicate_path",
        "bad_scalar",
    ],
)
def test_all_mc_rejections_preserve_destination(tmp_path: Path, change: str) -> None:
    from datetime import datetime

    result = _result()
    # Valid, non-toy v1 fixture for the individual hostile control.
    result.metadata["trial_population"].update(
        toy_count=0,
        nondegraded_count=5,
        failed_or_degraded_count=0,
        invalid_trial_count=0,
        partial_trial_count=3,
    )
    result.metadata["statistic_population"]["project_irr"]["defined_toy_count"] = 0
    kwargs: dict[str, Any] = {"mc_result": result, "mc_dscr_floor": 1.3}
    if change == "toy":
        result.metadata["trial_population"]["toy_count"] = 1
    elif change == "duplicate_store":
        result.metadata["trials"] = {"dscr_min": [1.5] * 5}
    elif change == "boolean":
        result.trials["dscr_min"][0] = False
    elif change == "length":
        result.metadata["trial_population"]["effective_count"] = 6
    elif change == "floor":
        kwargs["mc_dscr_floor"] = float("nan")
    elif change == "blank_reason":
        kwargs = {"mc_not_run_reason": " "}
    elif change == "both":
        kwargs["mc_not_run_reason"] = "not run"
    elif change == "duplicate_path":
        result.metadata["metric_coverage"] = {"a.b": 1, "a": {"b": 2}}
    elif change == "bad_scalar":
        result.metadata["seed"] = datetime(2026, 1, 1)
    target = tmp_path / "bad.xlsx"
    with pytest.raises(ValueError):
        _emit(target, **kwargs)
    assert not target.exists()
    target.write_bytes(b"prior good workbook")
    with pytest.raises(ValueError):
        _emit(target, **kwargs)
    assert target.read_bytes() == b"prior good workbook"
    assert list(tmp_path.iterdir()) == [target]


def test_workbook_normalization_failure_preserves_prior_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import analytics.executive_workbook as module

    target = tmp_path / "prior.xlsx"
    target.write_bytes(b"prior good workbook")

    def fail(path: Path) -> None:
        assert path.is_file()
        raise RuntimeError("normalizer failed")

    monkeypatch.setattr(module, "normalize_xlsx_reproducible", fail)
    with pytest.raises(RuntimeError, match="normalizer failed"):
        _emit(target)
    assert target.read_bytes() == b"prior good workbook"
    assert list(tmp_path.iterdir()) == [target]
