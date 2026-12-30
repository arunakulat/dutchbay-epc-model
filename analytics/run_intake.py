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

The record is never finance-eligible. Named cost-package registers are used by
:mod:`analytics.cost_package_registers` when the run opts in, for any scenario. The
synthetic joint plan cannot price them, so :func:`apply_intake_to_plan` refuses a record
that names one rather than silently running the synthetic package.
A ``kind: document`` question (:mod:`analytics.evidence_document`) asks for a document and
the terms it states, or takes "not available"; the result then shows a labelled placeholder.

CLI (``scripts/run_intake.py``; argparse stays out of ``analytics/``, R3)::

    python scripts/run_intake.py render --out intake.html
    python scripts/run_intake.py build submission.json --out record.json
"""

from __future__ import annotations

import copy
import html
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    MutableMapping,
    Optional,
    Sequence,
    Tuple,
    TypeGuard,
)

import yaml

from analytics.aep_reconciliation import WakeBasisError, with_study_figures
from analytics.ann_c_evidence_submission_guard import (
    GATE_IDS,
    GATE_ISSUE_MAP,
    GATE_SUBJECT_MAP,
    build_owner_evidence_questions,
    collect_candidate_evidence_references,
)
from analytics.evidence_document import (
    NOT_AVAILABLE,
    UNANSWERED,
    EvidenceDocumentError,
    TermSpec,
    document_source,
    parse_document,
)
from analytics.lender_terms import (
    LenderTermsError,
    apply_lender_answers,
    band_text,
    evidence_text,
)
from analytics.loader.unique_keys import load_unique_yaml
from analytics.run_intake_evidence_guards import (
    evaluate_step2_evidence_guards,
    render_step2_evidence_guards_html,
)
from analytics.run_intake_grid_poi import list_grid_poi_catalog
from analytics.run_intake_plain_language import (
    GLOSSARY,
    augment_ann_question_plain,
    build_scenario_evidence_guides,
    field_plain_help,
)
from analytics.run_intake_power_curves import list_power_curve_catalog
from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT
from analytics.run_manifest import config_sha256
from analytics.scenario_lifecycle import protected_scenario_files
from analytics.scenario_yaml_view import (
    bundle_member_paths,
    merged_yaml_full_sections_for_bundle,
    scenario_yaml_full_sections,
)


def _as_map(value: Any) -> Dict[str, Any]:
    """Copy a mapping, or return an empty dict when the value is absent."""
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "config" / "run_intake" / "catalog.yaml"
SCENARIO_DIR = ROOT / "scenarios"
BUNDLE_DIR = ROOT / "config" / "run_intake" / "bundles"
_SERVE_CMD = "bash scripts/serve_run_intake.sh"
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
    "document",
)
STATUSES = ("synthetic", "from_scenario", "provided", "not_available")
APPLIES = (
    "now",
    "with_registers",
    "emitter_gate",
    "scenario_physical",
    "trade_finance",
    "scenario_finance",
    "recorded_term",
    "scenario_band",
    "lender_documents",
    "bess_contract",
    "feeder_data",
    "grid_finance",
    "accounting_determination",
    "feasibility_input",
    "feasibility_review",
)
#: ``applies`` values of the document questions, and of the lender-terms questions whose
#: open answer keeps the scenario's own value.
DOCUMENT_APPLIES = (
    "trade_finance",
    "lender_documents",
    "bess_contract",
    "feeder_data",
    "grid_finance",
    "accounting_determination",
    "feasibility_input",
    "feasibility_review",
)
TERM_APPLIES = ("scenario_finance", "recorded_term", "scenario_band")
APPLIES_TEXT = {
    "now": "Applies to this run.",
    "with_registers": (
        "Cost registers apply when the run asks for them (cost_packages.use_registers), "
        "beside the normal results. Other answers here are recorded now and apply once "
        "real cost registers replace the synthetic packages."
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
    "trade_finance": (
        "Applies to the trade-finance assessment when that assessment is given this "
        "record. It never changes the project's own results."
    ),
    "scenario_finance": (
        "Used by the finance run when you enter your own value: it replaces the "
        "scenario's value on the run's copy, never in the scenario file. An open question "
        "keeps the scenario's value."
    ),
    "recorded_term": (
        "Recorded and shown with the results. The model does not calculate with it yet."
    ),
    "scenario_band": (
        "Needed only when the scenario tests this term over a fixed range, in Monte Carlo "
        "or the two-way grid. It moves that range with your new value on the run's copy."
    ),
    "lender_documents": (
        "Shown as the evidence beside the terms you enter. The file is matched to its "
        "SHA-256, not authenticated, and it changes no figure by itself."
    ),
    "bess_contract": (
        "Shown beside this term in the battery contract report. The file is matched to its "
        "SHA-256, not authenticated, and the placeholder reading stays in use."
    ),
    "feeder_data": (
        "Used by the grid study when the run asks for it (feeder_data.run_study), beside "
        "the normal results. An item without a file keeps its labelled placeholder."
    ),
    "grid_finance": (
        "Listed with the results as supplied, not accepted. The file is matched to its "
        "SHA-256, not authenticated. The labelled placeholder study stays in use, and "
        "the main results use neither."
    ),
    "accounting_determination": (
        "Listed with the results for each legal entity, as signed or as a placeholder. It "
        "changes no figure. To change a rate or a life, change the scenario's YAML."
    ),
    "feasibility_input": (
        "Listed with the results as real, estimated or placeholder. It changes no figure "
        "and qualifies nothing."
    ),
    "feasibility_review": (
        "Listed with the results as done or not done. It changes no figure and qualifies "
        "nothing."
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
    terms: Tuple[TermSpec, ...] = ()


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
    if f.applies in TERM_APPLIES and value == UNANSWERED:
        return value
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
    if f.kind == "document":
        if value in (UNANSWERED, NOT_AVAILABLE):
            return value
        try:
            return parse_document(f.id, value, f.terms).as_answer()
        except EvidenceDocumentError as exc:
            raise RunIntakeError(f"{where}: {exc}") from exc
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


def _document_terms(entry: Mapping[str, Any], where: str) -> Tuple[TermSpec, ...]:
    """Read the terms that a ``kind: document`` field asks the person to copy."""
    raw = entry.get("terms")
    if entry.get("applies") in (
        "lender_documents",
        "feeder_data",
        "grid_finance",
        "accounting_determination",
        "feasibility_input",
        "feasibility_review",
    ):
        if raw is not None:
            raise RunIntakeError(f"{where}: this document lists no terms")
        return ()
    if entry.get("applies") == "bess_contract" and raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise RunIntakeError(f"{where}: document fields need a list of terms")
    specs: List[TermSpec] = []
    for n, term in enumerate(raw):
        at = f"{where} terms[{n}]"
        if not isinstance(term, Mapping) or not set(term) <= {
            "name",
            "label",
            "kind",
            "max",
        }:
            raise RunIntakeError(f"{at}: needs name, label, kind and optional max")
        try:
            specs.append(
                TermSpec(
                    name=_text(term, "name", at),
                    label=_text(term, "label", at),
                    kind=_text(term, "kind", at),
                    maximum=_bound(term, "max", at),
                )
            )
        except EvidenceDocumentError as exc:
            raise RunIntakeError(f"{at}: {exc}") from exc
    if len({spec.name for spec in specs}) != len(specs):
        raise RunIntakeError(f"{where}: term names must be unique")
    return tuple(specs)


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
        if (kind == "document") != (applies in DOCUMENT_APPLIES):
            raise RunIntakeError(
                f"{where}: document fields apply one of {list(DOCUMENT_APPLIES)}"
            )
        if applies in TERM_APPLIES and (
            (source is None) != (applies == "scenario_band")
            or (
                applies == "scenario_finance"
                and str(source).startswith("lender_terms.recorded.")
            )
            or entry.get("synthetic") != UNANSWERED
        ):
            raise RunIntakeError(
                f"{where}: a lender term starts '{UNANSWERED}' and names its scenario "
                "path; a used term never sits under lender_terms.recorded, and a tested "
                "range has no path of its own"
            )
        if kind == "document" and source is not None:
            raise RunIntakeError(f"{where}: document fields have no scenario_source")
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
            terms=_document_terms(entry, where) if kind == "document" else (),
        )
        if kind == "document" and f.synthetic != UNANSWERED:
            raise RunIntakeError(f"{where}: document fields start '{UNANSWERED}'")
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
    scenario: MutableMapping[str, Any],
    record: Mapping[str, Any],
    *,
    checked_on: Optional[date] = None,
) -> tuple[Dict[str, Any], list[str]]:
    """Merge questionnaire ``provided`` answers into a copy of ``scenario``.

    ``from_scenario`` and ``synthetic`` answers leave the scenario unchanged. Returns
    a deep-copied dict and the field ids that were applied. Lender and power purchase
    terms are checked by :func:`analytics.lender_terms.apply_lender_answers`, and their
    documents must be valid on ``checked_on`` (today when not given).
    """
    cat = load_intake_catalog()
    verify_intake_record(record, cat)
    patched: Dict[str, Any] = copy.deepcopy(dict(scenario))
    applied: list[str] = []
    for fid, dotted in SCENARIO_PHYSICAL_PATHS.items():
        answer = record["answers"].get(fid)
        if not isinstance(answer, Mapping) or answer.get("status") != "provided":
            continue
        _set_nested(patched, dotted, answer["value"])
        applied.append(fid)
    site = record.get("site_coordinates")
    if isinstance(site, Mapping):
        lat, lon = site.get("latitude"), site.get("longitude")
        if lat is not None and lon is not None:
            resource = patched.get("resource")
            if resource is not None and not isinstance(resource, MutableMapping):
                raise RunIntakeError(
                    "scenario resource must be a mapping to apply site"
                )
            # A scenario without resource.era5 runs no ERA5 study. Coordinates alone would
            # make an incomplete block that pre-flight refuses, so they stay in the record.
            era5 = None if resource is None else resource.get("era5")
            if era5 is not None:
                if not isinstance(era5, dict):
                    raise RunIntakeError(
                        "scenario resource.era5 must be a mapping to apply site"
                    )
                era5["latitude"] = float(lat)
                era5["longitude"] = float(lon)
                applied.extend(["site.latitude", "site.longitude"])
    try:
        applied.extend(
            apply_lender_answers(
                patched,
                record["answers"],
                cat.fields,
                record_sha256=record["record_sha256"],
                checked_on=checked_on or date.today(),
                repo_root=ROOT,
            )
        )
    except (LenderTermsError, EvidenceDocumentError) as exc:
        raise RunIntakeError(str(exc)) from exc
    return patched, applied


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


def present_terms(catalog: IntakeCatalog, config: Mapping[str, Any]) -> Dict[str, str]:
    """``{field_id: text}``: each lender term's present value and what it rests on."""
    out: Dict[str, str] = {}
    for f in catalog.fields:
        if f.applies == "scenario_band":
            out[f.id] = band_text(config, f.id)
        if f.applies not in TERM_APPLIES or f.scenario_source is None:
            continue
        value = _lookup(config, f.scenario_source)
        text = evidence_text(config, f.id.partition(".")[2], value)
        out[f.id] = text if value is None else f"{_fmt_display(value)}. {text}"
    return out


