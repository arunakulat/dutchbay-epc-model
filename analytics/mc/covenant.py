# analytics/mc/covenant.py

"""Shared DSCR covenant-floor resolution (config-first, CESSPIT).

Single source of truth for the DSCR covenant floor used by BOTH the Monte
Carlo engine (the fixed-debt stress breach test in
``analytics.mc.engine.MonteCarloEngine``) and the CASPER ``mc_risk`` block
(``analytics.casper.casper_payload``). Extracted from ``analytics.mc.engine``
(#639, MOVE -> SHIM: the engine re-exports the resolvers under their original
private names, unchanged), so the two surfaces cannot disagree on which floor
a scenario's breach probability is measured against.

Deliberately dependency-light: stdlib-only at import (PyYAML is loaded inside
:func:`undeclared_coverage_floor`) — no numpy, no evaluation_v14, no
MC engine — so contracts-facing consumers (CCCDIR: ``casper_payload`` imports
result types only from ``contracts_v14``) can import it without pulling the
heavy MC stack into their import chain. ``analytics.mc.__init__`` is lazy
(PEP 562), so ``import analytics.mc.covenant`` stays light as well.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional

from analytics.core.strict_validation import is_boolean_scalar

#: Engine precedence for the covenant floor (config-first, CESSPIT): the
#: explicit lender covenant wins; the debt-sizing targets are successive
#: fallbacks; the MC-local override comes last.
MIN_DSCR_COVENANT_PATHS: tuple[str, ...] = (
    "constraints.min_dscr_covenant",
    "Financing_Terms.target_dscr",
    "Financing_Terms.min_dscr",
    "monte_carlo.min_dscr_covenant",
)


def resolve_mc_section(
    cfg: Mapping[str, Any],
    *,
    error_cls: type[ValueError] = ValueError,
) -> Mapping[str, Any]:
    """Resolve the ``monte_carlo`` config section case-insensitively and fail closed.

    Args:
        cfg: Scenario configuration mapping.
        error_cls: ValueError subclass raised on conflicting or non-mapping values.

    Returns:
        The resolved ``monte_carlo`` mapping, or an empty mapping if absent or ``None``.

    Raises:
        ValueError: (or ``error_cls``) if conflicting case-variant ``monte_carlo`` keys
            are present or if the resolved section is neither ``None`` nor a ``Mapping``.
    """
    if not isinstance(cfg, Mapping):
        return {}
    keys = [k for k in cfg if isinstance(k, str) and k.lower() == "monte_carlo"]
    if len(keys) > 1:
        raise error_cls("conflicting monte_carlo configuration keys")
    if not keys:
        return {}
    raw = cfg[keys[0]]
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise error_cls("invalid monte_carlo configuration")
    return raw


def resolve_config_value(cfg: Mapping[str, Any], dotted: str) -> Optional[float]:
    """Resolve a dotted path to its finite non-bool float base value in cfg, or None."""
    cur: Any = cfg
    for k in dotted.split("."):
        if isinstance(cur, Mapping) and k in cur:
            cur = cur[k]
        else:
            return None
    if cur is None or is_boolean_scalar(cur):
        return None
    try:
        val = float(cur)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _lookup_raw_dotted(cfg: Mapping[str, Any], dotted: str) -> tuple[bool, Any]:
    cur: Any = cfg
    for k in dotted.split("."):
        if isinstance(cur, Mapping) and k in cur:
            cur = cur[k]
        else:
            return False, None
    return True, cur


def stated_min_dscr_covenant(cfg: Mapping[str, Any]) -> Optional[float]:
    """The scenario's DSCR covenant, or ``None`` when it states none.

    A breach test needs a covenant that somebody set, so there is no default (#2697).
    Fails closed with :class:`CovenantDeclarationError` when a candidate path is present
    with a boolean, non-numeric, non-finite, or non-positive value.
    """
    for path in MIN_DSCR_COVENANT_PATHS:
        if path == "monte_carlo.min_dscr_covenant":
            mc = resolve_mc_section(cfg, error_cls=CovenantDeclarationError)
            present, raw = _lookup_raw_dotted(mc, "min_dscr_covenant")
        else:
            present, raw = _lookup_raw_dotted(cfg, path)
        if not present or raw is None:
            continue
        if is_boolean_scalar(raw):
            raise CovenantDeclarationError(f"{path} must be a positive finite number")
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(v) and v > 0.0):
            raise CovenantDeclarationError(f"{path} must be a positive finite number")
        return v
    return None


def resolve_min_dscr_covenant(cfg: Mapping[str, Any]) -> float:
    """The scenario's DSCR covenant, for a calculation that cannot run without one.

    Raises:
        CovenantDeclarationError: The scenario states none.
    """
    value = stated_min_dscr_covenant(cfg)
    if value is None:
        raise CovenantDeclarationError(
            "the scenario states no DSCR covenant (no default): set one of "
            + ", ".join(MIN_DSCR_COVENANT_PATHS)
        )
    return value


#: Where a scenario declares its LLCR covenant. ``monte_carlo.min_llcr_covenant`` is
#: where every committed lender scenario declares it; the owner ruled on 18 Dec 2026
#: (Role B decision card) that the model reads it there. ``constraints`` is still
#: accepted, but the two must agree when both are present.
MIN_LLCR_COVENANT_PATHS: tuple[str, ...] = (
    "monte_carlo.min_llcr_covenant",
    "constraints.min_llcr_covenant",
)


class CovenantDeclarationError(ValueError):
    """A covenant is missing, conflicting or not a positive number."""


def _declared_covenant(
    cfg: Mapping[str, Any], paths: tuple[str, ...], label: str
) -> Optional[float]:
    """The one positive value declared under ``paths``, or ``None``; they must agree."""
    found: dict[str, float] = {}
    for path in paths:
        section, key = path.split(".")
        block = (
            resolve_mc_section(cfg, error_cls=CovenantDeclarationError)
            if section == "monte_carlo"
            else (cfg.get(section) if isinstance(cfg, Mapping) else None)
        )
        if not isinstance(block, Mapping) or block.get(key) is None:
            continue
        raw = block[key]
        value = resolve_config_value(block, key)
        if is_boolean_scalar(raw) or value is None or not value > 0:
            raise CovenantDeclarationError(f"{path} must be a positive number")
        found[path] = value
    if len(set(found.values())) > 1:
        detail = ", ".join(f"{p}={v}" for p, v in found.items())
        raise CovenantDeclarationError(f"conflicting {label} covenants: {detail}")
    return next(iter(found.values()), None)


def declared_min_llcr_covenant(cfg: Mapping[str, Any]) -> Optional[float]:
    """The scenario's declared LLCR covenant, or ``None`` when it declares none.

    Reads ``monte_carlo.min_llcr_covenant`` and ``constraints.min_llcr_covenant``.
    There is no default (GWTF ARCH-01, owner REAL-YAML-first directive).

    Raises:
        CovenantDeclarationError: a declared value is not a positive number, or the
            two locations declare different values.
    """
    return _declared_covenant(cfg, MIN_LLCR_COVENANT_PATHS, "LLCR")


def require_min_llcr_covenant(cfg: Mapping[str, Any]) -> float:
    """The declared LLCR covenant; fail closed when the scenario declares none."""
    value = declared_min_llcr_covenant(cfg)
    if value is None:
        raise CovenantDeclarationError(
            "the scenario declares no LLCR covenant: set "
            "monte_carlo.min_llcr_covenant (owner ruling 18 Dec 2026; no default)"
        )
    return value


#: Where a scenario may declare a PLCR covenant: the same two places as the LLCR covenant.
MIN_PLCR_COVENANT_PATHS: tuple[str, ...] = (
    "monte_carlo.min_plcr_covenant",
    "constraints.min_plcr_covenant",
)

#: The floor for a covenant that no scenario value covers (GWTF ARCH-01).
UNDECLARED_COVENANTS_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "mc" / "undeclared_covenants.yaml"
)
UNDECLARED_COVENANTS_SCHEMA = "dutchbay.mc.undeclared_covenants.v1"


def declared_min_plcr_covenant(cfg: Mapping[str, Any]) -> Optional[float]:
    """The scenario's declared PLCR covenant, or ``None`` when it declares none.

    Reads ``monte_carlo.min_plcr_covenant`` and ``constraints.min_plcr_covenant``.

    Raises:
        CovenantDeclarationError: a declared value is not a positive number, or the
            two locations declare different values.
    """
    return _declared_covenant(cfg, MIN_PLCR_COVENANT_PATHS, "PLCR")


@lru_cache(maxsize=1)
def undeclared_coverage_floor() -> float:
    """The coverage floor for an undeclared covenant, from ``undeclared_covenants.yaml``.

    It is no lender's covenant: a breach against it means coverage too low to repay the debt.

    Raises:
        CovenantDeclarationError: the file has another schema or no positive floor.
    """
    import yaml  # local: this module stays stdlib-only at import

    raw = yaml.safe_load(UNDECLARED_COVENANTS_PATH.read_text(encoding="utf-8"))
    name = UNDECLARED_COVENANTS_PATH.name
    if not isinstance(raw, Mapping) or raw.get("schema") != UNDECLARED_COVENANTS_SCHEMA:
        raise CovenantDeclarationError(
            f"{name}: schema must be {UNDECLARED_COVENANTS_SCHEMA}"
        )
    floor = _declared_covenant({"file": raw}, ("file.coverage_floor",), "undeclared")
    if floor is None:
        raise CovenantDeclarationError(f"{name}: coverage_floor is missing")
    return floor


#: Where a scenario declares the VaR/CVaR confidence level for tail-risk metrics.
#: Committed scenarios declare ``monte_carlo.var_confidence``; ``risk.confidence_level``
#: is the older name, which no committed scenario declares. Both are read and must agree.
CONFIDENCE_LEVEL_PATHS: tuple[str, ...] = (
    "monte_carlo.var_confidence",
    "risk.confidence_level",
)


def declared_confidence_level(cfg: Mapping[str, Any]) -> Optional[float]:
    """The scenario's declared tail-risk confidence level, or ``None`` if undeclared.

    No default (GWTF ARCH-01, owner REAL-YAML-first directive).

    Raises:
        CovenantDeclarationError: a declared value is outside (0, 1), or the two
            locations declare different values.
    """
    found: dict[str, float] = {}
    for path in CONFIDENCE_LEVEL_PATHS:
        section, key = path.split(".")
        block = (
            resolve_mc_section(cfg, error_cls=CovenantDeclarationError)
            if section == "monte_carlo"
            else (cfg.get(section) if isinstance(cfg, Mapping) else None)
        )
        if not isinstance(block, Mapping) or block.get(key) is None:
            continue
        raw = block[key]
        value = resolve_config_value(block, key)
        if is_boolean_scalar(raw) or value is None or not 0 < value < 1:
            raise CovenantDeclarationError(f"{path} must be a number in (0, 1)")
        found[path] = value
    if len(set(found.values())) > 1:
        detail = ", ".join(f"{p}={v}" for p, v in found.items())
        raise CovenantDeclarationError(f"conflicting confidence levels: {detail}")
    return next(iter(found.values()), None)


def require_confidence_level(cfg: Mapping[str, Any]) -> float:
    """The declared tail-risk confidence level; fail closed when undeclared."""
    value = declared_confidence_level(cfg)
    if value is None:
        raise CovenantDeclarationError(
            "the scenario declares no tail-risk confidence level: set "
            "monte_carlo.var_confidence (no default)"
        )
    return value


def require_declared_min_dscr_covenant(cfg: Mapping[str, Any]) -> float:
    """The lender DSCR covenant ``constraints.min_dscr_covenant``; no default.

    Unlike :func:`resolve_min_dscr_covenant` (the MC fixed-debt stress precedence
    chain), tail-risk covenant breach tests use only the declared lender covenant, as
    the capital-structure section does.
    """
    block = cfg.get("constraints") if isinstance(cfg, Mapping) else None
    if not isinstance(block, Mapping) or block.get("min_dscr_covenant") is None:
        raise CovenantDeclarationError(
            "the scenario declares no constraints.min_dscr_covenant (no default)"
        )
    raw = block["min_dscr_covenant"]
    value = resolve_config_value(block, "min_dscr_covenant")
    if is_boolean_scalar(raw) or value is None or not value > 0:
        raise CovenantDeclarationError(
            "constraints.min_dscr_covenant must be a positive number"
        )
    return value
