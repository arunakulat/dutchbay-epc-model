"""ANN-B projection must consume verified existing receipts, never inferred calls."""

from pathlib import Path
from typing import Any

import pytest

from analytics.emit_selection import EMIT_FLAGS
from app.reports.module_ledger import load_module_role_registry
from scripts.ann_b_native_ledger import (
    EMITTER_MODULES,
    reconcile_verified_native_emitters,
)
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    capture_closed_native,
)
from tests.app import test_native_artifact_receipt_2170 as receipt_tests

example = receipt_tests.example


def test_direct_root_only(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]],
) -> None:
    root, expectation, _ = example
    receipt = capture_closed_native(root, expectation)
    registry = load_module_role_registry()
    ledger = reconcile_verified_native_emitters(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expectation,
        registry=registry,
    )
    assert set(EMITTER_MODULES) == set(EMIT_FLAGS)
    for module in EMITTER_MODULES.values():
        assert registry.get(module).module_path == module
    assert ledger.assessed_count == 1
    assert ledger.unassessed_count == len(registry.modules) - 1
    record = ledger.ledger.records[0]
    assert record.module_path == "app.reports.lender_report_emit"
    assert record.key_outputs == ("lender_report.html", "lender_report.pdf")
    assert f"closed-native:sha256:{receipt.digest()}" in record.provenance_refs
    for artifact in receipt.native.artifacts:
        if artifact.path in record.key_outputs:
            assert f"{artifact.path}:sha256:{artifact.sha256}" in record.provenance_refs
    assert "analytics.executive_workbook" in ledger.unassessed_modules
    assert "run_full_pipeline_v14" in ledger.unassessed_modules
    assert sum(ledger.coverage_counts.values()) == len(registry.modules)


@pytest.mark.parametrize(
    "mutation", ["digest", "file", "extra", "identity", "invocation"]
)
def test_invalid_evidence_refused(
    example: tuple[Path, ArtifactExpectation, dict[str, Any]], mutation: str
) -> None:
    root, expectation, _ = example
    receipt = capture_closed_native(root, expectation)
    digest = receipt.digest()
    if mutation == "digest":
        digest = "0" * 64
    elif mutation == "file":
        (root / "lender_report.pdf").write_bytes(b"changed")
    elif mutation == "extra":
        (root / "extra.txt").write_text("unowned")
    elif mutation == "identity":
        expectation = expectation.model_copy(
            update={
                "run_identity": expectation.run_identity.model_copy(
                    update={"config_sha256": "e" * 64}
                )
            }
        )
    else:
        expectation = expectation.model_copy(
            update={"invocation_config_sha256": "f" * 64}
        )
    with pytest.raises(ArtifactReceiptError):
        reconcile_verified_native_emitters(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=digest,
            expected=expectation,
        )
