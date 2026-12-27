"""Use supplied cost package registers in any scenario's run (#2226, #2698 item 13).

A run whose questionnaire record names cost registers may opt in to them. Each register
says which of the scenario's own cost lines it replaces and by how much, so a supplied
price always takes the place of an existing figure and is never added on top of it. The
repriced copy of the scenario is then evaluated beside the scenario as committed.

Nothing here changes the run's own results. Every figure stays ``finance_eligible: false``
until the owner has approved the exact repriced schedule, and a declared SHA-256 shows
only that the file is the one named, not that its prices are genuine (#2679).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from math import isclose, isfinite
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Sequence

import yaml

from analytics.contracts.ann_c_cost import AnnCCostLine, CostStatus, Incoterm, Ledger
from analytics.contracts.ann_c_intake_register_bytes import IntakeRegisterByteError
from analytics.contracts.ann_c_real_register_producer import (
    ADMITTED_REGISTER_SCHEMA,
    AdmittedRegisterPackage,
    RealRegisterProducerError,
    build_admitted_register,
    read_register_payloads,
)
from analytics.run_manifest import config_sha256

ROOT = Path(__file__).resolve().parents[1]
PACKAGES_PATH = ROOT / "config" / "run_intake" / "cost_packages.yaml"
PACKAGES_SCHEMA = "dutchbay.cost_packages.v1"
REGISTER_SCHEMA = "dutchbay.cost_package_register.v1"
RESULT_SCHEMA = "dutchbay.cost_package_result.v1"

SUPPLIED = "supplied"
HELD = "held"
PLACEHOLDER = "synthetic placeholder"

SUPPLIED_LABEL = "Supplied register, not authenticated"
HELD_LABEL = "Supplied register, held: the scenario's own figure is still used"
PLACEHOLDER_LABEL = (
    "Placeholder: no register supplied, the scenario's own figure is used"
)
NOT_OPENED = "Not opened: this run did not set cost_packages.use_registers."
RESULT_LABEL = (
    "Repriced with supplied cost registers that are not authenticated. Not approved by "
    "the owner and not for lending or investment decisions. The run's own results do "
    "not use these prices."
)
#: The results shown before and after repricing.
METRICS = (
    "project_irr",
    "equity_irr",
    "project_npv",
    "min_dscr",
    "avg_dscr",
    "llcr",
    "max_debt_usd",
)

_REGISTER_KEYS = frozenset(
    {
        "schema",
        "package",
        "scenario",
        "owner",
        "valid_until",
        "replaces",
        "expected_coverage",
        "lines",
    }
)
_PACKAGES_KEYS = frozenset(
    {"schema", "template_dir", "scenario_lines", "technology_lines", "packages"}
)
_CENT_USD = 0.01  # arch01: one US cent, the smallest amount a cost line can hold
_CAPEX_TOTAL = "capex.usd_total"
_OPEX_TOTAL = "opex.usd_per_year"
_CAPEX_LEDGERS = frozenset({Ledger.PHYSICAL_CAPEX, Ledger.STATUTORY})


class CostPackageError(ValueError):
    """A supplied cost register cannot be used; the message names the package."""


@dataclass(frozen=True, slots=True)
class CostPackage:
    """One of the 15 packages, as declared in ``cost_packages.yaml``."""

    number: int
    name: str
    field: str | None
    ledgers: tuple[Ledger, ...]
    replaces: tuple[str, ...]
    held_because: str | None
    #: Delivery terms whose price already covers this package.
    included_in: frozenset[Incoterm]

    @property
    def title(self) -> str:
        """The package's name with its number, as used in every message."""
        return f"cost package {self.number} ({self.name})"


@dataclass(frozen=True, slots=True)
class Replacement:
    """An amount of one scenario cost line that a register takes the place of."""

    line: str
    amount_usd: float


@dataclass(frozen=True, slots=True)
class SuppliedRegister:
    """One checked register, bound to its package, scenario and owner."""

    package: CostPackage
    owner: str
    valid_until: date
    replaces: tuple[Replacement, ...]
    admitted: AdmittedRegisterPackage

    @property
    def held_because(self) -> str | None:
        """Why the register is not priced, or ``None`` when it is."""
        if self.package.held_because is not None:
            return self.package.held_because
        held = self.admitted.receipt.held_line_ids
        if held:
            return f"These lines have no price yet: {', '.join(held)}."
        return None


