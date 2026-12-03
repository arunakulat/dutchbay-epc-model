"""Canonical hub-height financial evaluation and candidate ranking (CAMP-03D).

Promotes research references #2082 (fail-loud WACC and computed equity IRR) and
#2076 (candidate ranking contract) into a production-facing, typed, config-first,
default-off interface backed by the canonical evaluation gateway
(:func:`analytics.evaluation_v14.evaluate_with_overrides`) and canonical NPV
replay kernel (:func:`finance.irr.project_npv_from_cfads`).

Key invariants:
1. Default-off opt-in via ``hub_height_finance.enabled``; when enabled, any
   missing or inconsistent prerequisite fails loudly.
2. Explicit common, owner-reviewed fixed WACC, discount rate, prudential spread,
   valuation currency, ISO valuation date, and economic horizon.
3. Engineering feasibility gate strictly precedes financial evaluation and
   ranking: known ``FAIL`` excludes a candidate; any unresolved potentially
   feasible ``BLOCKED`` candidate prevents designation of an optimum.
4. Refuses fallback-zero, defaulted, disabled, failed, unreliable, or
   mismatched equity IRR and verifies manifest ``config_sha256`` and CFADS NPV
   replay parity on every evaluated candidate.
5. Ranks comparable feasible candidates by common after-tax unlevered project
   NPV descending, supported by equity IRR/NPV, LCOE, min DSCR, LLCR, and a
   nondominated Pareto frontier. Never pools heterogeneous valuation bases or
   averages IRRs.

All outputs remain ``SCREENING_ONLY`` and finance-ineligible.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import Enum
from math import isclose, isfinite
from typing import Any

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_manifest import config_sha256

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class EngineeringGateDisposition(str, Enum):
    """Engineering feasibility disposition supplied prior to financial ranking."""

    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ValuationBasis:
    """Explicit common, owner-reviewed valuation basis for financial comparison.

    Attributes:
        basis_id: Unique valuation basis identifier.
        owner_review_ref: Explicit owner-review or governance record reference.
        discount_rate: Common fixed nominal discount rate as a decimal in ``(0, 1)``.
        prudential_spread_bps: Explicit prudential spread in basis points (``>= 0``).
        valuation_currency: 3-letter uppercase ISO valuation currency (e.g. ``USD``).
        valuation_date: Explicit ISO calendar date ``YYYY-MM-DD``.
        economic_horizon_years: Positive whole-year economic evaluation horizon.
    """

    basis_id: str
    owner_review_ref: str
    discount_rate: float
    prudential_spread_bps: float
    valuation_currency: str
    valuation_date: str
    economic_horizon_years: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "basis_id": self.basis_id,
            "owner_review_ref": self.owner_review_ref,
            "discount_rate": self.discount_rate,
            "prudential_spread_bps": self.prudential_spread_bps,
            "valuation_currency": self.valuation_currency,
            "valuation_date": self.valuation_date,
            "economic_horizon_years": self.economic_horizon_years,
        }


@dataclass(frozen=True)
class FinancialCandidateSpec:
    """One hub-height candidate entering the financial screening gate."""

    candidate_id: str
    capex_usd: float
    capacity_factor_pct: float
    engineering_disposition: EngineeringGateDisposition
    engineering_evidence_id: str
    opex_usd_per_year: float | None = None


@dataclass(frozen=True)
class CandidateFinancialValuation:
    """Validated canonical financial outputs for one engineering-feasible candidate."""

    candidate_id: str
    basis_id: str
    owner_review_ref: str
    valuation_currency: str
    valuation_date: str
    economic_horizon_years: int
    config_sha256: str
    engine_version: str
    git_sha: str
    project_npv_usd: float
    project_npv_prudential_usd: float | None
    equity_npv_usd: float
    equity_irr: float
    min_dscr: float
    llcr: float | None
    lcoe_usd_per_mwh: float | None
    engineering_evidence_id: str
    finance_eligible: bool = False
    approval_claim: bool = False
    evidence_grade: str = "SCREENING_ONLY"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "candidate_id": self.candidate_id,
            "basis_id": self.basis_id,
            "owner_review_ref": self.owner_review_ref,
            "valuation_currency": self.valuation_currency,
            "valuation_date": self.valuation_date,
            "economic_horizon_years": self.economic_horizon_years,
            "config_sha256": self.config_sha256,
            "engine_version": self.engine_version,
            "git_sha": self.git_sha,
            "project_npv_usd": self.project_npv_usd,
            "project_npv_prudential_usd": self.project_npv_prudential_usd,
            "equity_npv_usd": self.equity_npv_usd,
            "equity_irr": self.equity_irr,
            "min_dscr": self.min_dscr,
            "llcr": self.llcr,
            "lcoe_usd_per_mwh": self.lcoe_usd_per_mwh,
            "engineering_evidence_id": self.engineering_evidence_id,
            "finance_eligible": self.finance_eligible,
            "approval_claim": self.approval_claim,
            "evidence_grade": self.evidence_grade,
        }


@dataclass(frozen=True)
class ExcludedFinancialCandidate:
    """Candidate excluded prior to financial ranking due to engineering disposition."""

    candidate_id: str
    engineering_disposition: EngineeringGateDisposition
    engineering_evidence_id: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "candidate_id": self.candidate_id,
            "engineering_disposition": self.engineering_disposition.value,
            "engineering_evidence_id": self.engineering_evidence_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class HubHeightFinancialRankingReport:
    """Common-basis financial ranking and Pareto report for hub-height candidates.

    ``best`` is ``None`` and ``optimum_selection_allowed`` is ``False`` whenever
    screening is disabled, no feasible candidate exists, or any non-failed
    candidate remains ``BLOCKED``.
    """

    enabled: bool
    basis: ValuationBasis | None
    baseline_candidate_id: str | None
    ranked: tuple[CandidateFinancialValuation, ...]
    pareto_frontier: tuple[CandidateFinancialValuation, ...]
    excluded: tuple[ExcludedFinancialCandidate, ...]
    best: CandidateFinancialValuation | None
    complete: bool
    optimum_selection_allowed: bool
    finance_eligible: bool = False
    approval_claim: bool = False
    evidence_grade: str = "SCREENING_ONLY"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a deterministic JSON-compatible mapping."""
        return {
            "enabled": self.enabled,
            "basis": self.basis.to_dict() if self.basis is not None else None,
            "baseline_candidate_id": self.baseline_candidate_id,
            "ranked": [item.to_dict() for item in self.ranked],
            "pareto_frontier": [item.to_dict() for item in self.pareto_frontier],
            "excluded": [item.to_dict() for item in self.excluded],
            "best": self.best.to_dict() if self.best is not None else None,
            "complete": self.complete,
            "optimum_selection_allowed": self.optimum_selection_allowed,
            "finance_eligible": self.finance_eligible,
            "approval_claim": self.approval_claim,
            "evidence_grade": self.evidence_grade,
        }


