"""The tax rules of a scenario's country that the finance model does not apply (#3061).

The model applies six direct tax values of the country's pack. The same country's tax
reference pack (``config/tax_regimes/``) can state more: a limit on interest deductions, or a
write-off as a part of the remaining value. This module compares the two and says in plain
words what is left out and which way it moves the result. It calculates no tax.
"""

from __future__ import annotations

from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

import yaml

from analytics.jurisdiction_packs.scenario_binding import load_scenario_binding_registry
from finance.tax_regime_registry import (
    ParametricTaxRules,
    list_available_tax_regime_ids,
    load_tax_regime_metadata,
)

_CONFIG_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "web" / "tax_rules_left_out.yaml"
)
_SCHEMA_ID = "dutchbay.web_tax_rules_left_out.v1"


@lru_cache(maxsize=1)
def _texts() -> Dict[str, Any]:
    loaded = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict) or loaded.get("schema_id") != _SCHEMA_ID:
        raise ValueError(f"{_CONFIG_PATH} must declare schema_id={_SCHEMA_ID!r}")
    return loaded


def tax_rules_heading() -> str:
    """The heading over the list."""
    return str(_texts()["heading"])


@lru_cache(maxsize=None)
def _reference_rules(country: str) -> Optional[ParametricTaxRules]:
    """The numbers of the country's tax reference pack, if it has one that states them."""
    for regime_id in list_available_tax_regime_ids():
        pack = load_tax_regime_metadata(regime_id)
        if pack.jurisdiction_code == country and pack.parametric_rules is not None:
            return pack.parametric_rules
    return None


def _percent(value: Fraction) -> str:
    return f"{float(value):.4%}".rstrip("%").rstrip("0").rstrip(".") + "%"


def _years_ahead(years: int, rate: Fraction) -> int:
    """In how many of ``years`` equal parts have written off more than ``rate`` a year has."""
    return sum(
        Fraction(year, years) > 1 - (1 - rate) ** year for year in range(1, years + 1)
    )


def tax_rules_left_out(
    country: str, plant_depreciation_years: Optional[int]
) -> Tuple[str, ...]:
    """What the model leaves out for ``country`` (its two-letter code).

    ``plant_depreciation_years`` is the write-off period the model uses for plant.
    """
    texts = _texts()["rules"]
    found = []
    rules = _reference_rules(country)
    if rules is not None and rules.ebitda_interest_cap_fraction is not None:
        years = rules.disallowed_interest_carryforward_years
        later = (
            texts["interest_kept"]
            if years is None
            else texts["interest_kept_years"].format(years=years)
        )
        limit = _percent(rules.ebitda_interest_cap_fraction)
        found.append(texts["interest_limit"].format(limit=limit, later=later))
    if (
        rules is not None
        and rules.depreciation_method == "declining_balance_pool"
        and rules.writing_down_rate is not None
        and plant_depreciation_years
    ):
        faster = _years_ahead(plant_depreciation_years, rules.writing_down_rate)
        found.append(
            texts["depreciation"].format(
                rate=_percent(rules.writing_down_rate),
                years=plant_depreciation_years,
                direction="low" if 2 * faster > plant_depreciation_years else "high",
            )
        )
    return (*found, *_texts()["also"].get(country, ()))


def tax_rules_left_out_of(scenario: Optional[Mapping[str, Any]]) -> Tuple[str, ...]:
    """:func:`tax_rules_left_out` for a scenario; empty when it names no known country."""
    if scenario is None:
        return ()
    project, tax = scenario.get("project"), scenario.get("tax")
    declared = project.get("jurisdiction") if isinstance(project, Mapping) else None
    if not isinstance(declared, str):
        return ()
    entry = load_scenario_binding_registry().entry_for(declared)
    if entry is None:
        return ()
    held = tax if isinstance(tax, Mapping) else {}
    years = held.get("plant_depreciation_years") or held.get("depreciation_years")
    return tax_rules_left_out(entry.jurisdiction_code, years)
