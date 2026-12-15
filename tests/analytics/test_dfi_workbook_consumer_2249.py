"""Read back generated DFI workbooks; reject independently rehashed mutations."""

from hashlib import sha256

import pytest
from openpyxl import load_workbook

from analytics.dfi_workbook import build_dfi_workbook_foundation
from scripts.dfi_workbook_consumer import verify_dfi_workbook
from tests.analytics.test_dfi_workbook_foundation import (
    _sample_inputs,
    _sample_metadata,
)
from tests.analytics.test_dfi_workbook_ledger_validation import _sample_execution_ledger


@pytest.mark.parametrize("reverse", [False, True])
def test_dfi_consumer(tmp_path, reverse):
    metadata = _sample_metadata(scenario_name="variant" if reverse else "baseline")
    inputs = _sample_inputs()
    records = _sample_execution_ledger().records
    if reverse:
        inputs = tuple(reversed(inputs))
        records = tuple(reversed(records))
    path, registry = build_dfi_workbook_foundation(
        tmp_path / "native.xlsx",
        metadata=metadata,
        inputs=inputs,
        execution_records=records,
    )
    raw = path.read_bytes()
    kwargs = dict(
        metadata=metadata, inputs=inputs, execution_records=records, registry=registry
    )
    result = verify_dfi_workbook(path, trusted_sha256=sha256(raw).hexdigest(), **kwargs)
    assert (
        result["inputs"] == 5
        and result["ledger_rows"] == 4
        and result["formula_cells"] == 10
    )
    assert sum(result["expected_status_counts"].values()) == 4
    assert result["registry_checked"] and not result["formula_recalculation_verified"]
    for sheet, cell, value in (
        ("Inputs", "D2", "wrong"),
        ("Inputs", "G2", "Inputs!$D$99"),
        ("Inputs", "E2", "wrong"),
        ("Module_Ledger", "D2", "not_executed"),
        ("Module_Ledger", "G2", "wrong"),
        ("Module_Ledger", "J2", "=1"),
        ("Control_Provenance", "A1", "released"),
        ("Inputs", "H2", "unexpected"),
    ):
        path.write_bytes(raw)
        w = load_workbook(path)
        w[sheet][cell] = value
        w.save(path)
        w.close()
        with pytest.raises(ValueError, match="DFI workbook consumer"):
            verify_dfi_workbook(
                path, trusted_sha256=sha256(path.read_bytes()).hexdigest(), **kwargs
            )
    path.write_bytes(raw)
    w = load_workbook(path)
    w["Inputs"]["D2"].number_format = "0.000"
    w.save(path)
    w.close()
    with pytest.raises(ValueError, match="format mismatch"):
        verify_dfi_workbook(
            path, trusted_sha256=sha256(path.read_bytes()).hexdigest(), **kwargs
        )
    with pytest.raises(ValueError, match="digest mismatch"):
        verify_dfi_workbook(path, trusted_sha256=sha256(raw).hexdigest(), **kwargs)
