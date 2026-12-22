"""Tests for default-off OECD BEPS Pillar Two GloBE/QDMTT overlay (#2653).

``TEST-01`` independent oracles:
- Inactive default-off (``enabled=False``) and domestic non-MNE identities.
- Closed-form tax-holiday clawback (0% ETR, 5%/5% SBIE, 15% QDMTT).
- Partial ETR (8% -> 7% top-up) with QDMTT disabled -> IIR/UTPR allocation.
- High-tax (ETR >= 15%), loss year (GloBE income <= 0), and SBIE > income zeros.
- Bridge test consuming a real sealed ``TaxScheduleResult`` from
  ``finance.tax_regime_registry``.
"""

from __future__ import annotations

import math
from fractions import Fraction as F
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.lk_statutory_ledger import ProjectTaxScope, TaxAsset
from finance.pillar_two_globe import (
    DEFAULT_CONFIG_PATH,
    PillarTwoAnnualInput,
    PillarTwoDefaults,
    PillarTwoGlobeOverlaySpec,
    PillarTwoOverlayError,
    evaluate_pillar_two_overlay,
    evaluate_tax_schedule_pillar_two,
    load_pillar_two_defaults,
)
from finance.tax_regime_registry import (
    AnnualBookAndTaxPeriodInput,
    TaxRegimeInput,
    get_tax_regime,
)


def _sample_lk_schedule() -> Any:
    regime = get_tax_regime("lk_ird_2026")
    scope = ProjectTaxScope(
        project_id="proj-2653",
        taxpayer_id="SPV-A",
        jurisdiction="LK",
        source_pack="lk_ird_2026",
        applicability_reference="synthetic applicability",
        complete_population_reference="complete synthetic population",
        ordinary_single_business_no_relief=True,
    )
    assets = (
        TaxAsset(
            asset_id="gen-plant",
            statutory_class=3,
            cost_lkr=F(100_000_000),
            first_owned_used_year=2026,
            classification_evidence="synthetic statutory class",
            ownership_use_evidence="owned and used throughout",
        ),
    )
    period = AnnualBookAndTaxPeriodInput(
        year=2026,
        ebitda=F(30_000_000),
        book_depreciation=F(5_000_000),
        interest_expense=F(5_000_000),
        debt_instrument_value=F(50_000_000),
        issued_capital_and_reserves=F(50_000_000),
        cross_border_interest_paid=F(0),
        dividends_declared=F(0),
        cross_border_service_fees=F(0),
        evidence_ref="synthetic-ev-2026",
    )
    regime_input = TaxRegimeInput(
        project_id="proj-2653",
        taxpayer_entity="SPV-A",
        currency="LKR",
        periods=(period,),
        lk_assets=assets,
        lk_scope=scope,
    )
    return regime.assess_tax_schedule(regime_input)


def test_inactive_default_off_and_non_mne_identity() -> None:
    inputs = [
        PillarTwoAnnualInput(
            year=1,
            globe_income=10_000_000.0,
            adjusted_covered_taxes=0.0,
            eligible_payroll=1_000_000.0,
            eligible_tangible_assets=40_000_000.0,
            pre_topup_cfads=8_500_000.0,
        )
    ]
    for spec in (
        PillarTwoGlobeOverlaySpec(jurisdiction_code="LK"),
        PillarTwoGlobeOverlaySpec(
            enabled=True, mne_threshold_met=False, jurisdiction_code="LK"
        ),
    ):
        res = evaluate_pillar_two_overlay(spec, inputs)
        assert res.active is False
        assert res.schema_id == "dutchbay.tax.pillar_two_overlay.v1"
        assert res.hold_union == HOLD_UNION
        assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE
        assert res.tax_advice_verified is False
        assert res.finance_eligible is False
        assert res.release_authorized is False
        assert res.total_topup_tax == 0.0
        assert res.total_qdmtt_payable == 0.0
        assert res.total_iir_utpr_payable == 0.0
        assert res.total_post_topup_cfads == res.total_pre_topup_cfads
        assert res.rows[0].post_topup_cfads == 8_500_000.0


