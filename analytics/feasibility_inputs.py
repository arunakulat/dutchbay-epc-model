"""The outside evidence and independent reviews behind any scenario's feasibility (#1991).

The run questionnaire asks for each missing input as a filled-in file kept outside the
repository. The report shows it as real, as an estimate or as a named placeholder. The
three specialist reviews have no placeholder: each one is not done until a named reviewer's
signed record for this exact scenario exists.

Nothing here changes a figure or qualifies a study. A file is matched to its SHA-256 and is
not authenticated (#2679), reliance stays with the owner and #1110, and no wind source is
accepted here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from math import isfinite
from pathlib import Path
from typing import Any, Final

import yaml

from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    EvidenceDocumentError,
    document_source,
    parse_document,
    read_answer_file,
    verify_document,
    verify_file,
)

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
CATALOG_PATH: Final = REPO_ROOT / "config" / "run_intake" / "feasibility_inputs.yaml"
CATALOG_SCHEMA: Final = "dutchbay.feasibility_inputs.v1"
INPUT_SCHEMA: Final = "dutchbay.feasibility_input.v1"
REVIEW_SCHEMA: Final = "dutchbay.feasibility_review.v1"
#: The scenario's block, and the section of the run questionnaire.
CONFIG_KEY: Final = "feasibility_inputs"

REAL: Final = "real"
ESTIMATED: Final = "estimated"
PLACEHOLDER: Final = "placeholder"
NOT_APPLICABLE: Final = "not_applicable"
DONE: Final = "done"
NOT_DONE: Final = "not_done"
OUTCOMES: Final = ("accepted", "accepted_with_conditions", "not_accepted")
NEEDS: Final = ("battery", "wind")
REVIEWS_NEEDED: Final = 3
STATUS_TEXT: Final[Mapping[str, str]] = {
    REAL: "Real data supplied, not authenticated",
    ESTIMATED: "ESTIMATE supplied, not authenticated",
}
NOTES: Final = (
    "No answer changes a figure or accepts a wind source.",
    "No combination of answers makes a study qualified or bankable. That needs accepted "
    "evidence, all three reviews and the owner's reliance decision (#1110).",
    "The coverage check says that every year with debt service was tested. It does not say "
    "that the cover is enough.",
)
_SOURCE_KEYS: Final = ("prepared_by", "dated", "reference")
_REVIEW_KEYS: Final = (
    "review",
    "reviewer",
    "organisation",
    "independent_of_the_study_team",
    "scenario_sha256",
    "outcome",
    "signed_on",
    "record",
)
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
#: Other names for a generator that is not wind, beside ``finance.tech_types``.
_OTHER_SOURCE_WORDS: Final = frozenset(
    {"pv", "photovoltaic", "hydropower", "hydroelectric"}
)


class FeasibilityInputError(ValueError):
    """A setting, an input file or a review record is not usable."""


@dataclass(frozen=True, slots=True)
class InputSpec:
    """One input that the questionnaire asks for, with its placeholder."""

    id: str
    label: str
    needs: str
    question: str | None
    asks: str
    values: tuple[str, ...]
    documents: tuple[str, ...]
    placeholder_name: str
    placeholder_treatment: str


@dataclass(frozen=True, slots=True)
class ReviewSpec:
    """One independent specialist review. It has no placeholder."""

    id: str
    label: str
    asks: str


@dataclass(frozen=True, slots=True)
class Supplied:
    """What an answer file states. The values and names stay in the file."""

    status: str
    dated: date
    file_sha256: str
    document_sha256: Mapping[str, str]
    scenario_sha256: str | None = None
    reviewer: str | None = None


def _exact(where: str, raw: Any, keys: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise FeasibilityInputError(f"{where} must be a mapping")
    found = {str(key) for key in raw}
    if found != set(keys):
        raise FeasibilityInputError(
            f"{where} has missing={sorted(set(keys) - found)} "
            f"unknown={sorted(found - set(keys))}"
        )
    return raw


def _text(where: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FeasibilityInputError(f"{where} must not be empty")
    return value.strip()


@lru_cache(maxsize=1)
def load_feasibility_inputs() -> tuple[tuple[InputSpec, ...], tuple[ReviewSpec, ...]]:
    """The inputs and the three reviews, from the committed file."""
    name = CATALOG_PATH.name
    raw = _exact(
        name,
        yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8")),
        ("schema", "inputs", "reviews"),
    )
    if raw["schema"] != CATALOG_SCHEMA:
        raise FeasibilityInputError(f"{name}: schema must be {CATALOG_SCHEMA}")
    inputs = []
    for entry in raw["inputs"]:
        where = f"{name}: {entry.get('id')}"
        _exact(
            where,
            entry,
            (
                "id",
                "label",
                "needs",
                "question",
                "asks",
                "values",
                "documents",
                "placeholder",
            ),
        )
        if entry["needs"] not in NEEDS:
            raise FeasibilityInputError(f"{where}: needs must be one of {NEEDS}")
        placeholder = _exact(where, entry["placeholder"], ("name", "treatment"))
        inputs.append(
            InputSpec(
                id=_text(where, entry["id"]),
                label=_text(where, entry["label"]),
                needs=entry["needs"],
                question=entry["question"],
                asks=_text(where, entry["asks"]),
                values=tuple(_text(where, item) for item in entry["values"]),
                documents=tuple(_text(where, item) for item in entry["documents"]),
                placeholder_name=_text(where, placeholder["name"]),
                placeholder_treatment=_text(where, placeholder["treatment"]),
            )
        )
    reviews = []
    for entry in raw["reviews"]:
        where = f"{name}: {entry.get('id')}"
        _exact(where, entry, ("id", "label", "asks"))
        reviews.append(ReviewSpec(**{key: _text(where, entry[key]) for key in entry}))
    ids = [item.id for item in inputs] + [item.id for item in reviews]
    if len(ids) != len(set(ids)) or len(reviews) != REVIEWS_NEEDED:
        raise FeasibilityInputError(
            f"{name} must list each input once and exactly {REVIEWS_NEEDED} reviews"
        )
    return tuple(inputs), tuple(reviews)


def report_requested(config: Mapping[str, Any]) -> bool:
    """Whether the scenario's own YAML asks for the list. Off by default."""
    if CONFIG_KEY not in config:
        return False
    block = _exact(CONFIG_KEY, config[CONFIG_KEY], ("enabled",))
    if not isinstance(block["enabled"], bool):
        raise FeasibilityInputError(f"{CONFIG_KEY}.enabled must be true or false")
    return block["enabled"]


