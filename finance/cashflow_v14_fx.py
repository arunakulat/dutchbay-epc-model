from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Tuple

from .cashflow_v14_contracts import FxHedge
from .cashflow_v14_utils import (
    FX_START_PATHS,
    _pct_to_decimal,
    get_nested,
    resolve_first,
)

logger = logging.getLogger(__name__)

_FX_START_ALIASES: Tuple[str, ...] = (
    "start_lkr_per_usd",
    "start",
    "base",
    "base_rate",
)


def _is_boolean_scalar(value: Any) -> bool:
    """Return True for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _coerce_real_float(value: Any, *, field: str) -> float:
    """Coerce ``value`` to a finite ``float``, rejecting booleans and non-finite values."""
    if _is_boolean_scalar(value):
        raise ValueError(f"{field} must be a finite numeric value; got bool {value!r}")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{field} must be a finite numeric value; got {value!r}"
        ) from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{field} must be a finite numeric value; got {value!r}")
    return numeric


def _validate_depr_decimal(rate: float, *, field: str) -> float:
    """Require ``1 + rate > 0`` so LKR/USD spot rates remain strictly positive."""
    if 1.0 + rate <= 0.0:
        raise ValueError(
            f"{field} must exceed -1.0 (-100%) so FX rates stay positive; got {rate!r}"
        )
    return rate


#: Names of the yearly change of the rate, the one read first ahead.
FX_DRIFT_PATHS: Tuple[Tuple[str, ...], ...] = (
    ("fx", "annual_depr"),
    ("fx", "annual_depr_pct"),
    ("fx", "depr_pct"),
)
FX_CURVE_PATHS: Tuple[Tuple[str, ...], ...] = (
    ("fx", "curve"),
    ("fx", "curve_lkr_per_usd"),
)


def refuse_repeated_fx_terms(config: Dict[str, Any]) -> None:
    """Refuse a start rate or a curve stated differently under two names.

    Only the first name counted, so a second start rate had no effect and no message said
    so (#3061). The schema guard already refuses two yearly changes (#2910).

    Raises:
        ValueError: If two names of one term state different values; both are named.
    """
    for paths in (FX_START_PATHS, FX_CURVE_PATHS):
        resolve_first(config, *paths)


def _build_parametric_fx_curve(
    *,
    start_raw: Any,
    start_field: str,
    annual_depr: Any,
    annual_depr_pct: Any,
    depr_pct_alias: Any,
    years: int,
    offset: int,
    allow_flat_fx: bool,
) -> List[float]:
    """Build a parametric LKR/USD curve from a start spot and explicit depreciation."""
    start_val = _coerce_real_float(start_raw, field=start_field)
    if start_val <= 0.0:
        raise ValueError(f"{start_field} must be > 0 (LKR per USD); got {start_raw!r}")

    total_years = years + offset
    if annual_depr is not None:
        if isinstance(annual_depr, (list, tuple)):
            if not annual_depr:
                raise ValueError("fx.annual_depr list must not be empty")
            rates = [
                _validate_depr_decimal(
                    _coerce_real_float(x, field=f"fx.annual_depr[{idx}]"),
                    field=f"fx.annual_depr[{idx}]",
                )
                for idx, x in enumerate(annual_depr)
            ]
            if len(rates) < total_years:
                rates = rates + [rates[-1]] * (total_years - len(rates))
            curve_out: List[float] = []
            level = float(start_val)
            for i in range(total_years):
                curve_out.append(level)
                level *= 1.0 + float(rates[i])
            return curve_out[offset : offset + years]
        depr = _validate_depr_decimal(
            _coerce_real_float(annual_depr, field="fx.annual_depr"),
            field="fx.annual_depr",
        )
    elif annual_depr_pct is not None or depr_pct_alias is not None:
        pct_field = (
            "fx.annual_depr_pct" if annual_depr_pct is not None else "fx.depr_pct"
        )
        pct_raw = annual_depr_pct if annual_depr_pct is not None else depr_pct_alias
        pct_val = _coerce_real_float(pct_raw, field=pct_field)
        dec_opt = _pct_to_decimal(pct_val)
        if dec_opt is None:  # pragma: no cover - defensive; pct_val is a finite float
            raise ValueError(f"{pct_field} must be a finite numeric value")
        depr = _validate_depr_decimal(float(dec_opt), field=pct_field)
    elif allow_flat_fx is True:
        depr = 0.0
    else:
        raise ValueError(
            "FX depreciation missing: `fx` declares a start rate without "
            "`fx.annual_depr` or `fx.annual_depr_pct` (`fx.depr_pct`). Refusing to "
            "fabricate a flat, non-depreciating FX curve for an unindexed-LKR model "
            "(FIN-6). Declare `annual_depr: 0.0` explicitly for a zero-depreciation "
            "assumption, or pass allow_flat_fx=True only for deliberately FX-agnostic "
            "unit tests."
        )

    out: List[float] = []
    cur = start_val
    for _ in range(total_years):
        out.append(cur)
        cur *= 1.0 + depr
    return out[offset : offset + years]


def _financial_close_spot(config: Dict[str, Any]) -> float | None:
    """Return the authored financial-close LKR/USD spot, when declared.

    An explicit FX curve is an operating-period path and therefore is not a
    financial-close anchor.  The accepted scalar aliases match :func:`_fx_curve`.
    Invalid authored values fail loud instead of being confused with absence.
    """
    fx_cfg = config.get("fx")
    if not isinstance(fx_cfg, dict):
        return None

    for key in _FX_START_ALIASES:
        if key not in fx_cfg or fx_cfg[key] is None:
            continue
        try:
            spot = _coerce_real_float(fx_cfg[key], field=f"fx.{key}")
        except ValueError as exc:
            raise ValueError(
                f"fx.{key} must be a finite positive financial-close spot; "
                f"got {fx_cfg[key]!r}"
            ) from exc
        if spot <= 0.0:
            raise ValueError(
                f"fx.{key} must be a finite positive financial-close spot; "
                f"got {fx_cfg[key]!r}"
            )
        return spot
    return None


def _fx_curve(
    config: Dict[str, Any],
    years: int,
    *,
    allow_flat_fx: bool = False,
    period_offset: int = 0,
) -> List[float]:
    """
    Build an FX curve (LKR per USD) for `years`.

    Supported patterns
    ------------------
    1) Explicit curve:
       fx:
         curve_lkr_per_usd: [375, 386.25, ...]   # or `curve: [...]

    2) Parametric curve:
       fx:
         start_lkr_per_usd: 375
         annual_depr_pct: 3    # percentage
         # or
         annual_depr: 0.03     # decimal (scalar)
         # or
         annual_depr: [0.02, 0.025, 0.03, ...]  # per-year list

    Fail-loud (FIN-6)
    -----------------
    - If an `fx` block exists with a start rate (`start_lkr_per_usd` / `start` /
      `base` / `base_rate`) but omits `annual_depr` and `annual_depr_pct`
      (`depr_pct`), this function raises a ValueError unless ``allow_flat_fx=True``
      is passed explicitly. Declare ``annual_depr: 0.0`` when zero depreciation is
      genuinely intended.
    - If an `fx` block exists but has neither a curve nor a start value, this
      function raises a ValueError (schema violation).
    - If no FX curve can be resolved at all (no `fx` block, or a non-dict `fx`),
      it raises a ValueError rather than fabricating a flat, non-depreciating
      curve — for an unindexed-LKR model that flat curve is the single most
      optimistic FX assumption and would silently erase the project's core
      USD-erosion risk. Pass ``allow_flat_fx=True`` to opt into the flat
      config-reference fallback (deliberately FX-agnostic unit tests only).
    ``period_offset`` advances only parametric curves before returning the first
    operating-period value. Explicit curves are already-resolved operating paths and
    remain verbatim. The default offset of zero preserves historical behaviour.
    """
    if type(allow_flat_fx) is not bool:
        raise ValueError(
            f"allow_flat_fx must be a bool (True or False); got {allow_flat_fx!r}"
        )
    years = max(1, int(years))
    if _is_boolean_scalar(period_offset) or period_offset < 0:
        raise ValueError("period_offset must be non-negative")
    offset = int(period_offset)
    fx_cfg = config.get("fx")
    refuse_repeated_fx_terms(config)

    # ------------------------------------------------------------------
    # Case 1: explicit fx block present
    # ------------------------------------------------------------------
    if isinstance(fx_cfg, dict):
        # 1a) Explicit curve list
        curve = fx_cfg.get("curve") or fx_cfg.get("curve_lkr_per_usd")
        if isinstance(curve, (list, tuple)):
            clean = [
                _coerce_real_float(x, field=f"fx.curve[{idx}]")
                for idx, x in enumerate(curve)
            ]
            if any(v <= 0.0 for v in clean):
                raise ValueError("fx.curve values must be > 0 (LKR per USD)")
            if len(clean) >= years:
                return clean[:years]
            if clean:
                # Pad with last known rate
                return clean + [clean[-1]] * (years - len(clean))

        # 1b) Parametric curve from start + explicit depreciation
        for candidate_key in _FX_START_ALIASES:
            if candidate_key in fx_cfg and fx_cfg[candidate_key] is not None:
                return _build_parametric_fx_curve(
                    start_raw=fx_cfg[candidate_key],
                    start_field=f"fx.{candidate_key}",
                    annual_depr=fx_cfg.get("annual_depr"),
                    annual_depr_pct=fx_cfg.get("annual_depr_pct"),
                    depr_pct_alias=fx_cfg.get("depr_pct"),
                    years=years,
                    offset=offset,
                    allow_flat_fx=allow_flat_fx,
                )

        # 1c) Malformed fx block – present but missing both curve and start
        raise ValueError(
            "Invalid FX configuration: expected either "
            "`fx.curve`/`fx.curve_lkr_per_usd` or "
            "`fx.start_lkr_per_usd` (+ required annual_depr / annual_depr_pct)."
        )

    # ------------------------------------------------------------------
    # Case 2: legacy / minimal – case-insensitive nested fx block
    # ------------------------------------------------------------------
    start_nested = get_nested(config, ["fx", "start_lkr_per_usd"], None)
    if start_nested is not None:
        return _build_parametric_fx_curve(
            start_raw=start_nested,
            start_field="fx.start_lkr_per_usd",
            annual_depr=get_nested(config, ["fx", "annual_depr"], None),
            annual_depr_pct=get_nested(config, ["fx", "annual_depr_pct"], None),
            depr_pct_alias=get_nested(config, ["fx", "depr_pct"], None),
            years=years,
            offset=offset,
            allow_flat_fx=allow_flat_fx,
        )

    # No resolvable FX curve (no `fx` block, or a non-dict `fx`). FIN-6 / CESSPIT:
    # refuse to fabricate a flat, non-depreciating curve — the single most optimistic
    # FX assumption for an unindexed-LKR model, which would silently erase the core
    # USD-erosion risk. Fail loud unless a caller has explicitly opted in.
    if allow_flat_fx is not True:
        raise ValueError(
            "FX configuration missing or unresolvable: a scenario must declare an "
            "`fx` block (an explicit `curve_lkr_per_usd`, or `start_lkr_per_usd` + "
            "`annual_depr_pct`). Refusing to fabricate a flat, non-depreciating FX "
            "curve for an unindexed-LKR model (FIN-6). Pass allow_flat_fx=True only "
            "for deliberately FX-agnostic unit tests."
        )

    # Opt-in flat fallback: single config-sourced reference rate
    # (config/defaults.yaml), never a Python literal (CESSPIT / ARCH-01).
    from analytics.fx.fx_fetch import default_fx_lkr_per_usd

    default_fx = default_fx_lkr_per_usd()
    logger.warning(
        "FX configuration missing; using the flat config reference %.2f LKR/USD for "
        "%d years (allow_flat_fx=True).",
        default_fx,
        years,
    )
    return [default_fx] * years


# =============================================================================
# FX forward hedge (CIP forward from the LKR/USD debt tranche rates)
# =============================================================================


def _cip_forward_rates(config: Dict[str, Any]) -> Tuple[float, float]:
    """Resolve (r_lkr, r_usd) for the covered-interest-parity forward.

    Delegates to the debt engine's OWN financing-terms resolution
    (``finance.debt_v14._extract_financing_terms`` — case-insensitive sections,
    ``Financing_Terms`` -> ``financing`` -> ``debt`` -> whole-config fallback, including
    the ``debt``-branch rate synthesis) and applies the SAME key priority and
    percent-vs-decimal normalization as ``finance.debt_v14._solve_mix``:

    - r_lkr = ``lkr_nominal`` or ``lkr_min``
    - r_usd = ``usd_nominal`` or ``usd_commercial_min``

    Reusing the debt engine's helpers (rather than a local mirror) guarantees the CIP
    forward is anchored on EXACTLY the tranche rates the facility is serviced at, on
    every config shape — a local mirror diverged on non-canonical shapes (e.g. a config
    carrying both ``financing.rates`` and ``debt.rates``; Fable review of cfb3908). The
    import is call-time, not module-level (REFACTOR-02 lazy pattern): today
    ``debt_v14`` imports nothing from the cashflow modules, and deferring the import
    keeps this low-level FX module cycle-proof even if that ever changes. Both rates
    are returned as decimals; a missing rate resolves to 0.0 and is rejected upstream
    when a hedge is actually requested (``_resolve_fx_hedge``).
    """
    from .debt_v14 import _extract_financing_terms, _rate_decimal

    terms = _extract_financing_terms(config)
    rates = terms.get("rates", {}) if isinstance(terms, dict) else {}
    if not isinstance(rates, dict):
        rates = {}

    r_lkr = _rate_decimal(rates.get("lkr_nominal") or rates.get("lkr_min"), 0.0)
    r_usd = _rate_decimal(
        rates.get("usd_nominal") or rates.get("usd_commercial_min"), 0.0
    )
    return r_lkr, r_usd


def _forward_curve(
    config: Dict[str, Any],
    n_years: int,
    spot_0: float,
    *,
    period_offset: int = 0,
) -> List[float]:
    """Build the CIP forward FX curve (LKR per USD) anchored on ``spot_0``.

    forward_t = spot_0 * ((1 + r_lkr) / (1 + r_usd)) ** (period_offset + t)

    for returned period index t = 0..n-1.

    where (r_lkr, r_usd) come from :func:`_cip_forward_rates`. With the default
    ``period_offset == 0``, ``t == 0`` yields exactly ``spot_0``. A positive offset
    advances the first returned maturity while retaining ``spot_0`` as the
    financial-close anchor. Raises when the offset is negative or either rate is
    non-positive (a valid CIP forward needs both money-market rates).
    """
    n = max(1, int(n_years))
    if period_offset < 0:
        raise ValueError("period_offset must be non-negative")
    offset = int(period_offset)
    r_lkr, r_usd = _cip_forward_rates(config)
    if r_lkr <= 0.0 or r_usd <= 0.0:
        raise ValueError(
            "FX hedge requested (fx.hedge_ratio > 0) but the CIP forward rates could "
            "not be resolved: Financing_Terms.rates must declare a positive LKR rate "
            "(lkr_nominal / lkr_min) and USD rate (usd_nominal / usd_commercial_min). "
            f"Resolved r_lkr={r_lkr}, r_usd={r_usd}."
        )
    ratio = (1.0 + r_lkr) / (1.0 + r_usd)
    curve: List[float] = []
    level = float(spot_0)
    for _ in range(offset):
        level *= ratio
    for _ in range(n):
        curve.append(level)
        level *= ratio
    return curve


def _resolve_fx_hedge(
    config: Dict[str, Any],
    fx_curve_resolved: List[float],
    *,
    financial_close_spot: float | None = None,
    period_offset: int = 0,
) -> FxHedge:
    """Resolve the FX-forward hedge state for a scenario.

    Reads ``fx.hedge_ratio`` (decimal 0-1, default 0.0) and ``fx.spread_bps`` (>=0,
    default 0.0). When ``hedge_ratio == 0`` returns the null :class:`FxHedge` and does
    NOT build a forward curve (so scenarios that do not hedge need no Financing_Terms.rates
    and stay byte-identical). With the historical zero offset, an omitted close anchor
    continues to use ``fx_curve_resolved[0]``. A positive offset requires an explicit
    financial-close anchor so an already-resolved operating curve cannot be mistaken for
    a close-date spot and compounded twice.
    """
    fx_cfg = config.get("fx")
    if not isinstance(fx_cfg, dict):
        return FxHedge()

    raw_hr = fx_cfg.get("hedge_ratio")
    if raw_hr is None:
        hedge_ratio = 0.0
    else:
        hedge_ratio = _coerce_real_float(raw_hr, field="fx.hedge_ratio")
        if not 0.0 <= hedge_ratio <= 1.0:
            raise ValueError(
                f"fx.hedge_ratio must be a decimal in [0.0, 1.0]; got {raw_hr!r}"
            )

    raw_sb = fx_cfg.get("spread_bps")
    if raw_sb is None:
        spread_bps = 0.0
    else:
        spread_bps = _coerce_real_float(raw_sb, field="fx.spread_bps")
        if spread_bps < 0.0:
            raise ValueError(
                f"fx.spread_bps must be non-negative (>= 0.0); got {raw_sb!r}"
            )

    if hedge_ratio <= 0.0:
        # Null hedge: pure-spot path, byte-identical. spread is inert without a hedge.
        return FxHedge()

    if not fx_curve_resolved:
        raise ValueError("Cannot build an FX forward curve from an empty spot curve.")

    if period_offset > 0 and financial_close_spot is None:
        raise ValueError(
            "An active FX hedge with period_offset > 0 requires "
            "financial_close_spot; an operating-period spot curve cannot price a "
            "financial-close-origin forward maturity."
        )

    n_years = len(fx_curve_resolved)
    spot_0 = float(
        fx_curve_resolved[0] if financial_close_spot is None else financial_close_spot
    )
    if not math.isfinite(spot_0) or spot_0 <= 0.0:
        raise ValueError(
            "financial_close_spot must be finite and positive for an active FX hedge"
        )
    forward_curve = _forward_curve(
        config,
        n_years,
        spot_0,
        period_offset=period_offset,
    )
    return FxHedge(
        hedge_ratio=float(hedge_ratio),
        spread=float(spread_bps) / 10000.0,
        forward_curve=tuple(forward_curve),
    )


def _hedged_usd(
    value_lkr: float,
    spot: float,
    forward: float,
    hedge_ratio: float,
    spread: float,
) -> float:
    """Convert an LKR amount to USD, blending spot and CIP-forward conversion.

    usd = (1 - h) * (value_lkr / spot) + h * (value_lkr / (forward * (1 + spread)))

    At ``hedge_ratio <= 0`` this returns EXACTLY ``value_lkr / spot`` (the original,
    unblended arithmetic) so the pre-hedge engine is reproduced bit-for-bit — the blend
    expression is never evaluated, avoiding any float re-association. ``spot`` must be
    positive (guarded by the caller). When a hedge is active, ``forward`` and the
    spread-loaded hedged rate must be positive.
    """
    if hedge_ratio <= 0.0:
        return value_lkr / spot
    hedged_rate = forward * (1.0 + spread)
    if forward <= 0.0 or hedged_rate <= 0.0:
        raise ValueError(
            f"Invalid FX forward for hedged conversion: forward={forward}, "
            f"hedged_rate={hedged_rate} (both must be > 0)."
        )
    return (1.0 - hedge_ratio) * (value_lkr / spot) + hedge_ratio * (
        value_lkr / hedged_rate
    )


__all__ = [
    "_fx_curve",
    "_forward_curve",
    "_resolve_fx_hedge",
    "_hedged_usd",
    "refuse_repeated_fx_terms",
]
