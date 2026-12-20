"""Synthetic instrument coverage and correlated transaction-level USD/LKR risk (#2060).

Security-only instruments are performing-contract scenarios, not default,
claim, legal enforceability or bank-commitment models. No commercial reliance.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from typing import Any

from analytics.run_identity import HOLD_UNION
from finance.trade_finance import EvidenceKind, Instrument, Screen, Terms, evaluate
from finance.trade_finance_structures import back_to_back, from_security, funded_credit


@dataclass(frozen=True)
class RiskSpec:
    """Explicit joint stress distribution, not market calibration."""

    fee_halfwidth: float
    rate_halfwidth: float
    fx_halfwidth: float
    margin_halfwidth: float
    tenor_halfwidth_days: int
    common_loading: float

    def __post_init__(self) -> None:
        for x in (
            self.fee_halfwidth,
            self.rate_halfwidth,
            self.fx_halfwidth,
            self.margin_halfwidth,
        ):
            if isinstance(x, bool) or not math.isfinite(x) or not 0 <= x < 1:
                raise ValueError("risk halfwidth must be in [0,1)")
        if type(self.tenor_halfwidth_days) is not int or self.tenor_halfwidth_days < 0:
            raise ValueError("invalid tenor halfwidth")
        if (
            isinstance(self.common_loading, bool)
            or not math.isfinite(self.common_loading)
            or not 0 <= self.common_loading <= 1
        ):
            raise ValueError("invalid common factor loading")


@dataclass(frozen=True)
class Trial:
    """One deterministic joint-shock trial across trade-finance risk factors."""

    index: int
    fee_factor: float
    rate_factor: float
    fx_factor: float
    margin_factor: float
    tenor_days_delta: int
    fees_usd: float
    interest_usd: float
    cost_usd: float
    total_lkr: float
    incremental_lkr_vs_shipment: float
    peak_cash_lkr: float
    peak_margin_usd: float
    gross_contingent_faces_usd: float
    funded_principal_usd: float


def instrument_cases(
    base: Terms, *, vendor_rate_pct: float, vendor_days: int
) -> tuple[Terms, ...]:
    """All declared instrument families; explicit synthetic illustrative parameters.

    All security products use the same stated quote fee schedule for a controlled
    comparison, NOT provider-specific price indications. Vendor financing is
    unsecured, with no security, and is paid once at maturity; all bank-LC fees
    (``issuance_fee_pct``, ``intermediary_fee_pct``, ``fixed_fee_usd``, and
    ``confirmation_fee_annual_pct``) are zeroed alongside ``security_pct`` and
    ``margin_pct`` so only vendor interest (``supplier_interest_annual_pct``)
    applies. Back-to-back requires the separate two-leg engine.
    """
    if (
        base.instrument is not Instrument.CONFIRMED_LC
        or base.evidence_kind is not EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC
        or base.eligibility_verified
    ):
        raise ValueError("synthetic confirmed LC reference required")
    if (
        isinstance(vendor_rate_pct, bool)
        or not math.isfinite(vendor_rate_pct)
        or vendor_rate_pct < 0
    ):
        raise ValueError("finite non-negative vendor rate required")
    if type(vendor_days) is not int or vendor_days <= 0:
        raise ValueError("positive vendor credit tenor required")
    return tuple(
        replace(base, instrument=i)
        for i in Instrument
        if i not in (Instrument.BACK_TO_BACK_LC, Instrument.SUPPLIER_CREDIT)
    ) + (
        replace(
            base,
            instrument=Instrument.SUPPLIER_CREDIT,
            security_pct=0.0,
            margin_pct=0.0,
            issuance_fee_pct=0.0,
            intermediary_fee_pct=0.0,
            fixed_fee_usd=0.0,
            confirmation_fee_annual_pct=0.0,
            supplier_interest_annual_pct=vendor_rate_pct,
            settlement_day=base.shipment_day + vendor_days,
            expiry_day=base.shipment_day + vendor_days,
            release_day=base.shipment_day + vendor_days,
        ),
    )


def _draws(
    spec: RiskSpec, trials: int, seed: int
) -> tuple[tuple[float, float, float, float, int], ...]:
    if type(trials) is not int or trials <= 0 or type(seed) is not int:
        raise ValueError("positive count and integer seed required")
    # Explicit seeded synthetic PRNG for reproducible screening, never cryptography.
    rng = random.Random(seed)  # noqa: S311  # nosec B311
    out = []
    for _ in range(trials):
        common = rng.uniform(-1, 1)
        z = [
            spec.common_loading * common
            + (1 - spec.common_loading) * rng.uniform(-1, 1)
            for _ in range(5)
        ]
        out.append(
            (
                1 + spec.fee_halfwidth * z[0],
                1 + spec.rate_halfwidth * z[1],
                1 + spec.fx_halfwidth * z[2],
                1 + spec.margin_halfwidth * z[3],
                round(spec.tenor_halfwidth_days * z[4]),
            )
        )
    return tuple(out)


def joint_population(
    terms: Terms, spec: RiskSpec, *, trials: int, seed: int
) -> tuple[Trial, ...]:
    """Joint correlated stress of fees, interest, FX, margin and tenor.

    The issue FX is fixed; settlement/release FX shocks share a multiplier.
    The shipment-date cash benchmark is the unstressed shipment FX supplied
    in the reference quote. USD cost excludes opportunity cost.
    Refuse any support that could violate input contract; never clip a trial.
    """
    if (
        terms.evidence_kind is not EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC
        or terms.eligibility_verified
    ):
        raise ValueError("synthetic terms only")
    if terms.instrument is Instrument.BACK_TO_BACK_LC:
        raise ValueError("use explicit two-leg joint structure population")
    if terms.margin_pct * (1 + spec.margin_halfwidth) > 100:
        raise ValueError("margin support exceeds 100 percent")
    if terms.instrument is Instrument.SUPPLIER_CREDIT:
        if terms.settlement_day - terms.shipment_day <= spec.tenor_halfwidth_days:
            raise ValueError("supplier tenor support reaches shipment")
    elif terms.expiry_day - terms.settlement_day < spec.tenor_halfwidth_days:
        raise ValueError("expiry support precedes settlement")
    result = []
    for idx, (fee, rate, fx, margin, days) in enumerate(_draws(spec, trials, seed)):
        vendor = terms.instrument is Instrument.SUPPLIER_CREDIT
        stressed = replace(
            terms,
            issuance_fee_pct=terms.issuance_fee_pct * fee,
            confirmation_fee_annual_pct=terms.confirmation_fee_annual_pct * fee,
            intermediary_fee_pct=terms.intermediary_fee_pct * fee,
            fixed_fee_usd=terms.fixed_fee_usd * fee,
            supplier_interest_annual_pct=terms.supplier_interest_annual_pct * rate,
            fx_settle_lkr_per_usd=terms.fx_settle_lkr_per_usd * fx,
            fx_release_lkr_per_usd=terms.fx_release_lkr_per_usd * fx,
            margin_pct=terms.margin_pct * margin,
            settlement_day=(
                terms.settlement_day + days if vendor else terms.settlement_day
            ),
            expiry_day=terms.expiry_day + days,
            release_day=terms.release_day + days,
        )
        screen = evaluate(stressed)
        by_day = {
            d: math.fsum(e.cash_lkr for e in screen.events if e.day == d)
            for d in {e.day for e in screen.events}
        }
        bal = 0.0
        low = 0.0
        for day in sorted(by_day):
            bal += by_day[day]
            low = min(low, bal)
        result.append(
            Trial(
                idx,
                fee,
                rate,
                fx,
                margin,
                days,
                screen.fees_usd,
                screen.supplier_interest_usd,
                screen.incremental_cost_usd,
                -bal,
                -bal - terms.principal_usd * terms.fx_settle_lkr_per_usd,
                -low,
                screen.peak_restricted_cash_usd,
                screen.face_security_usd,
                terms.principal_usd if vendor else 0.0,
            )
        )
    return tuple(result)


def joint_structure_population(
    base: Terms,
    spec: RiskSpec,
    *,
    trials: int,
    seed: int,
    structure_name: str,
    params: dict[str, Any],
) -> tuple[Trial, ...]:
    """Stress actual two-leg and funded ledgers, preserving supplier/funding principal."""
    if (
        base.instrument is not Instrument.CONFIRMED_LC
        or base.evidence_kind is not EvidenceKind.OWNER_AUTHORIZED_SYNTHETIC
        or base.eligibility_verified
    ):
        raise ValueError("synthetic confirmed LC required")
    if (
        base.margin_pct * (1 + spec.margin_halfwidth) > 100
        or base.expiry_day - base.settlement_day < spec.tenor_halfwidth_days
    ):
        raise ValueError("joint support violates reference contract")
    if structure_name not in ("back_to_back_lc", "funded_credit"):
        raise ValueError("unknown multi-leg structure")
    if (
        structure_name == "funded_credit"
        and params["maturity_day"] - base.shipment_day <= spec.tenor_halfwidth_days
    ):
        raise ValueError("funding tenor support reaches shipment")
    if (
        structure_name == "back_to_back_lc"
        and params["intermediary_margin_usd"] * (1 + spec.margin_halfwidth)
        > base.principal_usd
    ):
        raise ValueError("intermediary margin support exceeds principal")
    result = []
    for idx, (fee, rate, fx, margin, days) in enumerate(_draws(spec, trials, seed)):
        terms = replace(
            base,
            issuance_fee_pct=base.issuance_fee_pct * fee,
            confirmation_fee_annual_pct=base.confirmation_fee_annual_pct * fee,
            intermediary_fee_pct=base.intermediary_fee_pct * fee,
            fixed_fee_usd=base.fixed_fee_usd * fee,
            margin_pct=base.margin_pct * margin,
            expiry_day=base.expiry_day + days,
            release_day=base.release_day + days,
        )
        screen: Screen = replace(evaluate(terms), scenario_eligible=True)
        seed_structure = from_security(screen)
        if structure_name == "back_to_back_lc":
            s = back_to_back(
                seed_structure,
                upstream_fee_usd=params["upstream_fee_usd"] * fee,
                downstream_fee_usd=params["downstream_fee_usd"] * fee,
                intermediary_margin_usd=params["intermediary_margin_usd"] * margin,
                release_day=params["release_day"] + days,
            )
        else:
            s = funded_credit(
                seed_structure,
                draw_usd=params["draw_usd"],
                annual_interest_pct=params["annual_interest_pct"] * rate,
                maturity_day=params["maturity_day"] + days,
                funding_fee_usd=params["funding_fee_usd"] * fee,
            )
        events = s.buyer_events()
        by_day: dict[int, float] = {}
        for day, kind, value in events:
            conversion = (
                base.fx_release_lkr_per_usd * fx
                if "margin_release" in kind
                else (
                    base.fx_issue_lkr_per_usd
                    if day == 0
                    else base.fx_settle_lkr_per_usd * fx
                )
            )
            by_day[day] = by_day.get(day, 0.0) + value * conversion
        bal = 0.0
        low = 0.0
        for day in sorted(by_day):
            bal += by_day[day]
            low = min(low, bal)
        interest = -math.fsum(v for _, k, v in events if k == "credit_interest")
        fees = -math.fsum(v for _, k, v in events if "fee" in k)
        peak_margin = -math.fsum(v for _, k, v in events if "margin_post" in k)
        principal = math.fsum(v for _, k, v in events if k == "credit_draw")
        result.append(
            Trial(
                idx,
                fee,
                rate,
                fx,
                margin,
                days,
                fees,
                interest,
                fees + interest,
                -bal,
                -bal - base.principal_usd * base.fx_settle_lkr_per_usd,
                -low,
                peak_margin,
                math.fsum(s.contingent_faces_usd),
                principal,
            )
        )
    return tuple(result)


def summarize(population: tuple[Trial, ...]) -> dict[str, Any]:
    """Summarize P10/P50/P90 quantiles across a complete indexed trial population."""
    if not population or tuple(x.index for x in population) != tuple(
        range(len(population))
    ):
        raise ValueError("incomplete population")
    out: dict[str, Any] = {
        "requested": len(population),
        "effective": len(population),
        "undefined": 0,
    }
    for key in (
        "cost_usd",
        "total_lkr",
        "incremental_lkr_vs_shipment",
        "peak_cash_lkr",
        "peak_margin_usd",
    ):
        values = sorted(float(getattr(x, key)) for x in population)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("non-finite risk output")
        for p in (10, 50, 90):
            pos = (len(values) - 1) * p / 100
            lo = int(pos)
            out[f"{key}_p{p}"] = values[lo] + (
                values[min(lo + 1, len(values) - 1)] - values[lo]
            ) * (pos - lo)
    return out


def commercial_evidence_status() -> dict[str, Any]:
    """No document-backed transaction admission in this synthetic module."""
    return {
        "authenticated_bank_evidence": False,
        "execution_eligible": False,
        "hold_union": list(HOLD_UNION),
        "evidence_guard_schema": "trade-finance.evidence-guard.v1",
        "required": [
            "identified issuing and confirming banks",
            "transaction-specific written eligibility",
            "authorized quotation with pricing, expiry, collateral and governing terms",
            "independent documentary authentication and legal/compliance verification",
        ],
        "classification": "OWNER_AUTHORIZED_SYNTHETIC; NO COMMERCIAL RELIANCE",
    }
