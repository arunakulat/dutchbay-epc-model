# analytics/casper/casper_payload.py

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analytics.mc.risk_constrained_debt import Holdout, ModelDebtSearch

import logging
import math
from typing import Any, Mapping, Sequence

from analytics.contracts_v14 import (
    CasperResult,
    MonteCarloResult,
    MultiTechGenerationResult,
    MultiTechWBS,
    ScenarioResult,
    SensitivitySuite,
    TechnologyBreakdown,
)
from analytics.core.strict_validation import is_boolean_scalar, is_finite_real
from analytics.equity_irr_caveat import equity_irr_caveat_from_summary

# Shared, dependency-light covenant-floor resolver (#639): the same 4-path config
# precedence the MC engine's fixed-debt breach test uses, extracted to
# analytics.mc.covenant (stdlib-only; analytics.mc.__init__ is lazy) precisely so
# this contracts-facing module can reuse it WITHOUT importing the heavy MC engine.
from analytics.mc.covenant import stated_min_dscr_covenant
from analytics.run_identity import HOLD_UNION

logger = logging.getLogger(__name__)

# Frozen JSON contract version for CASPER payloads.
# If this ever changes, it MUST be treated as a breaking change and guarded
# by tests + docs/api_contract_casper_result_v*.md.
CASPER_CONTRACT_VERSION = "casper_result_v1"


