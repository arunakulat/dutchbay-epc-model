"""Enhanced V14 pipeline with comprehensive analytics integration.

This module extends the base pipeline_v14.py with optional analytics:
- Returns analysis (project & equity IRR/NPV/MIRR)
- Risk metrics (VaR, CVaR, tail risk)
- Sensitivity analysis (tornado charts)
- Scenario comparison
- Monte Carlo simulation

All analytics are CONFIG-DRIVEN and OPTIONAL.
Disabled by default to maintain backward compatibility.

Usage:
------
>>> from analytics.pipeline_analytics_v14 import run_v14_pipeline_with_analytics
>>> result = run_v14_pipeline_with_analytics(
...     config='scenarios/dutchbay_basecase_2025Q4.yaml',
...     enable_returns=True,
...     enable_risk=True,
... )
>>> print(result['returns_analysis'].project_returns.project_irr)
0.1245
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

# Canonical finance pipeline (returns annual_rows / debt_result / kpis). The legacy
# wind-only analytics/pipeline_v14.py — a different result shape lacking these finance
# keys — was retired in #456 (folded onto pipeline_v14_enhanced).
from analytics.mc.covenant import (
    declared_confidence_level,
    declared_min_llcr_covenant,
    declared_min_plcr_covenant,
    require_declared_min_dscr_covenant,
)
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config

# Analytics modules (optional imports with graceful degradation)
try:
    from analytics.core.returns import (
        AllReturns,
        ReturnsConfig,
        summarize_all_returns,
    )

    RETURNS_AVAILABLE = True
except ImportError:
    RETURNS_AVAILABLE = False

try:
    from analytics.core.risk_metrics import (
        RiskConfig,
        TailRiskAnalyzer,
    )

    RISK_AVAILABLE = True
except ImportError:
    RISK_AVAILABLE = False

logger = logging.getLogger(__name__)

# ═════════════════════════════════════════════════════════════════════════════
# ANALYTICS RESULT CONTRACTS
# ═════════════════════════════════════════════════════════════════════════════


class AnalyticsEnablement(BaseModel):
    """Tracks which analytics modules are enabled and available.

    Only the analytics this wrapper actually computes are tracked: returns and risk.
    The former sensitivity / Monte-Carlo / scenario-comparison toggles were dead stubs
    (they silently returned None — real sensitivity lives in ``analytics.sensitivity``
    and the report tornado, real MC in ``analytics.mc``); they were removed in #472/#489
    (PIPE-6) rather than duplicated here.
    """

    model_config = ConfigDict(frozen=True)

    returns_enabled: bool = Field(default=False)
    returns_available: bool = Field(default=False)

    risk_enabled: bool = Field(default=False)
    risk_available: bool = Field(default=False)


class EnhancedAnalyticsResult(BaseModel):
    """Complete analytics result (extends base pipeline)."""

    model_config = ConfigDict(frozen=True)

    # Base pipeline result (all keys preserved)
    base_result: Dict[str, Any] = Field(description="Full base pipeline result")

    # Analytics enablement status
    analytics_enabled: AnalyticsEnablement = Field(description="Which analytics ran")

    # Optional analytics results
    returns_analysis: Optional[AllReturns] = Field(
        default=None, description="Project & equity returns"
    )
    risk_analysis: Optional[Dict[str, Any]] = Field(
        default=None, description="VaR/CVaR/tail risk"
    )


# ═════════════════════════════════════════════════════════════════════════════
# ANALYTICS CALCULATION FUNCTIONS
# ═════════════════════════════════════════════════════════════════════════════


def _calculate_returns_analysis(
    base_result: Dict[str, Any],
    config: Dict[str, Any],
) -> Optional[AllReturns]:
    """Calculate project & equity returns from the base pipeline result.

    All series on this call path are USD and operating-year aligned: CFADS is read
    from each enriched row's ``cf_pre_debt`` and debt service from the row-level
    ``debt_service_total`` (both USD, bridge-folded onto operating years by
    ``pipeline_v14_enhanced._enrich_annual_rows_with_debt``). ``capex_fx_rate`` is
    neutralised to 1.0 on the local ReturnsConfig so CAPEX and the equity base stay
    in USD too. Consequence: the returned :class:`AllReturns` keeps its ``*_lkr``
    field suffixes for API stability but carries self-consistent USD on this path.
    This surface feeds no committed KPI (those come from the finance engine); it is
    the enhanced-analytics returns view only.
    """
    if not RETURNS_AVAILABLE:
        logger.warning("Returns module not available; skipping returns analysis")
        return None

    try:
        # Extract required data from base pipeline result
        annual_rows = base_result.get("annual_rows", [])

        if not annual_rows:
            logger.warning("No annual_rows in base result; skipping returns")
            return None

        # Build CFADS and debt-service series BOTH from the enriched per-row USD
        # fields so they share currency (USD) AND period alignment. The enriched
        # rows carry cf_pre_debt (USD CFADS) and a row-level debt_service_total
        # (USD, mapped to each operating year via the canonical debt-period map,
        # with the construction/bridge lead-in folded into year 1 by
        # pipeline_v14_enhanced._enrich_annual_rows_with_debt). Previously CFADS was
        # read in LKR (cfads_final_lkr) while debt service was sliced from the
        # PERIOD-indexed debt_result["debt_service_total"] (USD, with a construction
        # lead-in) -> a currency mismatch (~FX rate) plus a multi-year phase offset
        # that made debt service ~vanish and grossly inflated the geared equity IRR.
        cfads_series = [float(row.get("cf_pre_debt", 0.0)) for row in annual_rows]
        debt_service_series = [
            float(row.get("debt_service_total", 0.0)) for row in annual_rows
        ]

        # Build ReturnsConfig from the scenario config, then force a USD-consistent
        # variant for THIS call: cfads/debt above are USD, so keep CAPEX and the
        # equity base in USD too by neutralising the LKR conversion
        # (capex_fx_rate=1.0 -> CAPEX stays capex_usd, equity base =
        # capex_usd * (1 - debt_ratio)). The shared returns library keeps its LKR
        # semantics for its other callers; only this call site is USD-consistent.
        returns_config = ReturnsConfig.from_yaml(config).model_copy(
            update={"capex_fx_rate": 1.0}
        )

        # Calculate all returns
        all_returns = summarize_all_returns(
            cfads_series=cfads_series,
            debt_service_series=debt_service_series,
            config=returns_config,
        )

        logger.info(
            "Returns analysis complete: Project IRR=%.2f%%, Equity IRR=%.2f%%",
            (all_returns.project_returns.project_irr or 0.0) * 100,
            (all_returns.equity_returns.equity_irr or 0.0) * 100,
        )

        return all_returns

    except Exception as exc:
        logger.error("Returns analysis failed: %s", exc, exc_info=True)
        return None


def _calculate_risk_analysis(
    base_result: Dict[str, Any],
    config: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Calculate risk metrics (VaR, CVaR, tail risk) on the LKR CFADS series.

    Currency basis (#586, documented deliberately): this risk path reads
    ``cfads_final_lkr``, so every level-denominated output it produces (VaR/CVaR,
    CFADS percentiles, mean/std) is in **LKR**; ratio/probability outputs are
    currency-free. This differs from the returns path above
    (:func:`_calculate_returns_analysis`), which was made USD-consistent by #559.
    Re-basing the risk series to USD would move reported enhanced-analytics risk
    numbers by roughly the FX rate and is therefore NOT done here — a numeric
    re-basing requires separate user authorization (see #586).
    """
    if not RISK_AVAILABLE:
        logger.warning("Risk module not available; skipping risk analysis")
        return None

    try:
        annual_rows = base_result.get("annual_rows", [])
        if not annual_rows:
            logger.warning("No annual_rows; skipping risk analysis")
            return None

        # LKR basis — see the docstring above before changing this key (#586).
        cfads_series = [float(row.get("cfads_final_lkr", 0.0)) for row in annual_rows]

        # Deterministic risk metrics on the scenario CFADS series.
        cfads_arr = np.asarray(cfads_series, dtype=float)

        # RiskConfig requires covenant/target thresholds, but the VaR/CVaR and
        # percentile metrics computed here use only confidence_level. Every value is
        # the scenario's own declaration (GWTF ARCH-01, no 0.95 / 1.0 defaults): a
        # scenario that declares no confidence level or DSCR covenant gets no
        # deterministic risk block. LLCR/PLCR are inert here and borrow the DSCR
        # covenant when the scenario declares none.
        confidence = declared_confidence_level(config)
        constraints = config.get("constraints", {})
        if (
            confidence is None
            or not isinstance(constraints, Mapping)
            or (constraints.get("min_dscr_covenant") is None)
        ):
            logger.warning(
                "Risk analysis not run: the scenario declares no %s",
                (
                    "tail-risk confidence level (monte_carlo.var_confidence)"
                    if confidence is None
                    else "constraints.min_dscr_covenant"
                ),
            )
            return None
        dscr_cov = require_declared_min_dscr_covenant(config)
        risk_config = RiskConfig(
            confidence_level=confidence,
            target_return=float(
                config.get("returns", {}).get("equity_discount_rate", 0.0)
            ),
            min_dscr=dscr_cov,
            min_llcr=declared_min_llcr_covenant(config) or dscr_cov,
            min_plcr=declared_min_plcr_covenant(config) or dscr_cov,
        )
        analyzer = TailRiskAnalyzer(config=risk_config)

        var_cvar = analyzer.calculate_var_cvar(
            returns=cfads_arr, return_type="cfads_final_lkr"
        )
        percentiles = analyzer.percentile_analysis(returns=cfads_arr)

        logger.info(
            "Risk analysis complete: %s=%.2f, %s=%.2f",
            var_cvar.var_label,
            var_cvar.var,
            var_cvar.cvar_label,
            var_cvar.cvar,
        )

        # The deterministic VaR/CVaR + percentile metrics above are computed on this single
        # scenario's CFADS series and stand alone. The full MC-distribution
        # TailRiskAnalyzer.tail_risk_report() (per-metric VaR/CVaR for equity/project IRR &
        # NPV + covenant-breach probabilities) is available via the canonical MC path —
        # analytics.mc.engine.MonteCarloEngine feeding
        # analytics.capital_risk_layer_v14.build_capital_risk_report_from_mc_result
        # (opt-in production caller: app.reports.capital_risk_emit, #779; the toy
        # driver-MC runner was retired by #780). It is a separate opt-in surface that
        # runs its own Monte-Carlo, so it is not run inline here — keeping this
        # per-scenario pipeline block fast and free of MC configuration.
        return {
            "var_cvar": var_cvar.model_dump(),
            "percentiles": percentiles.model_dump(),
        }

    except Exception as exc:
        logger.error("Risk analysis failed: %s", exc, exc_info=True)
        return None


