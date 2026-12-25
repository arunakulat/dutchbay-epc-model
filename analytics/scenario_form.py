"""Scenario input form: an HTML form over the scenario builder (#2295 slice 5).

The owner asked (2026-12-10) for scenario inputs, including the held lender terms of
#1399, #1400 and #1075, to be entered through a form that explains each field, shows a
synthetic example and takes an editable value, choosing location and technology first.

This module does three things:

* :func:`load_form_catalog` reads and checks ``config/scenario_form/catalog.yaml``, the one
  list of inputs the form offers.
* :func:`render_form_html` renders a self-contained HTML page (no network, no server). The
  person picks a country and a technology, fills the fields (or starts from the synthetic
  examples), marks each value's evidence status and downloads a submission JSON.
* :func:`build_from_submission` turns that JSON into a draft scenario YAML and evidence
  manifest through :func:`analytics.scenario_builder.build_evidence_bound_scenario`, so the
  canonical strict v14 validation, namespace isolation and unit checks all apply. The form
  itself validates nothing that counts: the build step is the gate.

CLI (``scripts/scenario_form.py``; argparse stays out of ``analytics/``, R3)::

    python scripts/scenario_form.py render --out form.html
    python scripts/scenario_form.py build submission.json --out-dir drafts/
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from analytics.scenario_builder import (
    BuiltScenarioArtifact,
    ScenarioFieldSpec,
    build_evidence_bound_scenario,
)

CATALOG_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "scenario_form" / "catalog.yaml"
)
#: Version tag the form writes into ``input_schema_version``.
FORM_SCHEMA_VERSION = "scenario-form-1"
FIELD_KINDS = (
    "number",
    "integer",
    "text",
    "choice",
    "choice_list",
    "bool",
    "number_list",
    "record_list",
)
#: Kinds a ``record_list`` column may have.
COLUMN_KINDS = ("number", "integer", "text", "choice")
STATUSES = ("measured_evidenced", "assumption", "unknown", "rejected")
#: Statuses a catalog entry may start on. ``unknown`` leaves an optional input out of the
#: YAML until the user fills it in (for example, a citation that only some bases need).
DEFAULT_STATUSES = ("assumption", "unknown")
_JURISDICTION_PATH = "project.jurisdiction"
_PROJECT_CAPACITY_PATH = "project.capacity_mw"
_PROJECT_CAPACITY_FACTOR_PATH = "project.capacity_factor_pct"
_TOTAL_CAPEX_PATH = "capex.usd_total"
_PLANT_CAPACITY_PATHS = (
    "generation.technologies.wind.capacity_mw",
    "generation.technologies.solar.capacity_mw",
)
_BATTERY_POWER_PATH = "generation.technologies.battery.power_mw"
_BATTERY_CAPEX_PATH = "generation.technologies.battery.capex_usd"


class ScenarioFormError(ValueError):
    """A catalog or a form submission is malformed."""


@dataclass(frozen=True)
class FormColumn:
    """One value in every row of a ``record_list`` input."""

    path: str
    label: str
    kind: str
    choices: Tuple[Any, ...] = ()


@dataclass(frozen=True)
class FormField:
    """One scenario input the form offers."""

    path: str
    section: str
    label: str
    unit: str
    kind: str
    help: str
    example: Any
    examples_by_technology: Mapping[str, Any] = field(default_factory=dict)
    choices: Tuple[Any, ...] = ()
    technologies: Tuple[str, ...] = ()
    tracker: str = ""
    default_status: str = "assumption"
    columns: Tuple[FormColumn, ...] = ()

    def offered_for(self, technology: str) -> bool:
        return not self.technologies or technology in self.technologies

    def example_for(self, technology: str) -> Any:
        return self.examples_by_technology.get(technology, self.example)


@dataclass(frozen=True)
class FormNote:
    """What a reader of the results must know about some kinds of project."""

    text: str
    technologies: Tuple[str, ...]


@dataclass(frozen=True)
class FormCatalog:
    """The parsed catalog."""

    version: int
    countries: Tuple[Mapping[str, str], ...]
    technologies: Tuple[Mapping[str, str], ...]
    sections: Tuple[Mapping[str, str], ...]
    fields: Tuple[FormField, ...]
    notes: Tuple[FormNote, ...] = ()

    def notes_for(self, technology: str) -> Tuple[str, ...]:
        return tuple(n.text for n in self.notes if technology in n.technologies)

    def country(self, code: str) -> Mapping[str, str]:
        for c in self.countries:
            if c["code"] == code:
                return c
        known = ", ".join(c["code"] for c in self.countries)
        raise ScenarioFormError(f"country {code!r} is not in the catalog ({known})")

    def technology_ids(self) -> Tuple[str, ...]:
        return tuple(t["id"] for t in self.technologies)

    def field(self, path: str) -> FormField:
        for f in self.fields:
            if f.path == path:
                return f
        raise ScenarioFormError(f"{path!r} is not a field of the scenario form")


def _require_str(entry: Mapping[str, Any], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ScenarioFormError(f"{where}.{key} must be a non-empty string")
    return value.strip()


def _check_records(f: FormField, value: Any, where: str) -> List[Dict[str, Any]]:
    """Check a list of rows; every row states every column and nothing else."""
    if not isinstance(value, list) or not value:
        raise ScenarioFormError(f"{where} must be a non-empty list of rows")
    keys = {c.path for c in f.columns}
    rows: List[Dict[str, Any]] = []
    for i, row in enumerate(value):
        if not isinstance(row, Mapping) or set(row) != keys:
            raise ScenarioFormError(
                f"{where}[{i}] must state exactly: "
                + ", ".join(c.path for c in f.columns)
            )
        rows.append(
            {
                c.path: _check_value(c, row[c.path], f"{where}[{i}].{c.path}")
                for c in f.columns
            }
        )
    return rows


def _check_value(f: FormField | FormColumn, value: Any, where: str) -> Any:
    """Coerce and check a value against the field's kind; return the clean value."""
    kind = f.kind
    if isinstance(f, FormField) and kind == "record_list":
        return _check_records(f, value, where)
    if kind == "bool":
        if not isinstance(value, bool):
            raise ScenarioFormError(f"{where} must be true or false")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ScenarioFormError(f"{where} must be a whole number")
        if not math.isfinite(float(value)) or float(value) != int(value):
            raise ScenarioFormError(f"{where} must be a whole number, got {value!r}")
        return int(value)
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ScenarioFormError(f"{where} must be a number")
        if not math.isfinite(float(value)):
            raise ScenarioFormError(f"{where} must be a finite number")
        return float(value)
    if kind == "number_list":
        if not isinstance(value, list) or not value:
            raise ScenarioFormError(f"{where} must be a non-empty list of numbers")
        out = []
        for item in value:
            if (
                isinstance(item, bool)
                or not isinstance(item, (int, float))
                or not math.isfinite(float(item))
            ):
                raise ScenarioFormError(f"{where} must be a list of finite numbers")
            out.append(float(item))
        return out
    if kind == "choice":
        if value not in f.choices:
            allowed = ", ".join(str(c) for c in f.choices)
            raise ScenarioFormError(f"{where} must be one of: {allowed}")
        return value
    if kind == "choice_list":
        allowed = ", ".join(str(c) for c in f.choices)
        if not isinstance(value, list) or not value:
            raise ScenarioFormError(
                f"{where} must be a non-empty list drawn from: {allowed}"
            )
        picked: List[str] = []
        for item in value:
            if item not in f.choices:
                raise ScenarioFormError(f"{where}: {item!r} is not one of: {allowed}")
            if item in picked:
                raise ScenarioFormError(f"{where} repeats {item!r}")
            picked.append(item)
        return picked
    if not isinstance(value, str) or not value.strip():
        raise ScenarioFormError(f"{where} must be non-empty text")
    return value.strip()


