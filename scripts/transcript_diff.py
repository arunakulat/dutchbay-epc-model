"""Deterministic differential review of two normalized transcript receipts.

T02a of #2208. Compares a prior and a current
``scripts.transcript_ingest.ImportReceipt`` and classifies every conversation
and visible message. Pure function: no filesystem, network, model, memory or
tracker access. Every result is private, untrusted candidate data; nothing is
accepted, deleted or applied without a separate authorized review.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if not TYPE_CHECKING and __package__:
    from . import transcript_ingest as ingest
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import transcript_ingest as ingest

Conversation = ingest.Conversation
ImportReceipt = ingest.ImportReceipt
VisibleMessage = ingest.VisibleMessage

SUPPORTED_SCHEMA = "transcript.graph-candidate.v1"

MessageStatus = Literal[
    "added", "unchanged", "changed", "absent_in_current", "branch_changed"
]
ConversationStatus = Literal[
    "added", "present", "absent_in_current", "current_node_changed"
]

# Fields whose difference under the same message identity is a conflict.
_IDENTITY_FIELDS = ("node_id", "parent_id", "role", "text_sha256")


@dataclass(frozen=True)
class MessageDiff:
    conversation_id: str
    message_id: str
    status: MessageStatus
    changed_fields: tuple[str, ...]
    prior_text_sha256: str | None
    current_text_sha256: str | None


@dataclass(frozen=True)
class ConversationDiff:
    conversation_id: str
    status: ConversationStatus
    prior_current_node: str | None
    current_current_node: str | None


@dataclass(frozen=True)
class DuplicateText:
    text_sha256: str
    locators: tuple[tuple[str, str], ...]  # (conversation_id, message_id), sorted


@dataclass(frozen=True)
class DiffReceipt:
    prior_source_sha256: str
    current_source_sha256: str
    conversations: tuple[ConversationDiff, ...]
    messages: tuple[MessageDiff, ...]
    duplicate_texts: tuple[DuplicateText, ...]
    conflict_count: int
    schema: str = "transcript.diff-candidate.v1"
    authority: str = "untrusted_unreviewed_private_candidate"
    disposition: str = "review_required_no_automatic_apply"


def _check(receipt: object, name: str) -> ImportReceipt:
    if not isinstance(receipt, ImportReceipt):
        raise ValueError(f"{name} is not a normalized ImportReceipt")
    if receipt.schema != SUPPORTED_SCHEMA:
        raise ValueError(f"{name} schema {receipt.schema!r} is not supported")
    seen: set[str] = set()
    for conv in receipt.conversations:
        if conv.conversation_id in seen:
            raise ValueError(f"{name} repeats a conversation identity")
        seen.add(conv.conversation_id)
        ids = [m.message_id for m in conv.messages]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{name} repeats a message identity")
        if any(m.conversation_id != conv.conversation_id for m in conv.messages):
            raise ValueError(f"{name} message is bound to another conversation")
    return receipt


def _by_conversation(receipt: ImportReceipt) -> dict[str, Conversation]:
    return {c.conversation_id: c for c in receipt.conversations}


def _message_diff(
    conv: str, mid: str, old: VisibleMessage | None, new: VisibleMessage | None
) -> MessageDiff:
    if old is None and new is not None:
        return MessageDiff(conv, mid, "added", (), None, new.text_sha256)
    if new is None and old is not None:
        return MessageDiff(conv, mid, "absent_in_current", (), old.text_sha256, None)
    if old is None or new is None:
        raise ValueError("message missing from both receipts")
    changed = tuple(f for f in _IDENTITY_FIELDS if getattr(old, f) != getattr(new, f))
    if changed:
        status: MessageStatus = "changed"
    elif old.active_branch != new.active_branch:
        status, changed = "branch_changed", ("active_branch",)
    else:
        status = "unchanged"
    return MessageDiff(conv, mid, status, changed, old.text_sha256, new.text_sha256)


def differential(prior: ImportReceipt, current: ImportReceipt) -> DiffReceipt:
    """Classify ``current`` against ``prior``; no I/O and no implicit apply."""
    before = _by_conversation(_check(prior, "prior"))
    after = _by_conversation(_check(current, "current"))
    conversations: list[ConversationDiff] = []
    messages: list[MessageDiff] = []
    for cid in sorted(before.keys() | after.keys()):
        old_c, new_c = before.get(cid), after.get(cid)
        old_node = old_c.current_node if old_c else None
        new_node = new_c.current_node if new_c else None
        c_status: ConversationStatus
        if old_c is None:
            c_status = "added"
        elif new_c is None:
            c_status = "absent_in_current"
        elif old_node != new_node:
            c_status = "current_node_changed"
        else:
            c_status = "present"
        conversations.append(ConversationDiff(cid, c_status, old_node, new_node))
        old_m = {m.message_id: m for m in (old_c.messages if old_c else ())}
        new_m = {m.message_id: m for m in (new_c.messages if new_c else ())}
        for mid in sorted(old_m.keys() | new_m.keys()):
            messages.append(_message_diff(cid, mid, old_m.get(mid), new_m.get(mid)))
    by_text: dict[str, set[tuple[str, str]]] = {}
    for conv in after.values():
        for m in conv.messages:
            by_text.setdefault(m.text_sha256, set()).add(
                (m.conversation_id, m.message_id)
            )
    duplicates = tuple(
        DuplicateText(digest, tuple(sorted(locs)))
        for digest, locs in sorted(by_text.items())
        if len(locs) > 1
    )
    return DiffReceipt(
        prior.source_sha256,
        current.source_sha256,
        tuple(conversations),
        tuple(messages),
        duplicates,
        sum(1 for m in messages if m.status == "changed"),
    )
