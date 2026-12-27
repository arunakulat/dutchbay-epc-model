"""A04a: bind synthetic ANN-C invoice lines to the canonical import ledger."""

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostRegister,
    CostStatus,
    Incoterm,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_coverage import (
    ConsumptionClaim,
    CoveragePlan,
    CoverageReconciliation,
    reconcile_ann_c_coverage,
)
from analytics.core.strict_validation import validate_dataclass_scalars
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

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ImportPreviewRow:
    binding: ImportBinding
    result: ImportResult
    line_hashes: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ImportPreview:
    manifest_sha256: str
    scope: ProjectTaxScope
    asset_id: str
    rows: tuple[ImportPreviewRow, ...]
    excluded_line_ids: tuple[str, ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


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


IMPORT_CONSUMER = "ann-c-statutory-invoice"


@dataclass(frozen=True)
class ImportCostRequest:
    """Closed invoice-only synthetic population and independent A06 plan."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]
    scope: ProjectTaxScope
    asset_id: str
    expected_invoice_ids: tuple[str, ...]
    bindings: tuple[ImportBinding, ...]
    coverage: CoveragePlan

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ImportCostReceipt:
    """Retain separate invoice cash and recovery; never authorize finance use."""

    preview: ImportPreview
    coverage: CoverageReconciliation
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def execute_import_cost(
    request: ImportCostRequest | None = None,
    *,
    mode: str = SYNTHETIC_ONLY,
) -> ImportCostReceipt | None:
    """Consume canonical invoice results once, including CIF, under A06.

    This bounded invoice-only producer may not claim a CIF line already
    assigned to a physical producer. Other priced destinations require a
    higher-level disjoint reconciliation, not a second invoice cost claim.
    No relief eligibility, accounting admission or financial execution.
    """
    if mode != SYNTHETIC_ONLY:
        raise ValueError("synthetic-only import execution required")
    if request is None:
        return None
    if type(request) is not ImportCostRequest:
        raise ValueError("exact import cost request required")
    preview = preview_imports(
        request.register,
        source_bytes=request.source_bytes,
        approvals=request.approvals,
        scope=request.scope,
        asset_id=request.asset_id,
        expected_invoice_ids=request.expected_invoice_ids,
        bindings=request.bindings,
    )
    admitted = validate_ann_c_register(
        request.register,
        source_bytes=request.source_bytes,
        approvals=request.approvals,
    )
    if (
        type(preview) is not ImportPreview
        or preview.finance_eligible is not False
        or preview.manifest_sha256 != admitted.manifest_sha256
        or preview.scope != request.scope
        or preview.asset_id != request.asset_id
        or tuple(row.binding for row in preview.rows) != request.bindings
    ):
        raise ValueError("import receipt scope mismatch")
    lines = {line.line_id: line for line in request.register.lines}
    claims: list[ConsumptionClaim] = []
    seen: set[str] = set()
    for row in preview.rows:
        if type(row) is not ImportPreviewRow or type(row.result) is not ImportResult:
            raise ValueError("exact import result row required")
        invoice, result = row.binding.invoice, row.result
        amounts = (
            invoice.cif_lkr,
            invoice.duty_lkr,
            invoice.cess_lkr,
            invoice.pal_lkr,
            invoice.excise_lkr,
            invoice.surcharge_lkr,
            result.vat_lkr,
            result.sscl_lkr,
        )
        if (
            result.event_id != invoice.event_id
            or result.hs_code != invoice.hs_code
            or any(type(value) is not Fraction or value < 0 for value in amounts)
            or type(result.tax_value_lkr) is not Fraction
            or result.tax_value_lkr < 0
            or result.vat_lkr != result.tax_value_lkr * invoice.vat_rate
            or result.sscl_lkr != result.tax_value_lkr * invoice.sscl_rate
            or type(result.recoverable_vat_lkr) is not Fraction
            or type(result.gross_cash_lkr) is not Fraction
            or type(result.net_acquisition_cost_lkr) is not Fraction
            or result.recoverable_vat_lkr
            != result.vat_lkr * invoice.recoverable_vat_fraction
            or not 0 <= result.recoverable_vat_lkr <= result.vat_lkr
            or result.gross_cash_lkr != sum(amounts, Fraction())
            or result.net_acquisition_cost_lkr
            != result.gross_cash_lkr - result.recoverable_vat_lkr
            or tuple(key for key, _ in row.line_hashes) != row.binding.line_ids
        ):
            raise ValueError("import receipt cash or line identity mismatch")
        for (key, digest), amount in zip(row.line_hashes, amounts, strict=True):
            line = lines.get(key)
            if (
                key in seen
                or line is None
                or digest != line_sha256(line)
                or line.currency != "LKR"
                or line.amount_native is None
                or Fraction(line.amount_native) != amount
            ):
                raise ValueError("import receipt native claim mismatch")
            seen.add(key)
            claims.append(
                ConsumptionClaim(
                    preview.manifest_sha256,
                    key,
                    digest,
                    IMPORT_CONSUMER,
                    line.currency,
                    line.amount_native,
                )
            )
    if (
        len(preview.excluded_line_ids) != len(set(preview.excluded_line_ids))
        or set(preview.excluded_line_ids) != set(lines) - seen
    ):
        raise ValueError("import receipt excluded population mismatch")
    coverage = reconcile_ann_c_coverage(
        request.register,
        source_bytes=request.source_bytes,
        approvals=request.approvals,
        plan=request.coverage,
        claims=tuple(claims),
    )
    return ImportCostReceipt(preview, coverage)
