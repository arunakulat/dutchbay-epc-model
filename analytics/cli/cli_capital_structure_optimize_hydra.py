"""Hydra CLI for the OPT-IN capital-structure optimizers (#740).

CANONICAL ENTRYPOINT for running the debt-tranche-mix and capex-contingency
optimizers from the command line. This is an ANALYSIS tool: it is invoked
explicitly and never participates in ``run_v14_pipeline``, so committed
scenarios are byte-identical whether or not this CLI is ever run.

Usage (run with the repo root on PYTHONPATH, as with the sibling Hydra CLIs):
    # Maximize equity NPV over the debt mix, DSCR + LLCR covenants (#1456: equity
    # NPV is the default objective; equity IRR can rank mixes backwards when the
    # equity cashflows change sign more than once):
    PYTHONPATH=. python analytics/cli/cli_capital_structure_optimize_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        mode=debt_mix objective_key=equity_npv direction=max \\
        'constraints=[{key: min_dscr_period, minimum: 1.30, maximum: null}, {key: llcr, minimum: 1.0, maximum: null}]'

    # Search the capex contingency fraction against the same objective:
    PYTHONPATH=. python analytics/cli/cli_capital_structure_optimize_hydra.py \\
        config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
        mode=capex_contingency base_capex_usd=157206000 \\
        'contingency_bounds=[0.0, 0.15]' n_steps=6

Config:
    See conf/cli_capital_structure_optimize.yaml.

Output:
    Prints the ``CapitalStructureOptimizationResult`` payload as JSON to stdout
    (sorted keys), plus CLI metadata (``status``, ``config_path``, ``mode``).
    On a fail-loud infeasible search the payload still has ``status="success"``
    but ``feasible=false`` and a populated ``infeasible_reason`` (the search
    completed; no candidate met the covenants). Bad input / crashes print
    ``{"status": "error", ...}`` and exit 1. Hydra INFO logging may precede the
    JSON; parse from the first "{" line.

GWTF:
    - R3: Hydra-only (no argparse)
    - CLI-03: JSON outputs
    - CCCDIR/ARCH-04: scores only via analytics.evaluation_v14
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional

if TYPE_CHECKING:
    from analytics.mc.joint_population import Entity, Field, Population
    from analytics.mc.risk_constrained_debt import NativeAlternative

import hydra
from omegaconf import DictConfig, OmegaConf

from analytics.capital_structure_optimizer_v14 import (
    DEFAULT_OBJECTIVE_KEY,
    optimize_capex_contingency,
    optimize_debt_mix,
)
from analytics.contracts_v14 import (
    CapitalStructureOptimizationResult,
    CovenantConstraint,
)

logger = logging.getLogger(__name__)

_MODES = ("debt_mix", "capex_contingency", "model_risk_debt")


def _parse_constraints(raw: Any) -> List[CovenantConstraint]:
    """Build ``CovenantConstraint`` objects from the config list.

    Each item is a mapping ``{key, minimum, maximum}`` (either bound optional /
    null). Fail-loud on a missing ``key`` or a non-mapping item.
    """
    items = OmegaConf.to_container(raw, resolve=True) if raw is not None else []
    if not isinstance(items, list):
        raise ValueError(f"'constraints' must be a list, got {type(items).__name__}")
    out: List[CovenantConstraint] = []
    for item in items:
        if not isinstance(item, dict) or "key" not in item:
            raise ValueError(
                f"each constraint must be a mapping with a 'key', got {item!r}"
            )
        minimum = item.get("minimum")
        maximum = item.get("maximum")
        out.append(
            CovenantConstraint(
                key=str(item["key"]),
                minimum=None if minimum is None else float(minimum),
                maximum=None if maximum is None else float(maximum),
            )
        )
    return out


def _pair(raw: Any, name: str) -> tuple[float, float]:
    """Coerce a 2-element config sequence to a ``(low, high)`` float tuple."""
    seq = OmegaConf.to_container(raw, resolve=True) if raw is not None else None
    if not isinstance(seq, (list, tuple)) or len(seq) != 2:
        raise ValueError(f"{name} must be a 2-element [low, high] list, got {raw!r}")
    return float(seq[0]), float(seq[1])


def _parse_native_alternative(value: Any) -> "NativeAlternative":
    from datetime import date

    from analytics.mc.risk_constrained_debt import NativeAlternative
    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

    def exact_keys(value: Any, keys: set[str]) -> None:
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError("unexpected or missing native alternative fields")

    def event(value: Any) -> NativeEventKey:
        exact_keys(value, {"period", "event_date", "tranche_id"})
        return NativeEventKey(
            value["period"],
            date.fromisoformat(value["event_date"]),
            value["tranche_id"],
        )

    def parse(value: Any) -> NativeAlternative:
        exact_keys(
            value,
            {
                "key",
                "financial_close",
                "close_fx_lkr_per_usd",
                "principal_by_tranche",
                "schedule",
            },
        )
        raw = value["schedule"]
        exact_keys(
            raw,
            {
                "periods",
                "tranches",
                "expected_events",
                "payments",
                "calendar_source_reference",
            },
        )
        for field in ("periods", "tranches", "expected_events", "payments"):
            if not isinstance(raw[field], list):
                raise ValueError("native calendar collections must be lists")
        periods = []
        for row in raw["periods"]:
            exact_keys(row, {"period", "start_date", "end_date", "operating_year"})
            periods.append(
                NativeCalendarPeriod(
                    row["period"],
                    date.fromisoformat(row["start_date"]),
                    date.fromisoformat(row["end_date"]),
                    row["operating_year"],
                )
            )
        tranches = []
        for row in raw["tranches"]:
            exact_keys(row, {"tranche_id", "currency", "source_reference"})
            tranches.append(NativeTranche(**row))
        payments = []
        for row in raw["payments"]:
            exact_keys(
                row,
                {
                    "key",
                    "interest_paid",
                    "principal_paid",
                    "senior_fee_paid",
                    "balloon_payment",
                    "balloon_interest_accrued",
                    "balloon_interest_paid",
                },
            )
            payments.append(NativePayment(**{**row, "key": event(row["key"])}))
        if not isinstance(value["principal_by_tranche"], dict):
            raise ValueError("declared native principal mapping required")
        schedule = NativeFinancingSchedule(
            tuple(periods),
            tuple(tranches),
            tuple(event(row) for row in raw["expected_events"]),
            tuple(payments),
            raw["calendar_source_reference"],
        )
        return NativeAlternative(
            value["key"],
            schedule,
            date.fromisoformat(value["financial_close"]),
            value["close_fx_lkr_per_usd"],
            tuple(sorted(value["principal_by_tranche"].items())),
        )

    return parse(value)


def _run_model_risk_debt(
    config_path: str,
    request_path: str,
    constraints: List[CovenantConstraint],
    annexure_dir: Path | None = None,
    *,
    expected_manifest_config_sha256: str | None = None,
) -> dict[str, Any]:
    from fractions import Fraction

    from analytics.mc.risk_constrained_debt import (
        Cohort,
        Constraint,
        Driver,
        GearingAlternative,
        Realization,
        model_search_payload,
        replay_native_holdout,
        replay_selected_holdout,
        search_model_debt,
        search_native_debt,
    )
    from analytics.scenario_loader import load_scenario_config

    def exact_keys(value: Any, keys: set[str]) -> None:
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError("unexpected or missing model risk request fields")

    def parse_cohort(value: Any) -> Cohort:
        exact_keys(
            value,
            {
                "columns",
                "rows",
                "distribution_digest",
                "stream_identity",
                "sampling_design",
            },
        )
        if not isinstance(value["columns"], list) or not isinstance(
            value["rows"], list
        ):
            raise ValueError("columns and rows must be lists")
        for c in value["columns"]:
            exact_keys(c, {"name", "unit", "transformation"})
        for r in value["rows"]:
            exact_keys(r, {"identity", "drivers"})
            if not isinstance(r["drivers"], list):
                raise ValueError("drivers must be a list")
        return Cohort(
            tuple(Driver(**c) for c in value["columns"]),
            tuple(
                Realization(r["identity"], tuple(r["drivers"])) for r in value["rows"]
            ),
            value["distribution_digest"],
            value["stream_identity"],
            value["sampling_design"],
        )

    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    native = isinstance(request, dict) and "native_alternatives" in request
    alternatives_key = "native_alternatives" if native else "alternatives"
    exact_keys(
        request,
        {"cohort", alternatives_key, "dscr_floor", "risk_cap", "holdout", "confidence"},
    )
    cap = request["risk_cap"]
    exact_keys(cap, {"numerator", "denominator"})
    if type(cap["numerator"]) is not int or type(cap["denominator"]) is not int:
        raise ValueError("risk cap must be an exact rational")
    constraint = Constraint(
        request["dscr_floor"], Fraction(cap["numerator"], cap["denominator"])
    )
    cohort = parse_cohort(request["cohort"])
    if not isinstance(request[alternatives_key], list):
        raise ValueError("alternatives must be a list")
    config = load_scenario_config(config_path)
    if expected_manifest_config_sha256 is not None:
        from analytics.evaluation_v14 import evaluated_scenario_config
        from analytics.run_manifest import config_sha256

        if (
            config_sha256(evaluated_scenario_config(config))
            != expected_manifest_config_sha256
        ):
            raise ValueError(
                "internal risk request scenario differs from pipeline manifest"
            )
    holdout_cohort = (
        None if request["holdout"] is None else parse_cohort(request["holdout"])
    )
    holdout = None
    if native:
        if constraints:
            raise ValueError(
                "native deterministic KPI constraints require separately admitted native model evidence"
            )
        native_alternatives = tuple(
            _parse_native_alternative(a) for a in request[alternatives_key]
        )
        result = search_native_debt(config, cohort, native_alternatives, constraint)
        if holdout_cohort is not None and result.selection.selected is not None:
            holdout = replay_native_holdout(
                config,
                cohort,
                result,
                native_alternatives,
                holdout_cohort,
                confidence=request["confidence"],
            )
    else:
        for a in request[alternatives_key]:
            exact_keys(a, {"key", "maximum_gearing"})
        alternatives = tuple(GearingAlternative(**a) for a in request[alternatives_key])
        result = search_model_debt(
            config,
            cohort,
            alternatives,
            constraint,
            deterministic_constraints=constraints,
        )
        if holdout_cohort is not None and result.selection.selected is not None:
            holdout = replay_selected_holdout(
                config,
                cohort,
                result,
                alternatives,
                holdout_cohort,
                confidence=request["confidence"],
            )
    payload = model_search_payload(result, holdout)
    from analytics.mc.risk_constrained_debt import model_search_summary

    summary = model_search_summary(result, holdout)
    payload["non_reliance_notice"] = summary["non_reliance_notice"]
    payload["receipt_sha256"] = summary["receipt_sha256"]
    if annexure_dir is not None:
        import hashlib
        import tempfile

        from analytics.casper.casper_payload import build_internal_risk_debt_casper
        from analytics.executive_workbook import emit_model_risk_debt_workbook
        from app.reports.lender_report_emit import emit_internal_risk_debt_dbpl

        annexure_dir.parent.mkdir(parents=True, exist_ok=True)
        if annexure_dir.exists():
            raise FileExistsError("risk annexure destination already exists")
        with tempfile.TemporaryDirectory(dir=annexure_dir.parent) as temporary:
            staging = Path(temporary) / "annexures"
            staging.mkdir()
            emit_model_risk_debt_workbook(result, holdout, staging / "risk-debt.xlsx")
            casper = build_internal_risk_debt_casper(
                result, holdout, scenario=config_path
            )
            (staging / "risk-debt-casper.json").write_text(
                json.dumps(casper, sort_keys=True, indent=2, allow_nan=False),
                encoding="utf-8",
            )
            emit_internal_risk_debt_dbpl(
                result, holdout, scenario=config_path, output_dir=staging
            )
            manifest = {
                "receipt_sha256": summary["receipt_sha256"],
                "non_reliance_notice": summary["non_reliance_notice"],
                "files": {
                    p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(staging.iterdir())
                },
            }
            (staging / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
            )
            staging.rename(annexure_dir)
        payload["internal_annexures"] = str(annexure_dir)
    return payload


@hydra.main(
    version_base="1.3",
    config_path="../../conf",
    config_name="cli_capital_structure_optimize",
)
def main(cfg: DictConfig) -> None:
    """Hydra entrypoint for the capital-structure optimizers.

    Args:
        cfg: Config from conf/cli_capital_structure_optimize.yaml. Required:
            ``config`` (scenario path). Key knobs: ``mode`` (``debt_mix`` |
            ``capex_contingency``), ``objective_key``, ``direction``,
            ``constraints``, ``n_steps``, the mode-specific bounds, and
            (for capex mode) ``base_capex_usd``.

    Returns:
        None. Prints the JSON result payload to stdout; optionally writes it.

    Raises:
        SystemExit: On missing/invalid config (exit 1).
    """
    config_path = cfg.get("config")
    mode = str(cfg.get("mode", "debt_mix"))
    if not config_path:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "Missing 'config' parameter",
                    "usage": (
                        "python analytics/cli/cli_capital_structure_optimize_hydra.py "
                        "config=scenarios/example.yaml mode=debt_mix"
                    ),
                },
                indent=2,
            )
        )
        raise SystemExit(1)

    try:
        if mode not in _MODES:
            raise ValueError(f"mode must be one of {_MODES}, got {mode!r}")

        objective_key = str(cfg.get("objective_key", DEFAULT_OBJECTIVE_KEY))
        direction = str(cfg.get("direction", "max"))
        n_steps = int(cfg.get("n_steps", 6))
        constraints = _parse_constraints(cfg.get("constraints"))

        result: CapitalStructureOptimizationResult
        if mode == "model_risk_debt":
            request_path = cfg.get("risk_request")
            if not request_path:
                raise ValueError("model_risk_debt requires risk_request JSON")
            payload = _run_model_risk_debt(
                str(config_path),
                str(request_path),
                constraints,
                (
                    Path(str(cfg.get("risk_annexure_dir")))
                    if cfg.get("risk_annexure_dir")
                    else None
                ),
            )
        elif mode == "debt_mix":
            result = optimize_debt_mix(
                str(config_path),
                objective_key=objective_key,
                direction=direction,
                constraints=constraints,
                lkr_bounds=_pair(cfg.get("lkr_bounds"), "lkr_bounds"),
                dfi_bounds=_pair(cfg.get("dfi_bounds"), "dfi_bounds"),
                n_steps=n_steps,
            )
        else:
            base_capex_usd: Optional[float] = cfg.get("base_capex_usd")
            if base_capex_usd is None:
                raise ValueError(
                    "mode=capex_contingency requires 'base_capex_usd' (the base "
                    "capex USD excluding contingency)"
                )
            result = optimize_capex_contingency(
                str(config_path),
                base_capex_usd=float(base_capex_usd),
                objective_key=objective_key,
                direction=direction,
                constraints=constraints,
                contingency_bounds=_pair(
                    cfg.get("contingency_bounds"), "contingency_bounds"
                ),
                n_steps=n_steps,
            )

        if mode != "model_risk_debt":
            payload = asdict(result)
        payload["status"] = "success"
        payload["config_path"] = str(config_path)
        payload["mode"] = mode

        if bool(cfg.get("write_artifacts", True)):
            output_dir = Path(
                str(cfg.get("output_dir", "_out/capital_structure_optimize"))
            )
            output_dir.mkdir(parents=True, exist_ok=True)
            out_path = output_dir / f"capital_structure_optimize_{mode}.json"
            out_path.write_text(
                json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
            )
            logger.info("Wrote optimizer result to %s", out_path)

        print(json.dumps(payload, indent=2, sort_keys=True))

    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "config_path": str(config_path),
                    "mode": mode,
                },
                indent=2,
            )
        )
        logger.exception("Capital-structure optimization failed")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()


def _load_joint_spv_request(
    config_a_path: str,
    request_path: str,
    *,
    expected_manifest_config_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any], "Population", list["Field"], dict[str, Any]]:
    """One parser for both independent paired screening and integrated settlement."""
    import numpy as np

    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.mc.joint_population import (
        Binding,
        Driver,
        Field,
        bind_population,
        correlate,
    )
    from analytics.run_manifest import config_sha256
    from analytics.scenario_loader import load_scenario_config

    def exact(obj: Any, keys: set[str]) -> None:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError("invalid paired request schema")

    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    exact(
        request,
        {
            "config_b",
            "columns",
            "bindings",
            "fields",
            "rows",
            "source",
            "floor_a",
            "floor_b",
            "dependence",
        },
    )
    if not isinstance(request["config_b"], str) or not request["config_b"].strip():
        raise ValueError("explicit entity B scenario required")
    ca = load_scenario_config(config_a_path)
    cb = load_scenario_config(request["config_b"])
    if config_sha256(evaluated_scenario_config(ca)) != expected_manifest_config_sha256:
        raise ValueError("paired entity A differs from pipeline manifest")
    for field in ("columns", "bindings", "fields", "rows"):
        if not isinstance(request[field], list):
            raise ValueError("paired request collections must be lists")
    cols = []
    for c in request["columns"]:
        exact(c, {"name", "owner", "unit", "transformation", "source"})
        cols.append(Driver(**c))
    bindings = []
    for b in request["bindings"]:
        exact(b, {"entity", "scenario_digest", "fields"})
        if not isinstance(b["fields"], list) or any(
            not isinstance(f, list) or len(f) != 2 for f in b["fields"]
        ):
            raise ValueError("invalid paired binding fields")
        bindings.append(
            Binding(
                b["entity"], b["scenario_digest"], tuple(tuple(f) for f in b["fields"])
            )
        )
    fields = []
    for f in request["fields"]:
        exact(f, {"entity", "path", "unit", "lower", "upper"})
        fields.append(Field(**f))
    if any(
        not isinstance(r, list) or any(type(v) not in (float, int) for v in r)
        for r in request["rows"]
    ):
        raise ValueError("paired realizations must be numeric")
    matrix = np.asarray(request["rows"], dtype=np.float64)
    source = request["source"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError("explicit paired source required")
    dep = request["dependence"]
    if dep is not None:
        exact(dep, {"target", "seed", "method"})
        matrix = correlate(
            matrix,
            np.asarray(dep["target"], dtype=np.float64),
            seed=dep["seed"],
            method=dep["method"],
        )
        source += " | dependence " + json.dumps(
            dep, sort_keys=True, separators=(",", ":")
        )
    population = bind_population(matrix, cols, bindings, source=source)
    return ca, cb, population, fields, request


def run_internal_joint_spv(
    config_a_path: str,
    request_path: str,
    annexure_dir: Path,
    *,
    expected_manifest_config_sha256: str,
) -> dict[str, Any]:
    """Explicit paired internal screening request, tied to pipeline A manifest."""
    import hashlib
    import tempfile

    from analytics.casper.casper_payload import build_internal_joint_spv_casper
    from analytics.executive_workbook import emit_joint_spv_workbook
    from analytics.mc.joint_population import evaluate_paired_committed, paired_receipt
    from app.reports.lender_report_emit import emit_internal_joint_spv_dbpl

    ca, cb, population, fields, request = _load_joint_spv_request(
        config_a_path,
        request_path,
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
    evaluation = evaluate_paired_committed(
        population,
        ca,
        cb,
        fields,
        floor_a=request["floor_a"],
        floor_b=request["floor_b"],
    )
    receipt = dict(paired_receipt(population, evaluation))
    annexure_dir.parent.mkdir(parents=True, exist_ok=True)
    if annexure_dir.exists():
        raise FileExistsError("joint SPV annexure destination already exists")
    with tempfile.TemporaryDirectory(dir=annexure_dir.parent) as tmp:
        stage = Path(tmp) / "annexures"
        stage.mkdir()
        emit_joint_spv_workbook(receipt, stage / "joint-spv.xlsx")
        (stage / "joint-spv.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        casper = build_internal_joint_spv_casper(receipt, scenario=config_a_path)
        (stage / "joint-spv-casper.json").write_text(
            json.dumps(casper, sort_keys=True, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        emit_internal_joint_spv_dbpl(receipt, scenario=config_a_path, output_dir=stage)
        manifest = {
            "receipt_sha256": receipt["receipt_sha256"],
            "non_reliance_notice": receipt["non_reliance_notice"],
            "files": {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(stage.iterdir())
            },
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8"
        )
        stage.rename(annexure_dir)
    return {
        "receipt_sha256": receipt["receipt_sha256"],
        "non_reliance_notice": receipt["non_reliance_notice"],
        "directory": str(annexure_dir),
        "basis": receipt["basis"],
    }


def run_internal_shared_bess(
    config_path: str,
    request_path: str,
    annexure_dir: Path,
    *,
    expected_manifest_config_sha256: str,
    integrated_request_path: str | None = None,
) -> dict[str, Any]:
    """Declared hourly dispatch and dated external settlement, one manifest-bound asset."""
    import hashlib
    import tempfile
    from datetime import date
    from fractions import Fraction

    from analytics.casper.casper_payload import build_internal_shared_bess_casper
    from analytics.evaluation_v14 import evaluated_scenario_config
    from analytics.executive_workbook import emit_shared_bess_workbook
    from analytics.grid.capabilities.shared_bess_ledger import (
        ExternalEvent,
        ReserveClaim,
        SettlementTerms,
        add_canonical_lcos_benchmark,
        reconcile_shared_dispatch,
    )
    from analytics.run_manifest import config_sha256
    from analytics.scenario_loader import load_scenario_config
    from analytics.storage_dispatch_contracts import ChronologicalDispatchInput
    from app.reports.lender_report_emit import emit_internal_shared_bess_dbpl

    def exact(obj: Any, keys: set[str]) -> None:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError("invalid shared BESS request schema")

    def rational(value: Any) -> Fraction:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("explicit rational price/reserve string required")
        return Fraction(value)

    config = load_scenario_config(config_path)
    if (
        config_sha256(evaluated_scenario_config(config))
        != expected_manifest_config_sha256
    ):
        raise ValueError("shared BESS scenario differs from pipeline manifest")
    req = json.loads(Path(request_path).read_text(encoding="utf-8"))
    exact(
        req,
        {
            "asset_identity",
            "dispatch",
            "reserves",
            "terms",
            "external_costs",
            "operating_year",
            "benchmark",
        },
    )
    inputs = ChronologicalDispatchInput.from_mapping(req["dispatch"])
    if not isinstance(req["reserves"], list) or not isinstance(
        req["external_costs"], list
    ):
        raise ValueError("explicit reserves and external costs lists required")
    reserves = []
    for r in req["reserves"]:
        exact(r, {"firming_dc_mwh", "frequency_dc_mwh", "absorption_dc_mwh"})
        reserves.append(ReserveClaim(**{k: rational(v) for k, v in r.items()}))
    t = req["terms"]
    exact(
        t,
        {
            "source",
            "currency",
            "model",
            "export_rate",
            "grid_charge_rate",
            "renewable_charge_rate",
            "revenue_a_bps",
            "charge_a_bps",
        },
    )
    terms = SettlementTerms(
        **{
            **t,
            **{
                k: rational(t[k])
                for k in ("export_rate", "grid_charge_rate", "renewable_charge_rate")
            },
        }
    )
    costs = []
    for e in req["external_costs"]:
        exact(
            e,
            {
                "asset_identity",
                "source",
                "settlement_identity",
                "settlement_date",
                "currency",
                "kind",
                "minor_units",
                "a_bps",
                "b_bps",
            },
        )
        costs.append(
            ExternalEvent(
                **{**e, "settlement_date": date.fromisoformat(e["settlement_date"])}
            )
        )
    receipt = reconcile_shared_dispatch(
        req["asset_identity"],
        inputs,
        reserves,
        terms,
        costs,
        capacity_config=config if terms.model == "capacity_charge" else None,
        operating_year=req["operating_year"],
    )
    benchmark = req["benchmark"]
    if benchmark is not None:
        exact(benchmark, {"wacc", "project_years"})
        if type(benchmark["wacc"]) not in (float, int):
            raise ValueError("explicit numeric benchmark WACC required")
        receipt = add_canonical_lcos_benchmark(receipt, config, **benchmark)
    integrated = None
    if integrated_request_path is not None:
        from analytics.mc.integrated_portfolio import evaluate_integrated_portfolio
        from analytics.mc.risk_constrained_debt import Constraint, GearingAlternative
        from finance.shared_bess_funding import (
            CapitalComponent,
            SettlementFX,
            SharedCapitalPlan,
        )

        integration = json.loads(
            Path(integrated_request_path).read_text(encoding="utf-8")
        )
        required = {
            "joint_request",
            "calendar_years",
            "declared_nonoverlap",
            "alternatives",
            "risk_cap",
        }
        optional = {"settlement_fx", "capital_plan", "native_pair"}
        if (
            not isinstance(integration, dict)
            or not required <= set(integration)
            or set(integration) - required - optional
        ):
            raise ValueError("invalid integrated portfolio request fields")

        def parse_quote(q: Any) -> SettlementFX:
            exact(q, {"date", "lkr_per_usd", "source"})
            return SettlementFX(
                date.fromisoformat(q["date"]), rational(q["lkr_per_usd"]), q["source"]
            )

        def parse_quotes(rows: Any) -> tuple[SettlementFX, ...]:
            if not isinstance(rows, list):
                raise ValueError("explicit dated FX list required")
            return tuple(parse_quote(q) for q in rows)

        capital_plan = None
        if "capital_plan" in integration:
            c = integration["capital_plan"]
            if not isinstance(c, dict):
                raise ValueError("capital plan mapping required")
            exact(
                {k: v for k, v in c.items() if k != "components"},
                {
                    "asset_identity",
                    "financial_close",
                    "events",
                    "source",
                    "declared_nonoverlap",
                    "depreciation_years",
                },
            )
            if not isinstance(c["events"], list):
                raise ValueError("explicit shared capital event list required")
            events = []
            for e in c["events"]:
                exact(
                    e,
                    {
                        "asset_identity",
                        "source",
                        "settlement_identity",
                        "settlement_date",
                        "currency",
                        "kind",
                        "minor_units",
                        "a_bps",
                        "b_bps",
                    },
                )
                events.append(
                    ExternalEvent(
                        **{
                            **e,
                            "settlement_date": date.fromisoformat(e["settlement_date"]),
                        }
                    )
                )
            components = []
            if "components" in c:
                if not isinstance(c["components"], list) or not c["components"]:
                    raise ValueError("explicit nonempty WBS component list required")
                for row in c["components"]:
                    exact(
                        row,
                        {
                            "settlement_identity",
                            "wbs_key",
                            "imported_fraction",
                            "tax_class",
                            "source_reference",
                        },
                    )
                    components.append(
                        CapitalComponent(
                            **{
                                **row,
                                "imported_fraction": rational(row["imported_fraction"]),
                            }
                        )
                    )
            capital_plan = SharedCapitalPlan(
                c["asset_identity"],
                parse_quote(c["financial_close"]),
                tuple(events),
                c["source"],
                c["declared_nonoverlap"],
                c["depreciation_years"],
                tuple(components),
            )
        native_schedules: dict[Entity, NativeAlternative] | None = None
        native_source_registers: dict[Entity, dict[str, Any]] | None = None
        native_fx: dict[Entity, dict[str, tuple[SettlementFX, ...]]] | None = None
        entities: tuple[Entity, Entity] = ("A", "B")
        if "native_pair" in integration:
            native = integration["native_pair"]
            exact(native, {"schedules", "fx_by_trial", "source_registers"})
            exact(native["source_registers"], {"A", "B"})
            native_source_registers = {
                e: native["source_registers"][e] for e in entities
            }
            exact(native["schedules"], {"A", "B"})
            exact(native["fx_by_trial"], {"A", "B"})
            native_schedules = {
                e: _parse_native_alternative(native["schedules"][e]) for e in entities
            }
            if any(not isinstance(v, dict) for v in native["fx_by_trial"].values()):
                raise ValueError(
                    "native FX rows must be keyed by exact trial identities"
                )
            native_fx = {
                e: {k: parse_quotes(v) for k, v in native["fx_by_trial"][e].items()}
                for e in entities
            }
        if (
            not isinstance(integration["joint_request"], str)
            or not integration["joint_request"].strip()
            or not isinstance(integration["calendar_years"], list)
            or not isinstance(integration["alternatives"], list)
        ):
            raise ValueError("explicit integrated portfolio request required")
        ca, cb, population, fields, joint = _load_joint_spv_request(
            config_path,
            integration["joint_request"],
            expected_manifest_config_sha256=expected_manifest_config_sha256,
        )
        cap = integration["risk_cap"]
        exact(cap, {"numerator", "denominator"})
        if type(cap["numerator"]) is not int or type(cap["denominator"]) is not int:
            raise ValueError("exact rational empirical risk cap required")
        for alt in integration["alternatives"]:
            exact(alt, {"key", "maximum_gearing"})
        integrated = evaluate_integrated_portfolio(
            population,
            ca,
            cb,
            fields,
            [receipt],
            calendar_years=integration["calendar_years"],
            declared_nonoverlap=integration["declared_nonoverlap"],
            alternatives=tuple(
                GearingAlternative(**v) for v in integration["alternatives"]
            ),
            constraint_a=Constraint(
                joint["floor_a"], Fraction(cap["numerator"], cap["denominator"])
            ),
            floor_b=joint["floor_b"],
            settlement_fx=parse_quotes(integration.get("settlement_fx", [])),
            capital_plan=capital_plan,
            native_schedules=native_schedules,
            native_source_registers=native_source_registers,
            native_fx_by_trial=native_fx,
        )
    annexure_dir.parent.mkdir(parents=True, exist_ok=True)
    if annexure_dir.exists():
        raise FileExistsError("shared BESS annexure destination already exists")
    with tempfile.TemporaryDirectory(dir=annexure_dir.parent) as tmp:
        stage = Path(tmp) / "annexures"
        stage.mkdir()
        emit_shared_bess_workbook(receipt, stage / "shared-bess.xlsx")
        (stage / "shared-bess.json").write_text(
            json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        c = build_internal_shared_bess_casper(receipt, scenario=config_path)
        (stage / "shared-bess-casper.json").write_text(
            json.dumps(c, sort_keys=True, indent=2, allow_nan=False), encoding="utf-8"
        )
        emit_internal_shared_bess_dbpl(receipt, scenario=config_path, output_dir=stage)
        if integrated is not None:
            from analytics.casper.casper_payload import build_casper_payload
            from analytics.executive_workbook import (
                emit_integrated_portfolio_workbook,
                emit_joint_spv_workbook,
            )
            from app.reports.lender_report_emit import (
                emit_integrated_portfolio_dbpl,
                emit_internal_joint_spv_dbpl,
            )

            sub = stage / "integrated"
            sub.mkdir()
            (sub / "integrated-portfolio.json").write_text(
                json.dumps(integrated, sort_keys=True, indent=2, allow_nan=False),
                encoding="utf-8",
            )
            emit_joint_spv_workbook(integrated["paired"], sub / "joint-spv.xlsx")
            emit_internal_joint_spv_dbpl(
                integrated["paired"], scenario=config_path, output_dir=sub
            )
            emit_integrated_portfolio_workbook(
                integrated, sub / "integrated-portfolio.xlsx"
            )
            emit_integrated_portfolio_dbpl(
                integrated, scenario=config_path, output_dir=sub
            )
            summary = {
                k: v
                for k, v in integrated.items()
                if k not in ("paired", "debt_search", "native_pair", "capital")
            }
            summary["paired_receipt_sha256"] = integrated["paired"]["receipt_sha256"]
            if "capital" in integrated:
                summary["capital_receipt_sha256"] = integrated["capital"]["allocation"][
                    "receipt_sha256"
                ]
                summary["capital_allocation_lkr_minor"] = integrated["capital"][
                    "allocation"
                ]["allocation_lkr_minor"]
                summary["funding_delta_usd"] = {
                    e: {
                        k: v
                        for k, v in integrated["capital"]["funding"][e].items()
                        if k
                        in (
                            "basis",
                            "uses_delta_usd",
                            "sources_delta_usd",
                            "import_levies_in_capex_delta_usd",
                            "funding_rounding_residual_usd",
                        )
                    }
                    for e in ("A", "B")
                }
                if "component_funding" in integrated["capital"]:
                    c = integrated["capital"]
                    summary["capital_component_totals"] = {
                        e: {k: v for k, v in row.items() if k != "components"}
                        for e, row in c["allocation"]["entities"].items()
                    }
                    summary["component_funding_basis"] = c["component_funding"]["basis"]
            if "native_pair" in integrated:
                summary["native_pair"] = {
                    k: v
                    for k, v in integrated["native_pair"].items()
                    if k not in ("entities", "source_controls")
                }
                summary["native_pair"]["source_control_summaries"] = {
                    e: {k: v for k, v in c.items() if k != "rows"}
                    for e, c in integrated["native_pair"]["source_controls"].items()
                }

            summary["debt_candidates"] = [
                {k: v for k, v in c.items() if k != "observations"}
                for c in integrated["debt_search"]["candidates"]
            ]
            (sub / "integrated-casper.json").write_text(
                json.dumps(
                    build_casper_payload(
                        scenario=config_path,
                        metadata={"internal_integrated_portfolio": summary},
                    ),
                    sort_keys=True,
                    indent=2,
                    allow_nan=False,
                ),
                encoding="utf-8",
            )
        manifest = {
            "receipt_sha256": receipt["receipt_sha256"],
            **(
                {"integrated_portfolio_receipt_sha256": integrated["receipt_sha256"]}
                if integrated is not None
                else {}
            ),
            "non_reliance_notice": receipt["non_reliance_notice"],
            "files": {
                p.relative_to(stage)
                .as_posix(): hashlib.sha256(p.read_bytes())
                .hexdigest()
                for p in sorted(stage.rglob("*"))
                if p.is_file()
            },
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2), encoding="utf-8"
        )
        stage.rename(annexure_dir)
    return {
        "receipt_sha256": receipt["receipt_sha256"],
        "non_reliance_notice": receipt["non_reliance_notice"],
        "directory": str(annexure_dir),
        "basis": receipt["revenue_basis"],
        **(
            {"integrated_portfolio_receipt_sha256": integrated["receipt_sha256"]}
            if integrated is not None
            else {}
        ),
    }
