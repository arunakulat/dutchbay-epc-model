"""Opt-in native adapter: closed native receipt + resolved config -> DFI workbook.

The DFI workbook foundation (``analytics.dfi_workbook``) and its read-only
consumer (``scripts/dfi_workbook_consumer.py``) had no producer that fed them
from an actual run. This adapter:

1. verifies a retained closed native receipt and projects its directly
   evidenced emitter roots into the module execution ledger
   (``scripts/ann_b_native_ledger.reconcile_verified_native_emitters``);
2. requires the resolved config to hash to the receipt's ``config_sha256``,
   so the inputs sheet describes the same run the ledger does;
3. projects the config's scalar inputs named in the scenario form catalog
   (``config/scenario_form/catalog.yaml``) into ``WorkbookInputItem`` rows;
4. builds the three-sheet foundation, then re-verifies the written bytes with
   the landed consumer before returning.

No DFI terms, drawdown, eligibility or effective-run assumptions are inferred.
The non-reliance caveat stays in ``Control_Provenance!A1`` and every result is
``finance_eligible=False``.
"""

from __future__ import annotations

import math
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from analytics.dfi_workbook import (
    DfiWorkbookMetadata,
    WorkbookInputItem,
    build_dfi_workbook_foundation,
)
from analytics.run_manifest import config_sha256
from analytics.scenario_form import FormCatalog, load_form_catalog

if not TYPE_CHECKING and __package__:
    from scripts.ann_b_native_ledger import reconcile_verified_native_emitters
    from scripts.dfi_workbook_consumer import verify_dfi_workbook
    from scripts.verify_native_artifact_receipt import ArtifactExpectation
else:
    from ann_b_native_ledger import reconcile_verified_native_emitters
    from dfi_workbook_consumer import verify_dfi_workbook
    from verify_native_artifact_receipt import ArtifactExpectation

SCHEMA = "dutchbay.dfi_native_adapter.v1"
_MISSING = object()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"DFI native adapter: {message}")


def _lookup(config: Mapping[str, Any], path: str) -> Any:
    node: Any = config
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _excel_safe(value: Any) -> tuple[Any, str] | None:
    """Return (value, format) for a scalar the workbook can hold without rounding."""
    if type(value) in (bool, int, str):
        return value, "General"
    if type(value) is float and math.isfinite(value):
        if float(format(value, ".15g")) == value:
            return value, "General"
        # Keep exact IEEE-754 decimal text with explicit '@' text cell formatting
        # so Excel/Calc never rounds >15-significant-digit scalars (positive or negative).
        return repr(value), "@"
    return None


def project_scenario_inputs(
    config: Mapping[str, Any],
    *,
    resolved_config_sha256: str,
    catalog: FormCatalog | None = None,
) -> tuple[WorkbookInputItem, ...]:
    """Scalar catalog inputs present in ``config``, in catalog order.

    Absent paths, nulls, empty strings, lists and mappings are left out rather
    than invented. Each row's provenance names its YAML path and the resolved
    config digest.
    """
    cat = catalog if catalog is not None else load_form_catalog()
    labels = {s["id"]: s["label"] for s in cat.sections}
    items = []
    for field in cat.fields:
        raw = _lookup(config, field.path)
        if raw is _MISSING or raw is None or raw == "":
            continue
        safe = _excel_safe(raw)
        if safe is None:
            continue
        value, number_format = safe
        items.append(
            WorkbookInputItem(
                key=field.path,
                section=labels[field.section],
                label=field.label,
                value=value,
                unit=field.unit,
                number_format=number_format,
                provenance=(
                    f"scenario:{field.path}; resolved-config:sha256:"
                    f"{resolved_config_sha256}"
                ),
            )
        )
    return tuple(items)


def emit_native_dfi_workbook(
    output_path: Path,
    *,
    config: Mapping[str, Any],
    native_root: Path,
    native_receipt: bytes,
    trusted_receipt_sha256: str,
    expected: ArtifactExpectation,
    project_name: str,
    scenario_name: str,
    scenario_note: str | None = None,
    catalog: FormCatalog | None = None,
) -> dict[str, Any]:
    """Build and self-verify a DFI workbook from one verified native run."""
    _require(
        output_path.suffix.lower() == ".xlsx" and not output_path.exists(),
        "fresh .xlsx output path required",
    )
    identity = expected.run_identity
    resolved = config_sha256(config)
    _require(
        resolved == identity.config_sha256,
        "resolved config does not hash to the receipt's config_sha256",
    )
    reconciliation = reconcile_verified_native_emitters(
        native_root,
        native_receipt,
        trusted_sha256=trusted_receipt_sha256,
        expected=expected,
    )
    inputs: Sequence[WorkbookInputItem] = project_scenario_inputs(
        config, resolved_config_sha256=resolved, catalog=catalog
    )
    _require(bool(inputs), "no catalog inputs found in the resolved config")
    metadata = DfiWorkbookMetadata(
        project_name=project_name,
        scenario_name=scenario_name,
        run_mode=identity.validation_mode,
        config_sha256=resolved,
        engine_version=identity.engine_version,
        generated_at=identity.generated_at,
        scenario_note=scenario_note,
    )
    records = reconciliation.ledger
    path, registry = build_dfi_workbook_foundation(
        output_path, metadata=metadata, inputs=inputs, execution_records=records
    )
    digest = sha256(path.read_bytes()).hexdigest()
    verification = verify_dfi_workbook(
        path,
        trusted_sha256=digest,
        metadata=metadata,
        inputs=inputs,
        execution_records=records,
        registry=registry,
    )
    return {
        "schema": SCHEMA,
        "workbook_path": str(path),
        "workbook_sha256": digest,
        "native_receipt_sha256": trusted_receipt_sha256,
        "config_sha256": resolved,
        "git_sha": identity.git_sha,
        "input_count": len(inputs),
        "ledger_profile": reconciliation.profile,
        "assessed_modules": reconciliation.assessed_count,
        "unassessed_modules": reconciliation.unassessed_count,
        "verification": verification,
        "dfi_terms": "NOT_INFERRED",
        "finance_eligible": False,
    }
