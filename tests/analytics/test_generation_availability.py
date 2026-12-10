"""#1615 follow-up: availability resolution on the multi-technology generation view.

A technology's availability can sit directly on its block or inside the loss block the
view already reads for ``losses_breakdown``. Only finite, non-boolean numbers count.
"""

from __future__ import annotations

import math

import pytest

from analytics.portfolio.generation_aggregator import (
    _tech_availability,
    build_multi_tech_from_run,
)


@pytest.mark.parametrize(
    ("cfg", "tech", "expected"),
    [
        # Direct keys win over loss blocks.
        (
            {
                "generation": {
                    "technologies": {
                        "solar": {
                            "availability_pct": 99.0,
                            "losses": {"availability_pct": 95.0},
                        }
                    }
                }
            },
            "solar",
            99.0,
        ),
        ({"resource": {"solar": {"availability_pct": 98.5}}}, "solar", 98.5),
        # Non-wind availability declared only inside its own loss block.
        (
            {
                "generation": {
                    "technologies": {"solar": {"losses": {"availability_pct": 98.0}}}
                }
            },
            "solar",
            98.0,
        ),
        (
            {"resource": {"solar": {"losses": {"availability_pct": 97.5}}}},
            "solar",
            97.5,
        ),
        (
            {"resource": {"tidal": {"losses": {"availability_pct": 92.0}}}},
            "tidal",
            92.0,
        ),
        # The wind plant's stacks stay wind-only.
        ({"resource": {"losses": {"availability_pct": 97.0}}}, "wind", 97.0),
        ({"resource": {"losses": {"availability_pct": 97.0}}}, "solar", None),
        ({"aep_summary": {"losses": {"availability_pct": 96.0}}}, "solar", None),
        ({}, "solar", None),
    ],
)
def test_availability_precedence(cfg, tech, expected) -> None:
    got = _tech_availability(cfg, tech)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected)


@pytest.mark.parametrize(
    "bad", [True, False, math.nan, math.inf, -math.inf, "97", None, [97]]
)
def test_unusable_direct_availability_falls_through(bad) -> None:
    cfg = {
        "generation": {
            "technologies": {
                "solar": {"availability_pct": bad, "losses": {"availability_pct": 98.0}}
            }
        }
    }
    assert _tech_availability(cfg, "solar") == pytest.approx(98.0)


def test_unusable_everywhere_gives_none() -> None:
    cfg = {
        "generation": {
            "technologies": {
                "solar": {
                    "availability_pct": math.nan,
                    "losses": {"availability_pct": True},
                }
            }
        },
        "resource": {"solar": {"availability_pct": "n/a"}},
    }
    assert _tech_availability(cfg, "solar") is None


def test_solar_loss_block_availability_reaches_the_profile_not_the_losses() -> None:
    cfg = {
        "generation": {
            "technologies": {
                "wind": {"aep_gwh": 400.0, "availability_pct": 97.0},
                "solar": {
                    "aep_gwh": 100.0,
                    "losses": {"availability_pct": 98.0, "soiling_pct": 2.0},
                },
            }
        }
    }
    result, _ = build_multi_tech_from_run({"mean_operational_cfads_usd": 1.0}, cfg)
    assert result is not None
    solar = result.technologies["solar"]
    assert solar.availability_pct == pytest.approx(98.0)
    assert solar.losses_breakdown == {"soiling_pct": 2.0}
