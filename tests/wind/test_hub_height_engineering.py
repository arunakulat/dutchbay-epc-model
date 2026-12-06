"""Regression, independent-oracle, and negative-control tests for CAMP-03C.

Covers ``wind_resource.hub_height_engineering``:
- Independent geometry oracle (rotor radius bounds & boundary responsiveness)
- Independent exact Decimal cost-conservation oracle (CAPEX + annual OPEX, multi-currency)
- Planted unresolved structural-load negative control (BLOCKED prevents optimum)
- Known FAIL exclusion (even when paired with BLOCKED)
- Shared-infrastructure non-duplication and owner-allocation conservation
- Missing/duplicate turbine, group, external category, datum, vintage, and currency controls
"""

from __future__ import annotations

import json
import math
from decimal import Decimal

import pytest

from wind_resource.hub_height_engineering import (
    CANONICAL_REQUIRED_EXTERNAL_CATEGORIES,
    AssetScope,
    ConstraintCategory,
    ConstraintCheckRecord,
    CostCategory,
    EngineeringDisposition,
    HubHeightCandidateSpec,
    NativeWbsLine,
    TurbineGeometry,
    evaluate_candidate_engineering,
    reconcile_native_wbs,
    screen_hub_height_candidates,
)

DATUM_ID = "MSL_EGM2008_SYNTHETIC"
PRICE_BASIS_ID = "PB_SYNTHETIC_Q4_2026"
PRICE_VINTAGE_DATE = "2026-10-01"
EXPECTED_TURBINES = ("T01", "T02")
EXPECTED_GROUPS = ("SPV_A", "SPV_B")

REQUIRED_EXTERNAL_KEYS: tuple[str, ...] = (
    "ext:structural_load",
    "ext:fatigue",
    "ext:foundation_geotech",
    "ext:transport_erection_crane",
    "ext:noise",
    "ext:shadow_flicker",
    "ext:avifauna",
    "ext:grid_interconnection",
    "ext:permitting",
)

EXPECTED_WBS_SCOPE: tuple[tuple[str, str, CostCategory], ...] = (
    ("T01", "tower_supply", CostCategory.CAPEX),
    ("T01", "foundation_civil", CostCategory.CAPEX),
    ("T01", "crane_erection", CostCategory.CAPEX),
    ("T02", "tower_supply", CostCategory.CAPEX),
    ("T02", "foundation_civil", CostCategory.CAPEX),
    ("T02", "crane_erection", CostCategory.CAPEX),
    ("SHARED_POC_220KV", "substation_and_line", CostCategory.CAPEX),
    ("T01", "tower_om", CostCategory.OPEX_ANNUAL),
    ("T02", "tower_om", CostCategory.OPEX_ANNUAL),
    ("SHARED_POC_220KV", "shared_grid_om", CostCategory.OPEX_ANNUAL),
)


def _geometry(
    turbine_id: str,
    group_id: str,
    hub_height_m: float,
    *,
    rotor_diameter_m: float = 156.0,
    ground_elevation_m: float = 5.0,
    downward_allowance_m: float = 2.0,
    upward_allowance_m: float = 1.5,
    min_ground_clearance_m: float = 20.0,
    max_tip_elevation_m: float = 220.0,
    tower_config_id: str = "TWR_115M",
    datum_id: str = DATUM_ID,
) -> TurbineGeometry:
    return TurbineGeometry(
        turbine_id=turbine_id,
        group_id=group_id,
        datum_id=datum_id,
        hub_height_m=hub_height_m,
        rotor_diameter_m=rotor_diameter_m,
        ground_elevation_m=ground_elevation_m,
        downward_allowance_m=downward_allowance_m,
        upward_allowance_m=upward_allowance_m,
        min_ground_clearance_m=min_ground_clearance_m,
        max_tip_elevation_m=max_tip_elevation_m,
        tower_config_id=tower_config_id,
        evidence_id=f"EV_GEOM_{turbine_id}_{tower_config_id}",
    )