def _exact_keys(raw: Any, keys: frozenset[str], where: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) != keys:
        found = sorted(map(str, raw)) if isinstance(raw, Mapping) else type(raw)
        raise CostPackageError(
            f"{where}: expected exactly {sorted(keys)}, found {found}"
        )
    return raw


@lru_cache(maxsize=1)
def load_cost_packages() -> tuple[CostPackage, ...]:
    """Read and check the committed list of 15 packages."""
    raw = yaml.safe_load(PACKAGES_PATH.read_text(encoding="utf-8"))
    _exact_keys(raw, _PACKAGES_KEYS, "cost packages")
    if raw["schema"] != PACKAGES_SCHEMA:
        raise CostPackageError(f"cost packages: schema must be {PACKAGES_SCHEMA!r}")
    base = frozenset({"number", "name", "field", "ledgers", "replaces"})
    out = []
    for row in raw["packages"]:
        priced = bool(row["replaces"])
        keys = base if priced else base | {"held_because"}
        delivered = "included_in" in row
        _exact_keys(row, keys | {"included_in"} if delivered else keys, "cost package")
        out.append(
            CostPackage(
                number=row["number"],
                name=row["name"],
                field=row["field"],
                ledgers=tuple(Ledger(x) for x in row["ledgers"]),
                replaces=tuple(row["replaces"]),
                held_because=None if priced else row["held_because"].strip(),
                included_in=frozenset(
                    Incoterm(x) for x in (row["included_in"] if delivered else ())
                ),
            )
        )
    if [p.number for p in out] != list(range(1, len(out) + 1)):
        raise CostPackageError("cost packages must be numbered from 1 without a gap")
    fields = [p.field for p in out if p.field is not None]
    if len(fields) != len(set(fields)):
        raise CostPackageError("a question belongs to more than one cost package")
    return tuple(out)


def package_for_field(field_id: str) -> CostPackage | None:
    """The package a questionnaire question belongs to, or ``None``."""
    return next((p for p in load_cost_packages() if p.field == field_id), None)


def template_path(package: CostPackage) -> Path | None:
    """The blank register for a package, or ``None`` when it needs none."""
    if package.field is None:
        return None
    raw = yaml.safe_load(PACKAGES_PATH.read_text(encoding="utf-8"))
    stem = package.field.rsplit(".", 1)[-1]
    return ROOT / str(raw["template_dir"]) / f"{package.number:02d}_{stem}.yaml"


