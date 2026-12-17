# analytics/mc/covenant.py

"""Shared DSCR covenant-floor resolution (config-first, CESSPIT).

Single source of truth for the DSCR covenant floor used by BOTH the Monte
Carlo engine (the fixed-debt stress breach test in
``analytics.mc.engine.MonteCarloEngine``) and the CASPER ``mc_risk`` block
(``analytics.casper.casper_payload``). Extracted from ``analytics.mc.engine``
(#639, MOVE -> SHIM: the engine re-exports the resolvers under their original
private names, unchanged), so the two surfaces cannot disagree on which floor
a scenario's breach probability is measured against.

Deliberately dependency-light: stdlib-only — no numpy, no evaluation_v14, no
MC engine — so contracts-facing consumers (CCCDIR: ``casper_payload`` imports
result types only from ``contracts_v14``) can import it without pulling the
heavy MC stack into their import chain. ``analytics.mc.__init__`` is lazy
(PEP 562), so ``import analytics.mc.covenant`` stays light as well.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

#: Engine precedence for the covenant floor (config-first, CESSPIT): the
#: explicit lender covenant wins; the debt-sizing targets are successive
#: fallbacks; the MC-local override comes last.
MIN_DSCR_COVENANT_PATHS: tuple[str, ...] = (
    "constraints.min_dscr_covenant",
    "Financing_Terms.target_dscr",
    "Financing_Terms.min_dscr",
    "monte_carlo.min_dscr_covenant",
)

#: Documented default when no precedence path resolves. Matches
#: ``analytics.mc.exports.CovenantSpec.dscr_floor``.
DEFAULT_MIN_DSCR_COVENANT: float = 1.30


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
    """Resolve a dotted path to its float base value in cfg, or None if absent/non-numeric."""
    cur: Any = cfg
    for k in dotted.split("."):
        if isinstance(cur, Mapping) and k in cur:
            cur = cur[k]
        else:
            return None
    try:
        return float(cur)
    except (TypeError, ValueError):
        return None


def resolve_min_dscr_covenant(cfg: Mapping[str, Any]) -> float:
    """The DSCR covenant a fixed-debt stress breaches, from the scenario (default 1.30)."""
    for path in MIN_DSCR_COVENANT_PATHS:
        if path == "monte_carlo.min_dscr_covenant":
            mc = resolve_mc_section(cfg)
            v = resolve_config_value(mc, "min_dscr_covenant")
        else:
            v = resolve_config_value(cfg, path)
        if v is not None:
            return float(v)
    return DEFAULT_MIN_DSCR_COVENANT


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


def declared_min_llcr_covenant(cfg: Mapping[str, Any]) -> Optional[float]:
    """The scenario's declared LLCR covenant, or ``None`` when it declares none.

    Reads ``monte_carlo.min_llcr_covenant`` and ``constraints.min_llcr_covenant``.
    There is no default (GWTF ARCH-01, owner REAL-YAML-first directive).

    Raises:
        CovenantDeclarationError: a declared value is not a positive number, or the
            two locations declare different values.
    """
    found: dict[str, float] = {}
    for path in MIN_LLCR_COVENANT_PATHS:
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
        if isinstance(raw, bool) or value is None or not value > 0:
            raise CovenantDeclarationError(f"{path} must be a positive number")
        found[path] = value
    if len(set(found.values())) > 1:
        detail = ", ".join(f"{p}={v}" for p, v in found.items())
        raise CovenantDeclarationError(f"conflicting LLCR covenants: {detail}")
    return next(iter(found.values()), None)


def require_min_llcr_covenant(cfg: Mapping[str, Any]) -> float:
    """The declared LLCR covenant; fail closed when the scenario declares none."""
    value = declared_min_llcr_covenant(cfg)
    if value is None:
        raise CovenantDeclarationError(
            "the scenario declares no LLCR covenant: set "
            "monte_carlo.min_llcr_covenant (owner ruling 18 Dec 2026; no default)"
        )
    return value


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
        if isinstance(raw, bool) or value is None or not 0 < value < 1:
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
    if isinstance(raw, bool) or value is None or not value > 0:
        raise CovenantDeclarationError(
            "constraints.min_dscr_covenant must be a positive number"
        )
    return value
