"""State all 15 cost packages for any scenario, from its own cost lines (#2226, #2698).

Every run lists the 15 packages with the amount that the scenario itself holds for each.
Until a register is supplied (:mod:`analytics.cost_package_registers`) that amount is a
labelled placeholder. It is one module for every scenario and names no project.

Nothing is split by an invented share. A cost line that covers several packages is shown
once, as one amount for all of them. A cost that the scenario gives only as a total, or that
no package covers, is listed as such. All of it adds up to the scenario's own capital cost
and yearly running cost, or the statement is refused.

The amounts that the model adds itself, import charges and escalation from the price year to
payment, are shown apart, so that the statement also reaches the cost that is financed.

Nothing here changes a result, and nothing is finance-eligible.
"""

from __future__ import annotations

from functools import lru_cache
from math import fsum
from typing import Any, Final, Mapping

import yaml

from analytics.cost_package_registers import (
    PACKAGES_PATH,
    PLACEHOLDER,
    CostPackageError,
    load_cost_packages,
    scenario_cost_lines,
    stated_capex_usd,
)
from analytics.feasibility_inputs import plant_parts

SCHEMA: Final = "dutchbay.cost_package_statement.v1"
LABEL: Final = (
    "The scenario's own costs, listed by cost package. Placeholders, not supplier prices: "
    "a register replaces one when it is supplied. Not for lending or investment decisions."
)
CAPEX: Final = "capital_cost_usd"
OPEX: Final = "running_cost_usd_per_year"
#: Packages that exist only when the plant has the part.
_NEEDS: Final[Mapping[int, str]] = {
    1: "wind",
    6: "battery",
    7: "battery",
    8: "wind",
    9: "battery",
}
_TOTALS: Final[Mapping[str, str]] = {
    "capex.usd_total": CAPEX,
    "opex.usd_per_year": OPEX,
}
_TECHNOLOGY: Final = "generation.technologies."
_CENT: Final = 0.01  # arch01: one US cent, the smallest amount a cost line can hold
_LEVIES: Final = 11
_ESCALATION: Final = 14

ONE: Final = "stated for this package"
SHARED: Final = "part of a line that covers several packages"
NOT_STATED: Final = "not stated apart by the scenario"
NOT_IN_PLANT: Final = "the plant has no such part"


@lru_cache(maxsize=1)
def _mapping() -> tuple[dict[str, tuple[int, ...]], dict[str, tuple[int, ...]]]:
    """The packages of each cost line and of each technology, checked."""
    raw = yaml.safe_load(PACKAGES_PATH.read_text(encoding="utf-8"))
    known = {p.number for p in load_cost_packages()}
    out = []
    for key in ("scenario_lines", "technology_lines"):
        block = raw[key]
        if not isinstance(block, dict):
            raise CostPackageError(f"cost packages: {key} must be a mapping")
        for name, numbers in block.items():
            if (
                not isinstance(numbers, list)
                or len(set(numbers)) != len(numbers)
                or not set(numbers) <= known
            ):
                raise CostPackageError(
                    f"cost packages: {key}.{name} must list package numbers once each"
                )
        out.append({str(k): tuple(v) for k, v in block.items()})
    lines, technologies = out
    if set(technologies) != {"wind", "battery", "other"}:
        raise CostPackageError(
            "cost packages: technology_lines must name wind, battery and other"
        )
    return lines, technologies


def _technology(config: Mapping[str, Any], name: str) -> str:
    """``wind``, ``battery`` or ``other`` for one technology of a mixed plant."""
    block = config["generation"]["technologies"][name]
    parts = plant_parts({"generation": {"technologies": {name: block}}})
    if parts["battery"]:
        return "battery"
    return "wind" if parts["wind"] else "other"


def _packages_of(
    config: Mapping[str, Any], line: str, parts: Mapping[str, bool]
) -> tuple[tuple[int, ...], str | None]:
    """The packages that ``line`` belongs to, and why it has none."""
    lines, technologies = _mapping()
    if line in _TOTALS:
        return (), "the scenario gives only a total"
    if line.startswith(_TECHNOLOGY):
        name = line.removeprefix(_TECHNOLOGY).rpartition(".")[0]
        listed = technologies[_technology(config, name)]
    else:
        key = line.rpartition(".")[2]
        if key not in lines:
            return (), "this cost line is not in the list of known lines"
        listed = lines[key]
    left = tuple(n for n in listed if n not in _NEEDS or parts[_NEEDS[n]])
    return left, None if left else "none of the 15 packages covers it"


def _model_additions(config: Mapping[str, Any], stated: float) -> dict[int, float]:
    """What the model adds to the stated capital cost, by package."""
    from finance.capex_price_basis import apply_capex_price_basis
    from finance.debt_v14 import _extract_capex_base_usd
    from finance.import_levies import capex_uplift_from_config

    applied = apply_capex_price_basis(config)
    escalated = float(_extract_capex_base_usd(dict(applied)))
    return {
        _LEVIES: capex_uplift_from_config(applied),
        _ESCALATION: escalated - stated,
    }


