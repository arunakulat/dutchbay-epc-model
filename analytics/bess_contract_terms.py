"""Open battery contract terms: the question, the placeholder, and what it is worth (#2062).

For any scenario whose battery names a contract profile, in
``generation.technologies.<battery>.revenue.contract_profile``. Each open term shows the
contract's wording, its readings, and whether a written answer or a placeholder stands
behind it. The result names the placeholder policy used and pays the same made-up
operating patterns under every reading, so the money at stake is visible.

Nothing here settles a contract or changes a scenario's own results. A supplied answer is
recorded with its source, and the placeholder stays in use until the evidence and approval
steps are complete: neither a file nor a declared flag is enough (#2679). HOLD-1110,
HOLD-79-80 and TEST-02 are unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from analytics.bess_synthetic_assessment import AssessmentSpec, settle_case
from analytics.evidence_document import (
    SOURCE_TEXT,
    SUPPLIED,
    UNANSWERED,
    EvidenceDocumentError,
    TermSpec,
    document_source,
    parse_document,
    verify_document,
)

TERMS_PATH: Final = (
    Path(__file__).resolve().parents[1] / "config/run_intake/bess_contract_terms.yaml"
)
REPO_ROOT: Final = Path(__file__).resolve().parents[1]
#: Asked only for a term that has more than one reading.
READING: Final = "reading"
SYNTHETIC: Final = "SYNTHETIC_NOT_CONTRACTUAL"


class BessContractTermsError(ValueError):
    """The terms file, the scenario's contract name or an answer is not usable."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Contract(_Model):
    """One contract profile, the placeholder policy in use and the other readings."""

    label: str = Field(min_length=1)
    placeholder: str
    alternatives: tuple[str, ...]

    @property
    def policies(self) -> tuple[str, ...]:
        """The placeholder first, then the alternatives."""
        return (self.placeholder, *self.alternatives)


class Reading(_Model):
    """One way to read a clause, and the placeholder policies that read it so."""

    text: str = Field(min_length=1)
    policies: tuple[str, ...] = Field(min_length=1)


class Clause(_Model):
    """What one contract says about a term."""

    clause: str = Field(min_length=1)
    readings: tuple[Reading, ...] = Field(min_length=1)


class Term(_Model):
    """One open question. ``question`` is null for a record the plant produces."""

    id: str = Field(pattern=r"^[a-z][a-z_]*$")
    question: str | None
    label: str = Field(min_length=1)
    asks: str = Field(min_length=1)
    by_contract: Mapping[str, Clause] = Field(min_length=1)


class Operation(_Model):
    """The made-up daily pattern shared by every operating case."""

    charge_efficiency_fraction: StrictFloat
    output_efficiency_fraction: StrictFloat
    charge_hours: StrictInt
    discharge_hours: StrictInt
    peak_tariff_lkr_per_kwh: StrictFloat


class OperatingCase(_Model):
    """One made-up operating pattern."""

    id: str = Field(pattern=r"^[a-z][a-z_]*$")
    label: str = Field(min_length=1)
    export_loss_fraction: StrictFloat
    cycle_depth_fraction: StrictFloat


class ContractTerms(_Model):
    """The whole terms file."""

    schema_name: Literal["dutchbay.bess_contract_terms.v1"] = Field(alias="schema")
    contracts: Mapping[str, Contract] = Field(min_length=1)
    terms: tuple[Term, ...] = Field(min_length=1)
    operation: Operation
    operating_cases: tuple[OperatingCase, ...] = Field(min_length=1)

    def terms_for(self, profile_id: str) -> tuple[Term, ...]:
        """The terms that this contract leaves open."""
        return tuple(term for term in self.terms if profile_id in term.by_contract)


