"""Private transcript persistence contracts, redaction, and SQLite+FTS5 store.

T03a of #2208 (Option A owner decision): defines the public-repo contracts,
deterministic secret/credential redaction, receipt round-trip serialization,
resumable batch checkpoints, ``DutchBay_RAG`` chunk export protocol, and a
fail-closed, outside-Git owner-only (``0700``) SQLite WAL + FTS5 provenance
store.

No real transcripts, private storage paths, LanceDB/Ollama runtime imports, or
automatic git/tracker mutations live here. Persistence is opt-in
(``persist=False`` dry-run by default), and every stored item remains
``untrusted_unreviewed_private_candidate`` / ``pending_review`` until an
explicit human/agent review decision is recorded.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Iterator,
    Literal,
    Mapping,
    Protocol,
    Sequence,
    runtime_checkable,
)

if not TYPE_CHECKING and __package__:
    from . import transcript_diff as diff_mod
    from . import transcript_extract as extract_mod
    from . import transcript_ingest as ingest_mod
    from . import transcript_reconcile as reconcile_mod
else:  # mypy names scripts/ modules by basename (no __init__.py)
    import transcript_diff as diff_mod
    import transcript_extract as extract_mod
    import transcript_ingest as ingest_mod
    import transcript_reconcile as reconcile_mod

ImportReceipt = ingest_mod.ImportReceipt
Conversation = ingest_mod.Conversation
VisibleMessage = ingest_mod.VisibleMessage
DiffReceipt = diff_mod.DiffReceipt
ConversationDiff = diff_mod.ConversationDiff
MessageDiff = diff_mod.MessageDiff
DuplicateText = diff_mod.DuplicateText
ExtractionReceipt = extract_mod.ExtractionReceipt
Candidate = extract_mod.Candidate
ReconcileReceipt = reconcile_mod.ReconcileReceipt
Reconciliation = reconcile_mod.Reconciliation
RepoSnapshot = reconcile_mod.RepoSnapshot
SnapshotItem = reconcile_mod.SnapshotItem


def _default_private_root() -> Path:
    configured = os.environ.get("DUTCHBAY_TRANSCRIPT_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local" / "share" / "epc_transcripts" / "transcripts"


DEFAULT_PRIVATE_ROOT = _default_private_root()
STORAGE_SCHEMA = "transcript.private-store.v1"
CHUNK_SCHEMA = "transcript.rag-chunk.v1"
LEDGER_USER_VERSION = 2  # arch01: SQLite PRAGMA user_version schema tag

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_RELPATH_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")
_REPO_ROOT = Path(__file__).resolve().parents[1]

ReviewStatus = Literal["pending_review", "approved", "rejected", "superseded"]
_ALLOWED_REVIEW_TRANSITIONS: frozenset[str] = frozenset(
    {"approved", "rejected", "superseded"}
)

_REDACTION_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
            r"[\s\S]*?"
            r"-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED:private_key]",
    ),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,})\b"),
        "[REDACTED:github_token]",
    ),
    (
        "openai_key",
        re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{16,}\b"),
        "[REDACTED:openai_key]",
    ),
    (
        "aws_access_key",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        "[REDACTED:aws_access_key]",
    ),
    (
        "bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
        "Bearer [REDACTED:bearer_token]",
    ),
    (
        "url_credentials",
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s/@:]+:[^\s/@]+)@"),
        r"\1[REDACTED:url_credentials]@",
    ),
    (
        "secret_assignment",
        re.compile(
            r"\b((?:api_key|apikey|secret|password|passwd|token|auth_token|"
            r"access_token)\s*[:=]\s*[\"']?)([A-Za-z0-9._~+/=-]{12,})([\"']?)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:secret_assignment]\3",
    ),
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_sources(
    source_sha256 TEXT PRIMARY KEY,
    relpath TEXT NOT NULL UNIQUE,
    byte_size INTEGER NOT NULL,
    format TEXT NOT NULL,
    coverage TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batches(
    batch_id TEXT PRIMARY KEY,
    source_sha256 TEXT NOT NULL,
    source_bytes INTEGER NOT NULL,
    format TEXT NOT NULL,
    status TEXT NOT NULL,
    processed_conversations INTEGER NOT NULL,
    total_conversations INTEGER NOT NULL,
    checkpoint_cursor TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts(
    receipt_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    authority TEXT NOT NULL,
    disposition TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages(
    source_sha256 TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    parent_id TEXT,
    role TEXT NOT NULL,
    created_at REAL,
    active_branch INTEGER NOT NULL,
    raw_text_sha256 TEXT NOT NULL,
    redacted_text TEXT NOT NULL,
    redacted_text_sha256 TEXT NOT NULL,
    redacted_kinds_json TEXT NOT NULL,
    PRIMARY KEY(source_sha256, conversation_id, message_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    source_sha256 UNINDEXED,
    conversation_id UNINDEXED,
    message_id UNINDEXED,
    role UNINDEXED,
    redacted_text,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS candidates(
    candidate_id TEXT PRIMARY KEY,
    source_sha256 TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    kind TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    speaker TEXT NOT NULL,
    active_branch INTEGER NOT NULL,
    negated INTEGER NOT NULL,
    uncertain INTEGER NOT NULL,
    verification TEXT NOT NULL,
    redacted_quote TEXT NOT NULL,
    quote_sha256 TEXT NOT NULL,
    references_json TEXT NOT NULL,
    review_status TEXT NOT NULL,
    UNIQUE(source_sha256, conversation_id, message_id, start_offset, end_offset, kind)
);

CREATE VIRTUAL TABLE IF NOT EXISTS candidates_fts USING fts5(
    candidate_id UNINDEXED,
    source_sha256 UNINDEXED,
    kind UNINDEXED,
    redacted_quote,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS reconciliations(
    source_sha256 TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    snapshot_source TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    quote_sha256 TEXT NOT NULL,
    kind TEXT NOT NULL,
    reference TEXT NOT NULL,
    status TEXT NOT NULL,
    observed TEXT NOT NULL,
    PRIMARY KEY(
        source_sha256, observed_at, conversation_id, message_id,
        start_offset, end_offset, kind, reference
    )
);

CREATE TABLE IF NOT EXISTS review_decisions(
    decision_id TEXT PRIMARY KEY,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    new_status TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    note TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staged_handovers(
    handover_id TEXT PRIMARY KEY,
    source_sha256 TEXT NOT NULL,
    output_relpath TEXT NOT NULL UNIQUE,
    content_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class RedactionResult:
    """Deterministic sanitization result without mutating raw source digests."""

    text: str
    raw_sha256: str
    redacted_sha256: str
    redaction_count: int
    redacted_kinds: tuple[str, ...]


@dataclass(frozen=True)
class PrivateStorageLayout:
    """Validated outside-Git owner-only directory layout for T03 persistence."""

    root: Path
    raw_dir: Path
    ledger_path: Path
    lock_path: Path
    lancedb_dir: Path
    staged_handovers_dir: Path


@runtime_checkable
class RagSink(Protocol):
    """Protocol implemented by private adapters (e.g. ``DutchBay_RAG`` T03b)."""

    def write_chunks(self, chunks: Sequence[dict[str, Any]]) -> int:
        """Persist redacted transcript chunks and return count written."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Serialize ``payload`` deterministically as UTF-8 JSON bytes."""
    return json.dumps(
        payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    ).encode("utf-8")


def payload_sha256(payload: Mapping[str, Any]) -> str:
    """Return the SHA-256 hex digest of deterministic JSON serialization."""
    return _sha256_bytes(canonical_json_bytes(payload))


