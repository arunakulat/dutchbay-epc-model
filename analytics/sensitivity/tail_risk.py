"""
analytics.sensitivity.tail_risk

Tail-risk enrichment for a one-way SensitivitySuite.

What the LIVE path computes (``enrich_suite_with_tail_risk``):
- A **3-point tornado snapshot** per parameter: the base value plus the worst-outcome
  ``downside`` and best-outcome ``upside`` KPI across that parameter's low/high shocks,
  and the largest ``|impact|``. These are keyed to the KPI OUTCOME, not the shock
  direction, so a cost driver (higher CAPEX/opex/rate -> worse KPI) labels correctly
  (audit D5/D10, #576).
- A per-metric aggregate (worst downside / best upside / largest impact across parameters),
  in the shape ``analytics.casper.casper_payload._tail_risk_from_metadata`` consumes.

What the live path does NOT compute:
- Distributional **VaR (P5/P10), CVaR / expected-shortfall, or covenant-breach probability**.
  Those require Monte Carlo trial arrays per case, which a one-way tornado does not have.
  The ``_build_case_tail_snapshot`` / ``_cvar`` / ``_prob_breach`` helpers below implement
  that distributional path, but they are a SEPARATE, currently-unwired API: a caller must
  attach per-case MC arrays to each scenario's metadata and call the snapshot builder
  explicitly. They are NOT invoked by ``enrich_suite_with_tail_risk``, and the tornado
  snapshot must not be read as if it produced VaR/CVaR/breach (audit D5, #576). For real
  distributional tail risk, use the Monte Carlo engine (``analytics.mc``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

from analytics.contracts_v14 import SensitivitySuite, TornadoResult

# The noise-tolerant covenant-breach primitives now live in
# analytics/core/covenant_breach.py as the single source of truth (extracted #725
# so the four sibling breach paths share the tolerance #657 first added here).
# Re-exported under the historical private names so existing call sites and tests
# (tests/analytics/test_sens_tail_risk_coverage.py) are unchanged.
from analytics.core.covenant_breach import is_floor_pinned as _is_pinned_at_floor
from analytics.core.covenant_breach import prob_breach as _prob_breach


@dataclass(frozen=True)
class TailRiskConfig:
    # The live tornado enrichment (`enrich_suite_with_tail_risk`) uses only `enabled`.
    # `percentiles` / `cvar_alpha` / `dscr_floor` / `require_trials` parameterize the
    # SEPARATE, currently-unwired distributional path (`_build_case_tail_snapshot`) that
    # needs per-case Monte Carlo trial arrays; they are NOT consumed by the tornado
    # snapshot and are no longer echoed into it (audit D5, #576).
    enabled: bool = True
    percentiles: Tuple[int, int, int] = (5, 10, 95)  # downside p5/p10; upside p95
    cvar_alpha: float = 0.05
    dscr_floor: Optional[float] = None  # None: no covenant stated, no breach tested
    # If True, expects raw trial arrays present for accurate stats.
    require_trials: bool = True


# Module-level singleton: shared read-only default built once at import time
# (TailRiskConfig is frozen) — behaviour-identical to the old argument-default
# `= TailRiskConfig()` but B008-compliant (#753).
_DEFAULT_TAIL_RISK_CONFIG = TailRiskConfig()


def _percentile(arr: np.ndarray, p: int) -> float:
    return float(np.percentile(arr, int(p)))


def _cvar(arr: np.ndarray, alpha: float) -> float:
    """
    CVaR / Expected Shortfall (ES) on the downside:
    mean of values <= VaR_alpha

    Small-sample caveat: the tail mean rests on only ~alpha * n trials — at
    n=1000 an alpha of 0.01 averages ~10 raw trials (noisy for a covenant or
    pricing input), and ES converges slower than the mean; a tight mean CI from
    ``analytics.mc.convergence`` (#643) does not certify the tail.
    """
    if (
        isinstance(alpha, bool)
        or not isinstance(alpha, (int, float))
        or not (math.isfinite(float(alpha)) and 0.0 <= float(alpha) < 1.0)
    ):
        raise ValueError(f"cvar alpha must be a finite number in [0, 1), got {alpha!r}")
    a = np.asarray(arr, dtype=float)
    finite = a[np.isfinite(a)]
    if finite.size == 0:
        return float("nan")
    var = np.percentile(finite, float(alpha) * 100.0)
    tail = finite[finite <= var]
    if tail.size == 0:
        return float(var)
    return float(tail.mean())


# _prob_breach / _is_pinned_at_floor are re-exported from
# analytics.core.covenant_breach (see the import block near the top of this module);
# the tolerance itself is analytics.core.covenant_breach.PROB_BREACH_RTOL.


def enrich_suite_with_tail_risk(
    *,
    suite: SensitivitySuite,
    base_config: Mapping[str, Any],
    run_cfg: TailRiskConfig = _DEFAULT_TAIL_RISK_CONFIG,
) -> SensitivitySuite:
    """Enrich ``suite.metadata`` with lender-grade tail-risk blocks.

    Produces two complementary views and attaches them to the suite metadata:

    * ``metadata["tail_risk"]`` — a per-parameter table (one row per tornado)
      carrying the base value plus the downside/upside/impact observed across
      that parameter's shocks.
    * ``metadata["tail_risk_summary"]`` — a ``{metric_name: {snapshot}}``
      mapping aggregating the worst downside / best upside / largest impact
      across all parameters. This is the shape consumed by
      :func:`analytics.casper.casper_payload._tail_risk_from_metadata`, so the
      CASPER payload can surface it directly (a flat run-summary would have been
      silently dropped by that consumer).

    The suite is a frozen dataclass, so a new instance carrying the enriched
    metadata is returned rather than mutating in place.

    Note:
        Snapshots are derived from the suite's tornado/shock data. For full
        distributional VaR/CVaR from Monte Carlo trial arrays, see the
        ``_build_case_tail_snapshot`` trial-array path below — a caller can wire
        it once per-case MC arrays are attached to each scenario's metadata.
    """
    if not run_cfg.enabled:
        return suite

    md = dict(getattr(suite, "metadata", {}) or {})

    tail_table: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}

    # SensitivitySuite shape (single metric). An empty tornado set leaves both
    # blocks empty rather than fabricating a snapshot.
    if getattr(suite, "tornado_results", None):
        metric_key = str(suite.metric)
        rows = [
            _tornado_tail_stats(tornado=tornado) for tornado in suite.tornado_results
        ]
        tail_table.extend(rows)
        summary[metric_key] = _aggregate_metric_snapshot(rows=rows, run_cfg=run_cfg)

    md["tail_risk"] = tail_table
    md["tail_risk_summary"] = summary

    # SensitivitySuite is a frozen dataclass — build a new instance carrying the
    # enriched metadata rather than mutating in place. A prior setattr-based
    # implementation always raised FrozenInstanceError (silently caught),
    # dropping the tail-risk enrichment entirely.
    return replace(suite, metadata=md)


def _tornado_tail_stats(*, tornado: TornadoResult) -> dict[str, Any]:
    """Honest per-parameter tail snapshot from a tornado's shock results.

    ``downside`` / ``upside`` are keyed to the KPI OUTCOME, not the shock direction:
    the worst and best KPI achieved across ALL finite shock cases (both
    ``low_case`` and ``high_case``). Filtering out ``None`` and non-finite (``NaN`` /
    ``inf``) values ensures Python's order-dependent ``min``/``max`` on ``NaN`` never
    corrupts defined bounds (#1489). When no shock case is finite, bounds fall back to
    ``base`` (which itself may be ``NaN``) and ``undefined`` is set True.
    """
    base = float(tornado.base_metric)
    cases = [
        float(c)
        for s in tornado.shock_results
        for c in (s.low_case, s.high_case)
        if c is not None and math.isfinite(float(c))
    ]
    impacts = [
        float(s.impact_abs)
        for s in tornado.shock_results
        if s.impact_abs is not None and math.isfinite(float(s.impact_abs))
    ]
    raw_tornado_impact = (
        float(tornado.impact_abs) if tornado.impact_abs is not None else float("nan")
    )
    if impacts:
        worst_impact = float(max(impacts))
    elif math.isfinite(raw_tornado_impact):
        worst_impact = raw_tornado_impact
    else:
        worst_impact = float("nan")
    bar_undefined = (
        (not math.isfinite(base))
        or (not cases)
        or (not impacts and not math.isfinite(raw_tornado_impact))
    )
    return {
        "parameter": str(tornado.label or tornado.metric_name),
        "metric": str(tornado.metric_name),
        "base_value": base,
        "downside": float(min(cases)) if cases else base,
        "upside": float(max(cases)) if cases else base,
        "worst_impact_abs": worst_impact,
        "n_shocks": len(tornado.shock_results),
        "undefined": bar_undefined,
    }


def _aggregate_metric_snapshot(
    *,
    rows: Sequence[Mapping[str, Any]],
    run_cfg: TailRiskConfig,
) -> dict[str, Any]:
    """Aggregate per-parameter rows into one per-metric tail snapshot.

    Shaped for the CASPER consumer (``{metric_name: {snapshot}}``): the worst downside /
    best upside / largest impact across all finite parameter rows (#1489).
    """
    base = float(rows[0]["base_value"]) if rows else float("nan")
    downsides = [
        float(r["downside"])
        for r in rows
        if r.get("downside") is not None and math.isfinite(float(r["downside"]))
    ]
    upsides = [
        float(r["upside"])
        for r in rows
        if r.get("upside") is not None and math.isfinite(float(r["upside"]))
    ]
    impacts = [
        float(r["worst_impact_abs"])
        for r in rows
        if r.get("worst_impact_abs") is not None
        and math.isfinite(float(r["worst_impact_abs"]))
    ]
    if impacts:
        worst_impact = max(impacts)
    elif rows:
        worst_impact = float("nan")
    else:
        worst_impact = 0.0
    return {
        "base_value": base,
        "downside": min(downsides) if downsides else base,
        "upside": max(upsides) if upsides else base,
        "worst_impact_abs": worst_impact,
        "n_parameters": len(rows),
        "n_undefined_parameters": sum(1 for r in rows if r.get("undefined")),
    }


def _extract_trials_from_case(
    case: Mapping[str, Any], metric_key: str
) -> Optional[np.ndarray]:
    meta = case.get("metadata", None)
    if not isinstance(meta, Mapping):
        return None
    for bucket in ("trials", "mc_trials"):
        b = meta.get(bucket, None)
        if isinstance(b, Mapping) and metric_key in b:
            raw_seq = b[metric_key]
            raw_arr = np.asarray(raw_seq, dtype=object).reshape(-1)
            cleaned: list[float] = []
            for item in raw_arr:
                if item is None:
                    continue
                if isinstance(item, (bool, np.bool_)):
                    raise TypeError(
                        f"Trial array for '{metric_key}' must not contain booleans: {item!r}"
                    )
                val = float(item)
                if math.isfinite(val):
                    cleaned.append(val)
            return np.asarray(cleaned, dtype=float)
    return None


def _build_case_tail_snapshot(
    *,
    case: Mapping[str, Any],
    metric_keys: Sequence[str],
    run_cfg: TailRiskConfig,
) -> Dict[str, Any]:
    label = str(case.get("label", "case"))
    rows: list[dict[str, Any]] = []

    for m in metric_keys:
        arr = _extract_trials_from_case(case, m)
        if arr is None or arr.size == 0:
            if run_cfg.require_trials:
                # No defined trials => can't compute credible VaR/CVaR
                rows.append(
                    {
                        "case": label,
                        "metric": m,
                        "note": "no_trials",
                    }
                )
                continue

            # fallback: single-point value only
            v = case.get("value", None)
            if v is None and "values" in case and isinstance(case["values"], Mapping):
                v = case["values"].get(m, None)
            if isinstance(v, (bool, np.bool_)):
                raise TypeError(f"Single-point metric '{m}' must not be boolean: {v!r}")
            rows.append(
                {
                    "case": label,
                    "metric": m,
                    "p5": float("nan"),
                    "p10": float("nan"),
                    "p95": float("nan"),
                    "cvar": float("nan"),
                    "value": float(v) if v is not None else float("nan"),
                }
            )
            continue

        row: Dict[str, Any] = {
            "case": label,
            "metric": m,
            "p5": _percentile(arr, 5),
            "p10": _percentile(arr, 10),
            "p95": _percentile(arr, 95),
            "cvar": _cvar(arr, run_cfg.cvar_alpha),
            "mean": float(arr.mean()),
            "std": float(arr.std(ddof=1)) if arr.size > 1 else 0.0,
        }
        # covenant breach probability for DSCR-like metrics
        if "dscr" in m.lower() and run_cfg.dscr_floor is not None:
            row["prob_breach"] = _prob_breach(arr, run_cfg.dscr_floor)
            row["dscr_floor"] = float(run_cfg.dscr_floor)
            if _is_pinned_at_floor(arr, run_cfg.dscr_floor):
                # Disclose-don't-mislead: a dual-DSCR sculpt makes the per-trial
                # minimum DSCR invariant at the covenant floor by construction, so
                # prob_breach here is 0.0 and carries no distributional information.
                # The informative lender tail lives in LLCR/PLCR and the balloon,
                # not in min-DSCR. Say so on the row (#657).
                row["degeneracy"] = "dscr_min_pinned_at_floor"
                row["degeneracy_note"] = (
                    "Sculpted amortization pins per-trial min-DSCR at the covenant "
                    "floor by construction; prob_breach is 0.0 and non-informative. "
                    "Read the distributional lender tail from LLCR/PLCR and the "
                    "balloon, not min-DSCR."
                )

        rows.append(row)

    return {"rows": rows}
