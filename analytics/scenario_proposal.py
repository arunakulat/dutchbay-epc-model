"""Turn a run intake record into a proposed copy of its scenario file (#2698).

A run that is given a record uses the answers on a copy in memory. This module writes the
same answers, and the values typed over the scenario's own rows on the questionnaire page,
into a copy of the scenario *file*, so that nobody has to retype them. It is one module for
every scenario and names no project.

The text is edited in place: comments, order and number formats stay as they are. After the
edit the text is read again and must equal the intended scenario exactly, or it is refused.

A proposal decides nothing. No committed scenario is written, no evidence is upgraded, and
every changed term is labelled a placeholder until the owner says otherwise.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Final, Mapping, Sequence

import yaml

from analytics.lender_terms import ANSWERED_TEXT
from analytics.lender_terms import BLOCK as LENDER_BLOCK
from analytics.lender_terms import PLACEHOLDER, tested_range
from analytics.loader.unique_keys import DuplicateKeyError, load_unique_yaml
from analytics.run_intake import (
    RunIntakeError,
    apply_intake_to_scenario,
    load_intake_catalog,
    verify_intake_record,
)
from analytics.run_intake_editable_fields import classify_value, display_value
from analytics.run_intake_field_semantics import evidence_register_entry
from analytics.run_manifest import config_sha256

#: Keys of the ``lender_terms`` block that only a record applied to a run can give.
_RUN_ONLY: Final = ("documents", "record_sha256")
_NOT_SET: Final = "(not set)"
_YES_NO: Final[Mapping[str, bool]] = {
    "yes": True,
    "true": True,
    "no": False,
    "false": False,
}
_TURBINE_MODEL: Final = "turbine.model"
_ADD_NEW: Final = "__new_"

#: The results the change list compares, by the evaluator's own names.
RESULTS: Final = (
    "project_irr",
    "project_npv",
    "equity_irr",
    "equity_npv",
    "min_dscr",
    "llcr",
    "max_debt_usd",
    "discount_rate_used",
)

#: Shown when the model reports no such result, such as an IRR that has no root.
NOT_DEFINED: Final = "not defined"

Path = tuple[Any, ...]


class ScenarioProposalError(ValueError):
    """The record cannot be turned into a proposed scenario file."""


@dataclass(frozen=True)
class Change:
    """One value the proposal changes."""

    path: Path
    before: Any
    after: Any
    #: True when the scenario did not state the value at all.
    added: bool

    @property
    def dotted(self) -> str:
        """The place in the scenario, for people."""
        return ".".join(str(part) for part in self.path)


@dataclass(frozen=True)
class Proposal:
    """A proposed scenario file and what a person needs to judge it."""

    file: str
    text: str
    scenario: Mapping[str, Any]
    changes: tuple[Change, ...]
    notes: tuple[str, ...]


# --- the text -------------------------------------------------------------------------


def _literal(value: Any) -> str:
    """``value`` as it is written on one YAML line."""
    text = yaml.safe_dump(
        value, default_flow_style=True, sort_keys=False, width=math.inf
    )
    return text.removesuffix("\n").removesuffix("\n...").strip()


def _children(node: yaml.Node) -> list[tuple[Any, yaml.Node, yaml.Node]]:
    if isinstance(node, yaml.MappingNode):
        loader = yaml.SafeLoader("")
        return [(loader.construct_object(k, deep=True), k, v) for k, v in node.value]
    if isinstance(node, yaml.SequenceNode):
        return [(index, item, item) for index, item in enumerate(node.value)]
    return []


def _last_line_end(text: str, node: yaml.Node) -> int:
    """Where the line that ends ``node`` ends. A block's own end mark is too late."""
    while isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        if isinstance(last, tuple):
            key, value = last
            node = value if value.end_mark.index > key.end_mark.index else key
        else:
            node = last
    end = int(node.end_mark.index)
    if text[end - 1 : end] == "\n":
        return end - 1
    found = text.find("\n", end)
    return len(text) if found < 0 else found