@lru_cache(maxsize=8)  # arch01: cache size, not a model value
def load_contract_terms(path: Path = TERMS_PATH) -> ContractTerms:
    """Read the terms file and check it against the profiles, policies and questions."""
    from finance.bess_contract_evidence_guard import evaluate_bess_contract_evidence
    from finance.bess_synthetic_settlement import load_synthetic_policy

    terms = ContractTerms.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    for profile_id, contract in terms.contracts.items():
        for policy_id in contract.policies:
            if load_synthetic_policy(policy_id).source_profile_id != profile_id:
                raise BessContractTermsError(
                    f"{policy_id} is not a policy for {profile_id}"
                )
        if len(set(contract.policies)) != len(contract.policies):
            raise BessContractTermsError(f"{profile_id}: a policy is listed twice")
    known = {
        question.question_id: question.category
        for question in evaluate_bess_contract_evidence(enabled=True).owner_questions
    }
    asked = {term.question: term.id for term in terms.terms if term.question}
    if asked != known:
        raise BessContractTermsError(
            f"the terms ask {sorted(asked)}, but the evidence guard needs {sorted(known)}"
        )
    for group in (terms.terms, terms.operating_cases):
        if len({item.id for item in group}) != len(group):
            raise BessContractTermsError("a term or operating case is listed twice")
    for term in terms.terms:
        for profile_id, clause in term.by_contract.items():
            if profile_id not in terms.contracts:
                raise BessContractTermsError(f"{term.id}: unknown {profile_id}")
            if terms.contracts[profile_id].placeholder not in (
                clause.readings[0].policies
            ):
                raise BessContractTermsError(
                    f"{term.id}: list the placeholder reading of {profile_id} first"
                )
            read = [p for reading in clause.readings for p in reading.policies]
            if sorted(read) != sorted(terms.contracts[profile_id].policies):
                raise BessContractTermsError(
                    f"{term.id}: each policy of {profile_id} needs exactly one reading"
                )
    return terms


def scenario_contract(config: Mapping[str, Any], terms: ContractTerms) -> str | None:
    """The contract profile that the scenario's battery names, or ``None``.

    Raises:
        BessContractTermsError: The name is unknown, or the scenario does not have exactly
            one battery, paid a capacity charge, under it.
    """
    from finance.bess_revenue import resolve_bess_specs

    generation = config.get("generation")
    blocks = generation.get("technologies") if isinstance(generation, Mapping) else None
    named: dict[str, Any] = {}
    for name, block in blocks.items() if isinstance(blocks, Mapping) else ():
        revenue = block.get("revenue") if isinstance(block, Mapping) else None
        if isinstance(revenue, Mapping) and "contract_profile" in revenue:
            named[str(name)] = revenue["contract_profile"]
    if not named:
        return None
    where = "generation.technologies.<battery>.revenue.contract_profile"
    specs = resolve_bess_specs(dict(config)) or []
    if len(specs) != 1 or set(named) != {specs[0]["technology"]}:
        raise BessContractTermsError(f"{where} supports a scenario with one battery")
    profile_id = named[specs[0]["technology"]]
    if not isinstance(profile_id, str) or profile_id not in terms.contracts:
        raise BessContractTermsError(
            f"{where} is {profile_id!r}; expected one of {sorted(terms.contracts)}"
        )
    if specs[0]["model"] != "capacity_charge":
        raise BessContractTermsError(
            f"{where}: {profile_id} pays a capacity charge, and this battery's revenue "
            f"model is {specs[0]['model']!r}"
        )
    return profile_id


def check_contract(config: Mapping[str, Any]) -> None:
    """Refuse a contract name that cannot be reported, before anything is computed."""
    if scenario_contract(config, load_contract_terms()) is not None:
        _first_year(config)


