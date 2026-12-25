"""The project facts that the wind assessment needs, taken from the scenario (#2698).

The energy losses, tariff, exchange rate and PPA term belong to one project. They are read
from its scenario and never filled in from a shared file: one project's figures say nothing
about another's.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from analytics.wind.losses_model import apply_losses


def _positive(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < value < math.inf
    ):
        raise ValueError(f"{name} must be a number above zero, got {value!r}")
    return float(value)


@dataclass(frozen=True)
class WindProjectTerms:
    """One project's losses and, where revenue is wanted, its commercial terms.

    ``losses`` has the shape of the scenario's ``resource.losses``, and its keys follow the
    loss taxonomy in ``config/defaults.yaml``. A figure under any other key is refused, so
    that a misnamed loss cannot be left out of the energy. Text beside them is a note.
    """

    losses: Mapping[str, Any]
    tariff_lkr_per_kwh: Optional[float] = None
    exchange_rate_lkr_usd: Optional[float] = None
    ppa_years: Optional[int] = None

    def __post_init__(self) -> None:
        counted = self.retention()
        if not counted:
            raise ValueError("the wind losses name no loss; give resource.losses")
        ignored = [
            key
            for key, value in self.losses.items()
            if key not in counted and not isinstance(value, str)
        ]
        if ignored:
            raise ValueError(
                f"the wind losses give a figure under {', '.join(map(repr, ignored))}, which "
                "is not a loss; use the keys of defaults.wind_resource.loss_taxonomy in "
                "config/defaults.yaml"
            )

    def retention(self) -> Dict[str, float]:
        """The share of energy that each loss line keeps, between 0 and 1."""
        return apply_losses(1.0, self.losses).components

    @classmethod
    def from_scenario(
        cls, scenario: Mapping[str, Any], losses: Optional[Mapping[str, Any]] = None
    ) -> "WindProjectTerms":
        """Read all terms from a scenario; ``losses`` serves one that states none.

        Raises:
            ValueError: a field is missing, or both the scenario and the caller give losses.
        """

        def held(*path: str) -> Any:
            node: Any = scenario
            for key in path:
                node = node.get(key) if isinstance(node, Mapping) else None
            return node

        own_losses = held("resource", "losses")
        if own_losses and losses:
            raise ValueError(
                "the scenario states its own resource.losses; do not give others"
            )
        values = {
            "resource.losses": own_losses or losses,
            "tariff.lkr_per_kwh": held("tariff", "lkr_per_kwh"),
            "fx.start_lkr_per_usd": held("fx", "start_lkr_per_usd"),
            "tariff.ppa_term_years": held("tariff", "ppa_term_years"),
        }
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise ValueError(
                f"the wind assessment needs {', '.join(missing)}; the scenario has none"
            )
        years = _positive(values["tariff.ppa_term_years"], "tariff.ppa_term_years")
        if not years.is_integer():
            raise ValueError(f"tariff.ppa_term_years must be whole years, got {years}")
        return cls(
            losses=values["resource.losses"],
            tariff_lkr_per_kwh=_positive(
                values["tariff.lkr_per_kwh"], "tariff.lkr_per_kwh"
            ),
            exchange_rate_lkr_usd=_positive(
                values["fx.start_lkr_per_usd"], "fx.start_lkr_per_usd"
            ),
            ppa_years=int(years),
        )
