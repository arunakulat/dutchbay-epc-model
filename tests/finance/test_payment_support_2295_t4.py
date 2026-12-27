"""Tests for default-off ``Financing_Terms.payment_support`` T4 schema & disclosure (#2295, #1399).

``TEST-01`` independent oracles & controls:
- Exact rational (``fractions.Fraction``) closed-form oracle for ``coverage_size_usd``,
  ``annual_fee_usd``, and ``upfront_fee_usd``, paired with driver-responsiveness guards.
- Canonical ``config/evidence_register.yaml`` tier taxonomy validation, sourced-tier
  ``source_reference`` enforcement, and locked ``False`` non-reliance invariants.
- Distinction between ``lender_required_borrower_funded`` and
  ``offtaker_provided_seller_favour`` across model, lender-terms, and bankability pack.
- Hostile scalar/type/NaN/Inf/negative/overflow/``enabled: true`` refusal controls.
- Legacy ``receivables_guarantee_months`` pre-flight refusal regression + migration hint.
- Two-scenario (``wind`` and ``solar_bess``) scenario-form -> evaluation -> bankability
  pack round-trip verification with KPI-neutrality and tamper-detection controls.
"""

from __future__ import annotations

import copy
import json
import math
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.lender_terms import (
    lender_term_rows,
    payment_support_disclosure,
    report_notes,
)
from analytics.run_intake import load_intake_catalog
from analytics.scenario_form import (
    build_from_submission,
    example_submission,
    load_form_catalog,
)
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import (
    RECEIVABLES_GUARANTEE_KEY,
    ConfigValidationError,
    _validate_no_receivables_guarantee,
    validate_config_for_v14,
)
from app.reports.bankability_pack_emit import (
    BankabilityPackError,
    _pack_digest,
    build_bankability_pack,
    emit_bankability_pack,
    verify_bankability_pack_receipt,
)
from finance.debt_v14 import (
    UNAUTHENTICATED_DEFAULT_TIERS,
    VALID_PAYMENT_SUPPORT_CURRENCIES,
    VALID_PAYMENT_SUPPORT_INSTRUMENTS,
    VALID_PAYMENT_SUPPORT_ISSUER_ROLES,
    PaymentSupportExposureSummary,
    PaymentSupportInput,
    extract_payment_support_block,
    load_payment_support_evidence_tiers,
    parse_payment_support_block,
    reconcile_payment_support_exposure,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
EVIDENCE_REGISTER_YAML = REPO_ROOT / "config" / "evidence_register.yaml"
RUN_INTAKE_CATALOG_YAML = REPO_ROOT / "config" / "run_intake" / "catalog.yaml"


def _valid_support_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "enabled": False,
        "instrument_kind": "standby_lc",
        "coverage_months": 6.0,
        "annual_fee_pct": 1.75,
        "upfront_fee_pct": 0.50,
        "currency": "USD",
        "issuer_role": "lender_required_borrower_funded",
        "evidence_tier": "vendor_quote",
        "source_reference": "Indicative LC quotation ref SYN-LC-2026-04",
    }
    data.update(overrides)
    return data


def test_evidence_tiers_match_canonical_evidence_register() -> None:
    taxonomy = yaml.safe_load(EVIDENCE_REGISTER_YAML.read_text(encoding="utf-8"))
    expected = tuple(taxonomy["evidence_tiers"])
    assert load_payment_support_evidence_tiers() == expected
    assert UNAUTHENTICATED_DEFAULT_TIERS <= set(expected)

    for tier in expected:
        kwargs: dict[str, Any] = {"enabled": False, "evidence_tier": tier}
        if tier not in UNAUTHENTICATED_DEFAULT_TIERS:
            with pytest.raises(ValidationError, match="source_reference"):
                PaymentSupportInput.model_validate(kwargs)
            kwargs["source_reference"] = f"Synthetic source for {tier}"
        model = PaymentSupportInput.model_validate(kwargs)
        assert model.evidence_tier == tier
        assert model.authenticated_lender_commitment is False
        assert model.finance_eligible is False


