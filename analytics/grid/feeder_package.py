"""Feeder data for any scenario: supplied items, labelled placeholders, one study (#1075).

A grid study needs nine items of connection data, listed in
``config/run_intake/feeder_items.yaml``. A person can supply them one at a time, in one
YAML package or several. Every item that nobody has supplied uses a placeholder sized to
the scenario's own plant, and says so.

A supplied package is refused by name when a value is missing, out of range or does not
fit the plant or the other items, or when a file does not match its SHA-256. Nothing here
fills in a value: placeholders come from the YAML file above.

The study is advisory. While any item is an estimate or a placeholder it carries the
synthetic input kind, which the main financial results refuse. When every item is real it
still carries no accepted evidence kind: a declared status or a matching SHA-256 shows
only what someone wrote, not that the utility accepted it (#2679). The reviewed evidence
package of :mod:`analytics.grid.qsts_evidence` stays the only way into those results.
"""

from __future__ import annotations

import json
import math
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field

from analytics.contracts_v14 import CurtailmentShareResult
from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    EvidenceDocumentError,
    document_source,
    parse_document,
    verify_document,
    verify_file,
)

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
ITEMS_PATH: Final = REPO_ROOT / "config/run_intake/feeder_items.yaml"
PACKAGE_SCHEMA: Final = "dutchbay.feeder_package.v1"
REAL: Final = "real"
ENGINEER_PREPARED: Final = "engineer_prepared"
ESTIMATED: Final = "estimated"
PLACEHOLDER: Final = "placeholder"
#: What an item can be. Only the first two let a study leave the placeholder class.
STATUSES: Final = (REAL, ENGINEER_PREPARED, ESTIMATED, PLACEHOLDER)
DOCUMENTED: Final = frozenset({REAL, ENGINEER_PREPARED})
#: Who says so, for every supplied item.
SOURCE_FIELDS: Final = (
    "organisation",
    "author",
    "document",
    "revision",
    "issue_date",
    "receipt_date",
    "custody",
    "authorisation",
    "usage_permission",
)
_SOURCE_DATES: Final = ("issue_date", "receipt_date")
CLASS_PLACEHOLDER: Final = "placeholder"
CLASS_SUPPLIED: Final = "supplied_not_authenticated"
_GENERATOR: Final = "feeder_package_plant"
_KW_PER_MW: Final = 1000.0


