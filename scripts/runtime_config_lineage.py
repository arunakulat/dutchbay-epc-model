"""Read-only submitted YAML to resolved native configuration lineage.

No inference of an override's cause or owner's approval from a value match.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections.abc import Hashable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent
from yaml.nodes import MappingNode

from analytics.run_manifest import config_sha256

if not TYPE_CHECKING and __package__:
    from scripts.verify_native_artifact_receipt import ArtifactReceiptError, _json
else:
    from verify_native_artifact_receipt import ArtifactReceiptError, _json

SCHEMA: Literal["dutchbay.runtime-config-lineage.v1"] = (
    "dutchbay.runtime-config-lineage.v1"
)
_EXPECTATION = "dutchbay.runtime-config-lineage-expectation.v1"
_YAML_LIMIT = 2 * 1024 * 1024
_SUMMARY_LIMIT = 64 * 1024 * 1024
_MAX_DEPTH = 64  # arch01: operational JSON traversal recursion depth cap
_MAX_NODES = 50_000  # arch01: operational JSON traversal node count cap
FieldPath = tuple[str | int, ...]
LeafKind = Literal[
    "null", "boolean", "integer", "float", "string", "empty_mapping", "empty_sequence"
]
Scalar = str | bool | int | float | None


class LineageExpectation(BaseModel):
    """Pins must come from an independent retained channel."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    schema_id: Literal["dutchbay.runtime-config-lineage-expectation.v1"]
    submitted_yaml_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    summary_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    resolved_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    invocation_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Leaf:
    kind: LeafKind
    # Empty collection types retain their own kind; no scalar value.
    value: Scalar

    def identity(self) -> tuple[LeafKind, str]:
        return self.kind, json.dumps(self.value, allow_nan=False, ensure_ascii=True)


@dataclass(frozen=True)
class FieldLineage:
    path: FieldPath
    submitted: Leaf | None
    resolved: Leaf | None
    change: Literal["added", "removed", "changed", "unchanged"]


@dataclass(frozen=True)
class RuntimeConfigLineage:
    schema: Literal["dutchbay.runtime-config-lineage.v1"]
    submitted_yaml_sha256: str
    submitted_config_sha256: str
    summary_sha256: str
    resolved_config_sha256: str
    invocation_config_sha256: str
    submitted_leaves: int
    resolved_leaves: int
    fields: tuple[FieldLineage, ...]
    invocation_payload_reconstructed: Literal[False] = False
    owner_authority_established: Literal[False] = False
    effective_values_admitted: Literal[0] = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, allow_nan=False)


