"""Seeded synthetic BESS observations evaluated through the canonical finance gateway."""

from __future__ import annotations

import calendar
import copy
import hashlib
import logging
import math
import random
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.loader.unique_keys import load_unique_yaml

_Number = Annotated[StrictFloat, Field(ge=0.0, allow_inf_nan=False)]
_Fraction = Annotated[StrictFloat, Field(ge=0.0, le=1.0, allow_inf_nan=False)]


class AssessmentSpec(BaseModel):
    """Required assumptions for a deliberately artificial closed daily energy block."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    evidence_kind: Literal["SYNTHETIC_NOT_CONTRACTUAL"]
    base_scenario: str | None = None
    policy_id: str
    start_year: Annotated[StrictInt, Field(ge=1, le=9900)]
    seed: StrictInt
    trials: Annotated[StrictInt, Field(ge=1, le=200)]
    charge_efficiency_fraction: _Fraction
    output_efficiency_fraction: _Fraction
    charge_hours: Annotated[StrictInt, Field(ge=1, le=12)]
    discharge_hours: Annotated[StrictInt, Field(ge=1, le=12)]
    downside_export_loss_max_fraction: _Fraction
    peak_tariff_lkr_per_kwh: _Number
    discharge_cycles_per_year: _Number
    issue_date: str


def _battery_block(config: dict[str, Any], technology: str) -> dict[str, Any]:
    """The scenario's own block for the resolved battery, wherever it is listed."""
    return cast(dict[str, Any], config["generation"]["technologies"][technology])


def _require_nonneg_finite_capex(raw: object, label: str) -> float:
    """Validate a finite non-negative non-boolean CAPEX scalar in USD."""
    if isinstance(raw, (bool, np.bool_)) or not isinstance(
        raw, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"{label} is required and must be a finite non-negative number (got {raw!r})"
        )
    numeric = float(raw)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{label} must be finite and >= 0.0 (got {raw!r})")
    return numeric


def _battery_capex_usd(config: dict[str, Any], technology: str) -> float:
    """The battery's own cost: the project total only when it is the whole project."""
    technologies = config["generation"]["technologies"]
    if len(technologies) == 1:
        capex_block = config.get("capex")
        raw_total = (
            capex_block.get("usd_total") if isinstance(capex_block, dict) else None
        )
        return _require_nonneg_finite_capex(raw_total, "capex.usd_total")
    cost = technologies[technology].get("capex_usd")
    if isinstance(cost, (bool, np.bool_)) or not isinstance(
        cost, (int, float, np.integer, np.floating)
    ):
        raise ValueError(
            f"generation.technologies['{technology}'].capex_usd is required to assess "
            "one battery in a plant with other technologies"
        )
    return _require_nonneg_finite_capex(
        cost, f"generation.technologies['{technology}'].capex_usd"
    )


