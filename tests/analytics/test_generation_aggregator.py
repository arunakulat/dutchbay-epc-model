"""Tests for analytics.portfolio.generation_aggregator (multi-tech producer)."""

from __future__ import annotations

import pytest

from analytics.contracts_v14 import GenerationProfile, MultiTechGenerationResult
from analytics.portfolio.generation_aggregator import (
    aggregate_generation,
    build_multi_tech_from_run,
    build_wind_generation_profile,
    resolve_wind_aep_kwh,
    technology_breakdown,
)

_CONFIG = {
    "resource": {"wind": {"aep_gwh": 473.8, "availability_pct": 97.0}},
    "aep_summary": {"net_aep_p50_gwh": 473.8},
}
_KPIS = {"mean_operational_cfads_usd": 14_646_357.7, "final_cfads_usd": 8_476_286.0}


# --------------------------------------------------------------------------- #
# AEP resolution
# --------------------------------------------------------------------------- #
def test_resolve_aep_from_resource_block() -> None:
    assert resolve_wind_aep_kwh(_CONFIG) == pytest.approx(473.8e6)


def test_resolve_aep_falls_back_to_aep_summary() -> None:
    cfg = {"aep_summary": {"net_aep_p50_gwh": 400.0}}
    assert resolve_wind_aep_kwh(cfg) == pytest.approx(400.0e6)


def test_resolve_aep_none_when_absent() -> None:
    assert resolve_wind_aep_kwh({"resource": {"wind": {}}}) is None
    assert resolve_wind_aep_kwh({"resource": "not-a-mapping"}) is None


# --------------------------------------------------------------------------- #
# Wind profile
# --------------------------------------------------------------------------- #
def test_build_wind_profile_full() -> None:
    p = build_wind_generation_profile(_KPIS, _CONFIG)
    assert p is not None
    assert p.technology == "wind"
    assert p.annual_aep_kwh == pytest.approx(473.8e6)
    assert p.annual_cfads_usd == pytest.approx(14_646_357.7)
    assert p.availability_pct == pytest.approx(97.0)


def test_build_wind_profile_cfads_fallback() -> None:
    p = build_wind_generation_profile({"final_cfads_usd": 5.0}, _CONFIG)
    assert p is not None and p.annual_cfads_usd == pytest.approx(5.0)


def test_build_wind_profile_none_without_aep() -> None:
    assert build_wind_generation_profile(_KPIS, {"resource": {"wind": {}}}) is None


# --------------------------------------------------------------------------- #
# Aggregation + breakdown (genuinely multi-tech)
# --------------------------------------------------------------------------- #
def _profile(tech: str, aep: float, cfads: float) -> GenerationProfile:
    return GenerationProfile(
        technology=tech, annual_aep_kwh=aep, annual_cfads_usd=cfads
    )


def test_aggregate_sums_and_indexes() -> None:
    res = aggregate_generation(
        [_profile("wind", 400e6, 40e6), _profile("solar", 100e6, 8e6)]
    )
    assert isinstance(res, MultiTechGenerationResult)
    assert res.total_aep_kwh == pytest.approx(500e6)
    assert res.total_cfads_usd == pytest.approx(48e6)
    assert set(res.technologies) == {"wind", "solar"}


def test_aggregate_empty_raises() -> None:
    with pytest.raises(ValueError):
        aggregate_generation([])


def test_breakdown_shares_split_across_techs() -> None:
    res = aggregate_generation(
        [_profile("wind", 400e6, 40e6), _profile("solar", 100e6, 8e6)]
    )
    rows = {r.technology: r for r in technology_breakdown(res)}
    assert rows["wind"].share_of_aep_pct == pytest.approx(80.0)
    assert rows["solar"].share_of_aep_pct == pytest.approx(20.0)
    assert rows["wind"].share_of_cfads_pct == pytest.approx(40e6 / 48e6 * 100)


def test_breakdown_capex_shares_when_provided() -> None:
    res = aggregate_generation(
        [_profile("wind", 400e6, 40e6), _profile("solar", 100e6, 8e6)]
    )
    rows = {
        r.technology: r
        for r in technology_breakdown(res, capex_by_tech={"wind": 150e6, "solar": 50e6})
    }
    assert rows["wind"].share_of_capex_pct == pytest.approx(75.0)
    assert rows["solar"].share_of_capex_pct == pytest.approx(25.0)


def test_breakdown_capex_none_without_input() -> None:
    res = aggregate_generation([_profile("wind", 400e6, 40e6)])
    assert technology_breakdown(res)[0].share_of_capex_pct is None


