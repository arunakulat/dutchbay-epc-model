"""Bounded synthetic ANN-C joint execution with explicit economic partitions.

Plant and transmission remain separately financed. SPV allocation is a view of
already consumed physical lines, not additional investment. Recoverable VAT may use a separately declared one-year LKR bridge.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from math import isclose
from typing import Any, Mapping

from analytics.contracts import ann_c_bess_boq as bess
from analytics.contracts import ann_c_bess_lifecycle as lifecycle
from analytics.contracts import ann_c_civil_boq as civil
from analytics.contracts import ann_c_electrical_boq as electrical
from analytics.contracts import ann_c_erection_boq as erection
from analytics.contracts import ann_c_logistics_boq as logistics
from analytics.contracts import ann_c_service_opex as service
from analytics.contracts import ann_c_tower_boq as tower
from analytics.contracts.ann_c_broad_risk import BroadRiskScope, execute_broad_risk
from analytics.contracts.ann_c_cost import (
    AnnCCostRegister,
    CostStatus,
    Ledger,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_development_cost import (
    DevelopmentRequest,
    execute_development_cost,
)
from analytics.contracts.ann_c_escalation_preview import (
    EscalationSpec,
    preview_escalation,
)
from analytics.contracts.ann_c_financing_preview import FundingScope, reconcile_funding
from analytics.contracts.ann_c_group_cash import GroupCashScope, group_cash_projection
from analytics.contracts.ann_c_import_preview import (
    ImportCostRequest,
    execute_import_cost,
)
from analytics.contracts.ann_c_multi_pipeline import (
    SyntheticAnnMultiRequest,
    prepare_multi_config,
)
from analytics.contracts.ann_c_risk_preview import RiskSpec, preview_risk
from analytics.contracts.ann_c_spv_preview import (
    InvoiceBinding,
    SpvScope,
    TransferLeg,
    preview_spv_allocation,
)
from analytics.contracts.ann_c_vat_bridge import VatBridgeTerms, execute_vat_bridge
from analytics.core.strict_validation import validate_dataclass_scalars
from analytics.run_manifest import config_sha256


@dataclass(frozen=True)
class RegisterSubject:
    """Register, source bytes, and synthetic approval bundle for one joint package."""

    register: AnnCCostRegister
    source_bytes: Mapping[str, bytes]
    approvals: Mapping[str, SyntheticApproval]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class JointTransmission:
    """Separate synthetic transmission register, terms, and annual series."""

    subject: RegisterSubject
    scope: Any
    terms: Any
    years: tuple[Any, ...]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class JointFunding:
    """Package-13 synthetic funding register and scope declaration."""

    subject: RegisterSubject
    scope: FundingScope

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class JointSpv:
    """Package-15 shared-infrastructure SPV allocation and transfer ledger inputs."""

    subject: RegisterSubject
    scope: SpvScope
    policies: tuple[Any, ...]
    bindings: tuple[InvoiceBinding, ...]
    legs: tuple[TransferLeg, ...]
    transfer_source_bytes: Mapping[str, bytes]

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


@dataclass(frozen=True)
class SyntheticAnnJointRequest:
    """Typed request bundling all fifteen bounded synthetic ANN-C packages."""

    plant: SyntheticAnnMultiRequest
    development: DevelopmentRequest
    import_cost: ImportCostRequest
    transmission: JointTransmission
    funding: JointFunding
    escalation: EscalationSpec
    risk: RiskSpec
    spv: JointSpv
    replaced_development_capex_usd: int
    replaced_development_opex_usd: int
    replaced_invoice_cif_usd: int
    contemporaneous_vat_recovery: bool
    balanced_funding_rounding: bool = False
    vat_bridge_terms: tuple[VatBridgeTerms, ...] = ()
    group_cash_scope: GroupCashScope | None = None
    broad_risk_scope: BroadRiskScope | None = None
    admitted_registers: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def _cents(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 40
        return value.quantize(Decimal(".01"), rounding=ROUND_HALF_EVEN)


def _kwargs(subject: RegisterSubject) -> dict[str, Any]:
    if type(subject) is not RegisterSubject:
        raise ValueError("exact register subject required")
    return {
        "register": subject.register,
        "source_bytes": subject.source_bytes,
        "approvals": subject.approvals,
    }


def execute_joint_ann(
    config: Mapping[str, Any],
    request: SyntheticAnnJointRequest,
    *,
    _trial_parent_sha256: str | None = None,
    allow_real_register_admission: bool = False,
) -> dict[str, Any]:
    """Execute all 15 bounded fixture packages in one invocation, no pooled NPV.

    Package 14 prices tower-only escalation and QRA on its original basis;
    package 13 uses an independently declared exact-cent funding projection.
    Package 15 must reference actual plant claims. The unpriced remainder is
    the explicitly retained synthetic fixture budget, not a complete BoQ.

    When ``request.admitted_registers`` is non-empty, each package is gated by
    ``ann_c_real_register_lane``, re-validated via ``validate_admitted_real_register``,
    and priced lines (``CostStatus.ADMITTED_REGISTER``) enter exclusively through
    ``admit_new``; unpriced ``CostStatus.HELD`` lines are excluded from ``native`` and
    disclosed in ``admitted_real_registers[].held_line_ids``.
    """
    with localcontext() as ctx:
        ctx.prec = 40
        ctx.rounding = ROUND_HALF_EVEN
        return _execute_joint_ann_impl(
            config,
            request,
            _trial_parent_sha256=_trial_parent_sha256,
            allow_real_register_admission=allow_real_register_admission,
        )


def _execute_joint_ann_impl(
    config: Mapping[str, Any],
    request: SyntheticAnnJointRequest,
    *,
    _trial_parent_sha256: str | None = None,
    allow_real_register_admission: bool = False,
) -> dict[str, Any]:
    from analytics.contracts.ann_c_pipeline import BINDING_KEY
    from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced
    from finance.debt_v14 import _extract_capex_base_usd, apply_debt_layer
    from finance.transmission_register_preview import bind_transmission_finance

    if (
        type(request) is not SyntheticAnnJointRequest
        or type(request.plant) is not SyntheticAnnMultiRequest
        or type(request.transmission) is not JointTransmission
        or type(request.funding) is not JointFunding
        or type(request.spv) is not JointSpv
    ):
        raise ValueError("exact typed joint fixture required")
    if _trial_parent_sha256 is not None and (
        type(_trial_parent_sha256) is not str
        or len(_trial_parent_sha256) != 64
        or not request.balanced_funding_rounding
    ):
        raise ValueError("explicit synthetic trial funding basis required")
    if request.plant.bess is None or request.plant.wind_service is None:
        raise ValueError("all nine plant producers required")
    cfg, plant = prepare_multi_config(config, request.plant)
    if cfg.pop(BINDING_KEY) != plant:
        raise ValueError("plant binding mismatch")
    p = request.plant
    b = p.bess
    if b is None or p.wind_service is None:
        raise ValueError("all nine plant producers required")
    prepared = (
        tower.prepare_tower_boq(p.tower.inputs),
        logistics.prepare_logistics(p.logistics.inputs),
        civil.prepare_civil(p.civil.inputs),
        erection.prepare_erection(p.erection.inputs),
        electrical.prepare_electrical(p.electrical.inputs),
        bess.prepare_bess_boq(b.equipment.inputs),
        lifecycle.prepare_lifecycle(b.lifecycle.inputs),
        service.prepare_service_opex(p.wind_service.inputs),
        service.prepare_service_opex(b.service.inputs),
    )
    native = {x.line_id: x for a in prepared for x in a.register.lines}
    claims = {
        x["line_id"]: x["line_sha256"]
        for r in plant["producer_receipts"]
        for x in r["claims"]
    }
    if len(native) != sum(len(a.register.lines) for a in prepared) or claims != {
        k: line_sha256(v) for k, v in native.items()
    }:
        raise ValueError("plant claim population mismatch")
    atoms = {
        (x.physical_asset_id, x.event_year, k)
        for x in native.values()
        for k in x.coverage_ids
    }

    def admit_new(register: AnnCCostRegister) -> None:
        for x in register.lines:
            keys = {(x.physical_asset_id, x.event_year, k) for k in x.coverage_ids}
            if x.line_id in native or atoms.intersection(keys):
                raise ValueError("overlapping physical or statutory cost population")
            native[x.line_id] = x
            atoms.update(keys)

    dev = execute_development_cost(request.development)
    imp = execute_import_cost(request.import_cost)
    if dev is None or imp is None or dev.finance_eligible or imp.finance_eligible:
        raise ValueError("synthetic development/import required")
    if imp.preview.excluded_line_ids:
        raise ValueError(
            "excluded or held import lines are not permitted in joint ANN-C"
        )
    if dev.physical.fx_lkr_per_usd != Decimal(str(cfg["fx"]["start_lkr_per_usd"])):
        raise ValueError("development FX mismatch")
    admit_new(dev.prepared.register)
    admit_new(request.import_cost.register)
    if type(request.admitted_registers) is not tuple:
        raise ValueError("admitted_registers must be a tuple")
    admitted_real_receipts: list[dict[str, Any]] = []
    if request.admitted_registers:
        from analytics.contracts.ann_c_real_register_lane import (
            assert_real_register_admission_permitted,
        )
        from analytics.contracts.ann_c_real_register_producer import (
            AdmittedRegisterPackage,
            validate_admitted_real_register,
        )

        assert_real_register_admission_permitted(
            context="execute_joint_ann",
            allow_admission_enabled=allow_real_register_admission,
            allow_bytes_admission_enabled=allow_real_register_admission,
        )
        seen_field_ids: set[str] = set()
        for pkg in request.admitted_registers:
            if (
                type(pkg) is not AdmittedRegisterPackage
                or pkg.finance_eligible is not False
                or pkg.receipt.finance_eligible is not False
            ):
                raise ValueError(
                    "exact non-finance-eligible AdmittedRegisterPackage required"
                )
            if pkg.field_id in seen_field_ids:
                raise ValueError(
                    f"duplicate admitted register field_id: {pkg.field_id}"
                )
            seen_field_ids.add(pkg.field_id)
            verified_receipt = validate_admitted_real_register(
                pkg.register,
                source_sha256=pkg.verified_source_sha256,
                field_id=pkg.field_id,
            )
            if verified_receipt != pkg.receipt:
                raise ValueError("admitted register receipt mismatch")
            priced_lines = tuple(
                line
                for line in pkg.register.lines
                if line.status is CostStatus.ADMITTED_REGISTER
            )
            if priced_lines:
                priced_reg = AnnCCostRegister(
                    schema_version=pkg.register.schema_version,
                    expected_coverage=pkg.register.expected_coverage,
                    lines=priced_lines,
                )
                admit_new(priced_reg)
            admitted_real_receipts.append(verified_receipt.to_summary_dict())
    fx = Fraction(str(cfg["fx"]["start_lkr_per_usd"]))
    gross = sum((x.result.gross_cash_lkr for x in imp.preview.rows), Fraction())
    recoverable = sum(
        (x.result.recoverable_vat_lkr for x in imp.preview.rows), Fraction()
    )
    cif = sum((x.binding.invoice.cif_lkr for x in imp.preview.rows), Fraction())
    net = gross - recoverable
    if (
        type(request.contemporaneous_vat_recovery) is not bool
        or type(request.vat_bridge_terms) is not tuple
    ):
        raise ValueError("explicit VAT recovery mode required")
    vat_bridge = None
    if request.contemporaneous_vat_recovery:
        if request.vat_bridge_terms:
            raise ValueError("duplicate VAT recovery modes")
    else:
        if not recoverable or not request.vat_bridge_terms:
            raise ValueError("delayed VAT recovery requires a complete bridge plan")
        vat_bridge = execute_vat_bridge(imp, request.vat_bridge_terms)
    if any(
        type(v) is not int or v <= 0
        for v in (
            request.replaced_development_capex_usd,
            request.replaced_development_opex_usd,
            request.replaced_invoice_cif_usd,
        )
    ):
        raise ValueError("explicit replacement budgets required")
    # Independently declared CIF budget must match the exact invoice conversion.
    if cif / fx != request.replaced_invoice_cif_usd:
        raise ValueError("CIF replacement differs from native invoice")

    def usd(value: Fraction) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 40
            return _cents(Decimal(value.numerator) / Decimal(value.denominator))

    levy = usd((net - cif) / fx)
    if levy < 0:
        raise ValueError("negative net statutory cost")
    tower_reg = prepared[0].register
    tl = tower_reg.lines[0]
    raw = {prepared[0].source_sha256: prepared[0].source_bytes}
    ap = {tl.line_id: p.tower.approval}
    if (
        request.risk.method != "qra"
        or request.escalation.currency != "USD"
        or tl.currency != "USD"
    ):
        raise ValueError("tower USD QRA and escalation required")
    esc = preview_escalation(
        tower_reg,
        source_bytes=raw,
        approvals=ap,
        asset_id=tl.physical_asset_id,
        expected_line_ids=(tl.line_id,),
        spec=request.escalation,
    )
    if tl.price_vintage_date is None or tl.price_basis_id is None:
        raise ValueError("explicit tower price basis required")
    risk = preview_risk(
        tower_reg,
        source_bytes=raw,
        approvals=ap,
        asset_id=tl.physical_asset_id,
        event_year=tl.event_year,
        price_vintage=tl.price_vintage_date,
        price_basis_id=tl.price_basis_id,
        expected_base_ids=(tl.line_id,),
        spec=request.risk,
    )
    escalation = _cents(
        Decimal(str(esc.rows[0].preview_native))
        - Decimal(str(esc.rows[0].original_native.numerator))
        / Decimal(esc.rows[0].original_native.denominator)
    )
    provision = _cents(Decimal(str(risk.canonical_contingency.contingency_usd)))
    broad_risk = None
    if request.broad_risk_scope is not None:
        # Exact typed pairs preserve original per-producer source/approval scope.
        subjects = (
            (prepared[1].register, prepared[1].source_bytes, p.logistics.approvals),
            (prepared[2].register, prepared[2].source_bytes, p.civil.approvals),
            (prepared[3].register, prepared[3].source_bytes, p.erection.approvals),
            (prepared[4].register, prepared[4].source_bytes, p.electrical.approvals),
            (prepared[5].register, prepared[5].source_bytes, b.equipment.approvals),
            (
                dev.prepared.register,
                dev.prepared.source_bytes,
                request.development.approvals,
            ),
        )
        broad_risk = execute_broad_risk(
            subjects,
            request.broad_risk_scope,
            fx_lkr_per_usd=Decimal(str(cfg["fx"]["start_lkr_per_usd"])),
            excluded_ids=(),
        )
    # No second QRA or generic levy configuration; the declared native invoice
    # and risk receipts supply the exact fixture amounts once.
    if "taxes_indirect" in cfg or "contingency" in cfg["capex"]:
        raise ValueError("duplicate tax or risk engine input")
    tx = request.transmission
    trans = bind_transmission_finance(
        **_kwargs(tx.subject),
        scope=tx.scope,
        terms=tx.terms,
        years=tx.years,
        mode="synthetic_only",
    )
    for line in tx.subject.register.lines:
        if line.line_id in tx.scope.investment_ids + tx.scope.receipt_ids and (
            line.line_id in native
            or line.physical_asset_id in {v.physical_asset_id for v in native.values()}
        ):
            raise ValueError("transmission overlaps plant scope")
    sp = request.spv
    # This is an allocation view of precisely the existing physical cost lines.
    if any(
        x.line_id not in native
        or line_sha256(x) != line_sha256(native[x.line_id])
        or x.ledger is not Ledger.PHYSICAL_CAPEX
        for x in sp.subject.register.lines
    ):
        raise ValueError("SPV invoice not an identical admitted plant line")
    spv = preview_spv_allocation(
        **_kwargs(sp.subject),
        scope=sp.scope,
        policies=sp.policies,
        bindings=sp.bindings,
        legs=sp.legs,
        transfer_source_bytes=sp.transfer_source_bytes,
    )
    if any(x.unallocated_funding_difference_minor for x in spv.project_cash):
        raise ValueError("unsettled internal funding differences")
    f = request.funding
    fmanifest = validate_ann_c_register(**_kwargs(f.subject)).manifest_sha256
    if fmanifest != f.scope.register_sha256:
        raise ValueError("funding projection mismatch")
    fmap = {x.line_id: x for x in f.subject.register.lines}
    fee = Decimal(0)
    if len(set(f.scope.fee_ids)) != len(f.scope.fee_ids):
        raise ValueError("duplicate fee scope")
    for key in f.scope.fee_ids:
        row = fmap.get(key)
        if (
            row is None
            or row.package != 13
            or row.ledger is not Ledger.FINANCING
            or row.currency != "USD"
            or row.amount_native is None
        ):
            raise ValueError("explicit USD funding fee line required")
        fee += row.amount_native
    breakdown = cfg["capex"]["breakdown"]
    old = Decimal(str(cfg["capex"]["usd_total"]))
    remaining = (
        Decimal(str(breakdown["other_fixture_usd"]))
        - request.replaced_development_capex_usd
        - request.replaced_invoice_cif_usd
    )
    if (
        remaining <= 0
        or request.replaced_development_opex_usd
        > config["opex"]["usd_per_year"] - p.replaced_wind_opex_usd
    ):
        raise ValueError("replacement exceeds retained fixture scope")
    breakdown.update(
        other_fixture_usd=float(remaining),
        development_usd=dev.physical.pre_levy_capex_usd,
        invoice_cif_usd=request.replaced_invoice_cif_usd,
        invoice_net_statutory_usd=float(levy),
        tower_escalation_usd=float(escalation),
        tower_qra_provision_usd=float(provision),
        financing_fees_usd=float(fee),
    )
    if broad_risk is not None:
        breakdown["additional_native_escalation_usd"] = float(
            broad_risk["escalation_usd"]
        )
        breakdown["additional_native_qra_usd"] = float(broad_risk["qra_usd"])
    cfg["capex"].pop("usd_total")
    total = _extract_capex_base_usd(cfg)
    cfg["capex"]["usd_total"] = total
    cfg["opex"]["usd_per_year"] += (
        dev.physical.annual_opex_usd - request.replaced_development_opex_usd
    )
    cfg["Financing_Terms"]["construction_schedule"] = [
        v * total / float(old) for v in cfg["Financing_Terms"]["construction_schedule"]
    ]
    # Declared residual, development, CIF and risk/fee allocations belong to
    # the synthetic non-BESS bucket; transmission retains its own finance.
    if broad_risk is not None:
        bess_adjustment = sum(
            (
                Decimal(x["escalation_usd"]) + Decimal(x["qra_usd"])
                for x in broad_risk["rows"]
                if x["package"] == 6
            ),
            Decimal(0),
        )
        cfg["generation"]["technologies"]["bess"]["capex_usd"] += float(bess_adjustment)
    cfg["generation"]["technologies"]["wind"]["capex_usd"] = (
        total - cfg["generation"]["technologies"]["bess"]["capex_usd"]
    )
    # Bind all input receipts to the actual evaluated config, not only the
    # derived scalar financial totals. This marker conveys no authority.
    binding = {
        "schema": "dutchbay.ann_c.joint_fixture.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "plant": plant,
        "development": {
            "register_sha256": dev.coverage.register_sha256,
            "claims": [(x.line_id, x.line_sha256) for x in dev.coverage.claims],
        },
        "imports": {
            "register_sha256": imp.coverage.register_sha256,
            "claims": [(x.line_id, x.line_sha256) for x in imp.coverage.claims],
            "gross_lkr": str(gross),
            "cif_lkr": str(cif),
            "recovery_lkr": str(recoverable),
            "net_lkr": str(net),
            "net_statutory_usd": str(levy),
            "usd_rounding_residual": str((net - cif) / fx - Fraction(levy)),
            "contemporaneous_recovery": request.contemporaneous_vat_recovery,
        },
        "transmission": asdict(trans),
        "funding_projection_sha256": fmanifest,
        "risk": {
            "register_sha256": risk.manifest_sha256,
            "line_hashes": risk.line_hashes,
            "escalation_spec": asdict(request.escalation),
            "risk_spec": asdict(request.risk),
            "escalation_usd": str(escalation),
            "qra_usd": str(provision),
        },
        "spv": asdict(spv),
        "replacement_budgets_usd": (
            request.replaced_development_capex_usd,
            request.replaced_development_opex_usd,
            request.replaced_invoice_cif_usd,
        ),
        "scope": "bounded fixture; no pooled NPV; explicit VAT recovery mode; tower QRA original basis; SPV subset of physical plant; funding USD projection",
    }
    if type(request.balanced_funding_rounding) is not bool:
        raise ValueError("explicit rounding mode required")
    if request.balanced_funding_rounding:
        binding["funding_rounding_policy"] = (
            "cumulative_idc_rounding_then_balanced_funding_v1"
        )
    if broad_risk is not None:
        binding["broad_risk"] = broad_risk
    if vat_bridge is not None:
        binding["vat_bridge"] = vat_bridge
    if request.group_cash_scope is not None:
        if type(request.group_cash_scope) is not GroupCashScope:
            raise ValueError("exact group cash scope required")
        binding["group_cash_scope"] = asdict(request.group_cash_scope)
    if _trial_parent_sha256 is not None:
        binding["trial_funding_derivation"] = {
            "parent_plan_sha256": _trial_parent_sha256,
            "template_sha256": fmanifest,
            "policy": "actual verified funding projection, not independent source approval",
        }
    if admitted_real_receipts:
        binding["admitted_real_registers"] = admitted_real_receipts
    binding["plant_capex_breakdown_usd"] = dict(breakdown)
    binding["plant_annual_opex_usd"] = cfg["opex"]["usd_per_year"]
    cfg["ann_c_joint_fixture_sha256"] = config_sha256(binding)
    result = run_v14_pipeline_enhanced(
        cfg, validation_mode="strict", enable_monitoring=False
    )
    if result["status"] != "success" or result["run_manifest"][
        "config_sha256"
    ] != config_sha256(cfg):
        raise ValueError("joint evaluated config identity mismatch")
    for a, y in zip(result["annual_rows"], plant["lifecycle_rows"], strict=True):
        if (
            a["year"] != y["year"]
            or not isclose(
                a["bess_augmentation_capex_lkr"],
                y["capex_lkr"],
                abs_tol=0.01,
                rel_tol=1e-12,
            )
            or not isclose(
                a["bess_revenue_lkr"], y["revenue_lkr"], abs_tol=0.01, rel_tol=1e-12
            )
        ):
            raise ValueError("joint lifecycle cashflow mismatch")
    core = apply_debt_layer(params=cfg, annual_rows=result["annual_rows"])
    rounded_plan = result["debt_result"]
    rounding_receipt = None
    if request.balanced_funding_rounding:
        from analytics.contracts.ann_c_funding_rounding import balanced_funding_view

        core, rounded_plan, rounding_receipt = balanced_funding_view(
            core,
            rounded_plan,
            gross_cents=int(_cents(Decimal(str(total))) * 100),
            fee_cents=int(_cents(fee) * 100),
        )
    if _trial_parent_sha256 is not None:
        from analytics.contracts.ann_c_joint_mc import derive_trial_funding

        if rounding_receipt is None:
            raise ValueError("trial funding rounding receipt required")
        f = derive_trial_funding(
            f,
            rounding_receipt,
            gross_cents=int(_cents(Decimal(str(total))) * 100),
            run_sha256=result["run_manifest"]["config_sha256"],
        )
    funding = reconcile_funding(
        **_kwargs(f.subject),
        scope=f.scope,
        debt_layer=core,
        debt_result=rounded_plan,
    )
    if funding.gross_capex_cents != int(_cents(Decimal(str(total))) * 100):
        raise ValueError("joint funding amount mismatch")
    joint_result = {
        "schema": "dutchbay.ann_c.joint_execution.v1",
        "synthetic_only": True,
        "finance_eligible": False,
        "package_ids": tuple(range(1, 16)),
        "input_binding": binding,
        "input_binding_sha256": cfg["ann_c_joint_fixture_sha256"],
        "plant_run_manifest": result["run_manifest"],
        "plant_capex_usd": total,
        "plant_annual_opex_usd": cfg["opex"]["usd_per_year"],
        "plant_kpis": result["kpis"],
        "plant_annual_rows": result["annual_rows"],
        "plant_debt_result": result["debt_result"],
        "plant_equity_distribution": result["equity_distribution"],
        "plant_scenario_result": result["scenario_result"],
        **({"vat_bridge": vat_bridge} if vat_bridge is not None else {}),
        "plant_annual_rows_sha256": config_sha256({"rows": result["annual_rows"]}),
        "plant_kpis_sha256": config_sha256({"kpis": result["kpis"]}),
        "plant_debt_result_sha256": config_sha256({"debt": result["debt_result"]}),
        "funding": asdict(funding),
        **(
            {"funding_rounding_receipt": rounding_receipt}
            if rounding_receipt is not None
            else {}
        ),
        "transmission_finance": asdict(trans.finance),
        "spv": asdict(spv),
        "group_npv": None,
        **(
            {"admitted_real_registers": admitted_real_receipts}
            if admitted_real_receipts
            else {}
        ),
        "limitations": "Separate transmission timeline and SPV subset; not full group financial statements or all-package MC. Optional VAT bridge is a separate LKR facility, not in senior DSCR or plant NPV.",
    }

    if request.group_cash_scope is not None:
        joint_result["group_cash_projection"] = group_cash_projection(
            joint_result, request.group_cash_scope
        )
    return joint_result