def _as_priced(config: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, float]]:
    """The scenario with what the model carries into it, and its cost lines.

    A capital cost given in rupees is turned into US dollars, and a battery that the
    scenario carries into its own results is added, both as the model does it.
    """
    from analytics.storage_headline import (
        APPLIED_KEY,
        BLOCK,
        apply_headline_storage_option,
        declares_headline_option,
    )
    from finance.native_cost_inputs import normalize_native_capex

    stated = normalize_native_capex(config)
    amounts = scenario_cost_lines(stated)
    if not declares_headline_option(stated):
        return dict(stated), amounts
    out = apply_headline_storage_option(stated)
    battery = out[BLOCK][APPLIED_KEY]
    amounts[f"{BLOCK}.headline_battery_usd"] = float(battery["capex_usd"])
    amounts["opex.headline_battery_om_usd"] = float(battery["om_usd_per_year"])
    return out, amounts


def _yearly_running_cost(config: Mapping[str, Any]) -> float | None:
    """The yearly running cost that the cash flow reads, wherever the scenario states it."""
    from finance.cashflow_v14_params import _build_cashflow_params

    try:
        return float(_build_cashflow_params(dict(config)).opex_usd_per_year)
    except ValueError:  # not a complete project, so there is no cash flow to agree with
        block = config.get("opex")
        stated = block.get("usd_per_year") if isinstance(block, Mapping) else None
        return None if stated is None else float(stated)


def _kind(line: str) -> str:
    return OPEX if line.startswith("opex") else CAPEX


def cost_package_statement(
    config: Mapping[str, Any],
    *,
    scenario_file: str,
    registers: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the 15 packages of ``config``, and every cost that no single one holds.

    Args:
        config: The scenario as run. It is not changed.
        scenario_file: Its file name.
        registers: The run's ``cost_packages`` result, when it has one. It only labels a
            package whose register was supplied; the amounts stay the scenario's own.

    Raises:
        CostPackageError: If the statement would not add up to the scenario's own costs.
    """
    config, amounts = _as_priced(config)
    parts = plant_parts(config)
    try:
        capex: float | None = stated_capex_usd(config)
    except ValueError:  # a construction contract, or settings that hold no project cost
        capex = None
    totals = {CAPEX: capex, OPEX: _yearly_running_cost(config)}

    own: dict[int, dict[str, float]] = {}
    shared: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []
    sums: dict[str, list[float]] = {CAPEX: [], OPEX: []}
    for line, amount in amounts.items():
        kind = _kind(line)
        sums[kind].append(amount)
        numbers, reason = _packages_of(config, line, parts)
        if reason is not None:
            unplaced.append({"line": line, kind: amount, "reason": reason})
        elif len(numbers) == 1:
            own.setdefault(numbers[0], {})[line] = amount
        else:
            shared.append({"line": line, kind: amount, "packages": list(numbers)})
    for kind, total in totals.items():
        if total is None:
            continue
        rest = total - fsum(sums[kind])
        if abs(rest) > _CENT:
            sums[kind].append(rest)
            unplaced.append(
                {
                    "line": "the rest of the total",
                    kind: rest,
                    "reason": (
                        "the total holds it, and no cost line does"
                        if rest > 0
                        else "the cost lines add up to more than the total"
                    ),
                }
            )

    additions = {} if capex is None else _model_additions(config, capex)
    supplied = {row["package"]: row for row in (registers or {}).get("packages", ())}
    rows = []
    for package in load_cost_packages():
        number = package.number
        lines = own.get(number, {})
        in_shared = [s["line"] for s in shared if number in s["packages"]]
        if number in _NEEDS and not parts[_NEEDS[number]]:
            basis = NOT_IN_PLANT
        elif lines:
            basis = ONE
        else:
            basis = SHARED if in_shared else NOT_STATED
        row: dict[str, Any] = {
            "package": number,
            "name": package.name,
            "status": supplied.get(number, {}).get("status", PLACEHOLDER),
            "basis": basis,
            "lines": sorted(lines),
            "shared_lines": in_shared,
        }
        for kind in totals:
            values = [v for line, v in lines.items() if _kind(line) == kind]
            row[kind] = fsum(values) if values else None
        added = additions.get(number, 0.0)
        row["added_by_the_model_usd"] = added if abs(added) > _CENT else None
        rows.append(row)

    out: dict[str, Any] = {
        "schema": SCHEMA,
        "scenario": scenario_file,
        "label": LABEL,
        "packages": rows,
        "shared": shared,
        "not_in_a_package": unplaced,
        "totals": totals,
        "financed_capital_cost_usd": (
            None if capex is None else fsum([capex, *additions.values()])
        ),
        "finance_eligible": False,
    }
    _check_adds_up(out)
    return out


def _check_adds_up(statement: Mapping[str, Any]) -> None:
    """Read the finished statement again and add up what it shows."""
    for kind, total in statement["totals"].items():
        shown = [
            row[kind]
            for part in ("packages", "shared", "not_in_a_package")
            for row in statement[part]
            if row.get(kind) is not None
        ]
        if total is None:
            if shown:
                raise CostPackageError(f"{kind} is shown and the scenario states none")
        elif abs(fsum(shown) - total) > _CENT:
            raise CostPackageError(
                f"the packages show {fsum(shown):,.2f} of {kind} and the scenario "
                f"holds {total:,.2f}"
            )


__all__ = [
    "CAPEX",
    "LABEL",
    "NOT_IN_PLANT",
    "NOT_STATED",
    "ONE",
    "OPEX",
    "SCHEMA",
    "SHARED",
    "cost_package_statement",
]
