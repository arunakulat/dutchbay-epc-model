"""Reconcile two landed ANN-C producer calls against one admitted register.

Import is an LKR invoice view; risk is a separate USD physical cost scope.
Neither is an effective project input or an FX conversion.
"""

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from math import isfinite
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_import_preview import (
    ImportBinding,
    ImportPreview,
    ProjectTaxScope,
    preview_imports,
)
from analytics.contracts.ann_c_risk_preview import (
    RiskPreview,
    RiskSpec,
    preview_risk,
)
from analytics.core.strict_validation import validate_dataclass_scalars


@dataclass(frozen=True)
class ImportRiskPlan:
    register_sha256: str
    import_asset: str
    scope: ProjectTaxScope
    invoice_ids: tuple[str, ...]
    import_ids: tuple[str, ...]
    risk_asset: str
    risk_year: int
    vintage: date
    price_basis_id: str
    risk_base_ids: tuple[str, ...]
    risk_spec: RiskSpec
    held_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class ImportRiskReconciliation:
    plan: ImportRiskPlan
    imports: ImportPreview
    risk: RiskPreview
    native_costs: tuple[tuple[Ledger, str, Fraction], ...]
    finance_eligible: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _unique(ids: tuple[str, ...]) -> bool:
    return (
        type(ids) is tuple
        and all(type(x) is str and bool(x) and x.strip() == x for x in ids)
        and len(set(ids)) == len(ids)
    )


def reconcile_import_risk(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    plan: ImportRiskPlan,
    bindings: tuple[ImportBinding, ...],
) -> ImportRiskReconciliation:
    admitted = validate_ann_c_register(
        register, source_bytes=source_bytes, approvals=approvals
    )
    if (
        type(plan) is not ImportRiskPlan
        or plan.register_sha256 != admitted.manifest_sha256
        or type(plan.risk_spec) is not RiskSpec
        or not _unique(plan.import_ids)
        or not plan.import_ids
        or not _unique(plan.risk_base_ids)
        or not plan.risk_base_ids
        or not _unique(plan.held_ids)
        or not _unique(plan.invoice_ids)
        or not plan.invoice_ids
    ):
        raise ValueError("explicit closed producer plan required")
    lines = {x.line_id: x for x in register.lines}
    risk_ids = plan.risk_base_ids
    if plan.risk_spec.fixed_line_id is not None:
        risk_ids += (plan.risk_spec.fixed_line_id,)
    if not _unique(risk_ids):
        raise ValueError("risk scope repeats a line")
    population = plan.import_ids + risk_ids + plan.held_ids
    if (
        not _unique(population)
        or set(population) != set(lines)
        or set(plan.held_ids)
        != {x.line_id for x in register.lines if x.status is CostStatus.HELD}
    ):
        raise ValueError("complete disjoint native population required")
    imp = preview_imports(
        register,
        source_bytes=source_bytes,
        approvals=approvals,
        scope=plan.scope,
        asset_id=plan.import_asset,
        expected_invoice_ids=plan.invoice_ids,
        bindings=bindings,
    )
    risk = preview_risk(
        register,
        source_bytes=source_bytes,
        approvals=approvals,
        asset_id=plan.risk_asset,
        event_year=plan.risk_year,
        price_vintage=plan.vintage,
        price_basis_id=plan.price_basis_id,
        expected_base_ids=plan.risk_base_ids,
        spec=plan.risk_spec,
    )
    if (
        type(imp) is not ImportPreview
        or type(risk) is not RiskPreview
        or imp.manifest_sha256 != admitted.manifest_sha256
        or risk.manifest_sha256 != admitted.manifest_sha256
        or imp.finance_eligible is not False
        or risk.finance_eligible is not False
        or imp.scope != plan.scope
        or imp.asset_id != plan.import_asset
        or risk.asset_id != plan.risk_asset
        or risk.event_year != plan.risk_year
        or risk.price_vintage != plan.vintage
        or risk.price_basis_id != plan.price_basis_id
        or risk.cost_basis_year != plan.vintage.year
        or tuple(r.binding for r in imp.rows) != bindings
    ):
        raise ValueError("producer scope or identity mismatch")

    def check_hashes(
        hashes: tuple[tuple[str, str], ...],
        expected: tuple[str, ...],
        excluded: tuple[str, ...],
    ) -> None:
        keys = tuple(k for k, _ in hashes)
        if (
            not _unique(keys)
            or set(keys) != set(expected)
            or not _unique(excluded)
            or set(excluded) != set(lines) - set(expected)
            or any(d != line_sha256(lines[k]) for k, d in hashes)
        ):
            raise ValueError("producer population or line hash mismatch")

    check_hashes(
        tuple(h for r in imp.rows for h in r.line_hashes),
        plan.import_ids,
        imp.excluded_line_ids,
    )
    check_hashes(risk.line_hashes, risk_ids, risk.excluded_line_ids)
    for row in imp.rows:
        i, r = row.binding.invoice, row.result
        if tuple(k for k, _ in row.line_hashes) != row.binding.line_ids:
            raise ValueError("invoice output identity mismatch")
        values = tuple(
            Fraction(amount)
            for k in row.binding.line_ids
            if (amount := lines[k].amount_native) is not None
        )
        if (
            len(values) != 8
            or r.event_id != i.event_id
            or r.hs_code != i.hs_code
            or values
            != (
                i.cif_lkr,
                i.duty_lkr,
                i.cess_lkr,
                i.pal_lkr,
                i.excise_lkr,
                i.surcharge_lkr,
                r.vat_lkr,
                r.sscl_lkr,
            )
            or r.gross_cash_lkr != sum(values, Fraction())
            or not 0 <= r.recoverable_vat_lkr <= r.vat_lkr
            or r.net_acquisition_cost_lkr != r.gross_cash_lkr - r.recoverable_vat_lkr
        ):
            raise ValueError("invoice output cash mismatch")
    base = Fraction()
    for k in plan.risk_base_ids:
        amount = lines[k].amount_native
        if amount is None:
            raise ValueError(f"risk base line {k!r} has no native amount")
        base += Fraction(amount)
    fixed_id = plan.risk_spec.fixed_line_id
    fixed = None
    if fixed_id is not None:
        amount = lines[fixed_id].amount_native
        if amount is None:
            raise ValueError("missing fixed provision")
        fixed = Fraction(amount)
    if (
        risk.base_usd != base
        or risk.fixed_provision_usd != fixed
        or not isfinite(risk.canonical_contingency.contingency_usd)
        or risk.canonical_contingency.contingency_usd < 0
        or (fixed is not None and risk.canonical_contingency.contingency_usd != 0)
    ):
        raise ValueError("risk output base or provision mismatch")
    totals: dict[tuple[Ledger, str], Fraction] = {}
    for k in plan.import_ids + risk_ids:
        line = lines[k]
        if line.amount_native is None or line.currency is None:
            raise ValueError("unpriced native line")
        key = (line.ledger, line.currency)
        totals[key] = totals.get(key, Fraction()) + Fraction(line.amount_native)
    return ImportRiskReconciliation(
        plan,
        imp,
        risk,
        tuple(
            (ledger, currency, amount)
            for (ledger, currency), amount in sorted(
                totals.items(), key=lambda x: (x[0][0].value, x[0][1])
            )
        ),
    )
