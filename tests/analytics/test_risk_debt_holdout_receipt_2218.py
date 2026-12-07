"""Verify R04 holdout receipt consistency without claiming authentic IID lineage."""

from dataclasses import replace
from fractions import Fraction
from typing import Callable

import pytest

from analytics.mc.risk_constrained_debt import (
    Candidate,
    Cohort,
    Constraint,
    Driver,
    Holdout,
    ModelDebtSearch,
    Realization,
    model_search_payload,
    model_search_summary,
    select,
    validate_frozen,
)


def fixture() -> tuple[ModelDebtSearch, Holdout]:
    def cohort(prefix: str, offset: int) -> Cohort:
        return Cohort(
            (Driver("cfads", "USD", "realized"),),
            tuple(Realization(f"{prefix}{i}", (float(i + offset),)) for i in range(4)),
            "d" * 64,
            prefix,
            "iid",
        )

    def candidate(c: Cohort) -> Candidate:
        return Candidate(
            "a",
            100,
            "a" * 64,
            c.identity(),
            tuple((r.identity, 1.4) for r in c.rows),
            0,
        )

    c, h = cohort("s", 0), cohort("h", 10)
    selection = select(c, [candidate(c)], Constraint(1.3, Fraction(1, 4)))
    return (
        ModelDebtSearch(
            "c" * 64,
            "committed_model_usd_equivalent_not_authenticated_native",
            selection,
        ),
        validate_frozen(c, selection, h, candidate(h), confidence=0.95),
    )


def test_valid_holdout_preserves_bound_and_nonreliance() -> None:
    search, h = fixture()
    assert not h.passes_bound
    full = model_search_payload(search, h)
    summary = model_search_summary(search, h)
    assert full["holdout"] is not None and summary["holdout"] is not None
    assert model_search_payload(search, h) == full
    assert model_search_summary(search, h) == summary


@pytest.mark.parametrize(
    "mutation",
    [
        lambda h: replace(h, passes_bound=True),
        lambda h: replace(h, upper_bound=0.01),
        lambda h: replace(h, confidence=0.8),
        lambda h: replace(h, score=replace(h.score, n=100)),
        lambda h: replace(h, score=replace(h.score, breaches=1)),
        lambda h: replace(h, score=replace(h.score, feasible=False)),
        lambda h: replace(h, score=replace(h.score, deterministic_feasible=False)),
        lambda h: replace(
            h,
            score=replace(
                h.score, candidate=replace(h.score.candidate, schedule_digest="b" * 64)
            ),
        ),
        lambda h: replace(
            h,
            score=replace(
                h.score,
                candidate=replace(
                    h.score.candidate,
                    observations=(("s0", 1.4), *h.score.candidate.observations[1:]),
                ),
            ),
        ),
        lambda h: replace(
            h,
            score=replace(
                h.score,
                candidate=replace(
                    h.score.candidate,
                    observations=(h.score.candidate.observations[0],) * 4,
                ),
            ),
        ),
        lambda h: replace(
            h, score=replace(h.score, candidate=replace(h.score.candidate, toy_count=1))
        ),
    ],
)
def test_refuse_inconsistent_holdout_at_both_receipt_boundaries(
    mutation: Callable[[Holdout], Holdout],
) -> None:
    search, h = fixture()
    for emit in (model_search_payload, model_search_summary):
        with pytest.raises(ValueError, match="holdout"):
            emit(search, mutation(h))


def test_no_holdout_unchanged() -> None:
    search, _ = fixture()
    assert model_search_payload(search)["holdout"] is None
    assert model_search_summary(search)["holdout"] is None
