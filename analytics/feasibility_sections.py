"""Feasibility-report section schema — the 20-section taxonomy resolver (issue #616).

A full renewable-energy **project feasibility report** is broader than the lender
financial-model report the pipeline already renders: it wraps the model outputs in the
complete IC/DFI document skeleton — executive investment thesis, site & permits, technology
basis, E&S and climate resilience, construction logistics, risk register, appendices (the
static-audit §11 twenty-section list). This module is the config-first schema for that
skeleton: WHICH sections exist, in WHAT order, under WHICH group (technical / financial /
legal / environmental & social / grid / logistics / risk), and how a scenario's authored
coverage rolls up.

A scenario may declare a ``feasibility_sections.sections`` block mapping each canonical
section to a declaration record (``status`` complete/draft/not_applicable, optional
``narrative``, optional ``na_reason``); this validates it against the taxonomy and rolls
coverage up per group and overall — critically the list of canonical sections still
**missing**, because an IC pack with holes is not decision-grade.

It mirrors :mod:`analytics.conditions_precedent` (slice 2) deliberately:

- **Config-first** (CESSPIT / CCCDIR — never a Python literal). The taxonomy (the ordered
  declaration scale + the canonical groups + the ordered 20 sections) lives in
  ``config/feasibility_sections.yaml``; the enforcement policy resolves
  ``scenario feasibility_sections.{enforce,require_complete}`` →
  ``config/defaults.yaml`` ``defaults.feasibility_sections.*``.
- **Pure presentation schema**: raises / warns / no-ops; it changes no computed number
  (byte-identical economics) and recomputes nothing — every number a rendered section will
  ever show originates from the canonical pipeline run (no IRR/NPV outside
  ``finance/irr.py``). The models are frozen pydantic ``extra="forbid"`` contracts,
  consistent with :mod:`app.reports.report_model`'s section models — this schema EXTENDS the
  lender ``ReportContext`` pattern; it does not fork a second report model.

**Soft by default** (``enforce: false``, ``require_complete: false``) — a scenario with no /
partial authored sections is *reported on*, never broken (render-when-present). An IC-grade
scenario opts into hard enforcement (``require_complete: true`` to demand a declared status
for all 20 canonical sections).

The analysis is split (CCCDIR): :func:`build_feasibility_report` is a *pure, tolerant*
builder (the report pack consumes it too); :func:`validate_feasibility_sections` applies the
policy.

This is slice 1 of 5 of the feasibility-report generator (issue #616): the section schema +
taxonomy. The remaining slices (IC summary + red-flag section #706, evidence-completeness
score #707, route/template wiring #708) build on these models.
"""

from __future__ import annotations

import hashlib
import logging
import math
import numbers
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple

import numpy as np
from pydantic import BaseModel, ConfigDict, StrictBool

from analytics.config_schema import RequiredFieldSpec, register_required_fields

logger = logging.getLogger(__name__)

_DEFAULTS_PATH = Path(__file__).resolve().parents[1] / "config" / "defaults.yaml"
_TAXONOMY_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "feasibility_sections.yaml"
)

#: The one declaration that documents an exclusion (needs a reason, not rendered).
_NOT_APPLICABLE_STATUS = "not_applicable"

#: Recognised OPTIONAL per-section technology lens (issue #851). PRESENTATION metadata only —
#: it never gates coverage. ``shared`` = spans every active technology (rendered as a per-tech
#: sub-chapter for each active tech); a specific tag = reads under one technology only.
_SECTION_TECHNOLOGIES: Tuple[str, ...] = ("wind", "solar", "bess", "shared")


class FeasibilitySectionsError(ValueError):
    """Raised when a scenario's feasibility-section coverage is not IC-grade."""