def _day(where: str, value: Any, on: date) -> date:
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            pass
    # A datetime is a date too, and is refused because it is not a plain day.
    if type(value) is not date:
        raise FeasibilityInputError(f"{where} needs a YYYY-MM-DD date")
    if value > on:
        raise FeasibilityInputError(f"{where} is after {on}")
    return value


def _file(where: str, raw: Any, answer_sha256: str) -> str:
    """Check one file named in an answer. Returns its SHA-256."""
    entry = _exact(where, raw, ("path", "sha256"))
    path = Path(_text(f"{where}.path", entry["path"]))
    digest = _text(f"{where}.sha256", entry["sha256"])
    if not path.is_absolute():
        raise FeasibilityInputError(f"{where}.path must be absolute")
    if digest == answer_sha256:
        raise FeasibilityInputError(f"{where} must be the evidence, not this file")
    verify_file(where, path, digest, repo_root=REPO_ROOT)
    return digest


def _value(where: str, value: Any) -> None:
    """A stated value is text, a day or a finite number that is not negative."""
    if type(value) is date:
        return
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not isfinite(value) or value < 0:
            raise FeasibilityInputError(f"{where} must be finite and not negative")
        return
    _text(where, value)


def _read_input(
    spec: InputSpec, raw: Mapping[str, Any], sha256: str, on: date
) -> Supplied:
    where = f"{CONFIG_KEY}.{spec.id}"
    _exact(
        where,
        raw,
        ("schema", "scenarios", "input", "status", "values", "source", "documents"),
    )
    if raw["input"] != spec.id:
        raise FeasibilityInputError(f"{where}: the file is for {raw['input']!r}")
    if raw["status"] not in (REAL, ESTIMATED):
        raise FeasibilityInputError(f"{where}: status must be real or estimated")
    values = _exact(f"{where}: values", raw["values"], spec.values)
    for name in spec.values:
        _value(f"{where}: {name}", values[name])
    source = _exact(f"{where}: source", raw["source"], _SOURCE_KEYS)
    for name in ("prepared_by", "reference"):
        _text(f"{where}: {name}", source[name])
    documents = _exact(f"{where}: documents", raw["documents"], spec.documents)
    digests = {
        name: _file(f"{where}: {name}", documents[name], sha256)
        for name in spec.documents
    }
    if len(set(digests.values())) != len(digests):
        raise FeasibilityInputError(f"{where}: one file is given for two documents")
    return Supplied(
        status=raw["status"],
        dated=_day(f"{where}: dated", source["dated"], on),
        file_sha256=sha256,
        document_sha256=digests,
    )


