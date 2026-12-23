"""Lender and power purchase terms as scenario inputs with an evidence status (#1629).

A scenario states its financing terms in YAML. The run questionnaire asks for each one and
for the two signed documents behind them. This module does three things:

* it checks the optional ``lender_terms`` scenario block, which says where each present
  value comes from and records the terms that the model cannot use yet;
* it applies questionnaire answers to a copy of the scenario, and refuses an answer that
  the debt engine would not read, so that no answer is ignored without a message;
* it lists every term with its value, whether the results use it, and its evidence.

An answer never becomes evidence by itself. A supplied document is matched to its SHA-256
but not authenticated, and no term here lifts a HOLD or makes a result bankable.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Protocol

from analytics.evidence_document import (
    SUPPLIED,
    UNANSWERED,
    document_source,
    parse_document,
    verify_document,
)

#: Top-level scenario block, and the questionnaire section that fills it.
BLOCK: Final = "lender_terms"
SECTION: Final = "lender_terms"
#: ``applies`` values of the section's fields.
USED: Final = "scenario_finance"
RECORDED: Final = "recorded_term"
DOCUMENTS: Final = "lender_documents"
#: Documents the section asks for, and the terms that the power purchase agreement states.
#: Every other term belongs to the lender's term sheet.
PPA: Final = "ppa"
TERM_SHEET: Final = "term_sheet"
DOCUMENT_NAMES: Final[Mapping[str, str]] = {
    PPA: "power purchase agreement",
    TERM_SHEET: "lender term sheet",
}
PPA_TERMS: Final = frozenset(
    {
        "tariff_lkr_per_kwh",
        "ppa_term_years",
        "tariff_indexation",
        "payment_security",
        "curtailment_terms",
    }
)
#: Where a value written in the scenario comes from. None of them is a signed document.
PLACEHOLDER: Final = "placeholder"
STATUS_TEXT: Final[Mapping[str, str]] = {
    PLACEHOLDER: "PLACEHOLDER",
    "owner_decision": "Owner's decision, no signed document",
    "published_rate": "Published rate, no signed document",
}
#: Statuses that only a questionnaire answer can give a term.
ANSWERED_TEXT: Final[Mapping[str, str]] = {
    "answered": "Entered in the questionnaire, no document",
    "answered_document_supplied": (
        "Entered in the questionnaire; the {document} is supplied, not authenticated"
    ),
}
OPEN_TEXT: Final = "Open: not stated"
NOT_STATED_TEXT: Final = "PLACEHOLDER: source not stated in the scenario"
RATE_PATHS: Final[Mapping[str, str]] = {
    "lkr_rate": "LKR",
    "usd_rate": "USD",
    "dfi_rate": "DFI",
}
_RATE_TOLERANCE: Final = 5e-7
_DOCUMENT_KEYS: Final = frozenset({"issuer", "issue_date", "valid_until", "sha256"})
_BLOCK_KEYS: Final = frozenset({"status", "recorded", "documents"})


class LenderTermsError(ValueError):
    """The ``lender_terms`` block is malformed, or an answer cannot be applied."""


class TermField(Protocol):
    """The questionnaire field attributes this module reads."""

    @property
    def id(self) -> str: ...
    @property
    def section(self) -> str: ...
    @property
    def label(self) -> str: ...
    @property
    def unit(self) -> str: ...
    @property
    def applies(self) -> str: ...
    @property
    def scenario_source(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class LenderTermRow:
    """One term as the report shows it."""

    name: str
    label: str
    unit: str
    value: Any
    used: bool
    evidence: str
    is_placeholder: bool


def term_name(field: TermField) -> str:
    """The term's name inside the section."""
    return field.id.removeprefix(f"{SECTION}.")


def _document_of(name: str) -> str:
    """The document that states term ``name``."""
    return PPA if name in PPA_TERMS else TERM_SHEET


def _fields(fields: Iterable[TermField]) -> dict[str, TermField]:
    return {
        term_name(f): f
        for f in fields
        if f.section == SECTION and f.applies in (USED, RECORDED)
    }