def _load_columns(item: Mapping[str, Any], where: str) -> Tuple[FormColumn, ...]:
    """Read the columns of a ``record_list`` catalog entry."""
    raw = item.get("columns")
    if (item.get("kind") == "record_list") != bool(raw):
        raise ScenarioFormError(f"{where}: columns go with kind 'record_list' only")
    if not raw:
        return ()
    if not isinstance(raw, list):
        raise ScenarioFormError(f"{where}.columns must be a list")
    columns: List[FormColumn] = []
    for i, entry in enumerate(raw):
        at = f"{where}.columns[{i}]"
        if not isinstance(entry, Mapping):
            raise ScenarioFormError(f"{at} must be a mapping")
        kind = _require_str(entry, "kind", at)
        if kind not in COLUMN_KINDS:
            raise ScenarioFormError(f"{at}.kind must be one of {COLUMN_KINDS}")
        choices = tuple(entry.get("choices") or ())
        if (kind == "choice") != bool(choices):
            raise ScenarioFormError(f"{at}: choices go with kind 'choice' only")
        column = FormColumn(
            path=_require_str(entry, "path", at),
            label=_require_str(entry, "label", at),
            kind=kind,
            choices=choices,
        )
        if any(column.path == c.path for c in columns):
            raise ScenarioFormError(f"{at}: duplicate path {column.path!r}")
        columns.append(column)
    return tuple(columns)