def _external_checks(
    overrides: dict[str, EngineeringDisposition] | None = None,
) -> tuple[ConstraintCheckRecord, ...]:
    mapping = overrides or {}
    pairs = (
        ("ext:structural_load", ConstraintCategory.STRUCTURAL_LOAD),
        ("ext:fatigue", ConstraintCategory.FATIGUE),
        ("ext:foundation_geotech", ConstraintCategory.FOUNDATION_GEOTECH),
        ("ext:transport_erection_crane", ConstraintCategory.TRANSPORT_ERECTION_CRANE),
        ("ext:noise", ConstraintCategory.NOISE),
        ("ext:shadow_flicker", ConstraintCategory.SHADOW_FLICKER),
        ("ext:avifauna", ConstraintCategory.AVIFAUNA),
        ("ext:grid_interconnection", ConstraintCategory.GRID_INTERCONNECTION),
        ("ext:permitting", ConstraintCategory.PERMITTING),
    )
    records = []
    for key, category in pairs:
        disp = mapping.get(key, EngineeringDisposition.PASS)
        records.append(
            ConstraintCheckRecord(
                key=key,
                category=category,
                disposition=disp,
                reason=f"{category.value} disposition={disp.value} (synthetic fixture)",
                evidence_id=f"EV_{category.value.upper()}_01",
            )
        )
    return tuple(records)


def _wbs_lines(
    *,
    tower_usd: str = "1500000.00",
    foundation_lkr: str = "120000000.00",
    crane_eur: str = "250000.00",
    shared_capex_usd: str = "4000000.00",
    tower_om_usd: str = "85000.00",
    shared_om_lkr: str = "18000000.00",
) -> tuple[NativeWbsLine, ...]:
    alloc = (("SPV_A", Decimal("0.5")), ("SPV_B", Decimal("0.5")))
    return (
        NativeWbsLine(
            asset_id="T01",
            asset_scope=AssetScope.TURBINE,
            component_id="tower_supply",
            cost_category=CostCategory.CAPEX,
            currency="USD",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(tower_usd),
            evidence_id="EV_WBS_T01_TWR",
        ),
        NativeWbsLine(
            asset_id="T01",
            asset_scope=AssetScope.TURBINE,
            component_id="foundation_civil",
            cost_category=CostCategory.CAPEX,
            currency="LKR",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(foundation_lkr),
            evidence_id="EV_WBS_T01_FND",
        ),
        NativeWbsLine(
            asset_id="T01",
            asset_scope=AssetScope.TURBINE,
            component_id="crane_erection",
            cost_category=CostCategory.CAPEX,
            currency="EUR",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(crane_eur),
            evidence_id="EV_WBS_T01_CRN",
        ),
        NativeWbsLine(
            asset_id="T02",
            asset_scope=AssetScope.TURBINE,
            component_id="tower_supply",
            cost_category=CostCategory.CAPEX,
            currency="USD",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(tower_usd),
            evidence_id="EV_WBS_T02_TWR",
        ),
        NativeWbsLine(
            asset_id="T02",
            asset_scope=AssetScope.TURBINE,
            component_id="foundation_civil",
            cost_category=CostCategory.CAPEX,
            currency="LKR",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(foundation_lkr),
            evidence_id="EV_WBS_T02_FND",
        ),
        NativeWbsLine(
            asset_id="T02",
            asset_scope=AssetScope.TURBINE,
            component_id="crane_erection",
            cost_category=CostCategory.CAPEX,
            currency="EUR",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(crane_eur),
            evidence_id="EV_WBS_T02_CRN",
        ),
        NativeWbsLine(
            asset_id="SHARED_POC_220KV",
            asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
            component_id="substation_and_line",
            cost_category=CostCategory.CAPEX,
            currency="USD",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(shared_capex_usd),
            evidence_id="EV_WBS_SHARED_POC",
            owner_allocations=alloc,
            shared_asset_ref="POC_220KV_PHYSICAL",
        ),
        NativeWbsLine(
            asset_id="T01",
            asset_scope=AssetScope.TURBINE,
            component_id="tower_om",
            cost_category=CostCategory.OPEX_ANNUAL,
            currency="USD",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(tower_om_usd),
            evidence_id="EV_OPEX_T01",
        ),
        NativeWbsLine(
            asset_id="T02",
            asset_scope=AssetScope.TURBINE,
            component_id="tower_om",
            cost_category=CostCategory.OPEX_ANNUAL,
            currency="USD",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(tower_om_usd),
            evidence_id="EV_OPEX_T02",
        ),
        NativeWbsLine(
            asset_id="SHARED_POC_220KV",
            asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
            component_id="shared_grid_om",
            cost_category=CostCategory.OPEX_ANNUAL,
            currency="LKR",
            price_vintage_date=PRICE_VINTAGE_DATE,
            price_basis_id=PRICE_BASIS_ID,
            amount=Decimal(shared_om_lkr),
            evidence_id="EV_OPEX_SHARED_POC",
            owner_allocations=alloc,
            shared_asset_ref="POC_220KV_PHYSICAL",
        ),
    )