def test_tax_holiday_clawback_oracle_qdmtt() -> None:
    spec = PillarTwoGlobeOverlaySpec(
        enabled=True, mne_threshold_met=True, jurisdiction_code="LK"
    )
    res = evaluate_pillar_two_overlay(
        spec,
        [
            PillarTwoAnnualInput(
                year=1,
                globe_income=10_000_000.0,
                adjusted_covered_taxes=0.0,
                eligible_payroll=1_000_000.0,
                eligible_tangible_assets=40_000_000.0,
                pre_topup_cfads=9_000_000.0,
            )
        ],
    )
    # SBIE = 5% * 1M + 5% * 40M = 50,000 + 2,000,000 = 2,050,000
    # Excess profit = 10,000,000 - 2,050,000 = 7,950,000
    # Top-up tax = 15% * 7,950,000 = 1,192,500
    assert res.active is True
    assert math.isclose(res.total_sbie_carveout, 2_050_000.0, rel_tol=1e-12)
    assert math.isclose(res.total_excess_profit, 7_950_000.0, rel_tol=1e-12)
    assert math.isclose(res.total_topup_tax, 1_192_500.0, rel_tol=1e-12)
    assert math.isclose(res.total_qdmtt_payable, 1_192_500.0, rel_tol=1e-12)
    assert res.total_iir_utpr_payable == 0.0
    assert math.isclose(res.total_post_topup_cfads or 0.0, 7_807_500.0, rel_tol=1e-12)
    assert res.rows[0].etr_pct == 0.0
    assert res.rows[0].topup_tax_rate_pct == 15.0
    assert res.weighted_pre_topup_etr_pct == 0.0
    assert math.isclose(res.weighted_post_topup_etr_pct or 0.0, 11.925, rel_tol=1e-12)


def test_partial_etr_iir_utpr_and_negative_etr_floor() -> None:
    spec = PillarTwoGlobeOverlaySpec(
        enabled=True,
        mne_threshold_met=True,
        jurisdiction_code="GB_SCT",
        qdmtt_enabled=False,
    )
    res = evaluate_pillar_two_overlay(
        spec,
        [
            # Year 1: 8% ETR -> 7% top-up rate on 10M excess = 700,000
            PillarTwoAnnualInput(
                year=1,
                globe_income=10_000_000.0,
                adjusted_covered_taxes=800_000.0,
            ),
            # Year 2: negative covered tax -> floored at 0% ETR, capped at 15% top-up
            PillarTwoAnnualInput(
                year=2,
                globe_income=1_000_000.0,
                adjusted_covered_taxes=-100_000.0,
            ),
        ],
    )
    assert math.isclose(res.rows[0].etr_pct or 0.0, 8.0, rel_tol=1e-12)
    assert math.isclose(res.rows[0].topup_tax_rate_pct, 7.0, rel_tol=1e-12)
    assert math.isclose(res.rows[0].topup_tax, 700_000.0, rel_tol=1e-12)
    assert math.isclose(res.rows[1].topup_tax_rate_pct, 15.0, rel_tol=1e-12)
    assert math.isclose(res.rows[1].topup_tax, 150_000.0, rel_tol=1e-12)
    assert res.total_qdmtt_payable == 0.0
    assert math.isclose(res.total_iir_utpr_payable, 850_000.0, rel_tol=1e-12)
    assert res.total_pre_topup_cfads is None
    assert res.total_post_topup_cfads is None


def test_high_tax_loss_year_and_sbie_exceeds_income() -> None:
    spec = PillarTwoGlobeOverlaySpec(
        enabled=True, mne_threshold_met=True, jurisdiction_code="US"
    )
    res = evaluate_pillar_two_overlay(
        spec,
        [
            # High-tax (20% ETR >= 15%) -> zero top-up
            PillarTwoAnnualInput(
                year=1,
                globe_income=1_000_000.0,
                adjusted_covered_taxes=200_000.0,
            ),
            # Loss year (<= 0) -> None ETR, zero top-up
            PillarTwoAnnualInput(
                year=2,
                globe_income=-500_000.0,
                adjusted_covered_taxes=0.0,
            ),
            # SBIE (5% * 100M = 5M) > income (2M) -> zero excess profit, zero top-up
            PillarTwoAnnualInput(
                year=3,
                globe_income=2_000_000.0,
                adjusted_covered_taxes=0.0,
                eligible_tangible_assets=100_000_000.0,
            ),
        ],
    )
    assert res.total_topup_tax == 0.0
    assert res.rows[0].topup_tax == 0.0
    assert res.rows[1].etr_pct is None
    assert res.rows[1].excess_profit == 0.0
    assert res.rows[2].excess_profit == 0.0

    # All-loss series -> weighted ETRs are None.
    loss_only = evaluate_pillar_two_overlay(
        spec,
        [PillarTwoAnnualInput(year=1, globe_income=0.0, adjusted_covered_taxes=0.0)],
    )
    assert loss_only.weighted_pre_topup_etr_pct is None
    assert loss_only.weighted_post_topup_etr_pct is None


