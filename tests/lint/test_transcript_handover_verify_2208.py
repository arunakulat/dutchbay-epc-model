"""Positive and hostile negative controls for transcript handover verification (#2208)."""

from __future__ import annotations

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
