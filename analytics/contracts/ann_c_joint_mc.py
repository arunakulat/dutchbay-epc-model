"""Canonical MC integration for an admitted bounded all-package synthetic request.

Reuse the nine native-rate sampler. Re-execute the other six producers in
 each trial; construction funding and the SPV invoice view are derived on
 the sampled subject. Other declared inputs remain fixed, not resampled.
"""

import json
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from typing import Any, Mapping

from analytics.contracts.ann_c_bess_boq import prepare_bess_boq
from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_joint_pipeline import (
    JointFunding,
    JointSpv,
    RegisterSubject,
    SyntheticAnnJointRequest,
    execute_joint_ann,
)
from analytics.contracts.ann_c_multi_mc import (
    SyntheticMultiMcPlan,
    prepare_multi_mc_base,
    project_multi_mc_trial,
)
from analytics.contracts.ann_c_spv_preview import TransferLeg
from analytics.contracts.ann_c_tower_mc import _fixture
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_manifest import config_sha256

JOINT_DRIVER = "ann_c_joint_mc_fixture"


@dataclass(frozen=True)
class SyntheticJointMcPlan:
    """Bounded fifteen-package synthetic Monte Carlo plan and rate bounds."""

    request: SyntheticAnnJointRequest
    bounds: tuple[tuple[float, float], ...]
    accounting_stress: Any = None
    accounting_feedback: bool = False

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _digest(plan: SyntheticJointMcPlan) -> str:
    payload = asdict(plan)
    if plan.accounting_stress is None:
        payload.pop("accounting_stress")
    if plan.accounting_feedback is False:
        payload.pop("accounting_feedback")
    if plan.request.admitted_registers == ():
        payload["request"].pop("admitted_registers", None)
    return config_sha256({"joint_fixture_plan": payload})


def prepare_joint_mc_base(
    config: Mapping[str, Any], plan: SyntheticJointMcPlan
) -> dict[str, Any]:
    """Validate the authored joint template and prepare the base MC config."""
    if (
        type(plan) is not SyntheticJointMcPlan
        or type(plan.request) is not SyntheticAnnJointRequest
        or plan.request.balanced_funding_rounding is not True
        or plan.request.group_cash_scope is None
        or plan.request.broad_risk_scope is None
        or type(plan.accounting_feedback) is not bool
        or (plan.accounting_feedback and plan.accounting_stress is None)
        or JOINT_DRIVER in config
    ):
        raise ValueError(
            "joint MC requires complete broad risk, group cash and balanced funding fixture"
        )
    # Verify the original authored template, never accept merely matching hashes.
    baseline = execute_joint_ann(config, plan.request)
    if baseline["finance_eligible"] is not False or tuple(
        baseline["package_ids"]
    ) != tuple(range(1, 16)):
        raise ValueError("baseline joint execution incomplete")
    base = prepare_multi_mc_base(
        config, SyntheticMultiMcPlan(plan.request.plant, plan.bounds)
    )
    base[JOINT_DRIVER] = _digest(plan)
    return base


