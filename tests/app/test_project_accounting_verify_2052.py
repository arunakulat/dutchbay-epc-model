"""Positive and hostile negative controls for private project accounting annexure verification (#2052)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports.project_accounting_verify import (
    EXPECTED_SCHEMA,
    ProjectAccountingVerificationError,
    verify_project_accounting_annexure,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_valid_annexure(root: Path) -> Path:
    annex = root / "annexure"
    annex.mkdir()
    receipt_sha = "a" * 64
    scenario_sha = "b" * 64

    accounting_payload: dict[str, Any] = {
        "schema": "project-accounting-v1",
        "receipt_sha256": receipt_sha,
        "scenario_sha256": scenario_sha,
        "request_sha256": "c" * 64,
        "accounting": {
            "authority": "internal_screening_only",
            "limitations": "bounded arithmetic only",
            "rows": [
                {"assessment_year": 2027},
                {"assessment_year": 2028},
            ],
        },
    }
    casper_payload: dict[str, Any] = {
        "metadata": {
            "internal_project_accounting": {
                "receipt_sha256": receipt_sha,
                "scenario_sha256": scenario_sha,
                "assessment_years": 2,
                "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
            }
        }
    }
    files_bytes: dict[str, bytes] = {
        "accounting.json": json.dumps(accounting_payload, sort_keys=True).encode(
            "utf-8"
        ),
        "accounting.xlsx": b"PK\x03\x04synthetic-xlsx-bytes",
        "accounting.html": b"<html><body>Synthetic accounting report</body></html>",
        "accounting.pdf": b"%PDF-1.7\nsynthetic-pdf-bytes\n%%EOF\n",
        "accounting-casper.json": json.dumps(casper_payload, sort_keys=True).encode(
            "utf-8"
        ),
    }
    manifest_files: dict[str, str] = {}
    for name, payload in files_bytes.items():
        (annex / name).write_bytes(payload)
        manifest_files[name] = _sha(payload)

    manifest = {
        "schema": EXPECTED_SCHEMA,
        "receipt_sha256": receipt_sha,
        "files": manifest_files,
    }
    (annex / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True), encoding="utf-8"
    )
    return annex


def test_verify_valid_annexure_by_dir_and_manifest_path(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    receipt = verify_project_accounting_annexure(annex)
    assert receipt.schema == EXPECTED_SCHEMA
    assert receipt.receipt_sha256 == "a" * 64
    assert receipt.scenario_sha256 == "b" * 64
    assert receipt.assessment_years == 2
    assert receipt.lender_reliance_granted is False
    assert receipt.independent_r3_approved is False

    via_manifest = verify_project_accounting_annexure(annex / "manifest.json")
    assert via_manifest == receipt


def test_rejects_tampered_artifact_bytes(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    (annex / "accounting.xlsx").write_bytes(b"tampered-workbook")
    with pytest.raises(ProjectAccountingVerificationError, match="SHA-256 mismatch"):
        verify_project_accounting_annexure(annex)


def test_rejects_orphan_extra_file(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    (annex / "unexpected.txt").write_text("orphan", encoding="utf-8")
    with pytest.raises(ProjectAccountingVerificationError, match="inventory mismatch"):
        verify_project_accounting_annexure(annex)


def test_rejects_symlinked_artifact_and_symlinked_dir(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    outside = tmp_path / "outside.html"
    outside.write_bytes((annex / "accounting.html").read_bytes())
    (annex / "accounting.html").unlink()
    (annex / "accounting.html").symlink_to(outside)
    with pytest.raises(ProjectAccountingVerificationError, match="non-symlink"):
        verify_project_accounting_annexure(annex)

    link_dir = tmp_path / "linked"
    link_dir.symlink_to(annex)
    with pytest.raises(ProjectAccountingVerificationError, match="symlink"):
        verify_project_accounting_annexure(link_dir)


def test_rejects_non_pdf_header_even_when_manifest_hash_matches(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    bad_pdf = b"NOT-A-PDF-HEADER"
    (annex / "accounting.pdf").write_bytes(bad_pdf)
    manifest = json.loads((annex / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"]["accounting.pdf"] = _sha(bad_pdf)
    (annex / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ProjectAccountingVerificationError, match="%PDF"):
        verify_project_accounting_annexure(annex)


def test_rejects_missing_f5_non_reliance_notice(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    casper = json.loads((annex / "accounting-casper.json").read_text(encoding="utf-8"))
    casper["metadata"]["internal_project_accounting"][
        "non_reliance_notice"
    ] = "stripped"
    raw = json.dumps(casper, sort_keys=True).encode("utf-8")
    (annex / "accounting-casper.json").write_bytes(raw)
    manifest = json.loads((annex / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"]["accounting-casper.json"] = _sha(raw)
    (annex / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(
        ProjectAccountingVerificationError, match="F5_NON_RELIANCE_NOTICE"
    ):
        verify_project_accounting_annexure(annex)


def test_rejects_duplicate_json_keys_in_manifest(tmp_path: Path) -> None:
    annex = _write_valid_annexure(tmp_path)
    raw = (annex / "manifest.json").read_text(encoding="utf-8")
    (annex / "manifest.json").write_text(
        raw[:-1] + ',"schema":"shadow"}', encoding="utf-8"
    )
    with pytest.raises(ProjectAccountingVerificationError, match="duplicate JSON key"):
        verify_project_accounting_annexure(annex)
