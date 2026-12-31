"""A reader that tries several names for one setting is listed or explained (#3061).

A reader such as ``cfg.get("low", cfg.get("min"))`` takes the first name and ignores the
second, so a scenario stating both runs on one figure while showing the other. The names of
one setting therefore belong in one of the tables that refuse two different values. This
test finds the readers in the source. Each one is either in a table or listed with a reason
in ``config/setting_name_readers.yaml``; a new one fails until it is placed.

The search reads the source text. It finds ``or`` chains, a default that is another read,
conditional reads, a second read when the first is absent, loops over a written or module-level list of names, and calls to a
``first``-style helper. It can't see names that are put together while the program runs.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterator, Sequence

import pytest
import yaml

from finance import setting_names
from finance.cashflow_v14_params import _names_of_one_setting
from finance.wacc_v14 import _BUILD_UP_NAMES, _WACC_INPUT_NAMES

ROOT = Path(__file__).resolve().parents[2]
LISTED = ROOT / "config" / "setting_name_readers.yaml"
SOURCES = (
    "finance",
    "analytics",
    "api",
    "app",
    "solar_resource",
    "wind_resource",
    "hydro_resource",
)
_FIRST = re.compile(r"(^|_)(first|any_of|coalesce)(_|$)")


def _text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _name_read(node: ast.AST) -> str | None:
    """The one name that this expression reads, also inside a conversion."""
    if isinstance(node, ast.Subscript):
        return _text(node.slice)
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return _text(node.args[0]) if node.args else None
    for argument in node.args:
        path = _written(argument, {})
        if path and isinstance(argument, (ast.List, ast.Tuple)):
            return path[-1]
    texts = [text for text in map(_text, node.args) if text and text.isidentifier()]
    if len(texts) == 1 and _text(node.args[0]) is None:
        return texts[0]
    return next(filter(None, map(_name_read, node.args)), None)


def _is_get(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and len(node.args) == 2
    )


def _names_read(node: ast.AST) -> list[str]:
    """The names that this expression tries, in order."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return [name for value in node.values for name in _names_read(value)]
    if isinstance(node, ast.IfExp):
        return _names_read(node.body) + _names_read(node.orelse)
    if isinstance(node, ast.Call) and _is_get(node):
        first, second = _text(node.args[0]), _names_read(node.args[1])
        if first and second:
            return [first, *second]
    name = _name_read(node)
    return [name] if name else []


def _written(node: ast.AST, constants: dict[str, list[str]]) -> list[str]:
    """The names in a written list, or in a module-level list of names."""
    if isinstance(node, ast.Name):
        return constants.get(node.id, [])
    if isinstance(node, (ast.Tuple, ast.List)):
        names = [_text(item) for item in node.elts]
        if all(names):
            return [name for name in names if name]
    return []


def _constants(tree: ast.Module) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                found[target.id] = _written(value, {})
    return found


def _tried(node: ast.AST, constants: dict[str, list[str]]) -> list[str]:
    if isinstance(node, (ast.BoolOp, ast.IfExp)) or _is_get(node):
        return _names_read(node)
    if isinstance(node, ast.For):
        if any(isinstance(inner, (ast.Return, ast.Break)) for inner in ast.walk(node)):
            return _written(node.iter, constants)
    if isinstance(node, ast.Call):
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name == "next" and node.args and isinstance(node.args[0], ast.GeneratorExp):
            return _written(node.args[0].generators[0].iter, constants)
        if _FIRST.search(name):
            return [
                names[-1]
                for argument in node.args
                for names in [
                    _written(argument, constants)
                    or [text for text in [_text(argument)] if text]
                ]
                if names
            ]
    return []


def _is_none_test(test: ast.AST, variable: str) -> str | None:
    """``"absent"`` or ``"stated"`` when the condition asks that of ``variable``."""
    for part in test.values if isinstance(test, ast.BoolOp) else [test]:
        if (
            isinstance(part, ast.Compare)
            and isinstance(part.left, ast.Name)
            and part.left.id == variable
            and isinstance(part.comparators[0], ast.Constant)
            and part.comparators[0].value is None
        ):
            return "absent" if isinstance(part.ops[0], ast.Is) else "stated"
        if isinstance(part, ast.UnaryOp) and isinstance(part.op, ast.Not):
            if isinstance(part.operand, ast.Name) and part.operand.id == variable:
                return "absent"
    return None


def _assigned(statement: ast.AST) -> tuple[str, list[str]] | None:
    """The variable that a statement fills from a read, and the names read."""
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target, value = statement.target, statement.value
    else:
        return None
    if not isinstance(target, ast.Name):
        return None
    names = _names_read(value)
    return (target.id, names) if names else None


def _statements(node: ast.AST, block: str) -> list[ast.stmt]:
    found = getattr(node, block, None)
    return found if isinstance(found, list) else []


