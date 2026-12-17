"""Read-only cross-field coherence checks on one scenario YAML (#2541, Role A).

A scenario can pass the schema guard and still disagree with itself: a nameplate that
is not the turbine count times the rating, a per-kW figure that does not match its
total, a breakdown that leaves part of a total unallocated, or a Monte Carlo range that
does not contain the base value it varies. Under the owner's REAL-YAML-first directive
(#2541/7810629302) those identities must be reconciled before a number is relied on.

:func:`check_scenario_coherence` runs each check on the raw scenario mapping and returns
one result per check, each with the field paths and values used:

* ``PASS``: the identity holds within the tolerance in ``config/scenario_coherence/rules.yaml``;
* ``HOLD``: it does not, so the scenario must be corrected or the gap disclosed;
* ``NOT_APPLICABLE``: the scenario does not carry the fields the check needs.

It never edits a scenario, never fills a missing value and never runs the model.

Capex price basis (#1899): every capex figure the checks compare (``capex.usd_total``,
``capex.capex_per_kw_usd``, ``generation.technologies.*.capex_usd`` and a Monte Carlo
``capex.usd_total`` range) is stated at the same ``capex.price_basis.price_year``, and the
Monte Carlo engine samples ``capex.usd_total`` at that price year before escalating it.
So the checks compare the stated figures with each other, and no figure from them feeds a
result. A configuration whose price basis was already applied
(``capex.price_basis_applied``) has an escalated total beside per-kW figures that are not
escalated, so it is refused rather than compared.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = ROOT / "config" / "scenario_coherence" / "rules.yaml"
PASS = "PASS"
HOLD = "HOLD"
NOT_APPLICABLE = "NOT_APPLICABLE"
HOURS_PER_YEAR = 8760
KW_PER_MW = 1000
GWH_PER_MWH = 1 / 1000
_TOLERANCES = ("nameplate_rel", "per_kw_rel", "breakdown_rel", "aep_cf_rel")


class CoherenceRulesError(ValueError):
    """The coherence rules file is malformed."""


class EvaluatedConfigError(ValueError):
    """The configuration was evaluated (price basis applied); pass the raw scenario."""


@dataclass(frozen=True)
class CheckResult:
    """One coherence check's outcome."""

    check: str
    status: str
    fields: Tuple[str, ...]
    detail: str
    values: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        """Return the result as a JSON-ready mapping."""
        return {
            "check": self.check,
            "status": self.status,
            "fields": list(self.fields),
            "detail": self.detail,
            "values": dict(self.values),
        }