def _load_notes(raw: Any, tech_ids: Collection[str]) -> Tuple[FormNote, ...]:
    """Read the catalog's reader notes, each for named kinds of project."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ScenarioFormError("catalog.reader_notes must be a list")
    notes: List[FormNote] = []
    for i, item in enumerate(raw):
        where = f"catalog.reader_notes[{i}]"
        if not isinstance(item, Mapping):
            raise ScenarioFormError(f"{where} must be a mapping")
        techs = tuple(item.get("technologies") or ())
        if not techs or not set(techs) <= set(tech_ids):
            raise ScenarioFormError(f"{where}.technologies must name known kinds")
        notes.append(FormNote(_require_str(item, "text", where), techs))
    return tuple(notes)


def load_form_catalog(path: Optional[Path] = None) -> FormCatalog:
    """Read and check the form catalog."""
    raw = yaml.safe_load((path or CATALOG_PATH).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ScenarioFormError("the form catalog must be a mapping")
    if raw.get("version") != 1:
        raise ScenarioFormError("the form catalog version must be 1")

    def entries(key: str, required: Sequence[str]) -> Tuple[Mapping[str, str], ...]:
        items = raw.get(key)
        if not isinstance(items, list) or not items:
            raise ScenarioFormError(f"catalog.{key} must be a non-empty list")
        out = []
        for i, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise ScenarioFormError(f"catalog.{key}[{i}] must be a mapping")
            out.append(
                {k: _require_str(item, k, f"catalog.{key}[{i}]") for k in required}
            )
        return tuple(out)

    countries = entries("countries", ("code", "name", "jurisdiction", "local_currency"))
    technologies = entries("technologies", ("id", "label"))
    sections = entries("sections", ("id", "label"))
    tech_ids = {t["id"] for t in technologies}
    section_ids = {s["id"] for s in sections}

    raw_fields = raw.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise ScenarioFormError("catalog.fields must be a non-empty list")
    fields: List[FormField] = []
    seen: set[str] = set()
    for i, item in enumerate(raw_fields):
        where = f"catalog.fields[{i}]"
        if not isinstance(item, Mapping):
            raise ScenarioFormError(f"{where} must be a mapping")
        field_path = _require_str(item, "path", where)
        if field_path.lower() in seen:
            raise ScenarioFormError(f"{where}: duplicate path {field_path!r}")
        if field_path.lower() == _JURISDICTION_PATH:
            raise ScenarioFormError(
                f"{where}: {field_path} is set from the chosen country"
            )
        seen.add(field_path.lower())
        kind = _require_str(item, "kind", where)
        if kind not in FIELD_KINDS:
            raise ScenarioFormError(f"{where}.kind must be one of {FIELD_KINDS}")
        section = _require_str(item, "section", where)
        if section not in section_ids:
            raise ScenarioFormError(f"{where}.section {section!r} is not a section")
        choices = tuple(item.get("choices") or ())
        if (kind in ("choice", "choice_list")) != bool(choices):
            raise ScenarioFormError(
                f"{where}: choices go with kind 'choice' or 'choice_list' only"
            )
        techs = tuple(item.get("technologies") or ())
        by_tech = dict(item.get("examples_by_technology") or {})
        for t in (*techs, *by_tech):
            if t not in tech_ids:
                raise ScenarioFormError(f"{where}: unknown technology {t!r}")
        f = FormField(
            path=field_path,
            section=section,
            label=_require_str(item, "label", where),
            unit=_require_str(item, "unit", where),
            kind=kind,
            help=_require_str(item, "help", where),
            example=item.get("example"),
            examples_by_technology=by_tech,
            choices=choices,
            technologies=techs,
            tracker=str(item.get("tracker") or ""),
            default_status=str(item.get("default_status") or "assumption"),
            columns=_load_columns(item, where),
        )
        if f.default_status not in DEFAULT_STATUSES:
            raise ScenarioFormError(
                f"{where}.default_status must be one of {DEFAULT_STATUSES}"
            )
        _check_value(f, f.example, f"{where}.example")
        for t, ex in by_tech.items():
            _check_value(f, ex, f"{where}.examples_by_technology.{t}")
        fields.append(f)
    return FormCatalog(
        version=1,
        countries=countries,
        technologies=technologies,
        sections=sections,
        fields=tuple(fields),
        notes=_load_notes(raw.get("reader_notes"), tech_ids),
    )


def example_submission(
    catalog: FormCatalog,
    *,
    project_namespace: str,
    country: str,
    technology: str,
) -> Dict[str, Any]:
    """A submission filled entirely with the catalog's synthetic examples."""
    return {
        "form_schema_version": FORM_SCHEMA_VERSION,
        "project_namespace": project_namespace,
        "country": country,
        "technology": technology,
        "fields": [
            {
                "path": f.path,
                "value": f.example_for(technology),
                "status": f.default_status,
                "note": "synthetic example from the scenario form catalog",
            }
            for f in catalog.fields
            if f.offered_for(technology)
        ],
    }