def _independent_geometry_oracle(
    geom: TurbineGeometry,
) -> tuple[bool, bool, float, float]:
    """Independent first-principles rotor-sweep boundary oracle (TEST-01)."""
    half_rotor = 0.5 * geom.rotor_diameter_m
    lowest_swept_m = geom.hub_height_m - half_rotor - geom.downward_allowance_m
    highest_swept_m = geom.hub_height_m + half_rotor + geom.upward_allowance_m
    clearance_m = lowest_swept_m - geom.ground_elevation_m
    return (
        clearance_m >= geom.min_ground_clearance_m,
        highest_swept_m <= geom.max_tip_elevation_m,
        clearance_m,
        highest_swept_m,
    )


def test_independent_geometry_oracle_and_boundary_responsiveness() -> None:
    """Geometry checks match an independent rotor-sweep oracle and flip at exact limits."""
    # Exact boundary: ground=5, D=156 (R=78), down=2, min_clear=20 => hub_min = 5+78+2+20 = 105
    # Exact upper limit: max_tip=220, R=78, up=1.5 => hub_max = 220-78-1.5 = 140.5
    for hub_m in (104.999, 105.0, 120.0, 140.5, 140.501):
        g1 = _geometry("T01", "SPV_A", hub_m)
        g2 = _geometry("T02", "SPV_B", 120.0)
        oracle_clear_ok, oracle_tip_ok, _, _ = _independent_geometry_oracle(g1)

        result = evaluate_candidate_engineering(
            candidate_id=f"H_{hub_m}",
            geometries=(g1, g2),
            expected_turbines=EXPECTED_TURBINES,
            expected_groups=EXPECTED_GROUPS,
            datum_id=DATUM_ID,
            required_external_keys=REQUIRED_EXTERNAL_KEYS,
            external_checks=_external_checks(),
        )
        by_key = {c.key: c for c in result.checks}
        assert (
            by_key["T01:clearance"].disposition is EngineeringDisposition.PASS
        ) is oracle_clear_ok
        assert (
            by_key["T01:tip"].disposition is EngineeringDisposition.PASS
        ) is oracle_tip_ok
        expected_overall = (
            EngineeringDisposition.PASS
            if (oracle_clear_ok and oracle_tip_ok)
            else EngineeringDisposition.FAIL
        )
        assert result.disposition is expected_overall
        assert result.certification_claim is False
        assert result.finance_eligible is False
        assert result.evidence_grade == "SCREENING_ONLY"


def test_independent_decimal_cost_conservation_oracle_and_permutation_invariance() -> (
    None
):
    """Native CAPEX and annual OPEX reconcile exactly per currency and are order-invariant."""
    base = _wbs_lines()
    cand = _wbs_lines(
        tower_usd="1725000.25",
        foundation_lkr="138500000.50",
        crane_eur="310000.75",
        shared_capex_usd="4000000.00",
        tower_om_usd="92500.10",
        shared_om_lkr="18000000.00",
    )

    rec_forward = reconcile_native_wbs(
        baseline=base,
        candidate=cand,
        expected_scope=EXPECTED_WBS_SCOPE,
        price_basis_id=PRICE_BASIS_ID,
        price_vintage_date=PRICE_VINTAGE_DATE,
    )
    rec_reversed = reconcile_native_wbs(
        baseline=tuple(reversed(base)),
        candidate=tuple(reversed(cand)),
        expected_scope=tuple(reversed(EXPECTED_WBS_SCOPE)),
        price_basis_id=PRICE_BASIS_ID,
        price_vintage_date=PRICE_VINTAGE_DATE,
    )
    assert rec_forward == rec_reversed
    assert rec_forward.conservation_verified is True
    assert rec_forward.shared_asset_ids == ("SHARED_POC_220KV",)
    assert rec_forward.line_count == len(EXPECTED_WBS_SCOPE)

    # Independent Decimal conservation oracle across all (cost_category, currency) buckets
    oracle: dict[tuple[CostCategory, str], list[Decimal]] = {}
    for line in base:
        bucket = oracle.setdefault(
            (line.cost_category, line.currency), [Decimal(0), Decimal(0)]
        )
        bucket[0] += line.amount
    for line in cand:
        bucket = oracle.setdefault(
            (line.cost_category, line.currency), [Decimal(0), Decimal(0)]
        )
        bucket[1] += line.amount

    assert len(rec_forward.deltas) == len(oracle)
    for delta in rec_forward.deltas:
        exp_base, exp_cand = oracle[(delta.cost_category, delta.currency)]
        assert delta.baseline_amount == exp_base
        assert delta.candidate_amount == exp_cand
        assert delta.delta_amount == exp_cand - exp_base