# --------------------------------------------------------------------------- #
# End-to-end convenience
# --------------------------------------------------------------------------- #
def test_build_multi_tech_from_run_wind_only() -> None:
    result, breakdown = build_multi_tech_from_run(_KPIS, _CONFIG)
    assert result is not None and breakdown is not None
    assert result.technologies["wind"].annual_aep_kwh == pytest.approx(473.8e6)
    assert breakdown[0].share_of_aep_pct == pytest.approx(100.0)
    # Round-trips through the contract's JSON helper (what casper_payload calls).
    assert result.to_dict()["technologies"]["wind"]["annual_aep_kwh"] == pytest.approx(
        473.8e6
    )


def test_build_multi_tech_from_run_none_without_aep() -> None:
    result, breakdown = build_multi_tech_from_run(_KPIS, {})
    assert result is None and breakdown is None


# --------------------------------------------------------------------------- #
# M2: solar resolution + the generation.technologies block + hybrid split
# --------------------------------------------------------------------------- #
from analytics.portfolio.generation_aggregator import resolve_tech_aep_kwh  # noqa: E402

_HYBRID_CONFIG = {
    "generation": {
        "technologies": {
            "wind": {
                "aep_gwh": 473.8,
                "availability_pct": 97.0,
                "capex_usd": 195_000_000,
            },
            "solar": {
                "aep_gwh": 87.6,
                "availability_pct": 99.0,
                "capex_usd": 35_000_000,
            },
        }
    }
}


def test_resolve_tech_aep_prefers_generation_block() -> None:
    cfg = {
        "generation": {"technologies": {"wind": {"aep_gwh": 500.0}}},
        "resource": {"wind": {"aep_gwh": 473.8}},  # legacy; should be overridden
    }
    assert resolve_tech_aep_kwh(cfg, "wind") == pytest.approx(500.0e6)


def test_resolve_solar_aep_from_generation_and_resource() -> None:
    assert resolve_tech_aep_kwh(_HYBRID_CONFIG, "solar") == pytest.approx(87.6e6)
    assert resolve_tech_aep_kwh(
        {"resource": {"solar": {"aep_gwh": 60.0}}}, "solar"
    ) == pytest.approx(60.0e6)
    assert resolve_tech_aep_kwh({}, "solar") is None


def test_hybrid_run_splits_cfads_by_aep_share() -> None:
    kpis = {"mean_operational_cfads_usd": 50_000_000.0}
    result, breakdown = build_multi_tech_from_run(kpis, _HYBRID_CONFIG)
    assert result is not None and breakdown is not None
    # Both technologies present.
    assert set(result.technologies) == {"wind", "solar"}
    total_aep = 473.8 + 87.6
    # CFADS split in proportion to AEP; the allocation conserves the run total.
    assert result.total_cfads_usd == pytest.approx(50_000_000.0)
    assert result.technologies["wind"].annual_cfads_usd == pytest.approx(
        50_000_000.0 * 473.8 / total_aep
    )
    assert result.technologies["solar"].annual_cfads_usd == pytest.approx(
        50_000_000.0 * 87.6 / total_aep
    )
    rows = {r.technology: r for r in breakdown}
    assert rows["wind"].share_of_aep_pct == pytest.approx(100.0 * 473.8 / total_aep)
    assert rows["solar"].share_of_aep_pct == pytest.approx(100.0 * 87.6 / total_aep)
    # CAPEX shares come from the generation block.
    assert rows["wind"].share_of_capex_pct == pytest.approx(100.0 * 195 / 230)
    assert rows["solar"].share_of_capex_pct == pytest.approx(100.0 * 35 / 230)
    # Per-tech availability flows through.
    assert result.technologies["solar"].availability_pct == pytest.approx(99.0)


def test_tech_without_availability_is_none() -> None:
    cfg = {"generation": {"technologies": {"wind": {"aep_gwh": 400.0}}}}
    result, _ = build_multi_tech_from_run({"final_cfads_usd": 1.0}, cfg)
    assert result is not None
    assert result.technologies["wind"].availability_pct is None


def test_third_generation_tech_is_not_dropped_and_bess_excluded() -> None:
    """A generation tech beyond wind/solar (e.g. tidal) must appear in the lender split —
    the old hardcoded SUPPORTED_TECHNOLOGIES gate silently dropped it. A type:bess storage
    block must NOT be counted as generation (it carries no capacity_factor / CFADS)."""
    cfg = {
        "generation": {
            "technologies": {
                "wind": {"aep_gwh": 400.0, "capacity_factor": 0.34},
                "solar": {"aep_gwh": 90.0, "capacity_factor": 0.20},
                "tidal": {"aep_gwh": 50.0, "capacity_factor": 0.40},
                "battery": {"type": "bess", "power_mw": 10.0, "energy_mwh": 40.0},
            }
        }
    }
    result, breakdown = build_multi_tech_from_run(
        {"mean_operational_cfads_usd": 1.0e7}, cfg
    )
    assert result is not None and breakdown is not None
    assert set(result.technologies) == {"wind", "solar", "tidal"}
    # AEP split is conserved over the three generation techs (storage contributes none).
    total = 400.0 + 90.0 + 50.0
    assert result.technologies["tidal"].annual_aep_kwh == pytest.approx(50.0e6)
    assert {r.technology for r in breakdown} == {"wind", "solar", "tidal"}
    assert sum(r.share_of_aep_pct for r in breakdown) == pytest.approx(100.0)
    assert result.technologies["wind"].annual_aep_kwh == pytest.approx(400.0e6)
    assert total == pytest.approx(540.0)


