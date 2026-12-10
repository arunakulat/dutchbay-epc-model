"""#1615 provenance on the multi-technology generation view.

Each per-technology ``GenerationProfile`` records which scenario key supplied its AEP and
how the run's combined CFADS was apportioned to it. Metadata only: AEP and CFADS are
unchanged.
"""

from __future__ import annotations

import pytest

from analytics.contracts_v14 import GenerationProfile, MultiTechGenerationResult
from analytics.portfolio.generation_aggregator import (
    build_multi_tech_from_run,
    resolve_tech_aep_kwh,
    resolve_tech_aep_with_source,
)
from tests.analytics.test_generation_aggregator import _HYBRID_CONFIG, _HYBRID_PRICED


@pytest.mark.parametrize(
    ("cfg", "tech", "expected"),
    [
        (
            {
                "generation": {"technologies": {"wind": {"aep_gwh": 500.0}}},
                "resource": {"wind": {"aep_gwh": 473.8}},
                "aep_summary": {"net_aep_p50_gwh": 450.0},
            },
            "wind",
            (500.0e6, "generation.technologies.wind.aep_gwh"),
        ),
        (
            {
                "resource": {"wind": {"aep_gwh": 473.8}},
                "aep_summary": {"net_aep_p50_gwh": 450.0},
            },
            "wind",
            (473.8e6, "resource.wind.aep_gwh"),
        ),
        (
            {"aep_summary": {"net_aep_p50_gwh": 450.0}},
            "wind",
            (450.0e6, "aep_summary.net_aep_p50_gwh"),
        ),
        ({"aep_summary": {"net_aep_p50_gwh": 450.0}}, "solar", None),
        (
            {"resource": {"solar": {"aep_gwh": 60.0}}},
            "solar",
            (60.0e6, "resource.solar.aep_gwh"),
        ),
    ],
)
def test_resolve_tech_aep_with_source_reports_the_winning_key(
    cfg, tech, expected
) -> None:
    resolved = resolve_tech_aep_with_source(cfg, tech)
    if expected is None:
        assert resolved is None
        assert resolve_tech_aep_kwh(cfg, tech) is None
        return
    assert resolved is not None
    assert resolved[0] == pytest.approx(expected[0])
    assert resolved[1] == expected[1]
    # The value-only resolver stays consistent with the sourced one.
    assert resolve_tech_aep_kwh(cfg, tech) == pytest.approx(expected[0])


def test_multi_tech_profiles_carry_aep_source_and_aep_share_basis() -> None:
    result, _ = build_multi_tech_from_run(
        {"mean_operational_cfads_usd": 50_000_000.0}, _HYBRID_CONFIG
    )
    assert result is not None
    for tech in ("wind", "solar"):
        profile = result.technologies[tech]
        assert profile.aep_source == f"generation.technologies.{tech}.aep_gwh"
        assert profile.cfads_basis == "aep_share"
    payload = result.to_dict()["technologies"]["solar"]
    assert payload["aep_source"] == "generation.technologies.solar.aep_gwh"
    assert payload["cfads_basis"] == "aep_share"


def test_multi_tech_profiles_report_operating_margin_basis() -> None:
    result, _ = build_multi_tech_from_run(
        {"mean_operational_cfads_usd": 20_000_000.0}, _HYBRID_PRICED
    )
    assert result is not None
    assert {p.cfads_basis for p in result.technologies.values()} == {"operating_margin"}


def test_legacy_wind_only_run_reports_aep_summary_source() -> None:
    cfg = {"aep_summary": {"net_aep_p50_gwh": 450.0}}
    result, _ = build_multi_tech_from_run({"final_cfads_usd": 1.0}, cfg)
    assert result is not None
    wind = result.technologies["wind"]
    assert wind.aep_source == "aep_summary.net_aep_p50_gwh"
    assert wind.cfads_basis == "aep_share"


def test_provenance_does_not_change_aep_or_cfads() -> None:
    """Provenance is metadata only: AEP and the CFADS split match the value resolvers."""
    kpis = {"mean_operational_cfads_usd": 20_000_000.0}
    result, _ = build_multi_tech_from_run(kpis, _HYBRID_PRICED)
    assert result is not None
    assert result.total_cfads_usd == pytest.approx(20_000_000.0)
    for tech, profile in result.technologies.items():
        assert profile.annual_aep_kwh == pytest.approx(
            resolve_tech_aep_kwh(_HYBRID_PRICED, tech)
        )


def test_hand_built_profile_defaults_provenance_to_none() -> None:
    profile = GenerationProfile(
        technology="wind", annual_aep_kwh=1.0, annual_cfads_usd=1.0
    )
    assert profile.aep_source is None and profile.cfads_basis is None
    result = MultiTechGenerationResult(
        total_aep_kwh=1.0, total_cfads_usd=1.0, technologies={"wind": profile}
    )
    row = result.to_dict()["technologies"]["wind"]
    assert row["aep_source"] is None and row["cfads_basis"] is None