def load_rules(path: Optional[Path] = None) -> Dict[str, float]:
    """Read and check the tolerances."""
    raw = yaml.safe_load(Path(path or RULES_PATH).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("version") != 1:
        raise CoherenceRulesError("rules must be a mapping with version: 1")
    tol = raw.get("tolerances")
    if not isinstance(tol, Mapping) or set(tol) != set(_TOLERANCES):
        raise CoherenceRulesError(f"tolerances must be exactly {list(_TOLERANCES)}")
    out: Dict[str, float] = {}
    for key in _TOLERANCES:
        value = tol[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value < 1
        ):
            raise CoherenceRulesError(f"tolerances.{key} must be a fraction in [0, 1)")
        out[key] = float(value)
    return out


def _get(config: Mapping[str, Any], dotted: str) -> Any:
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _close(actual: float, reference: float, rel: float) -> bool:
    return abs(actual - reference) <= rel * abs(reference)


def _missing(check: str, paths: Sequence[str]) -> CheckResult:
    return CheckResult(
        check,
        NOT_APPLICABLE,
        tuple(paths),
        "the scenario does not carry every field this check needs",
    )


def _technologies(cfg: Mapping[str, Any]) -> Mapping[str, Any]:
    techs = _get(cfg, "generation.technologies")
    return techs if isinstance(techs, Mapping) else {}


def _is_storage(name: str, tech: Any) -> bool:
    kind = tech.get("type") if isinstance(tech, Mapping) else None
    return kind == "bess" or str(name).startswith("bess")


def _wind_capacity_path(cfg: Mapping[str, Any]) -> str:
    """The capacity the turbines must make up: the wind technology's, else the project's.

    A hybrid's ``project.capacity_mw`` also counts solar, so the turbines are checked
    against the wind technology's own ``capacity_mw`` when the scenario declares it.
    """
    for name, tech in _technologies(cfg).items():
        if not isinstance(tech, Mapping) or _num(tech.get("capacity_mw")) is None:
            continue
        if name == "wind" or tech.get("type") == "wind":
            return f"generation.technologies.{name}.capacity_mw"
    return "project.capacity_mw"


def _nameplate(cfg: Mapping[str, Any], tol: Mapping[str, float]) -> CheckResult:
    paths = (_wind_capacity_path(cfg), "turbine.n_turbines", "turbine.rated_power_mw")
    cap, count, rating = (_num(_get(cfg, p)) for p in paths)
    if cap is None or count is None or rating is None:
        return _missing("nameplate", paths)
    built = count * rating
    ok = _close(built, cap, tol["nameplate_rel"])
    return CheckResult(
        "nameplate",
        PASS if ok else HOLD,
        paths,
        (
            "capacity equals turbine count x rating"
            if ok
            else f"capacity {cap} MW but {count:g} x {rating} MW = {built:.4f} MW"
        ),
        {"capacity_mw": cap, "turbines_x_rating_mw": built},
    )


def _technology_capacity(
    cfg: Mapping[str, Any], tol: Mapping[str, float]
) -> CheckResult:
    """``project.capacity_mw`` = the generating technologies' capacities (storage excluded)."""
    generating = {
        name: tech
        for name, tech in _technologies(cfg).items()
        if not _is_storage(name, tech)
    }
    paths = ("project.capacity_mw", "generation.technologies")
    cap = _num(_get(cfg, "project.capacity_mw"))
    parts = {
        name: _num(tech.get("capacity_mw")) if isinstance(tech, Mapping) else None
        for name, tech in generating.items()
    }
    if cap is None or not parts or any(v is None for v in parts.values()):
        return _missing("technology_capacity", paths)
    total = sum(v for v in parts.values() if v is not None)
    ok = _close(total, cap, tol["nameplate_rel"])
    return CheckResult(
        "technology_capacity",
        PASS if ok else HOLD,
        paths,
        (
            "capacity equals the generating technologies' sum"
            if ok
            else f"capacity {cap} MW but the generating technologies sum to {total:.4f} MW"
        ),
        {"capacity_mw": cap, "technologies_mw": parts},
    )


def _per_kw(
    cfg: Mapping[str, Any],
    tol: Mapping[str, float],
    check: str,
    total_path: str,
    per_kw_path: str,
) -> CheckResult:
    paths = (total_path, per_kw_path, "project.capacity_mw")
    total, per_kw, cap = (_num(_get(cfg, p)) for p in paths)
    if total is None or per_kw is None or cap is None or cap <= 0:
        return _missing(check, paths)
    implied = total / (cap * KW_PER_MW)
    ok = _close(per_kw, implied, tol["per_kw_rel"])
    return CheckResult(
        check,
        PASS if ok else HOLD,
        paths,
        (
            "per-kW figure matches the total"
            if ok
            else f"recorded {per_kw} per kW but total / capacity = {implied:.2f}"
        ),
        {"recorded_per_kw": per_kw, "implied_per_kw": implied},
    )


def _sum_against_total(
    check: str,
    total_path: str,
    parts: Mapping[str, Any],
    total: Any,
    tol: Mapping[str, float],
) -> CheckResult:
    value = _num(total)
    numbers = {k: _num(v) for k, v in parts.items()}
    if value is None or not numbers or any(v is None for v in numbers.values()):
        return _missing(check, (total_path, *parts))
    summed = sum(v for v in numbers.values() if v is not None)
    residual = value - summed
    ok = abs(residual) <= tol["breakdown_rel"] * abs(value)
    return CheckResult(
        check,
        PASS if ok else HOLD,
        (total_path, *parts),
        (
            "components sum to the total"
            if ok
            else f"components sum to {summed:,.2f}; {residual:,.2f} of {value:,.2f} is not allocated"
        ),
        {"total": value, "components_sum": summed, "residual": residual},
    )


def _opex_breakdown(cfg: Mapping[str, Any], tol: Mapping[str, float]) -> CheckResult:
    breakdown = _get(cfg, "opex.breakdown")
    if not isinstance(breakdown, Mapping) or not breakdown:
        return _missing("opex_breakdown", ("opex.usd_per_year", "opex.breakdown"))
    parts = {f"opex.breakdown.{k}": v for k, v in breakdown.items()}
    return _sum_against_total(
        "opex_breakdown",
        "opex.usd_per_year",
        parts,
        _get(cfg, "opex.usd_per_year"),
        tol,
    )


def _capex_components(cfg: Mapping[str, Any], tol: Mapping[str, float]) -> CheckResult:
    techs = _get(cfg, "generation.technologies")
    if not isinstance(techs, Mapping) or not techs:
        return _missing(
            "capex_components", ("capex.usd_total", "generation.technologies")
        )
    parts = {
        f"generation.technologies.{name}.capex_usd": (
            spec.get("capex_usd") if isinstance(spec, Mapping) else None
        )
        for name, spec in techs.items()
    }
    return _sum_against_total(
        "capex_components", "capex.usd_total", parts, _get(cfg, "capex.usd_total"), tol
    )


def _monte_carlo_ranges(cfg: Mapping[str, Any]) -> List[CheckResult]:
    params = _get(cfg, "monte_carlo.parameters")
    if not isinstance(params, list) or not params:
        return [_missing("mc_range", ("monte_carlo.parameters",))]
    out: List[CheckResult] = []
    for n, p in enumerate(params):
        name = p.get("name") if isinstance(p, Mapping) else None
        check = f"mc_range[{name or n}]"
        low = _num(p.get("low")) if isinstance(p, Mapping) else None
        high = _num(p.get("high")) if isinstance(p, Mapping) else None
        base = _num(_get(cfg, name)) if isinstance(name, str) else None
        paths = (f"monte_carlo.parameters[{n}]", str(name))
        if low is None or high is None or base is None:
            out.append(_missing(check, paths))
            continue
        ok = low <= base <= high
        out.append(
            CheckResult(
                check,
                PASS if ok else HOLD,
                paths,
                (
                    "base value lies inside the sampled range"
                    if ok
                    else f"base {base:,.4g} lies outside [{low:,.4g}, {high:,.4g}]"
                ),
                {"base": base, "low": low, "high": high},
            )
        )
    return out


def _aep_capacity_factor(
    cfg: Mapping[str, Any], tol: Mapping[str, float]
) -> CheckResult:
    paths = (
        "expected_results.net_aep_p50_gwh",
        "project.capacity_mw",
        "project.capacity_factor",
    )
    aep, cap, cf = (_num(_get(cfg, p)) for p in paths)
    if aep is None or cap is None or cf is None:
        return _missing("aep_capacity_factor", paths)
    implied = cap * HOURS_PER_YEAR * cf * GWH_PER_MWH
    ok = _close(aep, implied, tol["aep_cf_rel"])
    return CheckResult(
        "aep_capacity_factor",
        PASS if ok else HOLD,
        paths,
        (
            "P50 net AEP matches capacity x hours x capacity factor"
            if ok
            else f"P50 {aep} GWh but capacity x 8760 h x CF = {implied:.2f} GWh"
        ),
        {"recorded_gwh": aep, "implied_gwh": implied},
    )


def check_scenario_coherence(
    config: Mapping[str, Any], rules: Optional[Mapping[str, float]] = None
) -> List[CheckResult]:
    """Run every coherence check on ``config`` (the raw scenario mapping)."""
    if not isinstance(config, Mapping):
        raise TypeError("scenario config must be a mapping")
    capex = config.get("capex")
    if isinstance(capex, Mapping) and "price_basis_applied" in capex:
        raise EvaluatedConfigError(
            "capex.price_basis_applied is set: the checks compare the stated price-year "
            "figures, so pass the raw scenario YAML, not an evaluated configuration"
        )
    tol = dict(rules) if rules is not None else load_rules()
    return [
        _nameplate(config, tol),
        _technology_capacity(config, tol),
        _per_kw(
            config, tol, "capex_per_kw", "capex.usd_total", "capex.capex_per_kw_usd"
        ),
        _per_kw(
            config, tol, "opex_per_kw", "opex.usd_per_year", "opex.opex_per_kw_yr_usd"
        ),
        _capex_components(config, tol),
        _opex_breakdown(config, tol),
        *_monte_carlo_ranges(config),
        _aep_capacity_factor(config, tol),
    ]


def coherence_report(
    config: Mapping[str, Any], rules: Optional[Mapping[str, float]] = None
) -> Dict[str, Any]:
    """Return the checks plus a summary: ``HOLD`` if any check holds, else ``PASS``."""
    results = check_scenario_coherence(config, rules)
    counts = {
        s: sum(1 for r in results if r.status == s)
        for s in (PASS, HOLD, NOT_APPLICABLE)
    }
    return {
        "status": HOLD if counts[HOLD] else PASS,
        "counts": counts,
        "checks": [r.as_dict() for r in results],
        "edits_scenario": False,
    }