def _set_in_text(text: str, path: Path, value: Any) -> str:
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    where = ".".join(str(part) for part in path)
    if node is None:
        raise ScenarioProposalError("the scenario file is empty")
    rest = list(path)
    key_node = node
    while rest:
        found = [(k, v) for name, k, v in _children(node) if name == rest[0]]
        if not found:
            break
        key_node, node = found[-1]
        rest.pop(0)
    for part in reversed(rest[1:] if isinstance(node, yaml.MappingNode) else rest):
        value = {part: value}
    if isinstance(node, yaml.ScalarNode):
        start, end = node.start_mark.index, node.end_mark.index
        if start == end:  # "key:" with nothing after it
            start = end = text.index(":", key_node.end_mark.index) + 1
            return f"{text[:start]} {_literal(value)}{text[end:]}"
        tail = "\n" if text[end - 1 : end] == "\n" else ""
        return f"{text[:start]}{_literal(value)}{tail}{text[end:]}"
    if not rest or not isinstance(node, yaml.MappingNode):
        raise ScenarioProposalError(
            f"{where}: this value is a list or a block, so change it by hand"
        )
    entry = f"{_literal(rest[0])}: {_literal(value)}"
    if node.flow_style:
        end = node.end_mark.index - 1
        comma = ", " if node.value else ""
        return f"{text[:end].rstrip()}{comma}{entry}{text[end:]}"
    end = _last_line_end(text, node)
    indent = " " * node.value[0][0].start_mark.column
    return f"{text[:end]}\n{indent}{entry}{text[end:]}"


def _same(before: Any, after: Any) -> bool:
    """Equal in kind and value. ``50`` and ``50.0`` are the same number."""
    numbers = all(
        isinstance(v, (int, float)) and not isinstance(v, bool) for v in (before, after)
    )
    return (numbers or type(before) is type(after)) and bool(before == after)


def _compare(before: Any, after: Any, path: Path = ()) -> list[Change]:
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        gone = [key for key in before if key not in after]
        if gone:
            raise ScenarioProposalError(
                f"{'.'.join(map(str, path))}: a proposal never removes {gone}"
            )
        found: list[Change] = []
        for key, value in after.items():
            if key in before:
                found += _compare(before[key], value, (*path, key))
            else:
                found.append(Change((*path, key), None, value, True))
        return found
    if (
        isinstance(before, list)
        and isinstance(after, list)
        and len(before) == len(after)
    ):
        return [
            change
            for index, pair in enumerate(zip(before, after, strict=True))
            for change in _compare(*pair, (*path, index))
        ]
    if _same(before, after):
        return []
    return [Change(path, before, after, False)]


def edit_yaml_text(text: str, after: Mapping[str, Any]) -> str:
    """Return ``text`` changed so that it reads as ``after``, with its comments kept.

    Raises:
        ScenarioProposalError: If the edit cannot be made without rewriting a list or a
            block, or the edited text does not read as ``after`` exactly.
    """
    edited = text
    for change in _compare(yaml.safe_load(text), after):
        edited = _set_in_text(edited, change.path, change.after)
    try:
        exact = not _compare(yaml.safe_load(edited), after)
    except (yaml.YAMLError, ScenarioProposalError):
        exact = False
    if not exact:
        raise ScenarioProposalError(
            "the edited file does not read as the intended scenario; change it by hand"
        )
    return edited


# --- the values typed over the scenario's own rows --------------------------------------


def _leaves(node: Any, path: Path = ()) -> list[tuple[Path, Any]]:
    if isinstance(node, Mapping):
        return [leaf for key in node for leaf in _leaves(node[key], (*path, key))]
    return [(path, node)]


