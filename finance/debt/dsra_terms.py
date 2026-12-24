"""DSRA funding form and evidence basis as scenario inputs (#1399 Part B, slice 1).

The reserve's funding form and the evidence behind its terms are per-project scenario
inputs, not facts the model waits for. A scenario states them in YAML; a term sheet, when a
project has one, is recorded as evidence for those inputs in the scenario's own
``evidence_register`` (taxonomy: ``config/evidence_register.yaml``).

Funding form
    ``<financing section>.dsra.funding_form`` names how the reserve is funded:

    * ``build_from_cfads``: built from operating cash by the equity waterfall (the
      default, and what every committed scenario does today);
    * ``cash_at_close``: funded at financial close by additional equity;
    * ``letter_of_credit``: a standby letter of credit for the reserve amount replaces the
      cash reserve. It needs ``dsra.lc_fee_pct`` (a decimal annual fee on the LC amount).
      The waterfall draws it to meet a debt-service shortfall and reimburses the draw
      before equity (slice 1b).

    The older
    ``dsra.fund_at_close`` flag still works: ``true`` means ``cash_at_close``. A scenario
    that sets both must make them agree.

Top-up and release
    ``dsra.top_up_years`` is the number of years over which the reserve may be built or
    rebuilt: each year's top-up is at most the year's requirement divided by it. ``1``, the
    behaviour when it is absent, tops the reserve up from all cash after debt service.
    ``dsra.release`` says when cash above the requirement goes back to equity:

    * ``as_requirement_falls``: each year, as debt service falls (the behaviour when it is
      absent);
    * ``after_final_service``: only in the first year after the last scheduled debt service.

    Both apply to a cash reserve, so a letter-of-credit reserve refuses them.

Evidence basis
    The basis label published beside both DSRA month figures is read from the scenario's
    ``evidence_register.entries.debt_terms`` (the DSRA is a debt term, and ``debt_terms``
    is the taxonomy's material assumption for it). Only a ``contracted`` entry that cites
    an ``evidence_ref`` is labelled ``term_sheet_evidenced``. Any weaker tier of the
    taxonomy is labelled ``<tier>_no_term_sheet``, and a scenario with no entry keeps
    ``assumption_no_term_sheet``. A malformed register or entry, a tier outside the
    taxonomy, ``measured`` and a ``contracted`` claim with no ``evidence_ref`` are refused:
    a typed value is never promoted to transaction evidence.

The evidence labels move no figure.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Tuple

from finance.debt.constants import DSRA_TARGET_BASIS
from finance.debt.helpers import _section_case_insensitive
from finance.debt.terms import _financing_key_prefix

#: Funding forms the engine models.
MODELLED_FUNDING_FORMS: Tuple[str, ...] = (
    "build_from_cfads",
    "cash_at_close",
    "letter_of_credit",
)
#: Funding forms a term sheet may name that the engine does not model yet.
UNMODELLED_FUNDING_FORMS: Tuple[str, ...] = ()
#: Upper bound on the letter-of-credit fee, as a decimal per year.
LC_FEE_MAX = 0.2

#: Top-up period and release rule of the waterfall when a scenario declares neither.
DEFAULT_TOP_UP_YEARS = 1
RELEASE_AS_REQUIREMENT_FALLS = "as_requirement_falls"
RELEASE_AFTER_FINAL_SERVICE = "after_final_service"
RELEASE_RULES: Tuple[str, ...] = (
    RELEASE_AS_REQUIREMENT_FALLS,
    RELEASE_AFTER_FINAL_SERVICE,
)

#: Basis label for DSRA terms backed by a cited, contracted term sheet.
TERM_SHEET_EVIDENCED_BASIS = "term_sheet_evidenced"

_CONTRACTED_TIER = "contracted"
_MEASURED_TIER = "measured"
_EVIDENCE_ENTRY_KEY = "debt_terms"
_EVIDENCE_PATH = f"evidence_register.entries.{_EVIDENCE_ENTRY_KEY}"


def _financing_section(config: Mapping[str, Any]) -> Tuple[Mapping[str, Any], str]:
    prefix = _financing_key_prefix(config)
    section: Mapping[str, Any] = (
        (_section_case_insensitive(config, prefix[:-1]) or {}) if prefix else config
    )
    return section, prefix


_TRUE_FLAGS = frozenset({"1", "true", "yes", "y", "on"})
_FALSE_FLAGS = frozenset({"0", "false", "no", "n", "off"})


_CANONICAL_DSRA_KEYS = frozenset(
    {"funding_form", "fund_at_close", "lc_fee_pct", "top_up_years", "release"}
)


def _dsra_block(section: Mapping[str, Any], prefix: str) -> Mapping[str, Any]:
    for key in section:
        if isinstance(key, str) and key != "dsra" and key.strip().lower() == "dsra":
            location = prefix.rstrip(".") or "config"
            raise ValueError(
                f"{location} contains non-canonical key {key!r}; use 'dsra'."
            )
    if "dsra" not in section or section["dsra"] is None:
        return {}
    block = section["dsra"]
    if not isinstance(block, Mapping):
        raise ValueError(f"{prefix}dsra must be a mapping; got {block!r}.")
    for key in block:
        if (
            isinstance(key, str)
            and key not in _CANONICAL_DSRA_KEYS
            and key.strip().lower() in _CANONICAL_DSRA_KEYS
        ):
            canonical = key.strip().lower()
            raise ValueError(
                f"{prefix}dsra contains non-canonical key {key!r}; use {canonical!r}."
            )
    return block


def _fund_at_close_flag(raw: Any, path: str) -> bool:
    """The legacy flag as a bool: a bool, 0/1, or a yes/no word; anything else is refused."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        word = raw.strip().lower()
        if word in _TRUE_FLAGS:
            return True
        if word in _FALSE_FLAGS:
            return False
    raise ValueError(f"{path} must be true or false; got {raw!r}.")


