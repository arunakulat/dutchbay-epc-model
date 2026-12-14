"""Opt-in shared storage conservation ledger; not a dispatch optimiser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal, Mapping, Sequence

if TYPE_CHECKING:
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput

from analytics.grid.capabilities.bess_soc import bess_soc_state, split_reserves


@dataclass(frozen=True)
class Asset:
    """Shared BESS physical asset specification."""

    identity: str
    nameplate_mwh: Fraction
    soh: Fraction
    min_soc: Fraction
    max_soc: Fraction
    charge_mw: Fraction
    discharge_mw: Fraction
    charge_efficiency: Fraction
    discharge_efficiency: Fraction


@dataclass(frozen=True)
class Interval:
    """Single-interval DC/AC energy flows for a shared BESS asset."""

    asset_identity: str
    start: datetime
    end: datetime
    opening_dc_mwh: Fraction
    charge_ac_mwh: Fraction
    discharge_ac_mwh: Fraction
    auxiliary_dc_mwh: Fraction
    firming_dc_mwh: Fraction
    frequency_dc_mwh: Fraction
    absorption_dc_mwh: Fraction


@dataclass(frozen=True)
class Balance:
    """Interval closing state-of-charge and conversion loss record."""

    start: datetime
    end: datetime
    closing_dc_mwh: Fraction
    loss_mwh: Fraction


def _label(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _rational(value: Fraction) -> bool:
    return isinstance(value, Fraction)


def _duration_hours(start: datetime, end: datetime) -> Fraction:
    if (
        not isinstance(start, datetime)
        or not isinstance(end, datetime)
        or start.utcoffset() != timedelta(0)
        or end.utcoffset() != timedelta(0)
        or end <= start
    ):
        raise ValueError("interval must have ordered UTC timestamps")
    delta = end - start
    return Fraction(
        delta.days * 86400000000 + delta.seconds * 1000000 + delta.microseconds,
        3600000000,
    )


def conserve(asset: Asset, intervals: Sequence[Interval]) -> tuple[Balance, ...]:
    """One fixed-SoH segment. Checks endpoint reserves and interval energy budgets."""
    quantities = (
        asset.nameplate_mwh,
        asset.soh,
        asset.min_soc,
        asset.max_soc,
        asset.charge_mw,
        asset.discharge_mw,
        asset.charge_efficiency,
        asset.discharge_efficiency,
    )
    if (
        not _label(asset.identity)
        or not intervals
        or not all(_rational(v) for v in quantities)
        or asset.nameplate_mwh <= 0
        or not 0 < asset.soh <= 1
        or not 0 <= asset.min_soc < asset.max_soc <= 1
        or asset.charge_mw <= 0
        or asset.discharge_mw <= 0
        or not 0 < asset.charge_efficiency <= 1
        or not 0 < asset.discharge_efficiency <= 1
    ):
        raise ValueError("invalid fixed-SoH asset or empty ledger")
    usable = asset.nameplate_mwh * asset.soh
    lower, upper = usable * asset.min_soc, usable * asset.max_soc
    grid = {
        "type": "bess",
        "energy_mwh": float(asset.nameplate_mwh),
        "soh_fraction": float(asset.soh),
        "min_soc": float(asset.min_soc),
        "max_soc": float(asset.max_soc),
    }
    out: list[Balance] = []
    for step in intervals:
        hours = _duration_hours(step.start, step.end)
        values = (
            step.opening_dc_mwh,
            step.charge_ac_mwh,
            step.discharge_ac_mwh,
            step.auxiliary_dc_mwh,
            step.firming_dc_mwh,
            step.frequency_dc_mwh,
            step.absorption_dc_mwh,
        )
        if step.asset_identity != asset.identity or any(
            not _rational(v) or v < 0 for v in values
        ):
            raise ValueError("wrong asset or invalid interval quantities")
        if out and (
            step.start != out[-1].end or step.opening_dc_mwh != out[-1].closing_dc_mwh
        ):
            raise ValueError("non-contiguous time or stored energy")
        charge, discharge = step.charge_ac_mwh, step.discharge_ac_mwh
        if charge and discharge:
            raise ValueError("simultaneous cycling unsupported")
        ec, ed = asset.charge_efficiency, asset.discharge_efficiency
        closing = (
            step.opening_dc_mwh + ec * charge - discharge / ed - step.auxiliary_dc_mwh
        )
        discharge_reserve = step.firming_dc_mwh + step.frequency_dc_mwh
        for stored in (step.opening_dc_mwh, closing):
            if not lower <= stored <= upper:
                raise ValueError("SOC outside declared window")
            state = bess_soc_state(grid, soc_fraction=float(stored / usable))
            split = split_reserves(
                state,
                firming_mwh=float(step.firming_dc_mwh),
                frequency_mwh=float(step.frequency_dc_mwh),
                curtailment_mwh=float(step.absorption_dc_mwh),
            )
            if (
                not split.feasible
                or discharge_reserve > stored - lower
                or step.absorption_dc_mwh > upper - stored
            ):
                raise ValueError("overlapping reserve claims")
        if (
            discharge + discharge_reserve * ed > asset.discharge_mw * hours
            or charge + step.absorption_dc_mwh / ec > asset.charge_mw * hours
        ):
            raise ValueError("directional converter interval energy budget exceeded")
        loss = charge * (1 - ec) + discharge * (1 / ed - 1) + step.auxiliary_dc_mwh
        if step.opening_dc_mwh + charge != closing + discharge + loss:
            raise AssertionError("energy conservation failure")
        out.append(Balance(step.start, step.end, closing, loss))
    return tuple(out)


Kind = Literal["capex", "opex", "revenue", "charging_cost"]


@dataclass(frozen=True)
class ExternalEvent:
    """External financial settlement event attributed to a shared BESS asset."""

    asset_identity: str
    source: str
    settlement_identity: str
    settlement_date: date
    currency: str
    kind: Kind
    minor_units: int
    a_bps: int
    b_bps: int


@dataclass(frozen=True)
class Allocation:
    """Exact pre-rounding split of an external event between entities A and B."""

    event: ExternalEvent
    a_minor_units: Fraction
    b_minor_units: Fraction


def allocate(
    asset_identity: str, events: Sequence[ExternalEvent]
) -> tuple[Allocation, ...]:
    """Allocate each external event exactly once, before settlement rounding."""
    if not _label(asset_identity):
        raise ValueError("asset identity required")
    seen: set[str] = set()
    out: list[Allocation] = []
    for e in events:
        key = e.settlement_identity
        if (
            e.asset_identity != asset_identity
            or not _label(e.source)
            or not _label(e.settlement_identity)
            or key in seen
            or type(e.settlement_date) is not date
            or e.currency not in ("LKR", "USD")
            or e.kind not in ("capex", "opex", "revenue", "charging_cost")
            or type(e.minor_units) is not int
            or e.minor_units < 0
            or type(e.a_bps) is not int
            or type(e.b_bps) is not int
            or min(e.a_bps, e.b_bps) < 0
            or e.a_bps + e.b_bps != 10000
        ):
            raise ValueError("invalid or duplicate external settlement event")
        seen.add(key)
        a = Fraction(e.minor_units * e.a_bps, 10000)
        b = Fraction(e.minor_units * e.b_bps, 10000)
        if a + b != e.minor_units:
            raise AssertionError("monetary conservation failure")
        out.append(Allocation(e, a, b))
    return tuple(out)


@dataclass(frozen=True)
class ReserveClaim:
    """Held DC energy at both endpoints of an hourly interval, not activation proof."""

    firming_dc_mwh: Fraction
    frequency_dc_mwh: Fraction
    absorption_dc_mwh: Fraction


@dataclass(frozen=True)
class SettlementTerms:
    """One declared external remuneration basis; prices in currency per kWh."""

    source: str
    currency: Literal["LKR", "USD"]
    model: Literal["energy_tariff", "capacity_charge"]
    export_rate: Fraction
    grid_charge_rate: Fraction
    renewable_charge_rate: Fraction
    revenue_a_bps: int
    charge_a_bps: int


def _money_minor(amount: Fraction) -> int:
    """Round an external invoice once, half to even; preserve exact allocation thereafter."""
    return round(amount * 100)


def reconcile_shared_dispatch(
    asset_identity: str,
    inputs: "ChronologicalDispatchInput",
    reserves: Sequence[ReserveClaim],
    terms: SettlementTerms,
    external_costs: Sequence[ExternalEvent],
    *,
    capacity_config: "Mapping[str, Any] | None" = None,
    operating_year: int | None = None,
) -> dict[str, "Any"]:
    """Simulate one actual hourly asset and settle its declared external flows once.

    Fixed SoH, no auxiliary load in the canonical hourly model. No inferred tariff,
    reserve remuneration, tax, allocation-created energy, or contractual authority.
    A capacity toll is admitted only on a complete calendar year with one matching
    canonical storage specification; dispatch energy is not also sold.
    Sub-hourly physical dispatch is not eligible for this hourly settlement schema.
    """
    from analytics.storage_dispatch_contracts import (
        ENERGY_TOLERANCE_MWH,
        ChronologicalDispatchInput,
    )

    if type(inputs) is not ChronologicalDispatchInput:
        raise ValueError("inputs must be a ChronologicalDispatchInput contract")
    if type(inputs.step_h) not in (int, float) or inputs.step_h != 1.0:
        raise ValueError("shared BESS settlement requires hourly dispatch (step_h=1.0)")

    import hashlib
    import json
    import math
    from dataclasses import asdict

    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from analytics.storage_dispatch import simulate_dispatch
    from finance.bess_revenue import (
        bess_revenue_lkr_for_year,
        mdsc_soh_for_year,
        resolve_bess_specs,
    )

    if (
        not _label(asset_identity)
        or not _label(terms.source)
        or terms.currency not in ("USD", "LKR")
        or terms.model not in ("energy_tariff", "capacity_charge")
    ):
        raise ValueError("explicit asset and external settlement basis required")
    if any(
        not _rational(v) or v < 0
        for v in (
            terms.export_rate,
            terms.grid_charge_rate,
            terms.renewable_charge_rate,
        )
    ):
        raise ValueError("explicit nonnegative rational prices required")
    if any(
        type(v) is not int or not 0 <= v <= 10000
        for v in (terms.revenue_a_bps, terms.charge_a_bps)
    ):
        raise ValueError("invalid settlement shares")
    if any(e.kind not in ("capex", "opex") for e in external_costs):
        raise ValueError(
            "external costs cannot duplicate derived revenue or charging settlement"
        )
    ledger = simulate_dispatch(inputs)
    if len(reserves) != len(ledger.steps):
        raise ValueError("reserve population must cover every hour")
    tol = ENERGY_TOLERANCE_MWH
    floor = inputs.sizing.energy_mwh * inputs.soh_fraction * inputs.minimum_soc_fraction
    ceiling = (
        inputs.sizing.energy_mwh * inputs.soh_fraction * inputs.maximum_soc_fraction
    )
    charge = Fraction(0)
    discharge = Fraction(0)
    grid = Fraction(0)
    renewable = Fraction(0)
    loss = Fraction(0)

    def rational(value: float) -> Fraction:
        return Fraction(str(value))

    rows = []
    for i, (step, claim) in enumerate(zip(ledger.steps, reserves, strict=True)):
        quantities = (
            claim.firming_dc_mwh,
            claim.frequency_dc_mwh,
            claim.absorption_dc_mwh,
        )
        if any(not _rational(v) or v < 0 for v in quantities):
            raise ValueError("invalid reserve claim")
        up = float(claim.firming_dc_mwh + claim.frequency_dc_mwh)
        down = float(claim.absorption_dc_mwh)
        c = step.wind_to_bess_mwh + step.solar_to_bess_mwh + step.grid_to_bess_mwh
        d = step.bess_to_poc_mwh
        if (inputs.bess_outage[i] or inputs.poc_outage[i]) and any(quantities):
            raise ValueError("reserve claimed during battery or POC outage")
        if any(
            up > e - floor + tol or down > ceiling - e + tol
            for e in (step.soc_start_mwh, step.soc_end_mwh)
        ):
            raise ValueError("overlapping reserve claims at interval endpoint")
        if (
            d + up * inputs.discharge_efficiency > inputs.sizing.power_mw + tol
            or c + down / inputs.charge_efficiency > inputs.sizing.power_mw + tol
        ):
            raise ValueError("reserve converter energy budget exceeded")
        # Conservative gross POC accounting: either direction of incremental reserve
        # must fit alongside the existing import and export. No activation is claimed.
        gross = step.wind_to_poc_mwh + step.solar_to_poc_mwh + d + step.grid_to_bess_mwh
        if (
            gross
            + max(up * inputs.discharge_efficiency, down / inputs.charge_efficiency)
            > (0.0 if inputs.poc_outage[i] else inputs.poc_limit_mw[i]) + tol
        ):
            raise ValueError("reserve gross POC budget exceeded")
        grid += rational(step.grid_to_bess_mwh)
        renewable += rational(step.wind_to_bess_mwh) + rational(step.solar_to_bess_mwh)
        charge += (
            rational(step.wind_to_bess_mwh)
            + rational(step.solar_to_bess_mwh)
            + rational(step.grid_to_bess_mwh)
        )
        discharge += rational(d)
        loss += rational(step.charge_loss_mwh) + rational(step.discharge_loss_mwh)
        rows.append(
            {
                **asdict(step),
                "timestamp_utc": step.timestamp_utc.isoformat(),
                "firming_dc_mwh": str(claim.firming_dc_mwh),
                "frequency_dc_mwh": str(claim.frequency_dc_mwh),
                "absorption_dc_mwh": str(claim.absorption_dc_mwh),
            }
        )
    opening = rational(ledger.steps[0].soc_start_mwh)
    closing = rational(ledger.steps[-1].soc_end_mwh)
    residual = opening + charge - closing - discharge - loss
    # Canonical dispatch is floating-point; bound the aggregate by the per-hour
    # identity tolerance, rather than silently quantizing a physical residual.
    if abs(float(residual)) > tol * len(rows):
        raise ValueError("aggregate storage conservation failed")
    start = ledger.steps[0].timestamp_utc
    end = ledger.steps[-1].timestamp_utc + timedelta(hours=1)
    settlement_date = ledger.steps[-1].timestamp_utc.date()
    if terms.model == "capacity_charge":
        if (
            terms.export_rate != 0
            or terms.currency != "LKR"
            or capacity_config is None
            or type(operating_year) is not int
            or operating_year < 1
        ):
            raise ValueError(
                "capacity charge requires LKR, zero export price and explicit operating year"
            )
        if start != datetime(start.year, 1, 1, tzinfo=start.tzinfo) or end != datetime(
            start.year + 1, 1, 1, tzinfo=start.tzinfo
        ):
            raise ValueError("capacity charge requires full UTC calendar year")
        specs = resolve_bess_specs(capacity_config)
        if not specs or len(specs) != 1 or specs[0]["model"] != "capacity_charge":
            raise ValueError("exactly one canonical capacity-charge asset required")
        spec = specs[0]
        if (
            spec["technology"] != asset_identity
            or not math.isclose(
                spec["power_mw"], inputs.sizing.power_mw, rel_tol=0, abs_tol=tol
            )
            or not math.isclose(
                spec["energy_mwh"], inputs.sizing.energy_mwh, rel_tol=0, abs_tol=tol
            )
        ):
            raise ValueError("capacity contract asset or ratings differ from dispatch")
        if not math.isclose(
            mdsc_soh_for_year(spec, operating_year - 1),
            inputs.soh_fraction,
            rel_tol=0,
            abs_tol=tol,
        ):
            raise ValueError("capacity contract SoH differs from dispatch")
        revenue = rational(bess_revenue_lkr_for_year(specs, operating_year - 1))
        basis = "canonical_declared_annual_capacity_charge_not_measured_availability"
    else:
        if capacity_config is not None or operating_year is not None:
            raise ValueError("energy tariff cannot also admit capacity settlement")
        revenue = discharge * 1000 * terms.export_rate
        basis = "actual_simulated_discharge_at_declared_export_tariff"
    generated = [
        ExternalEvent(
            asset_identity,
            terms.source,
            f"{asset_identity}:{start.isoformat()}:{end.isoformat()}:revenue",
            settlement_date,
            terms.currency,
            "revenue",
            _money_minor(revenue),
            terms.revenue_a_bps,
            10000 - terms.revenue_a_bps,
        ),
        ExternalEvent(
            asset_identity,
            terms.source,
            f"{asset_identity}:{start.isoformat()}:{end.isoformat()}:charging",
            settlement_date,
            terms.currency,
            "charging_cost",
            _money_minor(
                1000
                * (
                    grid * terms.grid_charge_rate
                    + renewable * terms.renewable_charge_rate
                )
            ),
            terms.charge_a_bps,
            10000 - terms.charge_a_bps,
        ),
    ]
    allocations = allocate(asset_identity, [*external_costs, *generated])
    event_rows = []
    totals: dict[str, dict[str, int]] = {}
    for a in allocations:
        e = a.event
        # Integer settlement: round A once; B receives the remainder. Exact
        # pre-round shares are retained for audit, no currency mixing.
        paid_a = round(a.a_minor_units)
        paid_b = e.minor_units - paid_a
        row = {
            **asdict(e),
            "settlement_date": e.settlement_date.isoformat(),
            "a_exact_minor": str(a.a_minor_units),
            "b_exact_minor": str(a.b_minor_units),
            "a_settled_minor": paid_a,
            "b_settled_minor": paid_b,
        }
        event_rows.append(row)
        key = e.currency
        t = totals.setdefault(
            key, {"external_net_minor": 0, "a_net_minor": 0, "b_net_minor": 0}
        )
        sign = 1 if e.kind == "revenue" else -1
        t["external_net_minor"] += sign * e.minor_units
        t["a_net_minor"] += sign * paid_a
        t["b_net_minor"] += sign * paid_b
    for t in totals.values():
        assert t["external_net_minor"] == t["a_net_minor"] + t["b_net_minor"]
    from analytics.run_identity import F5_NON_RELIANCE_NOTICE

    payload = {
        "schema": "shared-bess-dispatch-settlement-v1",
        "asset_identity": asset_identity,
        "input_sha256": inputs.sha256,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "hours": len(rows),
        "feasible": ledger.feasible,
        "revenue_basis": basis,
        "capacity_config_sha256": (
            None
            if capacity_config is None
            else resolved_config_sha256(dict(capacity_config))
        ),
        "operating_year": operating_year,
        "settlement_terms": {
            **asdict(terms),
            "export_rate": str(terms.export_rate),
            "grid_charge_rate": str(terms.grid_charge_rate),
            "renewable_charge_rate": str(terms.renewable_charge_rate),
        },
        "energy": {
            k: str(v)
            for k, v in {
                "opening_dc_mwh": opening,
                "closing_dc_mwh": closing,
                "charge_ac_mwh": charge,
                "discharge_ac_mwh": discharge,
                "grid_charge_mwh": grid,
                "renewable_charge_mwh": renewable,
                "loss_mwh": loss,
                "residual_mwh": residual,
            }.items()
        },
        "currency_totals": totals,
        "settlements": event_rows,
        "rows": rows,
        "authority": "declared_simulated_settlement_not_authenticated",
        "rounding": "external_half_even_minor_units_then_A_half_even_B_remainder",
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
    }
    return {
        **payload,
        "receipt_sha256": hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest(),
    }


def add_canonical_lcos_benchmark(
    receipt: dict[str, Any],
    config: Mapping[str, Any],
    *,
    wacc: float,
    project_years: int,
) -> dict[str, Any]:
    """Separate modelled lifetime LCOS, not the actual interval settlement denominator."""
    import hashlib
    import json

    from analytics.feasibility_report_contract.assessment_scope import (
        resolved_config_sha256,
    )
    from finance.bess_lcos import compute_lcos_suite

    if type(project_years) is not int or project_years <= 0:
        raise ValueError("explicit positive model lifetime required")
    results = compute_lcos_suite(config, wacc=wacc, project_years=project_years)
    if len(results) != 1 or results[0].technology != receipt["asset_identity"]:
        raise ValueError("LCOS benchmark must identify the single shared asset")
    if receipt.get("capacity_config_sha256") is not None and receipt[
        "capacity_config_sha256"
    ] != resolved_config_sha256(dict(config)):
        raise ValueError("LCOS and capacity-charge config identity mismatch")
    payload = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    payload["canonical_lcos_benchmark"] = {
        "basis": "modelled_lifetime_not_dispatch_settlement_or_allocated_LCOS",
        "config_sha256": resolved_config_sha256(dict(config)),
        "result": results[0].as_dict(),
    }
    return {
        **payload,
        "receipt_sha256": hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest(),
    }
