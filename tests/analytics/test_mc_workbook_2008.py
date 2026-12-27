"""The workbook consumes the shared cohort and discloses distinct estimators."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from openpyxl import load_workbook

from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.contracts_v14 import MonteCarloResult
from analytics.core.risk_metrics import RiskConfig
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


_PAIRED_RISK = RiskConfig(
    confidence_level=0.95,
    target_return=0.14,
    min_dscr=1.3,
    min_llcr=1.3,
    min_plcr=1.3,
)


def _paired_report(
    result: MonteCarloResult, path: Path, risk_config: RiskConfig = _PAIRED_RISK
) -> CapitalRiskReport:
    from analytics.capital_risk_layer_v14 import (
        build_capital_risk_report_from_mc_result,
    )

    return build_capital_risk_report_from_mc_result(
        result, path, risk_config=risk_config
    )


def test_unbound_report_refuses_before_output(tmp_path: Path) -> None:
    from dataclasses import replace

    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    report = replace(report, cohort_content_id=None)
    target = tmp_path / "must-not-exist.xlsx"
    with pytest.raises(ValueError, match="cohort content|cohort-content"):
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=1.3,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
    assert not target.exists()
    target.write_bytes(b"existing workbook sentinel")
    with pytest.raises(ValueError, match="cohort content|cohort-content"):
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=1.3,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
    assert target.read_bytes() == b"existing workbook sentinel"


@pytest.mark.parametrize(
    "change", ["substitution", "permutation", "null_position", "extra_metric"]
)
def test_paired_workbook_content_contract(tmp_path: Path, change: str) -> None:
    import copy

    result = _paired_result()
    report = _paired_report(result, tmp_path / "risk")
    good = _emit(
        tmp_path / "good.xlsx",
        mc_result=result,
        mc_dscr_floor=1.3,
        capital_risk=report,
        mc_risk_config=_PAIRED_RISK,
    )
    data = good.read_bytes()
    same = _emit(
        tmp_path / "same.xlsx",
        mc_result=copy.deepcopy(result),
        mc_dscr_floor=1.3,
        capital_risk=report,
        mc_risk_config=_PAIRED_RISK,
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
            _emit(
                path,
                mc_result=hostile,
                mc_dscr_floor=1.3,
                capital_risk=report,
                mc_risk_config=_PAIRED_RISK,
            )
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
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=floor,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
    assert not target.exists()
    target.write_bytes(b"valid existing workbook sentinel")
    with pytest.raises(ValueError, match="covenant floor"):
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=floor,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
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
    with pytest.raises(ValueError, match="dscr_breach_probability"):
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=1.3,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
    assert not target.exists()
    target.write_bytes(b"valid existing workbook sentinel")
    with pytest.raises(ValueError, match="dscr_breach_probability"):
        _emit(
            target,
            mc_result=result,
            mc_dscr_floor=1.3,
            capital_risk=report,
            mc_risk_config=_PAIRED_RISK,
        )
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
        mc_risk_config=_PAIRED_RISK,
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


# --- WB-01: the workbook re-derives the capital-risk tail from the shared cohort ---
#
# Every expected number below is hand-computed from the trial arrays of the 40-trial
# control (count / 40, arithmetic-sequence means and standard deviations, and numpy's
# default linear percentile at position p/100 * (n - 1)); none is read back from the
# code under test.

_WB01_RISK = RiskConfig(
    confidence_level=0.95,
    target_return=0.14,
    min_dscr=1.3,
    min_llcr=1.3,
    min_plcr=1.2,
)
_TAIL = "Capital-risk report tail (defined-only)"
_COVERAGE = "Capital-risk report IRR coverage"


def _wb01_result() -> MonteCarloResult:
    """40 trials; distinct DSCR, LLCR and PLCR adverse groups; 10 undefined project IRRs.

    - dscr_min: trials 0-3 at 1.1 (< 1.3), the rest 1.5 -> P(breach) 4/40 = 0.1
    - llcr: trials 10-19 at 1.2 (< 1.3), the rest 1.6 -> 10/40 = 0.25
    - plcr: trials 30-34 at 1.1 (< 1.2), the rest 1.7 -> 5/40 = 0.125
    - project_irr: trials 0-9 undefined; trials 10-39 are 0.01 .. 0.30
    - equity_irr: 0.01 .. 0.40; equity_npv: 1 .. 40; project_npv: 2 .. 80
    """
    n = 40
    trials: dict[str, list[float | None]] = {
        "project_irr": [None if i < 10 else (i - 9) / 100 for i in range(n)],
        "equity_irr": [(i + 1) / 100 for i in range(n)],
        "project_npv": [2.0 * (i + 1) for i in range(n)],
        "equity_npv": [float(i + 1) for i in range(n)],
        "dscr_min": [1.1 if i < 4 else 1.5 for i in range(n)],
        "llcr": [1.2 if 10 <= i < 20 else 1.6 for i in range(n)],
        "plcr": [1.1 if 30 <= i < 35 else 1.7 for i in range(n)],
    }
    return MonteCarloResult(iterations=n, trials=trials)


def _wb01_emit(
    path: Path,
    result: MonteCarloResult,
    report: Any,
    risk_config: Any = _WB01_RISK,
) -> Path:
    return _emit(
        path,
        mc_result=result,
        mc_dscr_floor=1.3,
        capital_risk=report,
        mc_risk_config=risk_config,
    )


def _facts(path: Path) -> dict[tuple[str, str], Any]:
    wb = load_workbook(path, data_only=True)
    try:
        return {
            (a, b): c
            for a, b, c in wb["MC_Population"].iter_rows(min_row=5, values_only=True)
        }
    finally:
        wb.close()


def _with_tail_field(report: CapitalRiskReport, path: str, value: Any) -> Any:
    """Copy ``report`` with one nested tail field replaced (no validation)."""
    from dataclasses import replace

    def rebuild(obj: Any, parts: list[str]) -> Any:
        if len(parts) == 1:
            return obj.model_copy(update={parts[0]: value})
        return obj.model_copy(
            update={parts[0]: rebuild(getattr(obj, parts[0]), parts[1:])}
        )

    return replace(report, tail_report=rebuild(report.tail_report, path.split(".")))


def test_wb01_control_exports_canonical_covenant_and_coverage(tmp_path: Path) -> None:
    result = _wb01_result()
    report = _paired_report(result, tmp_path / "risk", _WB01_RISK)
    facts = _facts(_wb01_emit(tmp_path / "out" / "wb01.xlsx", result, report))

    def tail(field: str) -> Any:
        return facts[_TAIL, field]

    # Thresholds are the authoritative config's, one per covenant.
    assert tail("covenant_breaches.thresholds.min_dscr") == 1.3
    assert tail("covenant_breaches.thresholds.min_llcr") == 1.3
    assert tail("covenant_breaches.thresholds.min_plcr") == 1.2
    # Breach probabilities: adverse count / all 40 trials.
    assert tail("covenant_breaches.dscr_breach_probability") == 4 / 40
    assert tail("covenant_breaches.llcr_breach_probability") == 0.25
    assert tail("covenant_breaches.plcr_breach_probability") == 0.125
    # Means over all 40 trials.
    assert tail("covenant_breaches.dscr_min_mean") == pytest.approx(
        (4 * 1.1 + 36 * 1.5) / 40, rel=1e-12
    )
    assert tail("covenant_breaches.llcr_min_mean") == pytest.approx(1.5, rel=1e-12)
    assert tail("covenant_breaches.plcr_min_mean") == pytest.approx(1.625, rel=1e-12)

    # Project IRR coverage: 30 of 40 defined (WB-01 exported 40).
    assert facts[_COVERAGE, "project_irr.total_count"] == 40
    assert facts[_COVERAGE, "project_irr.defined_count"] == 30
    assert facts[_COVERAGE, "project_irr.excluded_count"] == 10
    assert facts[_COVERAGE, "project_irr.note"].startswith(
        "10 of 40 trials have no defined project_irr"
    )
    assert facts[_COVERAGE, "equity_irr.defined_count"] == 40
    assert facts[_COVERAGE, "equity_irr.excluded_count"] == 0
    assert facts[_COVERAGE, "equity_irr.note"] is None

    # MC_Risk DSCR row (separate CASPER estimator) agrees: 4/40.
    wb = load_workbook(tmp_path / "out" / "wb01.xlsx", data_only=True)
    try:
        ws = wb["MC_Risk"]
        headers = [c.value for c in ws[4]]
        rows = {
            row[0]: dict(zip(headers, row, strict=True))
            for row in ws.iter_rows(min_row=5, values_only=True)
        }
        assert rows["Prob(DSCR < 1.30)"]["mean"] == pytest.approx(0.1)
    finally:
        wb.close()


def test_wb01_irr_npv_tail_statistics_match_hand_oracles(tmp_path: Path) -> None:
    import math

    result = _wb01_result()
    report = _paired_report(result, tmp_path / "risk", _WB01_RISK)
    facts = _facts(_wb01_emit(tmp_path / "out" / "tail.xlsx", result, report))

    def tail(field: str) -> Any:
        return facts[_TAIL, field]

    approx = {"rel": 1e-12, "abs": 1e-15}
    # Project IRR: defined-only, 30 values 0.01 .. 0.30.
    assert tail("project_irr.var_cvar.population_count") == 30
    # VaR index = max(1, int(0.05 * 30)) = 1 -> sorted[0] = 0.01 (1st order statistic); CVaR = mean(0.01).
    assert tail("project_irr.var_cvar.tail_count") == 1
    assert tail("project_irr.var_cvar.var") == pytest.approx(0.01, **approx)
    assert tail("project_irr.var_cvar.cvar") == pytest.approx(0.01, **approx)
    assert tail("project_irr.mean") == pytest.approx(0.155, **approx)
    assert tail("project_irr.min") == pytest.approx(0.01, **approx)
    assert tail("project_irr.max") == pytest.approx(0.30, **approx)
    assert tail("project_irr.std") == pytest.approx(
        0.01 * math.sqrt((30**2 - 1) / 12), **approx
    )
    # Percentile position p/100 * 29 over 0.01 .. 0.30.
    for key, expected in (
        ("p10", 0.039),
        ("p25", 0.0825),
        ("p50", 0.155),
        ("p75", 0.2275),
        ("p90", 0.271),
    ):
        assert tail(f"project_irr.percentiles.{key}") == pytest.approx(
            expected, **approx
        ), key
    assert tail("project_irr.downside") is None

    # Equity IRR: all 40 defined, 0.01 .. 0.40, target 0.14.
    assert tail("equity_irr.var_cvar.population_count") == 40
    assert tail("equity_irr.var_cvar.tail_count") == 2
    assert tail("equity_irr.var_cvar.var") == pytest.approx(0.02, **approx)
    assert tail("equity_irr.var_cvar.cvar") == pytest.approx(0.015, **approx)
    assert tail("equity_irr.mean") == pytest.approx(0.205, **approx)
    assert tail("equity_irr.percentiles.p10") == pytest.approx(0.049, **approx)
    assert tail("equity_irr.percentiles.p90") == pytest.approx(0.361, **approx)
    # Downside: 0.01 .. 0.13 lie below 0.14 -> 13 shortfalls (-0.13 .. -0.01), target semi-dev 0.01*sqrt(819/40).
    assert tail("equity_irr.downside.returns_below_target") == 13
    assert tail("equity_irr.downside.probability_below_target") == 13 / 40
    assert tail("equity_irr.downside.downside_deviation") == pytest.approx(
        0.01 * math.sqrt(819 / 40), **approx
    )
    assert tail("equity_irr.downside.sortino_ratio") == pytest.approx(
        (0.205 - 0.14) / (0.01 * math.sqrt(819 / 40)), rel=1e-9
    )
    assert tail("probability_below_hurdle") == 13 / 40
    assert tail("target_equity_irr") == 0.14

    # NPVs: complete cohorts 1 .. 40 and 2 .. 80.
    assert tail("equity_npv.var_cvar.var") == 2.0
    assert tail("equity_npv.var_cvar.cvar") == 1.5
    assert tail("equity_npv.mean") == pytest.approx(20.5, **approx)
    assert tail("equity_npv.percentiles.p10") == pytest.approx(4.9, **approx)
    assert tail("equity_npv.percentiles.p50") == pytest.approx(20.5, **approx)
    assert tail("equity_npv.percentiles.p90") == pytest.approx(36.1, **approx)
    assert tail("project_npv.var_cvar.var") == 4.0
    assert tail("project_npv.var_cvar.cvar") == 3.0
    assert tail("project_npv.mean") == pytest.approx(41.0, **approx)
    assert tail("project_npv.var_cvar.population_count") == 40


def test_wb01_irr_tail_is_defined_only_not_ranked_worst(tmp_path: Path) -> None:
    result = _wb01_result()
    report = _paired_report(result, tmp_path / "risk", _WB01_RISK)
    facts = _facts(_wb01_emit(tmp_path / "out" / "ranked.xlsx", result, report))
    # Ranked-worst over 40 (10 undefined ranked below every defined IRR) would put the
    # median at position 19.5 -> defined values 9 and 10 -> (0.10 + 0.11) / 2 = 0.105,
    # and VaR at sorted[int(0.05 * 40) - 1 = 1], an undefined trial. Defined-only over 30:
    # median 0.155, VaR 0.01 over a population of 30.
    p50 = facts[_TAIL, "project_irr.percentiles.p50"]
    assert p50 == pytest.approx(0.155, rel=1e-12)
    assert p50 != pytest.approx(0.105, rel=1e-6)
    assert facts[_TAIL, "project_irr.var_cvar.population_count"] == 30
    # The engine's own raw summary is a separate section with its own basis.
    assert not any(
        section == _TAIL and field.startswith("statistic_population")
        for section, field in facts
    )


def test_wb01_reproduction_is_refused_before_output(tmp_path: Path) -> None:
    """The WB-01 report (non-binding LLCR/PLCR floors, IRR count 40) is refused."""
    from dataclasses import replace

    result = _wb01_result()
    stale = _paired_report(
        result,
        tmp_path / "risk",
        _WB01_RISK.model_copy(update={"min_llcr": 1.0, "min_plcr": 1.0}),
    )
    assert stale.tail_report.covenant_breaches.llcr_breach_probability == 0.0
    assert stale.tail_report.covenant_breaches.plcr_breach_probability == 0.0
    coverage = {k: dict(v) for k, v in stale.irr_coverage.items()}
    coverage["project_irr"].update(defined_count=40, excluded_count=0, note=None)
    stale = replace(stale, irr_coverage=coverage)
    out = tmp_path / "out"
    out.mkdir()
    target = out / "wb01.xlsx"
    with pytest.raises(ValueError, match="min_llcr|llcr_breach_probability"):
        _wb01_emit(target, result, stale)
    assert list(out.iterdir()) == []


def test_documented_int_float_equivalence_exports_canonical_types(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    result = _wb01_result()
    report = _paired_report(result, tmp_path / "risk", _WB01_RISK)
    coverage = {
        metric: {k: float(v) if isinstance(v, int) else v for k, v in facts_.items()}
        for metric, facts_ in report.irr_coverage.items()
    }
    report = replace(report, irr_coverage=coverage)
    facts = _facts(_wb01_emit(tmp_path / "out" / "eq.xlsx", result, report))
    assert facts[_COVERAGE, "project_irr.defined_count"] == 30
    assert type(facts[_COVERAGE, "project_irr.defined_count"]) is int


def _tamper(change: str, report: CapitalRiskReport) -> tuple[Any, Any]:
    """Return (report, risk_config) for one hostile control."""
    from dataclasses import replace

    coverage = {k: dict(v) for k, v in report.irr_coverage.items()}
    config: Any = _WB01_RISK
    if change == "tampered_llcr":
        report = _with_tail_field(
            report, "covenant_breaches.llcr_breach_probability", 0.0
        )
    elif change == "tampered_plcr_mean":
        report = _with_tail_field(report, "covenant_breaches.plcr_min_mean", 1.7)
    elif change == "tampered_irr_var":
        report = _with_tail_field(report, "project_irr.var_cvar.var", 0.03)
    elif change == "tampered_coverage":
        coverage["project_irr"]["defined_count"] = 40
        report = replace(report, irr_coverage=coverage)
    elif change == "missing_coverage_field":
        del coverage["project_irr"]["note"]
        report = replace(report, irr_coverage=coverage)
    elif change == "missing_coverage":
        report = replace(report, irr_coverage={})
    elif change == "missing_tail_field":
        dumped = report.tail_report.model_dump()
        del dumped["probability_below_hurdle"]
        report = replace(report, tail_report=dumped)
    elif change == "missing_threshold":
        report = _with_tail_field(
            report, "covenant_breaches.thresholds", {"min_dscr": 1.3, "min_llcr": 1.3}
        )
    elif change == "nan":
        report = _with_tail_field(report, "project_irr.var_cvar.var", float("nan"))
    elif change == "inf":
        report = _with_tail_field(report, "equity_npv.mean", float("inf"))
    elif change == "bool_tail":
        # Canonical tail_count is 1, which True would equal numerically.
        report = _with_tail_field(report, "project_irr.var_cvar.tail_count", True)
    elif change == "bool_coverage":
        # Canonical equity_irr excluded_count is 0, which False would equal.
        coverage["equity_irr"]["excluded_count"] = False
        report = replace(report, irr_coverage=coverage)
    elif change == "string_number":
        coverage["project_irr"]["defined_count"] = "30"
        report = replace(report, irr_coverage=coverage)
    elif change == "missing_config":
        config = None
    elif change == "different_config":
        config = _WB01_RISK.model_copy(update={"min_plcr": 1.0})
    elif change == "malformed_config":
        config = _WB01_RISK.model_dump()
    elif change == "nonfinite_config":
        config = RiskConfig.model_construct(
            confidence_level=0.95,
            target_return=float("nan"),
            min_dscr=1.3,
            min_llcr=1.3,
            min_plcr=1.2,
        )
    elif change == "bool_config":
        config = RiskConfig.model_construct(
            confidence_level=0.95,
            target_return=0.14,
            min_dscr=1.3,
            min_llcr=True,
            min_plcr=1.2,
        )
    else:  # pragma: no cover - guards the parameter list
        raise AssertionError(change)
    return report, config


_WB01_REFUSALS: dict[str, str] = {
    "tampered_llcr": r"llcr_breach_probability disagrees.*0\.0 != 0\.25",
    "tampered_plcr_mean": r"plcr_min_mean disagrees",
    "tampered_irr_var": r"project_irr\.var_cvar\.var disagrees",
    "tampered_coverage": r"project_irr\.defined_count disagrees.*40\.0 != 30\.0",
    "missing_coverage_field": r"irr_coverage\.project_irr is missing \['note'\]",
    "missing_coverage": r"irr_coverage is missing",
    "missing_tail_field": r"is missing \['probability_below_hurdle'\]",
    "missing_threshold": r"thresholds is missing \['min_plcr'\]",
    "nan": r"project_irr\.var_cvar\.var is not finite",
    "inf": r"equity_npv\.mean is not finite",
    "bool_tail": r"tail_count is missing or malformed",
    "bool_coverage": r"excluded_count is missing or malformed",
    "string_number": r"defined_count is missing or malformed",
    "missing_config": r"requires the authoritative RiskConfig",
    "different_config": r"plcr_breach_probability disagrees",
    "malformed_config": r"RiskConfig is malformed",
    "nonfinite_config": r"RiskConfig target_return is malformed",
    "bool_config": r"RiskConfig min_llcr is malformed",
}


@pytest.mark.parametrize("change", sorted(_WB01_REFUSALS))
def test_wb01_refusals_precede_any_file(tmp_path: Path, change: str) -> None:
    result = _wb01_result()
    report, config = _tamper(
        change, _paired_report(result, tmp_path / "risk", _WB01_RISK)
    )
    out = tmp_path / "out"
    out.mkdir()
    target = out / "refused.xlsx"
    reason = _WB01_REFUSALS[change]
    with pytest.raises(ValueError, match=reason):
        _wb01_emit(target, result, report, config)
    # Nothing was opened: no destination, no staging file.
    assert list(out.iterdir()) == []
    target.write_bytes(b"prior good workbook")
    with pytest.raises(ValueError, match=reason):
        _wb01_emit(target, result, report, config)
    assert target.read_bytes() == b"prior good workbook"
    assert list(out.iterdir()) == [target]


def test_risk_config_without_report_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(ValueError, match="without a capital-risk report"):
        _emit(
            out / "stray.xlsx",
            mc_result=_wb01_result(),
            mc_dscr_floor=1.3,
            mc_risk_config=_WB01_RISK,
        )
    assert list(out.iterdir()) == []
