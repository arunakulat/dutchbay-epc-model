"""Report content model — projects a ``CaseResult`` into a render-ready context.

Pure presentation: this module formats KPI values per the config display spec
and flags them against lender covenants. It contains **no finance logic**
(Dolphin) — every number originates from the canonical pipeline run, and the
cost-of-capital hurdle is read from the run's own ``discount_rate_used`` KPI
rather than hardcoded. ``generated_at`` is supplied by the caller so the build is
deterministic and unit-testable (CASPER).

All section models are frozen (``ConfigDict(frozen=True)``, #608), extending the
frozen-contract pattern of the analytics/core returns contracts: a context is
built once in :func:`build_report_context` and consumed read-only by the renderer
and the API, so post-construction mutation is a bug and now raises. Derive a
variant with ``model_copy(update=...)`` instead of assignment.
"""

from __future__ import annotations

import math
import numbers
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.conditions_precedent import CpReport, build_cp_report
from analytics.contracts_v14 import ProjectEquityIrrBridge, TwoFactorInteractionGrid
from analytics.development_readiness import build_readiness_report
from analytics.equity_irr_caveat import equity_irr_caveat_from_run
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.evidence_register import build_evidence_report
from analytics.evidence_score import build_evidence_score
from analytics.feasibility_sections import (
    build_feasibility_report,
    load_feasibility_taxonomy,
)
from analytics.irr_bridge import build_project_equity_irr_bridge_from_run
from analytics.portfolio.generation_aggregator import build_multi_tech_from_run
from analytics.portfolio.multi_tech_tornado import discover_generation_technologies
from analytics.portfolio.poi_curtailment import resolve_shared_poi_curtailment
from analytics.portfolio.tech_wbs import build_multi_tech_wbs
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    check_no_hold_withdrawal,
)
from analytics.run_manifest import config_sha256
from analytics.three_statement import (
    ThreeStatementResult,
    build_cashflow_waterfall,
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from api.pipeline_api import FinanceReportBlocks, extract_finance_report_blocks
from app.api.responses import CaseResult
from app.models.inputs import CaseRequestInputs
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    verify_scenario_and_manifest_binding,
)
from app.reports.recomputed_p90_section import RecomputedP90Block
from app.reports.report_config import (
    DSCR_THRESHOLD_NAME,
    Covenants,
    CovenantSource,
    KpiKind,
    LimitationItem,
    ReportConfig,
    ReportMeta,
    RiskItem,
    _lookup_key_as_engine,
    _scenario_number,
    declared_lockup_threshold,
    dscr_threshold_name,
    load_report_config,
)
from app.reports.risk_register import resolve_risk_register
from app.reports.site_analysis_model import SiteAnalysesBlock
from app.services.report_global_sa import GlobalSABlock
from app.services.report_tornado import TornadoBlock, TornadoRow


def format_kpi_value(value: float, kind: KpiKind) -> str:
    """Format a numeric KPI for display per its ``kind``.

    Args:
        value: The raw KPI value from the run (IRRs/rates as ratios, DSCR/LLCR/
            MOIC as multiples, NPV/CFADS in USD).
        kind: ``"pct"``, ``"multiple"``, or ``"usd"``.

    Returns:
        A display string, e.g. ``"4.22%"``, ``"1.30x"``, ``"-$57,994,286"``.
    """
    if not math.isfinite(value):
        return _UNDEFINED
    if kind == "pct":
        return f"{value * 100:.2f}%"
    if kind == "multiple":
        return f"{value:.2f}x"
    # usd — accounting-style sign on the dollar marker (never emit $-0 or -$0)
    rounded = int(round(float(value)))
    if rounded == 0:
        return "$0"
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return f"${rounded:,}"


#: Em-dash placeholder for an absent (None) value in the finance tables.
_ABSENT = "—"


def fmt_usd(value: Optional[float]) -> str:
    """Whole-dollar display with an accounting-style sign (None or non-finite -> em-dash)."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    rounded = int(round(float(value)))
    if rounded == 0:
        return "$0"
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return f"${rounded:,}"


def fmt_gwh(value: Optional[float]) -> str:
    """GWh display to one decimal (None or non-finite -> em-dash)."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    return f"{value:,.1f} GWh"


def fmt_x(value: Optional[float]) -> str:
    """Multiple display, e.g. ``1.30x`` (None or non-finite -> em-dash)."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    return f"{value:.2f}x"


def fmt_delta_x(value: Optional[float]) -> str:
    """Display a signed DSCR/multiple DELTA, normalizing ``-0.00x`` to ``+0.00x``."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    rounded = round(float(value), 2)
    if rounded == 0.0:
        rounded = 0.0
    return f"{rounded:+.2f}x"


