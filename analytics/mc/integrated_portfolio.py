"""R10 opt-in integration: one shared operating settlement, one realized population.

Annual model covenant screening only. No pooled cashflow, project equity IRR,
new loan funding, authenticated entitlement, or public release.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Mapping, Sequence

import numpy as np

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import ExternalEvent, allocate
from analytics.mc.joint_population import (
    Entity,
    Field,
    Population,
    bind_population,
    evaluate_paired_committed,
    paired_receipt,
)
from analytics.mc.risk_constrained_debt import (
    Cohort,
    Constraint,
    Driver,
    GearingAlternative,
    Realization,
    adjustment_digest,
    model_search_payload,
    search_model_debt,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from finance.bess_revenue import resolve_bess_specs
from finance.cashflow_v14 import OperatingCashAdjustment


def _sha(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def project_paired_cohort(population: Population, entity: Entity) -> Cohort:
    """Exact ordered projection, not an independent sample or an IID claim."""
    if (
        bind_population(
            np.asarray(population.rows, dtype=float),
            population.columns,
            population.bindings,
            source=population.source,
        )
        != population
    ):
        raise ValueError("paired population identity mismatch")
    binding = next((b for b in population.bindings if b.entity == entity), None)
    if binding is None:
        raise ValueError("unknown entity")
    cols = {c.name: c for c in population.columns}
    columns = tuple(
        Driver(path, cols[name].unit, cols[name].transformation)
        for path, name in binding.fields
    )
    rows = tuple(
        Realization(t.identity, tuple(v for _, v in t.overrides))
        for t in population.trials(entity)
    )
    cohort = Cohort(
        columns,
        rows,
        _sha(["declared empirical projection", population.identity, entity]),
        f"joint:{population.identity}:{entity}",
        "declared_realizations",
    )
    cohort.identity()
    return cohort


def admit_shared_operating(
    receipts: Sequence[Mapping[str, Any]],
    config_a: Mapping[str, Any],
    config_b: Mapping[str, Any],
    *,
    calendar_years: Sequence[int],
    declared_nonoverlap: bool,
) -> dict[Entity, tuple[OperatingCashAdjustment, ...]]:
    """Admit a deliberately restricted annual, grid-only external operating ledger.

    Each listed calendar year must have exactly one feasible full-year receipt.
    Other operating years have explicitly no incremental settlement. The asset
    is externally funded; reject any CAPEX, embedded BESS, USD event or renewable
    generation diversion rather than double count revenue, depreciation or debt.
    """
    if declared_nonoverlap is not True:
        raise ValueError("explicit nonoverlap declaration required")
    years = tuple(calendar_years)
    if (
        not years
        or any(type(y) is not int or not 1900 <= y <= 9998 for y in years)
        or len(set(years)) != len(years)
        or len(receipts) != len(years)
    ):
        raise ValueError("explicit unique receipt calendar years required")
    cods = []
    for cfg in (config_a, config_b):
        if resolve_bess_specs(cfg):
            raise ValueError("embedded storage revenue overlaps external asset")
        project = cfg.get("project")
        if not isinstance(project, Mapping) or type(project.get("cod_year")) is not int:
            raise ValueError("explicit calendar-aligned COD year required")
        if (
            project.get("cod_month", 1) != 1
            or project.get("cod_day", 1) != 1
            or project.get("first_year_grid_unavailable_months", 0)
        ):
            raise ValueError("unsupported partial operating calendar")
        cods.append(project["cod_year"])
    if cods[0] != cods[1]:
        raise ValueError("SPVs require common declared calendar COD")
    by_year = {}
    assets = set()
    seen_events = set()
    results: dict[Entity, list[OperatingCashAdjustment]] = {"A": [], "B": []}
    for r in receipts:
        h = r.get("receipt_sha256")
        if (
            h != _sha({k: v for k, v in r.items() if k != "receipt_sha256"})
            or r.get("schema") != "shared-bess-dispatch-settlement-v1"
            or r.get("feasible") is not True
            or r.get("authority") != "declared_simulated_settlement_not_authenticated"
        ):
            raise ValueError("invalid or infeasible shared settlement receipt")
        start = datetime.fromisoformat(r["start"])
        end = datetime.fromisoformat(r["end"])
        y = start.year
        if (
            start != datetime(y, 1, 1, tzinfo=timezone.utc)
            or end != datetime(y + 1, 1, 1, tzinfo=timezone.utc)
            or r["hours"] != (end - start) // timedelta(hours=1)
            or y in by_year
        ):
            raise ValueError("overlapping or incomplete annual dispatch receipt")
        if y not in years or y < cods[0]:
            raise ValueError("receipt outside declared operating calendar")
        by_year[y] = h
        asset = r["asset_identity"]
        assets.add(asset)
        if (
            r.get("revenue_basis")
            != "actual_simulated_discharge_at_declared_export_tariff"
            or Fraction(r["energy"]["renewable_charge_mwh"]) != 0
        ):
            raise ValueError("only external grid-charged energy tariff basis admitted")
        # Check receipt-level physical custody and invoice arithmetic before admitting money.
        energy = {k: Fraction(v) for k, v in r["energy"].items()}
        if (
            energy["charge_ac_mwh"] != energy["grid_charge_mwh"]
            or abs(
                energy["opening_dc_mwh"]
                + energy["charge_ac_mwh"]
                - energy["closing_dc_mwh"]
                - energy["discharge_ac_mwh"]
                - energy["loss_mwh"]
                - energy["residual_mwh"]
            )
            != 0
        ):
            raise ValueError("shared receipt energy identity mismatch")
        if len(r["rows"]) != r["hours"] or any(
            datetime.fromisoformat(row["timestamp_utc"]) != start + timedelta(hours=i)
            for i, row in enumerate(r["rows"])
        ):
            raise ValueError("incomplete hourly dispatch identity")
        terms = r["settlement_terms"]
        expected_revenue = round(
            energy["discharge_ac_mwh"] * 1000 * Fraction(terms["export_rate"]) * 100
        )
        expected_charge = round(
            energy["grid_charge_mwh"] * 1000 * Fraction(terms["grid_charge_rate"]) * 100
        )
        if (
            terms["model"] != "energy_tariff"
            or terms["currency"] != "LKR"
            or min(expected_revenue, expected_charge) < 0
        ):
            raise ValueError("invalid external operating terms")
        # Independently recompute each exact and integer allocation from the event.
        events = []
        for e in r["settlements"]:
            if (
                e["kind"] not in ("revenue", "charging_cost", "opex")
                or e["currency"] != "LKR"
            ):
                raise ValueError(
                    "CAPEX or foreign currency requires separate admitted financing/FX basis"
                )
            if (
                e["settlement_identity"] in seen_events
                or date.fromisoformat(e["settlement_date"]).year != y
            ):
                raise ValueError("duplicate or out-of-calendar settlement")
            seen_events.add(e["settlement_identity"])
            events.append(
                ExternalEvent(
                    e["asset_identity"],
                    e["source"],
                    e["settlement_identity"],
                    date.fromisoformat(e["settlement_date"]),
                    e["currency"],
                    e["kind"],
                    e["minor_units"],
                    e["a_bps"],
                    e["b_bps"],
                )
            )
        if (
            sum(e.kind == "revenue" for e in events) != 1
            or sum(e.kind == "charging_cost" for e in events) != 1
        ):
            raise ValueError("one revenue and charging invoice required")
        if (
            next(e.minor_units for e in events if e.kind == "revenue")
            != expected_revenue
            or next(e.minor_units for e in events if e.kind == "charging_cost")
            != expected_charge
        ):
            raise ValueError("derived invoice amount mismatch")
        amounts = {"A": [0, 0], "B": [0, 0]}
        for allocated, e in zip(allocate(asset, events), r["settlements"], strict=True):
            paid_a = round(allocated.a_minor_units)
            paid_b = allocated.event.minor_units - paid_a
            if (
                Fraction(e["a_exact_minor"]),
                Fraction(e["b_exact_minor"]),
                e["a_settled_minor"],
                e["b_settled_minor"],
            ) != (allocated.a_minor_units, allocated.b_minor_units, paid_a, paid_b):
                raise ValueError("settlement allocation mismatch")
            i = 0 if allocated.event.kind == "revenue" else 1
            amounts["A"][i] += paid_a
            amounts["B"][i] += paid_b
        totals = {k: amounts[k][0] - amounts[k][1] for k in ("A", "B")}
        expected = {
            "LKR": {
                "external_net_minor": totals["A"] + totals["B"],
                "a_net_minor": totals["A"],
                "b_net_minor": totals["B"],
            }
        }
        if r["currency_totals"] != expected:
            raise ValueError("settlement totals mismatch")
        op_year = y - cods[0] + 1
        for entity in ("A", "B"):
            results[entity].append(
                OperatingCashAdjustment(
                    op_year, amounts[entity][0] / 100, amounts[entity][1] / 100, h
                )
            )
    if set(by_year) != set(years) or len(assets) != 1:
        raise ValueError("calendar or single physical asset mismatch")
    return {
        k: tuple(sorted(v, key=lambda x: x.operating_year)) for k, v in results.items()
    }


def evaluate_integrated_portfolio(
    population: Population,
    config_a: dict[str, object],
    config_b: dict[str, object],
    fields: Sequence[Field],
    receipts: Sequence[Mapping[str, Any]],
    *,
    calendar_years: Sequence[int],
    declared_nonoverlap: bool,
    alternatives: Sequence[GearingAlternative],
    constraint_a: Constraint,
    floor_b: float,
) -> dict[str, Any]:
    """R03 held-tax replay, R04 debt lattice, R05 pairs, R06 allocated flows.

    Financial close is frozen on the original separate SPV configs. The added
    operating cashflow is a declared external arrangement, not a new financed
    storage investment. No holdout or probability calibration is inferred.
    """
    adjustments = admit_shared_operating(
        receipts,
        config_a,
        config_b,
        calendar_years=calendar_years,
        declared_nonoverlap=declared_nonoverlap,
    )
    cohort = project_paired_cohort(population, "A")
    if population.bindings[0].scenario_digest != resolved_config_sha256(
        config_a
    ) or population.bindings[1].scenario_digest != resolved_config_sha256(config_b):
        raise ValueError("integrated scenario identity mismatch")
    paired = evaluate_paired_committed(
        population,
        config_a,
        config_b,
        fields,
        floor_a=constraint_a.dscr_floor,
        floor_b=floor_b,
        operating_adjustments=adjustments,
    )
    debt = search_model_debt(
        config_a,
        cohort,
        alternatives,
        constraint_a,
        operating_adjustments=adjustments["A"],
    )
    if any(
        tuple(i for i, _ in score.candidate.observations)
        != tuple(t.identity for t in population.trials("A"))
        for score in debt.selection.scores
    ):
        raise ValueError("integrated realized trial identity mismatch")
    if debt.operating_adjustments_digest != adjustment_digest(
        adjustments["A"]
    ) or paired.operating_adjustments_digests != (
        adjustment_digest(adjustments["A"]),
        adjustment_digest(adjustments["B"]),
    ):
        raise ValueError("integrated operating basis mismatch")
    result = {
        "schema": "integrated-r03-r06-operating-screen-v1",
        "population_identity": population.identity,
        "entity_a_cohort_digest": cohort.identity(),
        "sampling_basis": "exact_empirical_projection_not_iid",
        "settlement_receipts": [r["receipt_sha256"] for r in receipts],
        "calendar_years": list(calendar_years),
        "declared_nonoverlap": True,
        "operating_adjustments": {
            k: [asdict(x) for x in v] for k, v in adjustments.items()
        },
        "paired": paired_receipt(population, paired),
        "debt_search": model_search_payload(debt),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "limitations": "Externally funded asset, annual grid-only LKR operating settlement, no CAPEX, quarterly, native debt, full portfolio cashflow or authenticated entitlement; unlisted years no increment.",
    }
    return {**result, "receipt_sha256": _sha(result)}