def _typed(where: str, typed: str, current: Any) -> Any:
    """What a person typed, as the kind of value the scenario holds there."""
    if not typed:
        raise ScenarioProposalError(
            f"{where}: the box is empty; type a value, or put the present one back"
        )
    if isinstance(current, bool):
        if typed.lower() not in _YES_NO:
            raise ScenarioProposalError(f"{where}: answer yes or no, not {typed!r}")
        return _YES_NO[typed.lower()]
    if isinstance(current, (int, float)):
        try:
            number = float(typed)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise ScenarioProposalError(f"{where}: {typed!r} is not a plain number")
        whole = isinstance(current, int) and number.is_integer()
        return int(number) if whole else number
    if isinstance(current, date):
        try:
            return type(current).fromisoformat(typed)
        except ValueError as exc:
            raise ScenarioProposalError(f"{where}: {typed!r} is not a date") from exc
    if current is None:
        value = yaml.safe_load(_literal(typed) if ": " in typed else typed)
        return typed if isinstance(value, (list, Mapping)) else value
    return typed


def _same_turbine(typed: str, current: Any) -> bool:
    """True when the page's turbine list gave another name for the present turbine."""
    from analytics.run_intake_power_curves import list_power_curve_catalog

    return any(
        typed == curve.get("key")
        and current in (curve.get("key"), curve.get("label"), curve.get("model"))
        for curve in list_power_curve_catalog()
    )


def typed_changes(
    scenario: Mapping[str, Any], file: str, rows: Mapping[str, Any]
) -> dict[Path, Any]:
    """The rows of ``file`` that a person changed on the page, by place in the scenario.

    The page sends back every row it showed, so a row that still shows the present value
    is not a change.

    Raises:
        ScenarioProposalError: If a row is not in the scenario, is calculated by the model,
            or holds something other than the kind of value the scenario has there.
    """
    places: dict[str, list[tuple[Path, Any]]] = {}
    for path, value in _leaves(scenario):
        places.setdefault(".".join(str(p) for p in path), []).append((path, value))
    found: dict[Path, Any] = {}
    for row, raw in rows.items():
        member, _, dotted = row.partition("|")
        if member != file:
            continue
        typed = "" if raw is None else str(display_value(raw)).strip()
        match = places.get(dotted, [])
        if len(match) != 1:
            raise ScenarioProposalError(
                f"{dotted}: the scenario file no longer has this row; "
                "fill in the page again"
            )
        path, current = match[0]
        if typed == display_value(current).strip():
            continue
        if classify_value(dotted, current, file_is_screening=False) == "calculated":
            raise ScenarioProposalError(
                f"{dotted}: the model calculates this, or it is a list; "
                "it cannot be typed in"
            )
        if typed.startswith(_ADD_NEW):
            raise ScenarioProposalError(f"{dotted}: the new entry was not saved")
        if dotted.endswith(_TURBINE_MODEL) and _same_turbine(typed, current):
            continue
        value = _typed(dotted, typed, current)
        if not _same(current, value):
            found[path] = value
    return found


# --- the proposal ---------------------------------------------------------------------


def _set(root: dict[str, Any], path: Path, value: Any) -> None:
    node: Any = root
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value


def _as_a_file_may_say(scenario: dict[str, Any], before: Mapping[str, Any]) -> None:
    """Take out of the lender block what only a run may claim (see ``lender_terms.md``)."""
    block = scenario.get(LENDER_BLOCK)
    if not isinstance(block, dict):
        return
    for key in _RUN_ONLY:
        block.pop(key, None)
    old = before.get(LENDER_BLOCK)
    old_status = old.get("status") if isinstance(old, Mapping) else None
    status = block.get("status")
    if isinstance(status, dict):
        for name in [name for name, value in status.items() if value in ANSWERED_TEXT]:
            if isinstance(old_status, Mapping) and name in old_status:
                status[name] = PLACEHOLDER
            else:  # a term without a status is already shown as a placeholder
                del status[name]
        if not status and old_status is None:
            del block["status"]
    if not block and old is None:
        del scenario[LENDER_BLOCK]


