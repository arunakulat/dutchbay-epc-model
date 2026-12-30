"""Financing terms, construction window and the debt-period taxonomy."""

from __future__ import annotations

import logging
import math
import numbers
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, field_validator

from finance.debt.constants import (
    _BRIDGE_DEFAULT_TREATMENT,
    _BRIDGE_VALID_TREATMENTS,
)
from finance.debt.helpers import (
    _as_float,
    _rate_decimal,
    _required_number,
    _section_case_insensitive,
)
from finance.debt.placeholders import _warn_placeholder_once

# The engine logged as ``finance.debt_v14`` before the split; keep that name so
# log filters and caplog assertions still see these records.
logger = logging.getLogger("finance.debt_v14")


# Debt is sized via dual_dscr and split by Financing_Terms.mix proportions at the
# per-currency Financing_Terms.rates. A hand-authored Financing_Terms.debt_tranches
# list (absolute principals / per-tranche tenors) is NOT an engine input — absolute
# principals are incompatible with auto-sizing. We warn once if one is present so the
# redundant block cannot silently drift from the engine's actual schedule. Tests reset
# this flag to assert the warning.
_warned_decorative_tranches = False

_DEBT_SECTION_SCALAR_RATE_KEYS: Tuple[str, ...] = (
    "interest_rate_pct",
    "interest_rate",
    "interest_rate_nominal",
    "usd_nominal",
    "coupon",
)
_TRANCHE_RATE_KEYS: Tuple[str, ...] = (
    "lkr_nominal",
    "lkr_min",
    "usd_nominal",
    "usd_commercial_min",
    "dfi_nominal",
    "dfi_min",
)
_FUNDED_GEARING_KEYS: Dict[str, Tuple[str, ...]] = {
    "Financing_Terms.": ("debt_ratio", "debt_pct", "leverage_pct"),
    "financing.": ("debt_ratio",),
    "debt.": ("debt_ratio", "debt_ratio_pct", "leverage_pct", "gearing"),
    "": ("debt_ratio",),
}


