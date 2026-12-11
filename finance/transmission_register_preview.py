"""Bind landed A01 transmission admission to standalone synthetic finance.

No new debt, annuity, tax or FX calculator. The bounded annual USD preview
requires a positive admitted receipt population in every declared operating
year. OPEX and cash taxes remain explicitly declared synthetic assumptions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    SYNTHETIC_ONLY,
    AnnCCostRegister,
    SyntheticApproval,
    line_sha256,
)
from analytics.contracts.ann_c_coverage import (
    ConsumptionClaim,
    CoveragePlan,
    CoverageReconciliation,
    reconcile_ann_c_coverage,
)
from analytics.contracts.ann_c_transmission_preview import (
    AssetProject,
    ReceiptDeclaration,
    TransmissionEvent,
    TransmissionPreview,
    preview_transmission,
)
from finance.transmission_finance_preview import (
    TransmissionFinancePreview,
    TransmissionTerms,
    TransmissionYear,
    preview_transmission_finance,
)

TRANSMISSION_CONSUMER = "ann-c-transmission-finance"


@dataclass(frozen=True)
class TransmissionRegisterScope:
    """Independently declared complete subject and receipt population."""

    register_sha256: str
    sending_interface: str
    receiving_interface: str
    asset_partition: tuple[AssetProject, ...]
    investment_ids: tuple[str, ...]
    receipt_ids: tuple[str, ...]
    declarations: tuple[ReceiptDeclaration, ...]


@dataclass(frozen=True)
class TransmissionRegisterPreview:
    admission: TransmissionPreview
    finance: TransmissionFinancePreview
    investment_line_hashes: tuple[tuple[str, str], ...]
    receipt_lines_by_year: tuple[tuple[int, tuple[tuple[str, str], ...]], ...]
    coverage: CoverageReconciliation | None = None
    finance_eligible: bool = field(default=False, init=False)
    evidence_basis: str = field(
        default="synthetic_A01_investment_receipts_bound_opex_tax_declared",
        init=False,
    )


def _cents(event: TransmissionEvent) -> int:
    """Refuse unsupported currency, subcent value or inconsistent producer."""
    line = event.line
    if (
        line.currency != "USD"
        or line.amount_native is None
        or event.amount_native != Fraction(line.amount_native)
        or event.line_sha256 != line_sha256(line)
    ):
        raise ValueError("transmission native currency, amount or identity mismatch")
    cents = event.amount_native * 100
    if cents.denominator != 1 or not 0 < cents <= 10**12:
        raise ValueError("bounded positive USD cents required")
    return cents.numerator


def bind_transmission_finance(
    register: AnnCCostRegister,
    *,
    source_bytes: Mapping[str, bytes],
    approvals: Mapping[str, SyntheticApproval],
    scope: TransmissionRegisterScope,
    terms: TransmissionTerms,
    years: tuple[TransmissionYear, ...],
    mode: str,
    coverage: CoveragePlan | None = None,
) -> TransmissionRegisterPreview:
    """Execute both landed producers on the same closed synthetic subject.

    Match investment and each annual cash receipt before invoking finance.
    Do not substitute zero for an absent receipt or pool excluded projects.
    No dated debt servicing, actual contract authentication, tax assessment,
    legal title determination or complete ANN-C qualification is implied.
    An opt-in A06 plan closes the standalone transmission population before
    finance; unrelated priced lines require a cross-producer reconciliation.
    """
    if (
        type(mode) is not str
        or mode != SYNTHETIC_ONLY
        or type(scope) is not TransmissionRegisterScope
        or type(terms) is not TransmissionTerms
        or type(terms.build_year) is not int
        or type(terms.investment_cents) is not int
        or type(years) is not tuple
        or not 1 <= len(years) <= 60
    ):
        raise ValueError("explicit bounded synthetic transmission binding required")

    expected: dict[int, int] = {}
    for i, row in enumerate(years, 1):
        if (
            type(row) is not TransmissionYear
            or type(row.year) is not int
            or row.year != terms.build_year + i
            or type(row.receipt_cents) is not int
            or not 0 < row.receipt_cents <= 10**12
        ):
            raise ValueError(
                "explicit positive consecutive annual receipt scope required"
            )
        expected[row.year] = row.receipt_cents
    admitted = preview_transmission(
        register,
        source_bytes=source_bytes,
        approvals=approvals,
        project_id=terms.project_id,
        sending_interface=scope.sending_interface,
        receiving_interface=scope.receiving_interface,
        asset_partition=scope.asset_partition,
        expected_investment_ids=scope.investment_ids,
        expected_receipt_ids=scope.receipt_ids,
        receipt_declarations=scope.declarations,
        mode=mode,
    )
    if (
        admitted.register_manifest_sha256 != scope.register_sha256
        or admitted.project_id != terms.project_id
        or admitted.finance_eligible is not False
    ):
        raise ValueError("admitted transmission manifest or project mismatch")
    investment = 0
    investment_hashes: list[tuple[str, str]] = []
    for event in admitted.investments:
        if event.line.event_year != terms.build_year or event.receipt is not None:
            raise ValueError("investment must belong to the declared construction year")
        investment += _cents(event)
        investment_hashes.append((event.line.line_id, event.line_sha256))
    if investment != terms.investment_cents:
        raise ValueError("admitted investment differs from finance terms")
    receipts: dict[int, int] = {}
    hashes: dict[int, list[tuple[str, str]]] = {}
    for event in admitted.receipts:
        year = event.line.event_year
        if year not in expected or event.receipt is None:
            raise ValueError("receipt outside declared operating-year scope")
        receipts[year] = receipts.get(year, 0) + _cents(event)
        hashes.setdefault(year, []).append((event.line.line_id, event.line_sha256))
    if receipts != expected:
        raise ValueError("admitted annual receipt population or amount mismatch")
    reconciled = None
    if coverage is not None:
        # Claims originate from the actual admitted investment/receipt events.
        # Do not claim excluded priced assets or count the finance result again.
        lines = {line.line_id: line for line in register.lines}
        claims: list[ConsumptionClaim] = []
        seen: set[str] = set()
        for event in (*admitted.investments, *admitted.receipts):
            line = lines.get(event.line.line_id)
            if (
                line is None
                or line.line_id in seen
                or event.line != line
                or event.line_sha256 != line_sha256(line)
                or line.currency != "USD"
                or line.amount_native is None
                or event.amount_native != Fraction(line.amount_native)
            ):
                raise ValueError("transmission A06 event identity mismatch")
            seen.add(line.line_id)
            claims.append(
                ConsumptionClaim(
                    admitted.register_manifest_sha256,
                    line.line_id,
                    event.line_sha256,
                    TRANSMISSION_CONSUMER,
                    line.currency,
                    line.amount_native,
                )
            )
        if (
            len(admitted.excluded_line_ids) != len(set(admitted.excluded_line_ids))
            or set(admitted.excluded_line_ids) != set(lines) - seen
        ):
            raise ValueError("transmission A06 excluded population mismatch")
        reconciled = reconcile_ann_c_coverage(
            register,
            source_bytes=source_bytes,
            approvals=approvals,
            plan=coverage,
            claims=tuple(claims),
        )
    result = preview_transmission_finance(terms, years, mode=mode)
    if (
        result.terms != terms
        or result.input_years != years
        or result.finance_eligible is not False
        or tuple(row.year for row in result.operating) != tuple(expected)
        or any(row.receipt_usd != expected[row.year] / 100 for row in result.operating)
    ):
        raise ValueError("canonical finance result differs from bound subject")
    return TransmissionRegisterPreview(
        admitted,
        result,
        tuple(sorted(investment_hashes)),
        tuple((year, tuple(sorted(hashes[year]))) for year in sorted(hashes)),
        reconciled,
    )
