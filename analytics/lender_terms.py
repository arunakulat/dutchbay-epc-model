"""Lender and power purchase terms as scenario inputs with an evidence status (#1629).

This is one module for every scenario. A scenario states its financing terms in YAML. The run
questionnaire asks for each one and for the two signed documents behind them. No question,
rule or label here names a project: a term whose source a scenario does not state is shown as
a placeholder. The module does three things:

* it checks the optional ``lender_terms`` scenario block, which says where each present
  value comes from and records the terms that the model cannot use yet;
* it applies questionnaire answers to a copy of the scenario, and refuses an answer that
  the debt engine would not read, so that no answer is ignored without a message;
* it lists every term with its value, whether the results use it, and its evidence.

An answer never becomes evidence by itself. A supplied document is matched to its SHA-256
but not authenticated, and no term here lifts a HOLD or makes a result bankable.
"""

from __future__ import annotations

import hashlib
import json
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
#: The range a scenario tests a used term over. Asked as ``<term>_low`` and ``<term>_high``.
BAND: Final = "scenario_band"
BAND_ENDS: Final = ("low", "high")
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
#: A scenario's ``evidence_register`` is its own claim, so it never lifts the label.
REGISTER_TEXT: Final = "PLACEHOLDER: see the evidence register (tier: {tier})"
RATE_PATHS: Final[Mapping[str, str]] = {
    "lkr_rate": "LKR",
    "usd_rate": "USD",
    "dfi_rate": "DFI",
}
_RATE_TOLERANCE: Final = 5e-7
_PPA_TERM_COPY: Final = "ppa.ppa_term_years"
_DOCUMENT_KEYS: Final = frozenset({"issuer", "issue_date", "valid_until", "sha256"})
_BLOCK_KEYS: Final = frozenset({"status", "recorded", "documents", "record_sha256"})
#: Digests of the blocks that this process wrote from a verified questionnaire record. A
#: scenario file cannot claim an answer or a document: only these blocks may carry one. The
#: block names its record, so one record's block never stands in for another's.
_VERIFIED_BLOCKS: Final[set[str]] = set()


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
    def calculates(self) -> str: ...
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
    #: For a term the results do not read: what they use instead. Empty for a used term.
    in_use: str
    #: The range the scenario tests this term over, or None.
    tested: tuple[float, float] | None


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