def resolve_dsra_funding_form(config: Mapping[str, Any]) -> Tuple[str, str]:
    """Return the DSRA funding form and the key that set it.

    Read from the same financing section as the DSRA months (``Financing_Terms``, else
    ``financing``, else ``debt``, else the top level).

    Raises:
        ValueError: If ``funding_form`` is not a recognised form, names a form the engine
            does not model, or disagrees with ``fund_at_close``.
    """
    section, prefix = _financing_section(config)
    dsra = _dsra_block(section, prefix)
    form_path = f"{prefix}dsra.funding_form"
    flag_path = f"{prefix}dsra.fund_at_close"
    has_flag = "fund_at_close" in dsra
    flag = _fund_at_close_flag(dsra["fund_at_close"], flag_path) if has_flag else None

    if "funding_form" not in dsra:
        if flag:
            return "cash_at_close", flag_path
        return "build_from_cfads", (flag_path if has_flag else "not_declared")

    raw = dsra.get("funding_form")
    form = raw.strip().lower() if isinstance(raw, str) else None
    if form in UNMODELLED_FUNDING_FORMS:
        raise ValueError(
            f"{form_path} is {raw!r}, a funding form the engine does not model yet "
            "(#1399 Part B). Use one of "
            f"{', '.join(MODELLED_FUNDING_FORMS)}, and record the term sheet's form in "
            "the evidence register."
        )
    if form not in MODELLED_FUNDING_FORMS:
        allowed = ", ".join(MODELLED_FUNDING_FORMS + UNMODELLED_FUNDING_FORMS)
        raise ValueError(f"{form_path} must be one of {allowed}; got {raw!r}.")
    if has_flag and flag != (form == "cash_at_close"):
        raise ValueError(
            f"{form_path} is {form!r} but {flag_path} is {dsra.get('fund_at_close')!r}. "
            "Set one of them, or make them agree."
        )
    return form, form_path


