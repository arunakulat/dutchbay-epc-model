"""Tests for default-off ``Financing_Terms.facilities`` schema (#2295 slice 3).

``TEST-01`` independent oracles:
- Hand-computed USD/USD, LKR/LKR, and USD/LKR multi-facility schedules checked
  against closed-form arithmetic and ``NativeAmount.value_lkr``.
- Evidence-tier mapping cross-checked against ``config/evidence_register.yaml``.
- Canonical lender case run without ``facilities`` vs with a default-off
  ``facilities`` block confirms KPI-neutrality.
"""

from __future__ import annotations

import copy
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.debt_v14 import (
    DEFAULT_ASSUMPTION_SOURCE_REFERENCE,
    EVIDENCE_TIER_TO_REGISTER_MAP,
    FacilityInputSpec,
    FacilityScheduleRow,
    FinancingFacilitiesBlock,
    NativeAmount,
    extract_facilities_block,
    reconcile_facility_schedule,
    recorded_facilities_block,
    row_to_native_amounts,
    to_native_amounts,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
EVIDENCE_REGISTER_YAML = REPO_ROOT / "config" / "evidence_register.yaml"


def _usd_facility_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "facility_id": "USD-TERM-01",
        "label": "Senior USD Term Loan",
        "denomination_currency": "USD",
        "repayment_currency": "USD",
        "principal_amount": 1000.0,
        "interest_rate_pct": 6.5,
        "tenor_years": 10,
        "grace_period_years": 1,
        "committed_schedule": [
            {
                "payment_date": "2027-06-30",
                "drawdown_amount": 1000.0,
                "principal_repayment": 400.0,
                "interest_payment": 32.5,
                "fee_payment": 5.0,
            },
            {
                "payment_date": "2027-12-31",
                "drawdown_amount": 0.0,
                "principal_repayment": 600.0,
                "interest_payment": 19.5,
                "fee_payment": 2.5,
            },
        ],
    }
    data.update(overrides)
    return data


def _lkr_facility_dict(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "facility_id": "LKR-LOCAL-01",
        "label": "Local LKR Term Facility",
        "denomination_currency": "LKR",
        "repayment_currency": "LKR",
        "principal_amount": 300_000.0,
        "interest_rate_pct": 12.0,
        "tenor_years": 8,
        "grace_period_years": 2,
        "evidence_tier": "indicative",
        "source_reference": "Bank letter of indication 2026-Q4",
        "committed_schedule": [
            {
                "payment_date": "2028-06-30",
                "drawdown_amount": 300_000.0,
                "principal_repayment": 100_000.0,
                "interest_payment": 18_000.0,
                "fee_payment": 1_500.0,
            },
        ],
    }
    data.update(overrides)
    return data


def test_evidence_tier_map_matches_canonical_taxonomy() -> None:
    taxonomy = yaml.safe_load(EVIDENCE_REGISTER_YAML.read_text(encoding="utf-8"))
    allowed_tiers = set(taxonomy["evidence_tiers"])
    assert set(EVIDENCE_TIER_TO_REGISTER_MAP) == {
        "assumption",
        "indicative",
        "executed_term_sheet",
        "facility_agreement",
    }
    for mapped in EVIDENCE_TIER_TO_REGISTER_MAP.values():
        assert mapped in allowed_tiers


