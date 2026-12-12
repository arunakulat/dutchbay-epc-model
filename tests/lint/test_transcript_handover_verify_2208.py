"""Positive and hostile negative controls for transcript handover verification (#2208)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.transcript_handover_verify import (
    EXPECTED_AUTHORITY,
    EXPECTED_SCHEMA,
    TranscriptHandoverError,
    serialize_receipt,
    verify_handover_bundle,
)
from scripts.transcript_ingest import normalize


def _sample_raw_transcript(message_text: str = "Hello DutchBay team.") -> bytes:
    payload: list[dict[str, Any]] = [
        {
            "id": "conv-001",
            "current_node": "n2",
            "mapping": {
                "n1": {
                    "id": "n1",
                    "parent": None,
                    "children": ["n2"],
                    "message": {
                        "id": "m1",
                        "author": {"role": "user"},
                        "recipient": "all",
                        "channel": None,
                        "create_time": 1700000000.0,
                        "content": {"content_type": "text", "parts": [message_text]},
                        "metadata": {},
                    },
                },
                "n2": {
                    "id": "n2",
                    "parent": "n1",
                    "children": [],
                    "message": {
                        "id": "m2",
                        "author": {"role": "assistant"},
                        "recipient": "all",
                        "channel": "final",
                        "create_time": 1700000005.0,
                        "content": {
                            "content_type": "text",
                            "parts": ["Recorded as private candidate only."],
                        },
                        "metadata": {},
                    },
                },
            },
        }
    ]
    return json.dumps(payload).encode("utf-8")


def test_verify_handover_bundle_passes_with_and_without_raw_source(
    tmp_path: Path,
) -> None:
    raw = _sample_raw_transcript()
    raw_path = tmp_path / "raw.json"
    raw_path.write_bytes(raw)
    bundle_path = tmp_path / "handover.json"
    bundle_path.write_bytes(serialize_receipt(normalize(raw)))

    receipt = verify_handover_bundle(bundle_path, raw_source_path=raw_path)
    assert receipt.schema == EXPECTED_SCHEMA
    assert receipt.authority == EXPECTED_AUTHORITY
    assert receipt.conversation_count == 1
    assert receipt.message_count == 2
    assert receipt.secret_scan_clean is True
    assert receipt.admissible_as_authority is False

    standalone = verify_handover_bundle(bundle_path)
    assert standalone.bundle_sha256 == receipt.bundle_sha256


@pytest.mark.parametrize(
    "bad_authority",
    [
        "owner_approved",
        "certified_authority",
        "merged_canonical",
        "trusted",
        "",
    ],
)
def test_rejects_elevated_or_unknown_authority_claims(
    tmp_path: Path, bad_authority: str
) -> None:
    bundle = json.loads(serialize_receipt(normalize(_sample_raw_transcript())))
    bundle["authority"] = bad_authority
    bundle_path = tmp_path / "bad_authority.json"
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="forbidden handover authority"):
        verify_handover_bundle(bundle_path)


def test_rejects_tampered_message_text_digest(tmp_path: Path) -> None:
    bundle = json.loads(serialize_receipt(normalize(_sample_raw_transcript())))
    bundle["conversations"][0]["messages"][0]["text"] = "Tampered message text"
    bundle_path = tmp_path / "tampered.json"
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="text_sha256 mismatch"):
        verify_handover_bundle(bundle_path)


def test_rejects_raw_source_digest_mismatch(tmp_path: Path) -> None:
    raw = _sample_raw_transcript("Original text")
    raw_path = tmp_path / "raw.json"
    raw_path.write_bytes(_sample_raw_transcript("Different text"))
    bundle_path = tmp_path / "handover.json"
    bundle_path.write_bytes(serialize_receipt(normalize(raw)))
    with pytest.raises(TranscriptHandoverError, match="raw source"):
        verify_handover_bundle(bundle_path, raw_source_path=raw_path)


@pytest.mark.parametrize(
    "secret_payload,expected_tag",
    [
        ("token ghp_1234567890abcdefghij1234567890", "github_token"),
        ("token github_pat_11ABCDEFGH_0123456789abcdef", "github_token"),
        (
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.signature12345",
            "bearer_jwt",
        ),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
            "pem_private_key",
        ),
        ("Cookie: session_id=secretvalue123", "http_cookie_header"),
        ("aws key AKIAIOSFODNN7EXAMPLE", "aws_access_key"),
    ],
)
def test_rejects_secret_and_credential_leakage(
    tmp_path: Path, secret_payload: str, expected_tag: str
) -> None:
    raw = _sample_raw_transcript(secret_payload)
    bundle_path = tmp_path / "leaked.json"
    bundle_path.write_bytes(serialize_receipt(normalize(raw)))
    with pytest.raises(TranscriptHandoverError, match=expected_tag):
        verify_handover_bundle(bundle_path)


def test_rejects_symlink_and_duplicate_json_keys(tmp_path: Path) -> None:
    raw = _sample_raw_transcript()
    target = tmp_path / "real.json"
    target.write_bytes(serialize_receipt(normalize(raw)))
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(TranscriptHandoverError, match="symlink"):
        verify_handover_bundle(link)

    dup = tmp_path / "dup.json"
    text = target.read_text(encoding="utf-8")
    dup.write_text(text[:-1] + ',"authority":"trusted"}', encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="duplicate JSON key"):
        verify_handover_bundle(dup)


def test_negative_controls_file_and_json_bounds(tmp_path: Path) -> None:
    """Reject non-Path, directory, empty, missing, non-finite JSON, and bad JSON."""
    with pytest.raises(TranscriptHandoverError, match="path must be a Path"):
        verify_handover_bundle("not_a_path")  # type: ignore[arg-type]

    d = tmp_path / "subdir"
    d.mkdir()
    with pytest.raises(TranscriptHandoverError, match="non-regular file"):
        verify_handover_bundle(d)

    empty = tmp_path / "empty.json"
    empty.write_bytes(b"")
    with pytest.raises(TranscriptHandoverError, match="empty or exceeds"):
        verify_handover_bundle(empty)

    with pytest.raises(TranscriptHandoverError, match="cannot read regular file"):
        verify_handover_bundle(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"{not-json")
    with pytest.raises(TranscriptHandoverError, match="invalid handover bundle JSON"):
        verify_handover_bundle(bad_json)

    nan_json = tmp_path / "nan.json"
    nan_json.write_text('{"x": NaN}', encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="non-finite JSON constant"):
        verify_handover_bundle(nan_json)


def _valid_bundle_dict() -> dict[str, object]:
    from scripts.transcript_handover_verify import (
        EXPECTED_AUTHORITY,
        EXPECTED_COVERAGE,
        EXPECTED_SCHEMA,
    )

    text = "hello"
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {
        "schema": EXPECTED_SCHEMA,
        "coverage": EXPECTED_COVERAGE,
        "authority": EXPECTED_AUTHORITY,
        "source_sha256": "a" * 64,
        "source_bytes": 10,
        "conversations": [
            {
                "conversation_id": "c1",
                "messages": [
                    {
                        "conversation_id": "c1",
                        "message_id": "m1",
                        "role": "user",
                        "active_branch": True,
                        "text": text,
                        "text_sha256": sha,
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda b: b.pop("schema"), "unexpected or missing"),
        (lambda b: b.__setitem__("schema", "bad"), "unsupported handover schema"),
        (lambda b: b.__setitem__("coverage", "bad"), "unsupported handover coverage"),
        (lambda b: b.__setitem__("source_sha256", "xyz"), "invalid source_sha256"),
        (lambda b: b.__setitem__("source_bytes", 0), "invalid source_bytes"),
        (lambda b: b.__setitem__("conversations", []), "non-empty list"),
        (lambda b: b.__setitem__("conversations", ["bad"]), "must be an object"),
        (
            lambda b: b["conversations"][0].__setitem__("conversation_id", " "),
            "invalid conversation_id",
        ),
        (
            lambda b: b["conversations"].append(dict(b["conversations"][0])),
            "duplicate conversation_id",
        ),
        (
            lambda b: b["conversations"][0].__setitem__("messages", "bad"),
            "messages must be a list",
        ),
        (
            lambda b: b["conversations"][0]["messages"].__setitem__(0, "bad"),
            "message entry must be an object",
        ),
        (
            lambda b: b["conversations"][0]["messages"][0].__setitem__(
                "conversation_id", "other"
            ),
            "conversation_id mismatch",
        ),
        (
            lambda b: b["conversations"][0]["messages"][0].__setitem__(
                "message_id", ""
            ),
            "invalid message_id",
        ),
        (
            lambda b: b["conversations"][0]["messages"].append(
                dict(b["conversations"][0]["messages"][0])
            ),
            "duplicate message_id",
        ),
        (
            lambda b: b["conversations"][0]["messages"][0].__setitem__(
                "role", "system"
            ),
            "unsupported message role",
        ),
        (
            lambda b: b["conversations"][0]["messages"][0].__setitem__(
                "active_branch", 1
            ),
            "strict bool",
        ),
        (
            lambda b: b["conversations"][0]["messages"][0].__setitem__("text", ""),
            "non-empty string",
        ),
    ],
)
def test_negative_controls_bundle_schema_and_fields(
    tmp_path: Path, mutator: object, match: str
) -> None:
    """Reject malformed bundle top-level, conversation, and message fields."""
    bundle = _valid_bundle_dict()
    mutator(bundle)  # type: ignore[operator]
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match=match):
        verify_handover_bundle(path)


def test_negative_controls_raw_source_recomputation(tmp_path: Path) -> None:
    """Reject raw source SHA-256 mismatch, normalization failure, and drift."""
    raw = tmp_path / "raw.json"
    raw_bytes = json.dumps(
        [
            {
                "id": "conv-1",
                "mapping": {
                    "n1": {
                        "id": "n1",
                        "message": {
                            "id": "m1",
                            "author": {"role": "user"},
                            "content": {"parts": ["hello"]},
                        },
                    }
                },
                "current_node": "n1",
            }
        ]
    ).encode("utf-8")
    raw.write_bytes(raw_bytes)

    # 1. Raw source SHA-256 mismatch (same byte length, different content)
    bundle_sha_mismatch = _valid_bundle_dict()
    bundle_sha_mismatch["source_bytes"] = len(raw_bytes)
    p1 = tmp_path / "b1.json"
    p1.write_text(json.dumps(bundle_sha_mismatch), encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="raw source SHA-256 mismatch"):
        verify_handover_bundle(p1, raw_source_path=raw)

    # 2. Raw source fails normalization
    bad_raw = tmp_path / "bad_raw.json"
    bad_raw_bytes = b"{}"
    bad_raw.write_bytes(bad_raw_bytes)
    bundle_bad_raw = _valid_bundle_dict()
    bundle_bad_raw["source_bytes"] = len(bad_raw_bytes)
    bundle_bad_raw["source_sha256"] = hashlib.sha256(bad_raw_bytes).hexdigest()
    p2 = tmp_path / "b2.json"
    p2.write_text(json.dumps(bundle_bad_raw), encoding="utf-8")
    with pytest.raises(TranscriptHandoverError, match="failed normalization"):
        verify_handover_bundle(p2, raw_source_path=bad_raw)
