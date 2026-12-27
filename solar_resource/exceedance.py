"""Solar PV P50/P75/P90 exceedance build-up (IEC 61724-1 / IEA-PVPS Task 13).

The photovoltaic analogue of ``wind_resource.bankable_aep``'s IEC 61400-15-2 uncertainty
build-up: turn a deterministic P50 annual energy into bankable P75/P90 exceedance levels
from a config-first 1-sigma uncertainty budget. The maths is identical to the wind side
(normal-distribution exceedance, root-sum-of-squares category combination with an optional
uniform correlation, and a time-averageable interannual term divided by ``sqrt(N)`` for the
project-life P90); only the uncertainty *categories* differ — they are PV categories
(GHI dataset, transposition, simulation, soiling, module tolerance, thermal, availability)
rather than wind categories.

This module is **pure** — it imports neither ``pvlib`` nor ``numpy``; it consumes a P50
energy (GWh) that the producer has already computed and returns the exceedance levels. So
the frozen-export adapter can build P75/P90 exports without dragging the optional ``[solar]``
toolchain (CASPER). The exceedance z-table is the SHARED ``analytics.core.exceedance`` table
(one table for wind and solar — parity-tested, never forked).

Default budget provenance: the shared 1-sigma figures stand in ``config/defaults.yaml``, not
here (ARCH-01, #2697). They are literature-typical for a tropical
fixed-tilt utility-scale plant (IEA-PVPS Task 13 "Uncertainties in Yield Assessments",
IEC 61724-1). They are NOT site-specific; a real lender energy-yield assessment supplies a
site budget either programmatically (constructing a ``SolarUncertaintyBudget`` and passing
it to ``compute_solar_aep(uncertainty_budget=...)``) or config-first via the scenario's
OPTIONAL ``resource.solar.uncertainty`` block (#604): ``SolarResourceConfig.from_scenario``
accepts the block, and :func:`solar_uncertainty_from_config` peels the ``p50_haircut_pct`` /
``correlation`` / ``life_years`` exceedance knobs off it before building the budget
(mirroring the wind side's ``resource.uncertainty`` helper in
``wind_resource.aep_summary``). A scenario WITHOUT the block behaves byte-identically
to the pre-wiring defaults — default budget, haircut 0.0; the wind-side no-EYA haircut policy
default (#587) deliberately does NOT port to solar. The combined 1-year sigma at the
defaults is ~7.6%.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from typing import Any, List, Mapping, Optional

from analytics.core.exceedance import (
    EXCEEDANCE_Z,
    exceedance_value,
    shared_sigma_defaults,
)

__all__ = [
    "SolarUncertaintyBudget",
    "SolarExceedanceResult",
    "exceedance_levels_solar",
    "solar_sigmas_from_shared_defaults",
    "solar_uncertainty_from_config",
]


@dataclass(frozen=True)
class SolarUncertaintyBudget:
    """Relative (% of P50 energy) 1-sigma PV uncertainties — IEA-PVPS Task 13 categories.

    All but ``interannual_ghi_variability_pct`` are treated as *systematic* (constant over
    the project life); the interannual GHI term is the single time-averageable component and
    is divided by ``sqrt(life_years)`` for the multi-year P90, exactly mirroring the wind
    budget's interannual handling. The class holds no figure of its own: :meth:`shared_defaults`
    reads the shared ones from ``config/defaults.yaml``, and a caller supplies a site budget programmatically via
    ``compute_solar_aep(uncertainty_budget=...)`` or config-first via the scenario's
    ``resource.solar.uncertainty`` block (#604; parsed by
    :func:`solar_uncertainty_from_config`).

    Boundary note (avoids double-counting): year-1 DC degradation and multi-year degradation
    belong in the *loss/degradation* chain and the finance degradation schedule respectively,
    NOT here — this budget is energy-yield *uncertainty*, not an energy *derate*.
    """

    interannual_ghi_variability_pct: float
    ghi_dataset_pct: float
    transposition_pct: float
    pv_simulation_pct: float
    soiling_pct: float
    module_power_tolerance_pct: float
    thermal_model_pct: float
    availability_pct: float

    @classmethod
    def shared_defaults(cls) -> "SolarUncertaintyBudget":
        """The shared figures of ``config/defaults.yaml``, which belong to no project."""
        names = tuple(f.name for f in fields(cls))
        return cls(**shared_sigma_defaults("solar_resource", names))

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise TypeError(f"{f.name} must be numeric; got {value!r}")
            if not math.isfinite(float(value)):
                raise ValueError(f"{f.name} must be finite; got {value!r}")
            if value < 0.0:
                raise ValueError(f"{f.name} must be >= 0 (percent); got {value}")

    def systematic_sigma_pct(self, correlation: float = 0.0) -> float:
        """Combined sigma of the systematic (non-interannual) categories.

        ``correlation`` rho in [0, 1] is a uniform inter-category correlation. With a single
        uniform rho the variance is ``(1-rho)*RSS^2 + rho*(sum sigma)^2``, so rho=0 -> the
        IEC/IEA-PVPS root-sum-of-squares baseline and rho=1 -> the fully-correlated linear
        sum. Default 0.0 preserves the RSS baseline (identical convention to the wind budget).
        """
        if (
            isinstance(correlation, bool)
            or not isinstance(correlation, (int, float))
            or not math.isfinite(float(correlation))
        ):
            raise ValueError(
                f"correlation must be a finite numeric value; got {correlation!r}"
            )
        rho = min(max(float(correlation), 0.0), 1.0)
        sigmas = (
            self.ghi_dataset_pct,
            self.transposition_pct,
            self.pv_simulation_pct,
            self.soiling_pct,
            self.module_power_tolerance_pct,
            self.thermal_model_pct,
            self.availability_pct,
        )
        rss_sq = float(sum(s**2 for s in sigmas))
        lin_sq = float(sum(sigmas)) ** 2
        return math.sqrt((1.0 - rho) * rss_sq + rho * lin_sq)

    def combined_sigma_pct(self, life_years: float, correlation: float = 0.0) -> float:
        """Total sigma for an averaging window of ``life_years`` years."""
        if (
            isinstance(life_years, bool)
            or not isinstance(life_years, (int, float))
            or not math.isfinite(float(life_years))
            or float(life_years) < 1.0
        ):
            raise ValueError(
                f"life_years must be a finite number >= 1; got {life_years!r}"
            )
        iav = self.interannual_ghi_variability_pct / math.sqrt(float(life_years))
        return math.sqrt(self.systematic_sigma_pct(correlation) ** 2 + iav**2)

    @classmethod
    def from_scenario(cls, block: Mapping[str, Any]) -> "SolarUncertaintyBudget":
        """Build a budget from a ``resource.solar.uncertainty`` mapping (CESSPIT: explicit keys).

        Consumes the BUDGET keys only (the category 1-sigma ``*_pct`` fields). The
        ``p50_haircut_pct`` / ``correlation`` / ``life_years`` exceedance knobs are NOT
        budget fields and must be peeled off first — :func:`solar_uncertainty_from_config`
        does exactly that, and is how the producer consumes a scenario-declared
        ``resource.solar.uncertainty`` block (#604).

        Unknown keys RAISE rather than being silently dropped, so a typo (e.g.
        ``soling_pct``) fails loud instead of reverting to a default.
        """
        known = {f.name for f in fields(cls)}
        unknown = [k for k in block if k not in known]
        if unknown:
            raise KeyError(
                f"resource.solar.uncertainty has unknown field(s): {sorted(unknown)}; "
                f"valid keys: {sorted(known)}"
            )
        return replace(cls.shared_defaults(), **block)


def solar_sigmas_from_shared_defaults(block: Optional[Mapping[str, Any]]) -> List[str]:
    """The one-sigma figures that the scenario leaves out, so the shared ones are used."""
    return sorted({f.name for f in fields(SolarUncertaintyBudget)} - set(block or {}))


def _require_finite_range(
    value: Any,
    name: str,
    *,
    low: float,
    high: Optional[float] = None,
    upper_inclusive: bool = True,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite numeric value; got {value!r}")
    out = float(value)
    if not math.isfinite(out) or out < low:
        raise ValueError(f"{name} must be finite and >= {low}; got {value!r}")
    if high is not None:
        if (upper_inclusive and out > high) or (not upper_inclusive and out >= high):
            op = "<=" if upper_inclusive else "<"
            raise ValueError(f"{name} must satisfy {name} {op} {high}; got {value!r}")
    return out


def solar_uncertainty_from_config(
    block: Optional[Mapping[str, Any]],
) -> "tuple[SolarUncertaintyBudget, float, float, Optional[int]]":
    """Budget + exceedance knobs from a ``resource.solar.uncertainty`` mapping (#604).

    The solar analogue of ``wind_resource.aep_summary._uncertainty_from_config``:
    the ``p50_haircut_pct`` / ``correlation`` / ``life_years`` knobs are peeled off the
    block FIRST (they parameterise the exceedance build-up, not the 1-sigma budget), and
    the remainder is handed to :meth:`SolarUncertaintyBudget.from_scenario`, so an unknown
    or typo'd budget key still fails loud (CESSPIT typo protection).

    Args:
        block: The scenario's ``resource.solar.uncertainty`` mapping, or None when the
            scenario does not declare one.

    Returns:
        ``(budget, p50_haircut_pct, correlation, life_years)``. With ``block=None`` (or an
        empty mapping) this is
        ``(SolarUncertaintyBudget.shared_defaults(), 0.0, 0.0, None)``. ``life_years``
        is None when the block names none: the project's own life then applies, never a
        figure from here (#2697). The absent-knob haircut default is
        0.0 — the wind side's no-EYA ``RECOMMENDED_P50_HAIRCUT_PCT`` policy default (#587)
        deliberately does NOT port to solar (a separate user/policy decision).

    Raises:
        KeyError: an unknown budget field remains after the knobs are peeled off.
        TypeError / ValueError: a knob or budget value is non-numeric or out of range.
    """
    if block is None:
        block = {}
    unc = dict(block)
    p50_haircut_pct = _require_finite_range(
        unc.pop("p50_haircut_pct", 0.0),
        "p50_haircut_pct",
        low=0.0,
        high=100.0,
        upper_inclusive=False,
    )
    correlation = _require_finite_range(
        unc.pop("correlation", 0.0),
        "correlation",
        low=0.0,
        high=1.0,
        upper_inclusive=True,
    )
    stated_life = unc.pop("life_years", None)
    if stated_life is None:
        life_years = None
    elif (
        isinstance(stated_life, bool)
        or not isinstance(stated_life, int)
        or stated_life < 1
    ):
        raise ValueError(f"life_years must be an integer >= 1; got {stated_life!r}")
    else:
        life_years = stated_life
    return (
        SolarUncertaintyBudget.from_scenario(unc),
        p50_haircut_pct,
        correlation,
        life_years,
    )


@dataclass(frozen=True)
class SolarExceedanceResult:
    """P50/P75/P90 annual energy (GWh) — shape-identical to wind ``ExceedanceResult``.

    ``p90_1yr_gwh`` uses the single-year sigma (the interannual term un-reduced); ``p90_life_gwh``
    uses the project-life sigma (interannual term divided by ``sqrt(life_years)``), so it sits
    above the 1-year P90.
    """

    p50_gwh: float
    p75_gwh: float
    p90_1yr_gwh: float
    p90_life_gwh: float
    sigma_1yr_pct: float
    sigma_life_pct: float
    life_years: int


def exceedance_levels_solar(
    p50_gwh: float,
    budget: SolarUncertaintyBudget,
    *,
    life_years: int,
    p50_haircut_pct: float = 0.0,
    correlation: float = 0.0,
) -> SolarExceedanceResult:
    """P50/P75/P90 (1-year and project-life) PV energy from an uncertainty budget.

    The PV analogue of ``wind_resource.bankable_aep.exceedance_levels``, sharing the
    ``analytics.core.exceedance`` z-table and formula.

    Args:
        p50_gwh: The deterministic (modelled) P50 annual energy in GWh. Must be > 0.
        budget: The 1-sigma uncertainty budget (% of P50).
        life_years: Averaging window for the project-life P90 (the interannual term is
            divided by ``sqrt(life_years)``), as the project states it.
        p50_haircut_pct: A bankability haircut applied to the modelled P50 BEFORE the
            exceedance build-up (default 0.0 = no haircut).
        correlation: Uniform inter-category correlation rho in [0, 1] (0.0 = RSS baseline).

    Returns:
        A :class:`SolarExceedanceResult`.

    Raises:
        ValueError: if ``p50_gwh`` is not positive.
    """
    if (
        isinstance(p50_gwh, bool)
        or not isinstance(p50_gwh, (int, float))
        or not math.isfinite(float(p50_gwh))
        or float(p50_gwh) <= 0.0
    ):
        raise ValueError(f"p50_gwh must be > 0; got {p50_gwh!r}")
    if (
        isinstance(life_years, bool)
        or not isinstance(life_years, int)
        or life_years < 1
    ):
        raise ValueError(f"life_years must be an integer >= 1; got {life_years!r}")
    haircut = _require_finite_range(
        p50_haircut_pct,
        "p50_haircut_pct",
        low=0.0,
        high=100.0,
        upper_inclusive=False,
    )
    rho = _require_finite_range(
        correlation, "correlation", low=0.0, high=1.0, upper_inclusive=True
    )
    p50 = float(p50_gwh) * (1.0 - haircut / 100.0)
    sig1 = budget.combined_sigma_pct(1.0, rho)
    sigl = budget.combined_sigma_pct(life_years, rho)
    return SolarExceedanceResult(
        p50_gwh=p50,
        p75_gwh=exceedance_value(p50, sig1, EXCEEDANCE_Z[75]),
        p90_1yr_gwh=exceedance_value(p50, sig1, EXCEEDANCE_Z[90]),
        p90_life_gwh=exceedance_value(p50, sigl, EXCEEDANCE_Z[90]),
        sigma_1yr_pct=sig1,
        sigma_life_pct=sigl,
        life_years=life_years,
    )