# --------------------------------------------------------------------------- #
# ARCH-2 (#488): operating-margin-weighted CFADS apportionment
# --------------------------------------------------------------------------- #
_HYBRID_PRICED = {
    "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02},
    "revenue": {"tariff_lkr_per_kwh": 30.0},  # flat project tariff
    "generation": {
        "technologies": {
            "wind": {
                "aep_gwh": 400.0,
                "capacity_factor": 0.34,
                "opex_usd_per_year": 4_000_000.0,
            },
            "solar": {
                "aep_gwh": 100.0,
                "capacity_factor": 0.20,
                "opex_usd_per_year": 500_000.0,
            },
        }
    },
    "capex": {"usd_total": 200_000_000.0},
}


def test_hybrid_cfads_is_margin_weighted_and_conserves_the_run_total() -> None:
    """With FX + tariff + per-tech opex resolvable, the split is by operating margin
    (revenue - opex) and still sums to the run's actual CFADS."""
    kpis = {"mean_operational_cfads_usd": 20_000_000.0}
    result, _ = build_multi_tech_from_run(kpis, _HYBRID_PRICED)
    assert result is not None
    assert result.total_cfads_usd == pytest.approx(20_000_000.0)  # exact partition
    # Margins: wind = 400e6*30/300 - 4e6 = 36e6; solar = 100e6*30/300 - 0.5e6 = 9.5e6.
    total_margin = 36_000_000.0 + 9_500_000.0
    assert result.technologies["wind"].annual_cfads_usd == pytest.approx(
        20_000_000.0 * 36_000_000.0 / total_margin
    )
    assert result.technologies["solar"].annual_cfads_usd == pytest.approx(
        20_000_000.0 * 9_500_000.0 / total_margin
    )


def test_per_tech_opex_shifts_cfads_weight_away_from_aep_share() -> None:
    """A high-opex technology earns a CFADS share BELOW its AEP share (and the low-opex
    one above) — opex is the legitimate per-tech differentiator (revenue uses the single
    project tariff the engine actually bills, never a per-tech tariff)."""
    cfg = {
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02},
        "revenue": {"tariff_lkr_per_kwh": 30.0},
        "generation": {
            "technologies": {
                # revenue: wind 40M, solar 10M; opex eats wind's margin to parity (10M each)
                "wind": {
                    "aep_gwh": 400.0,
                    "capacity_factor": 0.34,
                    "opex_usd_per_year": 30_000_000.0,
                },
                "solar": {"aep_gwh": 100.0, "capacity_factor": 0.20},
            }
        },
    }
    kpis = {"mean_operational_cfads_usd": 10_000_000.0}
    result, _ = build_multi_tech_from_run(kpis, cfg)
    assert result is not None
    aep_share_solar = 100.0 / (400.0 + 100.0)  # 0.20
    cfads_share_solar = result.technologies["solar"].annual_cfads_usd / 10_000_000.0
    assert (
        cfads_share_solar > aep_share_solar
    )  # low opex lifts solar's share (0.5 > 0.2)
    assert result.total_cfads_usd == pytest.approx(10_000_000.0)


def test_negative_per_tech_margin_falls_back_to_aep_split() -> None:
    """A technology whose opex exceeds its revenue (negative margin) must NOT produce a
    negative / >100% CFADS share — the apportionment falls back to the AEP split."""
    cfg = {
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02},
        "revenue": {"tariff_lkr_per_kwh": 30.0},
        "generation": {
            "technologies": {
                "wind": {"aep_gwh": 400.0, "capacity_factor": 0.34},
                # solar revenue 10M, opex 12M -> margin -2M (portfolio total still positive)
                "solar": {
                    "aep_gwh": 100.0,
                    "capacity_factor": 0.20,
                    "opex_usd_per_year": 12_000_000.0,
                },
            }
        },
    }
    kpis = {"mean_operational_cfads_usd": 10_000_000.0}
    result, _ = build_multi_tech_from_run(kpis, cfg)
    assert result is not None
    # AEP split (not margin): wind 80%, solar 20%, both non-negative.
    assert result.technologies["wind"].annual_cfads_usd == pytest.approx(
        10_000_000.0 * 400.0 / 500.0
    )
    assert result.technologies["solar"].annual_cfads_usd == pytest.approx(
        10_000_000.0 * 100.0 / 500.0
    )


