"""Opt-in synthetic multi-package finance ingress; no project admission.

Initial CAPEX replacement and optional gross BESS/lifecycle costs use existing
producer contracts. Ownership views and separately financed transmission are
not added to the plant economics.
"""

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from typing import Any, Mapping

import yaml

from analytics.contracts.ann_c_bess_boq import BessRequest, execute_bess_boq
from analytics.contracts.ann_c_bess_lifecycle import LifecycleRequest, execute_lifecycle
from analytics.contracts.ann_c_civil_boq import CivilRequest, execute_civil
from analytics.contracts.ann_c_cost import Ledger, line_sha256
from analytics.contracts.ann_c_electrical_boq import (
    ElectricalRequest,
    execute_electrical,
)
from analytics.contracts.ann_c_erection_boq import ErectionRequest, execute_erection
from analytics.contracts.ann_c_logistics_boq import LogisticsRequest, execute_logistics
from analytics.contracts.ann_c_service_opex import ServiceRequest, execute_service_opex
from analytics.contracts.ann_c_tower_boq import TowerBoqRequest, execute_tower_boq
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_manifest import config_sha256


@dataclass(frozen=True)
class SyntheticBessIngress:
    """Explicit consolidated fixture inputs; no SPV financing or settlement."""

    equipment: BessRequest
    lifecycle: LifecycleRequest
    service: ServiceRequest
    capacity_charge_lkr_per_mw_month: int
    contract_years: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class SyntheticAnnMultiRequest:
    """Exact fixture and independent replacement budgets for packages 01–05."""

    fixture_sha256: str
    base_config_sha256: str
    replaced_capex_usd: tuple[int, int, int, int, int]
    tower: TowerBoqRequest
    logistics: LogisticsRequest
    civil: CivilRequest
    erection: ErectionRequest
    electrical: ElectricalRequest
    wind_service: ServiceRequest | None = None
    replaced_wind_opex_usd: int = 0
    bess: SyntheticBessIngress | None = None

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def prepare_multi_config(
    config: Mapping[str, Any], request: SyntheticAnnMultiRequest
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute native producers, reconcile exact inputs, and price once."""
    from analytics.contracts.ann_c_pipeline import BINDING_KEY, FIXTURE_SHA256
    from finance.cashflow_v14_fx import _fx_curve
    from finance.debt_v14 import _extract_capex_base_usd

    raw = (
        Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml"
    ).read_bytes()
    fixture = yaml.safe_load(raw)
    digest = config_sha256(config)
    if (
        type(request) is not SyntheticAnnMultiRequest
        or BINDING_KEY in config
        or sha256(raw).hexdigest() != FIXTURE_SHA256
        or request.fixture_sha256 != FIXTURE_SHA256
        or digest != config_sha256(fixture)
        or request.base_config_sha256 != digest
    ):
        raise ValueError("exact unmodified synthetic fixture required")
    budgets = request.replaced_capex_usd
    old = _extract_capex_base_usd(dict(config))
    if (
        type(budgets) is not tuple
        or len(budgets) != 5
        or any(type(v) is not int or v <= 0 for v in budgets)
        or sum(budgets) >= old
    ):
        raise ValueError("five positive non-overlapping replacement budgets required")
    out = deepcopy(dict(config))
    refs: list[dict[str, Any]] = []
    seen_lines: set[str] = set()
    seen_keys: set[tuple[str, int, str]] = set()

    def consume(receipt: Any, package: int, ledger: Ledger) -> None:
        if (
            receipt is None
            or receipt.finance_eligible is not False
            or receipt.coverage.finance_eligible is not False
        ):
            raise ValueError("synthetic-only receipt required")
        reg = receipt.prepared.register
        claims = {c.line_id: c for c in receipt.coverage.claims}
        if len(claims) != len(receipt.coverage.claims) or set(claims) != {
            line.line_id for line in reg.lines
        }:
            raise ValueError("producer coverage incomplete")
        for line in reg.lines:
            c = claims[line.line_id]
            if (
                line.package != package
                or line.ledger is not ledger
                or line.line_id in seen_lines
                or c.register_sha256 != receipt.coverage.register_sha256
                or c.line_sha256 != line_sha256(line)
                or c.amount_native != line.amount_native
                or c.currency != line.currency
            ):
                raise ValueError("duplicate or mismatched native claim")
            seen_lines.add(line.line_id)
            for cid in line.coverage_ids:
                k = (line.physical_asset_id, line.event_year, cid)
                if k in seen_keys:
                    raise ValueError("overlapping physical coverage")
                seen_keys.add(k)
        refs.append(
            {
                "package": package,
                "register_sha256": receipt.coverage.register_sha256,
                "claims": [
                    {
                        "line_id": c.line_id,
                        "line_sha256": c.line_sha256,
                        "currency": c.currency,
                        "amount_native": str(c.amount_native),
                        "consumer_id": c.consumer_id,
                    }
                    for c in receipt.coverage.claims
                ],
            }
        )

    start_fx = Decimal(str(out["fx"]["start_lkr_per_usd"]))
    if request.tower.inputs.fx.lkr_per_usd != start_fx:
        raise ValueError("tower FX mismatch")
    if request.logistics.inputs.rates.lkr_per_usd != start_fx:
        raise ValueError("logistics FX mismatch")
    outputs = (
        execute_tower_boq(request.tower),
        execute_logistics(request.logistics),
        execute_civil(request.civil),
        execute_erection(request.erection),
        execute_electrical(request.electrical),
    )
    breakdown: dict[str, float] = {"other_fixture_usd": old - sum(budgets)}
    for i, (name, r) in enumerate(
        zip(
            ("tower", "logistics", "civil", "erection", "electrical"),
            outputs,
            strict=True,
        ),
        1,
    ):
        consume(r, i, Ledger.PHYSICAL_CAPEX)
        physical: Any = getattr(r, "physical", r)
        if i in (3, 4, 5) and physical.fx_lkr_per_usd != start_fx:
            raise ValueError(f"{name} FX mismatch")
        value = float(physical.pre_levy_capex_usd)
        if (
            not isfinite(value)
            or value <= 0
            or getattr(physical, "annual_opex_usd", 0) != 0
        ):
            raise ValueError("invalid physical producer total")
        breakdown[name + "_usd"] = value
    old_opex = float(out["opex"]["usd_per_year"])
    wind_opex = old_opex
    if request.wind_service is not None:
        if (
            type(request.replaced_wind_opex_usd) is not int
            or not 0 < request.replaced_wind_opex_usd <= old_opex
        ):
            raise ValueError("explicit wind service replacement required")
        service = execute_service_opex(request.wind_service)
        consume(service, 8, Ledger.PHYSICAL_OPEX)
        assert service is not None
        if service.physical.fx_lkr_per_usd != Decimal(
            str(out["fx"]["start_lkr_per_usd"])
        ):
            raise ValueError("wind service FX mismatch")
        wind_opex = (
            old_opex - request.replaced_wind_opex_usd + service.physical.annual_opex_usd
        )
    elif request.replaced_wind_opex_usd != 0:
        raise ValueError("wind service budget without producer")
    out["opex"]["usd_per_year"] = wind_opex
    lifecycle_rows: list[dict[str, Any]] = []
    if request.bess is not None:
        b = request.bess
        if type(b) is not SyntheticBessIngress:
            raise ValueError("typed BESS ingress required")
        initial = execute_bess_boq(b.equipment)
        life = execute_lifecycle(b.lifecycle)
        service_b = execute_service_opex(b.service)
        consume(initial, 6, Ledger.PHYSICAL_CAPEX)
        consume(life, 7, Ledger.LIFECYCLE_CAPEX)
        consume(service_b, 9, Ledger.PHYSICAL_OPEX)
        assert initial is not None and life is not None and service_b is not None
        ep = b.equipment.inputs.plan
        lp = b.lifecycle.inputs.plan
        sp = b.service.inputs.plan
        es = b.equipment.inputs.schedule
        ls = b.lifecycle.inputs.schedule
        ss = b.service.inputs.schedule
        years = out["project"]["life_years"]
        fx = _fx_curve(
            out, years, period_offset=out["Financing_Terms"]["construction_periods"]
        )
        if (
            ep.asset_id != lp.asset_id
            or lp.asset_id != sp.asset_id
            or ep.owners != lp.owners
            or lp.owners != sp.owners
            or ep.owner_a_bps != lp.owner_a_bps
            or lp.owner_a_bps != sp.owner_a_bps
            or es.energy_mwh != ls.nameplate_mwh
            or ls.life_years != years
            or ls.first_operating_year != ss.event_date.year
            or ep.event_date.year != ls.first_operating_year
            or len(fx) != len(life.years)
            or any(
                not isclose(float(y.fx_lkr_per_usd), f, rel_tol=1e-12, abs_tol=1e-8)
                for y, f in zip(life.years, fx, strict=True)
            )
            or ss.fx_lkr_per_usd != Decimal(str(out["fx"]["start_lkr_per_usd"]))
            or type(b.capacity_charge_lkr_per_mw_month) is not int
            or b.capacity_charge_lkr_per_mw_month < 0
            or type(b.contract_years) is not int
            or not 1 <= b.contract_years <= years
        ):
            raise ValueError("BESS asset/owner/horizon/FX/contract mismatch")
        native = dict(initial.native_totals)
        if set(native) - {"USD", "LKR"}:
            raise ValueError("unsupported fixture currency")
        bess_usd = float(
            native.get("USD", Decimal(0))
            + native.get("LKR", Decimal(0))
            / Decimal(str(out["fx"]["start_lkr_per_usd"]))
        )
        wind_total = sum(breakdown.values())
        breakdown["bess_usd"] = bess_usd
        out["opex"]["usd_per_year"] += service_b.physical.annual_opex_usd
        events = {ev.operating_year: ev for ev in ls.events}
        aug = [
            {
                "year": y.operating_year,
                "capex_usd": float(y.native_usd),
                "restore_to_soh": float(events[y.operating_year].restore_to_soh),
            }
            for y in life.years
            if y.operating_year in events
        ]
        out["generation"] = {
            "technologies": {
                "wind": {
                    "type": "wind",
                    "capacity_mw": out["project"]["capacity_mw"],
                    "capacity_factor": out["project"]["capacity_factor_pct"] / 100,
                    "degradation_pct": out["project"]["degradation_pct"],
                    "capex_usd": wind_total,
                },
                "bess": {
                    "type": "bess",
                    "power_mw": float(es.power_mw),
                    "energy_mwh": float(es.energy_mwh),
                    "duration_h": float(es.duration_h),
                    "capex_usd": bess_usd,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": b.capacity_charge_lkr_per_mw_month,
                        "contract_years": b.contract_years,
                        "availability_factor": 1.0,
                        "dispatchable_ratio": 1.0,
                        "mdsc_fade_pct_annual": float(ls.annual_fade),
                        "mdsc_floor_soh": float(ls.floor_soh),
                        "augmentation_schedule": aug,
                    },
                },
            }
        }
        lifecycle_rows = [
            {
                "year": y.operating_year,
                "soh": y.soh,
                "capex_lkr": y.canonical_lkr,
                "revenue_lkr": (
                    b.capacity_charge_lkr_per_mw_month * float(es.power_mw) * 12 * y.soh
                    if y.operating_year <= b.contract_years
                    else 0.0
                ),
            }
            for y in life.years
        ]
    out["capex"] = {"derive_from_breakdown": True, "breakdown": breakdown}
    total = _extract_capex_base_usd(out)
    if not isclose(total, sum(breakdown.values()), rel_tol=0, abs_tol=1e-6):
        raise ValueError("canonical CAPEX mismatch")
    out["capex"]["usd_total"] = total
    schedule = config["Financing_Terms"]["construction_schedule"]
    if not isclose(sum(schedule) * 1e6, old, rel_tol=0, abs_tol=1e-6):
        raise ValueError("fixture funding mismatch")
    out["Financing_Terms"]["construction_schedule"] = [
        v * total / old for v in schedule
    ]
    binding = {
        "schema": "dutchbay.ann_c.synthetic_multi_pipeline.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "fixture_sha256": FIXTURE_SHA256,
        "base_config_sha256": digest,
        "pre_levy_capex_usd": total,
        "annual_opex_usd": out["opex"]["usd_per_year"],
        "replacement_budgets_usd": budgets,
        "producer_receipts": refs,
        "lifecycle_rows": lifecycle_rows,
    }
    out[BINDING_KEY] = deepcopy(binding)
    return out, binding
