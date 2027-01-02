"""The rows of the report's risk register that fit one scenario (#2698 item 3).

``config/report_defaults.yaml`` holds one general register for every project. Its rows may
name facts that differ between projects: how the tariff is indexed, whether any debt is in
USD, whether a balloon is left, whether the plant generates energy. This module reads those
facts from the scenario and from its own run, and picks the wording that fits. A fact the
run cannot confirm is ``unknown``, and the row then says only what is always true.

A scenario may declare its own top-level ``risk_register`` list. It then replaces the
general register, and the report says so. No project's register is the default for another.
No figure is computed here and no severity is changed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from analytics.portfolio.multi_tech_tornado import (
    discover_generation_technologies,
    discover_storage_technologies,
)
from app.reports.report_config import (
    RiskFactKey,
    RiskItem,
    RiskRegisterWording,
)
from finance.debt_v14 import _BALLOON_TOL
from finance.tariff_indexation import BASIS_CCPI_FX_WEIGHTED, resolve_om_indexation

#: The scenario key that replaces the general register.
SCENARIO_REGISTER_KEY = "risk_register"

#: The tranches of ``debt_result['principal_by_tranche']`` that are borrowed in USD.
_USD_TRANCHES: Tuple[str, ...] = ("usd", "dfi")

UNKNOWN = "unknown"


@dataclass(frozen=True)
class RiskFacts:
    """What one run confirms about its scenario. Each value is a key in the wording."""

    payment: str = UNKNOWN  # fixed | om_indexed | storage | unknown
    debt: str = UNKNOWN  # usd | lkr | none | unknown
    balloon: str = UNKNOWN  # yes | no | unknown
    plant: str = UNKNOWN  # generation | capacity_storage | energy_storage | unknown
    fx_direction: str = UNKNOWN  # depreciation | appreciation | flat | unknown
    indexed_share_pct: Optional[float] = None
    index_basis: Optional[str] = None
    currency: str = "local currency"


@dataclass(frozen=True)
class RiskNotApplicable:
    """A row of the general register that does not apply, with the reason."""

    category: str
    reason: str


@dataclass(frozen=True)
class ResolvedRiskRegister:
    """The register to print for one scenario."""

    items: Tuple[RiskItem, ...]
    not_applicable: Tuple[RiskNotApplicable, ...]
    note: Optional[str]


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _plant(config: Mapping[str, Any]) -> str:
    if discover_generation_technologies(config):
        return "generation"
    if storage := discover_storage_technologies(config):
        # The blocks say what the run models, not what stands on the site: a battery that
        # sells energy may be charged from panels the scenario leaves out. Only a battery
        # paid for its capacity earns the same whatever the wind and the sun do.
        blocks = config["generation"]["technologies"]
        revenues = [blocks[name].get("revenue") for name in storage]
        paid_for_capacity = all(
            isinstance(revenue, Mapping) and revenue.get("model") == "capacity_charge"
            for revenue in revenues
        )
        return "capacity_storage" if paid_for_capacity else "energy_storage"
    project = config.get("project")
    if (
        isinstance(project, Mapping)
        and _finite(project.get("capacity_factor")) is not None
    ):
        return "generation"
    return UNKNOWN


def _payment(
    config: Mapping[str, Any], plant: str
) -> Tuple[str, Optional[float], Optional[str]]:
    if plant in ("capacity_storage", "energy_storage"):
        return "storage", None, None
    tariff = config.get("tariff")
    base = _finite(tariff.get("lkr_per_kwh")) if isinstance(tariff, Mapping) else None
    if base is None or base <= 0.0:
        return UNKNOWN, None, None
    indexation = resolve_om_indexation(config, base_tariff_lkr_per_kwh=base)
    if indexation is None or indexation.escalable_om_lkr_per_kwh == 0.0:
        return "fixed", None, None
    share = indexation.escalable_om_lkr_per_kwh / base
    basis = "ccpi_fx" if indexation.basis == BASIS_CCPI_FX_WEIGHTED else "fixed_rate"
    return "om_indexed", share * 100.0, basis


def _debt(debt_result: Optional[Mapping[str, Any]]) -> str:
    principal = (debt_result or {}).get("principal_by_tranche")
    if not isinstance(principal, Mapping):
        return UNKNOWN
    amounts = {str(k): _finite(v) for k, v in principal.items()}
    if not amounts or any(v is None for v in amounts.values()):
        return UNKNOWN
    if any((amounts.get(name) or 0.0) > 0.0 for name in _USD_TRANCHES):
        return "usd"
    return "lkr" if any((v or 0.0) > 0.0 for v in amounts.values()) else "none"


def _balloon(debt_result: Optional[Mapping[str, Any]]) -> str:
    remaining = _finite((debt_result or {}).get("balloon_remaining"))
    if remaining is not None:
        return "yes" if remaining > _BALLOON_TOL else "no"
    share = _finite((debt_result or {}).get("balloon_pct"))
    if share is None:
        return UNKNOWN
    return "yes" if share > 0.0 else "no"


def _fx_direction(scenario_config: Mapping[str, Any]) -> str:
    """Resolve deterministic FX drift sign so Risk Register prose never states the wrong sign."""
    fx_block = scenario_config.get("fx")
    if not isinstance(fx_block, Mapping):
        return UNKNOWN
    annual_depr = _finite(fx_block.get("annual_depr"))
    if annual_depr is None:
        return UNKNOWN
    if annual_depr > 0.0:
        return "depreciation"
    if annual_depr < 0.0:
        return "appreciation"
    return "flat"


def risk_facts(
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]] = None,
    *,
    confirmed: bool = True,
) -> RiskFacts:
    """Read the facts the register's wording depends on.

    Args:
        scenario_config: The evaluated scenario, or ``None``.
        debt_result: The run's debt result, or ``None``.
        confirmed: Whether the scenario matches the run. When it does not, every fact is
            unknown, so the report states nothing it cannot stand behind.

    Returns:
        The facts, with ``unknown`` where the run gives no answer.
    """
    if scenario_config is None or not confirmed:
        return RiskFacts()
    plant = _plant(scenario_config)
    payment, share, basis = _payment(scenario_config, plant)
    return RiskFacts(
        payment=payment,
        debt=_debt(debt_result),
        balloon=_balloon(debt_result),
        plant=plant,
        fx_direction=_fx_direction(scenario_config),
        indexed_share_pct=share,
        index_basis=basis,
        currency=scenario_currency(scenario_config),
    )


def scenario_currency(scenario_config: Optional[Mapping[str, Any]]) -> str:
    """The scenario's own currency: ``fx.quote_currency``, or LKR where it states none."""
    fx = (scenario_config or {}).get("fx")
    stated = fx.get("quote_currency") if isinstance(fx, Mapping) else None
    return str(stated or "LKR").strip().upper()