def _term_paths() -> dict[str, str]:
    """Scenario path of each loan and power purchase term, to its name."""
    return {
        field.scenario_source: field.id.split(".", 1)[1]
        for field in load_intake_catalog().fields
        if field.section == LENDER_BLOCK and field.scenario_source
    }


def _notes(
    before: Mapping[str, Any], changes: Sequence[Change], typed: Mapping[Path, Any]
) -> list[str]:
    notes: list[str] = []
    for change in changes:
        entry = evidence_register_entry(before, change.dotted)
        if entry is not None:
            notes.append(
                f"`{change.dotted}`: the scenario's evidence register entry "
                f"`{entry['key']}` describes the old value. Update it by hand."
            )
        if change.path in typed:
            tested = tested_range(before, change.dotted)
            if tested is not None:
                notes.append(
                    f"`{change.dotted}`: the scenario tests this over {tested[0]:g} to "
                    f"{tested[1]:g}. The proposal does not move that range, so the risk "
                    "results would not follow the new value."
                )
    if changes and "expected_results" in before:
        notes.append(
            "`expected_results` holds the results of the old values. Update it from a new "
            "run."
        )
    return notes


def propose_scenario(
    text: str,
    file: str,
    record: Mapping[str, Any],
    *,
    checked_on: date | None = None,
) -> Proposal:
    """Return the scenario file ``text`` with the answers of ``record`` in it.

    Answers to the questionnaire apply only to the scenario that the record names. A value
    typed over a row applies to the file that the row names, which for a combined scenario
    is one of its members.

    Raises:
        ScenarioProposalError: If the record is not for this file, no longer matches it, or
            holds a value that the scenario cannot take.
    """
    try:
        before = load_unique_yaml(text, file)
    except DuplicateKeyError as exc:
        raise ScenarioProposalError(str(exc)) from exc
    if not isinstance(before, dict):
        raise ScenarioProposalError(f"{file} does not hold a scenario")
    after: dict[str, Any] = copy.deepcopy(before)
    applied: list[str] = []
    named = record.get("scenario")
    own = isinstance(named, Mapping) and named.get("file") == file
    rows = record.get("yaml_field_values") or {}
    try:
        catalog = load_intake_catalog()
        verify_intake_record(record, catalog)
        if not own and not any(row.startswith(f"{file}|") for row in rows):
            raise ScenarioProposalError(f"the record was not made for {file}")
        typed = typed_changes(before, file, rows) if own or rows else {}
        terms = _term_paths()
        for path, value in typed.items():
            _set(after, path, value)
        if own:
            if record.get("scenario_config_sha256") != config_sha256(before):
                raise ScenarioProposalError(
                    f"{file} has changed since the questionnaire was saved, or the "
                    "record is an older kind; fill in the page again"
                )
            answers = record["answers"]
            for path in typed:
                term = terms.get(".".join(str(p) for p in path))
                fid = f"{LENDER_BLOCK}.{term}"
                if term and answers[fid]["status"] == "provided":
                    raise ScenarioProposalError(
                        f"{fid}: answered in its question and typed over the scenario's "
                        "row; keep one"
                    )
            after, applied = apply_intake_to_scenario(
                after, record, checked_on=checked_on
            )
    except RunIntakeError as exc:
        raise ScenarioProposalError(str(exc)) from exc
    _as_a_file_may_say(after, before)
    status = after.get(LENDER_BLOCK)
    status = status.get("status") if isinstance(status, dict) else None
    for path in typed:
        term = terms.get(".".join(str(p) for p in path))
        if term and isinstance(status, dict) and term in status:
            status[term] = PLACEHOLDER
    changes = tuple(_compare(before, after))
    notes = _notes(before, changes, typed)
    if own:
        unused = sorted(
            fid
            for fid, answer in record["answers"].items()
            if answer["status"] == "provided" and fid not in applied
        )
        if unused:
            notes.append(
                "Answered, and not part of a scenario file: "
                + ", ".join(f"`{fid}`" for fid in unused)
                + ". They stay in the record."
            )
        documents = [
            f.id for f in catalog.fields if f.kind == "document" and f.id in applied
        ] + sorted(record.get("ann_answers") or {})
        if documents:
            notes.append(
                "Documents and evidence notes stay in the record, because a scenario file "
                "cannot claim them: " + ", ".join(f"`{d}`" for d in documents) + "."
            )
        if record.get("site_coordinates") and "site.latitude" not in applied:
            notes.append(
                "The site coordinates stay in the record, because this scenario has no "
                "`resource.era5` block to hold them."
            )
    else:
        notes.append(
            "This file is one member of a combined scenario. The record does not show "
            "whether it changed after the page was filled in, so check each old value."
        )
    return Proposal(file, edit_yaml_text(text, after), after, changes, tuple(notes))