class _UniqueLoader(yaml.SafeLoader):
    """Restrictive consumer parser; not a replacement for the scenario loader."""

    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[Hashable, Any]:
        result: dict[Hashable, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if type(key) is not str or key in result:
                raise ArtifactReceiptError("duplicate or non-string YAML key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _require(condition: bool, label: str) -> None:
    if not condition:
        raise ArtifactReceiptError(label)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _mapping(value: Any, label: str) -> dict[str, Any]:
    _require(
        isinstance(value, dict) and all(type(k) is str for k in value),
        f"invalid mapping: {label}",
    )
    return dict(value)


def _load_yaml(raw: bytes) -> dict[str, Any]:
    depth = count = 0
    try:
        for event in yaml.parse(raw, Loader=yaml.SafeLoader):
            count += 1
            _require(count <= 2 * _MAX_NODES, "YAML event bound exceeded")
            _require(
                not isinstance(event, AliasEvent)
                and getattr(event, "anchor", None) is None,
                "YAML aliases and anchors unsupported",
            )
            if isinstance(event, CollectionStartEvent):
                depth += 1
                _require(depth <= _MAX_DEPTH, "YAML depth bound exceeded")
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
        return _mapping(yaml.load(raw, Loader=_UniqueLoader), "submitted YAML")
    except (yaml.YAMLError, RecursionError, UnicodeError) as exc:
        raise ArtifactReceiptError("invalid submitted YAML") from exc


def _flatten(root: dict[str, Any]) -> dict[FieldPath, Leaf]:
    leaves: dict[FieldPath, Leaf] = {}
    count = 0

    def visit(value: Any, path: FieldPath) -> None:
        nonlocal count
        count += 1
        _require(
            count <= _MAX_NODES and len(path) <= _MAX_DEPTH,
            "configuration tree bound exceeded",
        )
        if isinstance(value, dict):
            _require(all(type(k) is str for k in value), "non-string configuration key")
            if not value:
                leaves[path] = Leaf("empty_mapping", None)
            for k, v in value.items():
                visit(v, (*path, k))
        elif isinstance(value, list):
            if not value:
                leaves[path] = Leaf("empty_sequence", None)
            for i, v in enumerate(value):
                visit(v, (*path, i))
        elif value is None:
            leaves[path] = Leaf("null", None)
        elif type(value) is bool:
            leaves[path] = Leaf("boolean", value)
        elif type(value) is int:
            leaves[path] = Leaf("integer", value)
        elif type(value) is float:
            _require(math.isfinite(value), "nonfinite configuration value")
            leaves[path] = Leaf("float", value)
        elif type(value) is str:
            leaves[path] = Leaf("string", value)
        else:
            raise ArtifactReceiptError("unsupported configuration value type")

    visit(root, ())
    return leaves


def audit_runtime_config(
    submitted_yaml: bytes, summary_json: bytes, *, expected: LineageExpectation
) -> RuntimeConfigLineage:
    """Compare pinned submitted and resolved configurations without editing or loading the model."""
    _require(
        0 < len(submitted_yaml) <= _YAML_LIMIT
        and 0 < len(summary_json) <= _SUMMARY_LIMIT,
        "configuration evidence byte bound exceeded",
    )
    _require(
        _sha(submitted_yaml) == expected.submitted_yaml_sha256,
        "submitted YAML digest mismatch",
    )
    _require(_sha(summary_json) == expected.summary_sha256, "summary digest mismatch")
    submitted = _load_yaml(submitted_yaml)
    try:
        summary = _mapping(_json(summary_json), "summary")
    except RecursionError as exc:
        raise ArtifactReceiptError("summary nesting exceeded") from exc
    _require(summary.get("status") == "success", "native summary not successful")
    resolved = _mapping(
        _mapping(summary.get("scenario_result"), "scenario_result").get("config"),
        "resolved config",
    )
    manifest = _mapping(summary.get("run_manifest"), "run_manifest")
    emitter = _mapping(summary.get("emitter_receipt"), "emitter_receipt")
    # The historical invocation hash is a distinct claim, not a hash of the
    # submitted YAML or the resolved config. Do not invent an invocation payload.
    _require(
        emitter.get("config_sha256") == expected.invocation_config_sha256,
        "invocation digest mismatch",
    )
    a, b = _flatten(submitted), _flatten(resolved)
    _require(
        config_sha256(resolved)
        == manifest.get("config_sha256")
        == expected.resolved_config_sha256,
        "resolved configuration digest mismatch",
    )
    fields: list[FieldLineage] = []
    for path in sorted(
        a.keys() | b.keys(), key=lambda k: json.dumps(k, ensure_ascii=True)
    ):
        old, new = a.get(path), b.get(path)
        change: Literal["added", "removed", "changed", "unchanged"]
        if old is None:
            change = "added"
        elif new is None:
            change = "removed"
        elif old.identity() != new.identity():
            change = "changed"
        else:
            change = "unchanged"
        fields.append(FieldLineage(path, old, new, change))
    return RuntimeConfigLineage(
        SCHEMA,
        expected.submitted_yaml_sha256,
        config_sha256(submitted),
        expected.summary_sha256,
        expected.resolved_config_sha256,
        expected.invocation_config_sha256,
        len(a),
        len(b),
        tuple(fields),
    )


def _bounded_read(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, "configuration evidence byte bound exceeded")
    return raw


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submitted-yaml", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--expectation", required=True, type=Path)
    args = parser.parse_args()
    expected = LineageExpectation.model_validate(
        _json(
            _bounded_read(
                args.expectation, 65536  # arch01: operational 64 KiB read cap
            )
        )
    )
    print(
        audit_runtime_config(
            _bounded_read(args.submitted_yaml, _YAML_LIMIT),
            _bounded_read(args.summary, _SUMMARY_LIMIT),
            expected=expected,
        ).to_json()
    )


if __name__ == "__main__":
    main()