def test_falls_back_to_aep_split_without_fx() -> None:
    """No FX block -> the apportionment falls back to the AEP-proportional split."""
    cfg = {
        "revenue": {"tariff_lkr_per_kwh": 30.0},
        "generation": {
            "technologies": {
                "wind": {"aep_gwh": 400.0, "capacity_factor": 0.34},
                "solar": {"aep_gwh": 100.0, "capacity_factor": 0.20},
            }
        },
    }
    kpis = {"mean_operational_cfads_usd": 10_000_000.0}
    result, _ = build_multi_tech_from_run(kpis, cfg)
    assert result is not None
    assert result.technologies["wind"].annual_cfads_usd == pytest.approx(
        10_000_000.0 * 400.0 / 500.0
    )


# --------------------------------------------------------------------------- #
# #1615: per-technology losses and availability from the producers' declared data
# --------------------------------------------------------------------------- #
_WIND_LOSSES = {
    "wake_loss_pct": 7.32,
    "availability_pct": 97.0,
    "electrical_loss_pct": 2.0,
    "curtailment_pct": 2.0,
    "other_pct": 1.0,
}


def test_wind_losses_and_availability_come_from_the_resource_loss_stack() -> None:
    cfg = {"resource": {"wind": {"aep_gwh": 433.2}, "losses": dict(_WIND_LOSSES)}}
    result, _ = build_multi_tech_from_run(_KPIS, cfg)
    assert result is not None
    wind = result.technologies["wind"]
    assert wind.availability_pct == pytest.approx(97.0)
    assert wind.losses_breakdown == {
        "curtailment_pct": 2.0,
        "electrical_loss_pct": 2.0,
        "other_pct": 1.0,
        "wake_loss_pct": 7.32,
    }
    assert list(wind.losses_breakdown) == sorted(wind.losses_breakdown)
    payload = result.to_dict()["technologies"]["wind"]
    assert payload["losses_breakdown"] == wind.losses_breakdown


def test_wind_losses_fall_back_to_the_bankable_aep_summary() -> None:
    cfg = {
        "aep_summary": {
            "net_aep_p50_gwh": 402.6,
            "losses": {**_WIND_LOSSES, "total_loss_pct": 12.4, "note": "x"},
        }
    }
    result, _ = build_multi_tech_from_run(_KPIS, cfg)
    assert result is not None
    wind = result.technologies["wind"]
    assert wind.availability_pct == pytest.approx(97.0)
    assert wind.losses_breakdown is not None
    assert wind.losses_breakdown["total_loss_pct"] == pytest.approx(12.4)
    assert "note" not in wind.losses_breakdown
    assert "availability_pct" not in wind.losses_breakdown


def test_tech_specific_losses_win_and_wind_stack_is_not_given_to_solar() -> None:
    cfg = {
        "generation": {
            "technologies": {
                "wind": {"aep_gwh": 433.2, "losses": {"wake_loss_pct": 6.0}},
                "solar": {"aep_gwh": 73.8},
            }
        },
        "resource": {
            "losses": dict(_WIND_LOSSES),
            "solar": {"system_loss_pct": 14.0},
        },
    }
    result, _ = build_multi_tech_from_run(_KPIS, cfg)
    assert result is not None
    assert result.technologies["wind"].losses_breakdown == {"wake_loss_pct": 6.0}
    assert result.technologies["solar"].losses_breakdown == {"system_loss_pct": 14.0}
    assert result.technologies["solar"].availability_pct is None


@pytest.mark.parametrize(
    "losses",
    [
        None,
        "not-a-mapping",
        {},
        {"wake_loss_pct": True, "other_pct": float("nan"), "label": "x"},
        {"availability_pct": 97.0},
    ],
)
def test_unusable_loss_blocks_leave_losses_none(losses: object) -> None:
    cfg = {"resource": {"wind": {"aep_gwh": 433.2}, "losses": losses}}
    result, _ = build_multi_tech_from_run(_KPIS, cfg)
    assert result is not None
    assert result.technologies["wind"].losses_breakdown is None


def test_losses_do_not_change_aep_or_cfads() -> None:
    bare = {"resource": {"wind": {"aep_gwh": 433.2}}}
    with_losses = {"resource": {"wind": {"aep_gwh": 433.2}, "losses": _WIND_LOSSES}}
    a, a_breakdown = build_multi_tech_from_run(_KPIS, bare)
    b, b_breakdown = build_multi_tech_from_run(_KPIS, with_losses)
    assert a is not None and b is not None
    assert (a.total_aep_kwh, a.total_cfads_usd) == (b.total_aep_kwh, b.total_cfads_usd)
    assert a_breakdown == b_breakdown
