"""A new scenario that a web user begins for a country, based on that country's pack (#3061).

When a country has no scenario for a technology, no other country's scenario stands in for it.
The user begins a new one instead. Its jurisdiction, currency and direct tax values come from
the country's registered pack; every other figure is asked for, and none is filled in. What is
asked, and the methods every new scenario starts with, are in ``config/web/new_scenario.yaml``.

This is a mapping layer only: it turns answers into a scenario mapping that the finance engine
then checks and runs. The one calculation is the usual hydraulic power from head and flow.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from app.models.inputs import (
    _REPO_ROOT,
    _UniqueYamlLoader,
    hydro_capacity_mw,
    south_asia_countries,
    technology_catalog,
)
from app.services.tax_rules_left_out import tax_rules_left_out
from constants import HOURS_PER_YEAR, MWH_TO_GWH
from finance.cashflow_v14_tax import resolve_direct_tax_from_pack

NEW_SCENARIO_CONFIG = Path("config") / "web" / "new_scenario.yaml"
NEW_SCENARIO_SCHEMA_ID = "dutchbay.web_new_scenario.v1"

#: Where a saved scenario keeps the answers it was made from.
ANSWERS_KEY = "new_scenario"

_HYBRID = "hybrid"
_BATTERY = "bess"
_PART_FIELD = "part_"
_TYPES = frozenset({"text", "number", "whole", "choice"})
_QUESTION_KEYS = frozenset(
    "id step part parts when type percent path min max above optional label hint choices".split()
)
_PERCENT = Decimal(100)  # arch01: per cent to fraction
_MAX_TEXT = 200  # arch01: characters in one text answer


class NewScenarioError(ValueError):
    """Answers that cannot make a scenario; ``problems`` names each field and the reason."""

    def __init__(self, problems: Sequence[Tuple[str, str]]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(f"{field}: {why}" for field, why in self.problems))


@dataclass(frozen=True)
class Question:
    """One question of the form, with the country's currency already in its texts."""

    id: str
    step: str
    type: str
    label: str
    hint: str
    path: Optional[str]
    parts: Tuple[str, ...]
    when: Mapping[str, Sequence[str]]
    percent: bool
    optional: bool
    choices: Mapping[str, str]
    limits: Mapping[str, float]


@dataclass(frozen=True)
class NewScenarioForm:
    """Everything the page needs to show an empty or a saved form."""

    jurisdiction: str
    technology: str
    country: Mapping[str, Any]
    currency: str
    part_labels: Mapping[str, str]
    steps: Tuple[Mapping[str, str], ...]
    questions: Tuple[Question, ...]
    settings: Tuple[str, ...]
    pack_values: Tuple[Tuple[str, str], ...]
    left_out: Tuple[str, ...]

    def parts_of(self, answers: Mapping[str, str]) -> Tuple[str, ...]:
        """The plant's parts: the technology itself, or those ticked for a hybrid."""
        if self.technology != _HYBRID:
            return (self.technology,)
        return tuple(p for p in self.part_labels if answers.get(_PART_FIELD + p))

    def asked(self, question: Question, answers: Mapping[str, str]) -> bool:
        """Whether ``question`` applies to these answers."""
        parts = self.parts_of(answers)
        if question.parts and not set(question.parts) & set(parts):
            return False
        return all(
            answers.get(field) in values for field, values in question.when.items()
        )


@lru_cache(maxsize=4)
def _spec(path: str) -> Dict[str, Any]:
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise ValueError(f"{target} must be a regular file")
    loaded = yaml.load(
        target.read_text(encoding="utf-8"), Loader=_UniqueYamlLoader
    )  # nosec B506
    if (
        not isinstance(loaded, dict)
        or loaded.get("schema_id") != NEW_SCENARIO_SCHEMA_ID
    ):
        raise ValueError(f"{target} must declare schema_id={NEW_SCENARIO_SCHEMA_ID!r}")
    steps = {step["id"] for step in loaded["steps"]}
    parts = set(loaded["parts"])
    seen: set[str] = set()
    for q in loaded["questions"]:
        named = set(q.get("parts", [])) | ({q["part"]} if "part" in q else set())
        if (
            set(q) - _QUESTION_KEYS
            or q["id"] in seen
            or q["type"] not in _TYPES
            or q["step"] not in steps
            or named - parts
            or set(q.get("when", {})) - seen
        ):
            raise ValueError(f"{target}: question {q['id']!r} is not valid")
        seen.add(q["id"])
    return loaded


