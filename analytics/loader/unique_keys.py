"""Read YAML or JSON and refuse a setting that is written twice.

``yaml.safe_load`` and ``json.loads`` keep the last of two equal keys and drop the first
without a message, so a second, empty ``risk_adjustment:`` block removes the first one and
changes the result. Every command that calculates a result from a scenario file reads it
through this module instead, except the PySAM cross-check, whose record is tied to its exact
code. Readers that only list, describe or label scenarios may still read plain YAML. The
module imports nothing from the engine, so any layer can use it.

Two keys of one mapping that differ only in capitals (``Tariff`` beside ``tariff``) are
refused as well: the engine finds its sections without regard to capitals, so only one of
them could count. A YAML merge (``<<: *base``) may still be overridden by an explicit key;
that is what a merge is for.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import Any

import yaml


class DuplicateKeyError(ValueError):
    """One mapping holds the same key twice, exactly or in other capitals."""


def _child(path: str, key: object) -> str:
    return f"{path}.{key}" if path else str(key)


class _UniqueKeyLoader(yaml.SafeLoader):
    """``SafeLoader`` that checks the parsed document before it builds any mapping.

    The check runs on the parsed nodes, not in ``construct_mapping``: resolving a merge
    rewrites a mapping's node, after which an overridden key would look like a repeated one.
    """

    def get_single_node(self) -> yaml.Node | None:
        node = super().get_single_node()
        if node is not None:
            self._refuse_repeats(node, "", set())
        return node

    def _refuse_repeats(self, node: yaml.Node, path: str, seen: set[int]) -> None:
        if id(node) in seen:  # an alias, which may also point to its own parent
            return
        seen.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            for index, item in enumerate(node.value):
                self._refuse_repeats(item, f"{path}[{index}]", seen)
        elif isinstance(node, yaml.MappingNode):
            first_lines: dict[Any, int] = {}
            for key_node, value_node in node.value:
                # A list or mapping cannot be a key; SafeLoader refuses it itself.
                if isinstance(key_node, yaml.ScalarNode):
                    is_merge = key_node.tag == "tag:yaml.org,2002:merge"
                    key = "<<" if is_merge else self.construct_object(key_node)
                    line = key_node.start_mark.line + 1
                    if key in first_lines:
                        raise DuplicateKeyError(
                            f"'{_child(path, key)}' is written twice, on lines "
                            f"{first_lines[key]} and {line}; keep one."
                        )
                    first_lines[key] = line
                    self._refuse_repeats(value_node, _child(path, key), seen)


def refuse_case_variants(data: Any, path: str = "") -> None:
    """Refuse a mapping, at any depth, with two keys that differ only in capitals.

    A key without a value states nothing, as in :func:`key_case_insensitive`.

    Raises:
        DuplicateKeyError: If there is one; the message names both keys.
    """
    _refuse_case_variants(data, path, set())


def _refuse_case_variants(data: Any, path: str, seen: set[int]) -> None:
    if not isinstance(data, (Mapping, list)) or id(data) in seen:
        return
    seen.add(id(data))
    if isinstance(data, list):
        for index, item in enumerate(data):
            _refuse_case_variants(item, f"{path}[{index}]", seen)
        return
    spellings: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(key, str) and value is not None:
            other = spellings.setdefault(key.casefold(), key)
            if other != key:
                raise DuplicateKeyError(
                    f"'{_child(path, other)}' and '{_child(path, key)}' are one setting "
                    "written twice; keep one."
                )
        _refuse_case_variants(value, _child(path, key), seen)


@lru_cache(maxsize=1024)
def _by_spelling(names: tuple[Any, ...]) -> dict[str, list[Any]] | None:
    """The names under their lower-case spelling, or ``None`` if one is no text.

    ``1`` and ``True`` are equal as cache keys but not as text, so such names aren't kept.
    """
    if not all(isinstance(name, str) for name in names):
        return None
    found: dict[str, list[Any]] = {}
    for name in names:
        found.setdefault(name.lower(), []).append(name)
    return found


def key_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    """Return the key of ``mapping`` that spells ``key`` in any capitals, or ``None``.

    This is the engine's one lookup for a section or term. A spelling without a value
    (an empty YAML block) states nothing, so it does not compete with one that has. One run
    asks this thousands of times of the same few sections, so the spellings of a set of
    names are kept; the values are looked at each time.

    Raises:
        DuplicateKeyError: If two spellings hold a value. Only one of them could count, so
            choosing one would drop the other without a message.
    """
    key_lower = key.lower()
    spellings = _by_spelling(tuple(mapping))
    if spellings is None:
        matches = [name for name in mapping if str(name).lower() == key_lower]
    else:
        matches = spellings.get(key_lower, [])
    if len(matches) < 2:
        return matches[0] if matches else None
    stated = [name for name in matches if mapping[name] is not None]
    if len(stated) > 1:
        raise DuplicateKeyError(
            f"{' and '.join(repr(str(name)) for name in stated)} are one setting written "
            "twice; keep one."
        )
    return stated[0] if stated else matches[0]


def lookup_case_insensitive(mapping: Mapping[str, Any], key: str) -> Any:
    """Return the value under the key that :func:`key_case_insensitive` finds."""
    name = key_case_insensitive(mapping, key)
    return None if name is None else mapping[name]


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(
                f"'{key}' is written twice in one object; keep one."
            )
        result[key] = value
    return result


def load_unique_yaml(text: str | bytes, label: object = None) -> Any:
    """``yaml.safe_load`` that refuses a setting written twice.

    Args:
        text: The YAML text. JSON text is YAML too.
        label: The file to name in a refusal.

    Raises:
        DuplicateKeyError: If one mapping holds a key twice, exactly or in other capitals.
        yaml.YAMLError: If the text is not valid YAML.
    """
    return _labelled(
        lambda: yaml.load(text, Loader=_UniqueKeyLoader),  # noqa: S506  # nosec B506
        label,
    )


def _reject_non_finite_json_constant(token: str) -> Any:
    raise ValueError(f"JSON must not contain non-finite constant {token!r}")


def load_unique_json(text: str, label: object = None) -> Any:
    """``json.loads`` that refuses duplicate keys and non-finite ``NaN``/``Infinity``."""
    return _labelled(
        lambda: json.loads(
            text,
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_non_finite_json_constant,
        ),
        label,
    )


def _labelled(read: Callable[[], Any], label: object) -> Any:
    try:
        data = read()
        refuse_case_variants(data)
    except DuplicateKeyError as exc:
        if label is None:
            raise
        raise DuplicateKeyError(f"{label}: {exc}") from exc
    return data
