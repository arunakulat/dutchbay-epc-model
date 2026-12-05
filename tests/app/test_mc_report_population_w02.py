"""W02: source-independent hostile and valid reporting ingress controls."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.capital_risk_layer_v14 import (
    build_capital_risk_report_from_mc_result,
    build_capital_risk_report_from_trials,
)
from analytics.contracts_v14 import MonteCarloResult
from analytics.core.risk_metrics import RiskConfig
from app.reports.what_if_lender_risk_section import _validate_mc_result_lender_guards


def _trials(n: int = 1000) -> dict[str, Any]:
    return {
        "project_irr": [0.1] * n,
        "equity_irr": [0.15] * n,
        "project_npv": [10.0] * n,
        "equity_npv": [5.0] * n,
        "dscr_min": [1.5] * n,
        "llcr": [1.6] * n,
        "plcr": [1.7] * n,
    }


def _result(**metadata: Any) -> MonteCarloResult:
    return MonteCarloResult(iterations=1000, trials=_trials(), metadata=metadata)


def _population(**overrides: Any) -> dict[str, Any]:
    return {
        "schema": "dutchbay.mc.trial_population.v1",
        "requested_count": 997,
        "effective_count": 1000,
        "nondegraded_count": 1000,
        "failed_or_degraded_count": 0,
        "toy_count": 0,
        "invalid_trial_count": 0,
        "partial_trial_count": 0,
        **overrides,
    }


@pytest.mark.parametrize("count", [False, True, "0", -1, 0.5, 0.0, None])
def test_invalid_legacy_count_refused(count: Any) -> None:
    with pytest.raises(ValueError, match="toy"):
        _validate_mc_result_lender_guards(_result(toy_fallback_count=count))


@pytest.mark.parametrize(
    "population",
    [
        _population(toy_count=3),
        _population(toy_count=False),
        _population(effective_count=999),
        _population(effective_count=True),
        _population(failed_or_degraded_count=1),
        _population(nondegraded_count=999),
        _population(partial_trial_count=1001),
        _population(invalid_trial_count=-1),
        _population(requested_count="997"),
        _population(schema="unsupported"),
    ],
)
def test_declared_population_contradictions_refused(population: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="population|toy"):
        _validate_mc_result_lender_guards(
            _result(toy_fallback_count=0, trial_population=population)
        )


def test_positive_toy_statistic_cannot_hide_behind_zero_total() -> None:
    with pytest.raises(ValueError, match="toy"):
        _validate_mc_result_lender_guards(
            _result(
                toy_fallback_count=0,
                trial_population=_population(),
                statistic_population={"project_irr": {"defined_toy_count": 1}},
            )
        )


def test_valid_declared_and_legacy_population() -> None:
    _validate_mc_result_lender_guards(_result(toy_fallback_count=0))
    _validate_mc_result_lender_guards(
        _result(toy_fallback_count=0, trial_population=_population())
    )


@pytest.mark.parametrize("shape", ["matrix", "boolean", "numeric_string"])
def test_capital_risk_refuses_invalid_trial_identity(
    tmp_path: Path, shape: str
) -> None:
    trials = _trials(40)
    if shape == "matrix":
        trials = {k: np.asarray(v).reshape(20, 2) for k, v in trials.items()}
    elif shape == "boolean":
        trials["dscr_min"][0] = False
    else:
        trials["equity_irr"][0] = "0.15"
    with pytest.raises(ValueError, match="trial"):
        build_capital_risk_report_from_trials(
            trials,
            tmp_path,
            scenario="synthetic",
            risk_config=RiskConfig(
                confidence_level=0.95,
                target_return=0.14,
                min_dscr=1.3,
                min_llcr=1.3,
                min_plcr=1.3,
            ),
        )
    assert not list(tmp_path.iterdir())


def test_capital_risk_checks_v1_iteration_binding_before_artifacts(
    tmp_path: Path,
) -> None:
    result = MonteCarloResult(
        iterations=999,
        trials=_trials(),
        metadata={"toy_fallback_count": 0, "trial_population": _population()},
    )
    with pytest.raises(ValueError, match="population"):
        build_capital_risk_report_from_mc_result(
            result,
            tmp_path,
            risk_config=RiskConfig(
                confidence_level=0.95,
                target_return=0.14,
                min_dscr=1.3,
                min_llcr=1.3,
                min_plcr=1.3,
            ),
        )
    assert not list(tmp_path.iterdir())


def test_legacy_fallback_boolean_cannot_fabricate_breach() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(
        iterations=40,
        metadata={"trials": {"dscr_min": [False] * 10 + [1.5] * 30}},
    )
    with pytest.raises(ValueError, match="trial"):
        validate_lender_population(r)


def test_positive_legacy_iterations_bind_raw_length() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(iterations=1000, trials={"dscr_min": [1.5] * 40})
    with pytest.raises(ValueError, match="population"):
        validate_lender_population(r)


def test_mixed_v1_fallback_boolean_refused() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = _result(trial_population=_population())
    r.trials.pop("dscr_min")
    r.metadata["trials"] = {"dscr_min": [False] * 10 + [1.5] * 990}
    with pytest.raises(ValueError, match="trial"):
        validate_lender_population(r)


def test_conflicting_duplicate_storage_refused() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(
        iterations=40,
        trials={"dscr_min": [1.5] * 40},
        metadata={"trials": {"dscr_min": [1.0] * 40}},
    )
    with pytest.raises(ValueError, match="population"):
        validate_lender_population(r)


def test_mixed_store_lengths_refused() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(
        trials={"project_irr": [0.1] * 40},
        metadata={"trials": {"dscr_min": [1.5] * 39}},
    )
    with pytest.raises(ValueError, match="population"):
        validate_lender_population(r)


def test_legacy_fallback_and_equal_duplicates_preserved() -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(
        iterations=40,
        trials={"project_irr": [None] + [0.1] * 39},
        metadata={
            "trials": {
                "project_irr": [float("nan")] + [0.1] * 39,
                "dscr_min": [1.5] * 40,
            }
        },
    )
    validate_lender_population(r)
    validate_lender_population(
        MonteCarloResult(iterations=40, metadata={"trials": {"dscr_min": [1.5] * 40}})
    )
    validate_lender_population(MonteCarloResult(trials={"dscr_min": [1.5] * 40}))


@pytest.mark.parametrize("bad_count", [True, False, "40", -1, 40.0])
def test_legacy_iterations_not_coerced(bad_count: Any) -> None:
    from analytics.mc.report_population import validate_lender_population

    r = MonteCarloResult(iterations=bad_count, trials={"dscr_min": [1.5] * 40})
    with pytest.raises(ValueError, match="population"):
        validate_lender_population(r)


def _cohort_case() -> MonteCarloResult:
    trials = _trials(60)
    trials["project_irr"][:20] = [None] * 20
    trials["dscr_min"][:12] = [1.1] * 12
    return MonteCarloResult(iterations=60, trials=trials)


def _cohort_report(result: MonteCarloResult, path: Path) -> Any:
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


def test_cohort_report_binds_actual_snapshot(tmp_path: Path) -> None:
    from analytics.mc.report_population import require_matching_cohort

    result = _cohort_case()
    report = _cohort_report(result, tmp_path)
    assert report.cohort_content_id.startswith("dutchbay.mc.cohort-content.v1:sha256:")
    assert (
        require_matching_cohort(result, report.cohort_content_id)
        == report.cohort_content_id
    )
    result.trials["dscr_min"][:] = [1.5] * 60
    with pytest.raises(ValueError, match="cohort content"):
        require_matching_cohort(result, report.cohort_content_id)


@pytest.mark.parametrize(
    "change",
    ["permutation", "null_position", "metric_key", "extra_metric", "missing_identity"],
)
def test_cohort_hostile_changes_refused(change: str, tmp_path: Path) -> None:
    from analytics.mc.report_population import require_matching_cohort

    result = _cohort_case()
    report = _cohort_report(result, tmp_path)
    expected = report.cohort_content_id
    if change == "permutation":
        result.trials["dscr_min"].reverse()
    elif change == "null_position":
        result.trials["project_irr"][0], result.trials["project_irr"][-1] = (
            result.trials["project_irr"][-1],
            result.trials["project_irr"][0],
        )
    elif change == "metric_key":
        result.trials["renamed_llcr"] = result.trials.pop("llcr")
    elif change == "extra_metric":
        result.trials["new_metric"] = [0.0] * 60
    else:
        expected = None
    with pytest.raises(ValueError, match="cohort content"):
        require_matching_cohort(result, expected)


def test_cohort_equivalent_copy_and_missing_representation(tmp_path: Path) -> None:
    import copy

    from analytics.mc.report_population import require_matching_cohort

    result = _cohort_case()
    report = _cohort_report(result, tmp_path)
    copied = copy.deepcopy(result)
    copied.trials.clear()
    copied.trials.update(dict(reversed(list(result.trials.items()))))
    copied.trials["project_irr"] = [
        float("nan") if x is None else x for x in result.trials["project_irr"]
    ]
    assert (
        require_matching_cohort(copied, report.cohort_content_id)
        == report.cohort_content_id
    )


def test_cohort_binary_encoding_known_vector() -> None:
    import hashlib

    from analytics.mc.report_population import cohort_content_id

    # Independently specified byte stream: two keys a and b, two trials each.
    # 1.0, null; canonical zero, negative infinity.
    payload = b"dutchbay.mc.cohort-content.v1\0" + bytes.fromhex(
        "0000000000000002"
        "0000000000000001"
        "61"
        "0000000000000002"
        "44"
        "3ff0000000000000"
        "4e"
        "0000000000000001"
        "62"
        "0000000000000002"
        "44"
        "0000000000000000"
        "44"
        "fff0000000000000"
    )
    result = MonteCarloResult(
        iterations=2, trials={"b": [-0.0, float("-inf")], "a": [1.0, None]}
    )
    assert (
        cohort_content_id(result)
        == "dutchbay.mc.cohort-content.v1:sha256:" + hashlib.sha256(payload).hexdigest()
    )


def test_direct_trial_report_is_unbound(tmp_path: Path) -> None:
    from analytics.mc.report_population import require_matching_cohort

    result = _cohort_case()
    report = build_capital_risk_report_from_trials(
        result.trials,
        tmp_path,
        scenario="synthetic",
        risk_config=RiskConfig(
            confidence_level=0.95,
            target_return=0.14,
            min_dscr=1.3,
            min_llcr=1.3,
            min_plcr=1.3,
        ),
    )
    assert report.cohort_content_id is None
    with pytest.raises(ValueError, match="cohort content"):
        require_matching_cohort(result, report.cohort_content_id)


def test_cohort_snapshot_survives_mutable_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import analytics.capital_risk_layer_v14 as layer
    from analytics.mc.report_population import cohort_content_id

    result = _cohort_case()
    original_id = cohort_content_id(result)
    original_builder = layer.build_capital_risk_report_from_trials

    def mutate_source_then_build(trials: Any, *args: Any, **kwargs: Any) -> Any:
        result.trials["dscr_min"][:] = [1.5] * 60
        return original_builder(trials, *args, **kwargs)

    monkeypatch.setattr(
        layer, "build_capital_risk_report_from_trials", mutate_source_then_build
    )
    report = _cohort_report(result, tmp_path)
    assert report.cohort_content_id == original_id
    assert report.cohort_content_id != cohort_content_id(result)