class SectionDefinition(BaseModel):
    """One canonical feasibility section's definition (name, group, title, description).

    ``technology`` (issue #851) is an OPTIONAL presentation lens — ``wind | solar | bess |
    shared`` — declaring which technology the section reads under; ``None`` (the default,
    untagged) behaves exactly as before. It never gates coverage; the report layer uses it to
    render per-technology sub-chapters (a ``shared`` section is rendered once per active
    generation technology).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    group: str
    title: str
    description: str = ""
    technology: str | None = None


class FeasibilityTaxonomy(BaseModel):
    """The config-sourced taxonomy: the declaration scale + groups + ordered sections.

    ``statuses`` is ordered BEST → WORST; ``status_rank`` maps a status to its index. The
    ``sections`` are the canonical ORDERED feasibility-report skeleton (list position =
    report order), each tagged to a ``group``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    statuses: Tuple[str, ...]
    groups: Tuple[str, ...]
    sections: Tuple[SectionDefinition, ...]

    @property
    def status_rank(self) -> Mapping[str, int]:
        return {name: i for i, name in enumerate(self.statuses)}

    @property
    def section_names(self) -> Tuple[str, ...]:
        return tuple(d.name for d in self.sections)

    @property
    def group_of(self) -> Mapping[str, str]:
        """Map each canonical section name to its declared group."""
        return {d.name: d.group for d in self.sections}

    @property
    def technology_of(self) -> Mapping[str, str]:
        """Map each canonical section name to its OPTIONAL technology lens (#851).

        Only sections that declare a ``technology`` tag appear; an untagged section is absent
        (its lens is ``None``). Used by the report layer to decide which sections render
        per-technology sub-chapters (``shared``) — never a coverage gate.
        """
        return {d.name: d.technology for d in self.sections if d.technology is not None}


class FeasibilityPolicy(BaseModel):
    """Resolved feasibility-section enforcement policy for a scenario.

    Attributes:
        enforce: Treat findings as errors (raise) rather than warnings. Default False (soft).
        require_complete: Every canonical section must have a declared status; a missing
            section becomes a finding.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enforce: bool
    require_complete: bool


class FeasibilityFinding(BaseModel):
    """One issue found in a scenario's feasibility-section declarations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str  # unknown_section | unknown_status | missing_field | incomplete
    section: str
    detail: str


class FeasibilitySection(BaseModel):
    """One declared section (canonical name, group, title, status, authored narrative)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    group: str
    title: str
    status: str
    narrative: str = ""
    na_reason: str = ""

    @property
    def is_excluded(self) -> bool:
        """True when this section is a documented exclusion (``not_applicable``)."""
        return self.status == _NOT_APPLICABLE_STATUS


class FeasibilityReport(BaseModel):
    """Structured feasibility-section coverage of a scenario (pure, policy-free).

    ``all_complete`` is the headline gate: True only when at least one section is declared
    AND every canonical section is either ``complete`` or a documented ``not_applicable``
    (nothing missing, nothing still in draft). ``missing`` lists the canonical sections with
    no declared status — the holes in the IC pack. ``by_group_missing`` gives the missing
    count per group so the report can flag exactly which parts of the skeleton are unwritten.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    sections: Tuple[FeasibilitySection, ...]
    n_complete: int
    n_draft: int
    n_not_applicable: int
    by_group_missing: Mapping[str, int]
    covered: Tuple[str, ...]
    missing: Tuple[str, ...]
    findings: Tuple[FeasibilityFinding, ...] = ()

    @property
    def is_clean(self) -> bool:
        return not self.findings

    @property
    def all_complete(self) -> bool:
        """True when sections are declared, none is missing, and none is still a draft."""
        return bool(self.sections) and not self.missing and self.n_draft == 0


@lru_cache(maxsize=1)
def load_feasibility_taxonomy() -> FeasibilityTaxonomy:
    """The single config-sourced section taxonomy (``config/feasibility_sections.yaml``)."""
    import yaml  # project core dep

    data = yaml.safe_load(_TAXONOMY_PATH.read_text())
    try:
        statuses = tuple(str(s) for s in data["section_statuses"])
        groups = tuple(str(g) for g in data["section_groups"])
        raw_sections = data["sections"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config/feasibility_sections.yaml must define a non-empty 'section_statuses' "
            "list (best->worst), a 'section_groups' list, and a 'sections' list "
            f"({_TAXONOMY_PATH})"
        ) from exc
    if not statuses or not groups or not raw_sections:
        raise ValueError(
            "config/feasibility_sections.yaml 'section_statuses', 'section_groups', and "
            f"'sections' must all be non-empty ({_TAXONOMY_PATH})"
        )
    group_set = set(groups)
    sections: List[SectionDefinition] = []
    for rec in raw_sections:
        if not isinstance(rec, Mapping) or "name" not in rec or "group" not in rec:
            raise ValueError(
                "config/feasibility_sections.yaml sections entries must be mappings with "
                f"'name' and 'group' keys; got {rec!r}"
            )
        group = str(rec["group"])
        if group not in group_set:
            raise ValueError(
                f"config/feasibility_sections.yaml section {rec['name']!r} declares "
                f"group {group!r} which is not in section_groups ({', '.join(groups)})"
            )
        technology = rec.get("technology")
        if technology is not None:
            technology = str(technology).strip().lower()
            if technology not in _SECTION_TECHNOLOGIES:
                raise ValueError(
                    f"config/feasibility_sections.yaml section {rec['name']!r} declares "
                    f"technology {technology!r} which is not recognised "
                    f"({', '.join(_SECTION_TECHNOLOGIES)})"
                )
        sections.append(
            SectionDefinition(
                name=str(rec["name"]),
                group=group,
                title=str(rec.get("title", str(rec["name"]))),
                description=str(rec.get("description", "")),
                technology=technology,
            )
        )
    names = [d.name for d in sections]
    if len(set(names)) != len(names):
        dupes = sorted({n for n in names if names.count(n) > 1})
        raise ValueError(
            "config/feasibility_sections.yaml sections must have unique names; duplicated: "
            f"{', '.join(dupes)} ({_TAXONOMY_PATH})"
        )
    return FeasibilityTaxonomy(
        statuses=statuses, groups=groups, sections=tuple(sections)
    )


