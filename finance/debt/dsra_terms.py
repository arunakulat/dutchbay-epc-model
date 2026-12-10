"""DSRA funding form and evidence basis as scenario inputs (#1399 Part B, slice 1).

The reserve's funding form and the evidence behind its terms are per-project scenario
inputs, not facts the model waits for. A scenario states them in YAML; a term sheet, when a
project has one, is recorded as evidence for those inputs in the scenario's own
``evidence_register`` (taxonomy: ``config/evidence_register.yaml``).

Funding form
    ``<financing section>.dsra.funding_form`` names how the reserve is funded:

    * ``build_from_cfads``: built from operating cash by the equity waterfall (the
      default, and what every committed scenario does today);
    * ``cash_at_close``: funded at financial close by additional equity.

    ``letter_of_credit`` is a recognised form that the engine does not model yet, so it is
    refused by name rather than silently treated as one of the two above. The older
    ``dsra.fund_at_close`` flag still works: ``true`` means ``cash_at_close``. A scenario
    that sets both must make them agree.

Evidence basis
    The basis label published beside both DSRA month figures is read from the scenario's
    ``evidence_register.entries``: the ``dsra`` entry when present, else ``debt_terms``. Only
    a ``contracted`` entry that cites an ``evidence_ref`` is labelled
    ``term_sheet_evidenced``. Any weaker tier is labelled ``<tier>_no_term_sheet``, and a
    scenario with no entry keeps ``assumption_no_term_sheet``. A ``contracted`` claim with no
    ``evidence_ref`` is refused: a typed value is never promoted to transaction evidence.

Labels only: nothing here moves a figure.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Tuple

from finance.debt.constants import DSRA_TARGET_BASIS
from finance.debt.helpers import _section_case_insensitive, _truthy_flag
from finance.debt.terms import _financing_key_prefix

#: Funding forms the engine models.
MODELLED_FUNDING_FORMS: Tuple[str, ...] = ("build_from_cfads", "cash_at_close")
#: Funding forms a term sheet may name that the engine does not model yet.
UNMODELLED_FUNDING_FORMS: Tuple[str, ...] = ("letter_of_credit",)

#: Basis label for DSRA terms backed by a cited, contracted term sheet.
TERM_SHEET_EVIDENCED_BASIS = "term_sheet_evidenced"

_CONTRACTED_TIER = "contracted"
_EVIDENCE_ENTRY_KEYS: Tuple[str, ...] = ("dsra", "debt_terms")


def _financing_section(config: Mapping[str, Any]) -> Tuple[Mapping[str, Any], str]:
    prefix = _financing_key_prefix(config)
    section: Mapping[str, Any] = (
        (_section_case_insensitive(config, prefix[:-1]) or {}) if prefix else config
    )
    return section, prefix


def _dsra_block(section: Mapping[str, Any]) -> Mapping[str, Any]:
    block = section.get("dsra")
    return block if isinstance(block, Mapping) else {}


def resolve_dsra_funding_form(config: Mapping[str, Any]) -> Tuple[str, str]:
    """Return the DSRA funding form and the key that set it.

    Read from the same financing section as the DSRA months (``Financing_Terms``, else
    ``financing``, else ``debt``, else the top level).

    Raises:
        ValueError: If ``funding_form`` is not a recognised form, names a form the engine
            does not model, or disagrees with ``fund_at_close``.
    """
    section, prefix = _financing_section(config)
    dsra = _dsra_block(section)
    form_path = f"{prefix}dsra.funding_form"
    flag_path = f"{prefix}dsra.fund_at_close"
    has_flag = "fund_at_close" in dsra
    flag = _truthy_flag(dsra.get("fund_at_close")) if has_flag else None

    if "funding_form" not in dsra:
        if flag:
            return "cash_at_close", flag_path
        return "build_from_cfads", (flag_path if has_flag else "not_declared")

    raw = dsra.get("funding_form")
    form = raw.strip().lower() if isinstance(raw, str) else None
    if form in UNMODELLED_FUNDING_FORMS:
        raise ValueError(
            f"{form_path} is {raw!r}, a funding form the engine does not model yet "
            "(#1399 Part B, slice 1b). Use 'build_from_cfads' or 'cash_at_close', and "
            "record the term sheet's form in the evidence register."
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


def _evidence_entry(
    config: Mapping[str, Any],
) -> Tuple[Optional[str], Mapping[str, Any]]:
    block = config.get("evidence_register")
    entries = block.get("entries") if isinstance(block, Mapping) else None
    if isinstance(entries, (list, tuple)):
        entries = {
            str(rec.get("assumption")): rec
            for rec in entries
            if isinstance(rec, Mapping) and "assumption" in rec
        }
    if not isinstance(entries, Mapping):
        return None, {}
    for key in _EVIDENCE_ENTRY_KEYS:
        rec = entries.get(key)
        if isinstance(rec, Mapping):
            return key, rec
    return None, {}


def resolve_dsra_terms_basis(config: Mapping[str, Any]) -> Tuple[str, str]:
    """Return the DSRA terms' evidence basis label and the register entry it came from.

    Raises:
        ValueError: If the entry claims the ``contracted`` tier without an
            ``evidence_ref``.
    """
    key, entry = _evidence_entry(config)
    if key is None:
        return DSRA_TARGET_BASIS, "not_declared"
    path = f"evidence_register.entries.{key}"
    tier = str(entry.get("tier") or "").strip().lower()
    if tier == _CONTRACTED_TIER:
        ref = entry.get("evidence_ref")
        if not (isinstance(ref, str) and ref.strip()):
            raise ValueError(
                f"{path} claims tier 'contracted' but cites no evidence_ref. Name the "
                "admitted term-sheet evidence (DATA-01 manifest id), or use a weaker tier."
            )
        return TERM_SHEET_EVIDENCED_BASIS, path
    if not tier:
        return DSRA_TARGET_BASIS, path
    return f"{tier}_no_term_sheet", path


__all__ = [
    "MODELLED_FUNDING_FORMS",
    "TERM_SHEET_EVIDENCED_BASIS",
    "UNMODELLED_FUNDING_FORMS",
    "resolve_dsra_funding_form",
    "resolve_dsra_terms_basis",
]