def _tried_in_turn(body: Sequence[ast.stmt]) -> Iterator[list[str]]:
    """Names read one after the other: the next only when the one before is absent."""
    for index, statement in enumerate(body):
        first = _assigned(statement)
        if first is None:
            continue
        variable, names = first
        for following in body[index + 1 :]:
            if not isinstance(following, ast.If):
                again = _assigned(following)
                if again is not None and again[0] == variable:
                    break
                continue
            asked = _is_none_test(following.test, variable)
            if asked == "absent":
                for inner in ast.walk(following):
                    second = _assigned(inner)
                    if second is not None and second[0] == variable:
                        names = [*names, *second[1]]
            elif asked == "stated" and isinstance(following.body[-1], ast.Return):
                after = body[body.index(following) + 1 :]
                second = _assigned(after[0]) if after else None
                if second is not None and len(after) > 1:
                    if (
                        isinstance(after[1], ast.If)
                        and _is_none_test(after[1].test, second[0]) == "stated"
                    ):
                        names = [*names, *second[1]]
                break
        yield names


def readers(source: str) -> set[tuple[str, tuple[str, ...]]]:
    """Each function in ``source`` that tries several names, with those names."""
    tree = ast.parse(source)
    constants = _constants(tree)

    def walk(node: ast.AST, function: str) -> Iterator[tuple[str, tuple[str, ...]]]:
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else function
            )
            in_turn = (
                found
                for block in ("body", "orelse")
                for found in _tried_in_turn(_statements(child, block))
            )
            for tried in (_tried(child, constants), *in_turn):
                names = tuple(dict.fromkeys(tried))
                if len(names) > 1:
                    yield inner, names
            yield from walk(child, inner)

    return set(walk(tree, "module"))


def _tables() -> list[set[str]]:
    groups: list[Sequence[Sequence[str]]] = [
        *_names_of_one_setting(),
        *setting_names.TECHNOLOGY_NAMES,
        *setting_names.CHECKED_NAMES,
    ]
    return [
        *({path[-1].lower() for path in group} for group in groups),
        *(
            {name.lower() for name in names}
            for names in (
                *_WACC_INPUT_NAMES,
                *_BUILD_UP_NAMES,
                *setting_names.SECTION_NAMES,
                *setting_names.DRIVER_NAMES,
                setting_names.DRIVER_LIST_NAMES,
            )
        ),
    ]


def _outside_the_tables() -> set[tuple[str, str, str]]:
    tables = _tables()
    found = set()
    for folder in SOURCES:
        for path in sorted((ROOT / folder).rglob("*.py")):
            place = path.relative_to(ROOT).as_posix()
            for function, names in readers(path.read_text(encoding="utf-8")):
                lowered = {name.lower() for name in names}
                # One name in several capitals is refused when the scenario is read.
                if len(lowered) == 1 or any(lowered <= table for table in tables):
                    continue
                found.add((place, function, ", ".join(names)))
    return found


def _listed() -> dict[tuple[str, str, str], str]:
    content = yaml.safe_load(LISTED.read_text(encoding="utf-8"))
    reasons = content["reasons"]
    listed = {}
    for entry in content["readers"]:
        listed[(entry["file"], entry["function"], entry["names"])] = reasons[
            entry["reason"]
        ]
    assert len(listed) == len(content["readers"]), "an entry is written twice"
    return listed


def test_each_reader_of_several_names_is_in_a_table_or_explained() -> None:
    found, listed = _outside_the_tables(), set(_listed())
    assert not found - listed, (
        "these readers try several names; put the names in a table that refuses two "
        f"different values, or explain them in {LISTED.name}: {sorted(found - listed)}"
    )
    assert not listed - found, f"no longer in the code: {sorted(listed - found)}"


def test_each_explanation_is_used_and_says_something() -> None:
    content = yaml.safe_load(LISTED.read_text(encoding="utf-8"))
    used = {entry["reason"] for entry in content["readers"]}
    assert used == set(content["reasons"])
    assert all(len(reason.split()) >= 8 for reason in content["reasons"].values())


@pytest.mark.parametrize(
    "line",
    [
        'x = cfg.get("alpha", cfg.get("beta"))',
        'x = cfg.get("alpha") or cfg.get("beta")',
        'x = cfg["alpha"] if "alpha" in cfg else cfg["beta"]',
        'x = float(cfg.get("alpha") or cfg.get("beta") or 0.0)',
        'x = _number(cfg, "alpha") or _number(cfg, "beta")',
        'x = resolve_first(cfg, ("wind", "alpha"), ("wind", "beta"))',
        "x = next((cfg[k] for k in NAMES if k in cfg), None)",
        "for k in NAMES:\n        if k in cfg:\n            return cfg[k]",
        'for k in ("alpha", "beta"):\n        if k in cfg:\n            break',
        'x = nested(cfg, ["a", "alpha"]) or nested(cfg, ["a", "beta"])',
        'x = cfg.get("alpha")\n    if x is None:\n        x = cfg.get("beta")',
        'x = cfg.get("alpha")\n    if x is not None:\n        return x\n'
        '    y = cfg.get("beta")\n    if y is not None:\n        return y',
    ],
)
def test_the_search_finds_each_way_of_trying_two_names(line: str) -> None:
    source = f'NAMES = ("alpha", "beta")\n\ndef read(cfg):\n    {line}\n'
    assert ("read", ("alpha", "beta")) in readers(source)