def resolve_dsra_lc_fee_rate(config: Mapping[str, Any]) -> Tuple[float, str]:
    """Return the letter-of-credit fee rate and its key; ``(0.0, "not_applicable")`` otherwise.

    The fee has no code default: a ``letter_of_credit`` form without ``dsra.lc_fee_pct`` is
    refused, and so is ``lc_fee_pct`` under any other form, which would be dead config.

    Raises:
        ValueError: If the fee is missing, not a finite decimal in ``[0, LC_FEE_MAX]``, or
            set under a form that does not use it.
    """
    form, _ = resolve_dsra_funding_form(config)
    section, prefix = _financing_section(config)
    dsra = _dsra_block(section, prefix)
    path = f"{prefix}dsra.lc_fee_pct"
    if form != "letter_of_credit":
        if "lc_fee_pct" in dsra:
            raise ValueError(
                f"{path} is set but the DSRA funding form is {form!r}; it applies only to "
                "'letter_of_credit'. Remove it or change the form."
            )
        return 0.0, "not_applicable"
    raw = dsra.get("lc_fee_pct")
    if raw is None or isinstance(raw, bool):
        raise ValueError(
            f"{path} is required for a letter-of-credit DSRA: the annual fee on the LC "
            f"amount as a decimal in [0, {LC_FEE_MAX}]; got {raw!r}."
        )
    try:
        rate = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path} must be a decimal number; got {raw!r}.") from exc
    if not math.isfinite(rate) or not 0.0 <= rate <= LC_FEE_MAX:
        raise ValueError(
            f"{path} must be a decimal in [0, {LC_FEE_MAX}] (0.015 is 1.5% a year); "
            f"got {raw!r}."
        )
    return rate, path


def resolve_dsra_reserve_terms(config: Mapping[str, Any]) -> Tuple[int, str, str]:
    """Return the top-up years, the release rule and whether the scenario declares either.

    The third item is ``"declared"`` or ``"not_declared"``.

    Raises:
        ValueError: If ``dsra.top_up_years`` is not a whole number of at least 1, if
            ``dsra.release`` is not a rule in :data:`RELEASE_RULES`, or if either asks for
            something other than the default under a letter-of-credit reserve.
    """
    form, _ = resolve_dsra_funding_form(config)
    section, prefix = _financing_section(config)
    dsra = _dsra_block(section, prefix)
    years, release = DEFAULT_TOP_UP_YEARS, RELEASE_AS_REQUIREMENT_FALLS
    years_path, release_path = f"{prefix}dsra.top_up_years", f"{prefix}dsra.release"
    if "top_up_years" in dsra:
        raw_years = dsra["top_up_years"]
        if type(raw_years) is not int or raw_years < 1:
            raise ValueError(
                f"{years_path} must be a whole number of at least 1; got {raw_years!r}."
            )
        years = raw_years
    if "release" in dsra:
        raw_release = dsra["release"]
        rule = raw_release.strip().lower() if isinstance(raw_release, str) else None
        if rule not in RELEASE_RULES:
            raise ValueError(
                f"{release_path} must be one of {', '.join(RELEASE_RULES)}; "
                f"got {raw_release!r}."
            )
        release = rule
    changes_reserve = (years, release) != (
        DEFAULT_TOP_UP_YEARS,
        RELEASE_AS_REQUIREMENT_FALLS,
    )
    if form == "letter_of_credit" and changes_reserve:
        raise ValueError(
            f"{years_path} and {release_path} apply to a cash reserve, but the DSRA "
            "funding form is 'letter_of_credit'. Remove them or change the form."
        )
    declared = "top_up_years" in dsra or "release" in dsra
    return years, release, "declared" if declared else "not_declared"