def _question(raw: Mapping[str, Any], texts: Mapping[str, str]) -> Question:
    return Question(
        id=raw["id"],
        step=raw["step"],
        type=raw["type"],
        label=str(raw["label"]).format(**texts),
        hint=str(raw.get("hint", "")).format(**texts),
        path=raw.get("path"),
        parts=tuple(raw.get("parts") or ([raw["part"]] if "part" in raw else [])),
        when=raw.get("when", {}),
        percent=bool(raw.get("percent")),
        optional=bool(raw.get("optional")),
        choices=raw.get("choices", {}),
        limits={k: raw[k] for k in ("min", "max", "above") if k in raw},
    )


def _pack_tax(
    jurisdiction: str,
) -> Tuple[Tuple[Tuple[str, str], ...], Tuple[str, ...]]:
    """The pack's tax values as (name, value with unit) rows, and the rules left out."""
    from analytics.jurisdiction_packs.scenario_binding import (
        load_scenario_binding_registry,
    )
    from analytics.jurisdiction_packs.schema import load_registered_pack

    entry = load_scenario_binding_registry().entry_for(jurisdiction)
    if entry is None:
        return (), ()
    pack = load_registered_pack(entry.jurisdiction_code, entry.pack_version)
    rows = []
    plant_years: Optional[int] = None
    for item in pack.parameters:
        if item.subject.value != "tax" or not item.scenario_key.startswith("tax."):
            continue
        shown = (
            f"{(Decimal(str(item.value)) * _PERCENT).normalize():f}%"
            if item.unit.value == "fraction"
            else f"{item.value:g} {item.unit.value}"
        )
        if item.scenario_key == "tax.plant_depreciation_years":
            plant_years = int(item.value)
        name = item.scenario_key.removeprefix("tax.").replace("_", " ")
        rows.append((name.replace("wht", "tax withheld").capitalize(), shown))
    return tuple(rows), tax_rules_left_out(jurisdiction, plant_years)


def new_scenario_form(
    jurisdiction: str, technology: str, repo_root: Optional[Path] = None
) -> NewScenarioForm:
    """The empty form for one country and technology.

    Raises:
        NewScenarioError: the country is unknown or has no registered pack to start from, or
            the technology is unknown.
    """
    root = repo_root if repo_root is not None else _REPO_ROOT
    countries = south_asia_countries(repo_root)
    if jurisdiction not in countries:
        raise NewScenarioError([("jurisdiction", f"unknown country {jurisdiction!r}")])
    if technology not in technology_catalog(repo_root):
        raise NewScenarioError([("technology", f"unknown technology {technology!r}")])
    country = countries[jurisdiction]
    if not country["pack_bound"]:
        raise NewScenarioError(
            [("jurisdiction", f"{country['label']} has no country pack to start from")]
        )
    spec = _spec(str(root / NEW_SCENARIO_CONFIG))
    currency = str(country["functional_currency"])
    texts = {"currency": currency, "country": str(country["jurisdiction_name"])}
    parts = {name: str(p["label"]) for name, p in spec["parts"].items()}
    if technology != _HYBRID:
        parts = {technology: parts[technology]}
    questions = [_question(raw, texts) for raw in spec["questions"]]
    pack_values, left_out = _pack_tax(jurisdiction)
    return NewScenarioForm(
        jurisdiction=jurisdiction,
        technology=technology,
        country=country,
        currency=currency,
        part_labels=parts,
        steps=tuple(spec["steps"]),
        questions=tuple(
            q for q in questions if not q.parts or set(q.parts) & set(parts)
        ),
        settings=tuple(s["text"] for s in spec["settings"] if "text" in s),
        pack_values=pack_values,
        left_out=left_out,
    )


def _read(question: Question, raw: str) -> Any:
    """One typed answer as the value the scenario stores."""
    if question.type == "text":
        if len(raw) > _MAX_TEXT:
            raise ValueError(f"must have at most {_MAX_TEXT} characters")
        return raw
    if question.type == "choice":
        if raw not in question.choices:
            raise ValueError("choose one of the options")
        return raw
    try:
        value = float(raw)
    except ValueError:
        raise ValueError("must be a number") from None
    if not math.isfinite(value):
        raise ValueError("must be a finite number")
    limits = question.limits
    if "above" in limits and value <= limits["above"]:
        raise ValueError(f"must be above {limits['above']}")
    if "min" in limits and value < limits["min"]:
        raise ValueError(f"must be at least {limits['min']}")
    if "max" in limits and value > limits["max"]:
        raise ValueError(f"must be at most {limits['max']}")
    if question.type == "whole":
        if value != int(value):
            raise ValueError("must be a whole number")
        return int(value)
    # Through Decimal, so that 5.89 is stored as 0.0589 exactly as a person would write it.
    return float(Decimal(raw.strip()) / _PERCENT) if question.percent else value