def _read_review(
    spec: ReviewSpec, raw: Mapping[str, Any], sha256: str, on: date
) -> Supplied:
    where = f"{CONFIG_KEY}.{spec.id}"
    _exact(where, raw, ("schema", "scenarios", *_REVIEW_KEYS))
    if raw["review"] != spec.id:
        raise FeasibilityInputError(f"{where}: the file is for {raw['review']!r}")
    reviewer = _text(f"{where}: reviewer", raw["reviewer"])
    _text(f"{where}: organisation", raw["organisation"])
    if raw["independent_of_the_study_team"] is not True:
        raise FeasibilityInputError(f"{where}: the reviewer must be independent")
    if raw["outcome"] not in OUTCOMES:
        raise FeasibilityInputError(f"{where}: outcome must be one of {OUTCOMES}")
    subject = raw["scenario_sha256"]
    if not isinstance(subject, str) or not _SHA256.fullmatch(subject):
        raise FeasibilityInputError(
            f"{where}: scenario_sha256 must be 64 lowercase hex"
        )
    return Supplied(
        status=raw["outcome"],
        dated=_day(f"{where}: signed_on", raw["signed_on"], on),
        file_sha256=sha256,
        document_sha256={"record": _file(f"{where}: record", raw["record"], sha256)},
        scenario_sha256=subject,
        reviewer=reviewer,
    )


def supplied_answers(
    answers: Mapping[str, Any], *, scenario: str, on: date
) -> dict[str, Supplied]:
    """Every input and review that the questionnaire supplies, checked against its files."""
    inputs, reviews = load_feasibility_inputs()
    input_specs = {item.id: item for item in inputs}
    review_specs = {item.id: item for item in reviews}
    found: dict[str, Supplied] = {}
    for name, answer in answers.items():
        where = f"{CONFIG_KEY}.{name}"
        if name not in input_specs and name not in review_specs:
            raise FeasibilityInputError(f"{where} is not a question")
        if document_source(answer) != SUPPLIED:
            continue
        try:
            document = parse_document(where, answer, ())
            verify_document(where, document, on=on, repo_root=REPO_ROOT)
            raw = read_answer_file(
                where, Path(document.path), document.sha256, repo_root=REPO_ROOT
            )
            if not isinstance(raw, Mapping):
                raise FeasibilityInputError(f"{where}: the file must be a mapping")
            schema = INPUT_SCHEMA if name in input_specs else REVIEW_SCHEMA
            if "schema" not in raw or raw["schema"] != schema:
                raise FeasibilityInputError(f"{where}: schema must be {schema}")
            covers = raw["scenarios"] if "scenarios" in raw else None
            if not isinstance(covers, list) or scenario not in covers:
                raise FeasibilityInputError(f"{where} does not name {scenario!r}")
            if name in input_specs:
                found[name] = _read_input(input_specs[name], raw, document.sha256, on)
            else:
                found[name] = _read_review(review_specs[name], raw, document.sha256, on)
        except EvidenceDocumentError as exc:
            raise FeasibilityInputError(str(exc)) from exc
    people = [
        " ".join(found[name].reviewer.casefold().split())  # type: ignore[union-attr]
        for name in review_specs
        if name in found
    ]
    records = [
        found[name].document_sha256["record"] for name in review_specs if name in found
    ]
    if len(people) != len(set(people)) or len(records) != len(set(records)):
        raise FeasibilityInputError(
            "each review needs its own reviewer and its own signed record"
        )
    return found


def reviewed_scenario_sha256(config: Mapping[str, Any]) -> str:
    """The digest that a signed review names: everything in the scenario as run.

    A questionnaire answer that changes the scenario also writes the record's own digest
    into it. That digest changes when the review itself is added to the record, so it is
    left out here. The answers that the run applied stay in.
    """
    from analytics.lender_terms import BLOCK
    from analytics.run_manifest import config_sha256

    judged = dict(config)
    if isinstance(judged.get(BLOCK), Mapping):
        judged[BLOCK] = {k: v for k, v in judged[BLOCK].items() if k != "record_sha256"}
    return config_sha256(judged)


