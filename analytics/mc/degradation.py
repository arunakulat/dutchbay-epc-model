# ruff: noqa: E402
from __future__ import annotations

"""
analytics.mc.degradation

Degradation hook. Keep it small, deterministic, and optional.

This module should not assume any particular cashflow structure;
it should either:
- modify overrides (preferred), or
- return instructions for the pipeline.
"""

from typing import Any, Dict, Mapping

from analytics.core.strict_validation import (
    require_nonnegative_finite_real,
    require_strict_bool,
)
from analytics.mc.covenant import resolve_mc_section


def apply_degradation_if_enabled(
    *, base_cfg: Mapping[str, Any], overrides: Dict[str, Any]
) -> Dict[str, Any]:
    mc = resolve_mc_section(base_cfg)
    degr = mc.get("degradation", {})
    if degr is None:
        return overrides
    if not isinstance(degr, Mapping):
        raise ValueError("invalid monte_carlo.degradation configuration")
    enabled = require_strict_bool(
        degr.get("enabled", False), name="monte_carlo.degradation.enabled"
    )
    if not enabled:
        return overrides

    # Drive the LIVE engine key project.degradation (a percent, /100'd by
    # finance.cashflow_v14_params). The previous key 'wind.degradation_rate' was not read by
    # the cashflow engine, so an enabled degradation block silently did nothing. Default off
    # (enabled: false) -> overrides returned unchanged (byte-identical).
    #
    # A Monte-Carlo SAMPLED draw may arrive either as the flat dotted key
    # 'project.degradation' OR nested under overrides['project']['degradation']. If EITHER
    # is present, the sampler already drives the live key — do NOT clobber it with the
    # static default_rate (the previous flat .get missed the nested form and overwrote the
    # sampled draw, collapsing the degradation distribution to a constant).
    if "project.degradation" in overrides:
        return overrides
    project_block = overrides.get("project")
    if isinstance(project_block, Mapping) and "degradation" in project_block:
        return overrides

    rate = require_nonnegative_finite_real(
        degr.get("default_rate", 0.0), name="monte_carlo.degradation.default_rate"
    )
    scale = degr.get("scale")
    if scale is not None and str(scale).strip() != "pct_points":
        raise ValueError(
            "monte_carlo.degradation.scale must be 'pct_points' (project.degradation is "
            f"consumed in percentage points per year, e.g. 0.5 for 0.5%/yr), got {scale!r}"
        )
    min_pct_points = 0.05  # arch01: unit-disambiguation guard between decimal fraction and pct-points
    max_pct_points = (
        25.0  # arch01: physical upper guard on annual degradation percentage points
    )
    if 0.0 < rate < min_pct_points and scale != "pct_points":
        raise ValueError(
            f"monte_carlo.degradation.default_rate={rate} looks like a decimal fraction "
            "(e.g. 0.005 for 0.5%/yr), but project.degradation is consumed in percentage "
            "points (0.5 means 0.5%/yr). Pass percentage points (or set scale='pct_points' "
            "if a sub-0.05%/yr degradation rate is intentional)."
        )
    if rate > max_pct_points:
        raise ValueError(
            f"monte_carlo.degradation.default_rate={rate} exceeds plausible annual "
            "degradation percentage points (>25%/yr)."
        )
    overrides["project.degradation"] = rate
    return overrides