def clean_answers(form: NewScenarioForm, given: Mapping[str, str]) -> Dict[str, str]:
    """The answers that belong to this form, with those that do not apply left out.

    Raises:
        NewScenarioError: a field the form does not have.
    """
    known = {q.id for q in form.questions} | {_PART_FIELD + p for p in form.part_labels}
    unknown = sorted(set(given) - known)
    if unknown:
        raise NewScenarioError(
            [(name, "is not a field of this form") for name in unknown]
        )
    answers = {k: v.strip() for k, v in given.items() if v.strip()}
    for question in form.questions:
        if question.id in answers and not form.asked(question, answers):
            del answers[question.id]
    return answers


def _values(
    form: NewScenarioForm, answers: Mapping[str, str], *, complete: bool
) -> Dict[str, Any]:
    spec = _spec(str(_REPO_ROOT / NEW_SCENARIO_CONFIG))
    problems: List[Tuple[str, str]] = []
    values: Dict[str, Any] = {}
    least = int(spec["hybrid_min_parts"])
    if complete and form.technology == _HYBRID and len(form.parts_of(answers)) < least:
        problems.append(("Plant", f"tick at least {least} parts for a hybrid"))
    for question in form.questions:
        if not form.asked(question, answers):
            continue
        raw = answers.get(question.id)
        if raw is None:
            if complete and not question.optional:
                problems.append((question.label, "is needed"))
            continue
        try:
            values[question.id] = _read(question, raw)
        except ValueError as exc:
            problems.append((question.label, str(exc)))
    if complete and "local_loan_share" in values:
        labels = {q.id: q.label for q in form.questions}
        share = values["local_loan_share"]
        for part, rate in ((share, "local_loan_rate"), (1 - share, "usd_loan_rate")):
            if part > 0 and not values.get(rate):
                problems.append((labels[rate], "is needed for that part of the loan"))
    if problems:
        raise NewScenarioError(problems)
    return values


def check_draft(form: NewScenarioForm, answers: Mapping[str, str]) -> None:
    """Check the answers given so far; a missing one is no fault in a draft.

    Raises:
        NewScenarioError: naming every answer that is wrong.
    """
    _values(form, answers, complete=False)


def _put(scenario: Dict[str, Any], path: str, value: Any) -> None:
    *blocks, key = path.split(".")
    for block in blocks:
        scenario = scenario.setdefault(block, {})
    scenario[key] = value


def _plant(
    spec: Mapping[str, Any], parts: Sequence[str], values: Mapping[str, Any]
) -> Dict[str, Any]:
    """The ``project`` totals and one ``generation.technologies`` block for each part."""
    blocks: Dict[str, Any] = {}
    energy = capacity = lost = 0.0
    for part in parts:
        kind = spec["parts"][part]
        block: Dict[str, Any] = {"type": kind["type"]}
        blocks[kind["block"]] = block
        if part == _BATTERY:
            power, stored = values["bess_power_mw"], values["bess_energy_mwh"]
            block.update(power_mw=power, energy_mwh=stored, duration_h=stored / power)
            continue
        if part == "mini_hydro":
            # The engine has no river model, so it needs to be told that this is intended.
            block["allow_unvalidated_flat_cf"] = True
        if values.get("hydro_sizing") == "head_flow" and part == "mini_hydro":
            size = hydro_capacity_mw(
                values["hydro_gross_head_m"],
                values["hydro_design_flow_m3s"],
                efficiency=values["hydro_efficiency"],
                head_loss=values["hydro_head_loss"],
            )
        else:
            size = values[f"{part}_capacity_mw"]
        factor = values[f"{part}_capacity_factor"]
        yearly_loss = values[f"{part}_degradation"]
        block.update(
            capacity_mw=size,
            capacity_factor=factor,
            degradation_pct=yearly_loss,
            aep_gwh=size * factor * HOURS_PER_YEAR * MWH_TO_GWH,
        )
        capacity += size
        energy += size * factor
        lost += size * factor * yearly_loss
    project = {
        "capacity_mw": capacity or values.get("bess_power_mw"),
        "capacity_factor": energy / capacity if capacity else 0.0,
        "degradation_pct": lost / energy if energy else 0.0,
    }
    return {"project": project, "generation": {"technologies": blocks}}


