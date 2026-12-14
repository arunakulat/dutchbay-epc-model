from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.run_manifest import config_sha256
from scripts.runtime_config_lineage import (
    LineageExpectation,
    audit_runtime_config,
    main,
)
from scripts.verify_native_artifact_receipt import ArtifactReceiptError


def fixture(raw: bytes, resolved: dict[str, Any]) -> tuple[bytes, LineageExpectation]:
    summary = json.dumps(
        {
            "status": "success",
            "scenario_result": {"config": resolved},
            "run_manifest": {"config_sha256": config_sha256(resolved)},
            "emitter_receipt": {"config_sha256": "c" * 64},
        }
    ).encode()
    return summary, LineageExpectation(
        schema_id="dutchbay.runtime-config-lineage-expectation.v1",
        submitted_yaml_sha256=hashlib.sha256(raw).hexdigest(),
        summary_sha256=hashlib.sha256(summary).hexdigest(),
        resolved_config_sha256=config_sha256(resolved),
        invocation_config_sha256="c" * 64,
    )


def test_typed_changes() -> None:
    raw = b'a: true\nb: 1\nc: null\nd: []\ne: {}\nf: [1, 2]\n"a.b": x\n'
    resolved = {"a": 1, "b": 1.0, "d": {}, "e": {}, "f": [1, 3], "a.b": "x", "g": None}
    summary, expected = fixture(raw, resolved)
    result = audit_runtime_config(raw, summary, expected=expected)
    rows = {r.path: r for r in result.fields}
    assert {k: r.change for k, r in rows.items()} == {
        ("a",): "changed",
        ("b",): "changed",
        ("c",): "removed",
        ("d",): "changed",
        ("e",): "unchanged",
        ("f", 0): "unchanged",
        ("f", 1): "changed",
        ("a.b",): "unchanged",
        ("g",): "added",
    }
    assert (
        rows[("a",)].submitted is not None and rows[("a",)].submitted.kind == "boolean"
    )
    assert rows[("g",)].submitted is None and rows[("g",)].resolved is not None
    assert (
        result.effective_values_admitted == 0
        and result.owner_authority_established is False
    )
    assert result.invocation_payload_reconstructed is False
    assert result.submitted_config_sha256 != result.invocation_config_sha256
    assert (
        json.loads(result.to_json())["schema"] == "dutchbay.runtime-config-lineage.v1"
    )


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"a: 1\na: 2\n", "duplicate"),
        (b"1: a\n", "non-string"),
        (b"a: &anchor [1]\nb: *anchor\n", "aliases"),
        (b"a: .inf\n", "nonfinite"),
        (b"a: 2026-01-01\n", "unsupported"),
        (b"[1,2]", "invalid mapping"),
        (b"a: [", "invalid submitted YAML"),
        (b"a: 1\n---\nb: 2", "invalid submitted YAML"),
        (b"a: " + b"[" * 65 + b"0" + b"]" * 65, "depth"),
    ],
)
def test_bad_yaml(raw: bytes, message: str) -> None:
    summary, expected = fixture(raw, {})
    with pytest.raises(ArtifactReceiptError, match=message):
        audit_runtime_config(raw, summary, expected=expected)


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("submitted_yaml_sha256", "YAML digest"),
        ("summary_sha256", "summary digest"),
        ("resolved_config_sha256", "resolved configuration digest"),
        ("invocation_config_sha256", "invocation digest"),
    ],
)
def test_bad_pin(key: str, message: str) -> None:
    raw = b"a: 1"
    summary, expected = fixture(raw, {"a": 1})
    with pytest.raises(ArtifactReceiptError, match=message):
        audit_runtime_config(
            raw, summary, expected=expected.model_copy(update={key: "0" * 64})
        )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"status": "failure"}, "not successful"),
        ({"scenario_result": None}, "invalid mapping"),
        ({"run_manifest": None}, "invalid mapping"),
        ({"emitter_receipt": None}, "invalid mapping"),
    ],
)
def test_rehashed_summary(change: dict[str, Any], message: str) -> None:
    raw = b"a: 1"
    summary, expected = fixture(raw, {"a": 1})
    summary = json.dumps(json.loads(summary) | change).encode()
    with pytest.raises(ArtifactReceiptError, match=message):
        audit_runtime_config(
            raw,
            summary,
            expected=expected.model_copy(
                update={"summary_sha256": hashlib.sha256(summary).hexdigest()}
            ),
        )


def test_empty_and_string_key_identity() -> None:
    raw = b"{}"
    summary, expected = fixture(raw, {"0": [None], "a.b": "x", "a": {"b": "y"}})
    r = audit_runtime_config(raw, summary, expected=expected)
    assert {x.path for x in r.fields} == {(), ("0", 0), ("a.b",), ("a", "b")}
    assert r.submitted_leaves == 1 and r.resolved_leaves == 3


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = b"a: 1"
    summary, expected = fixture(raw, {"a": 2})
    y = tmp_path / "a.yaml"
    s = tmp_path / "summary.json"
    e = tmp_path / "expectation.json"
    y.write_bytes(raw)
    s.write_bytes(summary)
    e.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        [
            "runtime_config_lineage",
            "--submitted-yaml",
            str(y),
            "--summary",
            str(s),
            "--expectation",
            str(e),
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["fields"][0]["change"] == "changed"
    with pytest.raises(ValidationError):
        LineageExpectation.model_validate(expected.model_dump() | {"extra": True})
