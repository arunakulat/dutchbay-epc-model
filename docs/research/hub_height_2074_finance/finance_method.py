"""HH04a research-only, fail-loud canonical finance gateway screen.

Only flat USD CAPEX/CF candidates on one explicit fixed discount basis.
No wind-to-finance admission, project approval, joint risk or production wiring.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isclose, isfinite
from typing import Any

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_manifest import config_sha256
from finance.irr import project_npv_from_cfads


@dataclass(frozen=True)
class Basis:
    """Explicit common valuation basis; approval identifier is caller-supplied."""

    basis_id: str
    rate: float


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    capex_usd: float
    capacity_factor_pct: float


@dataclass(frozen=True)
class Valuation:
    candidate_id: str
    basis_id: str
    config_sha256: str
    engine_version: str
    git_sha: str
    project_npv_usd: float
    equity_npv_usd: float
    equity_irr: float
    min_dscr: float


def _mapping(raw: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label}: missing mapping")
    return raw


def _number(raw: Any, label: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not isfinite(raw):
        raise ValueError(f"{label}: missing or nonfinite computed numeric value")
    return float(raw)


def _identifier(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label}: missing identity")
    return raw


def _equal(a: float, b: float, label: str) -> None:
    if not isclose(a, b, rel_tol=1e-10, abs_tol=1e-7):
        raise ValueError(f"{label}: inconsistent calculation basis or result")


def validate_basis(config: Mapping[str, Any], basis: Basis) -> None:
    """Refuse undeclared WACC before the evaluator is called."""
    _identifier(basis.basis_id, "valuation basis")
    rate = _number(basis.rate, "common discount rate")
    if not 0 < rate < 1:
        raise ValueError("common rate must be a positive decimal fraction below one")
    wacc = _mapping(config.get("wacc"), "explicit WACC")
    if wacc.get("mode") != "fixed" or wacc.get("drives_discount_rate") is not True:
        raise ValueError("explicit fixed WACC must drive the discount rate")
    _equal(_number(wacc.get("discount_rate"), "explicit WACC rate"), rate, "WACC rate")
    returns = _mapping(config.get("returns"), "returns")
    _equal(
        _number(returns.get("project_discount_rate"), "declared project rate"),
        rate,
        "declared project rate",
    )
    _number(wacc.get("prudential_spread_bps"), "explicit prudential spread")


def validate_result(
    result: Mapping[str, Any], candidate: Candidate, basis: Basis
) -> Valuation:
    """Validate final full-result evidence, not an intermediate warning or sentinel."""
    if result.get("status") != "success" or result.get("validation_mode") != "strict":
        raise ValueError("strict evaluation unsuccessful")
    scenario = _mapping(result.get("scenario_result"), "scenario result")
    config = _mapping(scenario.get("config"), "resolved scenario config")
    validate_basis(config, basis)
    manifest = _mapping(result.get("run_manifest"), "run manifest")
    digest = _identifier(manifest.get("config_sha256"), "configuration digest")
    if digest != config_sha256(config):
        raise ValueError("resolved configuration digest mismatch")
    if manifest.get("validation_mode") != "strict":
        raise ValueError("manifest validation mode is not strict")
    capex = _mapping(config.get("capex"), "resolved CAPEX")
    project = _mapping(config.get("project"), "resolved project")
    _equal(_number(capex.get("usd_total"), "CAPEX"), candidate.capex_usd, "CAPEX")
    _equal(
        _number(project.get("capacity_factor_pct"), "capacity factor"),
        candidate.capacity_factor_pct,
        "capacity factor",
    )
    wacc = _mapping(scenario.get("wacc"), "computed WACC")
    base = _mapping(wacc.get("base"), "computed WACC base")
    if base.get("mode") != "fixed" or scenario.get("wacc_is_real") is not True:
        raise ValueError("computed WACC did not drive valuation")
    _equal(_number(base.get("wacc_nominal"), "computed WACC rate"), basis.rate, "WACC")
    _equal(
        _number(base.get("cost_of_equity"), "equity discount rate"),
        basis.rate,
        "equity valuation rate",
    )
    kpis = _mapping(result.get("kpis"), "raw KPIs")
    _equal(
        _number(kpis.get("discount_rate_used"), "used discount rate"),
        basis.rate,
        "used discount rate",
    )
    _equal(
        _number(scenario.get("discount_rate_used"), "scenario discount rate"),
        basis.rate,
        "scenario discount rate",
    )
    waterfall = _mapping(result.get("equity_distribution"), "equity distribution")
    if (
        waterfall.get("status") != "computed"
        or waterfall.get("success") is not True
        or kpis.get("equity_distribution_status") != "computed"
    ):
        raise ValueError("equity distribution not computed without defaults")
    summary = _mapping(waterfall.get("equity_summary"), "computed equity summary")
    source = _identifier(
        summary.get("equity_investment_source"), "equity investment source"
    )
    if source == "defaulted":
        raise ValueError("defaulted equity investment")
    irr = _number(summary.get("equity_irr"), "computed equity IRR")
    if summary.get("equity_irr_ranks_reliably") is not True:
        raise ValueError("equity IRR ranking is not reliable")
    _equal(_number(kpis.get("equity_irr"), "raw equity IRR"), irr, "equity IRR")
    equity_npv = _number(summary.get("equity_npv"), "computed equity NPV")
    _equal(_number(kpis.get("equity_npv"), "raw equity NPV"), equity_npv, "equity NPV")
    # Detect a zero/other NPV sentinel by replaying the same canonical kernel on
    # explicitly present CFADS, CAPEX and construction lag. No new finance formula.
    rows = result.get("annual_rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing annual CFADS rows")
    life = project.get("life_years")
    if type(life) is not int or life != len(rows):
        raise ValueError("annual CFADS coverage mismatch")
    cfads = [
        _number(_mapping(row, "annual row").get("cfads_usd"), "CFADS USD")
        for row in rows
    ]
    debt = _mapping(result.get("debt_result"), "debt result")
    years = debt.get("construction_years")
    if type(years) is not int or years < 0:
        raise ValueError("missing construction lag")
    npv = _number(kpis.get("project_npv"), "project NPV")
    _equal(
        npv,
        project_npv_from_cfads(
            basis.rate, cfads, candidate.capex_usd, construction_years=years
        ),
        "project NPV replay",
    )
    dscr = _number(kpis.get("min_dscr"), "minimum DSCR")
    _equal(dscr, _number(debt.get("min_dscr"), "debt minimum DSCR"), "DSCR")
    return Valuation(
        candidate.candidate_id,
        basis.basis_id,
        digest,
        _identifier(manifest.get("engine_version"), "engine version"),
        _identifier(manifest.get("git_sha"), "engine commit"),
        npv,
        equity_npv,
        irr,
        dscr,
    )


def evaluate_candidate(
    config: Mapping[str, Any], candidate: Candidate, basis: Basis
) -> Valuation:
    """Run real gateway on a deliberately narrow flat-finance research scope."""
    validate_basis(config, basis)
    _identifier(candidate.candidate_id, "candidate")
    if _number(candidate.capex_usd, "CAPEX") <= 0:
        raise ValueError("CAPEX must be positive")
    if not 0 < _number(candidate.capacity_factor_pct, "capacity factor") <= 100:
        raise ValueError("capacity factor outside (0, 100]")
    capex = _mapping(config.get("capex"), "flat CAPEX")
    if set(capex) != {"usd_total"}:
        raise ValueError(
            "only flat USD CAPEX supported; WBS/native cost integration pending"
        )
    project = _mapping(config.get("project"), "flat project")
    _number(project.get("capacity_factor_pct"), "baseline capacity factor")
    if any(
        key in config
        for key in (
            "resource",
            "storage",
            "storage_options",
            "hybrid",
            "taxes_indirect",
            "finance",
            "costs",
        )
    ):
        raise ValueError("non-flat or resource-bearing scenario outside research scope")
    # Existing example's construction schedule values are placeholders; the
    # canonical debt construction routine uses only its length plus draw shares.
    result = evaluate_with_overrides(
        raw_config=config,
        overrides={
            "capex.usd_total": candidate.capex_usd,
            "project.capacity_factor_pct": candidate.capacity_factor_pct,
        },
        return_full_result=True,
    )
    return validate_result(result, candidate, basis)


def pareto(values: tuple[Valuation, ...]) -> tuple[Valuation, ...]:
    """Nondominated deterministic financial screen: maximize NPV and min DSCR.

    This is NOT engineering feasibility, joint risk or an owner selection.
    A missing/failed candidate evaluation must abort the caller's screen.
    """
    if not values or len({v.candidate_id for v in values}) != len(values):
        raise ValueError("empty or duplicate candidate population")
    if len({(v.basis_id, v.engine_version, v.git_sha) for v in values}) != 1:
        raise ValueError("incomparable valuation identities")
    for v in values:
        for n in (v.project_npv_usd, v.equity_npv_usd, v.equity_irr, v.min_dscr):
            _number(n, "Pareto metric")

    def dominates(a: Valuation, b: Valuation) -> bool:
        return (
            a.project_npv_usd >= b.project_npv_usd
            and a.min_dscr >= b.min_dscr
            and (a.project_npv_usd > b.project_npv_usd or a.min_dscr > b.min_dscr)
        )

    return tuple(
        sorted(
            (v for v in values if not any(dominates(a, v) for a in values)),
            key=lambda v: (-v.project_npv_usd, v.candidate_id),
        )
    )
