"""Try the changes that a values review asks for, on the example joint plan (#2541, #2698).

The review (:mod:`analytics.value_review`) records which values of the example ANN-C plan
need a change. This module puts each proposed value into a copy of that plan, runs it, and
says which changes the plan accepts and what they do to the results.

Most values belong to a cost package that is bound to its source file and its approvals by
hash. The plan refuses such a value when it is changed on its own. That refusal is reported
with the plan's own reason. No hash or approval is made again here, because that would
approve the change in someone else's name.

The plan is one worked example. It is not a project: the values of a real scenario are
changed with ``scripts/run_intake.py propose``. Nothing is written back to the plan's source,
and nothing is finance-eligible.
"""

from __future__ import annotations

import re
from dataclasses import fields, is_dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Final, Mapping, Sequence

from analytics.run_manifest import config_sha256
from analytics.value_review import (
    ValueReviewError,
    calculated_values,
    verify_review_record,
)

SCHEMA: Final = "dutchbay.value_review_trial.v1"
PROJECT_NOTE: Final = (
    "These are values of the worked example, not of a project. To change a project's "
    "values, use: python scripts/run_intake.py propose"
)
APPLIED: Final = "accepted"
REFUSED: Final = "refused by the plan"
NOT_TRIED: Final = "not tried"

_STEP = re.compile(r"[^.\[\]]+")
_YES_NO: Final[Mapping[str, bool]] = {"true": True, "false": False}


def typed_value(text: str, current: Any) -> Any:
    """``text`` as the same type as ``current``."""
    kind = type(current)
    try:
        if isinstance(current, bool):
            return _YES_NO[text.strip().lower()]
        if isinstance(current, Enum):
            return kind(type(current.value)(text))
        if isinstance(current, datetime):
            return datetime.fromisoformat(text)
        if isinstance(current, date):
            return date.fromisoformat(text)
        value = kind(text)
        if isinstance(value, (float, Decimal)) and not Decimal(str(value)).is_finite():
            raise ValueError("not a finite number")
    except (ValueError, KeyError, InvalidOperation, ZeroDivisionError) as exc:
        raise ValueReviewError(
            f"{text!r} is not a value of the kind the plan holds ({kind.__name__})"
        ) from exc
    return value


def _child(node: Any, step: str) -> tuple[Any, Any]:
    """The key and the value one step below ``node``."""
    if is_dataclass(node) and step in {f.name for f in fields(node)}:
        return step, getattr(node, step)
    if isinstance(node, (list, tuple)) and step.isdigit() and int(step) < len(node):
        return int(step), node[int(step)]
    if isinstance(node, Mapping):
        for key in node:
            if str(key) == step:
                return key, node[key]
    raise ValueReviewError(f"the plan has no value at {step!r}")


def _changed(node: Any, steps: Sequence[str], text: str) -> Any:
    """A copy of ``node`` with the value at ``steps`` replaced by ``text``."""
    if not steps:
        return typed_value(text, node)
    key, child = _child(node, steps[0])
    new = _changed(child, steps[1:], text)
    if is_dataclass(node) and not isinstance(node, type):
        return replace(node, **{key: new})
    if isinstance(node, Mapping):
        return {k: new if k == key else v for k, v in node.items()}
    items = [new if i == key else v for i, v in enumerate(node)]
    return tuple(items) if isinstance(node, tuple) else items


def _run(
    config: Mapping[str, Any], request: Any, changes: Sequence[Mapping[str, Any]]
) -> tuple[Any, Mapping[str, Any]]:
    """The plan with ``changes`` and its result. The plan's own checks may refuse it."""
    from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann

    for change in changes:
        path = str(change["key"]).partition(":")[2]
        request = _changed(request, _STEP.findall(path), change["proposed"])
    return request, execute_joint_ann(config, request)


def _why_not_tried(change: Mapping[str, Any]) -> str | None:
    kind = str(change["key"]).partition(":")[0]
    if kind == "calculated":
        return "the run works this value out; change the inputs it comes from"
    if kind == "echoed":
        return "the run copies this value from an input; change that input"
    if not change.get("proposed"):
        return "the review gives a note and no value"
    return None


def try_review(
    plan: Any,
    config: Mapping[str, Any],
    record: Mapping[str, Any],
    inventory: Mapping[str, Any],
) -> dict[str, Any]:
    """Try every requested change of ``record`` on a copy of ``plan``.

    The changes of one group are tried together first, because some only agree with each
    other (a quantity and its amount), and then one at a time.

    Returns:
        One row for each requested change with its outcome, and every calculated value that
        the accepted changes move, before and after.

    Raises:
        ValueReviewError: The record is not an intact review of ``inventory``.
    """
    verify_review_record(record, inventory)
    groups = {row["key"]: row["group"] for row in inventory["rows"]}
    rows: list[dict[str, Any]] = []
    waiting: dict[str, list[dict[str, Any]]] = {}
    for change in record["summary"]["needs_change"]:
        row = {k: change.get(k) for k in ("key", "current", "proposed", "note")}
        reason = _why_not_tried(change)
        row.update(outcome=NOT_TRIED, reason=reason)
        rows.append(row)
        if reason is None:
            waiting.setdefault(groups[row["key"]], []).append(row)

    _, before = _run(config, plan.request, ())
    accepted: list[dict[str, Any]] = []
    after = before

    def attempt(batch: list[dict[str, Any]]) -> bool:
        nonlocal after
        try:
            _, after = _run(config, plan.request, [*accepted, *batch])
        except (ValueError, TypeError, ArithmeticError) as exc:
            for row in batch:
                row.update(outcome=REFUSED, reason=str(exc))
            return False
        for row in batch:
            row.update(outcome=APPLIED, reason=None)
        accepted.extend(batch)
        return True

    for together in waiting.values():
        if not attempt(together) and len(together) > 1:
            for row in together:
                attempt([row])

    old = {r.key: r for r in calculated_values(before)}
    moved = [
        {"path": r.path, "unit": r.unit, "before": old[r.key].value, "after": r.value}
        for r in calculated_values(after)
        if r.key in old and old[r.key].value != r.value
    ]
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "about": PROJECT_NOTE,
        "review_record_sha256": record["record_sha256"],
        "inventory_sha256": inventory["inventory_sha256"],
        "changes": rows,
        "counts": {
            outcome: sum(row["outcome"] == outcome for row in rows)
            for outcome in (APPLIED, REFUSED, NOT_TRIED)
        },
        "moved_values": moved,
        "finance_eligible": False,
    }
    out["trial_sha256"] = config_sha256({"value_review_trial": out})
    return out


__all__ = [
    "APPLIED",
    "NOT_TRIED",
    "PROJECT_NOTE",
    "REFUSED",
    "SCHEMA",
    "try_review",
    "typed_value",
]