def test_bridge_with_real_tax_schedule_result() -> None:
    schedule = _sample_lk_schedule()
    spec = PillarTwoGlobeOverlaySpec(
        enabled=True, mne_threshold_met=True, jurisdiction_code="LK"
    )
    res = evaluate_tax_schedule_pillar_two(
        schedule,
        spec,
        eligible_payroll_by_year={2026: 1_000_000.0},
        eligible_tangible_assets_by_year={2026: 20_000_000.0},
        pre_topup_cfads_by_year={2026: 25_000_000.0},
    )
    row = schedule.annual_rows[0]
    expected_income = float(row.ebitda - row.book_depreciation - row.interest_expense)
    expected_covered = float(row.cash_tax_payable + row.deferred_tax_movement)
    assert math.isclose(res.total_globe_income, expected_income, rel_tol=1e-12)
    assert math.isclose(res.total_covered_taxes, expected_covered, rel_tol=1e-12)
    assert math.isclose(res.total_sbie_carveout, 1_050_000.0, rel_tol=1e-12)
    assert res.total_pre_topup_cfads == 25_000_000.0

    with pytest.raises(PillarTwoOverlayError, match="TaxScheduleResult"):
        evaluate_tax_schedule_pillar_two({}, spec)  # type: ignore[arg-type]
    with pytest.raises(PillarTwoOverlayError, match="unknown year"):
        evaluate_tax_schedule_pillar_two(
            schedule, spec, eligible_payroll_by_year={2099: 1.0}
        )
    with pytest.raises(PillarTwoOverlayError, match="strict ints"):
        evaluate_tax_schedule_pillar_two(
            schedule, spec, eligible_payroll_by_year={True: 1.0}
        )
    with pytest.raises(PillarTwoOverlayError, match="mapping"):
        evaluate_tax_schedule_pillar_two(
            schedule, spec, eligible_payroll_by_year=[]  # type: ignore[arg-type]
        )
    with pytest.raises(PillarTwoOverlayError, match="missing schedule years"):
        evaluate_tax_schedule_pillar_two(schedule, spec, pre_topup_cfads_by_year={})


