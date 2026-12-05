"""Opt-in internal risk-constrained debt emitter for ``run_full_pipeline_v14`` (#2019)."""

from __future__ import annotations

import hashlib
import json
import tempfile
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, List

from omegaconf import OmegaConf

from analytics.contracts_v14 import CovenantConstraint


def parse_constraints(raw: Any) -> List[CovenantConstraint]:
    """Build ``CovenantConstraint`` objects from the config list.

    Each item is a mapping ``{key, minimum, maximum}`` (either bound optional /
    null). Fail-loud on a missing ``key`` or a non-mapping item.

    Args:
        raw: Raw constraint sequence from Hydra/YAML config, or ``None``.

    Returns:
        List of ``CovenantConstraint`` instances.

    Raises:
        ValueError: If ``raw`` is not a list or an item lacks ``key``.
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


def run_model_risk_debt(
    config_path: str,
    request_path: str,
    constraints: List[CovenantConstraint],
    annexure_dir: Path | None = None,
    *,
    expected_manifest_config_sha256: str | None = None,
) -> dict[str, Any]:
    """Execute the internal risk-constrained debt search and emit private annexures.

    Args:
        config_path: Path to the effective scenario YAML configuration.
        request_path: Path to the internal risk-debt JSON request.
        constraints: Deterministic ``CovenantConstraint`` list.
        annexure_dir: Optional explicit private directory for XLSX/CASPER/DBPL outputs.
        expected_manifest_config_sha256: Optional pipeline config SHA-256 digest to bind.

    Returns:
        Result payload dictionary including ``receipt_sha256``, ``non_reliance_notice``,
        ``financing_basis``, and optional ``internal_annexures`` directory path.

    Raises:
        ValueError: On malformed request schema, manifest mismatch, or native constraint misuse.
        FileExistsError: If ``annexure_dir`` already exists (non-overwrite guard).
    """
    from analytics.mc.risk_constrained_debt import (
        Cohort,
        Constraint,
        Driver,
        GearingAlternative,
        NativeAlternative,
        Realization,
        model_search_payload,
        model_search_summary,
        replay_native_holdout,
        replay_selected_holdout,
        search_model_debt,
        search_native_debt,
    )
    from analytics.scenario_loader import load_scenario_config
    from finance.debt.committed_schedule import (
        NativeCalendarPeriod,
        NativeEventKey,
        NativeFinancingSchedule,
        NativePayment,
        NativeTranche,
    )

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

    def event(value: Any) -> NativeEventKey:
        exact_keys(value, {"period", "event_date", "tranche_id"})
        return NativeEventKey(
            value["period"],
            date.fromisoformat(value["event_date"]),
            value["tranche_id"],
        )

    def native_alternative(value: Any) -> NativeAlternative:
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
            native_alternative(a) for a in request[alternatives_key]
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
    summary = model_search_summary(result, holdout)
    payload["non_reliance_notice"] = summary["non_reliance_notice"]
    payload["receipt_sha256"] = summary["receipt_sha256"]
    if annexure_dir is not None:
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


def emit_risk_debt_from_pipeline(
    config_path: str,
    request_path: str,
    raw_constraints: Any,
    annexure_dir: Path,
    *,
    expected_manifest_config_sha256: str,
) -> dict[str, Any]:
    """Run the internal risk-constrained debt emitter from a pipeline config manifest.

    Args:
        config_path: Path to the effective scenario YAML configuration.
        request_path: Path to the internal risk-debt JSON request.
        raw_constraints: Raw ``risk_debt_constraints`` value from run config.
        annexure_dir: Explicit private output directory for internal annexures.
        expected_manifest_config_sha256: Pipeline config SHA-256 digest to bind.

    Returns:
        Summary dictionary containing ``receipt_sha256``, ``non_reliance_notice``,
        ``directory``, and ``basis``.
    """
    payload = run_model_risk_debt(
        config_path,
        request_path,
        parse_constraints(raw_constraints),
        annexure_dir,
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
    return {
        "receipt_sha256": payload["receipt_sha256"],
        "non_reliance_notice": payload["non_reliance_notice"],
        "directory": payload["internal_annexures"],
        "basis": payload["financing_basis"],
    }
