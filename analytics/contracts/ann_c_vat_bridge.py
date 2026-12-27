"""Synthetic one-year LKR VAT bridge; no inference of refund eligibility.

Only the recoverable component of admitted invoice cash is financed. Senior
plant funding remains net-acquisition cost. The separate exact dated cash
ledger exposes principal draw, VAT recovery, debt repayment and interest.
"""

from dataclasses import asdict, dataclass
from datetime import date
from fractions import Fraction
from typing import Any

from analytics.contracts.ann_c_import_preview import ImportCostReceipt
from analytics.core.strict_validation import validate_dataclass_scalars


@dataclass(frozen=True)
class VatBridgeTerms:
    """Explicit one-year LKR VAT bridge financing terms for one invoice event."""

    invoice_event_id: str
    draw_date: date
    recovery_date: date
    annual_rate: Fraction
    source: str

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def execute_vat_bridge(
    imports: ImportCostReceipt, terms: tuple[VatBridgeTerms, ...]
) -> dict[str, Any]:
    """Compute separate dated one-year LKR VAT bridge draws, interest, and payoff."""
    from finance.project_accounting_schedules import FixedPayment, amortised_cost

    if (
        type(imports) is not ImportCostReceipt
        or imports.finance_eligible is not False
        or type(terms) is not tuple
        or any(type(t) is not VatBridgeTerms for t in terms)
    ):
        raise ValueError("exact synthetic VAT bridge terms required")
    rows = {
        r.binding.invoice.event_id: r
        for r in imports.preview.rows
        if r.result.recoverable_vat_lkr > 0
    }
    if (
        not rows
        or len(rows) != len(terms)
        or set(rows) != {t.invoice_event_id for t in terms}
    ):
        raise ValueError(
            "complete unique recoverable invoice bridge population required"
        )
    out: list[dict[str, Any]] = []
    for t in sorted(terms, key=lambda x: x.invoice_event_id):
        r = rows[t.invoice_event_id]
        principal = r.result.recoverable_vat_lkr
        if (
            type(t.draw_date) is not date
            or type(t.recovery_date) is not date
            or t.draw_date != r.binding.invoice.day
            or t.draw_date.year >= 9998
            or (t.draw_date.month, t.draw_date.day)
            != (t.recovery_date.month, t.recovery_date.day)
            or t.recovery_date.year != t.draw_date.year + 1
            or type(t.annual_rate) is not Fraction
            or not 0 <= t.annual_rate < 1
            or type(t.source) is not str
            or not t.source.strip()
        ):
            raise ValueError("explicit one-year same-calendar-day LKR bridge required")
        interest = principal * t.annual_rate
        repayment = principal + interest
        liability = amortised_cost(
            (FixedPayment(t.recovery_date.year, repayment),),
            t.annual_rate,
            principal,
            source=t.source,
        )
        if liability[0].closing or liability[0].effective_interest != interest:
            raise ValueError("VAT bridge amortisation mismatch")
        out.append(
            {
                "terms": asdict(t),
                "principal_lkr": principal,
                "interest_lkr": interest,
                "liability": [asdict(x) for x in liability],
                "cash_events": (
                    {
                        "day": t.draw_date,
                        "vat_payment_lkr": -principal,
                        "bridge_draw_lkr": principal,
                        "vat_recovery_lkr": Fraction(0),
                        "bridge_principal_lkr": Fraction(0),
                        "bridge_interest_lkr": Fraction(0),
                        "net_incremental_equity_cash_lkr": Fraction(0),
                        "closing_receivable_lkr": principal,
                        "closing_bridge_lkr": principal,
                    },
                    {
                        "day": t.recovery_date,
                        "vat_payment_lkr": Fraction(0),
                        "bridge_draw_lkr": Fraction(0),
                        "vat_recovery_lkr": principal,
                        "bridge_principal_lkr": -principal,
                        "bridge_interest_lkr": -interest,
                        "net_incremental_equity_cash_lkr": -interest,
                        "closing_receivable_lkr": Fraction(0),
                        "closing_bridge_lkr": Fraction(0),
                    },
                ),
            }
        )
    return {
        "schema": "dutchbay.ann_c.vat_bridge.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "currency": "LKR",
        "total_draw_lkr": sum((r["principal_lkr"] for r in out), Fraction()),
        "total_interest_lkr": sum((r["interest_lkr"] for r in out), Fraction()),
        "events": out,
        "scope": "separate one-year VAT facility; full declared recovery at maturity, no fee, FX or corporate tax effect; senior debt excludes recoverable VAT",
    }