def submission_to_field_specs(
    submission: Mapping[str, Any], catalog: Optional[FormCatalog] = None
) -> Tuple[str, List[ScenarioFieldSpec]]:
    """Check a form submission against the catalog and return builder field specs.

    Units come from the catalog, never from the submission. The jurisdiction is set from
    the chosen country. Returns ``(project_namespace, specs)``.
    """
    cat = catalog or load_form_catalog()
    if not isinstance(submission, Mapping):
        raise ScenarioFormError("the submission must be a JSON object")
    if submission.get("form_schema_version") != FORM_SCHEMA_VERSION:
        raise ScenarioFormError(
            f"form_schema_version must be {FORM_SCHEMA_VERSION!r}; "
            "re-export the submission from the current form"
        )
    ns = _require_str(submission, "project_namespace", "submission")
    country = cat.country(_require_str(submission, "country", "submission"))
    technology = _require_str(submission, "technology", "submission")
    if technology not in cat.technology_ids():
        raise ScenarioFormError(f"technology {technology!r} is not in the catalog")
    entries = submission.get("fields")
    if not isinstance(entries, list) or not entries:
        raise ScenarioFormError("submission.fields must be a non-empty list")

    specs = [
        ScenarioFieldSpec(
            path=_JURISDICTION_PATH,
            value=country["jurisdiction"],
            unit="code",
            status="assumption",
            project_namespace=ns,
            note=f"set by the scenario form from country {country['code']}",
        )
    ]
    seen: set[str] = set()
    for i, entry in enumerate(entries):
        where = f"submission.fields[{i}]"
        if not isinstance(entry, Mapping):
            raise ScenarioFormError(f"{where} must be an object")
        path = _require_str(entry, "path", where)
        f = cat.field(path)
        if not f.offered_for(technology):
            raise ScenarioFormError(
                f"{path} is not offered for technology {technology!r}"
            )
        if path in seen:
            raise ScenarioFormError(f"{where}: {path} appears twice")
        seen.add(path)
        status = entry.get("status")
        if status not in STATUSES:
            raise ScenarioFormError(f"{where}.status must be one of {STATUSES}")
        value = entry.get("value")
        if status in ("measured_evidenced", "assumption"):
            value = _check_value(f, value, f"{path}")
        source = entry.get("source_span")
        as_of = entry.get("as_of")
        specs.append(
            ScenarioFieldSpec(
                path=path,
                value=value,
                unit=f.unit,
                status=status,
                project_namespace=ns,
                source_span=str(source).strip() if source else None,
                as_of=str(as_of).strip() if as_of else None,
                note=str(entry.get("note") or ""),
            )
        )
    return ns, specs


