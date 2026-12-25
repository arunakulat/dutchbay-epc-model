"""Trying the changes that a values review asks for on the example plan (#2541)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

import analytics.value_review_apply as vra
import scripts.value_review as cli
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.value_review import (
    ValueReviewError,
    build_inventory,
    build_review_record,
    calculated_values,
    plan_values,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case

TAX = "input:transmission.years[0].levered_cash_tax_cents"
RATE = "input:transmission.terms.project_discount_bps"
TOWER = "input:plant.tower.inputs.rate.rate_per_t"
OPEX = "input:plant.replaced_wind_opex_usd"
AMOUNT = "input:transmission.years[0].opex_cents"


@pytest.fixture(scope="module")
def built() -> tuple[Any, Any, dict[str, Any]]:
    config, plan = case()
    return config, plan, build_inventory(plan, config)


def record(inventory: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    reviews = {
        key: {"status": "needs_change", **({"proposed": v} if v else {"note": "look"})}
        for key, v in changes.items()
    }
    return build_review_record(
        {
            "schema": "dutchbay.value_review.submission.v1",
            "inventory_sha256": inventory["inventory_sha256"],
            "reviewer": "ak",
            "reviews": reviews,
        },
        inventory,
    )


def trial(built: Any, changes: dict[str, Any]) -> dict[str, Any]:
    config, plan, inventory = built
    return vra.try_review(plan, config, record(inventory, changes), inventory)


def outcomes(result: dict[str, Any]) -> dict[str, str]:
    return {row["key"]: row["outcome"] for row in result["changes"]}


def test_every_listed_value_can_be_found_and_put_back(built: Any) -> None:
    _, plan, _ = built
    rows = plan_values(plan)
    assert len(rows) > 900
    for row in rows:
        steps = vra._STEP.findall(row.path)
        assert vra._changed(plan.request, steps, row.value) == plan.request, row.path


def test_an_accepted_change_moves_the_results_and_not_the_plan(built: Any) -> None:
    config, plan, _ = built
    before = plan.request
    result = trial(built, {RATE: "900"})
    assert outcomes(result) == {RATE: vra.APPLIED}
    assert plan.request is before
    assert plan.request.transmission.terms.project_discount_bps == 800
    # Worked out apart from the module: the same change made on the plan by hand.
    line = before.transmission
    by_hand = execute_joint_ann(
        config,
        replace(
            before,
            transmission=replace(
                line, terms=replace(line.terms, project_discount_bps=900)
            ),
        ),
    )
    old = _values(execute_joint_ann(config, before))
    expected = {k: v for k, v in _values(by_hand).items() if v != old[k]}
    assert expected
    assert {m["path"]: m["after"] for m in result["moved_values"]} == expected


def _values(result: Any) -> dict[str, str]:
    return {r.path: r.value for r in calculated_values(result)}


def test_a_value_bound_to_its_source_is_refused_with_the_plans_reason(
    built: Any,
) -> None:
    config, plan, _ = built
    result = trial(built, {TOWER: "1600"})
    row = result["changes"][0]
    assert row["outcome"] == vra.REFUSED and row["current"] == "1500"
    with pytest.raises(ValueError) as refusal:
        execute_joint_ann(
            config,
            vra._changed(plan.request, vra._STEP.findall(TOWER[6:]), "1600"),
        )
    assert row["reason"] == str(refusal.value) != ""
    assert result["moved_values"] == []


def test_one_refused_change_does_not_hold_back_the_others(built: Any) -> None:
    result = trial(built, {TAX: "-5", RATE: "900", AMOUNT: "words", TOWER: "1600"})
    found = outcomes(result)
    assert found[RATE] == vra.APPLIED
    assert found[AMOUNT] == found[TOWER] == vra.REFUSED
    reasons = {row["key"]: row["reason"] for row in result["changes"]}
    assert "'words' is not a value of the kind" in reasons[AMOUNT]
    assert reasons[RATE] is None
    assert sum(result["counts"].values()) == 4
    assert result["moved_values"]


def test_changes_of_one_group_are_kept_together(built: Any) -> None:
    both = trial(built, {TAX: "1100", RATE: "900"})
    assert both["counts"] == {vra.APPLIED: 2, vra.REFUSED: 0, vra.NOT_TRIED: 0}
    one = trial(built, {RATE: "900"})
    assert both["moved_values"] != one["moved_values"]


def test_accepted_changes_of_different_groups_add_up(built: Any) -> None:
    _, _, inventory = built
    group = {r["key"]: r["group"] for r in inventory["rows"]}
    assert group[RATE] != group[OPEX]
    moved = [
        {m["path"]: m["after"] for m in trial(built, change)["moved_values"]}
        for change in ({RATE: "900"}, {OPEX: "131000"}, {RATE: "900", OPEX: "131000"})
    ]
    first, second, both = moved
    assert set(first) - set(second) and set(second) - set(first)
    assert set(both) >= set(first) | set(second)


def test_notes_and_calculated_values_are_not_tried(built: Any) -> None:
    _, _, inventory = built
    echoed = next(r["key"] for r in inventory["rows"] if r["kind"] == "echoed")
    result = trial(built, {TAX: None, "calculated:plant_capex_usd": "1", echoed: "1"})
    assert set(outcomes(result).values()) == {vra.NOT_TRIED}
    reasons = " ".join(row["reason"] for row in result["changes"])
    for part in ("gives a note", "works this value out", "copies this value"):
        assert part in reasons
    assert result["moved_values"] == []


def test_a_record_of_other_values_or_changed_by_hand_is_refused(built: Any) -> None:
    config, plan, inventory = built
    good = record(inventory, {RATE: "900"})
    for bad in (good | {"reviewer": "someone else"}, good | {"inventory_sha256": "0"}):
        with pytest.raises(ValueReviewError, match="not intact"):
            vra.try_review(plan, config, bad, inventory)


@pytest.mark.parametrize(
    ("text", "current", "expected"),
    [
        ("12", 3, 12),
        ("1.50", Decimal("1"), Decimal("1.50")),
        ("1/3", Fraction(1), Fraction(1, 3)),
        ("0.25", 1.0, 0.25),
        ("False", True, False),
        ("2031-02-03", date(2030, 1, 1), date(2031, 2, 3)),
        ("2031-02-03T04:05:06", datetime(2030, 1, 1), datetime(2031, 2, 3, 4, 5, 6)),
        ("new", "old", "new"),
    ],
)
def test_a_proposed_value_takes_the_type_the_plan_holds(
    text: str, current: Any, expected: Any
) -> None:
    value = vra.typed_value(text, current)
    assert value == expected and type(value) is type(expected)


@pytest.mark.parametrize(
    ("text", "current"),
    [
        ("1.5", 3),
        ("nan", 1.0),
        ("Infinity", Decimal("1")),
        ("1/0", Fraction(1)),
        ("maybe", True),
        ("3 Feb", date(2030, 1, 1)),
    ],
)
def test_a_value_of_another_kind_is_refused(text: str, current: Any) -> None:
    with pytest.raises(ValueReviewError, match="not a value of the kind"):
        vra.typed_value(text, current)


def test_the_command_writes_the_trial_and_points_to_propose(
    tmp_path: Path, built: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    config, plan, inventory = built
    review = record(inventory, {RATE: "900", TOWER: "1600"})
    source, out = tmp_path / "record.json", tmp_path / "trial.json"
    source.write_text(json.dumps(review), encoding="utf-8")
    assert cli.main(["apply", str(source), "--out", str(out)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written == vra.try_review(plan, config, review, inventory)
    assert written["finance_eligible"] is False
    said = capsys.readouterr().out
    assert "scripts/run_intake.py propose" in said and str(out) in said
    source.write_text(json.dumps(review | {"reviewer": "x"}), encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        cli.main(["apply", str(source), "--out", str(out)])
    assert stop.value.code == 2