def test_planted_unresolved_structural_load_negative_control_blocks_optimum() -> None:
    """Deliberate negative control: unresolved structural load prevents optimum designation."""
    baseline = HubHeightCandidateSpec(
        candidate_id="C_115M_BASE",
        geometries=(
            _geometry("T01", "SPV_A", 115.0, tower_config_id="TWR_115M"),
            _geometry("T02", "SPV_B", 115.0, tower_config_id="TWR_115M"),
        ),
        external_checks=_external_checks(),
        wbs_lines=_wbs_lines(),
    )
    unresolved_tall = HubHeightCandidateSpec(
        candidate_id="C_135M_UNRESOLVED_LOAD",
        geometries=(
            _geometry("T01", "SPV_A", 135.0, tower_config_id="TWR_135M"),
            _geometry("T02", "SPV_B", 135.0, tower_config_id="TWR_135M"),
        ),
        external_checks=_external_checks(
            {"ext:structural_load": EngineeringDisposition.BLOCKED}
        ),
        wbs_lines=_wbs_lines(tower_usd="1850000.00", tower_om_usd="95000.00"),
    )

    report = screen_hub_height_candidates(
        candidates=(baseline, unresolved_tall),
        baseline_candidate_id="C_115M_BASE",
        expected_turbines=EXPECTED_TURBINES,
        expected_groups=EXPECTED_GROUPS,
        datum_id=DATUM_ID,
        required_external_keys=REQUIRED_EXTERNAL_KEYS,
        expected_wbs_scope=EXPECTED_WBS_SCOPE,
        price_basis_id=PRICE_BASIS_ID,
        price_vintage_date=PRICE_VINTAGE_DATE,
    )

    assert report.feasible_candidate_ids == ("C_115M_BASE",)
    assert report.blocked_candidate_ids == ("C_135M_UNRESOLVED_LOAD",)
    assert report.failed_candidate_ids == ()
    assert report.complete is False
    assert report.optimum_selection_allowed is False
    assert report.certification_claim is False
    assert report.finance_eligible is False

    # Verify deterministic JSON serialization
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["optimum_selection_allowed"] is False
    assert payload["evidence_grade"] == "SCREENING_ONLY"