def _digest(block: Mapping[str, Any]) -> str:
    text = json.dumps(block, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_block(
    config: Mapping[str, Any], fields: Iterable[TermField] | None = None
) -> None:
    """Refuse a malformed ``lender_terms`` block. A scenario without one passes.

    Raises:
        LenderTermsError: On an unknown key, term or status, a recorded value that its
            question would not accept, a status for a term the scenario does not state, or
            an answer or document that no verified questionnaire record gave this run.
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
    verified = _digest(block) in _VERIFIED_BLOCKS
    if not verified:
        for claim in ("documents", "record_sha256"):
            if claim in block:
                raise LenderTermsError(
                    f"{BLOCK}.{claim}: only a questionnaire record applied to this run "
                    "can give it; a scenario file cannot claim one"
                )
    for name, value in status.items():
        if name not in known:
            raise LenderTermsError(f"{BLOCK}.status names unknown term {name!r}")
        if value in ANSWERED_TEXT and not verified:
            raise LenderTermsError(
                f"{BLOCK}.status.{name}: only a questionnaire record can give the status "
                f"{value!r}; a scenario file states one of {sorted(STATUS_TEXT)}"
            )
        if value not in STATUS_TEXT and value not in ANSWERED_TEXT:
            raise LenderTermsError(
                f"{BLOCK}.status.{name} must be one of {sorted(STATUS_TEXT)}, "
                f"got {value!r}"
            )
        if _lookup(config, _source(known[name])) is None:
            raise LenderTermsError(
                f"{BLOCK}.status.{name} is set but {_source(known[name])} has no value"
            )
    from analytics.run_intake import IntakeField, RunIntakeError, check_value

    for name, value in recorded.items():
        field = known.get(name)
        if field is None or _source(field) != f"{BLOCK}.recorded.{name}":
            raise LenderTermsError(
                f"{BLOCK}.recorded.{name} is not a recorded-only term; "
                "state it at its own path"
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


def _tranche_shares(config: Mapping[str, Any]) -> dict[str, float]:
    """Each loan currency's share of the debt, split as the debt engine splits it."""
    from finance.debt_v14 import _solve_mix

    terms = _lookup(config, "Financing_Terms")
    if not isinstance(terms, Mapping):
        raise LenderTermsError("the scenario has no Financing_Terms section")
    return {name: t.principal for name, t in _solve_mix(dict(terms), 1.0).items()}


def _truthy(value: Any) -> bool:
    from finance.debt_v14 import _truthy_flag

    return _truthy_flag(value)


def _sweeps(config: Mapping[str, Any], path: str) -> list[tuple[Any, tuple[str, str]]]:
    """Every fixed range the scenario tests ``path`` over, with the names of its ends.

    Monte Carlo and the two-way grid take absolute values, so they replace the scenario's
    own value in each run. A changed value needs a changed range.
    """
    found: list[tuple[Any, tuple[str, str]]] = []
    parameters = _lookup(config, "monte_carlo.parameters")
    if isinstance(parameters, list):
        found += [
            (p, ("low", "high"))
            for p in parameters
            if isinstance(p, Mapping) and p.get("name") == path
        ]
    for side in ("param_a", "param_b"):
        driver = _lookup(config, f"interaction_grid.{side}")
        if isinstance(driver, Mapping) and driver.get("variable_name") == path:
            found.append((driver, ("low_value", "high_value")))
    return found


def _tested(config: Mapping[str, Any], path: str) -> tuple[float, float] | None:
    ends = [
        (float(sweep[low]), float(sweep[high]))
        for sweep, (low, high) in _sweeps(config, path)
        if low in sweep and high in sweep
    ]
    if not ends:
        return None
    return min(low for low, _ in ends), max(high for _, high in ends)


def tested_range(config: Mapping[str, Any], path: str) -> tuple[float, float] | None:
    """The lowest and highest value the scenario tests ``path`` over, or ``None``."""
    return _tested(config, path)


def band_text(config: Mapping[str, Any], field_id: str) -> str:
    """The end of the tested range that question ``field_id`` asks for, in words."""
    name, _, end = field_id.removeprefix(f"{SECTION}.").rpartition("_")
    tested = _tested(config, _source(_fields(_catalog_fields())[name]))
    if tested is None:
        return "Not needed: this scenario tests no range for the term"
    return f"{tested[BAND_ENDS.index(end)]:g}"


def _apply_bands(
    scenario: MutableMapping[str, Any],
    answers: Mapping[str, Mapping[str, Any]],
    catalog: tuple[TermField, ...],
    terms: Mapping[str, TermField],
) -> list[str]:
    """Move the tested ranges with the answers, or refuse an answer they would hide."""
    ids = {term_name(f): f.id for f in catalog if f.applies == BAND}
    applied: list[str] = []
    for name, field in terms.items():
        if field.applies != USED:
            continue
        path = _source(field)
        wanted = [f"{name}_{end}" for end in BAND_ENDS]
        band = {
            key: answers[ids[key]]["value"]
            for key in wanted
            if key in ids and answers[ids[key]]["status"] == "provided"
        }
        sweeps = _sweeps(scenario, path)
        if band and not sweeps:
            raise LenderTermsError(
                f"{SECTION}.{next(iter(band))}: this scenario does not test a range for "
                "this term, so the answer would have no effect"
            )
        if not sweeps or (answers[field.id]["status"] != "provided" and not band):
            continue
        if len(band) != len(wanted):
            tested = _tested(scenario, path)
            raise LenderTermsError(
                f"{SECTION}.{name}: this scenario tests the term over a fixed range "
                f"{tested}, which would hide the answer in the risk results; "
                + (
                    "also answer " + " and ".join(f"{SECTION}.{key}" for key in wanted)
                    if all(key in ids for key in wanted)
                    else "change the range in the scenario file"
                )
            )
        value = float(_lookup(scenario, path))
        low, high = (float(band[key]) for key in wanted)
        if not low <= value <= high or low == high:
            raise LenderTermsError(
                f"{SECTION}.{name}: the range {low} to {high} must contain the value "
                f"{value}"
            )
        for sweep, (low_key, high_key) in sweeps:
            sweep[low_key], sweep[high_key] = low, high
            if "base_value" in sweep:
                sweep["base_value"] = value
        applied += [ids[key] for key in wanted]
    return applied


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
        resolve_upfront_fee_payment,
    )

    try:
        sizing = resolve_debt_sizing_terms(config)
        months, months_path = resolve_dsra_target_months(config)
        form, form_path = resolve_dsra_funding_form(config)
        resolve_dsra_lc_fee_rate(config)
        resolve_upfront_fee_payment(config)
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
    record_sha256: str,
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
        if name == "ppa_term_years" and _lookup(scenario, _PPA_TERM_COPY) is not None:
            _set(scenario, _PPA_TERM_COPY, entry["value"])
    applied += _apply_bands(scenario, answers, catalog, terms)
    if not applied:
        return []
    for name, value in supplied.items():
        _set(scenario, f"{BLOCK}.documents.{name}", value)
    if used:
        _check_read_by_engine(scenario, used)
    _check_rate_basis(scenario, terms)
    _set(scenario, f"{BLOCK}.record_sha256", record_sha256)
    _VERIFIED_BLOCKS.add(_digest(scenario[BLOCK]))
    validate_block(scenario, catalog)
    return applied


