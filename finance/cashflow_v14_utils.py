from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Optional, Sequence, Union

from analytics.loader.unique_keys import lookup_case_insensitive


def as_float(
    value: Any, default: Optional[float] = None, *, key: Optional[str] = None
) -> Optional[float]:
    """Convert a value to finite float; ``None`` yields ``default``, malformed fails loud.

    A *present-but-non-coercible* value (e.g. ``"12,5"``, a mapping, a boolean, or
    IEEE-754 ``NaN``/``Inf``) raises ``ValueError`` instead of silently returning
    ``default`` (#585, #2956 fail-loud):
    every caller sits on a precedence chain where a silent fallback can move a
    tax/capex base with no trace. Use :func:`as_float_or_none` where probe /
    fall-through semantics are intended (heuristic tree-walks, candidate scans).

    Args:
        value: Raw config value to coerce.
        default: Returned when ``value`` is ``None``.
        key: Optional config-key context (e.g. ``"tax.depreciable_capex_lkr"``)
            named in the error so the operator does not have to infer which
            candidate of a precedence chain held the malformed value (#683).
    """
    from analytics.core.strict_validation import is_boolean_scalar

    if value is None:
        return default
    where = f" (config key {key!r})" if key else ""
    if is_boolean_scalar(value):
        raise ValueError(
            f"as_float: boolean {value!r} is not a valid numeric value{where}"
        )
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"as_float: cannot convert {value!r} to float{where}; supply a numeric "
            "value or omit the key (an absent/None value yields the default)"
        ) from exc
    if not math.isfinite(numeric):
        raise ValueError(
            f"as_float: non-finite float {value!r} is invalid{where}; supply a finite number"
        )
    return numeric


def as_int(
    value: Any, default: Optional[int] = None, *, key: Optional[str] = None
) -> Optional[int]:
    """Convert a value to int; ``None`` yields ``default``, malformed fails loud.

    Mirrors :func:`as_float`: a present-but-non-coercible value raises
    ``ValueError`` (#585 fail-loud), and ``key`` names the offending config key
    in the error when provided (#683). Use :func:`as_int_or_none` where probe /
    fall-through semantics are intended (e.g. the project-life tree-walk).
    """
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        where = f" (config key {key!r})" if key else ""
        raise ValueError(
            f"as_int: cannot convert {value!r} to int{where}; supply an integer "
            "value or omit the key (an absent/None value yields the default)"
        ) from exc


def as_int_or_none(value: Any) -> Optional[int]:
    """Return int(value) or None if conversion fails."""
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _resolve_key_case_insensitive(d: Mapping[str, Any], key: str) -> Any:
    """The value under ``key`` in any capitals; two spellings of it are refused."""
    return lookup_case_insensitive(d, key)


def get_nested(
    d: Mapping[str, Any],
    keys: Union[str, Sequence[str]],
    default: Any = None,
) -> Any:
    """Safely navigate nested mappings by sequence of keys.

    Key resolution is exact first and case-insensitive second. This preserves
    canonical lower-case configs while accepting lightweight title-case test and
    hand-authored scenario dictionaries such as ``Project`` / ``Costs``.
    """
    current: Any = d
    keys_list: Sequence[str] = [keys] if isinstance(keys, str) else keys

    for key in keys_list:
        if not isinstance(current, Mapping):
            return default
        current = _resolve_key_case_insensitive(current, key)
        if current is None:
            return default
    return current


def as_float_or_none(value: Any) -> Optional[float]:
    """Return finite float(value) or None if conversion fails, value is bool, or non-finite."""
    from analytics.core.strict_validation import is_boolean_scalar

    if value is None or is_boolean_scalar(value):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return numeric if math.isfinite(numeric) else None


def pct_to_decimal(raw: Optional[float]) -> Optional[float]:
    """Normalize a rate/factor to a decimal fraction, fail-loud on nonsense.

    A value in ``[0, 1]`` (and any negative, e.g. a deflationary escalation) is
    treated as an already-decimal fraction; a value in ``(1, 100]`` is treated as a
    percentage and divided by 100. A value ``> 100`` cannot be a valid rate or
    capacity factor under *either* reading, so it now raises instead of being
    silently reinterpreted as a fraction of a percent (audit D7, #573) — e.g. the
    old heuristic mapped ``150 -> 1.5`` and ``1.5 -> 0.015`` with no complaint.
    Every value on the committed/canonical path is <= 100, so this is byte-identical
    for real inputs and only converts a previously-silent mis-scaling into a loud error.
    """
    if raw is None:
        return None
    if raw > 100.0:
        raise ValueError(
            f"pct_to_decimal: {raw!r} is out of range — a rate or capacity factor "
            "must be a decimal fraction (<= 1) or a percentage (<= 100). Declare the "
            "value in decimal or percent form (a *_pct-suffixed key carries percent)."
        )
    if raw > 1.0:
        return raw / 100.0
    return raw


