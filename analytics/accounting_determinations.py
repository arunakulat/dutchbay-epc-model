"""The 12 accounting and tax determinations behind any scenario's results (#2052).

Each determination is a decision that a named accountant or tax adviser must sign for one
legal entity in one jurisdiction. The run questionnaire asks for them one at a time, as a
filled-in file kept outside the repository. Until a signed one arrives, a named placeholder
treatment stands in, and the report says what the model does under it.

Nothing here changes a figure. A real rate or life changes the run only through the
scenario's own YAML, so the income tax rate still has one source, ``tax.corporate_tax_rate``.
No treatment is inferred, for another entity or from another determination. A signed file is
matched to its SHA-256 and is not authenticated, so it never makes a result usable by a
lender (#2679).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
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
CATALOG_PATH: Final = (
    REPO_ROOT / "config" / "run_intake" / "accounting_determinations.yaml"
)
CATALOG_SCHEMA: Final = "dutchbay.accounting_determinations.v1"
ANSWER_SCHEMA: Final = "dutchbay.accounting_determination.v1"
#: The scenario's block, and the section of the run questionnaire.
CONFIG_KEY: Final = "accounting_determinations"
STATUS_SIGNED: Final = "signed_not_authenticated"
STATUS_PLACEHOLDER: Final = "placeholder"
SIGNED_TEXT: Final = "Signed determination supplied, not authenticated"
OTHER_ENTITY_TEXT: Final = "PLACEHOLDER: no determination for this entity"
NO_ENTITY: Final = "PLACEHOLDER: legal entity not stated"
NO_JURISDICTION: Final = "PLACEHOLDER: jurisdiction not stated"
#: A scenario that only builds a plant for a client has a margin and no accounts.
NOT_MODELLED: Final = (
    "not_modelled",
    "This scenario only builds the plant, so the model works out its margin and no "
    "accounts or tax.",
)
NOTES: Final = (
    "No answer changes a figure. A real rate or life changes the run only through the "
    "scenario's YAML.",
    "The placeholder treatment says what the model does. It does not say that a standard "
    "allows it.",
    "No treatment is inferred: debt and tax are not pooled between entities, tariffs are "
    "not blended, and group accounts are not assumed.",
    "No question asks for the chart of accounts, relief under a tax treaty or the external "
    "audit. Agree these with the accountant separately.",
)
#: A rate that the results use only while its switch in the scenario is on.
_SWITCHES: Final = {
    "tax.wht_on_interest_to_nonresidents": "tax.wht_on_interest_enabled",
    "tax.wht_on_dividends": "tax.wht_on_dividends_enabled",
}
#: A single life that the results do not use once the plant's share is stated.
_REPLACED_BY: Final = {"tax.depreciation_years": "tax.plant_capex_share"}
_ROW_KEYS: Final = (
    "determination",
    "entity",
    "jurisdiction",
    "treatment",
    "signed_by",
    "signed_on",
    "reference",
    "document",
)
_TEXT_KEYS: Final = (
    "entity",
    "jurisdiction",
    "treatment",
    "signed_by",
    "reference",
)


class AccountingDeterminationError(ValueError):
    """A setting, an entity or a signed determination is not usable."""


@dataclass(frozen=True, slots=True)
class Determination:
    """One of the 12, with the placeholder treatment the model works under."""

    acc_id: str
    label: str
    asks: str
    standards: tuple[str, ...]
    placeholder_name: str
    placeholder_treatment: str
    alternative: str | None
    model_values: tuple[str, ...]

    @property
    def question(self) -> str:
        """The name of its question, such as ``acc_03``."""
        return self.acc_id.lower().replace("-", "_")


@dataclass(frozen=True, slots=True)
class SignedDetermination:
    """One signed row of an answer file."""

    acc_id: str
    entity: str
    jurisdiction: str
    treatment: str
    signed_on: date
    file_sha256: str
    document_sha256: str


def _exact(where: str, raw: Any, keys: Sequence[str]) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise AccountingDeterminationError(f"{where} must be a mapping")
    found = {str(key) for key in raw}
    if found != set(keys):
        raise AccountingDeterminationError(
            f"{where} has missing={sorted(set(keys) - found)} "
            f"unknown={sorted(found - set(keys))}"
        )
    return raw


def _text(where: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AccountingDeterminationError(f"{where} must not be empty")
    return value.strip()


@lru_cache(maxsize=1)
def load_determinations() -> tuple[Determination, ...]:
    """The 12 determinations. A missing, repeated or unknown one is refused."""
    from finance.project_accounting_compliance_guard import ACC_DETERMINATION_IDS

    raw = _exact(
        CATALOG_PATH.name,
        yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8")),
        ("schema", "determinations"),
    )
    if raw["schema"] != CATALOG_SCHEMA:
        raise AccountingDeterminationError(f"schema must be {CATALOG_SCHEMA}")
    out = []
    for entry in raw["determinations"]:
        where = f"{CATALOG_PATH.name}: {entry.get('id')}"
        _exact(
            where,
            entry,
            (
                "id",
                "label",
                "asks",
                "standards",
                "placeholder",
                "alternative",
                "model_values",
            ),
        )
        placeholder = _exact(where, entry["placeholder"], ("name", "treatment"))
        alternative = entry["alternative"]
        out.append(
            Determination(
                acc_id=entry["id"],
                label=_text(where, entry["label"]),
                asks=_text(where, entry["asks"]),
                standards=tuple(_text(where, item) for item in entry["standards"]),
                placeholder_name=_text(where, placeholder["name"]),
                placeholder_treatment=_text(where, placeholder["treatment"]),
                alternative=None if alternative is None else _text(where, alternative),
                model_values=tuple(entry["model_values"]),
            )
        )
    if tuple(item.acc_id for item in out) != ACC_DETERMINATION_IDS:
        raise AccountingDeterminationError(
            f"{CATALOG_PATH.name} must list ACC-01 to ACC-12 once each, in order"
        )
    return tuple(out)


def _same(left: str, right: str) -> bool:
    return left.casefold() == right.casefold()


def scenario_entities(config: Mapping[str, Any]) -> tuple[bool, list[dict[str, str]]]:
    """Whether the scenario asks for the report, and the legal entities it names."""
    if CONFIG_KEY not in config:
        return False, []
    block = config[CONFIG_KEY]
    if not isinstance(block, Mapping) or not set(block) <= {"enabled", "entities"}:
        raise AccountingDeterminationError(
            f"{CONFIG_KEY} may hold only 'enabled' and 'entities'"
        )
    if "enabled" not in block or not isinstance(block["enabled"], bool):
        raise AccountingDeterminationError(
            f"{CONFIG_KEY}.enabled must be true or false"
        )
    raw = block["entities"] if "entities" in block else []
    if not isinstance(raw, list):
        raise AccountingDeterminationError(f"{CONFIG_KEY}.entities must be a list")
    entities: list[dict[str, str]] = []
    for number, item in enumerate(raw, start=1):
        where = f"{CONFIG_KEY}.entities[{number}]"
        row = _exact(where, item, ("entity", "jurisdiction"))
        entity = _text(f"{where}.entity", row["entity"])
        if any(_same(entity, known["entity"]) for known in entities):
            raise AccountingDeterminationError(f"{where}: {entity!r} is listed twice")
        entities.append(
            {
                "entity": entity,
                "jurisdiction": _text(f"{where}.jurisdiction", row["jurisdiction"]),
            }
        )
    return block["enabled"], entities


def _signed_on(where: str, value: Any, on: date) -> date:
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            pass
    # A datetime is a date too, and is refused because it is not a plain day.
    if type(value) is not date:
        raise AccountingDeterminationError(f"{where} needs a YYYY-MM-DD date")
    if value > on:
        raise AccountingDeterminationError(f"{where} is after {on}")
    return value


def read_determinations(
    path: Path, sha256: str, *, scenario: str, on: date
) -> list[SignedDetermination]:
    """Every row of an answer file. The signed document of each row is checked too."""
    where = "accounting determination file"
    known = {item.acc_id for item in load_determinations()}
    try:
        raw = _exact(
            where,
            read_answer_file(where, path, sha256, repo_root=REPO_ROOT),
            ("schema", "scenarios", "determinations"),
        )
        if raw["schema"] != ANSWER_SCHEMA:
            raise AccountingDeterminationError(
                f"{where}: schema must be {ANSWER_SCHEMA}"
            )
        if not isinstance(raw["scenarios"], list) or scenario not in raw["scenarios"]:
            raise AccountingDeterminationError(f"{where} does not name {scenario!r}")
        if not isinstance(raw["determinations"], list) or not raw["determinations"]:
            raise AccountingDeterminationError(f"{where} holds no determination")
        rows = []
        for number, entry in enumerate(raw["determinations"], start=1):
            at = f"{where}, row {number}"
            row = _exact(at, entry, _ROW_KEYS)
            if row["determination"] not in known:
                raise AccountingDeterminationError(
                    f"{at}: {row['determination']!r} is not one of ACC-01 to ACC-12"
                )
            text = {key: _text(f"{at}: {key}", row[key]) for key in _TEXT_KEYS}
            document = _exact(f"{at}: document", row["document"], ("path", "sha256"))
            file = Path(_text(f"{at}: document.path", document["path"]))
            digest = _text(f"{at}: document.sha256", document["sha256"])
            if not file.is_absolute():
                raise AccountingDeterminationError(
                    f"{at}: document.path must be absolute"
                )
            if digest == sha256:
                raise AccountingDeterminationError(
                    f"{at}: the document must be the signed determination, not this file"
                )
            verify_file(f"{at}: document", file, digest, repo_root=REPO_ROOT)
            rows.append(
                SignedDetermination(
                    acc_id=row["determination"],
                    entity=text["entity"],
                    jurisdiction=text["jurisdiction"],
                    treatment=text["treatment"],
                    signed_on=_signed_on(f"{at}: signed_on", row["signed_on"], on),
                    file_sha256=sha256,
                    document_sha256=digest,
                )
            )
    except EvidenceDocumentError as exc:
        raise AccountingDeterminationError(str(exc)) from exc
    return rows


def supplied_determinations(
    answers: Mapping[str, Any], *, scenario: str, on: date
) -> list[SignedDetermination]:
    """The signed determinations that the questionnaire supplies.

    An answer takes from its file only the determination that it answers, for every entity
    the file covers. The same determination twice for one entity is refused.
    """
    questions = {item.question: item.acc_id for item in load_determinations()}
    found: list[SignedDetermination] = []
    for name, answer in answers.items():
        where = f"{CONFIG_KEY}.{name}"
        if name not in questions:
            raise AccountingDeterminationError(f"{where} is not a question")
        if document_source(answer) != SUPPLIED:
            continue
        try:
            document = parse_document(where, answer, ())
            verify_document(where, document, on=on, repo_root=REPO_ROOT)
        except EvidenceDocumentError as exc:
            raise AccountingDeterminationError(str(exc)) from exc
        held = [
            row
            for row in read_determinations(
                Path(document.path), document.sha256, scenario=scenario, on=on
            )
            if row.acc_id == questions[name]
        ]
        if not held:
            raise AccountingDeterminationError(
                f"{where}: the file does not hold {questions[name]}"
            )
        names = [row.entity.casefold() for row in held]
        if len(names) != len(set(names)):
            raise AccountingDeterminationError(
                f"{where}: the file holds {questions[name]} twice for one entity"
            )
        found += held
    return found


def _entities_in_use(
    config: Mapping[str, Any], signed: Sequence[SignedDetermination]
) -> list[dict[str, str]]:
    """The scenario's entities, or those of the signed files when it names none."""
    _, entities = scenario_entities(config)
    stated = bool(entities)
    for row in signed:
        match = [item for item in entities if _same(item["entity"], row.entity)]
        if not match and stated:
            raise AccountingDeterminationError(
                f"{row.acc_id}: {row.entity!r} is not an entity of the scenario "
                f"({CONFIG_KEY}.entities)"
            )
        if not match:
            entities.append({"entity": row.entity, "jurisdiction": row.jurisdiction})
        elif not _same(match[0]["jurisdiction"], row.jurisdiction):
            raise AccountingDeterminationError(
                f"{row.acc_id}: {row.entity!r} is in {match[0]['jurisdiction']!r}, and "
                f"the signed determination is for {row.jurisdiction!r}"
            )
    if entities:
        return entities
    project = config["project"] if "project" in config else None
    place = project.get("jurisdiction") if isinstance(project, Mapping) else None
    return [
        {
            "entity": NO_ENTITY,
            "jurisdiction": place if isinstance(place, str) else NO_JURISDICTION,
        }
    ]


