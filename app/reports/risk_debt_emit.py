"""Internal opt-in risk-constrained debt emitter (`#2019`).

Isolated from Hydra CLI entrypoints and registered in ``EMITTER_ROOTS`` so
optional risk-debt annexures never classify ``cli_capital_structure_optimize_hydra``
or its CLI-only imports as pipeline modules.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Mapping
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

from omegaconf import OmegaConf

from analytics.contracts_v14 import CovenantConstraint
from analytics.mc.risk_constrained_debt import NativeAlternative
from finance.debt.committed_schedule import (
    NativeCalendarPeriod,
    NativeEventKey,
    NativeFinancingSchedule,
    NativePayment,
    NativeTranche,
)


def parse_constraints(raw: Any) -> List[CovenantConstraint]:
    """Build ``CovenantConstraint`` objects from a Hydra/dict config list.

    Args:
        raw: Optional sequence of ``{key, minimum, maximum}`` mappings.

    Returns:
        Validated list of :class:`CovenantConstraint` objects.

    Raises:
        ValueError: If ``raw`` is not a list or an item lacks ``key``.
    """
    if raw is None:
        items: Any = []
    elif OmegaConf.is_config(raw):
        items = OmegaConf.to_container(raw, resolve=True)
    else:
        items = raw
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


def _parse_native_alternative(value: Any) -> NativeAlternative:
    """Parse a declared native financing alternative payload into a ``NativeAlternative``."""

    def exact_keys(obj: Any, keys: set[str]) -> None:
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError("unexpected or missing native alternative fields")

    def event(obj: Any) -> NativeEventKey:
        exact_keys(obj, {"period", "event_date", "tranche_id"})
        return NativeEventKey(
            obj["period"],
            date.fromisoformat(obj["event_date"]),
            obj["tranche_id"],
        )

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


def run_model_risk_debt(
    config_path: str,
    request_path: str,
    constraints: List[CovenantConstraint],
    annexure_dir: Path | None = None,
    *,
    expected_manifest_config_sha256: str | None = None,
) -> Dict[str, Any]:
    """Execute internal opt-in risk-constrained debt search and emit annexures.

    Args:
        config_path: Scenario YAML path.
        request_path: Explicit risk-constrained debt JSON request path.
        constraints: Optional deterministic KPI covenant constraints (model mode only).
        annexure_dir: Optional non-existent private destination directory for
            XLSX, CASPER JSON, HTML/DBPL PDF, and SHA-256 ``manifest.json``.
        expected_manifest_config_sha256: Optional pipeline manifest SHA-256 to pin
            the evaluated scenario configuration.

    Returns:
        Summary payload dict including ``receipt_sha256``, ``non_reliance_notice``,
        ``financing_basis``, and (when emitted) ``internal_annexures``.

    Raises:
        ValueError: On malformed request fields, manifest mismatch, or native constraints.
        FileExistsError: If ``annexure_dir`` already exists.
    """
    from analytics.mc.risk_constrained_debt import (
        Cohort,
        Constraint,
        Driver,
        GearingAlternative,
        Realization,
        model_search_payload,
        model_search_summary,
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
    cfg: Mapping[str, Any],
    effective_config: str | Path,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Emit internal risk-debt annexures from a pipeline run into ``result``.

    Args:
        cfg: Pipeline configuration mapping containing ``risk_debt_request``,
            ``risk_debt_annexure_dir``, and optional ``risk_debt_constraints``.
        effective_config: Scenario YAML path used by the pipeline run.
        result: Pipeline result mapping containing ``run_manifest.config_sha256``.

    Returns:
        Summary dictionary stored under ``result["internal_risk_debt_annexure"]``.

    Raises:
        ValueError: If request/directory or pipeline manifest fields are missing.
    """
    request = cfg.get("risk_debt_request")
    directory = cfg.get("risk_debt_annexure_dir")
    if (
        not isinstance(request, str)
        or not request.strip()
        or not isinstance(directory, str)
        or not directory.strip()
    ):
        raise ValueError(
            "internal risk debt requires explicit request and private annexure directory"
        )
    manifest = result.get("run_manifest")
    if not isinstance(manifest, Mapping) or not isinstance(
        manifest.get("config_sha256"), str
    ):
        raise ValueError("internal risk debt requires pipeline config manifest")
    payload = run_model_risk_debt(
        str(effective_config),
        request,
        parse_constraints(cfg.get("risk_debt_constraints")),
        Path(directory),
        expected_manifest_config_sha256=manifest["config_sha256"],
    )
    summary = {
        "receipt_sha256": payload["receipt_sha256"],
        "non_reliance_notice": payload["non_reliance_notice"],
        "directory": payload["internal_annexures"],
        "basis": payload["financing_basis"],
    }
    result["internal_risk_debt_annexure"] = summary
    return summary