@lru_cache(maxsize=1)
def default_feasibility_policy() -> FeasibilityPolicy:
    """The single config-sourced enforcement policy (``config/defaults.yaml``)."""
    import yaml  # project core dep

    data = yaml.safe_load(_DEFAULTS_PATH.read_text())
    try:
        block = data["defaults"]["feasibility_sections"]
        raw_enforce = block["enforce"]
        raw_require_complete = block["require_complete"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config/defaults.yaml missing defaults.feasibility_sections "
            f"{{enforce, require_complete}} ({_DEFAULTS_PATH})"
        ) from exc
    if type(raw_enforce) is not bool:
        raise ValueError(
            "config/defaults.yaml defaults.feasibility_sections.enforce must be a boolean; "
            f"got {raw_enforce!r}"
        )
    if type(raw_require_complete) is not bool:
        raise ValueError(
            "config/defaults.yaml defaults.feasibility_sections.require_complete must be a boolean; "
            f"got {raw_require_complete!r}"
        )
    return FeasibilityPolicy(
        enforce=raw_enforce,
        require_complete=raw_require_complete,
    )


def _resolve_bool(block: Mapping[str, Any], key: str, fallback: bool) -> bool:
    if key not in block:
        return fallback
    value = block[key]
    if not isinstance(value, bool):
        raise ValueError(f"feasibility_sections.{key} must be a boolean; got {value!r}")
    return value


def resolve_feasibility_policy(config: Mapping[str, Any]) -> FeasibilityPolicy:
    """Resolve the section policy for a scenario (scenario keys override the defaults)."""
    default = default_feasibility_policy()
    block = config.get("feasibility_sections")
    if not isinstance(block, Mapping):
        return default
    return FeasibilityPolicy(
        enforce=_resolve_bool(block, "enforce", default.enforce),
        require_complete=_resolve_bool(
            block, "require_complete", default.require_complete
        ),
    )


def _declared(config: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any]]]:
    """Extract ``feasibility_sections.sections`` as (section-name, record) pairs.

    Accepts a mapping (section -> record) or a list of records each carrying a ``name``
    key. Returns [] when no block / no sections are declared.
    """
    block = config.get("feasibility_sections")
    if not isinstance(block, Mapping):
        return []
    sections = block.get("sections")
    if sections is None:
        return []
    if isinstance(sections, Mapping):
        return [(str(k), v) for k, v in sections.items()]
    if isinstance(sections, (list, tuple)):
        out: List[Tuple[str, Mapping[str, Any]]] = []
        for rec in sections:
            if not isinstance(rec, Mapping) or "name" not in rec:
                raise FeasibilitySectionsError(
                    "feasibility_sections.sections list entries must be mappings with a "
                    f"'name' key; got {rec!r}"
                )
            out.append((str(rec["name"]), rec))
        return out
    raise FeasibilitySectionsError(
        "feasibility_sections.sections must be a mapping or a list of {name, ...} "
        f"records; got {type(sections).__name__}"
    )