def contract_questions(
    catalog: IntakeCatalog, config: Mapping[str, Any]
) -> Dict[str, Dict[str, Any]]:
    """``{field_id: {clause, readings}}``: the battery contract terms to ask about.

    Empty when the scenario names no battery contract. A contract name that does not fit
    shows its error in place of the clause, so that one scenario never blocks the page.
    """
    from analytics.bess_contract_terms import BessContractTermsError, open_questions

    try:
        asked = open_questions(config)
    except BessContractTermsError as exc:
        asked = {
            f.id.partition(".")[2]: {"clause": f"Not usable: {exc}", "readings": []}
            for f in catalog.fields
            if f.applies == "bess_contract"
        }
    return {f"bess_contract.{name}": text for name, text in asked.items()}


def _is_finite_real(value: Any) -> TypeGuard[int | float]:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _era5_coordinates(
    config: Mapping[str, Any],
) -> tuple[Optional[float], Optional[float]]:
    """Return ``resource.era5`` latitude and longitude when both are numeric."""
    lat = _lookup(config, "resource.era5.latitude")
    lon = _lookup(config, "resource.era5.longitude")
    if _is_finite_real(lat) and _is_finite_real(lon):
        return float(lat), float(lon)
    return None, None


def _scenario_technologies(config: Mapping[str, Any]) -> List[str]:
    """Wind/solar/bess tags for intake summary and site-coordinate rules."""
    names: List[str] = []
    if "turbine" in config or "wind_resource" in config:
        names.append("wind")
    if "solar" in config or "solar_resource" in config:
        names.append("solar")
    if "bess" in config:
        names.append("bess")
    generation = config.get("generation")
    if isinstance(generation, Mapping):
        technologies = generation.get("technologies")
        if isinstance(technologies, Mapping):
            for key in ("wind", "solar", "bess"):
                if key in technologies and key not in names:
                    names.append(key)
    return names