def _phrase(wording: RiskRegisterWording, fact: RiskFactKey, facts: RiskFacts) -> str:
    """The configured phrase for one fact, with the currency and indexed share filled in."""
    value: str = getattr(facts, fact)
    phrase = wording.phrases[fact][value]
    if facts.index_basis is not None:
        phrase = phrase.replace("{index_basis}", wording.index_bases[facts.index_basis])
    if facts.indexed_share_pct is not None:
        phrase = phrase.replace("{indexed_share}", f"{facts.indexed_share_pct:.1f}%")
    return phrase.replace("{currency}", facts.currency)


def resolve_risk_register(
    general: Sequence[RiskItem],
    wording: Optional[RiskRegisterWording],
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]] = None,
    *,
    confirmed: bool = True,
) -> ResolvedRiskRegister:
    """The register to print: the scenario's own, or the general one fitted to it.

    Args:
        general: The general register's rows.
        wording: The phrases, reasons and notes for it. ``None`` leaves the rows as they
            are, which is what a report configuration without this block gets.
        scenario_config: The evaluated scenario, or ``None``.
        debt_result: The run's debt result, or ``None``.
        confirmed: Whether the scenario matches the run.

    Returns:
        The rows, the rows that do not apply, and the note that says which register it is.

    Raises:
        ValueError: The scenario's own ``risk_register`` is not a list of valid rows.
    """
    own = (scenario_config or {}).get(SCENARIO_REGISTER_KEY)
    if own is not None and confirmed:
        if not isinstance(own, Sequence) or isinstance(own, (str, bytes)) or not own:
            raise ValueError(
                f"{SCENARIO_REGISTER_KEY} must be a list of risks with a category, "
                "risk, mitigation and severity"
            )
        return ResolvedRiskRegister(
            items=tuple(RiskItem.model_validate(row) for row in own),
            not_applicable=(),
            note=wording.scenario_note if wording is not None else None,
        )
    if wording is None:
        return ResolvedRiskRegister(tuple(general), (), None)

    facts = risk_facts(scenario_config, debt_result, confirmed=confirmed)
    items: List[RiskItem] = []
    skipped: List[RiskNotApplicable] = []
    for item in general:
        reason = next(
            (
                why
                for fact, reasons in item.not_applicable_when.items()
                for value, why in reasons.items()
                if getattr(facts, fact) == value
            ),
            None,
        )
        if reason is not None:
            skipped.append(RiskNotApplicable(item.category, reason.strip()))
            continue
        risk = item.risk
        for fact in wording.phrases:
            token = "{" + fact + "}"
            if token in risk:
                risk = risk.replace(token, _phrase(wording, fact, facts))
        items.append(item.model_copy(update={"risk": risk}))
    known = scenario_config is not None and confirmed
    note = wording.general_note if known else wording.unconfirmed_note
    return ResolvedRiskRegister(tuple(items), tuple(skipped), note)


__all__ = [
    "SCENARIO_REGISTER_KEY",
    "ResolvedRiskRegister",
    "RiskFacts",
    "RiskNotApplicable",
    "resolve_risk_register",
    "risk_facts",
    "scenario_currency",
]