def _require_mapping(raw: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label}: missing mapping")
    return raw


def _require_identifier(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label}: missing non-empty identifier")
    return raw


def _require_number(raw: Any, label: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not isfinite(raw):
        raise ValueError(f"{label}: missing or non-finite numeric value")
    return float(raw)


def _optional_number(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) and isfinite(raw):
        return float(raw)
    return None


def _require_iso_date(raw: Any, label: str) -> str:
    text = _require_identifier(raw, label)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label}: must be an ISO date YYYY-MM-DD") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"{label}: must be an ISO date YYYY-MM-DD")
    return text


def _require_currency(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not _CURRENCY_RE.match(raw):
        raise ValueError(f"{label}: must be a 3-letter uppercase ISO currency code")
    if raw != "USD":
        raise ValueError(
            f"{label}: only 'USD' numeraire is supported by canonical v14 outputs, got {raw!r}"
        )
    return raw


def _require_equal(a: float, b: float, label: str) -> None:
    if not isclose(a, b, rel_tol=1e-10, abs_tol=1e-7):
        raise ValueError(f"{label}: inconsistent calculation basis or result")


def hub_height_finance_screening_enabled(config: Mapping[str, Any]) -> bool:
    """Return whether opt-in hub-height financial screening is enabled (default-off).

    Reads ``config["hub_height_finance"]["enabled"]``. Absent section or absent
    ``enabled`` key returns ``False``; non-boolean values fail loudly.
    """
    section = config.get("hub_height_finance")
    if section is None:
        return False
    block = _require_mapping(section, "hub_height_finance")
    raw = block.get("enabled", False)
    if not isinstance(raw, bool):
        raise ValueError("hub_height_finance.enabled must be a boolean")
    return raw


def validate_valuation_basis(config: Mapping[str, Any], basis: ValuationBasis) -> None:
    """Enforce explicit owner-reviewed fixed WACC, prudential spread, and horizon.

    Refuses undeclared, non-fixed, or decorative WACC configurations before the
    canonical evaluation gateway is invoked.
    """
    _require_identifier(basis.basis_id, "valuation basis_id")
    _require_identifier(basis.owner_review_ref, "owner_review_ref")
    _require_currency(basis.valuation_currency, "valuation_currency")
    _require_iso_date(basis.valuation_date, "valuation_date")
    if (
        type(basis.economic_horizon_years) is not int
        or basis.economic_horizon_years <= 0
    ):
        raise ValueError("economic_horizon_years must be a positive integer")

    rate = _require_number(basis.discount_rate, "common discount_rate")
    if not 0.0 < rate < 1.0:
        raise ValueError("common discount_rate must be a decimal fraction in (0, 1)")
    spread_bps = _require_number(
        basis.prudential_spread_bps, "explicit prudential_spread_bps"
    )
    if spread_bps < 0.0:
        raise ValueError("prudential_spread_bps must be non-negative")

    wacc = _require_mapping(config.get("wacc"), "explicit WACC")
    if wacc.get("mode") != "fixed" or wacc.get("drives_discount_rate") is not True:
        raise ValueError("explicit fixed WACC must drive the discount rate")
    _require_equal(
        _require_number(wacc.get("discount_rate"), "explicit WACC discount_rate"),
        rate,
        "WACC discount_rate",
    )
    _require_equal(
        _require_number(
            wacc.get("prudential_spread_bps"), "explicit prudential spread"
        ),
        spread_bps,
        "prudential_spread_bps",
    )

    returns = _require_mapping(config.get("returns"), "returns")
    _require_equal(
        _require_number(
            returns.get("project_discount_rate"), "declared project_discount_rate"
        ),
        rate,
        "declared project_discount_rate",
    )

    project = _require_mapping(config.get("project"), "project")
    life = project.get("life_years")
    if type(life) is not int or life != basis.economic_horizon_years:
        raise ValueError(
            f"economic horizon mismatch: config project.life_years={life!r}, "
            f"expected {basis.economic_horizon_years}"
        )
    op_years = project.get("operating_years")
    if op_years is not None and (
        type(op_years) is not int or op_years != basis.economic_horizon_years
    ):
        raise ValueError(
            f"economic horizon mismatch: config project.operating_years={op_years!r}, "
            f"expected {basis.economic_horizon_years}"
        )
    if project.get("capacity_factor") is not None:
        raise ValueError(
            "conflicting project.capacity_factor alongside project.capacity_factor_pct"
        )
    capex_cfg = config.get("capex")
    if isinstance(capex_cfg, Mapping):
        if capex_cfg.get("derive_from_breakdown") is True:
            raise ValueError(
                "capex.derive_from_breakdown=True is not supported with candidate capex_usd override"
            )
        if capex_cfg.get("price_basis") is not None:
            raise ValueError(
                "capex.price_basis escalation is not supported with candidate capex_usd override"
            )
    if config.get("taxes_indirect") is not None:
        raise ValueError(
            "taxes_indirect is not supported without explicit levy-inclusive CAPEX/OPEX reconciliation"
        )


def _derive_discounted_lcoe_usd_per_mwh(
    *,
    annual_rows: list[Any],
    capex_usd: float,
    discount_rate: float,
    construction_years: int,
) -> float | None:
    """Derive canonical pre-VAT/pre-levy discounted LCOE (USD/MWh) from ``net_kwh`` and ``opex_usd``."""
    pv_opex = 0.0
    pv_mwh = 0.0
    for idx, raw_row in enumerate(annual_rows, start=1):
        row = _require_mapping(raw_row, "annual row")
        net_kwh = _optional_number(row.get("net_kwh"))
        opex_usd = _optional_number(row.get("opex_usd"))
        if net_kwh is None or opex_usd is None:
            return None
        gen_mwh = net_kwh / 1000.0
        df = (1.0 + discount_rate) ** (construction_years + idx)
        pv_mwh += gen_mwh / df
        pv_opex += opex_usd / df
    if pv_mwh <= 0.0:
        return None
    return (capex_usd + pv_opex) / pv_mwh


def validate_canonical_financial_result(
    result: Mapping[str, Any],
    candidate: FinancialCandidateSpec,
    basis: ValuationBasis,
) -> CandidateFinancialValuation:
    """Validate final canonical gateway outputs, manifest identity, IRR, and NPV replay.

    Refuses fallback-zero, defaulted, disabled, failed, unreliable, or mismatched
    equity IRR and confirms exact ``project_npv_from_cfads`` cashflow replay parity.
    """
    if result.get("status") != "success" or result.get("validation_mode") != "strict":
        raise ValueError("strict canonical evaluation unsuccessful")

    scenario = _require_mapping(result.get("scenario_result"), "scenario_result")
    config = _require_mapping(scenario.get("config"), "resolved scenario config")
    validate_valuation_basis(config, basis)

    manifest = _require_mapping(result.get("run_manifest"), "run_manifest")
    digest = _require_identifier(
        manifest.get("config_sha256"), "run_manifest.config_sha256"
    )
    if digest != config_sha256(config):
        raise ValueError("resolved configuration digest mismatch")
    if manifest.get("validation_mode") != "strict":
        raise ValueError("manifest validation mode is not strict")

    capex = _require_mapping(config.get("capex"), "resolved CAPEX")
    project = _require_mapping(config.get("project"), "resolved project")
    _require_equal(
        _require_number(capex.get("usd_total"), "resolved CAPEX"),
        candidate.capex_usd,
        "resolved CAPEX",
    )
    _require_equal(
        _require_number(project.get("capacity_factor_pct"), "resolved capacity factor"),
        candidate.capacity_factor_pct,
        "resolved capacity factor",
    )

    kpis = _require_mapping(result.get("kpis"), "kpis")
    _require_equal(
        _require_number(kpis.get("discount_rate_used"), "used discount rate"),
        basis.discount_rate,
        "used discount rate",
    )

    expected_prudential_rate = (
        basis.discount_rate + basis.prudential_spread_bps / 10_000.0
    )
    wacc_out = scenario.get("wacc")
    if isinstance(wacc_out, Mapping):
        base_wacc = wacc_out.get("base")
        if isinstance(base_wacc, Mapping) and base_wacc.get("wacc_nominal") is not None:
            _require_equal(
                _require_number(
                    base_wacc.get("wacc_nominal"), "scenario WACC base.wacc_nominal"
                ),
                basis.discount_rate,
                "scenario WACC base.wacc_nominal",
            )
        if wacc_out.get("prudential_rate") is not None:
            _require_equal(
                _require_number(
                    wacc_out.get("prudential_rate"), "scenario WACC prudential_rate"
                ),
                expected_prudential_rate,
                "scenario WACC prudential_rate",
            )

    equity_dist = _require_mapping(
        result.get("equity_distribution"), "equity_distribution"
    )
    if equity_dist.get("status") != "computed":
        raise ValueError("equity distribution waterfall was not computed")
    summary = _require_mapping(equity_dist.get("equity_summary"), "equity_summary")
    source = _require_identifier(
        summary.get("equity_investment_source"), "equity_investment_source"
    )
    if source == "defaulted":
        raise ValueError("defaulted equity investment refused")

    irr = _require_number(summary.get("equity_irr"), "computed equity IRR")
    if summary.get("equity_irr_ranks_reliably") is not True:
        raise ValueError("equity IRR ranking is not reliable")
    _require_equal(
        _require_number(kpis.get("equity_irr"), "raw KPI equity IRR"),
        irr,
        "equity IRR parity",
    )

    equity_npv = _require_number(summary.get("equity_npv"), "computed equity NPV")
    _require_equal(
        _require_number(kpis.get("equity_npv"), "raw KPI equity NPV"),
        equity_npv,
        "equity NPV parity",
    )

    rows = result.get("annual_rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing annual CFADS rows")
    if len(rows) != basis.economic_horizon_years:
        raise ValueError("annual CFADS row count does not match economic horizon")
    cfads = [
        _require_number(
            _require_mapping(row, "annual row").get("cfads_usd"), "CFADS USD"
        )
        for row in rows
    ]

    debt = _require_mapping(result.get("debt_result"), "debt_result")
    construction_years = debt.get("construction_years")
    if type(construction_years) is not int or construction_years < 0:
        raise ValueError("missing or invalid construction_years in debt_result")

    from finance.irr import project_npv_from_cfads

    project_npv = _require_number(kpis.get("project_npv"), "project NPV")
    replayed_npv = project_npv_from_cfads(
        basis.discount_rate,
        cfads,
        candidate.capex_usd,
        construction_years=construction_years,
    )
    _require_equal(project_npv, replayed_npv, "project NPV replay parity")

    min_dscr = _require_number(kpis.get("min_dscr"), "minimum DSCR")
    debt_min_dscr = _require_number(debt.get("min_dscr"), "debt_result minimum DSCR")
    # #790: metrics.py sets kpis["min_dscr"] = min(engine_min, period_min), so it
    # must never exceed debt_result["min_dscr"].
    if min_dscr > debt_min_dscr + 1e-7:
        raise ValueError(
            f"minimum DSCR inconsistency: kpis.min_dscr={min_dscr} > "
            f"debt_result.min_dscr={debt_min_dscr}"
        )

    # Guard against metrics.py falling back to dscr_mean when debt_result omits llcr.
    debt_llcr = _optional_number(debt.get("llcr"))
    llcr: float | None = None
    if debt_llcr is not None:
        llcr = _require_number(kpis.get("llcr"), "LLCR")
        _require_equal(llcr, debt_llcr, "LLCR parity")

    if kpis.get("prudential_rate_used") is not None:
        _require_equal(
            _require_number(
                kpis.get("prudential_rate_used"), "used prudential discount rate"
            ),
            expected_prudential_rate,
            "used prudential discount rate",
        )
    project_npv_prudential = _optional_number(kpis.get("project_npv_prudential"))
    if project_npv_prudential is not None:
        replayed_prudential = project_npv_from_cfads(
            expected_prudential_rate,
            cfads,
            candidate.capex_usd,
            construction_years=construction_years,
        )
        _require_equal(
            project_npv_prudential,
            replayed_prudential,
            "prudential project NPV replay parity",
        )
    lcoe = _optional_number(kpis.get("lcoe_usd_per_mwh"))
    if lcoe is None:
        lcoe = _derive_discounted_lcoe_usd_per_mwh(
            annual_rows=rows,
            capex_usd=candidate.capex_usd,
            discount_rate=basis.discount_rate,
            construction_years=construction_years,
        )

    return CandidateFinancialValuation(
        candidate_id=candidate.candidate_id,
        basis_id=basis.basis_id,
        owner_review_ref=basis.owner_review_ref,
        valuation_currency=basis.valuation_currency,
        valuation_date=basis.valuation_date,
        economic_horizon_years=basis.economic_horizon_years,
        config_sha256=digest,
        engine_version=_require_identifier(
            manifest.get("engine_version"), "run_manifest.engine_version"
        ),
        git_sha=_require_identifier(manifest.get("git_sha"), "run_manifest.git_sha"),
        project_npv_usd=project_npv,
        project_npv_prudential_usd=project_npv_prudential,
        equity_npv_usd=equity_npv,
        equity_irr=irr,
        min_dscr=min_dscr,
        llcr=llcr,
        lcoe_usd_per_mwh=lcoe,
        engineering_evidence_id=candidate.engineering_evidence_id,
        finance_eligible=False,
        approval_claim=False,
        evidence_grade="SCREENING_ONLY",
    )


def evaluate_financial_candidate(
    config: Mapping[str, Any],
    candidate: FinancialCandidateSpec,
    basis: ValuationBasis,
) -> CandidateFinancialValuation:
    """Evaluate one engineering-feasible candidate via the canonical v14 gateway."""
    _require_identifier(candidate.candidate_id, "candidate_id")
    _require_identifier(candidate.engineering_evidence_id, "engineering_evidence_id")
    if not isinstance(candidate.engineering_disposition, EngineeringGateDisposition):
        raise ValueError("invalid engineering_disposition")
    if candidate.engineering_disposition is not EngineeringGateDisposition.PASS:
        raise ValueError(
            f"candidate {candidate.candidate_id!r} failed engineering gate "
            f"(disposition={candidate.engineering_disposition.value})"
        )

    validate_valuation_basis(config, basis)
    capex_usd = _require_number(candidate.capex_usd, "candidate.capex_usd")
    if capex_usd <= 0.0:
        raise ValueError("candidate.capex_usd must be strictly positive")
    cf_pct = _require_number(
        candidate.capacity_factor_pct, "candidate.capacity_factor_pct"
    )
    if not 1.0 < cf_pct <= 100.0:
        raise ValueError(
            "candidate.capacity_factor_pct must lie in (1.0, 100.0] percentage points "
            "(values <= 1.0 are ambiguous under pct_to_decimal)"
        )

    overrides: dict[str, Any] = {
        "capex.usd_total": capex_usd,
        "project.capacity_factor_pct": cf_pct,
    }
    if candidate.opex_usd_per_year is not None:
        opex = _require_number(
            candidate.opex_usd_per_year, "candidate.opex_usd_per_year"
        )
        if opex < 0.0:
            raise ValueError("candidate.opex_usd_per_year must be non-negative")
        overrides["opex.usd_per_year"] = opex

    result = evaluate_with_overrides(
        raw_config=config,
        overrides=overrides,
        return_full_result=True,
    )
    return validate_canonical_financial_result(result, candidate, basis)


def compute_pareto_frontier(
    valuations: tuple[CandidateFinancialValuation, ...],
) -> tuple[CandidateFinancialValuation, ...]:
    """Return nondominated candidates maximizing ``(project_npv_usd, min_dscr)``.

    Refuses empty sets, duplicate candidate IDs, or heterogeneous valuation bases.
    """
    if not valuations:
        raise ValueError("empty candidate valuation population")
    if len({v.candidate_id for v in valuations}) != len(valuations):
        raise ValueError("duplicate candidate_id in valuation population")
    identities = {
        (
            v.basis_id,
            v.owner_review_ref,
            v.valuation_currency,
            v.valuation_date,
            v.economic_horizon_years,
            v.engine_version,
            v.git_sha,
        )
        for v in valuations
    }
    if len(identities) != 1:
        raise ValueError("cannot pool heterogeneous valuation bases or engine versions")

    for v in valuations:
        for metric in (v.project_npv_usd, v.equity_npv_usd, v.equity_irr, v.min_dscr):
            _require_number(metric, "Pareto metric")

    def _dominates(
        a: CandidateFinancialValuation, b: CandidateFinancialValuation
    ) -> bool:
        return (
            a.project_npv_usd >= b.project_npv_usd
            and a.min_dscr >= b.min_dscr
            and (a.project_npv_usd > b.project_npv_usd or a.min_dscr > b.min_dscr)
        )

    return tuple(
        sorted(
            (v for v in valuations if not any(_dominates(a, v) for a in valuations)),
            key=lambda item: (-item.project_npv_usd, item.candidate_id),
        )
    )


def rank_hub_height_financial_candidates(
    *,
    config: Mapping[str, Any],
    candidates: tuple[FinancialCandidateSpec, ...],
    baseline_candidate_id: str,
    basis: ValuationBasis | None,
    require_opt_in: bool = True,
) -> HubHeightFinancialRankingReport:
    """Gate candidates by engineering feasibility, then evaluate and rank on common NPV.

    Args:
        config: Scenario configuration mapping. When ``require_opt_in=True``
            (default), ``hub_height_finance.enabled`` must be ``True`` to run;
            otherwise returns an explicit disabled report without touching the
            evaluation gateway.
        candidates: Finite set of hub-height candidate specifications carrying
            explicit engineering dispositions.
        baseline_candidate_id: Identifier of the baseline candidate in ``candidates``.
        basis: Common owner-reviewed :class:`ValuationBasis` (required when enabled).
        require_opt_in: Enforce default-off config opt-in when ``True``.

    Returns:
        A :class:`HubHeightFinancialRankingReport` ranked by common after-tax
        unlevered ``project_npv_usd`` descending, with Pareto frontier and
        explicit optimum-gating status.
    """
    enabled = hub_height_finance_screening_enabled(config) if require_opt_in else True
    if not enabled:
        return HubHeightFinancialRankingReport(
            enabled=False,
            basis=None,
            baseline_candidate_id=None,
            ranked=(),
            pareto_frontier=(),
            excluded=(),
            best=None,
            complete=False,
            optimum_selection_allowed=False,
            finance_eligible=False,
            approval_claim=False,
            evidence_grade="SCREENING_ONLY",
        )

    if basis is None:
        raise ValueError("hub_height_finance is enabled but ValuationBasis is missing")
    validate_valuation_basis(config, basis)

    _require_identifier(baseline_candidate_id, "baseline_candidate_id")
    if not candidates:
        raise ValueError("candidates must be non-empty")
    seen_ids: set[str] = set()
    seen_specs: set[tuple[float, float, float | None]] = set()
    baseline_spec: FinancialCandidateSpec | None = None
    for spec in candidates:
        _require_identifier(spec.candidate_id, "candidate_id")
        _require_identifier(spec.engineering_evidence_id, "engineering_evidence_id")
        if not isinstance(spec.engineering_disposition, EngineeringGateDisposition):
            raise ValueError(
                f"invalid engineering_disposition for {spec.candidate_id!r}"
            )
        if spec.candidate_id in seen_ids:
            raise ValueError(f"duplicate candidate_id: {spec.candidate_id!r}")
        seen_ids.add(spec.candidate_id)
        op_key = (
            float(spec.capex_usd),
            float(spec.capacity_factor_pct),
            None if spec.opex_usd_per_year is None else float(spec.opex_usd_per_year),
        )
        if op_key in seen_specs:
            raise ValueError(
                f"duplicate candidate operating specification for {spec.candidate_id!r}: {op_key}"
            )
        seen_specs.add(op_key)
        if spec.candidate_id == baseline_candidate_id:
            baseline_spec = spec
    if baseline_spec is None:
        raise ValueError(f"baseline_candidate_id {baseline_candidate_id!r} missing")

    feasible_valuations: list[CandidateFinancialValuation] = []
    excluded: list[ExcludedFinancialCandidate] = []
    has_blocked = False

    for spec in sorted(candidates, key=lambda item: item.candidate_id):
        if spec.engineering_disposition is EngineeringGateDisposition.FAIL:
            excluded.append(
                ExcludedFinancialCandidate(
                    candidate_id=spec.candidate_id,
                    engineering_disposition=spec.engineering_disposition,
                    engineering_evidence_id=spec.engineering_evidence_id,
                    reason="excluded prior to financial evaluation: engineering FAIL",
                )
            )
            continue
        if spec.engineering_disposition is EngineeringGateDisposition.BLOCKED:
            has_blocked = True
            excluded.append(
                ExcludedFinancialCandidate(
                    candidate_id=spec.candidate_id,
                    engineering_disposition=spec.engineering_disposition,
                    engineering_evidence_id=spec.engineering_evidence_id,
                    reason=(
                        "excluded from ranking and blocks optimum: unresolved "
                        "engineering BLOCKED"
                    ),
                )
            )
            continue
        valuation = evaluate_financial_candidate(config, spec, basis)
        feasible_valuations.append(valuation)

    ranked = tuple(
        sorted(
            feasible_valuations,
            key=lambda item: (-item.project_npv_usd, item.candidate_id),
        )
    )
    frontier = compute_pareto_frontier(ranked) if ranked else ()
    baseline_failed = (
        baseline_spec.engineering_disposition is EngineeringGateDisposition.FAIL
    )
    complete = (not has_blocked) and (not baseline_failed)
    optimum_allowed = complete and len(ranked) > 0
    best = ranked[0] if optimum_allowed else None

    return HubHeightFinancialRankingReport(
        enabled=True,
        basis=basis,
        baseline_candidate_id=baseline_candidate_id,
        ranked=ranked,
        pareto_frontier=frontier,
        excluded=tuple(excluded),
        best=best,
        complete=complete,
        optimum_selection_allowed=optimum_allowed,
        finance_eligible=False,
        approval_claim=False,
        evidence_grade="SCREENING_ONLY",
    )


__all__ = [
    "CandidateFinancialValuation",
    "EngineeringGateDisposition",
    "ExcludedFinancialCandidate",
    "FinancialCandidateSpec",
    "HubHeightFinancialRankingReport",
    "ValuationBasis",
    "compute_pareto_frontier",
    "evaluate_financial_candidate",
    "hub_height_finance_screening_enabled",
    "rank_hub_height_financial_candidates",
    "validate_canonical_financial_result",
    "validate_valuation_basis",
]