class FeederPackageError(ValueError):
    """The items file, a package or the scenario cannot give one consistent feeder."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class KvBound(_Model):
    """A voltage in the scenario, and the kV that it is compared with."""

    scenario: str
    kv: float


class Basis(_Model):
    """One way to set a placeholder. See the head of the items file."""

    value: str | int | float | None = None
    scenario: str | None = None
    item: str | None = None
    same_as: str | None = None
    times: float = 1.0  # arch01: identity of a multiplier, not a model value
    per_plant_mw: float | None = None
    per_unit_impedance: float | None = None
    full_load_currents: float | None = None
    profile: float | None = None
    constant_series: float | None = None
    when: Mapping[str, str] | None = None
    at_or_above_kv: KvBound | None = None

    def kind(self) -> str:
        """The one basis that is set."""
        found = [
            name
            for name in (
                "value",
                "scenario",
                "item",
                "same_as",
                "per_plant_mw",
                "per_unit_impedance",
                "full_load_currents",
                "profile",
                "constant_series",
            )
            if getattr(self, name) is not None
        ]
        if len(found) != 1:
            raise FeederPackageError(f"a placeholder needs one basis, got {found}")
        return found[0]


class ItemField(_Model):
    """One value that a supplied item must hold."""

    name: str
    label: str
    unit: str
    kind: Literal["text", "choice", "number", "series", "start", "timezone"]
    choices: tuple[str, ...] = ()
    above: float | None = None
    min: float | None = None
    max: float | None = None
    whole: bool = False
    placeholder: tuple[Basis, ...] = Field(min_length=1)


class Item(_Model):
    """One question of the questionnaire."""

    id: str
    label: str
    questions: tuple[str, ...]
    asks: str
    fields: tuple[ItemField, ...] = Field(min_length=1)


class FeederItems(_Model):
    """The whole items file."""

    schema_name: Literal["dutchbay.feeder_items.v1"] = Field(alias="schema")
    voltage_tolerance_fraction: float = Field(gt=0, lt=1)
    generation_tolerance_fraction: float = Field(ge=0, lt=1)
    placeholder_profile: tuple[float, ...] = Field(min_length=1)
    items: tuple[Item, ...] = Field(min_length=1)

    def item(self, item_id: str) -> Item:
        """The item with this id."""
        for item in self.items:
            if item.id == item_id:
                return item
        raise FeederPackageError(
            f"unknown feeder item {item_id!r}; expected one of "
            f"{[item.id for item in self.items]}"
        )


@dataclass(frozen=True, slots=True)
class PackageItem:
    """One item as the study uses it."""

    id: str
    status: str
    values: Mapping[str, Any]
    #: The basis of each placeholder value. Empty for a supplied item.
    basis: Mapping[str, str]
    source: Mapping[str, str] | None = None
    package_sha256: str | None = None
    evidence_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class FeederPackage:
    """All nine items for one scenario, checked against its plant and each other."""

    scenario: str
    plant_mw: float
    items: Mapping[str, PackageItem]

    def value(self, dotted: str) -> Any:
        """The value at ``item.field``."""
        item_id, _, name = dotted.partition(".")
        return self.items[item_id].values[name]

    @property
    def open_items(self) -> tuple[str, ...]:
        """Items that are still an estimate or a placeholder."""
        return tuple(i.id for i in self.items.values() if i.status not in DOCUMENTED)

    @property
    def classification(self) -> str:
        """``placeholder`` while any item is open."""
        return CLASS_PLACEHOLDER if self.open_items else CLASS_SUPPLIED


@lru_cache(maxsize=4)  # arch01: cache size, not a model value
def load_feeder_items(path: Path = ITEMS_PATH) -> FeederItems:
    """Read the items file and check that every reference in it exists."""
    items = FeederItems.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    known: set[str] = set()
    for item in items.items:
        for field in item.fields:
            dotted = f"{item.id}.{field.name}"
            if dotted in known:
                raise FeederPackageError(f"{dotted} is listed twice")
            if (field.kind == "choice") != bool(field.choices):
                raise FeederPackageError(f"{dotted}: only a choice lists choices")
            known.add(dotted)
    seen: set[str] = set()
    for item in items.items:
        for field in item.fields:
            for basis in field.placeholder:
                basis.kind()
                earlier = set(basis.when or ()) | (
                    {basis.same_as} if basis.same_as else set()
                )
                if not earlier <= seen or (basis.item and basis.item not in known):
                    raise FeederPackageError(
                        f"{item.id}.{field.name}: a placeholder refers to an unknown or "
                        "later field"
                    )
            seen.add(f"{item.id}.{field.name}")
    return items


def _scenario_value(config: Mapping[str, Any], dotted: str) -> Any:
    """The scenario's value at a dotted path, or ``None`` when it holds none."""
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _plant_mw(config: Mapping[str, Any]) -> float:
    """The plant's size, from the operating project or else from the ``epc`` block."""
    value = _scenario_value(config, "project.capacity_mw")
    if value is None:
        value = _scenario_value(config, "epc.plant_mw")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise FeederPackageError(
            "the feeder data need the plant's size: state a positive number in "
            "project.capacity_mw, or in epc.plant_mw for a scenario that only builds "
            "the plant"
        )
    return float(value)