def _text(raw: Any, where: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip():
        raise CostPackageError(f"{where} must be filled in")
    return raw


def _replacements(raw: Any, where: str) -> tuple[Replacement, ...]:
    if not isinstance(raw, list):
        raise CostPackageError(f"{where}: replaces must be a list")
    out: list[Replacement] = []
    for row in raw:
        _exact_keys(row, frozenset({"line", "amount_usd"}), f"{where}: replaces")
        amount = row["amount_usd"]
        if (
            isinstance(amount, bool)
            or not isinstance(amount, (int, float))
            or not isfinite(amount)
            or amount <= 0
        ):
            raise CostPackageError(
                f"{where}: replaces.amount_usd must be a positive number"
            )
        line = _text(row["line"], f"{where}: replaces.line")
        if line in (r.line for r in out):
            raise CostPackageError(f"{where}: {line} is replaced twice")
        out.append(Replacement(line, float(amount)))
    return tuple(out)


def _check_lines(reg: SuppliedRegister, checked_on: date) -> None:
    where = reg.package.title
    has_opex = has_capex = False
    years: set[int] = set()
    for line in reg.admitted.register.lines:
        if line.package != reg.package.number:
            raise CostPackageError(
                f"{where}: line {line.line_id} says it belongs to package {line.package}"
            )
        if line.ledger not in reg.package.ledgers:
            allowed = ", ".join(x.value for x in reg.package.ledgers)
            raise CostPackageError(
                f"{where}: line {line.line_id} uses ledger {line.ledger.value}; "
                f"this package allows {allowed}"
            )
        for name, day in (
            ("price_vintage_date", line.price_vintage_date),
            ("evidence_source_date", line.evidence.source_date),
        ):
            if day is not None and day > checked_on:
                raise CostPackageError(
                    f"{where}: line {line.line_id} has a {name} in the future"
                )
        if line.ledger is Ledger.PHYSICAL_OPEX:
            has_opex = True
            years.add(line.event_year)
        elif line.ledger in _CAPEX_LEDGERS:
            has_capex = True
        if reg.held_because is None and reg.owner not in dict(line.owner_allocations):
            raise CostPackageError(
                f"{where}: line {line.line_id} gives no share to owner {reg.owner!r}"
            )
    if len(years) > 1:
        raise CostPackageError(
            f"{where}: running costs must be one year's cost; the register has "
            f"{sorted(years)}"
        )
    if reg.held_because is not None:
        return
    wanted = {k for k, on in (("capex", has_capex), ("opex", has_opex)) if on}
    given = {_kind(r.line, where) for r in reg.replaces}
    if given != wanted:
        raise CostPackageError(
            f"{where}: the register prices {' and '.join(sorted(wanted))}, so it must "
            "name the scenario cost it replaces for each, and nothing else"
        )


def _kind(line: str, where: str) -> str:
    if line.startswith("opex."):
        return "opex"
    if line.startswith(("capex.", "generation.technologies.")):
        return "capex"
    raise CostPackageError(f"{where}: {line} is not a cost line of a scenario")


def _check_not_counted_twice(registers: Sequence[SuppliedRegister]) -> None:
    seen: dict[tuple[Any, ...], CostPackage] = {}
    for reg in registers:
        for line in reg.admitted.register.lines:
            keys: list[tuple[Any, ...]] = [
                ("line", line.line_id),
                (
                    "event",
                    line.physical_asset_id,
                    line.component_id,
                    line.event_id,
                    line.event_year,
                ),
            ]
            keys += [
                ("coverage", line.physical_asset_id, line.event_year, c)
                for c in line.coverage_ids
            ]
            for key in keys:
                other = seen.setdefault(key, reg.package)
                if other is not reg.package:
                    raise CostPackageError(
                        f"{reg.package.title} and {other.title} both count "
                        f"{line.line_id}; a cost may be in one register only"
                    )


def _check_not_in_a_delivered_price(registers: Sequence[SuppliedRegister]) -> None:
    """Refuse a charge or transport cost that another line's delivered price includes.

    A duty-paid price covers import charges, and a delivered one covers transport. The two
    may stand side by side only when the delivered line names the other line in its
    ``exclusions``. Asset names are free text, so they do not decide this.
    """
    lines = [(reg, x) for reg in registers for x in reg.admitted.register.lines]
    for reg, line in lines:
        for other, price in lines:
            if (
                price.incoterm in reg.package.included_in
                and other.package is not reg.package
                and line.line_id not in price.exclusions
            ):
                raise CostPackageError(
                    f"{other.package.title}: line {price.line_id} is quoted "
                    f"{price.incoterm.value}, which already includes what "
                    f"{reg.package.title} counts in line {line.line_id}; if the price "
                    f"leaves it out, add {line.line_id} to that line's exclusions"
                )


def load_supplied_registers(
    record: Mapping[str, Any], scenario_file: str, *, checked_on: date
) -> tuple[SuppliedRegister, ...]:
    """Read and check every register the run's questionnaire record names.

    Call it only for a run that set ``cost_packages.use_registers``.

    Args:
        record: The verified questionnaire record.
        scenario_file: File name of the scenario being run.
        checked_on: The day the prices must still be valid.

    Raises:
        CostPackageError: A register is incomplete, changed, expired, made for another
            scenario, or counts a cost that another register already counts.
    """
    try:
        payloads = read_register_payloads(record)
    except (IntakeRegisterByteError, RealRegisterProducerError) as exc:
        raise CostPackageError(_named(str(exc))) from exc
    out: list[SuppliedRegister] = []
    for item in payloads:
        package = package_for_field(item.field_id)
        if package is None:
            continue
        where = package.title
        raw = _exact_keys(item.payload, _REGISTER_KEYS, where)
        if raw["schema"] != REGISTER_SCHEMA:
            raise CostPackageError(f"{where}: schema must be {REGISTER_SCHEMA!r}")
        if raw["package"] != package.number:
            raise CostPackageError(
                f"{where}: the register is for package {raw['package']}"
            )
        if raw["scenario"] != scenario_file:
            raise CostPackageError(
                f"{where}: the register is for scenario {raw['scenario']!r}, "
                f"not {scenario_file!r}"
            )
        try:
            valid_until = date.fromisoformat(str(raw["valid_until"]))
        except ValueError as exc:
            raise CostPackageError(
                f"{where}: valid_until must be a date, YYYY-MM-DD"
            ) from exc
        if valid_until < checked_on:
            raise CostPackageError(f"{where}: the prices expired on {valid_until}")
        try:
            admitted = build_admitted_register(
                {
                    "schema": ADMITTED_REGISTER_SCHEMA,
                    "expected_coverage": raw["expected_coverage"],
                    "lines": raw["lines"],
                },
                field_id=item.field_id,
                verified_source_sha256=item.verified_sha256,
            )
        except (RealRegisterProducerError, TypeError) as exc:
            raise CostPackageError(f"{where}: {exc}") from exc
        reg = SuppliedRegister(
            package=package,
            owner=_text(raw["owner"], f"{where}: owner"),
            valid_until=valid_until,
            replaces=_replacements(raw["replaces"], where),
            admitted=admitted,
        )
        _check_lines(reg, checked_on)
        out.append(reg)
    _check_not_counted_twice(out)
    _check_not_in_a_delivered_price(out)
    return tuple(out)


def _named(message: str) -> str:
    """Put the package's name in front of a message that gives only its question."""
    for package in load_cost_packages():
        if package.field is not None and package.field in message:
            return f"{package.title}: {message}"
    return message


def _number(raw: Any, where: str) -> float:
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not isfinite(raw)
        or raw < 0
    ):
        raise CostPackageError(f"the scenario's {where} is not an amount in US dollars")
    return float(raw)