def _require_sha256(value: object, field: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a 64-char lowercase hex SHA-256")
    return value


def _require_git_sha(value: object, field: str) -> str:
    if not isinstance(value, str) or _GIT_SHA_RE.fullmatch(value) is None:
        raise ValueError(f"{field} must be a 40-char lowercase hex Git SHA")
    return value


def _require_str(value: object, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _require_int(value: object, field: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _require_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _require_mapping(value: object, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be a mapping")
    return value


def _require_list(value: object, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    return value


def _safe_relpath(relpath: str) -> Path:
    """Reject empty, absolute, backslash, NUL, or path-traversal relative paths."""
    if not isinstance(relpath, str) or not relpath:
        raise ValueError("relative path must be non-empty")
    if "\x00" in relpath or "\\" in relpath or relpath.startswith("/"):
        raise ValueError("unsafe relative path")
    parts = relpath.split("/")
    if any(
        part in ("", ".", "..") or not _RELPATH_SAFE_SEGMENT.fullmatch(part)
        for part in parts
    ):
        raise ValueError("relative path contains unsafe or traversal segments")
    return Path(*parts)


def redact_text(text: str) -> RedactionResult:
    """Deterministically redact high-confidence secret/credential patterns."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    raw_digest = _sha256_text(text)
    current = text
    total = 0
    kinds: list[str] = []
    for kind, pattern, replacement in _REDACTION_RULES:
        updated, count = pattern.subn(replacement, current)
        if count > 0:
            total += count
            kinds.append(kind)
            current = updated
    return RedactionResult(
        text=current,
        raw_sha256=raw_digest,
        redacted_sha256=_sha256_text(current),
        redaction_count=total,
        redacted_kinds=tuple(kinds),
    )


def import_receipt_to_dict(receipt: ImportReceipt) -> dict[str, Any]:
    """Convert an ``ImportReceipt`` to a JSON-serializable dict."""
    if not isinstance(receipt, ImportReceipt):
        raise ValueError("expected ImportReceipt")
    return {
        "schema": receipt.schema,
        "coverage": receipt.coverage,
        "authority": receipt.authority,
        "source_sha256": receipt.source_sha256,
        "source_bytes": receipt.source_bytes,
        "conversations": [
            {
                "conversation_id": c.conversation_id,
                "current_node": c.current_node,
                "node_count": c.node_count,
                "excluded_count": c.excluded_count,
                "inactive_node_count": c.inactive_node_count,
                "messages": [
                    {
                        "conversation_id": m.conversation_id,
                        "node_id": m.node_id,
                        "message_id": m.message_id,
                        "parent_id": m.parent_id,
                        "role": m.role,
                        "created_at": m.created_at,
                        "text": m.text,
                        "active_branch": m.active_branch,
                        "text_sha256": m.text_sha256,
                    }
                    for m in c.messages
                ],
            }
            for c in receipt.conversations
        ],
    }


def import_receipt_from_dict(data: object) -> ImportReceipt:
    """Validate and reconstruct an ``ImportReceipt`` from a dict."""
    obj = _require_mapping(data, "import_receipt")
    schema = _require_str(obj.get("schema"), "schema")
    if schema != "transcript.graph-candidate.v1":
        raise ValueError(f"unsupported import receipt schema {schema!r}")
    source_sha = _require_sha256(obj.get("source_sha256"), "source_sha256")
    source_bytes = _require_int(obj.get("source_bytes"), "source_bytes", minimum=1)
    coverage = _require_str(obj.get("coverage"), "coverage")
    authority = _require_str(obj.get("authority"), "authority")
    convs: list[Conversation] = []
    seen_convs: set[str] = set()
    for raw_c in _require_list(obj.get("conversations"), "conversations"):
        c = _require_mapping(raw_c, "conversation")
        cid = _require_str(c.get("conversation_id"), "conversation_id")
        if cid in seen_convs:
            raise ValueError("duplicate conversation_id")
        seen_convs.add(cid)
        msgs: list[VisibleMessage] = []
        seen_msgs: set[str] = set()
        for raw_m in _require_list(c.get("messages"), "messages"):
            m = _require_mapping(raw_m, "message")
            mcid = _require_str(m.get("conversation_id"), "message.conversation_id")
            if mcid != cid:
                raise ValueError("message bound to another conversation")
            mid = _require_str(m.get("message_id"), "message_id")
            if mid in seen_msgs:
                raise ValueError("duplicate message_id")
            seen_msgs.add(mid)
            role = m.get("role")
            if role not in ("user", "assistant"):
                raise ValueError("role must be user or assistant")
            parent_raw = m.get("parent_id")
            parent_id = (
                None
                if parent_raw is None
                else _require_str(parent_raw, "message.parent_id")
            )
            created_raw = m.get("created_at")
            created_at: float | None
            if created_raw is None:
                created_at = None
            elif isinstance(created_raw, bool) or not isinstance(
                created_raw, (int, float)
            ):
                raise ValueError("message.created_at must be numeric or null")
            else:
                created_at = float(created_raw)
            text = _require_str(m.get("text"), "message.text")
            text_sha = _require_sha256(m.get("text_sha256"), "message.text_sha256")
            if _sha256_text(text) != text_sha:
                raise ValueError("message text does not match text_sha256")
            msgs.append(
                VisibleMessage(
                    conversation_id=cid,
                    node_id=_require_str(m.get("node_id"), "message.node_id"),
                    message_id=mid,
                    parent_id=parent_id,
                    role="user" if role == "user" else "assistant",
                    created_at=created_at,
                    text=text,
                    active_branch=_require_bool(
                        m.get("active_branch"), "message.active_branch"
                    ),
                    text_sha256=text_sha,
                )
            )
        convs.append(
            Conversation(
                conversation_id=cid,
                current_node=_require_str(c.get("current_node"), "current_node"),
                messages=tuple(msgs),
                node_count=_require_int(c.get("node_count"), "node_count", minimum=1),
                excluded_count=_require_int(
                    c.get("excluded_count"), "excluded_count", minimum=0
                ),
                inactive_node_count=_require_int(
                    c.get("inactive_node_count"), "inactive_node_count", minimum=0
                ),
            )
        )
    return ImportReceipt(
        source_sha256=source_sha,
        source_bytes=source_bytes,
        conversations=tuple(convs),
        schema=schema,
        coverage=coverage,
        authority=authority,
    )


def diff_receipt_to_dict(receipt: DiffReceipt) -> dict[str, Any]:
    """Convert a ``DiffReceipt`` to a JSON-serializable dict."""
    if not isinstance(receipt, DiffReceipt):
        raise ValueError("expected DiffReceipt")
    return {
        "schema": receipt.schema,
        "authority": receipt.authority,
        "disposition": receipt.disposition,
        "prior_source_sha256": receipt.prior_source_sha256,
        "current_source_sha256": receipt.current_source_sha256,
        "conflict_count": receipt.conflict_count,
        "conversations": [
            {
                "conversation_id": c.conversation_id,
                "status": c.status,
                "prior_current_node": c.prior_current_node,
                "current_current_node": c.current_current_node,
            }
            for c in receipt.conversations
        ],
        "messages": [
            {
                "conversation_id": m.conversation_id,
                "message_id": m.message_id,
                "status": m.status,
                "changed_fields": list(m.changed_fields),
                "prior_text_sha256": m.prior_text_sha256,
                "current_text_sha256": m.current_text_sha256,
            }
            for m in receipt.messages
        ],
        "duplicate_texts": [
            {
                "text_sha256": d.text_sha256,
                "locators": [[cid, mid] for cid, mid in d.locators],
            }
            for d in receipt.duplicate_texts
        ],
    }


def diff_receipt_from_dict(data: object) -> DiffReceipt:
    """Validate and reconstruct a ``DiffReceipt`` from a dict."""
    obj = _require_mapping(data, "diff_receipt")
    schema = _require_str(obj.get("schema"), "schema")
    if schema != "transcript.diff-candidate.v1":
        raise ValueError(f"unsupported diff receipt schema {schema!r}")
    convs: list[ConversationDiff] = []
    for raw_c in _require_list(obj.get("conversations"), "conversations"):
        c = _require_mapping(raw_c, "conversation_diff")
        st = c.get("status")
        if st not in ("added", "present", "absent_in_current", "current_node_changed"):
            raise ValueError("invalid conversation diff status")
        convs.append(
            ConversationDiff(
                conversation_id=_require_str(
                    c.get("conversation_id"), "conversation_id"
                ),
                status=st,
                prior_current_node=(
                    None
                    if c.get("prior_current_node") is None
                    else _require_str(c.get("prior_current_node"), "prior_current_node")
                ),
                current_current_node=(
                    None
                    if c.get("current_current_node") is None
                    else _require_str(
                        c.get("current_current_node"), "current_current_node"
                    )
                ),
            )
        )
    msgs: list[MessageDiff] = []
    for raw_m in _require_list(obj.get("messages"), "messages"):
        m = _require_mapping(raw_m, "message_diff")
        mst = m.get("status")
        if mst not in (
            "added",
            "unchanged",
            "changed",
            "absent_in_current",
            "branch_changed",
        ):
            raise ValueError("invalid message diff status")
        changed = tuple(
            _require_str(f, "changed_field")
            for f in _require_list(m.get("changed_fields"), "changed_fields")
        )
        msgs.append(
            MessageDiff(
                conversation_id=_require_str(
                    m.get("conversation_id"), "conversation_id"
                ),
                message_id=_require_str(m.get("message_id"), "message_id"),
                status=mst,
                changed_fields=changed,
                prior_text_sha256=(
                    None
                    if m.get("prior_text_sha256") is None
                    else _require_sha256(
                        m.get("prior_text_sha256"), "prior_text_sha256"
                    )
                ),
                current_text_sha256=(
                    None
                    if m.get("current_text_sha256") is None
                    else _require_sha256(
                        m.get("current_text_sha256"), "current_text_sha256"
                    )
                ),
            )
        )
    dups: list[DuplicateText] = []
    for raw_d in _require_list(obj.get("duplicate_texts"), "duplicate_texts"):
        d = _require_mapping(raw_d, "duplicate_text")
        locs: list[tuple[str, str]] = []
        for pair in _require_list(d.get("locators"), "locators"):
            items = _require_list(pair, "locator")
            if len(items) != 2:
                raise ValueError("locator must be [conversation_id, message_id]")
            locs.append(
                (
                    _require_str(items[0], "locator.conversation_id"),
                    _require_str(items[1], "locator.message_id"),
                )
            )
        dups.append(
            DuplicateText(
                text_sha256=_require_sha256(d.get("text_sha256"), "text_sha256"),
                locators=tuple(locs),
            )
        )
    return DiffReceipt(
        prior_source_sha256=_require_sha256(
            obj.get("prior_source_sha256"), "prior_source_sha256"
        ),
        current_source_sha256=_require_sha256(
            obj.get("current_source_sha256"), "current_source_sha256"
        ),
        conversations=tuple(convs),
        messages=tuple(msgs),
        duplicate_texts=tuple(dups),
        conflict_count=_require_int(obj.get("conflict_count"), "conflict_count"),
        schema=schema,
        authority=_require_str(obj.get("authority"), "authority"),
        disposition=_require_str(obj.get("disposition"), "disposition"),
    )


def extraction_receipt_to_dict(receipt: ExtractionReceipt) -> dict[str, Any]:
    """Convert an ``ExtractionReceipt`` to a JSON-serializable dict."""
    if not isinstance(receipt, ExtractionReceipt):
        raise ValueError("expected ExtractionReceipt")
    return {
        "schema": receipt.schema,
        "coverage": receipt.coverage,
        "authority": receipt.authority,
        "disposition": receipt.disposition,
        "source_sha256": receipt.source_sha256,
        "messages_scanned": receipt.messages_scanned,
        "truncated_messages": [[cid, mid] for cid, mid in receipt.truncated_messages],
        "candidates": [
            {
                "conversation_id": c.conversation_id,
                "message_id": c.message_id,
                "start": c.start,
                "end": c.end,
                "quote": c.quote,
                "quote_sha256": c.quote_sha256,
                "message_text_sha256": c.message_text_sha256,
                "kind": c.kind,
                "rule_id": c.rule_id,
                "speaker": c.speaker,
                "active_branch": c.active_branch,
                "negated": c.negated,
                "uncertain": c.uncertain,
                "verification": c.verification,
                "references": list(c.references),
            }
            for c in receipt.candidates
        ],
    }


def extraction_receipt_from_dict(data: object) -> ExtractionReceipt:
    """Validate and reconstruct an ``ExtractionReceipt`` from a dict."""
    obj = _require_mapping(data, "extraction_receipt")
    schema = _require_str(obj.get("schema"), "schema")
    if schema != "transcript.extract-candidate.v1":
        raise ValueError(f"unsupported extraction receipt schema {schema!r}")
    truncated: list[tuple[str, str]] = []
    for pair in _require_list(obj.get("truncated_messages"), "truncated_messages"):
        items = _require_list(pair, "truncated_message")
        if len(items) != 2:
            raise ValueError("truncated_message must be [conversation_id, message_id]")
        truncated.append(
            (
                _require_str(items[0], "truncated.conversation_id"),
                _require_str(items[1], "truncated.message_id"),
            )
        )
    candidates: list[Candidate] = []
    for raw_c in _require_list(obj.get("candidates"), "candidates"):
        c = _require_mapping(raw_c, "candidate")
        kind = c.get("kind")
        if kind not in (
            "decision",
            "supersession",
            "completion",
            "blocker",
            "lease",
            "hold",
            "dependency",
        ):
            raise ValueError("invalid candidate kind")
        speaker = c.get("speaker")
        if speaker not in ("user_statement", "assistant_claim"):
            raise ValueError("invalid candidate speaker")
        quote = _require_str(c.get("quote"), "quote")
        quote_sha = _require_sha256(c.get("quote_sha256"), "quote_sha256")
        if _sha256_text(quote) != quote_sha:
            raise ValueError("candidate quote does not match quote_sha256")
        candidates.append(
            Candidate(
                conversation_id=_require_str(
                    c.get("conversation_id"), "conversation_id"
                ),
                message_id=_require_str(c.get("message_id"), "message_id"),
                start=_require_int(c.get("start"), "start", minimum=0),
                end=_require_int(c.get("end"), "end", minimum=0),
                quote=quote,
                quote_sha256=quote_sha,
                message_text_sha256=_require_sha256(
                    c.get("message_text_sha256"), "message_text_sha256"
                ),
                kind=kind,
                rule_id=_require_str(c.get("rule_id"), "rule_id"),
                speaker=speaker,
                active_branch=_require_bool(c.get("active_branch"), "active_branch"),
                negated=_require_bool(c.get("negated"), "negated"),
                uncertain=_require_bool(c.get("uncertain"), "uncertain"),
                verification=_require_str(c.get("verification"), "verification"),
                references=tuple(
                    _require_str(ref, "reference")
                    for ref in _require_list(c.get("references"), "references")
                ),
            )
        )
    return ExtractionReceipt(
        source_sha256=_require_sha256(obj.get("source_sha256"), "source_sha256"),
        candidates=tuple(candidates),
        messages_scanned=_require_int(obj.get("messages_scanned"), "messages_scanned"),
        truncated_messages=tuple(truncated),
        schema=schema,
        coverage=_require_str(obj.get("coverage"), "coverage"),
        authority=_require_str(obj.get("authority"), "authority"),
        disposition=_require_str(obj.get("disposition"), "disposition"),
    )


def snapshot_to_dict(snapshot: RepoSnapshot) -> dict[str, Any]:
    """Convert a ``RepoSnapshot`` to a JSON-serializable dict."""
    checked = reconcile_mod._check_snapshot(snapshot)
    return {
        "repository": checked.repository,
        "observed_at": checked.observed_at,
        "source": checked.source,
        "items": [
            {
                "number": item.number,
                "kind": item.kind,
                "state": item.state,
                "merged": item.merged,
                "merge_commit_sha": item.merge_commit_sha,
            }
            for item in checked.items
        ],
        "main_commits": list(checked.main_commits),
    }


def snapshot_from_dict(data: object) -> RepoSnapshot:
    """Validate and reconstruct a ``RepoSnapshot`` from a dict."""
    obj = _require_mapping(data, "snapshot")
    items: list[SnapshotItem] = []
    for raw_i in _require_list(obj.get("items"), "items"):
        i = _require_mapping(raw_i, "snapshot_item")
        kind = i.get("kind")
        state = i.get("state")
        if kind not in ("issue", "pull_request"):
            raise ValueError("unknown item kind")
        if state not in ("open", "closed"):
            raise ValueError("unknown item state")
        sha_raw = i.get("merge_commit_sha")
        sha = None if sha_raw is None else _require_git_sha(sha_raw, "merge_commit_sha")
        items.append(
            SnapshotItem(
                number=_require_int(i.get("number"), "number", minimum=1),
                kind=kind,
                state=state,
                merged=_require_bool(i.get("merged"), "merged"),
                merge_commit_sha=sha,
            )
        )
    commits = tuple(
        _require_git_sha(c, "main_commit")
        for c in _require_list(obj.get("main_commits"), "main_commits")
    )
    snap = RepoSnapshot(
        repository=_require_str(obj.get("repository"), "repository"),
        observed_at=_require_str(obj.get("observed_at"), "observed_at"),
        source=_require_str(obj.get("source"), "source"),
        items=tuple(items),
        main_commits=commits,
    )
    return reconcile_mod._check_snapshot(snap)


def reconcile_receipt_to_dict(receipt: ReconcileReceipt) -> dict[str, Any]:
    """Convert a ``ReconcileReceipt`` to a JSON-serializable dict."""
    if not isinstance(receipt, ReconcileReceipt):
        raise ValueError("expected ReconcileReceipt")
    return {
        "schema": receipt.schema,
        "authority": receipt.authority,
        "disposition": receipt.disposition,
        "source_sha256": receipt.source_sha256,
        "repository": receipt.repository,
        "observed_at": receipt.observed_at,
        "snapshot_source": receipt.snapshot_source,
        "contradicted_count": receipt.contradicted_count,
        "results": [
            {
                "conversation_id": r.conversation_id,
                "message_id": r.message_id,
                "start": r.start,
                "end": r.end,
                "quote_sha256": r.quote_sha256,
                "kind": r.kind,
                "reference": r.reference,
                "status": r.status,
                "observed": r.observed,
            }
            for r in receipt.results
        ],
    }


def reconcile_receipt_from_dict(data: object) -> ReconcileReceipt:
    """Validate and reconstruct a ``ReconcileReceipt`` from a dict."""
    obj = _require_mapping(data, "reconcile_receipt")
    schema = _require_str(obj.get("schema"), "schema")
    if schema != "transcript.reconcile-candidate.v1":
        raise ValueError(f"unsupported reconcile receipt schema {schema!r}")
    results: list[Reconciliation] = []
    for raw_r in _require_list(obj.get("results"), "results"):
        r = _require_mapping(raw_r, "reconciliation")
        status = r.get("status")
        if status not in (
            "confirmed",
            "contradicted",
            "hedged_unresolved",
            "context_only",
            "not_in_snapshot",
            "ambiguous",
        ):
            raise ValueError("invalid reconciliation status")
        results.append(
            Reconciliation(
                conversation_id=_require_str(
                    r.get("conversation_id"), "conversation_id"
                ),
                message_id=_require_str(r.get("message_id"), "message_id"),
                start=_require_int(r.get("start"), "start", minimum=0),
                end=_require_int(r.get("end"), "end", minimum=0),
                quote_sha256=_require_sha256(r.get("quote_sha256"), "quote_sha256"),
                kind=_require_str(r.get("kind"), "kind"),
                reference=_require_str(r.get("reference"), "reference"),
                status=status,
                observed=_require_str(r.get("observed"), "observed"),
            )
        )
    return ReconcileReceipt(
        source_sha256=_require_sha256(obj.get("source_sha256"), "source_sha256"),
        repository=_require_str(obj.get("repository"), "repository"),
        observed_at=_require_str(obj.get("observed_at"), "observed_at"),
        snapshot_source=_require_str(obj.get("snapshot_source"), "snapshot_source"),
        results=tuple(results),
        contradicted_count=_require_int(
            obj.get("contradicted_count"), "contradicted_count", minimum=0
        ),
        schema=schema,
        authority=_require_str(obj.get("authority"), "authority"),
        disposition=_require_str(obj.get("disposition"), "disposition"),
    )


def build_rag_chunks(
    receipt: ImportReceipt,
    *,
    max_chars: int = 1024,  # arch01: operational RAG chunk character limit
    redact: bool = True,
) -> tuple[dict[str, Any], ...]:
    """Build deterministic ``DutchBay_RAG``-compatible chunk records."""
    if not isinstance(receipt, ImportReceipt):
        raise ValueError("expected ImportReceipt")
    if type(max_chars) is not int or not 128 <= max_chars <= 8192:
        raise ValueError("max_chars must be an integer between 128 and 8192")
    chunks: list[dict[str, Any]] = []
    for conv in receipt.conversations:
        for msg in conv.messages:
            if redact:
                red = redact_text(msg.text)
                body = red.text
                red_kinds = list(red.redacted_kinds)
            else:
                body = msg.text
                red_kinds = []
            parts = [body[i : i + max_chars] for i in range(0, len(body), max_chars)]
            for idx, piece in enumerate(parts):
                chunks.append(
                    {
                        "schema": CHUNK_SCHEMA,
                        "id": (
                            f"{receipt.source_sha256[:16]}:"
                            f"{conv.conversation_id}:{msg.message_id}:{idx}"
                        ),
                        "docid": (
                            f"transcript:{receipt.source_sha256}:{conv.conversation_id}"
                        ),
                        "sourcepath": f"raw/{receipt.source_sha256}.json",
                        "relpath": (
                            f"conversations/{conv.conversation_id}/messages/{msg.message_id}"
                        ),
                        "chunkindex": idx,
                        "text": piece,
                        "metadata": {
                            "source_sha256": receipt.source_sha256,
                            "conversation_id": conv.conversation_id,
                            "message_id": msg.message_id,
                            "node_id": msg.node_id,
                            "parent_id": msg.parent_id,
                            "role": msg.role,
                            "active_branch": msg.active_branch,
                            "raw_text_sha256": msg.text_sha256,
                            "authority": receipt.authority,
                            "redacted": redact,
                            "redacted_kinds": red_kinds,
                            "target_table": "transcript_chunks_private",
                        },
                    }
                )
    return tuple(chunks)


def _ensure_not_in_git_checkout(path: Path) -> None:
    if path.is_relative_to(_REPO_ROOT):
        raise ValueError("private transcript store must be outside the repository")
    for ancestor in (path, *path.parents):
        if (ancestor / ".git").exists():
            raise ValueError(
                "private transcript store must be outside any git checkout"
            )


def _check_private_dir(path: Path, *, create: bool) -> None:
    if path.is_symlink():
        raise ValueError(f"private directory must not be a symlink: {path}")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir():
        raise ValueError(f"private directory does not exist: {path}")
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"private directory must be owner-only (0700): {path}")


def _check_private_file(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"private file must not be a symlink: {path}")
    if path.exists():
        info = path.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError(f"private file must be owner-only regular file: {path}")


def validate_private_root(root: Path, *, create: bool = True) -> PrivateStorageLayout:
    """Validate outside-Git, non-symlink, owner-only (``0700``) storage root."""
    if not isinstance(root, Path):
        raise ValueError("root must be a pathlib.Path")
    expanded = root.expanduser()
    if expanded.is_symlink():
        raise ValueError("private storage root must not be a symlink")
    resolved = expanded.resolve()
    _ensure_not_in_git_checkout(resolved)
    _check_private_dir(resolved, create=create)

    raw_dir = resolved / "raw"
    lancedb_dir = resolved / "lancedb"
    staged_dir = resolved / "staged_handovers"
    for sub in (raw_dir, lancedb_dir, staged_dir):
        _check_private_dir(sub, create=create)

    ledger_path = resolved / "ledger.sqlite"
    lock_path = resolved / "ledger.lock"
    for fname in (
        ledger_path,
        resolved / "ledger.sqlite-wal",
        resolved / "ledger.sqlite-shm",
        lock_path,
        raw_dir / "MANIFEST.sha256",
    ):
        _check_private_file(fname)

    return PrivateStorageLayout(
        root=resolved,
        raw_dir=raw_dir,
        ledger_path=ledger_path,
        lock_path=lock_path,
        lancedb_dir=lancedb_dir,
        staged_handovers_dir=staged_dir,
    )


def _atomic_write_private(target: Path, data: bytes) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_private_file(target)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _write_immutable_handover(target: Path, data: bytes) -> None:
    """Publish a complete content-addressed file without replacing prior bytes."""
    _check_private_file(target)
    if target.exists():
        if target.read_bytes() != data:
            raise ValueError("staged handover content conflict")
        return
    fd, name = tempfile.mkstemp(prefix=".tmp-", dir=target.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp, target)
        except FileExistsError:
            _check_private_file(target)
            if target.read_bytes() != data:
                raise ValueError("staged handover content conflict") from None
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def _exclusive_lock(lock_path: Path) -> Iterator[None]:
    _check_private_file(lock_path)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    with os.fdopen(fd, "a+") as handle:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("private transcript ledger is locked") from exc
        yield


@contextlib.contextmanager
def connect_ledger(
    layout: PrivateStorageLayout, *, readonly: bool = False
) -> Iterator[sqlite3.Connection]:
    """Open the SQLite WAL + FTS5 ledger with schema-version fail-closed guards."""
    _check_private_file(layout.ledger_path)
    if readonly and not layout.ledger_path.exists():
        raise ValueError("private transcript ledger does not exist")
    db = (
        sqlite3.connect(
            layout.ledger_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10
        )
        if readonly
        else sqlite3.connect(layout.ledger_path, timeout=10)
    )
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, LEDGER_USER_VERSION) or (
            readonly and version != LEDGER_USER_VERSION
        ):
            raise ValueError("unsupported ledger schema version")
        if not readonly:
            os.chmod(layout.ledger_path, 0o600)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            if version == 0:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone():
                    raise ValueError("unversioned ledger must not be overwritten")
                db.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + _SCHEMA_SQL
                    + f"\nPRAGMA user_version={LEDGER_USER_VERSION};\nCOMMIT;"
                )
        yield db
    finally:
        db.close()


def _refresh_raw_manifest(raw_dir: Path) -> str:
    entries: list[str] = []
    for path in sorted(raw_dir.iterdir(), key=lambda p: p.name):
        if path.name == "MANIFEST.sha256" or path.name.startswith(".tmp-"):
            continue
        _check_private_file(path)
        digest = _sha256_bytes(path.read_bytes())
        entries.append(f"{digest}  {path.name}\n")
    manifest_bytes = "".join(entries).encode("utf-8")
    _atomic_write_private(raw_dir / "MANIFEST.sha256", manifest_bytes)
    return _sha256_bytes(manifest_bytes)


def _store_raw_export(
    layout: PrivateStorageLayout,
    db: sqlite3.Connection,
    raw_bytes: bytes,
    source_sha256: str,
    *,
    format_name: str,
    coverage: str,
) -> tuple[str, str]:
    rel = f"{source_sha256}.json"
    _safe_relpath(rel)
    target = layout.raw_dir / rel
    if target.exists():
        _check_private_file(target)
        existing_sha = _sha256_bytes(target.read_bytes())
        if existing_sha != source_sha256:
            raise ValueError("raw source integrity mismatch against source_sha256")
    else:
        _atomic_write_private(target, raw_bytes)
    manifest_sha = _refresh_raw_manifest(layout.raw_dir)
    now = _utc_now()
    with db:
        db.execute(
            """
            INSERT OR IGNORE INTO raw_sources(
                source_sha256, relpath, byte_size, format, coverage, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (source_sha256, f"raw/{rel}", len(raw_bytes), format_name, coverage, now),
        )
    return f"raw/{rel}", manifest_sha


def _candidate_id(
    source_sha256: str,
    conversation_id: str,
    message_id: str,
    start: int,
    end: int,
    kind: str,
) -> str:
    key = f"{source_sha256}:{conversation_id}:{message_id}:{start}:{end}:{kind}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _persist_receipt_row(
    db: sqlite3.Connection,
    *,
    kind: str,
    schema_version: str,
    source_sha256: str,
    authority: str,
    disposition: str,
    payload: Mapping[str, Any],
) -> str:
    body_bytes = canonical_json_bytes(payload)
    body_sha = _sha256_bytes(body_bytes)
    receipt_id = hashlib.sha256(
        f"{kind}:{source_sha256}:{body_sha}".encode("utf-8")
    ).hexdigest()[:32]
    db.execute(
        """
        INSERT OR IGNORE INTO receipts(
            receipt_id, kind, schema_version, source_sha256, payload_sha256,
            authority, disposition, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            receipt_id,
            kind,
            schema_version,
            source_sha256,
            body_sha,
            authority,
            disposition,
            body_bytes.decode("utf-8"),
            _utc_now(),
        ),
    )
    return receipt_id


def _render_handover_proposal(
    import_receipt: ImportReceipt,
    extraction: ExtractionReceipt,
    reconciliation: ReconcileReceipt | None,
    redaction_counts: tuple[int, tuple[str, ...]],
) -> str:
    total_redactions, kinds = redaction_counts
    lines = [
        f"# Proposed Handover Digest (`{import_receipt.source_sha256[:16]}`)",
        "",
        f"- **Storage schema:** `{STORAGE_SCHEMA}`",
        f"- **Source SHA-256:** `{import_receipt.source_sha256}` ({import_receipt.source_bytes} bytes)",
        f"- **Authority:** `{import_receipt.authority}`",
        f"- **Coverage:** `{import_receipt.coverage}`",
        f"- **Conversations:** {len(import_receipt.conversations)}",
        f"- **Extracted candidates (review required):** {len(extraction.candidates)}",
        f"- **Redactions applied:** {total_redactions} ({', '.join(kinds) if kinds else 'none'})",
        "",
        "## Review Required — Unapproved Candidates",
        "",
    ]
    for cand in extraction.candidates[:50]:
        lines.append(
            f"- `[{cand.kind}]` `{cand.conversation_id}/{cand.message_id}` "
            f"({cand.speaker}, branch={cand.active_branch}, negated={cand.negated}, "
            f"uncertain={cand.uncertain}): {cand.quote}"
        )
    if reconciliation is not None:
        lines.extend(
            [
                "",
                f"## Snapshot Reconciliation (`{reconciliation.repository}` @ `{reconciliation.observed_at}`)",
                "",
                f"- **Contradicted claims:** {reconciliation.contradicted_count}",
            ]
        )
        for res in reconciliation.results[:50]:
            lines.append(
                f"- `{res.reference}` -> `{res.status}` ({res.observed}) "
                f"[{res.conversation_id}/{res.message_id}]"
            )
    lines.extend(
        [
            "",
            "---",
            "Disposition: `review_required_no_automatic_apply`. Do not merge or update trackers from this staged proposal without independent verification.",
            "",
        ]
    )
    return "\n".join(lines)


def run_pipeline(
    raw_bytes: bytes,
    *,
    root: Path | None = None,
    persist: bool = False,
    snapshot: RepoSnapshot | None = None,
    batch_id: str | None = None,
    resume: bool = False,
    chunk_size: int = 50,  # arch01: operational batch chunk size for ingest loop
    stage_handover: bool = False,
    rag_sink: RagSink | None = None,
    on_batch_commit: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Normalize, redact, extract, optionally reconcile, and optionally persist.

    Dry-run by default (``persist=False``): performs no disk or database writes.
    When ``persist=True``, enforces outside-Git owner-only ``0700`` storage and
    resumable SQLite WAL+FTS5 checkpointing.
    """
    if type(chunk_size) is not int or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    import_receipt = ingest_mod.normalize(raw_bytes)
    total_redactions = 0
    seen_kinds: list[str] = []
    redacted_by_msg: dict[tuple[str, str], RedactionResult] = {}
    for conv in import_receipt.conversations:
        for msg in conv.messages:
            res = redact_text(msg.text)
            redacted_by_msg[(conv.conversation_id, msg.message_id)] = res
            total_redactions += res.redaction_count
            for k in res.redacted_kinds:
                if k not in seen_kinds:
                    seen_kinds.append(k)

    # Extract only from the complete pre-redacted messages. Candidate spans and
    # quote/message digests refer to the redacted text in the persisted ledger.
    # The normalized export still binds the original source SHA and raw digests.
    redacted_import = replace(
        import_receipt,
        conversations=tuple(
            replace(
                conv,
                messages=tuple(
                    replace(
                        msg,
                        text=redacted_by_msg[
                            (conv.conversation_id, msg.message_id)
                        ].text,
                        text_sha256=redacted_by_msg[
                            (conv.conversation_id, msg.message_id)
                        ].redacted_sha256,
                    )
                    for msg in conv.messages
                ),
            )
            for conv in import_receipt.conversations
        ),
    )
    extraction = extract_mod.extract(redacted_import)
    reconciliation = (
        reconcile_mod.reconcile(extraction, snapshot) if snapshot is not None else None
    )
    chunks = build_rag_chunks(import_receipt, redact=True)
    proposal_md = (
        _render_handover_proposal(
            import_receipt,
            extraction,
            reconciliation,
            (total_redactions, tuple(seen_kinds)),
        )
        if stage_handover
        else None
    )

    if not persist:
        if root is not None:
            expanded = root.expanduser()
            if expanded.is_symlink():
                raise ValueError("private storage root must not be a symlink")
            _ensure_not_in_git_checkout(expanded.resolve())
        return {
            "schema": STORAGE_SCHEMA,
            "mode": "dry_run",
            "persisted": False,
            "source_sha256": import_receipt.source_sha256,
            "source_bytes": import_receipt.source_bytes,
            "conversation_count": len(import_receipt.conversations),
            "message_count": len(redacted_by_msg),
            "candidate_count": len(extraction.candidates),
            "contradicted_count": (
                reconciliation.contradicted_count if reconciliation is not None else 0
            ),
            "redaction_count": total_redactions,
            "redacted_kinds": seen_kinds,
            "rag_chunk_count": len(chunks),
            "staged_handover_preview": proposal_md,
            "authority": import_receipt.authority,
            "disposition": "review_required_no_automatic_apply",
        }

    if root is None:
        raise ValueError("persist=True requires an explicit private storage root")
    layout = validate_private_root(root, create=True)
    effective_batch = batch_id or f"batch-{import_receipt.source_sha256[:16]}"
    total_convs = len(import_receipt.conversations)

    with _exclusive_lock(layout.lock_path):
        with connect_ledger(layout, readonly=False) as db:
            raw_rel, manifest_sha = _store_raw_export(
                layout,
                db,
                raw_bytes,
                import_receipt.source_sha256,
                format_name="chatgpt_json",
                coverage=import_receipt.coverage,
            )

            existing_batch = db.execute(
                "SELECT * FROM batches WHERE batch_id=?", (effective_batch,)
            ).fetchone()
            already_processed = 0
            cursor_cid: str | None = None
            if existing_batch is not None:
                if existing_batch["source_sha256"] != import_receipt.source_sha256:
                    raise ValueError(
                        "batch_id already exists for a different source_sha256"
                    )
                if existing_batch["status"] != "completed" and not resume:
                    raise ValueError(
                        "incomplete batch exists; pass resume=True to continue"
                    )
                already_processed = int(existing_batch["processed_conversations"])
                cursor_cid = existing_batch["checkpoint_cursor"]
            else:
                now = _utc_now()
                with db:
                    db.execute(
                        """
                        INSERT INTO batches(
                            batch_id, source_sha256, source_bytes, format, status,
                            processed_conversations, total_conversations,
                            checkpoint_cursor, error, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, 'in_progress', 0, ?, NULL, NULL, ?, ?)
                        """,
                        (
                            effective_batch,
                            import_receipt.source_sha256,
                            import_receipt.source_bytes,
                            "chatgpt_json",
                            total_convs,
                            now,
                            now,
                        ),
                    )

            cands_by_conv: dict[str, list[Candidate]] = {}
            for cand in extraction.candidates:
                cands_by_conv.setdefault(cand.conversation_id, []).append(cand)

            skip_until_cursor = (
                existing_batch is not None
                and existing_batch["status"] != "completed"
                and cursor_cid is not None
            )
            processed_now = already_processed
            convs = list(import_receipt.conversations)
            start_idx = 0
            if skip_until_cursor:
                found_idx = next(
                    (
                        idx
                        for idx, conv in enumerate(convs)
                        if conv.conversation_id == cursor_cid
                    ),
                    None,
                )
                if found_idx is None:
                    raise ValueError("checkpoint cursor not found in source")
                start_idx = found_idx + 1

            for offset in range(start_idx, total_convs, chunk_size):
                batch_slice = convs[offset : offset + chunk_size]
                with db:
                    for conv in batch_slice:
                        for msg in conv.messages:
                            red = redacted_by_msg[
                                (conv.conversation_id, msg.message_id)
                            ]
                            prior_msg = db.execute(
                                """
                                SELECT raw_text_sha256 FROM messages
                                WHERE source_sha256=? AND conversation_id=? AND message_id=?
                                """,
                                (
                                    import_receipt.source_sha256,
                                    conv.conversation_id,
                                    msg.message_id,
                                ),
                            ).fetchone()
                            if prior_msg is not None:
                                if prior_msg["raw_text_sha256"] != msg.text_sha256:
                                    raise ValueError(
                                        "message text_sha256 conflict in existing ledger"
                                    )
                            else:
                                db.execute(
                                    """
                                    INSERT INTO messages(
                                        source_sha256, conversation_id, message_id,
                                        node_id, parent_id, role, created_at,
                                        active_branch, raw_text_sha256, redacted_text,
                                        redacted_text_sha256, redacted_kinds_json
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        import_receipt.source_sha256,
                                        conv.conversation_id,
                                        msg.message_id,
                                        msg.node_id,
                                        msg.parent_id,
                                        msg.role,
                                        msg.created_at,
                                        1 if msg.active_branch else 0,
                                        msg.text_sha256,
                                        red.text,
                                        red.redacted_sha256,
                                        json.dumps(list(red.redacted_kinds)),
                                    ),
                                )
                                db.execute(
                                    """
                                    INSERT INTO messages_fts(
                                        source_sha256, conversation_id, message_id,
                                        role, redacted_text
                                    ) VALUES (?, ?, ?, ?, ?)
                                    """,
                                    (
                                        import_receipt.source_sha256,
                                        conv.conversation_id,
                                        msg.message_id,
                                        msg.role,
                                        red.text,
                                    ),
                                )
                        for cand in cands_by_conv.get(conv.conversation_id, ()):
                            cid_hash = _candidate_id(
                                import_receipt.source_sha256,
                                cand.conversation_id,
                                cand.message_id,
                                cand.start,
                                cand.end,
                                cand.kind,
                            )
                            red_quote = cand.quote
                            cur = db.execute(
                                """
                                INSERT OR IGNORE INTO candidates(
                                    candidate_id, source_sha256, conversation_id,
                                    message_id, start_offset, end_offset, kind,
                                    rule_id, speaker, active_branch, negated,
                                    uncertain, verification, redacted_quote,
                                    quote_sha256, references_json, review_status
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review')
                                """,
                                (
                                    cid_hash,
                                    import_receipt.source_sha256,
                                    cand.conversation_id,
                                    cand.message_id,
                                    cand.start,
                                    cand.end,
                                    cand.kind,
                                    cand.rule_id,
                                    cand.speaker,
                                    1 if cand.active_branch else 0,
                                    1 if cand.negated else 0,
                                    1 if cand.uncertain else 0,
                                    cand.verification,
                                    red_quote,
                                    cand.quote_sha256,
                                    json.dumps(list(cand.references)),
                                ),
                            )
                            if cur.rowcount == 1:
                                db.execute(
                                    """
                                    INSERT INTO candidates_fts(
                                        candidate_id, source_sha256, kind, redacted_quote
                                    ) VALUES (?, ?, ?, ?)
                                    """,
                                    (
                                        cid_hash,
                                        import_receipt.source_sha256,
                                        cand.kind,
                                        red_quote,
                                    ),
                                )
                        processed_now += 1
                        cursor_cid = conv.conversation_id
                    db.execute(
                        """
                        UPDATE batches
                        SET processed_conversations=?, checkpoint_cursor=?, updated_at=?
                        WHERE batch_id=?
                        """,
                        (processed_now, cursor_cid, _utc_now(), effective_batch),
                    )
                if on_batch_commit is not None and cursor_cid is not None:
                    on_batch_commit(processed_now, cursor_cid)

            with db:
                redacted_import_dict = import_receipt_to_dict(redacted_import)
                _persist_receipt_row(
                    db,
                    kind="import",
                    schema_version=import_receipt.schema,
                    source_sha256=import_receipt.source_sha256,
                    authority=import_receipt.authority,
                    disposition="review_required_no_automatic_apply",
                    payload=redacted_import_dict,
                )
                redacted_extract_dict = extraction_receipt_to_dict(extraction)
                _persist_receipt_row(
                    db,
                    kind="extract",
                    schema_version=extraction.schema,
                    source_sha256=extraction.source_sha256,
                    authority=extraction.authority,
                    disposition=extraction.disposition,
                    payload=redacted_extract_dict,
                )
                if reconciliation is not None and snapshot is not None:
                    _persist_receipt_row(
                        db,
                        kind="snapshot",
                        schema_version="transcript.repo-snapshot.v1",
                        source_sha256=import_receipt.source_sha256,
                        authority="observed_caller_snapshot",
                        disposition="read_only_reference",
                        payload=snapshot_to_dict(snapshot),
                    )
                    _persist_receipt_row(
                        db,
                        kind="reconcile",
                        schema_version=reconciliation.schema,
                        source_sha256=reconciliation.source_sha256,
                        authority=reconciliation.authority,
                        disposition=reconciliation.disposition,
                        payload=reconcile_receipt_to_dict(reconciliation),
                    )
                    for r_item in reconciliation.results:
                        db.execute(
                            """
                            INSERT OR IGNORE INTO reconciliations(
                                source_sha256, observed_at, snapshot_source,
                                conversation_id, message_id, start_offset,
                                end_offset, quote_sha256, kind, reference,
                                status, observed
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                reconciliation.source_sha256,
                                reconciliation.observed_at,
                                reconciliation.snapshot_source,
                                r_item.conversation_id,
                                r_item.message_id,
                                r_item.start,
                                r_item.end,
                                r_item.quote_sha256,
                                r_item.kind,
                                r_item.reference,
                                r_item.status,
                                r_item.observed,
                            ),
                        )

                staged_rel: str | None = None
                if proposal_md is not None:
                    proposal_bytes = proposal_md.encode("utf-8")
                    content_sha = _sha256_bytes(proposal_bytes)
                    filename = (
                        f"{import_receipt.source_sha256}_{content_sha}_handover.md"
                    )
                    _safe_relpath(filename)
                    staged_path = layout.staged_handovers_dir / filename
                    staged_rel = f"staged_handovers/{filename}"
                    hid = hashlib.sha256(
                        f"{import_receipt.source_sha256}:{content_sha}".encode("utf-8")
                    ).hexdigest()[:32]
                    prior = db.execute(
                        """
                        SELECT handover_id, source_sha256, content_sha256
                        FROM staged_handovers WHERE output_relpath=?
                        """,
                        (staged_rel,),
                    ).fetchone()
                    if prior is not None and (
                        prior["handover_id"] != hid
                        or prior["source_sha256"] != import_receipt.source_sha256
                        or prior["content_sha256"] != content_sha
                    ):
                        raise ValueError("staged handover ledger identity conflict")
                    _write_immutable_handover(staged_path, proposal_bytes)
                    db.execute(
                        """
                        INSERT OR IGNORE INTO staged_handovers(
                            handover_id, source_sha256, output_relpath,
                            content_sha256, status, created_at
                        ) VALUES (?, ?, ?, ?, 'staged_review_required', ?)
                        """,
                        (
                            hid,
                            import_receipt.source_sha256,
                            staged_rel,
                            content_sha,
                            _utc_now(),
                        ),
                    )

                db.execute(
                    """
                    UPDATE batches
                    SET status='completed', processed_conversations=?,
                        checkpoint_cursor=?, updated_at=?
                    WHERE batch_id=?
                    """,
                    (total_convs, cursor_cid, _utc_now(), effective_batch),
                )

    rag_written = rag_sink.write_chunks(chunks) if rag_sink is not None else 0
    return {
        "schema": STORAGE_SCHEMA,
        "mode": "persisted",
        "persisted": True,
        "root": str(layout.root),
        "raw_relpath": raw_rel,
        "raw_manifest_sha256": manifest_sha,
        "batch_id": effective_batch,
        "source_sha256": import_receipt.source_sha256,
        "conversation_count": total_convs,
        "message_count": len(redacted_by_msg),
        "candidate_count": len(extraction.candidates),
        "contradicted_count": (
            reconciliation.contradicted_count if reconciliation is not None else 0
        ),
        "redaction_count": total_redactions,
        "redacted_kinds": seen_kinds,
        "rag_chunk_count": len(chunks),
        "rag_chunks_written": rag_written,
        "staged_handover_relpath": staged_rel,
        "authority": import_receipt.authority,
        "disposition": "review_required_no_automatic_apply",
    }


def search_store(
    root: Path,
    query: str,
    *,
    table: Literal["messages", "candidates"] = "messages",
    limit: int = 20,  # arch01: default FTS5 search result limit
) -> list[dict[str, Any]]:
    """Read-only FTS5 search over redacted private messages or candidates."""
    q = _require_str(query, "query")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be an integer between 1 and 200")
    layout = validate_private_root(root, create=False)
    with connect_ledger(layout, readonly=True) as db:
        try:
            if table == "messages":
                rows = db.execute(
                    """
                    SELECT m.source_sha256, m.conversation_id, m.message_id,
                           m.role, m.active_branch, m.raw_text_sha256,
                           m.redacted_text
                    FROM messages_fts AS f
                    JOIN messages AS m
                      ON m.source_sha256 = f.source_sha256
                     AND m.conversation_id = f.conversation_id
                     AND m.message_id = f.message_id
                    WHERE messages_fts MATCH ?
                    ORDER BY bm25(messages_fts), m.conversation_id, m.message_id
                    LIMIT ?
                    """,
                    (q, limit),
                ).fetchall()
                return [dict(row) for row in rows]
            if table == "candidates":
                rows = db.execute(
                    """
                    SELECT c.candidate_id, c.source_sha256, c.conversation_id,
                           c.message_id, c.start_offset, c.end_offset, c.kind,
                           c.speaker, c.active_branch, c.negated, c.uncertain,
                           c.redacted_quote, c.review_status
                    FROM candidates_fts AS f
                    JOIN candidates AS c ON c.candidate_id = f.candidate_id
                    WHERE candidates_fts MATCH ?
                    ORDER BY bm25(candidates_fts), c.candidate_id
                    LIMIT ?
                    """,
                    (q, limit),
                ).fetchall()
                return [dict(row) for row in rows]
        except sqlite3.OperationalError as exc:
            raise ValueError(f"invalid search query: {exc}") from exc
    raise ValueError("table must be 'messages' or 'candidates'")


def record_review(
    root: Path,
    *,
    target_kind: Literal["candidate", "handover"],
    target_id: str,
    new_status: str,
    reviewer: str,
    note: str = "",
    apply: bool = False,
) -> dict[str, Any]:
    """Explicit review-before-apply disposition recorder (dry-run by default)."""
    if target_kind not in ("candidate", "handover"):
        raise ValueError("target_kind must be 'candidate' or 'handover'")
    _require_str(target_id, "target_id")
    _require_str(reviewer, "reviewer")
    if new_status not in _ALLOWED_REVIEW_TRANSITIONS:
        raise ValueError(
            f"new_status must be one of {sorted(_ALLOWED_REVIEW_TRANSITIONS)}"
        )
    layout = validate_private_root(root, create=False)
    if not apply:
        with connect_ledger(layout, readonly=True) as db:
            row = _fetch_review_target(db, target_kind, target_id)
            if target_kind == "handover":
                _verify_handover_review_bytes(layout, row)
        return {
            "schema": STORAGE_SCHEMA,
            "mode": "dry_run",
            "applied": False,
            "target_kind": target_kind,
            "target_id": target_id,
            "current_status": row[
                "status" if target_kind == "handover" else "review_status"
            ],
            "proposed_status": new_status,
            "reviewer": reviewer,
        }

    recorded_at = _utc_now()
    decision_id = hashlib.sha256(
        f"{target_kind}:{target_id}:{new_status}:{reviewer}:{recorded_at}".encode(
            "utf-8"
        )
    ).hexdigest()[:32]
    with _exclusive_lock(layout.lock_path):
        with connect_ledger(layout, readonly=False) as db:
            row = _fetch_review_target(db, target_kind, target_id)
            if target_kind == "handover":
                _verify_handover_review_bytes(layout, row)
            with db:
                db.execute(
                    """
                    INSERT INTO review_decisions(
                        decision_id, target_kind, target_id, new_status,
                        reviewer, note, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        decision_id,
                        target_kind,
                        target_id,
                        new_status,
                        reviewer,
                        note,
                        recorded_at,
                    ),
                )
                if target_kind == "candidate":
                    db.execute(
                        "UPDATE candidates SET review_status=? WHERE candidate_id=?",
                        (new_status, target_id),
                    )
                else:
                    db.execute(
                        "UPDATE staged_handovers SET status=? WHERE handover_id=?",
                        (new_status, target_id),
                    )
    return {
        "schema": STORAGE_SCHEMA,
        "mode": "applied",
        "applied": True,
        "decision_id": decision_id,
        "target_kind": target_kind,
        "target_id": target_id,
        "new_status": new_status,
        "reviewer": reviewer,
        "recorded_at": recorded_at,
    }


def _fetch_review_target(
    db: sqlite3.Connection, target_kind: str, target_id: str
) -> dict[str, Any]:
    if target_kind == "candidate":
        row = db.execute(
            "SELECT candidate_id, review_status FROM candidates WHERE candidate_id=?",
            (target_id,),
        ).fetchone()
    else:
        row = db.execute(
            """SELECT handover_id, status, source_sha256, content_sha256,
                      output_relpath FROM staged_handovers WHERE handover_id=?""",
            (target_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"{target_kind} {target_id!r} not found in ledger")
    return dict(row)


def _verify_handover_review_bytes(
    layout: PrivateStorageLayout, row: Mapping[str, Any]
) -> None:
    """Bind a review to the immutable staged handover actually on disk."""
    source = _require_sha256(row["source_sha256"], "source_sha256")
    content = _require_sha256(row["content_sha256"], "content_sha256")
    expected = f"staged_handovers/{source}_{content}_handover.md"
    if row["output_relpath"] != expected:
        raise ValueError("staged handover path identity conflict")
    target = layout.root / _safe_relpath(expected)
    _check_private_file(target)
    if not target.is_file() or _sha256_bytes(target.read_bytes()) != content:
        raise ValueError("staged handover content conflict")


def store_status(root: Path) -> dict[str, Any]:
    """Return read-only counts and batch checkpoint summaries for ``root``."""
    layout = validate_private_root(root, create=False)
    with connect_ledger(layout, readonly=True) as db:
        counts = {
            table: int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in (
                "raw_sources",
                "batches",
                "receipts",
                "messages",
                "candidates",
                "reconciliations",
                "review_decisions",
                "staged_handovers",
            )
        }
        batches = [
            dict(row)
            for row in db.execute(
                "SELECT batch_id, source_sha256, status, processed_conversations, "
                "total_conversations, checkpoint_cursor, updated_at FROM batches "
                "ORDER BY created_at"
            ).fetchall()
        ]
    return {
        "schema": STORAGE_SCHEMA,
        "root": str(layout.root),
        "counts": counts,
        "batches": batches,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Private transcript persistence CLI (dry-run by default)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ingest_p = sub.add_parser(
        "ingest", help="Normalize, redact, extract, and optionally persist."
    )
    ingest_p.add_argument("--input", type=Path, required=True)
    ingest_p.add_argument("--root", type=Path, default=DEFAULT_PRIVATE_ROOT)
    ingest_p.add_argument("--persist", action="store_true", default=False)
    ingest_p.add_argument("--batch-id", default=None)
    ingest_p.add_argument("--resume", action="store_true", default=False)
    ingest_p.add_argument("--chunk-size", type=int, default=50)
    ingest_p.add_argument("--stage-handover", action="store_true", default=False)

    search_p = sub.add_parser(
        "search", help="Search redacted private messages or candidates."
    )
    search_p.add_argument("--root", type=Path, default=DEFAULT_PRIVATE_ROOT)
    search_p.add_argument("--query", required=True)
    search_p.add_argument(
        "--table", choices=("messages", "candidates"), default="messages"
    )
    search_p.add_argument("--limit", type=int, default=20)

    status_p = sub.add_parser(
        "status", help="Inspect ledger counts and batch checkpoints."
    )
    status_p.add_argument("--root", type=Path, default=DEFAULT_PRIVATE_ROOT)

    review_p = sub.add_parser("review", help="Record an explicit review disposition.")
    review_p.add_argument("--root", type=Path, default=DEFAULT_PRIVATE_ROOT)
    review_p.add_argument(
        "--target-kind", choices=("candidate", "handover"), required=True
    )
    review_p.add_argument("--target-id", required=True)
    review_p.add_argument(
        "--status", choices=("approved", "rejected", "superseded"), required=True
    )
    review_p.add_argument("--reviewer", required=True)
    review_p.add_argument("--note", default="")
    review_p.add_argument("--apply", action="store_true", default=False)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """JSON-first CLI entrypoint; dry-run by default."""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "ingest":
            if args.input.is_symlink() or not args.input.is_file():
                raise ValueError("input must be a regular non-symlink file")
            if args.input.stat().st_size > ingest_mod.MAX_BYTES:
                raise ValueError("input exceeds MAX_BYTES limit")
            raw = args.input.read_bytes()
            result: Any = run_pipeline(
                raw,
                root=args.root,
                persist=args.persist,
                batch_id=args.batch_id,
                resume=args.resume,
                chunk_size=args.chunk_size,
                stage_handover=args.stage_handover,
            )
        elif args.command == "search":
            result = {
                "schema": STORAGE_SCHEMA,
                "table": args.table,
                "results": search_store(
                    args.root, args.query, table=args.table, limit=args.limit
                ),
            }
        elif args.command == "status":
            result = store_status(args.root)
        else:
            result = record_review(
                args.root,
                target_kind=args.target_kind,
                target_id=args.target_id,
                new_status=args.status,
                reviewer=args.reviewer,
                note=args.note,
                apply=args.apply,
            )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