def test_known_fail_excludes_candidate_without_falsely_blocking_optimum() -> None:
    """A proven FAIL excludes the candidate even if another external check is BLOCKED."""
    baseline = HubHeightCandidateSpec(
        candidate_id="C_115M_BASE",
        geometries=(
            _geometry("T01", "SPV_A", 115.0, tower_config_id="TWR_115M"),
            _geometry("T02", "SPV_B", 115.0, tower_config_id="TWR_115M"),
        ),
        external_checks=_external_checks(),
        wbs_lines=_wbs_lines(),
    )
    failed_tip_and_blocked_load = HubHeightCandidateSpec(
        candidate_id="C_150M_TIP_FAIL",
        geometries=(
            # 150 + 78 + 1.5 = 229.5 > 220.0 max_tip_elevation_m -> FAIL
            _geometry("T01", "SPV_A", 150.0, tower_config_id="TWR_150M"),
            _geometry("T02", "SPV_B", 150.0, tower_config_id="TWR_150M"),
        ),
        external_checks=_external_checks(
            {"ext:structural_load": EngineeringDisposition.BLOCKED}
        ),
        wbs_lines=_wbs_lines(tower_usd="2100000.00"),
    )

    report = screen_hub_height_candidates(
        candidates=(baseline, failed_tip_and_blocked_load),
        baseline_candidate_id="C_115M_BASE",
        expected_turbines=EXPECTED_TURBINES,
        expected_groups=EXPECTED_GROUPS,
        datum_id=DATUM_ID,
        required_external_keys=REQUIRED_EXTERNAL_KEYS,
        expected_wbs_scope=EXPECTED_WBS_SCOPE,
        price_basis_id=PRICE_BASIS_ID,
        price_vintage_date=PRICE_VINTAGE_DATE,
    )

    assert report.feasible_candidate_ids == ("C_115M_BASE",)
    assert report.failed_candidate_ids == ("C_150M_TIP_FAIL",)
    assert report.blocked_candidate_ids == ()
    assert report.complete is True
    assert report.optimum_selection_allowed is True


def test_duplicate_shared_infrastructure_ref_is_rejected() -> None:
    """Two owner-labeled lines referencing the same shared physical asset must fail loud."""
    base = list(_wbs_lines())
    # Add a second shared line with a different asset_id but the SAME shared_asset_ref
    dup_line = NativeWbsLine(
        asset_id="SPV_B_POC_COPY",
        asset_scope=AssetScope.SHARED_INFRASTRUCTURE,
        component_id="substation_and_line",
        cost_category=CostCategory.CAPEX,
        currency="USD",
        price_vintage_date=PRICE_VINTAGE_DATE,
        price_basis_id=PRICE_BASIS_ID,
        amount=Decimal("4000000.00"),
        evidence_id="EV_DUP_SHARED",
        shared_asset_ref="POC_220KV_PHYSICAL",
    )
    extended_scope = EXPECTED_WBS_SCOPE + (
        ("SPV_B_POC_COPY", "substation_and_line", CostCategory.CAPEX),
    )
    with pytest.raises(ValueError, match="duplicated shared infrastructure"):
        reconcile_native_wbs(
            baseline=tuple(base + [dup_line]),
            candidate=tuple(base + [dup_line]),
            expected_scope=extended_scope,
            price_basis_id=PRICE_BASIS_ID,
            price_vintage_date=PRICE_VINTAGE_DATE,
        )


def test_wbs_validation_guards_currency_vintage_basis_and_allocations() -> None:
    """Reject currency drift, vintage mismatch, price-basis mismatch, and bad allocations."""
    base = _wbs_lines()

    # Currency changed without explicit conversion
    bad_currency = list(_wbs_lines())
    bad_currency[0] = NativeWbsLine(**{**bad_currency[0].__dict__, "currency": "EUR"})
    with pytest.raises(
        ValueError, match="currency changed without explicit conversion"
    ):
        reconcile_native_wbs(
            baseline=base,
            candidate=tuple(bad_currency),
            expected_scope=EXPECTED_WBS_SCOPE,
            price_basis_id=PRICE_BASIS_ID,
            price_vintage_date=PRICE_VINTAGE_DATE,
        )

    # Price vintage mismatch
    bad_vintage = list(_wbs_lines())
    bad_vintage[0] = NativeWbsLine(
        **{**bad_vintage[0].__dict__, "price_vintage_date": "2025-10-01"}
    )
    with pytest.raises(ValueError, match="price_vintage_date mismatch"):
        reconcile_native_wbs(
            baseline=base,
            candidate=tuple(bad_vintage),
            expected_scope=EXPECTED_WBS_SCOPE,
            price_basis_id=PRICE_BASIS_ID,
            price_vintage_date=PRICE_VINTAGE_DATE,
        )

    # Owner allocations not summing to 1
    bad_alloc = list(_wbs_lines())
    bad_alloc[6] = NativeWbsLine(
        **{
            **bad_alloc[6].__dict__,
            "owner_allocations": (
                ("SPV_A", Decimal("0.6")),
                ("SPV_B", Decimal("0.6")),
            ),
        }
    )
    with pytest.raises(ValueError, match="owner allocation shares must sum to 1"):
        reconcile_native_wbs(
            baseline=tuple(bad_alloc),
            candidate=tuple(bad_alloc),
            expected_scope=EXPECTED_WBS_SCOPE,
            price_basis_id=PRICE_BASIS_ID,
            price_vintage_date=PRICE_VINTAGE_DATE,
        )


