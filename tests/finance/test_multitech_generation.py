"""Tests for M3 true per-tech generation in the cashflow.

Covers the production seam (resolve_tech_generation_specs +
calculate_net_production_for_year) and pins the canonical wind-only economics
as a byte-identical regression (the multi-tech path must never perturb them).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from finance.cashflow_v14_production import (
    _calculate_net_production,
    calculate_net_production_for_year,
    resolve_tech_generation_specs,
)
from tests._canon import (
    LENDER_EQUITY_IRR,
    LENDER_EQUITY_MOIC,
    LENDER_LLCR,
    LENDER_MIN_DSCR,
    LENDER_MIN_DSCR_PERIOD,
    LENDER_PLCR,
    LENDER_PROJECT_IRR,
    LENDER_PROJECT_NPV,
    LENDER_PROJECT_NPV_PRUDENTIAL,
    LENDER_PRUDENTIAL_RATE_USED,
    LENDER_TOTAL_CFADS_USD,
    LENDER_TOTAL_EQUITY_DISTRIBUTED_USD,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

_HYBRID = {
    "generation": {
        "technologies": {
            # degradation_pct is a PERCENT (0.6 -> 0.6%/yr), matching the single-tech
            # convention (_build_cashflow_params divides by 100). Resolved to 0.006 dec.
            "wind": {
                "capacity_mw": 150,
                "capacity_factor": 0.339,
                "degradation_pct": 0.6,
            },
            "solar": {
                "capacity_mw": 50,
                "capacity_factor": 0.20,
                "degradation_pct": 0.4,
            },
        }
    }
}
# project headline reconciles: (150*0.339 + 50*0.20)/200 = 0.304250
_PROJECT_PARAMS = {
    "capacity_mw": 200,
    "capacity_factor": 0.304250,
    "degradation": 0.005,
}


# --------------------------------------------------------------------------- #
# resolve_tech_generation_specs
# --------------------------------------------------------------------------- #
def test_resolve_none_without_block() -> None:
    assert resolve_tech_generation_specs({}, _PROJECT_PARAMS) is None
    assert resolve_tech_generation_specs({"generation": {}}, _PROJECT_PARAMS) is None


def test_resolve_specs_with_per_tech_degradation() -> None:
    specs = resolve_tech_generation_specs(_HYBRID, _PROJECT_PARAMS)
    assert specs is not None
    by = {s["technology"]: s for s in specs}
    assert by["wind"]["degradation"] == 0.006
    assert by["solar"]["degradation"] == 0.004


def test_degradation_falls_back_to_project() -> None:
    cfg = {
        "generation": {
            "technologies": {"wind": {"capacity_mw": 200, "capacity_factor": 0.304250}}
        }
    }
    specs = resolve_tech_generation_specs(cfg, _PROJECT_PARAMS)
    assert specs is not None and specs[0]["degradation"] == 0.005  # project fallback


def test_consistency_raises_on_mismatch() -> None:
    # per-tech sum 50.85 vs project 200*0.30 = 60 -> > 1% mismatch -> fail loud.
    cfg = {
        "generation": {
            "technologies": {"wind": {"capacity_mw": 150, "capacity_factor": 0.339}}
        }
    }
    with pytest.raises(ValueError, match="reconcile"):
        resolve_tech_generation_specs(
            cfg, {"capacity_mw": 200, "capacity_factor": 0.30, "degradation": 0.005}
        )


def test_non_dict_block_and_all_skipped_return_none() -> None:
    # A malformed (non-dict) tech is skipped; a storage-only block has no
    # generation, so the whole resolution returns None (single-tech path).
    cfg = {
        "generation": {"technologies": {"bad": "not-a-dict", "bess": {"power_mw": 50}}}
    }
    assert resolve_tech_generation_specs(cfg, _PROJECT_PARAMS) is None


def test_storage_without_capacity_factor_skipped() -> None:
    cfg = {
        "generation": {
            "technologies": {
                "wind": {"capacity_mw": 200, "capacity_factor": 0.304250},
                "bess": {
                    "capacity_mw": 50,
                    "power_mw": 50,
                },  # no capacity_factor/aep_gwh
            }
        }
    }
    specs = resolve_tech_generation_specs(cfg, _PROJECT_PARAMS)
    assert {s["technology"] for s in specs} == {"wind"}  # type: ignore[union-attr]


def test_generation_tech_missing_finance_keys_raises() -> None:
    # A tech declaring aep_gwh (a generation key) but no capacity_mw/capacity_factor
    # must FAIL LOUD — it cannot be silently dropped from the cashflow (audit #1/#2).
    cfg = {
        "generation": {
            "technologies": {
                "wind": {"capacity_mw": 200, "capacity_factor": 0.304250},
                "solar": {"aep_gwh": 87.6, "capex_usd": 40_000_000},  # reporting-only
            }
        }
    }
    with pytest.raises(ValueError, match="missing capacity_mw"):
        resolve_tech_generation_specs(cfg, _PROJECT_PARAMS)


def test_capacity_factor_without_capacity_mw_raises() -> None:
    cfg = {"generation": {"technologies": {"solar": {"capacity_factor": 0.20}}}}
    with pytest.raises(ValueError, match="missing capacity_mw"):
        resolve_tech_generation_specs(cfg, _PROJECT_PARAMS)


def test_non_positive_headline_raises() -> None:
    # The reconciliation must not silently skip on a non-positive headline (audit #3).
    cfg = {
        "generation": {
            "technologies": {"wind": {"capacity_mw": 200, "capacity_factor": 0.3}}
        }
    }
    with pytest.raises(ValueError, match="non-positive"):
        resolve_tech_generation_specs(
            cfg, {"capacity_mw": 0.0, "capacity_factor": 0.3, "degradation": 0.005}
        )


# --------------------------------------------------------------------------- #
# calculate_net_production_for_year
# --------------------------------------------------------------------------- #
def test_single_tech_path_is_identical() -> None:
    params = {**_PROJECT_PARAMS, "grid_loss_pct": 0.02}  # no tech_generation_specs
    got = calculate_net_production_for_year(params, 5)
    expected = _calculate_net_production(
        200, 0.304250, 0.005, 0.02, 5, curtailment_pct=0.0
    )
    assert got == expected


def test_multitech_is_sum_of_per_tech() -> None:
    specs = resolve_tech_generation_specs(_HYBRID, _PROJECT_PARAMS)
    params = {"grid_loss_pct": 0.02, "tech_generation_specs": specs}
    gross, net = calculate_net_production_for_year(params, 5)
    gw, nw = _calculate_net_production(150, 0.339, 0.006, 0.02, 5, curtailment_pct=0.0)
    gs, ns = _calculate_net_production(50, 0.20, 0.004, 0.02, 5, curtailment_pct=0.0)
    assert gross == pytest.approx(gw + gs)
    assert net == pytest.approx(nw + ns)


def test_per_tech_degradation_diverges_from_single_blend() -> None:
    # THE proof: year 0 reconciles (no degradation yet), year 10 diverges because
    # wind (0.6%/yr) and solar (0.4%/yr) decay differently than a single 0.5% blend.
    specs = resolve_tech_generation_specs(_HYBRID, _PROJECT_PARAMS)
    multi = {"grid_loss_pct": 0.0, "tech_generation_specs": specs}
    single = {
        "grid_loss_pct": 0.0,
        "capacity_mw": 200,
        "capacity_factor": 0.304250,
        "degradation": 0.005,
    }

    _, n0_multi = calculate_net_production_for_year(multi, 0)
    _, n0_single = calculate_net_production_for_year(single, 0)
    assert n0_multi == pytest.approx(n0_single)  # reconciles at year 0

    _, n10_multi = calculate_net_production_for_year(multi, 10)
    _, n10_single = calculate_net_production_for_year(single, 10)
    assert n10_multi != pytest.approx(
        n10_single
    )  # per-tech degradation genuinely matters


# --------------------------------------------------------------------------- #
# Unit consistency (degradation): the two paths must be interchangeable.
# --------------------------------------------------------------------------- #
_LIFE_PROJECT = {
    "capacity_mw": 200.0,
    "capacity_factor": 0.304250,
    "degradation": 0.005,  # decimal, as _build_cashflow_params would emit (0.5%/yr)
    "grid_loss_pct": 0.02,
    "curtailment_pct": 0.0,
}


def test_wind_only_block_percent_degradation_matches_single_tech_full_life() -> None:
    # A single wind tech equal to the project headline, with degradation_pct as a
    # PERCENT (0.5 == the 0.005 decimal the single-tech path uses), must reproduce
    # the legacy single-tech generation EVERY year — not just year 1.
    config = {
        "generation": {
            "technologies": {
                "wind": {
                    "capacity_mw": 200.0,
                    "capacity_factor": 0.304250,
                    "degradation_pct": 0.5,
                }
            }
        }
    }
    specs = resolve_tech_generation_specs(config, _LIFE_PROJECT)
    assert specs is not None and specs[0]["degradation"] == pytest.approx(0.005)
    multi = {**_LIFE_PROJECT, "tech_generation_specs": specs}
    single = {**_LIFE_PROJECT, "tech_generation_specs": None}
    for year in range(20):
        assert calculate_net_production_for_year(
            multi, year
        ) == calculate_net_production_for_year(single, year)


def test_wind_only_block_no_degradation_falls_back_full_life() -> None:
    # No per-tech degradation -> falls back to the (already-decimal) project value;
    # byte-identical to single-tech across the full project life.
    config = {
        "generation": {
            "technologies": {
                "wind": {"capacity_mw": 200.0, "capacity_factor": 0.304250}
            }
        }
    }
    specs = resolve_tech_generation_specs(config, _LIFE_PROJECT)
    multi = {**_LIFE_PROJECT, "tech_generation_specs": specs}
    single = {**_LIFE_PROJECT, "tech_generation_specs": None}
    for year in range(20):
        assert calculate_net_production_for_year(
            multi, year
        ) == calculate_net_production_for_year(single, year)


def test_negative_per_tech_degradation_raises() -> None:
    config = {
        "generation": {
            "technologies": {
                "wind": {
                    "capacity_mw": 200,
                    "capacity_factor": 0.30,
                    "degradation_pct": -0.5,
                }
            }
        }
    }
    with pytest.raises(ValueError, match="degradation_pct"):
        resolve_tech_generation_specs(
            config, {"capacity_mw": 200, "capacity_factor": 0.30, "degradation": 0.005}
        )


# --------------------------------------------------------------------------- #
# Byte-identical regression: the canonical wind-only economics must not move.
# Re-baselined 2026-06-28 for the 2.0% pre-construction P50 over-prediction haircut
# on the DutchBay wind resource (net AEP 473.8 -> 464.3 GWh, builder emits 464.36;
# CF 0.339 -> 0.332): the smaller energy yield drops USD revenue across the 20yr
# life. Project IRR 2.75% -> 2.50%, equity IRR -0.46% -> -1.00%, NPV -$53.29M ->
# -$56.10M, CFADS $203.46M -> $199.10M. minDSCR unchanged (the dual-DSCR sculpt
# re-pins it at the 1.30 covenant target). Prior history: re-baselined 2026-06-28
# for the 5.9% FX-drift re-baseline (fx.annual_depr 0.03 -> 0.0589, data-derived BIS
# 2005-2026 LKR depreciation: 5.05% -> 2.75%); 2026-06-23 (M3e) for the degradation
# correction (5.43% -> 5.05%, CFADS $268.07M -> $257.10M).
# --------------------------------------------------------------------------- #
def test_canonical_lendercase_economics_unchanged() -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    lender = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")
    kpis = run_v14_pipeline(config=lender, validation_mode="strict")["kpis"]
    # Re-baselined by #1845 (2026-11-22, owner decision and KPI sign-off): the lender case
    # sizes to the annual covenant DSCR, so the year-1 fold holds 1.30. min_dscr 1.2214 ->
    # 1.30, LLCR 1.2910 -> 1.3795, equity IRR -23.37% -> -7.76%, project IRR -0.251% ->
    # -0.138%, NPV -88.03M -> -87.98M, CFADS 155.46M -> 157.10M, facility 58.87M -> 55.29M.
    # Prior: re-baselined by #1577 (2026-11-08, owner decision): DutchBay drops to 14 turbines
    # because the Blue Whale turbine stands on T2. 148.9 MW, wake 7.28% -> 7.32%, bankable
    # P50 464.3 -> 433.2 GWh, per-turbine capex/opex lines x 14/15. Project IRR -0.060% ->
    # -0.251%, equity IRR -23.01% -> -23.37%, NPV -91.40M -> -88.03M, min_dscr 1.2196 ->
    # 1.2214, CFADS 166.93M -> 155.46M, facility 63.37M -> 58.87M (values in tests/_canon.py).
    # Prior: re-baselined by #1505 (2026-11-01, owner decision: deductible when paid,
    # tax.balloon_interest_tax_basis): the levered tax pass deducts the refinanced
    # tranche's USD 7.24M of interest, paid in operating years 15-17, which it deducted
    # nowhere before. Equity IRR -26.44% -> -23.01% (equity NPV -95.53M -> -95.27M);
    # LLCR 1.2875 -> 1.2905 and PLCR 1.3283 -> 1.3342 (their windows reach the years
    # the interest is paid). Project IRR, NPV, CFADS, min_dscr and the facility are
    # unchanged: the project pass deducts no interest.
    # Prior: re-baselined by #1504 (2026-10-31): after maturity the senior credit-support fee is
    # charged on the refinanced balance actually outstanding, not on the structural
    # USD 28.63m balloon in every period to the horizon (USD 3.01m -> 1.04m over periods
    # 17-22; total fee 15.11M -> 13.14M). Equity IRR -30.54% -> -26.44%, project IRR
    # -0.142% -> -0.060%, NPV -91.57M -> -91.40M, CFADS 165.69M -> 166.93M, prudential
    # NPV -96.23M -> -96.09M. min_dscr, min_dscr_period, the facility and the
    # prudential rate are unchanged: the fee moves only after the scheduled tenor.
    # Prior: re-baselined by #1396 (2026-10-27, owner decision 1A): the USD 28.63m scheduled-
    # maturity balloon is refinanced on the YAML terms constraints.refinancing (3 years,
    # +2% over the average debt rate; an assumption, no term sheet) instead of
    # cash-swept, which retired USD 18.83m and left USD 9.80m unpaid. The refinanced
    # tranche covers 0.28-0.34x against the 1.30 floor, so equity funds the shortfall.
    # Equity IRR -9.99% -> -30.54% (equity NPV -93.09M -> -95.64M); project IRR, NPV,
    # min_dscr and CFADS are unchanged because balloon resolution sits below CFADS and
    # outside scheduled service.
    # Prior: re-baselined by #1397 (2026-10-27, audit P2-F4-01): the facility is sized, and
    # DSCR/LLCR/PLCR reported, on CFADS bearing the levered tax the SPV actually pays.
    # The sizing pass changed in the interest alone -- the senior fee still enters only
    # the reporting rebuild -- so a scenario with interest_deductibility off is
    # byte-identical to the pre-change engine, pinned by
    # tests/finance/test_levered_cfads_debt_sizing.py. The facility grows $59.59M ->
    # $63.37M (nine 0.0025 gearing steps) and the structural balloon falls $31.55M ->
    # $28.63M. Knock-on: project IRR -0.1166% -> -0.1421%, equity IRR -7.85% -> -9.99%,
    # NPV -91.81M -> -91.57M, prudential rate 11.2858% -> 11.1772%, prudential NPV
    # -96.44M -> -96.23M, total CFADS 166.08M -> 165.69M. Project IRR and total CFADS
    # move DOWN through the senior credit-support fee on the larger facility, which the
    # project rows bear; the project pass itself keeps its unlevered tax basis, because
    # the shield already sits inside the after-tax WACC it is discounted at. Headline
    # min_dscr 1.30 -> 1.2196 (the conservative annual fold in operating year 1;
    # min_dscr_period stays pinned at the 1.30 sculpt target -- see tests/_canon.py for
    # why the two now differ and for the owner decision behind it).
    # Prior: re-baselined by F5-01 (2026-08-16): the first operating cashflow row now
    # starts at COD after the canonical two-period construction window while capex,
    # levies and IDC remain translated at the 333.79 financial-close tax basis.
    # Reports reuse the exact row FX path. Net versus the #738 baseline: project IRR
    # 1.46% -> -0.12%, equity IRR -5.84% -> -7.85%, NPV -79.27M -> -91.81M,
    # CFADS 191.11M -> 166.08M. Prior #738: import levies + indirect taxes ON at the
    # PRUDENT posture (taxes_indirect: PAL 5% + import-SSCL 2.5% PAID on the 0.69
    # imported share = $8.2593M duties capitalized into financed capex + the
    # depreciable base; capex VAT relieved via BOI s.17/bonded; 18% unrecoverable
    # VAT on O&M PAID) AND the revenue-SSCL statutory-exemption REVERSAL
    # (statutory.social_services_levy_pct 0.025 -> 0.0 — IPP-to-CEB supply is
    # SSCL-exempt; on its own that RAISES the canon, the levies dominate). Net:
    # projIRR 2.03% -> 1.46%, eqIRR -4.99% -> -5.84%, NPV -70.95M -> -79.27M,
    # CFADS 191.22M -> 191.11M, gross capex 159.6M -> 167.86M, gearing 0.4275 ->
    # 0.41 (debt 68.23M -> 68.82M on the grossed base). Prior: #737 credit-support
    # fees (2.68% -> 2.03%); PR B (group-C #3) UIP LKR debt rate re-baseline.
    assert kpis["project_irr"] == pytest.approx(LENDER_PROJECT_IRR, abs=1e-9)
    assert kpis["equity_irr"] == pytest.approx(LENDER_EQUITY_IRR, abs=1e-9)
    assert kpis["project_npv"] == pytest.approx(LENDER_PROJECT_NPV, rel=1e-9)
    # #790 (user decision 2026-07-05): the headline min_dscr is the CONSERVATIVE
    # fold-corrected covenant minimum. Under the F5-01 operating path it and the
    # per-period sculpt floor both resolve to the 1.30 target.
    assert kpis["min_dscr"] == pytest.approx(LENDER_MIN_DSCR, abs=1e-9)
    assert kpis["min_dscr_period"] == pytest.approx(LENDER_MIN_DSCR_PERIOD, abs=1e-9)
    assert kpis["total_cfads_usd"] == pytest.approx(LENDER_TOTAL_CFADS_USD, rel=1e-9)
    # LLCR and PLCR at full precision (#1526): the fixture's 0.02 band could not tell
    # #1510's post-maturity fee re-net (PLCR 1.3283 vs 1.3238) from its absence.
    assert kpis["llcr"] == pytest.approx(LENDER_LLCR, abs=1e-9)
    assert kpis["plcr"] == pytest.approx(LENDER_PLCR, abs=1e-9)
    assert kpis["total_equity_distributed_usd"] == pytest.approx(
        LENDER_TOTAL_EQUITY_DISTRIBUTED_USD, rel=1e-9
    )
    assert kpis["equity_moic"] == pytest.approx(LENDER_EQUITY_MOIC, abs=1e-9)
    # Prudential (downside) NPV: CFADS discounted at the haircut WACC (prudential_rate =
    # WACC + spread), below the base NPV.
    assert kpis["project_npv_prudential"] == pytest.approx(
        LENDER_PROJECT_NPV_PRUDENTIAL, rel=1e-9
    )
    assert kpis["prudential_rate_used"] == pytest.approx(
        LENDER_PRUDENTIAL_RATE_USED, abs=1e-9
    )
    assert (
        kpis["project_npv_prudential"] < kpis["project_npv"]
    )  # haircut rate -> lower NPV