def build_casper_payload(
    *,
    scenario: ScenarioResult | str,
    monte_carlo: MonteCarloResult | None = None,
    sensitivity: SensitivitySuite | None = None,
    generation: MultiTechGenerationResult | None = None,
    technology_breakdown: Sequence[TechnologyBreakdown] | None = None,
    multi_tech_wbs: MultiTechWBS | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Build a CASPER/GWTF-compliant payload for dashboards and lenders.

    CESSPIT guardrails:
    - Contract-explicit: uses contracts_v14 types (ScenarioResult, CasperResult, …)
      as the only inputs/outputs at this layer.
    - Evidence-based: numbers are derived from engine outputs; no hidden
      recomputation here.
    - Scenario-stable: same config + same upstream results => same payload.

    Parameters
    ----------
    scenario:
        ScenarioResult from run_full_pipeline_v14 (canonical v14 surface).
    monte_carlo:
        Optional MonteCarloResult for this scenario (v14 engine).
    sensitivity:
        Optional SensitivitySuite (tornado) for this scenario.
    generation:
        Optional MultiTechGenerationResult (wind/solar/BESS aggregation).
    technology_breakdown:
        Optional per-technology breakdown for CASPER lenses
        (e.g. wind vs BESS share of AEP/CFADS/CAPEX).
    metadata:
        Free-form small JSON-safe fields for UIs / diagnostics.
        Must not contain large blobs or raw engine tables.

        Convention for tail-risk:
        - metadata["tail_risk"]         = full underlying tables
        - metadata["tail_risk_summary"] = snapshots keyed by metric name
          (this module surfaces that snapshot as top-level `tail_risk`).

    Returns
    -------
    dict
        JSON-safe payload aligned with CasperResult semantics and the
        casper_result_v1 contract, with a deliberately slender surface
        for dashboards and lender exports.
    """
    # Derive baseline KPIs from the ScenarioResult in a contract-explicit way.
    # Prefer a dedicated `kpis` mapping if available; fall back to an empty
    # mapping rather than abusing scenario.as_dict() as KPI storage.
    baseline_kpis: dict[str, float] = {}
    raw_kpis = getattr(scenario, "kpis", None)
    if isinstance(raw_kpis, Mapping):
        # The live ScenarioResult.kpis mapping carries NON-numeric entries alongside the
        # numbers — scenario_name / wacc_label (str), equity_distribution_status (str),
        # dscr_series (list). float() over the whole dict crashed the CASPER export on every
        # real run (it only survived in tests that fed numeric-only fixtures). Keep the
        # numeric scalars (excluding bool) and skip the rest.
        baseline_kpis = {
            str(k): float(v)
            for k, v in raw_kpis.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
            if not is_boolean_scalar(v) and math.isfinite(float(v))
        }

    # Normalise metadata into a mutable dict so we can safely read/augment it.
    metadata_dict: dict[str, Any] = dict(metadata) if metadata is not None else {}

    casper = CasperResult(
        scenario=scenario,
        baseline_kpis=baseline_kpis,
        sensitivities=sensitivity,
        monte_carlo=monte_carlo,
        generation=generation,
        multi_tech_generation_breakdown=(
            list(technology_breakdown) if technology_breakdown is not None else None
        ),
        multi_tech_wbs=multi_tech_wbs,
        metadata=metadata_dict,
    )

    return _casper_to_dict(casper)


# ────────────────────────── internal helpers ────────────────────────────


def _scenario_summary_to_dict(
    s: ScenarioResult | str | None,
    mc: MonteCarloResult | None = None,
) -> dict[str, Any] | None:
    """
    Slender, JSON-safe descriptor for the scenario.

    Intentionally avoids shipping full `config` / `annual_rows` to keep
    payloads light and lender-friendly. Those remain available on disk /
    in the model outputs when deeper audits are required.

    ``CasperResult.scenario`` may be a bare scenario-name string when the full
    ScenarioResult is not available; in that case we emit a minimal descriptor.
    """
    if s is None:
        return None
    if isinstance(s, str):
        return {"scenario_name": s}

    raw_holds = getattr(s, "hold_union", HOLD_UNION)
    holds_tuple = tuple(raw_holds) if raw_holds is not None else HOLD_UNION
    if holds_tuple != HOLD_UNION:
        raise ValueError(
            f"ScenarioResult.hold_union must equal active HOLD_UNION {HOLD_UNION!r}; "
            f"got {raw_holds!r}"
        )
    raw_report_go = getattr(s, "report_go", False)
    if raw_report_go is not False:
        raise ValueError(
            f"ScenarioResult.report_go must remain False under active HOLDs {HOLD_UNION!r}; "
            f"got {raw_report_go!r}"
        )

    data: dict[str, Any] = {
        "scenario_name": s.scenario_name,
        "config_path": s.config_path,
        "validation_mode": s.validation_mode,
        "discount_rate_used": s.discount_rate_used,
        "wacc_label": s.wacc_label,
        "wacc_is_real": getattr(s, "wacc_is_real", None),
        "min_dscr": s.min_dscr,
        "max_debt_usd": s.max_debt_usd,
        "hold_union": list(holds_tuple),
        "report_go": False,
    }

    # WACC summary (if available)
    # CRITICAL FIX: Handle both WaccResult objects AND dict representations
    if s.wacc is not None:
        w = s.wacc

        # Check if w is a dict (legacy/serialized format) or WaccResult object
        if isinstance(w, dict):
            # Already serialized - use as-is
            data["wacc"] = dict(w)
        else:
            # WaccResult object - serialize it
            data["wacc"] = {
                "mode": w.base.mode,
                "wacc_nominal": w.base.wacc_nominal,
                "wacc_real": w.base.wacc_real,
                "wacc_prudential": w.base.wacc_prudential,
                "prudential_rate": w.prudential_rate,
                "prudential_npv": w.prudential_npv,
                "risk_free_rate": w.base.risk_free_rate,
                "market_risk_premium": w.base.market_risk_premium,
                "asset_beta": w.base.asset_beta,
                "target_debt_to_equity": w.base.target_debt_to_equity,
                "target_debt_to_value": w.base.target_debt_to_value,
                "target_equity_to_value": w.base.target_equity_to_value,
                "cost_of_debt_pretax": w.base.cost_of_debt_pretax,
                "cost_of_debt_aftertax": w.base.cost_of_debt_aftertax,
                "cost_of_equity": w.base.cost_of_equity,
                "tax_rate": w.base.tax_rate,
                "inflation_rate": w.base.inflation_rate,
                "prudential_spread_bps": w.base.prudential_spread_bps,
                "meta": dict(w.meta),
            }

    # Debt profile (if attached). The live ScenarioResult carries this as a DICT (the raw
    # debt_result), not the typed TrancheDebtProfile — same dict-or-object split the wacc
    # block handles. Reading .attrs on a dict crashed the whole CASPER export; emit the dict
    # as-is, only walk attributes for the typed form.
    if s.debt_profile is not None:
        dp = s.debt_profile
        if isinstance(dp, Mapping):
            data["debt_profile"] = dict(dp)
        else:
            data["debt_profile"] = {
                "construction_years": dp.construction_years,
                "tenor_years": dp.tenor_years,
                "timeline_periods": dp.timeline_periods,
                "total_debt": dp.total_debt,
                "total_idc": dp.total_idc,
                "lkr_principal": dp.lkr_principal,
                "usd_principal": dp.usd_principal,
                "dfi_principal": dp.dfi_principal,
                "lkr_idc": dp.lkr_idc,
                "usd_idc": dp.usd_idc,
                "dfi_idc": dp.dfi_idc,
                "lkr_rate": dp.lkr_rate,
                "usd_rate": dp.usd_rate,
                "dfi_rate": dp.dfi_rate,
                "interest_only_years": dp.interest_only_years,
                "amortization_style": dp.amortization_style,
                "dscr_target": dp.dscr_target,
            }

    # Debt covenants (if attached). Pydantic model -> model_dump; a dict passes through; a
    # bare status string (the live shape) is not a structured covenant set -> omit.
    if s.debt_covenants is not None:
        dc = s.debt_covenants
        if hasattr(dc, "model_dump"):
            data["debt_covenants"] = dc.model_dump()
        elif isinstance(dc, Mapping):
            data["debt_covenants"] = dict(dc)

    # Equity performance overlay (if available).
    #
    # Canonical EquityPerformance exposes only equity_irr, equity_npv,
    # equity_multiple and metadata. Legacy PE metrics (moic/dpi/rvpi/tvpi/
    # average_coc/payback_period_years) are retained inside ep.metadata by
    # finance/equity_v14.py; we surface them defensively with .get() so the
    # payload also tolerates leaner producers (e.g. pipeline_v14_enhanced).
    #
    # Downside is synthesised from MonteCarloResult when provided, since
    # DownsideMetrics is declared in contracts but not attached to any
    # ScenarioResult in the current pipeline.
    if s.equity_performance is not None:
        ep = s.equity_performance
        downside_dict: dict[str, Any] | None = None
        if mc is not None:
            downside_dict = {
                "project_irr_p10": mc.project_irr_p10,
                "project_npv_p10": mc.project_npv_p10,
                "dscr_min_p10": mc.dscr_min_p10,
            }
        if isinstance(ep, Mapping):
            # Live shape: a dict {equity_irr, equity_npv, equity_multiple, metadata}.
            ep_dict = dict(ep)
            ep_dict["downside"] = downside_dict
            # #1688: the #1456 ranking caveat beside equity IRR (equity NPV is in the block).
            ep_dict["equity_irr_caveat"] = equity_irr_caveat_from_summary(
                ep_dict.get("metadata")
            )
            data["equity_performance"] = ep_dict
        else:
            ep_meta: Mapping[str, Any] = (
                ep.metadata if isinstance(ep.metadata, Mapping) else {}
            )
            data["equity_performance"] = {
                "equity_irr": ep.equity_irr,
                "equity_npv": ep.equity_npv,
                "equity_multiple": ep.equity_multiple,
                "moic": ep_meta.get("moic"),
                "dpi": ep_meta.get("dpi"),
                "rvpi": ep_meta.get("rvpi"),
                "tvpi": ep_meta.get("tvpi"),
                "average_coc": ep_meta.get("average_coc"),
                "payback_period_years": ep_meta.get("payback_period_years"),
                "downside": downside_dict,
                # #1688: the #1456 ranking caveat, None when the IRR ranks the case.
                "equity_irr_caveat": equity_irr_caveat_from_summary(ep_meta),
            }

    return data


def _sensitivity_to_dict(suite: SensitivitySuite | None) -> dict[str, Any] | None:
    """
    Convert SensitivitySuite to a JSON-friendly dict.

    Keeps only metric names and IRR deltas – enough for tornado charts
    and lender one-pagers, without re-embedding full engine outputs.
    """
    if suite is None:
        return None

    # base_metric: baseline value of the suite's headline metric, taken from
    # base_kpis (SensitivitySuite no longer carries a dedicated base_metric field).
    base_metric = suite.base_kpis.get(suite.metric)

    # Per-variable tornado rows live in each TornadoResult's shock_results; the
    # suite-level tornado_results are per-metric containers.
    tornado: list[dict[str, Any]] = []
    for tr in suite.tornado_results:
        for sr in tr.shock_results:
            tornado.append(
                {
                    "variable": sr.label or sr.variable_name,
                    "base_irr": (
                        sr.base_case if sr.base_case is not None else tr.base_metric
                    ),
                    "low_irr": sr.low_case,
                    "high_irr": sr.high_case,
                    "impact_abs": sr.impact_abs,
                    "impact_pct": sr.impact,
                }
            )

    return {
        "metric": suite.metric,
        "base_metric": base_metric,
        "base_config_path": suite.base_config_path,
        "tornado": tornado,
    }


def _monte_carlo_to_dict(mc: MonteCarloResult | None) -> dict[str, Any] | None:
    """
    Convert MonteCarloResult into a lean JSON shape.

    Notes:
    - Does *not* emit raw per-draw results by default; that stays in the
      engine outputs and regression tests.
    - Includes success rate and percentile spreads; standard-error fields are
      not part of the current MonteCarloResult contract and are omitted.
    """
    if mc is None:
        return None

    from analytics.mc.exports import population_disclosure

    return {
        "scenario_name": mc.scenario_name,
        "iterations": mc.iterations,
        "failed_iterations": mc.failed_iterations,
        "success_rate_pct": mc.success_rate(),
        # Evaluation success is distinct from whether each metric is defined.
        "metric_coverage": dict(mc.metadata.get("metric_coverage", {})),
        "partial_trial_count": int(mc.metadata.get("partial_trial_count", 0)),
        **population_disclosure(mc.metadata),
        "irr": {
            "mean": mc.project_irr_mean,
            "std": mc.project_irr_std,
            "p10": mc.project_irr_p10,
            "p50": mc.project_irr_p50,
            "p90": mc.project_irr_p90,
        },
        "npv": {
            "mean": mc.project_npv_mean,
            "p10": mc.project_npv_p10,
            "p50": mc.project_npv_p50,
            "p90": mc.project_npv_p90,
        },
        "dscr_min": {
            "p10": mc.dscr_min_p10,
            "p50": mc.dscr_min_p50,
        },
    }


def _resolve_dscr_floor(scenario: ScenarioResult | str | None) -> float | None:
    """Config-first covenant DSCR floor from the scenario, or None (CESSPIT).

    The authoritative floor is the MC engine's own covenant resolution (#639):
    ``analytics.mc.covenant.stated_min_dscr_covenant`` applied to the raw scenario
    config carried on ``ScenarioResult.config`` — precedence
    ``constraints.min_dscr_covenant`` -> ``Financing_Terms.target_dscr`` ->
    ``Financing_Terms.min_dscr`` -> ``monte_carlo.min_dscr_covenant``, no default —
    so the CASPER mc_risk table and the engine's fixed-debt breach test cannot
    disagree on the floor. Graceful CASPER fallback when the scenario is a bare
    string sentinel or carries no raw config: the pipeline's
    ``debt_covenants.dscr_threshold`` snapshot (= ``Financing_Terms.target_dscr``,
    the pre-#639 behavior), then None — the payload then reports no covenant test,
    so a number is never assumed (#2697).
    """
    if isinstance(scenario, str) or scenario is None:
        return None
    cfg = getattr(scenario, "config", None)
    if isinstance(cfg, Mapping) and cfg:
        return stated_min_dscr_covenant(cfg)
    dc = getattr(scenario, "debt_covenants", None)
    threshold = getattr(dc, "dscr_threshold", None)
    if isinstance(threshold, (int, float)) and not isinstance(threshold, bool):
        floor = float(threshold)
        if floor > 0.0:
            return floor
    return None


def _json_safe_cell(key: str, val: Any) -> Any:
    """Coerce a lender-risk-table cell to a strict-JSON-safe value.

    The ``metric`` column is a label (str) and ``coverage_note`` is text on the IRR rows
    that leave trials out (#1746 step 1; ``None`` on every other row); every other column
    is numeric. A non-finite float — the ``NaN`` placeholders ``build_lender_risk_table``
    writes into the covenant rows (P50/P90/P95/std) — maps to ``None`` to match the
    payload's None-for-missing convention and keep the payload valid under a strict
    encoder (``allow_nan=False``).
    """
    if key == "metric":
        return str(val)
    if key in (
        "coverage_note",
        "mean_basis",
        "percentile_basis",
        "percentile_direction",
    ):
        return val if isinstance(val, str) else None
    int_count_keys = (
        "n_trials",
        "n_total_trials",
        "mean_count",
        "percentile_population_count",
        "defined_toy_count",
        "defined_trials",
        "total_trials",
        "unavailable_trials",
    )
    if val is None:
        return None
    if isinstance(val, bool):
        if key in int_count_keys:
            raise ValueError(
                f"Boolean value {val!r} is invalid for CASPER integer count column {key!r}"
            )
        return val
    if isinstance(val, int):
        if key in int_count_keys and val < 0:
            raise ValueError(
                f"Negative value {val!r} is invalid for CASPER integer count column {key!r}"
            )
        return val  # preserve e.g. n_trials as an int
    num = float(val)
    if not math.isfinite(num):
        return None
    if key in int_count_keys:
        if not num.is_integer() or num < 0:
            raise ValueError(
                f"Non-integer value {val!r} for CASPER integer count column {key!r}"
            )
        return int(num)
    return num


def _mc_risk_from_result(
    mc: MonteCarloResult | None,
    scenario: ScenarioResult | str | None,
) -> dict[str, Any] | None:
    """Surface the lender-grade Monte Carlo risk table from raw trial arrays.

    Wires the previously-unconsumed ``analytics.mc.exports.build_casper_risk_blocks`` into
    the CASPER payload (follow-up to the #576 tail-risk honesty fix): a P50 + P90/P95
    *downside* (exceedance) table for DSCR/IRR/NPV/LLCR/PLCR, plus ``Prob(DSCR < floor)``
    and the worst-year DSCR P95 — the genuine distributional VaR/CVaR-style tail risk the
    one-way tornado path cannot compute (it needs the MC trial vectors).

    CASPER discipline — degrade gracefully at call-time, never crash the payload: returns
    None when Monte Carlo was not run, when the result is summary-only (no raw ``dscr_min``
    trial array), or when the optional ``pandas`` export dependency is absent. The DSCR
    covenant floor is resolved config-first with the MC engine's own resolver
    (``analytics.mc.covenant.stated_min_dscr_covenant`` over ``ScenarioResult.config``,
    #639), falling back to ``debt_covenants.dscr_threshold`` when no raw config is
    attached; the floor used is surfaced explicitly in the emitted covenant block, and is
    None when nobody stated one. The pandas ``DataFrame`` is converted to JSON-safe records
    (native ``float``/``str``).
    """
    if mc is None:
        return None
    try:
        from analytics.mc.exports import CovenantSpec, build_casper_risk_blocks

        floor = _resolve_dscr_floor(scenario)
        covenant = None if floor is None else CovenantSpec(dscr_floor=floor)
        blocks = build_casper_risk_blocks(mc, covenant=covenant)

        table = blocks.get("lender_risk_table")
        if table is None:  # defensive; build_casper_risk_blocks always emits the table
            return None
        records = table.to_dict(orient="records")
        json_safe = [
            {key: _json_safe_cell(key, val) for key, val in row.items()}
            for row in records
        ]
        covenant_block = {
            key: _json_safe_cell(key, val)
            for key, val in (blocks.get("covenant") or {}).items()
        }
        return {
            "lender_risk_table": json_safe,
            "covenant": covenant_block,
            "population_disclosure": blocks["population_disclosure"],
        }
    except (KeyError, RuntimeError, ImportError):
        # The sanctioned degradation paths: no raw dscr_min trials (KeyError), pandas
        # absent (RuntimeError), or the export module unavailable (ImportError). Omit the
        # block rather than crash the read-only payload. Any OTHER exception is a genuine
        # bug and is left to propagate (fail-loud) instead of being silently swallowed.
        logger.debug(
            "CASPER mc_risk block omitted (no raw trials / pandas absent).",
            exc_info=True,
        )
        return None


def _generation_to_dict(
    gen: MultiTechGenerationResult | None,
) -> dict[str, Any] | None:
    """
    Convert MultiTechGenerationResult using its built-in to_dict helper.
    """
    if gen is None:
        return None
    return gen.to_dict()


def _technology_breakdown_to_list(
    breakdown: Sequence[TechnologyBreakdown] | None,
) -> list[dict[str, Any]] | None:
    """
    Convert a sequence of TechnologyBreakdown into JSON-safe dicts.
    """
    if breakdown is None:
        return None

    return [
        {
            "technology": tb.technology,
            "share_of_capex_pct": tb.share_of_capex_pct,
            "share_of_cfads_pct": tb.share_of_cfads_pct,
            "share_of_aep_pct": tb.share_of_aep_pct,
            "notes": tb.notes,
        }
        for tb in breakdown
    ]


def _tail_risk_from_metadata(metadata: Mapping[str, Any]) -> dict[str, Any] | None:
    """
    Extract a lean tail-risk snapshot from metadata, if available.

    Convention:
    - metadata["tail_risk_summary"] is expected to be a mapping:
        metric_name -> { var, cvar, p10, p50, p90, breach_probability, ... }

    We surface that as the top-level `tail_risk` block in the CASPER payload.
    """
    raw = metadata.get("tail_risk_summary")
    if not isinstance(raw, Mapping):
        return None

    # Shallow copy to ensure JSON-safety; assume inner dicts are already
    # JSON-serialisable (enforced upstream in tail-risk utilities).
    out: dict[str, Any] = {}
    for metric, snapshot in raw.items():
        if isinstance(snapshot, Mapping):
            out[str(metric)] = dict(snapshot)
    return out or None


def _sanitize_json_tree(value: Any) -> Any:
    """Recursively normalize NumPy scalars and non-finite floats for strict JSON (allow_nan=False)."""
    if value is None or isinstance(value, str):
        return value
    if is_boolean_scalar(value):
        return bool(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else None
    if type(value).__module__.startswith("numpy") and hasattr(value, "item"):
        return _sanitize_json_tree(value.item())
    if isinstance(value, Mapping):
        return {str(k): _sanitize_json_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_tree(v) for v in value]
    return value


def _casper_to_dict(casper: CasperResult) -> dict[str, Any]:
    """
    Flatten CasperResult into the canonical CASPER payload shape.

    This is the single place where we define what CASPER returns to the
    outside world. Any future changes should be treated as contract
    changes and guarded by tests + docs.
    """
    metadata = _sanitize_json_tree(dict(casper.metadata))
    sanitized_baseline_kpis: dict[str, float] = {
        str(k): float(v) for k, v in casper.baseline_kpis.items() if is_finite_real(v)
    }
    raw_payload: dict[str, Any] = {
        "contract_version": CASPER_CONTRACT_VERSION,
        "scenario": _scenario_summary_to_dict(casper.scenario, casper.monte_carlo),
        "baseline_kpis": sanitized_baseline_kpis,
        # Singular key to match the CASPER v1 contract docs
        "sensitivity": _sensitivity_to_dict(casper.sensitivities),
        "monte_carlo": _monte_carlo_to_dict(casper.monte_carlo),
        # Lender-grade MC risk table (P90/P95 downside + DSCR breach probability) surfaced
        # from raw trial arrays; additive customer-visible key, so no contract-version bump
        # (same posture as `generation` / `technology_breakdown`). Omitted (None) when MC
        # was not run or the result is summary-only.
        "mc_risk": _mc_risk_from_result(casper.monte_carlo, casper.scenario),
        "generation": _generation_to_dict(casper.generation),
        "technology_breakdown": _technology_breakdown_to_list(
            casper.multi_tech_generation_breakdown
        ),
        # Per-tech cost/return work-breakdown (ARCH-3, #475): additive, read-only.
        "multi_tech_wbs": (
            casper.multi_tech_wbs.to_dict()
            if casper.multi_tech_wbs is not None
            else None
        ),
        "tail_risk": _tail_risk_from_metadata(metadata),
        "metadata": metadata,
    }
    sanitized_payload: dict[str, Any] = _sanitize_json_tree(raw_payload)
    sanitized_payload["baseline_kpis"] = sanitized_baseline_kpis
    return sanitized_payload


__all__ = [
    "CASPER_CONTRACT_VERSION",
    "build_casper_payload",
]


def build_internal_risk_debt_casper(
    search: "ModelDebtSearch", holdout: "Holdout | None", *, scenario: str
) -> dict[str, Any]:
    """Explicit internal annexure, never called by public CASPER or web job routes."""
    from analytics.mc.risk_constrained_debt import model_search_summary

    return build_casper_payload(
        scenario=scenario,
        metadata={"internal_risk_debt": model_search_summary(search, holdout)},
    )


def build_internal_joint_spv_casper(
    receipt: dict[str, Any], *, scenario: str
) -> dict[str, Any]:
    """Internal summary projection only; no raw paired trials in CASPER metadata."""
    return build_casper_payload(
        scenario=scenario,
        metadata={
            "internal_joint_spv": {k: v for k, v in receipt.items() if k != "rows"}
        },
    )


def build_internal_shared_bess_casper(
    receipt: dict[str, Any], *, scenario: str
) -> dict[str, Any]:
    """One external settlement receipt; no raw dispatch or event rows exposed."""
    return build_casper_payload(
        scenario=scenario,
        metadata={
            "internal_shared_bess": {
                k: v for k, v in receipt.items() if k not in ("rows", "settlements")
            }
        },
    )