def _stated(config: Mapping[str, Any], path: str) -> Any:
    """What the scenario states at a dotted path, or ``None``."""
    value: Any = config
    for key in path.split("."):
        value = value[key] if isinstance(value, Mapping) and key in value else None
    return value


def _is_used(config: Mapping[str, Any], path: str) -> bool:
    """Whether the results use the value at this path, by the scenario's own switches."""
    if path in _SWITCHES:
        return bool(_stated(config, _SWITCHES[path]))
    if path in _REPLACED_BY:
        return _stated(config, _REPLACED_BY[path]) is None
    return True


def _model_values(
    config: Mapping[str, Any], paths: Sequence[str]
) -> list[dict[str, Any]]:
    """What the scenario as run states at each path. An absent or unused one is left out."""
    out = []
    for path in paths:
        value = _stated(config, path)
        if value is not None and _is_used(config, path):
            out.append({"path": path, "value": value})
    return out


def accounting_determinations_result(
    config: Mapping[str, Any],
    *,
    answers: Mapping[str, Any],
    signed: Sequence[SignedDetermination],
) -> dict[str, Any]:
    """Each determination for each entity, signed or placeholder, with the basis in use."""
    from finance.epc_margin import is_epc_only_scenario

    builds_only = is_epc_only_scenario(config)
    entities = _entities_in_use(config, signed)
    rows = []
    for item in load_determinations():
        answer = answers[item.question] if item.question in answers else UNANSWERED
        source = document_source(answer)
        in_use = (
            NOT_MODELLED
            if builds_only
            else (item.placeholder_name, item.placeholder_treatment)
        )
        for entity in entities:
            match = [
                row
                for row in signed
                if row.acc_id == item.acc_id and _same(row.entity, entity["entity"])
            ]
            if match:
                text = SIGNED_TEXT
            elif source == SUPPLIED:
                text = OTHER_ENTITY_TEXT
            else:
                text = SOURCE_TEXT[source]
            rows.append(
                {
                    "id": item.acc_id,
                    "label": item.label,
                    **entity,
                    "status": STATUS_SIGNED if match else STATUS_PLACEHOLDER,
                    "source_text": text,
                    "signed": (
                        {
                            "treatment": match[0].treatment,
                            "signed_on": match[0].signed_on.isoformat(),
                            "file_sha256": match[0].file_sha256,
                            "document_sha256": match[0].document_sha256,
                        }
                        if match
                        else None
                    ),
                    "treatment_in_use": in_use[1],
                    "treatment_in_use_name": in_use[0],
                    "alternative": item.alternative,
                    "standards": list(item.standards),
                    "model_values": _model_values(config, item.model_values),
                }
            )
    done = sum(row["status"] == STATUS_SIGNED for row in rows)
    return {
        "entities": entities,
        "determinations": rows,
        "signed": done,
        "placeholders": len(rows) - done,
        "tax_rate_source": "tax.corporate_tax_rate",
        "notes": list(NOTES),
        "finance_eligible": False,
        "bankable": False,
    }