def test_yaml_loader_guards(tmp_path: Path) -> None:
    cfg = load_pillar_two_defaults(DEFAULT_CONFIG_PATH)
    assert cfg.default_minimum_etr_pct == 15.0
    assert cfg.mne_revenue_threshold_eur_m == 750.0

    real = tmp_path / "defaults.yaml"
    real.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    with pytest.raises(PillarTwoOverlayError, match="symlink"):
        load_pillar_two_defaults(link)
    with pytest.raises(PillarTwoOverlayError, match="regular file"):
        load_pillar_two_defaults(tmp_path / "missing.yaml")

    huge = tmp_path / "huge.yaml"
    huge.write_text("a: " + ("x" * 66_000), encoding="utf-8")
    with pytest.raises(PillarTwoOverlayError, match="byte limit"):
        load_pillar_two_defaults(huge)

    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(PillarTwoOverlayError, match="valid UTF-8"):
        load_pillar_two_defaults(bad_utf8)

    bad_yaml = tmp_path / "bad_yaml.yaml"
    bad_yaml.write_text("default_minimum_etr_pct: [unclosed", encoding="utf-8")
    with pytest.raises(PillarTwoOverlayError, match="invalid YAML"):
        load_pillar_two_defaults(bad_yaml)

    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "default_minimum_etr_pct: 15.0\ndefault_minimum_etr_pct: 15.0\n",
        encoding="utf-8",
    )
    with pytest.raises(PillarTwoOverlayError, match="duplicate key"):
        load_pillar_two_defaults(dup_yaml)

    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(PillarTwoOverlayError, match="YAML mapping"):
        load_pillar_two_defaults(list_yaml)

    bad_doc = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    bad_doc["default_minimum_etr_pct"] = 99.0
    bad_file = tmp_path / "bad_bounds.yaml"
    bad_file.write_text(yaml.safe_dump(bad_doc), encoding="utf-8")
    with pytest.raises(PillarTwoOverlayError, match="outside configured bounds"):
        load_pillar_two_defaults(bad_file)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"enabled": "yes"}, "strict bool"),
        ({"mne_threshold_met": 1}, "strict bool"),
        ({"qdmtt_enabled": 0}, "strict bool"),
        ({"tax_advice_verified": True}, "strictly False"),
        ({"finance_eligible": True}, "strictly False"),
        ({"release_authorized": True}, "strictly False"),
        ({"jurisdiction_code": "lk"}, "jurisdiction_code"),
        ({"jurisdiction_code": "L"}, "jurisdiction_code"),
        ({"minimum_etr_pct": -1.0}, "non-negative"),
        ({"minimum_etr_pct": 51.0}, "minimum_etr_pct"),
        ({"minimum_etr_pct": True}, "bool/string rejected"),
        ({"minimum_etr_pct": float("nan")}, "finite"),
        ({"minimum_etr_pct": 10**400}, "overflows"),
        ({"sbie_payroll_rate_pct": 101.0}, "sbie_payroll_rate_pct"),
        ({"sbie_tangible_asset_rate_pct": -0.5}, "non-negative"),
        ({"extra_key": 1}, "Extra inputs are not permitted"),
    ],
)
def test_spec_rejects_hostile_inputs(overrides: dict[str, Any], match: str) -> None:
    base: dict[str, Any] = {"jurisdiction_code": "LK"}
    base.update(overrides)
    with pytest.raises(ValidationError, match=match):
        PillarTwoGlobeOverlaySpec.model_validate(base)


def test_annual_input_and_evaluator_refusals_and_immutability() -> None:
    with pytest.raises(ValidationError, match=">= 1"):
        PillarTwoAnnualInput(year=0, globe_income=1.0, adjusted_covered_taxes=0.0)
    with pytest.raises(ValidationError, match="non-negative"):
        PillarTwoAnnualInput(
            year=1, globe_income=1.0, adjusted_covered_taxes=0.0, eligible_payroll=-1.0
        )
    with pytest.raises(ValidationError, match="non-negative"):
        PillarTwoAnnualInput(
            year=1,
            globe_income=1.0,
            adjusted_covered_taxes=0.0,
            eligible_tangible_assets=-1.0,
        )
    with pytest.raises(ValidationError, match="bool/string rejected"):
        PillarTwoAnnualInput(
            year=1,
            globe_income=True,
            adjusted_covered_taxes=0.0,
        )
    with pytest.raises(ValidationError, match="finite"):
        PillarTwoAnnualInput(
            year=1, globe_income=float("inf"), adjusted_covered_taxes=0.0
        )

    spec = PillarTwoGlobeOverlaySpec(jurisdiction_code="LK")
    row = PillarTwoAnnualInput(year=1, globe_income=100.0, adjusted_covered_taxes=0.0)
    with pytest.raises(PillarTwoOverlayError, match="PillarTwoGlobeOverlaySpec"):
        evaluate_pillar_two_overlay({}, [row])  # type: ignore[arg-type]
    with pytest.raises(PillarTwoOverlayError, match="sequence"):
        evaluate_pillar_two_overlay(spec, "bad")  # type: ignore[arg-type]
    with pytest.raises(PillarTwoOverlayError, match="non-empty"):
        evaluate_pillar_two_overlay(spec, [])
    with pytest.raises(PillarTwoOverlayError, match="PillarTwoDefaults"):
        evaluate_pillar_two_overlay(spec, [row], defaults={})  # type: ignore[arg-type]
    with pytest.raises(PillarTwoOverlayError, match="PillarTwoAnnualInput"):
        evaluate_pillar_two_overlay(spec, [{}])  # type: ignore[list-item]
    with pytest.raises(PillarTwoOverlayError, match="duplicate year"):
        evaluate_pillar_two_overlay(spec, [row, row])
    with pytest.raises(PillarTwoOverlayError, match="pre_topup_cfads"):
        evaluate_pillar_two_overlay(
            spec,
            [
                PillarTwoAnnualInput(
                    year=1,
                    globe_income=100.0,
                    adjusted_covered_taxes=0.0,
                    pre_topup_cfads=50.0,
                ),
                PillarTwoAnnualInput(
                    year=2,
                    globe_income=100.0,
                    adjusted_covered_taxes=0.0,
                    pre_topup_cfads=None,
                ),
            ],
        )

    res = evaluate_pillar_two_overlay(spec, [row])
    with pytest.raises(ValidationError):
        res.tax_advice_verified = True  # type: ignore[misc, assignment]
    assert isinstance(load_pillar_two_defaults(), PillarTwoDefaults)