def _is_boolean_scalar(value: Any) -> bool:
    """Return True for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _financing_key_prefix(params: Mapping[str, Any]) -> str:
    """The YAML path prefix of the section :func:`_extract_financing_terms` reads.

    Used to name a missing key in a refusal. Follows the extractor's precedence:
    ``Financing_Terms.``, then ``financing.``, then ``debt.``, else ``""`` for a key at
    the mapping's top level.
    """
    if _section_case_insensitive(params, "Financing_Terms"):
        return "Financing_Terms."
    if _section_case_insensitive(params, "financing"):
        return "financing."
    if _section_case_insensitive(params, "debt") is not None:
        return "debt."
    return ""


def _extract_financing_terms(params: Dict[str, Any]) -> Dict[str, Any]:
    """Return canonical financing terms from v14 or simple test schemas."""
    financing_terms = _section_case_insensitive(params, "Financing_Terms")
    if financing_terms:
        adapted = dict(financing_terms)
        periods = _resolve_construction_periods(params)
        if adapted.get("debt_ratio") is None:
            debt_pct_key = "debt_pct"
            debt_pct = adapted.get("debt_pct")
            if debt_pct is None:
                debt_pct_key = "leverage_pct"
                debt_pct = adapted.get("leverage_pct")
            if debt_pct is not None:
                ratio = _required_number(debt_pct, f"Financing_Terms.{debt_pct_key}")
                if ratio == 1.0:
                    raise ValueError(
                        f"Financing_Terms.{debt_pct_key}=1.0 is ambiguous at the decimal/percent "
                        "cliff; declare Financing_Terms.debt_ratio: 0.01 (1%) or 1.0 (100%), "
                        f"or Financing_Terms.{debt_pct_key}: 100.0 for 100%."
                    )
                adapted["debt_ratio"] = ratio / 100.0 if ratio > 1.0 else ratio
        if adapted.get("tenor_years") is None and adapted.get("term_years") is not None:
            # Pre-flight accepts Financing_Terms.term_years as the tenor
            # (finance.debt.schema); the engine reads it too, so the two cannot differ.
            adapted["tenor_years"] = adapted["term_years"]
        if adapted.get("construction_periods") is None:
            # The resolved count, so this mapping can never publish a count the engine
            # does not use (#1570).
            adapted["construction_periods"] = periods
        if adapted.get("debt_drawdown_pct") is None:
            fallback_drawdown = adapted.get("drawdown_pct")
            if fallback_drawdown is None:
                # A1/#91: no project EPC draw schedule supplied. IDC (capitalised interest)
                # is sensitive to draw timing, so the even placeholder is an unfounded
                # substitution for a missing project-specific input — WARN rather than
                # silently substitute (once per process, #683). Supply
                # Financing_Terms.debt_drawdown_pct from the EPC milestone/payment
                # schedule for an auditable, project-specific draw. The placeholder is
                # sized to the resolved period count (#1570).
                fallback_drawdown = placeholder_debt_drawdown_pct(periods)
                _warn_placeholder_once(
                    "Financing_Terms.debt_drawdown_pct",
                    "Financing_Terms.debt_drawdown_pct / drawdown_pct absent — using a "
                    f"placeholder even draw {fallback_drawdown} for {periods} "
                    "construction period(s); IDC is draw-timing-sensitive, so supply "
                    "the EPC milestone draw schedule for a lender-grade figure.",
                )
            else:
                _validate_explicit_drawdowns(
                    fallback_drawdown, periods, source="Financing_Terms.drawdown_pct"
                )
            adapted["debt_drawdown_pct"] = fallback_drawdown
        else:
            _validate_explicit_drawdowns(
                adapted["debt_drawdown_pct"],
                periods,
                source="Financing_Terms.debt_drawdown_pct",
            )
        if adapted.get("construction_schedule") is None:
            # Same A1/#91 stance as the draw schedule above (#585): the capex phasing
            # is a placeholder, not a project input — WARN rather than silently
            # substitute (once per process, #683). Sized to the period count (#1570).
            adapted["construction_schedule"] = placeholder_construction_schedule(
                periods
            )
            _warn_placeholder_once(
                "Financing_Terms.construction_schedule",
                "Financing_Terms.construction_schedule absent — using a placeholder "
                f"{adapted['construction_schedule']} capex phasing for {periods} "
                "construction period(s); supply the EPC milestone schedule for a "
                "lender-grade figure.",
            )
        elif len(adapted["construction_schedule"]) < periods:
            raise ValueError(
                f"Financing_Terms.construction_schedule has "
                f"{len(adapted['construction_schedule'])} entries, fewer than "
                f"construction_periods = {periods} (#1507)."
            )
        if adapted.get("mix") is None:
            adapted["mix"] = {"usd_commercial_min": 1.0}
        return adapted

    financing = _section_case_insensitive(params, "financing")
    if financing:
        copied = dict(financing)
        periods = _resolve_construction_periods(params)
        if copied.get("debt_drawdown_pct") is not None:
            _validate_explicit_drawdowns(
                copied["debt_drawdown_pct"],
                periods,
                source="financing.debt_drawdown_pct",
            )
        if (
            copied.get("construction_schedule") is not None
            and len(copied["construction_schedule"]) < periods
        ):
            raise ValueError(
                f"financing.construction_schedule has "
                f"{len(copied['construction_schedule'])} entries, fewer than "
                f"construction_periods = {periods} (#1507)."
            )
        return copied

    debt_cfg = _section_case_insensitive(params, "debt")
    if isinstance(debt_cfg, Mapping):
        debt_ratio_key = "debt_ratio"
        debt_ratio = debt_cfg.get("debt_ratio")
        if debt_ratio is None:
            debt_ratio_key = "debt_ratio_pct"
            debt_ratio = debt_cfg.get("debt_ratio_pct")
        if debt_ratio is None:
            debt_ratio_key = "leverage_pct"
            debt_ratio = debt_cfg.get("leverage_pct")
        # An absent gearing passes through as None: the debt layer refuses it where it
        # is used (#1429), while callers that read only the rates (the FX hedge's CIP
        # forwards) still can. A present value must be a number.
        debt_ratio_value: Optional[float] = None
        if debt_ratio is not None:
            debt_ratio_value = _required_number(
                debt_ratio,
                "debt.debt_ratio (or debt.debt_ratio_pct / debt.leverage_pct)",
            )
            if debt_ratio_key != "debt_ratio":
                if debt_ratio_value == 1.0:
                    raise ValueError(
                        f"debt.{debt_ratio_key}=1.0 is ambiguous at the decimal/percent cliff; "
                        "use debt.debt_ratio: 0.01 (1%) or 1.0 (100%)."
                    )
                if debt_ratio_value > 1.0:
                    debt_ratio_value /= 100.0

        tenor_value = debt_cfg.get("tenor_years", debt_cfg.get("term_years"))
        rate_value: Any = 0.0
        rate_key_used: Optional[str] = None
        for rate_key in _DEBT_SECTION_SCALAR_RATE_KEYS:
            if debt_cfg.get(rate_key) is not None:
                rate_value = debt_cfg.get(rate_key)
                rate_key_used = str(rate_key)
                break
        usd_rate = _rate_decimal(
            rate_value,
            0.0,
            explicit_pct=bool(
                rate_key_used is not None and rate_key_used.lower().endswith("_pct")
            ),
        )

        # #585: the compact ``debt:`` schema must emit the SAME placeholder-
        # substitution WARNs as the Financing_Terms path above (A1/#91) — IDC is
        # draw-timing-sensitive, so a silently substituted even draw / capex
        # phasing is an unfounded stand-in for a missing project input. Both
        # placeholders are sized to the resolved period count (#1570).
        periods = _resolve_construction_periods(params)
        construction_schedule = debt_cfg.get("construction_schedule")
        if construction_schedule is None:
            construction_schedule = placeholder_construction_schedule(periods)
            _warn_placeholder_once(
                "debt.construction_schedule",
                "debt.construction_schedule absent — using a placeholder "
                f"{construction_schedule} capex phasing for {periods} construction "
                "period(s); supply the EPC milestone schedule for a "
                "lender-grade figure.",
            )
        elif len(construction_schedule) < periods:
            raise ValueError(
                f"debt.construction_schedule has {len(construction_schedule)} entries, "
                f"fewer than construction_periods = {periods} (#1507)."
            )
        debt_drawdown_pct = debt_cfg.get("debt_drawdown_pct")
        if debt_drawdown_pct is None:
            debt_drawdown_pct = placeholder_debt_drawdown_pct(periods)
            _warn_placeholder_once(
                "debt.debt_drawdown_pct",
                "debt.debt_drawdown_pct absent — using a placeholder even draw "
                f"{debt_drawdown_pct} for {periods} construction period(s); IDC is "
                "draw-timing-sensitive, so supply the EPC milestone draw schedule "
                "for a lender-grade figure.",
            )
        else:
            _validate_explicit_drawdowns(
                debt_drawdown_pct, periods, source="debt.debt_drawdown_pct"
            )

        return {
            "construction_periods": periods,
            "construction_schedule": construction_schedule,
            "debt_drawdown_pct": debt_drawdown_pct,
            "debt_ratio": debt_ratio_value,
            # None when absent; the debt layer refuses it there (#1429).
            "tenor_years": (
                None
                if tenor_value is None
                else int(
                    _required_number(
                        tenor_value, "debt.tenor_years (or debt.term_years)"
                    )
                )
            ),
            "interest_only_years": int(
                _as_float(debt_cfg.get("interest_only_years"), 0)
            ),
            "amortization_style": debt_cfg.get("amortization_style", "annuity"),
            # None when absent; the debt layer refuses it there (#1429).
            "target_dscr": (
                None
                if debt_cfg.get("target_dscr") is None
                else _required_number(debt_cfg.get("target_dscr"), "debt.target_dscr")
            ),
            "mix": debt_cfg.get("mix", {"usd_commercial_min": 1.0}),
            "rates": debt_cfg.get("rates", {"usd_nominal": usd_rate}),
        }

    return params


def _coerce_period_count(value: Any, path: str) -> int:
    """Coerce a declared construction-period count, refusing a value that is not a number.

    Before #1429 a non-numeric value became two periods, the Dutch Bay build time. A
    declared count must now be a finite number; it is truncated to an integer and
    clamped to zero, as before.
    """
    return max(0, int(_required_number(value, path)))


def _declared_timeline_construction_years(
    params: Mapping[str, Any],
) -> Optional[Tuple[Any, int]]:
    """Return ``timeline.construction_years`` as ``(raw, coerced)``, or ``None``."""
    timeline = _section_case_insensitive(params, "timeline")
    if not timeline:
        return None
    raw = timeline.get("construction_years")
    if raw is None:
        return None
    return raw, _coerce_period_count(raw, "timeline.construction_years")


def _validate_explicit_drawdowns(drawdowns: Any, periods: int, *, source: str) -> None:
    """Validate explicit user drawdown fractions against period count and sum == 1.0."""
    if not isinstance(drawdowns, Sequence) or isinstance(drawdowns, (str, bytes)):
        raise ValueError(f"{source} must be a sequence of fractions (#1507).")
    values = [float(x) for x in drawdowns]
    if any(not math.isfinite(v) or v < 0.0 for v in values):
        raise ValueError(
            f"{source} {values!r} must contain finite non-negative fractions (#1507)."
        )
    if periods > 0 and len(values) < periods:
        raise ValueError(
            f"{source} has {len(values)} entries, fewer than construction_periods = {periods} (#1507)."
        )
    if periods > 0 and abs(sum(values) - 1.0) > 1e-6:
        raise ValueError(
            f"{source} {values!r} sums to {sum(values):.6f}, expected 1.0 (within 1e-6) (#1507)."
        )


def _resolve_construction_periods(params: Mapping[str, Any]) -> int:
    """Resolve the construction-period count and refuse a contradictory declaration.

    The financing section is chosen with the historical precedence of
    :func:`_extract_financing_terms` (a non-empty ``Financing_Terms``, then a
    non-empty ``financing``, then a present ``debt``, then the top level). Section
    names are case-insensitive; child keys remain case-sensitive to preserve the
    existing configuration contract.

    The count is checked against the scenario's declared build time,
    ``timeline.construction_years`` (#1570):

    * the financing section and ``timeline`` both declare a count and they differ:
      refused, naming both values. The count drives the debt draw, IDC, the CFADS
      timeline, the FX period offset and the project NPV/IRR lag, so it must equal
      the build time the scenario states;
    * ``Financing_Terms`` declares both ``construction_periods`` and
      ``construction_years`` and they differ: refused, naming both values;
    * only ``timeline`` declares a count: that count is used. Before #1570 the
      engine ignored ``timeline`` and fell back to two periods;
    * neither declares one: refused. Before #1429 the engine used two periods, the
      Dutch Bay build time.

    Args:
        params: Complete scenario configuration or a compact debt test mapping.

    Returns:
        The construction-period count, coerced to an integer and clamped to zero.

    Raises:
        ValueError: If two declared counts disagree, a declared count is not a number,
            or no count is declared.
    """
    declared: Any = None
    source = "construction_periods"
    financing_terms = _section_case_insensitive(params, "Financing_Terms")
    financing = _section_case_insensitive(params, "financing")
    debt_cfg = _section_case_insensitive(params, "debt")
    if financing_terms:
        source = "Financing_Terms.construction_periods"
        periods_raw = financing_terms.get("construction_periods")
        years_raw = financing_terms.get("construction_years")
        if (
            periods_raw is not None
            and years_raw is not None
            and _coerce_period_count(
                periods_raw, "Financing_Terms.construction_periods"
            )
            != _coerce_period_count(years_raw, "Financing_Terms.construction_years")
        ):
            raise ValueError(
                f"Financing_Terms.construction_periods = {periods_raw!r} and "
                f"Financing_Terms.construction_years = {years_raw!r} disagree; "
                "declare one construction-period count (#1570)."
            )
        if periods_raw is not None:
            declared, source = periods_raw, "Financing_Terms.construction_periods"
        elif years_raw is not None:
            declared, source = years_raw, "Financing_Terms.construction_years"
    elif financing:
        declared = financing.get("construction_periods")
        source = "financing.construction_periods"
    elif debt_cfg is not None:
        declared = debt_cfg.get("construction_periods")
        source = "debt.construction_periods"
    else:
        declared = params.get("construction_periods")

    timeline = _declared_timeline_construction_years(params)
    if declared is None:
        if timeline is not None:
            return timeline[1]
        raise ValueError(
            f"{source} (or timeline.construction_years) is required; there is no code "
            "default (#1429). The count drives the debt draw, IDC, the CFADS timeline, "
            "the FX start and the project NPV/IRR lag, so declare the scenario's build "
            "time in its YAML."
        )

    count = _coerce_period_count(declared, source)
    if timeline is not None and timeline[1] != count:
        raise ValueError(
            f"{source} = {declared!r} gives {count} construction period(s), but "
            f"timeline.construction_years = {timeline[0]!r} gives {timeline[1]}. "
            "The engine's count drives the debt draw, IDC, the CFADS timeline, the FX "
            "start and the project NPV/IRR lag, so it must equal the declared build "
            "time; make the two agree (#1570)."
        )
    return count


def placeholder_construction_schedule(construction_periods: int) -> List[float]:
    """Return the placeholder capex phasing, one entry per construction period.

    Used only when a scenario supplies no ``construction_schedule``; the engine
    warns when it substitutes it. Two periods keep the historical ``[40, 60]``. Any
    other count is phased evenly. The entries' values do not enter the IDC
    arithmetic: :func:`finance.debt.construction.calculate_construction_drawdowns`
    uses the phasing only for its length, and the draw schedule sets the amounts.

    Args:
        construction_periods: The resolved construction-period count.

    Returns:
        Percentages of capex per construction period, summing to 100 (empty for a
        zero-period build).
    """
    n = max(0, int(construction_periods))
    if n == 0:
        return []
    if n == 2:
        return [40.0, 60.0]
    return [100.0 / n] * n


def placeholder_debt_drawdown_pct(construction_periods: int) -> List[float]:
    """Return the placeholder debt draw, one entry per construction period.

    Used only when a scenario supplies no ``debt_drawdown_pct``; the engine warns
    when it substitutes it. The IDC convention is
    :func:`finance.debt.construction.calculate_idc`'s: each entry is drawn at the
    start of its period and accrues a full period's interest, capitalised through
    the build, and debt not drawn inside the build is drawn at COD and accrues none.

    * One period: ``[0.5]``. A one-year build draws evenly through the year. The
      placeholder represents that by drawing half the debt at financial close and
      the rest at COD, so IDC is ``0.5 * D * r``: a year's interest on the average
      outstanding balance, the usual one-year approximation. This is the figure the
      engine gave before #1570, when it came from a two-entry draw list meeting a
      one-period window; it is now the stated convention.
    * Two or more periods: equal draws at the start of each period (``[0.5, 0.5]``
      for two, the historical placeholder). Each draw accrues a full period, so the
      figure is conservative against an average-balance approximation.
    * Zero periods: no draw inside the build, so no IDC.

    Args:
        construction_periods: The resolved construction-period count.

    Returns:
        Fractions of the debt drawn at the start of each construction period.
    """
    n = max(0, int(construction_periods))
    if n == 0:
        return []
    if n == 1:
        return [0.5]
    return [1.0 / n] * n


def _build_cfads_timeline(
    annual_rows: Sequence[Dict[str, Any]],
    cfads: Sequence[float],
    construction_periods: int,
    tenor: int,
) -> Tuple[List[float], List[Dict[str, Any]], int, Optional[int]]:
    """Build CFADS timeline and explicit annual-row-to-debt-period mapping."""
    cfads_ext: List[float] = [0.0] * construction_periods
    annual_row_debt_period_map: List[Dict[str, Any]] = []
    bridge_debt_period: Optional[int] = None

    if cfads:
        bridge_debt_period = len(cfads_ext)
        cfads_ext.append(float(cfads[0]) * 0.5)

    for row_index, row in enumerate(annual_rows):
        cfads_value = float(cfads[row_index]) if row_index < len(cfads) else 0.0
        debt_period = len(cfads_ext)
        cfads_ext.append(cfads_value)
        annual_row_debt_period_map.append(
            {
                "annual_row_index": row_index,
                "year": row.get("year", row_index + 1),
                "debt_period": debt_period,
                "cfads_usd": cfads_value,
            }
        )

    timeline_periods = max(construction_periods + tenor, len(cfads_ext))
    while len(cfads_ext) < timeline_periods:
        cfads_ext.append(0.0)

    return cfads_ext, annual_row_debt_period_map, timeline_periods, bridge_debt_period


def _resolve_first_operating_period(
    annual_row_debt_period_map: Sequence[Mapping[str, Any]],
    construction_periods: int,
    bridge_debt_period: Optional[int],
) -> int:
    """Resolve the first debt period that carries an operating row.

    The debt timeline built by :func:`_build_cfads_timeline` is laid out as
    ``[construction] * construction_periods`` + an optional synthetic half-year
    ``bridge`` period + one period per operating row + post-tenor padding. The
    operating window therefore opens at
    ``construction_periods + (1 if a bridge exists else 0)``, and every period
    strictly below it is NON-operating: it can carry scheduled debt service but
    maps to no operating row, so a DSCR computed there is not a covenant
    observation (see :func:`plan_debt` for the index-space contract).

    The row->period map is the DEFINITIONAL source and is used whenever it holds a
    usable entry; the layout formula is the fallback for the degenerate case of a
    timeline with no operating rows at all, where the answer is the period at which
    the first operating row *would* be placed. The two agree on every committed
    scenario, which ``tests/finance/test_debt_period_taxonomy.py`` pins.

    Args:
        annual_row_debt_period_map: Canonical row->period map from the engine.
        construction_periods: Resolved construction-period count (see
            :func:`_resolve_construction_periods`); the sole authority for the
            construction window.
        bridge_debt_period: Synthetic bridge period index, or ``None`` when the
            timeline carries no bridge.

    Returns:
        The earliest debt-period index that maps to an operating row, clamped to
        zero. Never ``None``: the operating window always has a first period, even
        when no row currently occupies it.
    """
    mapped: List[int] = []
    for mapping in annual_row_debt_period_map:
        try:
            mapped.append(int(mapping["debt_period"]))
        except (KeyError, TypeError, ValueError):
            continue
    if mapped:
        return max(0, min(mapped))
    return max(0, int(construction_periods)) + (0 if bridge_debt_period is None else 1)


def _warn_if_decorative_tranches(config: Dict[str, Any]) -> None:
    """Warn once if a (non-input) ``Financing_Terms.debt_tranches`` block is present.

    The engine sizes debt via dual_dscr and splits it by ``mix`` proportions at the
    ``rates`` per currency; a hand-authored ``debt_tranches`` list is ignored. Flag it
    so the redundant block cannot silently drift from the engine's actual schedule.
    """
    global _warned_decorative_tranches
    if _warned_decorative_tranches:
        return
    fin = _section_case_insensitive(config, "Financing_Terms") or {}
    if fin.get("debt_tranches"):
        _warned_decorative_tranches = True
        logger.warning(
            "Financing_Terms.debt_tranches is NOT an engine input and is ignored; "
            "debt is sized via dual_dscr and split by Financing_Terms.mix proportions "
            "at Financing_Terms.rates. Edit mix + rates instead (the realised "
            "per-tranche principals are in debt_result.principal_by_tranche)."
        )


def resolve_bridge_period_treatment(config: Mapping[str, Any]) -> str:
    """Resolve the bridge-period debt/equity waterfall treatment (#1564).

    Reads ``Financing_Terms.bridge_period_treatment`` (or ``debt.bridge_period_treatment``,
    ``finance.debt.bridge_period_treatment``, or ``financing.bridge_period_treatment``).

    Returns:
        One of ``'historical_fold'``, ``'equity_cfads_match'``, or
        ``'construction_capitalized'``. Defaults to ``'historical_fold'`` for
        complete backward compatibility.

    Raises:
        ValueError: If an unknown treatment string is provided (CESSPIT fail-loud).
    """
    fin = _section_case_insensitive(config, "Financing_Terms") or {}
    debt_cfg = _section_case_insensitive(config, "debt") or {}
    financing = _section_case_insensitive(config, "financing") or {}
    finance_sec = _section_case_insensitive(config, "finance") or {}
    finance_debt = (
        _section_case_insensitive(finance_sec, "debt")
        if isinstance(finance_sec, Mapping)
        else {}
    )

    treatment_raw = (
        fin.get("bridge_period_treatment")
        or debt_cfg.get("bridge_period_treatment")
        or (
            finance_debt.get("bridge_period_treatment")
            if isinstance(finance_debt, Mapping)
            else None
        )
        or financing.get("bridge_period_treatment")
        or _BRIDGE_DEFAULT_TREATMENT
    )
    treatment = str(treatment_raw).lower().strip()
    if treatment not in _BRIDGE_VALID_TREATMENTS:
        raise ValueError(
            f"Unknown bridge_period_treatment {treatment_raw!r}; "
            f"expected one of {sorted(_BRIDGE_VALID_TREATMENTS)}"
        )
    return treatment


#: Values of ``Financing_Terms.sizing_dscr_basis`` (#1845).
SIZING_DSCR_BASES = ("period", "annual_covenant")

_DEFAULTS_YAML_PATH = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"
_MAX_DEFAULTS_YAML_BYTES = 1_000_000  # arch01: 1 MB defaults.yaml file-size safety cap
_POST_FEE_FLAG_KEY = "size_on_post_fee_cfads"
_POST_FEE_SECTIONS = ("debt", "Financing_Terms", "financing")


def _reject_yaml_anchors_and_aliases(raw_text: str, source: Path) -> None:
    """Scan YAML token stream in O(1) memory and refuse anchors or aliases."""
    for token in yaml.scan(raw_text, Loader=yaml.SafeLoader):
        if isinstance(token, yaml.AnchorToken):
            raise ValueError(f"{source}: YAML anchors (&{token.value}) are forbidden")
        if isinstance(token, yaml.AliasToken):
            raise ValueError(f"{source}: YAML aliases (*{token.value}) are forbidden")


class PostFeeSizingDefaults(BaseModel):
    """Config-first defaults for RES-RS-A8 converged post-fee CFADS debt sizing."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    size_on_post_fee_cfads: StrictBool
    post_fee_gearing_bisection_tol: float
    post_fee_inner_fee_tol_usd: float
    post_fee_inner_max_passes: StrictInt

    @field_validator(
        "post_fee_gearing_bisection_tol",
        "post_fee_inner_fee_tol_usd",
        mode="before",
    )
    @classmethod
    def _validate_positive_finite(cls, value: Any, info: Any) -> float:
        if _is_boolean_scalar(value) or not isinstance(value, (int, float)):
            raise ValueError(
                f"defaults.debt.{info.field_name} must be a finite positive float, "
                f"got {value!r}"
            )
        num = float(value)
        if not math.isfinite(num) or num <= 0.0:
            raise ValueError(
                f"defaults.debt.{info.field_name} must be > 0 and finite, got {value!r}"
            )
        return num

    @field_validator("post_fee_inner_max_passes")
    @classmethod
    def _validate_max_passes(cls, value: int) -> int:
        if value < 1:
            raise ValueError("defaults.debt.post_fee_inner_max_passes must be >= 1")
        return value


@lru_cache(maxsize=8)
def _load_post_fee_sizing_defaults_cached(resolved_path: Path) -> PostFeeSizingDefaults:
    """Load and validate ``defaults.debt`` from ``config/defaults.yaml``."""
    if not resolved_path.is_file():
        raise ValueError(f"Missing defaults configuration file at {resolved_path}")
    file_size = resolved_path.stat().st_size
    if file_size > _MAX_DEFAULTS_YAML_BYTES:
        raise ValueError(
            f"{resolved_path}: size {file_size} exceeds {_MAX_DEFAULTS_YAML_BYTES} bytes"
        )
    raw_bytes = resolved_path.read_bytes()
    if len(raw_bytes) > _MAX_DEFAULTS_YAML_BYTES:
        raise ValueError(
            f"{resolved_path}: payload {len(raw_bytes)} exceeds {_MAX_DEFAULTS_YAML_BYTES} bytes"
        )
    raw_text = raw_bytes.decode("utf-8")
    _reject_yaml_anchors_and_aliases(raw_text, resolved_path)
    parsed = yaml.safe_load(raw_text)
    if not isinstance(parsed, Mapping):
        raise ValueError(f"{resolved_path}: top-level YAML must be a mapping")
    defaults_block = parsed.get("defaults")
    if not isinstance(defaults_block, Mapping):
        raise ValueError(f"{resolved_path}: missing 'defaults' mapping")
    debt_block = defaults_block.get("debt")
    if not isinstance(debt_block, Mapping):
        raise ValueError(f"{resolved_path}: missing 'defaults.debt' mapping")
    return PostFeeSizingDefaults.model_validate(dict(debt_block))


def load_post_fee_sizing_defaults(
    defaults_path: Optional[Path] = None,
) -> PostFeeSizingDefaults:
    """Return validated ``defaults.debt`` parameters from ``config/defaults.yaml``."""
    target = (
        _DEFAULTS_YAML_PATH if defaults_path is None else Path(defaults_path).resolve()
    )
    return _load_post_fee_sizing_defaults_cached(target)


def resolve_size_on_post_fee_cfads(
    config: Mapping[str, Any],
    *,
    defaults_path: Optional[Path] = None,
) -> bool:
    """Resolve ``debt.size_on_post_fee_cfads`` strictly as a Python ``bool`` (RES-RS-A8).

    Checks ``debt``, ``Financing_Terms``, and ``financing`` sections case-insensitively.
    Rejects non-boolean values (``1``, ``0``, ``"true"``, ``"false"``, ``None``,
    ``np.bool_``), duplicate case-variant section/field names, and conflicting values
    across sections. Falls back to ``config/defaults.yaml`` (``false``) when omitted.
    """
    if not isinstance(config, Mapping):
        raise ValueError(f"config must be a mapping, got {type(config).__name__}")
    defaults = load_post_fee_sizing_defaults(defaults_path)
    declared_values: List[Tuple[str, bool]] = []

    for canonical_section in _POST_FEE_SECTIONS:
        sec_keys = [
            k
            for k in config
            if isinstance(k, str) and k.lower() == canonical_section.lower()
        ]
        if len(sec_keys) > 1:
            raise ValueError(
                f"Conflicting case-variant {canonical_section!r} sections: {sorted(sec_keys)}"
            )
        if not sec_keys:
            continue
        sec_key = sec_keys[0]
        sec_val = config[sec_key]
        if sec_val is None:
            continue
        if not isinstance(sec_val, Mapping):
            raise ValueError(
                f"{sec_key} section must be a mapping, got {type(sec_val).__name__}"
            )
        flag_keys = [
            k for k in sec_val if isinstance(k, str) and k.lower() == _POST_FEE_FLAG_KEY
        ]
        if len(flag_keys) > 1:
            raise ValueError(
                f"Conflicting case-variant {_POST_FEE_FLAG_KEY!r} keys under {sec_key}: "
                f"{sorted(flag_keys)}"
            )
        if not flag_keys:
            continue
        flag_key = flag_keys[0]
        raw_flag = sec_val[flag_key]
        if type(raw_flag) is not bool:
            raise ValueError(
                f"{sec_key}.{flag_key} must be a strict boolean (true or false), "
                f"got {raw_flag!r} ({type(raw_flag).__name__})"
            )
        declared_values.append((f"{sec_key}.{flag_key}", raw_flag))

    if not declared_values:
        return bool(defaults.size_on_post_fee_cfads)

    distinct_bools = {val for _, val in declared_values}
    if len(distinct_bools) > 1:
        details = ", ".join(f"{path}={val!r}" for path, val in declared_values)
        raise ValueError(
            f"Conflicting {_POST_FEE_FLAG_KEY} declarations across sections: {details}"
        )
    return declared_values[0][1]


def rows_carry_post_fee_cfads(
    params: Mapping[str, Any],
    annual_rows: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True when post-fee sizing is active and ``annual_rows`` already netted ``senior_fee_lkr``."""
    if not resolve_size_on_post_fee_cfads(params):
        return False
    return any(
        abs(_as_float(row.get("senior_fee_lkr"), 0.0)) > 0.0 for row in annual_rows
    )


def resolve_sizing_dscr_basis(config: Mapping[str, Any]) -> str:
    """The DSCR basis debt is sized to (#1845): ``'period'`` or ``'annual_covenant'``.

    ``period`` (absent key, the behaviour before #1845) sculpts and solves the gearing on
    each debt period's own DSCR. ``annual_covenant`` sizes to the basis the covenant is
    tested on, ``dscr_by_year``, which folds the synthetic half-year bridge period's
    service into operating year 1: the sculpt reduces year 1's service by the bridge's,
    and the gearing solve also requires every covenant year to meet the target, so an
    interest-only year 1 that cannot be sculpted is met by less debt.

    Raises:
        ValueError: On any other value (CESSPIT fail-loud).
    """
    fin = _section_case_insensitive(config, "Financing_Terms") or {}
    raw = (
        fin.get("sizing_dscr_basis", "period") if isinstance(fin, Mapping) else "period"
    )
    basis = str(raw).strip().lower()
    if basis not in SIZING_DSCR_BASES:
        raise ValueError(
            f"Financing_Terms.sizing_dscr_basis={raw!r} is not one of {SIZING_DSCR_BASES}"
        )
    return basis


def _validate_rate_scalar(value: Any, path: str) -> float:
    """Validate an interest-rate scalar in ``[0, 100]`` and normalize to decimal."""
    if _is_boolean_scalar(value):
        raise ValueError(
            f"{path} must be a finite non-negative interest rate; got bool {value!r}."
        )
    if not isinstance(value, numbers.Real):
        raise ValueError(
            f"{path} must be a finite non-negative real numeric interest rate; "
            f"got {value!r}."
        )
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0 or numeric > 100.0:
        raise ValueError(
            f"{path} must be a finite interest rate in [0, 100] (decimal or percent); "
            f"got {value!r}."
        )
    if path.lower().endswith("_pct"):
        return numeric / 100.0
    if numeric == 1.0:
        raise ValueError(
            f"{path}=1.0 is ambiguous at the decimal/percent cliff "
            "(use 0.01 for 1%/yr, 100.0 for 100%/yr, or an explicit *_pct key)."
        )
    return numeric / 100.0 if numeric > 1.0 else numeric


def _validate_mix_cap(value: Any, path: str) -> float:
    """Validate an optional non-negative tranche mix share."""
    if value is None:
        return 0.0
    if _is_boolean_scalar(value):
        raise ValueError(
            f"{path} must be a finite non-negative fraction; got bool {value!r}."
        )
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{path} must be a finite non-negative fraction; got {value!r}."
        ) from exc
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(
            f"{path} must be a finite non-negative fraction; got {value!r}."
        )
    return numeric


def _resolve_tranche_pair_rate(
    rates_map: Mapping[str, Any],
    keys: Tuple[str, str],
    prefix: str,
) -> float:
    """Resolve a tranche's rate using ``_solve_mix``'s ``nominal or min`` precedence."""
    primary, fallback = keys
    p_raw = rates_map.get(primary)
    f_raw = rates_map.get(fallback)
    p_val = (
        _validate_rate_scalar(p_raw, f"{prefix}rates.{primary}")
        if p_raw is not None
        else 0.0
    )
    f_val = (
        _validate_rate_scalar(f_raw, f"{prefix}rates.{fallback}")
        if f_raw is not None
        else 0.0
    )
    return p_val if p_val > 0.0 else f_val


def resolve_funded_debt_tranche_rates(config: Mapping[str, Any]) -> Dict[str, float]:
    """Validate declared debt tranche rates and require a positive funded rate (#2910).

    Side-effect-free pre-flight mirror of :func:`_extract_financing_terms`,
    :func:`finance.debt.schedules._solve_mix`, and the cost-free-debt refusal in
    :func:`finance.debt.layer.apply_debt_layer`:

    * EPC-only scenarios (:func:`finance.epc_margin.is_epc_only_scenario`) have no
      operating debt facility and return ``{}``.
    * Any declared ``rates`` / ``mix`` mapping or legacy ``debt.*`` rate scalar is
      validated strictly (rejecting booleans, ``NaN``/``inf``, negatives, and ``> 100``)
      regardless of leverage.
    * When funded debt is active (``debt_ratio > 0``) and ``allow_toy_fallback`` is not
      enabled, at least one funded tranche (``principal_share > 0`` under ``mix``) must
      resolve to an explicit positive interest rate. Unlevered runs (``debt_ratio == 0``)
      and explicit ``allow_toy_fallback`` runs return without requiring positive rates.

    Args:
        config: Scenario configuration mapping.

    Returns:
        Mapping of funded tranche names (``"LKR"``, ``"USD"``, ``"DFI"``) to their
        resolved decimal interest rates when funded debt is active, else ``{}``.

    Raises:
        ValueError: If a declared rate/mix value is malformed or every funded tranche
            resolves to a zero interest rate without ``allow_toy_fallback``.
    """
    if not isinstance(config, Mapping):
        return {}

    from finance.debt.placeholders import _allow_toy_capex_fallback
    from finance.epc_margin import is_epc_only_scenario

    if is_epc_only_scenario(config):
        return {}

    prefix = _financing_key_prefix(config)
    section: Mapping[str, Any] = (
        (_section_case_insensitive(config, prefix[:-1]) or {}) if prefix else config
    )

    if "mix" in section:
        mix_raw = section["mix"]
        if not isinstance(mix_raw, Mapping):
            raise ValueError(f"{prefix}mix must be a mapping; got {mix_raw!r}.")
        mix_map: Mapping[str, Any] = mix_raw
    else:
        mix_map = {}
    lkr_max = _validate_mix_cap(mix_map.get("lkr_max"), f"{prefix}mix.lkr_max")
    dfi_max = _validate_mix_cap(mix_map.get("dfi_max"), f"{prefix}mix.dfi_max")

    if "rates" in section:
        rates_raw = section["rates"]
        if not isinstance(rates_raw, Mapping):
            raise ValueError(f"{prefix}rates must be a mapping; got {rates_raw!r}.")
        for rate_key in _TRANCHE_RATE_KEYS:
            if rates_raw.get(rate_key) is not None:
                _validate_rate_scalar(rates_raw[rate_key], f"{prefix}rates.{rate_key}")
    else:
        rates_raw = None

    debt_scalar_rate = 0.0
    if prefix == "debt.":
        found_debt_scalar = False
        for scalar_key in _DEBT_SECTION_SCALAR_RATE_KEYS:
            raw_scalar = section.get(scalar_key)
            if raw_scalar is not None:
                norm_val = _validate_rate_scalar(raw_scalar, f"debt.{scalar_key}")
                if not found_debt_scalar:
                    debt_scalar_rate = norm_val
                    found_debt_scalar = True

    gearing_keys = _FUNDED_GEARING_KEYS[prefix]
    gearing_key = next(
        (k for k in gearing_keys if section.get(k) is not None), gearing_keys[0]
    )
    gearing_raw = section.get(gearing_key)
    if gearing_raw is None or _is_boolean_scalar(gearing_raw):
        return {}
    try:
        debt_ratio = float(gearing_raw)
    except (TypeError, ValueError):
        return {}
    if not math.isfinite(debt_ratio):
        return {}
    if gearing_key != "debt_ratio" and debt_ratio > 1.0:
        debt_ratio /= 100.0

    if debt_ratio <= 0.0 or _allow_toy_capex_fallback(config):
        return {}

    lkr_share = min(lkr_max, 1.0)
    dfi_share = min(dfi_max, max(0.0, 1.0 - lkr_share))
    usd_share = max(0.0, 1.0 - lkr_share - dfi_share)

    if isinstance(rates_raw, Mapping):
        r_lkr = _resolve_tranche_pair_rate(
            rates_raw, ("lkr_nominal", "lkr_min"), prefix
        )
        r_usd = _resolve_tranche_pair_rate(
            rates_raw, ("usd_nominal", "usd_commercial_min"), prefix
        )
        r_dfi = _resolve_tranche_pair_rate(
            rates_raw, ("dfi_nominal", "dfi_min"), prefix
        )
    else:
        r_lkr = 0.0
        r_usd = debt_scalar_rate if prefix == "debt." else 0.0
        r_dfi = 0.0

    funded: Dict[str, float] = {}
    for tranche_name, share, rate in (
        ("LKR", lkr_share, r_lkr),
        ("USD", usd_share, r_usd),
        ("DFI", dfi_share, r_dfi),
    ):
        if share > 0.0:
            funded[tranche_name] = rate

    if not funded or all(rate <= 0.0 for rate in funded.values()):
        rate_hint = (
            f"{prefix}rates (lkr_nominal / usd_nominal / dfi_nominal)"
            if prefix != "debt."
            else "debt.rates (or debt.interest_rate / debt.interest_rate_pct)"
        )
        raise ValueError(
            f"Funded debt is active ({prefix}{gearing_key}={gearing_raw!r} > 0), but "
            f"every funded tranche ({sorted(funded)}) resolves to a 0.0 interest rate. "
            f"Refusing cost-free debt at pre-flight; declare explicit positive tranche "
            f"rate(s) under {rate_hint} or set allow_toy_fallback=true (#2910)."
        )
    return funded