def derive_trial_funding(
    template: JointFunding,
    rounding: Mapping[str, Any],
    *,
    gross_cents: int,
    run_sha256: str,
) -> JointFunding:
    """Source-bound synthetic projection from verified actual raw funding.

    Original template declares scope only in sampled execution; no claim of
    independent price validation or effective financing approval is made.
    """
    f = template
    register = f.subject.register
    old = f.subject.approvals
    scope = f.scope
    parent = validate_ann_c_register(
        register, source_bytes=f.subject.source_bytes, approvals=old
    ).manifest_sha256
    if (
        parent != scope.register_sha256
        or len(scope.nonfee_capex_ids) != 1
        or len(scope.fee_ids) != 1
        or any(len(p.line_ids) != 1 for p in scope.idc_periods)
    ):
        raise ValueError("single-line funding projection template required")
    periods = rounding["period_allocation_cents"]
    fee = rounding["balanced_cents"]["fee"]
    amounts = {
        scope.nonfee_capex_ids[0]: gross_cents - fee,
        scope.fee_ids[0]: fee,
        **{p.line_ids[0]: v for p, v in zip(scope.idc_periods, periods, strict=True)},
    }
    if set(amounts) != {x.line_id for x in register.lines} or any(
        type(x) is not int or x < 0 for x in amounts.values()
    ):
        raise ValueError("trial funding population mismatch")
    raw = json.dumps(
        {
            "schema": "dutchbay.ann_c.derived_funding.v1",
            "synthetic_only": True,
            "template_sha256": parent,
            "run_config_sha256": run_sha256,
            "rounding_receipt": rounding,
            "line_amounts_cents": amounts,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    digest = sha256(raw).hexdigest()
    lines = []
    for x in register.lines:
        v = Decimal(amounts[x.line_id]) / 100
        native = (
            replace(x.native_wbs, amount=v, evidence_id=digest)
            if x.native_wbs is not None
            else None
        )
        lines.append(
            replace(
                x,
                quantity=Decimal(1),
                native_rate=v,
                amount_native=v,
                evidence=replace(x.evidence, source_sha256=digest),
                native_wbs=native,
            )
        )
    reg = replace(register, lines=tuple(lines))
    approvals = {
        x.line_id: replace(
            old[x.line_id],
            approval_id=old[x.line_id].approval_id + ":derived-joint-mc",
            line_sha256=line_sha256(x),
            source_sha256=digest,
        )
        for x in lines
    }
    subject = RegisterSubject(reg, {digest: raw}, approvals)
    new = validate_ann_c_register(
        reg, source_bytes=subject.source_bytes, approvals=approvals
    ).manifest_sha256
    return JointFunding(subject, replace(scope, register_sha256=new))


def _spv_trial(original: JointSpv, plant: Any) -> JointSpv:
    """Rebind identical sampled BESS physical lines and reimbursement topology."""
    p = prepare_bess_boq(plant.bess.equipment.inputs)
    old = original.subject.register
    lines = tuple(x for x in p.register.lines if x.line_id in original.scope.line_ids)
    if {x.line_id for x in lines} != set(original.scope.line_ids) or len(lines) != len(
        old.lines
    ):
        raise ValueError("sampled SPV line population mismatch")
    base = {x.line_id: x for x in old.lines}
    sampled = {x.line_id: x for x in lines}
    for key, x in sampled.items():
        y = base[key]
        if (
            x.event_id,
            x.physical_asset_id,
            x.component_id,
            x.currency,
            x.event_date,
            x.owner_allocations,
            x.coverage_ids,
        ) != (
            y.event_id,
            y.physical_asset_id,
            y.component_id,
            y.currency,
            y.event_date,
            y.owner_allocations,
            y.coverage_ids,
        ):
            raise ValueError("sampled SPV topology changed")
    reg = AnnCCostRegister(old.schema_version, old.expected_coverage, lines)
    approvals = {x.line_id: plant.bess.equipment.approvals[x.line_id] for x in lines}
    sources: dict[str, bytes] = {}
    for x in lines:
        if x.evidence.source_sha256 is None:
            raise ValueError("sampled native source missing")
        sources[x.evidence.source_sha256] = p.source_bytes[x.evidence.source_sha256]
    digest = validate_ann_c_register(
        reg, source_bytes=sources, approvals=approvals
    ).manifest_sha256
    bindings = []
    legs: list[TransferLeg] = []
    transfer_sources = {}
    for binding in original.bindings:
        x = sampled[binding.line_id]
        if x.amount_native is None or x.evidence.source_sha256 is None:
            raise ValueError("sampled priced invoice source required")
        amount = Fraction(x.amount_native) * 100
        if amount.denominator != 1 or amount <= 0:
            raise ValueError("exact positive sampled SPV invoice cents required")
        amount_int = amount.numerator
        inv = replace(
            binding.invoice,
            acquisition_minor=amount_int,
            source=x.evidence.source_sha256,
        )
        bindings.append(replace(binding, invoice=inv))
        from finance.project_shared_accounting import split_minor

        book = split_minor(
            amount_int, {a.project: a.accounting_weight for a in binding.allocations}
        )
        funded = split_minor(
            amount_int, {a.project: a.funding_weight for a in binding.allocations}
        )
        related = tuple(t for t in original.legs if t.event_id == inv.event_id)
        if len(related) != 2 or {t.direction for t in related} != {"in", "out"}:
            raise ValueError(
                "bounded sampled SPV requires one reciprocal reimbursement per invoice"
            )
        outgoing = next(t for t in related if t.direction == "out")
        value = book[outgoing.project] - funded[outgoing.project]
        if (
            value <= 0
            or funded[outgoing.counterparty] - book[outgoing.counterparty] != value
        ):
            raise ValueError("sampled reimbursement topology mismatch")
        raw = json.dumps(
            {
                "schema": "dutchbay.synthetic.sampled_reimbursement.v1",
                "original_transfer_sha256": outgoing.source_sha256,
                "sampled_line_sha256": line_sha256(x),
                "amount_minor": value,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        d = sha256(raw).hexdigest()
        transfer_sources[d] = raw
        legs.extend(replace(t, amount_minor=value, source_sha256=d) for t in related)
    if {x.transfer_id for x in legs} != set(original.scope.transfer_ids):
        raise ValueError("sampled transfer population mismatch")
    return replace(
        original,
        subject=RegisterSubject(reg, sources, approvals),
        scope=replace(original.scope, register_sha256=digest),
        bindings=tuple(bindings),
        legs=tuple(legs),
        transfer_source_bytes=transfer_sources,
    )


def evaluate_joint_mc_trial(
    base: Mapping[str, Any],
    overrides: Mapping[str, Any],
    plan: SyntheticJointMcPlan,
    index: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if type(plan) is not SyntheticJointMcPlan or base.get(JOINT_DRIVER) != _digest(
        plan
    ):
        raise ValueError("joint MC plan identity mismatch")
    nine = {k: v for k, v in base.items() if k != JOINT_DRIVER}
    plant, _, sample = project_multi_mc_trial(
        nine, overrides, SyntheticMultiMcPlan(plan.request.plant, plan.bounds)
    )
    request = replace(
        plan.request, plant=plant, spv=_spv_trial(plan.request.spv, plant)
    )
    joint = execute_joint_ann(_fixture(), request, _trial_parent_sha256=_digest(plan))
    group = joint["group_cash_projection"]
    receipt = {
        "schema": "dutchbay.ann_c.joint_mc_trial.v1",
        "trial_index": index,
        "plan_sha256": _digest(plan),
        "package_ids": joint["package_ids"],
        "synthetic_only": True,
        "finance_eligible": False,
        "sample": sample["sample"],
        "realized_rate_multipliers": sample["realized_rate_multipliers"],
        "input_binding_sha256": joint["input_binding_sha256"],
        "input_binding": joint["input_binding"],
        "plant_run_manifest": joint["plant_run_manifest"],
        "plant_capex_usd": joint["plant_capex_usd"],
        "plant_annual_opex_usd": joint["plant_annual_opex_usd"],
        "plant_annual_rows_sha256": joint["plant_annual_rows_sha256"],
        "funding": joint["funding"],
        "funding_rounding_receipt": joint["funding_rounding_receipt"],
        "spv": joint["spv"],
        "vat_bridge": joint.get("vat_bridge"),
        "group_project_npv_usd": group["common_rate_project_npv_usd"],
        "group_equity_npv_usd": group["common_rate_equity_npv_usd"],
        "plant_project_npv_usd": joint["plant_kpis"]["project_npv"],
    }
    if plan.accounting_stress is not None:
        from finance.ann_c_accounting_risk import stress_schedules
        from finance.ann_c_accounting_stress_books import (
            consolidated_stress_books,
            impairment_snapshot,
        )
        from finance.ann_c_lifecycle_books import lifecycle_books
        from finance.ann_c_statement_schedules import statement_schedules

        accounts = lifecycle_books(joint)
        schedules = statement_schedules(accounts)
        initial_accounts = {
            **accounts,
            "schema": "dutchbay.ann_c.accounting_fixture.v1",
            "years": accounts["years"][:3],
            "ledger_inputs": accounts["ledger_inputs"][:3],
        }
        stress = stress_schedules(initial_accounts, plan.accounting_stress)
        consolidated_stress = consolidated_stress_books(accounts, stress)
        impairment = impairment_snapshot(accounts, stress)
        receipt["accounting"] = {
            "schema": "dutchbay.ann_c.trial_accounting.v1",
            "synthetic_only": True,
            "finance_eligible": False,
            "source_binding_sha256": accounts["source_binding_sha256"],
            "ledger_sha256": config_sha256(
                {"ledger_inputs": accounts["ledger_inputs"]}
            ),
            "schedule_sha256": config_sha256(schedules),
            "stress_sha256": config_sha256(stress),
            "stress_terms_sha256": stress["terms_sha256"],
            "years": [
                {
                    "year": y["scope"]["year"],
                    "balance_sheet": y["group"]["balance_sheet"],
                    "income_statement": y["group"]["income_statement"],
                    "cashflow": c,
                    "equity": e,
                }
                for y, c, e in zip(
                    accounts["years"],
                    schedules["cashflow"],
                    schedules["equity"],
                    strict=True,
                )
            ],
            "stress": stress,
            "stress_ledger_sha256": config_sha256(
                {"ledger_inputs": consolidated_stress["ledger_inputs"]}
            ),
            "stress_schedule_sha256": config_sha256(
                consolidated_stress["statement_schedules"]
            ),
            "stress_years": [
                {
                    "year": y["scope"]["year"],
                    "balance_sheet": y["group"]["balance_sheet"],
                    "income_statement": y["group"]["income_statement"],
                    "cashflow": c,
                    "equity": e,
                }
                for y, c, e in zip(
                    consolidated_stress["years"],
                    consolidated_stress["statement_schedules"]["cashflow"],
                    consolidated_stress["statement_schedules"]["equity"],
                    strict=True,
                )
            ],
            "impairment_snapshot_sha256": config_sha256(impairment),
            "impairment_snapshot": impairment["statements"]["group"],
            "events": accounts["events"],
            "limitations": "Twenty operating years of base books; separate consolidated restoration/lease/note scenario and assessment-date impairment sensitivity. Stress effects not applied to finance KPIs or base books.",
        }
        if plan.accounting_feedback:
            from finance.ann_c_impairment_lifecycle import impairment_lifecycle
            from finance.ann_c_tax_finance_feedback import tax_finance_feedback

            impairment_full = impairment_lifecycle(accounts, stress)
            feedback = tax_finance_feedback(
                joint, accounts, consolidated_stress, stress
            )
            fb = feedback["books"]
            receipt["accounting"]["feedback"] = {
                "impairment_ledger_sha256": config_sha256(
                    {"ledger_inputs": impairment_full["ledger_inputs"]}
                ),
                "tax_ledger_sha256": config_sha256(
                    {"ledger_inputs": fb["ledger_inputs"]}
                ),
                "impairment_years": impairment_full["impairment_years"],
                "tax_years": fb["incremental_tax_rows"],
                "senior_eir": feedback["senior_eir"],
                "metrics": feedback["metrics"],
                "impairment_statements": [
                    {
                        "year": y["scope"]["year"],
                        "balance_sheet": y["group"]["balance_sheet"],
                        "income_statement": y["group"]["income_statement"],
                        "cashflow": c,
                        "equity": e,
                    }
                    for y, c, e in zip(
                        impairment_full["years"],
                        impairment_full["statement_schedules"]["cashflow"],
                        impairment_full["statement_schedules"]["equity"],
                        strict=True,
                    )
                ],
                "tax_statements": [
                    {
                        "year": y["scope"]["year"],
                        "balance_sheet": y["group"]["balance_sheet"],
                        "income_statement": y["group"]["income_statement"],
                        "cashflow": c,
                        "equity": e,
                    }
                    for y, c, e in zip(
                        fb["years"],
                        fb["statement_schedules"]["cashflow"],
                        fb["statement_schedules"]["equity"],
                        strict=True,
                    )
                ],
            }
            receipt["accounting"][
                "limitations"
            ] = "Base finance KPIs preserved; paired separate synthetic tax/contract cash NPV and combined coverage, and prospective impairment books. Not a unified actual tax/finance forecast."
    return joint, receipt
