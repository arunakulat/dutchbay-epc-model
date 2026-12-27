"""Canonical MC adapter for a pinned, non-effective nine-package fixture.

Sample native rate multipliers, not aggregate CAPEX. Rebuild source payloads,
validate derived approvals against the original closed scope, and invoke the
existing typed finance gateway. Quantize rates to one percentage point.
"""

from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from hashlib import sha256
from math import isfinite
from typing import Any, Mapping

from analytics.contracts import ann_c_bess_boq as bess
from analytics.contracts import ann_c_bess_lifecycle as lifecycle
from analytics.contracts import ann_c_civil_boq as civil
from analytics.contracts import ann_c_electrical_boq as electrical
from analytics.contracts import ann_c_erection_boq as erection
from analytics.contracts import ann_c_logistics_boq as logistics
from analytics.contracts import ann_c_service_opex as service
from analytics.contracts import ann_c_tower_boq as tower
from analytics.contracts.ann_c_cost import line_sha256, validate_ann_c_register
from analytics.contracts.ann_c_coverage import CoveragePlan
from analytics.contracts.ann_c_multi_pipeline import (
    SyntheticAnnMultiRequest,
    SyntheticBessIngress,
    prepare_multi_config,
)
from analytics.contracts.ann_c_tower_mc import _fixture
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.evaluation_v14 import merge_evaluation_overrides
from analytics.run_manifest import config_sha256

DRIVER = "ann_c_multi_mc_fixture"
FAMILIES = (
    "tower",
    "logistics",
    "civil",
    "erection",
    "electrical",
    "bess",
    "lifecycle",
    "wind_service",
    "bess_service",
)
NAMES = tuple(f"{DRIVER}.{name}" for name in FAMILIES)


@dataclass(frozen=True)
class SyntheticMultiMcPlan:
    request: SyntheticAnnMultiRequest
    bounds: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def prepare_multi_mc_base(
    config: Mapping[str, Any], plan: SyntheticMultiMcPlan
) -> dict[str, Any]:
    if (
        type(plan) is not SyntheticMultiMcPlan
        or type(plan.request) is not SyntheticAnnMultiRequest
    ):
        raise ValueError("typed synthetic multi-package MC plan required")
    r = plan.request
    if (
        type(r.bess) is not SyntheticBessIngress
        or type(r.wind_service) is not service.ServiceRequest
    ):
        raise ValueError("all nine native package requests required")
    if (
        type(plan.bounds) is not tuple
        or len(plan.bounds) != len(NAMES)
        or any(
            type(p) is not tuple
            or len(p) != 2
            or any(type(v) not in (int, float) or not isfinite(v) for v in p)
            or not 0.9 <= p[0] <= 1 <= p[1] <= 1.1
            or p[0] >= p[1]
            for p in plan.bounds
        )
    ):
        raise ValueError("explicit nominal-containing 90–110 percent bounds required")
    _, binding = prepare_multi_config(config, r)
    out = deepcopy(dict(config))
    out[DRIVER] = {
        **dict.fromkeys(FAMILIES, 1.0),
        "plan_sha256": config_sha256({"base_binding": binding, "bounds": plan.bounds}),
    }
    out["monte_carlo"] = {
        "allow_toy_fallback": False,
        "parameters": [
            {
                "name": n,
                "low": lo,
                "high": hi,
                "source": "explicit synthetic native rate multipliers",
            }
            for n, (lo, hi) in zip(NAMES, plan.bounds, strict=True)
        ],
    }
    return out


def _repin(
    req: Any,
    module: Any,
    prepare: Any,
    changes: Mapping[str, Any],
    fields: tuple[str, ...],
) -> Any:
    """Derive only changed pricing bytes, preserve the independently declared scope."""
    inputs = req.inputs
    records = {k: changes.get(k, getattr(inputs, k)) for k in fields}
    raw = {}
    hashes = {}
    for k, v in records.items():
        payload = module.fixture_payload(v)
        digest = sha256(payload).hexdigest()
        raw[digest] = payload
        hashes[k + "_sha256"] = digest
    new = replace(
        inputs, **records, plan=replace(inputs.plan, **hashes), source_bytes=raw
    )
    p = prepare(new)
    lines = {x.line_id: x for x in p.register.lines}
    tower_mode = type(req) is tower.TowerBoqRequest
    old = {next(iter(lines)): req.approval} if tower_mode else req.approvals
    if set(old) != set(lines) or {a.line_id for a in req.coverage.assignments} != set(
        lines
    ):
        raise ValueError("trial changed native population")
    approvals = {
        k: replace(
            old[k],
            approval_id=old[k].approval_id + ":synthetic-multi-mc-derivation",
            line_sha256=line_sha256(v),
            source_sha256=v.evidence.source_sha256,
        )
        for k, v in lines.items()
    }
    source = {p.source_sha256: p.source_bytes} if tower_mode else p.source_bytes
    digest = validate_ann_c_register(
        p.register, source_bytes=source, approvals=approvals
    ).manifest_sha256
    coverage = CoveragePlan(
        digest,
        tuple(
            replace(a, line_sha256=line_sha256(lines[a.line_id]))
            for a in req.coverage.assignments
        ),
    )
    if tower_mode:
        return replace(
            req, inputs=new, approval=next(iter(approvals.values())), coverage=coverage
        )
    return replace(req, inputs=new, approvals=approvals, coverage=coverage)


