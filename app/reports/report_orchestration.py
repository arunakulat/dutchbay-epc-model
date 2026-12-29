"""Typed orchestration seams for lender-report construction.

The report request used to fuse one finance run, three supplemental sensitivity
sweeps, context assembly, and rendering in one API helper.  This module keeps
those responsibilities explicit without moving report-only fields into the
canonical analytics contracts:

* :func:`run_report_case` performs the one canonical finance run;
* :func:`compute_report_sensitivity` performs the optional tornado, Morris, and
  PAWN work and records its evaluation profile; and
* :func:`build_report_context_from_case` is pure assembly from already-computed
  inputs; and
* :func:`report_case_from_pipeline_result` wraps a finance result the batch CLI already
  computed, so the command-line lender report (#1752) reuses this seam rather than a second
  orchestrator.

Production retains the historical Morris and PAWN settings.  The smaller
ordinary profile is an explicit test/contract option; no production route
selects it implicitly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping, Optional, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from analytics.capital_risk_layer_v14 import CapitalRiskReport
from analytics.contracts_v14 import TwoFactorInteractionGrid
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from app.api.responses import CaseResult
from app.models.inputs import CaseRequestInputs
from app.reports.assembly_provenance import AssemblyProvenance
from app.reports.report_model import (
    AepResourceSensitivityBlock,
    CapitalStructureBlock,
    CostStorageBlock,
    LenderSensitivityBlock,
    ReportContext,
    ResourceTrendBlock,
    SectionNotRun,
    TechComparisonBlock,
    WhatIfLenderRiskBlock,
    build_report_context,
)
from app.services.form_edits import refuse_edits_without_effect
from app.services.pipeline_service import run_finance_case
from app.services.report_global_sa import (
    GlobalSABlock,
    compute_report_global_sa,
    compute_report_global_sa_pawn,
)
from app.services.report_tornado import TornadoBlock, compute_report_tornado

ReportSensitivityMethod = Literal["tornado", "morris", "pawn"]
ReportSensitivityOutcome = Literal["completed", "partial", "degraded"]
FinanceRunner = Callable[[Mapping[str, Any]], Mapping[str, Any]]
TornadoComputer = Callable[..., Optional[TornadoBlock]]
GlobalSAComputer = Callable[..., Optional[GlobalSABlock]]


@dataclass(frozen=True)
class ReportCaseData:
    """Finance result and deterministic inputs needed to assemble a report.

    ``generated_at`` is supplied by the caller so this seam is deterministic in
    tests; the API stamps its production timestamp at the request boundary.
    ``inputs`` is the wizard submission on the API route and ``None`` on the batch CLI
    route (#1752), which starts from a scenario file. The assumptions register is built
    from the wizard inputs, so on the CLI route it is empty (``_build_assumptions``
    returns no rows for ``None``) and the report prints no register.
    """

    inputs: Optional[CaseRequestInputs]
    scenario_config: Mapping[str, Any]
    run_result: Mapping[str, Any]
    case_result: CaseResult
    generated_at: str


@dataclass(frozen=True)
class ReportSensitivityProfile:
    """Config-first evaluation controls for report sensitivity composition."""

    name: str
    tornado_evaluations: int
    morris_trajectories: int
    pawn_evaluations: int
    pawn_slices: int


# Historical production defaults from app.services.report_global_sa.  These are
# deliberately not reduced by TEST-04.
PRODUCTION_REPORT_SENSITIVITY_PROFILE = ReportSensitivityProfile(
    name="production_full",
    tornado_evaluations=15,
    morris_trajectories=16,
    pawn_evaluations=256,
    pawn_slices=10,
)

# Six canonical global-SA drivers produce 4 * (6 + 1) + 128 Morris/PAWN
# evaluations.  Together with the seven-driver OAT tornado (15 evaluations),
# the representative lender scenario remains at 171, below TEST-03's 200 cap.
ORDINARY_REPORT_SENSITIVITY_PROFILE = ReportSensitivityProfile(
    name="ordinary_bounded",
    tornado_evaluations=15,
    morris_trajectories=4,
    pawn_evaluations=128,
    pawn_slices=10,
)


class ReportSensitivityMethodMetadata(BaseModel):
    """Evaluation accounting for one report sensitivity method."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    method: ReportSensitivityMethod
    requested_evaluations: int = Field(ge=0)
    effective_evaluations: Optional[int] = Field(default=None, ge=0)
    outcome: ReportSensitivityOutcome


class ReportSensitivityBundle(BaseModel):
    """Report-local tornado, Morris, and PAWN outputs with execution metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: str
    methods: tuple[ReportSensitivityMethodMetadata, ...]
    requested_evaluations: int = Field(ge=0)
    effective_evaluations: Optional[int] = Field(default=None, ge=0)
    tornado: Optional[TornadoBlock] = None
    morris: Optional[GlobalSABlock] = None
    pawn: Optional[GlobalSABlock] = None

    @model_validator(mode="after")
    def _validate_evaluation_totals(self) -> "ReportSensitivityBundle":
        """Keep aggregate counts tied to their per-method evidence."""
        methods = [entry.method for entry in self.methods]
        if len(methods) != len(set(methods)):
            raise ValueError("report sensitivity methods must be unique")
        if set(methods) != {"tornado", "morris", "pawn"}:
            raise ValueError(
                "report sensitivity methods must contain exactly tornado, morris, and pawn"
            )
        requested = sum(entry.requested_evaluations for entry in self.methods)
        known_effective = [
            entry.effective_evaluations
            for entry in self.methods
            if entry.effective_evaluations is not None
        ]
        effective = (
            sum(known_effective) if len(known_effective) == len(self.methods) else None
        )
        if self.requested_evaluations != requested:
            raise ValueError(
                "requested_evaluations must equal the sum of method metadata"
            )
        if self.effective_evaluations != effective:
            raise ValueError(
                "effective_evaluations must equal the sum of method metadata"
            )
        return self


def run_report_case(
    inputs: CaseRequestInputs,
    *,
    generated_at: str,
    finance_runner: FinanceRunner = run_finance_case,
) -> ReportCaseData:
    """Run one canonical finance case and return its typed report inputs.

    Engine validation and integrity exceptions intentionally propagate to the
    API boundary, where they retain the established deterministic HTTP 400 map.
    """
    scenario = inputs.to_scenario_config()
    run_result = finance_runner(scenario)
    refuse_edits_without_effect(
        inputs, run_result, lambda other: finance_runner(other.to_scenario_config())
    )
    case_result = CaseResult.from_pipeline_result(
        run_result, scenario_variant=inputs.scenario_variant
    )
    return ReportCaseData(
        inputs=inputs,
        scenario_config=scenario,
        run_result=run_result,
        case_result=case_result,
        generated_at=generated_at,
    )


def report_case_from_pipeline_result(
    run_result: Mapping[str, Any],
    *,
    scenario_config: Mapping[str, Any],
    scenario_variant: str,
    generated_at: str,
) -> ReportCaseData:
    """Wrap a finance result the batch CLI already computed (#1752).

    The CLI has run the canonical pipeline on the scenario file before any emitter runs, so
    the report reuses that result rather than running the case a second time.
    """
    return ReportCaseData(
        inputs=None,
        scenario_config=scenario_config,
        run_result=run_result,
        case_result=CaseResult.from_pipeline_result(
            run_result, scenario_variant=scenario_variant
        ),
        generated_at=generated_at,
    )


def global_sa_driver_count(scenario_config: Mapping[str, Any]) -> int:
    """Count sweepable authored global-SA drivers for evaluation accounting."""
    monte_carlo = scenario_config.get("monte_carlo") or scenario_config.get(
        "Monte_Carlo"
    )
    if not isinstance(monte_carlo, Mapping):
        return 0
    parameters = monte_carlo.get("parameters")
    if not isinstance(parameters, (list, tuple)):
        return 0
    return sum(
        1
        for parameter in parameters
        if isinstance(parameter, Mapping)
        and str(parameter.get("distribution", parameter.get("kind", "uniform")))
        != "fx_calibrated"
        and parameter.get("low", parameter.get("min")) is not None
        and parameter.get("high", parameter.get("max")) is not None
    )


def _method_metadata(
    *,
    method: ReportSensitivityMethod,
    requested: int,
    effective: Optional[int],
    outcome: ReportSensitivityOutcome,
) -> ReportSensitivityMethodMetadata:
    """Build one method-accounting row without inventing degraded-run counts."""
    return ReportSensitivityMethodMetadata(
        method=method,
        requested_evaluations=max(0, requested),
        effective_evaluations=(None if effective is None else max(0, effective)),
        outcome=outcome,
    )


def compute_report_sensitivity(
    scenario_config: Mapping[str, Any],
    *,
    profile: ReportSensitivityProfile = PRODUCTION_REPORT_SENSITIVITY_PROFILE,
    tornado_computer: TornadoComputer = compute_report_tornado,
    morris_computer: GlobalSAComputer = compute_report_global_sa,
    pawn_computer: GlobalSAComputer = compute_report_global_sa_pawn,
) -> ReportSensitivityBundle:
    """Compute typed supplemental report sensitivity under an explicit profile.

    The adapters retain their established best-effort behavior: a failed or
    unusable supplemental method returns ``None`` without sinking the core
    report.  Evaluation metadata remains explicit so ordinary and qualification
    tests can prove which profile they selected.
    """
    tornado = tornado_computer(scenario_config)
    morris = morris_computer(
        scenario_config, n_trajectories=profile.morris_trajectories
    )
    pawn = pawn_computer(
        scenario_config,
        n=profile.pawn_evaluations,
        s=profile.pawn_slices,
    )

    # Requested work is profile evidence and survives the adapter's CASPER degrade
    # path. Renderable output is not an execution counter: a runner can complete
    # evaluations and subsequently return None because its metric was flagged or its
    # rows were unusable. In that case the effective count is truthfully unknown.
    tornado_requested = profile.tornado_evaluations
    tornado_effective = 1 + 2 * len(tornado.rows) if tornado is not None else None
    if tornado is None:
        tornado_outcome: ReportSensitivityOutcome = "degraded"
    elif tornado.has_undefined:
        has_any_defined_point = (not tornado.undefined_base) or any(
            row.low_case is not None or row.high_case is not None
            for row in tornado.rows
        )
        tornado_outcome = "partial" if has_any_defined_point else "degraded"
    else:
        tornado_outcome = "completed"

    driver_count = global_sa_driver_count(scenario_config)
    morris_requested = profile.morris_trajectories * (driver_count + 1)
    morris_effective = (
        int(morris.n_runs) if morris is not None and morris.n_runs is not None else None
    )
    pawn_requested = profile.pawn_evaluations
    pawn_effective = (
        int(pawn.n_runs) if pawn is not None and pawn.n_runs is not None else None
    )

    methods = (
        _method_metadata(
            method="tornado",
            requested=tornado_requested,
            effective=tornado_effective,
            outcome=tornado_outcome,
        ),
        _method_metadata(
            method="morris",
            requested=morris_requested,
            effective=morris_effective,
            outcome="completed" if morris is not None else "degraded",
        ),
        _method_metadata(
            method="pawn",
            requested=pawn_requested,
            effective=pawn_effective,
            outcome="completed" if pawn is not None else "degraded",
        ),
    )
    return ReportSensitivityBundle(
        profile=profile.name,
        methods=methods,
        requested_evaluations=sum(row.requested_evaluations for row in methods),
        effective_evaluations=(
            sum(
                row.effective_evaluations
                for row in methods
                if row.effective_evaluations is not None
            )
            if all(row.effective_evaluations is not None for row in methods)
            else None
        ),
        tornado=tornado,
        morris=morris,
        pawn=pawn,
    )


def tornado_not_computed_reason(sensitivity: ReportSensitivityBundle) -> Optional[str]:
    """Return why the report has no tornado to print, or ``None`` when it has one (#1818).

    The template renders the tornado only with driver rows, so this is ``None`` exactly when
    the tornado section renders. The reason names the method outcome the bundle recorded, so
    a reader can tell "no sensitivity" from "sensitivity not run".
    """
    tornado = sensitivity.tornado
    if tornado is not None and tornado.rows:
        return None
    outcome = next(
        (entry.outcome for entry in sensitivity.methods if entry.method == "tornado"),
        "degraded",
    )
    return (
        "not computed: the one-at-a-time sweep returned no usable driver rows "
        f"(outcome: {outcome})"
    )


def build_report_context_from_case(
    report_case: ReportCaseData,
    sensitivity: ReportSensitivityBundle,
    *,
    capital_risk: Optional[CapitalRiskReport] = None,
    interaction_grid: Optional[TwoFactorInteractionGrid] = None,
    tech_comparison: Optional[TechComparisonBlock] = None,
    grid_screen: Optional[Any] = None,
    resource_trend: Optional[Union[ResourceTrendBlock, Mapping[str, Any]]] = None,
    sections_not_run: Sequence[SectionNotRun] = (),
    aep_resource_sensitivity: Optional[AepResourceSensitivityBlock] = None,
    capital_structure: Optional[CapitalStructureBlock] = None,
    lender_sensitivities: Optional[LenderSensitivityBlock] = None,
    cost_storage: Optional[CostStorageBlock] = None,
    what_if_lender_risk: Optional[WhatIfLenderRiskBlock] = None,
    assembly_provenance: Optional[AssemblyProvenance] = None,
) -> ReportContext:
    """Assemble a render-ready context from already-computed typed inputs.

    ``capital_risk``, ``interaction_grid``, ``tech_comparison``, ``grid_screen``,
    ``resource_trend``, ``sections_not_run``, ``aep_resource_sensitivity`` (#1615 step B),
    ``capital_structure`` (#1825 slice i), ``lender_sensitivities`` (#1825 slice ii),
    ``cost_storage`` (#1825 slice iii) and ``what_if_lender_risk`` (#1825 slice iv) are
    supplied only by the batch CLI's lender report (#1752 / #3039); the API route passes none.

    Every lender report built through this seam carries the F-5 non-reliance notice on its
    cover and beside its sensitivities, and says when its tornado was not computed (#1818).
    """
    result = report_case.run_result
    context = build_report_context(
        report_case.case_result,
        generated_at=report_case.generated_at,
        inputs=report_case.inputs,
        scenario_config=report_case.scenario_config,
        debt_result=result.get("debt_result"),
        annual_rows=result.get("annual_rows"),
        tornado=sensitivity.tornado,
        global_sa=sensitivity.morris,
        global_sa_pawn=sensitivity.pawn,
        capital_risk=capital_risk,
        interaction_grid=interaction_grid,
        tech_comparison=tech_comparison,
        grid_screen=grid_screen,
        resource_trend=resource_trend,
        run_result=result,
        assembly_provenance=assembly_provenance,
    )
    update: dict[str, Any] = {
        "f5_notice": EXECUTIVE_WORKBOOK_F5_CAVEAT,
        "tornado_not_computed": tornado_not_computed_reason(sensitivity),
    }
    if sections_not_run:
        update["sections_not_run"] = list(sections_not_run)
    if aep_resource_sensitivity is not None:
        update["aep_resource_sensitivity"] = aep_resource_sensitivity
    if capital_structure is not None:
        update["capital_structure"] = capital_structure
    if lender_sensitivities is not None:
        update["lender_sensitivities"] = lender_sensitivities
    if cost_storage is not None:
        update["cost_storage"] = cost_storage
    if what_if_lender_risk is not None:
        update["what_if_lender_risk"] = what_if_lender_risk
    return context.model_copy(update=update)
