"""Read-only offline transcript handover bundle integrity and secret-leakage verifier (#2208).

Verifies normalized ``transcript.graph-candidate.v1`` handover JSON bundles
without network access, persistence, or authority elevation. Verified bundles
remain untrusted private candidates (``admissible_as_authority=False``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from transcript_ingest import MAX_BYTES, ImportReceipt, normalize
else:
    from scripts.transcript_ingest import MAX_BYTES, ImportReceipt, normalize

EXPECTED_SCHEMA = "transcript.graph-candidate.v1"
EXPECTED_COVERAGE = "partial_visible_text_only"
EXPECTED_AUTHORITY = "untrusted_unreviewed_private_candidate"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_BUNDLE_KEYS = frozenset(
    {
        "schema",
        "coverage",
        "authority",
        "source_sha256",
        "source_bytes",
        "conversations",
    }
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "bearer_jwt",
        re.compile(
            r"\bBearer\s+eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
        ),
    ),
    (
        "pem_private_key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "http_cookie_header",
        re.compile(r"(?im)^(?:set-)?cookie\s*:\s*[^=\r\n]+=[^\r\n]+"),
    ),
    (
        "aws_access_key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
)


class TranscriptHandoverError(ValueError):
    """Fail-closed transcript handover integrity, authority, or secret-scan error."""


@dataclass(frozen=True)
class HandoverVerificationReceipt:
    """Read-only verification summary; never elevates candidate authority."""

    source_sha256: str
    source_bytes: int
    bundle_sha256: str
    conversation_count: int
    message_count: int
    schema: str
    authority: str
    coverage: str
    secret_scan_clean: bool
    admissible_as_authority: bool = False


def _strict_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise TranscriptHandoverError(f"duplicate JSON key: {key}")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise TranscriptHandoverError(f"non-finite JSON constant: {token}")


def _read_regular_file_no_follow(path: Path, *, limit: int = MAX_BYTES) -> bytes:
    """Read a regular non-symlink file with a strict byte bound."""
    if not isinstance(path, Path):
        raise TranscriptHandoverError("path must be a Path")
    if path.is_symlink():
        raise TranscriptHandoverError(f"symlink path refused: {path}")
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(path, open_flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise TranscriptHandoverError(f"non-regular file refused: {path}")
        if st.st_size == 0 or st.st_size > limit:
            raise TranscriptHandoverError(f"file empty or exceeds byte limit: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(limit + 1)
    except TranscriptHandoverError:
        if fd is not None:
            os.close(fd)
        raise
    except OSError as exc:
        if fd is not None:
            os.close(fd)
        raise TranscriptHandoverError(f"cannot read regular file: {path}") from exc
    if not 0 < len(data) <= limit:
        raise TranscriptHandoverError(f"file empty or exceeds byte limit: {path}")
    return data


def scan_text_for_secrets(text: str) -> tuple[str, ...]:
    """Return names of any high-confidence secret/credential patterns found."""
    hits: list[str] = []
    for name, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return tuple(hits)


def serialize_receipt(receipt: ImportReceipt) -> bytes:
    """Serialize an ImportReceipt to canonical UTF-8 JSON bytes."""
    payload = dataclasses.asdict(receipt)
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def verify_handover_bundle(
    bundle_path: Path,
    *,
    raw_source_path: Path | None = None,
) -> HandoverVerificationReceipt:
    """Verify a normalized transcript handover bundle offline and fail closed."""
    bundle_bytes = _read_regular_file_no_follow(bundle_path, limit=MAX_BYTES)
    try:
        parsed = json.loads(
            bundle_bytes.decode("utf-8"),
            object_pairs_hook=_strict_object_pairs,
            parse_constant=_reject_nonfinite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TranscriptHandoverError("invalid handover bundle JSON") from exc

    if not isinstance(parsed, dict) or set(parsed) != _REQUIRED_BUNDLE_KEYS:
        raise TranscriptHandoverError("unexpected or missing handover bundle keys")

    if parsed["schema"] != EXPECTED_SCHEMA:
        raise TranscriptHandoverError(
            f"unsupported handover schema: {parsed['schema']!r}"
        )
    if parsed["coverage"] != EXPECTED_COVERAGE:
        raise TranscriptHandoverError(
            f"unsupported handover coverage: {parsed['coverage']!r}"
        )
    if parsed["authority"] != EXPECTED_AUTHORITY:
        raise TranscriptHandoverError(
            f"forbidden handover authority claim: {parsed['authority']!r}"
        )

    source_sha256 = parsed["source_sha256"]
    if not isinstance(source_sha256, str) or _HEX64_RE.fullmatch(source_sha256) is None:
        raise TranscriptHandoverError("invalid source_sha256 digest")

    source_bytes = parsed["source_bytes"]
    if type(source_bytes) is not int or not 0 < source_bytes <= MAX_BYTES:
        raise TranscriptHandoverError("invalid source_bytes count")

    conversations = parsed["conversations"]
    if not isinstance(conversations, list) or not conversations:
        raise TranscriptHandoverError("conversations must be a non-empty list")

    seen_convs: set[str] = set()
    total_messages = 0
    bundle_index: dict[str, tuple[tuple[str, str, bool], ...]] = {}

    for conv in conversations:
        if not isinstance(conv, dict):
            raise TranscriptHandoverError("conversation entry must be an object")
        conv_id = conv.get("conversation_id")
        if not isinstance(conv_id, str) or not conv_id.strip():
            raise TranscriptHandoverError("invalid conversation_id")
        if conv_id in seen_convs:
            raise TranscriptHandoverError(f"duplicate conversation_id: {conv_id}")
        seen_convs.add(conv_id)

        messages = conv.get("messages")
        if not isinstance(messages, list):
            raise TranscriptHandoverError("conversation messages must be a list")

        seen_msg_ids: set[str] = set()
        msg_fingerprints: list[tuple[str, str, bool]] = []
        for msg in messages:
            if not isinstance(msg, dict):
                raise TranscriptHandoverError("message entry must be an object")
            if msg.get("conversation_id") != conv_id:
                raise TranscriptHandoverError("message conversation_id mismatch")
            msg_id = msg.get("message_id")
            if not isinstance(msg_id, str) or not msg_id.strip():
                raise TranscriptHandoverError("invalid message_id")
            if msg_id in seen_msg_ids:
                raise TranscriptHandoverError(f"duplicate message_id: {msg_id}")
            seen_msg_ids.add(msg_id)

            role = msg.get("role")
            if role not in ("user", "assistant"):
                raise TranscriptHandoverError(f"unsupported message role: {role!r}")

            active_branch = msg.get("active_branch")
            if type(active_branch) is not bool:
                raise TranscriptHandoverError("active_branch must be a strict bool")

            text = msg.get("text")
            if not isinstance(text, str) or not text:
                raise TranscriptHandoverError("message text must be a non-empty string")

            text_sha256 = msg.get("text_sha256")
            expected_text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if text_sha256 != expected_text_sha:
                raise TranscriptHandoverError(
                    f"message text_sha256 mismatch for {msg_id}"
                )

            secret_hits = scan_text_for_secrets(text)
            if secret_hits:
                raise TranscriptHandoverError(
                    f"secret/credential leakage detected ({', '.join(secret_hits)}) in {msg_id}"
                )

            msg_fingerprints.append((msg_id, expected_text_sha, active_branch))
            total_messages += 1

        bundle_index[conv_id] = tuple(msg_fingerprints)

    if raw_source_path is not None:
        raw_bytes = _read_regular_file_no_follow(raw_source_path, limit=MAX_BYTES)
        if len(raw_bytes) != source_bytes:
            raise TranscriptHandoverError("raw source byte length mismatch")
        if hashlib.sha256(raw_bytes).hexdigest() != source_sha256:
            raise TranscriptHandoverError("raw source SHA-256 mismatch")
        try:
            recomputed = normalize(raw_bytes)
        except ValueError as exc:
            raise TranscriptHandoverError("raw source failed normalization") from exc
        recomputed_index = {
            c.conversation_id: tuple(
                (m.message_id, m.text_sha256, m.active_branch) for m in c.messages
            )
            for c in recomputed.conversations
        }
        if recomputed_index != bundle_index:
            raise TranscriptHandoverError(
                "handover bundle messages do not match recomputed raw source normalization"
            )

    return HandoverVerificationReceipt(
        source_sha256=source_sha256,
        source_bytes=source_bytes,
        bundle_sha256=hashlib.sha256(bundle_bytes).hexdigest(),
        conversation_count=len(conversations),
        message_count=total_messages,
        schema=EXPECTED_SCHEMA,
        authority=EXPECTED_AUTHORITY,
        coverage=EXPECTED_COVERAGE,
        secret_scan_clean=True,
        admissible_as_authority=False,
    )