def site_coordinates_required(config: Mapping[str, Any]) -> bool:
    """True when the scenario needs ERA5 lat/long for screening but YAML omits them."""
    technologies = _scenario_technologies(config)
    if not any(t in technologies for t in ("wind", "solar")):
        return False
    lat, lon = _era5_coordinates(config)
    return lat is None or lon is None


def _parse_site_coordinates(
    raw: Any, *, required: bool, where: str = "site_coordinates"
) -> Optional[Dict[str, float]]:
    if raw is None:
        if required:
            raise RunIntakeError(
                f"{where} is required: this scenario has no resource.era5 "
                "latitude/longitude for technology screening"
            )
        return None
    if not isinstance(raw, Mapping):
        raise RunIntakeError(f"{where} must be an object")
    unknown = set(raw) - {"latitude", "longitude"}
    if unknown:
        raise RunIntakeError(f"{where} has unknown keys: {sorted(unknown)}")
    lat, lon = raw.get("latitude"), raw.get("longitude")
    if not _is_finite_real(lat) or not _is_finite_real(lon):
        raise RunIntakeError(f"{where} needs finite numeric latitude and longitude")
    lat_f, lon_f = float(lat), float(lon)
    if not (-90.0 <= lat_f <= 90.0) or not (-180.0 <= lon_f <= 180.0):
        raise RunIntakeError(f"{where} latitude/longitude out of range")
    return {"latitude": lat_f, "longitude": lon_f}


def _yaml_display(value: Any) -> str:
    """Format a YAML leaf for the intake scenario panel."""
    if value is None:
        return "(not in YAML)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and 0 < abs(value) < 1:
            return f"{value:.6g}"
        if isinstance(value, float) and value == int(value):
            return f"{int(value):,}"
        if isinstance(value, int):
            return f"{value:,}"
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    if isinstance(value, (list, tuple)):
        if not value:
            return "(empty list)"
        if all(isinstance(x, (int, float, str, bool)) for x in value):
            return ", ".join(_yaml_display(x) for x in value)
        return f"({len(value)} entries)"
    if isinstance(value, Mapping):
        return "(see breakdown rows)"
    text = str(value).strip()
    return text if len(text) <= 240 else text[:237] + "..."


def _yaml_rows(pairs: Sequence[tuple[str, Any]]) -> List[List[str]]:
    return [[label, _yaml_display(val)] for label, val in pairs if val is not None]


def _capex_opex_breakdown_rows(
    block: Any, *, unit_suffix: str = " USD"
) -> List[List[str]]:
    if not isinstance(block, Mapping):
        return []
    rows: List[List[str]] = []
    for key in sorted(block):
        val = block[key]
        label = key.replace("_", " ")
        if key in {"currency_split", "components", "price_basis"}:
            if val is not None:
                rows.append([label, json.dumps(val, sort_keys=True, default=str)])
            continue
        if _is_finite_real(val):
            rows.append([label, _yaml_display(val) + unit_suffix])
    return rows


