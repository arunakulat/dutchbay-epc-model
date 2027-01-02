"""Typed response models for the web boundary.

The public HTTP contract (#788 P1 / #841) has two version axes that complement each
other: the URL surface is pinned under ``/v1`` (see ``app.api.main.API_V1_PREFIX`` — a
future breaking change lands as ``/v2``), and :data:`API_CONTRACT_VERSION` versions the
client-facing response *shape* (the wizard, and later an iOS client, code against it):
bump the MINOR on an additive change (a new optional field) and the MAJOR on a breaking
one (a removed/renamed/retyped field). ``tests/app/test_api_contract.py`` pins the public
field set + types + the OpenAPI schema, so a breaking change to a response model fails
loudly rather than silently shipping to clients.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Dict, Mapping, Optional

from pydantic import BaseModel, Field, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

#: Public API contract version (SemVer). Surfaced on ``GET /health`` and on every
#: :class:`CaseResult`. Bump on any change to the client-facing response shape.
#: 1.1 (#993): added the optional ``CaseResult.wind_assessment`` block (additive).
#: 1.2 (#993 PR-B): added the ``AnalysisResult`` envelope for async analysis jobs
#: (MC / sensitivity / global-SA) — additive, a new response shape (no existing model
#: changed).
#: 2.0 (#1436): MAJOR, because two fields are RETYPED. ``KpiCard.value`` becomes
#: ``Optional[float]`` (``null``, with ``display`` "undefined") and ``CaseResult.kpis``
#: becomes ``Dict[str, Optional[float]]`` for a KPI the engine reports as undefined, e.g.
#: an equity IRR with no root. Such a KPI was previously sent as a false ``0.0``; an
#: undefined KPI keeps its key with ``null``, so a missing key still means "not computed".
#: Owner decision 2026-10-26 ("Bump to 2.0"): the bump follows the policy above, and the
#: URL surface stays ``/v1`` because no client consumes it yet, so it was not re-cut.
#: 2.1 (#1494): MINOR, additive. ``POST /v1/run-pipeline`` gains the optional
#: ``kpis.project_irr_status`` (``computed`` | ``undefined`` | ``not_computed``). A project
#: IRR with no root in the solver's range is now ``null`` there and in ``CaseResult.kpis``,
#: where it was a false ``0.0``; both fields were already nullable, so no field is retyped.
#: 2.2 (#1629): MINOR, additive. ``POST /v1/run-pipeline`` gains the optional
#: ``manifest.native_capex`` (the authored native-CAPEX input and its conversion
#: provenance, schema 1.1 manifests only; the key is left out for a USD-authored run).
#: The bump also covers the optional ``DebtScheduleRow`` fields ``debt_period``,
#: ``operating_year`` and ``phase``, which #1640 added to the same response without one.
#: 2.3 (#1763, #1746 step 1): MINOR, additive. The capital-risk surface reports each IRR
#: metric over its defined trials and says so: ``CapitalRiskMetric`` gains the optional
#: ``defined_count``, ``total_count`` and ``coverage_note``, and ``CapitalRiskSurface``
#: gains ``irr_coverage_notes`` and ``hurdle_defined_count``. An MC job's
#: ``engine_result`` gains ``summary.<metric>.defined_count`` / ``excluded_count`` (and
#: ``coverage_note`` on an IRR that leaves trials out), ``project_irr_excluded_count``
#: and ``metadata.irr_coverage_notes``. No field is retyped or removed.
#: 2.4 (#1746 step 2): MINOR, additive. In an MC job's ``engine_result``, an IRR metric
#: that leaves trials out ranks them below every defined trial: a percentile that falls
#: on them is ``null`` and its ``min`` is ``null`` (``min`` was already ``null`` for a
#: metric with no defined trial), and the entry gains ``percentile_basis``,
#: ``percentile_bound``, ``min_defined`` and ``mean_basis``. ``engine_result`` is an
#: untyped mapping, so no response-model field is retyped or removed.
#: 2.5 (#1578): MINOR, additive; numbered after #1794's 2.3 and #1795's 2.4, which are
#: queued ahead of it. ``POST /v1/run-pipeline`` gains the optional top-level
#: ``capex_price_basis`` (the pipeline's automatic capex price-date escalation disclosure,
#: ``null`` unless a capex amount beside or instead of ``capex.usd_total`` was escalated).
#: No field is retyped. ``cost.capex_total_usd`` keeps its type; for a scenario with a
#: declared ``capex.price_basis`` its value is now the escalated total the engine financed.
#: 2.6 (#1815): MINOR, additive. ``KpiCard`` gains optional ``unit`` and ``CaseSurface``
#: gains optional ``run_manifest``, ``reliance_notice``, ``reliance_label``, and
#: ``section_dispositions`` so the wizard API surface carries the same run identity, unit
#: contracts, section dispositions, and F-5 non-reliance disclosure as the HTML/DBPL report
#: and executive workbook. No existing field is retyped or removed.
#: 2.7 (#1829): MINOR, additive. ``CaseSurface`` and ``api.pipeline_api.KpiBlock`` gain
#: optional ``equity_irr_caveat`` so the #1456 equity IRR ranking caveat reaches the wizard
#: case-surface API and web JSON KPI block. No existing field is retyped or removed.
#: 2.8 (#2008): MINOR, additive. Capital-risk metrics disclose their actual VaR
#: population and CVaR tail count/rule; the separate engine population contract is
#: carried through the capital-risk surface. No existing field is removed or retyped.
#: 2.9 (#2166): MINOR, additive. CapitalRiskSurface gains the optional canonical
#: cohort_content_id (normalized trial observations, not source authentication).
#: 3.0 (#2698): MAJOR, on the request side. A wind job for a scenario that states no
#: ``resource.losses`` must give ``losses``; before, one generic set applied to every
#: project. No response field changes. As for 2.0, the URL surface stays ``/v1``.
#: 4.0 (#2698): MAJOR, on the request side. ``scenario_variant`` is required: a request that
#: named no scenario took DutchBay's lender case. It now names any scenario listed in
#: ``conf/web_base_scenarios.yaml``. ``ppa_price_lkr_per_kwh`` and ``ppa_term_years`` may be
#: left out for a scenario that has none. A figure for a field that the scenario does not
#: have is refused, and so is an edit that would not change its result; a wind job lists
#: such edits in ``wind_assessment.provenance``. No response field changes. As for 2.0, the URL
#: surface stays ``/v1`` because no client consumes it yet.
#: 4.1 (#2959): MINOR, additive. ``CaseResult`` and ``RunPipelineResponse`` gain the
#: canonical governance fields ``hold_union``, ``report_go``, and ``non_reliance_notice``.
#: No existing field is removed or retyped.
API_CONTRACT_VERSION = "4.1"


def extract_hold_governance_fields(
    result: Mapping[str, Any],
) -> tuple[tuple[str, ...], bool, str]:
    """Extract fail-closed HOLD governance fields from a pipeline result mapping."""
    raw_holds = result.get("hold_union")
    if isinstance(raw_holds, Sequence) and not isinstance(raw_holds, (str, bytes)):
        cleaned = [
            str(h).strip() for h in raw_holds if isinstance(h, str) and h.strip()
        ]
        for required_hold in HOLD_UNION:
            if required_hold not in cleaned:
                cleaned.append(required_hold)
        hold_union = tuple(cleaned) if cleaned else HOLD_UNION
    else:
        hold_union = HOLD_UNION
    raw_go = result.get("report_go")
    report_go = False if hold_union else (raw_go if type(raw_go) is bool else False)
    raw_notice = result.get("non_reliance_notice")
    notice = (
        raw_notice
        if isinstance(raw_notice, str) and raw_notice.strip()
        else F5_NON_RELIANCE_NOTICE
    )
    return hold_union, report_go, notice


class WindAssessment(BaseModel):
    """Screening-grade wind-resource assessment surfaced alongside the finance KPIs.

    All three exceedance levels + capacity factors, resource provenance/grade, site
    metadata, the assessed data period, and the fitted wind statistics — so a wizard or
    iOS client can show the full P50/P75/P90 picture and its provenance (#993), not only
    the single P-level the finance case was billed off. Dict-typed sub-blocks (rather
    than deeply nested models) keep the contract additive and tolerant of extra
    provenance keys the producer may add over time.
    """

    p_levels_gwh: Dict[str, float] = Field(
        default_factory=dict,
        description="Net AEP by exceedance level (P50/P75/P90), in GWh.",
    )
    net_capacity_factor: Dict[str, float] = Field(
        default_factory=dict,
        description="Net capacity factor (decimal) by exceedance level.",
    )
    provenance: Dict[str, Any] = Field(
        default_factory=dict,
        description="Engine version, grade (screening/bankable), exceedance method, "
        "and uncertainty sigma.",
    )
    site: Dict[str, Any] = Field(
        default_factory=dict, description="Site metadata (name, lat, lon)."
    )
    data_period: Dict[str, Any] = Field(
        default_factory=dict,
        description="Assessed window (start, end, data points).",
    )
    wind_stats: Dict[str, float] = Field(
        default_factory=dict,
        description="Fitted wind statistics (mean wind speed, Weibull A and k).",
    )


class CaseResult(BaseModel):
    """Client-facing summary of a finance-case run.

    A focused projection of the canonical pipeline result for the ``POST /v1/cases``
    wizard surface — the lender KPIs plus the audit manifest. (The full
    annual-cashflow / debt-schedule detail is available via the lower-level
    ``/v1/run-pipeline`` route.)
    """

    status: str = Field(..., description="'success' or an error status.")
    scenario_variant: str = Field(..., description="Base variant the run started from.")
    kpis: Dict[str, Optional[float]] = Field(
        default_factory=dict,
        description=(
            "Flat lender KPIs (project_irr, equity_irr, min_dscr, ...). A KPI the engine "
            "reports as undefined (e.g. an equity or project IRR with no root) is null, "
            "never 0.0; an absent key means the KPI was not computed (#1436, #1494)."
        ),
    )
    run_manifest: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Audit manifest (config hash, engine version, commit).",
    )
    contract_version: str = Field(
        default=API_CONTRACT_VERSION,
        description="Public API contract version this response conforms to (#841).",
    )
    wind_assessment: Optional[WindAssessment] = Field(
        default=None,
        description="Full screening-grade wind assessment (all P50/P75/P90 + provenance "
        "+ site + data period + wind stats) — present on async wind-job results, absent "
        "on plain finance cases (#993).",
    )
    hold_union: tuple[str, ...] = Field(
        default=HOLD_UNION,
        description="Active governance HOLD identifiers preserved on this output.",
    )
    report_go: bool = Field(
        default=False,
        description="Whether release/report reliance is authorized (False while HOLDs are active).",
    )
    non_reliance_notice: str = Field(
        default=F5_NON_RELIANCE_NOTICE,
        description="Canonical active-HOLD non-reliance disclosure.",
    )

    @model_validator(mode="after")
    def _enforce_active_hold_governance(self) -> "CaseResult":
        present = {
            h.strip() for h in self.hold_union if isinstance(h, str) and h.strip()
        }
        missing = [h for h in HOLD_UNION if h not in present]
        if missing:
            raise ValueError(
                f"CaseResult.hold_union is missing active HOLD identifiers: {missing}"
            )
        if self.hold_union and self.report_go:
            raise ValueError(
                "CaseResult.report_go cannot be True while HOLD identifiers are active"
            )
        if not isinstance(self.non_reliance_notice, str) or not (
            self.non_reliance_notice.strip()
        ):
            raise ValueError(
                "CaseResult.non_reliance_notice must be a non-empty disclosure string"
            )
        check_no_hold_withdrawal(
            self.non_reliance_notice, "app.api.responses.CaseResult"
        )
        return self

    @classmethod
    def from_pipeline_result(
        cls,
        result: Mapping[str, Any],
        *,
        scenario_variant: str,
        wind_assessment: Optional[WindAssessment] = None,
    ) -> "CaseResult":
        """Project a canonical pipeline result dict into a ``CaseResult``.

        ``wind_assessment`` is threaded through unchanged when the caller (the async
        wind-job runner) has one; it defaults to ``None`` for plain finance cases.
        """
        raw_kpis = result.get("kpis") or {}
        raw_statuses = raw_kpis.get("kpi_statuses")
        statuses = raw_statuses if isinstance(raw_statuses, Mapping) else {}
        status_aliases = {"npv": "project_npv"}
        # Numeric KPIs, plus any the engine reports as undefined (``None``) carried as
        # null so they stay distinguishable from "not computed" (absent) (#1436, #2914).
        kpis: Dict[str, Optional[float]] = {}
        for k, v in raw_kpis.items():
            key = str(k)
            status = statuses.get(key)
            if status is None and key in status_aliases:
                status = statuses.get(status_aliases[key])
            if status == "not_computed":
                continue
            if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
                kpis[key] = None if v is None else float(v)
        manifest = result.get("run_manifest")
        hold_union, report_go, non_reliance_notice = extract_hold_governance_fields(
            result
        )
        return cls(
            status=str(result.get("status", "unknown")),
            scenario_variant=scenario_variant,
            kpis=kpis,
            run_manifest=dict(manifest) if isinstance(manifest, Mapping) else None,
            wind_assessment=wind_assessment,
            hold_union=hold_union,
            report_go=report_go,
            non_reliance_notice=non_reliance_notice,
        )


class AnalysisResult(BaseModel):
    """Client-facing envelope for an async analysis job (#993 PR-B).

    A thin, self-describing wrapper delivered inside a ``JobRecord.result`` so a
    wizard or iOS client can tell WHICH analysis it is (``mc`` or ``tornado`` now;
    ``morris`` follows) and which metric it focused, without sniffing the engine's
    keys. The engine's own serialised result — ``MonteCarloResult.model_dump()``,
    ``SensitivitySuite.model_dump()`` or, later, the ``run_morris`` dict — is carried
    verbatim under ``engine_result``. A dict-typed ``engine_result`` (rather than a
    per-engine model) keeps the contract additive and tolerant of the extra keys each
    engine emits (percentiles, provenance metadata such as ``base_outside_bounds`` /
    ``degenerate_sweep``, ...), which the client surfaces as-is.

    The analysis runs on the freshly ASSESSED screening case (the live capacity
    factor, not the stale form input — #993), so this is screening-grade risk
    analytics, never a bankable re-pin.
    """

    analysis_type: str = Field(
        ...,
        description="Which analysis produced this result: 'mc' | 'tornado' | 'morris'.",
    )
    metric: str = Field(
        ..., description="The focal metric the analysis targeted (e.g. 'project_irr')."
    )
    scenario_variant: str = Field(
        ..., description="Base variant the assessed case was built on."
    )
    engine_result: Dict[str, Any] = Field(
        default_factory=dict,
        description="The analysis engine's serialised result, carried verbatim.",
    )
    contract_version: str = Field(
        default=API_CONTRACT_VERSION,
        description="Public API contract version this response conforms to (#841).",
    )
