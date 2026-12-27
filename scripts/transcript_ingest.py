"""Offline candidate normalization of explicitly supplied conversation JSON.

No source authentication, authority extraction, filesystem access or persistence.
All returned text is private, untrusted data, not executable instructions.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal

MAX_BYTES = 16 * 1024 * 1024
MAX_CONVERSATIONS = 2000  # arch01: operational transcript ingest conversation cap
MAX_NODES = 100_000
MAX_TEXT = 1_000_000
MAX_DEPTH = 64  # arch01: operational JSON traversal recursion depth cap
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,256}")


@dataclass(frozen=True)
class VisibleMessage:
    conversation_id: str
    node_id: str
    message_id: str
    parent_id: str | None
    role: Literal["user", "assistant"]
    created_at: float | None
    text: str
    active_branch: bool
    text_sha256: str


@dataclass(frozen=True)
class Conversation:
    conversation_id: str
    current_node: str
    messages: tuple[VisibleMessage, ...]
    node_count: int
    excluded_count: int
    inactive_node_count: int


@dataclass(frozen=True)
class ImportReceipt:
    source_sha256: str
    source_bytes: int
    conversations: tuple[Conversation, ...]
    schema: str = "transcript.graph-candidate.v1"
    coverage: str = "partial_visible_text_only"
    authority: str = "untrusted_unreviewed_private_candidate"


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _bad_constant(_: str) -> Any:
    raise ValueError("nonfinite JSON constant")


def _depth(raw: str) -> None:
    # Bound nesting before the JSON parser; the parser checks syntax.
    depth = 0
    quoted = escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError("JSON nesting limit")
        elif char in "]}":
            depth -= 1


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def _id(value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError("invalid identifier")
    return value


def _timestamp(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid timestamp")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("invalid timestamp") from exc
    if not math.isfinite(number):
        raise ValueError("invalid timestamp")
    return number


def _visible(
    conv: str, node_id: str, parent: str | None, node: dict[str, Any], active: bool
) -> VisibleMessage | None:
    value = node.get("message")
    if value is None:
        return None
    msg = _mapping(value)
    author = _mapping(msg.get("author"))
    role = author.get("role")
    if role not in ("user", "assistant"):
        return None
    meta = _mapping(msg.get("metadata", {}))
    # Only clearly user-visible, all-recipient, plain text messages.
    for flag in ("is_visually_hidden_from_conversation", "is_user_system_message"):
        if flag in meta and type(meta[flag]) is not bool:
            raise ValueError("invalid visibility metadata")
        if meta.get(flag) is True:
            return None
    if msg.get("recipient") != "all" or msg.get("channel") not in (None, "final"):
        return None
    content = _mapping(msg.get("content"))
    if content.get("content_type") != "text":
        return None
    parts = content.get("parts")
    if not isinstance(parts, list) or any(not isinstance(p, str) for p in parts):
        return None
    if sum(len(p) for p in parts) + max(0, len(parts) - 1) > MAX_TEXT:
        raise ValueError("message text limit")
    text = "\n".join(parts)
    if not text:
        return None
    try:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError as exc:
        raise ValueError("invalid message text encoding") from exc
    visible_role: Literal["user", "assistant"] = (
        "user" if role == "user" else "assistant"
    )
    return VisibleMessage(
        conv,
        node_id,
        _id(msg.get("id")),
        parent,
        visible_role,
        _timestamp(msg.get("create_time")),
        text,
        active,
        digest,
    )


def _conversation(value: object, budget: int) -> Conversation:
    obj = _mapping(value)
    conv = _id(obj.get("id"))
    current = _id(obj.get("current_node"))
    graph = _mapping(obj.get("mapping"))
    if not graph or len(graph) > budget or current not in graph:
        raise ValueError("invalid or oversized conversation graph")
    parents: dict[str, str | None] = {}
    children: dict[str, tuple[str, ...]] = {}
    for node_id, raw_node in graph.items():
        _id(node_id)
        node = _mapping(raw_node)
        if _id(node.get("id")) != node_id or "parent" not in node:
            raise ValueError("node identity or parent missing")
        parent = node["parent"]
        parents[node_id] = None if parent is None else _id(parent)
        raw_children = node.get("children")
        if not isinstance(raw_children, list):
            raise ValueError("child list required")
        child_ids = tuple(_id(c) for c in raw_children)
        if len(set(child_ids)) != len(child_ids):
            raise ValueError("duplicate child")
        children[node_id] = child_ids
    roots = [n for n, p in parents.items() if p is None]
    if len(roots) != 1:
        raise ValueError("one graph root required")
    child_sets = {n: set(ids) for n, ids in children.items()}
    for n, p in parents.items():
        if p is not None and (p not in parents or n not in child_sets[p]):
            raise ValueError("missing parent or child link")
        if any(c not in parents or parents[c] != n for c in children[n]):
            raise ValueError("inconsistent child link")
    # Iterative graph traversal, no recursion, parent before child.
    order: list[str] = []
    seen: set[str] = set()
    stack = [roots[0]]
    while stack:
        n = stack.pop()
        if n in seen:
            raise ValueError("cyclic graph")
        seen.add(n)
        order.append(n)
        stack.extend(reversed(children[n]))
    if len(seen) != len(graph):
        raise ValueError("disconnected or cyclic graph")
    active: set[str] = set()
    cursor: str | None = current
    while cursor is not None:
        active.add(cursor)
        cursor = parents[cursor]
    messages: list[VisibleMessage] = []
    message_ids: set[str] = set()
    for n in order:
        m = _visible(conv, n, parents[n], graph[n], n in active)
        if m is not None:
            if m.message_id in message_ids:
                raise ValueError("duplicate visible message identity")
            message_ids.add(m.message_id)
            messages.append(m)
    return Conversation(
        conv,
        current,
        tuple(messages),
        len(graph),
        len(graph) - len(messages),
        len(graph) - len(active),
    )


def normalize(raw: bytes) -> ImportReceipt:
    """Normalize one supplied JSON conversation array; no I/O or implicit import."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("invalid input or byte limit")
    try:
        text = raw.decode("utf-8")
        _depth(text)
        value = json.loads(
            text, object_pairs_hook=_object, parse_constant=_bad_constant
        )
    except (UnicodeError, RecursionError, ValueError) as exc:
        raise ValueError("invalid or unsupported transcript JSON") from exc
    if not isinstance(value, list) or not 0 < len(value) <= MAX_CONVERSATIONS:
        raise ValueError("unsupported conversation array")
    conversations: list[Conversation] = []
    seen: set[str] = set()
    budget = MAX_NODES
    for entry in value:
        result = _conversation(entry, budget)
        if result.conversation_id in seen:
            raise ValueError("duplicate conversation identity")
        seen.add(result.conversation_id)
        budget -= result.node_count
        conversations.append(result)
    return ImportReceipt(
        hashlib.sha256(raw).hexdigest(), len(raw), tuple(conversations)
    )