def _number(where: str, field: ItemField, value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise FeederPackageError(f"{where} needs a number, got {value!r}")
    if field.whole and value != int(value):
        raise FeederPackageError(f"{where} needs a whole number, got {value!r}")
    if field.above is not None and value <= field.above:
        raise FeederPackageError(f"{where} must be above {field.above}")
    if field.min is not None and value < field.min:
        raise FeederPackageError(f"{where} is below its minimum {field.min}")
    if field.max is not None and value > field.max:
        raise FeederPackageError(f"{where} is above its maximum {field.max}")
    return float(value)


def _start(where: str, value: Any) -> str:
    if isinstance(value, str):
        try:
            if datetime.fromisoformat(value).utcoffset() is not None:
                return value
        except ValueError:
            pass
    raise FeederPackageError(
        f"{where} needs a quoted date and time with its UTC offset, got {value!r}"
    )


def _check_field(where: str, field: ItemField, value: Any) -> Any:
    """Return one value checked for its kind, or refuse it by name."""
    if field.kind == "number":
        return _number(where, field, value)
    if field.kind == "series":
        if not isinstance(value, (list, tuple)) or not value:
            raise FeederPackageError(f"{where} needs a list with one number per step")
        return tuple(
            _number(f"{where}[{n}]", field, step) for n, step in enumerate(value)
        )
    if field.kind == "start":
        return _start(where, value)
    if not isinstance(value, str) or not value.strip():
        raise FeederPackageError(f"{where} needs text, got {value!r}")
    if field.kind == "choice" and value not in field.choices:
        raise FeederPackageError(f"{where} must be one of {list(field.choices)}")
    if field.kind == "timezone":
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise FeederPackageError(f"{where}: unknown time zone {value!r}") from exc
    return value.strip()


class _UniqueLoader(yaml.SafeLoader):
    """Refuses a key that is written twice."""


def _unique_mapping(loader: _UniqueLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in out:
            raise FeederPackageError(f"the package lists {key!r} twice")
        out[key] = loader.construct_object(value_node, deep=True)
    return out


_UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


def _read_yaml(where: str, path: Path, sha256: str) -> Any:
    """Read a file once, and check those same bytes against its SHA-256."""
    try:
        raw = verify_file(where, path, sha256, repo_root=REPO_ROOT)
        # _UniqueLoader is a SafeLoader, so this builds plain values only.
        return yaml.load(raw, Loader=_UniqueLoader)  # nosec B506
    except EvidenceDocumentError as exc:
        raise FeederPackageError(str(exc)) from exc
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise FeederPackageError(f"{where}: the file is not usable YAML") from exc


def _exact_keys(where: str, raw: Any, keys: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise FeederPackageError(f"{where} must be a mapping")
    if set(raw) != set(keys):
        raise FeederPackageError(
            f"{where} has missing={sorted(set(keys) - set(raw))} "
            f"unknown={sorted(str(key) for key in set(raw) - set(keys))}"
        )
    return raw


def _file_reference(where: str, raw: Any) -> tuple[Path, str]:
    """A file's path and SHA-256, as text."""
    entry = _exact_keys(where, raw, ("path", "sha256"))
    path, sha256 = entry["path"], entry["sha256"]
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise FeederPackageError(f"{where}: path must be absolute")
    if not isinstance(sha256, str):
        raise FeederPackageError(f"{where}: sha256 must be text")
    return Path(path), sha256


def _source(where: str, raw: Any) -> dict[str, str]:
    source = _exact_keys(f"{where}.source", raw, SOURCE_FIELDS)
    out = {}
    for name in SOURCE_FIELDS:
        value = source[name]
        if name in _SOURCE_DATES:
            value = value.isoformat() if isinstance(value, date) else value
            try:
                date.fromisoformat(value)
            except (TypeError, ValueError) as exc:
                raise FeederPackageError(
                    f"{where}.source.{name} needs a YYYY-MM-DD date"
                ) from exc
        if not isinstance(value, str) or not value.strip():
            raise FeederPackageError(f"{where}.source.{name} needs text")
        out[name] = value.strip()
    return out


def _supplied_item(
    where: str, item: Item, raw: Any, package_sha256: str
) -> PackageItem:
    """Check one item of a supplied package. Every field is required."""
    if not isinstance(raw, Mapping) or ("values" in raw) == ("values_file" in raw):
        raise FeederPackageError(f"{where} needs either values or values_file")
    held = "values" if "values" in raw else "values_file"
    entry = _exact_keys(where, raw, ("status", held, "source", "evidence"))
    status = entry["status"]
    if status not in STATUSES:
        raise FeederPackageError(f"{where}.status must be one of {list(STATUSES)}")
    values = entry[held]
    if held == "values_file":
        values = _read_yaml(
            f"{where}.values_file", *_file_reference(f"{where}.values_file", values)
        )
    values = _exact_keys(f"{where}.values", values, [f.name for f in item.fields])
    evidence_sha256 = None
    if entry["evidence"] is not None:
        path, evidence_sha256 = _file_reference(f"{where}.evidence", entry["evidence"])
        try:
            verify_file(f"{where}.evidence", path, evidence_sha256, repo_root=REPO_ROOT)
        except EvidenceDocumentError as exc:
            raise FeederPackageError(str(exc)) from exc
    elif status in DOCUMENTED:
        raise FeederPackageError(
            f"{where}: status {status!r} needs the source document in evidence"
        )
    return PackageItem(
        id=item.id,
        status=status,
        values={
            f.name: _check_field(f"{where}.{f.name}", f, values[f.name])
            for f in item.fields
        },
        basis={},
        source=_source(where, entry["source"]),
        package_sha256=package_sha256,
        evidence_sha256=evidence_sha256,
    )


def read_package(path: Path, sha256: str, *, scenario: str) -> dict[str, PackageItem]:
    """The items that one package file supplies for this scenario.

    The file names the scenarios that it describes, so that the data of one plant is never
    used for another.
    """
    items = load_feeder_items()
    where = f"feeder package {path.name}"
    raw = _exact_keys(
        where, _read_yaml(where, path, sha256), ("schema", "scenarios", "items")
    )
    if raw["schema"] != PACKAGE_SCHEMA:
        raise FeederPackageError(f"{where}: schema must be {PACKAGE_SCHEMA!r}")
    scenarios, supplied = raw["scenarios"], raw["items"]
    if not isinstance(scenarios, list) or scenario not in scenarios:
        raise FeederPackageError(
            f"{where} is for {scenarios!r}, not for the scenario {scenario!r}"
        )
    if not isinstance(supplied, Mapping) or not supplied:
        raise FeederPackageError(f"{where} supplies no item")
    return {
        str(item_id): _supplied_item(
            f"{where}: {item_id}", items.item(str(item_id)), entry, sha256
        )
        for item_id, entry in supplied.items()
    }


def _applies(
    basis: Basis,
    config: Mapping[str, Any],
    supplied: Mapping[str, PackageItem],
    known: Mapping[str, Any],
) -> bool:
    if basis.when is not None and any(known[k] != v for k, v in basis.when.items()):
        return False
    bound = basis.at_or_above_kv
    if bound is not None:
        kv = _scenario_value(config, bound.scenario)
        if kv is None:
            return False
        if isinstance(kv, bool) or not isinstance(kv, (int, float)):
            raise FeederPackageError(f"{bound.scenario} needs a number, got {kv!r}")
        if kv < bound.kv:
            return False
    if basis.item is not None:
        return basis.item.partition(".")[0] in supplied
    if basis.scenario is not None:
        return _scenario_value(config, basis.scenario) is not None
    return True


def _placeholder_value(
    basis: Basis,
    items: FeederItems,
    config: Mapping[str, Any],
    supplied: Mapping[str, PackageItem],
    known: Mapping[str, Any],
) -> tuple[Any, str]:
    """The value of one placeholder basis, and the words that explain it."""
    plant_mw = _plant_mw(config)
    kind = basis.kind()
    if basis.value is not None:
        return basis.value, "made up"
    if basis.scenario is not None:
        return _scenario_value(config, basis.scenario), f"scenario: {basis.scenario}"
    if basis.item is not None:
        item_id, _, name = basis.item.partition(".")
        return supplied[item_id].values[name], f"supplied item: {basis.item}"
    if basis.same_as is not None:
        value = known[basis.same_as]
        if basis.times == 1.0:
            return value, f"same as {basis.same_as}"
        return value * basis.times, f"{basis.times:g} times {basis.same_as}"
    if basis.per_plant_mw is not None:
        return basis.per_plant_mw * plant_mw, f"{basis.per_plant_mw:g} per plant MW"
    if basis.profile is not None:
        return (
            [basis.profile * plant_mw * share for share in items.placeholder_profile],
            "made-up day, sized to the plant",
        )
    if basis.constant_series is not None:
        steps = len(known["time_series.generation_mw"])
        return [basis.constant_series] * steps, f"{basis.constant_series:g} throughout"
    side = "grid_kv" if known["topology.line_side"] == "grid" else "plant_kv"
    kv = known[f"topology.{side}"]
    if basis.per_unit_impedance is not None:
        return (
            basis.per_unit_impedance * kv**2 / plant_mw,
            f"{basis.per_unit_impedance:g} per unit on the plant's base",
        )
    if basis.full_load_currents is not None:
        amps = plant_mw * _KW_PER_MW / (math.sqrt(3.0) * kv)
        return (
            basis.full_load_currents * amps,
            f"{basis.full_load_currents:g} times the plant's full-load current",
        )
    raise FeederPackageError(f"unknown placeholder basis {kind!r}")


def _placeholder_item(
    item: Item,
    items: FeederItems,
    config: Mapping[str, Any],
    supplied: Mapping[str, PackageItem],
    known: dict[str, Any],
) -> PackageItem:
    values: dict[str, Any] = {}
    reasons: dict[str, str] = {}
    for field in item.fields:
        where = f"{item.id}.{field.name}"
        for basis in field.placeholder:
            if _applies(basis, config, supplied, known):
                raw, reason = _placeholder_value(basis, items, config, supplied, known)
                break
        else:
            raise FeederPackageError(f"{where}: no placeholder fits this scenario")
        values[field.name] = _check_field(f"placeholder {where}", field, raw)
        reasons[field.name] = reason
        known[where] = values[field.name]
    return PackageItem(item.id, PLACEHOLDER, values, reasons)


def _check_consistent(package: FeederPackage, items: FeederItems) -> None:
    """Refuse items that cannot describe one feeder for this plant."""
    get = package.value
    tolerance = items.voltage_tolerance_fraction
    for one, other in (
        ("transformer.grid_kv", "topology.grid_kv"),
        ("source_equivalent.nominal_kv", "topology.grid_kv"),
        ("transformer.plant_kv", "topology.plant_kv"),
    ):
        if abs(get(one) - get(other)) > tolerance * get(other):
            raise FeederPackageError(
                f"{one} is {get(one):g} kV, but {other} is {get(other):g} kV"
            )
    if get("line.emergency_amps") < get("line.normal_amps"):
        raise FeederPackageError("line.emergency_amps is below line.normal_amps")
    by_impedance = get("transformer.earthing") == "impedance"
    ohms = get("transformer.earthing_r_ohm") + get("transformer.earthing_x_ohm")
    if by_impedance != (ohms > 0):
        raise FeederPackageError(
            "transformer.earthing_r_ohm and earthing_x_ohm are above 0 only when "
            "transformer.earthing is 'impedance'"
        )
    if get("time_series.voltage_min_pu") >= get("time_series.voltage_max_pu"):
        raise FeederPackageError(
            "time_series.voltage_min_pu must be below time_series.voltage_max_pu"
        )
    start = datetime.fromisoformat(get("time_series.start"))
    zone = ZoneInfo(get("time_series.timezone"))
    if start.replace(tzinfo=zone).utcoffset() != start.utcoffset():
        raise FeederPackageError(
            "time_series.start has a UTC offset that time_series.timezone never gives "
            "on that date"
        )
    generation = get("time_series.generation_mw")
    limit = package.plant_mw * (1.0 + items.generation_tolerance_fraction)
    if max(generation) > limit:
        raise FeederPackageError(
            f"time_series.generation_mw reaches {max(generation):g} MW, but the "
            f"scenario's plant is {package.plant_mw:g} MW"
        )
    for name in ("time_series.load_mw", "dispatch_schedule.instructed_mw"):
        if len(get(name)) != len(generation):
            raise FeederPackageError(
                f"{name} has {len(get(name))} time steps, but time_series.generation_mw "
                f"has {len(generation)}. Supply both for the same period"
            )
    if get("time_series.missing_steps") > len(generation):
        raise FeederPackageError(
            "time_series.missing_steps is more than the number of time steps"
        )
    export = get("export_limit.export_limit_mw")
    for step, (made, ordered) in enumerate(
        zip(generation, get("dispatch_schedule.instructed_mw"), strict=True)
    ):
        if ordered > min(made, export):
            raise FeederPackageError(
                f"dispatch_schedule.instructed_mw[{step}] is {ordered:g} MW, more than "
                "the plant could export at that time step"
            )


def build_feeder_package(
    config: Mapping[str, Any],
    *,
    scenario: str,
    supplied: Mapping[str, PackageItem] | None = None,
) -> FeederPackage:
    """Join the supplied items with a placeholder for every other item."""
    items = load_feeder_items()
    given = {} if supplied is None else dict(supplied)
    known = {
        f"{item_id}.{name}": value
        for item_id, item in given.items()
        for name, value in item.values.items()
    }
    joined = {
        item.id: (
            given[item.id]
            if item.id in given
            else _placeholder_item(item, items, config, given, known)
        )
        for item in items.items
    }
    package = FeederPackage(scenario, _plant_mw(config), joined)
    _check_consistent(package, items)
    return package


def supplied_items(
    answers: Mapping[str, Any],
    *,
    scenario: str,
    on: date,
    package: tuple[Path, str] | None = None,
) -> dict[str, PackageItem]:
    """The items that the questionnaire and the run's own package supply.

    Each answer names a package file that holds the item it answers. An answer never takes
    another item from that file. An item that comes from two places is refused.
    """
    items = load_feeder_items()
    found = {} if package is None else read_package(*package, scenario=scenario)
    for item_id, answer in answers.items():
        items.item(item_id)
        if document_source(answer) != SUPPLIED:
            continue
        where = f"feeder_data.{item_id}"
        try:
            document = parse_document(where, answer, ())
            verify_document(where, document, on=on, repo_root=REPO_ROOT)
        except EvidenceDocumentError as exc:
            raise FeederPackageError(str(exc)) from exc
        held = read_package(Path(document.path), document.sha256, scenario=scenario)
        if item_id not in held:
            raise FeederPackageError(f"{where}: the file does not hold {item_id!r}")
        if item_id in found:
            raise FeederPackageError(f"{where} is also in the run's feeder package")
        found[item_id] = held[item_id]
    return found


def _dss_payload(package: FeederPackage) -> str:
    """The OpenDSS circuit: grid, transformer, line and plant, in the stated order."""
    get = package.value
    grid_side = get("topology.line_side") == "grid"
    z1 = get("source_equivalent.nominal_kv") ** 2 / get(
        "source_equivalent.fault_level_mva"
    )
    r1 = z1 / math.sqrt(1.0 + get("source_equivalent.x_over_r") ** 2)
    x1 = r1 * get("source_equivalent.x_over_r")
    length, circuits = get("line.length_km"), get("line.circuits")

    def ohms(name: str) -> str:
        return f"{get(f'line.{name}') / circuits:.12g}"

    line_from, line_to = ("grid", "poc") if grid_side else ("station", "poc")
    high, low = ("poc", "plant") if grid_side else ("grid", "station")
    plant_bus = "plant" if grid_side else "poc"
    group = get("transformer.vector_group")
    grid_wye, plant_wye = group.startswith("YN"), "yn" in group
    neutral = {
        "solid": "rneut=0 xneut=0",
        "unearthed": "rneut=-1 xneut=0",
        "impedance": (
            f"rneut={get('transformer.earthing_r_ohm'):.12g} "
            f"xneut={get('transformer.earthing_x_ohm'):.12g}"
        ),
    }[get("transformer.earthing")]
    kva = get("transformer.rated_mva") * _KW_PER_MW
    per_winding = get("transformer.resistance_pct") / 2.0
    power_factor = get("reactive_control.study_power_factor")
    if get("reactive_control.study_reactive_power") == "absorbing":
        power_factor = -power_factor
    load = get("time_series.load_mw")
    plant_kva = package.plant_mw * _KW_PER_MW / abs(power_factor)
    lines = [
        "Clear",
        # Without this the solver works at 60 Hz, where a 50 Hz source gives no voltage.
        f"Set DefaultBaseFrequency={get('source_equivalent.frequency_hz'):.12g}",
        f"New Circuit.feeder_package bus1=grid "
        f"basekv={get('source_equivalent.nominal_kv'):.12g} "
        f"pu={get('source_equivalent.operating_pu'):.12g} phases=3 "
        f"frequency={get('source_equivalent.frequency_hz'):.12g} "
        f"r1={r1:.12g} x1={x1:.12g} "
        f"r0={r1 * get('source_equivalent.r0_over_r1'):.12g} "
        f"x0={x1 * get('source_equivalent.x0_over_x1'):.12g}",
        f"New Transformer.connection phases=3 windings=2 "
        f"xhl={get('transformer.impedance_pct'):.12g} "
        # OpenDSS knows two delta-wye shifts: the low side 30 degrees behind, or ahead.
        f"leadlag={'lead' if group.endswith('11') else 'lag'}",
        f"~ wdg=1 bus={high} conn={'wye' if grid_wye else 'delta'} "
        f"kv={get('transformer.grid_kv'):.12g} kva={kva:.12g} %r={per_winding:.12g} "
        f"tap={get('transformer.tap_pu'):.12g}" + (f" {neutral}" if grid_wye else ""),
        f"~ wdg=2 bus={low} conn={'wye' if plant_wye else 'delta'} "
        f"kv={get('transformer.plant_kv'):.12g} kva={kva:.12g} %r={per_winding:.12g}"
        + (f" {neutral}" if plant_wye else ""),
        f"New Line.connection bus1={line_from} bus2={line_to} phases=3 "
        f"length={length:.12g} units=km "
        f"r1={ohms('r1_ohm_per_km')} x1={ohms('x1_ohm_per_km')} "
        f"r0={ohms('r0_ohm_per_km')} x0={ohms('x0_ohm_per_km')} "
        f"c1={get('line.c1_nf_per_km') * circuits:.12g} "
        f"c0={get('line.c0_nf_per_km') * circuits:.12g} "
        f"normamps={get('line.normal_amps') * circuits:.12g} "
        f"emergamps={get('line.emergency_amps') * circuits:.12g}",
        f"New Generator.{_GENERATOR} bus1={plant_bus} phases=3 conn=delta "
        f"kv={get('topology.plant_kv'):.12g} kw=0 pf={power_factor:.12g} "
        f"kva={plant_kva:.12g} model=1",
    ]
    if any(load):
        poc_kv = get("topology.grid_kv" if grid_side else "topology.plant_kv")
        shape = " ".join(f"{mw:.12g}" for mw in load)
        lines += [
            f"New Loadshape.site npts={len(load)} "
            f"interval={get('time_series.timestep_hours'):.12g} "
            f"useactual=no mult=({shape})",
            f"New Load.site bus1=poc phases=3 conn=delta kv={poc_kv:.12g} "
            f"kw={_KW_PER_MW:.12g} pf=1 model=1 daily=site",
        ]
    lines += [
        f"Set VoltageBases=[{get('topology.grid_kv'):.12g}, "
        f"{get('topology.plant_kv'):.12g}]",
        "CalcVoltageBases",
        "Set ControlMode=OFF",
        "Set MaxIterations=100",
    ]
    return "\n".join(lines) + "\n"


@contextmanager
def _solver_frequency_kept() -> Iterator[None]:
    """Put the solver's own base frequency back, because it outlives a circuit."""
    from analytics.grid.curtailment_qsts import _require_opendss

    dss = _require_opendss()
    dss.Basic.ClearAll()
    # The solver answers this question only while a circuit exists.
    dss.Text.Command("New Circuit.frequency_probe")
    dss.Text.Command("get DefaultBaseFrequency")
    before = str(dss.Text.Result())
    try:
        yield
    finally:
        dss.Basic.ClearAll()
        dss.Text.Command("New Circuit.frequency_probe")
        dss.Text.Command(f"Set DefaultBaseFrequency={before}")
        dss.Basic.ClearAll()


def run_feeder_study(package: FeederPackage) -> CurtailmentShareResult:
    """Solve every time step and split the energy that the plant could not export.

    The plant's own reduction to stay at the export limit is unpaid. A reduction that the
    operator ordered comes only from the dispatch schedule. Needs the ``[grid]`` extra.
    """
    from analytics.grid.curtailment_qsts import _solve_qsts, split_curtailment

    get = package.value
    step_hours = get("time_series.timestep_hours")
    is_placeholder = package.classification == CLASS_PLACEHOLDER
    with (
        _solver_frequency_kept(),
        tempfile.TemporaryDirectory(prefix="feeder_package_") as folder,
    ):
        master = Path(folder) / "Master.dss"
        master.write_text(_dss_payload(package), encoding="utf-8")
        made, ordered, telemetry = _solve_qsts(
            {
                "qsts": {
                    "generator_name": _GENERATOR,
                    "execution_monitoring": {
                        "voltage_min_pu": get("time_series.voltage_min_pu"),
                        "voltage_max_pu": get("time_series.voltage_max_pu"),
                        "thermal_limit_pct_norm": get("time_series.thermal_limit_pct"),
                    },
                }
            },
            feeder_path=str(master),
            timestep_hours=step_hours,
            generation_profile_mw=get("time_series.generation_mw"),
            grid_instructed_profile_mw=get("dispatch_schedule.instructed_mw"),
        )
    return split_curtailment(
        generation_mwh=made,
        export_cap_mw=get("export_limit.export_limit_mw"),
        grid_instructed_mwh=ordered,
        timestep_hours=step_hours,
        feeder_source=f"feeder_package:{package.classification}",
        feeder_input_kind="synthetic_placeholder" if is_placeholder else None,
        generated_input=is_placeholder,
        qsts_solve_telemetry=telemetry,
        limitations=(
            "Voltages and line loading are for the plant's output before the export limit "
            "and before any reduction that the operator ordered.",
            *(
                (
                    f"Placeholder or estimated items: {', '.join(package.open_items)}.",
                    "Not the utility's feeder, and not for a lender.",
                )
                if is_placeholder
                else (
                    "Every item was supplied, and none was authenticated by the utility.",
                    "Not accepted evidence until the reviewed evidence package exists.",
                )
            ),
        ),
    )


def _summary(value: Any) -> Any:
    """A series as its length, total and largest value, so that a report stays short."""
    if not isinstance(value, tuple):
        return value
    return {"steps": len(value), "sum": math.fsum(value), "largest": max(value)}


def feeder_data_result(
    package: FeederPackage,
    *,
    answers: Mapping[str, Any] | None = None,
    study: CurtailmentShareResult | None = None,
) -> dict[str, Any]:
    """List every item with its status, and the study when one was run."""
    given = {} if answers is None else answers
    rows = []
    for item in load_feeder_items().items:
        used = package.items[item.id]
        answer = given[item.id] if item.id in given else UNANSWERED
        source = SUPPLIED if used.source is not None else document_source(answer)
        rows.append(
            {
                "id": item.id,
                "label": item.label,
                "status": used.status,
                "source_text": SOURCE_TEXT[source],
                "source": None if used.source is None else dict(used.source),
                "package_sha256": used.package_sha256,
                "evidence_sha256": used.evidence_sha256,
                "values": {
                    field.name: {
                        "value": _summary(used.values[field.name]),
                        "unit": field.unit,
                        "basis": (used.basis[field.name] if used.basis else "supplied"),
                    }
                    for field in item.fields
                },
            }
        )
    return {
        "scenario": package.scenario,
        "plant_mw": package.plant_mw,
        "classification": package.classification,
        "open_items": list(package.open_items),
        "items": rows,
        "study": None if study is None else json.loads(json.dumps(study.model_dump())),
        "note": (
            "Advisory. The main financial results do not use these data. A supplied item "
            "is matched to its SHA-256, and is not authenticated by the utility."
        ),
        "finance_eligible": False,
    }


def item_template(item_id: str) -> str:
    """A blank package that holds one item, to download from the questionnaire."""
    item = load_feeder_items().item(item_id)
    lines = [
        f"# {item.label}. {item.asks}",
        "# Fill in every value. Keep this file and the source document outside the",
        "# repository, which is public. One file may hold several items.",
        f"schema: {PACKAGE_SCHEMA}",
        "scenarios: []        # file names of the scenarios that it describes",
        "items:",
        f"  {item.id}:",
        f"    status:          # {', '.join(STATUSES)}",
        "    values:",
    ]
    for field in item.fields:
        hint = f" ({', '.join(field.choices)})" if field.choices else ""
        lines.append(f"      {field.name}:  # {field.label}, {field.unit}{hint}")
    lines.append("    source:")
    lines += [f"      {name}:" for name in SOURCE_FIELDS]
    lines += [
        "    evidence:        # the source document; required for real and "
        "engineer_prepared",
        "      path:",
        "      sha256:",
    ]
    return "\n".join(lines) + "\n"


__all__ = [
    "FeederPackage",
    "FeederPackageError",
    "PackageItem",
    "build_feeder_package",
    "feeder_data_result",
    "item_template",
    "load_feeder_items",
    "read_package",
    "run_feeder_study",
    "supplied_items",
]