def _rates(r: Any, f: Decimal, key: str, field: str) -> Any:
    return replace(
        r,
        **{
            key: tuple(
                replace(e, **{field: getattr(e, field) * f}) for e in getattr(r, key)
            )
        },
    )


def project_multi_mc_trial(
    base: Mapping[str, Any], overrides: Mapping[str, Any], plan: SyntheticMultiMcPlan
) -> tuple[SyntheticAnnMultiRequest, dict[str, Any], dict[str, Any]]:
    fixture = _fixture()
    expected = prepare_multi_mc_base(fixture, plan)
    if config_sha256(base) != config_sha256(expected):
        raise ValueError("multi MC plan/base changed")
    merged = merge_evaluation_overrides(base, overrides)
    draws = tuple(merged[DRIVER][n] for n in FAMILIES)
    if any(
        type(v) not in (int, float) or not isfinite(v) or not lo <= v <= hi
        for v, (lo, hi) in zip(draws, plan.bounds, strict=True)
    ):
        raise ValueError("multi MC draw outside declared bounds")
    allowed = deepcopy(expected)
    allowed[DRIVER].update(zip(FAMILIES, draws, strict=True))
    if config_sha256(merged) != config_sha256(allowed):
        raise ValueError("unexpected synthetic multi MC override")
    with localcontext() as ctx:
        ctx.prec = 40
        factors = tuple(
            Decimal(str(v)).quantize(Decimal(".01"), rounding=ROUND_HALF_EVEN)
            for v in draws
        )
        t, log_factor, c, e, el, b, lc, ws, bs = factors
        r = plan.request
        assert r.bess is not None and r.wind_service is not None
        tr = _repin(
            r.tower,
            tower,
            tower.prepare_tower_boq,
            {
                "rate": replace(
                    r.tower.inputs.rate, rate_per_t=r.tower.inputs.rate.rate_per_t * t
                )
            },
            ("design", "rate", "fx"),
        )
        lg = _repin(
            r.logistics,
            logistics,
            logistics.prepare_logistics,
            {"rates": _rates(r.logistics.inputs.rates, log_factor, "rates", "amount")},
            ("schedule", "rates"),
        )
        ci = _repin(
            r.civil,
            civil,
            civil.prepare_civil,
            {"rates": _rates(r.civil.inputs.rates, c, "entries", "rate")},
            ("geometry", "rates"),
        )
        er = _repin(
            r.erection,
            erection,
            erection.prepare_erection,
            {"rates": _rates(r.erection.inputs.rates, e, "entries", "amount")},
            ("schedule", "crane", "rates"),
        )
        ee = _repin(
            r.electrical,
            electrical,
            electrical.prepare_electrical,
            {"rates": _rates(r.electrical.inputs.rates, el, "entries", "rate")},
            ("schedule", "rates"),
        )
        be = _repin(
            r.bess.equipment,
            bess,
            bess.prepare_bess_boq,
            {"rates": _rates(r.bess.equipment.inputs.rates, b, "entries", "rate")},
            ("schedule", "rates"),
        )
        ls = r.bess.lifecycle.inputs.schedule
        li = _repin(
            r.bess.lifecycle,
            lifecycle,
            lifecycle.prepare_lifecycle,
            {
                "schedule": replace(
                    ls,
                    events=tuple(
                        replace(ev, usd_per_mwh=ev.usd_per_mwh * lc) for ev in ls.events
                    ),
                )
            },
            ("schedule",),
        )

        def svc(req: service.ServiceRequest, f: Decimal) -> Any:
            return _repin(
                req,
                service,
                service.prepare_service_opex,
                {"schedule": _rates(req.inputs.schedule, f, "entries", "rate")},
                ("schedule",),
            )

        trial = replace(
            r,
            tower=tr,
            logistics=lg,
            civil=ci,
            erection=er,
            electrical=ee,
            wind_service=svc(r.wind_service, ws),
            bess=replace(
                r.bess, equipment=be, lifecycle=li, service=svc(r.bess.service, bs)
            ),
        )
        cfg, binding = prepare_multi_config(fixture, trial)
    return (
        trial,
        cfg,
        {
            "schema": "dutchbay.ann_c.multi_mc_trial.v1",
            "synthetic_only": True,
            "finance_eligible": False,
            "plan_sha256": expected[DRIVER]["plan_sha256"],
            "sample": dict(zip(NAMES, draws, strict=True)),
            "realized_rate_multipliers": dict(
                zip(FAMILIES, map(str, factors), strict=True)
            ),
            "producer_binding": binding,
        },
    )


def evaluate_multi_mc_trial(
    base: Mapping[str, Any],
    overrides: Mapping[str, Any],
    plan: SyntheticMultiMcPlan,
    index: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced

    trial, _, binding = project_multi_mc_trial(base, overrides, plan)
    full = run_v14_pipeline_enhanced(
        _fixture(),
        validation_mode="strict",
        enable_monitoring=False,
        ann_synthetic_request=trial,
    )
    receipt = full["ann_c_synthetic_receipt"]
    expected = binding["producer_binding"]
    if (
        any(receipt.get(k) != v for k, v in expected.items())
        or receipt["finance_eligible"] is not False
    ):
        raise ValueError("actual multi MC producer binding mismatch")
    return full, {
        **binding,
        "trial_index": index,
        "evaluated_receipt": receipt,
        "debt_usd": full["debt_result"]["debt_total"],
    }
