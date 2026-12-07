"""Exact realized population admission; synthetic data and no project execution."""

from dataclasses import replace
from fractions import Fraction
from typing import cast

import numpy as np
import pytest

from analytics import evaluation_v14
from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.mc.integrated_portfolio import (
    evaluate_integrated_portfolio,
    project_paired_cohort,
    replay_integrated_native_pair,
)
from analytics.mc.joint_population import (
    Binding,
    Breach,
    Driver,
    EvaluatedTrial,
    Field,
    Outcomes,
    PairedCounts,
    PairedEvaluation,
    Population,
    bind_population,
    evaluate_paired_resized,
    paired_counts,
    paired_receipt,
)
from analytics.mc.risk_constrained_debt import Constraint


def fixture() -> tuple[Population, dict[str, object], tuple[Field, ...]]:
    cfg: dict[str, object] = {"project": {"capacity_factor": 0.4}}
    path = "project.capacity_factor"
    digest = resolved_config_sha256(cfg)
    pop = bind_population(
        np.array([[1.0], [0.5]], dtype=np.float64),
        (Driver("cf", "shared", "fraction", "realized", "synthetic"),),
        (Binding("A", digest, ((path, "cf"),)), Binding("B", digest, ((path, "cf"),))),
        source="synthetic scalar admission",
    )
    return (
        pop,
        cfg,
        (
            Field("A", path, "fraction", 0.1, 1.0),
            Field("B", path, "fraction", 0.1, 1.0),
        ),
    )


def outcomes(pop: Population) -> tuple[Outcomes, Outcomes]:
    a = Outcomes(
        pop.identity, "A", tuple(Breach(t.identity, False) for t in pop.trials("A"))
    )
    b = Outcomes(
        pop.identity, "B", tuple(Breach(t.identity, True) for t in pop.trials("B"))
    )
    return a, b


@pytest.mark.parametrize("value", [True, 1, np.float64(1.0)])
def test_equal_scalar_substitution_refused_at_all_admission_boundaries(
    value: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    pop, cfg, fields = fixture()
    bad = replace(pop, rows=((cast(float, value),), pop.rows[1]))
    a, b = outcomes(pop)
    # Equality alone is insufficient: all three substitutions compare equal.
    assert bad == pop
    calls: list[object] = []

    def gateway(**kwargs: object) -> dict[str, object]:
        calls.append(kwargs)
        return {"debt_result": {"dscr_by_year": {1: 1.4}, "min_dscr": 1.4}}

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", gateway)
    for admission in (
        lambda: paired_counts(bad, a, b),
        lambda: evaluate_paired_resized(
            bad, cfg, cfg, fields, floor_a=1.3, floor_b=1.3
        ),
        lambda: project_paired_cohort(bad, "A"),
    ):
        with pytest.raises(ValueError, match="canonical float"):
            admission()
    assert not calls


def test_canonical_snapshot_preserves_exact_identity_and_counts() -> None:
    pop, _, _ = fixture()
    a, b = outcomes(pop)
    assert paired_counts(pop, a, b) == PairedCounts(2, 0, 2, 2, 0)
    projected = project_paired_cohort(pop, "A")
    assert tuple(r.identity for r in projected.rows) == tuple(
        t.identity for t in pop.trials("A")
    )
    assert tuple(r.drivers for r in projected.rows) == pop.rows
    # Input float32 is admitted and normalized by the original constructor.
    rebound = bind_population(
        np.array(pop.rows, dtype=np.float32),
        pop.columns,
        pop.bindings,
        source=pop.source,
    )
    assert rebound == pop and rebound.identity == pop.identity


@pytest.mark.parametrize("value", [float("inf"), float("nan"), 10**400])
def test_nonfinite_or_overlarge_modified_row_is_refused(value: object) -> None:
    pop, _, _ = fixture()
    bad = replace(pop, rows=((cast(float, value),), pop.rows[1]))
    with pytest.raises(ValueError, match="canonical float"):
        paired_counts(bad, *outcomes(pop))


def test_nonboolean_committed_selector_refused_before_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pop, cfg, fields = fixture()

    def unexpected(**kwargs: object) -> dict[str, object]:
        pytest.fail("malformed selector reached evaluator")

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", unexpected)
    with pytest.raises(ValueError, match="committed must be boolean"):
        evaluate_paired_resized(
            pop,
            cfg,
            cfg,
            fields,
            floor_a=1.3,
            floor_b=1.3,
            committed=cast(bool, "false"),
        )


def test_overlarge_floor_refused_before_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pop, cfg, fields = fixture()

    def unexpected(**kwargs: object) -> dict[str, object]:
        pytest.fail("malformed floor reached evaluator")

    monkeypatch.setattr(evaluation_v14, "evaluate_with_overrides", unexpected)
    with pytest.raises(ValueError, match="finite numeric scalar"):
        evaluate_paired_resized(pop, cfg, cfg, fields, floor_a=10**400, floor_b=1.3)


@pytest.mark.parametrize(
    "value", [True, 1, np.float64(1.0), 10**400, float("inf"), float("nan")]
)
def test_malformed_rows_refused_before_integrated_consumers(value: object) -> None:
    pop, cfg, fields = fixture()
    bad = replace(pop, rows=((cast(float, value),), pop.rows[1]))
    assert_integrated_boundaries_refuse(bad, pop, cfg, fields, "canonical float")


def test_tampered_identity_refused_before_integrated_consumers() -> None:
    pop, cfg, fields = fixture()
    bad = replace(pop, identity="0" * 64)
    assert_integrated_boundaries_refuse(bad, pop, cfg, fields, "identity or contents")


def assert_integrated_boundaries_refuse(
    bad: Population,
    pop: Population,
    cfg: dict[str, object],
    fields: tuple[Field, ...],
    match: str,
) -> None:
    # Refuse invalid population before settlement, funding or receipt inspection.
    # The sentinel capital plan must never be dereferenced.
    a, b = outcomes(pop)
    evaluation = PairedEvaluation(
        pop.identity,
        "committed_model_usd_equivalent",
        (1.3, 1.3),
        tuple(EvaluatedTrial(t.identity, 1.4) for t in pop.trials("A")),
        tuple(EvaluatedTrial(t.identity, 1.0) for t in pop.trials("B")),
        paired_counts(pop, a, b),
        ("a" * 64, "b" * 64),
    )
    with pytest.raises(ValueError, match=match):
        evaluate_integrated_portfolio(
            bad,
            cfg,
            cfg,
            fields,
            (),
            calendar_years=(),
            declared_nonoverlap=True,
            alternatives=(),
            constraint_a=Constraint(1.3, Fraction(1)),
            floor_b=1.3,
            capital_plan=object(),
        )
    with pytest.raises(ValueError, match=match):
        paired_receipt(bad, evaluation)
    with pytest.raises(ValueError, match=match):
        replay_integrated_native_pair(
            bad, cfg, cfg, {}, {}, {}, floor_a=1.3, floor_b=1.3, source_registers={}
        )