def _evidence_entry(config: Mapping[str, Any]) -> Tuple[bool, Mapping[str, Any]]:
    """Return whether ``evidence_register.entries.debt_terms`` exists, and the entry.

    A present block of the wrong shape, duplicate assumption keys in list form, or
    non-canonical container/``debt_terms`` key variants are refused naming their path,
    never skipped.
    """
    for key in config:
        if (
            isinstance(key, str)
            and key != "evidence_register"
            and key.strip().lower() == "evidence_register"
        ):
            raise ValueError(
                f"config contains non-canonical key {key!r}; use 'evidence_register'."
            )
    if "evidence_register" not in config:
        return False, {}
    block = config["evidence_register"]
    if not isinstance(block, Mapping):
        raise ValueError(
            f"evidence_register must be a mapping; got {type(block).__name__}."
        )
    for key in block:
        if (
            isinstance(key, str)
            and key != "entries"
            and key.strip().lower() == "entries"
        ):
            raise ValueError(
                f"evidence_register contains non-canonical key {key!r}; use 'entries'."
            )
    if "entries" not in block or block["entries"] is None:
        return False, {}
    entries = block["entries"]
    if isinstance(entries, (list, tuple)):
        records: dict[str, Mapping[str, Any]] = {}
        seen_normalized: set[str] = set()
        for index, rec in enumerate(entries):
            if not isinstance(rec, Mapping):
                raise ValueError(
                    f"evidence_register.entries[{index}] must be a mapping with a "
                    f"string 'assumption' key; got {rec!r}."
                )
            raw_assumption = rec.get("assumption")
            if not isinstance(raw_assumption, str) or not raw_assumption.strip():
                raise ValueError(
                    f"evidence_register.entries[{index}] must be a mapping with a "
                    f"non-empty string 'assumption' key; got {rec!r}."
                )
            norm_assumption = raw_assumption.strip().lower()
            if norm_assumption in seen_normalized:
                raise ValueError(
                    f"evidence_register.entries[{index}] duplicates assumption "
                    f"{raw_assumption!r}."
                )
            seen_normalized.add(norm_assumption)
            records[raw_assumption] = rec
        entries = records
    if not isinstance(entries, Mapping):
        raise ValueError(
            "evidence_register.entries must be a mapping or a list of records; got "
            f"{type(entries).__name__}."
        )
    for key in entries:
        if (
            isinstance(key, str)
            and key != _EVIDENCE_ENTRY_KEY
            and key.strip().lower() == _EVIDENCE_ENTRY_KEY
        ):
            raise ValueError(
                f"evidence_register.entries contains non-canonical key {key!r}; "
                f"use {_EVIDENCE_ENTRY_KEY!r}."
            )
    if _EVIDENCE_ENTRY_KEY not in entries:
        return False, {}
    entry = entries[_EVIDENCE_ENTRY_KEY]
    if not isinstance(entry, Mapping):
        raise ValueError(
            f"{_EVIDENCE_PATH} must be a mapping with a 'tier'; got {entry!r}."
        )
    return True, entry


def resolve_dsra_terms_basis(config: Mapping[str, Any]) -> Tuple[str, str]:
    """Return the DSRA terms' evidence basis label and the register entry it came from.

    The DSRA is a debt term, so its evidence is the scenario's ``debt_terms`` entry, a
    material assumption in ``config/evidence_register.yaml``.

    Raises:
        ValueError: If the register or entry is malformed, the tier is not a tier of the
            taxonomy, the tier is ``measured`` (which no lender term can carry), or the
            tier is ``contracted`` without an ``evidence_ref``.
    """
    from analytics.evidence_register import load_taxonomy

    present, entry = _evidence_entry(config)
    if not present:
        return DSRA_TARGET_BASIS, "not_declared"
    raw = entry.get("tier")
    tiers = load_taxonomy().tiers
    if not isinstance(raw, str) or raw.strip().lower() not in tiers:
        raise ValueError(
            f"{_EVIDENCE_PATH}.tier must be one of {', '.join(tiers)}; got {raw!r}."
        )
    tier = raw.strip().lower()
    if tier == _MEASURED_TIER:
        raise ValueError(
            f"{_EVIDENCE_PATH}.tier is 'measured', which a lender term cannot carry. "
            "Use 'contracted' with an evidence_ref for a term sheet, or a weaker tier."
        )
    if tier == _CONTRACTED_TIER:
        ref = entry.get("evidence_ref")
        if not (isinstance(ref, str) and ref.strip()):
            raise ValueError(
                f"{_EVIDENCE_PATH} claims tier 'contracted' but cites no evidence_ref. "
                "Name the admitted term-sheet evidence (DATA-01 manifest id), or use a "
                "weaker tier."
            )
        return TERM_SHEET_EVIDENCED_BASIS, _EVIDENCE_PATH
    return f"{tier}_no_term_sheet", _EVIDENCE_PATH


__all__ = [
    "DEFAULT_TOP_UP_YEARS",
    "LC_FEE_MAX",
    "MODELLED_FUNDING_FORMS",
    "RELEASE_AFTER_FINAL_SERVICE",
    "RELEASE_AS_REQUIREMENT_FALLS",
    "RELEASE_RULES",
    "TERM_SHEET_EVIDENCED_BASIS",
    "UNMODELLED_FUNDING_FORMS",
    "resolve_dsra_funding_form",
    "resolve_dsra_lc_fee_rate",
    "resolve_dsra_reserve_terms",
    "resolve_dsra_terms_basis",
]