# ═════════════════════════════════════════════════════════════════════════════
# MAIN ENHANCED PIPELINE FUNCTION
# ═════════════════════════════════════════════════════════════════════════════


def run_v14_pipeline_with_analytics(
    config: str | Path | Mapping[str, Any],
    validation_mode: str = "strict",
    validation_modules: List[str] | None = None,
    allow_fx_degradation: bool = False,
    # Analytics enablement flags
    enable_returns: bool = False,
    enable_risk: bool = False,
) -> Dict[str, Any]:
    """Run V14 pipeline with optional analytics modules.

    This is a WRAPPER around the base run_v14_pipeline() that adds optional
    analytics calculations.

    Parameters
    ----------
    config : str | Path | Mapping[str, Any]
        Scenario config (same as base pipeline).
    validation_mode : str, default "strict"
        Validation mode (same as base pipeline).
    validation_modules : list[str] | None
        Modules to validate (same as base pipeline).
    allow_fx_degradation : bool, default False
        FX degradation mode (same as base pipeline).
    enable_returns : bool, default False
        Enable returns analysis (IRR/NPV/MIRR).
    enable_risk : bool, default False
        Enable risk metrics (VaR/CVaR/tail risk).

    Returns
    -------
    dict[str, Any]
        Enhanced result with:
        - All base pipeline keys (annual_rows, debt_result, kpis, etc.)
        - analytics_result: EnhancedAnalyticsResult contract

    Examples
    --------
    >>> result = run_v14_pipeline_with_analytics(
    ...     config='scenarios/dutchbay_basecase_2025Q4.yaml',
    ...     enable_returns=True,
    ...     enable_risk=True,
    ... )
    >>> print(result['analytics_result'].returns_analysis.project_returns.project_irr)
    0.1245
    """
    # ──────────────────────────────────────────────────────────────────────────
    # 1. Run base pipeline (unchanged)
    # ──────────────────────────────────────────────────────────────────────────
    logger.info("Running base V14 pipeline...")
    # The base pipeline loads its config from a path; an inline Mapping config
    # cannot drive it (that path never worked — it raised inside Path(config)).
    # Fail fast with a clear message. allow_fx_degradation is a no-op in the base
    # pipeline (see run_v14_pipeline_enhanced, which discards it) and is
    # intentionally not forwarded.
    if not isinstance(config, (str, Path)):
        raise TypeError(
            "run_v14_pipeline_with_analytics requires a path-based config "
            "(str | Path) to run the base pipeline; inline Mapping configs are "
            "not supported."
        )
    base_result = run_v14_pipeline(
        config=config,
        validation_mode=validation_mode,
        validation_modules=validation_modules,
    )

    # Fail loud if the base pipeline did not return the finance result shape the
    # analytics consume (annual_rows / debt_result / kpis). This wrapper used to
    # import the *wind* run_v14_pipeline, whose result lacks these keys, so the
    # returns/risk analytics silently always returned None.
    missing = [
        k for k in ("annual_rows", "debt_result", "kpis") if k not in base_result
    ]
    if missing:
        raise RuntimeError(
            f"Base pipeline result is missing finance keys {missing}; "
            "run_v14_pipeline_with_analytics must drive the finance pipeline "
            "(analytics.pipeline_v14_enhanced)."
        )

    logger.info("Base pipeline complete. Starting analytics modules...")

    # config is guaranteed path-based (guarded above); resolve for analytics.
    # The finance result does not echo the input config, so load it explicitly.
    config_path = str(config)
    # #1899: as the engine evaluated it, so a declared capex.price_basis is applied. A
    # native-CAPEX scenario (capex.input) keeps its authored form: its returns block
    # stays omitted, a declared boundary (DOM-1645-R4-03).
    from analytics.evaluation_v14 import evaluated_scenario_config

    cfg = dict(load_scenario_config(config_path))
    authored_capex = cfg.get("capex")
    if not (isinstance(authored_capex, Mapping) and "input" in authored_capex):
        cfg = evaluated_scenario_config(cfg)

    # ──────────────────────────────────────────────────────────────────────────
    # 2. Calculate optional analytics
    # ──────────────────────────────────────────────────────────────────────────

    returns_analysis = None
    if enable_returns:
        logger.info("Calculating returns analysis...")
        returns_analysis = _calculate_returns_analysis(base_result, cfg)

    risk_analysis = None
    if enable_risk:
        logger.info("Calculating risk analysis...")
        risk_analysis = _calculate_risk_analysis(base_result, cfg)

    # ──────────────────────────────────────────────────────────────────────────
    # 3. Package analytics result
    # ──────────────────────────────────────────────────────────────────────────

    analytics_enabled = AnalyticsEnablement(
        returns_enabled=enable_returns,
        returns_available=RETURNS_AVAILABLE,
        risk_enabled=enable_risk,
        risk_available=RISK_AVAILABLE,
    )

    analytics_result = EnhancedAnalyticsResult(
        base_result=base_result,
        analytics_enabled=analytics_enabled,
        returns_analysis=returns_analysis,
        risk_analysis=risk_analysis,
    )

    logger.info(
        "Analytics pipeline complete: returns=%s, risk=%s",
        "✓" if returns_analysis else "✗",
        "✓" if risk_analysis else "✗",
    )

    # ──────────────────────────────────────────────────────────────────────────
    # 4. Return enhanced result (backward compatible)
    # ──────────────────────────────────────────────────────────────────────────

    # Preserve all base_result keys at top level
    enhanced_result = dict(base_result)

    # Add analytics under new key
    enhanced_result["analytics_result"] = analytics_result.model_dump()

    return enhanced_result


__all__ = [
    # Main function
    "run_v14_pipeline_with_analytics",
    # Contracts
    "EnhancedAnalyticsResult",
    "AnalyticsEnablement",
]
