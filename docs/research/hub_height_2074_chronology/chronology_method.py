"""Noncanonical hourly MCP and height/density diagnostics for HH02.

No source admission, wake calculation or canonical wind/finance export.
The caller supplies aligned, pre-QC inputs and reference-height consistency.
"""

from dataclasses import dataclass, fields
from math import isfinite
from typing import Literal

import numpy as np

from wind_resource.bankable_aep import (
    ExceedanceResult,
    UncertaintyBudget,
    density_velocity_factor,
    exceedance_levels,
)
from wind_resource.mcp import MCPResult, predict_long_term, run_mcp


@dataclass(frozen=True)
class HourlySpeed:
    """UTC Unix seconds and physical speed at a declared common height."""

    record_id: str
    height_m: float
    utc_seconds: tuple[int, ...]
    speed_ms: tuple[float, ...]


@dataclass(frozen=True)
class HeightInputs:
    """Hour-by-hour supplied shear and density; no inference or defaults."""

    record_id: str
    utc_seconds: tuple[int, ...]
    shear_alpha: tuple[float, ...]
    density_kgm3: tuple[float, ...]
    curve_density_kgm3: float


@dataclass(frozen=True)
class HeightDiagnostic:
    """Physical speed for wake inputs; equivalent speed for power lookup only."""

    height_m: float
    physical_ms: tuple[float, ...]
    power_equivalent_ms: tuple[float, ...]


@dataclass(frozen=True)
class ChronologyDiagnostic:
    """Screening only; cannot be admitted to canonical finance."""

    reference_id: str
    mast_id: str
    correction_id: str
    utc_seconds: tuple[int, ...]
    transfer: MCPResult
    heights: tuple[HeightDiagnostic, ...]

    @property
    def canonical_finance_eligible(self) -> Literal[False]:
        """Never use this record as an admitted wind measurement."""
        return False


def _finite(v: float) -> bool:
    return not isinstance(v, bool) and isfinite(v)


def _positive(v: float) -> bool:
    return _finite(v) and v > 0


def _identity(v: str) -> None:
    if not isinstance(v, str) or not v.strip():
        raise ValueError("missing record identity")


def _validate_series(s: HourlySpeed) -> None:
    _identity(s.record_id)
    if not _positive(s.height_m):
        raise ValueError("invalid reference height")
    if not s.utc_seconds or len(s.utc_seconds) != len(s.speed_ms):
        raise ValueError("empty or misaligned hourly series")
    if any(type(t) is not int or t % 3600 for t in s.utc_seconds):
        raise ValueError("timestamps must be UTC Unix seconds on hour boundaries")
    if any(
        b - a != 3600 for a, b in zip(s.utc_seconds, s.utc_seconds[1:], strict=False)
    ):
        raise ValueError("hourly series has gaps, duplicates or is unordered")
    if not all(_finite(v) and v >= 0 for v in s.speed_ms):
        raise ValueError("invalid wind speed")