def _check_plants_agree(
    technology: str, specs: Sequence[ScenarioFieldSpec], catalog: FormCatalog
) -> None:
    """Refuse plants and a battery that contradict the project they belong to.

    The engine compares energy only, so it would accept plants whose capacities do not add
    up as long as capacity times capacity factor does.
    """
    values = {
        s.path: s.value
        for s in specs
        if s.status in ("measured_evidenced", "assumption")
    }

    def number(path: str) -> float:
        if values.get(path) is None:
            raise ScenarioFormError(f"{path} is needed for technology {technology!r}")
        return float(values[path])

    offered = [f.path for f in catalog.fields if f.offered_for(technology)]
    plants = [p for p in _PLANT_CAPACITY_PATHS if p in offered]
    battery = _BATTERY_POWER_PATH in offered
    # A battery alone is the project; beside other plants it is not part of the sum.
    parts = plants or ([_BATTERY_POWER_PATH] if battery else [])
    if parts:
        total = number(_PROJECT_CAPACITY_PATH)
        added = math.fsum(number(p) for p in parts)
        if not math.isclose(added, total):
            raise ScenarioFormError(
                f"{' + '.join(parts)} = {added:g} MW does not equal "
                f"{_PROJECT_CAPACITY_PATH} = {total:g} MW"
            )
    if battery and not plants:
        factor = float(values.get(_PROJECT_CAPACITY_FACTOR_PATH) or 0.0)
        if factor != 0.0:
            raise ScenarioFormError(
                f"{_PROJECT_CAPACITY_FACTOR_PATH} = {factor:g} must be 0 for a battery "
                "alone: it generates nothing, and the engine would sell energy for it"
            )
    if battery:
        cost, whole = number(_BATTERY_CAPEX_PATH), number(_TOTAL_CAPEX_PATH)
        if cost > whole:
            raise ScenarioFormError(
                f"{_BATTERY_CAPEX_PATH} = {cost:,.0f} USD is part of "
                f"{_TOTAL_CAPEX_PATH} and cannot exceed it ({whole:,.0f} USD)"
            )


def build_from_submission(
    submission: Mapping[str, Any], catalog: Optional[FormCatalog] = None
) -> BuiltScenarioArtifact:
    """Build and strictly validate the draft scenario a form submission describes."""
    cat = catalog or load_form_catalog()
    ns, specs = submission_to_field_specs(submission, cat)
    technology = str(submission["technology"]).strip()
    _check_plants_agree(technology, specs, cat)
    return build_evidence_bound_scenario(
        project_namespace=ns,
        input_schema_version=FORM_SCHEMA_VERSION,
        fields=specs,
        reader_notes=cat.notes_for(technology),
    )


# --------------------------------------------------------------------------------------
# HTML rendering
# --------------------------------------------------------------------------------------