def _same_statement(name_a: str, a: Any, name_b: str, b: Any) -> bool:
    """Whether the engine reads one figure from two names: 30 as a ``_pct`` and 0.30.

    The cash flow takes a value above 1 as a percentage under either name, so 0.5 under a
    ``_pct`` name is 50% and not the 0.005 that another name may state. Degradation is in
    percent under both of its names, so only equal numbers are one value there.
    """
    from analytics.core.strict_validation import is_boolean_scalar

    if is_boolean_scalar(a) != is_boolean_scalar(b):
        return False
    if a == b:
        return True
    if name_a.lower().split(".")[-1].startswith("degradation"):
        return False
    if name_a.lower().endswith("_pct") == name_b.lower().endswith("_pct"):
        return False
    read = []
    for value in (a, b):
        if is_boolean_scalar(value) or not isinstance(value, (int, float)):
            return False
        read.append(value / 100.0 if abs(value) > 1.0 else value)
    return math.isclose(read[0], read[1], rel_tol=1e-12)


class OneSettingWrittenTwiceError(ValueError):
    """Two names of one setting state different values, so only one could count."""


def resolve_first(
    cfg: Mapping[str, Any],
    *candidates: Union[str, Sequence[str]],
) -> Any:
    """Return the one value that the candidate paths state, or ``None``.

    The candidates are names of one setting. Two names may repeat one value; if they state
    different values, only the first could count, so the setting is refused; 30 under a
    ``_pct`` name and 0.30 under the other are one value. A section that
    shares its name with a bare candidate (``tariff``) states no value of its own.

    Raises:
        OneSettingWrittenTwiceError: If two candidates state different values; the message
            names both.
    """
    stated: list[tuple[str, Any]] = []
    sections: dict[tuple[str, ...], Any] = {}
    for cand in candidates:
        path = (cand,) if isinstance(cand, str) else tuple(cand)
        *head, name = path
        section = tuple(head)
        if section not in sections:  # most candidates share a few sections
            sections[section] = get_nested(cfg, section, None) if section else cfg
        if not isinstance(sections[section], Mapping):
            continue
        val = lookup_case_insensitive(sections[section], name)
        if val is not None:
            stated.append((".".join(path), val))
    values = [(name, val) for name, val in stated if not isinstance(val, Mapping)]
    for name, val in values[1:]:
        if not _same_statement(*values[0], name, val):
            raise OneSettingWrittenTwiceError(
                f"{values[0][0]} ({values[0][1]!r}) and {name} ({val!r}) are one setting "
                "written twice; keep one."
            )
    return stated[0][1] if stated else None


# =============================================================================
# Revenue-basis resolution paths — the SINGLE source of truth for how the engine
# resolves the capacity and capacity-factor it bills revenue off. _build_cashflow_params
# (cashflow_v14_params) and the AEP reconciliation guard (analytics.aep_reconciliation)
# BOTH consume these so the guard reconciles exactly what the engine bills (and the two
# can never silently diverge). Order = precedence (first non-None wins). capacity_factor
# is normalized via pct_to_decimal (a value > 1.0 is a percent).
# =============================================================================

CAPACITY_MW_PATHS: tuple[Any, ...] = (
    ("project", "capacity_mw"),
    ("project", "capacity"),
    ("parameters", "capacity_mw"),
    ("parameters", "capacity"),
    "capacity_mw",
)

CAPACITY_FACTOR_PATHS: tuple[Any, ...] = (
    ("project", "capacity_factor_pct"),
    ("project", "capacity_factor"),
    ("production", "capacity_factor_net"),
    ("production", "capacity_factor"),
    ("parameters", "capacity_factor_pct"),
    ("parameters", "capacity_factor"),
    "capacity_factor_pct",
    "capacity_factor",
)