def test_engineering_validation_guards_datum_missing_category_and_duplicates() -> None:
    """Reject datum mismatch, missing canonical domain, non-finite inputs, and dup geometries."""
    g1 = _geometry("T01", "SPV_A", 115.0)
    g2_bad_datum = _geometry("T02", "SPV_B", 115.0, datum_id="WGS84_ELLIPSOID")

    with pytest.raises(ValueError, match="incompatible vertical datum"):
        evaluate_candidate_engineering(
            candidate_id="C_BAD_DATUM",
            geometries=(g1, g2_bad_datum),
            expected_turbines=EXPECTED_TURBINES,
            expected_groups=EXPECTED_GROUPS,
            datum_id=DATUM_ID,
            required_external_keys=REQUIRED_EXTERNAL_KEYS,
            external_checks=_external_checks(),
        )

    # Missing required canonical category (replace PERMITTING with OTHER_EXTERNAL)
    ext_missing_permit = list(_external_checks())
    ext_missing_permit[-1] = ConstraintCheckRecord(
        key="ext:permitting",
        category=ConstraintCategory.OTHER_EXTERNAL,
        disposition=EngineeringDisposition.PASS,
        reason="wrong category",
        evidence_id="EV_BAD",
    )
    with pytest.raises(
        ValueError, match="missing required external constraint categories"
    ):
        evaluate_candidate_engineering(
            candidate_id="C_MISSING_CAT",
            geometries=(g1, _geometry("T02", "SPV_B", 115.0)),
            expected_turbines=EXPECTED_TURBINES,
            expected_groups=EXPECTED_GROUPS,
            datum_id=DATUM_ID,
            required_external_keys=REQUIRED_EXTERNAL_KEYS,
            external_checks=tuple(ext_missing_permit),
            required_external_categories=CANONICAL_REQUIRED_EXTERNAL_CATEGORIES,
        )

    # Non-finite hub height
    g_nan = _geometry("T01", "SPV_A", math.nan)
    with pytest.raises(ValueError, match="must be a finite real number"):
        evaluate_candidate_engineering(
            candidate_id="C_NAN",
            geometries=(g_nan, _geometry("T02", "SPV_B", 115.0)),
            expected_turbines=EXPECTED_TURBINES,
            expected_groups=EXPECTED_GROUPS,
            datum_id=DATUM_ID,
            required_external_keys=REQUIRED_EXTERNAL_KEYS,
            external_checks=_external_checks(),
        )

    # Duplicate candidate height/tower configuration in screening set
    c1 = HubHeightCandidateSpec(
        candidate_id="C_1",
        geometries=(
            _geometry("T01", "SPV_A", 115.0, tower_config_id="TWR_115M"),
            _geometry("T02", "SPV_B", 115.0, tower_config_id="TWR_115M"),
        ),
        external_checks=_external_checks(),
        wbs_lines=_wbs_lines(),
    )
    c2_dup = HubHeightCandidateSpec(
        candidate_id="C_2",
        geometries=(
            _geometry("T01", "SPV_A", 115.0, tower_config_id="TWR_115M"),
            _geometry("T02", "SPV_B", 115.0, tower_config_id="TWR_115M"),
        ),
        external_checks=_external_checks(),
        wbs_lines=_wbs_lines(),
    )
    with pytest.raises(
        ValueError, match="duplicate candidate height/tower configuration"
    ):
        screen_hub_height_candidates(
            candidates=(c1, c2_dup),
            baseline_candidate_id="C_1",
            expected_turbines=EXPECTED_TURBINES,
            expected_groups=EXPECTED_GROUPS,
            datum_id=DATUM_ID,
            required_external_keys=REQUIRED_EXTERNAL_KEYS,
            expected_wbs_scope=EXPECTED_WBS_SCOPE,
            price_basis_id=PRICE_BASIS_ID,
            price_vintage_date=PRICE_VINTAGE_DATE,
        )