def test_omitted_facilities_is_none_and_kpi_neutral() -> None:
    base_cfg = load_scenario_config(str(LENDER_SCENARIO))
    assert extract_facilities_block(base_cfg) is None
    assert extract_facilities_block({}) is None
    assert extract_facilities_block({"Financing_Terms": "not-a-mapping"}) is None

    baseline_eval = evaluate_with_overrides(str(LENDER_SCENARIO), {})

    with_disabled = copy.deepcopy(dict(base_cfg))
    with_disabled["Financing_Terms"] = dict(with_disabled["Financing_Terms"])
    with_disabled["Financing_Terms"]["facilities"] = {
        "enabled": False,
        "facilities": [_usd_facility_dict()],
    }
    disabled_block = extract_facilities_block(with_disabled)
    assert disabled_block is not None
    assert disabled_block.enabled is False
    assert disabled_block.authenticated_lender_commitment is False
    assert disabled_block.finance_eligible is False

    # Schema guard accepts valid default-off facilities block without error.
    assert (
        validate_config_for_v14(
            with_disabled,
            config_path=str(LENDER_SCENARIO),
            modules=["debt", "cashflow"],
        )
        is None
    )

    # Same-key override with disabled facilities leaves KPIs byte-identical.
    disabled_eval = evaluate_with_overrides(
        str(LENDER_SCENARIO),
        {
            "Financing_Terms": {
                "facilities": {
                    "enabled": False,
                    "facilities": [_usd_facility_dict()],
                }
            }
        },
    )
    for key in (
        "project_irr",
        "equity_irr",
        "project_npv",
        "equity_npv",
        "min_dscr",
        "max_debt_usd",
        "total_cfads_usd",
    ):
        assert disabled_eval[key] == baseline_eval[key]


def test_multi_facility_usd_lkr_and_mixed_reconciliation_oracle() -> None:
    fx = 320.0
    usd_spec = FacilityInputSpec.model_validate(_usd_facility_dict())
    lkr_spec = FacilityInputSpec.model_validate(_lkr_facility_dict())
    mixed_spec = FacilityInputSpec.model_validate(
        {
            "facility_id": "MIXED-01",
            "label": "USD-denominated LKR-repaid facility",
            "denomination_currency": "USD",
            "repayment_currency": "LKR",
            "principal_amount": 500.0,
            "interest_rate_pct": 8.0,
            "tenor_years": 5,
            "grace_period_years": 0,
            "evidence_tier": "executed_term_sheet",
            "source_reference": "Executed term sheet ref TS-2026-01",
            "committed_schedule": [
                {
                    "payment_date": "2027-12-31",
                    "drawdown_amount": 500.0,
                    "principal_repayment": 64_000.0,  # 200 USD @ 320 LKR/USD
                    "interest_payment": 12_800.0,
                    "fee_payment": 640.0,
                }
            ],
        }
    )

    # USD/USD oracle: principal 1000 USD -> 320,000 LKR; repaid 1000 -> rem 0
    usd_sum = reconcile_facility_schedule(usd_spec, lkr_per_usd=fx)
    assert usd_sum.row_count == 2
    assert math.isclose(usd_sum.principal_lkr_equiv, 1000.0 * fx)
    assert math.isclose(usd_sum.total_drawdown_lkr_equiv, 1000.0 * fx)
    assert math.isclose(usd_sum.total_principal_lkr_equiv, 1000.0 * fx)
    assert math.isclose(usd_sum.total_interest_lkr_equiv, 52.0 * fx)
    assert math.isclose(usd_sum.total_fee_lkr_equiv, 7.5 * fx)
    assert math.isclose(usd_sum.total_service_repayment_native, 1059.5)
    assert math.isclose(usd_sum.total_service_lkr_equiv, 1059.5 * fx)
    assert usd_sum.remaining_principal_balance == 0.0
    assert usd_sum.remaining_balance_lkr_equiv == 0.0
    assert usd_sum.authenticated_lender_commitment is False
    assert usd_sum.finance_eligible is False

    usd_natives = to_native_amounts(usd_spec)
    assert isinstance(usd_natives["principal"], NativeAmount)
    assert usd_natives["remaining_principal_balance"].amount == 0.0
    row_natives = row_to_native_amounts(usd_spec, usd_spec.committed_schedule[0])
    assert row_natives["drawdown"].currency == "USD"
    assert row_natives["principal_repayment"].amount == 400.0

    # LKR/LKR oracle: FX does not scale native LKR values
    lkr_sum = reconcile_facility_schedule(lkr_spec, lkr_per_usd=fx)
    assert lkr_sum.principal_lkr_equiv == 300_000.0
    assert lkr_sum.total_principal_lkr_equiv == 100_000.0
    assert lkr_sum.remaining_principal_balance == 200_000.0
    assert lkr_sum.remaining_balance_lkr_equiv == 200_000.0
    assert lkr_sum.total_service_lkr_equiv == 119_500.0

    # Mixed USD/LKR oracle: 500 USD = 160,000 LKR; 64,000 LKR repaid = 200 USD -> rem 300 USD
    mixed_natives = to_native_amounts(mixed_spec)
    assert "remaining_principal_balance" not in mixed_natives
    mixed_sum = reconcile_facility_schedule(mixed_spec, lkr_per_usd=fx)
    assert math.isclose(mixed_sum.principal_lkr_equiv, 160_000.0)
    assert math.isclose(mixed_sum.total_principal_lkr_equiv, 64_000.0)
    assert math.isclose(mixed_sum.remaining_balance_lkr_equiv, 96_000.0)
    assert math.isclose(mixed_sum.remaining_principal_balance, 300.0)
    assert math.isclose(mixed_sum.total_service_lkr_equiv, 77_440.0)

    # Mixed-currency over-repayment fails loudly at reconciliation time
    with pytest.raises(ValueError, match="LKR-equivalent principal repayment"):
        reconcile_facility_schedule(mixed_spec, lkr_per_usd=100.0)