def scenario_yaml_intake_sections(config: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Grouped read-only facts from the scenario YAML for the intake page."""
    project = _as_map(config.get("project"))
    turbine = _as_map(config.get("turbine"))
    capex = _as_map(config.get("capex"))
    opex = _as_map(config.get("opex"))
    grid = _as_map(config.get("grid"))
    financing = _as_map(config.get("Financing_Terms"))
    readiness = _as_map(config.get("development_readiness"))
    sections: List[Dict[str, Any]] = []

    sections.append(
        {
            "title": "Project",
            "rows": _yaml_rows(
                [
                    ("Name", project.get("name")),
                    ("Location", project.get("location")),
                    ("Capacity (MW)", project.get("capacity_mw")),
                    ("Capacity factor", project.get("capacity_factor")),
                    ("COD year", project.get("cod_year")),
                    ("Life (years)", project.get("life_years")),
                    ("Grid POI (project)", project.get("grid_poi")),
                    ("Developer", project.get("developer")),
                    ("Jurisdiction", project.get("jurisdiction")),
                ]
            ),
        }
    )

    tech_rows: List[List[str]] = []
    if turbine:
        tech_rows.extend(
            _yaml_rows(
                [
                    ("Turbine model", turbine.get("model")),
                    ("Count", turbine.get("n_turbines")),
                    ("Rated power (MW)", turbine.get("rated_power_mw")),
                    ("Rotor (m)", turbine.get("rotor_diameter_m")),
                    ("Hub height (m)", turbine.get("hub_height_m")),
                ]
            )
        )
    generation = config.get("generation")
    if isinstance(generation, Mapping):
        technologies = generation.get("technologies")
        if isinstance(technologies, Mapping):
            for tech_name, block in sorted(technologies.items()):
                if not isinstance(block, Mapping):
                    continue
                tech_rows.append(
                    [
                        f"generation.{tech_name}",
                        _yaml_display(
                            {
                                k: block[k]
                                for k in (
                                    "capacity_mw",
                                    "capacity_factor",
                                    "aep_gwh",
                                    "capex_usd",
                                    "degradation_pct",
                                )
                                if k in block
                            }
                        ),
                    ]
                )
    if tech_rows:
        sections.append({"title": "Technology & turbine", "rows": tech_rows})

    wind = config.get("wind_resource")
    if isinstance(wind, Mapping):
        sections.append(
            {
                "title": "Wind resource (YAML)",
                "rows": _yaml_rows(
                    [
                        (
                            "Weibull A / k",
                            f"{wind.get('weibull_a')} / {wind.get('weibull_k')}",
                        ),
                        ("Mean wind (m/s)", wind.get("mean_wind_speed_ms")),
                        ("Data source", wind.get("data_source")),
                        ("Data years", wind.get("data_years")),
                    ]
                ),
            }
        )

    resource = config.get("resource")
    if isinstance(resource, Mapping):
        era5 = _as_map(resource.get("era5"))
        sections.append(
            {
                "title": "Resource / ERA5 (YAML)",
                "rows": _yaml_rows(
                    [
                        ("ERA5 latitude", era5.get("latitude")),
                        ("ERA5 longitude", era5.get("longitude")),
                        (
                            "Turbines (resource block)",
                            _yaml_display(resource.get("turbines")),
                        ),
                    ]
                ),
            }
        )

    if capex:
        capex_rows = _yaml_rows(
            [
                ("Total CAPEX (USD)", capex.get("usd_total")),
                ("USD/kW", capex.get("capex_per_kw_usd")),
                ("Cost basis year", capex.get("cost_basis_year")),
                ("Estimate class (AACE)", capex.get("estimate_class")),
            ]
        )
        capex_rows.extend(
            _capex_opex_breakdown_rows(capex.get("breakdown"), unit_suffix=" USD")
        )
        sections.append({"title": "CAPEX & EPC-related costs", "rows": capex_rows})

    if opex:
        opex_rows = _yaml_rows(
            [
                ("Total OPEX (USD/year)", opex.get("usd_per_year")),
                ("USD/kW-year", opex.get("opex_per_kw_yr_usd")),
                ("OPEX price year", opex.get("price_year")),
            ]
        )
        opex_rows.extend(
            _capex_opex_breakdown_rows(opex.get("breakdown"), unit_suffix=" USD/yr")
        )
        components = opex.get("components")
        if isinstance(components, list):
            for item in components:
                if isinstance(item, Mapping) and item.get("name"):
                    opex_rows.append(
                        [
                            f"component {item.get('name')}",
                            _yaml_display(
                                {
                                    k: item[k]
                                    for k in ("usd_per_year", "usd_share")
                                    if k in item
                                }
                            ),
                        ]
                    )
        sections.append({"title": "OPEX", "rows": opex_rows})

    if grid or project.get("grid_poi"):
        poc = _as_map(grid.get("poc"))
        thev = _as_map(grid.get("thevenin"))
        sections.append(
            {
                "title": "Grid, substation & interconnection",
                "rows": _yaml_rows(
                    [
                        ("Grid study enabled", grid.get("study_enabled")),
                        ("POC bus", poc.get("bus_name")),
                        (
                            "POC voltage (kV)",
                            poc.get("nominal_kv") or grid.get("poc_voltage_kv"),
                        ),
                        (
                            "Plant rating (MVA)",
                            grid.get("plant_rating_mva") or poc.get("plant_rated_mva"),
                        ),
                        ("Source fault (MVA)", grid.get("source_fault_level_mva")),
                        ("Thevenin SCC min (MVA)", thev.get("short_circuit_mva_min")),
                        ("Assumption basis", thev.get("assumption_basis")),
                        (
                            "Substation (capex line)",
                            _lookup(capex, "breakdown.substation_usd"),
                        ),
                        (
                            "Grid connection (capex line)",
                            _lookup(capex, "breakdown.grid_connection_usd"),
                        ),
                    ]
                ),
            }
        )

    tariff = _as_map(config.get("tariff"))
    if tariff or _lookup(config, "tariff.lkr_per_kwh") is not None:
        sections.append(
            {
                "title": "Tariff & offtake",
                "rows": _yaml_rows(
                    [
                        ("LKR/kWh", tariff.get("lkr_per_kwh")),
                        ("Tariff type", tariff.get("tariff_type")),
                        ("Offtaker", tariff.get("offtaker")),
                        (
                            "Escalable O&M (LKR/kWh)",
                            tariff.get("escalable_om_lkr_per_kwh"),
                        ),
                    ]
                ),
            }
        )

    if financing:
        sections.append(
            {
                "title": "Financing (headline)",
                "rows": _yaml_rows(
                    [
                        ("Debt ratio", financing.get("debt_ratio")),
                        ("Debt sizing", financing.get("debt_sizing")),
                        ("Tenor (years)", financing.get("tenor_years")),
                        ("Interest-only (years)", financing.get("interest_only_years")),
                        ("Nominal rate", financing.get("interest_rate_nominal")),
                        ("Construction periods", financing.get("construction_periods")),
                        ("Balloon treatment", financing.get("balloon_treatment")),
                    ]
                ),
            }
        )

    items = _as_map(readiness.get("items"))
    if items:
        dev_rows: List[List[str]] = []
        for key in ("epc", "grid_connection", "ppa", "financing", "permits", "land"):
            entry = items.get(key)
            if isinstance(entry, Mapping):
                dev_rows.append(
                    [
                        key.replace("_", " "),
                        f"{entry.get('status', '?')}: {entry.get('note', '')}".strip(),
                    ]
                )
        if dev_rows:
            sections.append({"title": "Development / EPC readiness", "rows": dev_rows})

    return [s for s in sections if s.get("rows")]


def list_scenarios(
    directory: Optional[Path] = None,
    *,
    bundle_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Summarise every scenario YAML in ``directory`` plus bundles when default."""
    folder = Path(directory or SCENARIO_DIR)
    candidates = sorted(folder.glob("*.yaml"))
    include_bundles = bundle_dir is not None or (
        folder.resolve() == SCENARIO_DIR.resolve()
    )
    if include_bundles:
        bdir = Path(bundle_dir or BUNDLE_DIR)
        if bdir.is_dir():
            candidates.extend(sorted(bdir.glob("*.yaml")))
    candidates.sort(key=lambda p: p.name)
    rows: List[Dict[str, Any]] = []
    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(config, Mapping) or not isinstance(
            config.get("project"), Mapping
        ):
            continue
        try:
            config = with_study_figures(config)
        except WakeBasisError:
            continue
        project = config["project"]
        technologies = _scenario_technologies(config)
        latitude, longitude = _era5_coordinates(config)
        try:
            members = bundle_member_paths(config, scenario_dir=folder)
        except ValueError:
            continue
        is_bundle = bool(members)
        if is_bundle:
            yaml_full = merged_yaml_full_sections_for_bundle(config, folder)
        else:
            yaml_full = scenario_yaml_full_sections(
                path, config=config, member_label=path.name
            )
        bundle_block = {}
        raw_intake = config.get("run_intake")
        if isinstance(raw_intake, Mapping) and isinstance(
            raw_intake.get("bundle"), Mapping
        ):
            bundle_block = dict(raw_intake["bundle"])
        rows.append(
            {
                "file": path.name,
                "name": str(project.get("name") or path.stem),
                "location": str(project.get("location") or ""),
                "latitude": latitude,
                "longitude": longitude,
                "needs_site_coordinates": site_coordinates_required(config),
                "technologies": technologies,
                "capacity_mw": project.get("capacity_mw"),
                "tariff_lkr_per_kwh": _lookup(config, "tariff.lkr_per_kwh"),
                "yaml_sections": scenario_yaml_intake_sections(config),
                "yaml_full_sections": yaml_full,
                "is_bundle": is_bundle,
                "bundle_members": [member.name for _role, member in members],
                "bundle_meta": bundle_block,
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
            "gate_subject": GATE_SUBJECT_MAP[q.gate_id],
            "gate_work_item": GATE_ISSUE_MAP[q.gate_id],
            "decision_id_note": (
                f"Decision id {q.decision_id!s} stores your answer in the intake record; "
                f"runtime gate {q.gate_id} ({GATE_ISSUE_MAP[q.gate_id]}) is enforced by "
                "ann_c_evidence_submission_guard on the scenario YAML."
            ),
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
        if (status == "not_available") != (
            f.kind == "document" and value == NOT_AVAILABLE
        ):
            raise RunIntakeError(
                f"{f.id}: status and value must both say '{NOT_AVAILABLE}', and only "
                "for a document question"
            )
        if status == "provided" and value == UNANSWERED:
            if f.kind == "document":
                raise RunIntakeError(f"{f.id}: 'provided' needs the document")
            if f.applies in TERM_APPLIES:
                raise RunIntakeError(f"{f.id}: 'provided' needs a value")
        if status == "from_scenario":
            if f.id not in prefill:
                raise RunIntakeError(f"{f.id}: the scenario holds no value for it")
            if value != prefill[f.id]:
                raise RunIntakeError(f"{f.id}: value differs from the scenario's")
        out[f.id] = {"status": status, "value": value}
    contract_answers = [
        f.id
        for f in cat.fields
        if f.applies == "bess_contract" and out[f.id]["status"] != "synthetic"
    ]
    if contract_answers and scenario_config is not None:
        extra = set(contract_answers) - set(contract_questions(cat, scenario_config))
        if extra:
            raise RunIntakeError(
                f"{sorted(extra)}: the scenario's battery contract does not ask this"
            )
    draw = date.fromisoformat(out["vat_bridge.draw_date"]["value"])
    recovery = date.fromisoformat(out["vat_bridge.recovery_date"]["value"])
    if recovery <= draw:
        raise RunIntakeError("vat_bridge.recovery_date must be after the draw date")
    a_min = float(out["wind_era5.alpha_min"]["value"])
    a_def = float(out["wind_era5.alpha_default"]["value"])
    a_max = float(out["wind_era5.alpha_max"]["value"])
    if not (a_min <= a_def <= a_max):
        raise RunIntakeError(
            "wind_era5 must satisfy alpha_min <= alpha_default <= alpha_max"
        )
    start_year = int(out["wind_era5.start_year"]["value"])
    end_year = int(out["wind_era5.end_year"]["value"])
    if start_year > end_year:
        raise RunIntakeError("wind_era5.start_year must be <= wind_era5.end_year")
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
    needs_site = (
        scenario.get("mode") == "existing"
        and scenario_config is not None
        and site_coordinates_required(scenario_config)
    )
    site = _parse_site_coordinates(
        submission.get("site_coordinates"), required=needs_site
    )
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
        and cat.field(fid).applies
        not in (
            "now",
            "emitter_gate",
            "scenario_physical",
            *DOCUMENT_APPLIES,
            *TERM_APPLIES,
        )
    ]
    gates = [
        fid
        for fid, a in out.items()
        if cat.field(fid).applies == "emitter_gate" and a["status"] != "synthetic"
    ]
    evidence_rows = _clean_override_map(
        submission.get("evidence_row_values"), "evidence_row_values"
    )
    yaml_fields = _clean_override_map(
        submission.get("yaml_field_values"), "yaml_field_values"
    )
    record: Dict[str, Any] = {
        "schema": RECORD_SCHEMA,
        "catalog_sha256": cat.sha256,
        "scenario": dict(scenario),
        # What the answers were given against, so a proposed scenario file is never built
        # on a file that has changed since (analytics/scenario_proposal.py).
        "scenario_config_sha256": (
            None if scenario_config is None else config_sha256(scenario_config)
        ),
        "answers": out,
        "ann_answers": ann,
        "site_coordinates": site,
        "evidence_row_values": evidence_rows,
        "yaml_field_values": yaml_fields,
        "summary": {
            **counts,
            "registers_pending_admission": pending,
            "deferred_answers": deferred,
            "emitter_inputs_named": gates,
            "document_answers": {
                f.id: document_source(out[f.id]["value"])
                for f in cat.fields
                if f.kind == "document"
            },
            "terms_recorded_only": [
                f.id
                for f in cat.fields
                if f.applies == "recorded_term" and out[f.id]["status"] == "provided"
            ],
            "site_coordinates_supplied": site is not None,
        },
        "finance_eligible": False,
    }
    record["record_sha256"] = config_sha256({"run_intake_record": record})
    return record


def _clean_override_map(raw: Any, name: str) -> Dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise RunIntakeError(f"{name} must be an object")
    cleaned: Dict[str, Any] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise RunIntakeError(f"{name} keys must be non-empty strings")
        if val is not None and not isinstance(val, (str, int, float, bool)):
            raise RunIntakeError(f"{name}[{key!r}] must be a scalar value")
        cleaned[key] = val
    return cleaned


def _resolve_existing_scenario_file(
    raw_name: Any, *, scenario_dir: Path, bundle_dir: Optional[Path] = None
) -> Path:
    name = str(raw_name or "").strip()
    if not name or Path(name).name != name or name in (".", ".."):
        raise RunIntakeError(f"invalid scenario file name: {raw_name!r}")
    dirs = [scenario_dir]
    if bundle_dir is not None:
        dirs.append(bundle_dir)
    for base in dirs:
        candidate = base / name
        if candidate.is_symlink():
            raise RunIntakeError(f"scenario symlink refused: {name}")
        if candidate.is_file():
            if not candidate.resolve().is_relative_to(base.resolve()):
                raise RunIntakeError(f"scenario path escapes directory: {name}")
            return candidate
    raise RunIntakeError(f"scenario file missing on disk: {name}")


def persist_intake_submission(
    submission: Mapping[str, Any],
    repo_root: Path,
    *,
    catalog: Optional[IntakeCatalog] = None,
    scenario_dir: Optional[Path] = None,
    runtime_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Save submission JSON and built intake record under ``outputs/run_intake/``."""
    root = Path(repo_root).resolve()
    scen_dir = Path(scenario_dir or (root / "scenarios"))
    bdir = root / "config" / "run_intake" / "bundles"
    scenario_block = submission.get("scenario")
    scenario_config: Optional[Mapping[str, Any]] = None
    if isinstance(scenario_block, Mapping) and scenario_block.get("mode") == "existing":
        scenario_path = _resolve_existing_scenario_file(
            scenario_block.get("file"),
            scenario_dir=scen_dir,
            bundle_dir=bdir if bdir.is_dir() else None,
        )
        loaded = load_unique_yaml(
            scenario_path.read_text(encoding="utf-8"), scenario_path
        )
        scenario_config = (
            with_study_figures(loaded) if isinstance(loaded, Mapping) else {}
        )
    record = build_intake_record(
        submission, catalog=catalog, scenario_config=scenario_config
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    out_dir = Path(runtime_dir or (root / "outputs" / "run_intake"))
    out_dir.mkdir(parents=True, exist_ok=True)
    sub_text = json.dumps(dict(submission), indent=2, sort_keys=True) + "\n"
    rec_text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    sub_stamped = out_dir / f"run_intake.submission.{stamp}.json"
    rec_stamped = out_dir / f"run_intake.record.{stamp}.json"
    sub_stamped.write_text(sub_text, encoding="utf-8")
    rec_stamped.write_text(rec_text, encoding="utf-8")
    sub_latest = out_dir / "run_intake.submission.json"
    rec_latest = out_dir / "run_intake.record.json"
    sub_latest.write_text(sub_text, encoding="utf-8")
    rec_latest.write_text(rec_text, encoding="utf-8")
    return {
        "submission_stamped": str(sub_stamped),
        "record_stamped": str(rec_stamped),
        "submission_latest": str(sub_latest),
        "record_latest": str(rec_latest),
        "summary": record.get("summary", {}),
    }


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


def apply_intake_to_plan(
    plan: Any,
    record: Mapping[str, Any],
    *,
    allow_real_register_admission: bool = False,
    allow_bytes_admission_enabled: bool = False,
) -> Any:
    """Return ``plan`` with every non-synthetic answer replacing its one term.

    An all-synthetic record returns a plan equal to ``plan``. Only answers whose field
    ``applies: now`` can change the run today unless real cost-register admission is
    enabled in ``config/ann_c/real_register_lane.yaml`` (or test overrides are set).
    A record holding any other deferred answer raises :class:`IntakeNotWiredError`
    naming those answers.
    """
    from analytics.contracts.ann_c_joint_mc import SyntheticJointMcPlan

    if type(plan) is not SyntheticJointMcPlan:
        raise RunIntakeError("a SyntheticJointMcPlan is required")
    verify_intake_record(record)
    deferred = list(record["summary"]["deferred_answers"])
    pending_registers = list(record["summary"].get("registers_pending_admission", ()))
    pending_set = set(pending_registers)
    other_deferred = [fid for fid in deferred if fid not in pending_set]
    if other_deferred:
        raise IntakeNotWiredError(
            "these answers are recorded but cannot change the run yet (see each "
            f"field's 'applies'); keep them synthetic to run now: {other_deferred}"
        )
    req: Dict[str, Any] = {}
    if pending_registers:
        from analytics.contracts.ann_c_real_register_lane import (
            committed_real_register_lane,
        )

        if not allow_real_register_admission and not (
            committed_real_register_lane().admission_enabled
        ):
            raise IntakeNotWiredError(
                "these answers are recorded but cannot change the run yet (see each "
                f"field's 'applies'); keep them synthetic to run now: {deferred}"
            )
        from analytics.contracts.ann_c_real_register_producer import (
            ingest_admitted_cost_registers_from_record,
        )

        req["admitted_registers"] = ingest_admitted_cost_registers_from_record(
            record,
            allow_admission_enabled=allow_real_register_admission,
            allow_bytes_admission_enabled=allow_bytes_admission_enabled,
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

    int_terms = {
        "restoration_terminal_lkr",
        "revised_terminal_lkr",
        "annual_additional_lease_lkr",
        "debt_face_lkr",
        "revision_year",
    }
    changes: Dict[str, Any] = {}
    for term in _STRESS_TERMS:
        fid = f"accounting_stress.{term}"
        if _changed(record, fid):
            value = _value(record, fid)
            if (
                term in int_terms
                and isinstance(value, (int, float))
                and float(value).is_integer()
            ):
                changes[term] = int(value)
            elif type(value) is int:
                changes[term] = value
            else:
                changes[term] = _frac(value)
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


def _fmt_display(value: Any) -> str:
    """Format a catalog value for display on the questionnaire."""
    if isinstance(value, list):
        return ", ".join(str(x) for x in value)
    if isinstance(value, dict):
        path = value.get("path")
        return str(path if path is not None else value)
    return str(value)


#: What the three answers to a document question say on the page.
DOCUMENT_CHOICES: Mapping[str, str] = {
    "synthetic": "Not answered yet (the result uses a labelled placeholder)",
    "not_available": "Not available (the result uses a labelled placeholder)",
    "provided": "I have the document",
}
#: The same for an independent review, which no placeholder can replace (#1991).
REVIEW_CHOICES: Mapping[str, str] = {
    "synthetic": "Not answered yet (the review shows as not done)",
    "not_available": "Not available (the review shows as not done)",
    "provided": "I have the signed review",
}


def document_choices(f: IntakeField) -> Mapping[str, str]:
    """What the three answers to this document question say."""
    return REVIEW_CHOICES if f.applies == "feasibility_review" else DOCUMENT_CHOICES


#: What an open or accepted lender-term question says on the page.
TERM_CHOICES: Mapping[str, str] = {
    "synthetic": "Not answered yet (the scenario's value stays, labelled as it is)",
    "from_scenario": "Keep the scenario's value, labelled as it is",
}


def document_inputs(f: IntakeField) -> List[Tuple[str, str]]:
    """The inputs of one document question, as (part, label) pairs."""
    return [
        ("issuer", "Who issued it"),
        ("issue_date", "Date issued (YYYY-MM-DD)"),
        ("valid_until", "Valid until (YYYY-MM-DD)"),
        ("path", "Full path of the file, kept outside this repository"),
        ("sha256", "SHA-256 of the file (64 lowercase hex)"),
    ] + [(f"terms.{spec.name}", spec.label) for spec in f.terms]


def _register_template(field_id: str) -> Optional[Dict[str, str]]:
    """The blank file to download for a cost, feeder data, accounting or feasibility question."""
    section, _, item_id = field_id.partition(".")
    if section == "feeder_data":
        from analytics.grid.feeder_package import item_template, load_feeder_items

        return {
            "package": f"Feeder data: {load_feeder_items().item(item_id).label}",
            "file": f"feeder_{item_id}.yaml",
            "text": item_template(item_id),
        }
    if section == "accounting_determinations":
        from analytics.accounting_determinations import (
            determination_template,
            load_determinations,
        )

        found = {item.question: item for item in load_determinations()}[item_id]
        return {
            "package": f"{found.acc_id}: {found.label}",
            "file": f"accounting_{item_id}.yaml",
            "text": determination_template(item_id),
        }
    if section == "feasibility_inputs":
        from analytics.feasibility_inputs import (
            answer_template,
            load_feasibility_inputs,
        )

        inputs, reviews = load_feasibility_inputs()
        labels = {item.id: item.label for item in inputs}
        labels |= {item.id: item.label for item in reviews}
        return {
            "package": labels[item_id],
            "file": f"feasibility_{item_id}.yaml",
            "text": answer_template(item_id),
        }
    from analytics.cost_package_registers import package_for_field, template_path

    package = package_for_field(field_id)
    path = template_path(package) if package is not None else None
    if package is None or path is None:
        return None
    return {
        "package": f"Cost package {package.number}: {package.name}",
        "file": path.name,
        "text": path.read_text(encoding="utf-8"),
    }


def _render_fields_html(cat: IntakeCatalog, *, prefill: Mapping[str, Any]) -> str:
    """Server-render questionnaire rows so help text survives if JavaScript is blocked."""
    parts: list[str] = []
    for sec in cat.sections:
        sec_fields = [f for f in cat.fields if f.section == sec["id"]]
        if not sec_fields:
            continue
        parts.append("<fieldset>")
        parts.append(f"<legend>{html.escape(sec['label'])}</legend>")
        parts.append(f'<p class="muted">{html.escape(sec["help"])}</p>')
        for f in sec_fields:
            has_pre = f.id in prefill
            name = "st_" + re.sub(r"[^a-z0-9]", "_", f.id, flags=re.I)
            syn = html.escape(_fmt_display(f.synthetic))
            fid = html.escape(f.id)
            parts.append(f'<div class="row" data-id="{fid}">')
            parts.append(
                f"<div><label>{html.escape(f.label)}</label> "
                f'<span class="tag">{fid} [{html.escape(f.unit)}]</span></div>'
            )
            parts.append(
                f'<p class="asks"><strong>Asks:</strong> {html.escape(f.asks)}</p>'
            )
            parts.append(
                f'<p class="calc"><strong>Calculates:</strong> '
                f"{html.escape(f.calculates)}</p>"
            )
            parts.append(
                f'<p class="calc applies"><strong>When it applies:</strong> '
                f"{html.escape(APPLIES_TEXT[f.applies])}</p>"
            )
            parts.append('<div class="choices">')
            if f.kind == "document":
                keep = document_choices(f)["synthetic"]
            elif f.applies in TERM_APPLIES:
                keep = TERM_CHOICES["synthetic"]
            else:
                keep = f"Keep synthetic ({syn})"
            parts.append(
                f'<label><input type="radio" name="{name}" value="synthetic" checked> '
                f"{keep}</label>"
            )
            if f.kind == "document":
                parts.append(
                    f'<label><input type="radio" name="{name}" value="not_available"> '
                    f"{document_choices(f)['not_available']}</label>"
                )
            if has_pre:
                pre_v = html.escape(_fmt_display(prefill[f.id]))
                parts.append(
                    f'<label><input type="radio" name="{name}" value="from_scenario"> '
                    f"Use scenario value ({pre_v})</label>"
                )
            provided_label = {
                "evidence": "Name a register file",
                "document": document_choices(f)["provided"],
            }.get(f.kind, "Enter my own value")
            parts.append(
                f'<label><input type="radio" name="{name}" value="provided"> '
                f"{html.escape(provided_label)}</label>"
            )
            parts.append("</div>")
            hide_ctl = f.kind not in ("choice", "bool")
            parts.append(f'<div class="ctl"{" hidden" if hide_ctl else ""}>')
            if f.kind == "evidence":
                parts.append(
                    '<input class="path" placeholder="Register file path">'
                    '<input class="sha" placeholder="SHA-256 of the file (64 lowercase hex)">'
                )
            elif f.kind == "document":
                for part, label in document_inputs(f):
                    parts.append(
                        f"<label>{html.escape(label)}"
                        f'<input class="doc" data-part="{html.escape(part)}"></label>'
                    )
            elif f.kind in ("choice", "bool"):
                opts = ["true", "false"] if f.kind == "bool" else list(f.choices)
                parts.append('<select class="val" disabled>')
                for choice in opts:
                    esc = html.escape(str(choice))
                    sel = " selected" if str(choice) == str(f.synthetic) else ""
                    parts.append(f'<option value="{esc}"{sel}>{esc}</option>')
                parts.append("</select>")
            else:
                placeholder = (
                    "low, high"
                    if f.kind == "range"
                    else ("YYYY-MM-DD" if f.kind == "date" else "")
                )
                val = html.escape(_fmt_display(f.synthetic))
                ph = html.escape(placeholder)
                parts.append(f'<input class="val" placeholder="{ph}" value="{val}">')
            parts.append("</div></div>")
        parts.append("</fieldset>")
    return "\n".join(parts)


_CSS = """
:root{--fg:#1d2430;--muted:#5b6575;--line:#d9dee6;--accent:#1f5fae;--bg:#fff;--soft:#f5f7fa}
@media (prefers-color-scheme:dark){:root{--fg:#e7ebf0;--muted:#a3acb9;--line:#39414d;
--accent:#7fb0ef;--bg:#161a20;--soft:#1f252d}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;color:var(--fg);
background:var(--bg)}main{max-width:1500px;margin:0 auto;padding:24px}
h1{font-size:1.5rem;margin:0 0 4px}h2{font-size:1.1rem;margin:0 0 8px}
#scenario-info h4{font-size:.95rem;margin:14px 0 6px;font-weight:600}
#scenario-info dl{margin:0 0 8px}
.yaml-nav{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:10px 0}
.yaml-nav select{max-width:100%;flex:1 1 280px}
pre.yaml-src{font-family:ui-monospace,monospace;font-size:.78rem;line-height:1.35;
white-space:pre-wrap;word-break:break-word;max-height:520px;overflow:auto;border:1px solid
var(--line);border-radius:6px;padding:10px;background:var(--soft)}
.yaml-pager{display:flex;gap:10px;align-items:center;margin:8px 0 14px}
details.digest{margin:12px 0}
.wizard-nav{display:flex;gap:12px;align-items:center;margin:18px 0 24px}
.wizard-nav .spacer{flex:1}
#delete-screen[hidden]{display:none!important}
#delete-screen{position:fixed;inset:0;background:rgba(0,0,0,.45);display:flex;align-items:center;
justify-content:center;padding:20px;z-index:50}
#delete-screen-inner{max-width:720px;max-height:90vh;overflow:auto;background:var(--bg);border:1px solid
var(--line);border-radius:10px;padding:18px 20px}
.delete-checks label{display:block;margin:6px 0}
.checklist input.row-val-input{width:100%;min-width:8rem}
.checklist td code{font-size:.8rem;word-break:break-word}
.checklist td.explain,.checklist td.provenance{font-size:.82rem;min-width:16rem;max-width:28rem;line-height:1.35}
.table-wrap{overflow-x:auto;margin:10px 0}
table.checklist{width:100%;min-width:72rem;border-collapse:collapse;font-size:.88rem;margin:0}
table.checklist th,table.checklist td{border:1px solid var(--line);padding:6px 8px;vertical-align:top}
h3.gate-title{font-size:1rem;margin:0 0 6px;font-weight:600}
p.gate-meta{font-size:.9rem;color:var(--muted);margin:0 0 8px}p.gate-meta code{font-size:.85em}
.site-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:10px 0 4px}
@media (max-width:700px){.site-grid{grid-template-columns:1fr}}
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
.warn{border:1px solid #c45c26;background:#fff4ec;color:#5c2e12;border-radius:8px;padding:12px 14px;
margin:0 0 18px;font-size:.95rem}.warn code{font-size:.9em}
select.val:disabled{opacity:.75;cursor:not-allowed}
#scenario{display:block;width:100%;max-width:100%;margin:10px 0;font:inherit}
"""

_JS = RUN_INTAKE_WIZARD_SCRIPT


def render_intake_html(
    catalog: Optional[IntakeCatalog] = None,
    scenarios: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    selected: Optional[str] = None,
    intake_assistant_mode: bool = False,
    scenario_dir: Optional[Path] = None,
    csrf_token: Optional[str] = None,
) -> str:
    """Render the guided intake wizard (scenario, ANN Q&A, questionnaire)."""
    cat = catalog or load_intake_catalog()
    folder = Path(scenario_dir or SCENARIO_DIR)
    rows = list(list_scenarios(folder) if scenarios is None else scenarios)
    files = [str(s["file"]) for s in rows]
    if selected is not None and selected not in files:
        raise RunIntakeError(f"selected scenario {selected!r} is not in the list")
    chosen = selected or (files[0] if files else None)
    evidence_guides = {
        str(s["file"]): build_scenario_evidence_guides(
            str(s["file"]), s["config"], folder
        )
        for s in rows
    }
    enriched_questions: Dict[str, List[Dict[str, Any]]] = {
        str(s["file"]): [
            augment_ann_question_plain(q, evidence_guides[str(s["file"])])
            for q in ann_questions(s["config"])
        ]
        for s in rows
    }
    enriched_questions[NEW_SCENARIO] = [
        augment_ann_question_plain(q, {"gates": {}}) for q in ann_questions(None)
    ]
    evidence_report = evaluate_step2_evidence_guards()
    evidence_guards_html = render_step2_evidence_guards_html(evidence_report)
    payload = {
        "submission_schema": SUBMISSION_SCHEMA,
        "catalog_sha256": cat.sha256,
        "glossary": GLOSSARY,
        "document_choices": dict(DOCUMENT_CHOICES),
        "review_choices": dict(REVIEW_CHOICES),
        "term_choices": dict(TERM_CHOICES),
        "protected_scenarios": list(protected_scenario_files()),
        "intake_assistant_mode": intake_assistant_mode,
        "evidence_guides": evidence_guides,
        "evidence_guards_initial": evidence_report.to_dict(),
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
                "inputs": document_inputs(f) if f.kind == "document" else [],
                "applies": APPLIES_TEXT[f.applies],
                "register_template": _register_template(f.id),
                "is_term": f.applies in TERM_APPLIES,
                "by_contract": f.applies == "bess_contract",
                "is_review": f.applies == "feasibility_review",
                "plain_help": field_plain_help(
                    f.id, f.label, f.asks, APPLIES_TEXT[f.applies]
                ),
            }
            for f in cat.fields
        ],
        "scenario_order": files,
        "scenarios": [{k: v for k, v in s.items() if k != "config"} for s in rows],
        "prefill": {
            str(s["file"]): prefill_from_scenario(cat, s["config"]) for s in rows
        },
        "present_terms": {
            str(s["file"]): present_terms(cat, s["config"]) for s in rows
        },
        "contract_questions": {
            str(s["file"]): contract_questions(cat, s["config"]) for s in rows
        },
        "questions": enriched_questions,
        "power_curves": list_power_curve_catalog(),
        "grid_poi_options": list_grid_poi_catalog(),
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
    serve_hint = f"<code>{html.escape(_SERVE_CMD)}</code>"
    csrf_meta = (
        f'<meta name="run-intake-csrf" content="{html.escape(csrf_token, quote=True)}">'
        if csrf_token
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{csrf_meta}<title>Run intake</title><style>{_CSS}</style></head>
<body><main>
<div id="file-warn" class="warn" hidden><strong>Use the intake assistant, not a raw file link.</strong>
Browsers block parts of this form on <code>file://</code>. From the repository root run
{serve_hint} then open the URL shown in the terminal.</div>
<div id="js-warn" class="warn" hidden></div>
<h1>Run intake</h1>
<p class="lede">A step-by-step form for project data, evidence notes, and your input values.
Abbreviations are explained on each page. Nothing here makes outputs bankable or lender-ready.</p>
<section class="panel" id="wizard">
<h2 id="step-title">Before you start</h2>
<p id="step-counter" class="muted"></p>
<div id="wizard-body"></div>
<div class="wizard-nav">
<button type="button" id="prev">Back</button>
<span class="spacer"></span>
<button type="button" class="primary" id="next">Continue</button>
</div>
</section>
{evidence_guards_html}
<div id="chrome-storage" hidden>
<select id="scenario" aria-label="Scenario file">{options}</select>
<div id="ann-storage" hidden></div>
<div id="fields-root" hidden></div>
<div id="site-panel" hidden>
<h3>Site coordinates (map location)</h3>
<p class="muted">Decimal degrees for weather screening because this scenario file has no
ERA5 latitude/longitude yet.</p>
<div class="site-grid">
<label>Latitude<input id="site-lat" type="number" step="any" placeholder="e.g. 8.15"></label>
<label>Longitude<input id="site-lon" type="number" step="any" placeholder="e.g. 79.77"></label>
</div>
</div>
<div id="finish-panel" hidden>
<p class="muted"><strong>Finish</strong> downloads your answers and saves them on this computer
(<code>run_intake.submission.json</code> plus a validated <code>run_intake.record.json</code>).
</p>
<textarea class="out" id="out" readonly aria-label="Saved answers"></textarea>
<div id="finish-status" class="muted"></div>
<p><button type="button" id="download">Download my answers only</button></p>
</div>
</div>
<div id="delete-screen" hidden><div id="delete-screen-inner">
<h2>Confirm removal on this computer</h2>
<div id="delete-screen-body"></div>
<p><button type="button" id="confirm-delete" class="primary">Confirm delete</button>
<button type="button" id="cancel-delete">Cancel</button></p>
</div></div>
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
    "site_coordinates_required",
    "apply_intake_to_plan",
    "apply_intake_to_scenario",
    "SCENARIO_PHYSICAL_PATHS",
    "build_intake_record",
    "check_value",
    "list_scenarios",
    "load_intake_catalog",
    "persist_intake_submission",
    "prefill_from_scenario",
    "render_intake_html",
    "synthetic_submission",
    "verify_intake_record",
]
