from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from scripts.runtime_field_source_binding import (
    Expectation,
    main,
    verify_field_source_bindings,
)
from scripts.verify_native_artifact_receipt import ArtifactReceiptError

ISSUE = "https://github.com/example/fiction/issues/1"


def write(path: Path, value: Any) -> str:
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def fixture(root: Path, defect: str = "") -> tuple[Path, Path, Expectation]:
    root.mkdir()
    source_pins = []
    for ident, stamp, body in [
        (1, "2026-01-01T00:00:00Z", "Earlier reference"),
        (2, "2026-01-02T00:00:00Z", "Held screening: 1 MW."),
    ]:
        url = f"{ISSUE}#issuecomment-{ident}"
        snap = {
            "id": ident,
            "html_url": url,
            "updated_at": stamp,
            "user": {"login": "fictional"},
            "author_association": "OWNER",
            "body": body,
        }
        if ident == 2:
            if defect == "actor":
                snap["author_association"] = "MEMBER"
            elif defect == "identity":
                snap["id"] = 9
            elif defect == "timestamp":
                snap["updated_at"] = stamp = "2026-01-02"
        source_pins.append(
            {
                "id": ident,
                "url": url,
                "updated_at": stamp,
                "sha256": write(root / f"owner-source-{ident}.json", snap),
            }
        )
    row = {
        "case": "synthetic",
        "path": "a[0]",
        "authority": "fictional reference",
        "target": 1,
        "effective_value": None,
    }
    binding = {
        "case": "synthetic",
        "path": ["a", 0],
        "recorded_authority": "fictional reference",
        "target": 1,
        "subject": "fictional",
        "candidate_unit": "MW",
        "basis": "DIRECT_SCREENING",
        "excerpt": {
            "source_id": 2,
            "start": 0,
            "end": 21,
            "quote": "Held screening: 1 MW.",
        },
        "earlier_context": {
            "source_id": 1,
            "start": 0,
            "end": 17,
            "quote": "Earlier reference",
        },
        "unit_approved": False,
        "effective_value": None,
    }
    rows = [
        row,
        {
            "case": "synthetic",
            "path": "b",
            "authority": None,
            "target": None,
            "effective_value": None,
        },
    ]
    bindings = [binding]
    if defect == "quote":
        binding["excerpt"]["quote"] = "invented"
    elif defect == "offset":
        binding["excerpt"]["end"] = 999
    elif defect == "unknown_source":
        binding["excerpt"]["source_id"] = 3
    elif defect == "target":
        binding["target"] = True
    elif defect == "label":
        binding["recorded_authority"] = "other"
    elif defect == "path":
        binding["path"] = ["a[0]"]
    elif defect == "duplicate":
        bindings.append(binding.copy())
    elif defect == "missing":
        rows.append(dict(row, path="c"))
    elif defect == "row_duplicate":
        rows.append(row.copy())
    elif defect == "effective":
        row["effective_value"] = 1
    elif defect == "unit":
        binding["unit_approved"] = True
    elif defect == "chronology":
        binding["excerpt"], binding["earlier_context"] = (
            binding["earlier_context"],
            binding["excerpt"],
        )
    elif defect == "unlabelled":
        binding["path"] = ["b"]
    elif defect == "source_dup":
        source_pins.append(source_pins[0])
    elif defect == "subject":
        binding["subject"] = " "
    elif defect == "unbound":
        row["target"] = None
    review, register = root / "review.json", root / "bindings.json"
    expected = Expectation.model_validate(
        {
            "schema_id": "dutchbay.runtime-field-source-expectation.v1",
            "owner_login": "fictional",
            "issue_url": ISSUE,
            "review_sha256": write(review, rows),
            "binding_sha256": write(
                register,
                {
                    "schema_id": "dutchbay.runtime-field-source-binding.v1",
                    "bindings": bindings,
                },
            ),
            "sources": source_pins,
        }
    )
    return review, register, expected


def test_valid(tmp_path: Path) -> None:
    root = tmp_path / "out"
    review, register, expected = fixture(root)
    result = verify_field_source_bindings(review, register, root, expected=expected)
    assert result["review_rows"] == 2 and result["candidate_bindings"] == 1
    assert (
        result["earlier_context_links"] == 1 and len(result["source_observations"]) == 2
    )
    assert result["release"] == "HOLD" and result["effective_values_admitted"] == 0
    assert result["semantic_approvals_established"] == 0


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("actor", "owner claim"),
        ("identity", "snapshot identity"),
        ("timestamp", "naive source"),
        ("quote", "excerpt mismatch"),
        ("offset", "excerpt mismatch"),
        ("unknown_source", "unknown source"),
        ("target", "target or authority"),
        ("label", "target or authority"),
        ("path", "ambiguous path"),
        ("duplicate", "duplicate binding"),
        ("missing", "incomplete labelled"),
        ("row_duplicate", "duplicate review"),
        ("effective", "effective review"),
        ("chronology", "context chronology"),
        ("unlabelled", "unknown or duplicate"),
        ("source_dup", "duplicate source"),
        ("subject", "invalid held"),
        ("unbound", "invalid labelled"),
    ],
)
def test_rehashed(tmp_path: Path, defect: str, message: str) -> None:
    root = tmp_path / "out"
    review, register, expected = fixture(root, defect)
    with pytest.raises(ArtifactReceiptError, match=message):
        verify_field_source_bindings(review, register, root, expected=expected)


def test_unit_refusal(tmp_path: Path) -> None:
    root = tmp_path / "out"
    review, register, expected = fixture(root, "unit")
    with pytest.raises(ValidationError):
        verify_field_source_bindings(review, register, root, expected=expected)


def test_digest(tmp_path: Path) -> None:
    root = tmp_path / "out"
    review, register, expected = fixture(root)
    register.write_text("{}")
    with pytest.raises(ArtifactReceiptError, match="digest"):
        verify_field_source_bindings(review, register, root, expected=expected)


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "out"
    review, register, expected = fixture(root)
    p = tmp_path / "expected.json"
    p.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        [
            "runtime_field_source_binding",
            "--review",
            str(review),
            "--bindings",
            str(register),
            "--source-root",
            str(root),
            "--expectation",
            str(p),
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["unit_approvals_established"] == 0