def synthetic_request(
    base: dict[str, Any],
    spec: AssessmentSpec,
    *,
    export_loss_fraction: float = 0.0,
    cycle_depth_fraction: float = 1.0,  # arch01: identity, the full daily cycle
) -> tuple[dict[str, Any], Any]:
    """Build conserved synthetic meter/SOC observations for the scenario's battery.

    Returns the resolved battery and the request. Each calendar month repeats one closed 24-hour block. This is a labelled test
    population, not measured dispatch or an annual operational reconstruction.
    ``cycle_depth_fraction`` is the part of the full daily cycle that is dispatched.
    """
    from finance.bess_revenue import mdsc_soh_for_year, resolve_bess_specs
    from finance.bess_synthetic_settlement import (
        SyntheticMonth,
        SyntheticSettlementRequest,
        SyntheticSlot,
        load_synthetic_policy,
    )

    if spec.evidence_kind != "SYNTHETIC_NOT_CONTRACTUAL":
        raise ValueError("Assessment requires SYNTHETIC_NOT_CONTRACTUAL evidence")
    if not 0 <= export_loss_fraction <= 1:
        raise ValueError("Export loss must be a finite fraction")
    if not 0 < cycle_depth_fraction <= 1:
        raise ValueError("Cycle depth must be a fraction above zero and at most one")
    if spec.charge_hours + spec.discharge_hours > 24:
        raise ValueError("Daily charge and discharge windows exceed 24 hours")
    if spec.output_efficiency_fraction > spec.charge_efficiency_fraction:
        raise ValueError("Export energy cannot exceed stored charging energy")
    if spec.charge_efficiency_fraction <= 0:
        raise ValueError("Charging efficiency must be positive")
    specs = resolve_bess_specs(base)
    if specs is None or len(specs) != 1:
        raise ValueError("Synthetic assessment requires exactly one battery")
    battery = specs[0]
    if battery["model"] != "capacity_charge":
        raise ValueError("Synthetic assessment requires a capacity-charge battery")
    years = battery.get("contract_years")
    if not isinstance(years, int) or isinstance(years, bool) or not 1 <= years <= 15:
        raise ValueError("Synthetic assessment requires a 1..15-year contract")
    policy = load_synthetic_policy(spec.policy_id)
    power = float(battery["power_mw"])
    energy = float(battery["energy_mwh"])
    months: list[SyntheticMonth] = []
    for year in range(1, years + 1):
        physical = energy * mdsc_soh_for_year(battery, year - 1)
        # Both windows must fit the power rating; all charging losses are explicit.
        charge_mwh = min(
            physical / spec.charge_efficiency_fraction,
            power * spec.charge_hours,
            power * spec.discharge_hours / spec.charge_efficiency_fraction,
        )
        charge_mwh *= cycle_depth_fraction
        stored = charge_mwh * spec.charge_efficiency_fraction * 1000
        expected_export_mwh = charge_mwh * spec.output_efficiency_fraction
        samples: list[SyntheticSlot] = []
        n_charge, n_discharge = spec.charge_hours * 4, spec.discharge_hours * 4
        for index in range(96):
            if index < n_charge:
                scheduled = -charge_mwh / spec.charge_hours
                metered = scheduled
                inventory = stored * (index + 1) / n_charge
            elif index < n_charge + n_discharge:
                scheduled = expected_export_mwh / spec.discharge_hours
                metered = scheduled * (1 - export_loss_fraction)
                inventory = stored * (1 - (index - n_charge + 1) / n_discharge)
            else:
                scheduled = metered = inventory = 0.0
            samples.append(
                SyntheticSlot(
                    available_mw=power,
                    scheduled_net_mw=scheduled,
                    metered_net_mw=metered,
                    stored_energy_kwh=max(0.0, inventory),
                    exemption="none",
                )
            )
        for month in range(1, 13):
            calendar_year = spec.start_year + year - 1
            months.append(
                SyntheticMonth(
                    contract_year=year,
                    contract_month=month,
                    calendar_month=f"{calendar_year:04d}-{month:02d}",
                    repeats=calendar.monthrange(calendar_year, month)[1],
                    opening_stored_energy_kwh=0.0,
                    physical_storage_mwh=physical,
                    year_end_adsc_mwh=physical if month == 12 else None,
                    peak_tariff_lkr_per_kwh=spec.peak_tariff_lkr_per_kwh,
                    eligible_standby_hours=0.0,
                    measured_natural_self_discharge_kwh=0.0,
                    observations=tuple(samples),
                    events=(),
                )
            )
    request = SyntheticSettlementRequest(
        schema_version="bess.synthetic-settlement.v1",
        evidence_kind="SYNTHETIC_NOT_CONTRACTUAL",
        policy_id=policy.policy_id,
        contracted_power_mw=power,
        contracted_storage_mwh=energy,
        commissioned_storage_mwh=energy,
        months=tuple(months),
    )
    return battery, request