_CSS = """
:root{--fg:#1d2430;--muted:#5b6575;--line:#d9dee6;--accent:#1f5fae;--bg:#fff;--soft:#f5f7fa}
@media (prefers-color-scheme:dark){:root{--fg:#e7ebf0;--muted:#a3acb9;--line:#39414d;
--accent:#7fb0ef;--bg:#161a20;--soft:#1f252d}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;color:var(--fg);
background:var(--bg)}main{max-width:960px;margin:0 auto;padding:24px}
h1{font-size:1.5rem;margin:0 0 4px}p.lede{color:var(--muted);margin:0 0 20px}
fieldset{border:1px solid var(--line);border-radius:8px;margin:0 0 18px;padding:12px 16px}
legend{font-weight:600;padding:0 6px}.row{display:grid;grid-template-columns:1fr 1fr;
gap:6px 16px;padding:10px 0;border-top:1px solid var(--line)}.row:first-of-type{border-top:0}
.help{grid-column:1/-1;color:var(--muted);font-size:.9rem}.ex{font-size:.85rem;color:var(--muted)}
label{font-weight:600}input,select,textarea{font:inherit;color:inherit;background:var(--soft);
border:1px solid var(--line);border-radius:6px;padding:5px 8px;width:100%}
button{font:inherit;border:1px solid var(--accent);color:var(--accent);background:transparent;
border-radius:6px;padding:5px 12px;cursor:pointer}button.primary{background:var(--accent);
color:var(--bg)}.evidence{display:none;grid-column:1/-1;gap:6px 16px;grid-template-columns:2fr 1fr}
.evidence.on{display:grid}.tag{font-size:.75rem;color:var(--muted)}
textarea{min-height:220px;font-family:ui-monospace,monospace;font-size:.85rem}
.records{display:grid;gap:10px}.record{display:grid;gap:6px;border:1px solid var(--line);
border-radius:6px;padding:8px}.record label{font-size:.8rem}.ctl.wide{grid-column:1/-1;display:grid;
grid-template-columns:1fr;gap:6px}
.bar{display:flex;gap:10px;flex-wrap:wrap;align-items:end;margin:0 0 18px}
.bar>div{flex:1 1 200px}
.unused{grid-column:1/-1;margin:0;padding:6px 10px;border-left:3px solid var(--accent);
background:var(--soft);font-size:.9rem}.unused[hidden]{display:none}
"""