def _is_wind(name: str, block: Mapping[str, Any]) -> bool:
    """Whether a generator needs wind evidence. A stated type decides before the name.

    Without a known type, whole words decide, and a generator that names no other source
    is taken to be wind, so that a gap is shown and not hidden.
    """
    from finance.tech_types import GENERATION_TYPES, is_generation_type

    kind = str(block["type"]).strip().lower() if "type" in block else ""
    if is_generation_type(kind):
        return kind == "wind"
    words = "_".join(["", *re.findall(r"[a-z]+", f"{name} {kind}".lower()), ""])
    if "_wind_" in words:
        return True
    others = (GENERATION_TYPES - {"wind"}) | _OTHER_SOURCE_WORDS
    return not any(f"_{other}_" in words for other in others)


def plant_parts(config: Mapping[str, Any]) -> dict[str, bool]:
    """Whether the scenario has a battery and wind turbines.

    A battery is one of the listed technologies, or the option that the scenario carries
    into its headline results. A scenario that lists no technology is taken to have
    turbines, so that the wind evidence is asked for unless it is shown not to be needed.
    """
    from finance.epc_margin import is_epc_only_scenario

    if is_epc_only_scenario(config):
        return {"battery": False, "wind": False}
    from analytics.portfolio.multi_tech_tornado import discover_storage_technologies
    from analytics.storage_headline import declares_headline_option

    storing = set(discover_storage_technologies(config))
    generation = config["generation"] if "generation" in config else None
    listed = (
        generation["technologies"]
        if isinstance(generation, Mapping) and "technologies" in generation
        else None
    )
    blocks = {
        str(name): block
        for name, block in (listed if isinstance(listed, Mapping) else {}).items()
        if isinstance(block, Mapping)
    }
    return {
        "battery": bool(storing) or declares_headline_option(config),
        "wind": not blocks
        or any(
            _is_wind(name, block)
            for name, block in blocks.items()
            if name not in storing
        ),
    }


def _coverage(debt_result: Mapping[str, Any] | None) -> dict[str, Any]:
    """The model's own answer on whether every debt year was tested. Nobody is asked."""
    from analytics.cfads_qualification_verify import (
        CfadsQualificationError,
        verify_fixed_debt_cfads_qualification,
    )

    row: dict[str, Any] = {
        "question": "Q-CFADS-01",
        "label": "Every year with debt service is in the cover test",
        "answered_by": "the model's own check of this run",
        "rows": 0,
    }
    if not debt_result:
        return row | {"status": NOT_APPLICABLE, "detail": "This run has no debt."}
    try:
        receipt = verify_fixed_debt_cfads_qualification(debt_result, debt_result)
    except CfadsQualificationError as exc:
        return row | {"status": "incomplete", "detail": str(exc)}
    return row | {
        "status": "complete",
        "rows": receipt.covenant_row_count,
        "detail": "Covers the base run. Monte Carlo and P90 runs make the same check "
        "when they run.",
    }


def _grid(feeder_data: Mapping[str, Any] | None) -> dict[str, Any]:
    """The grid question points to the feeder data questions, so nothing is asked twice."""
    row = {
        "question": "Q-CFADS-03",
        "label": "Grid connection data and study",
        "asked_under": "feeder_data",
    }
    if feeder_data is None:
        return row | {
            "status": PLACEHOLDER,
            "status_text": "PLACEHOLDER: no feeder data supplied",
            "open_items": None,
        }
    missing = list(feeder_data["open_items"])
    return row | {
        "status": PLACEHOLDER if missing else REAL,
        "status_text": (
            f"PLACEHOLDER: {len(missing)} feeder data items still open"
            if missing
            else STATUS_TEXT[REAL]
        ),
        "open_items": missing,
    }


