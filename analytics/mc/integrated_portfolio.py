"""R10 opt-in integration: one shared operating settlement, one realized population.

Annual model covenant screening only. No pooled cashflow, project equity IRR,
new loan funding, authenticated entitlement, or public release.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, fields
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:
    from analytics.mc.risk_constrained_debt import NativeAlternative

import numpy as np

from analytics.feasibility_report_contract.assessment_scope import (
    resolved_config_sha256,
)
from analytics.grid.capabilities.shared_bess_ledger import ExternalEvent, allocate
from analytics.mc.joint_population import (
    Binding,
    Entity,
    Field,
    Population,
    bind_population,
    evaluate_paired_committed,
    paired_receipt,
    validate_population,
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


def _sha(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def project_paired_cohort(population: Population, entity: Entity) -> Cohort:
    """Exact ordered projection, not an independent sample or an IID claim."""
    try:
        validate_population(population)
    except ValueError as exc:
        raise ValueError(f"paired population identity mismatch: {exc}") from exc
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
    settlement_fx: Sequence[Any] = (),
) -> dict[Entity, tuple[Any, ...]]:
    """Admit a deliberately restricted annual, grid-only external operating ledger.

    Each listed calendar year must have exactly one feasible full-year receipt.
    Other operating years have explicitly no incremental settlement. USD operating
    invoices require exact dated FX. Capital is separately admitted; reject embedded
    BESS, operating-year CAPEX, or renewable generation diversion.
    """
    from finance.bess_revenue import resolve_bess_specs
    from finance.cashflow_v14 import OperatingCashAdjustment
    from finance.shared_bess_funding import exact_fx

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
            project.get("cod_month", 1) != 1  # arch01: only a 1 January start
            or project.get("cod_day", 1) != 1  # arch01: only a 1 January start
            or project.get("first_year_grid_unavailable_months", 0)
        ):
            raise ValueError("unsupported partial operating calendar")
        cods.append(project["cod_year"])
    if cods[0] != cods[1]:
        raise ValueError("SPVs require common declared calendar COD")
    fx = exact_fx(
        settlement_fx,
        {
            date.fromisoformat(e["settlement_date"])
            for r in receipts
            for e in r["settlements"]
            if e["currency"] == "USD"
        },
    )
    by_year = {}
    assets = set()
    seen_events = set()
    results: dict[Entity, list[Any]] = {"A": [], "B": []}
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
        from analytics.storage_dispatch_contracts import (
            ENERGY_TOLERANCE_MWH,
            DispatchStep,
        )

        rows = r["rows"]
        if any(v < 0 for k, v in energy.items() if k != "residual_mwh") or abs(
            float(energy["residual_mwh"])
        ) > ENERGY_TOLERANCE_MWH * len(rows):
            raise ValueError("invalid physical energy balance")
        for summary, keys in (
            ("grid_charge_mwh", ("grid_to_bess_mwh",)),
            ("renewable_charge_mwh", ("wind_to_bess_mwh", "solar_to_bess_mwh")),
            ("discharge_ac_mwh", ("bess_to_poc_mwh",)),
            ("loss_mwh", ("charge_loss_mwh", "discharge_loss_mwh")),
        ):
            values = [Fraction(str(row[k])) for row in rows for k in keys]
            if any(v < 0 for v in values) or sum(values) != energy[summary]:
                raise ValueError("hourly energy aggregate mismatch")
        if (
            Fraction(str(rows[0]["soc_start_mwh"])) != energy["opening_dc_mwh"]
            or Fraction(str(rows[-1]["soc_end_mwh"])) != energy["closing_dc_mwh"]
            or any(
                abs(float(a["soc_end_mwh"]) - float(b["soc_start_mwh"]))
                > ENERGY_TOLERANCE_MWH
                for a, b in zip(rows[:-1], rows[1:], strict=True)
            )
        ):
            raise ValueError("hourly SOC custody mismatch")
        # The v1 receipt exposes rows, not the bound input configuration. Verify
        # all observable physical invariants independently of its mutable hash
        # and top-level feasible flag; this is not full authenticated replay.
        # Strict mutual exclusion (charge > 0 and discharge > 0) matches
        # DispatchLedger.__post_init__. For discharge <= tol, discharge_loss_mwh
        # > tol is refused so sub-tolerance discharge cannot smuggle phantom
        # losses; when discharge > tol, discharge_loss_mwh is bounded only by
        # SOC conservation because v1 receipts do not carry discharge_efficiency.
        step_fields = frozenset(field.name for field in fields(DispatchStep))
        reserve_fields = frozenset(
            {"absorption_dc_mwh", "firming_dc_mwh", "frequency_dc_mwh"}
        )
        expected_row_keys = step_fields | reserve_fields
        tol = ENERGY_TOLERANCE_MWH
        for row in rows:
            try:
                if set(row.keys()) != expected_row_keys:
                    raise ValueError("unexpected or missing hourly row keys")
                step_args: dict[str, Any] = {name: row[name] for name in step_fields}
                raw_ts = step_args["timestamp_utc"]
                if not isinstance(raw_ts, str):
                    raise TypeError("timestamp_utc must be an ISO string")
                step_args["timestamp_utc"] = datetime.fromisoformat(raw_ts)
                step = DispatchStep(**step_args)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError("invalid hourly physical row") from exc
            if max(step.unmet_charge_mwh, step.unmet_discharge_mwh) > tol:
                raise ValueError("unmet hourly dispatch instruction")
            charge = (
                step.wind_to_bess_mwh + step.solar_to_bess_mwh + step.grid_to_bess_mwh
            )
            discharge = step.bess_to_poc_mwh
            if (
                (charge > 0 and discharge > 0)
                or step.charge_loss_mwh > charge + tol
                or (discharge <= tol and step.discharge_loss_mwh > tol)
                or not math.isclose(
                    step.soc_end_mwh,
                    step.soc_start_mwh
                    + charge
                    - step.charge_loss_mwh
                    - discharge
                    - step.discharge_loss_mwh,
                    rel_tol=0,
                    abs_tol=tol,
                )
            ):
                raise ValueError("hourly local energy conservation mismatch")
        terms = r["settlement_terms"]
        expected_revenue = round(
            energy["discharge_ac_mwh"] * 1000 * Fraction(terms["export_rate"]) * 100
        )
        expected_charge = round(
            energy["grid_charge_mwh"] * 1000 * Fraction(terms["grid_charge_rate"]) * 100
        )
        if (
            terms["model"] != "energy_tariff"
            or terms["currency"] not in ("LKR", "USD")
            or min(expected_revenue, expected_charge) < 0
        ):
            raise ValueError("invalid external operating terms")
        # Independently recompute each exact and integer allocation from the event.
        events = []
        for e in r["settlements"]:
            if e["kind"] not in ("revenue", "charging_cost", "opex") or e[
                "currency"
            ] not in ("LKR", "USD"):
                raise ValueError(
                    "CAPEX requires separate admitted financing basis; unsupported operating currency"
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
        amounts: dict[Entity, list[Fraction]] = {
            "A": [Fraction(0), Fraction(0)],
            "B": [Fraction(0), Fraction(0)],
        }
        expected: dict[str, dict[str, int]] = {}
        used_fx = set()
        # A native invoice is allocated in native minor units once, then valued
        # at its exact declared event-date rate. Retain rational LKR conversion.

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
            event = allocated.event
            if event.kind in ("revenue", "charging_cost"):
                expected_share = (
                    terms["revenue_a_bps"]
                    if event.kind == "revenue"
                    else terms["charge_a_bps"]
                )
                if (
                    event.currency != terms["currency"]
                    or event.source != terms["source"]
                    or event.a_bps != expected_share
                    or event.settlement_date != end.date() - timedelta(days=1)
                ):
                    raise ValueError("derived settlement terms identity mismatch")
            scale = Fraction(1)
            if event.currency == "USD":
                scale = fx[event.settlement_date].lkr_per_usd
                used_fx.add(event.settlement_date)
            amounts["A"][i] += paid_a * scale
            amounts["B"][i] += paid_b * scale
            t = expected.setdefault(
                event.currency,
                {"external_net_minor": 0, "a_net_minor": 0, "b_net_minor": 0},
            )
            sign = 1 if i == 0 else -1
            t["external_net_minor"] += sign * event.minor_units
            t["a_net_minor"] += sign * paid_a
            t["b_net_minor"] += sign * paid_b

        if r["currency_totals"] != expected:
            raise ValueError("settlement totals mismatch")
        op_year = y - cods[0] + 1
        adjustment_source = (
            _sha(
                {
                    "settlement_receipt": h,
                    "fx": [fx[d].payload() for d in sorted(used_fx)],
                }
            )
            if used_fx
            else h
        )
        for entity in ("A", "B"):
            results[entity].append(
                OperatingCashAdjustment(
                    op_year,
                    float(amounts[entity][0] / 100),
                    float(amounts[entity][1] / 100),
                    adjustment_source,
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
    settlement_fx: Sequence[Any] = (),
    capital_plan: Any = None,
    native_schedules: Mapping[Entity, NativeAlternative] | None = None,
    native_source_registers: Mapping[Entity, Mapping[str, Any]] | None = None,
    native_fx_by_trial: Mapping[Entity, Mapping[str, Sequence[Any]]] | None = None,
) -> dict[str, Any]:
    """R03 held-tax replay, R04 debt lattice, R05 pairs, R06 allocated flows.

    Financial close is frozen on the original separate SPV configs. The added
    operating cashflow is a declared external arrangement, not a new financed
    storage investment. No holdout or probability calibration is inferred.
    """
    validate_population(population)

    from finance.debt_v14 import reconcile_native_source_register
    from finance.shared_bess_funding import (
        allocate_capital,
        canonical_funding_delta,
        reconcile_component_funding,
    )

    if (
        len(
            {
                native_schedules is None,
                native_fx_by_trial is None,
                native_source_registers is None,
            }
        )
        != 1
    ):
        raise ValueError(
            "native schedules, source registers and FX are jointly mandatory"
        )
    if native_schedules is not None:
        assert native_source_registers is not None
        if set(native_schedules) != set(native_source_registers) or set(
            native_schedules
        ) != {"A", "B"}:
            raise ValueError("both SPV native source registers required")
        for entity in native_schedules:
            alt = native_schedules[entity]
            reconcile_native_source_register(
                alt.schedule, alt.principal_by_tranche, native_source_registers[entity]
            )
    adjustments = admit_shared_operating(
        receipts,
        config_a,
        config_b,
        calendar_years=calendar_years,
        declared_nonoverlap=declared_nonoverlap,
        settlement_fx=settlement_fx,
    )
    if population.bindings[0].scenario_digest != resolved_config_sha256(
        config_a
    ) or population.bindings[1].scenario_digest != resolved_config_sha256(config_b):
        raise ValueError("integrated scenario identity mismatch")
    parent_population = population.identity
    parent = population
    capital = None
    if capital_plan is not None:
        if {r["asset_identity"] for r in receipts} != {capital_plan.asset_identity}:
            raise ValueError("capital plan asset differs from operating ledger")
        if {e.settlement_identity for e in capital_plan.events} & {
            e["settlement_identity"] for r in receipts for e in r["settlements"]
        }:
            raise ValueError("capital event overlaps operating event")
        if any(
            p == "fx.start_lkr_per_usd"
            for b in population.bindings
            for p, _ in b.fields
        ):
            raise ValueError(
                "historical capital plan requires fixed financial-close FX"
            )
        if capital_plan.components and any(
            p.split(".")[0].lower() in ("capex", "tax", "taxes_indirect")
            for b in population.bindings
            for p, _ in b.fields
        ):
            raise ValueError(
                "funded WBS and tax basis cannot be overwritten by realized drivers"
            )
        ca, cb, capital_receipt = allocate_capital(capital_plan, config_a, config_b)
        capital = {
            "allocation": capital_receipt,
            "funding": {
                "A": canonical_funding_delta(config_a, ca),
                "B": canonical_funding_delta(config_b, cb),
            },
        }
        if capital_plan.components:
            capital["component_funding"] = reconcile_component_funding(
                capital_receipt, capital["funding"]
            )
        config_a, config_b = ca, cb
        population = bind_population(
            np.asarray(population.rows, dtype=float),
            population.columns,
            tuple(
                Binding(
                    b.entity,
                    resolved_config_sha256(config_a if b.entity == "A" else config_b),
                    b.fields,
                )
                for b in population.bindings
            ),
            source=f"{population.source} | funded from {parent_population} | capital {capital_receipt['receipt_sha256']}",
        )
    cohort = project_paired_cohort(population, "A")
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
    if settlement_fx:
        result["settlement_fx"] = [
            q.payload() for q in sorted(settlement_fx, key=lambda q: q.day)
        ]
        result["limitations"] = (
            "Annual grid-only declared native-currency operating invoices, valued at explicit settlement-date FX; no authenticated entitlement or pooled cashflow."
        )
    if capital is not None:
        result["capital"] = capital
        result["parent_population_identity"] = parent_population
        result["limitations"] = (
            "Annual grid-only operating settlement and close-dated allocated capital on compatible declared tax basis; canonical full-project funding sized before incremental storage operating income; no dedicated asset loan, native loan authentication or pooled cashflow."
        )
    if (native_schedules is None) != (native_fx_by_trial is None):
        raise ValueError("complete native schedule and FX declarations required")
    if native_schedules is not None and native_fx_by_trial is not None:
        assert native_source_registers is not None
        mapped: dict[Entity, dict[str, Sequence[Any]]] = {}
        known_fx = {q.day: q.lkr_per_usd for q in settlement_fx}
        entities: tuple[Entity, Entity] = ("A", "B")
        if set(native_fx_by_trial) != set(entities):
            raise ValueError("both native FX populations required")
        for entity in entities:
            if set(native_fx_by_trial[entity]) != {
                t.identity for t in parent.trials(entity)
            }:
                raise ValueError("native FX must bind to parent realized identities")
            mapped[entity] = {}
            for old, new in zip(
                parent.trials(entity), population.trials(entity), strict=True
            ):
                if old.index != new.index or old.overrides != new.overrides:
                    raise ValueError("funded realization lineage mismatch")
                quotes = native_fx_by_trial[entity][old.identity]
                if any(
                    q.day in known_fx and q.lkr_per_usd != known_fx[q.day]
                    for q in quotes
                ):
                    raise ValueError(
                        "native loan FX differs from same-date operating settlement"
                    )
                mapped[entity][new.identity] = quotes
        result["native_pair"] = replay_integrated_native_pair(
            population,
            config_a,
            config_b,
            native_schedules,
            mapped,
            adjustments,
            source_registers=native_source_registers,
            floor_a=constraint_a.dscr_floor,
            floor_b=floor_b,
        )
    return {**result, "receipt_sha256": _sha(result)}


def replay_integrated_native_pair(
    population: Population,
    config_a: dict[str, Any],
    config_b: dict[str, Any],
    schedules: Mapping[Entity, "NativeAlternative"],
    fx_by_trial: Mapping[Entity, Mapping[str, Sequence[Any]]],
    adjustments: Mapping[Entity, Sequence[Any]],
    *,
    floor_a: float,
    floor_b: float,
    source_registers: Mapping[Entity, Mapping[str, Any]],
) -> dict[str, Any]:
    """Replay explicitly denominated complete SPV schedules on the same realized rows.

    This is a separate declared native contractual screening basis, not evidence
    that the model debt schedules or the historical funding are native. Each
    event-date FX quote is bound to its exact entity and realization identity.
    """
    validate_population(population)

    import math

    from analytics.core.covenant_breach import prob_breach
    from analytics.mc.joint_population import Breach, Outcomes, paired_counts
    from analytics.mc.risk_constrained_debt import replay_native_schedule
    from finance.debt_v14 import (
        _resolve_construction_periods,
        reconcile_native_source_register,
    )
    from finance.shared_bess_funding import exact_fx

    if (
        set(schedules) != set(fx_by_trial)
        or set(schedules) != set(adjustments)
        or set(schedules) != set(source_registers)
        or set(schedules) != {"A", "B"}
    ):
        raise ValueError(
            "both complete native schedules and adjustment populations required"
        )
    project_paired_cohort(population, "A")
    if any(
        path == "fx.start_lkr_per_usd"
        for b in population.bindings
        for path, _ in b.fields
    ):
        raise ValueError("declared native financial close FX must remain fixed")
    if any(
        isinstance(f, bool)
        or not isinstance(f, (float, int))
        or not math.isfinite(f)
        or f <= 0
        for f in (floor_a, floor_b)
    ):
        raise ValueError("positive native covenant floors required")
    configs: dict[Entity, dict[str, Any]] = {"A": config_a, "B": config_b}
    results: dict[Entity, dict[str, Any]] = {}
    source_controls: dict[Entity, dict[str, Any]] = {}
    # Verify every cohort, schedule and date-key set before numerical execution.
    entities: tuple[Entity, Entity] = ("A", "B")
    for entity in entities:
        alt = schedules[entity]
        cents, identity = alt.financing_identity()
        source_controls[entity] = reconcile_native_source_register(
            alt.schedule, alt.principal_by_tranche, source_registers[entity]
        )
        cfg = configs[entity]
        if (
            alt.financial_close
            != date(
                cfg["project"]["cod_year"] - _resolve_construction_periods(cfg), 1, 1
            )
            or alt.close_fx_lkr_per_usd != cfg["fx"]["start_lkr_per_usd"]
        ):
            raise ValueError("native financing close differs from model calendar/FX")
        binding = next(b for b in population.bindings if b.entity == entity)
        if binding.scenario_digest != resolved_config_sha256(cfg):
            raise ValueError("native paired scenario identity mismatch")
        if not adjustments[entity]:
            raise ValueError(
                "native integrated replay requires declared operating adjustments"
            )
        required = {
            p.key.event_date
            for p in alt.schedule.payments
            if any(
                t.tranche_id == p.key.tranche_id and t.currency == "USD"
                for t in alt.schedule.tranches
            )
        }
        trials = population.trials(entity)
        if set(fx_by_trial[entity]) != {t.identity for t in trials}:
            raise ValueError("native FX trial identities do not cover entire cohort")
        for trial in trials:
            exact_fx(fx_by_trial[entity][trial.identity], required)
        results[entity] = {
            "declared_principal_usd_cents_at_close": cents,
            "financing_identity": identity,
            "observations": [],
        }
    for a, b in zip(population.trials("A"), population.trials("B"), strict=True):
        left = {q.day: q.lkr_per_usd for q in fx_by_trial["A"][a.identity]}
        right = {q.day: q.lkr_per_usd for q in fx_by_trial["B"][b.identity]}
        if any(left[d] != right[d] for d in left.keys() & right.keys()):
            raise ValueError("inconsistent same-date FX across paired SPVs")
    for entity in entities:
        for trial in population.trials(entity):
            quotes = fx_by_trial[entity][trial.identity]
            replay = replay_native_schedule(
                configs[entity],
                schedules[entity].schedule,
                overrides=dict(trial.overrides),
                fx_by_date={q.day: float(q.lkr_per_usd) for q in quotes},
                operating_adjustments=adjustments[entity],
            )
            results[entity]["observations"].append(
                {
                    "trial_identity": trial.identity,
                    "fx_quotes": [
                        q.payload() for q in sorted(quotes, key=lambda q: q.day)
                    ],
                    "replay": asdict(replay),
                }
            )
    outcomes = []
    for entity, floor in zip(entities, (floor_a, floor_b), strict=True):
        outcomes.append(
            Outcomes(
                population.identity,
                entity,
                tuple(
                    Breach(
                        row["trial_identity"],
                        bool(
                            prob_breach(
                                np.asarray([row["replay"]["minimum_dscr"]]), floor
                            )
                        ),
                    )
                    for row in results[entity]["observations"]
                ),
            )
        )
    counts = paired_counts(population, outcomes[0], outcomes[1])
    payload = {
        "schema": "integrated-native-paired-covenant-v1",
        "floors": [floor_a, floor_b],
        "counts": asdict(counts),
        "basis": "declared_native_service_and_tax_interest_not_canonical_funding_sources",
        "population_identity": population.identity,
        "operating_adjustment_digests": {
            k: adjustment_digest(v) for k, v in adjustments.items()
        },
        "authority": "declared_native_schedules_not_authenticated",
        "source_controls": source_controls,
        "entities": results,
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
    }
    return {**payload, "receipt_sha256": _sha(payload)}
