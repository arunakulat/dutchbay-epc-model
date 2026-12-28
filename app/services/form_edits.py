"""Refuse a form edit that the chosen scenario's result does not depend on (#2698 item 2).

Scenarios state their energy, cost and timing in different places. Blue Whale, for example,
states its yearly energy outright, so a new capacity factor would be printed in the report and
move nothing. Which figures count is therefore measured on the scenario itself: each edited
figure is put back in turn, and the result must change.
"""

from __future__ import annotations

import math
from typing import Any, Callable, List, Mapping, TypeVar, cast

from analytics.schema_guard import ConfigValidationError
from app.models.inputs import CaseRequestInputs, base_scenario_label

_InputT = TypeVar("_InputT", bound=CaseRequestInputs)


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return math.isclose(left, right) or (math.isnan(left) and math.isnan(right))
    return bool(left == right)


def _same_result(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    a, b = left["kpis"], right["kpis"]
    return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)


def edits_without_effect(
    inputs: _InputT,
    result: Mapping[str, Any],
    run: Callable[[_InputT], Mapping[str, Any]],
) -> List[str]:
    """The edited fields that make no difference to ``result``.

    Args:
        inputs: The submission that gave ``result``.
        result: The finance result of ``inputs``.
        run: Computes the result of another submission in the same way.

    Returns:
        The names of the fields; empty, at no cost, when nothing was edited.
    """
    found = []
    for field, own in inputs.edited_fields().items():
        try:
            without = run(cast(_InputT, inputs.model_copy(update={field: own})))
        except ValueError:
            # The case is refused without this edit, so the edit matters.
            continue
        if _same_result(result, without):
            found.append(field)
    return found


def refuse_edits_without_effect(
    inputs: _InputT,
    result: Mapping[str, Any],
    run: Callable[[_InputT], Mapping[str, Any]],
) -> None:
    """Raise when an edited figure would be shown but not used.

    Raises:
        ConfigValidationError: naming every such field.
    """
    unused = edits_without_effect(inputs, result, run)
    if unused:
        raise ConfigValidationError(
            f"{', '.join(unused)}: a new value does not change the result of "
            f"{base_scenario_label(inputs.scenario_variant)}. Either the scenario does not "
            "calculate from it, or it is a limit that does not decide the result at this "
            "value. Put back the scenario's own value."
        )
