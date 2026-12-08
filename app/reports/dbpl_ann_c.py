"""Default-off, source-safe synthetic A01 annex for the canonical DBPL print edge.

This is a line-register evidence view, not a producer execution receipt,
effective budget, full ANN-C/A06 completion or release determination.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Mapping

from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    SyntheticApproval,
    validate_ann_c_register,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE

ANNEX_HEADING = "ANN-C — synthetic cost-register evidence (A01 only)"


@dataclass(frozen=True)
class AnnCDbplInput:
    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]
    expected_manifest_sha256: str


def render_ann_c_annex_html(request: AnnCDbplInput) -> tuple[str, str]:
    """Revalidate the exact fixture at output time; expose no raw evidence.

    Explicitly omit evidence locators, raw bytes, approval identifiers and
    owner identities. Do not total unlike ledgers/currencies or infer missing
    amounts. The returned source note belongs to the annex, not the base run.
    """
    if type(request) is not AnnCDbplInput:
        raise ValueError("exact typed ANN-C DBPL input required")
    admitted = validate_ann_c_register(
        request.register,
        source_bytes=request.source_bytes,
        approvals=request.approvals,
    )
    if (
        type(request.expected_manifest_sha256) is not str
        or request.expected_manifest_sha256 != admitted.manifest_sha256
        or admitted.finance_eligible is not False
    ):
        raise ValueError("ANN-C DBPL manifest or non-reliance mismatch")

    # Identifiers and values are escaped as text. Do not expose unadmitted
    # source locators, the source payload, or any opaque evidence metadata.
    def cell(value: str) -> str:
        return "<td>" + escape(value) + "</td>"

    rows: list[str] = []
    for line in sorted(
        request.register.lines,
        key=lambda row: (
            row.ledger.value,
            row.currency or "",
            row.event_year,
            row.line_id,
        ),
    ):
        if line.status is CostStatus.HELD:
            currency, amount = "—", "UNPRICED"
            status = "HELD — no amount admitted"
        else:
            if line.amount_native is None or line.currency is None:
                raise ValueError("ANN-C synthetic amount absent")
            currency, amount = line.currency, format(line.amount_native, "f")
            status = "SYNTHETIC ONLY"
        # Use a neutral row number instead of identifiers/locators that may
        # contain confidential names. The exact manifest retains traceability.
        rows.append(
            "<tr>"
            + "".join(
                cell(value)
                for value in (
                    str(len(rows) + 1),
                    str(line.package),
                    line.ledger.value,
                    str(line.event_year),
                    currency,
                    amount,
                    status,
                )
            )
            + "</tr>"
        )
    source = "A01 synthetic register manifest SHA-256 " + admitted.manifest_sha256
    html = (
        "<h2>" + escape(ANNEX_HEADING) + "</h2>"
        "<p><strong>SYNTHETIC ONLY — not actual project costs.</strong> "
        "Register admission is not producer execution, full A06 coverage, "
        "TEST-02 readiness, or financing approval. No effective input or "
        "release decision follows from this annex.</p>"
        "<p>" + escape(F5_NON_RELIANCE_NOTICE) + "</p>"
        "<p>" + escape(source) + "</p>"
        "<p>Declared synthetic lines: "
        + str(admitted.synthetic_count)
        + "; held lines: "
        + str(admitted.held_count)
        + ". Held amounts are unpriced, never zero. Native amounts are "
        "shown by ledger and currency; no cross-ledger/currency total or "
        "escalation, allocation, tax or financing calculation is implied.</p>"
        '<div class="dbpl-keep"><table><caption>Declared A01 line evidence — native values</caption>'
        '<thead><tr><th scope="col">Row</th><th scope="col">Package</th><th scope="col">Ledger</th><th scope="col">Year</th>'
        '<th scope="col">Currency</th><th scope="col">Native amount</th><th scope="col">Disposition</th></tr></thead>'
        "<tbody>" + "".join(rows) + "</tbody></table></div>"
    )
    return html, source