@lru_cache(maxsize=1)
def _catalog_fields() -> tuple[TermField, ...]:
    # run_intake imports this module, so the catalog is loaded when it is needed. It is
    # kept because pre-flight validation runs once per Monte Carlo trial.
    from analytics.run_intake import load_intake_catalog

    return load_intake_catalog().fields


def _lookup(config: Mapping[str, Any], dotted: str) -> Any:
    node: Any = config
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def _source(field: TermField) -> str:
    if field.scenario_source is None:
        raise LenderTermsError(f"{field.id}: the catalog names no scenario path")
    return field.scenario_source


def _part(block: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    if name not in block:
        return {}
    value = block[name]
    if not isinstance(value, Mapping):
        raise LenderTermsError(f"{BLOCK}.{name} must be a mapping")
    return value


def validate_block(
    config: Mapping[str, Any], fields: Iterable[TermField] | None = None
) -> None:
    """Refuse a malformed ``lender_terms`` block. A scenario without one passes.

    Raises:
        LenderTermsError: On an unknown key, term or status, a recorded value that its
            question would not accept, or a status for a term the scenario does not state.
    """
    if BLOCK not in config:
        return
    block = config[BLOCK]
    if not isinstance(block, Mapping):
        raise LenderTermsError(f"{BLOCK} must be a mapping")
    unknown = sorted(str(key) for key in set(block) - _BLOCK_KEYS)
    if unknown:
        raise LenderTermsError(f"{BLOCK} has unknown keys {unknown}")
    known = _fields(_catalog_fields() if fields is None else fields)
    status, recorded = _part(block, "status"), _part(block, "recorded")
    documents = _part(block, "documents")
    allowed = set(STATUS_TEXT) | set(ANSWERED_TEXT)
    for name, value in status.items():
        if name not in known:
            raise LenderTermsError(f"{BLOCK}.status names unknown term {name!r}")
        if value not in allowed:
            raise LenderTermsError(
                f"{BLOCK}.status.{name} must be one of {sorted(allowed)}, got {value!r}"
            )
        if _lookup(config, _source(known[name])) is None:
            raise LenderTermsError(
                f"{BLOCK}.status.{name} is set but {_source(known[name])} has no value"
            )
    from analytics.run_intake import IntakeField, RunIntakeError, check_value

    for name, value in recorded.items():
        field = known.get(name)
        if field is None or field.applies != RECORDED:
            raise LenderTermsError(
                f"{BLOCK}.recorded.{name} is not a recorded-only term; "
                "state a term the model uses at its own path"
            )
        if value is None:
            continue
        if isinstance(field, IntakeField):
            try:
                checked = check_value(field, value, f"{BLOCK}.recorded.{name}")
            except RunIntakeError as exc:
                raise LenderTermsError(str(exc)) from exc
            if checked == UNANSWERED:
                raise LenderTermsError(
                    f"{BLOCK}.recorded.{name}: leave an open term empty"
                )
    for name, value in documents.items():
        if (
            name not in DOCUMENT_NAMES
            or not isinstance(value, Mapping)
            or set(value) != _DOCUMENT_KEYS
        ):
            raise LenderTermsError(
                f"{BLOCK}.documents.{name} must be one of {sorted(DOCUMENT_NAMES)} "
                f"with exactly {sorted(_DOCUMENT_KEYS)}"
            )
    for name, value in status.items():
        if (
            value == "answered_document_supplied"
            and _document_of(name) not in documents
        ):
            raise LenderTermsError(
                f"{BLOCK}.status.{name} cites a document that is not listed"
            )


def _tranche_shares(config: Mapping[str, Any]) -> dict[str, float]:
    """Each loan currency's share of the debt, split as the debt engine splits it."""
    from finance.debt.schedules import _solve_mix

    terms = _lookup(config, "Financing_Terms")
    if not isinstance(terms, Mapping):
        raise LenderTermsError("the scenario has no Financing_Terms section")
    return {name: t.principal for name, t in _solve_mix(dict(terms), 1.0).items()}


def _truthy(value: Any) -> bool:
    from finance.debt.helpers import _truthy_flag

    return _truthy_flag(value)


def _refuse_unread(name: str, value: Any, read: Any, path: str) -> None:
    if value != read:
        raise LenderTermsError(
            f"{SECTION}.{name}: the answer {value!r} would have no effect, because "
            f"another key in this scenario overrides {path} (the model reads {read!r})"
        )


def _check_read_by_engine(
    config: Mapping[str, Any], answers: Mapping[str, Any]
) -> None:
    """Refuse an applied answer that the debt engine would not read."""
    from finance.debt_v14 import (
        resolve_debt_sizing_terms,
        resolve_dsra_funding_form,
        resolve_dsra_lc_fee_rate,
        resolve_dsra_target_months,
    )

    try:
        sizing = resolve_debt_sizing_terms(config)
        months, months_path = resolve_dsra_target_months(config)
        form, form_path = resolve_dsra_funding_form(config)
        resolve_dsra_lc_fee_rate(config)
    except LenderTermsError:
        raise
    except ValueError as exc:
        raise LenderTermsError(f"{SECTION}: {exc}") from exc
    for name, key in (
        ("debt_ratio", "debt_ratio"),
        ("tenor_years", "tenor_years"),
        ("target_dscr", "target_dscr"),
    ):
        if name in answers:
            _refuse_unread(name, answers[name], sizing[key], f"Financing_Terms.{key}")
    if "dsra_months" in answers:
        _refuse_unread("dsra_months", answers["dsra_months"], months, months_path)
    if "dsra_funding_form" in answers:
        _refuse_unread(
            "dsra_funding_form", answers["dsra_funding_form"], form, form_path
        )
    for name, reason in _idle_terms(config).items():
        if name in answers:
            raise LenderTermsError(f"{SECTION}.{name}: {reason}")
    grace = _lookup(config, "Financing_Terms.interest_only_years")
    if grace is not None and float(grace) >= sizing["tenor_years"]:
        raise LenderTermsError(
            f"{SECTION}: the grace period must be shorter than the loan"
        )


def _check_rate_basis(
    config: Mapping[str, Any], fields: Mapping[str, TermField]
) -> None:
    """Refuse a benchmark plus margin that differs from the rate the results use."""
    base = _lookup(config, _source(fields["benchmark_rate"]))
    margin = _lookup(config, _source(fields["margin_bps"]))
    if base is None or margin is None:
        return
    shares = [name for name, share in _tranche_shares(config).items() if share > 0.0]
    if len(shares) != 1:
        return
    name = next(term for term, cur in RATE_PATHS.items() if cur == shares[0])
    used = _lookup(config, _source(fields[name]))
    stated = float(base) + float(margin) / 10_000.0
    if used is None or not math.isclose(
        stated, float(used), rel_tol=0.0, abs_tol=_RATE_TOLERANCE
    ):
        raise LenderTermsError(
            f"{SECTION}: the benchmark plus the margin is {stated:.6f}, but the "
            f"{shares[0]} loan rate in use is {used!r}; answer both consistently"
        )


def _set(root: MutableMapping[str, Any], dotted: str, value: Any) -> None:
    *parents, leaf = dotted.split(".")
    node = root
    for part in parents:
        child = node.setdefault(part, {})
        if not isinstance(child, MutableMapping):
            raise LenderTermsError(f"{dotted}: {part} is not a mapping in the scenario")
        node = child
    node[leaf] = value


def apply_lender_answers(
    scenario: MutableMapping[str, Any],
    answers: Mapping[str, Mapping[str, Any]],
    fields: Iterable[TermField],
    *,
    checked_on: date,
    repo_root: Path,
) -> list[str]:
    """Apply the section's answers to ``scenario`` in place and return their field ids.

    An answer that is open, "not available" or "use the scenario's value" changes nothing.
    A supplied document is read and matched to its SHA-256, dates and place first.

    Raises:
        LenderTermsError: If an answer would have no effect or contradicts another.
        EvidenceDocumentError: If a supplied document fails its checks.
    """
    catalog = tuple(fields)
    terms = _fields(catalog)
    supplied: dict[str, Any] = {}
    applied: list[str] = []
    for field in catalog:
        if field.section != SECTION or field.applies != DOCUMENTS:
            continue
        answer = answers[field.id]["value"]
        if document_source(answer) != SUPPLIED:
            continue
        document = parse_document(field.id, answer, ())
        verify_document(field.id, document, on=checked_on, repo_root=repo_root)
        supplied[term_name(field)] = {
            key: value
            for key, value in document.as_answer().items()
            if key in _DOCUMENT_KEYS
        }
        applied.append(field.id)
    tariff = _lookup(scenario, _source(terms["tariff_lkr_per_kwh"]))
    if answers[terms["tariff_lkr_per_kwh"].id]["status"] == "provided" and not tariff:
        raise LenderTermsError(
            f"{SECTION}.tariff_lkr_per_kwh: the scenario earns nothing from an energy "
            "tariff, so this price would have no effect"
        )
    used: dict[str, Any] = {}
    for name, field in terms.items():
        entry = answers[field.id]
        if entry["status"] != "provided":
            continue
        _set(scenario, _source(field), entry["value"])
        _set(
            scenario,
            f"{BLOCK}.status.{name}",
            (
                "answered_document_supplied"
                if _document_of(name) in supplied
                else "answered"
            ),
        )
        applied.append(field.id)
        if field.applies == USED:
            used[name] = entry["value"]
    if not applied:
        return []
    for name, value in supplied.items():
        _set(scenario, f"{BLOCK}.documents.{name}", value)
    if used:
        _check_read_by_engine(scenario, used)
    _check_rate_basis(scenario, terms)
    validate_block(scenario, catalog)
    return applied


def evidence_text(config: Mapping[str, Any], name: str, value: Any) -> str:
    """What the present value of term ``name`` rests on, in words."""
    if value is None:
        return OPEN_TEXT
    block = config.get(BLOCK)
    status = _part(block, "status").get(name) if isinstance(block, Mapping) else None
    if status is None:
        return NOT_STATED_TEXT
    if status in STATUS_TEXT:
        return STATUS_TEXT[status]
    return ANSWERED_TEXT[status].format(document=DOCUMENT_NAMES[_document_of(name)])


def _idle_terms(config: Mapping[str, Any]) -> dict[str, str]:
    """Terms the engine reads in another structure but not in this one, with the reason."""
    shares = _tranche_shares(config)
    idle = {
        name: f"the scenario has no {currency} loan, so this rate would have no effect"
        for name, currency in RATE_PATHS.items()
        if shares[currency] <= 0.0
    }
    if not _truthy(_lookup(config, "Financing_Terms.bind_downside")):
        for name in ("downside_ratio", "downside_dscr"):
            idle[name] = (
                "this has no effect unless the downside case limits the debt; also "
                f"answer {SECTION}.bind_downside with true"
            )
    if str(_lookup(config, "wacc.mode")).lower() != "build_up":
        idle["upfront_fee"] = (
            "the scenario does not build its cost of capital from the loan "
            "(wacc.mode is not build_up), so this fee would have no effect"
        )
    return idle


def lender_term_rows(
    config: Mapping[str, Any], fields: Iterable[TermField] | None = None
) -> tuple[LenderTermRow, ...]:
    """Every term of ``config`` with its value, use and evidence, in question order."""
    catalog = tuple(_catalog_fields() if fields is None else fields)
    validate_block(config, catalog)
    idle = _idle_terms(config)
    rows: list[LenderTermRow] = []
    for name, field in _fields(catalog).items():
        value = _lookup(config, _source(field))
        evidence = evidence_text(config, name, value)
        rows.append(
            LenderTermRow(
                name=name,
                label=field.label,
                unit=field.unit,
                value=value,
                used=(field.applies == USED and value is not None and name not in idle),
                evidence=evidence,
                is_placeholder=value is not None and evidence.startswith("PLACEHOLDER"),
            )
        )
    return tuple(rows)


__all__ = [
    "BLOCK",
    "DOCUMENTS",
    "LenderTermRow",
    "LenderTermsError",
    "RECORDED",
    "SECTION",
    "USED",
    "apply_lender_answers",
    "evidence_text",
    "lender_term_rows",
    "validate_block",
]
