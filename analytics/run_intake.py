"""Run intake questionnaire for the inputs no scenario file carries yet (#2541, Role B).

The shared ANN-C report run (:mod:`app.reports.ann_c_shared_run`) consumes a complete
joint plan. Today that plan exists only as a synthetic test fixture, so no scenario can
drive it. The owner asked (2026-12-17) for one questionnaire covering every such missing
input, shown beside the ANN Q&A, where each input either keeps its synthetic value, takes
the value from the selected scenario, or takes the person's own value, and where every
field explains what it asks and what the model calculates with it.

This module does four things:

* :func:`load_intake_catalog` reads and checks ``config/run_intake/catalog.yaml``.
* :func:`render_intake_html` renders one self-contained page (no network, no server) with
  three panels: the scenario (pick an existing scenario from a dropdown, or create one from
  scratch with the scenario input form of :mod:`analytics.scenario_form`), the ANN Q&A
  (the owner evidence questions of :mod:`analytics.ann_c_evidence_submission_guard`) and
  the questionnaire. It downloads one submission JSON.
* :func:`build_intake_record` validates that submission into a hashed intake record.
* :func:`apply_intake_to_plan` turns a record into a joint plan: every kept synthetic
  value leaves the fixture untouched, every other answer replaces that one term.

The record is never finance-eligible. Named cost-package registers are recorded for later
admission, but reading real registers is not wired yet, so :func:`apply_intake_to_plan`
refuses a record that names one rather than silently running the synthetic package.

CLI (``scripts/run_intake.py``; argparse stays out of ``analytics/``, R3)::

    python scripts/run_intake.py render --out intake.html
    python scripts/run_intake.py build submission.json --out record.json
"""

from __future__ import annotations

import html
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Sequence, Tuple

import yaml

from analytics.ann_c_evidence_submission_guard import (
    GATE_IDS,
    build_owner_evidence_questions,
    collect_candidate_evidence_references,
)
from analytics.run_manifest import config_sha256
from analytics.scenario_form import render_form_html

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "config" / "run_intake" / "catalog.yaml"
SCENARIO_DIR = ROOT / "scenarios"
SUBMISSION_SCHEMA = "dutchbay.run_intake.submission.v1"
RECORD_SCHEMA = "dutchbay.run_intake.record.v1"
KINDS = (
    "number",
    "integer",
    "rate",
    "date",
    "bool",
    "choice",
    "text",
    "range",
    "evidence",
)
STATUSES = ("synthetic", "from_scenario", "provided")
APPLIES = ("now", "with_registers", "emitter_gate", "scenario_physical")
APPLIES_TEXT = {
    "now": "Applies to this run.",
    "with_registers": (
        "Recorded now. The synthetic cost packages are built around the synthetic "
        "value, so a different value applies once real cost registers replace them."
    ),
    "emitter_gate": (
        "Recorded only. The questionnaire never switches an emitter on: name the file in "
        "the run config to run that emitter. Until then it is reported as not run."
    ),
    "scenario_physical": (
        "Applies to the finance pipeline when you enter your own value. Synthetic keeps "
        "the scenario YAML (and shared ERA5 config fallbacks); from-scenario locks to the "
        "scenario file at verify time."
    ),
}
#: Dotted ``resource.*`` paths merged into the scenario for ``applies: scenario_physical``.
SCENARIO_PHYSICAL_PATHS: Mapping[str, str] = {
    "wind_era5.alpha_min": "resource.era5.alpha_min",
    "wind_era5.alpha_max": "resource.era5.alpha_max",
    "wind_era5.alpha_default": "resource.era5.alpha_default",
    "wind_era5.reference_mode": "resource.era5.reference.mode",
    "wind_era5.n_years": "resource.era5.reference.n_years",
    "wind_era5.end_year_lag": "resource.era5.reference.end_year_lag",
    "wind_era5.start_year": "resource.era5.reference.start_year",
    "wind_era5.end_year": "resource.era5.reference.end_year",
}
APPLIED_SCENARIO_PHYSICAL = frozenset(SCENARIO_PHYSICAL_PATHS)
SYNTHETIC_PACKAGE = "synthetic"
NEW_SCENARIO = "__new__"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z0-9_]+$")
_MC_FAMILIES = (
    "tower",
    "logistics",
    "civil",
    "erection",
    "electrical",
    "bess",
    "lifecycle",
    "wind_service",
    "bess_service",
)
#: Accounting stress terms an answer can replace. The tax rate is not asked: the books
#: and the stress always use the scenario's ``tax.corporate_tax_rate``.
_STRESS_TERMS = (
    "restoration_terminal_lkr",
    "restoration_rate",
    "revised_terminal_lkr",
    "revised_rate",
    "revision_year",
    "annual_additional_lease_lkr",
    "lease_rate",
    "debt_face_lkr",
    "debt_coupon",
    "debt_eir",
    "cgu_viu_fraction",
    "cgu_fvlcd_fraction",
)
#: Fields whose answers :func:`apply_intake_to_plan` applies today (``applies: now``).
APPLIED_NOW = frozenset(
    {f"mc_bounds.{family}" for family in _MC_FAMILIES}
    | {
        "group_cash.common_project_rate",
        "group_cash.common_equity_rate",
        "group_cash.vat_recovery_fx",
        "vat_bridge.annual_rate",
        "risk.estimate_class",
    }
    | {f"accounting_stress.{term}" for term in _STRESS_TERMS}
)