def synthetic_scenario(
    base: dict[str, Any], spec: AssessmentSpec, *, export_loss_fraction: float = 0.0
) -> tuple[dict[str, Any], Any]:
    """Copy the scenario and bind the synthetic observations to its battery's revenue."""
    from finance.capex_price_basis import refuse_unapplied_price_basis

    # bess_economics.capex.equipment_usd below copies a cost field that the price-basis
    # escalation does not reach; refuse a stated price-year amount (#1899).
    refuse_unapplied_price_basis(base, "analytics.bess_synthetic_assessment")
    battery, request = synthetic_request(
        base, spec, export_loss_fraction=export_loss_fraction
    )
    config = copy.deepcopy(base)
    technology = str(battery["technology"])
    _battery_block(config, technology)["revenue"]["synthetic_settlement"] = {
        "evidence_kind": request.evidence_kind,
        "request_sha256": hashlib.sha256(
            request.model_dump_json().encode()
        ).hexdigest(),
        "request": request.model_dump(mode="json"),
    }
    config["bess_economics"] = {
        "enabled": True,
        "capex": {"equipment_usd": _battery_capex_usd(config, technology)},
        "discharge_cycles_per_year": spec.discharge_cycles_per_year,
    }
    metadata = config.setdefault("metadata", {})
    metadata["synthetic_bess_assessment_evidence_kind"] = "SYNTHETIC_NOT_CONTRACTUAL"
    config["project"]["name"] = "SYNTHETIC_NOT_CONTRACTUAL BESS assessment"
    return config, request


def settle_case(
    base: dict[str, Any],
    spec: AssessmentSpec,
    *,
    export_loss_fraction: float = 0.0,
    cycle_depth_fraction: float = 1.0,  # arch01: identity, the full daily cycle
) -> Any:
    """Settle one synthetic case at the battery's own capacity charge, without finance."""
    from finance.bess_synthetic_settlement import settle_synthetic_bess
    from finance.bess_synthetic_settlement_verify import (
        verify_synthetic_settlement_replay,
    )

    battery, request = synthetic_request(
        base,
        spec,
        export_loss_fraction=export_loss_fraction,
        cycle_depth_fraction=cycle_depth_fraction,
    )
    settled = settle_synthetic_bess(request, battery["r_lkr_per_mw_month"])
    verify_synthetic_settlement_replay(settled, request)
    return settled