def open_questions(config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """``{term_id: {clause, readings}}`` for the scenario's contract, or empty.

    The placeholder reading comes first, so its number on the form is always 1.
    """
    terms = load_contract_terms()
    profile_id = scenario_contract(config, terms)
    if profile_id is None:
        return {}
    out = {}
    for term in terms.terms_for(profile_id):
        clause = term.by_contract[profile_id]
        out[term.id] = {
            "clause": clause.clause,
            "readings": [reading.text for reading in clause.readings],
        }
    return out


def check_contract_answers(
    config: Mapping[str, Any], answers: Mapping[str, Any], *, on: date
) -> None:
    """Refuse an answer that the contract does not ask for, or whose file is not usable."""
    asked = open_questions(config)
    for term_id, answer in answers.items():
        where = f"bess_contract.{term_id}"
        if answer != UNANSWERED and term_id not in asked:
            raise BessContractTermsError(
                f"{where}: the scenario's battery contract does not ask this"
            )
        if document_source(answer) != SUPPLIED:
            continue
        count = len(asked[term_id]["readings"])
        stated = answer.get("terms") if isinstance(answer, Mapping) else None
        states_reading = isinstance(stated, Mapping) and READING in stated
        if count > 1 and not states_reading:
            raise BessContractTermsError(f"{where}: say which reading it confirms")
        specs = (
            (TermSpec(READING, "reading", "integer", count),) if states_reading else ()
        )
        try:
            verify_document(
                where, parse_document(where, answer, specs), on=on, repo_root=REPO_ROOT
            )
        except EvidenceDocumentError as exc:
            raise BessContractTermsError(str(exc)) from exc


def _confirms(answer: Any, clause: Clause) -> str | None:
    """What a supplied answer says about the readings, or ``None`` when not asked."""
    if document_source(answer) != SUPPLIED or READING not in answer["terms"]:
        return None
    number: int = answer["terms"][READING]
    if number == 0:
        return "None of the readings listed"
    return clause.readings[number - 1].text


def _payments(
    config: Mapping[str, Any], terms: ContractTerms, contract: Contract, source: str
) -> list[dict[str, Any]]:
    """Total contract payment of every operating case under every policy, in LKR."""
    rows = []
    for case in terms.operating_cases:
        paid: dict[str, float] = {}
        for policy_id in contract.policies:
            spec = AssessmentSpec(
                evidence_kind=SYNTHETIC,
                base_scenario=source,
                policy_id=policy_id,
                start_year=_first_year(config),
                seed=0,
                trials=1,
                downside_export_loss_max_fraction=case.export_loss_fraction,
                discharge_cycles_per_year=0.0,
                issue_date="",
                **terms.operation.model_dump(),
            )
            settled = settle_case(
                dict(config),
                spec,
                export_loss_fraction=case.export_loss_fraction,
                cycle_depth_fraction=case.cycle_depth_fraction,
            )
            paid[policy_id] = sum(row.net_payment_lkr for row in settled.annual)
        rows.append(
            {
                "id": case.id,
                "label": case.label,
                "contract_payment_lkr": paid,
                "alternative_minus_placeholder_lkr": {
                    other: paid[other] - paid[contract.placeholder]
                    for other in contract.alternatives
                },
            }
        )
    return rows


def _first_year(config: Mapping[str, Any]) -> int:
    project = config.get("project")
    year = project.get("cod_year") if isinstance(project, Mapping) else None
    if isinstance(year, bool) or not isinstance(year, int):
        raise BessContractTermsError(
            "project.cod_year is needed to date the battery's contract months"
        )
    return year


def contract_terms_result(
    config: Mapping[str, Any],
    *,
    scenario: str,
    answers: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Report the battery's open contract terms, or ``None`` when it names no contract.

    ``answers`` holds the questionnaire's answer for each term id. A term with no answer
    is an open question.
    """
    from finance.bess_contract_profile_verify import verify_bess_contract_profile
    from finance.bess_contract_profiles import load_bess_contract_profile

    terms = load_contract_terms()
    profile_id = scenario_contract(config, terms)
    if profile_id is None:
        return None
    contract = terms.contracts[profile_id]
    open_terms = terms.terms_for(profile_id)
    given = {} if answers is None else dict(answers)
    unknown = set(given) - {term.id for term in terms.terms}
    if unknown:
        raise BessContractTermsError(f"answers for unknown terms: {sorted(unknown)}")
    rows = []
    for term in open_terms:
        clause = term.by_contract[profile_id]
        answer = given[term.id] if term.id in given else UNANSWERED
        source = document_source(answer)
        rows.append(
            {
                "id": term.id,
                "question": term.question,
                "label": term.label,
                "clause": clause.clause,
                "status": "answered" if source == SUPPLIED else "placeholder",
                "source": source,
                "source_text": SOURCE_TEXT[source],
                "answer_confirms": _confirms(answer, clause),
                "readings": [
                    {
                        "text": reading.text,
                        "used": contract.placeholder in reading.policies,
                    }
                    for reading in clause.readings
                ],
            }
        )
    profile = load_bess_contract_profile(profile_id)
    receipt = verify_bess_contract_profile(profile)
    if receipt.profile_id != profile_id:
        raise ValueError(
            f"Verified BESS contract profile_id {receipt.profile_id!r} "
            f"does not match requested {profile_id!r}"
        )
    return {
        "evidence_kind": SYNTHETIC,
        "contract_profile": profile_id,
        "contract": contract.label,
        "tender_number": profile.tender_number,
        "settlement_status": profile.settlement_status,
        "policy_used": contract.placeholder,
        "alternative_policies": list(contract.alternatives),
        "terms": rows,
        "operating_cases": _payments(config, terms, contract, scenario),
        "note": (
            "Made-up operating patterns, not a forecast. The run's own battery revenue "
            "does not use them. A supplied answer is recorded, and the placeholder stays "
            "in use until its evidence is verified and approved."
        ),
        "finance_eligible": False,
    }


__all__ = [
    "BessContractTermsError",
    "ContractTerms",
    "check_contract",
    "check_contract_answers",
    "contract_terms_result",
    "load_contract_terms",
    "open_questions",
    "scenario_contract",
]