def reconcile(
    *,
    reference: HourlySpeed,
    mast: HourlySpeed,
    corrections: HeightInputs,
    candidate_heights_m: tuple[float, ...],
    method: str,
    min_concurrent: int,
    allow_below_bankable: bool,
) -> ChronologyDiagnostic:
    """Fit canonical MCP on exact concurrent hours; predict at each height.

    The mast and reference must already be harmonised to the same height;
    timestamp alignment is checked, not presumed from equal sample counts.
    This does not certify mast quality, direction transfer or representativeness.
    """
    _validate_series(reference)
    _validate_series(mast)
    _identity(corrections.record_id)
    if mast.height_m != reference.height_m:
        raise ValueError("mast/reference height mismatch")
    if reference.record_id == mast.record_id:
        raise ValueError("mast and reference identities must differ")
    if corrections.utc_seconds != reference.utc_seconds:
        raise ValueError("correction chronology mismatch")
    n = len(reference.utc_seconds)
    if (
        len(corrections.shear_alpha) != n
        or len(corrections.density_kgm3) != n
        or not all(_finite(a) for a in corrections.shear_alpha)
        or not all(_positive(d) for d in corrections.density_kgm3)
        or not _positive(corrections.curve_density_kgm3)
    ):
        raise ValueError("invalid shear or density basis")
    if (
        not candidate_heights_m
        or not all(_positive(h) for h in candidate_heights_m)
        or len(set(candidate_heights_m)) != len(candidate_heights_m)
    ):
        raise ValueError("invalid or duplicate candidate heights")
    if type(min_concurrent) is not int or min_concurrent < 2:
        raise ValueError("invalid minimum concurrent samples")
    if type(allow_below_bankable) is not bool:
        raise ValueError("below-floor opt-in must be boolean")
    by_time = dict(zip(reference.utc_seconds, reference.speed_ms, strict=True))
    if any(t not in by_time for t in mast.utc_seconds):
        raise ValueError("mast campaign not wholly contained in reference")
    concurrent = tuple(by_time[t] for t in mast.utc_seconds)
    fitted = run_mcp(
        mast.speed_ms,
        concurrent,
        reference.speed_ms,
        method=method,
        min_concurrent=min_concurrent,
        allow_below_bankable=allow_below_bankable,
    )
    if not all(_finite(x) for x in (fitted.slope, fitted.intercept, fitted.pearson_r)):
        raise ValueError("invalid fitted transfer")
    predicted = predict_long_term(
        fitted.slope, fitted.intercept, np.asarray(reference.speed_ms, dtype=float)
    )
    factors = tuple(
        density_velocity_factor(rho, corrections.curve_density_kgm3)
        for rho in corrections.density_kgm3
    )
    rows = []
    for height in sorted(candidate_heights_m):
        physical = tuple(
            float(v) * (height / reference.height_m) ** alpha
            for v, alpha in zip(predicted, corrections.shear_alpha, strict=True)
        )
        equivalent = tuple(v * f for v, f in zip(physical, factors, strict=True))
        if not all(_finite(v) and v >= 0 for v in (*physical, *equivalent)):
            raise ValueError("nonfinite height/density result")
        rows.append(HeightDiagnostic(height, physical, equivalent))
    return ChronologyDiagnostic(
        reference.record_id,
        mast.record_id,
        corrections.record_id,
        reference.utc_seconds,
        fitted,
        tuple(rows),
    )


def diagnostic_exceedance(
    *,
    annual_net_before_haircut_gwh: float,
    category_sigma_pct: dict[str, float],
    life_years: int,
    haircut_pct: float,
    correlation: float,
) -> ExceedanceResult:
    """Reuse canonical P-level arithmetic with all category inputs explicit.

    Annual net energy is supplied independently, not inferred from wind speed.
    This is an illustrative uncertainty calculation, not bankable AEP.
    """
    required = {f.name for f in fields(UncertaintyBudget)}
    if set(category_sigma_pct) != required or not all(
        _finite(v) and v >= 0 for v in category_sigma_pct.values()
    ):
        raise ValueError("explicit complete uncertainty category budget required")
    if (
        not _finite(annual_net_before_haircut_gwh)
        or annual_net_before_haircut_gwh < 0
        or type(life_years) is not int
        or life_years < 1
        or not _finite(haircut_pct)
        or not 0 <= haircut_pct <= 100
        or not _finite(correlation)
        or not 0 <= correlation <= 1
    ):
        raise ValueError("invalid uncertainty horizon or policy")
    result = exceedance_levels(
        annual_net_before_haircut_gwh,
        UncertaintyBudget(**category_sigma_pct),
        life_years=life_years,
        p50_haircut_pct=haircut_pct,
        correlation=correlation,
    )
    if not all(
        _finite(v) and v >= 0
        for v in (
            result.p50_gwh,
            result.p75_gwh,
            result.p90_1yr_gwh,
            result.p90_life_gwh,
        )
    ):
        raise ValueError("uncertainty produces invalid negative/nonfinite energy")
    return result