def determination_template(question: str) -> str:
    """A blank answer file for one determination, to download from the questionnaire."""
    item = {entry.question: entry for entry in load_determinations()}[question]
    lines = [
        f"# {item.acc_id}. {item.label}. {item.asks}",
        "# Fill in every value. Keep this file and the signed document outside the",
        "# repository, which is public. One file may hold several determinations, and the",
        "# same one for several legal entities: add a row for each.",
        f"schema: {ANSWER_SCHEMA}",
        "scenarios: []          # file names of the scenarios that it covers",
        "determinations:",
        f"  - determination: {item.acc_id}",
        "    entity:            # legal entity it is made for",
        "    jurisdiction:      # country whose rules apply",
        "    treatment:         # what was decided",
        "    signed_by:         # name and role of the person who signed",
        "    signed_on:         # date, YYYY-MM-DD",
        "    reference:         # title or number of the signed document",
        "    document:          # the signed document itself",
        "      path:            # full path",
        "      sha256:          # its SHA-256",
    ]
    return "\n".join(lines) + "\n"


__all__ = [
    "AccountingDeterminationError",
    "CONFIG_KEY",
    "Determination",
    "SignedDetermination",
    "accounting_determinations_result",
    "determination_template",
    "load_determinations",
    "read_determinations",
    "scenario_entities",
    "supplied_determinations",
]