def feasibility_inputs_result(
    config: Mapping[str, Any],
    *,
    scenario_sha256: str,
    answers: Mapping[str, Any],
    supplied: Mapping[str, Supplied],
    debt_result: Mapping[str, Any] | None,
    feeder_data: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Each input, review and gate of the study. It never qualifies the study."""
    specs, reviews = load_feasibility_inputs()
    parts = plant_parts(config)
    rows = []
    for item in specs:
        found = supplied[item.id] if item.id in supplied else None
        if found is not None and not parts[item.needs]:
            raise FeasibilityInputError(
                f"{CONFIG_KEY}.{item.id}: the scenario has no {item.needs}"
            )
        answer = answers[item.id] if item.id in answers else UNANSWERED
        if not parts[item.needs]:
            status, text = NOT_APPLICABLE, f"The scenario has no {item.needs}"
        elif found is None:
            status, text = PLACEHOLDER, SOURCE_TEXT[document_source(answer)]
        else:
            status, text = found.status, STATUS_TEXT[found.status]
        rows.append(
            {
                "id": item.id,
                "label": item.label,
                "question": item.question,
                "status": status,
                "status_text": text,
                "placeholder": item.placeholder_name if status == PLACEHOLDER else None,
                "used_in_results": (
                    None if status == NOT_APPLICABLE else item.placeholder_treatment
                ),
                "dated": None if found is None else found.dated.isoformat(),
                "file_sha256": None if found is None else found.file_sha256,
                "document_sha256": (
                    {} if found is None else dict(found.document_sha256)
                ),
            }
        )
    review_rows = []
    for review in reviews:
        found = supplied[review.id] if review.id in supplied else None
        current = found is not None and found.scenario_sha256 == scenario_sha256
        if found is None:
            text = "Not done: no signed record"
        elif not current:
            text = "Not done: the signed record is for another version of the scenario"
        else:
            text = "Signed record supplied, not authenticated"
        review_rows.append(
            {
                "id": review.id,
                "label": review.label,
                "status": DONE if current else NOT_DONE,
                "status_text": text,
                "outcome": found.status if found is not None and current else None,
                "signed_on": (
                    found.dated.isoformat() if found is not None and current else None
                ),
                "file_sha256": None if found is None else found.file_sha256,
            }
        )
    return {
        "scenario_sha256": scenario_sha256,
        "inputs": rows,
        "grid": _grid(feeder_data),
        "coverage": _coverage(debt_result),
        "reviews": review_rows,
        "reliance": {
            "question": "Q-CFADS-04",
            "status": "held",
            "status_text": "Held by the owner under #1110. No answer here can clear it.",
        },
        "counts": {
            status: sum(row["status"] == status for row in rows)
            for status in (REAL, ESTIMATED, PLACEHOLDER, NOT_APPLICABLE)
        }
        | {"reviews_done": sum(row["status"] == DONE for row in review_rows)},
        "notes": list(NOTES),
        "wind_source_accepted": False,
        "qualified": False,
        "finance_eligible": False,
        "bankable": False,
    }


def answer_template(name: str) -> str:
    """A blank answer file for one input or review, to download from the questionnaire."""
    inputs, reviews = load_feasibility_inputs()
    head = [
        "# Fill in every value. Keep this file and its documents outside the repository,",
        "# which is public.",
    ]
    scenarios = "scenarios: []          # file names of the scenarios that it covers"
    for item in inputs:
        if item.id == name:
            lines = [
                f"# {item.label}. {item.asks}",
                *head,
                f"schema: {INPUT_SCHEMA}",
                scenarios,
                f"input: {item.id}",
                "status:                # real or estimated",
                "values:",
                *(f"  {value}:" for value in item.values),
                "source:",
                "  prepared_by:         # person and organisation",
                "  dated:               # date, YYYY-MM-DD",
                "  reference:           # title or number of the evidence",
                "documents:",
            ]
            for document in item.documents:
                lines += [f"  {document}:", "    path:", "    sha256:"]
            return "\n".join(lines) + "\n"
    review = {entry.id: entry for entry in reviews}[name]
    return (
        "\n".join(
            [
                f"# {review.label}. {review.asks}",
                "# The reviewer completes and signs this. Nobody can fill it in for them.",
                *head,
                f"schema: {REVIEW_SCHEMA}",
                scenarios,
                f"review: {review.id}",
                "reviewer:              # full name",
                "organisation:",
                "independent_of_the_study_team:   # true or false",
                "scenario_sha256:       # from the feasibility list of the run reviewed",
                f"outcome:               # {', '.join(OUTCOMES)}",
                "signed_on:             # date, YYYY-MM-DD",
                "record:                # the signed review itself",
                "  path:",
                "  sha256:",
            ]
        )
        + "\n"
    )


__all__ = [
    "CONFIG_KEY",
    "FeasibilityInputError",
    "InputSpec",
    "ReviewSpec",
    "Supplied",
    "answer_template",
    "feasibility_inputs_result",
    "load_feasibility_inputs",
    "plant_parts",
    "report_requested",
    "reviewed_scenario_sha256",
    "supplied_answers",
]