def evidence_text(config: Mapping[str, Any], name: str, value: Any) -> str:
    """What the present value of term ``name`` rests on, in words."""
    if value is None:
        return OPEN_TEXT
    block = config.get(BLOCK)
    status = _part(block, "status").get(name) if isinstance(block, Mapping) else None
    if status is None:
        entry = "tariff" if name == "tariff_lkr_per_kwh" else "debt_terms"
        tier = _lookup(config, f"evidence_register.entries.{entry}.tier")
        if tier is None or name in PPA_TERMS - {"tariff_lkr_per_kwh"}:
            return NOT_STATED_TEXT
        return REGISTER_TEXT.format(tier=tier)
    if status in STATUS_TEXT:
        return STATUS_TEXT[status]
    return ANSWERED_TEXT[status].format(document=DOCUMENT_NAMES[_document_of(name)])


def _idle_terms(config: Mapping[str, Any]) -> dict[str, str]:
    """Terms the engine reads in another structure but not in this one, with the reason."""
    from finance.debt_v14 import _AMORT_ANNUITY_STYLES, _DSCR_SIZING_MODES

    shares = _tranche_shares(config)
    idle = {
        name: f"the scenario has no {currency} loan, so this rate would have no effect"
        for name, currency in RATE_PATHS.items()
        if shares[currency] <= 0.0
    }
    sizing = str(_lookup(config, "Financing_Terms.debt_sizing")).lower()
    if sizing not in _DSCR_SIZING_MODES:
        for name in ("bind_downside", "downside_ratio", "downside_dscr"):
            idle[name] = (
                "the scenario fixes the debt share and does not size the debt by coverage "
                "(Financing_Terms.debt_sizing), so the downside case would have no effect"
            )
        style = str(_lookup(config, "Financing_Terms.amortization_style")).lower()
        if style in _AMORT_ANNUITY_STYLES:
            idle["target_dscr"] = (
                "the scenario fixes the debt share and repays it in level instalments, so "
                "a sizing ratio would have no effect"
            )
    elif not _truthy(_lookup(config, "Financing_Terms.bind_downside")):
        for name in ("downside_ratio", "downside_dscr"):
            idle[name] = (
                "this has no effect unless the downside case limits the debt; also "
                f"answer {SECTION}.bind_downside with true"
            )
    paid_from = _lookup(config, "Financing_Terms.fees.upfront_paid_from")
    if (
        str(_lookup(config, "wacc.mode")).lower() != "build_up"
        and paid_from != "equity"
    ):
        idle["upfront_fee"] = (
            "the scenario does not build its cost of capital from the loan "
            "(wacc.mode is not build_up) and no shareholder pays the fee in cash, so it "
            "would have no effect"
        )
    return idle


