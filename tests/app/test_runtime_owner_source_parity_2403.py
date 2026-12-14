from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.runtime_owner_source_parity import (
    OwnerSourceExpectation,
    main,
    verify_owner_source_parity,
)
from scripts.verify_native_artifact_receipt import ArtifactReceiptError

ISSUE = "https://github.com/example/fiction/issues/1"
URL = ISSUE + "#issuecomment-42"
STAMP = "2026-01-01T00:00:00Z"


def write(path: Path, value: Any) -> str:
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def fixture(root: Path, defect: str = "") -> OwnerSourceExpectation:
    root.mkdir()
    snap = {
        "id": 42,
        "html_url": URL,
        "updated_at": STAMP,
        "author_association": "OWNER",
        "user": {"login": "fictional"},
        "body": "Synthetic only.",
    }
    if defect == "actor":
        snap["author_association"] = "MEMBER"
    elif defect == "body":
        snap["body"] = ""
    elif defect == "identity":
        snap["id"] = True
    pin = {
        "id": 42,
        "url": URL,
        "updated_at": STAMP,
        "sha256": write(root / "owner-source-42.json", snap),
    }
    rt = [{"id": "RT-01", "topic": "fictional"}]
    binding = {"tracker": URL, "scope": "screening only"}
    a = {
        "schema": "g0.authority.reconciliation.v1",
        "G0_accepted": False,
        "execution_authorized": False,
        "G1_selected": False,
        "effective_config": None,
        "runtime_groups": rt,
        "decision_sources": [pin.copy()],
    }
    d = {
        "schema_version": "1.0",
        "release": "HOLD",
        "actual_effective_current_config": None,
        "actual_current_override_sha256": None,
        "rows": [{"id": "G0-01", "status": "HELD", "owner_decision": binding.copy()}],
        "owner_authorization": binding.copy(),
    }
    if defect == "g0":
        a["G0_accepted"] = True
    elif defect == "missing":
        del a["effective_config"]
    elif defect == "release":
        d["release"] = "GO"
    elif defect == "runtime":
        a["runtime_groups"] = [{"id": "RT-02"}]
    elif defect == "source_pin":
        a["decision_sources"][0]["sha256"] = "0" * 64
    elif defect == "source_population":
        a["decision_sources"] = [pin.copy(), pin.copy()]
    elif defect == "reference":
        d["rows"][0]["owner_decision"]["tracker"] = ISSUE + "#issuecomment-43"
    elif defect == "top":
        d["owner_authorization"]["tracker"] = "unknown"
    elif defect == "row":
        d["rows"][0]["id"] = "G0-02"
    elif defect == "status":
        d["rows"][0]["status"] = True
    elif defect == "schema":
        a["schema"] = "unsupported"
    return OwnerSourceExpectation.model_validate(
        {
            "schema_id": "dutchbay.runtime-owner-source-expectation.v1",
            "owner_login": "fictional",
            "issue_url": ISSUE,
            "authority_sha256": write(root / "authority-reconciliation.json", a),
            "decision_sha256": write(root / "ANN-C-G0-decision-object.json", d),
            "runtime_sha256": write(root / "runtime-confirmation-register.json", rt),
            "sources": [pin],
            "decision_ids": ["G0-01"],
            "runtime_ids": ["RT-01"],
        }
    )


def test_valid(tmp_path: Path) -> None:
    root = tmp_path / "out"
    expected = fixture(root)
    result = verify_owner_source_parity(root, expected=expected)
    assert result.sources[0].digest.value == expected.sources[0].sha256
    assert result.decisions[0].source_id == 42
    assert result.release == "HOLD" and result.effective_values_admitted == 0
    assert result.owner_authority_established is False


@pytest.mark.parametrize(
    ("defect", "match"),
    [
        ("actor", "owner claim"),
        ("body", "empty source"),
        ("identity", "snapshot identity"),
        ("g0", "not held"),
        ("missing", "not held"),
        ("release", "not held"),
        ("runtime", "runtime register mismatch"),
        ("source_pin", "register pin mismatch"),
        ("source_population", "source population"),
        ("reference", "unbound owner"),
        ("top", "unbound top"),
        ("row", "decision population"),
        ("status", "recorded decision status"),
        ("schema", "unsupported archive schema"),
    ],
)
def test_rehashed_refusals(tmp_path: Path, defect: str, match: str) -> None:
    root = tmp_path / "out"
    expected = fixture(root, defect)
    with pytest.raises(ArtifactReceiptError, match=match):
        verify_owner_source_parity(root, expected=expected)


def test_wrong_digest(tmp_path: Path) -> None:
    root = tmp_path / "out"
    expected = fixture(root)
    (root / "owner-source-42.json").write_text("{}")
    with pytest.raises(ArtifactReceiptError, match="archive digest"):
        verify_owner_source_parity(root, expected=expected)


def test_duplicate_expectation(tmp_path: Path) -> None:
    root = tmp_path / "out"
    expected = fixture(root)
    with pytest.raises(ArtifactReceiptError, match="duplicate source"):
        verify_owner_source_parity(
            root, expected=expected.model_copy(update={"sources": expected.sources * 2})
        )
    with pytest.raises(ArtifactReceiptError, match="duplicate decision"):
        verify_owner_source_parity(
            root, expected=expected.model_copy(update={"decision_ids": ["G0-01"] * 2})
        )


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "out"
    expected = fixture(root)
    p = tmp_path / "expected.json"
    p.write_text(expected.model_dump_json())
    monkeypatch.setattr(
        "sys.argv",
        ["runtime_owner_source_parity", "--root", str(root), "--expectation", str(p)],
    )
    main()
    assert json.loads(capsys.readouterr().out)["effective_values_admitted"] == 0
