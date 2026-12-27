"""FX Structured Block Contracts (v14R6).

Provides canonical FX data structures for multi-currency project scenarios.
All structures follow CESSPIT (immutable, validated) and CCCDIR (fully commented)
standards for production use.

Key Structures:
  - FXStructuredBlock: Configuration and snapshot of FX strategy.
  - FXCurveOutput: Time-series FX rates (LKR/USD, LKR/CNY, etc.).
  - FXRiskProfile: Lender-grade FX risk metrics (VaR, CVaR, concentration).
  - FXVolumetry: Debt and revenue exposure by currency and time.

Integration:
  Wired into ScenarioResult.fx_block, ScenarioResult.fx_curve,
  and ScenarioResult.fx_risk_profile during pipeline_v14 execution.

Usage Pattern (GWTF):
  1. Create FXStructuredBlock from config or default strategy
  2. Run compute_fx_curve() to generate time-series projection
  3. Compute risk metrics via compute_fx_risk_profile()
  4. Attach all three to ScenarioResult for export/dashboarding
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

# ═════════════════════════════════════════════════════════════════════════════
# IMPORTS: Pydantic v2 Migration Support (Module-Level)
# ═════════════════════════════════════════════════════════════════════════════
# CRITICAL: Import Pydantic at module level to avoid E402 (module-level import not at top)
from pydantic import BaseModel, ConfigDict

from analytics.core.strict_validation import is_boolean_scalar, is_finite_real

# ═════════════════════════════════════════════════════════════════════════════
# FXVolumetry – Debt and Revenue Exposure by Currency and Time
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXVolumetry:
    """Per-period (annual) FX exposure snapshot.

    Captures total debt and revenue exposure by currency for a given period.
    Used to compute portfolio-level FX risk (VaR, CVaR, concentration).

    All debt amounts are USD-EQUIVALENT (the engine's native debt unit), labelled by the
    currency the debt is DENOMINATED in, so the currency-share split and the VaR combine
    like-for-like figures without a spot round-trip. ``total_debt_lkr`` is therefore the
    USD-equivalent value of the LKR-denominated tranche(s), etc.

    Fields:
        period: Period index (0 = Year 0, 1 = Year 1, etc.)
        total_debt_lkr: USD-equivalent committed debt denominated in LKR.
        total_debt_usd: USD-equivalent committed debt denominated in USD (incl. DFI).
        total_debt_cny: USD-equivalent committed debt denominated in CNY (if applicable).
        revenue_lkr: Annual revenue in LKR during period.
        revenue_usd: Annual revenue in USD during period (if any).
        interest_lkr: Annual interest expense (USD-equivalent) on LKR debt.
        principal_lkr: Annual principal repayment (USD-equivalent) on LKR debt.
    """

    period: int
    total_debt_lkr: float
    total_debt_usd: float
    total_debt_cny: float = 0.0
    revenue_lkr: float = 0.0
    revenue_usd: float = 0.0
    interest_lkr: float = 0.0
    principal_lkr: float = 0.0
    interest_usd: float = 0.0

    def __post_init__(self) -> None:
        """Validate non-boolean finite scalar fields on FXVolumetry."""
        if (
            is_boolean_scalar(self.period)
            or not isinstance(self.period, int)
            or self.period < 0
        ):
            raise ValueError(
                f"FXVolumetry: period must be a non-negative int, got {self.period!r}"
            )
        for fname in (
            "total_debt_lkr",
            "total_debt_usd",
            "total_debt_cny",
            "revenue_lkr",
            "revenue_usd",
            "interest_lkr",
            "interest_usd",
            "principal_lkr",
        ):
            val = getattr(self, fname)
            if not is_finite_real(val):
                raise ValueError(
                    f"FXVolumetry: {fname} must be a finite numeric value, got {val!r}"
                )

    @property
    def total_usd_exposure_equivalent(self) -> float:
        """Total debt + interest exposure in USD-equivalent.

        All fields are already USD-equivalent (labelled by denomination currency), so this
        is a straight sum — no spot conversion. For risk-adjusted analysis (VaR/CVaR/
        concentration) use FXRiskProfile instead.
        """
        return (
            self.total_debt_lkr
            + self.total_debt_usd
            + self.total_debt_cny
            + self.interest_lkr
        )


# ═════════════════════════════════════════════════════════════════════════════
# FXCurveOutput – Time-Series FX Rates
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXCurveOutput:
    """Time-series FX rate projections (canonical format).

    Stores annual FX rates for each currency pair required by the model.
    All rates are spot rates (not forward); used for P&L conversion and risk.

    Fields:
        years: Annual year labels [0, 1, 2, ..., n_periods-1].
        lkr_usd: Annual LKR/USD rates (e.g., [300, 302, 305, ...]).
        lkr_cny: Annual LKR/CNY rates (optional, for DFI tranches).
        lkr_eur: Annual LKR/EUR rates (optional, if EUR debt exists).
        lkr_gbp: Annual LKR/GBP rates (optional).
        source: Description of curve source ('base_case', 'stress', 'ppp_adjusted').
        notes: Free-form documentation (e.g., 'historical_avg_volatility_15pct').
    """

    years: List[int]
    lkr_usd: List[float]  # LKR per USD
    lkr_cny: Optional[List[float]] = None
    lkr_eur: Optional[List[float]] = None
    lkr_gbp: Optional[List[float]] = None
    source: str = "base_case"
    notes: str = ""

    def __post_init__(self) -> None:
        """CESSPIT Validation: Ensure curve consistency."""
        if len(self.years) != len(self.lkr_usd):
            raise ValueError(
                f"FXCurveOutput: years and lkr_usd must have same length. "
                f"Got len(years)={len(self.years)}, len(lkr_usd)={len(self.lkr_usd)}"
            )

        # Validate optional curves if present
        for curve_name, curve_data in [
            ("lkr_cny", self.lkr_cny),
            ("lkr_eur", self.lkr_eur),
            ("lkr_gbp", self.lkr_gbp),
        ]:
            if curve_data is not None:
                if len(curve_data) != len(self.years):
                    raise ValueError(
                        f"FXCurveOutput: {curve_name} must have same length as years. "
                        f"Got len({curve_name})={len(curve_data)}, len(years)={len(self.years)}"
                    )
                for idx, rate in enumerate(curve_data):
                    if not is_finite_real(rate) or float(rate) <= 0.0:
                        raise ValueError(
                            f"FXCurveOutput: {curve_name}[{idx}]={rate!r} must be > 0 and finite"
                        )

        # Validate all primary rates are finite and positive
        for idx, rate in enumerate(self.lkr_usd):
            if not is_finite_real(rate) or float(rate) <= 0.0:
                raise ValueError(
                    f"FXCurveOutput: lkr_usd[{idx}]={rate!r} must be > 0 and finite"
                )

    def get_rate(self, year: int, pair: str = "lkr_usd") -> float:
        """Retrieve FX rate for a given year and currency pair.

        Args:
            year: Year index (0-based).
            pair: Currency pair name ('lkr_usd', 'lkr_cny', 'lkr_eur', 'lkr_gbp').

        Returns:
            Float rate (e.g., 300.5 for LKR/USD).

        Raises:
            IndexError if year not in curve.
            ValueError if pair not available.
        """
        if year not in self.years:
            raise IndexError(f"FXCurveOutput: year {year} not in curve {self.years}")

        idx = self.years.index(year)

        if pair == "lkr_usd":
            return self.lkr_usd[idx]
        elif pair == "lkr_cny":
            if self.lkr_cny is None:
                raise ValueError(f"FXCurveOutput: pair '{pair}' not available in curve")
            return self.lkr_cny[idx]
        elif pair == "lkr_eur":
            if self.lkr_eur is None:
                raise ValueError(f"FXCurveOutput: pair '{pair}' not available in curve")
            return self.lkr_eur[idx]
        elif pair == "lkr_gbp":
            if self.lkr_gbp is None:
                raise ValueError(f"FXCurveOutput: pair '{pair}' not available in curve")
            return self.lkr_gbp[idx]
        else:
            raise ValueError(f"FXCurveOutput: unknown currency pair '{pair}'")

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict for export/dashboarding."""
        return {
            "years": self.years,
            "lkr_usd": self.lkr_usd,
            "lkr_cny": self.lkr_cny,
            "lkr_eur": self.lkr_eur,
            "lkr_gbp": self.lkr_gbp,
            "source": self.source,
            "notes": self.notes,
        }


# ═════════════════════════════════════════════════════════════════════════════
# FXRiskProfile – Lender-Grade FX Risk Metrics
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXRiskProfile:
    """Lender-grade FX risk assessment (CASPER output).

    Provides VaR, CVaR, and portfolio concentration metrics for:
    - Debt service (principal + interest) by currency
    - Revenue exposure by currency
    - Correlation break risk (e.g., LKR weakening while local rates rise)

    Used in credit memos and covenant dashboards to communicate FX risk
    to lenders and equity investors.

    Fields:
        var_95_usd_million: 95% VaR of portfolio (USD millions).
        cvar_95_usd_million: 95% CVaR (expected shortfall) of portfolio.
        debt_lkr_pct: Percentage of debt in LKR.
        debt_usd_pct: Percentage of debt in USD.
        debt_cny_pct: Percentage of debt in CNY (if applicable).
        debt_concentration_hhi: Herfindahl index of debt concentration (0 = uniform, 1 = all in one).
        revenues_lkr_pct: Percentage of revenues in LKR.
        correlation_shock_scenario: Description of stress test applied (e.g., 'LKR -15% with rate shock').
        worst_case_year: Year of maximum stress (from simulation).
        recovery_years_to_1x_llcr: Years until LLCR recovers to 1.0x (from stress year).
    """

    var_95_usd_million: float
    cvar_95_usd_million: float
    debt_lkr_pct: float
    debt_usd_pct: float
    debt_cny_pct: float = 0.0
    debt_concentration_hhi: float = 0.5  # Default: moderate concentration
    revenues_lkr_pct: float = 100.0
    correlation_shock_scenario: str = ""
    worst_case_year: Optional[int] = None
    recovery_years_to_1x_llcr: Optional[int] = None

    def __post_init__(self) -> None:
        """CESSPIT Validation: Ensure risk profile coherence."""
        for fname in (
            "var_95_usd_million",
            "cvar_95_usd_million",
            "debt_lkr_pct",
            "debt_usd_pct",
            "debt_cny_pct",
            "debt_concentration_hhi",
            "revenues_lkr_pct",
        ):
            val = getattr(self, fname)
            if not is_finite_real(val) or float(val) < 0.0:
                raise ValueError(
                    f"FXRiskProfile: {fname} must be a finite non-negative number, got {val!r}"
                )
        if float(self.revenues_lkr_pct) > 100.0:
            raise ValueError(
                f"FXRiskProfile: revenues_lkr_pct must be in [0, 100], got {self.revenues_lkr_pct!r}"
            )

        # Check debt percentages sum to ~100%
        debt_sum = self.debt_lkr_pct + self.debt_usd_pct + self.debt_cny_pct
        if not (95.0 <= debt_sum <= 105.0):
            raise ValueError(
                f"FXRiskProfile: debt percentages must sum to ~100%. "
                f"Got {debt_sum}% (LKR={self.debt_lkr_pct}, USD={self.debt_usd_pct}, CNY={self.debt_cny_pct})"
            )

        # Check VaR <= CVaR
        if self.var_95_usd_million > self.cvar_95_usd_million:
            raise ValueError(
                f"FXRiskProfile: VaR ({self.var_95_usd_million}) must be <= CVaR ({self.cvar_95_usd_million})"
            )

        # Check HHI in valid range [0, 1]
        if not (0.0 <= self.debt_concentration_hhi <= 1.0):
            raise ValueError(
                f"FXRiskProfile: debt_concentration_hhi must be in [0, 1]. Got {self.debt_concentration_hhi}"
            )

    def is_high_risk(self, var_threshold_usd_million: float = 5.0) -> bool:
        """Convenience flag: True if VaR exceeds risk threshold."""
        return self.var_95_usd_million > var_threshold_usd_million

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict for dashboards."""
        return {
            "var_95_usd_million": round(self.var_95_usd_million, 3),
            "cvar_95_usd_million": round(self.cvar_95_usd_million, 3),
            "debt_lkr_pct": round(self.debt_lkr_pct, 1),
            "debt_usd_pct": round(self.debt_usd_pct, 1),
            "debt_cny_pct": round(self.debt_cny_pct, 1),
            "debt_concentration_hhi": round(self.debt_concentration_hhi, 3),
            "revenues_lkr_pct": round(self.revenues_lkr_pct, 1),
            "correlation_shock_scenario": self.correlation_shock_scenario,
            "worst_case_year": self.worst_case_year,
            "recovery_years_to_1x_llcr": self.recovery_years_to_1x_llcr,
            "is_high_risk": self.is_high_risk(),
        }


# ═════════════════════════════════════════════════════════════════════════════
# FXRegimeConfig – Base Configuration (Forward Reference Workaround)
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXRegimeConfig:
    """FX regime configuration for scenario modeling.

    CRITICAL NOTE: This class is referenced by FXRegimeScenario below.
    Defined here to resolve forward reference error (F821).

    Fields:
        base_currency: Base currency (e.g., 'LKR')
        target_currency: Target currency (e.g., 'USD')
        regime_type: Regime type ('fixed', 'floating', 'managed')
        years: Number of years in regime
        annual_depr: Annual depreciation rate (decimal, e.g., 0.025 for 2.5%)
        start_rate: Starting exchange rate (e.g., 333.79 for LKR/USD)
    """

    base_currency: str
    target_currency: str
    regime_type: str
    years: int
    annual_depr: float = 0.0
    start_rate: float = 1.0


# ═════════════════════════════════════════════════════════════════════════════
# FXStructuredBlock – Primary FX Configuration and Snapshot
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXStructuredBlock:
    """Complete FX strategy and execution snapshot for a scenario.

    Combines configuration (how FX risk is managed) with volumetry
    (actual debt/revenue by currency) and risk metrics.

    This is the PRIMARY FX artifact attached to ScenarioResult;
    FXCurveOutput and FXRiskProfile provide supporting detail.

    Fields:
        strategy: FX risk management approach ('natural_hedge', 'fixed_ccy', 'hedged', 'blended').
        base_currency: Scenario base currency (usually 'USD' for NPV).
        reporting_currency: Currency for P&L reporting (usually same as base_currency).
        volumetry: List of FXVolumetry snapshots (one per period).
        debt_tranches: Dict mapping tranche name to currency (e.g., {'LKR_Tranche': 'LKR'}).
        revenue_currencies: List of currencies in which revenues are generated.
        fx_match_ratio: Percentage of debt matched to revenue currency (0-100).
        hedging_coverage_pct: Percentage of FX exposure covered via forwards/hedges.
        notes: Documentation of any special FX assumptions.
    """

    strategy: Literal["natural_hedge", "fixed_ccy", "hedged", "blended"] = "blended"
    base_currency: str = "USD"
    reporting_currency: str = "USD"
    volumetry: List[FXVolumetry] = field(default_factory=list)
    debt_tranches: Dict[str, str] = field(default_factory=dict)
    revenue_currencies: List[str] = field(default_factory=lambda: ["LKR"])
    fx_match_ratio: float = 0.0  # Percentage [0, 100]
    hedging_coverage_pct: float = 0.0  # Percentage [0, 100]
    notes: str = ""

    def __post_init__(self) -> None:
        """CESSPIT Validation: Ensure FX block coherence."""
        # Validate percentages
        if not is_finite_real(self.fx_match_ratio) or not (
            0.0 <= self.fx_match_ratio <= 100.0
        ):
            raise ValueError(
                f"FXStructuredBlock: fx_match_ratio must be in [0, 100] and finite. Got {self.fx_match_ratio!r}"
            )

        if not is_finite_real(self.hedging_coverage_pct) or not (
            0.0 <= self.hedging_coverage_pct <= 100.0
        ):
            raise ValueError(
                f"FXStructuredBlock: hedging_coverage_pct must be in [0, 100] and finite. Got {self.hedging_coverage_pct!r}"
            )

        # Validate base and reporting currencies
        valid_currencies = {"USD", "LKR", "CNY", "EUR", "GBP"}
        if self.base_currency not in valid_currencies:
            raise ValueError(
                f"FXStructuredBlock: base_currency '{self.base_currency}' not in {valid_currencies}"
            )

        if self.reporting_currency not in valid_currencies:
            raise ValueError(
                f"FXStructuredBlock: reporting_currency '{self.reporting_currency}' not in {valid_currencies}"
            )

    def total_periods(self) -> int:
        """Return number of periods in volumetry."""
        return len(self.volumetry)

    def total_debt_usd_equivalent(
        self, spot_rate_lkr_usd: float | None = None
    ) -> float:
        """Total debt in USD-equivalent (straight sum across currencies).

        All FXVolumetry debt fields are USD-EQUIVALENT (labelled by denomination
        currency), so this is a plain sum — NO spot conversion. The previous code
        divided the already-USD ``total_debt_lkr`` by spot (the same unit bug fixed in
        the VaR and total_usd_exposure_equivalent), under-counting the total by ~half.

        Args:
            spot_rate_lkr_usd: Accepted for back-compat but UNUSED — the figures are
                already in USD-equivalent.

        Returns:
            Sum of final-period debt in USD-equivalent.
        """
        del spot_rate_lkr_usd  # unused: fields are already USD-equivalent
        if not self.volumetry:
            return 0.0
        final_period = self.volumetry[-1]
        return (
            final_period.total_debt_usd
            + final_period.total_debt_lkr
            + final_period.total_debt_cny
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict for export/dashboarding."""
        return {
            "strategy": self.strategy,
            "base_currency": self.base_currency,
            "reporting_currency": self.reporting_currency,
            "volumetry": [
                {
                    "period": v.period,
                    "total_debt_lkr": round(v.total_debt_lkr, 2),
                    "total_debt_usd": round(v.total_debt_usd, 2),
                    "total_debt_cny": round(v.total_debt_cny, 2),
                    "revenue_lkr": round(v.revenue_lkr, 2),
                    "revenue_usd": round(v.revenue_usd, 2),
                    "interest_lkr": round(v.interest_lkr, 2),
                    "interest_usd": round(v.interest_usd, 2),
                    "principal_lkr": round(v.principal_lkr, 2),
                }
                for v in self.volumetry
            ],
            "debt_tranches": self.debt_tranches,
            "revenue_currencies": self.revenue_currencies,
            "fx_match_ratio": round(self.fx_match_ratio, 1),
            "hedging_coverage_pct": round(self.hedging_coverage_pct, 1),
            "notes": self.notes,
        }


# ═════════════════════════════════════════════════════════════════════════════
# Backward Compatibility Wrapper (Sprint 12 Pydantic v2 Migration)
# ═════════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FXRegimeScenario:
    """Backward compatibility wrapper for FX regime configurations.

    CRITICAL: This class uses FXRegimeConfig defined above (no forward reference).
    Used in legacy tests and transition code during Pydantic v2 migration.
    """

    config: FXRegimeConfig
    scenario_name: str = "base"

    @property
    def regime_type(self) -> str:
        """Extract regime type from config."""
        return self.config.regime_type


# ═════════════════════════════════════════════════════════════════════════════
# Pydantic v2 Stub (Backward Compatibility)
# ═════════════════════════════════════════════════════════════════════════════


class FXMonteCarloConfig(BaseModel):
    """Legacy stub for FX Monte Carlo test compatibility.

    Supports Pydantic v2 migration (allows arbitrary types and extra fields).
    """

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)


# ═════════════════════════════════════════════════════════════════════════════
# Public API Exports
# ═════════════════════════════════════════════════════════════════════════════

__all__ = [
    "FXVolumetry",
    "FXCurveOutput",
    "FXRiskProfile",
    "FXStructuredBlock",
    "FXRegimeConfig",
    "FXRegimeScenario",
    "FXMonteCarloConfig",
]

# EOF - analytics/fx/fx_contracts.py