def evaluate_synthetic_case(
    base: dict[str, Any], spec: AssessmentSpec, *, export_loss_fraction: float = 0.0
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Evaluate settlement and the canonical gateway with identical bound observations."""
    from finance.bess_revenue import resolve_bess_specs
    from finance.bess_synthetic_settlement import settle_synthetic_bess
    from finance.bess_synthetic_settlement_verify import (
        verify_synthetic_settlement_replay,
    )

    config, request = synthetic_scenario(
        base, spec, export_loss_fraction=export_loss_fraction
    )
    # synthetic_scenario has required exactly one capacity-charge battery.
    battery = (resolve_bess_specs(base) or [])[0]
    settlement = settle_synthetic_bess(request, battery["r_lkr_per_mw_month"])
    verify_synthetic_settlement_replay(settlement, request)
    pipeline = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=config, return_full_result=True),
    )
    annual_revenue = [row.net_payment_lkr for row in settlement.annual]
    # A project can outlive the battery's contract; the battery then earns nothing.
    after_contract = [0.0] * (len(pipeline["annual_rows"]) - len(annual_revenue))
    canonical_revenue = [row["bess_revenue_lkr"] for row in pipeline["annual_rows"]]
    project_result = pipeline["bess_project_economics"]
    if project_result["status"] != "run":
        raise ValueError("Synthetic standalone BESS economics did not run")
    project_revenue = project_result["projects"][0]["revenue_lkr"]
    if (
        annual_revenue + after_contract != canonical_revenue
        or annual_revenue != project_revenue
    ):
        raise ValueError("Settlement and both canonical revenue consumers diverged")
    payload = {
        "evidence_kind": settlement.evidence_kind,
        "settlement": asdict(settlement),
        "kpis": pipeline["kpis"],
        "annual_rows": pipeline["annual_rows"],
        "bess_project_economics": pipeline["bess_project_economics"],
    }
    return payload, pipeline


def assess_synthetic_bess(
    spec: AssessmentSpec, repository_root: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run seeded downside cases using the same settlement and finance gateway.

    Quantiles describe this finite artificial population. No convergence, real-world
    probability, operating-data admission or contractual qualification is asserted.
    """
    from finance.bess_synthetic_settlement import synthetic_policy_ids

    if not spec.base_scenario or not spec.base_scenario.strip():
        raise ValueError(
            "AssessmentSpec.base_scenario must be provided explicitly "
            "(e.g. base_scenario=scenarios/<bess_scenario>.yaml)."
        )
    source = (repository_root / spec.base_scenario).resolve()
    if not source.is_relative_to(repository_root.resolve()):
        raise ValueError("Base scenario must remain within the repository")
    base = load_unique_yaml(source.read_text(encoding="utf-8"), source.name)
    baseline, pipeline = evaluate_synthetic_case(base, spec)
    historical = copy.deepcopy(base)
    historical["project"]["name"] = "SYNTHETIC_NOT_CONTRACTUAL legacy-model comparison"
    legacy = cast(
        dict[str, Any],
        evaluate_with_overrides(raw_config=historical, return_full_result=True),
    )
    baseline["legacy_model_comparison"] = {
        "legacy_total_revenue_lkr": sum(
            row["bess_revenue_lkr"] for row in legacy["annual_rows"]
        ),
        "legacy_kpis": legacy["kpis"],
        "meaning": "Synthetic payment policy versus unchanged physical-SoH revenue model; not an entitlement correction.",
    }
    baseline["policy_sensitivity"] = []
    for policy_id in synthetic_policy_ids():
        variant = spec.model_copy(update={"policy_id": policy_id})
        alternative = settle_case(
            base, variant, export_loss_fraction=spec.downside_export_loss_max_fraction
        )
        baseline["policy_sensitivity"].append(
            {
                "policy_id": policy_id,
                "computation_sha256": alternative.computation_sha256,
                "total_revenue_lkr": sum(
                    row.net_payment_lkr for row in alternative.annual
                ),
            }
        )
    rng = random.Random(spec.seed)
    trials: list[dict[str, Any]] = []
    # Keep normal project warnings, while avoiding repeated routine INFO diagnostics.
    logger = logging.getLogger()
    previous_level = logger.level
    logger.setLevel(max(previous_level, logging.WARNING))
    try:
        for index in range(spec.trials):
            loss = rng.uniform(0.0, spec.downside_export_loss_max_fraction)
            payload, _ = evaluate_synthetic_case(base, spec, export_loss_fraction=loss)
            trials.append(
                {
                    "trial": index,
                    "export_loss_fraction": loss,
                    "total_revenue_lkr": sum(
                        row["net_payment_lkr"]
                        for row in payload["settlement"]["annual"]
                    ),
                    "kpis": payload["kpis"],
                }
            )
    finally:
        logger.setLevel(previous_level)
    revenues = np.array([trial["total_revenue_lkr"] for trial in trials], dtype=float)
    q05 = float(np.quantile(revenues, 0.05))
    baseline["assessment_spec"] = spec.model_dump(mode="json")
    baseline["base_scenario_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    baseline["risk"] = {
        "seed": spec.seed,
        "trials": trials,
        "trial_count": len(trials),
        "revenue_q05_lkr": q05,
        "revenue_q50_lkr": float(np.quantile(revenues, 0.5)),
        "lower_tail_mean_lkr": float(revenues[revenues <= q05].mean()),
        "limitations": "Finite synthetic export-loss population; no convergence or real-world probability claim. Existing contractual HOLDs remain.",
    }
    return baseline, pipeline