def build_scenario(form: NewScenarioForm, answers: Mapping[str, str]) -> Dict[str, Any]:
    """The full scenario for a complete set of answers.

    Raises:
        NewScenarioError: an answer is missing or wrong, or the country's pack has no tax
            values for the operating years.
    """
    spec = _spec(str(_REPO_ROOT / NEW_SCENARIO_CONFIG))
    values = _values(form, answers, complete=True)
    parts = form.parts_of(answers)
    scenario = _plant(spec, parts, values)
    for setting in spec["settings"]:
        if "path" in setting:
            _put(scenario, setting["path"], setting["value"])
    for question in form.questions:
        if question.path and question.id in values:
            _put(scenario, question.path, values[question.id])

    if "ppa_price" not in values:
        # A battery alone sells no energy of its own; its contract is the agreement.
        scenario["tariff"].update(
            lkr_per_kwh=0.0, ppa_term_years=values["bess_contract_years"]
        )
    life = values["project_life_years"]
    scenario["returns"]["project_life_years"] = life
    financing = scenario["Financing_Terms"]
    share = values["local_loan_share"]
    financing["interest_rate_nominal"] = share * values.get("local_loan_rate", 0.0) + (
        1 - share
    ) * values.get("usd_loan_rate", 0.0)
    constraints = scenario["constraints"]
    constraints["min_dscr_covenant"] = values["min_dscr"]

    country = form.country
    scenario["project"]["jurisdiction"] = form.jurisdiction
    scenario["fx"]["quote_currency"] = form.currency
    scenario["jurisdiction_pack"] = {
        "pack_id": country["pack_id"],
        "version": country["pack_version"],
        "jurisdiction_code": form.jurisdiction,
        "functional_currency": form.currency,
        "bankable": bool(country["bankable"]),
        "release_authorized": bool(country["release_authorized"]),
    }
    try:
        law = resolve_direct_tax_from_pack(scenario)
    except ValueError as exc:
        raise NewScenarioError([(f"{country['label']} tax rules", str(exc))]) from exc
    scenario["tax"].update(
        corporate_tax_rate=law.corporate_tax_rate,
        loss_carryforward_years=law.loss_carryforward_years,
        wht_on_interest_to_nonresidents=law.wht_on_interest_to_nonresidents,
        wht_on_dividends=law.wht_on_dividends,
        plant_depreciation_years=law.plant_depreciation_years,
        civil_depreciation_years=law.civil_depreciation_years,
        depreciation_years=law.plant_depreciation_years,
    )
    return scenario


def with_answers(
    scenario: Mapping[str, Any],
    form: NewScenarioForm,
    answers: Mapping[str, str],
    *,
    complete: bool,
    revision: int,
) -> Dict[str, Any]:
    """``scenario`` with the answers it was made from, as it is saved.

    ``scenario`` is empty for a draft. ``revision`` counts the saves of one scenario.
    """
    return {
        **scenario,
        "metadata": {
            ANSWERS_KEY: {
                "schema_id": NEW_SCENARIO_SCHEMA_ID,
                "jurisdiction": form.jurisdiction,
                "technology": form.technology,
                "complete": complete,
                "revision": revision,
                "answers": dict(answers),
            }
        },
    }


class NewScenarioRun:
    """A saved scenario in the shape the case runners take from the wizard."""

    def __init__(self, scenario: Mapping[str, Any], name: str) -> None:
        self._scenario = scenario
        self.scenario_variant = name

        def held(block: str, key: str) -> Any:
            return scenario[block].get(key)

        self.site_name = str(held("project", "name"))
        self.location = held("project", "location")
        self.capacity_mw = held("project", "capacity_mw")
        self.capacity_factor = held("project", "capacity_factor")
        self.project_life_years = held("project", "life_years")
        self.cod_year = held("project", "cod_year")
        self.ppa_price_lkr_per_kwh = held("tariff", "lkr_per_kwh") or None
        self.ppa_term_years = held("tariff", "ppa_term_years")
        self.capex_total_usd = held("capex", "usd_total")
        self.opex_annual_usd = held("opex", "usd_per_year")
        self.fx_start_lkr_per_usd = held("fx", "start_lkr_per_usd")

    def edited_fields(self) -> Dict[str, Any]:
        """Nothing is edited: the saved scenario is the user's own."""
        return {}

    def to_scenario_config(self) -> Dict[str, Any]:
        """The scenario itself."""
        return dict(self._scenario)