def _in_use(
    config: Mapping[str, Any],
    name: str,
    field: TermField,
    value: Any,
    idle: Mapping[str, str],
) -> str:
    """What the results use where they do not read term ``name``. Empty when they do."""
    if field.applies == USED:
        if name in idle:
            reason = idle[name].partition("; also")[0].partition(", so ")[0]
            return f"Not used: {reason}"
        return "Not set in this scenario" if value is None else ""
    if name == "ppa_term_years":
        life = _lookup(config, "returns.project_life_years")
        if life is not None:
            return f"The results run for the project life, {life} years"
    if name == "tariff_indexation":
        from finance.tariff_indexation import resolve_om_indexation

        indexed = resolve_om_indexation(config)
        if indexed is None:
            return "The tariff is not indexed in the results"
        return (
            f"{indexed.escalable_om_lkr_per_kwh:g} LKR per kWh of the tariff rises "
            f"{indexed.annual_rate:.2%} a year"
        )
    if name == "curtailment_terms":
        share = _lookup(config, "project.curtailment_pct")
        if share is not None:
            return f"The results leave out {float(share):.1%} of energy as curtailed"
    if name == "payment_security":
        from finance.debt_v14 import parse_payment_support_block

        ps_block = parse_payment_support_block(config)
        if ps_block is not None:
            months_txt = (
                f", {ps_block.coverage_months:g} months"
                if ps_block.coverage_months is not None
                else ""
            )
            return (
                "Recorded advisory Financing_Terms.payment_support "
                f"({ps_block.instrument_kind}{months_txt}, {ps_block.issuer_role}, "
                f"tier: {ps_block.evidence_tier}); no payment-support cash flow is modelled"
            )
    return field.calculates.removeprefix("Nothing yet.").strip() or "Nothing"


def payment_support_disclosure(
    config: Mapping[str, Any],
    *,
    annual_debt_service_usd: float | None = None,
) -> dict[str, Any] | None:
    """Return structured advisory disclosure for ``Financing_Terms.payment_support``, or ``None``.

    Preserves ``authenticated_lender_commitment=False``, ``finance_eligible=False``, and
    ``used_by_model=False`` so recorded payment-support metadata never self-certifies.
    """
    from finance.debt_v14 import (
        parse_payment_support_block,
        reconcile_payment_support_exposure,
    )

    block = parse_payment_support_block(config)
    if block is None:
        return None
    exposure: dict[str, Any] | None = None
    if annual_debt_service_usd is not None and (
        block.coverage_months is not None
        or (
            block.instrument_kind == "none"
            and block.annual_fee_pct is None
            and block.upfront_fee_pct is None
        )
    ):
        exposure = reconcile_payment_support_exposure(
            block, annual_debt_service_usd
        ).model_dump(mode="json")
    return {
        "enabled": False,
        "used_by_model": False,
        "instrument_kind": block.instrument_kind,
        "issuer_role": block.issuer_role,
        "currency": block.currency,
        "coverage_months": block.coverage_months,
        "annual_fee_pct": block.annual_fee_pct,
        "upfront_fee_pct": block.upfront_fee_pct,
        "evidence_tier": block.evidence_tier,
        "source_reference": block.source_reference,
        "exposure_summary": exposure,
        "authenticated_lender_commitment": False,
        "finance_eligible": False,
    }


def report_notes(config: Mapping[str, Any]) -> tuple[str, ...]:
    """What the lists do not show: limits that bind, and the rate that no question sets."""
    notes = [
        "A used term can still leave the results as they are, when another limit sets the "
        "debt."
    ]
    from finance.debt_v14 import _DSCR_SIZING_MODES, parse_payment_support_block

    rate = _lookup(config, "Financing_Terms.interest_rate_nominal")
    sizing = str(_lookup(config, "Financing_Terms.debt_sizing")).lower()
    if rate is not None and sizing in _DSCR_SIZING_MODES:
        notes.append(
            f"The debt capacity detail is discounted at {float(rate):.2%} "
            "(Financing_Terms.interest_rate_nominal). No question asks for this rate, and an "
            "answer on the loan rates does not change it. It moves neither the debt nor the "
            "returns."
        )
    ps_block = parse_payment_support_block(config)
    if ps_block is not None:
        notes.append(
            "Financing_Terms.payment_support is recorded as advisory metadata only "
            f"(instrument_kind={ps_block.instrument_kind}, issuer_role={ps_block.issuer_role}, "
            f"evidence_tier={ps_block.evidence_tier}, authenticated_lender_commitment=False, "
            "finance_eligible=False); no payment-support cash flow is modelled."
        )
    return tuple(notes)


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
                in_use=_in_use(config, name, field, value, idle),
                tested=(
                    _tested(config, _source(field)) if field.applies == USED else None
                ),
            )
        )
    return tuple(rows)


__all__ = [
    "BAND",
    "BLOCK",
    "DOCUMENTS",
    "LenderTermRow",
    "LenderTermsError",
    "RECORDED",
    "SECTION",
    "USED",
    "apply_lender_answers",
    "band_text",
    "evidence_text",
    "lender_term_rows",
    "payment_support_disclosure",
    "report_notes",
    "validate_block",
]
