"""Opt-in native DFI workbook wired into ``run_full_pipeline_v14.py`` (#2541)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf
from openpyxl import load_workbook

import run_full_pipeline_v14 as rfp
from analytics.dfi_workbook import DFI_WORKBOOK_F5_CAVEAT
from tests.app.test_pipeline_native_receipt_2170 import _cli


def _cfg(tmp_path: Path, **overrides: Any) -> Any:
    base: dict[str, Any] = {
        "write_artifacts": True,
        "export_dir": str(tmp_path / "out"),
        "native_receipt": {"path": str(tmp_path / "receipt.json")},
        "dfi_workbook": {"path": str(tmp_path / "dfi.xlsx")},
    }
    base.update(overrides)
    return OmegaConf.create(base)


def _destination(cfg: Any) -> Path | None:
    return rfp._dfi_workbook_destination(cfg, rfp._native_receipt_destination(cfg))


def test_request_validation(tmp_path: Path) -> None:
    assert _destination(OmegaConf.create({})) is None
    assert _destination(_cfg(tmp_path, dfi_workbook={"path": None})) is None
    assert _destination(_cfg(tmp_path)) == tmp_path / "dfi.xlsx"
    (tmp_path / "exists.xlsx").write_bytes(b"")
    refused = {
        "mapping": {"dfi_workbook": "dfi.xlsx"},
        "unknown": {"dfi_workbook": {"path": None, "extra": 1}},
        "non-empty": {"dfi_workbook": {"path": " "}},
        "absolute .xlsx": {"dfi_workbook": {"path": "dfi.xlsx"}},
        "must not exist": {"dfi_workbook": {"path": str(tmp_path / "exists.xlsx")}},
        "requires native_receipt": {"native_receipt": {"path": None}},
        "outside export_dir": {
            "dfi_workbook": {"path": str(tmp_path / "out" / "dfi.xlsx")}
        },
    }
    for match, overrides in refused.items():
        with pytest.raises(ValueError, match=match):
            _destination(_cfg(tmp_path, **overrides))
    csv = _cfg(tmp_path, dfi_workbook={"path": str(tmp_path / "dfi.csv")})
    with pytest.raises(ValueError, match="absolute .xlsx"):
        _destination(csv)


def test_conf_default_is_off() -> None:
    conf = OmegaConf.load(
        rfp.__file__.replace(
            "run_full_pipeline_v14.py", "conf/run_full_pipeline_v14.yaml"
        )
    )
    assert conf.dfi_workbook.path is None


@pytest.mark.slow
def test_cli_opt_in_builds_verified_workbook(tmp_path: Path) -> None:
    workbook = tmp_path / "dfi.xlsx"
    code, result = _cli(
        f"export_dir={tmp_path / 'out'}",
        f"native_receipt.path={tmp_path / 'receipt.json'}",
        f"dfi_workbook.path={workbook}",
    )
    assert code == 0, result
    record = result["dfi_workbook"]
    assert record["path"] == str(workbook)
    assert record["sha256"] == hashlib.sha256(workbook.read_bytes()).hexdigest()
    assert record["native_receipt_sha256"] == result["native_receipt"]["sha256"]
    assert record["finance_eligible"] is False
    assert record["dfi_terms"] == "NOT_INFERRED"
    assert record["input_count"] > 0
    wb = load_workbook(workbook)
    assert wb["Control_Provenance"]["A1"].value == DFI_WORKBOOK_F5_CAVEAT
    ledger = [str(r) for r in wb["Module_Ledger"].iter_rows(values_only=True)]
    assert any("analytics.executive_workbook" in r for r in ledger)


@pytest.mark.slow
def test_cli_refuses_without_native_receipt(tmp_path: Path) -> None:
    code, result = _cli(
        f"export_dir={tmp_path / 'out'}",
        f"dfi_workbook.path={tmp_path / 'dfi.xlsx'}",
    )
    assert code == 1
    assert "requires native_receipt" in result["error"]
    assert not (tmp_path / "dfi.xlsx").exists()