_JS = """
const CAT = JSON.parse(document.getElementById('catalog').textContent);
const $ = (s, el=document) => el.querySelector(s);
function tech(){return $('#technology').value}
function exampleFor(f){return (f.examples_by_technology||{})[tech()] ?? f.example}
function fmt(f, v){return f.kind === 'record_list' ? JSON.stringify(v) : Array.isArray(v) ? v.join(', ') : String(v)}
function show(f, v){
  if (f.kind !== 'record_list') return fmt(f, v);
  return v.map(r => f.columns.map(c => c.label + ' ' + r[c.path]).join(', ')).join('; ');
}
function cell(c, raw){
  const t = raw.trim();
  return t === '' ? null : (c.kind === 'number' || c.kind === 'integer') ? Number(t) : t;
}
// A record list keeps its rows as JSON in the hidden value input; the visible cells edit that.
function drawRecords(f, input, host){
  const rows = input.value ? JSON.parse(input.value) : [];
  const save = redraw => { input.value = rows.length ? JSON.stringify(rows) : ''; if (redraw) drawRecords(f, input, host); update(); };
  host.innerHTML = '';
  rows.forEach((r, i) => {
    const box = document.createElement('div'); box.className = 'record';
    for (const c of f.columns){
      const lab = document.createElement('label'); lab.textContent = c.label;
      const el = document.createElement(c.kind === 'choice' ? 'select' : 'input');
      if (c.kind === 'choice') for (const v of c.choices){
        const o = document.createElement('option'); o.value = o.textContent = String(v); el.appendChild(o);
      }
      el.value = r[c.path] == null ? '' : String(r[c.path]);
      el.oninput = () => { r[c.path] = cell(c, el.value); save(false); };
      lab.appendChild(el); box.appendChild(lab);
    }
    const drop = document.createElement('button'); drop.type = 'button'; drop.textContent = 'Remove row ' + (i + 1);
    drop.onclick = () => { rows.splice(i, 1); save(true); }; box.appendChild(drop); host.appendChild(box);
  });
  const add = document.createElement('button'); add.type = 'button'; add.textContent = 'Add row';
  add.onclick = () => { rows.push(Object.fromEntries(f.columns.map(c => [c.path, c.kind === 'choice' ? c.choices[0] : null]))); save(true); };
  host.appendChild(add);
}
function setValue(row, f){
  const input = $('.value', row); input.value = fmt(f, exampleFor(f));
  if (f.kind === 'record_list') drawRecords(f, input, $('.records', row));
}
function render(){
  const host = $('#sections'); host.innerHTML = '';
  for (const s of CAT.sections){
    const fs = document.createElement('fieldset');
    fs.innerHTML = '<legend></legend>'; fs.querySelector('legend').textContent = s.label;
    for (const f of CAT.fields.filter(f => f.section === s.id)){
      if (f.technologies.length && !f.technologies.includes(tech())) continue;
      const row = document.createElement('div'); row.className = 'row'; row.dataset.path = f.path;
      const id = 'f_' + f.path.replace(/[^A-Za-z0-9]/g, '_');
      let input;
      if (f.kind === 'choice' || f.kind === 'bool'){
        input = document.createElement('select');
        const ex0 = exampleFor(f);
        const opts = f.kind === 'bool' ? [ex0 === true, ex0 !== true] : [ex0, ...f.choices.filter(c => c !== ex0)];
        for (const c of opts){
          const o = document.createElement('option'); o.value = String(c); o.textContent = String(c);
          input.appendChild(o);
        }
      } else { input = document.createElement('input'); input.type = f.kind === 'record_list' ? 'hidden' : 'text'; }
      input.id = id; input.className = 'value';
      const status = document.createElement('select'); status.className = 'status';
      for (const st of CAT.statuses){
        const o = document.createElement('option'); o.value = st; o.textContent = st.replace('_', ' ');
        status.appendChild(o);
      }
      status.value = f.default_status;
      row.innerHTML = '<div><label></label> <span class="tag"></span></div><div class="ctl"></div>'
        + '<div class="help"></div><div class="ex"></div>'
        + '<div class="evidence"><input class="source" placeholder="Source (document and page or line)">'
        + '<input class="asof" placeholder="As of (YYYY-MM-DD)"></div>';
      const lab = row.querySelector('label'); lab.textContent = f.label; lab.htmlFor = id;
      row.querySelector('.tag').textContent = f.path + ' [' + f.unit + ']' + (f.tracker ? ' ' + f.tracker : '');
      const ctl = row.querySelector('.ctl'); ctl.appendChild(input);
      if (f.kind === 'record_list'){
        const host = document.createElement('div'); host.className = 'records'; host.id = id + '_rows';
        host.setAttribute('role', 'group'); host.setAttribute('aria-label', f.label);
        ctl.classList.add('wide'); ctl.appendChild(host); drawRecords(f, input, host);
      }
      ctl.appendChild(status);
      row.querySelector('.help').textContent = f.help;
      const ex = row.querySelector('.ex'); ex.textContent = 'Synthetic example: ' + show(f, exampleFor(f)) + ' ';
      const use = document.createElement('button'); use.type = 'button'; use.textContent = 'Use example';
      use.onclick = () => { setValue(row, f); update(); }; ex.appendChild(use);
      status.onchange = () => { row.querySelector('.evidence').classList.toggle('on', status.value === 'measured_evidenced'); update(); };
      row.addEventListener('input', update);
      fs.appendChild(row);
    }
    if (fs.querySelector('.row')) host.appendChild(fs);
  }
  update();
}
function parse(f, raw){
  const t = raw.trim();
  if (f.kind === 'bool') return t === 'true';
  if (f.kind === 'number' || f.kind === 'integer') return t === '' ? null : Number(t);
  if (f.kind === 'record_list') return t === '' ? null : JSON.parse(t);
  if (f.kind === 'number_list') return t === '' ? null : t.split(',').map(x => Number(x.trim()));
  if (f.kind === 'choice_list') return t === '' ? null : t.split(',').map(x => x.trim()).filter(x => x !== '');
  return t === '' ? null : t;
}
function submission(){
  const fields = [];
  for (const row of document.querySelectorAll('.row')){
    const f = CAT.fields.find(x => x.path === row.dataset.path);
    const e = {path: f.path, status: $('.status', row).value, value: parse(f, $('.value', row).value)};
    if (e.status === 'measured_evidenced'){ e.source_span = $('.source', row).value.trim(); e.as_of = $('.asof', row).value.trim(); }
    fields.push(e);
  }
  return {form_schema_version: CAT.form_schema_version, project_namespace: $('#namespace').value.trim(),
          country: $('#country').value, technology: tech(), fields};
}
function update(){ $('#out').value = JSON.stringify(submission(), null, 2); warnUnused(); }
function fillExamples(){
  for (const row of document.querySelectorAll('.row')){
    const f = CAT.fields.find(x => x.path === row.dataset.path); setValue(row, f);
  }
  update();
}
function download(){
  const blob = new Blob([$('#out').value + '\\n'], {type: 'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = ($('#namespace').value.trim() || 'scenario') + '.submission.json'; a.click();
}
// A value whose status is "unknown" is left out of the scenario, so say so where it was entered.
function warnUnused(){
  const left = [];
  for (const row of document.querySelectorAll('.row')){
    const value = $('.value', row).value;
    row.dataset.initial ??= value;
    const unused = $('.status', row).value === 'unknown' && value.trim() !== '' && value !== row.dataset.initial;
    let note = $('.unused', row);
    if (!note){
      note = document.createElement('p'); note.className = 'unused'; note.setAttribute('role', 'status');
      row.appendChild(note);
    }
    note.hidden = !unused;
    note.textContent = unused ? 'This value is not used while its status is "unknown". Choose "assumption" or "measured evidenced" to use it.' : '';
    if (unused) left.push($('label', row).textContent);
  }
  const all = $('#unused'); all.hidden = left.length === 0;
  all.textContent = left.length ? 'Filled in but not used, because the status is "unknown": ' + left.join(', ') + '.' : '';
}
$('#technology').onchange = render; $('#country').onchange = update; $('#namespace').oninput = update;
$('#fill').onclick = fillExamples; $('#download').onclick = download;
render();
"""


