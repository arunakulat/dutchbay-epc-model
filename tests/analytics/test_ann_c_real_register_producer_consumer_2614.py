"""Tests for RW2-10 Stages 3 & 4 real cost-register producer/consumer lane (#2614).

Covers fail-closed defaults, synthetic digest invariance, an independent exact-Fraction
oracle with perturbation responsiveness (TEST-01), end-to-end intake -> plan ->
execute_joint_ann (admit_new) wiring, and hostile/adverse rejection controls.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.contracts import ann_c_real_register_lane as lane_mod
from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Incoterm,
    Ledger,
    QuantityUnit,
    validate_ann_c_register,
)
from analytics.contracts.ann_c_intake_register_bytes import (
    IntakeRegisterByteError,
    pending_register_evidence_fields,
    verify_register_bytes_for_record,
)
from analytics.contracts.ann_c_joint_mc import _digest
from analytics.contracts.ann_c_joint_pipeline import execute_joint_ann
from analytics.contracts.ann_c_real_register_lane import (
    SCHEMA,
    RealRegisterLaneError,
    assert_real_register_admission_permitted,
    assert_register_bytes_admission_permitted,
    load_real_register_lane,
)
from analytics.contracts.ann_c_real_register_producer import (
    ADMITTED_REGISTER_SCHEMA,
    AdmittedRegisterPackage,
    RealRegisterProducerError,
    _build_register_from_payload,
    _parse_allocations,
    _parse_date,
    _parse_decimal,
    _parse_enum,
    _parse_str_tuple,
    ingest_admitted_cost_registers_from_record,
    validate_admitted_real_register,
)
from analytics.run_intake import (
    IntakeNotWiredError,
    apply_intake_to_plan,
    build_intake_record,
    load_intake_catalog,
    synthetic_submission,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case as _joint_mc_case_untyped
from wind_resource.hub_height_engineering import AssetScope


def _joint_mc_case() -> tuple[dict[str, Any], Any]:
    return _joint_mc_case_untyped()  # type: ignore[no-untyped-call,no-any-return]


def _set_answer(sub: dict[str, Any], field_id: str, status: str, value: Any) -> None:
    sub["answers"][field_id] = {"status": status, "value": value}


def _enable_tmp_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    admission: bool = True,
    bytes_admission: bool = True,
) -> Path:
    lane_yaml = tmp_path / "lane.yaml"
    lane_yaml.write_text(
        yaml.safe_dump(
            {
                "schema": SCHEMA,
                "admission_enabled": admission,
                "bytes_admission_enabled": bytes_admission,
                "stages": [
                    "lane_reservation",
                    "intake_bytes_admission",
                    "producer_reconciliation",
                    "joint_consumer_wiring",
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(lane_mod, "LANE_CONFIG_PATH", lane_yaml)
    lane_mod.committed_real_register_lane.cache_clear()
    return lane_yaml


def _sample_line_dict(
    *,
    line_id: str,
    ledger: str = "physical_capex",
    status: str = "admitted_register",
    asset_id: str = "ext_substation_bay_1",
    component_id: str = "bay_steel",
    event_id: str = "evt_ext_1",
    event_year: int = 2031,
    coverage_id: str = "ext_cov_capex",
    quantity: str | int | None = "2",
    native_rate: str | int | None = "12500.50",
    currency: str | None = "USD",
    amount_native: str | int | None = "25001.00",
    incoterm: str = "DDP",
    named_place: str | None = "Colombo",
    edition: str | None = "2020",
    ev_date: str | None = "2031-01-15",
    ev_locator: str | None = "invoice-row-1",
    owners: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "line_id": line_id,
        "package": 4,
        "status": status,
        "ledger": ledger,
        "physical_asset_id": asset_id,
        "asset_scope": AssetScope.TURBINE.value,
        "component_id": component_id,
        "event_id": event_id,
        "event_year": event_year,
        "event_date": f"{event_year}-03-01" if status != "held" else None,
        "coverage_ids": [coverage_id],
        "quantity": quantity,
        "quantity_unit": "lot" if quantity is not None else None,
        "native_rate": native_rate,
        "rate_unit": "lot" if native_rate is not None else None,
        "currency": currency,
        "amount_native": amount_native,
        "price_vintage_date": "2031-01-01" if status != "held" else None,
        "price_basis_id": "PB-EXT-2031" if status != "held" else None,
        "evidence_locator": ev_locator,
        "evidence_source_date": ev_date,
        "incoterm": incoterm,
        "incoterm_named_place": named_place,
        "incoterm_edition": edition,
        "exclusions": [],
        "adjustment_basis_id": "ADJ-NONE" if status != "held" else None,
        "uncertainty_basis_id": "UNC-EXT-1" if status != "held" else None,
        "owner_allocations": (
            owners
            if owners is not None
            else (
                [{"owner": "spv_a", "share": "0.6"}, {"owner": "spv_b", "share": "0.4"}]
                if status != "held"
                else []
            )
        ),
    }


def _sample_payload(
    *, capex_qty: str = "2", capex_rate: str = "12500.50", capex_amt: str = "25001.00"
) -> dict[str, Any]:
    lines = [
        _sample_line_dict(
            line_id="ext_capex_usd_1",
            ledger="physical_capex",
            asset_id="ext_substation_bay_1",
            component_id="bay_steel",
            event_id="evt_capex_1",
            event_year=2031,
            coverage_id="ext_cov_capex",
            quantity=capex_qty,
            native_rate=capex_rate,
            currency="USD",
            amount_native=capex_amt,
        ),
        _sample_line_dict(
            line_id="ext_opex_lkr_1",
            ledger="physical_opex",
            asset_id="ext_substation_bay_1",
            component_id="bay_maint",
            event_id="evt_opex_1",
            event_year=2032,
            coverage_id="ext_cov_opex",
            quantity="3",
            native_rate="150000",
            currency="LKR",
            amount_native="450000",
            incoterm="not_applicable",
            named_place=None,
            edition=None,
        ),
        _sample_line_dict(
            line_id="ext_stat_lkr_1",
            ledger="statutory",
            asset_id="ext_substation_bay_1",
            component_id="bay_stamp",
            event_id="evt_stat_1",
            event_year=2031,
            coverage_id="ext_cov_stat",
            quantity="1",
            native_rate="75000",
            currency="LKR",
            amount_native="75000",
            incoterm="not_applicable",
            named_place=None,
            edition=None,
        ),
        _sample_line_dict(
            line_id="ext_held_missing_1",
            ledger="physical_capex",
            status="held",
            asset_id="ext_substation_bay_1",
            component_id="bay_relay",
            event_id="evt_held_1",
            event_year=2031,
            coverage_id="ext_cov_held",
            quantity=None,
            native_rate=None,
            currency=None,
            amount_native=None,
            incoterm="undeclared",
            named_place=None,
            edition=None,
            ev_date=None,
            ev_locator=None,
        ),
    ]
    return {
        "schema": ADMITTED_REGISTER_SCHEMA,
        "expected_coverage": [
            {
                "physical_asset_id": row["physical_asset_id"],
                "event_year": row["event_year"],
                "coverage_id": row["coverage_ids"][0],
            }
            for row in lines
        ],
        "lines": lines,
    }


def _write_register_and_record(
    tmp_path: Path,
    payload: dict[str, Any],
    *,
    filename: str = "ext_reg.yaml",
    field_id: str = "cost_packages.tower",
    as_json: bool = False,
    override_sha256: str | None = None,
) -> tuple[Path, str, dict[str, Any]]:
    path = tmp_path / filename
    if as_json:
        raw = json.dumps(payload, indent=2).encode("utf-8")
    else:
        raw = yaml.safe_dump(payload, sort_keys=False).encode("utf-8")
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    cat = load_intake_catalog()
    sub = synthetic_submission(cat)
    _set_answer(
        sub,
        field_id,
        "provided",
        {"path": str(path), "sha256": override_sha256 or sha},
    )
    return path, sha, build_intake_record(sub, catalog=cat)


def test_default_off_fail_closed_and_synthetic_digest_invariance(
    tmp_path: Path,
) -> None:
    lane_mod.committed_real_register_lane.cache_clear()
    cfg, plan = _joint_mc_case()
    cat = load_intake_catalog()
    synth_rec = build_intake_record(synthetic_submission(cat), catalog=cat)
    plan_unchanged = apply_intake_to_plan(plan, synth_rec)
    assert plan_unchanged == plan
    assert _digest(plan_unchanged) == _digest(plan)

    # Confirm empty admitted_registers leaves legacy digest unchanged.
    raw_legacy = _digest(plan)
    assert raw_legacy == _digest(
        replace(plan, request=replace(plan.request, admitted_registers=()))
    )
    joint_synth = execute_joint_ann(cfg, plan.request)
    assert "admitted_real_registers" not in joint_synth
    assert joint_synth["finance_eligible"] is False

    # Committed config keeps producer, intake apply, and joint admission fail-closed.
    _, _, record = _write_register_and_record(tmp_path, _sample_payload())
    with pytest.raises(RealRegisterLaneError, match="not enabled"):
        ingest_admitted_cost_registers_from_record(record)
    with pytest.raises(IntakeNotWiredError, match="cost_packages.tower"):
        apply_intake_to_plan(plan, record)
    with pytest.raises(RealRegisterLaneError, match="not enabled"):
        assert_real_register_admission_permitted(
            context="test", allow_admission_enabled=False
        )

    # Distinct ADMITTED_REGISTER status stays refused by synthetic A01 validation.
    raw = b"admitted-src"
    sha = hashlib.sha256(raw).hexdigest()
    admitted_line = AnnCCostLine(
        line_id="ext_a01_check",
        package=4,
        status=CostStatus.ADMITTED_REGISTER,
        ledger=Ledger.STATUTORY,
        physical_asset_id="ext_a",
        asset_scope=AssetScope.TURBINE,
        component_id="comp",
        event_id="evt",
        event_year=2031,
        event_date=date(2031, 1, 1),
        coverage_ids=("cov",),
        quantity=Decimal("1"),
        quantity_unit=QuantityUnit.LOT,
        native_rate=Decimal("10"),
        rate_unit=QuantityUnit.LOT,
        currency="USD",
        amount_native=Decimal("10"),
        price_vintage_date=date(2031, 1, 1),
        price_basis_id="PB",
        evidence=EvidenceRef(
            EvidenceKind.ADMITTED_REGISTER, sha, date(2031, 1, 1), "r1"
        ),
        incoterm=Incoterm.NOT_APPLICABLE,
        incoterm_named_place=None,
        incoterm_edition=None,
        exclusions=(),
        adjustment_basis_id="ADJ",
        uncertainty_basis_id="UNC",
        owner_allocations=(("spv_a", Decimal("1")),),
    )
    reg = AnnCCostRegister(
        SCHEMA_VERSION,
        (CoverageKey("ext_a", 2031, "cov"),),
        (admitted_line,),
    )
    with pytest.raises(ValueError, match="actual/unadmitted"):
        validate_ann_c_register(reg, source_bytes={sha: raw}, approvals={})

    # C1-D-01 / A2627-01: mixed ADMITTED_REGISTER status or evidence refused in A01.
    relabel_status_line = replace(
        admitted_line,
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, sha, date(2031, 1, 1), "r1"),
    )
    relabel_status_reg = AnnCCostRegister(
        SCHEMA_VERSION,
        (CoverageKey("ext_a", 2031, "cov"),),
        (relabel_status_line,),
    )
    with pytest.raises(ValueError, match="actual/unadmitted status or evidence"):
        validate_ann_c_register(
            relabel_status_reg, source_bytes={sha: raw}, approvals={}
        )

    held_admitted_line = replace(
        admitted_line,
        status=CostStatus.HELD,
        amount_native=None,
        native_wbs=None,
    )
    held_admitted_reg = AnnCCostRegister(
        SCHEMA_VERSION,
        (CoverageKey("ext_a", 2031, "cov"),),
        (held_admitted_line,),
    )
    with pytest.raises(ValueError, match="held line with admitted_register evidence"):
        validate_ann_c_register(
            held_admitted_reg, source_bytes={sha: raw}, approvals={}
        )


def test_independent_fraction_oracle_responsiveness_and_end_to_end_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_tmp_lane(tmp_path, monkeypatch, admission=True, bytes_admission=True)
    cfg, plan = _joint_mc_case()

    # Independent exact-Fraction oracle over priced lines (HELD excluded).
    payload = _sample_payload(
        capex_qty="2", capex_rate="12500.50", capex_amt="25001.00"
    )
    oracle_totals = {
        (Ledger.PHYSICAL_CAPEX, "USD"): Fraction(2) * Fraction("12500.50"),
        (Ledger.PHYSICAL_OPEX, "LKR"): Fraction(3) * Fraction(150000),
        (Ledger.STATUTORY, "LKR"): Fraction(1) * Fraction(75000),
    }

    _, sha, record = _write_register_and_record(
        tmp_path, payload, filename="ext_reg.json", as_json=True
    )
    plan2 = apply_intake_to_plan(
        plan,
        record,
        allow_real_register_admission=True,
        allow_bytes_admission_enabled=True,
    )
    assert len(plan2.request.admitted_registers) == 1
    pkg = plan2.request.admitted_registers[0]
    assert type(pkg) is AdmittedRegisterPackage
    assert pkg.finance_eligible is False
    assert pkg.verified_source_sha256 == sha
    assert (
        dict(
            ((ledger, ccy), amt)
            for ledger, ccy, amt in pkg.receipt.native_cost_by_ledger_currency
        )
        == oracle_totals
    )
    assert pkg.receipt.admitted_line_ids == (
        "ext_capex_usd_1",
        "ext_opex_lkr_1",
        "ext_stat_lkr_1",
    )
    assert pkg.receipt.held_line_ids == ("ext_held_missing_1",)
    assert _digest(plan2) != _digest(plan)

    # End-to-end joint execution refuses when override flag is omitted.
    with pytest.raises(RealRegisterLaneError, match="repository policy"):
        execute_joint_ann(cfg, plan2.request)

    # End-to-end joint execution admits priced non-overlapping lines via admit_new.
    base_joint = execute_joint_ann(cfg, plan.request)
    base_empty_joint = execute_joint_ann(
        cfg, replace(plan.request, admitted_registers=())
    )
    assert (
        base_empty_joint["input_binding_sha256"] == base_joint["input_binding_sha256"]
    )
    assert (
        base_empty_joint["plant_run_manifest"]["config_sha256"]
        == base_joint["plant_run_manifest"]["config_sha256"]
    )
    joint = execute_joint_ann(cfg, plan2.request, allow_real_register_admission=True)
    assert joint["input_binding_sha256"] != base_joint["input_binding_sha256"]
    assert (
        joint["plant_run_manifest"]["config_sha256"]
        != base_joint["plant_run_manifest"]["config_sha256"]
    )
    assert (
        joint["input_binding"]["admitted_real_registers"]
        == joint["admitted_real_registers"]
    )
    assert joint["finance_eligible"] is False
    assert len(joint["admitted_real_registers"]) == 1
    summary = joint["admitted_real_registers"][0]
    assert summary["field_id"] == "cost_packages.tower"
    assert summary["verified_source_sha256"] == sha
    assert summary["held_line_ids"] == ["ext_held_missing_1"]
    assert summary["finance_eligible"] is False
    assert summary["native_cost_by_ledger_currency"] == [
        {"ledger": "physical_capex", "currency": "USD", "amount_exact": "25001"},
        {"ledger": "physical_opex", "currency": "LKR", "amount_exact": "450000"},
        {"ledger": "statutory", "currency": "LKR", "amount_exact": "75000"},
    ]

    # Responsiveness guard (TEST-01): perturbing quantity moves exact oracle total and hashes.
    payload_hi = _sample_payload(
        capex_qty="5", capex_rate="12500.50", capex_amt="62502.50"
    )
    _, _, rec_hi = _write_register_and_record(
        tmp_path, payload_hi, filename="ext_reg_hi.yaml"
    )
    pkgs_hi = ingest_admitted_cost_registers_from_record(
        rec_hi, allow_admission_enabled=True, allow_bytes_admission_enabled=True
    )
    hi_capex = dict(
        ((ledger, ccy), amt)
        for ledger, ccy, amt in pkgs_hi[0].receipt.native_cost_by_ledger_currency
    )[(Ledger.PHYSICAL_CAPEX, "USD")]
    assert hi_capex == Fraction(5) * Fraction("12500.50")
    assert hi_capex > oracle_totals[(Ledger.PHYSICAL_CAPEX, "USD")]
    joint_hi = execute_joint_ann(
        cfg,
        replace(plan.request, admitted_registers=pkgs_hi),
        allow_real_register_admission=True,
    )
    assert joint_hi["input_binding_sha256"] != joint["input_binding_sha256"]
    assert (
        joint_hi["plant_run_manifest"]["config_sha256"]
        != joint["plant_run_manifest"]["config_sha256"]
    )

    # Non-admitted-only HELD register executes cleanly with zero priced lines admitted.
    held_only = {
        "schema": ADMITTED_REGISTER_SCHEMA,
        "expected_coverage": [
            {
                "physical_asset_id": "ext_h",
                "event_year": 2031,
                "coverage_id": "ext_h_cov",
            }
        ],
        "lines": [
            _sample_line_dict(
                line_id="ext_only_held",
                status="held",
                asset_id="ext_h",
                coverage_id="ext_h_cov",
                quantity=None,
                native_rate=None,
                currency=None,
                amount_native=None,
                incoterm="undeclared",
                named_place=None,
                edition=None,
                ev_date="2031-01-10",
                ev_locator="pending-quote",
            )
        ],
    }
    _, _, held_rec = _write_register_and_record(
        tmp_path, held_only, filename="held_only.yaml"
    )
    held_plan = apply_intake_to_plan(
        plan,
        held_rec,
        allow_real_register_admission=True,
        allow_bytes_admission_enabled=True,
    )
    held_res = execute_joint_ann(
        cfg, held_plan.request, allow_real_register_admission=True
    )
    assert held_res["admitted_real_registers"][0]["admitted_line_ids"] == []
    assert held_res["admitted_real_registers"][0]["held_line_ids"] == ["ext_only_held"]
    assert held_res["input_binding_sha256"] != base_joint["input_binding_sha256"]
    assert (
        held_res["plant_run_manifest"]["config_sha256"]
        != base_joint["plant_run_manifest"]["config_sha256"]
    )

    # Lane dual-flag separation: admission=False still refuses even with override.
    _enable_tmp_lane(tmp_path, monkeypatch, admission=False, bytes_admission=True)
    with pytest.raises(RealRegisterLaneError, match="not enabled"):
        execute_joint_ann(cfg, plan2.request, allow_real_register_admission=True)
    with pytest.raises(RealRegisterLaneError, match="repository policy"):
        assert_register_bytes_admission_permitted(
            context="test", allow_bytes_admission_enabled=False
        )
    lane_mod.committed_real_register_lane.cache_clear()


def test_hostile_controls_overlap_synthetic_relabel_tamper_and_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_tmp_lane(tmp_path, monkeypatch, admission=True, bytes_admission=True)
    cfg, plan = _joint_mc_case()

    # 1. Overlap with existing plant/dev/import line_id AND atom tuple -> admit_new refuses.
    existing_line = plan.request.import_cost.register.lines[0]
    overlap_payload = _sample_payload()
    overlap_payload["lines"][0]["line_id"] = existing_line.line_id
    _, _, overlap_rec = _write_register_and_record(
        tmp_path, overlap_payload, filename="overlap.yaml"
    )
    overlap_plan = apply_intake_to_plan(
        plan,
        overlap_rec,
        allow_real_register_admission=True,
        allow_bytes_admission_enabled=True,
    )
    with pytest.raises(
        ValueError, match="overlapping physical or statutory cost population"
    ):
        execute_joint_ann(cfg, overlap_plan.request, allow_real_register_admission=True)
    atom_overlap_payload = _sample_payload()
    atom_overlap_payload["lines"][0][
        "physical_asset_id"
    ] = existing_line.physical_asset_id
    atom_overlap_payload["lines"][0]["event_year"] = existing_line.event_year
    atom_overlap_payload["lines"][0]["event_date"] = f"{existing_line.event_year}-03-01"
    atom_overlap_payload["lines"][0]["coverage_ids"] = [existing_line.coverage_ids[0]]
    atom_overlap_payload["expected_coverage"][0] = {
        "physical_asset_id": existing_line.physical_asset_id,
        "event_year": existing_line.event_year,
        "coverage_id": existing_line.coverage_ids[0],
    }
    _, _, atom_rec = _write_register_and_record(
        tmp_path, atom_overlap_payload, filename="atom_overlap.yaml"
    )
    atom_plan = apply_intake_to_plan(
        plan,
        atom_rec,
        allow_real_register_admission=True,
        allow_bytes_admission_enabled=True,
    )
    with pytest.raises(
        ValueError, match="overlapping physical or statutory cost population"
    ):
        execute_joint_ann(cfg, atom_plan.request, allow_real_register_admission=True)

    # 2. Duplicate field_id or tampered receipt or synthetic line smuggled in.
    _, sha, valid_rec = _write_register_and_record(
        tmp_path, _sample_payload(), filename="valid.yaml"
    )
    valid_pkg = ingest_admitted_cost_registers_from_record(
        valid_rec, allow_admission_enabled=True, allow_bytes_admission_enabled=True
    )[0]
    with pytest.raises(ValueError, match="duplicate admitted register field_id"):
        execute_joint_ann(
            cfg,
            replace(plan.request, admitted_registers=(valid_pkg, valid_pkg)),
            allow_real_register_admission=True,
        )
    with pytest.raises(ValueError, match="admitted_registers must be a tuple"):
        execute_joint_ann(
            cfg,
            replace(plan.request, admitted_registers=[valid_pkg]),
            allow_real_register_admission=True,
        )
    with pytest.raises(ValueError, match="exact non-finance-eligible"):
        execute_joint_ann(
            cfg,
            replace(plan.request, admitted_registers=("bogus",)),
            allow_real_register_admission=True,
        )
    bad_receipt = replace(valid_pkg.receipt, admitted_line_ids=("wrong",))
    with pytest.raises(ValueError, match="receipt mismatch"):
        execute_joint_ann(
            cfg,
            replace(
                plan.request,
                admitted_registers=(replace(valid_pkg, receipt=bad_receipt),),
            ),
            allow_real_register_admission=True,
        )

    synth_line = replace(
        valid_pkg.register.lines[0],
        status=CostStatus.SYNTHETIC,
        evidence=EvidenceRef(EvidenceKind.SYNTHETIC, sha, date(2031, 1, 15), "row"),
    )
    synth_reg = replace(
        valid_pkg.register, lines=(synth_line,) + valid_pkg.register.lines[1:]
    )
    with pytest.raises(RealRegisterProducerError, match="synthetic line"):
        validate_admitted_real_register(synth_reg, source_sha256=sha)

    # 3. Mixed deferred scalar + register answer always raises IntakeNotWiredError.
    cat = load_intake_catalog()
    sub = synthetic_submission(cat)
    target_path = tmp_path / "mixed.yaml"
    raw = yaml.safe_dump(_sample_payload()).encode("utf-8")
    target_path.write_bytes(raw)
    _set_answer(
        sub,
        "cost_packages.tower",
        "provided",
        {"path": str(target_path), "sha256": hashlib.sha256(raw).hexdigest()},
    )
    _set_answer(sub, "group_cash.valuation_year", "provided", 2031)
    mixed_rec = build_intake_record(sub, catalog=cat)
    with pytest.raises(IntakeNotWiredError, match="group_cash.valuation_year"):
        apply_intake_to_plan(
            plan,
            mixed_rec,
            allow_real_register_admission=True,
            allow_bytes_admission_enabled=True,
        )

    # 4. Symlink, directory, non-existent, bad format, duplicate keys, float, share, qty*rate.
    real_file = tmp_path / "real.yaml"
    real_file.write_bytes(raw)
    sym_file = tmp_path / "sym.yaml"
    sym_file.symlink_to(real_file)
    sub_sym = synthetic_submission(cat)
    _set_answer(
        sub_sym,
        "cost_packages.tower",
        "provided",
        {"path": str(sym_file), "sha256": hashlib.sha256(raw).hexdigest()},
    )
    with pytest.raises(IntakeRegisterByteError, match="symlink"):
        verify_register_bytes_for_record(
            build_intake_record(sub_sym, catalog=cat),
            allow_bytes_admission_enabled=True,
            allow_admission_enabled=True,
        )
    sub_dir = synthetic_submission(cat)
    _set_answer(
        sub_dir,
        "cost_packages.tower",
        "provided",
        {"path": str(tmp_path), "sha256": "a" * 64},
    )
    with pytest.raises(IntakeRegisterByteError, match="not a regular file"):
        verify_register_bytes_for_record(
            build_intake_record(sub_dir, catalog=cat),
            allow_bytes_admission_enabled=True,
            allow_admission_enabled=True,
        )
    sub_miss = synthetic_submission(cat)
    _set_answer(
        sub_miss,
        "cost_packages.tower",
        "provided",
        {"path": str(tmp_path / "missing.yaml"), "sha256": "a" * 64},
    )
    with pytest.raises(IntakeRegisterByteError, match="cannot be opened"):
        verify_register_bytes_for_record(
            build_intake_record(sub_miss, catalog=cat),
            allow_bytes_admission_enabled=True,
            allow_admission_enabled=True,
        )

    # A2627-02: POSIX FIFO must fail closed immediately without blocking (O_NONBLOCK).
    import os

    from analytics.contracts import ann_c_intake_register_bytes as bytes_mod

    if hasattr(os, "mkfifo"):
        fifo_path = tmp_path / "reg.fifo"
        os.mkfifo(fifo_path)
        sub_fifo = synthetic_submission(cat)
        _set_answer(
            sub_fifo,
            "cost_packages.tower",
            "provided",
            {"path": str(fifo_path), "sha256": "a" * 64},
        )
        with pytest.raises(IntakeRegisterByteError, match="not a regular file"):
            verify_register_bytes_for_record(
                build_intake_record(sub_fifo, catalog=cat),
                allow_bytes_admission_enabled=True,
                allow_admission_enabled=True,
            )
    with pytest.raises(IntakeRegisterByteError, match="registers_pending_admission"):
        pending_register_evidence_fields(
            {"summary": {"registers_pending_admission": "cost_packages.tower"}}, cat
        )
    monkeypatch.setattr(bytes_mod, "_MAX_REGISTER_BYTES", 8)
    sub_big = synthetic_submission(cat)
    _set_answer(
        sub_big,
        "cost_packages.tower",
        "provided",
        {"path": str(real_file), "sha256": hashlib.sha256(raw).hexdigest()},
    )
    with pytest.raises(IntakeRegisterByteError, match="size cap"):
        verify_register_bytes_for_record(
            build_intake_record(sub_big, catalog=cat),
            allow_bytes_admission_enabled=True,
            allow_admission_enabled=True,
        )
    monkeypatch.undo()
    _enable_tmp_lane(tmp_path, monkeypatch, admission=True, bytes_admission=True)

    # Unsupported extension, duplicate/unhashable YAML keys, JSON NaN/Infinity, invalid UTF-8.
    for fname, data, err_match in [
        ("reg.txt", raw, "unsupported register format"),
        ("bad_utf8.yaml", b"\xff\xfe", "invalid UTF-8"),
        ("dup.yaml", b"schema: a\nschema: b\n", "duplicate YAML key"),
        ("unhash.yaml", b"{[1]: bad}\n", "YAML"),
        ("dup.json", b'{"a": 1, "a": 2}', "duplicate JSON key"),
        ("nan.json", b'{"x": NaN}', "non-standard JSON constant"),
        ("inf.json", b'{"x": Infinity}', "non-standard JSON constant"),
        ("bad.json", b"{not json", "invalid JSON"),
        ("list.json", b"[]", "mapping"),
    ]:
        fpath = tmp_path / fname
        fpath.write_bytes(data)
        fsha = hashlib.sha256(data).hexdigest()
        s = synthetic_submission(cat)
        _set_answer(
            s, "cost_packages.tower", "provided", {"path": str(fpath), "sha256": fsha}
        )
        with pytest.raises(RealRegisterProducerError, match=err_match):
            ingest_admitted_cost_registers_from_record(
                build_intake_record(s, catalog=cat),
                allow_admission_enabled=True,
                allow_bytes_admission_enabled=True,
            )

    # Semantic rejections: float, wrong math, bad owner share, synthetic status, coverage mismatch.
    bad_float = copy.deepcopy(_sample_payload())
    bad_float["lines"][0]["native_rate"] = 12500.5
    bad_math = copy.deepcopy(_sample_payload())
    bad_math["lines"][0]["amount_native"] = "999.00"
    bad_share = copy.deepcopy(_sample_payload())
    bad_share["lines"][0]["owner_allocations"] = [{"owner": "spv_a", "share": "0.5"}]
    bad_status = copy.deepcopy(_sample_payload())
    bad_status["lines"][0]["status"] = "synthetic"
    bad_cov = copy.deepcopy(_sample_payload())
    bad_cov["expected_coverage"].append(
        {"physical_asset_id": "x", "event_year": 2031, "coverage_id": "missing_cov"}
    )
    bad_held = copy.deepcopy(_sample_payload())
    bad_held["lines"][3]["amount_native"] = "10"
    bad_unknown = copy.deepcopy(_sample_payload())
    bad_unknown["extra"] = 1
    bad_schema = copy.deepcopy(_sample_payload())
    bad_schema["schema"] = "wrong"
    bad_date = copy.deepcopy(_sample_payload())
    bad_date["lines"][0]["evidence_source_date"] = "2031-13-01"
    bad_ev = copy.deepcopy(_sample_payload())
    bad_ev["lines"][0]["evidence_locator"] = None
    for idx, (mut, match) in enumerate(
        [
            (bad_float, "binary float"),
            (bad_math, "quantity \\* rate"),
            (bad_share, "conserve"),
            (bad_status, "synthetic relabeling"),
            (bad_cov, "coverage incomplete"),
            (bad_held, "held line must remain unpriced"),
            (bad_unknown, "unknown keys"),
            (bad_schema, "schema must be"),
            (bad_date, "invalid calendar date"),
            (bad_ev, "requires evidence_source_date"),
        ]
    ):
        _, _, mrec = _write_register_and_record(
            tmp_path, mut, filename=f"mut_{idx}.yaml"
        )
        with pytest.raises(ValueError, match=match):
            ingest_admitted_cost_registers_from_record(
                mrec,
                allow_admission_enabled=True,
                allow_bytes_admission_enabled=True,
            )

    # Extra coverage for pending_register_evidence_fields validation + yaml date coercion.
    assert pending_register_evidence_fields(valid_rec, cat) == ("cost_packages.tower",)
    with pytest.raises(IntakeRegisterByteError):
        pending_register_evidence_fields(
            {"summary": {"registers_pending_admission": [1]}}, cat
        )
    with pytest.raises(IntakeRegisterByteError):
        pending_register_evidence_fields(
            {"summary": {"registers_pending_admission": ["group_cash.valuation_year"]}},
            cat,
        )

    # Confirm YAML unquoted ISO date works seamlessly.
    yaml_date_text = (
        yaml.safe_dump(_sample_payload(), sort_keys=False).replace(
            "'2031-03-01'", "2031-03-01"
        )
    ).encode("utf-8")
    pdate = tmp_path / "unquoted_date.yaml"
    pdate.write_bytes(yaml_date_text)
    sdate = synthetic_submission(cat)
    _set_answer(
        sdate,
        "cost_packages.tower",
        "provided",
        {"path": str(pdate), "sha256": hashlib.sha256(yaml_date_text).hexdigest()},
    )
    pkgs_date = ingest_admitted_cost_registers_from_record(
        build_intake_record(sdate, catalog=cat),
        allow_admission_enabled=True,
        allow_bytes_admission_enabled=True,
    )
    assert pkgs_date[0].register.lines[0].event_date == date(2031, 3, 1)

    lane_mod.committed_real_register_lane.cache_clear()


def test_lane_bytes_and_producer_validation_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime

    # Real register lane loader edge cases.
    for idx, content, match in [
        ("bad_yaml", b"stages: [a\n", "invalid YAML"),
        ("list", b"- a\n", "mapping"),
        (
            "bad_schema",
            yaml.safe_dump(
                {
                    "schema": "wrong",
                    "admission_enabled": False,
                    "bytes_admission_enabled": False,
                    "stages": ["s"],
                }
            ).encode(),
            "schema must be",
        ),
        (
            "bad_en",
            yaml.safe_dump(
                {
                    "schema": SCHEMA,
                    "admission_enabled": "no",
                    "bytes_admission_enabled": False,
                    "stages": ["s"],
                }
            ).encode(),
            "admission_enabled",
        ),
        (
            "bad_bytes_en",
            yaml.safe_dump(
                {
                    "schema": SCHEMA,
                    "admission_enabled": False,
                    "bytes_admission_enabled": 1,
                    "stages": ["s"],
                }
            ).encode(),
            "bytes_admission_enabled",
        ),
        (
            "stages_str",
            yaml.safe_dump(
                {
                    "schema": SCHEMA,
                    "admission_enabled": False,
                    "bytes_admission_enabled": False,
                    "stages": "lane_reservation",
                }
            ).encode(),
            "stages must be a list",
        ),
        (
            "stages_blank",
            yaml.safe_dump(
                {
                    "schema": SCHEMA,
                    "admission_enabled": False,
                    "bytes_admission_enabled": False,
                    "stages": ["  "],
                }
            ).encode(),
            "non-empty string",
        ),
        (
            "stages_empty",
            yaml.safe_dump(
                {
                    "schema": SCHEMA,
                    "admission_enabled": False,
                    "bytes_admission_enabled": False,
                    "stages": [],
                }
            ).encode(),
            "at least one rollout stage",
        ),
    ]:
        p = tmp_path / f"lane_{idx}.yaml"
        p.write_bytes(content)
        with pytest.raises(RealRegisterLaneError, match=match):
            load_real_register_lane(p)

    # Intake register bytes edge cases.
    _enable_tmp_lane(tmp_path, monkeypatch, admission=True, bytes_admission=True)
    cat = load_intake_catalog()
    with pytest.raises(IntakeRegisterByteError, match="not provided"):
        pending_register_evidence_fields(
            {
                "summary": {"registers_pending_admission": ["cost_packages.tower"]},
                "answers": {"cost_packages.tower": {"status": "synthetic"}},
            },
            cat,
        )
    with pytest.raises(IntakeRegisterByteError, match="lacks path and sha256"):
        pending_register_evidence_fields(
            {
                "summary": {"registers_pending_admission": ["cost_packages.tower"]},
                "answers": {
                    "cost_packages.tower": {"status": "provided", "value": "synthetic"}
                },
            },
            cat,
        )
    with pytest.raises(IntakeRegisterByteError, match="64 lowercase hex"):
        verify_register_bytes_for_record(
            {
                "summary": {"registers_pending_admission": ["cost_packages.tower"]},
                "answers": {
                    "cost_packages.tower": {
                        "status": "provided",
                        "value": {"path": str(tmp_path / "x.yaml"), "sha256": "BAD"},
                    }
                },
            },
            cat,
            allow_bytes_admission_enabled=True,
            allow_admission_enabled=True,
        )

    # Producer parser helpers edge cases.
    with pytest.raises(RealRegisterProducerError, match="required"):
        _parse_date(None, "d", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="datetime"):
        _parse_date(datetime(2031, 1, 1), "d", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="YYYY-MM-DD"):
        _parse_date("01-01-2031", "d", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="required"):
        _parse_decimal(None, "x", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="canonical nonblank"):
        _parse_decimal(" 1 ", "x", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="invalid Decimal"):
        _parse_decimal("abc", "x", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="non-finite"):
        _parse_decimal("NaN", "x", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="required enum"):
        _parse_enum(None, Ledger, "l", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="expected string"):
        _parse_enum(123, Ledger, "l", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="invalid value"):
        _parse_enum("nope", Ledger, "l", allow_none=False)
    with pytest.raises(RealRegisterProducerError, match="list of strings"):
        _parse_str_tuple("abc", "c")
    with pytest.raises(RealRegisterProducerError, match="expected string"):
        _parse_str_tuple([1], "c")
    with pytest.raises(RealRegisterProducerError, match="must be a list"):
        _parse_allocations("bad", "w")
    with pytest.raises(RealRegisterProducerError, match="mapping"):
        _parse_allocations(["bad"], "w")
    with pytest.raises(RealRegisterProducerError, match="expected string"):
        _parse_allocations([{"owner": 1, "share": "1"}], "w")

    # Payload structural and semantic validation branches.
    sha = "a" * 64
    base_payload = _sample_payload()
    non_str_payload: dict[Any, Any] = {**base_payload, 1: "bad"}
    with pytest.raises(RealRegisterProducerError, match="strings"):
        _build_register_from_payload(
            non_str_payload, field_id="f", verified_source_sha256=sha
        )
    with pytest.raises(RealRegisterProducerError, match="missing required"):
        _build_register_from_payload(
            {"schema": ADMITTED_REGISTER_SCHEMA, "lines": []},
            field_id="f",
            verified_source_sha256=sha,
        )
    for bad_cov in ([], ["not-map"]):
        with pytest.raises(RealRegisterProducerError):
            _build_register_from_payload(
                {**base_payload, "expected_coverage": bad_cov},
                field_id="f",
                verified_source_sha256=sha,
            )
    for bad_lines in ([], ["not-map"]):
        with pytest.raises(RealRegisterProducerError):
            _build_register_from_payload(
                {**base_payload, "lines": bad_lines},
                field_id="f",
                verified_source_sha256=sha,
            )
    phys_missing = copy.deepcopy(base_payload)
    phys_missing["lines"][0]["price_basis_id"] = None
    with pytest.raises(RealRegisterProducerError, match="native WBS metadata"):
        _build_register_from_payload(
            phys_missing, field_id="f", verified_source_sha256=sha
        )

    # Direct validate_admitted_real_register branches.
    valid_pkg = _build_register_from_payload(
        base_payload, field_id="f", verified_source_sha256=sha
    )
    reg = valid_pkg.register
    line0 = reg.lines[0]
    with pytest.raises(RealRegisterProducerError, match="unsupported"):
        validate_admitted_real_register(
            replace(reg, schema_version="bad"), source_sha256=sha
        )
    with pytest.raises(RealRegisterProducerError, match="expected coverage required"):
        validate_admitted_real_register(
            replace(reg, expected_coverage=()), source_sha256=sha
        )
    with pytest.raises(RealRegisterProducerError, match="invalid expected coverage"):
        validate_admitted_real_register(
            replace(reg, expected_coverage=("bad",)), source_sha256=sha  # type: ignore[arg-type]
        )
    with pytest.raises(RealRegisterProducerError, match="duplicate expected"):
        validate_admitted_real_register(
            replace(
                reg,
                expected_coverage=reg.expected_coverage + (reg.expected_coverage[0],),
            ),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="nonempty"):
        validate_admitted_real_register(replace(reg, lines=()), source_sha256=sha)
    with pytest.raises(RealRegisterProducerError, match="duplicate line"):
        validate_admitted_real_register(
            replace(reg, lines=reg.lines + (line0,)), source_sha256=sha
        )
    dup_cov_line = replace(line0, line_id="dup_cov_id", event_id="dup_evt_id")
    with pytest.raises(RealRegisterProducerError, match="overlapping package"):
        validate_admitted_real_register(
            replace(reg, lines=reg.lines + (dup_cov_line,)), source_sha256=sha
        )
    with pytest.raises(RealRegisterProducerError, match="package must be 01-15"):
        validate_admitted_real_register(
            replace(reg, lines=(replace(line0, package=99),) + reg.lines[1:]),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="date/year mismatch"):
        validate_admitted_real_register(
            replace(
                reg,
                lines=(replace(line0, event_date=date(2030, 1, 1)),) + reg.lines[1:],
            ),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="units differ"):
        validate_admitted_real_register(
            replace(
                reg,
                lines=(replace(line0, rate_unit=QuantityUnit.KM),) + reg.lines[1:],
            ),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="three uppercase"):
        validate_admitted_real_register(
            replace(reg, lines=(replace(line0, currency="usd"),) + reg.lines[1:]),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="unexpected Incoterm"):
        validate_admitted_real_register(
            replace(
                reg,
                lines=(
                    replace(
                        line0,
                        incoterm=Incoterm.NOT_APPLICABLE,
                        incoterm_named_place="X",
                    ),
                )
                + reg.lines[1:],
            ),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="held line cannot carry"):
        bad_h = replace(
            reg.lines[3],
            evidence=EvidenceRef(
                EvidenceKind.ADMITTED_REGISTER, sha, date(2031, 1, 1), "r"
            ),
        )
        validate_admitted_real_register(
            replace(reg, lines=reg.lines[:3] + (bad_h,)), source_sha256=sha
        )
    with pytest.raises(RealRegisterProducerError, match="must match verified"):
        validate_admitted_real_register(
            replace(
                reg,
                lines=(
                    replace(
                        line0,
                        evidence=EvidenceRef(
                            EvidenceKind.ADMITTED_REGISTER,
                            "b" * 64,
                            date(2031, 1, 1),
                            "r",
                        ),
                    ),
                )
                + reg.lines[1:],
            ),
            source_sha256=sha,
        )
    with pytest.raises(RealRegisterProducerError, match="missing declared basis"):
        validate_admitted_real_register(
            replace(
                reg, lines=(replace(line0, uncertainty_basis_id=None),) + reg.lines[1:]
            ),
            source_sha256=sha,
        )
    lane_mod.committed_real_register_lane.cache_clear()
