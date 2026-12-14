from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.runtime_field_review_parity import ReviewPins, verify_field_review
from scripts.verify_native_artifact_receipt import ArtifactReceiptError


def fixture(tmp_path: Path, defect: str = "") -> tuple[Path, Path, ReviewPins]:
    field: dict[str, Any] = {
        "path": ["a", 0],
        "submitted": {"kind": "integer", "value": 1},
        "resolved": {"kind": "integer", "value": 1},
        "change": "unchanged",
    }
    row: dict[str, Any] = {
        "case": "synthetic",
        "path": "a[0]",
        "raw_present": True,
        "resolved_present": True,
        "raw": 1,
        "resolved": 1,
        "effective_value": None,
        "status": "MATCH_SCREENING_ONLY",
        "authority": "synthetic label",
        "target": 1.0,
    }
    fields = [field]
    rows = [row]
    if defect == "ambiguous":
        field["path"] = ["a[0]"]
    elif defect == "bool":
        row["raw"] = True
    elif defect == "presence":
        row["raw_present"] = False
    elif defect == "duplicate":
        rows.append(row.copy())
    elif defect == "missing":
        fields.append(dict(field, path=["b"]))
    elif defect == "effective":
        row["effective_value"] = 1
    elif defect == "status":
        row["target"] = 2
    elif defect == "unknown":
        row["status"] = "APPROVED"
    elif defect == "label":
        row["authority"] = None
    elif defect == "kind":
        field["resolved"]["kind"] = "boolean"
    elif defect == "change":
        field["change"] = "added"
    elif defect == "unbound":
        row["status"] = "REPRICE_REQUALIFY_OR_CONFIRM"
    elif defect == "proxy":
        row["status"] = "BLENDED_PROXY_MUST_REPLACE"
    elif defect == "contradiction":
        row.update(status="CONTRADICTS_OWNER_SCREENING_OR_POLICY", target=2)
    elif defect == "valid_proxy":
        row.update(status="BLENDED_PROXY_MUST_REPLACE", target={"A": 2, "B": 3})
    elif defect == "valid_unbound":
        row.update(status="REPRICE_REQUALIFY_OR_CONFIRM", authority=None, target=None)
    data = {
        "profiles": [
            {
                "case": "synthetic",
                "result": {
                    "schema": "dutchbay.runtime-config-lineage.v1",
                    "owner_authority_established": False,
                    "effective_values_admitted": 0,
                    "fields": fields,
                },
            }
        ]
    }
    a, b = tmp_path / "lineage.json", tmp_path / "review.json"
    a.write_text(json.dumps(data))
    b.write_text(json.dumps(rows))
    return (
        a,
        b,
        ReviewPins(
            lineage_sha256=hashlib.sha256(a.read_bytes()).hexdigest(),
            review_sha256=hashlib.sha256(b.read_bytes()).hexdigest(),
        ),
    )


@pytest.mark.parametrize(
    "defect", ["", "contradiction", "valid_proxy", "valid_unbound"]
)
def test_held(tmp_path: Path, defect: str) -> None:
    a, b, pins = fixture(tmp_path, defect)
    result = verify_field_review(a, b, pins=pins)
    assert result["fields"] == 1 and result["release"] == "HOLD"
    assert (
        result["exact_source_bindings_established"] == 0
        and result["effective_values_admitted"] == 0
    )


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("ambiguous", "ambiguous"),
        ("bool", "observation"),
        ("presence", "presence"),
        ("duplicate", "duplicate review"),
        ("missing", "incomplete"),
        ("effective", "effective"),
        ("status", "screening status"),
        ("unknown", "unknown review"),
        ("label", "missing screening"),
        ("kind", "typed leaf"),
        ("change", "change mismatch"),
        ("unbound", "unbound row"),
        ("proxy", "invalid proxy"),
    ],
)
def test_rehashed(tmp_path: Path, defect: str, message: str) -> None:
    a, b, pins = fixture(tmp_path, defect)
    with pytest.raises(ArtifactReceiptError, match=message):
        verify_field_review(a, b, pins=pins)


def test_digest(tmp_path: Path) -> None:
    a, b, pins = fixture(tmp_path)
    b.write_text("[]")
    with pytest.raises(ArtifactReceiptError, match="digest"):
        verify_field_review(a, b, pins=pins)


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.runtime_field_review_parity import main

    a, b, pins = fixture(tmp_path)
    monkeypatch.setattr(
        "sys.argv",
        [
            "runtime_field_review_parity",
            "--lineage",
            str(a),
            "--review",
            str(b),
            "--lineage-sha256",
            pins.lineage_sha256,
            "--review-sha256",
            pins.review_sha256,
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["fields"] == 1