def test_tax_schedule_bridge_rejects_tampered_seal_and_forged_flags() -> None:
    """A2660-01: evaluate_tax_schedule_pillar_two must enforce verify_tax_schedule_result."""
    from dataclasses import replace

    schedule = _sample_lk_schedule()
    spec = PillarTwoGlobeOverlaySpec(
        enabled=True, mne_threshold_met=True, jurisdiction_code="LK"
    )

    tampered_sha = replace(schedule, schedule_sha256="0" * 64)
    with pytest.raises(PillarTwoOverlayError, match="seal/integrity verification"):
        evaluate_tax_schedule_pillar_two(tampered_sha, spec)

    stripped_hold = replace(schedule, hold_union=())
    with pytest.raises(PillarTwoOverlayError, match="seal/integrity verification"):
        evaluate_tax_schedule_pillar_two(stripped_hold, spec)

    for field_name in ("bankable", "release_authorized"):
        forged = replace(schedule)
        object.__setattr__(forged, field_name, True)
        with pytest.raises(PillarTwoOverlayError, match="seal/integrity verification"):
            evaluate_tax_schedule_pillar_two(forged, spec)


def test_overflow_and_non_finite_intermediates_fail_closed() -> None:
    """A2660-02: overflows and non-finite intermediates must raise PillarTwoOverlayError."""
    spec_50 = PillarTwoGlobeOverlaySpec(
        enabled=True,
        mne_threshold_met=True,
        jurisdiction_code="LK",
        minimum_etr_pct=50.0,
    )
    with pytest.raises(PillarTwoOverlayError, match="non-finite"):
        evaluate_pillar_two_overlay(
            spec_50,
            [
                PillarTwoAnnualInput(
                    year=1,
                    globe_income=1.7e308,
                    adjusted_covered_taxes=0.0,
                    pre_topup_cfads=-1.7e308,
                )
            ],
        )

    spec_std = PillarTwoGlobeOverlaySpec(
        enabled=True,
        mne_threshold_met=True,
        jurisdiction_code="LK",
    )
    with pytest.raises(PillarTwoOverlayError, match="non-finite"):
        evaluate_pillar_two_overlay(
            spec_std,
            [
                PillarTwoAnnualInput(
                    year=1,
                    globe_income=1e-308,
                    adjusted_covered_taxes=1e308,
                )
            ],
        )

    spec_100 = PillarTwoGlobeOverlaySpec(
        enabled=True,
        mne_threshold_met=True,
        jurisdiction_code="LK",
        sbie_payroll_rate_pct=100.0,
        sbie_tangible_asset_rate_pct=100.0,
    )
    with pytest.raises(PillarTwoOverlayError, match="overflow"):
        evaluate_pillar_two_overlay(
            spec_100,
            [
                PillarTwoAnnualInput(
                    year=1,
                    globe_income=100.0,
                    adjusted_covered_taxes=0.0,
                    eligible_payroll=1e308,
                    eligible_tangible_assets=1e308,
                )
            ],
        )

    # Overflow converting extreme Fraction from TaxScheduleResult.
    from finance.pillar_two_globe import _safe_float

    with pytest.raises(PillarTwoOverlayError, match="overflow"):
        _safe_float(10**400, label="huge_fraction")