@pytest.mark.parametrize(
    ("months", "ds_usd", "annual_pct", "upfront_pct"),
    [
        ("6", "12000000", "1.5", "0.75"),
        ("9", "18500000", "2.25", "1.0"),
        ("3.5", "9600000", "0.85", "0.0"),
        ("0", "15000000", "2.0", "0.5"),
        ("12", "0", "3.0", "1.25"),
    ],
)
def test_exposure_reconciliation_exact_rational_oracle(
    months: str, ds_usd: str, annual_pct: str, upfront_pct: str
) -> None:
    spec = PaymentSupportInput.model_validate(
        _valid_support_dict(
            coverage_months=float(months),
            annual_fee_pct=float(annual_pct),
            upfront_fee_pct=float(upfront_pct),
        )
    )
    summary = reconcile_payment_support_exposure(spec, float(ds_usd))

    # Independent exact rational oracle (TEST-01)
    exact_cov = (Fraction(months) / Fraction(12)) * Fraction(ds_usd)
    exact_ann = exact_cov * (Fraction(annual_pct) / Fraction(100))
    exact_upf = exact_cov * (Fraction(upfront_pct) / Fraction(100))

    assert math.isclose(
        summary.coverage_size_usd, float(exact_cov), rel_tol=1e-13, abs_tol=1e-12
    )
    assert math.isclose(
        summary.annual_fee_usd, float(exact_ann), rel_tol=1e-13, abs_tol=1e-12
    )
    assert math.isclose(
        summary.upfront_fee_usd, float(exact_upf), rel_tol=1e-13, abs_tol=1e-12
    )
    assert summary.used_by_model is False
    assert summary.authenticated_lender_commitment is False
    assert summary.finance_eligible is False


def test_exposure_driver_responsiveness_and_optional_fees() -> None:
    """TEST-01 responsiveness guard: each driver moves outputs monotonically as expected."""
    base_spec = PaymentSupportInput.model_validate(
        _valid_support_dict(
            coverage_months=6.0,
            annual_fee_pct=2.0,
            upfront_fee_pct=1.0,
        )
    )
    s_base = reconcile_payment_support_exposure(
        base_spec, annual_debt_service_usd=24_000_000.0
    )
    assert math.isclose(s_base.coverage_size_usd, 12_000_000.0, rel_tol=1e-13)
    assert math.isclose(s_base.annual_fee_usd, 240_000.0, rel_tol=1e-13)
    assert math.isclose(s_base.upfront_fee_usd, 120_000.0, rel_tol=1e-13)

    # Doubling coverage_months doubles coverage_size_usd and both fees.
    s_9m = reconcile_payment_support_exposure(
        PaymentSupportInput.model_validate(_valid_support_dict(coverage_months=9.0)),
        annual_debt_service_usd=24_000_000.0,
    )
    assert s_9m.coverage_size_usd > s_base.coverage_size_usd
    assert math.isclose(s_9m.coverage_size_usd, 18_000_000.0, rel_tol=1e-13)

    # Increasing annual_debt_service_usd scales coverage_size_usd and fees proportionally.
    s_higher_ds = reconcile_payment_support_exposure(
        base_spec, annual_debt_service_usd=36_000_000.0
    )
    assert math.isclose(
        s_higher_ds.coverage_size_usd / s_base.coverage_size_usd, 1.5, rel_tol=1e-13
    )
    assert math.isclose(
        s_higher_ds.annual_fee_usd / s_base.annual_fee_usd, 1.5, rel_tol=1e-13
    )

    # Increasing annual_fee_pct moves annual_fee_usd while keeping upfront_fee_usd fixed.
    s_higher_ann = reconcile_payment_support_exposure(
        PaymentSupportInput.model_validate(
            _valid_support_dict(
                coverage_months=6.0, annual_fee_pct=3.0, upfront_fee_pct=1.0
            )
        ),
        annual_debt_service_usd=24_000_000.0,
    )
    assert math.isclose(s_higher_ann.annual_fee_usd, 360_000.0, rel_tol=1e-13)
    assert math.isclose(
        s_higher_ann.upfront_fee_usd, s_base.upfront_fee_usd, rel_tol=1e-13
    )

    # Increasing upfront_fee_pct moves upfront_fee_usd while keeping annual_fee_usd fixed.
    s_higher_upf = reconcile_payment_support_exposure(
        PaymentSupportInput.model_validate(
            _valid_support_dict(
                coverage_months=6.0, annual_fee_pct=2.0, upfront_fee_pct=2.5
            )
        ),
        annual_debt_service_usd=24_000_000.0,
    )
    assert math.isclose(s_higher_upf.upfront_fee_usd, 300_000.0, rel_tol=1e-13)
    assert math.isclose(
        s_higher_upf.annual_fee_usd, s_base.annual_fee_usd, rel_tol=1e-13
    )

    # Optional None fee percentages resolve to 0.0 fee USD; empty 'none' instrument -> 0.0.
    no_fees_spec = PaymentSupportInput(
        enabled=False, instrument_kind="escrow_account", coverage_months=4.0
    )
    s_no_fees = reconcile_payment_support_exposure(no_fees_spec, 12_000_000.0)
    assert math.isclose(s_no_fees.coverage_size_usd, 4_000_000.0, rel_tol=1e-13)
    assert s_no_fees.annual_fee_usd == 0.0
    assert s_no_fees.upfront_fee_usd == 0.0

    empty_spec = PaymentSupportInput()
    s_empty = reconcile_payment_support_exposure(empty_spec, 12_000_000.0)
    assert s_empty.coverage_size_usd == 0.0
    assert s_empty.annual_fee_usd == 0.0
    assert s_empty.upfront_fee_usd == 0.0


