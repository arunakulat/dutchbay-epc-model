"""Bank quotations for the trade-finance assessment (#2060).

The run questionnaire asks for three quotations. This module turns the answers into the
terms that the assessment uses. A quotation supplies its own terms. A category without one
keeps the terms of the committed synthetic quote and is labelled as a placeholder.

The assessment stays advisory. No quotation is authenticated here, and nothing here
changes a canonical KPI, a covenant or a HOLD.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal, cast

from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    EvidenceDocument,
    TermSpec,
    document_source,
    parse_document,
    verify_document,
)
from finance.trade_finance import (
    EvidenceKind,
    Screen,
    SyntheticQuote,
    Terms,
    evaluate,
    evaluate_synthetic_quote,
)
from finance.trade_finance_evidence_guard import (
    REQUIRED_QUOTE_CATEGORIES,
    BankQuotationEvidence,
    TradeFinanceCandidateInput,
    TradeFinanceEvidenceReceipt,
    evaluate_trade_finance_evidence_guard,
)

#: Questionnaire section that holds one ``document`` field per quotation category.
INTAKE_SECTION: Final = "trade_finance"
CATEGORY_NAMES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "confirming_bank": "Confirming bank",
        "lc_terms": "Letter of credit terms",
        "procurement_security": "Procurement security",
    }
)
#: Terms no quotation states. They always come from the synthetic quote.
ASSUMED_TERMS: Final = (
    "instrument",
    "supplier_interest_annual_pct",
    "fx_issue_lkr_per_usd",
    "fx_settle_lkr_per_usd",
    "fx_release_lkr_per_usd",
)
#: A margin is returned some days after the LC expires. Asking for that gap, and not for
#: a day count, keeps it valid when the expiry comes from the other quotation.
RELEASE_LAG: Final = "release_days_after_expiry"


@dataclass(frozen=True, slots=True)
class ResolvedQuotations:
    """The terms for one assessment and where each category's terms came from."""

    screen: Screen
    terms: Terms
    categories: tuple[Mapping[str, Any], ...]
    guard: TradeFinanceEvidenceReceipt

    @property
    def any_supplied(self) -> bool:
        """Whether at least one category uses a supplied quotation."""
        return any(row["source"] == SUPPLIED for row in self.categories)


def quotation_terms() -> dict[str, tuple[TermSpec, ...]]:
    """The terms each quotation must state, read from the questionnaire catalog."""
    from analytics.run_intake import load_intake_catalog

    catalog = load_intake_catalog()
    return {
        category: catalog.field(f"{INTAKE_SECTION}.{category}").terms
        for category in REQUIRED_QUOTE_CATEGORIES
    }


def answers_from_record(
    record: Mapping[str, Any], scenario_file: str, *, runs_own: bool = False
) -> dict[str, Any]:
    """Read the three answers from an intact intake record made for this scenario.

    ``runs_own`` marks the record a pipeline run was given and has checked. Such a record
    may have been made for a new scenario, before its file had a name. A record made for
    another existing scenario is always refused.
    """
    from analytics.run_intake import verify_intake_record

    verify_intake_record(record)
    scenario = record["scenario"]
    new_and_own = scenario["mode"] == "new" and runs_own
    if not new_and_own and scenario.get("file") != scenario_file:
        made_for = (
            f"scenario {scenario['file']!r}"
            if scenario["mode"] == "existing"
            else "a new scenario"
        )
        raise ValueError(
            f"the intake record was made for {made_for}, not {scenario_file!r}"
        )
    return {
        category: record["answers"][f"{INTAKE_SECTION}.{category}"]["value"]
        for category in REQUIRED_QUOTE_CATEGORIES
    }


def _merge(placeholder: Terms, supplied: Mapping[str, EvidenceDocument]) -> Terms:
    """Replace the placeholder terms of every category that has a quotation."""
    values: dict[str, Any] = {}
    for document in supplied.values():
        values.update(document.terms)
    lag = values.pop(RELEASE_LAG, placeholder.release_day - placeholder.expiry_day)
    expiry = values.get("expiry_day", placeholder.expiry_day)
    # A confirmed LC pays the supplier at shipment.
    shipment = values.get("shipment_day", placeholder.shipment_day)
    identity = json.dumps(
        {name: document.as_answer() for name, document in supplied.items()},
        sort_keys=True,
    )
    try:
        return replace(
            placeholder,
            **values,
            settlement_day=shipment,
            release_day=expiry + lag,
            evidence_kind=EvidenceKind.SUPPLIED_NOT_AUTHENTICATED,
            evidence_ref="TF-QTE-" + hashlib.sha256(identity.encode()).hexdigest()[:16],
        )
    except ValueError as exc:
        raise ValueError(
            f"the terms quoted for {sorted(supplied)} do not fit with the rest: {exc}"
        ) from exc