# The other figures that a scenario may state under more than one name.
#: Every name under which a scenario may state its total cost, in order of precedence.
CAPEX_TOTAL_PATHS: tuple[Any, ...] = (
    ("finance", "capex_total_usd"),
    ("finance", "capex_usd"),
    ("capex", "usd_total"),
    ("capex", "epc_usd"),
    ("capex", "capex_total_usd"),
    ("capex", "total_capex_usd"),
    ("capex", "total_capex"),
    ("costs", "capex_total_usd"),
    ("costs", "capex_usd"),
    ("costs", "total_capex_usd"),
    ("costs", "total_capex"),
    ("capex_usd_total",),
    ("capex_total_usd",),
    ("total_capex_usd",),
)

FX_START_PATHS: tuple[Any, ...] = (
    ("fx", "start_lkr_per_usd"),
    ("fx", "start"),
    ("fx", "base"),
    ("fx", "base_rate"),
    "start_lkr_per_usd",
)

DEGRADATION_PATHS: tuple[Any, ...] = (
    ("project", "degradation_pct"),
    ("project", "degradation"),
    ("parameters", "degradation_pct"),
    ("parameters", "degradation"),
    "degradation_pct",
    "degradation",
)

GRID_LOSS_PATHS: tuple[Any, ...] = (
    ("project", "grid_loss_pct"),
    ("parameters", "grid_loss_pct"),
    "grid_loss_pct",
)

CURTAILMENT_PATHS: tuple[Any, ...] = (
    ("project", "curtailment_pct"),
    ("parameters", "curtailment_pct"),
    "curtailment_pct",
)

GRID_OUTAGE_PATHS: tuple[Any, ...] = (
    ("project", "grid_outage_pct"),
    ("parameters", "grid_outage_pct"),
    "grid_outage_pct",
)

OPEX_ESCALATION_PATHS: tuple[Any, ...] = (
    ("opex", "escalation_pct"),
    ("opex", "annual_escalation_pct"),
    ("opex", "inflation_pct"),
    "opex_escalation_pct",
)

SUCCESS_FEE_PATHS: tuple[Any, ...] = (
    ("statutory", "success_fee_pct"),
    ("statutory", "success_fee"),
    ("parameters", "success_fee_pct"),
    "success_fee_pct",
    "success_fee",
)

ENV_SURCHARGE_PATHS: tuple[Any, ...] = (
    ("statutory", "env_surcharge_pct"),
    ("statutory", "environmental_surcharge_pct"),
    ("parameters", "env_surcharge_pct"),
    "env_surcharge_pct",
    "environmental_surcharge_pct",
)

SOCIAL_LEVY_PATHS: tuple[Any, ...] = (
    ("statutory", "social_levy_pct"),
    ("statutory", "social_services_levy_pct"),
    ("parameters", "social_levy_pct"),
    "social_levy_pct",
    "social_services_levy_pct",
)

RISK_HAIRCUT_PATHS: tuple[Any, ...] = (
    ("risk_adjustment", "cfads_haircut_pct"),
    ("risk_adjustment", "risk_haircut_pct"),
    ("risk", "haircut_pct"),
    ("parameters", "risk_haircut_pct"),
    "risk_haircut_pct",
    "risk_haircut",
)


def as_path_tuples(
    candidates: Sequence[Union[str, Sequence[str]]],
) -> tuple[tuple[str, ...], ...]:
    """Normalize resolver candidate paths (bare strings or key sequences) into path tuples."""
    return tuple(
        (cand,) if isinstance(cand, str) else tuple(cand) for cand in candidates
    )


# =============================================================================
# Internal aliases with underscore prefix (for backward compatibility)
# =============================================================================

_as_float_or_none = as_float_or_none
_pct_to_decimal = pct_to_decimal
_resolve_first = resolve_first


__all__ = [
    "as_float",
    "as_int",
    "as_int_or_none",
    "get_nested",
    "as_float_or_none",
    "pct_to_decimal",
    "OneSettingWrittenTwiceError",
    "resolve_first",
    "_as_float_or_none",
    "_pct_to_decimal",
    "_resolve_first",
    "CAPACITY_MW_PATHS",
    "CAPACITY_FACTOR_PATHS",
    "CAPEX_TOTAL_PATHS",
    "FX_START_PATHS",
    "DEGRADATION_PATHS",
    "GRID_LOSS_PATHS",
    "CURTAILMENT_PATHS",
    "GRID_OUTAGE_PATHS",
    "OPEX_ESCALATION_PATHS",
    "SUCCESS_FEE_PATHS",
    "ENV_SURCHARGE_PATHS",
    "SOCIAL_LEVY_PATHS",
    "RISK_HAIRCUT_PATHS",
]
