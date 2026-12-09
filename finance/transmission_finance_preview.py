"""Opt-in synthetic transmission finance, independent of generation capacity.

Uses the canonical debt planner, committed-schedule adapter and IRR/NPV
primitives. This is an annual screening fixture, not effective configuration,
a contract interpretation, or legal SPV financing. A01 producer receipts,
statutory cash tax calculation and dated actual settlement remain unbound.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from finance.debt_v14 import freeze_model_schedule, plan_debt
from finance.equity_v14 import equity_irr_ranks_reliably
from finance.irr import irr, npv


@dataclass(frozen=True)
class TransmissionYear:
    """Explicit annual synthetic cash amounts in USD cents."""

    year: int
    receipt_cents: int
    opex_cents: int
    unlevered_cash_tax_cents: int
    levered_cash_tax_cents: int


@dataclass(frozen=True)
class TransmissionTerms:
    """One full construction year, USD debt, explicit fixed annual assumptions."""

    project_id: str
    build_year: int
    investment_cents: int
    debt_bps: int
    interest_bps: int
    tenor_years: int
    dscr_target_bps: int
    project_discount_bps: int
    equity_discount_bps: int
    fixture_lkr_per_usd: int


@dataclass(frozen=True)
class TransmissionOperatingResult:
    year: int
    receipt_usd: float
    opex_usd: float
    unlevered_cash_tax_usd: float
    levered_cash_tax_usd: float
    project_cash_usd: float
    cfads_usd: float
    scheduled_interest_usd: float
    scheduled_debt_service_usd: float
    bridge_service_folded_usd: float
    covenant_dscr: float | None
    equity_cash_usd: float


@dataclass(frozen=True)
class TransmissionFinancePreview:
    terms: TransmissionTerms
    input_years: tuple[TransmissionYear, ...]
    debt_draw_usd: float
    capitalized_idc_usd: float
    opening_operating_debt_usd: float
    equity_investment_usd: float
    operating: tuple[TransmissionOperatingResult, ...]
    project_cashflows_usd: tuple[float, ...]
    equity_cashflows_usd: tuple[float, ...]
    project_npv_usd: float
    equity_npv_usd: float
    project_irr: float | None
    equity_irr: float | None
    min_covenant_dscr: float
    finance_eligible: bool = field(default=False, init=False)
    timing_basis: str = field(
        default="annual_t0_build_start_t2_first_operations_bridge_folded", init=False
    )
    evidence_basis: str = field(
        default="synthetic_declared_cash_not_producer_bound", init=False
    )


def _integer(value: object, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _same(
    actual: object, expected: float, label: str, *, rounded: bool = False
) -> None:
    if (
        not isinstance(actual, (int, float))
        or isinstance(actual, bool)
        or type(actual) not in (int, float)
        or not math.isfinite(actual)
        or not math.isclose(
            actual, expected, rel_tol=1e-12, abs_tol=0.0050001 if rounded else 1e-7
        )
    ):
        raise ValueError(f"inconsistent canonical {label}")


def preview_transmission_finance(
    terms: TransmissionTerms,
    years: tuple[TransmissionYear, ...],
    *,
    mode: str,
) -> TransmissionFinancePreview:
    """Evaluate a bounded annual synthetic fixture, without fake MW or tariff.

    Explicit project and levered cash taxes are *inputs*, not a tax assessment.
    Debt service uses the engine's historical-fold bridge convention; the first
    annual equity cashflow bears both mapped and bridge service. Project return
    excludes financing IDC; equity bears debt through the cash service stream.
    No working capital, residual value, reserve, fees, refinancing or FX conversion.
    The independently supplied FX context is required by the existing planner;
    there is no LKR or DFI debt in this bounded fixture.
    """
    if (
        type(mode) is not str
        or mode != "synthetic_only"
        or type(terms) is not TransmissionTerms
        or type(terms.project_id) is not str
        or not terms.project_id.strip()
        or terms.project_id.strip() != terms.project_id
        or type(years) is not tuple
        or not 1 <= len(years) <= 60
        or not _integer(terms.build_year, 1900, 9999 - len(years))
        or not _integer(terms.investment_cents, 1, 10**12)
        or not _integer(terms.debt_bps, 1, 9999)
        or not _integer(terms.interest_bps, 1, 9999)
        or not _integer(terms.tenor_years, 2, len(years) + 1)
        or not _integer(terms.dscr_target_bps, 1, 100000)
        or not _integer(terms.project_discount_bps, 0, 9999)
        or not _integer(terms.equity_discount_bps, 0, 9999)
        or not _integer(terms.fixture_lkr_per_usd, 1, 100000)
    ):
        raise ValueError("explicit bounded synthetic transmission terms required")
    for i, row in enumerate(years, 1):
        if (
            type(row) is not TransmissionYear
            or not _integer(row.year, terms.build_year + i, terms.build_year + i)
            or any(
                not _integer(v, 0, 10**12)
                for v in (
                    row.receipt_cents,
                    row.opex_cents,
                    row.unlevered_cash_tax_cents,
                    row.levered_cash_tax_cents,
                )
            )
        ):
            raise ValueError(
                "complete consecutive annual receipt/OPEX/tax inputs required"
            )

    capex = terms.investment_cents / 100
    # Do not round the equity call to conceal a difference from gross funding.
    if (terms.investment_cents * terms.debt_bps) % 10000:
        raise ValueError("exact-cent construction debt/equity allocation required")
    cfads = [
        (r.receipt_cents - r.opex_cents - r.levered_cash_tax_cents) / 100 for r in years
    ]
    project_cash = [
        (r.receipt_cents - r.opex_cents - r.unlevered_cash_tax_cents) / 100
        for r in years
    ]
    annual_rows: list[dict[str, Any]] = [
        {"year": i, "cfads_usd": amount, "fx_rate": float(terms.fixture_lkr_per_usd)}
        for i, amount in enumerate(cfads, 1)
    ]
    config: dict[str, Any] = {
        "capex": {"usd_total": capex},
        "constraints": {"max_balloon_pct": 0.0},
        "Financing_Terms": {
            "construction_periods": 1,
            "construction_schedule": [100.0],
            "debt_drawdown_pct": [1.0],
            "debt_ratio": terms.debt_bps / 10000,
            "tenor_years": terms.tenor_years,
            "interest_only_years": 0,
            "amortization_style": "annuity",
            "target_dscr": terms.dscr_target_bps / 10000,
            "mix": {"usd_commercial_min": 1.0, "lkr_max": 0.0, "dfi_max": 0.0},
            "rates": {"usd_nominal": terms.interest_bps / 10000},
            "dsra_months": 0,
            "balloon_treatment": "amortize",
            "bridge_period_treatment": "historical_fold",
        },
    }
    debt = plan_debt(annual_rows=annual_rows, config=config, forbid_toy_fallback=True)
    if debt["construction_periods"] != 1 or debt["tenor_years"] != terms.tenor_years:
        raise ValueError("canonical construction/tenor mismatch")
    bridge = debt["bridge_debt_period"]
    if type(bridge) is not int or bridge != 1:
        raise ValueError("unsupported canonical bridge calendar")
    mapping = debt["annual_row_debt_period_map"]
    if len(mapping) != len(years):
        raise ValueError("incomplete canonical operating map")
    for i, (annual, mapped) in enumerate(zip(annual_rows, mapping, strict=True)):
        p = mapped["debt_period"]
        if type(p) is not int or p != i + 2 or mapped["annual_row_index"] != i:
            raise ValueError("invalid canonical operating map")
        _same(mapped["cfads_usd"], cfads[i], "mapped CFADS")
        annual.update(
            interest_usd=debt["interest_total"][p]
            + (debt["interest_total"][bridge] if i == 0 else 0),
            debt_service_total=debt["debt_service_total"][p]
            + (debt["debt_service_total"][bridge] if i == 0 else 0),
            balloon_resolution=debt["balloon_resolution"][p],
            balloon_interest_accrued_usd=debt["balloon_interest"][p],
            balloon_interest_paid_usd=debt["balloon_interest_paid"][p],
        )
    schedule = freeze_model_schedule(
        debt, annual_rows, bridge_treatment="historical_fold"
    )
    if schedule.balloon_treatment != "amortize" or debt.get("refinance") is not None:
        raise ValueError("unsupported debt resolution")
    for p in schedule.periods:
        if any(
            (
                p.fee_paid_usd,
                p.fee_deferred_usd or 0,
                p.balloon_payment_usd,
                p.balloon_interest_accrued_usd,
                p.balloon_interest_paid_usd,
            )
        ):
            raise ValueError("unsupported fee or balloon cash obligation")
        for tranche in p.tranches:
            if tranche.tranche_label != "USD" and any(
                (tranche.principal_usd, tranche.interest_usd, tranche.service_usd)
            ):
                raise ValueError("USD-only debt required")
    draw = terms.investment_cents * terms.debt_bps / 1000000
    _same(debt["debt_total"], draw, "construction draw")
    idc = float(debt["total_idc"])
    if not math.isfinite(idc) or idc < 0:
        raise ValueError("invalid canonical IDC")
    senior = draw + idc
    _same(debt["principal_by_tranche"]["usd"], senior, "capitalized principal")
    _same(debt["principal_by_tranche"]["lkr"], 0, "LKR principal")
    _same(debt["principal_by_tranche"]["dfi"], 0, "DFI principal")
    principal_paid = math.fsum(
        t.principal_usd for p in schedule.periods for t in p.tranches
    )
    _same(principal_paid, senior, "retired principal")
    _same(debt["balloon_residual"], 0, "residual debt")
    _same(debt["balloon_remaining"], 0, "structural balloon")
    funding = debt["funding"]
    balance = funding["sources_and_uses"]
    equity = capex - draw
    for actual, expected, label in (
        (funding["initial_dsra_usd"], 0, "reserve"),
        (funding["financing_fees_in_capex_usd"], 0, "financing fee"),
        (balance["uses"]["capex_usd"], capex, "CAPEX"),
        (balance["uses"]["import_levies_usd"], 0, "import levies"),
        (balance["uses"]["idc_usd"], idc, "IDC uses"),
        (balance["uses"]["initial_dsra_usd"], 0, "DSRA uses"),
        (balance["sources"]["senior_debt_usd"], senior, "senior source"),
        (balance["sources"]["equity_usd"], equity, "equity source"),
        (balance["uses_total_usd"], capex + idc, "total uses"),
        (balance["sources_total_usd"], capex + idc, "total sources"),
    ):
        _same(actual, expected, label, rounded=True)
    if balance["balanced"] is not True:
        raise ValueError("unbalanced canonical funding")
    out: list[TransmissionOperatingResult] = []
    coverage: list[float] = []
    for i, (row, obligation) in enumerate(
        zip(years, schedule.operating_rows, strict=True)
    ):
        service = obligation.scheduled_service_usd
        _same(
            service, obligation.covenant_service_usd, "bridge-folded covenant service"
        )
        ratio = cfads[i] / service if service > 0 else None
        published = debt["dscr_by_year"].get(i + 1)
        if ratio is None:
            if published is not None:
                raise ValueError("unexpected DSCR without service")
        else:
            _same(published, ratio, "annual covenant DSCR")
            coverage.append(ratio)
        out.append(
            TransmissionOperatingResult(
                row.year,
                row.receipt_cents / 100,
                row.opex_cents / 100,
                row.unlevered_cash_tax_cents / 100,
                row.levered_cash_tax_cents / 100,
                project_cash[i],
                cfads[i],
                obligation.scheduled_interest_usd,
                service,
                schedule.periods[bridge].scheduled_service_usd if i == 0 else 0,
                ratio,
                cfads[i] - service,
            )
        )
    if not coverage:
        raise ValueError("missing debt-service coverage")
    # Annual cash dates are t0 construction start, t1 build end, t2 first
    # operating-year end. This is the existing annual valuation convention.
    project_vector = (-capex, 0.0, *project_cash)
    equity_vector = (-equity, 0.0, *(r.equity_cash_usd for r in out))
    p_npv = npv(terms.project_discount_bps / 10000, project_vector)
    e_npv = npv(terms.equity_discount_bps / 10000, equity_vector)
    if not math.isfinite(p_npv) or not math.isfinite(e_npv):
        raise ValueError("nonfinite canonical valuation")
    return TransmissionFinancePreview(
        terms,
        years,
        draw,
        idc,
        senior,
        equity,
        tuple(out),
        project_vector,
        equity_vector,
        p_npv,
        e_npv,
        irr(project_vector) if equity_irr_ranks_reliably(project_vector) else None,
        irr(equity_vector) if equity_irr_ranks_reliably(equity_vector) else None,
        min(coverage),
    )