class RunIntakeError(ValueError):
    """The catalog or a submission is malformed, or a record cannot be applied."""


class IntakeNotWiredError(RunIntakeError):
    """The record names an input the run cannot consume yet."""


@dataclass(frozen=True)
class IntakeField:
    """One questionnaire input."""

    id: str
    section: str
    label: str
    unit: str
    kind: str
    asks: str
    calculates: str
    synthetic: Any
    scenario_source: Optional[str] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: Tuple[str, ...] = ()
    applies: str = "now"


@dataclass(frozen=True)
class IntakeCatalog:
    """The checked catalog and the digest of its bytes."""

    sections: Tuple[Mapping[str, str], ...]
    fields: Tuple[IntakeField, ...]
    sha256: str

    def field(self, field_id: str) -> IntakeField:
        """Return the field with ``field_id``."""
        for f in self.fields:
            if f.id == field_id:
                return f
        raise RunIntakeError(f"unknown intake field {field_id!r}")


def _text(entry: Mapping[str, Any], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RunIntakeError(f"{where}: {key} must be a non-empty string")
    return value.strip()


def _bound(entry: Mapping[str, Any], key: str, where: str) -> Optional[float]:
    value = entry.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RunIntakeError(f"{where}: {key} must be a number")
    return float(value)


def _number(f: IntakeField, value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RunIntakeError(f"{where}: {f.id} needs a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise RunIntakeError(f"{where}: {f.id} must be finite")
    if f.minimum is not None and number < f.minimum:
        raise RunIntakeError(f"{where}: {f.id} is below its minimum {f.minimum}")
    if f.maximum is not None and number > f.maximum:
        raise RunIntakeError(f"{where}: {f.id} is above its maximum {f.maximum}")
    return number


def check_value(f: IntakeField, value: Any, where: str = "value") -> Any:
    """Return ``value`` checked and normalised for ``f``'s kind, or raise."""
    if f.kind == "number":
        return _number(f, value, where)
    if f.kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise RunIntakeError(f"{where}: {f.id} needs a whole number, got {value!r}")
        _number(f, value, where)
        return value
    if f.kind == "rate":
        number = _number(f, value, where)
        if not 0 < number < 1:
            raise RunIntakeError(
                f"{where}: {f.id} must be a fraction strictly between 0 and 1"
            )
        return number
    if f.kind == "date":
        if not isinstance(value, str):
            raise RunIntakeError(f"{where}: {f.id} needs a YYYY-MM-DD date")
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise RunIntakeError(f"{where}: {f.id} needs a YYYY-MM-DD date") from exc
    if f.kind == "bool":
        if type(value) is not bool:
            raise RunIntakeError(f"{where}: {f.id} needs true or false")
        return value
    if f.kind == "choice":
        if value not in f.choices:
            raise RunIntakeError(f"{where}: {f.id} must be one of {list(f.choices)}")
        return value
    if f.kind == "text":
        if not isinstance(value, str) or not value.strip():
            raise RunIntakeError(f"{where}: {f.id} needs text")
        return value.strip()
    if f.kind == "range":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise RunIntakeError(f"{where}: {f.id} needs [low, high]")
        low, high = (_number(f, v, where) for v in value)
        if not (low <= 1.0 <= high and low < high):
            raise RunIntakeError(
                f"{where}: {f.id} must satisfy low <= 1.0 <= high and low < high"
            )
        return [low, high]
    # evidence
    if value == SYNTHETIC_PACKAGE:
        return value
    if not isinstance(value, Mapping) or set(value) != {"path", "sha256"}:
        raise RunIntakeError(
            f"{where}: {f.id} needs 'synthetic' or {{path, sha256}} of a register file"
        )
    path, digest = value["path"], value["sha256"]
    if not isinstance(path, str) or not path.strip():
        raise RunIntakeError(f"{where}: {f.id} path must be a non-empty string")
    if not isinstance(digest, str) or not _SHA256.match(digest):
        raise RunIntakeError(f"{where}: {f.id} sha256 must be 64 lowercase hex")
    return {"path": path.strip(), "sha256": digest}


def load_intake_catalog(path: Optional[Path] = None) -> IntakeCatalog:
    """Read and check the intake catalog."""
    raw_bytes = Path(path or CATALOG_PATH).read_bytes()
    raw = yaml.safe_load(raw_bytes)
    if not isinstance(raw, Mapping) or raw.get("version") != 1:
        raise RunIntakeError("catalog must be a mapping with version: 1")
    sections_raw = raw.get("sections")
    fields_raw = raw.get("fields")
    if not isinstance(sections_raw, list) or not isinstance(fields_raw, list):
        raise RunIntakeError("catalog needs sections and fields lists")
    sections: List[Mapping[str, str]] = []
    for n, s in enumerate(sections_raw):
        if not isinstance(s, Mapping):
            raise RunIntakeError(f"sections[{n}] must be a mapping")
        where = f"sections[{n}]"
        sections.append(
            {
                "id": _text(s, "id", where),
                "label": _text(s, "label", where),
                "help": _text(s, "help", where),
            }
        )
    section_ids = [s["id"] for s in sections]
    if len(set(section_ids)) != len(section_ids):
        raise RunIntakeError("section ids must be unique")
    fields: List[IntakeField] = []
    seen: set[str] = set()
    for n, entry in enumerate(fields_raw):
        where = f"fields[{n}]"
        if not isinstance(entry, Mapping):
            raise RunIntakeError(f"{where} must be a mapping")
        fid = _text(entry, "id", where)
        if not _ID.match(fid) or fid in seen:
            raise RunIntakeError(f"{where}: id {fid!r} is malformed or repeated")
        seen.add(fid)
        section = _text(entry, "section", where)
        if section not in section_ids or not fid.startswith(section + "."):
            raise RunIntakeError(f"{where}: {fid} must sit in a declared section")
        kind = _text(entry, "kind", where)
        if kind not in KINDS:
            raise RunIntakeError(f"{where}: unknown kind {kind!r}")
        choices = entry.get("choices", ())
        if kind == "choice" and (
            not isinstance(choices, list)
            or not choices
            or any(not isinstance(c, str) for c in choices)
        ):
            raise RunIntakeError(
                f"{where}: choice fields need a list of string choices"
            )
        source = entry.get("scenario_source")
        if source is not None and (
            not isinstance(source, str) or not re.match(r"^[A-Za-z_][\w.]*$", source)
        ):
            raise RunIntakeError(f"{where}: scenario_source must be a dotted path")
        applies = entry.get("applies", "now")
        if applies not in APPLIES:
            raise RunIntakeError(f"{where}: applies must be one of {list(APPLIES)}")
        if kind == "evidence" and applies not in ("with_registers", "emitter_gate"):
            raise RunIntakeError(
                f"{where}: evidence fields apply with_registers or emitter_gate"
            )
        if "synthetic" not in entry:
            raise RunIntakeError(f"{where}: synthetic value required")
        f = IntakeField(
            id=fid,
            section=section,
            label=_text(entry, "label", where),
            unit=_text(entry, "unit", where),
            kind=kind,
            asks=_text(entry, "asks", where),
            calculates=_text(entry, "calculates", where),
            synthetic=entry["synthetic"],
            scenario_source=source,
            minimum=_bound(entry, "min", where),
            maximum=_bound(entry, "max", where),
            choices=tuple(choices) if kind == "choice" else (),
            applies=applies,
        )
        if kind == "evidence" and f.synthetic != SYNTHETIC_PACKAGE:
            raise RunIntakeError(f"{where}: evidence fields keep 'synthetic'")
        check_value(f, f.synthetic, f"{where} synthetic")
        fields.append(f)
    now = {f.id for f in fields if f.applies == "now"}
    if now != APPLIED_NOW:
        raise RunIntakeError(
            "fields marked applies: now must be exactly those the plan builder applies; "
            f"extra={sorted(now - APPLIED_NOW)} missing={sorted(APPLIED_NOW - now)}"
        )
    physical = {f.id for f in fields if f.applies == "scenario_physical"}
    if physical != APPLIED_SCENARIO_PHYSICAL:
        raise RunIntakeError(
            "fields marked applies: scenario_physical must match SCENARIO_PHYSICAL_PATHS; "
            f"extra={sorted(physical - APPLIED_SCENARIO_PHYSICAL)} "
            f"missing={sorted(APPLIED_SCENARIO_PHYSICAL - physical)}"
        )
    return IntakeCatalog(
        sections=tuple(sections),
        fields=tuple(fields),
        sha256=config_sha256({"run_intake_catalog": raw_bytes.decode("utf-8")}),
    )


def _lookup(config: Mapping[str, Any], dotted: str) -> Any:
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _set_nested(root: MutableMapping[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node: MutableMapping[str, Any] = root
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, MutableMapping):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def apply_intake_to_scenario(
    scenario: MutableMapping[str, Any], record: Mapping[str, Any]
) -> tuple[MutableMapping[str, Any], list[str]]:
    """Merge questionnaire ``provided`` answers into ``scenario`` for physical ERA5 fields.

    ``from_scenario`` and ``synthetic`` answers leave the mapping unchanged. Returns the
    same ``scenario`` object and the field ids that were applied.
    """
    verify_intake_record(record)
    applied: list[str] = []
    for fid, dotted in SCENARIO_PHYSICAL_PATHS.items():
        answer = record["answers"].get(fid)
        if not isinstance(answer, Mapping) or answer.get("status") != "provided":
            continue
        _set_nested(scenario, dotted, answer["value"])
        applied.append(fid)
    return scenario, applied


def prefill_from_scenario(
    catalog: IntakeCatalog, config: Mapping[str, Any]
) -> Dict[str, Any]:
    """Return ``{field_id: value}`` for every field whose scenario source holds a valid value."""
    out: Dict[str, Any] = {}
    for f in catalog.fields:
        if f.scenario_source is None:
            continue
        value = _lookup(config, f.scenario_source)
        if value is None:
            continue
        try:
            out[f.id] = check_value(f, value)
        except RunIntakeError:
            continue
    return out


def list_scenarios(directory: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Summarise every scenario YAML in ``directory`` for the dropdown, sorted by file name."""
    folder = Path(directory or SCENARIO_DIR)
    rows: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("*.yaml")):
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(config, Mapping) or not isinstance(
            config.get("project"), Mapping
        ):
            continue
        project = config["project"]
        technologies = [
            name
            for name, keys in (
                ("wind", ("turbine", "wind_resource")),
                ("solar", ("solar", "solar_resource")),
                ("bess", ("bess",)),
            )
            if any(k in config for k in keys)
        ]
        latitude = _lookup(config, "resource.era5.latitude")
        longitude = _lookup(config, "resource.era5.longitude")
        rows.append(
            {
                "file": path.name,
                "name": str(project.get("name") or path.stem),
                "location": str(project.get("location") or ""),
                "latitude": latitude if isinstance(latitude, (int, float)) else None,
                "longitude": longitude if isinstance(longitude, (int, float)) else None,
                "technologies": technologies,
                "capacity_mw": project.get("capacity_mw"),
                "tariff_lkr_per_kwh": _lookup(config, "tariff.lkr_per_kwh"),
                "config": config,
            }
        )
    return rows


def ann_questions(config: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """The ANN Q&A owner questions for every gate the scenario has not authenticated."""
    block = (config or {}).get("ann_c_evidence_submission_guard")
    block = block if isinstance(block, Mapping) else {}
    refs = collect_candidate_evidence_references(block.get("candidate_references", ()))
    authenticated = {r.gate_id for r in refs if r.authenticated}
    raw_auth = block.get("authenticated_gates", ())
    if isinstance(raw_auth, (list, tuple)):
        authenticated |= {str(g) for g in raw_auth}
    missing = [g for g in GATE_IDS if g not in authenticated]
    questions = build_owner_evidence_questions(
        missing_gates=missing, candidate_references=refs
    )
    return [
        {
            **q.to_intended_decision_dict(),
            "gate_id": q.gate_id,
            "issue_ref": q.issue_ref,
        }
        for q in questions
    ]


def synthetic_submission(
    catalog: Optional[IntakeCatalog] = None, scenario_file: Optional[str] = None
) -> Dict[str, Any]:
    """A submission that keeps every synthetic value (the run's behaviour today)."""
    cat = catalog or load_intake_catalog()
    return {
        "schema": SUBMISSION_SCHEMA,
        "catalog_sha256": cat.sha256,
        "scenario": (
            {"mode": "existing", "file": scenario_file}
            if scenario_file
            else {"mode": "new"}
        ),
        "answers": {
            f.id: {"status": "synthetic", "value": f.synthetic} for f in cat.fields
        },
        "ann_answers": {},
    }


def build_intake_record(
    submission: Mapping[str, Any],
    *,
    catalog: Optional[IntakeCatalog] = None,
    scenario_config: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate a questionnaire submission into a hashed, never finance-eligible record.

    Every catalog field must be answered exactly once. ``synthetic`` must repeat the
    catalog's synthetic value, ``from_scenario`` must equal the value read from
    ``scenario_config`` (so it is refused without one), and ``provided`` is checked
    against the field's kind and bounds.
    """
    cat = catalog or load_intake_catalog()
    if not isinstance(submission, Mapping):
        raise RunIntakeError("submission must be a JSON object")
    if submission.get("schema") != SUBMISSION_SCHEMA:
        raise RunIntakeError(f"submission schema must be {SUBMISSION_SCHEMA}")
    if submission.get("catalog_sha256") != cat.sha256:
        raise RunIntakeError("submission was made from a different catalog")
    scenario = submission.get("scenario")
    if not isinstance(scenario, Mapping) or scenario.get("mode") not in (
        "existing",
        "new",
    ):
        raise RunIntakeError("scenario must be {mode: existing, file} or {mode: new}")
    if scenario["mode"] == "existing" and (
        not isinstance(scenario.get("file"), str) or not scenario["file"]
    ):
        raise RunIntakeError("an existing scenario needs its file name")
    answers = submission.get("answers")
    if not isinstance(answers, Mapping):
        raise RunIntakeError("answers must be an object")
    known = {f.id for f in cat.fields}
    unknown = sorted(set(answers) - known)
    missing = sorted(known - set(answers))
    if unknown or missing:
        raise RunIntakeError(f"answers unknown={unknown} missing={missing}")
    prefill = prefill_from_scenario(cat, scenario_config or {})
    out: Dict[str, Dict[str, Any]] = {}
    for f in cat.fields:
        answer = answers[f.id]
        if not isinstance(answer, Mapping) or set(answer) != {"status", "value"}:
            raise RunIntakeError(f"{f.id}: answer must be {{status, value}}")
        status = answer["status"]
        if status not in STATUSES:
            raise RunIntakeError(f"{f.id}: status must be one of {list(STATUSES)}")
        value = check_value(f, answer["value"], f.id)
        if status == "synthetic" and value != check_value(f, f.synthetic):
            raise RunIntakeError(f"{f.id}: 'synthetic' must keep the synthetic value")
        if status == "from_scenario":
            if f.id not in prefill:
                raise RunIntakeError(f"{f.id}: the scenario holds no value for it")
            if value != prefill[f.id]:
                raise RunIntakeError(f"{f.id}: value differs from the scenario's")
        out[f.id] = {"status": status, "value": value}
    draw = date.fromisoformat(out["vat_bridge.draw_date"]["value"])
    recovery = date.fromisoformat(out["vat_bridge.recovery_date"]["value"])
    if recovery <= draw:
        raise RunIntakeError("vat_bridge.recovery_date must be after the draw date")
    ann_raw = submission.get("ann_answers", {})
    if not isinstance(ann_raw, Mapping):
        raise RunIntakeError("ann_answers must be an object")
    ann: Dict[str, Dict[str, str]] = {}
    for decision_id, entry in sorted(ann_raw.items()):
        if not isinstance(entry, Mapping) or not set(entry) <= {
            "answer",
            "path",
            "sha256",
        }:
            raise RunIntakeError(f"ann_answers[{decision_id}] has unsupported keys")
        clean = {k: str(v).strip() for k, v in entry.items() if str(v).strip()}
        if "sha256" in clean and not _SHA256.match(clean["sha256"]):
            raise RunIntakeError(f"ann_answers[{decision_id}].sha256 must be 64 hex")
        if clean:
            ann[str(decision_id)] = clean
    counts = {s: sum(1 for a in out.values() if a["status"] == s) for s in STATUSES}
    pending = [
        fid
        for fid, a in out.items()
        if cat.field(fid).kind == "evidence"
        and cat.field(fid).applies == "with_registers"
        and a["value"] != SYNTHETIC_PACKAGE
    ]
    # Emitter gate inputs (RG-01 to RG-07) are recorded for the run config; they never
    # change the shared run, so they do not hold it back.
    deferred = [
        fid
        for fid, a in out.items()
        if a["status"] != "synthetic"
        and cat.field(fid).applies not in ("now", "emitter_gate", "scenario_physical")
    ]
    gates = [
        fid
        for fid, a in out.items()
        if cat.field(fid).applies == "emitter_gate" and a["status"] != "synthetic"
    ]
    record: Dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "catalog_sha256": cat.sha256,
        "scenario": dict(scenario),
        "answers": out,
        "ann_answers": ann,
        "summary": {
            **counts,
            "registers_pending_admission": pending,
            "deferred_answers": deferred,
            "emitter_inputs_named": gates,
        },
        "finance_eligible": False,
    }
    record["record_sha256"] = config_sha256({"run_intake_record": record})
    return record


def verify_intake_record(
    record: Mapping[str, Any], catalog: Optional[IntakeCatalog] = None
) -> None:
    """Raise unless ``record`` is an intact record built from ``catalog``."""
    cat = catalog or load_intake_catalog()
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    if (
        record.get("schema") != RECORD_SCHEMA
        or record.get("catalog_sha256") != cat.sha256
        or record.get("finance_eligible") is not False
        or record.get("record_sha256") != config_sha256({"run_intake_record": body})
    ):
        raise RunIntakeError("intake record is not intact for this catalog")


def _changed(record: Mapping[str, Any], fid: str) -> bool:
    return bool(record["answers"][fid]["status"] != "synthetic")


def _value(record: Mapping[str, Any], fid: str) -> Any:
    return record["answers"][fid]["value"]


def _frac(value: float) -> Fraction:
    return Fraction(str(value))


def apply_intake_to_plan(plan: Any, record: Mapping[str, Any]) -> Any:
    """Return ``plan`` with every non-synthetic answer replacing its one term.

    An all-synthetic record returns a plan equal to ``plan``. Only answers whose field
    ``applies: now`` can change the run today. A record holding any other non-synthetic
    answer (a named cost register, a value the synthetic packages are built around, or a
    or a stress term that cannot book) raises
    :class:`IntakeNotWiredError` naming those answers, rather than running a plan that
    would fail deep inside the joint execution or quietly drop the answer.
    """
    from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan

    if type(plan) is not SyntheticJointMcPlan:
        raise RunIntakeError("a SyntheticJointMcPlan is required")
    verify_intake_record(record)
    deferred = record["summary"]["deferred_answers"]
    if deferred:
        raise IntakeNotWiredError(
            "these answers are recorded but cannot change the run yet (see each "
            f"field's 'applies'); keep them synthetic to run now: {deferred}"
        )
    request = plan.request
    bounds = tuple(
        (
            tuple(_value(record, f"mc_bounds.{fam}"))
            if _changed(record, f"mc_bounds.{fam}")
            else plan.bounds[n]
        )
        for n, fam in enumerate(_MC_FAMILIES)
    )
    req: Dict[str, Any] = {}
    gc: Dict[str, Any] = {}
    for name in ("common_project_rate", "common_equity_rate"):
        if _changed(record, f"group_cash.{name}"):
            gc[name] = float(_value(record, f"group_cash.{name}"))
    scope = request.group_cash_scope
    if scope is None:
        raise RunIntakeError("the plan carries no group cash scope")
    if _changed(record, "group_cash.vat_recovery_fx"):
        rate = _frac(_value(record, "group_cash.vat_recovery_fx"))
        gc["vat_recovery_fx"] = tuple(
            (event, rate) for event, _ in scope.vat_recovery_fx
        )
    if gc:
        req["group_cash_scope"] = replace(scope, **gc)
    if _changed(record, "vat_bridge.annual_rate"):
        bridge = _frac(_value(record, "vat_bridge.annual_rate"))
        req["vat_bridge_terms"] = tuple(
            replace(t, annual_rate=bridge) for t in request.vat_bridge_terms
        )
    if _changed(record, "risk.estimate_class"):
        req["risk"] = replace(
            request.risk, estimate_class=_value(record, "risk.estimate_class")
        )
    new_request = replace(request, **req) if req else request
    stress = _apply_stress(plan.accounting_stress, record)
    return replace(plan, request=new_request, bounds=bounds, accounting_stress=stress)


def _apply_stress(current: Any, record: Mapping[str, Any]) -> Any:
    """Replace each answered accounting stress term; ``None`` stays ``None`` if none is."""
    from finance.ann_c_accounting_risk import (
        SyntheticAccountingStress,
        check_stress_terms,
    )

    changes: Dict[str, Any] = {}
    for term in _STRESS_TERMS:
        fid = f"accounting_stress.{term}"
        if _changed(record, fid):
            value = _value(record, fid)
            changes[term] = value if type(value) is int else _frac(value)
    if not changes:
        return current
    base = current if current is not None else SyntheticAccountingStress()
    stress = replace(base, **changes)
    try:
        check_stress_terms(stress)
    except ValueError as exc:
        raise RunIntakeError(
            f"accounting stress answers are inconsistent: {exc}"
        ) from exc
    return stress


_CSS = """
:root{--fg:#1d2430;--muted:#5b6575;--line:#d9dee6;--accent:#1f5fae;--bg:#fff;--soft:#f5f7fa}
@media (prefers-color-scheme:dark){:root{--fg:#e7ebf0;--muted:#a3acb9;--line:#39414d;
--accent:#7fb0ef;--bg:#161a20;--soft:#1f252d}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;color:var(--fg);
background:var(--bg)}main{max-width:1500px;margin:0 auto;padding:24px}
h1{font-size:1.5rem;margin:0 0 4px}h2{font-size:1.1rem;margin:0 0 8px}
p.lede,.muted{color:var(--muted)}.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media (max-width:1000px){.grid{grid-template-columns:1fr}}
section.panel{border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin:0 0 18px}
fieldset{border:1px solid var(--line);border-radius:8px;margin:0 0 14px;padding:10px 14px}
legend{font-weight:600;padding:0 6px}.row{padding:10px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}.asks,.calc{font-size:.9rem;color:var(--muted);margin:2px 0}
.tag{font-size:.75rem;color:var(--muted)}label{font-weight:600}
input,select,textarea{font:inherit;color:inherit;background:var(--soft);border:1px solid
var(--line);border-radius:6px;padding:5px 8px;width:100%}.choices{display:flex;gap:14px;
flex-wrap:wrap;margin:6px 0}.choices label{font-weight:400}.choices input{width:auto}
button{font:inherit;border:1px solid var(--accent);color:var(--accent);background:transparent;
border-radius:6px;padding:5px 12px;cursor:pointer}button.primary{background:var(--accent);
color:var(--bg)}textarea.out{min-height:220px;font-family:ui-monospace,monospace;
font-size:.85rem}iframe{width:100%;height:720px;border:1px solid var(--line);border-radius:6px}
dl{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;margin:8px 0}dt{color:var(--muted)}
"""

_JS = """
const D = JSON.parse(document.getElementById('intake').textContent);
const $ = (s, el=document) => el.querySelector(s);
const fmt = v => Array.isArray(v) ? v.join(', ') : (v && typeof v === 'object') ? v.path : String(v);
function scenario(){ return D.scenarios.find(s => s.file === $('#scenario').value) || null; }
function showScenario(){
  const s = scenario(); const info = $('#scenario-info'); info.innerHTML = '';
  $('#new-scenario').hidden = !!s;
  if (s){
    const rows = [['Name', s.name], ['Location', s.location || '(not stated)'],
      ['Latitude, longitude', s.latitude == null ? '(not stated)' : s.latitude + ', ' + s.longitude],
      ['Technology', s.technologies.join(', ') || '(not stated)'],
      ['Capacity (MW)', s.capacity_mw ?? '(not stated)'],
      ['Tariff (LKR/kWh)', s.tariff_lkr_per_kwh ?? '(not stated)']];
    const dl = document.createElement('dl');
    for (const [k, v] of rows){ const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = String(v); dl.append(dt, dd); }
    info.appendChild(dl);
  }
  renderFields();
}
function parse(f, raw){
  const t = raw.trim();
  if (f.kind === 'number' || f.kind === 'rate') return t === '' ? null : Number(t);
  if (f.kind === 'integer') return t === '' ? null : (Number.isInteger(Number(t)) ? Number(t) : t);
  if (f.kind === 'bool') return t === 'true';
  if (f.kind === 'range') return t.split(',').map(x => Number(x.trim()));
  return t;
}
function renderFields(){
  const s = scenario(); const pre = s ? (D.prefill[s.file] || {}) : {};
  const host = $('#fields'); host.innerHTML = '';
  for (const sec of D.sections){
    const fs = document.createElement('fieldset');
    fs.innerHTML = '<legend></legend><p class="muted"></p>';
    fs.querySelector('legend').textContent = sec.label; fs.querySelector('p').textContent = sec.help;
    for (const f of D.fields.filter(x => x.section === sec.id)){
      const row = document.createElement('div'); row.className = 'row'; row.dataset.id = f.id;
      const name = 'st_' + f.id.replace(/[^a-z0-9]/g, '_');
      const hasPre = Object.prototype.hasOwnProperty.call(pre, f.id);
      row.innerHTML = '<div><label></label> <span class="tag"></span></div>'
        + '<p class="asks"></p><p class="calc"></p><p class="calc applies"></p>'
        + '<div class="choices"></div><div class="ctl"></div>';
      row.querySelector('label').textContent = f.label;
      row.querySelector('.tag').textContent = f.id + ' [' + f.unit + ']';
      row.querySelector('.asks').textContent = 'Asks: ' + f.asks;
      row.querySelector('.calc').textContent = 'Calculates: ' + f.calculates;
      row.querySelector('.applies').textContent = 'When it applies: ' + f.applies;
      const ch = row.querySelector('.choices');
      const opts = [['synthetic', 'Keep synthetic (' + fmt(f.synthetic) + ')']];
      if (hasPre) opts.push(['from_scenario', 'Use scenario value (' + fmt(pre[f.id]) + ')']);
      opts.push(['provided', f.kind === 'evidence' ? 'Name a register file' : 'Enter my own value']);
      for (const [v, text] of opts){
        const l = document.createElement('label'); const r = document.createElement('input');
        r.type = 'radio'; r.name = name; r.value = v; r.checked = v === 'synthetic';
        l.append(r, document.createTextNode(' ' + text)); ch.appendChild(l);
      }
      const ctl = row.querySelector('.ctl'); ctl.hidden = true;
      if (f.kind === 'evidence'){
        ctl.innerHTML = '<input class="path" placeholder="Register file path">'
          + '<input class="sha" placeholder="SHA-256 of the file (64 lowercase hex)">';
      } else if (f.kind === 'choice' || f.kind === 'bool'){
        const sel = document.createElement('select'); sel.className = 'val';
        for (const c of (f.kind === 'bool' ? ['true', 'false'] : f.choices)){
          const o = document.createElement('option'); o.value = c; o.textContent = c; sel.appendChild(o); }
        sel.value = String(f.synthetic); ctl.appendChild(sel);
      } else {
        const inp = document.createElement('input'); inp.className = 'val';
        inp.placeholder = f.kind === 'range' ? 'low, high' : f.kind === 'date' ? 'YYYY-MM-DD' : '';
        inp.value = fmt(f.synthetic); ctl.appendChild(inp);
      }
      ch.addEventListener('change', () => { ctl.hidden = !$('input[value=provided]', ch).checked; update(); });
      row.addEventListener('input', update);
      fs.appendChild(row);
    }
    host.appendChild(fs);
  }
  update();
}
function submission(){
  const s = scenario(); const pre = s ? (D.prefill[s.file] || {}) : {};
  const answers = {};
  for (const row of document.querySelectorAll('#fields .row')){
    const f = D.fields.find(x => x.id === row.dataset.id);
    const st = $('.choices input:checked', row).value;
    let value = f.synthetic;
    if (st === 'from_scenario') value = pre[f.id];
    if (st === 'provided') value = f.kind === 'evidence'
      ? {path: $('.path', row).value.trim(), sha256: $('.sha', row).value.trim()}
      : parse(f, $('.val', row).value);
    answers[f.id] = {status: st, value};
  }
  const ann = {};
  for (const q of document.querySelectorAll('#ann .row')){
    const e = {answer: $('.ans', q).value.trim(), path: $('.path', q).value.trim(), sha256: $('.sha', q).value.trim()};
    if (e.answer || e.path || e.sha256) ann[q.dataset.id] = e;
  }
  return {schema: D.submission_schema, catalog_sha256: D.catalog_sha256,
    scenario: s ? {mode: 'existing', file: s.file} : {mode: 'new'}, answers, ann_answers: ann};
}
function update(){ $('#out').value = JSON.stringify(submission(), null, 2); }
function renderAnn(){
  const host = $('#ann'); host.innerHTML = '';
  const qs = D.questions[$('#scenario').value] || [];
  if (!qs.length){ host.textContent = 'Every ANN evidence gate is authenticated.'; return; }
  for (const q of qs){
    const row = document.createElement('div'); row.className = 'row'; row.dataset.id = q.decision_id;
    row.innerHTML = '<div><label></label> <span class="tag"></span></div><p class="asks"></p>'
      + '<textarea class="ans" rows="2" placeholder="Answer or note"></textarea>'
      + '<input class="path" placeholder="Evidence file path"><input class="sha" placeholder="Evidence SHA-256">';
    row.querySelector('label').textContent = q.decision_id;
    row.querySelector('.tag').textContent = q.gate_id + ' ' + q.issue_ref + ' (' + q.decision_owner_role + ')';
    row.querySelector('.asks').textContent = q.decision_question;
    row.addEventListener('input', update); host.appendChild(row);
  }
}
function download(){
  const blob = new Blob([$('#out').value + '\\n'], {type: 'application/json'});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = 'run_intake.submission.json'; a.click();
}
$('#scenario').onchange = () => { renderAnn(); showScenario(); };
$('#download').onclick = download;
renderAnn(); showScenario();
"""


def render_intake_html(
    catalog: Optional[IntakeCatalog] = None,
    scenarios: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    selected: Optional[str] = None,
) -> str:
    """Render the self-contained intake page (scenario, ANN Q&A, questionnaire)."""
    cat = catalog or load_intake_catalog()
    rows = list(list_scenarios() if scenarios is None else scenarios)
    files = [str(s["file"]) for s in rows]
    if selected is not None and selected not in files:
        raise RunIntakeError(f"selected scenario {selected!r} is not in the list")
    chosen = selected or (files[0] if files else None)
    payload = {
        "submission_schema": SUBMISSION_SCHEMA,
        "catalog_sha256": cat.sha256,
        "sections": [dict(s) for s in cat.sections],
        "fields": [
            {
                "id": f.id,
                "section": f.section,
                "label": f.label,
                "unit": f.unit,
                "kind": f.kind,
                "asks": f.asks,
                "calculates": f.calculates,
                "synthetic": f.synthetic,
                "choices": list(f.choices),
                "applies": APPLIES_TEXT[f.applies],
            }
            for f in cat.fields
        ],
        "scenarios": [{k: v for k, v in s.items() if k != "config"} for s in rows],
        "prefill": {
            str(s["file"]): prefill_from_scenario(cat, s["config"]) for s in rows
        },
        "questions": {
            **{str(s["file"]): ann_questions(s["config"]) for s in rows},
            NEW_SCENARIO: ann_questions(None),
        },
    }
    data = json.dumps(payload, sort_keys=True, default=str).replace("</", "<\\/")
    options = "".join(
        f'<option value="{html.escape(f)}"{" selected" if f == chosen else ""}>'
        f"{html.escape(f)}</option>"
        for f in files
    )
    options += (
        f'<option value="{NEW_SCENARIO}">Create a new scenario from scratch</option>'
    )
    scenario_form = html.escape(render_form_html(), quote=True)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Run intake</title><style>{_CSS}</style></head>
<body><main>
<h1>Run intake</h1>
<p class="lede">Complete this before each pipeline run. Choose the scenario, answer the ANN
Q&amp;A, and for every input the run needs that no scenario carries yet, keep the synthetic
value, take the scenario's value or enter your own. Download the submission and pass it to
<code>python scripts/run_intake.py build</code>. Synthetic values describe no real project
and nothing here is finance-eligible.</p>
<section class="panel"><h2>1. Scenario</h2>
<label for="scenario">Scenario</label><select id="scenario">{options}</select>
<div id="scenario-info"></div>
<div id="new-scenario" hidden><p class="muted">Fill the scenario input form below (location,
technology, tariff and the rest), download its submission and build it with
<code>python scripts/scenario_form.py build</code>. Then save the YAML in
<code>scenarios/</code> and pick it here.</p>
<iframe title="Scenario input form" srcdoc="{scenario_form}"></iframe></div>
</section>
<div class="grid">
<section class="panel"><h2>2. ANN Q&amp;A</h2>
<p class="muted">Owner evidence questions for every ANN-C evidence gate the selected
scenario has not authenticated.</p><div id="ann"></div></section>
<section class="panel"><h2>3. Missing inputs questionnaire</h2><div id="fields"></div></section>
</div>
<section class="panel"><h2>Submission</h2>
<textarea class="out" id="out" readonly aria-label="Submission JSON"></textarea>
<p><button type="button" class="primary" id="download">Download submission</button></p>
</section>
</main>
<script type="application/json" id="intake">{data}</script>
<script>{_JS}</script>
</body></html>
"""


__all__ = [
    "APPLIED_NOW",
    "APPLIED_SCENARIO_PHYSICAL",
    "APPLIES",
    "CATALOG_PATH",
    "IntakeCatalog",
    "IntakeField",
    "IntakeNotWiredError",
    "RECORD_SCHEMA",
    "RunIntakeError",
    "SUBMISSION_SCHEMA",
    "ann_questions",
    "apply_intake_to_plan",
    "apply_intake_to_scenario",
    "SCENARIO_PHYSICAL_PATHS",
    "build_intake_record",
    "check_value",
    "list_scenarios",
    "load_intake_catalog",
    "prefill_from_scenario",
    "render_intake_html",
    "synthetic_submission",
    "verify_intake_record",
]