def _numeric_lines(block: Any) -> dict[str, float]:
    if not isinstance(block, Mapping):
        return {}
    return {
        str(k): float(v)
        for k, v in block.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


class _CostLines:
    """The scenario's replaceable cost lines, and how to write a new amount to each."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.amounts: dict[str, float] = {}
        self._write: dict[str, Callable[[float], None]] = {}
        capex, opex = config.get("capex"), config.get("opex")
        self.capex: dict[str, Any] = capex if isinstance(capex, dict) else {}
        self.opex: dict[str, Any] = opex if isinstance(opex, dict) else {}
        generation = config.get("generation")
        techs = generation.get("technologies") if isinstance(generation, dict) else None
        self.techs = {
            str(k): v
            for k, v in (techs.items() if isinstance(techs, dict) else ())
            if isinstance(v, dict) and "capex_usd" in v
        }
        self._add_capex()
        self._add_opex()

    def _add(self, name: str, block: dict[str, Any], key: str) -> None:
        self.amounts[name] = _number(block[key], name)
        self._write[name] = lambda value: block.__setitem__(key, value)

    def _add_capex(self) -> None:
        if "usd_total" not in self.capex:
            return
        breakdown = self.capex.get("breakdown")
        if len(self.techs) > 1:
            for name, block in self.techs.items():
                self._add(
                    f"generation.technologies.{name}.capex_usd", block, "capex_usd"
                )
        elif isinstance(breakdown, dict) and _numeric_lines(breakdown):
            for key in _numeric_lines(breakdown):
                self._add(f"capex.breakdown.{key}", breakdown, key)
        else:
            self._add(_CAPEX_TOTAL, self.capex, "usd_total")

    def _add_opex(self) -> None:
        if "usd_per_year" not in self.opex:
            return
        split = self.opex.get("currency_split")
        parts = split.get("components") if isinstance(split, dict) else None
        breakdown = self.opex.get("breakdown")
        lines = _numeric_lines(breakdown)
        total = _number(self.opex["usd_per_year"], _OPEX_TOTAL)
        if isinstance(parts, list) and parts:
            for part in parts:
                if "usd_per_year" in part:
                    self._add(
                        f"opex.currency_split.components.{part['name']}",
                        part,
                        "usd_per_year",
                    )
        elif (
            isinstance(breakdown, dict)
            and lines
            and isclose(
                sum(lines.values()), total, abs_tol=1.0
            )  # arch01: whole dollars
        ):
            for key in lines:
                self._add(f"opex.breakdown.{key}", breakdown, key)
        else:
            self._add(_OPEX_TOTAL, self.opex, "usd_per_year")

    def write(self, name: str, value: float) -> None:
        self.amounts[name] = value
        self._write[name](value)


def scenario_cost_lines(config: Mapping[str, Any]) -> dict[str, float]:
    """The scenario's own cost lines in US dollars, by their place in the scenario."""
    return dict(_CostLines(deepcopy(dict(config))).amounts)


def stated_capex_usd(config: Mapping[str, Any]) -> float:
    """The capital cost the model reads, in the prices the scenario states it in."""
    return _capex_in_stated_prices(config)


def _refuse_mixed_bases(
    config: Mapping[str, Any], reg: SuppliedRegister, line: AnnCCostLine
) -> None:
    """Refuse a price that the scenario's own rules would count or move twice."""
    where = f"{reg.package.title}: line {line.line_id}"
    is_opex = line.ledger is Ledger.PHYSICAL_OPEX
    block = config.get("opex" if is_opex else "capex")
    block = block if isinstance(block, Mapping) else {}
    if is_opex:
        year = block.get("price_year")
    else:
        basis = block.get("price_basis")
        year = basis.get("price_year") if isinstance(basis, Mapping) else None
        if year is None:
            year = block.get("cost_basis_year")
    vintage = line.price_vintage_date
    if year is not None and vintage is not None and vintage.year != int(year):
        raise CostPackageError(
            f"{where} is priced in {vintage.year}, but the scenario's costs are in {year} "
            "prices and are escalated from there; restate the price for that year"
        )
    if not is_opex and config.get("taxes_indirect"):
        if line.ledger is Ledger.STATUTORY or line.incoterm is Incoterm.DDP:
            raise CostPackageError(
                f"{where} includes import charges, but the scenario adds them itself "
                "(taxes_indirect); give the price before those charges"
            )


def _supplied_usd(
    config: Mapping[str, Any], reg: SuppliedRegister
) -> dict[str, dict[str, float]]:
    """The owner's share of a register, in US dollars, by cost kind and currency."""
    fx = config.get("fx")
    rate = fx.get("start_lkr_per_usd") if isinstance(fx, Mapping) else None
    out: dict[str, dict[str, float]] = {}
    for line in reg.admitted.register.lines:
        if (
            line.status is not CostStatus.ADMITTED_REGISTER
            or line.amount_native is None
        ):
            continue
        _refuse_mixed_bases(config, reg, line)
        native = float(line.amount_native * dict(line.owner_allocations)[reg.owner])
        if line.currency == "USD":
            usd = native
        elif (
            line.currency == "LKR"
            and isinstance(rate, (int, float))
            and not isinstance(rate, bool)
            and isfinite(float(rate))
            and float(rate) > 0
        ):
            usd = native / float(rate)
        else:
            raise CostPackageError(
                f"{reg.package.title}: line {line.line_id} is in {line.currency}; the "
                "scenario has an exchange rate for LKR and USD only"
            )
        kind = "opex" if line.ledger is Ledger.PHYSICAL_OPEX else "capex"
        bucket = out.setdefault(kind, {"USD": 0.0, "LKR": 0.0})
        bucket[str(line.currency)] += usd
    return out


def _reprice_opex_currency(
    opex: dict[str, Any], line: str, kept: float, supplied: Mapping[str, float]
) -> None:
    """Keep the US dollar share of running costs true to the supplied currencies."""
    split = opex.get("currency_split")
    if not isinstance(split, dict):
        return
    target = split
    total_kept = kept
    prefix = "opex.currency_split.components."
    if line.startswith(prefix):
        name = line[len(prefix) :]
        target = next(p for p in split["components"] if p["name"] == name)
    elif "usd_share" not in split:
        return
    else:
        total_kept = float(opex["usd_per_year"]) - sum(supplied.values())
    total = total_kept + sum(supplied.values())
    if total > 0:
        share = float(target["usd_share"])
        target["usd_share"] = (total_kept * share + supplied["USD"]) / total


def _capex_in_stated_prices(config: Mapping[str, Any]) -> float:
    """The model's own reading of the capital cost, before any escalation to payment."""
    from finance.debt_v14 import _extract_capex_base_usd

    copy = deepcopy(dict(config))
    if isinstance(copy.get("capex"), dict):
        copy["capex"].pop("price_basis", None)
    return float(_extract_capex_base_usd(copy))


def reprice_config(
    config: Mapping[str, Any], registers: Sequence[SuppliedRegister]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return a copy of the scenario with the replaced cost lines repriced.

    Args:
        config: The scenario as run. It is not changed.
        registers: Checked registers; the held ones change nothing.

    Returns:
        The repriced copy, and one row for each replaced line.

    Raises:
        CostPackageError: A register names a line the scenario does not have, or
            together the registers replace more than the line holds.
    """
    out = deepcopy(dict(config))
    lines = _CostLines(out)
    priced = [r for r in registers if r.held_because is None]
    if priced and "input" in lines.capex:
        raise CostPackageError(
            f"{priced[0].package.title}: the scenario declares one native-currency "
            "capital cost (capex.input), which has no line to replace"
        )
    committed = dict(lines.amounts)
    old = {
        "capex": float(lines.capex.get("usd_total") or 0.0),
        "opex": float(lines.opex.get("usd_per_year") or 0.0),
    }
    change = {"capex": 0.0, "opex": 0.0}
    left = dict(committed)
    rows: list[dict[str, Any]] = []
    for reg in priced:
        where = reg.package.title
        supplied = _supplied_usd(out, reg)
        for kind, amounts in supplied.items():
            targets = [r for r in reg.replaces if _kind(r.line, where) == kind]
            replaced = sum(r.amount_usd for r in targets)
            for target in targets:
                name = target.line
                if name not in committed:
                    options = [x for x in committed if _kind(x, where) == kind]
                    raise CostPackageError(
                        f"{where}: the scenario has no cost line {name}; it has "
                        f"{', '.join(options) or 'none'}"
                    )
                if target.amount_usd > left[name] + _CENT_USD:
                    raise CostPackageError(
                        f"{where}: {name} has {left[name]:,.2f} US dollars left to "
                        f"replace, not {target.amount_usd:,.2f}"
                    )
                left[name] = max(0.0, left[name] - target.amount_usd)
                part = {c: v * target.amount_usd / replaced for c, v in amounts.items()}
                kept = max(0.0, lines.amounts[name] - target.amount_usd)
                after = kept + sum(part.values())
                before = lines.amounts[name]
                lines.write(name, after)
                change[kind] += after - before
                if kind == "opex":
                    if name != _OPEX_TOTAL:
                        lines.opex["usd_per_year"] = old["opex"] + change["opex"]
                    _reprice_opex_currency(lines.opex, name, kept, part)
                rows.append(
                    {
                        "package": reg.package.number,
                        "line": name,
                        "scenario_usd": committed[name],
                        "replaced_usd": target.amount_usd,
                        "supplied_usd": sum(part.values()),
                        "line_after_usd": after,
                    }
                )
    _carry_totals(lines, old, change)
    if rows:
        before_usd = _capex_in_stated_prices(config)
        after_usd = _capex_in_stated_prices(out)
        if abs(after_usd - before_usd - change["capex"]) > _CENT_USD:
            raise CostPackageError(
                "the scenario's capital cost does not follow its cost lines, so "
                f"{priced[0].package.title} cannot be repriced"
            )
    return out, rows


def _carry_totals(
    lines: _CostLines, old: Mapping[str, float], change: Mapping[str, float]
) -> None:
    """Move the totals, unit costs and funding schedule with the repriced lines."""
    for kind, block, total_key, unit_key in (
        ("capex", lines.capex, "usd_total", "capex_per_kw_usd"),
        ("opex", lines.opex, "usd_per_year", "opex_per_kw_yr_usd"),
    ):
        if not change[kind]:
            continue
        new = old[kind] + change[kind]
        if new <= 0:
            raise CostPackageError(f"the repriced {kind} is not above zero")
        block[total_key] = new
        has_unit = isinstance(block.get(unit_key), (int, float)) and not isinstance(
            block.get(unit_key), bool
        )
        terms = lines.config.get("Financing_Terms")
        schedule = (
            terms.get("construction_schedule") if isinstance(terms, dict) else None
        )
        needs_ratio = has_unit or (
            kind == "capex" and isinstance(terms, dict) and isinstance(schedule, list)
        )
        if needs_ratio and (not isfinite(old[kind]) or old[kind] <= 0.0):
            raise CostPackageError(
                f"cannot proportionally scale {kind} from non-positive base total ({old[kind]})"
            )
        if has_unit:
            block[unit_key] = block[unit_key] * new / old[kind]
        if kind == "opex":
            continue
        if len(lines.techs) == 1:
            tech = next(iter(lines.techs.values()))
            tech["capex_usd"] = _number(tech["capex_usd"], "capex_usd") + change[kind]
        if isinstance(terms, dict) and isinstance(schedule, list):
            terms["construction_schedule"] = [v * new / old[kind] for v in schedule]


def named_registers(record: Mapping[str, Any]) -> frozenset[str]:
    """The cost package questions that a record answers with a register file."""
    fields = {p.field for p in load_cost_packages() if p.field is not None}
    return frozenset(fields & set(record["summary"]["registers_pending_admission"]))


def package_table(
    registers: Sequence[SuppliedRegister], named: Collection[str] = ()
) -> list[dict[str, Any]]:
    """One row for each of the 15 packages: supplied, held or placeholder.

    ``named`` holds the questions answered with a register that this run did not open,
    because it did not opt in.
    """
    by_number = {r.package.number: r for r in registers}
    rows = []
    for package in load_cost_packages():
        row: dict[str, Any] = {
            "package": package.number,
            "name": package.name,
            "question": package.field,
        }
        reg = by_number.get(package.number)
        if reg is not None:
            reason = reg.held_because
            held = reason is not None
            row |= {
                "status": HELD if held else SUPPLIED,
                "label": HELD_LABEL if held else SUPPLIED_LABEL,
                "reason": reason,
                "register_sha256": reg.admitted.verified_source_sha256,
                "valid_until": reg.valid_until.isoformat(),
                "lines": len(reg.admitted.register.lines),
                "exclusions": sorted(
                    {x for y in reg.admitted.register.lines for x in y.exclusions}
                ),
            }
        elif package.field in named:
            row |= {"status": HELD, "label": HELD_LABEL, "reason": NOT_OPENED}
        else:
            reason = package.held_because if package.field is None else None
            row |= {"status": PLACEHOLDER, "label": PLACEHOLDER_LABEL, "reason": reason}
        rows.append(row)
    return rows


def _metrics(config: Mapping[str, Any]) -> dict[str, float | None]:
    from analytics.evaluation_v14 import evaluate_with_overrides

    result: Mapping[str, Any] = evaluate_with_overrides(
        raw_config=config, return_full_result=True
    )
    kpis = result["kpis"]
    out: dict[str, float | None] = {}
    for name in METRICS:
        value = kpis[name] if name in kpis else None
        if isinstance(value, (int, float)) and isfinite(value):
            out[name] = float(value)
        else:
            out[name] = None
    return out


def _summary(
    scenario_file: str, used: bool, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "scenario": scenario_file,
        "used": used,
        "packages": rows,
        "finance_eligible": False,
        "owner_approval": "not given",
    }


def unused_register_result(
    record: Mapping[str, Any], *, scenario_file: str
) -> dict[str, Any]:
    """Report the 15 packages of a run that did not opt in. No register is opened."""
    return _summary(scenario_file, False, package_table((), named_registers(record)))


def cost_package_result(
    config: Mapping[str, Any],
    registers: Sequence[SuppliedRegister],
    *,
    scenario_file: str,
) -> dict[str, Any]:
    """Report every package, and the results before and after repricing.

    The figures are advisory. They are never written to the run's own results.
    """
    out = _summary(scenario_file, True, package_table(registers))
    repriced, rows = reprice_config(config, registers)
    before = _metrics(config)
    after = _metrics(repriced) if rows else dict(before)
    out |= {
        "label": RESULT_LABEL,
        "replaced_lines": rows,
        "results": {
            name: {
                "scenario": before[name],
                "repriced": after[name],
                "change": _change(before[name], after[name]),
            }
            for name in METRICS
        },
        "scenario_config_sha256": config_sha256(config),
        "repriced_config_sha256": config_sha256(repriced),
    }
    return out


def _change(before: float | None, after: float | None) -> float | None:
    return None if before is None or after is None else after - before


__all__ = [
    "CostPackage",
    "CostPackageError",
    "REGISTER_SCHEMA",
    "SuppliedRegister",
    "cost_package_result",
    "load_cost_packages",
    "load_supplied_registers",
    "package_for_field",
    "package_table",
    "reprice_config",
    "template_path",
    "unused_register_result",
]