def fmt_ratio_pct(value: Optional[float]) -> str:
    """Display a RATIO as a percentage, e.g. ``0.332 -> 33.20%`` (None or non-finite -> em-dash)."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    return f"{value * 100:.2f}%"


#: Display for a value the engine says is undefined (#1436): present, but no number.
_UNDEFINED = "undefined"


def fmt_ratio_pct_or_undefined(value: Optional[float]) -> str:
    """Display a RATIO as a percentage, or ``undefined`` for None or non-finite (#1487).

    For tables where None means the engine could not define the value, not that it
    was left out. The report tornado is one: #1457 maps an undefined sweep point
    (``nan``) to None. It follows the KPI table's #1436 convention, so a reader can
    tell "undefined" from the em-dash the report uses for an absent value.
    """
    if value is None or not math.isfinite(value):
        return _UNDEFINED
    return fmt_ratio_pct(value)


def fmt_usd_or_undefined(value: Optional[float]) -> str:
    """Display a USD amount, or ``undefined`` for None or non-finite (#1819)."""
    if value is None or not math.isfinite(value):
        return _UNDEFINED
    return fmt_usd(value)


def fmt_x_or_undefined(value: Optional[float]) -> str:
    """Display a multiple (e.g. ``1.30x``), or ``undefined`` for None or non-finite (#1487)."""
    if value is None or not math.isfinite(value):
        return _UNDEFINED
    return fmt_x(value)


def fmt_pct(value: Optional[float]) -> str:
    """Display an ALREADY-percentage number, e.g. ``13.39 -> 13.39%`` (None or non-finite -> em-dash)."""
    if value is None or not math.isfinite(value):
        return _ABSENT
    return f"{value:.2f}%"


def fmt_pp(value: Optional[float]) -> str:
    """Display a decimal IRR DELTA as SIGNED percentage points, e.g. ``0.012 -> +1.20 pp``.

    Used for the IRR-bridge leg contributions, where the sign carries meaning (a lift vs a drag);
    ``None`` or non-finite -> em-dash.
    """
    if value is None or not math.isfinite(value):
        return _ABSENT
    rounded = round(float(value) * 100.0, 2)
    if rounded == 0.0:
        rounded = 0.0
    return f"{rounded:+.2f} pp"


def fmt_decimal(
    value: Optional[float],
    decimals: int,
    *,
    undefined_on_missing: bool = False,
) -> str:
    """Display a finite number with comma grouping, or placeholder if None/non-finite."""
    if value is None or not math.isfinite(value):
        return _UNDEFINED if undefined_on_missing else _ABSENT
    return f"{value:,.{decimals}f}"


def fmt_scalar(value: Optional[float]) -> str:
    """Display a general finite scalar with ``%.4g`` or ``undefined`` if None/non-finite."""
    if value is None or not math.isfinite(value):
        return _UNDEFINED
    return f"{value:.4g}"


class KpiRow(BaseModel):
    """One rendered KPI line: raw value plus its formatted display string."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    label: str
    #: None only for a KPI the engine reports as undefined (an IRR with no root, #1436).
    value: Optional[float]
    display: str


class AssumptionRow(BaseModel):
    """One assumptions-register line: value + evidence source/as-of + a model-impact note."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    display: str
    source: str = ""
    as_of: str = ""
    impact: str = ""


class RiskRow(BaseModel):
    """One rendered risk-register line (category, risk, mitigation, residual severity)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: str
    risk: str
    mitigation: str
    severity: str  # low | medium | high — drives the badge class in the template
    #: TCFD/EP4 climate-risk class (physical | transition); None when the risk is untagged,
    #: in which case the template renders no climate tag. Additive presentation only.
    climate_risk_category: Optional[str] = None


class LimitationRow(BaseModel):
    """One rendered model-limitation line (topic + detail) — #734."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    topic: str
    detail: str


class ReadinessRow(BaseModel):
    """One rendered development-readiness line (workstream, R/A/G status, note)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workstream: str
    status: str  # green | amber | red — drives the badge class in the template
    note: str = ""


class CpItemRow(BaseModel):
    """One rendered conditions-precedent line (item, workstream, status, note) — #708."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    workstream: str
    status: str  # satisfied | waived | pending — drives the badge class
    note: str = ""
    waived_reason: str = ""


class CpChecklistBlock(BaseModel):
    """Conditions-precedent checklist gating first drawdown (#708, slice 5/5 of #616).

    A read-only projection of :class:`analytics.conditions_precedent.CpReport`: the declared
    CP line items with their satisfied/waived/pending status, the outstanding rollup, and the
    canonical items still missing from the checklist. ``all_satisfied`` is the headline gate.
    None (section omitted) for legacy callers or a malformed checklist.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: List[CpItemRow]
    n_outstanding: int
    n_satisfied: int
    n_waived: int
    missing: List[str]
    #: Declared conditions the register flagged (unknown item, off-scale status, missing
    #: status) — surfaced so a declared line is NEVER silently dropped from every view.
    flagged: List[str]
    #: True only when the register recorded NO finding. The "no outstanding conditions"
    #: pass-badge requires this AND all_satisfied, so a green badge cannot render over a
    #: declared-but-unrenderable (e.g. typo'd-status) condition.
    is_clean: bool
    all_satisfied: bool


class FeasibilitySectionRow(BaseModel):
    """One rendered feasibility-report section line (title, group, status) — #708."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    title: str
    group: str
    status: str  # complete | draft | not_applicable


class FeasibilitySectionsBlock(BaseModel):
    """Feasibility-report section coverage against the 20-section skeleton (#708, #616).

    A read-only projection of :class:`analytics.feasibility_sections.FeasibilityReport`
    (slice 1, #705): the scenario's declared section coverage in report order, the
    complete/draft/not-applicable counts, and the canonical sections still missing.
    ``all_complete`` is the IC-readiness gate. None (section omitted) for legacy callers or a
    malformed declaration.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: List[FeasibilitySectionRow]
    n_complete: int
    n_draft: int
    n_not_applicable: int
    missing: List[str]
    #: Declared sections the register flagged (unknown section, off-scale status, missing
    #: status) — surfaced so a declared section is NEVER silently dropped from every view.
    flagged: List[str]
    #: The canonical section count (always the fixed 20-section skeleton), independent of how
    #: many were declared — so the displayed "of N" is never understated by a dropped item.
    total: int
    #: True only when the register recorded NO finding; the "Complete" pass-badge requires
    #: this AND all_complete, so a green badge cannot render over a typo'd/dropped section.
    is_clean: bool
    all_complete: bool


class Verdict(BaseModel):
    """Covenant/return flags and a one-line headline, all config-thresholded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    headline: str
    project_viable: bool
    equity_positive: bool
    dscr_covenant_met: bool
    balloon_within_limit: Optional[bool]
    notes: List[str] = Field(default_factory=list)

    @field_validator("headline")
    @classmethod
    def _refuse_hold_withdrawal_headline(cls, value: str) -> str:
        check_no_hold_withdrawal(value, "verdict")
        return value


class RedFlag(BaseModel):
    """One explicit negative signal surfaced (not recomputed) from the run (#706).

    ``kind`` is the machine key (covenant_breach | negative_equity | below_hurdle |
    cp_outstanding | readiness_red); ``severity`` is presentation triage only —
    ``high`` for value/covenant signals the engine published, ``medium`` for
    execution-gate signals from the scenario registers — not a new risk model.
    ``source`` names where the signal was read from, for the audit trail.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    severity: str  # medium | high — drives the badge class in the template
    detail: str
    source: str


class IcSummaryBlock(BaseModel):
    """IC executive summary — the verdict plus every explicit red flag (#706).

    A pure read-only projection for the Investment Committee: the headline verdict
    (single source: :class:`Verdict` — never re-derived here), the explicit
    red-flag list, and the two execution-gate rollups (outstanding conditions
    precedent, development-readiness reds). ``is_clean`` is True only when no red
    flag fired. Every flag is presence-gated: an ABSENT KPI or register never
    fabricates a flag (an IC pack must not report a breach it has no evidence for).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    headline: str
    red_flags: List[RedFlag] = Field(default_factory=list)
    #: Outstanding (pending) conditions precedent — 0 when none declared.
    cp_outstanding: int = 0
    #: Outstanding CP count per workstream (empty when none outstanding).
    cp_outstanding_by_workstream: Dict[str, int] = Field(default_factory=dict)
    #: Development-readiness workstreams declared RED (empty when none).
    readiness_reds: List[str] = Field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return not self.red_flags


class EvidenceRow(BaseModel):
    """One material assumption's declared evidence (source / as-of / tier)."""

    model_config = ConfigDict(frozen=True)

    assumption: str
    source: str
    as_of: str
    tier: str
    note: str = ""


class EvidenceBlock(BaseModel):
    """Coverage of a scenario's assumption-evidence register (#435 → RPT-1)."""

    model_config = ConfigDict(frozen=True)

    rows: List[EvidenceRow]
    missing: List[str]  # material assumptions with no declared evidence
    covered: int
    total: int


class EvidenceScoreRow(BaseModel):
    """One material assumption's contribution to the evidence-completeness score (#707)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assumption: str
    tier: str  # declared tier, or "" when missing / ungradeable
    strength: float  # credited strength in [0, 1]
    covered: bool


class EvidenceScoreBlock(BaseModel):
    """Bankability evidence-completeness score for a scenario (#707, slice 4/5 of #616).

    A read-only projection of :class:`analytics.evidence_score.EvidenceScore`: the 0-100
    score and its plain band label, the coverage counts, the mean strength over covered
    entries, and the per-assumption breakdown. Pure surfacing — no finance metric is
    recomputed. None (section omitted) for legacy callers or a malformed register.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    score: float
    band: str
    covered: int
    total: int
    missing: List[str]
    coverage_pct: float
    mean_covered_strength: float
    rows: List[EvidenceScoreRow]


class MultiTechRow(BaseModel):
    """One technology's line in the multi-technology breakdown (ARCH-4, #476)."""

    model_config = ConfigDict(frozen=True)

    technology: str
    aep_gwh: Optional[float] = None
    share_of_aep_pct: Optional[float] = None
    share_of_cfads_pct: Optional[float] = None
    capex_usd: Optional[float] = None
    share_of_capex_pct: Optional[float] = None
    opex_usd_per_year: Optional[float] = None
    cost_of_equity: Optional[float] = None
    wacc_basis: str = "blended"


class MultiTechBlock(BaseModel):
    """Per-technology production/economics breakdown for a hybrid plant (ARCH-4, #476).

    Reuses the additive multi-tech generation view (ARCH-2, #488) and the per-tech
    cost/return work-breakdown (ARCH-3, #475) — pure presentation, no finance logic. The
    CFADS share is apportioned by operating margin; the financed-vs-allocated residual is
    the shared / balance-of-plant bucket. Rendered only for genuine hybrids (2+ generation
    technologies).
    """

    model_config = ConfigDict(frozen=True)

    rows: List[MultiTechRow]
    total_aep_gwh: Optional[float] = None
    financed_capex_usd: Optional[float] = None
    allocated_capex_usd: Optional[float] = None
    capex_residual_usd: Optional[float] = None
    capex_reconciled: bool = False
    project_wacc_nominal: Optional[float] = None
    #: Shared-POI curtailment (ARCH-5, #476) — populated only when the scenario declares a
    #: POI limit and per-tech hourly profiles; None (omitted) otherwise.
    poi_limit_mw: Optional[float] = None
    poi_curtailment_pct: Optional[float] = None
    poi_curtailed_energy_mwh: Optional[float] = None


class WindRoseSectorRow(BaseModel):
    """One directional sector of the wind-rose frequency table (#742 → #851).

    A pure display projection (no plot dependency): the sector centre bearing, its compass
    label (blank when the centre does not map onto the 16-point compass), and its fraction of
    valid samples. The rose applies NO AEP correction — it is coarse single-cell ERA5
    provenance surfaced into the WIND resource sub-chapter.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    sector_deg: float
    label: str = ""
    frequency: float
    is_prevailing: bool = False


class PerTechChapter(BaseModel):
    """One active technology's sub-chapter of a per-technology §4/§5 section (#851).

    Presentation-only; every field is provenance/metadata surfaced (never recomputed) from the
    scenario config. A chapter is emitted only for a technology the scenario actually runs
    (reusing the multi-tech generation discovery / the genuine-hybrid gate), so wind-only
    scenarios carry only the wind chapter, solar-only only the solar chapter, and a hybrid
    carries both. Fields are populated as their provenance blocks are declared: an absent block
    leaves the corresponding field ``None``/empty (render-when-present).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    technology: str
    #: Display label (title-cased technology name).
    label: str
    #: Net P50 AEP for this technology (GWh), from the multi-tech generation split.
    aep_gwh: Optional[float] = None
    #: Share of the plant's total net AEP (%), from the multi-tech split.
    share_of_aep_pct: Optional[float] = None
    # --- WIND provenance (#742) -------------------------------------------------
    #: Directional wind-rose sector table (sector-frequency); empty when no rose declared.
    wind_rose: List[WindRoseSectorRow] = Field(default_factory=list)
    #: Centre bearing of the prevailing (most-frequent) sector, when a rose is present.
    prevailing_sector_deg: Optional[float] = None
    #: Self-contained ``data:image/png`` URI of the polar wind-rose plot (#853.2), when a rose
    #: is present and matplotlib is available; ``None`` when no rose or the optional plotting lib
    #: degraded (the report then shows the frequency table alone). Display only — no KPI impact.
    wind_rose_polar_img: Optional[str] = None
    #: Self-declared site terrain class (metadata only; applies NO AEP correction).
    terrain_class: Optional[str] = None
    #: Optional free-text terrain notes passthrough.
    terrain_notes: Optional[str] = None
    #: Honesty caveat surfaced with the rose / siting metadata (coarse single-cell ERA5).
    provenance_note: Optional[str] = None
    # --- SOLAR provenance (#743) ------------------------------------------------
    #: Source-quality letter grade (A/B/C/D) of the irradiance evidence.
    source_quality_grade: Optional[str] = None
    #: The combined 0–1 source-quality score behind the grade.
    source_quality_score: Optional[float] = None
    #: The graded measurement type (ground_measured / satellite_calibrated / satellite / modelled).
    measurement_type: Optional[str] = None
    #: True when a non-neutral bifacial uplift marker is declared on the solar block. The
    #: financed chain is monofacial by design (SOLAR-9) — surfaced as a disclosure, not a KPI.
    bifacial_declared: bool = False
    #: The declared bifacial marker (e.g. "bifacial_gain=1.07"), for the audit trail.
    bifacial_marker: Optional[str] = None
    #: Effective flat soiling loss (%) from a declared time-varying soiling profile, else None.
    soiling_effective_pct: Optional[float] = None


class PerTechChaptersBlock(BaseModel):
    """Per-technology sub-chapters of the §4/§5 resource & technology sections (#851).

    Renders the resource-assessment (§4) and technology-selection (§5) sections *per active
    generation technology*, driven by the config-tagged ``shared`` sections (issue #851) and
    the scenario's active technologies (the multi-tech generation discovery). Each active tech
    gets one :class:`PerTechChapter`; a tech's chapter is omitted when that tech is absent. For
    a hybrid the existing cross-technology reconciliation (:class:`MultiTechBlock`) still
    renders alongside. Pure presentation — no economics; ``None`` (the section omitted) when no
    generation technology is resolvable or no scenario config is supplied.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The canonical §4/§5 section titles this block sub-divides (from the taxonomy), so the
    #: rendered heading matches the feasibility skeleton exactly (CCCDIR — one source).
    section_titles: List[str]
    chapters: List[PerTechChapter]
    #: True when 2+ generation technologies are active (a genuine hybrid) — the same gate the
    #: MultiTechBlock reconciliation uses; drives the "both chapters + reconciliation" note.
    is_hybrid: bool = False


class ThreeStatementBlock(BaseModel):
    """Three articulating financial statements + their tie-out status (#479).

    P&L / cash flow / balance sheet assembled from the engine's annual + debt outputs
    (analytics.three_statement), presented in USD. Pure presentation; the tie-out flags are
    the lender-relevant signal that the statements articulate.
    """

    model_config = ConfigDict(frozen=True)

    currency: str
    tie_outs_pass: bool
    balance_sheet_balances: bool
    debt_retires_to_residual: bool
    cashflow_reconciles: bool
    retained_earnings_rolls: bool
    max_abs_balance_residual: float
    income_statement: List[Dict[str, Any]]
    cash_flow: List[Dict[str, Any]]
    balance_sheet: List[Dict[str, Any]]


class WaterfallRow(BaseModel):
    """One operating year of the cash-flow waterfall by payment priority (#481, RPT-2)."""

    model_config = ConfigDict(frozen=True)

    year: int
    cfads: float
    scheduled_debt_service: float
    balloon_sweep: float
    cash_to_equity: float
    #: #1897: the reconciliation to the covenant DSCR (None when not published). See
    #: analytics.three_statement.CashflowWaterfallRow for each figure's source.
    coverage_cfads: Optional[float] = None
    bridge_cfads_credit: Optional[float] = None
    fee_in_project_basis: Optional[float] = None
    tax_basis_difference: Optional[float] = None
    senior_fee: Optional[float] = None
    covenant_cfads: Optional[float] = None
    covenant_debt_service: Optional[float] = None
    covenant_dscr: Optional[float] = None


class WaterfallBlock(BaseModel):
    """Cash-flow waterfall (CFADS → scheduled debt service → balloon → equity) + totals (#481, RPT-2).

    Sourced from the engine's own published per-row figures (CCCDIR — one source of truth).
    ``cfads`` is the PROJECT-basis CFADS (unlevered tax), and ``scheduled_debt_service`` is the
    debt service the DSCR divides. The balloon is a SEPARATE line (senior to equity but excluded
    from the scheduled DSCR). #1897: the DSCR numerator is the coverage CFADS (levered tax) less
    the senior fee; when the run publishes it, ``has_coverage_basis`` is set and each row carries
    the reconciliation, so the waterfall and the DSCR profile do not read as a contradiction.
    ``cash_to_equity`` is the project-basis residual, not the sponsors' distributions.
    """

    model_config = ConfigDict(frozen=True)

    currency: str
    rows: List[WaterfallRow]
    total_cfads: float
    total_scheduled_debt_service: float
    total_balloon_sweep: float
    total_cash_to_equity: float
    has_coverage_basis: bool = False
    total_coverage_cfads: Optional[float] = None
    #: #1897: the years where project-basis CFADS falls short of the waterfall's scheduled
    #: debt service, and the lowest and highest covenant DSCR in those years. The report
    #: states these figures; it never asserts the covenant is met.
    shortfall_years: List[int] = Field(default_factory=list)
    shortfall_dscr_min: Optional[float] = None
    shortfall_dscr_max: Optional[float] = None
    #: Years whose covenant DSCR is below 1.00x.
    below_one_years: List[int] = Field(default_factory=list)
    #: Years whose covenant debt service differs from the waterfall's scheduled debt
    #: service (a capitalised bridge period, for example).
    service_differs_years: List[int] = Field(default_factory=list)


class ResourceTrendRow(BaseModel):
    """One (Metric, Value) line of the long-term resource & trend summary (#178 → #656)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    value: str


class ResourceTrendBlock(BaseModel):
    """Long-term wind-resource & trend commentary for the lender report (#178 → #656).

    A VALIDATE / disclose-only section: it surfaces the Mann-Kendall + Sen's-slope trend test,
    the net-AEP-by-reference-period table, and the forward-looking P50-basis recommendation from
    :func:`wind_resource.long_term_trend.analyze_long_term_resource` (IEC 61400-15-1 / MEASNET
    basis). It NEVER overwrites the committed/frozen scenario P50 — the ``recommended_p50_gwh`` is
    a disclosed forward basis, not a driver of any KPI. Every field is projected from the live
    analysis output (``render_trend_markdown`` / ``trend_summary_dataframe``); nothing is
    re-derived here (CCCDIR — one source of truth). Rendered only when a caller supplies the live
    ERA5 series (existing report callers pass none, so the section is omitted → byte-identical).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The rendered Markdown commentary section verbatim from ``render_trend_markdown`` — the
    #: authoritative narrative, kept intact so the report cannot drift from the analysis.
    markdown: str
    #: The tidy (Metric, Value) table verbatim from ``trend_summary_dataframe`` — one source of
    #: truth shared with the lender-workbook "ResourceTrend" sheet.
    summary_rows: List[ResourceTrendRow]
    reference_period: str
    classification: str
    classification_note: str
    trend_significant: bool
    mk_tau: float
    mk_pvalue: float
    sen_slope_per_decade: float
    ols_r2: float
    #: Forward-looking recommended P50 basis + values — DISCLOSED, never applied to the frozen
    #: committed P50 (report/VALIDATE-only).
    recommended_basis: str
    recommended_p50_gwh: Optional[float] = None
    recommended_p50_cf: Optional[float] = None
    downside_p50_gwh: Optional[float] = None
    upside_p50_gwh: Optional[float] = None


class IrrBridgeLeg(BaseModel):
    """One labelled step of the project→equity IRR bridge (#621, IC disclosure)."""

    model_config = ConfigDict(frozen=True)

    name: str
    contribution: float
    irr_after: Optional[float] = None
    detail: Optional[str] = None


class IrrBridgeBlock(BaseModel):
    """Project→equity IRR bridge: the leverage uplift decomposed for the IC (#621, disclosure).

    A disclosure-only reconciliation of the engine's PUBLISHED ``project_irr`` to its published
    ``equity_irr`` (CCCDIR — one source of truth; the two endpoints are the headline KPIs, not
    recomputed here). The named legs (leverage, cost of debt, tax shield) plus the explicit
    ``residual`` sum exactly to ``total_uplift = equity_irr − project_irr`` — the residual carries
    the IRR interaction term and the equity-waterfall effects (principal timing, covenant lockup,
    DSRA, WHT, terminal value) the four legs do not model in isolation. Rendered only when the run
    supplies a computed equity distribution; the section is otherwise omitted (additive,
    default-off — no committed KPI is moved).
    """

    model_config = ConfigDict(frozen=True)

    currency: str
    project_irr: Optional[float] = None
    equity_irr: Optional[float] = None
    total_uplift: Optional[float] = None
    legs: List[IrrBridgeLeg]
    residual: float
    residual_label: str
    reconciled: bool


class CapitalRiskMetricRow(BaseModel):
    """One MC return-metric's distributional summary (mean + VaR/CVaR) — #776 / #657."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str  # equity_irr | project_irr | equity_npv | project_npv
    unit: (
        str  # "pct" (IRR ratios) | "usd" (NPV dollars) — drives the display formatting
    )
    mean: float
    var: float
    cvar: float
    var_label: str  # e.g. "VaR(95%)"
    cvar_label: str  # e.g. "CVaR/ES(95%)"
    #: Trials this row's statistics are taken over, of ``total_count`` (#1763). Below the
    #: total only for an IRR metric with undefined trials, which ``coverage_note`` states.
    defined_count: Optional[int] = None
    total_count: Optional[int] = None
    coverage_note: Optional[str] = None
    var_population_count: Optional[int] = None
    cvar_tail_count: Optional[int] = None
    cvar_tail_rule: Optional[str] = None


class CapitalRiskBlock(BaseModel):
    """Capital-risk (Monte-Carlo) block for the lender report (#776, surfacing #657).

    A read-only projection of :class:`analytics.capital_risk_layer_v14.CapitalRiskReport` —
    the unified output of the CANONICAL Monte-Carlo (LHS + Iman-Conover correlation): the
    covenant-breach probabilities (DSCR/LLCR/PLCR) against their floors, the probability equity
    IRR falls below the hurdle, the per-metric VaR/CVaR for the four return metrics, and the
    path to the NPV-distribution chart. Provenance (``scenario`` / ``model_version`` /
    ``n_trials``) is carried for the audit trail (MRM-02). Rendered only when a caller supplies
    the pre-computed report (the MC is heavy and runs out-of-band, not in the report builder) —
    otherwise the section is omitted (additive, default-off; committed reports byte-identical).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: str
    model_version: str
    method: (
        str  # the ACTUAL MC method provenance (e.g. "lhs sampling, rank correlation")
    )
    n_trials: int
    dscr_breach_probability: float
    llcr_breach_probability: float
    plcr_breach_probability: float
    dscr_floor: float
    llcr_floor: float
    plcr_floor: float
    probability_below_hurdle: float
    target_equity_irr: float
    metrics: List[CapitalRiskMetricRow]
    #: The IRR coverage disclosures (#1763, #1746 step 1), one per IRR metric with
    #: undefined trials; empty when every trial has a defined IRR. The template states them
    #: before the figures, and ``probability_below_hurdle`` is over the trials with a
    #: defined equity IRR (``hurdle_defined_count`` of ``n_trials``).
    irr_coverage_notes: List[str] = Field(default_factory=list)
    hurdle_defined_count: Optional[int] = None
    engine_population_disclosure: Dict[str, Any] = Field(default_factory=dict)
    # Identity of normalized observations, not a run or file authentication receipt.
    cohort_content_id: Optional[str] = Field(
        default=None, pattern=r"^dutchbay\.mc\.cohort-content\.v1:sha256:[0-9a-f]{64}$"
    )
    #: The NPV-distribution chart's basename (no absolute path — avoids leaking the server
    #: filesystem layout into a lender document) and, when the PNG exists, an embedded
    #: base64 data-URI so the chart renders self-contained. None when matplotlib degraded.
    npv_distribution_filename: str
    npv_distribution_img: Optional[str] = None


class InteractionGridCell(BaseModel):
    """One (row-A, col-B) cell of the two-factor interaction grid — #739 slice-2.

    ``value`` is the RAW metric at this driver pair (``None`` for a failed/non-finite cell,
    counted in the block's ``n_failed_cells`` — never silently substituted). ``interaction`` is
    the deviation of that cell from the additive combination of the two one-way effects (the
    coupling term), likewise ``None`` when the value failed. ``intensity`` is a signed heatmap
    shade in ``[-1, 1]`` (interaction normalised by the grid's ``max_abs_interaction``) that the
    template maps to a CSS background; ``None`` for a failed cell, which renders neutral.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: Optional[float] = None
    interaction: Optional[float] = None
    intensity: Optional[float] = None


class InteractionGridRow(BaseModel):
    """One grid row: driver-A case label plus the per-column cells — #739 slice-2."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    cells: List[InteractionGridCell]


class InteractionGridBlock(BaseModel):
    """Two-factor sensitivity interaction grid for the lender report — #739 slice-2.

    A read-only, heatmap-ready projection of
    :class:`analytics.contracts_v14.TwoFactorInteractionGrid` (the slice-1 primitive). Each cell
    carries the raw metric, the interaction (deviation from one-way additivity, in the metric's
    own units), and a signed heatmap intensity. The grid is N×M full-pipeline evaluations, so it
    is computed OUT-OF-BAND (like the tornado / global-SA / capital-risk blocks) and passed in;
    ``None`` (the default on :class:`ReportContext`) omits the section — the synchronous API
    report route and every committed scenario stay byte-identical (the #645 latency ledger).

    The honesty metadata is surfaced as first-class fields, not buried in a dict, so the template
    always DISCLOSES them (the #657 lesson — a heatmap that hides failed cells or a mis-declared
    base is a lender-facing defect): ``n_failed_cells`` counts cells that failed to evaluate (shown
    as em-dashes, never zero-filled), ``base_mismatch`` flags a driver whose declared base drifted
    from the live config, and ``unresolved_drivers`` lists any driver that did not resolve to a
    config path (non-strict emitters only — the strict emitter fails loud instead).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric_name: str
    param_a_name: str
    param_b_name: str
    param_a_label: str
    param_b_label: str
    b_labels: List[str]
    rows: List[InteractionGridRow]
    base_metric: Optional[float] = None
    max_abs_interaction: Optional[float] = None
    #: True when the metric is an IRR/return ratio shown as a percentage (drives cell formatting);
    #: NPV/dollar metrics render as USD. Mirrors the CapitalRiskMetricRow unit convention.
    is_ratio_metric: bool
    #: Honesty disclosure — always rendered so a lender sees the grid's integrity, not just its
    #: colours (#657): failed-cell count, declared-vs-evaluated base mismatch, unresolved drivers.
    n_failed_cells: int
    base_mismatch: bool
    unresolved_drivers: List[str]
    n_evaluations: int
    base_config_path: str
    #: Set when the ranges are the general ones, not the scenario's own (#2698).
    ranges_note: Optional[str] = None


class TechComparisonRow(BaseModel):
    """One config's column in the cross-technology headline-KPI comparison — #745 slice-1.

    A read-only projection of a single canonically-run config's headline KPIs: the label plus the
    six lender headline metrics. Every field is ``Optional`` and renders em-dash when the run did not
    publish that KPI (``gearing`` is not a top-level pipeline KPI, so it is em-dash unless a caller
    supplies it in the kpis-dict) — the projection never fabricates a number it was not handed.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    project_irr: Optional[float] = None
    equity_irr: Optional[float] = None
    min_dscr: Optional[float] = None
    project_npv: Optional[float] = None
    total_cfads_usd: Optional[float] = None
    gearing: Optional[float] = None
    #: How the run resolves a balloon left at scheduled maturity (``debt_result``'s published
    #: ``balloon_treatment``, e.g. ``refinance`` or ``cash_sweep``), and the balloon it left
    #: (``debt_result["balloon_remaining"]``, USD). A comparison of equity figures across
    #: cases that resolve a balloon differently mixes that difference in (#1493), so each
    #: column states its own. ``None`` when the run did not publish it.
    balloon_treatment: Optional[str] = None
    balloon_at_maturity_usd: Optional[float] = None

    @property
    def carries_balloon(self) -> bool:
        """True when the run left a balloon at scheduled maturity (more than USD 1)."""
        return (
            self.balloon_at_maturity_usd is not None
            and self.balloon_at_maturity_usd > _TECH_COMPARISON_BALLOON_TOL_USD
        )


class TechComparisonBlock(BaseModel):
    """Side-by-side headline-KPI comparison across multiple scenario configs — #745 slice-1.

    A read-only projection of several canonically-run configs' headline KPIs into one column each,
    so a lender sees the wind lender case and the hybrid case (this slice: the two configs that
    exist) reconciled to the SAME canonical basis — each column's ``project_irr`` equals
    ``run_v14_pipeline(config).kpis['project_irr']`` for that config, byte-for-byte the report's own
    headline (the non-canonical ScenarioAnalytics snapshot basis would silently disagree). The
    multiple full-pipeline runs are heavy, so the block is computed OUT-OF-BAND (like the tornado /
    capital-risk / interaction-grid blocks) and passed in; ``None`` (the default on
    :class:`ReportContext`) omits the section — the synchronous API report route and every committed
    scenario stay byte-identical (the #645 latency ledger). Additional columns (such as
    solar-only or hybrid+BESS scenarios) are rendered whenever declared in ``tech_comparison.scenarios``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: List[TechComparisonRow]

    @property
    def balloon_treatments_differ(self) -> bool:
        """True when the treatments that act on the compared cases differ (#1493).

        Their figures then mix the treatment difference into what the table presents as a
        technology or capex difference, so the section says so: equity figures most of all,
        and in some cases project IRR, project NPV and CFADS too.

        A treatment is counted only where it can act. ``refinance``, ``cash_sweep`` and the
        like act only on a balloon, so a case that leaves none is like for like whichever of
        them it names, and is not counted. ``amortize`` is always counted: it resizes the
        debt to leave no balloon, and a published zero cannot tell a resized case from one
        that never needed it. A case that publishes no treatment is not counted either.
        """
        treatments = {
            row.balloon_treatment
            for row in self.rows
            if row.balloon_treatment is not None
            and (row.carries_balloon or row.balloon_treatment == "amortize")
        }
        return len(treatments) > 1


class GridScreenSummaryBlock(BaseModel):
    """Compact advisory grid-interconnection screening summary for single-binder reports (#3039).

    Pure read-only projection of :class:`~app.reports.grid_screening_emit.GridScreeningModel`
    built out-of-band by ``emit_grid_screen``. Carries the un-suppressible
    ``SCREENING / DESIGN-STAGE ONLY`` and ``EMT GAP`` caveats structurally and never alters
    any financial KPI (``bankable=False``). ``None`` (the default on :class:`ReportContext`)
    omits the section so direct/API report routes stay byte-identical.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    poc_bus_name: Optional[str] = None
    scr: float
    scr_band: str
    gfl_gfm_recommendation: str
    fault_level_poc_mva: float
    fault_level_poc_max_mva: Optional[float] = None
    plant_rating_mva: float
    method: str
    emt_confirmation_required: bool
    emt_confirmation_stamp: Optional[str] = None
    inside_pq_box: Optional[bool] = None
    mvar_shortfall: Optional[float] = None
    thd_voltage_pct: Optional[float] = None
    thd_voltage_limit_pct: Optional[float] = None
    harmonic_within_limits: Optional[bool] = None
    flicker_pst: Optional[float] = None
    flicker_pst_limit: Optional[float] = None
    flicker_within_limits: Optional[bool] = None
    degraded_screens: Dict[str, str] = Field(default_factory=dict)
    mandatory_caveat: str
    emt_gap_caveat: str


class RefinanceCoverageRow(BaseModel):
    """One operating year's refinanced-balloon debt service and coverage (#1491)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    debt_period: int
    year: int
    service_usd: float
    interest_usd: float
    principal_usd: float
    cash_available_usd: float
    coverage: Optional[float] = None


class RefinanceCoverageBlock(BaseModel):
    """Refinanced-balloon coverage disclosure under assumed terms (#1491).

    Projects ``debt_result['refinance']`` directly without modifying engine figures.
    Always carries the non-reliance caveat explaining that terms are assumed
    (``assumption_no_term_sheet``) and support no covenant, lender, or IC
    representation until ``#1395`` (within-year calendar) and binding terms land.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    terms_basis: str
    tenor_years: int
    rate_premium: float
    rate: float
    principal_usd: float
    total_service_usd: float
    total_interest_usd: float
    min_coverage: Optional[float] = None
    coverage_floor: Optional[float] = None
    coverage_breach: bool
    coverage_by_period: List[RefinanceCoverageRow]
    caveat: str


class YieldReconciliationRow(BaseModel):
    """One AEP comparison the yield reconciliation made (#1768)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: ``P50`` (billed ``capacity_mw x capacity_factor x 8.760`` against a bankable net AEP)
    #: or ``P90`` (the frozen P90 against the exported P90).
    check: str
    source: str
    reference_gwh: Optional[float] = None
    compared_gwh: Optional[float] = None
    deviation_pct: Optional[float] = None
    within_tolerance: bool


class YieldReconciliationBlock(BaseModel):
    """What the run's AEP <-> capacity-factor reconciliation compared and found (#1768).

    Projects the pipeline result's ``yield_reconciliation`` record unchanged. Disclosure only:
    the fail-loud gate is unchanged and no figure is derived here.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    gate_applied: bool
    tolerance_pct: Optional[float] = None
    tolerance_overridden: bool = False
    reason: Optional[str] = None
    rows: List[YieldReconciliationRow] = Field(default_factory=list)


class AepTornadoRow(BaseModel):
    """One driver of the resource-side AEP tornado (#1615 step B)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    driver: str
    low_label: str
    high_label: str
    low_gwh: float
    high_gwh: float
    swing_gwh: float
    swing_pct: float


class AepResourceSensitivityBlock(BaseModel):
    """The wind-resource AEP sensitivity: cluster tornado and Monte Carlo (#1615 step B).

    A labelled resource sensitivity beside the report's basis, never in place of it: the
    energy and every financial figure stay on the committed IEC P50/P90. ``reconciliation``
    says why the cluster's figures differ from the committed ones.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_net_aep_gwh: float
    tornado: List[AepTornadoRow]
    mc_p50_gwh: float
    mc_p75_gwh: float
    mc_p90_gwh: float
    mc_p99_gwh: float
    mc_mean_gwh: float
    mc_cv: float
    mc_n_samples: int
    mc_seed: int
    weibull_uncertainty_pct: float
    committed_p50_gwh: Optional[float] = None
    committed_p90_gwh: Optional[float] = None
    reconciliation: List[str] = Field(default_factory=list)


class CapitalStructureCandidate(BaseModel):
    """One candidate of a capital-structure search (#1825 slice i)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    objective: Optional[float] = None
    constraints: Dict[str, float] = Field(default_factory=dict)
    feasible: bool
    binding: List[str] = Field(default_factory=list)
    #: The candidate the search names: the best feasible one.
    best: bool = False
    #: Declared covenants the committed case fails (not screened on) that this candidate
    #: nevertheless clears.
    also_clears: List[str] = Field(default_factory=list)


class CapitalStructureSearch(BaseModel):
    """One capital-structure search around the committed case (#1825 slice i)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    searched: str
    current: Optional[str] = None
    best_label: Optional[str] = None
    best_objective: Optional[float] = None
    candidates: List[CapitalStructureCandidate]
    n_evaluated: int
    n_feasible: int
    #: The infeasibility register (#741) when no candidate clears the covenants.
    infeasibility: List[str] = Field(default_factory=list)
    note: Optional[str] = None


class CapitalStructureBlock(BaseModel):
    """Capital-structure screening: debt mix, contingency and gearing (#1825 slice i).

    A screening of alternatives around the committed case, scored through the canonical
    evaluation gateway; it never replaces the committed structure or moves a KPI.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    objective_key: str
    committed_objective: Optional[float] = None
    committed_dscr: Optional[float] = None
    #: The committed case's headline minimum DSCR (min_dscr, #790).
    committed_headline_dscr: Optional[float] = None
    covenants: List[str]
    #: The KPI keys of the held covenants, in column order for the candidate tables.
    covenant_keys: List[str] = Field(default_factory=list)
    #: KPIs shown beside the held covenants for every candidate, never screened on.
    shown_keys: List[str] = Field(default_factory=list)
    #: Declared covenants the committed case itself fails, shown and not screened on.
    covenants_not_screened: List[str] = Field(default_factory=list)
    #: Set when the screened DSCR is held by construction on every candidate.
    dscr_held_note: Optional[str] = None
    searches: List[CapitalStructureSearch]
    searches_not_run: List[str] = Field(default_factory=list)


class LenderTornado(BaseModel):
    """A one-at-a-time tornado on a lender metric (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    label: str
    #: "ratio" (shown as a multiple) or "usd".
    unit: str
    committed: Optional[float] = None
    rows: List[TornadoRow]
    #: The sweep engine's reason when every driver leaves the metric unchanged.
    flat_reason: Optional[str] = None
    #: Set when the sweep's own base point does not reproduce the committed figure.
    reconciliation: Optional[str] = None


class KeBandRow(BaseModel):
    """One cost-of-equity point of the build-up WACC band (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ke: float
    wacc: Optional[float] = None
    project_npv: Optional[float] = None
    equity_npv: Optional[float] = None
    committed: bool = False


class FxSensitivityPoint(BaseModel):
    """One FX sweep point (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fx_rate: float
    hedge_ratio: float
    spread_bps: float
    project_irr: Optional[float] = None
    equity_npv: Optional[float] = None
    #: The headline minimum DSCR, as the FX analyzer reads it.
    min_dscr: Optional[float] = None
    base: bool = False


class FxSensitivitySweep(BaseModel):
    """One FX sweep: start rate, hedge ratio or hedge spread (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    searched: str
    points: List[FxSensitivityPoint]


class ParetoRow(BaseModel):
    """One evaluated point of the financing Pareto screen (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    settings: Dict[str, float]
    objectives: Dict[str, float]
    frontier: bool = False
    committed: bool = False


class ParetoScreen(BaseModel):
    """The financing Pareto screen around the committed terms (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    objectives: List[str]
    objective_keys: List[str]
    axes: List[str]
    rows: List[ParetoRow]
    n_frontier: int
    reconciliation: Optional[str] = None


class SobolDriverRow(BaseModel):
    """One driver's Sobol indices on one metric (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    driver: str
    s1: Optional[float] = None
    st: Optional[float] = None
    st_conf: Optional[float] = None
    interactive: bool = False


class SobolMetric(BaseModel):
    """Sobol indices on one metric, or the reason none were computed (#1825 slice ii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    rows: List[SobolDriverRow] = Field(default_factory=list)
    flag_reason: Optional[str] = None


class LenderSensitivityBlock(BaseModel):
    """Lender sensitivities: DSCR and debt capacity, cost of equity, FX, Pareto, Sobol.

    A sensitivity of the committed case, scored through the canonical evaluation gateway; it
    never moves a committed figure or KPI (#1825 slice ii).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    committed_equity_npv: Optional[float] = None
    committed_project_irr: Optional[float] = None
    committed_min_dscr_period: Optional[float] = None
    committed_debt_usd: Optional[float] = None
    tornadoes: List[LenderTornado] = Field(default_factory=list)
    ke_band: List[KeBandRow] = Field(default_factory=list)
    ke_committed: Optional[float] = None
    ke_reconciliation: Optional[str] = None
    fx_sweeps: List[FxSensitivitySweep] = Field(default_factory=list)
    fx_reconciliation: Optional[str] = None
    pareto: Optional[ParetoScreen] = None
    sobol: List[SobolMetric] = Field(default_factory=list)
    sobol_runs: Optional[int] = None
    sobol_n: Optional[int] = None
    #: Parts of the section that could not run, each with its reason.
    parts_not_run: List[str] = Field(default_factory=list)


class TariffStatusRow(BaseModel):
    """One recorded rate behind a revenue figure, and its legal status (#1837)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Where the rate is used, in words ("Headline revenue", "Battery options: ...").
    use: str
    rate_id: Optional[str] = None
    #: The rate in LKR/kWh, formatted; "n/a" for a formula with no single value.
    value: str
    status: str
    status_label: str
    #: Set when every figure built on this rate must print its status beside it.
    needs_label: bool
    instrument: str
    clause: str
    window: str
    conditions: List[str] = Field(default_factory=list)
    open_questions: List[str] = Field(default_factory=list)


class TariffLegalStatusBlock(BaseModel):
    """What the scenario's revenue rests on (#1837): status, instrument, effective window.

    Labelling only. It never changes a tariff value or a KPI, and it is not a legal opinion.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Whether the shared registry lists the scenario at all.
    recorded: bool
    #: One line printed beside the revenue in the statements.
    headline_line: str
    #: The headline revenue's status, for the badge beside it.
    headline_status: str
    headline_status_label: str
    headline_needs_label: bool
    rows: List[TariffStatusRow] = Field(default_factory=list)
    #: Where the scenario's assumed SPPA signing date or COD falls outside a rate's window.
    window_flags: List[str] = Field(default_factory=list)
    #: The dates the window check used, in words.
    dates_checked: str
    registry: str


class EstimateClassBand(BaseModel):
    """The scenario's AACE estimate class and its expected accuracy band (#1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    estimate_class: int
    low_pct: float
    high_pct: float
    implied_sigma_pct: float
    #: Whether the scenario declares ``capex.estimate_class`` (else the repository default).
    declared: bool


class CapexMcRow(BaseModel):
    """One KPI's CAPEX Monte Carlo percentiles beside the committed figure."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    unit: str
    committed: Optional[float] = None
    p10: float
    p50: float
    p90: float


class CapexMcBlock(BaseModel):
    """CAPEX Monte Carlo under the lender guards (#1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    n_trials: int
    seed: int
    sigma_pct: float
    #: Where the 1-sigma came from, in words.
    sigma_basis: str
    base_capex_usd: float
    rows: List[CapexMcRow] = Field(default_factory=list)
    #: Whether a factor-1.0 trial reproduces the committed KPIs, in words.
    base_point: str
    #: Set when each trial re-sizes the debt, which damps the minimum DSCR's spread.
    debt_sizing_note: Optional[str] = None


class DispatchSummary(BaseModel):
    """Totals of a chronological storage dispatch ledger (#1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    hours: int | float
    charged_mwh: float
    discharged_mwh: float
    exported_mwh: float
    curtailed_mwh: float
    losses_mwh: float
    unmet_mwh: float


class LcosRow(BaseModel):
    """One battery's levelised cost of storage (#1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    technology: str
    lcos_usd_per_mwh: Optional[float] = None
    pv_costs_usd: float
    pv_discharged_mwh: float
    cycles_per_year: float
    depth_of_discharge: float
    round_trip_efficiency: float
    benchmark_note: Optional[str] = None
    notes: List[str] = Field(default_factory=list)


class BessEconomicsRow(BaseModel):
    """One battery as its own project (``bess_project_economics``, #1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    technology: str
    landed_capex_usd: Optional[float] = None
    npv_usd: float
    irr_usd: Optional[float] = None
    discount_rate: float
    horizon_years: int
    currency_basis: str


class EpcCostOverrunRow(BaseModel):
    """The EPC margin at one cost overrun the scenario lists (#2698)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    overrun_pct: float
    total_cost: float
    gross_margin: float
    gross_margin_pct: float
    peak_working_capital: float


class EpcMarginSummary(BaseModel):
    """The EPC construction margin (``epc_margin``, #1825 slice iii)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_value: float
    total_cost: float
    gross_margin: float
    gross_margin_pct: float
    return_on_cost_pct: float
    construction_months: int
    peak_working_capital: float
    annualized_irr: Optional[float] = None
    irr_note: Optional[str] = None
    #: Set when the costs were spread evenly because the scenario gives no cost schedule.
    cost_timing_note: Optional[str] = None
    #: The scenario's own ``metadata.review_status``, for example "Illustrative" (#2698).
    scenario_review_status: Optional[str] = None
    #: The cost overrun, as a fraction, that takes the margin to zero.
    break_even_overrun_pct: Optional[float] = None
    cost_overrun_cases: List[EpcCostOverrunRow] = Field(default_factory=list)


class CostStorageBlock(BaseModel):
    """Cost and storage analytics beside the committed case (#1825 slice iii).

    Each part either runs or is listed in ``parts_not_run`` with its reason. None of it moves
    a committed figure or KPI.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    estimate_class: Optional[EstimateClassBand] = None
    capex_mc: Optional[CapexMcBlock] = None
    dispatch: Optional[DispatchSummary] = None
    lcos: List[LcosRow] = Field(default_factory=list)
    lcos_discount_rate: Optional[float] = None
    bess_economics: List[BessEconomicsRow] = Field(default_factory=list)
    epc_margin: Optional[EpcMarginSummary] = None
    #: Parts of the section that could not run, each with its reason.
    parts_not_run: List[str] = Field(default_factory=list)


class WhatIfParameterSummary(BaseModel):
    """One what-if case parameter with its provenance (#1403 / #1523)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    value_display: str
    provenance: str


class WhatIfKpiRow(BaseModel):
    """One KPI comparison row (base vs what-if variant, #1403)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kpi: str
    label: str
    unit: str  # "pct" | "usd" | "ratio" | "raw"
    base: Optional[float] = None
    case: Optional[float] = None
    delta: Optional[float] = None


class WhatIfVariantBlock(BaseModel):
    """One runnable parameter variant of a #1403 what-if case."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    changed_paths: List[str] = Field(default_factory=list)
    kpis: List[WhatIfKpiRow] = Field(default_factory=list)
    debt_usd: Optional[float] = None
    equity_usd: Optional[float] = None
    total_uses_usd: Optional[float] = None


class WhatIfCaseBlock(BaseModel):
    """One #1403 non-canonical what-if case with #1523 caveats preserved verbatim."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str
    kind: str
    label: str
    canonical: bool = False
    base_scenario: str
    case_file: Optional[str] = None
    source: str
    limitations: List[str] = Field(default_factory=list)
    parameters: List[WhatIfParameterSummary] = Field(default_factory=list)
    notes: str = ""
    variants: List[WhatIfVariantBlock] = Field(default_factory=list)


class CasperLenderRiskRow(BaseModel):
    """One row of the CASPER lender-risk table (``build_casper_risk_blocks``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    metric: str
    unit: str  # "ratio" | "pct" | "usd"
    p50: Optional[float] = None
    p90: Optional[float] = None
    p95: Optional[float] = None
    mean: Optional[float] = None
    std: Optional[float] = None
    defined_trials: int
    total_trials: int
    unavailable_trials: int
    coverage_note: Optional[str] = None
    mean_basis: Optional[str] = None
    mean_count: Optional[int] = None
    percentile_basis: Optional[str] = None
    percentile_population_count: Optional[int] = None
    percentile_direction: Optional[str] = None
    defined_toy_count: Optional[int] = None


class CasperCovenantSummary(BaseModel):
    """Covenant block emitted by ``build_casper_risk_blocks`` (FRAMEWORK-01)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dscr_floor: float
    prob_breach: float
    floor_pinned: bool
    worst_year_dscr_p95_downside: Optional[float] = None
    n_trials: int
    n_total_trials: int
    unavailable_trials: int


class CasperLenderRiskBlock(BaseModel):
    """CASPER lender-risk blocks under ``capital_risk_emit`` lender guards (#1825 slice iv)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: str
    method: str
    n_trials: int
    seed: Optional[int] = None
    allow_toy_fallback: bool = False
    covenant: CasperCovenantSummary
    rows: List[CasperLenderRiskRow] = Field(default_factory=list)
    floor_pinned_note: Optional[str] = None
    coverage_notes: List[str] = Field(default_factory=list)
    population_disclosure: Dict[str, Any] = Field(default_factory=dict)


class WhatIfLenderRiskBlock(BaseModel):
    """What-if cases (#1403/#1523) and CASPER lender-risk blocks (#1825 slice iv).

    Beside the committed case, never a replacement for it. Each part either runs or is
    listed in ``parts_not_run`` with its reason. None of it moves a committed KPI.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    what_if_cases: List[WhatIfCaseBlock] = Field(default_factory=list)
    casper_lender_risk: Optional[CasperLenderRiskBlock] = None
    #: Parts of the section that could not run, each with its reason.
    parts_not_run: List[str] = Field(default_factory=list)


class OperatingReserveBlock(BaseModel):
    """The operating reserve the run's equity waterfall builds from operating cash (#1399).

    Read from ``run_result['equity_distribution']['equity_summary']``. The waterfall can
    take its months from an equity-section override rather than the financing-side
    ``dsra_months`` input, so the report states the run's own figure and the scenario key
    that set it instead of the financing input.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    months: float
    source: str
    basis: Optional[str] = None
    #: Set only when the scenario's top-up or release terms differ from the defaults.
    top_up_years: Optional[int] = None
    release: Optional[str] = None


class LenderTermEvidenceRow(BaseModel):
    """One loan or power purchase term: its value, use and evidence (#1629)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    value: str
    evidence: str
    is_placeholder: bool
    in_use: str


class LenderTermsBlock(BaseModel):
    """The loan and power purchase terms behind the results (#1629)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    used: List[LenderTermEvidenceRow]
    recorded: List[LenderTermEvidenceRow]
    n_placeholders: int
    notes: List[str]


class SectionNotRun(BaseModel):
    """One report section that was not rendered, and why (#1752)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    section: str
    reason: str


class ReportContext(BaseModel):
    """Everything the Jinja2 template needs to render the report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    meta: ReportMeta
    covenants: Covenants
    generated_at: str
    #: Declared run-mode grade stamp (#733c): "screening" / "developer" / "lender" /
    #: "ic" from the scenario's ``run.mode`` policy, or ``None`` when no mode is
    #: declared (byte-identical to pre-#733c reports). It labels the artefact by the
    #: grade it was RUN at rather than the report's implicit lender framing.
    report_grade: Optional[str] = None
    scenario_variant: str
    site_name: str
    status: str
    kpi_rows: List[KpiRow]
    verdict: Verdict
    #: IC executive summary + explicit red-flag block (#706): the verdict headline plus
    #: every presence-gated negative signal (covenant breaches, negative sponsor returns,
    #: below-hurdle project IRR, outstanding CPs, readiness reds). Pure surfacing over
    #: engine-published outputs; None only for callers that construct a context without
    #: this block, in which case the section is omitted (render-when-present).
    ic_summary: Optional[IcSummaryBlock] = None
    assumptions: List[AssumptionRow]
    risk_register: List[RiskRow] = Field(default_factory=list)
    #: Which register is printed: the general one, or the scenario's own (#2698 item 3).
    risk_register_note: Optional[str] = None
    #: Rows of the general register that do not apply to this scenario, with the reason.
    risk_register_not_applicable: List[LimitationRow] = Field(default_factory=list)
    #: Model-limitations / scope caveats surfaced in every report (#734). Config-authored;
    #: default empty so a legacy/minimal config omits the section (render-when-present).
    model_limitations: List[LimitationRow] = Field(default_factory=list)
    readiness: List[ReadinessRow] = Field(default_factory=list)
    overall_readiness: Optional[str] = (
        None  # green | amber | red — worst declared status
    )
    #: Conditions-precedent checklist gating first drawdown (#708). None for legacy callers /
    #: no declared checklist / a malformed one — the section is then omitted.
    cp_checklist: Optional[CpChecklistBlock] = None
    #: Feasibility-report section coverage against the 20-section skeleton (#708 / #705). None
    #: for legacy callers / no declared sections / a malformed declaration — section omitted.
    feasibility_sections: Optional[FeasibilitySectionsBlock] = None
    #: Serialised finance blocks (production P50/P90, sources-and-uses, DSCR profile,
    #: exec KPI callout) — RPT-1. None when the caller supplies no debt_result /
    #: scenario_config (e.g. the legacy KPI-only report path), in which case those
    #: quantitative sections are simply not rendered.
    finance: Optional[FinanceReportBlocks] = None
    #: One-at-a-time sensitivity tornado over the standard drivers (RPT-1). None when
    #: not supplied or when the (best-effort) sweep failed — the section is then omitted.
    tornado: Optional[TornadoBlock] = None
    #: Global (Morris) sensitivity screening over the MC drivers (MC-1). None when not
    #: supplied or the (best-effort) screening failed/has no drivers — section omitted.
    global_sa: Optional[GlobalSABlock] = None
    #: Global (PAWN) sensitivity block over the MC drivers (#645) — the distribution-based
    #: (median-KS) complement to the variance-based Morris screening, robust on the
    #: covenant-pinned / skewed KPIs. None when not supplied or the (best-effort) block
    #: failed/has no drivers — that subsection is then omitted (additive; default absent =
    #: byte-identical to the pre-#645 report).
    global_sa_pawn: Optional[GlobalSABlock] = None
    #: Capital-risk (canonical Monte-Carlo) block (#776 / #657): covenant-breach
    #: probabilities, probability-below-hurdle, per-metric VaR/CVaR, NPV-distribution chart.
    #: Pre-computed out-of-band (the MC is heavy) and passed in; None for callers that supply
    #: no capital-risk report, in which case the section is omitted (default-off, byte-identical).
    capital_risk: Optional[CapitalRiskBlock] = None
    #: Two-factor sensitivity interaction grid (#739 slice-2): a driver-A × driver-B heatmap of
    #: the metric and its interaction (deviation from one-way additivity), with the honesty
    #: disclosures. The grid is N×M full-pipeline evaluations, so it is computed OUT-OF-BAND (like
    #: the tornado / capital-risk blocks) and passed in; None (the default) omits the section — the
    #: synchronous API report route and every committed scenario stay byte-identical (#645).
    interaction_grid: Optional[InteractionGridBlock] = None
    #: Cross-technology headline-KPI comparison (#745 slice-1): one column per canonically-run
    #: config (this slice: the wind lender case + the hybrid case), each reconciled to the report's
    #: own canonical basis. The multiple full-pipeline runs are heavy, so it is computed OUT-OF-BAND
    #: (like the tornado / capital-risk / interaction-grid blocks) and passed in; None (the default)
    #: omits the section — the synchronous API report route and every committed scenario stay
    #: byte-identical (#645).
    tech_comparison: Optional[TechComparisonBlock] = None
    #: Compact advisory grid-interconnection screening summary (#3039): SCR, fault level,
    #: reactive PQ-box, THD voltage, flicker Pst, and structural SCREENING / EMT-gap caveats
    #: projected from the same-run ``emit_grid_screen`` model. None (the default) omits the
    #: section so API/direct callers stay byte-identical.
    grid_screen: Optional[GridScreenSummaryBlock] = None
    #: Assumption-evidence register coverage (#435 → RPT-1). None for legacy callers
    #: (no scenario config), in which case the section is omitted.
    evidence: Optional[EvidenceBlock] = None
    #: Bankability evidence-completeness score (#707) — the config-weighted score on top of
    #: the evidence-register coverage. None for legacy callers / a malformed register; the
    #: section is then omitted. Additive; committed scenarios byte-identical.
    evidence_score: Optional[EvidenceScoreBlock] = None
    #: Per-technology production/economics breakdown for a hybrid (ARCH-4, #476). None for
    #: single-tech plants or legacy callers — the section is then omitted.
    multi_tech: Optional[MultiTechBlock] = None
    #: Per-technology sub-chapters of the §4 resource-assessment / §5 technology-selection
    #: sections (#851). One chapter per active generation technology — wind-only carries the
    #: wind chapter, solar-only the solar chapter, a hybrid both. Surfaces the #742 wind-rose /
    #: siting and #743 solar source-quality / bifacial / soiling provenance per tech. None
    #: (section omitted) for legacy callers or when no generation technology is resolvable.
    per_tech_chapters: Optional[PerTechChaptersBlock] = None
    #: Three-statement output + tie-out status (#479). None when the caller supplies no
    #: annual_rows / debt_result or when statement/waterfall tie-outs fail — the section is
    #: then omitted and ``three_statement_tieout_warning`` records why (#2908).
    three_statement: Optional[ThreeStatementBlock] = None
    #: Diagnostic note populated ONLY when three-statement or equity-waterfall tie-out fails
    #: and ``three_statement`` / ``cashflow_waterfall`` were withheld (#2908). ``None`` on all
    #: passing and legacy KPI-only runs so valid report outputs remain byte-identical.
    three_statement_tieout_warning: Optional[str] = None
    #: Cash-flow waterfall by payment priority (#481, RPT-2). Sourced from the engine's published
    #: per-row figures (ties to the headline CFADS + DSCR section); None on the legacy KPI-only
    #: path, where the section is omitted.
    cashflow_waterfall: Optional[WaterfallBlock] = None
    #: Long-term wind-resource & trend commentary (#178 → #656). Populated only when a caller
    #: supplies a pre-analyzed trend block sourced from the live ERA5 series; existing callers
    #: (the API report routes) pass none, so the section is omitted and the report is unchanged.
    #: Disclose-only — the recommended P50 basis never overwrites the committed/frozen P50.
    resource_trend: Optional[ResourceTrendBlock] = None
    #: Site-analysis sections (#1824), built by
    #: :func:`app.reports.site_analysis_sections.build_site_analyses_block`. None (the default)
    #: omits them, so every report whose caller passes none is byte-identical.
    site_analyses: Optional[SiteAnalysesBlock] = None
    #: The recomputed P90 cover of the committed debt (#1895), built by
    #: :func:`app.reports.recomputed_p90_section.build_recomputed_p90_block`. None (the
    #: default) omits its rows, so every report whose caller passes none is byte-identical.
    recomputed_p90: Optional[RecomputedP90Block] = None
    #: Project→equity IRR bridge (#621). Reconciles the published project IRR to the published
    #: equity IRR via labelled legs (leverage / cost of debt / tax shield) + an explicit residual.
    #: None unless the caller supplies the full run result AND it carries a computed equity
    #: distribution — additive, default-off; the section is otherwise omitted.
    irr_bridge: Optional[IrrBridgeBlock] = None
    #: FX-integration failure warning (#736). Set when the run's FX calibration/integration failed
    #: (a log-only event today), so a stale/fallback FX assumption is surfaced to the reader rather
    #: than buried in logs. None when FX integration succeeded or was not reported — the banner is
    #: then omitted (render-when-present; committed runs succeed, so byte-identical).
    fx_warning: Optional[str] = None
    #: FX silent-fallback note (#785). Set when FX integration SUCCEEDED but one or more FX
    #: surfaces were built from stale/default substitutions (malformed fx block, flat-curve
    #: fallback, degenerate risk profile) — arguably more dangerous than an outright failure
    #: because the numbers look plausible. None when no fallback fired (render-when-present;
    #: the committed scenarios take no fallback, so byte-identical).
    fx_fallback_note: Optional[str] = None
    #: Automatic capex price-date escalation notice (#1591 D-1/A-1, #1578 next-20 item 5). Set
    #: when the run's declared ``capex.price_basis`` escalated a capex amount stated beside or
    #: instead of ``capex.usd_total`` (the result's ``capex_price_basis`` block). None otherwise
    #: (render-when-present; no committed scenario does this, so byte-identical).
    capex_price_basis_note: Optional[str] = None
    #: Refinanced-balloon coverage disclosure under assumed terms (#1491). Populated when
    #: ``debt_result['refinance']`` is present; ``None`` otherwise (non-refinance cases stay
    #: byte-identical).
    refinance_coverage: Optional[RefinanceCoverageBlock] = None
    #: The #1456 equity IRR ranking caveat (#1688), from the run's equity summary. Set only
    #: when the waterfall marks the equity IRR as unable to rank the case; the Executive
    #: Summary then shows equity NPV beside equity IRR, with this note. ``None`` otherwise,
    #: and for a caller that passes no run result.
    equity_irr_caveat: Optional[str] = None
    #: The operating reserve the run's equity waterfall builds (#1399), from the run's equity
    #: summary. ``None`` for a caller that passes no run result or a result without an equity
    #: summary; the funding note then says the run's own reserve is not available.
    operating_reserve: Optional[OperatingReserveBlock] = None
    manifest: Dict[str, Any]
    #: The run's yield reconciliation (#1768). None when the caller supplies no run result
    #: or the result carries no record; the audit section then omits the table.
    yield_reconciliation: Optional[YieldReconciliationBlock] = None
    #: Active-hold non-reliance notice shown on the cover and sensitivity captions
    #: (#1760, #2907). Populated by default with :data:`F5_NON_RELIANCE_NOTICE` so
    #: standalone report contexts never omit active-hold non-reliance qualification;
    #: callers testing template layout without a banner may pass ``f5_notice=None`` or
    #: ``model_copy(update={"f5_notice": None})``.
    f5_notice: Optional[str] = F5_NON_RELIANCE_NOTICE
    #: Sections the report builder left out, each with its reason (#1752). The command-line
    #: lender report fills it, so a reader can tell "no sensitivity" from "sensitivity not
    #: run". Empty (the default) omits the list, so every other report stays byte-identical.
    sections_not_run: List[SectionNotRun] = Field(default_factory=list)
    #: Why the tornado section has no rows to print (#1818), for example "not computed: ...
    #: (outcome: degraded)". When set, the report prints the section heading with this line
    #: instead of leaving the section out silently. None (the default) changes nothing.
    tornado_not_computed: Optional[str] = None
    #: The wind-resource AEP sensitivity (#1615 step B): the AEP cluster's tornado and Monte
    #: Carlo, a labelled resource sensitivity beside the committed basis. The command-line
    #: lender report fills it; None (the default) omits the section.
    aep_resource_sensitivity: Optional[AepResourceSensitivityBlock] = None
    #: Capital-structure screening (#1825 slice i): the debt-mix, contingency and gearing
    #: searches. The command-line lender report fills it when switched on; None (the
    #: default) omits the section.
    capital_structure: Optional[CapitalStructureBlock] = None
    #: Lender sensitivities (#1825 slice ii): DSCR and debt-capacity tornadoes, cost of
    #: equity, FX, Pareto and Sobol. The command-line lender report fills it when switched
    #: on; None (the default) omits the section.
    lender_sensitivities: Optional[LenderSensitivityBlock] = None
    #: Tariff legal status (#1837): what the revenue rests on, printed beside it. The
    #: command-line lender report fills it; None (the default) omits it, so every other
    #: report stays byte-identical.
    tariff_legal_status: Optional[TariffLegalStatusBlock] = None
    #: Loan and power purchase terms with their evidence (#1629), for every scenario with a
    #: ``Financing_Terms`` section. None omits it.
    lender_terms: Optional[LenderTermsBlock] = None
    #: Cost and storage (#1825 slice iii): estimate class, CAPEX Monte Carlo, storage
    #: dispatch, LCOS, battery-project economics and EPC margin. The command-line lender
    #: report fills it when switched on; None (the default) omits the section.
    cost_storage: Optional[CostStorageBlock] = None
    #: What-if cases (#1403/#1523) and FRAMEWORK-01 CASPER lender-risk blocks (#1825 slice iv).
    #: The command-line lender report fills it when switched on; None (the default) omits it.
    what_if_lender_risk: Optional[WhatIfLenderRiskBlock] = None
    #: Evidence-bound methodology summary (#2028 CAMP-02), derived from the manifest-bound
    #: scenario and debt structure rather than hardcoded historical defaults.
    methodology_summary: str = (
        "Figures are produced by the DutchBay v14 project-finance engine from the "
        "scenario's configured generation, cash-flow, debt, and tax inputs. All values "
        "in this report are engine outputs presented unchanged; the cost of capital shown "
        "is the run's own resolved project discount rate."
    )
    #: Separated report assembly provenance vs computational run identity (#2029 CAMP-06).
    #: None (the default) omits the block so existing reports stay byte-identical.
    assembly_provenance: Optional[AssemblyProvenance] = None

    @field_validator("f5_notice")
    @classmethod
    def _refuse_hold_withdrawal_notice(cls, value: Optional[str]) -> Optional[str]:
        if value is not None:
            if not value.strip():
                return F5_NON_RELIANCE_NOTICE
            check_no_hold_withdrawal(value, "report")
        return value


def _is_bool_scalar(value: Any) -> bool:
    """Return True for Python ``bool`` and NumPy ``bool`` / ``bool_`` scalars."""
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _finite_real_or_none(value: Any) -> Optional[float]:
    """Return ``float(value)`` for a finite non-bool real number, else ``None``."""
    if value is None or _is_bool_scalar(value) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _strict_balloon_breach_flag(value: Any) -> Optional[bool]:
    """Parse ``balloon_covenant_breach`` strictly (accepts bool or exact numeric 0.0 / 1.0)."""
    if value is None:
        return None
    if _is_bool_scalar(value):
        return bool(value)
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        numeric = float(value)
        if numeric == 1.0:
            return True
        if numeric == 0.0:
            return False
    return None


def _require_finite_float(value: Any, *, field_name: str) -> float:
    """Require a finite non-bool real number, raising ``ValueError`` otherwise."""
    parsed = _finite_real_or_none(value)
    if parsed is None:
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    return parsed


def _require_strict_int(value: Any, *, field_name: str) -> int:
    """Require a non-bool integer (or integral finite float from tabular outputs)."""
    if _is_bool_scalar(value):
        raise ValueError(f"{field_name} must be an integer; got {value!r}")
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    raise ValueError(f"{field_name} must be an integer; got {value!r}")


def _require_strict_bool(value: Any, *, field_name: str) -> bool:
    """Require a literal ``bool`` (or NumPy ``bool_``), raising ``ValueError`` otherwise."""
    if not _is_bool_scalar(value):
        raise ValueError(f"{field_name} must be a boolean; got {value!r}")
    return bool(value)


def _build_kpi_rows(
    kpis: Mapping[str, Optional[float]], config: ReportConfig
) -> List[KpiRow]:
    """Render the configured KPI table; silently skip KPIs absent from the run."""
    rows: List[KpiRow] = []
    for spec in config.kpi_table:
        if spec.key not in kpis:
            continue
        value = _finite_real_or_none(kpis[spec.key])
        if value is None:
            # #1436: present but None/non-finite/non-real is the engine saying "undefined"
            # (an IRR with no root), not absent; show it as such rather than crash or
            # coerce bool/NaN into 100.00%/0.00%/nan.
            rows.append(
                KpiRow(key=spec.key, label=spec.label, value=None, display="undefined")
            )
            continue
        rows.append(
            KpiRow(
                key=spec.key,
                label=spec.label,
                value=value,
                display=format_kpi_value(value, spec.kind),
            )
        )
    return rows


#: Tolerance for the minimum-DSCR covenant test. Matches the engine's
#: ``finance.equity_distribution_v14_hydra._DSCR_LOCKUP_EPS`` (#1508), so sculpt
#: representation noise cannot flip "Met" to "Breach" (#1668).
_DSCR_COVENANT_EPS = 1e-9

#: How the verdict notes and covenant table name a threshold's source (#1668).
_COVENANT_SOURCE_NOTE: Dict[str, str] = {
    "scenario": "the scenario's covenant",
    "report_defaults": "report default",
}

# What the minimum-DSCR threshold is called (one mapping, shared with the covenant table).
_DSCR_THRESHOLD_NAME = DSCR_THRESHOLD_NAME


def _dscr_against(value: float, threshold: Optional[float]) -> str:
    """A minimum DSCR to 2 dp, with more places only where 2 dp would print the threshold.

    A DSCR just under a 1.30x covenant would otherwise read "1.30x breaches the 1.30x
    lock-up covenant" (#1668 AF-1). Only a value below the threshold by more than the
    lock-up tolerance gets more places (up to 9, which always separates them); a value
    within the tolerance meets the threshold and keeps 2 dp. The verdict is unchanged.
    """
    text = f"{value:.2f}"
    if (
        threshold is None
        or value >= threshold - _DSCR_COVENANT_EPS
        or text != f"{threshold:.2f}"
    ):
        return text
    for places in range(3, 10):
        text = f"{value:.{places}f}"
        if text != f"{threshold:.{places}f}":
            break
    return text


def _scenario_covenants(
    defaults: Covenants, scenario_config: Optional[Mapping[str, Any]]
) -> Covenants:
    """The covenant thresholds the report tests: the scenario's first (#1668).

    Owner decision on #1668 (2026-11-14): the lender report tests the scenario's own
    covenant, not a report-level default, so the report and the engine are one source of
    truth (FRAMEWORK-03). ``constraints.min_dscr_covenant`` sets the minimum-DSCR floor
    and ``constraints.max_balloon_pct`` the balloon ceiling. A threshold the scenario does
    not declare (or declares as a non-number) keeps ``config/report_defaults.yaml``'s
    value, and each threshold records which source it came from. The DSCR target is
    unchanged.

    Args:
        defaults: The report-level covenants from ``report_defaults.yaml``.
        scenario_config: The evaluated scenario configuration, or ``None``.

    Returns:
        The covenants to test, with their sources.
    """
    constraints = (
        _lookup_key_as_engine(scenario_config, "constraints")
        if isinstance(scenario_config, Mapping)
        else None
    )
    if not isinstance(constraints, Mapping):
        return defaults
    update: Dict[str, Any] = {}
    # Each key is read as the engine reads it (#1862, DOM-4 on #1860): the section name
    # in any case; ``min_dscr_covenant`` in any case, as the equity lock-up reads it;
    # ``max_balloon_pct`` exactly, as ``finance.debt.plan.resolve_max_balloon_pct`` does.
    floor = _scenario_number(_lookup_key_as_engine(constraints, "min_dscr_covenant"))
    if floor is not None:
        update["min_dscr_floor"] = floor
        update["min_dscr_floor_source"] = "scenario"
        lockup = declared_lockup_threshold(scenario_config)
        update["min_dscr_floor_is_lockup"] = lockup is not None and math.isclose(
            lockup, floor, rel_tol=0.0, abs_tol=1e-9
        )
    ceiling = _scenario_number(constraints.get("max_balloon_pct"))
    if ceiling is not None:
        update["max_balloon_pct"] = ceiling
        update["max_balloon_pct_source"] = "scenario"
    return defaults.model_copy(update=update) if update else defaults


def _build_verdict(
    kpis: Mapping[str, Optional[float]], covenants: Covenants
) -> Verdict:
    """Derive covenant/return flags and a headline from the run and config.

    Reads the hurdle from the run (``discount_rate_used``); compares the minimum
    DSCR and balloon share to the configured covenants. This is threshold
    comparison on engine outputs — not a recomputation of any finance metric.
    """
    project_irr = _finite_or_none(kpis.get("project_irr"))
    hurdle = _finite_or_none(kpis.get("discount_rate_used"))
    equity_npv = _finite_or_none(kpis.get("equity_npv"))
    equity_irr = _finite_or_none(kpis.get("equity_irr"))
    min_dscr = _finite_or_none(kpis.get("min_dscr"))
    balloon_pct = _finite_or_none(kpis.get("balloon_pct"))

    project_viable = (
        project_irr is not None and hurdle is not None and project_irr >= hurdle
    )
    if equity_npv is not None:
        equity_positive = equity_npv > 0
    elif equity_irr is not None:
        equity_positive = equity_irr > 0
    else:
        equity_positive = False
    # A sculpted DSCR solved to exactly the covenant reads 1.2999999999999998, so compare
    # with the engine's lock-up tolerance; otherwise a case sized to the scenario's 1.30
    # covenant would print as a breach of it (#1668, the same tolerance as #1508).
    dscr_covenant_met = (
        min_dscr is not None
        and min_dscr >= covenants.min_dscr_floor - _DSCR_COVENANT_EPS
    )
    # Honor the engine's authoritative covenant judgment when it published one: the engine
    # evaluates balloon_pct against the SCENARIO's own max_balloon_pct (e.g. 10%), so the
    # report must NOT re-derive "within limit" against its more lenient presentation default
    # (report_defaults 40%) and silently contradict the engine's breach flag (CCCDIR — the
    # report and engine must not be two sources of truth for the same covenant). Fall back to
    # the report-config ceiling only when the engine did not publish a balloon breach flag,
    # and keep balloon_within_limit=None (unevaluated, fail-closed) when both are absent.
    balloon_breach = _strict_balloon_breach_flag(kpis.get("balloon_covenant_breach"))
    if balloon_breach is not None:
        balloon_within_limit: Optional[bool] = not balloon_breach
    elif balloon_pct is not None:
        balloon_within_limit = balloon_pct <= covenants.max_balloon_pct
    else:
        balloon_within_limit = None

    notes: List[str] = []
    if project_irr is not None and hurdle is not None:
        rel = "at or above" if project_viable else "below"
        notes.append(
            f"Project IRR {project_irr * 100:.2f}% is {rel} the "
            f"{hurdle * 100:.2f}% cost of capital."
        )
    elif project_irr is None and "project_irr" in kpis:
        # #1494: present and None is the engine saying "undefined". It is not judged
        # viable, and the note says why rather than leaving the reader to infer it.
        notes.append(
            "Project IRR is undefined: the solver resolved no single rate for the "
            "project cashflows, so it is not compared with the cost of capital."
        )
    if equity_irr is not None:
        # The sign word must reflect the IRR's OWN sign, not the equity-NPV value flag
        # (equity_positive). A positive IRR that is still below the equity hurdle has a
        # negative NPV; labelling it "negative to sponsors" off the NPV flag printed a
        # literally false statement (round-11 fix). A break-even 0.00% is likewise not
        # "negative": gate the negative wording on a strict < 0 and give exactly-0.0 its
        # own honest word (#769 — mirrors the #706 _build_ic_summary <= 0 -> < 0 fix;
        # finance.irr / metrics can emit an exact 0.0). Distinguish all four cases.
        if equity_irr < 0:
            desc = "negative to sponsors"
        elif equity_irr == 0:
            desc = "break-even to sponsors"
        elif not equity_positive:
            desc = "positive but below the equity hurdle"
        else:
            desc = "positive to sponsors"
        notes.append(f"Equity IRR {equity_irr * 100:.2f}% — {desc}.")
    elif "equity_irr" in kpis:
        # #1436: the waterfall ran and no rate solves the equity cashflows.
        notes.append(
            "Equity IRR is undefined — no discount rate solves the equity cashflows."
        )
    if min_dscr is not None:
        rel = "meets" if dscr_covenant_met else "breaches"
        notes.append(
            f"Minimum DSCR {_dscr_against(min_dscr, covenants.min_dscr_floor)}x {rel} the "
            f"{covenants.min_dscr_floor:.2f}x "
            f"{covenants.min_dscr_floor_name} "
            f"({_COVENANT_SOURCE_NOTE[covenants.min_dscr_floor_source]}; "
            f"report-default target {covenants.min_dscr_target:.2f}x)."
        )
    if balloon_pct is not None:
        if balloon_breach is not None:
            # The engine judged it against the scenario's own covenant.
            rel = "is within" if balloon_within_limit else "BREACHES"
            notes.append(
                f"Balloon/bullet share {balloon_pct * 100:.2f}% {rel} the modeled "
                f"refinance-risk covenant."
            )
        else:
            rel = "within" if balloon_within_limit else "exceeds"
            notes.append(
                f"Balloon/bullet share {balloon_pct * 100:.2f}% {rel} the "
                f"{covenants.max_balloon_pct * 100:.0f}% refinance-risk ceiling "
                f"({_COVENANT_SOURCE_NOTE[covenants.max_balloon_pct_source]})."
            )

    # The headline must never contradict the covenant table or active programme
    # HOLDs (#2907): meeting return and hard covenant thresholds (DSCR floor and
    # balloon ceiling) emits a screening-qualified non-reliance headline rather
    # than an unqualified bankability claim.
    covenants_met = dscr_covenant_met and (balloon_within_limit is True)
    returns_ok = project_viable and equity_positive
    if returns_ok and covenants_met:
        headline = (
            "Meets modeled return and covenant thresholds "
            "(screening only; no lender reliance)."
        )
    elif not project_viable and not equity_positive:
        headline = "Value-destructive at the modeled assumptions."
    elif not dscr_covenant_met or balloon_within_limit is False:
        headline = "Not bankable — covenant breach at the modeled assumptions."
    else:
        headline = "Marginal — covenant-sensitive at the modeled assumptions."

    check_no_hold_withdrawal(headline, "verdict")
    return Verdict(
        headline=headline,
        project_viable=project_viable,
        equity_positive=equity_positive,
        dscr_covenant_met=dscr_covenant_met,
        balloon_within_limit=balloon_within_limit,
        notes=notes,
    )


def _build_ic_summary(
    kpis: Mapping[str, Optional[float]],
    verdict: Verdict,
    scenario_config: Optional[Mapping[str, Any]],
    readiness_rows: Sequence[ReadinessRow],
    dscr_threshold_source: CovenantSource = "report_defaults",
    dscr_threshold: Optional[float] = None,
    dscr_threshold_is_lockup: bool = False,
) -> IcSummaryBlock:
    """Project the run's explicit negative signals into the IC red-flag block (#706).

    Pure surfacing, no recomputation: the covenant/return judgments are read from the
    already-built :class:`Verdict` (single source — this honors the engine-published
    ``balloon_covenant_breach`` flag exactly the way :func:`_build_verdict` does, per the
    CCCDIR precedent), the CP-outstanding rollup from the canonical
    :func:`analytics.conditions_precedent.build_cp_report`, and the readiness reds from
    the rows already built for the readiness section (one register pass, one source).

    Every flag is PRESENCE-GATED on the underlying KPI/register: the verdict's booleans
    deliberately read "absent" as "not met" for the headline, but a red-flag section
    must never fabricate a breach from a missing number — an absent KPI raises no flag
    here (the #657 fabricated-breach lesson applied to the report layer).
    """
    flags: List[RedFlag] = []

    min_dscr = _finite_real_or_none(kpis.get("min_dscr"))
    if min_dscr is not None and not verdict.dscr_covenant_met:
        flags.append(
            RedFlag(
                kind="covenant_breach",
                severity="high",
                detail=(
                    f"Minimum DSCR {_dscr_against(min_dscr, dscr_threshold)}x breaches the "
                    f"{dscr_threshold_name(dscr_threshold_source, is_lockup=dscr_threshold_is_lockup)}."
                ),
                source="engine KPI min_dscr vs configured DSCR covenant",
            )
        )

    balloon_pct = _finite_real_or_none(kpis.get("balloon_pct"))
    balloon_breach = _strict_balloon_breach_flag(kpis.get("balloon_covenant_breach"))
    if (
        balloon_breach is not None or balloon_pct is not None
    ) and verdict.balloon_within_limit is False:
        if balloon_breach is not None:
            # The engine judged it against the scenario's own covenant (CCCDIR).
            detail = (
                "Balloon/bullet share BREACHES the modeled refinance-risk covenant"
                + (
                    f" ({balloon_pct * 100:.2f}% of debt)."
                    if balloon_pct is not None
                    else "."
                )
            )
            source = "engine flag balloon_covenant_breach"
        else:
            # balloon_breach is None here, so the outer guard implies balloon_pct
            # is not None; the explicit narrowing is for the type checker.
            assert balloon_pct is not None
            detail = (
                f"Balloon/bullet share {balloon_pct * 100:.2f}% exceeds the "
                "report refinance-risk ceiling."
            )
            source = "engine KPI balloon_pct vs report covenant ceiling"
        flags.append(
            RedFlag(
                kind="covenant_breach", severity="high", detail=detail, source=source
            )
        )

    equity_irr = _finite_real_or_none(kpis.get("equity_irr"))
    equity_npv = _finite_real_or_none(kpis.get("equity_npv"))
    negative_parts: List[str] = []
    # Strict < 0 (matching the NPV part below): a break-even equity IRR of exactly
    # 0.0 — reachable from a genuine break-even waterfall (finance/irr.py returns
    # 0.0) or the metrics 0.0 no-waterfall sentinel — is NOT negative, so the flag
    # must not print "equity IRR 0.00% is negative" (a literal falsehood that could
    # co-render with a Bankable headline).
    if equity_irr is not None and equity_irr < 0:
        negative_parts.append(f"equity IRR {equity_irr * 100:.2f}% is negative")
    if equity_npv is not None and equity_npv < 0:
        negative_parts.append(f"equity NPV {fmt_usd(equity_npv)} is negative")
    if negative_parts:
        flags.append(
            RedFlag(
                kind="negative_equity",
                severity="high",
                detail="Sponsor returns: " + " and ".join(negative_parts) + ".",
                source="engine KPIs equity_irr / equity_npv",
            )
        )

    project_irr = _finite_real_or_none(kpis.get("project_irr"))
    hurdle = _finite_real_or_none(kpis.get("discount_rate_used"))
    if project_irr is not None and hurdle is not None and not verdict.project_viable:
        flags.append(
            RedFlag(
                kind="below_hurdle",
                severity="high",
                detail=(
                    f"Project IRR {project_irr * 100:.2f}% is below the "
                    f"{hurdle * 100:.2f}% cost of capital."
                ),
                source="engine KPIs project_irr vs discount_rate_used",
            )
        )

    cp_outstanding = 0
    cp_by_ws: Dict[str, int] = {}
    if scenario_config is not None:
        # build_cp_report is the tolerant builder, but it still raises on a
        # structurally malformed conditions_precedent.items container. Degrade to
        # "no CP block" on that (like the other best-effort report inputs —
        # tornado/global_sa/evidence are None-on-failure) rather than break the whole
        # report; production configs are validated upstream so this never fires there.
        cp_report: Optional[CpReport]
        try:
            cp_report = build_cp_report(scenario_config)
        except ValueError:
            # ConditionsPrecedentError (malformed items) AND a plain ValueError from a
            # non-bool enforce/require_complete flag both degrade to no CP contribution
            # (matches _build_evidence and _build_cp_checklist) — never crash the report.
            cp_report = None
    else:
        cp_report = None
    if cp_report is not None:
        cp_outstanding = cp_report.n_outstanding
        cp_by_ws = dict(cp_report.by_workstream_outstanding)
        if cp_outstanding > 0:
            per_ws = ", ".join(f"{ws}: {n}" for ws, n in sorted(cp_by_ws.items()))
            flags.append(
                RedFlag(
                    kind="cp_outstanding",
                    severity="medium",
                    detail=(
                        f"{cp_outstanding} condition(s) precedent outstanding "
                        f"({per_ws}) — first drawdown is gated."
                    ),
                    source="conditions_precedent checklist (scenario register)",
                )
            )

    readiness_reds = [r.workstream for r in readiness_rows if r.status == "red"]
    if readiness_reds:
        flags.append(
            RedFlag(
                kind="readiness_red",
                severity="medium",
                detail=(
                    "Development readiness RED in: " + ", ".join(readiness_reds) + "."
                ),
                source="development_readiness register (scenario register)",
            )
        )

    return IcSummaryBlock(
        headline=verdict.headline,
        red_flags=flags,
        cp_outstanding=cp_outstanding,
        cp_outstanding_by_workstream=cp_by_ws,
        readiness_reds=readiness_reds,
    )


#: Wizard assumption label -> (evidence-register key for source/as-of cross-ref, impact note).
#: The impact is the KPI/driver the assumption most directly moves — grounded in the model's
#: sensitivity structure (tariff/resource dominate; capex drives gearing; FX erodes LKR revenue),
#: NOT a live recompute. A ``None`` key means no material assumption maps to the line, so its
#: source/as-of stay blank rather than borrowing an unrelated register entry.
_ASSUMPTION_META: Dict[str, tuple[Optional[str], str]] = {
    "Capacity factor": ("capacity_factor", "Net AEP, hence revenue (P50/P90)"),
    "PPA tariff": ("tariff", "Revenue — the dominant value driver"),
    "PPA term": (None, "Revenue horizon / merchant-tail exposure"),
    "Total CAPEX": ("capex", "Gearing, debt sizing, project IRR"),
    "Annual OPEX": ("opex", "CFADS, hence DSCR"),
    "FX (start)": ("fx", "USD value of LKR-denominated revenue"),
    "Installed capacity": (None, "Scales gross AEP and capex"),
    "Project life": (None, "Operating horizon for NPV / IRR"),
}


def _evidence_lookup(
    scenario_config: Optional[Mapping[str, Any]],
) -> Dict[str, Mapping[str, Any]]:
    """Best-effort ``{material-assumption -> {source, as_of, ...}}`` from the scenario register.

    Returns ``{}`` when no scenario config is supplied or the register is malformed, so the
    assumptions table shows no source/as-of (em-dash) rather than failing the whole report.
    """
    if scenario_config is None:
        return {}
    try:
        report = build_evidence_report(scenario_config)
    except ValueError:
        # EvidenceRegisterError is a ValueError, but build_evidence_report also raises a plain
        # ValueError on a bad min_tier / malformed taxonomy — catch both so a malformed register
        # truly degrades to no source/as-of (em-dash) rather than failing the whole report.
        return {}
    return {
        name: rec for name, rec in report.entries.items() if isinstance(rec, Mapping)
    }


def _assumption_row(
    label: str, display: str, evidence: Mapping[str, Mapping[str, Any]]
) -> AssumptionRow:
    """Build one assumptions-register row, enriched with evidence source/as-of + an impact note.

    Source/as-of come from the scenario's evidence register ONLY where a material assumption maps
    to the line (no fabricated provenance — blank otherwise); the impact is the static,
    model-grounded note for the line.
    """
    key, impact = _ASSUMPTION_META.get(label, (None, ""))
    rec: Mapping[str, Any] = evidence.get(key, {}) if key is not None else {}
    return AssumptionRow(
        label=label,
        display=display,
        source=str(rec.get("source", "")),
        as_of=str(rec.get("as_of", "")),
        impact=impact,
    )


def _build_assumptions(
    inputs: Optional[CaseRequestInputs],
    scenario_config: Optional[Mapping[str, Any]] = None,
) -> List[AssumptionRow]:
    """Render the wizard inputs as an assumptions register (value · source · as-of · impact).

    Source and as-of are cross-referenced from the scenario's evidence register where a material
    assumption maps to the line (no fabricated provenance — blank where none is declared); the
    impact is a static, model-grounded note of the KPI each assumption most directly moves.
    """
    if inputs is None:
        return []
    evidence = _evidence_lookup(scenario_config)
    # capacity_mw / capacity_factor are Optional on the async derive-authoritative path
    # (#1023) — there the physical basis is derived from the turbine layout + p_level and
    # overwritten by the screening seam, so the submitted form value is None. Show a
    # "derived (screening)" placeholder rather than formatting None. Byte-identical when
    # the values are present (the sync wizard always supplies them).
    capacity_display = (
        f"{inputs.capacity_mw:g} MW"
        if inputs.capacity_mw is not None
        else "derived (screening)"
    )
    capacity_factor_display = (
        f"{inputs.capacity_factor * 100:.1f}%"
        if inputs.capacity_factor is not None
        else "derived (screening)"
    )
    rows = [
        _assumption_row("Site", inputs.site_name, evidence),
        _assumption_row("Installed capacity", capacity_display, evidence),
        _assumption_row("Capacity factor", capacity_factor_display, evidence),
        _assumption_row("Project life", f"{inputs.project_life_years} years", evidence),
        _assumption_row(
            "PPA tariff",
            (
                f"LKR {inputs.ppa_price_lkr_per_kwh:g}/kWh"
                if inputs.ppa_price_lkr_per_kwh is not None
                else "no energy tariff in this scenario"
            ),
            evidence,
        ),
        _assumption_row(
            "PPA term",
            (
                f"{inputs.ppa_term_years} years"
                if inputs.ppa_term_years is not None
                else "not stated in the scenario"
            ),
            evidence,
        ),
        _assumption_row("Total CAPEX", f"${inputs.capex_total_usd:,.0f}", evidence),
        _assumption_row("Annual OPEX", f"${inputs.opex_annual_usd:,.0f}", evidence),
        _assumption_row(
            "FX (start)", f"LKR {inputs.fx_start_lkr_per_usd:g}/USD", evidence
        ),
    ]
    if inputs.location is not None:
        rows.insert(1, _assumption_row("Location", inputs.location, evidence))
    return rows


def _coerce_finite_number(value: Any, *, positive: bool = False) -> Optional[float]:
    """Return a finite non-Boolean float, optionally requiring strict positivity."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or (positive and number <= 0):
        return None
    return number


def _fx_path_mitigation(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    fallback: str,
) -> str:
    """Describe FX inputs only when the supplied scenario matches the run manifest.

    The manifest's config hash is the control boundary: without exact identity, the
    report withholds values instead of attaching a methodology to the wrong run.
    """
    if scenario_config is None or not isinstance(run_manifest, Mapping):
        return fallback

    manifest_hash = run_manifest.get("config_sha256")
    if not isinstance(manifest_hash, str) or not manifest_hash:
        return fallback
    if config_sha256(scenario_config) != manifest_hash:
        return (
            "FX methodology withheld: the supplied scenario configuration does not match "
            "the run manifest config_sha256. Do not rely on an FX source or numerical method "
            "until the report is regenerated from the manifest-bound scenario."
        )

    fx = scenario_config.get("fx")
    if not isinstance(fx, Mapping):
        return (
            "The manifest-bound scenario does not contain a structured FX configuration. "
            "No FX source or numerical method is asserted in this report."
        )
    if fx.get("enabled") is False:
        return (
            "The manifest-bound scenario explicitly disables the FX path. No FX source or "
            "numerical method is asserted in this report."
        )

    rates_raw = fx.get("rates")
    rates: Mapping[str, Any] = rates_raw if isinstance(rates_raw, Mapping) else {}
    source_raw = fx.get("source")
    source: Mapping[str, Any] = source_raw if isinstance(source_raw, Mapping) else {}
    spot = next(
        (
            candidate
            for candidate in (
                _coerce_finite_number(fx.get("start_lkr_per_usd"), positive=True),
                _coerce_finite_number(rates.get("lkr_per_usd"), positive=True),
                _coerce_finite_number(source.get("pinned_rate"), positive=True),
            )
            if candidate is not None
        ),
        None,
    )
    annual_drift = _coerce_finite_number(fx.get("annual_depr"))
    mode = str(fx.get("mode") or "unspecified").strip().lower()
    base_currency = str(fx.get("base_currency") or "USD").strip().upper()
    quote_currency = str(fx.get("quote_currency") or "LKR").strip().upper()

    details: List[str] = []
    if spot is not None:
        details.append(
            f"a starting rate of {spot:,.2f} {quote_currency} per {base_currency}"
        )
    if annual_drift is not None:
        if annual_drift > 0:
            drift_label = (
                f"{annual_drift * 100:.2f}% annual {quote_currency} depreciation"
            )
        elif annual_drift < 0:
            drift_label = (
                f"{abs(annual_drift) * 100:.2f}% annual {quote_currency} appreciation"
            )
        else:
            drift_label = "0.00% annual FX drift"
        details.append(drift_label)
    if not details:
        return (
            "The manifest-bound scenario declares an FX block but no finite starting rate "
            "or annual drift. No numerical FX methodology is asserted in this report."
        )

    mode_text = (
        "a deterministic FX path" if mode == "deterministic" else f"FX mode {mode!r}"
    )
    qualifiers: List[str] = []
    source_mode = source.get("mode")
    if isinstance(source_mode, str) and source_mode.strip():
        qualifiers.append(f"source mode {source_mode.strip()}")
    pinned_as_of = source.get("pinned_as_of")
    if isinstance(pinned_as_of, str) and pinned_as_of.strip():
        qualifiers.append(f"pinned as of {pinned_as_of.strip()}")
    qualifier_text = f" ({'; '.join(qualifiers)})" if qualifiers else ""

    return (
        f"Manifest-bound resolved inputs use {mode_text} with {' and '.join(details)}"
        f"{qualifier_text}. See the FX evidence-register row for source provenance. Debt "
        "sizing uses resolved FX-converted CFADS and the modeled DSCR constraints, and the "
        "resulting equity IRR is disclosed to sponsors rather than masked."
    )


def _manifest_binding_state(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
) -> str:
    """Return 'matched', 'mismatch', or 'unbound' for scenario-vs-manifest identity (#2028)."""
    if scenario_config is None:
        return "unbound"
    if not isinstance(run_manifest, Mapping):
        return "unbound"
    manifest_hash = run_manifest.get("config_sha256")
    if not isinstance(manifest_hash, str) or not manifest_hash:
        return "unbound"
    return "matched" if config_sha256(scenario_config) == manifest_hash else "mismatch"


def _evidence_entry_text(
    scenario_config: Mapping[str, Any], keys: Sequence[str]
) -> str:
    """Concatenate declared evidence-register source/note text for matching keys."""
    evidence = _evidence_lookup(scenario_config)
    parts: List[str] = []
    for key in keys:
        rec = evidence.get(key)
        if isinstance(rec, Mapping):
            tier_val = rec.get("tier")
            if isinstance(tier_val, str) and tier_val.strip().lower() == "placeholder":
                continue
            for field in ("source", "note", "as_of", "tier"):
                val = rec.get(field)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
    return " ".join(parts)


def _extract_weibull_params(
    scenario_config: Mapping[str, Any],
) -> tuple[Optional[float], Optional[float]]:
    """Return finite (weibull_a, weibull_k) declared by the scenario, else (None, None)."""
    for section_key in ("wind_resource", "resource"):
        block = scenario_config.get(section_key)
        if not isinstance(block, Mapping):
            continue
        a = _coerce_finite_number(block.get("weibull_a"), positive=True)
        k = _coerce_finite_number(block.get("weibull_k"), positive=True)
        if a is not None and k is not None:
            return a, k
    return None, None


def _scenario_has_era5_weibull_evidence(scenario_config: Mapping[str, Any]) -> bool:
    """True only when the scenario declares Weibull parameters or ERA5/Weibull evidence."""
    a, k = _extract_weibull_params(scenario_config)
    if a is not None and k is not None:
        return True
    ev_text = _evidence_entry_text(
        scenario_config, ("capacity_factor", "aep", "wind_resource", "resource")
    ).lower()
    return "era5" in ev_text or "weibull" in ev_text


def _classify_amortization_mode(raw: Any) -> Optional[bool]:
    mode = str(raw or "").strip().lower()
    if not mode:
        return None
    if mode in {"sculpted", "auto"} or "sculpt" in mode:
        return True
    if any(tok in mode for tok in ("annuity", "level", "fixed", "bullet")):
        return False
    return None


def _scenario_is_sculpted_debt(
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]],
) -> Optional[bool]:
    """Return True for DSCR-sculpted debt, False for annuity/fixed, None if unknown."""
    if isinstance(debt_result, Mapping):
        for key in ("amortization_style", "amortization_type", "debt_mode"):
            classified = _classify_amortization_mode(debt_result.get(key))
            if classified is not None:
                return classified
    if not isinstance(scenario_config, Mapping):
        return None
    for section_name in ("Financing_Terms", "financing", "debt"):
        ft = _lookup_key_as_engine(scenario_config, section_name)
        if not isinstance(ft, Mapping):
            continue
        for key in (
            "amortization_style",
            "amortization_type",
            "repayment_type",
            "debt_mode",
        ):
            classified = _classify_amortization_mode(ft.get(key))
            if classified is not None:
                return classified
        if ft.get("dscr_sculpting") is True:
            return True
    return None


def _resource_basis_mitigation(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]],
    fallback: str,
) -> str:
    state = _manifest_binding_state(scenario_config, run_manifest)
    if state == "mismatch":
        return (
            "Resource methodology withheld: the supplied scenario configuration does not "
            "match the run manifest config_sha256."
        )
    if state != "matched" or scenario_config is None:
        return fallback
    if _scenario_has_era5_weibull_evidence(scenario_config):
        sculpted = _scenario_is_sculpted_debt(scenario_config, debt_result)
        debt_clause = (
            "debt sculpted with DSCR headroom; "
            if sculpted is True
            else "debt sized under the scenario's configured repayment terms; "
        )
        return (
            "Modelled/indicative AEP from an evidenced ERA5/Weibull resource chain with "
            f"source provenance; {debt_clause}P90 sensitivity reported where configured. "
            "A bankable yield requires an on-site measurement campaign (>=12 months, "
            "met mast or IEC-accepted LiDAR/SoDAR) long-term-adjusted via MCP before "
            "financial close."
        )
    return (
        "Energy yield rests on declared/assumed scenario generation inputs with no "
        "on-site measurement campaign or ERA5/Weibull resource study evidenced in this "
        "scenario. Treat yield-driven outputs as screening-grade until site-measured "
        "resource evidence is supplied."
    )


_NEGATIVE_CURTAILMENT_RE = re.compile(
    r"\b(?:no|without)\s+(?:contractual\s+)?(?:deemed[- ]energy|curtailment)\b"
    r"|\bnot\s+subject\s+to\s+curtailment\b"
)


def _curtailment_terms_mitigation(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    fallback: str,
) -> str:
    state = _manifest_binding_state(scenario_config, run_manifest)
    if state == "mismatch":
        return (
            "Curtailment terms withheld: the supplied scenario configuration does not "
            "match the run manifest config_sha256."
        )
    if state != "matched" or scenario_config is None:
        return fallback
    ev_text = _evidence_entry_text(
        scenario_config, ("tariff", "ppa", "offtake", "curtailment")
    )
    ev_lower = ev_text.lower()
    if (
        "deemed" in ev_lower or "curtailment" in ev_lower
    ) and not _NEGATIVE_CURTAILMENT_RE.search(ev_lower):
        return f"Contractual curtailment treatment evidenced in scenario register ({ev_text})."
    return (
        "No contractual deemed-energy or curtailment compensation entitlement is "
        "evidenced in this scenario; economic curtailment risk remains unmitigated "
        "until executed offtake terms are supplied."
    )


def _epc_contract_mitigation(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    fallback: str,
) -> str:
    state = _manifest_binding_state(scenario_config, run_manifest)
    if state == "mismatch":
        return (
            "EPC contract basis withheld: the supplied scenario configuration does not "
            "match the run manifest config_sha256."
        )
    if state != "matched" or scenario_config is None:
        return fallback
    capex = scenario_config.get("capex")
    estimate_class = capex.get("estimate_class") if isinstance(capex, Mapping) else None
    ev_text = _evidence_entry_text(scenario_config, ("capex", "epc"))
    parts: List[str] = []
    if ev_text:
        parts.append(f"Evidenced CAPEX/EPC basis: {ev_text}.")
    if (isinstance(estimate_class, int) and not isinstance(estimate_class, bool)) or (
        isinstance(estimate_class, str) and bool(estimate_class.strip())
    ):
        formatted_class = (
            estimate_class.strip()
            if isinstance(estimate_class, str)
            else estimate_class
        )
        parts.append(f"Declared AACE estimate class: Class {formatted_class}.")
    if parts:
        return " ".join(parts)
    return (
        "No EPC contract wrap, contractor pricing basis, or AACE estimate class is "
        "evidenced in this scenario; construction cost and schedule assumptions remain "
        "indicative until backed by signed EPC documentation."
    )


def _tax_regime_mitigation(
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    fallback: str,
) -> str:
    state = _manifest_binding_state(scenario_config, run_manifest)
    if state == "mismatch":
        return (
            "Tax-regime provenance withheld: the supplied scenario configuration does not "
            "match the run manifest config_sha256."
        )
    if state != "matched" or scenario_config is None:
        return fallback
    ev_text = _evidence_entry_text(scenario_config, ("tax", "corporate_tax"))
    if ev_text:
        return f"Evidenced tax/regulatory basis: {ev_text}."
    return (
        "Tax calculations reflect the scenario's configured tax parameters only; no "
        "jurisdiction-specific statutory tax regime or tax-holiday reliance is evidenced "
        "in this scenario."
    )


def _build_methodology_summary(
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
) -> str:
    """Build an evidence-bound methodology paragraph matching the actual run (#2028)."""
    state = _manifest_binding_state(scenario_config, run_manifest)
    if state == "mismatch":
        return (
            "Methodology summary withheld: the supplied scenario configuration does not "
            "match the run manifest config_sha256. Do not rely on resource or financing "
            "methodology descriptions until regenerated from the manifest-bound scenario."
        )
    if state != "matched" or scenario_config is None:
        return (
            "Figures are produced by the DutchBay v14 project-finance engine from the "
            "run's configured generation, cash-flow, debt, and tax inputs. All values in "
            "this report are engine outputs presented unchanged; the cost of capital shown "
            "is the run's own resolved project discount rate."
        )
    if _scenario_has_era5_weibull_evidence(scenario_config):
        resource_desc = "an evidenced ERA5/Weibull wind-resource chain"
    else:
        techs = discover_generation_technologies(scenario_config)
        if len(techs) >= 2:
            resource_desc = "configured multi-technology generation inputs"
        else:
            resource_desc = "configured declared capacity-factor / generation inputs"

    sculpted = _scenario_is_sculpted_debt(scenario_config, debt_result)
    if sculpted is True:
        debt_desc = "DSCR-sculpted debt"
    elif sculpted is False:
        debt_desc = "configured annuity / scheduled debt"
    else:
        debt_desc = "configured project debt"

    return (
        f"Figures are produced by the DutchBay v14 project-finance engine: {resource_desc} "
        f"feeding a CFADS waterfall with {debt_desc}, TLCF tax, and IRR/NPV/LLCR/PLCR "
        "metrics. All values in this report are engine outputs presented unchanged; the "
        "cost of capital shown is the run's own resolved project discount rate."
    )


def _build_risk_register(
    risks: List[RiskItem],
    scenario_config: Optional[Mapping[str, Any]],
    run_manifest: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]] = None,
) -> List[RiskRow]:
    """Project risks, resolving only explicitly controlled dynamic methodologies (#2028)."""
    rows: List[RiskRow] = []
    for risk in risks:
        mitigation = risk.mitigation
        if risk.methodology_key == "fx_path":
            mitigation = _fx_path_mitigation(
                scenario_config, run_manifest, risk.mitigation
            )
        elif risk.methodology_key == "resource_basis":
            mitigation = _resource_basis_mitigation(
                scenario_config, run_manifest, debt_result, risk.mitigation
            )
        elif risk.methodology_key == "curtailment_terms":
            mitigation = _curtailment_terms_mitigation(
                scenario_config, run_manifest, risk.mitigation
            )
        elif risk.methodology_key == "epc_contract":
            mitigation = _epc_contract_mitigation(
                scenario_config, run_manifest, risk.mitigation
            )
        elif risk.methodology_key == "tax_regime":
            mitigation = _tax_regime_mitigation(
                scenario_config, run_manifest, risk.mitigation
            )
        rows.append(
            RiskRow(
                category=risk.category,
                risk=risk.risk,
                mitigation=mitigation,
                severity=risk.severity,
                climate_risk_category=risk.climate_risk_category,
            )
        )
    return rows


def _build_model_limitations(
    limits: List[LimitationItem],
    scenario_config: Optional[Mapping[str, Any]] = None,
    run_manifest: Optional[Mapping[str, Any]] = None,
) -> List[LimitationRow]:
    """Project config-authored model limitations, binding resource caveats to scenario evidence (#2028)."""
    state = _manifest_binding_state(scenario_config, run_manifest)
    rows: List[LimitationRow] = []
    for lim in limits:
        detail = lim.detail
        if lim.topic == "Wind resource measurement basis (screening-grade)":
            if state == "mismatch":
                detail = (
                    "Resource measurement basis withheld: the supplied scenario configuration "
                    "does not match the run manifest config_sha256."
                )
            elif state == "matched" and scenario_config is not None:
                a, k = _extract_weibull_params(scenario_config)
                if a is not None and k is not None:
                    detail = (
                        f"The scenario declares Weibull parameters (A={a:g} / k={k:g}) "
                        "without verified on-site met-mast or IEC-accepted LiDAR/SoDAR "
                        "MCP long-term adjustment under MEASNET v3.1 and "
                        "IEC 61400-15-1:2025. Treat AEP-driven outputs as screening-grade "
                        "until an on-site campaign is commissioned and wired through MCP."
                    )
                elif _scenario_has_era5_weibull_evidence(scenario_config):
                    detail = (
                        "The scenario evidences screening-grade ERA5/Weibull resource "
                        "inputs without on-site met-mast or IEC-accepted LiDAR/SoDAR "
                        "MCP long-term adjustment under MEASNET v3.1 and "
                        "IEC 61400-15-1:2025. Treat AEP-driven outputs as pre-measurement "
                        "until an on-site campaign is commissioned and wired through MCP."
                    )
                else:
                    detail = (
                        "Energy production uses declared/assumed capacity-factor inputs "
                        "with no on-site measurement campaign or ERA5/Weibull resource "
                        "study evidenced in this scenario. Under MEASNET v3.1 and "
                        "IEC 61400-15-1:2025, bankable yield requires >=12 concurrent "
                        "months of on-site measurement long-term-adjusted via MCP."
                    )
        rows.append(LimitationRow(topic=lim.topic, detail=detail))
    return rows


def _build_readiness(
    scenario_config: Optional[Mapping[str, Any]],
) -> tuple[List[ReadinessRow], Optional[str]]:
    """Project a scenario's development-readiness register into rows + an overall RAG.

    Reads the register from the SCENARIO config (where the per-workstream R/A/G statuses
    live) via the canonical :func:`analytics.development_readiness.build_readiness_report`.
    Returns ([], None) when no scenario config is supplied or none is declared — so existing
    callers (which pass no scenario config) render no readiness section. Pure presentation.
    """
    if scenario_config is None:
        return [], None
    report = build_readiness_report(scenario_config)
    rows = [
        ReadinessRow(workstream=i.workstream, status=i.status, note=i.note)
        for i in report.items
    ]
    return rows, report.overall_status


def _build_lender_terms(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[LenderTermsBlock]:
    """Any scenario's loan and power purchase terms; None without ``Financing_Terms``."""
    if scenario_config is None or not scenario_config.get("Financing_Terms"):
        return None
    from analytics.lender_terms import lender_term_rows, report_notes

    used: List[LenderTermEvidenceRow] = []
    recorded: List[LenderTermEvidenceRow] = []
    placeholders = 0
    for row in lender_term_rows(scenario_config):
        unit = "" if row.unit in ("text", "choice", "true or false") else f" {row.unit}"
        placeholders += row.is_placeholder
        value = "-" if row.value is None else f"{row.value}{unit}"
        if row.tested is not None:
            value += f" (tested from {row.tested[0]:g} to {row.tested[1]:g})"
        (used if row.used else recorded).append(
            LenderTermEvidenceRow(
                label=row.label,
                value=value,
                in_use=row.in_use,
                evidence=row.evidence,
                is_placeholder=row.is_placeholder,
            )
        )
    return LenderTermsBlock(
        used=used,
        recorded=recorded,
        n_placeholders=placeholders,
        notes=list(report_notes(scenario_config)),
    )


def _build_cp_checklist(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[CpChecklistBlock]:
    """Project the conditions-precedent checklist into a report block (#708).

    Reads the declared CP items via the canonical
    :func:`analytics.conditions_precedent.build_cp_report` and renders the full checklist
    (each item's satisfied/waived/pending status) plus the outstanding rollup. Returns
    ``None`` when no scenario config is supplied, none is declared, or the checklist is
    structurally malformed — the section is then omitted. Pure presentation; the IC red-flag
    block (#706) surfaces only the outstanding COUNT, this is the full line-item table.
    """
    if scenario_config is None:
        return None
    try:
        report = build_cp_report(scenario_config)
    except ValueError:
        # ConditionsPrecedentError (malformed items container) AND a plain ValueError from
        # a non-bool enforce/require_complete flag both degrade to no section, matching the
        # sibling _build_evidence — the report never crashes on a malformed CP block.
        return None
    # Render when the scenario declared a checklist — valid items OR flagged declarations
    # (an off-scale/typo'd status is dropped from `items` but must still surface, never
    # vanish). A scenario that authored no CP block has neither, so it gets no section
    # (committed lender reports unchanged); `missing` alone can't signal "declared".
    if not report.items and not report.findings:
        return None
    # Declared conditions the register flagged (unknown item, off-scale status, missing
    # status) — NOT the `incomplete` findings, which are the already-listed missing items.
    flagged = sorted({f.item for f in report.findings if f.kind != "incomplete"})
    return CpChecklistBlock(
        rows=[
            CpItemRow(
                name=i.name,
                workstream=i.workstream,
                status=i.status,
                note=i.note,
                waived_reason=i.waived_reason,
            )
            for i in report.items
        ],
        n_outstanding=report.n_outstanding,
        n_satisfied=report.n_satisfied,
        n_waived=report.n_waived,
        missing=list(report.missing),
        flagged=flagged,
        is_clean=report.is_clean,
        all_satisfied=report.all_satisfied,
    )


def _build_feasibility_sections(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[FeasibilitySectionsBlock]:
    """Project the feasibility-report section coverage into a report block (#708 / #705).

    Reads the declared section coverage via the canonical
    :func:`analytics.feasibility_sections.build_feasibility_report` (the 20-section skeleton)
    and renders the declared sections in report order plus the complete/draft/not-applicable
    counts and the missing set. Returns ``None`` when no scenario config is supplied, none is
    declared, or the declaration is structurally malformed — the section is then omitted.
    Pure presentation.
    """
    if scenario_config is None:
        return None
    try:
        report = build_feasibility_report(scenario_config)
    except ValueError:
        # FeasibilitySectionsError (malformed sections container) AND a plain ValueError from
        # a non-bool enforce/require_complete flag both degrade to no section (as _build_evidence).
        return None
    # Render when the scenario declared sections — valid OR flagged (a dropped off-scale
    # status must still surface). No declaration at all -> no section.
    if not report.sections and not report.findings:
        return None
    flagged = sorted({f.section for f in report.findings if f.kind != "incomplete"})
    return FeasibilitySectionsBlock(
        rows=[
            FeasibilitySectionRow(
                name=s.name, title=s.title, group=s.group, status=s.status
            )
            for s in report.sections
        ],
        n_complete=report.n_complete,
        n_draft=report.n_draft,
        n_not_applicable=report.n_not_applicable,
        missing=list(report.missing),
        flagged=flagged,
        # covered (canonical-declared) + missing (canonical-not-declared) = the full fixed
        # skeleton, INCLUDING a declared item dropped for a bad status — so "of N" is never
        # understated (report.sections would drop it and show 19 of a 20-section skeleton).
        total=len(report.covered) + len(report.missing),
        is_clean=report.is_clean,
        all_complete=report.all_complete,
    )


def _build_evidence(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[EvidenceBlock]:
    """Project a scenario's assumption-evidence register into a report block (#435).

    Reads ``evidence_register.entries`` (assumption → source/as-of/tier) via the canonical
    :func:`analytics.evidence_register.build_evidence_report`, and reports how many of the
    material assumptions carry declared evidence (the ``missing`` set is the lender gap).
    Returns ``None`` when no scenario config is supplied (legacy callers) or the register
    is structurally malformed — the section is then omitted. Pure presentation.
    """
    if scenario_config is None:
        return None
    try:
        report = build_evidence_report(scenario_config)
    except ValueError:
        # As in _evidence_lookup: a malformed register (incl. a bad min_tier / taxonomy that
        # raises a plain ValueError, not just EvidenceRegisterError) degrades to no section.
        return None
    rows = [
        EvidenceRow(
            assumption=name,
            source=str(rec.get("source", "")),
            as_of=str(rec.get("as_of", "")),
            tier=str(rec.get("tier", "")),
            note=str(rec.get("note", "")),
        )
        for name, rec in report.entries.items()
        if isinstance(rec, Mapping)
    ]
    covered = len(report.covered)
    return EvidenceBlock(
        rows=rows,
        missing=list(report.missing),
        covered=covered,
        total=covered + len(report.missing),
    )


def _build_evidence_score(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[EvidenceScoreBlock]:
    """Project the bankability evidence-completeness score into a report block (#707).

    Reads the score via the canonical :func:`analytics.evidence_score.build_evidence_score`
    (config-weighted tier strength over the evidence-register coverage). Returns ``None``
    when no scenario config is supplied (legacy callers) or the register/weights config is
    malformed — the section is then omitted, exactly like :func:`_build_evidence`. Pure
    presentation; recomputes no finance metric.
    """
    if scenario_config is None:
        return None
    try:
        score = build_evidence_score(scenario_config)
    except ValueError:
        # A malformed register or a drifted evidence_score.yaml raises a plain ValueError;
        # degrade to no section rather than break the report (mirrors _build_evidence).
        return None
    return EvidenceScoreBlock(
        score=score.score,
        band=score.band,
        covered=score.n_covered,
        total=score.n_total,
        missing=list(score.missing),
        coverage_pct=round(100.0 * score.coverage_fraction, 2),
        mean_covered_strength=score.mean_covered_strength,
        rows=[
            EvidenceScoreRow(
                assumption=a.assumption,
                tier=a.tier,
                strength=a.strength,
                covered=a.covered,
            )
            for a in score.assumptions
        ],
    )


def _build_finance_blocks(
    case_result: CaseResult,
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]],
) -> Optional[FinanceReportBlocks]:
    """Serialise the quantitative finance blocks for the report, or None (RPT-1).

    Returns None when either the scenario config or the debt result is absent — the
    legacy KPI-only report path passes neither, so those sections stay unrendered
    rather than showing empty tables.
    """
    if scenario_config is None or debt_result is None:
        return None
    return extract_finance_report_blocks(scenario_config, debt_result, case_result.kpis)


def _build_capital_risk(
    capital_risk: Optional[CapitalRiskReport],
) -> Optional[CapitalRiskBlock]:
    """Project a pre-computed capital-risk report into a report block (#776 / #657).

    Read-only projection of :class:`analytics.capital_risk_layer_v14.CapitalRiskReport`: the
    covenant-breach probabilities + floors, the probability-below-hurdle, the per-metric
    VaR/CVaR for the four return metrics, and the NPV-distribution chart path. The Monte-Carlo
    that produces the report is heavy, so it is run OUT-OF-BAND and passed in (like the
    tornado / global-SA blocks); ``None`` (the default) omits the section. Pure presentation —
    recomputes no risk number, only reshapes the report's own values for the template.
    """
    if capital_risk is None:
        return None
    cb = capital_risk.tail_report.covenant_breaches
    thresholds = cb.thresholds
    # Per-IRR-metric trial coverage (#1763); every other metric covers every trial.
    coverage = capital_risk.irr_coverage
    metrics = [
        CapitalRiskMetricRow(
            metric=summary.metric_name,
            # IRR metrics are ratios (shown as %), NPV metrics are USD — so the template
            # never renders a dollar VaR and an IRR VaR in one unit-less column.
            unit="usd" if "npv" in summary.metric_name else "pct",
            mean=summary.mean,
            var=summary.var_cvar.var,
            cvar=summary.var_cvar.cvar,
            var_label=summary.var_cvar.var_label,
            cvar_label=summary.var_cvar.cvar_label,
            var_population_count=summary.var_cvar.population_count,
            cvar_tail_count=summary.var_cvar.tail_count,
            cvar_tail_rule=summary.var_cvar.tail_rule,
            defined_count=int(
                coverage.get(summary.metric_name, {}).get(
                    "defined_count", capital_risk.n_trials
                )
            ),
            total_count=capital_risk.n_trials,
            coverage_note=coverage.get(summary.metric_name, {}).get("note"),
        )
        for summary in (
            capital_risk.tail_report.equity_irr,
            capital_risk.tail_report.project_irr,
            capital_risk.tail_report.equity_npv,
            capital_risk.tail_report.project_npv,
        )
    ]
    png_path = Path(str(capital_risk.npv_distribution_png))
    img = _png_data_uri(png_path)
    return CapitalRiskBlock(
        scenario=capital_risk.scenario,
        model_version=capital_risk.model_version,
        method=capital_risk.method,
        n_trials=capital_risk.n_trials,
        dscr_breach_probability=cb.dscr_breach_probability,
        llcr_breach_probability=cb.llcr_breach_probability,
        plcr_breach_probability=cb.plcr_breach_probability,
        dscr_floor=float(thresholds.get("min_dscr", 0.0)),
        llcr_floor=float(thresholds.get("min_llcr", 0.0)),
        plcr_floor=float(thresholds.get("min_plcr", 0.0)),
        probability_below_hurdle=capital_risk.tail_report.probability_below_hurdle,
        target_equity_irr=capital_risk.tail_report.target_equity_irr,
        metrics=metrics,
        irr_coverage_notes=[
            str(facts["note"]) for facts in coverage.values() if facts.get("note")
        ],
        hurdle_defined_count=(
            int(coverage["equity_irr"]["defined_count"])
            if "equity_irr" in coverage
            else capital_risk.n_trials
        ),
        engine_population_disclosure=capital_risk.engine_population_disclosure,
        cohort_content_id=capital_risk.cohort_content_id,
        npv_distribution_filename=png_path.name,
        npv_distribution_img=img,
    )


def _finite_or_none(value: Any) -> Optional[float]:
    """Map a None, boolean, or non-finite (NaN / inf) value to ``None`` so templates never render NaN.

    A failed interaction cell must never be zero-filled or silently substituted (#657): ``None``
    surfaces as an em-dash and is separately counted in the block's ``n_failed_cells`` disclosure.
    """
    return _finite_real_or_none(value)


def _build_interaction_grid(
    interaction_grid: Optional[TwoFactorInteractionGrid],
) -> Optional[InteractionGridBlock]:
    """Project a pre-computed two-factor interaction grid into a report block (#739 slice-2).

    Read-only, heatmap-ready projection of
    :class:`analytics.contracts_v14.TwoFactorInteractionGrid`: each cell carries the raw metric,
    the interaction (deviation from one-way additivity, in the metric's units), and a signed
    heatmap intensity (interaction normalised by ``max_abs_interaction``, in ``[-1, 1]``). The
    N×M grid is heavy (each cell is a full pipeline evaluation), so it is computed OUT-OF-BAND
    and passed in (like the tornado / capital-risk blocks); ``None`` (the default) omits the
    section. Pure presentation — recomputes no metric, only reshapes the grid's own values and
    surfaces its honesty metadata (failed cells, base mismatch, unresolved drivers) as first-class
    fields the template always discloses (#657).
    """
    if interaction_grid is None:
        return None
    grid = interaction_grid
    meta = grid.metadata
    max_abs = _finite_or_none(grid.max_abs_interaction)
    base_metric = _finite_or_none(grid.base_metric)
    # A ratio/return metric (IRR) renders as a percentage; an NPV metric renders as USD. Same
    # unit convention as CapitalRiskMetricRow so the template never mixes a dollar and a ratio.
    is_ratio = "npv" not in grid.metric_name.lower()

    rows: List[InteractionGridRow] = []
    for i, row_label in enumerate(grid.a_labels):
        cells: List[InteractionGridCell] = []
        for j in range(len(grid.b_labels)):
            raw = _finite_or_none(grid.values[i][j])
            inter = _finite_or_none(grid.interaction[i][j])
            # Signed heatmap shade in [-1, 1]; None (neutral) for a failed cell or a flat/NaN grid.
            if inter is None or max_abs is None or max_abs <= 0.0:
                intensity: Optional[float] = None
            else:
                ratio = inter / max_abs
                intensity = max(-1.0, min(1.0, ratio)) if math.isfinite(ratio) else None
            cells.append(
                InteractionGridCell(value=raw, interaction=inter, intensity=intensity)
            )
        rows.append(InteractionGridRow(label=row_label, cells=cells))

    raw_base_mismatch = meta.get("base_mismatch", False)
    base_mismatch = (
        _require_strict_bool(
            raw_base_mismatch, field_name="interaction_grid.metadata.base_mismatch"
        )
        if raw_base_mismatch is not None
        else False
    )

    return InteractionGridBlock(
        metric_name=grid.metric_name,
        param_a_name=grid.param_a_name,
        param_b_name=grid.param_b_name,
        param_a_label=str(meta.get("param_a_label", grid.param_a_name)),
        param_b_label=str(meta.get("param_b_label", grid.param_b_name)),
        b_labels=list(grid.b_labels),
        rows=rows,
        base_metric=base_metric,
        max_abs_interaction=max_abs,
        is_ratio_metric=is_ratio,
        n_failed_cells=_require_strict_int(
            meta.get("n_failed_cells", 0),
            field_name="interaction_grid.metadata.n_failed_cells",
        ),
        base_mismatch=base_mismatch,
        unresolved_drivers=list(meta.get("unresolved_drivers", []) or []),
        n_evaluations=_require_strict_int(
            meta.get("n_evaluations", 0),
            field_name="interaction_grid.metadata.n_evaluations",
        ),
        base_config_path=str(meta.get("base_config_path", "<unknown>")),
        ranges_note=meta.get("ranges_note"),
    )


#: The six lender headline KPIs projected into each comparison column (#745). Ordered as the
#: template renders them; each is read from the kpis-dict by key and rendered em-dash when absent
#: (the mapper never fabricates a metric it was not handed).
_TECH_COMPARISON_KPI_KEYS = (
    "project_irr",
    "equity_irr",
    "min_dscr",
    "project_npv",
    "total_cfads_usd",
    "gearing",
)

#: A balloon at or below this (USD) is treated as none left at maturity in the comparison.
#: It is the debt engine's own threshold for a balance it treats as repaid
#: (``finance.debt_v14._BALLOON_TOL``), so the two agree. It is restated here rather than
#: imported so the report layer takes no import on the finance package; a test pins the two
#: equal, so neither can move alone.
_TECH_COMPARISON_BALLOON_TOL_USD = 1.0


def _build_tech_comparison(
    cases: Sequence[tuple[str, Mapping[str, Any]]],
) -> Optional[TechComparisonBlock]:
    """Project (label, kpis-dict) pairs into the cross-technology comparison block (#745 slice-1).

    PURE projection — no finance recomputation. Each pair is one canonically-run config: the label
    and its already-computed headline KPIs (produced upstream by ``run_v14_pipeline`` per config).
    The mapper only reshapes those published numbers into one :class:`TechComparisonRow` per case,
    reading each of the six headline keys from the kpis-dict; a key absent from a run renders
    em-dash (``gearing`` is not a top-level pipeline KPI, so it is em-dash unless a caller injected
    it), and no metric is ever recomputed or fabricated here. A caller may also inject the run's
    published ``balloon_treatment`` (a string) and ``balloon_at_maturity_usd`` (#1493), so each
    column states how its run resolves a balloon; absent, the row carries ``None``.

    Returns ``None`` for an empty ``cases`` sequence — the section is then omitted (default-off,
    byte-identical). The emitter enforces the config-required, non-empty scenario list fail-loud
    (CESSPIT); this pure mapper stays tolerant so a legacy caller that supplies nothing simply omits
    the section rather than crashing (mirrors the sibling ``None``-omit mappers).
    """
    if not cases:
        return None
    rows: List[TechComparisonRow] = []
    for label, kpis in cases:
        values: Dict[str, Optional[float]] = {}
        for key in _TECH_COMPARISON_KPI_KEYS + ("balloon_at_maturity_usd",):
            raw = kpis.get(key)
            values[key] = (
                _finite_or_none(float(raw))
                if isinstance(raw, (int, float)) and not isinstance(raw, bool)
                else None
            )
        treatment = kpis.get("balloon_treatment")
        rows.append(
            TechComparisonRow(
                label=str(label),
                balloon_treatment=(
                    str(treatment) if isinstance(treatment, str) and treatment else None
                ),
                **values,
            )
        )
    return TechComparisonBlock(rows=rows)


def _png_data_uri(path: Path) -> Optional[str]:
    """A base64 ``data:image/png`` URI for an existing PNG (self-contained embed), else None.

    Embedding the chart keeps the lender report self-contained and avoids leaking the
    server's absolute filesystem path into the document (MRM). Returns None when the file is
    absent (e.g. matplotlib degraded, no chart written) or unreadable — the section then
    renders without an image rather than a broken reference.
    """
    try:
        if not path.is_file():
            return None
        import base64

        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    except OSError:
        return None


def _build_multi_tech(
    case_result: CaseResult,
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[MultiTechBlock]:
    """Project a hybrid's per-technology production/economics into a report block (ARCH-4).

    Reuses the additive multi-tech generation view (``build_multi_tech_from_run``, ARCH-2)
    and the per-tech cost/return work-breakdown (``build_multi_tech_wbs``, ARCH-3). Returns
    ``None`` for legacy callers (no scenario config) and for single-technology plants (fewer
    than two generation technologies) — the section is then omitted. Pure presentation; the
    WBS build is best-effort (a malformed per-tech over-attribution degrades to the
    generation-only view rather than failing the whole report).
    """
    if scenario_config is None:
        return None
    result, breakdown = build_multi_tech_from_run(case_result.kpis, scenario_config)
    if result is None or breakdown is None or len(result.technologies) < 2:
        return None

    breakdown_by_tech = {row.technology: row for row in breakdown}

    # Per-tech CAPEX/OPEX/cost-of-equity from the ARCH-3 work-breakdown (best-effort).
    wbs = None
    try:
        wbs = build_multi_tech_wbs(
            scenario_config,
            project_wacc_nominal=case_result.kpis.get("discount_rate_used"),
        )
    except ValueError:
        wbs = None
    wbs_by_tech = dict(wbs.technologies) if wbs is not None else {}

    rows: List[MultiTechRow] = []
    for tech, profile in result.technologies.items():
        bd = breakdown_by_tech.get(tech)
        w = wbs_by_tech.get(tech)
        capex_usd = w.capex_usd if w is not None else None
        rows.append(
            MultiTechRow(
                technology=tech,
                aep_gwh=profile.annual_aep_kwh / 1_000_000.0,
                share_of_aep_pct=bd.share_of_aep_pct if bd is not None else None,
                share_of_cfads_pct=bd.share_of_cfads_pct if bd is not None else None,
                capex_usd=capex_usd,
                # Couple the CAPEX share to the CAPEX value: when the work-breakdown is
                # absent/degraded (capex_usd None) suppress the share too, so the column is
                # not a populated % beside an em-dash dollar figure.
                share_of_capex_pct=(
                    bd.share_of_capex_pct
                    if bd is not None and capex_usd is not None
                    else None
                ),
                opex_usd_per_year=w.opex_usd_per_year if w is not None else None,
                cost_of_equity=w.cost_of_equity if w is not None else None,
                wacc_basis=w.wacc_basis if w is not None else "blended",
            )
        )

    # Shared-POI curtailment (ARCH-5): opt-in; None unless a POI limit + hourly profiles
    # are declared, so committed scenarios omit it.
    curtailment = resolve_shared_poi_curtailment(scenario_config)

    return MultiTechBlock(
        rows=rows,
        total_aep_gwh=result.total_aep_kwh / 1_000_000.0,
        financed_capex_usd=wbs.financed_capex_usd if wbs is not None else None,
        allocated_capex_usd=wbs.allocated_capex_usd if wbs is not None else None,
        capex_residual_usd=wbs.capex_residual_usd if wbs is not None else None,
        capex_reconciled=wbs.capex_reconciled if wbs is not None else False,
        project_wacc_nominal=wbs.project_wacc_nominal if wbs is not None else None,
        poi_limit_mw=curtailment.poi_limit_mw if curtailment is not None else None,
        poi_curtailment_pct=(
            curtailment.curtailment_pct if curtailment is not None else None
        ),
        poi_curtailed_energy_mwh=(
            curtailment.curtailed_energy_mwh if curtailment is not None else None
        ),
    )


def _normalize_report_wind_rose(rose: Dict[str, Any]) -> Dict[str, Any]:
    """Guarantee ``sector_label`` + ``prevailing_sector_deg`` on a canonical rose block (#851).

    The canonical :func:`wind_resource.aep_summary._resolve_wind_rose` emits both keys
    on the ``direction_deg`` path (via :func:`~analytics.wind.wind_rose.build_wind_rose`) but
    NEITHER on the pre-binned ``sector_deg`` + ``frequency`` path. Rather than fork a divergent
    resolver, the report reuses the canonical block and back-fills those two display fields
    here, using the SAME public :func:`~analytics.wind.wind_rose._sector_label` helper and the
    ALREADY-ROUNDED ``sector_deg`` (so the prevailing flag's exact-equality check in
    :func:`_build_wind_chapter` cannot miss on a rounding mismatch). Never mutates the input.
    """
    from analytics.wind.wind_rose import _sector_label

    sector_deg = [
        float(s) for s in rose["sector_deg"]
    ]  # canonical: already round(_, 4)
    frequency = [float(f) for f in rose["frequency"]]
    out = dict(rose)
    if not out.get("sector_label"):
        n_sectors = int(rose.get("n_sectors", len(sector_deg)))
        out["sector_label"] = [_sector_label(s, n_sectors) for s in sector_deg]
    if out.get("prevailing_sector_deg") is None and sector_deg:
        # Derive the prevailing sector from the ROUNDED sector_deg so it compares equal to the
        # per-row sector_deg (defect #3a — consistent rounding).
        out["prevailing_sector_deg"] = sector_deg[
            max(range(len(frequency)), key=lambda i: frequency[i])
        ]
    return out


def _resolve_report_wind_rose(resource: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """Resolve the optional ``resource.wind_rose`` display block for the report layer (#851).

    Reuses the CANONICAL resolver
    :func:`wind_resource.aep_summary._resolve_wind_rose` (the exact block the #742
    AEP-summary provenance carries — no divergent copy) and normalises the two display fields
    the pre-binned path omits (:func:`_normalize_report_wind_rose`). Returns ``None`` when no
    rose is declared. Display / provenance only — applies NO AEP correction. Propagates the
    canonical resolver's fail-loud ``ValueError`` on a malformed rose; the caller
    (:func:`_build_wind_chapter`) catches it so a bad config degrades the report gracefully
    rather than crashing it.
    """
    from wind_resource.aep_summary import _resolve_wind_rose

    rose = _resolve_wind_rose(resource)
    if rose is None:
        return None
    return _normalize_report_wind_rose(rose)


def _build_wind_chapter(
    resource: Mapping[str, Any], aep_gwh: Optional[float], share_pct: Optional[float]
) -> PerTechChapter:
    """Assemble the WIND resource sub-chapter (#851): wind rose + terrain siting (#742).

    Both provenance resolvers are fail-loud (CESSPIT) on a malformed config; each is wrapped
    so a bad ``resource.wind_rose`` / ``resource.siting`` block DEGRADES the sub-block (it is
    simply omitted) rather than propagating a ``ValueError`` up through
    :func:`build_report_context` and crashing the whole report. The chapter still renders (with
    whatever provenance IS valid), and a note flags that a block was unavailable.
    """
    rows: List[WindRoseSectorRow] = []
    prevailing_deg: Optional[float] = None
    note: Optional[str] = None
    degraded: List[str] = []
    polar_img: Optional[str] = None

    try:
        rose = _resolve_report_wind_rose(resource)
    except (TypeError, ValueError):
        rose = None
        degraded.append("wind rose")
    if rose is not None:
        prevailing_deg = rose.get("prevailing_sector_deg")
        note = rose.get("provenance_note")
        labels = rose.get("sector_label") or [""] * len(rose["sector_deg"])
        for deg, freq, label in zip(
            rose["sector_deg"], rose["frequency"], labels, strict=True
        ):
            rows.append(
                WindRoseSectorRow(
                    sector_deg=float(deg),
                    label=str(label),
                    frequency=float(freq),
                    is_prevailing=(
                        prevailing_deg is not None and deg == prevailing_deg
                    ),
                )
            )
        # Polar plot of the SAME rose block (#853.2): a self-contained data-URI embed. The
        # renderer carries its own CASPER call-time matplotlib guard and fails soft to None, so
        # a matplotlib-less deployment simply shows the frequency table above. Display only.
        from app.reports.wind_rose_plot import render_wind_rose_polar_data_uri

        polar_img = render_wind_rose_polar_data_uri(rose)

    terrain_class: Optional[str] = None
    terrain_notes: Optional[str] = None
    try:
        from analytics.wind.siting_metadata import resolve_siting_metadata

        siting = resolve_siting_metadata(resource)
    except (TypeError, ValueError):
        siting = None
        degraded.append("terrain siting")
    if siting is not None:
        terrain_class = siting.get("terrain_class")
        terrain_notes = siting.get("terrain_notes")
        # Prefer the siting caveat when no rose note; keep both notes distinct but surface one.
        if note is None:
            note = siting.get("note")

    if degraded:
        flag = (
            "Provenance unavailable ("
            + ", ".join(degraded)
            + "): the declared config was invalid and has been omitted."
        )
        note = f"{note} {flag}" if note else flag

    return PerTechChapter(
        technology="wind",
        label="Wind",
        aep_gwh=aep_gwh,
        share_of_aep_pct=share_pct,
        wind_rose=rows,
        prevailing_sector_deg=prevailing_deg,
        wind_rose_polar_img=polar_img,
        terrain_class=terrain_class,
        terrain_notes=terrain_notes,
        provenance_note=note,
    )


def _build_solar_chapter(
    resource: Mapping[str, Any], aep_gwh: Optional[float], share_pct: Optional[float]
) -> PerTechChapter:
    """Assemble the SOLAR resource sub-chapter (#851): source-quality / bifacial / soiling (#743)."""
    from solar_resource.bifacial_guard import detect_bifacial_uplift
    from solar_resource.soiling_profile import soiling_profile_from_config
    from solar_resource.source_quality import solar_source_quality_from_config

    solar = resource.get("solar", {}) or {}
    if not isinstance(solar, Mapping):
        solar = {}

    grade: Optional[str] = None
    score: Optional[float] = None
    measurement_type: Optional[str] = None
    try:
        sq = solar_source_quality_from_config(solar.get("source_quality"))
        grade = sq.grade
        score = round(sq.quality_score, 4)
        measurement_type = sq.measurement_type
    except (TypeError, KeyError, ValueError):
        # A malformed source_quality block degrades this field only (render-when-present).
        grade = score = measurement_type = None

    marker = detect_bifacial_uplift(solar)
    bifacial_declared = marker is not None
    bifacial_marker = f"{marker[0]}={marker[1]}" if marker is not None else None

    soiling_effective: Optional[float] = None
    soiling_cfg = solar.get("soiling_profile")
    if soiling_cfg is not None:
        try:
            profile = soiling_profile_from_config(soiling_cfg)
            if profile is not None:
                soiling_effective = round(profile.effective_soiling_pct(), 4)
        except (TypeError, KeyError, ValueError):
            soiling_effective = None

    return PerTechChapter(
        technology="solar",
        label="Solar",
        aep_gwh=aep_gwh,
        share_of_aep_pct=share_pct,
        source_quality_grade=grade,
        source_quality_score=score,
        measurement_type=measurement_type,
        bifacial_declared=bifacial_declared,
        bifacial_marker=bifacial_marker,
        soiling_effective_pct=soiling_effective,
    )


def _build_per_tech_chapters(
    case_result: CaseResult,
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[PerTechChaptersBlock]:
    """Build the per-technology §4/§5 sub-chapters (#851) — display-only.

    Reuses the multi-tech generation discovery (:func:`build_multi_tech_from_run`) to find the
    ACTIVE generation technologies and their AEP split — exactly the gate the ARCH-4
    reconciliation uses — then emits one :class:`PerTechChapter` per active tech. Wind-only
    yields only the wind chapter; solar-only only the solar chapter; a hybrid yields both. A
    tech present in neither the split nor the config is never rendered. The §4/§5 headings this
    block sub-divides are the config-tagged ``shared`` sections from the taxonomy (CCCDIR — one
    source). Returns ``None`` for legacy callers (no scenario config) or when no generation
    technology is resolvable — the section is then omitted. Pure presentation; no economics.
    """
    if scenario_config is None:
        return None
    result, breakdown = build_multi_tech_from_run(case_result.kpis, scenario_config)
    if result is None:
        return None

    # AEP / share per tech from the generation split (breakdown may be None on a degraded run).
    share_by_tech: Dict[str, Optional[float]] = {}
    if breakdown is not None:
        for row in breakdown:
            share_by_tech[row.technology] = row.share_of_aep_pct
    aep_by_tech: Dict[str, Optional[float]] = {
        tech: (profile.annual_aep_kwh / 1_000_000.0)
        for tech, profile in result.technologies.items()
    }

    resource = scenario_config.get("resource", {}) or {}
    if not isinstance(resource, Mapping):
        resource = {}

    # Preserve the generation discovery order (declaration order), falling back to the split
    # keys for legacy single-tech scenarios that carry no generation.technologies block.
    ordered = discover_generation_technologies(scenario_config) or list(
        result.technologies.keys()
    )
    active = [t for t in ordered if t in result.technologies]

    chapters: List[PerTechChapter] = []
    for tech in active:
        aep = aep_by_tech.get(tech)
        share = share_by_tech.get(tech)
        if tech == "wind":
            chapters.append(_build_wind_chapter(resource, aep, share))
        elif tech == "solar":
            chapters.append(_build_solar_chapter(resource, aep, share))
        else:
            # A generation tech with no bespoke provenance surface (e.g. tidal): still render a
            # chapter carrying its AEP/share so it is not silently dropped from §4/§5.
            chapters.append(
                PerTechChapter(
                    technology=tech,
                    label=tech.replace("_", " ").title(),
                    aep_gwh=aep,
                    share_of_aep_pct=share,
                )
            )

    if not chapters:
        return None

    taxonomy = load_feasibility_taxonomy()
    title_of = {d.name: d.title for d in taxonomy.sections}
    tech_of = taxonomy.technology_of
    section_titles = [
        title_of[name] for name, lens in tech_of.items() if lens == "shared"
    ]

    return PerTechChaptersBlock(
        section_titles=section_titles,
        chapters=chapters,
        is_hybrid=len(result.technologies) >= 2,
    )


def _resolve_opening_cash_usd(debt_result: Mapping[str, Any]) -> float:
    """Resolve COD opening cash (funded DSRA at close) as a finite non-boolean real scalar."""
    funding = debt_result.get("funding")
    if not isinstance(funding, Mapping) or not bool(funding.get("fund_at_close")):
        return 0.0
    raw_dsra = funding.get("initial_dsra_usd")
    if raw_dsra is None:
        return 0.0
    if _is_bool_scalar(raw_dsra) or not isinstance(raw_dsra, numbers.Real):
        raise TypeError(
            "debt_result.funding.initial_dsra_usd must be a finite real scalar"
        )
    opening_cash = float(raw_dsra)
    if not math.isfinite(opening_cash):
        raise ValueError("debt_result.funding.initial_dsra_usd is non-finite")
    return opening_cash


def _build_three_statement_result(
    scenario_config: Optional[Mapping[str, Any]],
    debt_result: Optional[Mapping[str, Any]],
    annual_rows: Optional[Sequence[Mapping[str, Any]]],
    *,
    equity_distribution: Optional[Any] = None,
    equity_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> tuple[Optional[ThreeStatementResult], Optional[str]]:
    """Assemble and tie-out-verify the three-statement result shared by statement & waterfall blocks.

    Reuses ``analytics.three_statement.build_three_statement_from_run`` and, whenever an active
    ``equity_distribution`` schedule is supplied, invokes
    ``verify_three_statement_waterfall_tieout``. Returns ``(None, None)`` when the caller supplies
    no ``annual_rows`` / ``debt_result`` / ``scenario_config``, or ``(None, warning)`` when
    ``not result.tie_outs.all_pass``, ``initial_dsra_usd`` is invalid/non-finite,
    ``equity_distribution`` is failed/malformed, or waterfall reconciliation fails — withholding
    both dependent sections rather than rendering unreconciled statements.
    """
    if scenario_config is None or debt_result is None or not annual_rows:
        return None, None
    run_payload: Dict[str, Any] = {
        "annual_rows": list(annual_rows),
        "debt_result": dict(debt_result),
    }
    if isinstance(equity_distribution, Mapping):
        run_payload["equity_distribution"] = equity_distribution
    if isinstance(equity_rows, Sequence) and not isinstance(equity_rows, (str, bytes)):
        run_payload["equity_rows"] = list(equity_rows)
    result = build_three_statement_from_run(run_payload, scenario_config)
    if result is None or result.tie_outs is None:
        return None, None
    try:
        opening_cash = _resolve_opening_cash_usd(debt_result)
    except (TypeError, ValueError) as exc:
        return (
            None,
            (
                "Financial statements and cash-flow waterfall withheld: "
                f"invalid opening cash / initial_dsra_usd ({exc})."
            ),
        )
    if equity_distribution is not None and not isinstance(equity_distribution, Mapping):
        return (
            None,
            (
                "Financial statements and cash-flow waterfall withheld: "
                "equity_distribution payload is malformed."
            ),
        )
    if isinstance(equity_distribution, Mapping):
        raw_status = equity_distribution.get("status")
        ed_status = raw_status if isinstance(raw_status, str) else ""
        if ed_status != "disabled":
            if ed_status not in ("computed", "defaulted"):
                return (
                    None,
                    (
                        "Financial statements and cash-flow waterfall withheld: "
                        f"equity_distribution status is {raw_status!r} "
                        "(expected 'computed' or 'defaulted')."
                    ),
                )
            ed_sched = equity_distribution.get("annual_distributions")
            if (
                not isinstance(ed_sched, Sequence)
                or isinstance(ed_sched, (str, bytes))
                or any(not isinstance(row, Mapping) for row in ed_sched)
            ):
                return (
                    None,
                    (
                        "Financial statements and cash-flow waterfall withheld: "
                        "equity_distribution.annual_distributions is missing or invalid."
                    ),
                )
    if not result.tie_outs.all_pass:
        return (
            None,
            (
                "Financial statements and cash-flow waterfall withheld: "
                "three-statement articulation or waterfall tie-out check did not pass."
            ),
        )
    if isinstance(equity_distribution, Mapping):
        raw_status = equity_distribution.get("status")
        ed_status = raw_status if isinstance(raw_status, str) else ""
        if ed_status != "disabled":
            try:
                verify_three_statement_waterfall_tieout(
                    result,
                    equity_distribution,
                    opening_cash=opening_cash,
                )
            except (TypeError, ValueError) as exc:
                return (
                    None,
                    (
                        "Financial statements and cash-flow waterfall withheld: "
                        f"equity-waterfall tie-out verification failed ({exc})."
                    ),
                )
    return result, None


def _three_statement_block(
    result: Optional[ThreeStatementResult],
) -> Optional[ThreeStatementBlock]:
    """Project an assembled three-statement result into its report block (#479)."""
    if result is None or result.tie_outs is None:
        return None
    payload = result.to_dict()
    t = result.tie_outs
    return ThreeStatementBlock(
        currency=result.currency,
        tie_outs_pass=t.all_pass,
        balance_sheet_balances=t.balance_sheet_balances,
        debt_retires_to_residual=t.debt_retires_to_residual,
        cashflow_reconciles=t.cashflow_reconciles,
        retained_earnings_rolls=t.retained_earnings_rolls,
        max_abs_balance_residual=t.max_abs_balance_residual,
        income_statement=payload["income_statement"],
        cash_flow=payload["cash_flow"],
        balance_sheet=payload["balance_sheet"],
    )


def _waterfall_block(
    result: Optional[ThreeStatementResult],
    annual_rows: Optional[Sequence[Mapping[str, Any]]],
    debt_result: Optional[Mapping[str, Any]] = None,
) -> Optional[WaterfallBlock]:
    """Project the cash-flow waterfall (by payment priority) into a report block (#481, RPT-2).

    Built from the engine's published per-row figures (``build_cashflow_waterfall``), so every line
    ties to the rest of the report (CCCDIR — one source of truth; the CFADS and scheduled debt
    service match the headline KPI and the DSCR-profile section). Gated on the three-statement
    result so it co-renders with the statements (both depend on the enriched ``annual_rows``);
    ``None`` on the legacy KPI-only path — the section is then omitted.
    """
    if result is None or not annual_rows:
        return None
    wf = build_cashflow_waterfall(annual_rows, debt_result=debt_result)
    short = [
        r
        for r in wf.rows
        if r.scheduled_debt_service > 0.0 and r.cfads < r.scheduled_debt_service
    ]
    short_dscrs = [r.covenant_dscr for r in short if r.covenant_dscr is not None]
    return WaterfallBlock(
        currency=wf.currency,
        rows=[
            WaterfallRow(
                year=r.year,
                cfads=r.cfads,
                scheduled_debt_service=r.scheduled_debt_service,
                balloon_sweep=r.balloon_sweep,
                cash_to_equity=r.cash_to_equity,
                coverage_cfads=r.coverage_cfads,
                bridge_cfads_credit=r.bridge_cfads_credit,
                fee_in_project_basis=r.fee_in_project_basis,
                tax_basis_difference=r.tax_basis_difference,
                senior_fee=r.senior_fee,
                covenant_cfads=r.covenant_cfads,
                covenant_debt_service=r.covenant_debt_service,
                covenant_dscr=r.covenant_dscr,
            )
            for r in wf.rows
        ],
        total_cfads=wf.total_cfads,
        total_scheduled_debt_service=wf.total_scheduled_debt_service,
        total_balloon_sweep=wf.total_balloon_sweep,
        total_cash_to_equity=wf.total_cash_to_equity,
        has_coverage_basis=wf.has_coverage_basis,
        total_coverage_cfads=wf.total_coverage_cfads,
        shortfall_years=[r.year for r in short],
        shortfall_dscr_min=min(short_dscrs) if short_dscrs else None,
        shortfall_dscr_max=max(short_dscrs) if short_dscrs else None,
        below_one_years=[
            r.year
            for r in wf.rows
            if r.covenant_dscr is not None and r.covenant_dscr < 1.0
        ],
        service_differs_years=[
            r.year
            for r in wf.rows
            if r.covenant_debt_service is not None
            and abs(r.covenant_debt_service - r.scheduled_debt_service) > 0.005
        ],
    )


def _parse_optional_trend_float(value: Any) -> Optional[float]:
    if value is None or _is_bool_scalar(value):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_trend_bool(value: Any) -> bool:
    if _is_bool_scalar(value):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"true", "yes", "1", "significant"}:
            return True
        if norm in {"false", "no", "0", "not significant"}:
            return False
    raise ValueError(
        f"unrecognized trend boolean value {value!r}; expected bool or explicit true/false token"
    )


def _require_trend_float(value: Any, *, field_name: str) -> float:
    parsed = _parse_optional_trend_float(value)
    if parsed is None:
        raise ValueError(f"{field_name} must be a finite real number; got {value!r}")
    return parsed


def _build_grid_screen_summary(
    grid_screen: Optional[Any],
) -> Optional[GridScreenSummaryBlock]:
    """Project a pre-computed ``GridScreeningModel`` into a compact report summary (#3039)."""
    if grid_screen is None:
        return None
    if isinstance(grid_screen, GridScreenSummaryBlock):
        return grid_screen
    study = getattr(grid_screen, "study", None)
    strength = getattr(study, "strength", None) if study is not None else None
    if strength is None:
        raise TypeError(
            "grid_screen must be a GridScreenSummaryBlock or GridScreeningModel "
            f"exposing study.strength; got {type(grid_screen).__name__}"
        )
    reactive = getattr(study, "reactive", None)
    harmonics = getattr(grid_screen, "harmonics", None)
    emt_req = _require_strict_bool(
        getattr(strength, "emt_confirmation_required", False),
        field_name="grid_screen.study.strength.emt_confirmation_required",
    )
    emt_stamp_raw = getattr(grid_screen, "emt_confirmation_stamp", None)
    degraded_raw = getattr(grid_screen, "degraded_screens", None) or {}
    return GridScreenSummaryBlock(
        poc_bus_name=getattr(grid_screen, "poc_bus_name", None),
        scr=_require_finite_float(
            strength.scr, field_name="grid_screen.study.strength.scr"
        ),
        scr_band=str(strength.scr_band),
        gfl_gfm_recommendation=str(strength.gfl_gfm_recommendation),
        fault_level_poc_mva=_require_finite_float(
            strength.fault_level_poc_mva,
            field_name="grid_screen.study.strength.fault_level_poc_mva",
        ),
        fault_level_poc_max_mva=_finite_or_none(
            getattr(strength, "fault_level_poc_max_mva", None)
        ),
        plant_rating_mva=_require_finite_float(
            strength.plant_rating_mva,
            field_name="grid_screen.study.strength.plant_rating_mva",
        ),
        method=str(strength.method),
        emt_confirmation_required=emt_req,
        emt_confirmation_stamp=(
            str(emt_stamp_raw) if emt_req and emt_stamp_raw else None
        ),
        inside_pq_box=(
            _require_strict_bool(
                reactive.inside_pq_box,
                field_name="grid_screen.study.reactive.inside_pq_box",
            )
            if reactive is not None
            and getattr(reactive, "inside_pq_box", None) is not None
            else None
        ),
        mvar_shortfall=(
            _finite_or_none(reactive.mvar_shortfall)
            if reactive is not None
            and getattr(reactive, "mvar_shortfall", None) is not None
            else None
        ),
        thd_voltage_pct=(
            _finite_or_none(harmonics.thd_voltage_pct)
            if harmonics is not None
            and getattr(harmonics, "thd_voltage_pct", None) is not None
            else None
        ),
        thd_voltage_limit_pct=(
            _finite_or_none(harmonics.thd_voltage_limit_pct)
            if harmonics is not None
            and getattr(harmonics, "thd_voltage_limit_pct", None) is not None
            else None
        ),
        harmonic_within_limits=(
            _require_strict_bool(
                harmonics.harmonic_within_limits,
                field_name="grid_screen.harmonics.harmonic_within_limits",
            )
            if harmonics is not None
            and getattr(harmonics, "harmonic_within_limits", None) is not None
            else None
        ),
        flicker_pst=(
            _finite_or_none(harmonics.flicker_pst)
            if harmonics is not None
            and getattr(harmonics, "flicker_pst", None) is not None
            else None
        ),
        flicker_pst_limit=(
            _finite_or_none(harmonics.flicker_pst_limit)
            if harmonics is not None
            and getattr(harmonics, "flicker_pst_limit", None) is not None
            else None
        ),
        flicker_within_limits=(
            _require_strict_bool(
                harmonics.flicker_within_limits,
                field_name="grid_screen.harmonics.flicker_within_limits",
            )
            if harmonics is not None
            and getattr(harmonics, "flicker_within_limits", None) is not None
            else None
        ),
        degraded_screens=(
            {str(k): str(v) for k, v in degraded_raw.items()}
            if isinstance(degraded_raw, Mapping)
            else {}
        ),
        mandatory_caveat=str(grid_screen.mandatory_caveat),
        emt_gap_caveat=str(grid_screen.emt_gap_caveat),
    )


def _build_resource_trend(
    analysis: Optional[Union[ResourceTrendBlock, Mapping[str, Any]]],
) -> Optional[ResourceTrendBlock]:
    """Project a live or frozen long-term-trend analysis into its report block (#178 → #656 / #3039).

    Consumes either:
    1. An already-projected :class:`ResourceTrendBlock`;
    2. The live dict returned by :func:`wind_resource.long_term_trend.analyze_long_term_resource`
       (or :func:`solar_resource.long_term_trend.analyze_long_term_solar_resource`); or
    3. A frozen ``long_term_trend`` export block produced by
       :func:`analytics.executive_workbook.serialize_resource_trend` (including legacy
       ``summary_records``-only blocks).

    Returns ``None`` when no analysis is supplied or when a frozen block is marked
    ``analyzed: False`` (short-series degrade), so the section is omitted cleanly.
    Report/VALIDATE-only: the recommended forward P50 basis is disclosed, never applied
    to the committed/frozen scenario P50.
    """
    if analysis is None:
        return None
    if isinstance(analysis, ResourceTrendBlock):
        return analysis
    if analysis.get("analyzed") is False:
        return None

    summary_df = analysis.get("summary_df")
    summary_records = analysis.get("summary_records")
    if summary_df is not None and hasattr(summary_df, "__getitem__"):
        summary_rows = [
            ResourceTrendRow(metric=str(m), value=str(v))
            for m, v in zip(summary_df["Metric"], summary_df["Value"], strict=True)
        ]
        by_metric: dict[str, Any] = dict(
            zip(summary_df["Metric"], summary_df["Value"], strict=True)
        )
    elif isinstance(summary_records, Sequence) and not isinstance(
        summary_records, (str, bytes)
    ):
        if not summary_records:
            return None
        summary_rows = [
            ResourceTrendRow(
                metric=str(row["Metric"]),
                value=str(row["Value"]),
            )
            for row in summary_records
            if isinstance(row, Mapping) and "Metric" in row and "Value" in row
        ]
        if not summary_rows:
            return None
        by_metric = {
            str(row["Metric"]): row["Value"]
            for row in summary_records
            if isinstance(row, Mapping) and "Metric" in row and "Value" in row
        }
    else:
        raise TypeError(
            "resource_trend mapping must carry 'summary_df' or non-empty 'summary_records'"
        )

    trend = analysis.get("trend")
    rec = analysis.get("recommendation")
    if trend is not None and not isinstance(trend, Mapping):
        start_yr = _require_strict_int(
            trend.start_year, field_name="resource_trend.trend.start_year"
        )
        end_yr = _require_strict_int(
            trend.end_year, field_name="resource_trend.trend.end_year"
        )
        n_yrs = _require_strict_int(
            trend.n_years, field_name="resource_trend.trend.n_years"
        )
        ref_period = f"{start_yr}-{end_yr} ({n_yrs} yr)"
        classification = str(trend.classification).replace("_", " ")
        classification_note = str(trend.classification_note)
        trend_sig = _parse_trend_bool(trend.significant)
        mk_tau = _require_trend_float(
            trend.mk_tau, field_name="resource_trend.trend.mk_tau"
        )
        mk_pvalue = _require_trend_float(
            trend.mk_pvalue, field_name="resource_trend.trend.mk_pvalue"
        )
        sen_slope = _require_trend_float(
            trend.sen_slope_per_decade,
            field_name="resource_trend.trend.sen_slope_per_decade",
        )
        ols_r2 = _require_trend_float(
            trend.ols_r2, field_name="resource_trend.trend.ols_r2"
        )
    elif isinstance(trend, Mapping):
        start_yr = _require_strict_int(
            trend["start_year"], field_name="resource_trend.trend.start_year"
        )
        end_yr = _require_strict_int(
            trend["end_year"], field_name="resource_trend.trend.end_year"
        )
        n_yrs = _require_strict_int(
            trend["n_years"], field_name="resource_trend.trend.n_years"
        )
        ref_period = f"{start_yr}-{end_yr} ({n_yrs} yr)"
        classification = str(trend["classification"]).replace("_", " ")
        classification_note = str(trend["classification_note"])
        trend_sig = _parse_trend_bool(trend["significant"])
        mk_tau = _require_trend_float(
            trend["mk_tau"], field_name="resource_trend.trend.mk_tau"
        )
        mk_pvalue = _require_trend_float(
            trend["mk_pvalue"], field_name="resource_trend.trend.mk_pvalue"
        )
        sen_slope = _require_trend_float(
            trend["sen_slope_per_decade"],
            field_name="resource_trend.trend.sen_slope_per_decade",
        )
        ols_r2 = _require_trend_float(
            trend["ols_r2"], field_name="resource_trend.trend.ols_r2"
        )
    else:
        ref_period = str(by_metric["Reference period"])
        classification = str(by_metric["Classification"]).replace("_", " ")
        classification_note = str(by_metric.get("Classification note", ""))
        trend_sig = _parse_trend_bool(by_metric["Trend significant (5%)"])
        mk_tau = _require_trend_float(
            by_metric["Mann-Kendall tau"],
            field_name="resource_trend['Mann-Kendall tau']",
        )
        mk_pvalue = _require_trend_float(
            by_metric["Mann-Kendall p-value"],
            field_name="resource_trend['Mann-Kendall p-value']",
        )
        sen_raw = (
            by_metric["Sen slope (m/s/decade)"]
            if "Sen slope (m/s/decade)" in by_metric
            else by_metric["Sen slope (kWh/m2/decade)"]
        )
        sen_slope = _require_trend_float(
            sen_raw, field_name="resource_trend['Sen slope']"
        )
        ols_r2 = _require_trend_float(
            by_metric["OLS R2"], field_name="resource_trend['OLS R2']"
        )

    if isinstance(rec, Mapping) and "central_basis" in rec:
        rec_basis = str(rec["central_basis"]).replace("_", " ")
        rec_p50_gwh = _parse_optional_trend_float(rec.get("p50_gwh"))
        rec_p50_cf = _parse_optional_trend_float(rec.get("p50_cf"))
        down_gwh = _parse_optional_trend_float(rec.get("downside_gwh"))
        up_gwh = _parse_optional_trend_float(rec.get("upside_gwh"))
    else:
        rec_basis = str(
            by_metric.get("Recommended P50 basis", "longterm 20yr")
        ).replace("_", " ")
        rec_p50_gwh = _parse_optional_trend_float(
            by_metric.get("Recommended P50 (GWh)")
        )
        rec_p50_cf = _parse_optional_trend_float(by_metric.get("Recommended P50 CF"))
        down_gwh = _parse_optional_trend_float(by_metric.get("Downside P50 (GWh)"))
        up_gwh = _parse_optional_trend_float(by_metric.get("Upside P50 (GWh)"))

    raw_md = analysis.get("markdown")
    markdown = (
        str(raw_md)
        if isinstance(raw_md, str) and raw_md.strip()
        else (
            f"## Long-Term Resource & Trend\n\n"
            f"Reference {ref_period}; classification: {classification}. "
            f"{classification_note}"
        )
    )

    return ResourceTrendBlock(
        markdown=markdown,
        summary_rows=summary_rows,
        reference_period=ref_period,
        classification=classification,
        classification_note=classification_note,
        trend_significant=trend_sig,
        mk_tau=mk_tau,
        mk_pvalue=mk_pvalue,
        sen_slope_per_decade=sen_slope,
        ols_r2=ols_r2,
        recommended_basis=rec_basis,
        recommended_p50_gwh=rec_p50_gwh,
        recommended_p50_cf=rec_p50_cf,
        downside_p50_gwh=down_gwh,
        upside_p50_gwh=up_gwh,
    )


def _build_fx_fallback_note(run_result: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Surface the run's SILENT FX fallbacks into the report (#785).

    Distinct from :func:`_build_fx_warning` (the #736 failure path): here FX
    integration SUCCEEDED, but the pipeline's ``fx_integration.degraded_reasons``
    records that one or more FX surfaces were built from stale/default
    substitutions (malformed fx block, flat-curve fallback, degenerate risk
    profile). Plausible-looking numbers on defaulted inputs are more dangerous
    than an outright failure, so they get their own explicit note. ``None`` when
    no fallback fired (render-when-present — the committed scenarios take no
    fallback, so healthy reports are byte-identical).
    """
    if not run_result:
        return None
    fx = run_result.get("fx_integration")
    if not isinstance(fx, Mapping):
        return None
    # A run whose integration ultimately FAILED renders the #736 failure banner;
    # this note must not simultaneously claim the integration "completed" (a
    # direct contradiction in a lender document). Reasons collected before the
    # failure are still available in the block for diagnostics.
    if fx.get("succeeded") is not True:
        return None
    reasons = fx.get("degraded_reasons")
    if not isinstance(reasons, (list, tuple)) or not reasons:
        return None
    joined = "; ".join(str(r) for r in reasons)
    return (
        "FX integration completed on FALLBACK inputs — the figures below look "
        f"normal but rest on default substitutions: {joined}. Supply the missing "
        "FX configuration for a lender-grade FX view."
    )


def _build_operating_reserve(
    run_result: Optional[Mapping[str, Any]],
) -> Optional[OperatingReserveBlock]:
    """Project the run's equity-waterfall reserve months into the report (#1399).

    Returns ``None`` when the caller supplies no run result, the result carries no equity
    summary, or the summary has no finite ``min_reserve_months``. A zero is returned as a
    zero, so a run with no reserve target reads differently from a legacy report.
    """
    if not isinstance(run_result, Mapping):
        return None
    distribution = run_result.get("equity_distribution")
    if not isinstance(distribution, Mapping):
        return None
    summary = distribution.get("equity_summary")
    if not isinstance(summary, Mapping):
        return None
    raw = summary.get("min_reserve_months")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        months = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(months) or months < 0.0:
        return None
    basis = summary.get("min_reserve_months_basis")
    return OperatingReserveBlock(
        months=months,
        source=str(summary.get("min_reserve_months_source") or "not recorded"),
        basis=str(basis) if basis else None,
        top_up_years=summary.get("dsra_top_up_years"),
        release=summary.get("dsra_release"),
    )


def _build_capex_price_basis_note(
    run_result: Optional[Mapping[str, Any]],
) -> Optional[str]:
    """Surface the run's automatic capex price-date escalation into the report (#1578).

    The pipeline records a ``capex_price_basis`` block, with its ``warning``, only when a
    declared ``capex.price_basis`` escalated a capex amount other than ``capex.usd_total``
    automatically (#1591 D-1/A-1). ``None`` when the caller supplies no run result or the
    block is absent, so the notice is omitted.
    """
    if not run_result:
        return None
    block = run_result.get("capex_price_basis")
    if not isinstance(block, Mapping):
        return None
    warning = block.get("warning")
    return str(warning) if warning else None


def _build_fx_warning(run_result: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Surface the run's FX-integration failure warning into the report (#736).

    The pipeline records an ``fx_integration`` status block on its result; when integration
    failed it carries a human ``warning`` (a log-only event before this). Returns that string so
    the report renders an explicit banner, or ``None`` when FX integration succeeded / was not
    reported (banner omitted — render-when-present, so a healthy run is byte-identical).
    """
    if not run_result:
        return None
    fx = run_result.get("fx_integration")
    if not isinstance(fx, Mapping):
        return None
    warning = fx.get("warning")
    return str(warning) if warning else None


def _irr_bridge_block(
    run_result: Optional[Mapping[str, Any]],
) -> Optional[IrrBridgeBlock]:
    """Project the project→equity IRR bridge into a report block (#621, IC disclosure).

    Built from the engine's published surface via
    ``analytics.irr_bridge.build_project_equity_irr_bridge_from_run`` (project/equity IRR are the
    headline KPIs; the legs only explain the gap — CCCDIR one source of truth). ``None`` when the
    caller supplies no full run result, or the run lacks a computed equity distribution / resolvable
    project cost — the section is then omitted (additive, default-off).
    """
    if not run_result:
        return None
    bridge: Optional[ProjectEquityIrrBridge] = build_project_equity_irr_bridge_from_run(
        run_result
    )
    if bridge is None:
        return None
    residual_label = str(
        bridge.metadata.get("residual_label", "cashflow_timing_and_interaction")
    )
    return IrrBridgeBlock(
        currency=bridge.currency,
        project_irr=bridge.project_irr,
        equity_irr=bridge.equity_irr,
        total_uplift=bridge.total_uplift,
        legs=[
            IrrBridgeLeg(
                name=leg.name,
                contribution=leg.contribution,
                irr_after=leg.irr_after,
                detail=leg.detail,
            )
            for leg in bridge.components
        ],
        residual=bridge.residual,
        residual_label=residual_label,
        reconciled=bridge.reconciled,
    )


#: How a technology type reads in the report subtitle (A-4 of the #1844 assurance lane).
_TECHNOLOGY_LABELS = {"wind": "Wind", "solar": "Solar", "bess": "Battery Storage"}


def _technology_label(name: str, block: Mapping[str, Any]) -> str:
    from finance.tech_types import is_known_type

    declared = block.get("type")
    key = str(declared if is_known_type(declared) else name).strip().lower()
    return _TECHNOLOGY_LABELS.get(key, key.replace("_", " ").title())


def technology_subtitle(
    subtitle: str, scenario_config: Optional[Mapping[str, Any]]
) -> str:
    """Fill the report subtitle's ``{technology}`` from the scenario's own technologies.

    The model is universal, so the printed subtitle follows the scenario rather than always
    naming wind. The technologies come from ``generation.technologies`` in declared order:
    an explicit known ``type`` wins, else the block's name (``finance.tech_types``). A
    scenario with no such block runs the engine's single-technology path, which is wind:
    it reads "Wind", or the scenario's own ``project.technology`` when it declares one. A
    subtitle without the placeholder is returned unchanged.

    Args:
        subtitle: The configured subtitle (``report.subtitle`` in the report defaults).
        scenario_config: The scenario the report describes, or ``None``.

    Returns:
        The subtitle with ``{technology}`` filled in.
    """
    if "{technology}" not in subtitle:
        return subtitle
    labels: List[str] = []
    generation = (scenario_config or {}).get("generation")
    techs = generation.get("technologies") if isinstance(generation, Mapping) else None
    if isinstance(techs, Mapping):
        for name, block in techs.items():
            if isinstance(block, Mapping):
                label = _technology_label(str(name), block)
                if label not in labels:
                    labels.append(label)
    if not labels:
        # #1844 domain D2: no generation.technologies is the engine's legacy
        # single-technology wind path, so the fallback is "Wind", not a generic label.
        project = (scenario_config or {}).get("project")
        declared = project.get("technology") if isinstance(project, Mapping) else None
        if isinstance(declared, str) and declared.strip():
            key = declared.strip().lower()
            labels = [_TECHNOLOGY_LABELS.get(key, key.replace("_", " ").title())]
        else:
            labels = ["Wind"]
    return subtitle.replace("{technology}", " + ".join(labels))


def _resolve_report_grade(
    scenario_config: Optional[Mapping[str, Any]],
) -> Optional[str]:
    """Return the declared run-mode grade stamp for the report, or ``None`` (#733c).

    Reads the scenario's declared ``run.mode`` / ``run_mode`` via the single
    ``analytics.run_modes`` contract and returns that mode's ``report_grade`` (the
    same policy the #733b debt-engine ceiling reads). An undeclared mode returns
    ``None`` — the report carries no grade stamp and is byte-identical to a
    pre-#733c report. A malformed declaration fails loud in ``resolve_run_mode``
    (already the schema-guard behaviour), so the report never silently mis-grades.
    """
    if not scenario_config:
        return None
    from analytics.run_modes import POLICIES, resolve_run_mode

    mode = resolve_run_mode(scenario_config)
    return POLICIES[mode].report_grade if mode is not None else None


_REFINANCE_F5_CAVEAT = (
    "Assumed refinance terms only (assumption_no_term_sheet — no executed term sheet). "
    "These coverage figures support no covenant, lender, or IC "
    "representation until the within-year event calendar (#1395) and real refinance terms land."
)


def _optional_float(value: Any) -> Optional[float]:
    """A finite real number as float; anything else (None, bool, NaN/Inf, text) as None."""
    return _finite_real_or_none(value)


def _build_yield_reconciliation(
    run_result: Optional[Mapping[str, Any]],
) -> Optional[YieldReconciliationBlock]:
    """Project the run's ``yield_reconciliation`` record into a report block (#1768).

    ``None`` when there is no run result or it carries no record (a legacy caller), so the
    table is omitted. The rows restate the record's comparisons; nothing is recomputed.
    """
    if not isinstance(run_result, Mapping):
        return None
    record = run_result.get("yield_reconciliation")
    if not isinstance(record, Mapping):
        return None
    rows: List[YieldReconciliationRow] = []
    p50 = record.get("p50")
    if isinstance(p50, Mapping):
        implied = _optional_float(record.get("implied_net_aep_gwh"))
        for ref in p50.get("references") or []:
            if not isinstance(ref, Mapping):
                continue
            rows.append(
                YieldReconciliationRow(
                    check="P50",
                    source=str(ref.get("source", "")),
                    reference_gwh=_optional_float(ref.get("net_aep_gwh")),
                    compared_gwh=implied,
                    deviation_pct=_optional_float(ref.get("deviation_pct")),
                    within_tolerance=ref.get("within_tolerance") is True,
                )
            )
    p90 = record.get("p90")
    if isinstance(p90, Mapping) and "summary_source" in p90:
        rows.append(
            YieldReconciliationRow(
                check="P90",
                source=str(p90.get("summary_source", "")),
                reference_gwh=_optional_float(p90.get("summary_net_aep_p90_gwh")),
                compared_gwh=_optional_float(p90.get("frozen_net_aep_p90_gwh")),
                deviation_pct=_optional_float(p90.get("deviation_pct")),
                within_tolerance=p90.get("within_tolerance") is True,
            )
        )
    reason = record.get("reason")
    return YieldReconciliationBlock(
        status=str(record.get("status", "")),
        gate_applied=record.get("gate_applied") is True,
        tolerance_pct=_optional_float(record.get("tolerance_pct")),
        tolerance_overridden=record.get("tolerance_overridden") is True,
        reason=str(reason) if reason else None,
        rows=rows,
    )


def _build_refinance_coverage(
    debt_result: Optional[Mapping[str, Any]],
    run_result: Optional[Mapping[str, Any]] = None,
) -> Optional[RefinanceCoverageBlock]:
    """Project ``debt_result['refinance']`` under the mandatory non-reliance caveat (#1491)."""
    source = debt_result
    if source is None and isinstance(run_result, Mapping):
        candidate = run_result.get("debt_result")
        if isinstance(candidate, Mapping):
            source = candidate
    if not isinstance(source, Mapping):
        return None
    refi = source.get("refinance")
    if not isinstance(refi, Mapping):
        return None
    period_to_year: Dict[int, int] = {}
    for entry in source.get("annual_row_debt_period_map") or ():
        if isinstance(entry, Mapping) and "debt_period" in entry:
            period_idx = _require_strict_int(
                entry["debt_period"],
                field_name="annual_row_debt_period_map.debt_period",
            )
            raw_year = entry.get("year")
            if raw_year is not None:
                period_to_year[period_idx] = _require_strict_int(
                    raw_year, field_name="annual_row_debt_period_map.year"
                )
            elif "annual_row_index" in entry:
                period_to_year[period_idx] = (
                    _require_strict_int(
                        entry["annual_row_index"],
                        field_name="annual_row_debt_period_map.annual_row_index",
                    )
                    + 1
                )
    rows: List[RefinanceCoverageRow] = []
    for item in refi.get("coverage_by_period") or ():
        if not isinstance(item, Mapping):
            continue
        debt_period = _require_strict_int(
            item["period"], field_name="refinance.coverage_by_period.period"
        )
        if debt_period not in period_to_year:
            # A debt period is not an operating year; never label one as the other.
            raise ValueError(
                f"refinance period {debt_period} is missing from "
                "debt_result['annual_row_debt_period_map']"
            )
        cov_raw = item.get("coverage")
        coverage = (
            _require_finite_float(
                cov_raw, field_name="refinance.coverage_by_period.coverage"
            )
            if cov_raw is not None
            else None
        )
        rows.append(
            RefinanceCoverageRow(
                debt_period=debt_period,
                year=period_to_year[debt_period],
                service_usd=_require_finite_float(
                    item["service_usd"],
                    field_name="refinance.coverage_by_period.service_usd",
                ),
                interest_usd=_require_finite_float(
                    item["interest_usd"],
                    field_name="refinance.coverage_by_period.interest_usd",
                ),
                principal_usd=_require_finite_float(
                    item["principal_usd"],
                    field_name="refinance.coverage_by_period.principal_usd",
                ),
                cash_available_usd=_require_finite_float(
                    item["cash_available_usd"],
                    field_name="refinance.coverage_by_period.cash_available_usd",
                ),
                coverage=coverage,
            )
        )
    min_cov_raw = refi.get("min_coverage")
    floor_raw = refi.get("coverage_floor")
    breach = refi.get("coverage_breach")
    if not _is_bool_scalar(breach):
        # An absent flag must not render as "WITHIN FLOOR" (fail closed).
        raise ValueError("debt_result['refinance'] carries no boolean coverage_breach")
    return RefinanceCoverageBlock(
        terms_basis=str(refi.get("terms_basis", "assumption_no_term_sheet")),
        tenor_years=_require_strict_int(
            refi["tenor_years"], field_name="refinance.tenor_years"
        ),
        rate_premium=_require_finite_float(
            refi["rate_premium"], field_name="refinance.rate_premium"
        ),
        rate=_require_finite_float(refi["rate"], field_name="refinance.rate"),
        principal_usd=_require_finite_float(
            refi["principal_usd"], field_name="refinance.principal_usd"
        ),
        total_service_usd=_require_finite_float(
            refi["total_service_usd"], field_name="refinance.total_service_usd"
        ),
        total_interest_usd=_require_finite_float(
            refi["total_interest_usd"], field_name="refinance.total_interest_usd"
        ),
        min_coverage=(
            _require_finite_float(min_cov_raw, field_name="refinance.min_coverage")
            if min_cov_raw is not None
            else None
        ),
        coverage_floor=(
            _require_finite_float(floor_raw, field_name="refinance.coverage_floor")
            if floor_raw is not None
            else None
        ),
        coverage_breach=bool(breach),
        coverage_by_period=rows,
        caveat=_REFINANCE_F5_CAVEAT,
    )


def _require_strict_manifest_mode(manifest: Any, *, source: str) -> None:
    """Refuse report assembly from any manifest declaring non-strict validation (#2907)."""
    if manifest is None:
        return
    if not isinstance(manifest, Mapping):
        raise ValueError(
            f"build_report_context requires {source} to be a mapping when supplied; "
            f"got {type(manifest).__name__}"
        )
    if "validation_mode" in manifest:
        mode = manifest["validation_mode"]
        if type(mode) is not str or mode != "strict":
            raise ValueError(
                f"build_report_context requires strict validation_mode in {source}; "
                f"refusing validation_mode={mode!r}"
            )
    elif "manifest_schema_version" in manifest:
        raise ValueError(
            f"build_report_context requires validation_mode='strict' in schema-versioned {source}"
        )


def _require_strict_report_validation_mode(
    case_result: CaseResult,
    run_result: Optional[Mapping[str, Any]],
) -> None:
    """Refuse non-strict pipeline runs at the report-context boundary (#2907)."""
    _require_strict_manifest_mode(
        case_result.run_manifest, source="case_result.run_manifest"
    )
    if run_result is None:
        return
    if not isinstance(run_result, Mapping):
        raise ValueError(
            "build_report_context requires run_result to be a mapping when supplied; "
            f"got {type(run_result).__name__}"
        )
    if "validation_mode" in run_result:
        mode = run_result["validation_mode"]
        if type(mode) is not str or mode != "strict":
            raise ValueError(
                "build_report_context requires strict validation_mode in run_result; "
                f"refusing validation_mode={mode!r}"
            )
    if "run_manifest" in run_result:
        _require_strict_manifest_mode(
            run_result["run_manifest"], source="run_result['run_manifest']"
        )
    if "scenario_result" in run_result and run_result["scenario_result"] is not None:
        sr = run_result["scenario_result"]
        if isinstance(sr, Mapping):
            if "validation_mode" in sr:
                sr_mode = sr["validation_mode"]
                if type(sr_mode) is not str or sr_mode != "strict":
                    raise ValueError(
                        "build_report_context requires strict validation_mode in "
                        f"run_result['scenario_result']; refusing validation_mode={sr_mode!r}"
                    )
        elif hasattr(sr, "validation_mode"):
            sr_mode = sr.validation_mode
            if type(sr_mode) is not str or sr_mode != "strict":
                raise ValueError(
                    "build_report_context requires strict validation_mode in "
                    f"run_result['scenario_result']; refusing validation_mode={sr_mode!r}"
                )


def build_report_context(
    case_result: CaseResult,
    *,
    generated_at: str,
    inputs: Optional[CaseRequestInputs] = None,
    config: Optional[ReportConfig] = None,
    scenario_config: Optional[Mapping[str, Any]] = None,
    debt_result: Optional[Mapping[str, Any]] = None,
    annual_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    tornado: Optional[TornadoBlock] = None,
    global_sa: Optional[GlobalSABlock] = None,
    global_sa_pawn: Optional[GlobalSABlock] = None,
    capital_risk: Optional[CapitalRiskReport] = None,
    interaction_grid: Optional[TwoFactorInteractionGrid] = None,
    tech_comparison: Optional[TechComparisonBlock] = None,
    grid_screen: Optional[Any] = None,
    resource_trend: Optional[Union[ResourceTrendBlock, Mapping[str, Any]]] = None,
    run_result: Optional[Mapping[str, Any]] = None,
    site_analyses: Optional[SiteAnalysesBlock] = None,
    assembly_provenance: Optional[AssemblyProvenance] = None,
    f5_notice: Optional[str] = F5_NON_RELIANCE_NOTICE,
) -> ReportContext:
    """Assemble a :class:`ReportContext` from a canonical case result.

    Args:
        case_result: The :class:`~app.api.responses.CaseResult` projection of a
            pipeline run (already filtered to numeric KPIs).
        generated_at: Caller-supplied timestamp string (kept out of this function
            for deterministic tests).
        inputs: The originating wizard submission, used for the assumptions
            register. Optional.
        config: Presentation config; loaded from the committed default when
            omitted.
        scenario_config: The originating scenario config dict, used to surface the
            development-readiness / E&S register (#C11) and the production (P50/P90)
            and CAPEX blocks (RPT-1). When its hash matches the run manifest, it also
            supplies the resolved FX methodology wording. Optional — omitted by legacy
            callers, in which case those sections are not rendered and the FX risk row
            retains its explicit non-reliance fallback.
        debt_result: The pipeline run's ``debt_result`` mapping, used for the
            sources-and-uses and DSCR-profile sections (RPT-1). Optional; omitted by
            legacy callers.
        tornado: A pre-computed sensitivity tornado (RPT-1). Computed upstream (it runs
            a multi-shock sweep) and passed in so this builder stays pure; omitted or
            ``None`` when the best-effort sweep was skipped or failed.
        global_sa: A pre-computed global (Morris) sensitivity block (MC-1). Computed
            upstream (it runs a multi-evaluation screening) and passed in so this builder
            stays pure; ``None`` when the best-effort screening was skipped or failed.
        global_sa_pawn: A pre-computed global (PAWN, median-KS) sensitivity block (#645) —
            the distribution-based complement to the Morris screening. Computed upstream
            and passed in; ``None`` when the best-effort block was skipped or failed, in
            which case only that subsection is omitted.
        interaction_grid: A pre-computed two-factor sensitivity interaction grid (#739
            slice-2). The N×M grid is a full-pipeline evaluation per cell, so it is computed
            OUT-OF-BAND (never in the synchronous report route — the #645 latency ledger) and
            passed in; ``None`` (the default) omits the section, keeping every committed
            scenario and the API report byte-identical.
        tech_comparison: A pre-built cross-technology headline-KPI comparison block (#745
            slice-1), projected by the out-of-band emitter from several canonically-run configs
            (one full-pipeline run per column — heavy, never the synchronous report route; the
            #645 latency ledger). Passed straight through so this builder stays pure; ``None``
            (the default) omits the section, keeping every committed scenario and the API report
            byte-identical.
        resource_trend: A pre-computed long-term wind-resource & trend analysis (#178 →
            #656) — the dict from
            :func:`wind_resource.long_term_trend.analyze_long_term_resource`, run upstream
            from the live ERA5 series (it does its own resource I/O, so it is analyzed at the
            production edge and passed in to keep this builder pure). ``None`` for every
            existing caller (the API report routes supply no ERA5 series), in which case the
            section is omitted. Disclose-only — it never overwrites the committed/frozen P50.
        run_result: The full pipeline run result (``kpis`` / ``annual_rows`` /
            ``debt_result`` / ``equity_distribution``), used solely to build the additive
            project→equity IRR bridge (#621). Optional — ``None`` for legacy callers, in which
            case the bridge section is omitted (default-off).
        site_analyses: Pre-built site-analysis sections (#1824). Passed straight through;
            ``None`` (the default) omits them.

    Returns:
        A fully populated :class:`ReportContext` ready for the renderer.
    """
    _require_strict_report_validation_mode(case_result, run_result)
    cfg = config if config is not None else load_report_config()
    # #1569 (domain lane D-2): the engine prices the evaluated configuration, in which a
    # declared ``capex.price_basis`` has escalated ``capex.usd_total`` to the construction
    # draws. The out-of-band emitters re-load the scenario YAML, which still states the
    # price-year figure, so without this the statements would book PP&E and paid-in equity
    # on capex the engine never financed (equity is the plug, so the tie-outs would still
    # pass), and the manifest-digest check below would withhold the FX methodology. Resolve it
    # through the evaluation gateway, as the pipeline does. It is idempotent: an
    # already-evaluated config (no ``price_basis`` block) comes back unchanged, and a config
    # without the block is returned as a copy.
    if scenario_config is not None:
        scenario_config = evaluated_scenario_config(scenario_config)
    if assembly_provenance is not None:
        verify_scenario_and_manifest_binding(
            assembly_provenance,
            scenario_variant=case_result.scenario_variant,
            run_manifest=case_result.run_manifest,
            scenario_config=scenario_config,
        )
    readiness_rows, overall_readiness = _build_readiness(scenario_config)
    # The verdict is built once and shared: the IC summary reads its covenant/return
    # judgments (single source) rather than re-deriving them.
    # #1668: test the scenario's own covenant thresholds, falling back to the report
    # defaults only for a threshold the scenario does not declare.
    covenants = _scenario_covenants(cfg.covenants, scenario_config)
    verdict = _build_verdict(case_result.kpis, covenants)
    # Assemble the three-statement result once; both the statements and the payment-priority
    # waterfall blocks derive from it (one engine-output source, no second pass).
    eq_dist = (
        run_result.get("equity_distribution")
        if isinstance(run_result, Mapping)
        else None
    )
    eq_rows = run_result.get("equity_rows") if isinstance(run_result, Mapping) else None
    ts_result, ts_tieout_warning = _build_three_statement_result(
        scenario_config,
        debt_result,
        annual_rows,
        equity_distribution=eq_dist,
        equity_rows=(
            eq_rows
            if isinstance(eq_rows, Sequence) and not isinstance(eq_rows, (str, bytes))
            else None
        ),
    )
    # #2698 item 3: the general register fitted to this scenario, or the scenario's own.
    register = resolve_risk_register(
        cfg.risk_register,
        cfg.risk_register_wording,
        scenario_config,
        debt_result,
        confirmed=_manifest_binding_state(scenario_config, case_result.run_manifest)
        == "matched",
    )
    return ReportContext(
        meta=cfg.report.model_copy(
            update={
                "subtitle": technology_subtitle(cfg.report.subtitle, scenario_config)
            }
        ),
        covenants=covenants,
        generated_at=generated_at,
        report_grade=_resolve_report_grade(scenario_config),
        scenario_variant=case_result.scenario_variant,
        site_name=(
            inputs.site_name if inputs is not None else case_result.scenario_variant
        ),
        status=case_result.status,
        kpi_rows=_build_kpi_rows(case_result.kpis, cfg),
        verdict=verdict,
        ic_summary=_build_ic_summary(
            case_result.kpis,
            verdict,
            scenario_config,
            readiness_rows,
            dscr_threshold_source=covenants.min_dscr_floor_source,
            dscr_threshold=covenants.min_dscr_floor,
            dscr_threshold_is_lockup=covenants.min_dscr_floor_is_lockup,
        ),
        assumptions=_build_assumptions(inputs, scenario_config),
        risk_register=_build_risk_register(
            list(register.items),
            scenario_config,
            case_result.run_manifest,
            debt_result=debt_result,
        ),
        risk_register_note=register.note,
        risk_register_not_applicable=[
            LimitationRow(topic=row.category, detail=row.reason)
            for row in register.not_applicable
        ],
        model_limitations=_build_model_limitations(
            cfg.model_limitations, scenario_config, case_result.run_manifest
        ),
        methodology_summary=_build_methodology_summary(
            scenario_config, debt_result, case_result.run_manifest
        ),
        readiness=readiness_rows,
        overall_readiness=overall_readiness,
        cp_checklist=_build_cp_checklist(scenario_config),
        lender_terms=_build_lender_terms(scenario_config),
        feasibility_sections=_build_feasibility_sections(scenario_config),
        finance=_build_finance_blocks(case_result, scenario_config, debt_result),
        tornado=tornado,
        global_sa=global_sa,
        global_sa_pawn=global_sa_pawn,
        capital_risk=_build_capital_risk(capital_risk),
        interaction_grid=_build_interaction_grid(interaction_grid),
        tech_comparison=tech_comparison,
        grid_screen=_build_grid_screen_summary(grid_screen),
        evidence=_build_evidence(scenario_config),
        evidence_score=_build_evidence_score(scenario_config),
        multi_tech=_build_multi_tech(case_result, scenario_config),
        per_tech_chapters=_build_per_tech_chapters(case_result, scenario_config),
        three_statement=_three_statement_block(ts_result),
        three_statement_tieout_warning=ts_tieout_warning,
        cashflow_waterfall=_waterfall_block(ts_result, annual_rows, debt_result),
        resource_trend=_build_resource_trend(resource_trend),
        site_analyses=site_analyses,
        irr_bridge=_irr_bridge_block(run_result),
        fx_warning=_build_fx_warning(run_result),
        fx_fallback_note=_build_fx_fallback_note(run_result),
        capex_price_basis_note=_build_capex_price_basis_note(run_result),
        refinance_coverage=_build_refinance_coverage(debt_result, run_result),
        equity_irr_caveat=equity_irr_caveat_from_run(run_result),
        operating_reserve=_build_operating_reserve(run_result),
        manifest=dict(case_result.run_manifest or {}),
        yield_reconciliation=_build_yield_reconciliation(run_result),
        f5_notice=(
            f5_notice
            if isinstance(f5_notice, str) and f5_notice.strip()
            else F5_NON_RELIANCE_NOTICE
        ),
        assembly_provenance=assembly_provenance,
    )