def supplied_documents(
    answers: Mapping[str, Any], *, checked_on: date, repo_root: Path
) -> dict[str, EvidenceDocument]:
    """Read every supplied quotation, refusing one that is out of date or was changed."""
    if unknown := sorted(set(answers) - set(REQUIRED_QUOTE_CATEGORIES)):
        raise ValueError(f"unknown quotation categories {unknown}")
    specs = quotation_terms()
    supplied: dict[str, EvidenceDocument] = {}
    for category in REQUIRED_QUOTE_CATEGORIES:
        answer = answers.get(category, UNANSWERED)
        if document_source(answer) == SUPPLIED:
            document = parse_document(category, answer, specs[category])
            verify_document(category, document, on=checked_on, repo_root=repo_root)
            supplied[category] = document
    return supplied


def quotation_evidence(
    supplied: Mapping[str, EvidenceDocument],
) -> list[BankQuotationEvidence]:
    """Present supplied quotations to the evidence check, as not authenticated."""
    return [
        BankQuotationEvidence(
            category=cast(
                Literal["confirming_bank", "lc_terms", "procurement_security"], name
            ),
            institution_name=document.issuer,
            path=document.path,
            locator="whole file",
            sha256=document.sha256,
        )
        for name, document in supplied.items()
    ]


def resolve_quotations(
    answers: Mapping[str, Any],
    placeholder: SyntheticQuote,
    *,
    as_of: date,
    checked_on: date,
    repo_root: Path,
) -> ResolvedQuotations:
    """Build the assessment terms from the answers and the synthetic placeholder.

    ``as_of`` is the assessment's own date and tests the placeholder. ``checked_on`` is the
    day of the run and tests each quotation, so an old ``as_of`` cannot revive an expired
    one. A category missing from ``answers`` counts as unanswered.
    """
    supplied = supplied_documents(answers, checked_on=checked_on, repo_root=repo_root)
    screen = evaluate_synthetic_quote(placeholder, as_of=as_of)
    terms = placeholder.terms
    specs = quotation_terms()
    sources = {
        category: document_source(answers.get(category, UNANSWERED))
        for category in REQUIRED_QUOTE_CATEGORIES
    }
    if supplied:
        terms = _merge(terms, supplied)
        screen = replace(evaluate(terms), scenario_eligible=True)
    guard = evaluate_trade_finance_evidence_guard(
        TradeFinanceCandidateInput(), quotation_evidence(supplied)
    )
    used = {name: getattr(terms, name) for name in Terms.__dataclass_fields__} | {
        RELEASE_LAG: terms.release_day - terms.expiry_day
    }
    questions = {question.category: question for question in guard.owner_questions}
    rows: list[Mapping[str, Any]] = []
    for category in REQUIRED_QUOTE_CATEGORIES:
        found = supplied.get(category)
        rows.append(
            {
                "category": category,
                "name": CATEGORY_NAMES[category],
                "source": sources[category],
                "label": SOURCE_TEXT[sources[category]],
                "question_id": questions[category].question_id,
                "open_because": questions[category].blocking_reason,
                "issuer": found.issuer if found else None,
                "issue_date": found.issue_date.isoformat() if found else None,
                "valid_until": found.valid_until.isoformat() if found else None,
                "sha256": found.sha256 if found else None,
                "terms": {spec.name: used[spec.name] for spec in specs[category]},
                "term_labels": {spec.name: spec.label for spec in specs[category]},
            }
        )
    return ResolvedQuotations(
        screen=screen, terms=terms, categories=tuple(rows), guard=guard
    )


__all__ = [
    "ASSUMED_TERMS",
    "INTAKE_SECTION",
    "ResolvedQuotations",
    "answers_from_record",
    "quotation_evidence",
    "quotation_terms",
    "resolve_quotations",
    "supplied_documents",
]
