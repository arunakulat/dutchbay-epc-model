"""Held surface consistency: synthetic fixtures only, no model evaluation."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from openpyxl import Workbook, load_workbook

from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.run_identity import RUN_IDENTITY_FIELDS
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.assembly_provenance import ASSEMBLY_PROVENANCE_ATTACHMENT
from scripts import report_writer_surface_parity as parity

_FILES = (
    "summary.json",
    "executive_workbook.xlsx",
    "lender_report.pdf",
    "kpis.json",
    "debt_result.json",
    "equity_distribution.json",
)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def _pins(root: Path) -> dict[str, str]:
    return {name: _hash(root / name) for name in _FILES}


def _fixture(root: Path) -> tuple[Path, str]:
    yaml_path = root / "synthetic.yaml"
    yaml_path.write_text("project: {name: synthetic}\ncapex: {usd_total: 123456}\n")
    config = evaluated_scenario_config(load_scenario_config(yaml_path))
    digest = config_sha256(config)
    manifest = dict(
        zip(
            RUN_IDENTITY_FIELDS,
            (
                digest,
                "synthetic-engine",
                "synthetic-git",
                "synthetic-time",
                "synthetic-schema",
                "strict",
                7,
            ),
            strict=True,
        )
    )
    kpis: dict[str, Any] = {
        "value": 123.456,
        "count": 2,
        "flag": True,
        "label": "synthetic",
        "none": None,
        "series": [1, 2],
    }
    debt = {"loan": 10}
    equity = {"owners": ["synthetic"]}
    summary = {
        "run_manifest": manifest,
        "kpis": kpis,
        "debt_result": debt,
        "equity_distribution": equity,
        "scenario_result": {"config": config, "kpis": kpis, "debt_result": debt},
    }
    _write_json(root / "summary.json", summary)
    for key in ("kpis", "debt_result", "equity_distribution"):
        _write_json(root / f"{key}.json", summary[key])

    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.title = "Summary"
    sheet.append([EXECUTIVE_WORKBOOK_F5_CAVEAT])
    sheet.append([None, None])
    sheet.append(["Metric", "Value"])
    for key, value in kpis.items():
        if not isinstance(value, list):
            sheet.append([key, value])
    mf = wb.create_sheet("Manifest")
    mf.append(["Field", "Value"])
    for key, value in manifest.items():
        mf.append([key, None if value is None else str(value)])
    wb.save(root / "executive_workbook.xlsx")
    wb.close()
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((70, 70), "Synthetic report")
        doc.save(root / "lender_report.pdf")
    return yaml_path, digest


def _audit(root: Path, digest: str, **kwargs: Any) -> dict[str, Any]:
    return parity.audit_surface_parity(
        root, expected_config_sha256=digest, expected_files=_pins(root), **kwargs
    )


def _edit_wb(root: Path, sheet: str, cell: str, value: Any) -> None:
    path = root / "executive_workbook.xlsx"
    wb = load_workbook(path)
    try:
        wb[sheet][cell] = value
        wb.save(path)
    finally:
        wb.close()


def test_exact_yaml_and_surface_consistency(tmp_path: Path) -> None:
    source, digest = _fixture(tmp_path)
    pins = _pins(tmp_path)
    receipt = _audit(
        tmp_path,
        digest,
        scenario_yaml=source,
        expected_scenario_yaml_sha256=_hash(source),
    )
    assert receipt["original_yaml_checked"] is True
    assert receipt["surface_consistency"] == "consistent"
    assert receipt["workbook"]["scalar_kpis_matched"] == 5
    assert receipt["workbook"]["manifest_fields_total"] == len(RUN_IDENTITY_FIELDS)
    assert (
        receipt["pdf_text_geometry_only"]["assembly_provenance_attachment_present"]
        is False
    )
    assert receipt["qualification"] == "not_evaluated"
    assert receipt["report_go"] is receipt["release_authorized"] is False
    assert pins == _pins(tmp_path)


@pytest.mark.parametrize("which", ("missing", "extra", "wrong", "symlink"))
def test_invalid_fixed_pin_inventory_refused(tmp_path: Path, which: str) -> None:
    _, digest = _fixture(tmp_path)
    pins = _pins(tmp_path)
    if which == "missing":
        pins.pop("kpis.json")
    elif which == "extra":
        pins["other"] = "a" * 64
    elif which == "wrong":
        pins["kpis.json"] = "a" * 64
    else:
        path = tmp_path / "kpis.json"
        path.rename(tmp_path / "other.json")
        path.symlink_to(tmp_path / "other.json")
    with pytest.raises(parity.SurfaceParityError):
        parity.audit_surface_parity(
            tmp_path, expected_files=pins, expected_config_sha256=digest
        )


def test_original_yaml_wrong_pin_or_changed_scenario_refused(tmp_path: Path) -> None:
    source, digest = _fixture(tmp_path)
    with pytest.raises(parity.SurfaceParityError, match="byte pin"):
        _audit(
            tmp_path,
            digest,
            scenario_yaml=source,
            expected_scenario_yaml_sha256="a" * 64,
        )
    source.write_text("project: {name: another}\ncapex: {usd_total: 987654}\n")
    with pytest.raises(parity.SurfaceParityError, match="does not resolve"):
        _audit(
            tmp_path,
            digest,
            scenario_yaml=source,
            expected_scenario_yaml_sha256=_hash(source),
        )
    with pytest.raises(parity.SurfaceParityError, match="supplied together"):
        _audit(tmp_path, digest, scenario_yaml=source)
    with pytest.raises(parity.SurfaceParityError, match="configuration pin"):
        _audit(tmp_path, "a" * 64)


def test_native_type_mismatch_and_duplicate_json_refused(tmp_path: Path) -> None:
    _, digest = _fixture(tmp_path)
    debt = tmp_path / "debt_result.json"
    _write_json(debt, {"loan": 10.0})
    result = _audit(tmp_path, digest)
    assert result["surface_consistency"] == "mismatch"
    assert result["native_json_exact"]["debt_result"] is False
    debt.write_text('{"loan":10,"loan":10}')
    with pytest.raises(parity.SurfaceParityError, match="duplicate JSON"):
        _audit(tmp_path, digest)


@pytest.mark.parametrize("literal", ("NaN", "Infinity", "1e999"))
def test_nonfinite_native_json_refused(tmp_path: Path, literal: str) -> None:
    _, digest = _fixture(tmp_path)
    (tmp_path / "debt_result.json").write_text('{"loan":' + literal + "}")
    with pytest.raises(parity.SurfaceParityError, match="non-finite"):
        _audit(tmp_path, digest)


@pytest.mark.parametrize(
    ("sheet", "cell", "value", "field", "expected"),
    [
        ("Summary", "B4", 123.0, "scalar_kpi_mismatched_fields", "value"),
        ("Summary", "B6", 1, "scalar_kpi_mismatched_fields", "flag"),
        ("Summary", "A4", "unexpected", "scalar_kpi_missing_fields", "value"),
        ("Summary", "A4", "unexpected", "scalar_kpi_unexpected_fields", "unexpected"),
        (
            "Manifest",
            "B3",
            "another-engine",
            "manifest_mismatched_fields",
            "engine_version",
        ),
    ],
)
def test_workbook_mismatch_is_not_pass(
    tmp_path: Path, sheet: str, cell: str, value: Any, field: str, expected: str
) -> None:
    _, digest = _fixture(tmp_path)
    _edit_wb(tmp_path, sheet, cell, value)
    receipt = _audit(tmp_path, digest)
    assert receipt["surface_consistency"] == "mismatch"
    assert expected in receipt["workbook"][field]


@pytest.mark.parametrize(
    ("cell", "value", "message"),
    [
        ("B4", "=1+2", "formula"),
        ("A5", "value", "duplicate"),
        ("A1", "not the notice", "non-reliance"),
    ],
)
def test_loud_workbook_bad_structure(
    tmp_path: Path, cell: str, value: str, message: str
) -> None:
    _, digest = _fixture(tmp_path)
    _edit_wb(tmp_path, "Summary", cell, value)
    with pytest.raises(parity.SurfaceParityError, match=message):
        _audit(tmp_path, digest)


def test_rounding_is_technical_and_not_boolean_coercion(tmp_path: Path) -> None:
    _, digest = _fixture(tmp_path)
    _edit_wb(tmp_path, "Summary", "B4", 123.456 + 1e-13)
    assert _audit(tmp_path, digest)["surface_consistency"] == "consistent"


def test_pdf_overflow_and_blank_page_even_with_attachment(tmp_path: Path) -> None:
    _, digest = _fixture(tmp_path)
    path = tmp_path / "lender_report.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((page.rect.width - 20, 70), "synthetic overhanging text")
        doc.new_page()
        doc.embfile_add(ASSEMBLY_PROVENANCE_ATTACHMENT, b"not verified")
        doc.save(path)
    receipt = _audit(tmp_path, digest)
    pdf = receipt["pdf_text_geometry_only"]
    assert pdf["pages"] == 2 and pdf["pages_with_extracted_text"] == 1
    assert pdf["text_geometry_violations"][0]["page"] == 1
    assert pdf["assembly_provenance_attachment_present"]
    assert receipt["surface_consistency"] == "mismatch"
    assert receipt["qualification"] == "not_evaluated"


def test_input_mutation_during_inspection_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, digest = _fixture(tmp_path)
    original = parity._pdf

    def mutating_pdf(raw: bytes) -> dict[str, Any]:
        result = original(raw)
        (tmp_path / "kpis.json").write_text("{}")
        return result

    monkeypatch.setattr(parity, "_pdf", mutating_pdf)
    with pytest.raises(parity.SurfaceParityError, match="byte pin"):
        _audit(tmp_path, digest)


def test_cli_receipt_uses_external_expectation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, digest = _fixture(tmp_path)
    expected = tmp_path / "expected.json"
    _write_json(expected, {"config_sha256": digest, "files": _pins(tmp_path)})
    monkeypatch.setattr(
        sys, "argv", ["surface", str(tmp_path), "--expectation", str(expected)]
    )
    with pytest.raises(SystemExit) as raised:
        parity.main()
    assert raised.value.code == 0
    assert json.loads(capsys.readouterr().out)["surface_consistency"] == "consistent"