def test_issuer_role_distinguishes_borrower_funded_from_offtaker_seller_favour() -> (
    None
):
    """#1399: distinguish lender-required borrower-funded support from PPA seller-favour security."""
    assert VALID_PAYMENT_SUPPORT_ISSUER_ROLES == frozenset(
        {"lender_required_borrower_funded", "offtaker_provided_seller_favour"}
    )
    assert VALID_PAYMENT_SUPPORT_INSTRUMENTS == frozenset(
        {
            "none",
            "standby_lc",
            "receivables_facility",
            "sovereign_guarantee",
            "escrow_account",
        }
    )
    assert VALID_PAYMENT_SUPPORT_CURRENCIES == frozenset(
        {"USD", "LKR", "EUR", "JPY", "GBP", "OTHER"}
    )

    base_cfg = copy.deepcopy(dict(load_scenario_config(str(LENDER_SCENARIO))))
    for role, instrument in (
        ("lender_required_borrower_funded", "standby_lc"),
        ("offtaker_provided_seller_favour", "sovereign_guarantee"),
    ):
        cfg = copy.deepcopy(base_cfg)
        cfg["Financing_Terms"] = {
            **cfg["Financing_Terms"],
            "payment_support": _valid_support_dict(
                issuer_role=role,
                instrument_kind=instrument,
                coverage_months=9.0,
            ),
        }
        parsed = parse_payment_support_block(cfg)
        assert parsed is not None
        assert parsed.issuer_role == role
        assert parsed.instrument_kind == instrument

        disc = payment_support_disclosure(cfg, annual_debt_service_usd=16_000_000.0)
        assert disc is not None
        assert disc["issuer_role"] == role
        assert disc["instrument_kind"] == instrument
        assert disc["authenticated_lender_commitment"] is False
        assert disc["finance_eligible"] is False
        assert disc["used_by_model"] is False
        assert math.isclose(
            disc["exposure_summary"]["coverage_size_usd"], 12_000_000.0, rel_tol=1e-13
        )

        rows = {r.name: r for r in lender_term_rows(cfg)}
        assert role in rows["payment_security"].in_use
        assert instrument in rows["payment_security"].in_use
        assert (
            "no payment-support cash flow is modelled"
            in rows["payment_security"].in_use
        )

        notes = report_notes(cfg)
        assert any(
            role in note
            and "authenticated_lender_commitment=False" in note
            and "finance_eligible=False" in note
            for note in notes
        )


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"enabled": "false"}, "strict bool"),
        ({"enabled": "true"}, "strict bool"),
        ({"enabled": 0}, "strict bool"),
        ({"enabled": 1}, "strict bool"),
        ({"enabled": np.bool_(False)}, "strict bool"),
        ({"enabled": None}, "strict bool"),
        ({"authenticated_lender_commitment": True}, "must remain False"),
        ({"authenticated_lender_commitment": 0}, "strict bool"),
        ({"finance_eligible": True}, "must remain False"),
        ({"finance_eligible": "false"}, "strict bool"),
        ({"instrument_kind": "parent_guarantee"}, "instrument_kind"),
        ({"instrument_kind": "STANDBY_LC"}, "instrument_kind"),
        ({"instrument_kind": 1}, "instrument_kind"),
        ({"coverage_months": -0.01}, "non-negative"),
        ({"coverage_months": float("nan")}, "finite"),
        ({"coverage_months": float("inf")}, "finite"),
        ({"coverage_months": float("-inf")}, "finite"),
        ({"coverage_months": True}, "bool/string rejected"),
        ({"coverage_months": np.bool_(False)}, "bool/string rejected"),
        ({"coverage_months": "6.0"}, "bool/string rejected"),
        ({"coverage_months": 10**400}, "overflows"),
        ({"annual_fee_pct": -0.1}, "non-negative"),
        ({"annual_fee_pct": 100.01}, r"\[0\.0, 100\.0\]"),
        ({"annual_fee_pct": float("nan")}, "finite"),
        ({"annual_fee_pct": float("inf")}, "finite"),
        ({"annual_fee_pct": False}, "bool/string rejected"),
        ({"annual_fee_pct": "1.5"}, "bool/string rejected"),
        ({"upfront_fee_pct": -1.0}, "non-negative"),
        ({"upfront_fee_pct": 100.5}, r"\[0\.0, 100\.0\]"),
        ({"upfront_fee_pct": float("nan")}, "finite"),
        ({"upfront_fee_pct": True}, "bool/string rejected"),
        ({"currency": "AUD"}, "currency"),
        ({"currency": "usd"}, "currency"),
        ({"issuer_role": "sponsor"}, "issuer_role"),
        ({"evidence_tier": "authenticated"}, "evidence_tier"),
        ({"evidence_tier": "verified_term_sheet"}, "evidence_tier"),
        ({"evidence_tier": "rumor"}, "evidence_tier"),
        ({"evidence_tier": ""}, "evidence_tier"),
        ({"evidence_tier": 123}, "evidence_tier"),
        (
            {"evidence_tier": "contracted", "source_reference": None},
            "non-empty source_reference",
        ),
        (
            {"evidence_tier": "measured", "source_reference": None},
            "non-empty source_reference",
        ),
        ({"source_reference": "   "}, "must not be blank"),
        ({"source_reference": "x" * 501}, "500 characters"),
        ({"source_reference": 42}, "string or None"),
        ({"extra_unknown_field": 1}, "Extra inputs are not permitted"),
    ],
)
def test_payment_support_input_rejects_hostile_values(
    overrides: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        PaymentSupportInput.model_validate(_valid_support_dict(**overrides))


def test_immutability_and_exposure_refusal_controls() -> None:
    spec = PaymentSupportInput.model_validate(_valid_support_dict())
    with pytest.raises(ValidationError):
        spec.enabled = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        spec.finance_eligible = True  # type: ignore[misc]

    summary = reconcile_payment_support_exposure(spec, 12_000_000.0)
    with pytest.raises(ValidationError):
        summary.finance_eligible = True  # type: ignore[misc]
    with pytest.raises(ValidationError, match="must remain False"):
        PaymentSupportExposureSummary.model_validate(
            {**summary.model_dump(), "authenticated_lender_commitment": True}
        )
    with pytest.raises(ValidationError, match="strict bool"):
        PaymentSupportExposureSummary.model_validate(
            {**summary.model_dump(), "used_by_model": 0}
        )

    with pytest.raises(ValueError, match="PaymentSupportInput"):
        reconcile_payment_support_exposure({}, 100.0)  # type: ignore[arg-type]
    for bad_ds, match in (
        (-1.0, "non-negative"),
        (float("nan"), "finite"),
        (float("inf"), "finite"),
        (True, "bool/string rejected"),
        (np.bool_(True), "bool/string rejected"),
        ("1000", "bool/string rejected"),
    ):
        with pytest.raises(ValueError, match=match):
            reconcile_payment_support_exposure(spec, bad_ds)  # type: ignore[arg-type]

    missing_months = PaymentSupportInput(
        enabled=False, instrument_kind="standby_lc", coverage_months=None
    )
    with pytest.raises(ValueError, match="coverage_months must be specified"):
        reconcile_payment_support_exposure(missing_months, 12_000_000.0)

    huge_spec = PaymentSupportInput(
        enabled=False, instrument_kind="standby_lc", coverage_months=1e308
    )
    with pytest.raises(ValueError, match="overflowed"):
        reconcile_payment_support_exposure(huge_spec, 1e10)


def test_parser_extractor_omegaconf_and_preflight_refusals() -> None:
    assert extract_payment_support_block({}) is None
    assert extract_payment_support_block({"Financing_Terms": "not-a-mapping"}) is None
    assert parse_payment_support_block({"Financing_Terms": {}}) is None
    assert payment_support_disclosure({"Financing_Terms": {}}) is None

    empty_block = parse_payment_support_block(
        {"Financing_Terms": {"payment_support": {}}}
    )
    assert empty_block is not None and empty_block.enabled is False

    omega_cfg = OmegaConf.create(
        {"financing_terms": {"payment_support": _valid_support_dict()}}
    )
    parsed_omega = parse_payment_support_block(omega_cfg)  # type: ignore[arg-type]
    assert parsed_omega is not None
    assert parsed_omega.instrument_kind == "standby_lc"

    with pytest.raises(ValueError, match="mapping"):
        extract_payment_support_block("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ambiguous duplicate"):
        extract_payment_support_block({"Financing_Terms": {}, "financing_terms": {}})
    with pytest.raises(ValueError, match="duplicate 'payment_support'"):
        extract_payment_support_block(
            {"Financing_Terms": {"payment_support": {}, "Payment_Support": {}}}
        )
    with pytest.raises(ValueError, match="must be a mapping"):
        extract_payment_support_block({"Financing_Terms": {"payment_support": None}})

    # enabled: true and unstated enabled on non-empty block are refused by parser & preflight.
    base_cfg = copy.deepcopy(dict(load_scenario_config(str(LENDER_SCENARIO))))
    unstated = _valid_support_dict()
    del unstated["enabled"]
    for bad_ps, match in (
        (
            _valid_support_dict(enabled=True),
            r"payment_support\.enabled: true is refused",
        ),
        (unstated, "does not state enabled"),
    ):
        with pytest.raises(ValueError, match=match):
            parse_payment_support_block(
                {"Financing_Terms": {"payment_support": bad_ps}}
            )
        cfg = copy.deepcopy(base_cfg)
        cfg["Financing_Terms"] = {**cfg["Financing_Terms"], "payment_support": bad_ps}
        with pytest.raises(ConfigValidationError, match=match):
            validate_config_for_v14(
                cfg, config_path=str(LENDER_SCENARIO), modules=["cashflow", "debt"]
            )


def test_legacy_receivables_guarantee_months_refused_with_migration_hint() -> None:
    """#1399 Part A regression: bare receivables_guarantee_months stays refused + names T4 path."""
    errors: list[str] = []
    _validate_no_receivables_guarantee(
        {"Financing_Terms": {"reserves": {RECEIVABLES_GUARANTEE_KEY: 9}}}, errors
    )
    assert len(errors) == 1
    assert "Financing_Terms.reserves.receivables_guarantee_months" in errors[0]
    assert "Financing_Terms.payment_support" in errors[0]
    assert "enabled: false" in errors[0]
    assert "#920" in errors[0]

    cfg = copy.deepcopy(dict(load_scenario_config(str(LENDER_SCENARIO))))
    cfg["Financing_Terms"]["reserves"][RECEIVABLES_GUARANTEE_KEY] = 6
    with pytest.raises(
        ConfigValidationError, match=r"Financing_Terms\.payment_support"
    ):
        validate_config_for_v14(
            cfg, config_path=str(LENDER_SCENARIO), modules=["cashflow", "debt"]
        )


def test_committed_scenario_kpi_invariance_with_recorded_payment_support() -> None:
    baseline = evaluate_with_overrides(str(LENDER_SCENARIO), {})
    with_support = evaluate_with_overrides(
        str(LENDER_SCENARIO),
        {"Financing_Terms": {"payment_support": _valid_support_dict()}},
    )
    for kpi_key in (
        "project_irr",
        "equity_irr",
        "project_npv",
        "equity_npv",
        "min_dscr",
        "max_debt_usd",
        "total_cfads_usd",
    ):
        assert with_support[kpi_key] == baseline[kpi_key], kpi_key


@pytest.mark.parametrize(
    ("technology", "issuer_role", "instrument_kind", "months", "ann_pct", "upf_pct"),
    [
        (
            "wind",
            "lender_required_borrower_funded",
            "standby_lc",
            6.0,
            1.5,
            0.5,
        ),
        (
            "solar_bess",
            "offtaker_provided_seller_favour",
            "receivables_facility",
            9.0,
            2.0,
            0.25,
        ),
    ],
)
def test_two_scenario_form_and_bankability_pack_round_trip(
    tmp_path: Path,
    technology: str,
    issuer_role: str,
    instrument_kind: str,
    months: float,
    ann_pct: float,
    upf_pct: float,
) -> None:
    form_cat = load_form_catalog()
    intake_cat = load_intake_catalog()
    raw_intake = yaml.safe_load(RUN_INTAKE_CATALOG_YAML.read_text(encoding="utf-8"))
    assert (
        "Financing_Terms.payment_support.enabled"
        in raw_intake["payment_support_recorded_paths"]
    )
    ps_question = intake_cat.field("lender_terms.payment_security")
    assert "Financing_Terms.payment_support" in ps_question.asks
    assert "bankability pack" in ps_question.calculates

    plain_sub = example_submission(
        form_cat,
        project_namespace=f"synth_ps_{technology}",
        country="LK",
        technology=technology,
    )
    plain_scenario = build_from_submission(plain_sub).scenario
    assert "payment_support" not in plain_scenario["Financing_Terms"]

    filled_sub = copy.deepcopy(plain_sub)
    updates: dict[str, Any] = {
        "Financing_Terms.payment_support.enabled": False,
        "Financing_Terms.payment_support.instrument_kind": instrument_kind,
        "Financing_Terms.payment_support.issuer_role": issuer_role,
        "Financing_Terms.payment_support.currency": "USD",
        "Financing_Terms.payment_support.coverage_months": months,
        "Financing_Terms.payment_support.annual_fee_pct": ann_pct,
        "Financing_Terms.payment_support.upfront_fee_pct": upf_pct,
        "Financing_Terms.payment_support.evidence_tier": "vendor_quote",
        "Financing_Terms.payment_support.source_reference": "Synthetic LC quote SYN-2295-T4",
    }
    for entry in filled_sub["fields"]:
        if entry["path"] in updates:
            entry["value"] = updates[entry["path"]]
            entry["status"] = "assumption"

    built_scenario = build_from_submission(filled_sub).scenario
    assert built_scenario["Financing_Terms"]["payment_support"]["enabled"] is False
    assert (
        built_scenario["Financing_Terms"]["payment_support"]["issuer_role"]
        == issuer_role
    )

    # Switching enabled=True on the form fails preflight cleanly.
    bad_sub = copy.deepcopy(filled_sub)
    for entry in bad_sub["fields"]:
        if entry["path"] == "Financing_Terms.payment_support.enabled":
            entry["value"] = True
    with pytest.raises(
        ConfigValidationError, match=r"payment_support\.enabled: true is refused"
    ):
        build_from_submission(bad_sub)

    # Run full evaluation: KPIs stay identical to the plain scenario.
    plain_run = evaluate_with_overrides(
        raw_config=plain_scenario, overrides={}, return_full_result=True
    )
    support_run = evaluate_with_overrides(
        raw_config=built_scenario, overrides={}, return_full_result=True
    )
    assert support_run["kpis"] == plain_run["kpis"]

    # Emit and verify bankability pack using pipeline_result's scheduled debt service.
    # Form drafts carry no project-specific governance profile; attach dutchbay_kalpitiya
    # profile on a copy for the programme-hold-gated bankability pack emitter (#2698).
    pack_scenario = {
        **built_scenario,
        "governance": {"profile_id": "dutchbay_kalpitiya"},
    }
    out_path = tmp_path / f"bankability_pack_{technology}.json"
    emitted = emit_bankability_pack(
        scenario_config=pack_scenario,
        output_path=out_path,
        pipeline_result=support_run,
    )
    verified = verify_bankability_pack_receipt(out_path)
    assert verified == emitted
    assert "payment_support" in verified.included_sections

    ps_sec = verified.sections["payment_support"]
    assert ps_sec["enabled"] is False
    assert ps_sec["used_by_model"] is False
    assert ps_sec["authenticated_lender_commitment"] is False
    assert ps_sec["finance_eligible"] is False
    assert ps_sec["issuer_role"] == issuer_role
    assert ps_sec["instrument_kind"] == instrument_kind
    assert (
        ps_sec["annual_debt_service_basis"] == "max_scheduled_annual_debt_service_usd"
    )

    max_ds = max(
        float(v)
        for v in support_run["debt_result"]["debt_service_total"]
        if v is not None and float(v) > 0.0
    )
    exp = ps_sec["exposure_summary"]
    expected_cov = (months / 12.0) * max_ds
    assert math.isclose(exp["coverage_size_usd"], expected_cov, rel_tol=1e-12)
    assert math.isclose(
        exp["annual_fee_usd"], expected_cov * (ann_pct / 100.0), rel_tol=1e-12
    )
    assert math.isclose(
        exp["upfront_fee_usd"], expected_cov * (upf_pct / 100.0), rel_tol=1e-12
    )

    # Explicit pack_config annual_debt_service_usd override + tamper refusal control.
    explicit_receipt = build_bankability_pack(
        scenario_config=pack_scenario,
        pack_config={"payment_support": {"annual_debt_service_usd": 12_000_000.0}},
    )
    assert (
        explicit_receipt.sections["payment_support"]["annual_debt_service_basis"]
        == "pack_config"
    )
    assert math.isclose(
        explicit_receipt.sections["payment_support"]["exposure_summary"][
            "coverage_size_usd"
        ],
        months * 1_000_000.0,
        rel_tol=1e-12,
    )

    tampered = json.loads(json.dumps(explicit_receipt.model_dump(mode="json")))
    tampered["sections"]["payment_support"]["finance_eligible"] = True
    tampered["pack_sha256"] = _pack_digest(tampered)
    with pytest.raises(BankabilityPackError, match="finance_eligible=False"):
        verify_bankability_pack_receipt(tampered)