def build_feasibility_report(config: Mapping[str, Any]) -> FeasibilityReport:
    """Build a tolerant, policy-free feasibility-section report for a scenario.

    Records findings (unknown section / unknown status / missing status / incomplete
    coverage) but never raises on *content* — only on a structurally malformed ``sections``
    container. Rolls the valid declarations up to the coverage counts (overall and the
    missing count per group). The policy decision (raise / warn / no-op) is
    :func:`validate_feasibility_sections`'s job.

    Rendered sections keep the TAXONOMY order (report order), not declaration order; the
    group and title a rendered section carries are the CANONICAL ones from the taxonomy. A
    section not in the taxonomy is flagged (unknown_section) and dropped from the rollup —
    the skeleton is fixed config, a scenario cannot invent report sections.
    """
    taxonomy = load_feasibility_taxonomy()
    pairs = _declared(config)
    findings: List[FeasibilityFinding] = []
    valid: Dict[str, FeasibilitySection] = {}
    group_of = taxonomy.group_of
    title_of = {d.name: d.title for d in taxonomy.sections}

    for name, rec in pairs:
        if not isinstance(rec, Mapping):
            findings.append(
                FeasibilityFinding(
                    kind="missing_field", section=name, detail="entry is not a mapping"
                )
            )
            continue
        if name not in group_of:
            findings.append(
                FeasibilityFinding(
                    kind="unknown_section",
                    section=name,
                    detail=(
                        "not a canonical feasibility section "
                        f"({', '.join(taxonomy.section_names)})"
                    ),
                )
            )
            continue
        status = rec.get("status")
        if status is None or status == "":
            findings.append(
                FeasibilityFinding(
                    kind="missing_field",
                    section=name,
                    detail="missing required 'status'",
                )
            )
            continue
        if type(status) is not str:
            findings.append(
                FeasibilityFinding(
                    kind="unknown_status",
                    section=name,
                    detail=(
                        f"status must be a strict string, got {type(status).__name__} {status!r}"
                    ),
                )
            )
            continue
        if status not in taxonomy.status_rank:
            findings.append(
                FeasibilityFinding(
                    kind="unknown_status",
                    section=name,
                    detail=(
                        f"status {status!r} is not in the section scale "
                        f"({', '.join(taxonomy.statuses)})"
                    ),
                )
            )
            continue
        valid[name] = FeasibilitySection(
            name=name,
            group=group_of[name],
            title=title_of[name],
            status=status,
            narrative=str(rec.get("narrative", "")),
            na_reason=str(rec.get("na_reason", "")),
        )

    # Taxonomy order = report order.
    rendered = tuple(valid[n] for n in taxonomy.section_names if n in valid)
    declared_names = {name for name, _ in pairs}
    missing = tuple(n for n in taxonomy.section_names if n not in declared_names)
    policy = resolve_feasibility_policy(config)
    if policy.require_complete:
        for n in missing:
            findings.append(
                FeasibilityFinding(
                    kind="incomplete",
                    section=n,
                    detail="section has no declared status",
                )
            )

    n_complete = sum(1 for s in rendered if s.status == "complete")
    n_draft = sum(1 for s in rendered if s.status == "draft")
    n_na = sum(1 for s in rendered if s.status == _NOT_APPLICABLE_STATUS)
    by_group_missing: Dict[str, int] = {}
    for n in missing:
        g = group_of[n]
        by_group_missing[g] = by_group_missing.get(g, 0) + 1
    covered = tuple(n for n in taxonomy.section_names if n in declared_names)
    return FeasibilityReport(
        sections=rendered,
        n_complete=n_complete,
        n_draft=n_draft,
        n_not_applicable=n_na,
        by_group_missing=by_group_missing,
        covered=covered,
        missing=missing,
        findings=tuple(findings),
    )


def validate_feasibility_sections(
    config: Mapping[str, Any], config_path: str | None = None
) -> FeasibilityReport:
    """Validate a scenario's feasibility-section coverage against the resolved policy.

    Builds the report and applies the policy: when ``enforce`` is set, any finding raises
    :class:`FeasibilitySectionsError`; otherwise findings are logged as warnings (soft — the
    default). Always returns the report (so the report pack can consume the rollup). No-op
    (clean report, no log) when the scenario declares no sections and completeness is not
    required. Changes no computed number.
    """
    policy = resolve_feasibility_policy(config)
    where = f" in '{config_path}'" if config_path else ""
    report = build_feasibility_report(config)

    if report.is_clean:
        if report.sections:
            logger.debug(
                "Feasibility sections%s: %d complete, %d draft, %d n/a, %d missing.",
                where,
                report.n_complete,
                report.n_draft,
                report.n_not_applicable,
                len(report.missing),
            )
        return report

    summary = "; ".join(f"[{f.kind}] {f.section}: {f.detail}" for f in report.findings)
    if policy.enforce:
        raise FeasibilitySectionsError(
            f"Feasibility-section coverage is not IC-grade{where}: {summary}"
        )
    logger.warning(
        "Feasibility-section findings%s (soft; enforce=false): %s", where, summary
    )
    return report