def render_form_html(catalog: Optional[FormCatalog] = None) -> str:
    """Render the self-contained scenario input form."""
    cat = catalog or load_form_catalog()
    payload = {
        "form_schema_version": FORM_SCHEMA_VERSION,
        "statuses": list(STATUSES),
        "sections": [dict(s) for s in cat.sections],
        "fields": [
            {
                "path": f.path,
                "section": f.section,
                "label": f.label,
                "unit": f.unit,
                "kind": f.kind,
                "help": f.help,
                "example": f.example,
                "examples_by_technology": dict(f.examples_by_technology),
                "choices": list(f.choices),
                "technologies": list(f.technologies),
                "tracker": f.tracker,
                "default_status": f.default_status,
                "columns": [asdict(c) for c in f.columns],
            }
            for f in cat.fields
        ],
    }
    # Escape "</" so catalog text can never close the <script> element early.
    data = json.dumps(payload, sort_keys=True).replace("</", "<\\/")
    country_opts = "".join(
        f'<option value="{html.escape(c["code"])}">{html.escape(c["name"])}</option>'
        for c in cat.countries
    )
    tech_opts = "".join(
        f'<option value="{html.escape(t["id"])}">{html.escape(t["label"])}</option>'
        for t in cat.technologies
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scenario input form</title><style>{_CSS}</style></head>
<body><main>
<h1>Scenario input form</h1>
<p class="lede">Pick the location and technology, then fill each input or start from the
synthetic examples. Mark each value as an assumption or as measured and evidenced (with its
source). Download the submission and build it with
<code>python scripts/scenario_form.py build &lt;file&gt;</code>: that step runs the model's
strict validation. Examples are synthetic and describe no real project.</p>
<div class="bar">
<div><label for="country">Country</label><select id="country">{country_opts}</select></div>
<div><label for="technology">Technology</label><select id="technology">{tech_opts}</select></div>
<div><label for="namespace">Project namespace</label>
<input id="namespace" value="synth_project_50mw"></div>
<div><button type="button" id="fill">Fill all with examples</button></div>
</div>
<div id="sections"></div>
<fieldset><legend>Submission</legend>
<textarea id="out" readonly aria-label="Submission JSON"></textarea>
<p class="unused" id="unused" hidden></p>
<p><button type="button" class="primary" id="download">Download submission</button></p>
</fieldset>
</main>
<script type="application/json" id="catalog">{data}</script>
<script>{_JS}</script>
</body></html>
"""


__all__ = [
    "CATALOG_PATH",
    "FORM_SCHEMA_VERSION",
    "FormCatalog",
    "FormField",
    "ScenarioFormError",
    "build_from_submission",
    "example_submission",
    "load_form_catalog",
    "render_form_html",
    "submission_to_field_specs",
]
