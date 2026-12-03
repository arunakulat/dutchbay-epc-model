"""Default-disconnected Budget 2027 evidence-bound advisory calculations.

No registration in canonical finance, grid or tax engines. No legal eligibility,
grid capacity, supplier CAPEX or bankable revenue is determined here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal


class EvidenceRefusal(ValueError):
    """Unverified evidence or unsupported requested inference."""


@dataclass(frozen=True)
class LevyEvidence:
    category: str
    hs_code: str
    cif_lkr: Decimal
    original_pal_rate: Decimal
    effective_pal_rate: Decimal
    import_date: date
    project_technology: str
    classification_ruling_ref: str
    implementing_instrument_ref: str
    eligibility_determination_ref: str


def _nonnegative(value: Decimal, field: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise EvidenceRefusal(f"{field} must be a finite nonnegative Decimal")


def pal_advisory_saving(evidence: LevyEvidence) -> Decimal:
    """Conditional PAL-only delta; external legal/source authentication required."""
    if evidence.import_date < date(2027, 1, 1):
        raise EvidenceRefusal("Budget PAL proposal cannot apply before 2027-01-01")
    if evidence.category not in {
        "battery_module",
        "integrated_bess",
        "pcs",
        "transformer",
        "switchgear",
        "controls",
    }:
        raise EvidenceRefusal("unsupported equipment category")
    if evidence.project_technology not in {"solar", "wind_bess", "standalone_bess"}:
        raise EvidenceRefusal("project technology not identified")
    for key in (
        "hs_code",
        "classification_ruling_ref",
        "implementing_instrument_ref",
        "eligibility_determination_ref",
    ):
        if (
            not isinstance(getattr(evidence, key), str)
            or not getattr(evidence, key).strip()
        ):
            raise EvidenceRefusal(f"missing independently authenticated {key}")
    _nonnegative(evidence.cif_lkr, "cif_lkr")
    for key in ("original_pal_rate", "effective_pal_rate"):
        rate = getattr(evidence, key)
        _nonnegative(rate, key)
        if rate > Decimal("1"):
            raise EvidenceRefusal(f"{key} exceeds 100%")
    if evidence.effective_pal_rate > evidence.original_pal_rate:
        raise EvidenceRefusal("claimed effective PAL rate exceeds original")
    return evidence.cif_lkr * (evidence.original_pal_rate - evidence.effective_pal_rate)


@dataclass(frozen=True)
class StorageCapacityQuote:
    rate_lkr_per_mw_month: Decimal
    power_mw: Decimal
    energy_mwh: Decimal
    contract_years: int
    vat_excluded: bool
    non_escalating: bool
    evidence_ref: str


@dataclass(frozen=True)
class StorageScreen:
    duration_hours: Decimal
    annual_capacity_charge_lkr: Decimal
    undiscounted_tenor_charge_lkr: Decimal


def storage_capacity_screen(quote: StorageCapacityQuote) -> StorageScreen:
    """Arithmetic capacity-service screen, not EPC CAPEX or guaranteed revenue."""
    for field in ("rate_lkr_per_mw_month", "power_mw", "energy_mwh"):
        _nonnegative(getattr(quote, field), field)
    if quote.power_mw == 0 or quote.energy_mwh == 0:
        raise EvidenceRefusal("positive MW and MWh independently required")
    if type(quote.contract_years) is not int or quote.contract_years <= 0:
        raise EvidenceRefusal("positive integer contract years required")
    if not quote.vat_excluded or not quote.non_escalating:
        raise EvidenceRefusal("screen requires VAT-exclusive, non-escalating terms")
    if not isinstance(quote.evidence_ref, str) or not quote.evidence_ref.strip():
        raise EvidenceRefusal("traceable tender or quote evidence required")
    annual = quote.rate_lkr_per_mw_month * quote.power_mw * Decimal("12")
    return StorageScreen(
        duration_hours=quote.energy_mwh / quote.power_mw,
        annual_capacity_charge_lkr=annual,
        undiscounted_tenor_charge_lkr=annual * quote.contract_years,
    )


def validate_mpip_totals(
    total_cost_million_lkr: Decimal, yearly_million_lkr: tuple[Decimal, ...]
) -> None:
    """Reject inconsistent annual projections as a complete project cost schedule."""
    _nonnegative(total_cost_million_lkr, "total")
    if not yearly_million_lkr:
        raise EvidenceRefusal("missing annual projections")
    for value in yearly_million_lkr:
        _nonnegative(value, "annual allocation")
    if sum(yearly_million_lkr, Decimal("0")) > total_cost_million_lkr:
        raise EvidenceRefusal("annual projections exceed stated project total")
    if sum(yearly_million_lkr, Decimal("0")) < total_cost_million_lkr:
        raise EvidenceRefusal(
            "annual projections do not reconcile to stated project total"
        )


@dataclass(frozen=True)
class UpstreamScheduleScreen:
    """Planning-year comparison only; never a grid readiness determination."""

    assumed_project_cod_year: int
    planned_upstream_completion_year: int
    upstream_minus_cod_years: int
    upstream_later_than_cod: bool


def upstream_schedule_screen(
    assumed_project_cod_year: int, planned_upstream_completion_year: int
) -> UpstreamScheduleScreen:
    """Expose a conditional timing conflict without changing COD or admitting grid capacity."""
    for year in (assumed_project_cod_year, planned_upstream_completion_year):
        if type(year) is not int or not 1900 <= year <= 9999:
            raise EvidenceRefusal("calendar years must be integers in 1900–9999")
    gap = planned_upstream_completion_year - assumed_project_cod_year
    return UpstreamScheduleScreen(
        assumed_project_cod_year=assumed_project_cod_year,
        planned_upstream_completion_year=planned_upstream_completion_year,
        upstream_minus_cod_years=gap,
        upstream_later_than_cod=gap > 0,
    )
