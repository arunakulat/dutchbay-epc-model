"""Native DFI workbook adapter: verified native run -> self-verified workbook."""

import json
from pathlib import Path

import pytest
import yaml
from openpyxl import load_workbook

from analytics.dfi_workbook import DFI_WORKBOOK_F5_CAVEAT
from analytics.run_manifest import config_sha256
from scripts.dfi_native_adapter import (
    emit_native_dfi_workbook,
    project_scenario_inputs,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactReceiptError,
    capture_closed_native,
)
from tests.app import test_native_artifact_receipt_2170 as receipt_tests

REPO = Path(__file__).resolve().parents[2]
SCENARIO = REPO / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


@pytest.fixture
def native_run(tmp_path):
    """The canonical closed-native fixture, bound to a real resolved config."""
    config = yaml.safe_load(SCENARIO.read_text())
    root, expected, summary = receipt_tests.example.__wrapped__(tmp_path)
    identity = expected.run_identity.model_copy(
        update={"config_sha256": config_sha256(config)}
    )
    summary["run_manifest"] = identity.model_dump()
    (root / "summary.json").write_bytes(json.dumps(summary).encode())
    expected = expected.model_copy(update={"run_identity": identity})
    receipt = capture_closed_native(root, expected)
    return config, root, expected, receipt


def _emit(native_run, out, **overrides):
    config, root, expected, receipt = native_run
    kwargs = dict(
        config=config,
        native_root=root,
        native_receipt=receipt.canonical_bytes(),
        trusted_receipt_sha256=receipt.digest(),
        expected=expected,
        project_name="Synthetic test project",
        scenario_name="lendercase_2025Q4",
    )
    kwargs.update(overrides)
    return emit_native_dfi_workbook(out, **kwargs)


def test_round_trip_builds_and_verifies(native_run, tmp_path):
    config, _, expected, receipt = native_run
    out = tmp_path / "dfi.xlsx"
    result = _emit(native_run, out)
    assert result["finance_eligible"] is False
    assert result["dfi_terms"] == "NOT_INFERRED"
    assert result["native_receipt_sha256"] == receipt.digest()
    assert result["config_sha256"] == expected.run_identity.config_sha256
    assert result["assessed_modules"] == 1
    assert result["input_count"] >= 10
    wb = load_workbook(out)
    assert wb.sheetnames == ["Control_Provenance", "Inputs", "Module_Ledger"]
    assert wb["Control_Provenance"]["A1"].value == DFI_WORKBOOK_F5_CAVEAT
    cells = {
        value
        for row in wb["Inputs"].iter_rows(values_only=True)
        for value in row
        if isinstance(value, str)
    }
    assert {"project.capacity_mw", "tariff.lkr_per_kwh"} <= cells
    ledger = [str(r) for r in wb["Module_Ledger"].iter_rows(values_only=True)]
    assert any("app.reports.lender_report_emit" in r for r in ledger)


def test_inputs_only_from_catalog_paths_present(native_run):
    config = native_run[0]
    items = project_scenario_inputs(config, resolved_config_sha256="f" * 64)
    assert items and all(
        "resolved-config:sha256:" + "f" * 64 in i.provenance for i in items
    )
    assert len({i.key for i in items}) == len(items)
    trimmed = {"project": {"capacity_mw": 150}}
    only = project_scenario_inputs(trimmed, resolved_config_sha256="f" * 64)
    assert [(i.key, i.value) for i in only] == [("project.capacity_mw", 150)]


def test_unrepresentable_float_kept_as_text():
    items = project_scenario_inputs(
        {"project": {"capacity_mw": 0.1 + 0.2}}, resolved_config_sha256="f" * 64
    )
    assert items[0].value == repr(0.1 + 0.2) and items[0].number_format == "@"


def test_config_must_match_receipt(native_run, tmp_path):
    config = dict(native_run[0], project_name_override="changed")
    with pytest.raises(ValueError, match="config_sha256"):
        _emit(native_run, tmp_path / "dfi.xlsx", config=config)
    assert not (tmp_path / "dfi.xlsx").exists()


def test_untrusted_receipt_refused(native_run, tmp_path):
    with pytest.raises(ArtifactReceiptError):
        _emit(native_run, tmp_path / "dfi.xlsx", trusted_receipt_sha256="0" * 64)
    assert not (tmp_path / "dfi.xlsx").exists()


def test_fresh_xlsx_path_required(native_run, tmp_path):
    with pytest.raises(ValueError, match="fresh"):
        _emit(native_run, tmp_path / "dfi.csv")
    existing = tmp_path / "dfi.xlsx"
    existing.write_bytes(b"")
    with pytest.raises(ValueError, match="fresh"):
        _emit(native_run, existing)