# --- the change list ------------------------------------------------------------------


def compare_results(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[tuple[str, Any, Any]]:
    """The model's main results for both scenarios. Empty when it gives none for either.

    Raises:
        ScenarioProposalError: If the model accepts the present scenario and refuses the
            proposed one.
    """
    from analytics.evaluation_v14 import evaluate_with_overrides

    try:
        old = evaluate_with_overrides(raw_config=copy.deepcopy(dict(before)))
    except (
        Exception
    ):  # noqa: BLE001 - a combined or construction scenario has no such run
        return []
    try:
        new = evaluate_with_overrides(raw_config=copy.deepcopy(dict(after)))
    except Exception as exc:  # noqa: BLE001 - any refusal is the answer here
        raise ScenarioProposalError(
            f"the model refuses the proposed scenario: {exc}"
        ) from exc
    return [
        (name, old.get(name, NOT_DEFINED), new.get(name, NOT_DEFINED))
        for name in RESULTS
    ]


def _figure(value: Any) -> str:
    return f"{value:,.6f}" if isinstance(value, (int, float)) else str(value)


def _cell(value: Any) -> str:
    text = _literal(value) if isinstance(value, (list, Mapping)) else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def render_changes(
    proposal: Proposal,
    results: Sequence[tuple[str, Any, Any]],
    *,
    record_sha256: str,
    base_sha256: str,
) -> str:
    """The change list that goes beside the proposed file."""
    lines = [
        f"# Proposed changes to `{proposal.file}`",
        "",
        "This is a proposal. The scenario in the repository is unchanged. Putting it there "
        "is the owner's decision, with its effect on the results and a new `VERSION`.",
        "",
        f"- Questionnaire record: `{record_sha256}`",
        f"- Scenario file it starts from: `{base_sha256}`",
        "",
        "## Values",
        "",
    ]
    if proposal.changes:
        lines += ["| Place | Now | Proposed |", "|---|---|---|"]
        lines += [
            f"| `{c.dotted}` | {'not stated' if c.added else _cell(c.before)} "
            f"| {_cell(c.after)} |"
            for c in proposal.changes
        ]
    else:
        lines.append("None. The record holds no value that changes this file.")
    lines += ["", "## Results", ""]
    if results:
        lines += ["| Result | Now | Proposed |", "|---|---|---|"]
        lines += [
            f"| `{name}` | {_figure(a)} | {_figure(b)} |" for name, a, b in results
        ]
        lines += [
            "",
            "Both columns come from the same model on this computer. Wind, solar and risk "
            "studies are not run again, so an answer that only they read does not show here.",
        ]
    else:
        lines.append("The model gives no results for this file on its own.")
    if proposal.notes:
        lines += ["", "## Before it is accepted", ""]
        lines += [f"- {note}" for note in proposal.notes]
    return "\n".join(lines) + "\n"


__all__ = [
    "RESULTS",
    "Change",
    "Proposal",
    "ScenarioProposalError",
    "compare_results",
    "edit_yaml_text",
    "propose_scenario",
    "render_changes",
    "typed_changes",
]