def test_extract_lowercase_and_omegaconf_block() -> None:
    omega_cfg = OmegaConf.create(
        {
            "financing_terms": {
                "facilities": {
                    "enabled": True,
                    "facilities": [
                        _usd_facility_dict(
                            evidence_tier="facility_agreement",
                            source_reference="Executed FA-2026-09",
                        )
                    ],
                }
            }
        }
    )
    block = extract_facilities_block(omega_cfg)  # type: ignore[arg-type]
    assert block is not None
    assert block.enabled is True
    assert len(block.facilities) == 1
    assert block.facilities[0].source_reference == "Executed FA-2026-09"
    assert block.facilities[0].committed_schedule[0].payment_date == date(2027, 6, 30)


def test_within_tolerance_principal_dust_and_immutability() -> None:
    spec = FacilityInputSpec.model_validate(
        _usd_facility_dict(
            principal_amount=100.0,
            committed_schedule=[
                {
                    "payment_date": "2027-06-30",
                    "principal_repayment": 100.0000005,
                }
            ],
        )
    )
    summary = reconcile_facility_schedule(spec, lkr_per_usd=300.0)
    assert summary.remaining_principal_balance == 0.0
    assert summary.remaining_balance_lkr_equiv == 0.0

    with pytest.raises(ValidationError):
        spec.principal_amount = 200.0  # type: ignore[misc]

    block = FinancingFacilitiesBlock(enabled=True, facilities=(spec,))
    with pytest.raises(ValidationError):
        block.finance_eligible = True  # type: ignore[misc]


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"facility_id": ""}, "facility_id"),
        ({"facility_id": "bad id"}, "facility_id"),
        ({"facility_id": "fac\n"}, "facility_id"),
        ({"facility_id": "-bad"}, "facility_id"),
        ({"facility_id": "A" * 65}, "facility_id"),
        ({"label": "   "}, "label"),
        ({"label": "x" * 201}, "label"),
        ({"label": 123}, "label"),
        ({"denomination_currency": "EUR"}, "denomination_currency"),
        ({"repayment_currency": "usd"}, "repayment_currency"),
        ({"principal_amount": 0.0}, "strictly positive"),
        ({"principal_amount": -10.0}, "strictly positive"),
        ({"principal_amount": float("nan")}, "finite"),
        ({"principal_amount": float("inf")}, "finite"),
        ({"principal_amount": True}, "bool/string rejected"),
        ({"principal_amount": "1000"}, "bool/string rejected"),
        ({"principal_amount": 10**400}, "overflows"),
        ({"interest_rate_pct": -0.1}, "non-negative"),
        ({"interest_rate_pct": 100.01}, "<= 100.0"),
        ({"interest_rate_pct": False}, "bool/string rejected"),
        ({"tenor_years": 0}, "greater than or equal to 1"),
        ({"tenor_years": 41}, "less than or equal to 40"),
        ({"tenor_years": True}, "int"),
        ({"tenor_years": 10.0}, "int"),
        ({"grace_period_years": -1}, "greater than or equal to 0"),
        ({"grace_period_years": 10}, "strictly less than tenor_years"),
        ({"evidence_tier": "rumor"}, "evidence_tier"),
        ({"evidence_tier": "indicative"}, "non-default source_reference"),
        (
            {
                "evidence_tier": "executed_term_sheet",
                "source_reference": DEFAULT_ASSUMPTION_SOURCE_REFERENCE,
            },
            "non-default source_reference",
        ),
        (
            {"evidence_tier": "facility_agreement", "source_reference": "  "},
            "non-empty string",
        ),
        ({"committed_schedule": "not-a-list"}, "list or tuple"),
        ({"committed_schedule": {"a": 1}}, "list or tuple"),
        (
            {
                "committed_schedule": [
                    {"payment_date": "2027-06-30", "principal_repayment": 10.0},
                    {"payment_date": "2027-06-30", "principal_repayment": 10.0},
                ]
            },
            "strictly after",
        ),
        (
            {
                "committed_schedule": [
                    {"payment_date": "2027-12-31", "principal_repayment": 10.0},
                    {"payment_date": "2027-06-30", "principal_repayment": 10.0},
                ]
            },
            "strictly after",
        ),
        (
            {
                "committed_schedule": [
                    {"payment_date": "2027-06-30", "principal_repayment": 600.0},
                    {"payment_date": "2027-12-31", "principal_repayment": 400.01},
                ]
            },
            "exceeds principal_amount",
        ),
        ({"extra_key": 1}, "Extra inputs are not permitted"),
    ],
)
def test_facility_spec_rejects_hostile_inputs(
    overrides: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        FacilityInputSpec.model_validate(_usd_facility_dict(**overrides))


@pytest.mark.parametrize(
    ("bad_date", "match"),
    [
        (datetime(2027, 6, 30, 12, 0), "not datetime"),
        ("2027-06-30\n", "ISO YYYY-MM-DD"),
        ("2027-02-30", "valid calendar date"),
        ("30-06-2027", "ISO YYYY-MM-DD"),
        (20270630, "ISO YYYY-MM-DD"),
    ],
)
def test_schedule_row_date_and_amount_guards(bad_date: Any, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        FacilityScheduleRow.model_validate({"payment_date": bad_date})
    with pytest.raises(ValidationError, match="non-negative"):
        FacilityScheduleRow.model_validate(
            {"payment_date": date(2027, 6, 30), "fee_payment": -1.0}
        )
    with pytest.raises(ValidationError, match="bool/string rejected"):
        FacilityScheduleRow.model_validate(
            {"payment_date": date(2027, 6, 30), "interest_payment": True}
        )


def test_facilities_block_and_extractor_and_schema_guard_refusals() -> None:
    with pytest.raises(ValidationError, match="non-empty"):
        FinancingFacilitiesBlock.model_validate({"enabled": True, "facilities": []})
    with pytest.raises(ValidationError, match="duplicate facility_id"):
        FinancingFacilitiesBlock.model_validate(
            {
                "enabled": False,
                "facilities": [_usd_facility_dict(), _usd_facility_dict()],
            }
        )
    with pytest.raises(ValidationError, match="must remain False"):
        FinancingFacilitiesBlock.model_validate(
            {"authenticated_lender_commitment": True}
        )
    with pytest.raises(ValidationError, match="must remain False"):
        FinancingFacilitiesBlock.model_validate({"finance_eligible": True})
    with pytest.raises(ValidationError, match="strict bool"):
        FinancingFacilitiesBlock.model_validate({"enabled": 1})
    with pytest.raises(ValidationError, match="strict bool"):
        FinancingFacilitiesBlock.model_validate({"finance_eligible": 0})
    with pytest.raises(ValidationError, match="list or tuple"):
        FinancingFacilitiesBlock.model_validate({"facilities": "bad"})

    with pytest.raises(ValueError, match="mapping"):
        extract_facilities_block("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="ambiguous duplicate"):
        extract_facilities_block({"Financing_Terms": {}, "financing_terms": {}})
    with pytest.raises(ValueError, match="duplicate 'facilities'"):
        extract_facilities_block(
            {"Financing_Terms": {"facilities": {}, "Facilities": {}}}
        )
    with pytest.raises(ValueError, match="must be a mapping"):
        extract_facilities_block({"Financing_Terms": {"facilities": None}})

    with pytest.raises(ValueError, match="FacilityInputSpec"):
        row_to_native_amounts({}, FacilityScheduleRow(payment_date=date(2027, 1, 1)))  # type: ignore[arg-type]
    spec = FacilityInputSpec.model_validate(_usd_facility_dict())
    with pytest.raises(ValueError, match="FacilityScheduleRow"):
        row_to_native_amounts(spec, {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="FacilityInputSpec"):
        to_native_amounts({})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="FacilityInputSpec"):
        reconcile_facility_schedule({}, lkr_per_usd=300.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="strictly positive"):
        reconcile_facility_schedule(spec, lkr_per_usd=0.0)
    with pytest.raises(ValueError, match="bool/string rejected"):
        reconcile_facility_schedule(spec, lkr_per_usd=True)  # type: ignore[arg-type]

    # Pre-flight schema_guard surfaces malformed Financing_Terms.facilities.
    bad_cfg = copy.deepcopy(dict(load_scenario_config(str(LENDER_SCENARIO))))
    bad_cfg["Financing_Terms"] = dict(bad_cfg["Financing_Terms"])
    bad_cfg["Financing_Terms"]["facilities"] = {"enabled": True, "facilities": []}
    with pytest.raises(ConfigValidationError, match="non-empty"):
        validate_config_for_v14(
            bad_cfg, config_path=str(LENDER_SCENARIO), modules=["debt", "cashflow"]
        )


@pytest.mark.parametrize(
    "scenario",
    [
        "dutchbay_lendercase_2025Q4.yaml",
        "blue_whale_wind_lot5b_2026.yaml",
        "nso250_ltl_unit_base.yaml",
    ],
)
def test_a_run_refuses_a_facility_list_that_claims_to_be_used(scenario: str) -> None:
    path = str(LENDER_SCENARIO.parent / scenario)
    listed = [_usd_facility_dict()]
    recorded = {"Financing_Terms": {"facilities": {"enabled": False}}}
    recorded["Financing_Terms"]["facilities"]["facilities"] = listed  # type: ignore[assignment]
    block = recorded_facilities_block(recorded)
    assert block is not None and len(block.facilities) == 1
    assert recorded_facilities_block({"Financing_Terms": {}}) is None
    assert recorded_facilities_block({"Financing_Terms": {"facilities": {}}})

    for facilities, match in (
        ({"enabled": True, "facilities": listed}, "enabled: true is refused"),
        ({"facilities": listed}, "does not state enabled"),
    ):
        cfg = copy.deepcopy(dict(load_scenario_config(path)))
        cfg["Financing_Terms"] = {**cfg["Financing_Terms"], "facilities": facilities}
        with pytest.raises(ConfigValidationError, match=match):
            validate_config_for_v14(cfg, config_path=path, modules=["debt", "cashflow"])
