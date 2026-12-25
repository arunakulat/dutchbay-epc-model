"""R02: export denominators must remain bound to the declared run population."""

from typing import Any

import pytest

from analytics.casper.casper_payload import build_casper_payload
from analytics.contracts_v14 import MonteCarloResult
from analytics.mc.exports import CovenantSpec, build_casper_risk_blocks

_COVENANT = CovenantSpec(dscr_floor=1.30)


def _result(
    values: list[Any], count: object = 3, *, fallback: bool = False
) -> MonteCarloResult:
    defined = sum(value is not None for value in values)
    metadata: dict[str, Any] = {
        "trial_population": {
            "schema": "dutchbay.mc.trial_population.v1",
            "requested_count": 2,
            "effective_count": count,
            "toy_count": 0,
        },
        "statistic_population_schema": "dutchbay.mc.statistic_population.v1",
        "statistic_population": {
            "dscr_min": {
                "mean_count": defined,
                "percentile_population_count": defined,
                "defined_toy_count": 0,
                "percentile_basis": "defined_trials",
                "percentile_direction": "raw",
            }
        },
    }
    if fallback:
        metadata["trials"] = {"dscr_min": values}
    return MonteCarloResult(
        iterations=3,
        trials={} if fallback else {"dscr_min": values},
        metadata=metadata,
    )


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(
    "values", [[1.5, 1.5], [1.5, 0.5, 1.5, 1.5], [[1.5], [0.5], [1.5]]]
)
def test_malformed_vector_refused_before_risk_export(
    values: list[Any], fallback: bool
) -> None:
    result = _result(values, fallback=fallback)
    with pytest.raises(ValueError, match="MC trial population.*dscr_min"):
        build_casper_risk_blocks(result)
    with pytest.raises(ValueError, match="MC trial population.*dscr_min"):
        build_casper_payload(scenario="synthetic", monte_carlo=result)


@pytest.mark.parametrize("count", [True, 3.0, "3", -1, None])
def test_malformed_effective_count_refused(count: object) -> None:
    with pytest.raises(ValueError, match="effective_count"):
        build_casper_risk_blocks(_result([1.5, 0.5, 1.5], count))


@pytest.mark.parametrize("fallback", [False, True])
def test_aligned_nullable_vectors_preserve_denominators(fallback: bool) -> None:
    full = _result([1.5, 0.5, 1.5], fallback=fallback)
    partial = _result([1.5, None, 1.5], fallback=fallback)
    for result, expected_defined, expected_breach in (
        (full, 3, 1 / 3),
        (partial, 2, 0.0),
    ):
        blocks = build_casper_risk_blocks(result, covenant=_COVENANT)
        covenant = blocks["covenant"]
        assert covenant["n_trials"] == expected_defined
        assert covenant["n_total_trials"] == 3
        assert covenant["unavailable_trials"] == 3 - expected_defined
        assert covenant["prob_breach"] == pytest.approx(expected_breach)
        payload = build_casper_payload(scenario="synthetic", monte_carlo=result)
        assert payload["mc_risk"]["covenant"]["n_total_trials"] == 3
        assert payload["monte_carlo"]["trial_population"]["requested_count"] == 2
        assert payload["monte_carlo"]["trial_population"]["effective_count"] == 3


def test_legacy_missing_population_is_not_invented() -> None:
    result = MonteCarloResult(trials={"dscr_min": [1.5, 0.5]})
    blocks = build_casper_risk_blocks(result, covenant=_COVENANT)
    assert blocks["covenant"]["prob_breach"] == pytest.approx(0.5)
    assert blocks["covenant"]["n_total_trials"] == 2
    assert "trial_population" not in blocks["population_disclosure"]


@pytest.mark.parametrize(
    ("population", "message"),
    [
        (["dutchbay.mc.trial_population.v1", 3], "invalid MC population declaration"),
        ("dutchbay.mc.trial_population.v1", "invalid MC population declaration"),
        (
            {"schema": "dutchbay.mc.trial_population.v2", "effective_count": 2},
            "invalid MC population schema",
        ),
        ({"schema": None, "effective_count": 2}, "invalid MC population schema"),
        ({"effective_count": 3}, "MC trial population.*dscr_min"),
        ({"effective_count": "2"}, "effective_count"),
    ],
)
def test_malformed_population_declaration_never_degrades_to_legacy(
    population: object, message: str
) -> None:
    """Advisory (#2151 assurance): a malformed declaration must not fall open."""
    result = MonteCarloResult(
        iterations=2,
        trials={"dscr_min": [1.5, 0.5]},
        metadata={"trial_population": population},
    )
    with pytest.raises(ValueError, match=message):
        build_casper_risk_blocks(result)


def test_unversioned_population_with_matching_count_is_bound() -> None:
    result = MonteCarloResult(
        iterations=2,
        trials={"dscr_min": [1.5, 0.5]},
        metadata={"trial_population": {"effective_count": 2}},
    )
    assert build_casper_risk_blocks(result)["covenant"]["n_total_trials"] == 2
