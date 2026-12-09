"""A04a: bind synthetic ANN-C invoice lines to the canonical import ledger."""

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Incoterm,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from finance.lk_statutory_ledger import (
    ImportInvoice,
    ImportResult,
    ProjectTaxScope,
    import_ledger,
)


@dataclass(frozen=True)
class ImportBinding:
    """Explicit line IDs in CIF, duty, cess, PAL, excise, surcharge, VAT, SSCL order."""

    invoice: ImportInvoice
    cif: str
    duty: str
    cess: str
    pal: str
    excise: str
    surcharge: str
    vat: str
    sscl: str

    @property
    def line_ids(self) -> tuple[str, ...]:
        return (
            self.cif,
            self.duty,
            self.cess,
            self.pal,
            self.excise,
            self.surcharge,
            self.vat,
            self.sscl,
        )


@dataclass(frozen=True)
class ImportPreviewRow:
    binding: ImportBinding
    result: ImportResult
    line_hashes: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ImportPreview:
    manifest_sha256: str
    scope: ProjectTaxScope
    asset_id: str
    rows: tuple[ImportPreviewRow, ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)


def preview_imports(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    scope: ProjectTaxScope,
    asset_id: str,
    expected_invoice_ids: tuple[str, ...],
    bindings: tuple[ImportBinding, ...],
) -> ImportPreview:
    """Reconcile declared payable lines, not infer eligibility or authorize funding."""
    admission = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        type(scope) is not ProjectTaxScope
        or type(asset_id) is not str
        or not asset_id.strip()
    ):
        raise ValueError("explicit tax scope and physical asset required")
    if (
        type(expected_invoice_ids) is not tuple
        or not expected_invoice_ids
        or any(
            type(x) is not str or not x or x.strip() != x for x in expected_invoice_ids
        )
        or len(set(expected_invoice_ids)) != len(expected_invoice_ids)
    ):
        raise ValueError("independent unique expected invoice IDs required")
    if type(bindings) is not tuple or any(
        type(b) is not ImportBinding or type(b.invoice) is not ImportInvoice
        for b in bindings
    ):
        raise ValueError("exact import bindings required")
    invoices = tuple(b.invoice for b in bindings)
    if len(invoices) != len(expected_invoice_ids) or {
        i.event_id for i in invoices
    } != set(expected_invoice_ids):
        raise ValueError("invoice scope mismatch")
    selected = {
        line.line_id: line
        for line in register.lines
        if line.physical_asset_id == asset_id
        and line.event_id in expected_invoice_ids
        and (
            line.ledger in (Ledger.PHYSICAL_CAPEX, Ledger.STATUTORY)
            or line.package == 11
        )
    }
    ids = tuple(x for b in bindings for x in b.line_ids)
    if (
        any(type(x) is not str or not x for x in ids)
        or len(set(ids)) != len(ids)
        or set(ids) != set(selected)
    ):
        raise ValueError("exact unique invoice line coverage required")
    results = import_ledger(scope, invoices)
    rows = []
    for binding, result in zip(bindings, results, strict=True):
        i = binding.invoice
        amounts = (
            i.cif_lkr,
            i.duty_lkr,
            i.cess_lkr,
            i.pal_lkr,
            i.excise_lkr,
            i.surcharge_lkr,
            result.vat_lkr,
            result.sscl_lkr,
        )
        hashes = []
        for n, (line_id, amount) in enumerate(
            zip(binding.line_ids, amounts, strict=True)
        ):
            line = selected[line_id]
            if (
                line.status is not CostStatus.SYNTHETIC
                or line.event_id != i.event_id
                or line.event_date != i.day
                or line.currency != "LKR"
                or line.amount_native is None
                or Fraction(line.amount_native) != amount
            ):
                raise ValueError("invoice line amount/date/status/currency mismatch")
            if n == 0:
                if (
                    line.ledger is not Ledger.PHYSICAL_CAPEX
                    or line.package == 11
                    or line.incoterm is not Incoterm.CIF
                ):
                    raise ValueError("CIF requires physical CAPEX and CIF scope")
            elif (
                line.ledger is not Ledger.STATUTORY
                or line.package != 11
                or line.incoterm is not Incoterm.NOT_APPLICABLE
            ):
                raise ValueError("levy requires separate package 11 statutory line")
            evidence = i.vat_evidence if n == 6 else i.customs_evidence
            if line.evidence.source_sha256 != evidence:
                raise ValueError("invoice evidence digest mismatch")
            hashes.append((line_id, line_sha256(line)))
        rows.append(ImportPreviewRow(binding, result, tuple(hashes)))
    return ImportPreview(
        admission.manifest_sha256,
        scope,
        asset_id,
        tuple(rows),
        tuple(line.line_id for line in register.lines if line.line_id not in selected),
    )