# Declare feasibility_sections in the central config schema (CCCDIR) so it appears in the
# lender schema export (build_schema_dataframe). It is OPTIONAL and WARNING-only — the field
# is enforced (softly) by validate_feasibility_sections, not by the required-field guard, so
# a scenario without it is never blocked.
_FEASIBILITY_SCHEMA_SPECS = [
    RequiredFieldSpec(
        module="feasibility_sections",
        name="feasibility_sections",
        paths=[("feasibility_sections", "sections")],
        required=False,
        severity="warning",
        description=(
            "Feasibility-report section declarations (section -> status/narrative) against "
            "the canonical 20-section skeleton. Optional; validated softly by "
            "analytics.feasibility_sections.validate_feasibility_sections."
        ),
    ),
]
register_required_fields("feasibility_sections", _FEASIBILITY_SCHEMA_SPECS)


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_EMPTY_BYTES_SHA256 = hashlib.sha256(b"").hexdigest()


def _is_placeholder_artifact_digest(digest: str) -> bool:
    return len(set(digest)) == 1 or digest == _EMPTY_BYTES_SHA256


BoundSectionStatus = Literal[
    "complete", "draft", "not_applicable", "not_run", "missing"
]


class SectionArtifactBinding(BaseModel):
    """Hash-bound artifact record supporting one canonical feasibility section (#2032, CAMP-05)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    section: str
    status: BoundSectionStatus
    artifact_id: Optional[str] = None
    artifact_sha256: Optional[str] = None
    run_id: Optional[str] = None
    config_sha256: Optional[str] = None
    #: Literal ``bool`` only (#2144): a coercible ``"true"``/``1``/``numpy.bool_`` is refused
    #: at construction rather than silently upgraded to substantive evidence.
    has_substantive_evidence: StrictBool = False
    reason: str = ""


class FeasibilityCompletenessBinding(BaseModel):
    """Canonical 20-section completeness bound to verified run artifacts (#2032, CAMP-05).

    Preserves ``not_run`` vs ``missing`` distinctions, refuses heading-only completion,
    enforces cross-format KPI/run parity, and never upgrades a partial or HOLD-active
    report to complete/release status.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    config_sha256: str
    hold_active: bool
    total_canonical: int
    n_complete: int
    n_draft: int
    n_not_applicable: int
    n_not_run: int
    n_missing: int
    missing_sections: Tuple[str, ...]
    not_run_sections: Tuple[str, ...]
    kpi_parity_checked: bool
    artifact_bytes_verified: StrictBool = False
    findings: Tuple[FeasibilityFinding, ...] = ()

    @property
    def is_clean(self) -> bool:
        return not self.findings

    @property
    def is_complete_bound(self) -> bool:
        """True only when all 20 sections are byte-verified complete/N-A with zero findings and no HOLD."""
        return (
            not self.hold_active
            and self.artifact_bytes_verified
            and self.is_clean
            and self.n_missing == 0
            and self.n_not_run == 0
            and self.n_draft == 0
            and (self.n_complete + self.n_not_applicable) == self.total_canonical
        )


def _require_literal_bool(value: object, field: str) -> bool:
    """Return ``value`` when it is a literal :class:`bool`; refuse anything else (#2144).

    Integers, strings and ``numpy.bool_`` are refused even when truthy-coercible, so a
    control such as ``hold_active=0`` can never silently lift a HOLD or disable enforcement.

    Raises:
        FeasibilitySectionsError: If ``value`` is not exactly ``True`` or ``False``.
    """
    if type(value) is not bool:
        raise FeasibilitySectionsError(
            f"{field} must be a literal bool (True/False); got "
            f"{type(value).__name__} {value!r}"
        )
    return value


def _require_finite_real(value: object, field: str) -> float:
    """Return a finite float, refusing booleans, durations and non-real values (#2144).

    Raises:
        FeasibilitySectionsError: If ``value`` is a bool (including ``numpy.bool_``), is not
            a real number, is a NumPy duration, overflows ``float``, or is NaN/infinite.
    """
    if isinstance(value, (bool, np.timedelta64)) or not isinstance(value, numbers.Real):
        raise FeasibilitySectionsError(
            f"{field} must be a finite real number (bool/str/duration refused); got "
            f"{type(value).__name__} {value!r}"
        )
    try:
        out = float(value)
    except (OverflowError, ValueError, TypeError) as exc:
        raise FeasibilitySectionsError(
            f"{field} is not representable as a finite float: {exc}"
        ) from exc
    if not math.isfinite(out):
        raise FeasibilitySectionsError(f"{field} must be finite; got {out!r}")
    return out


def _validated_surface_kpis(
    surface_kpis: Mapping[str, Mapping[str, float]],
) -> List[Tuple[str, Dict[str, float]]]:
    """Validate every KPI surface value as a finite real, including single-surface maps.

    Raises:
        FeasibilitySectionsError: If the container shapes are wrong or any KPI value is not
            a finite real number.
    """
    if not isinstance(surface_kpis, Mapping):
        raise FeasibilitySectionsError(
            "surface_kpis must be a mapping of surface name -> KPI mapping; got "
            f"{type(surface_kpis).__name__}"
        )
    out: List[Tuple[str, Dict[str, float]]] = []
    for surface_name, kpis in surface_kpis.items():
        if not isinstance(kpis, Mapping):
            raise FeasibilitySectionsError(
                f"surface_kpis[{surface_name!r}] must be a mapping of KPI name -> "
                f"number; got {type(kpis).__name__}"
            )
        out.append(
            (
                surface_name,
                {
                    key: _require_finite_real(
                        value, f"surface_kpis[{surface_name!r}][{key!r}]"
                    )
                    for key, value in kpis.items()
                },
            )
        )
    return out


def bind_feasibility_completeness_to_artifacts(
    *,
    run_id: str,
    config_sha256: str,
    bindings: Sequence[SectionArtifactBinding],
    hold_active: bool = True,
    artifact_bytes: Optional[Mapping[str, bytes]] = None,
    surface_kpis: Optional[Mapping[str, Mapping[str, float]]] = None,
    kpi_abs_tol: float = 1e-9,
    enforce: bool = True,
) -> FeasibilityCompletenessBinding:
    """Bind canonical 20-section feasibility completeness to hash-verified run artifacts.

    Fails closed (when ``enforce=True``) on duplicate or unknown sections, wrong-run or
    stale artifacts (``run_id`` / ``config_sha256`` mismatch), missing or mismatched
    artifact SHA-256 digests, heading-only ``complete`` claims without substantive
    evidence, missing reasons on ``not_applicable``/``not_run`` entries, or cross-format
    KPI parity drift across HTML/PDF/workbook/summary surfaces.

    Ingress hardening (#2144) raises :class:`FeasibilitySectionsError` regardless of
    ``enforce``: ``hold_active``/``enforce`` and each binding's ``has_substantive_evidence``
    must be literal ``bool``; ``kpi_abs_tol`` must be a finite non-negative real; every
    ``surface_kpis`` value (even with a single surface) must be a finite real, never a
    bool or string. When ``artifact_bytes`` is supplied, every ``complete``/``draft``
    artifact must have bytes in it; an absent entry is a ``missing_artifact_bytes``
    finding (so ``is_complete_bound`` is False even with ``enforce=False``).
    Supplied payloads are captured as immutable bytes before section checks, so a
    changing caller map cannot skip both the missing-byte finding and hashing.
    ``artifact_bytes=None`` keeps the legacy metadata-only finding check (no
    ``missing_artifact_bytes`` finding), while keeping ``artifact_bytes_verified=False``
    and ``is_complete_bound=False`` whenever any ``complete``/``draft`` section relies
    on unverified artifact bytes (#2958).
    """
    hold_active = _require_literal_bool(hold_active, "hold_active")
    enforce = _require_literal_bool(enforce, "enforce")
    tol = _require_finite_real(kpi_abs_tol, "kpi_abs_tol")
    # Preserve the source sign: a negative rational can narrow to floating-point -0.0.
    if kpi_abs_tol < 0:
        raise FeasibilitySectionsError(
            f"kpi_abs_tol must be non-negative; got {kpi_abs_tol!r}"
        )
    validated_kpis = (
        _validated_surface_kpis(surface_kpis) if surface_kpis is not None else None
    )
    artifact_snapshot: Optional[Dict[str, bytes]] = None
    if artifact_bytes is not None:
        if not isinstance(artifact_bytes, Mapping):
            raise FeasibilitySectionsError(
                "artifact_bytes must be a mapping of artifact_id -> bytes or None; got "
                f"{type(artifact_bytes).__name__}"
            )
        artifact_snapshot = {}
        for art_id, payload in artifact_bytes.items():
            if not isinstance(payload, (bytes, bytearray, memoryview)):
                raise FeasibilitySectionsError(
                    f"artifact_bytes[{art_id!r}] must be bytes; got "
                    f"{type(payload).__name__}"
                )
            artifact_snapshot[art_id] = memoryview(payload).tobytes()

    clean_run_id = run_id.strip()
    clean_cfg_sha = config_sha256.strip().lower()
    if not clean_run_id:
        raise FeasibilitySectionsError("run_id must be a non-empty string")
    if not _SHA256_HEX_RE.fullmatch(clean_cfg_sha):
        raise FeasibilitySectionsError(
            f"config_sha256 must be a 64-char hex SHA-256 digest, got {config_sha256!r}"
        )

    taxonomy = load_feasibility_taxonomy()
    canonical_set = set(taxonomy.section_names)
    findings: List[FeasibilityFinding] = []
    by_section: Dict[str, SectionArtifactBinding] = {}
    seen: set[str] = set()

    for b in bindings:
        if not isinstance(b, SectionArtifactBinding):
            raise FeasibilitySectionsError(
                "bindings entries must be SectionArtifactBinding instances; got "
                f"{type(b).__name__}"
            )
        # Guards model_construct()/mutation bypass of the StrictBool field.
        _require_literal_bool(
            b.has_substantive_evidence,
            f"bindings[{b.section!r}].has_substantive_evidence",
        )
        if b.section in seen:
            findings.append(
                FeasibilityFinding(
                    kind="duplicate_section",
                    section=b.section,
                    detail="duplicate feasibility section binding",
                )
            )
            continue
        seen.add(b.section)
        if b.section not in canonical_set:
            findings.append(
                FeasibilityFinding(
                    kind="unknown_section",
                    section=b.section,
                    detail="not a canonical 20-section feasibility section",
                )
            )
            continue

        if b.status in ("complete", "draft"):
            if not b.artifact_id or not b.artifact_id.strip():
                findings.append(
                    FeasibilityFinding(
                        kind="missing_artifact",
                        section=b.section,
                        detail=f"status {b.status!r} requires a bound artifact_id",
                    )
                )
            norm_sha = (
                b.artifact_sha256.strip().lower()
                if isinstance(b.artifact_sha256, str)
                else ""
            )
            digest_valid = bool(
                norm_sha
                and _SHA256_HEX_RE.fullmatch(norm_sha)
                and not _is_placeholder_artifact_digest(norm_sha)
            )
            if not digest_valid:
                findings.append(
                    FeasibilityFinding(
                        kind="invalid_digest",
                        section=b.section,
                        detail=(
                            f"status {b.status!r} requires a valid non-placeholder "
                            "64-hex artifact_sha256"
                        ),
                    )
                )
            # #2144: a supplied artifact_bytes map must cover every bound artifact; an
            # absent entry is a finding, never a silent skip of hash verification.
            if (
                artifact_snapshot is not None
                and b.artifact_id
                and b.artifact_id.strip()
                and b.artifact_id not in artifact_snapshot
            ):
                findings.append(
                    FeasibilityFinding(
                        kind="missing_artifact_bytes",
                        section=b.section,
                        detail=(
                            "artifact_bytes was supplied but has no entry for artifact "
                            f"{b.artifact_id!r}; its SHA-256 cannot be verified"
                        ),
                    )
                )
            if (
                digest_valid
                and b.artifact_sha256 is not None
                and artifact_snapshot is not None
                and b.artifact_id is not None
                and b.artifact_id in artifact_snapshot
            ):
                actual_sha = hashlib.sha256(
                    artifact_snapshot[b.artifact_id]
                ).hexdigest()
                if actual_sha != b.artifact_sha256.strip().lower():
                    findings.append(
                        FeasibilityFinding(
                            kind="stale_artifact",
                            section=b.section,
                            detail=(
                                f"artifact {b.artifact_id!r} SHA-256 mismatch: "
                                f"expected {b.artifact_sha256}, got {actual_sha}"
                            ),
                        )
                    )
            if b.run_id is None or b.run_id.strip() != clean_run_id:
                findings.append(
                    FeasibilityFinding(
                        kind="wrong_run_artifact",
                        section=b.section,
                        detail=(
                            f"artifact run_id {b.run_id!r} disagrees with run_id {clean_run_id!r}"
                        ),
                    )
                )
            if (
                b.config_sha256 is None
                or b.config_sha256.strip().lower() != clean_cfg_sha
            ):
                findings.append(
                    FeasibilityFinding(
                        kind="wrong_config_artifact",
                        section=b.section,
                        detail="artifact config_sha256 disagrees with run config_sha256",
                    )
                )
            if b.status == "complete" and not b.has_substantive_evidence:
                findings.append(
                    FeasibilityFinding(
                        kind="heading_only_completion",
                        section=b.section,
                        detail=(
                            "section cannot be marked 'complete' from headings alone; "
                            "substantive bound evidence is required"
                        ),
                    )
                )
        elif b.status in ("not_applicable", "not_run"):
            if not b.reason.strip():
                findings.append(
                    FeasibilityFinding(
                        kind="missing_reason",
                        section=b.section,
                        detail=f"status {b.status!r} requires a non-empty reason",
                    )
                )

        by_section[b.section] = b

    kpi_parity_checked = False
    if validated_kpis is not None and len(validated_kpis) >= 2:
        kpi_parity_checked = True
        ref_name, ref_kpis = validated_kpis[0]
        for other_name, other_kpis in validated_kpis[1:]:
            all_keys = sorted(set(ref_kpis.keys()) | set(other_kpis.keys()))
            for key in all_keys:
                if key not in ref_kpis or key not in other_kpis:
                    findings.append(
                        FeasibilityFinding(
                            kind="kpi_parity_mismatch",
                            section="financial_model",
                            detail=(
                                f"KPI {key!r} missing between {ref_name!r} and {other_name!r}"
                            ),
                        )
                    )
                    continue
                v1 = ref_kpis[key]
                v2 = other_kpis[key]
                if not math.isclose(v1, v2, rel_tol=1e-9, abs_tol=tol):
                    findings.append(
                        FeasibilityFinding(
                            kind="kpi_parity_mismatch",
                            section="financial_model",
                            detail=(
                                f"KPI {key!r} disagrees between {ref_name!r} ({v1}) "
                                f"and {other_name!r} ({v2})"
                            ),
                        )
                    )

    n_complete = sum(1 for b in by_section.values() if b.status == "complete")
    n_draft = sum(1 for b in by_section.values() if b.status == "draft")
    n_na = sum(1 for b in by_section.values() if b.status == "not_applicable")
    not_run_sections = tuple(
        name
        for name in taxonomy.section_names
        if name in by_section and by_section[name].status == "not_run"
    )
    missing_sections = tuple(
        name
        for name in taxonomy.section_names
        if name not in by_section or by_section[name].status == "missing"
    )

    artifact_bytes_verified = artifact_snapshot is not None or (
        n_complete == 0 and n_draft == 0
    )
    result = FeasibilityCompletenessBinding(
        run_id=clean_run_id,
        config_sha256=clean_cfg_sha,
        hold_active=hold_active,
        total_canonical=len(taxonomy.section_names),
        n_complete=n_complete,
        n_draft=n_draft,
        n_not_applicable=n_na,
        n_not_run=len(not_run_sections),
        n_missing=len(missing_sections),
        missing_sections=missing_sections,
        not_run_sections=not_run_sections,
        kpi_parity_checked=kpi_parity_checked,
        artifact_bytes_verified=artifact_bytes_verified,
        findings=tuple(findings),
    )

    if enforce and findings:
        summary = "; ".join(f"[{f.kind}] {f.section}: {f.detail}" for f in findings)
        raise FeasibilitySectionsError(
            f"Feasibility artifact binding failed closed: {summary}"
        )
    return result


__all__ = [
    "BoundSectionStatus",
    "FeasibilityCompletenessBinding",
    "FeasibilitySectionsError",
    "SectionArtifactBinding",
    "SectionDefinition",
    "FeasibilityTaxonomy",
    "FeasibilityPolicy",
    "FeasibilityFinding",
    "FeasibilitySection",
    "FeasibilityReport",
    "load_feasibility_taxonomy",
    "default_feasibility_policy",
    "resolve_feasibility_policy",
    "build_feasibility_report",
    "validate_feasibility_sections",
    "bind_feasibility_completeness_to_artifacts",
]
