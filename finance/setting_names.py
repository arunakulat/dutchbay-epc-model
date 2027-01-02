"""One setting written twice outside the cash flow, loan and WACC terms (#3061).

The engine accepts several names for some settings and reads the first one stated. The names
that the cash flow, the loan and the WACC read are refused by their own readers when two of
them state different values. This module holds the rest: whole sections with two names, the
equity amount, the figures of each technology, the drivers of a Monte Carlo run and the names
that only a side calculation reads. :func:`refuse_settings_written_twice` checks them for
every run, and ``config/setting_name_readers.yaml`` lists each place in the code that tries
several names, so that a new one cannot be added without being placed here or explained.
"""

from __future__ import annotations

from typing import Any, Final, Iterator, Mapping, Sequence

from analytics.core.strict_validation import is_boolean_scalar
from analytics.loader.unique_keys import lookup_case_insensitive
from finance.cashflow_v14_utils import OneSettingWrittenTwiceError, resolve_first

#: Whole sections with several names. The engine reads the first and ignores the others.
SECTION_NAMES: Final[tuple[tuple[str, ...], ...]] = (
    ("Financing_Terms", "financing", "debt"),
    ("equity_distribution", "equity"),
)

#: The names of the shareholders' amount, in each section that can state it.
EQUITY_AMOUNT_NAMES: Final[tuple[tuple[tuple[str, str], ...], ...]] = tuple(
    tuple(
        (section, key)
        for key in (
            "equity_investment_usd",
            "equity_contribution_usd",
            "initial_equity_usd",
        )
    )
    for section in SECTION_NAMES[1]
)

#: Names that a side calculation reads besides the name that the cash flow reads.
SIDE_NAMES: Final[tuple[tuple[tuple[str, ...], ...], ...]] = (
    # ``fx.rates.lkr_per_usd`` is the rate as published. The scenario loader refuses one that
    # differs, and a stress on the start rate leaves it as it is.
    (
        ("fx", "start_lkr_per_usd"),
        ("fx", "lkr_per_usd"),
        ("fx", "spot_rate"),
        ("fx", "rate"),
    ),
    (("tax", "depreciable_capex_lkr"), ("tax", "dep_base_lkr")),
    (
        ("monte_carlo", "n_scenarios"),
        ("monte_carlo", "n_trials"),
        ("monte_carlo", "iterations"),
        ("monte_carlo", "n_iterations"),
    ),
    (
        ("resource", "power_curve", "air_density_site_kgm3"),
        ("wind_resource", "air_density_kgm3"),
    ),
)

#: Names that are checked too, but for which an override does not replace the other name:
#: it is refused when the two then differ.
CHECKED_NAMES: Final[tuple[tuple[tuple[str, ...], ...], ...]] = (
    (("grid", "poc", "nominal_kv"), ("grid", "poc_voltage_kv")),
    (("grid", "plant_rating_mva"), ("grid", "poc", "plant_rated_mva")),
    (("Financing_Terms", "construction_periods"), ("construction_years",)),
)

#: The multiplier of the capital allowance. The older name never held a percentage.
ALLOWANCE_NAMES: Final = (
    "enhanced_capital_allowance_multiple",
    "enhanced_capital_allowance_pct",
)

#: Names inside each block of ``generation.technologies``.
TECHNOLOGY_NAMES: Final[tuple[tuple[tuple[str, ...], ...], ...]] = (
    (("capacity_factor",), ("capacity_factor_pct",)),
    (("opex_usd_per_year",), ("opex_usd",), ("opex_annual_usd",)),
    (
        ("wacc", "cost_of_equity_pct"),
        ("wacc", "target_equity_return_pct"),
        ("wacc", "cost_of_equity"),
        ("wacc", "target_equity_return"),
    ),
)

#: Names inside each driver of ``monte_carlo.parameters``, or ``params``.
DRIVER_LIST_NAMES: Final = ("parameters", "params")
DRIVER_NAMES: Final[tuple[tuple[str, ...], ...]] = (
    ("low", "min"),
    ("high", "max"),
    ("distribution", "kind"),
)


def _refuse_two(place: str, stated: Sequence[tuple[str, Any]]) -> None:
    """Refuse different values under two names, neither of which is a percentage."""
    for name, value in stated[1:]:
        first_value = stated[0][1]
        if (
            is_boolean_scalar(value) != is_boolean_scalar(first_value)
            or value != first_value
        ):
            raise OneSettingWrittenTwiceError(
                f"{place}{stated[0][0]} and {place}{name} are one setting written twice; "
                "keep one."
            )


def _drivers(config: Mapping[str, Any]) -> Iterator[tuple[int, Mapping[str, Any]]]:
    section = lookup_case_insensitive(config, "monte_carlo")
    if not isinstance(section, Mapping):
        return
    lists = [(key, section[key]) for key in DRIVER_LIST_NAMES if section.get(key)]
    _refuse_two("monte_carlo.", lists)
    for _, drivers in lists[:1]:
        if isinstance(drivers, (list, tuple)):
            for index, driver in enumerate(drivers, 1):
                if isinstance(driver, Mapping):
                    yield index, driver


def refuse_settings_written_twice(config: Mapping[str, Any]) -> None:
    """Refuse a scenario that states two different values for one setting of this module.

    Raises:
        ValueError: The message names both places. Two equal values run as one.
    """
    for names in SECTION_NAMES:
        found = [(name, lookup_case_insensitive(config, name)) for name in names]
        _refuse_two("", [(name, section) for name, section in found if section])
    for paths in (*EQUITY_AMOUNT_NAMES, *SIDE_NAMES, *CHECKED_NAMES):
        resolve_first(config, *paths)

    tax = lookup_case_insensitive(config, "tax")
    if isinstance(tax, Mapping):
        found = [(name, lookup_case_insensitive(tax, name)) for name in ALLOWANCE_NAMES]
        _refuse_two(
            "tax.", [(name, value) for name, value in found if value is not None]
        )

    generation = lookup_case_insensitive(config, "generation")
    blocks = (
        lookup_case_insensitive(generation, "technologies")
        if isinstance(generation, Mapping)
        else None
    )
    for technology, block in (blocks.items() if isinstance(blocks, Mapping) else ()):
        if not isinstance(block, Mapping):
            continue
        for paths in TECHNOLOGY_NAMES:
            try:
                resolve_first(block, *paths)
            except ValueError as exc:
                raise OneSettingWrittenTwiceError(
                    f"generation.technologies.{technology}: {exc}"
                ) from exc

    for index, driver in _drivers(config):
        for names in DRIVER_NAMES:
            stated = [(n, driver[n]) for n in names if driver.get(n) is not None]
            _refuse_two(f"monte_carlo driver {index}: ", stated)


__all__ = [
    "ALLOWANCE_NAMES",
    "CHECKED_NAMES",
    "DRIVER_LIST_NAMES",
    "DRIVER_NAMES",
    "EQUITY_AMOUNT_NAMES",
    "SECTION_NAMES",
    "SIDE_NAMES",
    "TECHNOLOGY_NAMES",
    "refuse_settings_written_twice",
]
