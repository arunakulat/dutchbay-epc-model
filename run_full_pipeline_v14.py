"""Hydra CLI for Complete Wind-to-Finance Pipeline.

Entrypoint for running the complete DutchBay wind farm assessment and
financial analysis. Integrates:

- Wind-resource frozen-export ingestion (consumes JSON produced by
  ``scripts/run_wind_analysis_v14.py``; never calls Copernicus directly)
- Optional auto-orchestration: when ``wind_auto_orchestrate=true`` and the
  ``[wind]`` extra is installed, this CLI subprocesses the wind producer
  to mint a fresh frozen export before the finance run
- Solar-resource frozen-export ingestion (consumes JSON produced by the
  offline :func:`solar_resource.cashflow_adapter.build_solar_cashflow_export`
  freeze; never imports ``pvlib`` and never calls ``compute_solar_aep``)
- Financial modelling (cashflow, IRR, NPV)
- Equity distribution waterfall and equity investor metrics
- Monte Carlo uncertainty analysis

The wind-resource path is OFF by default — setting neither
``wind_assessment_json`` nor ``wind_auto_orchestrate`` preserves the
pre-Sprint-19 behaviour exactly. When wind data is supplied, it flows
through :mod:`wind_resource.cashflow_adapter` in the configured
``adapter_mode`` (default ``fill_if_absent``) and the patched scenario
is written to a temp file before being handed to ``run_v14_pipeline``.
The pipeline signature is unchanged — wiring is purely additive.

Solar parity is by FROZEN EXPORT ONLY (#614)
--------------------------------------------
The solar-resource path is likewise OFF by default — leaving
``solar_assessment_json`` null skips solar entirely. When a frozen solar
export is supplied it flows through
:func:`solar_resource.cashflow_adapter.solar_export_to_scenario_patch`
(the pvlib-free adapter), patching the per-technology
``generation.technologies.<tech>`` block and re-blending
``project.capacity_factor`` — the SAME semantics the web API uses at
``app/services/pipeline_service.run_integrated_case``. It chains AFTER any
wind patch (wind writes the project headline; solar re-blends it), matching
``run_integrated_case``'s wind-then-solar order. Deliberately there is NO
solar auto-orchestrate analogue and ``compute_solar_aep`` is NEVER invoked
in the finance path: lender-grade runs consume an audited frozen export and
the base install / every CI lane runs the finance case with no ``pvlib``
dependency (the offline physics freeze happens once behind the ``[solar]``
extra). This closes issue #614's "or document" alternative — the canonical
CLI achieves hybrid solar parity via the frozen export, not by re-running
the producer at finance time.

Usage:
    Basic (uses default validation):
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml

    With explicit validation options:
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
            validation_mode=strict \\
            validation_modules=cashflow,debt

    Skip validation (faster, for debugging):
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
            validation_mode=off

    Custom artifact location (CI):
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
            export_dir=_out/release_run \\
            write_artifacts=true

    Consume a frozen wind export (lender-grade default):
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
            wind_assessment_json=_out/wind_assessment/dutchbay_P75.json \\
            adapter_mode=fill_if_absent

    Auto-orchestrate wind producer + finance consumer in one call:
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_lendercase_2025Q4.yaml \\
            wind_auto_orchestrate=true \\
            wind_export_scenario=P75

    Consume a frozen solar export into a hybrid (frozen-export parity, #614):
        python run_full_pipeline_v14.py \\
            config=scenarios/dutchbay_hybrid_windsolar_2025Q4.yaml \\
            solar_assessment_json=_out/solar_assessment/dutchbay_P50.json \\
            solar_adapter_mode=fill_if_absent \\
            solar_export_scenario=P50

Output:
    JSON to stdout with:
    - status: 'success' or 'error'
    - scenario_result: Complete ScenarioResult with lender metrics
    - kpis: All calculated KPIs (IRR, NPV, DSCR, LLCR, PLCR, equity metrics)
    - annual_rows: Annual cashflow schedule
    - debt_result: Debt structuring with DSCR series
    - equity_distribution: Equity waterfall and distribution schedule
    - metrics: Pipeline execution metrics (if monitoring enabled)

    Optional file artifacts (if write_artifacts=true):
    - summary.json: Full pipeline result
    - kpis.json: KPI dictionary
    - debt_result.json: Debt structuring
    - equity_distribution.json: Equity waterfall and equity metrics
    - annual_rows.csv: Cashflow schedule

GWTF Compliance:
- R3: Hydra-only (no argparse)
- CLI-01: Hydra-based architecture
- CLI-03: JSON-first outputs + optional files
- R24: Google-style docstrings
- CCCDIR: All config from YAML files

Author: Dutch Bay Wind Farm Team
Date: December 2025
Version: 2.3.0 (Lender-Grade Pipeline + Equity Distribution + Wind→Finance Integration)
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import importlib
import json
import logging
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Callable, cast

import hydra
import yaml
from omegaconf import DictConfig, OmegaConf

from analytics.emit_selection import (
    STATUS_FAILED,
    STATUS_NOT_RUN,
    STATUS_OFF,
    STATUS_SUCCEEDED,
    EmitterRunReceipt,
    emit_all_requested,
    plan_emitters,
    plan_report,
    reconcile_emitter_outcomes,
    validate_emitter_config_placement,
)
from analytics.executive_workbook import emit_executive_workbook_from_pipeline

# Canonical lender-grade pipeline (analytics.pipeline_v14_enhanced).
from analytics.loader.unique_keys import load_unique_yaml
from analytics.output_paths import DEFAULT_PIPELINE_OUTPUT_ROOT, resolve_output_dir
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_manifest import build_run_manifest
from analytics.scenario_loader import load_scenario_config

# W4 (#614): the solar→finance adapter is the photovoltaic analogue of the wind
# adapter — a pure function over plain dicts with no pvlib/PyWake dependency, so
# importing it unconditionally is safe even when the [solar] extra is absent. The
# canonical CLI consumes a *frozen* solar export via this adapter exactly as the API
# layer does (app/services/pipeline_service.run_integrated_case); compute_solar_aep is
# NEVER called at finance time (CASPER/frozen-export design).
from hydro_resource.cashflow_adapter import (
    HydroAdapterDriftError,
    HydroAdapterMode,
    HydroCashflowExport,
    HydroScenarioLevel,
    hydro_export_to_scenario_patch,
)
from solar_resource.cashflow_adapter import (
    SolarAdapterDriftError,
    SolarAdapterMode,
    solar_export_to_scenario_patch,
)

# Sprint 19 (W.6): the wind→finance adapter is a leaf module with no
# heavy dependencies, so importing it unconditionally is safe even when
# the [wind] extra is not installed.
from wind_resource.cashflow_adapter import (
    AdapterMode,
    WindAdapterDriftError,
    wind_export_to_scenario_patch,
)

logger = logging.getLogger(__name__)

_PIPELINE_CONF_PATH = (
    Path(__file__).resolve().parent / "conf" / "run_full_pipeline_v14.yaml"
)


def _load_pipeline_conf_defaults(
    path: Path = _PIPELINE_CONF_PATH,
) -> Mapping[str, Any]:
    """Load governed pipeline CLI defaults from ``conf/run_full_pipeline_v14.yaml``."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path}: expected YAML mapping for pipeline defaults")
    return raw


def _resolve_pipeline_float_default(
    cfg: Mapping[str, Any] | DictConfig,
    key: str,
    *,
    conf_path: Path = _PIPELINE_CONF_PATH,
) -> float:
    raw = cfg.get(key)
    if raw is None:
        raw = _load_pipeline_conf_defaults(conf_path).get(key)
    if raw is None or isinstance(raw, bool):
        raise ValueError(
            f"{conf_path}: missing required numeric default {key!r} (and not provided in config)"
        )
    return float(raw)


def _resolve_ann_c_joint_run_params(
    block: Mapping[str, Any] | DictConfig,
    *,
    conf_path: Path = _PIPELINE_CONF_PATH,
) -> tuple[int, int]:
    raw_trials = block.get("n_trials")
    raw_seed = block.get("seed")
    if raw_trials is None or raw_seed is None:
        defaults = _load_pipeline_conf_defaults(conf_path).get("ann_c_joint")
        if not isinstance(defaults, Mapping):
            raise ValueError(
                f"{conf_path}: missing required ann_c_joint defaults block"
            )
        if raw_trials is None:
            raw_trials = defaults.get("n_trials")
        if raw_seed is None:
            raw_seed = defaults.get("seed")
    if raw_trials is None or isinstance(raw_trials, bool):
        raise ValueError(
            f"{conf_path}: missing required integer default 'ann_c_joint.n_trials'"
        )
    if raw_seed is None or isinstance(raw_seed, bool):
        raise ValueError(
            f"{conf_path}: missing required integer default 'ann_c_joint.seed'"
        )
    return int(raw_trials), int(raw_seed)


# ============================================================================
# Artifact Writing Helpers (stdlib only - CI-safe)
# ============================================================================


def _safe_mkdir(path: Path) -> None:
    """Create directory if it doesn't exist (mkdir -p behavior).

    Args:
        path: Directory path to create.

    Returns:
        None. Creates directory with parents if needed.
    """
    path.mkdir(parents=True, exist_ok=True)


def _write_json(path: Path, payload: Any) -> None:
    """Write Python object as formatted JSON file.

    Args:
        path: File path for JSON output.
        payload: Python object to serialize (must be JSON-serializable).

    Returns:
        None. Writes file with indent=2, sorted keys.
    """
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )


def _load_manifest_config(effective_config: str | Path) -> dict[str, Any]:
    """Re-load the resolved config for manifest hashing, warning loudly on failure.

    The run manifest hashes the resolved config so ``summary.json`` is tamper-evident.
    If that re-load fails we still emit a manifest (rather than aborting a successful
    run), but bound to a non-binding ``{config_path: ...}`` fallback whose ``config_sha256``
    no longer reflects the resolved contents. This previously happened under a bare
    ``except`` with **no log line** (audit D8, #577), so a tamper-evidence-void manifest
    could ship unnoticed. The failure is now logged at WARNING with the traceback.
    """
    try:
        return dict(load_scenario_config(effective_config))
    except Exception:
        logger.warning(
            "Run manifest degraded: could not re-load %r to hash its resolved config; "
            "the manifest's config_sha256 will bind to the file path, not the resolved "
            "contents (tamper-evidence weakened).",
            str(effective_config),
            exc_info=True,
        )
        return {"config_path": str(effective_config)}


def _stamp_manifest_if_absent(
    result: Any, effective_config: str | Path, validation_mode: str
) -> None:
    """Stamp ``result['run_manifest']`` only when the engine has not already.

    The engine (``run_v14_pipeline``) stamps the manifest itself from the RESOLVED
    config it actually evaluated (#577) — that is the binding, authoritative stamp
    and it wins. This CLI-level fallback fires only when the manifest is missing
    (e.g. an error-shaped result dict, or a monkeypatched engine): it re-loads the
    config via :func:`_load_manifest_config`, whose degraded ``{config_path: ...}``
    path warns loudly (audit D8, #577) rather than silently.

    Args:
        result: The pipeline result; only mutated when it is a dict without a
            truthy ``run_manifest``.
        effective_config: The config path handed to the engine, re-loaded for
            hashing on the fallback path only.
        validation_mode: The validation mode recorded in the fallback manifest.

    Returns:
        None. Mutates ``result`` in place on the fallback path.
    """
    if isinstance(result, dict) and not result.get("run_manifest"):
        result["run_manifest"] = build_run_manifest(
            _load_manifest_config(effective_config),
            validation_mode=str(validation_mode),
        ).as_dict()


def _dfi_workbook_destination(
    cfg: DictConfig, native_receipt_path: Path | None
) -> Path | None:
    """Validate the opt-in native DFI workbook request (#2541) before any run.

    ``dfi_workbook.path`` null (the default) changes nothing. When set, it must be
    an absolute ``.xlsx`` path that does not exist yet, outside ``export_dir``, and
    the run must also write a closed native receipt, which the workbook is built from.

    Raises:
        ValueError: The request is malformed or has no native receipt to build from.
    """
    block = cfg.get("dfi_workbook", None)
    if block is None:
        return None
    if not isinstance(block, (DictConfig, dict)):
        raise ValueError("dfi_workbook must be a mapping with a 'path' key")
    unknown = sorted(str(k) for k in block.keys() if k != "path")
    if unknown:
        raise ValueError(f"dfi_workbook has unknown key(s): {', '.join(unknown)}")
    raw = block.get("path", None)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip():
        raise ValueError("dfi_workbook.path must be a non-empty path string")
    destination = Path(raw)
    if not destination.is_absolute() or destination.suffix.lower() != ".xlsx":
        raise ValueError("dfi_workbook.path must be an absolute .xlsx path")
    if os.path.lexists(destination):
        raise ValueError("dfi_workbook.path must not exist yet")
    if native_receipt_path is None:
        raise ValueError("dfi_workbook requires native_receipt.path")
    if destination == native_receipt_path:
        raise ValueError("dfi_workbook.path must differ from native_receipt.path")
    export_dir = Path(str(cfg.get("export_dir", DEFAULT_PIPELINE_OUTPUT_ROOT)))
    if destination.resolve().is_relative_to(export_dir.resolve()):
        raise ValueError("dfi_workbook.path must be outside export_dir")
    return destination


RUN_INTAKE_HOW = (
    "python scripts/run_intake.py render --out <page.html>, fill it in, then "
    "python scripts/run_intake.py build <submission.json> --out <record.json> "
    "and pass run_intake.record=<record.json>"
)


def _run_intake_status(cfg: DictConfig, config: str) -> dict[str, Any]:
    """Check the run intake questionnaire record (#2541) before any run.

    Every run reports ``result["run_intake"]``. ``run_intake.record`` null (the
    default) reports ``status: not_submitted`` with how to fill the questionnaire in,
    and logs a warning; ``run_intake.required: true`` refuses such a run. When a
    record is given it must be an intact record for the current catalog
    (``analytics.run_intake.verify_intake_record``), name the scenario being run
    when it was made for an existing scenario, and every ``from_scenario`` answer
    must still equal the run scenario's value. The record is reported, never applied:
    the lender case does not consume the synthetic ANN-C plan, and the record stays
    ``finance_eligible: false``.

    Raises:
        ValueError: The request or the record is malformed, stale or for another scenario.
    """
    from analytics.run_intake import (
        RunIntakeError,
        load_intake_catalog,
        prefill_from_scenario,
        verify_intake_record,
    )

    block = cfg.get("run_intake", None)
    if block is None:
        block = {}
    if not isinstance(block, (DictConfig, dict)):
        raise ValueError("run_intake must be a mapping with 'record' and 'required'")
    unknown = sorted(str(k) for k in block.keys() if k not in ("record", "required"))
    if unknown:
        raise ValueError(f"run_intake has unknown key(s): {', '.join(unknown)}")
    required = block.get("required", False)
    if not isinstance(required, bool):
        raise ValueError("run_intake.required must be true or false")
    raw = block.get("record", None)
    catalog = load_intake_catalog()
    if raw is None:
        if required:
            raise ValueError(
                "run_intake.required is true but no run_intake.record was given; "
                + RUN_INTAKE_HOW
            )
        logger.warning(
            "Run intake questionnaire not submitted for this run; %s", RUN_INTAKE_HOW
        )
        return {
            "status": "not_submitted",
            "catalog_sha256": catalog.sha256,
            "how": RUN_INTAKE_HOW,
            "applied": False,
            "finance_eligible": False,
        }
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip():
        raise ValueError("run_intake.record must be a non-empty path string")
    record_path = Path(raw)
    if not record_path.is_absolute() or not record_path.is_file():
        raise ValueError("run_intake.record must be an absolute path to a record file")
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"run_intake.record is not readable JSON: {exc}") from exc
    if not isinstance(record, dict):
        raise ValueError("run_intake.record must hold a JSON object")
    try:
        verify_intake_record(record, catalog)
    except RunIntakeError as exc:
        raise ValueError(f"run_intake.record: {exc}") from exc
    scenario = record["scenario"]
    run_file = Path(config).name
    if scenario.get("mode") == "existing" and scenario.get("file") != run_file:
        raise ValueError(
            f"run_intake.record was made for scenario {scenario.get('file')!r}, "
            f"not {run_file!r}"
        )
    try:
        scenario_config = _load_yaml_scenario(config)
    except Exception:  # the pipeline reports an unreadable scenario itself
        scenario_config = {}
    prefill = prefill_from_scenario(catalog, scenario_config)
    stale = sorted(
        fid
        for fid, answer in record["answers"].items()
        if answer["status"] == "from_scenario" and prefill.get(fid) != answer["value"]
    )
    if stale:
        raise ValueError(
            "run_intake.record answers no longer match the scenario: "
            + ", ".join(stale)
        )
    summary = record["summary"]
    return {
        "status": "submitted",
        "path": str(record_path),
        "record_sha256": record["record_sha256"],
        "catalog_sha256": catalog.sha256,
        "scenario": dict(scenario),
        "counts": {k: summary[k] for k in ("synthetic", "from_scenario", "provided")},
        "deferred_answers": list(summary["deferred_answers"]),
        "registers_pending_admission": list(summary["registers_pending_admission"]),
        "ann_answers": sorted(record["ann_answers"]),
        "scenario_physical_applied": [],
        "applied": False,
        "finance_eligible": False,
    }


def _run_bess_contract_answers(
    run_intake_status: Mapping[str, Any], config: str
) -> dict[str, Any]:
    """The battery contract's name and the run's answers on it, checked first (#2062)."""
    from datetime import date

    from analytics.bess_contract_terms import check_contract, check_contract_answers

    check_contract(_load_yaml_scenario(config))
    if run_intake_status.get("status") != "submitted":
        return {}
    record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or record.get("record_sha256") != run_intake_status["record_sha256"]
    ):
        raise ValueError("run_intake.record changed during the run")
    prefix = "bess_contract."
    answers = {
        fid.removeprefix(prefix): answer["value"]
        for fid, answer in record["answers"].items()
        if fid.startswith(prefix)
    }
    if any(value != "unanswered" for value in answers.values()):
        check_contract_answers(_load_yaml_scenario(config), answers, on=date.today())
    return answers


def _run_carbon_credits(config: str) -> Any:
    """Check an opted-in ``carbon_credits`` block before anything is computed (#1428).

    Returns ``None`` when the scenario leaves the module off. Otherwise returns a function
    that takes the scenario as run and gives the advisory block. No figure changes.
    """
    from analytics.carbon_credits import carbon_credits_result

    if carbon_credits_result(_load_yaml_scenario(config)) is None:
        return None
    return lambda effective: carbon_credits_result(_load_yaml_scenario(effective))


def _run_feasibility_inputs(run_intake_status: Mapping[str, Any], config: str) -> Any:
    """Check the outside feasibility evidence before anything is computed (#1991).

    Returns ``None`` when the scenario does not ask for the list and the run's
    questionnaire record supplies nothing. Otherwise returns a function that takes the
    scenario as run and the finished result. No figure changes.
    """
    from datetime import date

    from analytics.feasibility_inputs import (
        CONFIG_KEY,
        feasibility_inputs_result,
        report_requested,
        reviewed_scenario_sha256,
        supplied_answers,
    )

    answers: dict[str, Any] = {}
    if run_intake_status.get("status") == "submitted":
        record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or record.get("record_sha256") != run_intake_status["record_sha256"]
        ):
            raise ValueError("run_intake.record changed during the run")
        prefix = f"{CONFIG_KEY}."
        answers = {
            fid.removeprefix(prefix): answer["value"]
            for fid, answer in record["answers"].items()
            if fid.startswith(prefix)
        }
    as_written = _load_yaml_scenario(config)
    asked = report_requested(as_written)
    supplied = supplied_answers(answers, scenario=Path(config).name, on=date.today())
    if not asked and not supplied:
        return None

    def report(effective: str | None, result: Mapping[str, Any]) -> dict[str, Any]:
        as_run = as_written if effective is None else _load_yaml_scenario(effective)
        found: dict[str, Any] = feasibility_inputs_result(
            as_run,
            scenario_sha256=reviewed_scenario_sha256(as_run),
            answers=answers,
            supplied=supplied,
            debt_result=result.get("debt_result"),
            feeder_data=result.get("feeder_data"),
        )
        return found

    report(None, {})  # an input that does not fit the plant is refused before the run
    return report


def _run_accounting_determinations(
    run_intake_status: Mapping[str, Any], config: str
) -> Any:
    """Check the signed accounting determinations before anything is computed (#2052).

    Returns ``None`` when the scenario does not ask for the report and the run's
    questionnaire record supplies none. Otherwise returns a function that takes the
    scenario as run and lists all 12 for each legal entity. No figure changes.
    """
    from datetime import date

    from analytics.accounting_determinations import (
        CONFIG_KEY,
        accounting_determinations_result,
        scenario_entities,
        supplied_determinations,
    )

    answers: dict[str, Any] = {}
    if run_intake_status.get("status") == "submitted":
        record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or record.get("record_sha256") != run_intake_status["record_sha256"]
        ):
            raise ValueError("run_intake.record changed during the run")
        prefix = f"{CONFIG_KEY}."
        answers = {
            fid.removeprefix(prefix): answer["value"]
            for fid, answer in record["answers"].items()
            if fid.startswith(prefix)
        }
    as_written = _load_yaml_scenario(config)
    asked, _ = scenario_entities(as_written)
    signed = supplied_determinations(
        answers, scenario=Path(config).name, on=date.today()
    )
    if not asked and not signed:
        return None

    def report(effective: str | None) -> dict[str, Any]:
        found: dict[str, Any] = accounting_determinations_result(
            as_written if effective is None else _load_yaml_scenario(effective),
            answers=answers,
            signed=signed,
        )
        return found

    report(None)  # an entity or country that does not fit is refused before the run
    return report


def _feeder_data_settings(cfg: DictConfig) -> tuple[tuple[Path, str] | None, bool]:
    """The run's ``feeder_data`` block: its package, if any, and whether to study it."""
    # Settings written before this option have no block, which means not opted in.
    if "feeder_data" not in cfg:
        return None, False
    block = cfg["feeder_data"]
    keys = {"package", "package_sha256", "run_study"}
    if not isinstance(block, (DictConfig, dict)) or set(block) != keys:
        raise ValueError(f"feeder_data must be a mapping with exactly {sorted(keys)}")
    path, sha256, run_study = (
        block["package"],
        block["package_sha256"],
        block["run_study"],
    )
    if not isinstance(run_study, bool):
        raise ValueError("feeder_data.run_study must be true or false")
    if (path is None) != (sha256 is None):
        raise ValueError(
            "feeder_data.package and feeder_data.package_sha256 go together"
        )
    if path is None:
        return None, run_study
    if not Path(str(path)).is_absolute():
        raise ValueError("feeder_data.package must be an absolute path")
    return (Path(str(path)), str(sha256)), run_study


def _run_feeder_data(
    cfg: DictConfig, run_intake_status: Mapping[str, Any], config: str
) -> Any:
    """Check the run's grid connection data before anything is computed (#1075).

    Returns ``None`` when the run supplies nothing and asks for no study. Otherwise
    returns a function that takes the scenario as run and reports every item, with the
    grid study when ``feeder_data.run_study`` is true. A scenario with
    ``grid_curtailment_case.enabled`` also gets the study, and its results before and
    after the study's curtailment (#1078).
    """
    from datetime import date

    from analytics.evidence_document import SUPPLIED, document_source
    from analytics.grid.curtailment_finance_case import (
        SECTION,
        case_enabled,
        check_documents,
        curtailment_finance_case,
    )
    from analytics.grid.feeder_package import (
        build_feeder_package,
        feeder_data_result,
        run_feeder_study,
        supplied_items,
    )

    package, run_study = _feeder_data_settings(cfg)
    case = case_enabled(_load_yaml_scenario(config))
    answers: dict[str, Any] = {}
    documents: dict[str, Any] = {}
    if run_intake_status.get("status") == "submitted":
        record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or record.get("record_sha256") != run_intake_status["record_sha256"]
        ):
            raise ValueError("run_intake.record changed during the run")
        for fid, answer in record["answers"].items():
            section, _, name = fid.partition(".")
            if section == "feeder_data":
                answers[name] = answer["value"]
            elif section == SECTION:
                documents[name] = answer["value"]
    asked = any(
        document_source(value) == SUPPLIED
        for value in (*answers.values(), *documents.values())
    )
    if package is None and not (asked or run_study or case):
        return None
    check_documents(documents, on=date.today())
    scenario = Path(config).name
    supplied = supplied_items(
        answers, scenario=scenario, on=date.today(), package=package
    )
    build_feeder_package(
        _load_yaml_scenario(config), scenario=scenario, supplied=supplied
    )

    def report(effective: str) -> dict[str, Any]:
        as_run = _load_yaml_scenario(effective)
        built = build_feeder_package(as_run, scenario=scenario, supplied=supplied)
        study = run_feeder_study(built) if run_study or case else None
        found: dict[str, Any] = feeder_data_result(built, answers=answers, study=study)
        found["finance_case"] = curtailment_finance_case(
            as_run, enabled=case, package=built, study=study, answers=documents
        )
        return found

    return report


def _run_cost_registers(
    cfg: DictConfig, run_intake_status: Mapping[str, Any], config: str
) -> Any:
    """Check the cost registers the run's questionnaire record names (#2226).

    Returns ``None`` when the run has no record. Otherwise returns a function that takes
    the scenario as run and reports all 15 packages, with the repriced results when
    ``cost_packages.use_registers`` is true. Every register is checked, and priced
    against the scenario once, before anything is computed. A run that did not opt in
    opens no register.
    """
    from datetime import date

    from analytics.cost_package_registers import (
        cost_package_result,
        load_supplied_registers,
        reprice_config,
        unused_register_result,
    )

    # Settings written before this option have no block, which means not opted in. A
    # block that is present but malformed, null included, is refused.
    if "cost_packages" in cfg:
        block = cfg["cost_packages"]
        if not isinstance(block, (DictConfig, dict)) or set(block) != {"use_registers"}:
            raise ValueError(
                "cost_packages must be a mapping with only 'use_registers'"
            )
        use = block["use_registers"]
    else:
        use = False
    if not isinstance(use, bool):
        raise ValueError("cost_packages.use_registers must be true or false")
    if run_intake_status.get("status") != "submitted":
        if use:
            raise ValueError(
                "cost_packages.use_registers is true but no run_intake.record was "
                "given; " + RUN_INTAKE_HOW
            )
        return None
    record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or record.get("record_sha256") != run_intake_status["record_sha256"]
    ):
        raise ValueError("run_intake.record changed during the run")
    scenario_file = Path(config).name
    if not use:
        unused = unused_register_result(record, scenario_file=scenario_file)
        return lambda effective: unused
    registers = load_supplied_registers(record, scenario_file, checked_on=date.today())
    reprice_config(_load_yaml_scenario(config), registers)
    return lambda effective: cost_package_result(
        _load_yaml_scenario(effective), registers, scenario_file=scenario_file
    )


def _run_bank_quotations(run_intake_status: Mapping[str, Any], scenario: str) -> Any:
    """Return the bank quotations in the run's own questionnaire record (#2060).

    ``None`` when the run has no record. The record is the one this run already checked;
    a file that has changed since is refused.
    """
    from datetime import date

    from app.reports.annexure_quotations import RunQuotations

    if run_intake_status.get("status") != "submitted":
        return None
    record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or record.get("record_sha256") != run_intake_status["record_sha256"]
    ):
        raise ValueError("run_intake.record changed during the run")
    return RunQuotations.from_record(
        record, Path(scenario).name, checked_on=date.today()
    )


def _run_cost_package_statement(
    effective_config: str | Path, scenario_file: str, registers: Any
) -> dict[str, Any]:
    """State the 15 cost packages of the scenario as run (#2226, #2698).

    It is a listing beside the results, so costs that cannot be listed are reported and do
    not stop the run.
    """
    from analytics.cost_package_statement import SCHEMA, cost_package_statement

    try:
        statement: dict[str, Any] = cost_package_statement(
            _load_yaml_scenario(effective_config),
            scenario_file=scenario_file,
            registers=registers,
        )
        return statement
    except ValueError as exc:
        logger.warning("Cost package statement not available: %s", exc)
        return {
            "schema": SCHEMA,
            "scenario": scenario_file,
            "status": "not available",
            "reason": str(exc),
            "finance_eligible": False,
        }


_ANN_C_JOINT_PLAN = re.compile(r"^(tests|analytics)(\.[A-Za-z_]\w*)+:[A-Za-z_]\w*$")


#: The joint run's packages are built for one example project (#2698 item 13).
ANN_C_JOINT_EXAMPLE = (
    "The shared ANN-C run used its own example scenario, not the scenario of this run. "
    "None of its figures describe this project. The cost packages of this project are in "
    "cost_package_statement."
)


def _run_ann_c_joint(
    cfg: DictConfig,
    run_intake_status: Mapping[str, Any],
    export_dir: Path,
    run_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the opt-in shared ANN-C joint execution once and verify it (#2249).

    ``ann_c_joint.plan`` names a ``module:function`` under ``tests`` or ``analytics``
    that returns ``(config, SyntheticJointMcPlan)``. A submitted run intake record is
    applied to the plan first: only its applies-now answers change it, and any other
    changed answer is refused by name. The joint baseline and canonical MC run once,
    both native bundles and the shared-run receipt are written to the fresh private
    ``ann_c_joint.directory``, and the bundle is re-verified by
    ``scripts/ann_c_run_identity_consumer.py`` against the receipt digest held here.
    Synthetic only and never finance-eligible; the run's own figures are unchanged.

    The joint run works on its plan's own example scenario, because its packages are built
    for that one. When ``run_config``, the scenario of this run, is another one, the result
    and a warning say so.

    Raises:
        ValueError: The request is malformed, the plan or record is refused, or the
            shared run does not verify.
    """
    from analytics.run_intake import apply_intake_to_plan
    from app.reports.ann_c_shared_run import emit_shared_ann_c_run
    from finance.ann_c_accounting_risk import SyntheticAccountingStress

    block = cfg.get("ann_c_joint", None)
    if not isinstance(block, (DictConfig, dict)):
        raise ValueError("ann_c_joint must be a mapping")
    unknown = sorted(
        str(k)
        for k in block.keys()
        if k not in ("plan", "directory", "n_trials", "seed")
    )
    if unknown:
        raise ValueError(f"ann_c_joint has unknown key(s): {', '.join(unknown)}")
    spec = block.get("plan")
    if not isinstance(spec, str) or not _ANN_C_JOINT_PLAN.fullmatch(spec):
        raise ValueError(
            "ann_c_joint.plan must be module:function under tests or analytics"
        )
    raw_dir = block.get("directory")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError("ann_c_joint.directory must be a non-empty path string")
    directory = Path(raw_dir)
    if not directory.is_absolute() or os.path.lexists(directory):
        raise ValueError("ann_c_joint.directory must be absolute and not exist yet")
    if directory.resolve().is_relative_to(export_dir.resolve()):
        raise ValueError("ann_c_joint.directory must be outside export_dir")
    n_trials, seed = _resolve_ann_c_joint_run_params(block)
    module_name, func_name = spec.split(":")
    config, plan = getattr(importlib.import_module(module_name), func_name)()
    own_scenario = run_config is not None and dict(run_config) == dict(config)
    if not own_scenario:
        logger.warning("%s", ANN_C_JOINT_EXAMPLE)
    intake_sha = None
    if run_intake_status.get("status") == "submitted":
        record = json.loads(Path(run_intake_status["path"]).read_text(encoding="utf-8"))
        plan = apply_intake_to_plan(plan, record)
        intake_sha = record["record_sha256"]
    if getattr(plan, "accounting_stress", None) is None:
        # Both report emitters require the explicit default accounting stress.
        plan = dataclasses.replace(plan, accounting_stress=SyntheticAccountingStress())
    shared = emit_shared_ann_c_run(
        config, plan, directory, n_trials=n_trials, seed=seed
    )
    # Imported by name: scripts/ is checked by basename under its own mypy gate.
    verify = importlib.import_module(
        "scripts.ann_c_run_identity_consumer"
    ).verify_shared_ann_c_run
    verified = verify(directory, trusted_receipt_sha256=shared["receipt_sha256"])
    return {
        "directory": str(directory),
        "plan": spec,
        "covers_this_scenario": own_scenario,
        "scenario_note": None if own_scenario else ANN_C_JOINT_EXAMPLE,
        "receipt_sha256": shared["receipt_sha256"],
        "config_sha256": shared["config_sha256"],
        "plan_sha256": shared["plan_sha256"],
        "n_trials": n_trials,
        "seed": seed,
        "joint_receipt_sha256": shared["joint"]["receipt_sha256"],
        "lifecycle_receipt_sha256": shared["lifecycle"]["receipt_sha256"],
        "cohort": shared["joint"]["cohort"],
        "verification": verified.get("common_execution_authority"),
        "run_intake_record_sha256": intake_sha,
        "synthetic_only": True,
        "finance_eligible": False,
    }


# ============================================================================
# Sprint 19 (W.6): Wind→Finance integration helpers
# ============================================================================


def _load_yaml_scenario(scenario_path: str | Path) -> dict[str, Any]:
    """Load a v14 scenario YAML/JSON file into a plain dict.

    Accepts ``.yaml``/``.yml``/``.json`` extensions transparently because
    PyYAML parses JSON-shaped YAML correctly. Pure read — no side effects.
    """
    p = Path(scenario_path)
    data = load_unique_yaml(p.read_text(encoding="utf-8"), p)
    if not isinstance(data, dict):
        raise ValueError(
            f"Scenario {scenario_path!r} did not parse to a dict "
            f"(got {type(data).__name__})"
        )
    return data


def _load_wind_export(export_path: str | Path) -> dict[str, Any]:
    """Load a frozen wind-export JSON file produced by run_wind_analysis_v14.

    The producer emits a JSON object containing a ``cashflow_export`` key
    whose value matches the :class:`wind_resource.cashflow_adapter.WindCashflowExport`
    contract. Top-level shapes that already match the contract (no wrapper)
    are also accepted for forward-compatibility.

    No validation is performed here beyond "is a dict" — contract enforcement
    is the adapter's job (Pydantic ``WindCashflowExport`` will reject any
    payload that fails the 11-key schema with a clear ValidationError).
    """
    p = Path(export_path)
    with p.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(
            f"Wind export {export_path!r} did not parse to a dict "
            f"(got {type(payload).__name__})"
        )
    # Producer wraps under 'cashflow_export'; tolerate both shapes.
    if "cashflow_export" in payload and isinstance(payload["cashflow_export"], dict):
        return payload["cashflow_export"]
    return payload


def _read_wind_export_payload(export_path: str | Path) -> dict[str, Any]:
    """Load the FULL frozen wind-export JSON (top-level, not just cashflow_export).

    :func:`_load_wind_export` unwraps to the ``cashflow_export`` contract for the
    finance adapter; the Executive Workbook step instead needs the top-level
    payload so it can read the optional ``long_term_trend`` block that rides
    alongside ``cashflow_export`` (see
    ``analytics.executive_workbook.resource_trend_df_from_wind_export``). Pure
    read — no validation beyond "is a dict".
    """
    p = Path(export_path)
    with p.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(
            f"Wind export {export_path!r} did not parse to a dict "
            f"(got {type(payload).__name__})"
        )
    return payload


def _read_solar_export_payload(export_path: str | Path) -> dict[str, Any]:
    """Load the FULL frozen solar-export JSON (top-level, not just cashflow_export).

    The solar analogue of :func:`_read_wind_export_payload` (#727): the Executive
    Workbook step needs the top-level payload so it can read the optional
    ``long_term_trend`` block a solar producer freezes alongside its cashflow export
    (see ``analytics.executive_workbook.resource_trend_df_from_solar_export``). Pure
    read — no validation beyond "is a dict".
    """
    p = Path(export_path)
    with p.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(
            f"Solar export {export_path!r} did not parse to a dict "
            f"(got {type(payload).__name__})"
        )
    return payload


def _load_solar_export(export_path: str | Path) -> dict[str, Any]:
    """Load a frozen solar-export JSON into the SolarCashflowExport contract shape.

    The frozen export is the serialized output of
    :func:`solar_resource.cashflow_adapter.build_solar_cashflow_export` (the offline
    freeze of a :func:`solar_resource.pv_producer.compute_solar_aep` run behind the
    ``[solar]`` extra). This CLI never calls ``compute_solar_aep`` — it only ingests
    the audited frozen number, exactly as the API layer does.

    Both a bare contract-shaped object and one wrapped under ``cashflow_export`` /
    ``solar_export`` are accepted (symmetry with :func:`_load_wind_export`, which
    tolerates the producer's ``cashflow_export`` wrapper). No validation is performed
    here beyond "is a dict" — contract enforcement is the adapter's job (the Pydantic
    ``SolarCashflowExport`` rejects any payload that fails the schema with a clear
    ValidationError, incl. a CF > 1.0 mis-scaled-percent guard).
    """
    p = Path(export_path)
    with p.open("r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError(
            f"Solar export {export_path!r} did not parse to a dict "
            f"(got {type(payload).__name__})"
        )
    for wrapper in ("cashflow_export", "solar_export"):
        inner = payload.get(wrapper)
        if isinstance(inner, dict):
            return inner
    return payload


_HYDRO_MAX_IO_BYTES: int = 10 * 1024 * 1024  # arch01: bounded regular-file read cap


def _load_hydro_export(export_path: str | Path) -> dict[str, Any]:
    """Load and validate a frozen mini-hydro cashflow-export JSON dict safely."""
    p = Path(export_path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(p, flags)
    except OSError as exc:
        raise ValueError(f"cannot open hydro export {export_path!r}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Hydro export must be a regular file: {export_path!r}")
        if info.st_size > _HYDRO_MAX_IO_BYTES:
            raise ValueError(
                f"Hydro export exceeds size limit ({info.st_size} > {_HYDRO_MAX_IO_BYTES})"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(
                fd, min(65536, _HYDRO_MAX_IO_BYTES - total + 1)
            )  # arch01: IO chunk
            if not chunk:
                break
            total += len(chunk)
            if total > _HYDRO_MAX_IO_BYTES:
                raise ValueError(
                    f"Hydro export grew beyond size limit ({_HYDRO_MAX_IO_BYTES})"
                )
            chunks.append(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)

    def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"duplicate JSON key in hydro export: {key!r}")
            out[key] = value
        return out

    def _reject_const(token: str) -> Any:
        raise ValueError(f"non-finite JSON constant in hydro export: {token!r}")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Hydro export is not valid UTF-8: {export_path!r}") from exc
    try:
        payload = json.loads(
            text, object_pairs_hook=_unique_pairs, parse_constant=_reject_const
        )
    except json.JSONDecodeError as exc:
        raise ValueError(f"malformed hydro export JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(
            f"Hydro export {export_path!r} did not parse to a dict "
            f"(got {type(payload).__name__})"
        )
    present_wrappers = [w for w in ("cashflow_export", "hydro_export") if w in payload]
    if len(present_wrappers) > 1:
        raise ValueError(
            f"ambiguous hydro export wrapper: contains keys {present_wrappers}"
        )
    if len(present_wrappers) == 1:
        inner = payload[present_wrappers[0]]
        if not isinstance(inner, dict):
            raise ValueError(
                f"hydro export wrapper {present_wrappers[0]!r} must map to a JSON object"
            )
        candidate: dict[str, Any] = inner
    else:
        candidate = payload
    return dict(HydroCashflowExport.model_validate(candidate).model_dump(mode="json"))


_PATCHED_SCENARIO_TMPDIRS: dict[Path, tempfile.TemporaryDirectory[str]] = {}


def _write_temp_patched_scenario_yaml(
    scenario_path: str | Path,
    patched: dict[str, Any],
    *,
    suffix: str = ".patched.yaml",
) -> Path:
    """Write a transient patched scenario inside an isolated ``TemporaryDirectory``.

    Writing outside the source scenario's directory ensures an interrupted run can
    never leave untracked ``*.patched.yaml`` debris inside tracked ``scenarios/``.
    Relative ``resource.power_curve.approved_sources_yaml`` paths are resolved
    against the source scenario file before dumping so provenance loading remains
    identical from the isolated temp directory.
    """
    src_path = Path(scenario_path).resolve()
    payload = dict(patched)
    resource = payload.get("resource")
    if isinstance(resource, dict):
        pc = resource.get("power_curve")
        if isinstance(pc, dict):
            raw_approved = pc.get("approved_sources_yaml")
            if (
                isinstance(raw_approved, str)
                and raw_approved
                and not Path(raw_approved).is_absolute()
            ):
                resolved_pc = dict(pc)
                resolved_pc["approved_sources_yaml"] = str(
                    (src_path.parent / raw_approved).resolve()
                )
                resolved_res = dict(resource)
                resolved_res["power_curve"] = resolved_pc
                payload["resource"] = resolved_res

    tmpdir = tempfile.TemporaryDirectory(prefix="dutchbay_patched_scenario_")
    out_path = (Path(tmpdir.name) / f"{src_path.stem}{suffix}").resolve()
    try:
        with out_path.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(payload, handle, sort_keys=False)
            handle.flush()
    except Exception:
        tmpdir.cleanup()
        raise
    _PATCHED_SCENARIO_TMPDIRS[out_path] = tmpdir
    return out_path


def _apply_hydro_to_scenario(
    scenario_path: str | Path,
    hydro_export_path: str | Path,
    adapter_mode: str,
    tolerance_pct: float | None,
    scenario_name: str,
    tech_key: str,
) -> Path:
    """Patch the scenario with a frozen hydro export; return path to patched copy."""
    scenario_dict = _load_yaml_scenario(scenario_path)
    export_dict = _load_hydro_export(hydro_export_path)
    patched = hydro_export_to_scenario_patch(
        scenario_dict,
        export_dict,
        adapter_mode=cast(HydroAdapterMode, adapter_mode),
        tolerance_pct=tolerance_pct,
        tech_key=tech_key,
        scenario=cast(HydroScenarioLevel, scenario_name),
    )
    return _write_temp_patched_scenario_yaml(
        scenario_path, patched, suffix=".patched.yaml"
    )


def _hydra_quoted(value: str | Path) -> str:
    """Quote a command-line override value, so that Hydra reads any file path as text."""
    # Hydra reads a backslash as itself, except in a run of them before a quote.
    text = re.sub(
        r"(\\*)('|$)",
        lambda run: run[1] * 2 + ("\\'" if run[2] else ""),
        str(value),
    )
    return f"'{text}'"


def _producer_reason(stdout: str) -> str:
    """The reason that a failed producer states as JSON; else the end of its output."""
    try:
        return str(json.loads(stdout)["error"])
    except (ValueError, KeyError, TypeError):
        return f"stdout (last 500 chars): ...{stdout[-500:]}"


def _run_wind_producer(
    scenario_yaml_path: str | Path,
    export_scenario: str,
    output_dir: str | Path,
) -> Path:
    """Subprocess the wind-export producer; return path to the JSON it wrote.

    Used only when ``wind_auto_orchestrate=true`` AND ``wind_assessment_json``
    is unset. Requires the ``[wind]`` extra (cdsapi, xarray, netcdf4) to be
    installed in the active Python environment.

    Raises
    ------
    RuntimeError
        If ``cdsapi`` is not importable (i.e. ``[wind]`` extra missing),
        or if the subprocess exits non-zero, or if the export file cannot
        be located after a successful run.
    """
    # Probe for [wind] extra before spawning the subprocess so we fail fast
    # with a clear message rather than a cryptic subprocess error.
    try:
        import cdsapi  # type: ignore[import-not-found,import-untyped,unused-ignore]  # noqa: F401  (availability probe; the ignore lists every code mypy may raise across envs — import-not-found without the [wind] extra vs import-untyped once cdsapi is installed, as it ships no stubs — plus unused-ignore so the suppression is silent in whichever env doesn't need the other two)
    except ImportError as exc:
        raise RuntimeError(
            "wind_auto_orchestrate=true requires the [wind] extra. "
            "Install with: pip install -e '.[wind]'  "
            "Alternatively, provide a pre-computed wind_assessment_json."
        ) from exc

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_json = output_dir / f"wind_export_{export_scenario}.json"

    # Producer prints JSON to stdout per its CLI contract; capture it.
    repo_root = Path(__file__).resolve().parent
    producer = repo_root / "scripts" / "run_wind_analysis_v14.py"
    if not producer.exists():
        raise RuntimeError(f"Wind producer not found at {producer}")

    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")

    logger.info(
        "Auto-orchestrate: invoking wind producer (scenario=%s, export_scenario=%s)",
        scenario_yaml_path,
        export_scenario,
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(producer),
            # The producer takes the site, turbine, losses and tariff from this file, and
            # refuses by name what the scenario does not state (#2698).
            f"scenario={_hydra_quoted(Path(scenario_yaml_path).resolve())}",
            f"export_scenario={export_scenario}",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Wind producer exited {proc.returncode} for {scenario_yaml_path}. "
            f"{_producer_reason(proc.stdout)} "
            f"stderr (last 500 chars): ...{proc.stderr[-500:]}"
        )

    # Persist the captured stdout JSON so subsequent consumers can audit it.
    output_json.write_text(proc.stdout, encoding="utf-8")
    logger.info("Auto-orchestrate: wrote wind export to %s", output_json)
    return output_json


def _apply_wind_to_scenario(
    scenario_path: str | Path,
    wind_export_path: str | Path,
    adapter_mode: str,
    tolerance_pct: float,
    scenario_name: str,
) -> Path:
    """Patch the scenario with the wind export; return path to patched copy.

    Returns the path of a *new* temp file containing the patched scenario.
    The original scenario file on disk is never touched.
    """
    scenario_dict = _load_yaml_scenario(scenario_path)
    export_dict = _load_wind_export(wind_export_path)

    patched = wind_export_to_scenario_patch(
        export_dict,
        scenario_dict,
        scenario_name=scenario_name,
        # adapter_mode is validated for membership inside the callee (it raises
        # on an unknown mode); cast is a no-op at runtime, so the same string
        # value flows through unchanged.
        adapter_mode=cast(AdapterMode, adapter_mode),
        tolerance_pct=float(tolerance_pct),
    )

    # Write inside an isolated TemporaryDirectory outside tracked scenarios/ so an
    # interrupted run can never dirty scenarios/. Cleanup is performed by the
    # ``finally`` block in :func:`cli` via :func:`_cleanup_patched_scenarios`.
    # The original scenario YAML on disk is never mutated.
    out_path = _write_temp_patched_scenario_yaml(
        scenario_path, patched, suffix=".patched.yaml"
    )
    logger.info(
        "Wind→scenario patch applied (mode=%s, tolerance=%.3f%%, scenario=%s)",
        adapter_mode,
        tolerance_pct,
        scenario_name,
    )
    return out_path


def _deep_merge_into(
    base: dict[str, Any], overlay: Mapping[str, Any]
) -> dict[str, Any]:
    """Recursively merge ``overlay`` into ``base`` (overlay wins); returns ``base``.

    Nested mappings merge key-by-key; every non-mapping value (scalars, lists)
    replaces the base value. Used to overlay CLI resource overrides onto a scenario's
    ``resource`` block without discarding sibling keys.
    """
    for key, value in overlay.items():
        existing = base.get(key)
        if isinstance(existing, dict) and isinstance(value, Mapping):
            _deep_merge_into(existing, value)
        else:
            base[key] = value
    return base


def _apply_resource_overrides_to_scenario(
    scenario_path: str | Path,
    resource_overrides: Mapping[str, Any],
) -> Path:
    """Overlay CLI ``resource_overrides`` onto the scenario's ``resource`` block (#683a).

    Deep-merges the override mapping into ``scenario['resource']`` (creating it if
    absent) so wind-resource knobs already drivable in the scenario YAML —
    ``uncertainty.*`` (IEC 61400-15-2 budget / P50 haircut) and the air-density
    corrections under ``wind`` — can also be set from the Hydra CLI without editing
    the committed scenario. Returns the path of a NEW temp file; the original scenario
    on disk is never touched. Cleaned up by the ``finally`` block in :func:`cli`.
    """
    scenario_dict = _load_yaml_scenario(scenario_path)
    resource = scenario_dict.get("resource")
    if not isinstance(resource, dict):
        resource = {}
    _deep_merge_into(resource, resource_overrides)
    scenario_dict["resource"] = resource

    out_path = _write_temp_patched_scenario_yaml(
        scenario_path, scenario_dict, suffix=".patched.yaml"
    )
    logger.info(
        "Resource overrides applied to scenario (keys=%s)",
        sorted(resource_overrides.keys()),
    )
    return out_path


def _apply_run_intake_scenario_physical(
    scenario_path: str | Path,
    record_path: str,
) -> tuple[str, list[str]]:
    """Overlay run-intake ``scenario_physical`` answers onto ``resource.era5`` (#2541).

    Only ``provided`` answers are merged. Returns the original path when nothing applies,
    otherwise a new temp YAML beside the source scenario (same contract as resource
    overrides).
    """
    import json

    from analytics.run_intake import apply_intake_to_scenario, load_intake_catalog
    from analytics.run_intake import verify_intake_record as verify_run_intake

    catalog = load_intake_catalog()
    record = json.loads(Path(record_path).read_text(encoding="utf-8"))
    verify_run_intake(record, catalog)
    scenario_dict = _load_yaml_scenario(scenario_path)
    scenario_dict, applied = apply_intake_to_scenario(scenario_dict, record)
    if not applied:
        return str(scenario_path), []
    out_path = _write_temp_patched_scenario_yaml(
        scenario_path, scenario_dict, suffix=".intake_era5.yaml"
    )
    logger.info("Run intake scenario_physical applied (fields=%s)", applied)
    return str(out_path), applied


def _apply_solar_to_scenario(
    scenario_path: str | Path,
    solar_export_path: str | Path,
    adapter_mode: str,
    tolerance_pct: float,
    scenario_name: str,
    technology: str,
) -> Path:
    """Patch the scenario with a frozen solar export; return path to patched copy.

    Photovoltaic analogue of :func:`_apply_wind_to_scenario`. Consumes a frozen solar
    export via the pvlib-free ``solar_resource.cashflow_adapter.solar_export_to_scenario_patch``
    — the SAME adapter and semantics the API seam uses
    (``app/services/pipeline_service.run_integrated_case``): it patches the per-tech
    ``generation.technologies.<technology>`` block and re-blends
    ``project.capacity_factor``, whereas the wind adapter writes the wind-only
    project headline. No ``pvlib`` import and no ``compute_solar_aep`` call.

    Returns the path of a *new* temp file containing the patched scenario. The original
    scenario file on disk is never touched.
    """
    scenario_dict = _load_yaml_scenario(scenario_path)
    export_dict = _load_solar_export(solar_export_path)

    patched = solar_export_to_scenario_patch(
        export_dict,
        scenario_dict,
        scenario_name=scenario_name,
        # adapter_mode is validated for membership inside the callee (it raises on an
        # unknown mode); cast is a no-op at runtime, so the same string value flows
        # through unchanged.
        adapter_mode=cast(SolarAdapterMode, adapter_mode),
        tolerance_pct=float(tolerance_pct),
        technology=technology,
    )

    # Write inside an isolated TemporaryDirectory outside tracked scenarios/ so an
    # interrupted run can never dirty scenarios/. Cleanup is performed by the
    # ``finally`` block in :func:`cli` via :func:`_cleanup_patched_scenarios`.
    # The original scenario YAML on disk is never mutated.
    out_path = _write_temp_patched_scenario_yaml(
        scenario_path, patched, suffix=".patched.yaml"
    )
    logger.info(
        "Solar→scenario patch applied (mode=%s, tolerance=%.3f%%, scenario=%s, tech=%s)",
        adapter_mode,
        tolerance_pct,
        scenario_name,
        technology,
    )
    return out_path


def _cleanup_patched_scenarios(paths: list[Path]) -> None:
    """Best-effort remove temp patched-scenario files and temp dirs; never raises.

    Shared by the pipeline ``finally`` (success/pipeline-error path) and the solar
    ingestion error branches (which ``raise SystemExit`` before the pipeline ``try`` is
    entered, so its ``finally`` would not run and any earlier wind temp file would leak).
    """
    for p in paths:
        resolved = p.resolve() if p.exists() else p
        tmpdir = _PATCHED_SCENARIO_TMPDIRS.pop(
            resolved, None
        ) or _PATCHED_SCENARIO_TMPDIRS.pop(p, None)
        try:
            p.unlink(missing_ok=True)
        except OSError as cleanup_exc:  # pragma: no cover (best-effort)
            logger.warning(
                "Could not remove temp patched scenario %s: %s", p, cleanup_exc
            )
        if tmpdir is not None:
            try:
                tmpdir.cleanup()
            except OSError as cleanup_exc:  # pragma: no cover (best-effort)
                logger.warning(
                    "Could not remove temp scenario dir %s: %s",
                    tmpdir.name,
                    cleanup_exc,
                )


def _write_annual_rows_csv(path: Path, annual_rows: Any) -> None:
    """Write annual cashflow rows as CSV (stdlib csv module - no pandas).

    Args:
        path: File path for CSV output.
        annual_rows: List of dicts representing annual cashflow rows.

    Returns:
        None. Writes CSV with header row derived from all dict keys.

    Notes:
        - Uses stdlib csv module for CI stability (no pandas dependency)
        - Handles heterogeneous row schemas (union of all keys)
        - Sorts fieldnames for deterministic column order
        - Skips non-dict entries silently
    """
    if not isinstance(annual_rows, list) or not annual_rows:
        return

    dict_rows = [row for row in annual_rows if isinstance(row, dict)]
    if not dict_rows:
        return

    fieldnames: list[str] = sorted({k for row in dict_rows for k in row.keys()})

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in dict_rows:
            writer.writerow(row)


# ============================================================================
# Hydra CLI Entry Point
# ============================================================================


def _native_receipt_destination(cfg: DictConfig) -> Path | None:
    """Validate the opt-in closed native receipt request (#2170) before any run.

    ``native_receipt.path`` null (the default) changes nothing. When set, it must be
    an absolute path that does not exist yet; the run must write artifacts to an
    absolute ``export_dir``, so every emitter output path is absolute under the root.

    Raises:
        ValueError: The request is malformed or cannot produce a closed receipt.
    """
    block = cfg.get("native_receipt", None)
    if block is None:
        return None
    if not isinstance(block, (DictConfig, dict)):
        raise ValueError("native_receipt must be a mapping with a 'path' key")
    unknown = sorted(str(k) for k in block.keys() if k != "path")
    if unknown:
        raise ValueError(f"native_receipt has unknown key(s): {', '.join(unknown)}")
    raw = block.get("path", None)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip():
        raise ValueError("native_receipt.path must be a non-empty path string")
    destination = Path(raw)
    if not destination.is_absolute():
        raise ValueError("native_receipt.path must be absolute")
    if os.path.lexists(destination):
        raise ValueError("native_receipt.path must not exist yet")
    if not bool(cfg.get("write_artifacts", False)):
        raise ValueError("native_receipt requires write_artifacts=true")
    export_dir = Path(str(cfg.get("export_dir", DEFAULT_PIPELINE_OUTPUT_ROOT)))
    if not export_dir.is_absolute():
        raise ValueError("native_receipt requires an absolute export_dir")
    if destination.resolve().is_relative_to(export_dir.resolve()):
        raise ValueError("native_receipt.path must be outside export_dir")
    return destination


def _run_epc_only_scenario(
    cfg: DictConfig,
    config: str,
    feeder_data: Any = None,
    accounting: Any = None,
    feasibility: Any = None,
) -> bool:
    """Run an EPC-only scenario through the construction-margin model (#1780).

    The run follows the main path's rules (#1760): the emit switches are checked first, so
    a bad one exits 1 as it does for any scenario; each emitter is listed under
    ``result['emitters']`` with the reason it does not run; an earlier ``summary.json`` is
    removed before anything is computed, so a failed run leaves none behind; the short
    construction-margin report (#2698) is written beside the summary; and the written
    summary carries a run manifest and lands in the resolved export directory.

    Args:
        cfg: The Hydra config.
        config: The scenario path.
        feeder_data: The report from :func:`_run_feeder_data`, or ``None``.
        accounting: The report from :func:`_run_accounting_determinations`, or ``None``.
        feasibility: The report from :func:`_run_feasibility_inputs`, or ``None``.

    Returns:
        ``False`` when the scenario is not EPC-only (or cannot be read here), so the
        caller runs the full pipeline. ``True`` after printing the EPC-only result.

    Raises:
        SystemExit: Exit code 1 when the ``epc`` block or the feeder data do not compute.
        ValueError: An emit switch is not true, false or null.
    """
    from app.reports.epc_margin_report import REPORT_NAME, write_epc_margin_report
    from finance.epc_margin import epc_only_result, is_epc_only_scenario

    try:
        raw = _load_yaml_scenario(config)
    except (OSError, ValueError, yaml.YAMLError):
        return False
    if not is_epc_only_scenario(raw):
        return False
    if _native_receipt_destination(cfg) is not None:
        # #2170: the EPC-only result has no emitter receipt to close over.
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "native_receipt is not available for EPC-only scenarios",
                    "config": config,
                },
                indent=2,
            )
        )
        raise SystemExit(1)

    write_artifacts = bool(cfg.get("write_artifacts", False))
    emit_all = emit_all_requested(cfg)
    plan = plan_emitters(cfg, {} if emit_all else None, write_artifacts=write_artifacts)
    export_dir = resolve_output_dir(
        cfg.get("export_dir", DEFAULT_PIPELINE_OUTPUT_ROOT),
        run_scoped=bool(cfg.get("run_scoped", False)),
        run_id=cfg.get("run_id", None),
    )
    if write_artifacts:
        for name in ("summary.json", REPORT_NAME):
            stale = export_dir / name
            if stale.is_file():
                stale.unlink()
                logger.info("Removed the earlier run's %s from %s", name, export_dir)

    result = epc_only_result(raw, config)
    result["run_manifest"] = build_run_manifest(
        raw, validation_mode=str(cfg.get("validation_mode", "strict"))
    ).as_dict()
    if feeder_data is not None and result["status"] == "success":
        # #1075: grid connection data do not need an operating project.
        try:
            result["feeder_data"] = feeder_data(config)
        except (ImportError, RuntimeError, ValueError) as exc:
            result |= {"status": "error", "error": str(exc)}
    if accounting is not None and result["status"] == "success":
        result["accounting_determinations"] = accounting(config)
    if feasibility is not None and result["status"] == "success":
        result["feasibility_inputs"] = feasibility(config, result)
    if emit_all or any(d.run for d in plan.values()):
        emitters: dict[str, dict[str, Any]] = {}
        for flag, decision in plan.items():
            keep = decision.status == STATUS_OFF or (
                decision.source == "emit_all" and not write_artifacts
            )
            emitters[flag] = (
                decision.as_dict()
                if keep
                else {
                    "status": STATUS_NOT_RUN,
                    "source": decision.source,
                    "reason": EPC_ONLY_EMITTER_REASON,
                }
            )
        result["emitters"] = emitters
    print(json.dumps(result, indent=2, sort_keys=True))
    if result["status"] != "success":
        raise SystemExit(1)
    if write_artifacts:
        _safe_mkdir(export_dir)
        _write_json(export_dir / "summary.json", result)
        title = str(raw["epc"].get("description") or Path(config).stem)
        written = write_epc_margin_report(result, title, export_dir)
        logger.info("Construction margin report written to %s", written)
    return True


#: Why no report or workbook emitter runs on an EPC-only scenario.
EPC_ONLY_EMITTER_REASON = (
    "an EPC-only scenario has no operating cashflow, which every report and workbook "
    "emitter reads"
)


@hydra.main(
    version_base="1.3",
    config_path="conf",
    config_name="run_full_pipeline_v14",
)
def cli(cfg: DictConfig) -> None:
    """Hydra CLI entry point for complete lender-grade pipeline.

    Args:
        cfg: Hydra configuration from conf/run_full_pipeline_v14.yaml.
            Required fields:
                - config: Path to scenario YAML file.
            Optional fields (finance):
                - validation_mode: 'strict' or 'off' (default: 'strict').
                - validation_modules: Comma-separated string or array of
                  modules to validate (default: None → all modules).
                - export_dir: Artifact output directory
                  (default: '_out/run_full_pipeline_v14').
                - write_artifacts: Write JSON/CSV files. The committed
                  conf sets it true, so a plain CLI run writes its figures and,
                  under emit_all (on by default), the workbook and every
                  applicable report. Only a config without the key falls back
                  to false (bool(cfg.get("write_artifacts", False))).
                - run_scoped: If true (#735 slice-2), group EVERY artifact of
                  this run — the JSON/CSV dump and the four optional
                  report/workbook emitters — under a per-run subdirectory of
                  export_dir so successive runs do not overwrite each other.
                  Default false → the export_dir root is used unchanged, so
                  committed-scenario output stays byte-identical.
                - run_id: Explicit run-scope subdirectory name; defaults to
                  analytics.output_paths.default_run_id() (v<engine>_<sha12>)
                  when run_scoped is set and this is omitted. Ignored when
                  run_scoped is false.
                - native_receipt.path: #2170 opt-in closed native artifact
                  receipt. Null (default) changes nothing. An absolute, not yet
                  existing path outside an absolute export_dir makes the run write a
                  detached, producer self-attested receipt there after summary.json,
                  and echo its SHA-256 under result['native_receipt']. Any extra,
                  missing or changed file or failed emitter exits 1.
            Optional fields (Sprint 19 W.6 — wind→finance ingestion;
            OFF by default — setting neither of the first two preserves
            pre-Sprint-19 behaviour exactly):
                - wind_assessment_json: Path to a frozen wind-export JSON
                  produced by scripts/run_wind_analysis_v14.py. When set,
                  the finance run consumes this export via
                  wind_resource.cashflow_adapter. Mutually exclusive with
                  wind_auto_orchestrate — an explicit path always wins.
                - wind_auto_orchestrate: If true AND wind_assessment_json
                  is null, subprocess the wind producer to mint a fresh
                  export before the finance run. Requires the [wind] extra
                  (cdsapi, xarray, netcdf4). Default false — lender-grade
                  runs should consume an audited frozen export.
                - adapter_mode: 'overwrite' | 'fill_if_absent' |
                  'validate_only' (default: 'fill_if_absent'). See
                  wind_resource.cashflow_adapter module docstring.
                - wind_tolerance_pct: Symmetric relative drift tolerance
                  in percent for fill_if_absent and validate_only modes
                  (default: 0.5).
                - wind_export_scenario: P-level selector ('P50' | 'P75' |
                  'P90'); must match the scenario field of the export JSON
                  (default: 'P75').
            Optional fields (W4 #614 — solar→finance ingestion; OFF by
            default — leaving solar_assessment_json null skips solar entirely
            and preserves behaviour exactly. Frozen-export only: there is NO
            solar auto-orchestrate analogue and compute_solar_aep is never
            called — the finance path stays pvlib-free, matching the
            'lender-grade runs consume audited frozen exports' design and
            app/services/pipeline_service.run_integrated_case):
                - solar_assessment_json: Path to a frozen solar-export JSON
                  (the serialized output of
                  solar_resource.cashflow_adapter.build_solar_cashflow_export).
                  When set, the finance run consumes this export via
                  solar_resource.cashflow_adapter — it patches the per-tech
                  generation.technologies.<tech> block and re-blends
                  project.capacity_factor. Chains AFTER any wind patch.
                - solar_adapter_mode: 'overwrite' | 'fill_if_absent' |
                  'validate_only' (default: 'fill_if_absent').
                - solar_tolerance_pct: Symmetric relative drift tolerance in
                  percent for fill_if_absent and validate_only (default: 0.5).
                - solar_export_scenario: P-level selector ('P50' | 'P75' |
                  'P90'); must match the scenario field of the export JSON
                  (default: 'P50' — the producer is deterministic P50 today).
                - solar_technology: generation.technologies key the solar
                  export targets (default: 'solar').
            Optional field (#1756 — one switch for all emitters; ON by default,
            owner ruling 2026-11-16; set emit_all=false to run none of them):
                - emit_all: If true (the default, also when unset), every emit_*
                  switch below that is left null turns on. An explicit switch wins. An emitter whose inputs the
                  run lacks is not run and is listed with its reason under
                  result['emitters']. The figures are written first; an emitter
                  that emit_all turns on and that fails is listed as failed and the
                  run completes, while one switched on explicitly still stops the
                  run when it fails. See analytics.emit_selection.
            Optional fields (#656 slice 3 — Executive Workbook emission; follows
            emit_all, so ON by default since #1756; KPIs are byte-identical either way):
                - emit_executive_workbook: If true, write a single-scenario
                  lender Executive Workbook (.xlsx) after a successful run via
                  analytics.executive_workbook.emit_executive_workbook_from_pipeline.
                  The five finance sheets come from the pipeline result; the
                  optional "ResourceTrend" sheet is added only when the supplied
                  frozen wind OR solar export carries a long_term_trend block
                  (#656 wind / #727 solar GHI; ONE sheet, wind-first on a hybrid).
                  No live ERA5/pvlib is run (the finance CLI stays cdsapi-/pvlib-
                  free). Default null (follows emit_all).
                - executive_workbook_path: Target .xlsx path. Default
                  '<export_dir>/executive_workbook.xlsx'. On emission the written
                  path is echoed back under result['executive_workbook_path'].
            Optional fields (#779 — capital-risk Monte-Carlo report emission; follows
            emit_all, so ON by default since #1756 for a scenario with
            monte_carlo.parameters; KPIs are byte-identical either way):
                - emit_capital_risk_report: If true, after a successful run run the
                  CANONICAL MC (analytics.mc.engine — LHS + Iman-Conover, with
                  monte_carlo.allow_toy_fallback forced false so a failed trial
                  raises rather than fabricating a toy metric) over a bounded trial
                  count and render a lender HTML report carrying the capital-risk
                  section, via app.reports.capital_risk_emit. Heavy (each trial is a
                  full evaluation), so batch-path only. Default null (follows emit_all).
                - capital_risk_report.n_trials: Bounded MC trial count for the
                  report tail (NOT the scenario's monte_carlo.n_scenarios). Default
                  2000 (app.reports.capital_risk_emit.DEFAULT_CAPITAL_RISK_N_TRIALS).
                  A lender-grade floor (LENDER_GRADE_MIN_TRIALS = 1000) is enforced:
                  a smaller n_trials fails loud rather than emitting a VaR/CVaR
                  number off a statistically inadequate tail.
                - capital_risk_report.seed: MC seed; defaults to the scenario's
                  monte_carlo.seed.
                - capital_risk_report.npv_metric: 'equity_npv' | 'project_npv' for
                  the NPV-distribution chart. Default 'equity_npv'.
                - capital_risk_report.path: Target .html path. Default
                  '<export_dir>/capital_risk_report.html'. On emission the written
                  path is echoed back under result['capital_risk_report_path'].
            Optional fields (#1752 — the combined lender report, HTML and a DBPL-01
            PDF; follows emit_all, so ON by default for every run with figures; KPIs
            are byte-identical either way):
                - emit_lender_report: If true, after a successful run render the same
                  combined lender report POST /v1/cases/report.pdf builds, through
                  app.reports.report_orchestration (production sensitivity profile:
                  tornado, Morris, PAWN) plus the capital-risk section, via
                  app.reports.lender_report_emit. The Monte Carlo is the capital-risk
                  emitter's own when it ran in this run, otherwise run here under the
                  same lender guards and capital_risk_report settings. Every section
                  left out is listed on the report with its reason. The PDF goes
                  through the DBPL print core; under emit_all a missing [report]
                  extra leaves the HTML and records why there is no PDF, and switched
                  on by name it fails loud. Default null (follows emit_all).
                - lender_report.path: Target .html path. Default
                  '<export_dir>/lender_report.html'. The PDF is written beside it
                  with a .pdf suffix. On emission the record is echoed back under
                  result['lender_report'].
            Optional fields (#739 slice-2 — two-factor interaction-grid report
            emission; follows emit_all, so ON by default since #1756 for a scenario
            with an interaction_grid block; KPIs are byte-identical either way):
                - emit_interaction_grid: If true, after a successful run build the
                  two-factor sensitivity interaction grid (N×M full-pipeline
                  evaluations — heavy, batch-path only, never the synchronous HTTP
                  report route; the #645 latency ledger) and render a lender HTML
                  report carrying the interaction-grid section, via
                  app.reports.interaction_grid_emit. The two drivers and the metric
                  are config-required (the scenario's 'interaction_grid' block); no
                  default pair is imposed, and a missing/malformed block fails loud.
                  Default null (follows emit_all).
                - interaction_grid_report.path: Target .html path. Default
                  '<export_dir>/interaction_grid_report.html'. On emission the written
                  path is echoed back under result['interaction_grid_report_path'].

            Optional fields (#745 slice-1 — cross-technology headline-KPI comparison
            report emission; follows emit_all, so ON by default since #1756 when
            tech_comparison.scenarios is listed; KPIs are byte-identical either way):
                - emit_tech_comparison: If true, after a successful run render a lender
                  HTML report carrying a side-by-side headline-KPI comparison of the
                  compared configs, via app.reports.tech_comparison_emit. Each compared
                  config is run through the CANONICAL pipeline (strict), so every column
                  reconciles to that config's own committed headline KPIs (the multiple
                  full-pipeline runs are heavy — batch-path only, never the synchronous
                  HTTP report route; the #645 latency ledger). The compared scenarios are
                  config-required (tech_comparison.scenarios); no default pair is imposed,
                  and an absent/empty/malformed list or a missing scenario path fails loud.
                  Default null (follows emit_all).
                - tech_comparison.scenarios: A non-empty list of {label, config} entries
                  naming the configs to compare (config-required; this slice compares the
                  wind lender case + the hybrid case that exist — solar-only and
                  hybrid-plus-BESS are a deferred follow-up).
                - tech_comparison.path: Target .html path. Default
                  '<export_dir>/tech_comparison_report.html'. On emission the written path
                  is echoed back under result['tech_comparison_report_path'].

            Optional fields (#884 D8 — advisory GRID-SCREENING report emission; follows
            emit_all, so ON by default since #1756 for a scenario whose grid block has
            study_enabled: true; KPIs are BYTE-IDENTICAL either way; the grid study is advisory
            (bankable=false) and NEVER feeds finance, so no committed KPI moves):
                - emit_grid_screen: If true, after a successful run compose the in-house
                  design-stage grid screens (SCR@POC / GFL-vs-GFM, reactive/PQ-box Mvar
                  shortfall, SCR-coupled harmonics/flicker, RMS ride-through, hybrid-POC
                  composite-SCR, combined frequency-droop, QSTS curtailment split) and
                  render a STANDALONE advisory HTML report, via
                  app.reports.grid_screening_emit. Requires the scenario's grid block with
                  study_enabled: true (fails loud otherwise — CESSPIT). The heavy screens
                  (pandapower / ANDES / OpenDSS) live on this batch path only, never the
                  synchronous HTTP report route (the #645 latency ledger); a missing [grid]
                  engine degrades that screen to an honest 'not run' state (CASPER), it does
                  not crash. Every grid surface carries the un-suppressible SCREENING-not-
                  bankable + EMT-gap caveat + dependency/verification provenance. Default null (follows emit_all).
                - grid_screen_report.path: Target .html path. Default
                  '<export_dir>/grid_screening_report.html'. On emission the written path is
                  echoed back under result['grid_screening_report_path'].

    Returns:
        None. Prints JSON result to stdout. Optionally writes artifacts.
        On wind- or solar-ingestion failure, prints a structured error JSON
        with ``status='error'`` and ``phase='wind_resource_ingestion'`` /
        ``phase='solar_resource_ingestion'`` (or
        ``error_type='WindAdapterDriftError'`` /
        ``error_type='SolarAdapterDriftError'`` for drift failures) and
        exits 1 before the finance pipeline runs.

    Raises:
        SystemExit: Exit code 1 on any failure (missing config, wind
            ingestion error, drift threshold breach, or pipeline error).
    """
    config = cfg.get("config")
    if not config:
        error_result: dict[str, Any] = {
            "status": "error",
            "error": "Missing 'config' parameter",
            "usage": (
                "python run_full_pipeline_v14.py "
                "config=scenarios/example_a.yaml "
                "[validation_mode=strict] "
                "[validation_modules=cashflow,debt] "
                "[export_dir=_out/release_run] "
                "[write_artifacts=true] "
                "[wind_assessment_json=_out/wind_assessment/dutchbay_P75.json] "
                "[wind_auto_orchestrate=false] "
                "[adapter_mode=fill_if_absent] "
                "[wind_tolerance_pct=0.5] "
                "[wind_export_scenario=P75] "
                "[solar_assessment_json=_out/solar_assessment/dutchbay_P50.json] "
                "[solar_adapter_mode=fill_if_absent] "
                "[solar_tolerance_pct=0.5] "
                "[solar_export_scenario=P50] "
                "[solar_technology=solar]"
            ),
        }
        print(json.dumps(error_result, indent=2))
        raise SystemExit(1)

    # #2170: opt-in closed native receipt; validated before anything is computed.
    try:
        native_receipt_path = _native_receipt_destination(cfg)
        dfi_workbook_path = _dfi_workbook_destination(cfg, native_receipt_path)
        # #2541: the run intake questionnaire is checked on every run.
        run_intake_status = _run_intake_status(cfg, str(config))
        # #2226: supplied cost registers are checked before anything is computed.
        cost_registers = _run_cost_registers(cfg, run_intake_status, str(config))
        bess_answers = _run_bess_contract_answers(run_intake_status, str(config))
        # #1075: supplied grid connection data are checked the same way.
        feeder_data = _run_feeder_data(cfg, run_intake_status, str(config))
        # #2052: signed accounting and tax determinations too.
        accounting = _run_accounting_determinations(run_intake_status, str(config))
        # #1991: and the outside evidence and reviews of the feasibility study.
        feasibility = _run_feasibility_inputs(run_intake_status, str(config))
        # #1428: an opted-in carbon-credit block is refused or accepted here too.
        carbon_credits = _run_carbon_credits(str(config))
        # The physical answers may replace ``config`` with a patched copy later.
        scenario_file = str(config)
    except ValueError as exc:
        print(
            json.dumps(
                {"status": "error", "error": str(exc), "config": str(config)},
                indent=2,
            )
        )
        raise SystemExit(1) from exc

    # #1780: an EPC-only scenario (an epc block and no operating project) is a
    # construction-margin deal with no operating cashflow, so it runs the margin model
    # alone and prints its result; it exits 1 when the block does not compute. A file
    # that cannot be read here falls through, so the pipeline reports it as before.
    if _run_epc_only_scenario(cfg, str(config), feeder_data, accounting, feasibility):
        return

    # ------------------------------------------------------------------
    # Sprint 19 W.6: optional wind-resource ingestion.
    #
    # OFF by default — if neither wind_assessment_json nor
    # wind_auto_orchestrate is set, control falls straight through to
    # run_v14_pipeline with the original config path. This preserves the
    # pre-Sprint-19 behaviour exactly for callers that don't opt in.
    # ------------------------------------------------------------------
    wind_assessment_json = cfg.get("wind_assessment_json", None)
    wind_auto_orchestrate = bool(cfg.get("wind_auto_orchestrate", False))
    adapter_mode = str(cfg.get("adapter_mode", "fill_if_absent"))
    wind_tolerance_pct = _resolve_pipeline_float_default(cfg, "wind_tolerance_pct")
    wind_export_scenario = str(cfg.get("wind_export_scenario", "P75"))

    # ------------------------------------------------------------------
    # W4 (#614): optional solar-resource ingestion (frozen export only).
    #
    # OFF by default — solar_assessment_json defaults to null, so when it
    # is unset the solar block is skipped entirely and CLI behaviour is
    # byte-identical (no committed scenario passes a solar export). There is
    # deliberately NO solar auto-orchestrate analogue: lender-grade runs
    # consume an audited frozen export, and the finance stack stays pvlib-free
    # (compute_solar_aep is never called here). When set, the solar export
    # flows through solar_resource.cashflow_adapter with the SAME semantics as
    # app/services/pipeline_service.run_integrated_case, patching the per-tech
    # generation block and re-blending the project headline. It chains AFTER
    # the wind patch (wind writes the project headline; solar re-blends it),
    # matching run_integrated_case's wind-then-solar ordering.
    # ------------------------------------------------------------------
    solar_assessment_json = cfg.get("solar_assessment_json", None)
    solar_adapter_mode = str(cfg.get("solar_adapter_mode", "fill_if_absent"))
    solar_tolerance_pct = _resolve_pipeline_float_default(cfg, "solar_tolerance_pct")
    solar_export_scenario = str(cfg.get("solar_export_scenario", "P50"))
    solar_technology = str(cfg.get("solar_technology", "solar"))

    hydro_assessment_json = cfg.get("hydro_assessment_json", None)
    hydro_adapter_mode = str(cfg.get("hydro_adapter_mode", "fill_if_absent"))
    hydro_adapter_tolerance_raw = cfg.get("hydro_adapter_tolerance_pct", None)
    hydro_export_scenario = str(cfg.get("hydro_export_scenario", "P50"))
    hydro_tech_key = str(cfg.get("hydro_tech_key", "hydro"))

    # ------------------------------------------------------------------
    # #656 (slice 3): optional single-scenario Executive Workbook emission
    # (follows emit_all, #1756). When on, after a successful finance run this CLI
    # writes a lender-facing .xlsx via
    # analytics.executive_workbook.emit_executive_workbook_from_pipeline —
    # the genuine live caller of build_executive_workbook. The five finance
    # sheets are assembled from the pipeline result; the optional
    # "ResourceTrend" sheet is added only when a supplied frozen wind export
    # carries a long_term_trend block. Emission derives no financial value and
    # never mutates KPIs, so the KPIs and the JSON/CSV dump are byte-identical
    # with it on or off.
    # ------------------------------------------------------------------
    # #1756: every emit_* switch is read through analytics.emit_selection, which adds
    # emit_all (one switch for all emitters). An explicit switch wins over emit_all; an unset
    # one follows it. emit_all is on by default (owner ruling 2026-11-16); with it off each
    # switch behaves exactly as it did before #1756.
    # This early plan validates the switches before the finance run; under emit_all the plan
    # is made again against the effective scenario just before the emitters run.
    # With write_artifacts=false, emit_all switches nothing on (#1760 assurance L-1): a run that
    # writes no figures writes no report either, as on main; a switch set by name still runs.
    emit_all = emit_all_requested(cfg)
    emit_plan = plan_emitters(
        cfg,
        {} if emit_all else None,
        write_artifacts=bool(cfg.get("write_artifacts", False)),
    )
    emit_executive_workbook = emit_plan["emit_executive_workbook"].run
    executive_workbook_path = cfg.get("executive_workbook_path", None)
    executive_workbook_include_mc = cfg.get("executive_workbook_include_mc", False)
    if type(executive_workbook_include_mc) is not bool:
        raise ValueError("executive_workbook_include_mc must be a boolean")

    # ------------------------------------------------------------------
    # #779: optional capital-risk (Monte-Carlo) report emission (follows emit_all, #1756).
    # When true, after a successful finance run this CLI runs the CANONICAL MC
    # (analytics.mc.engine, allow_toy_fallback forced false — no fabricated
    # trials) over a BOUNDED trial count and renders a lender HTML report that
    # carries the capital-risk section, via app.reports.capital_risk_emit. It is
    # heavy (each trial is a full v14 evaluation), so it belongs in this batch
    # path, never the synchronous HTTP report route. Emission derives no committed
    # KPI, so the KPIs are byte-identical with it on or off.
    # ------------------------------------------------------------------
    emit_capital_risk_report = emit_plan["emit_capital_risk_report"].run
    capital_risk_report_cfg = cfg.get("capital_risk_report", None) or {}

    # #1752: the combined lender report (follows emit_all). It reuses the capital-risk Monte
    # Carlo of this run when that emitter ran, and lists every section it left out.
    emit_lender_report = emit_plan["emit_lender_report"].run
    lender_report_cfg = cfg.get("lender_report", None) or {}

    # #739 slice-2: optional two-factor interaction-grid report emission (follows emit_all); the
    # drivers/metric are config-required (interaction_grid block), no default pair is imposed.
    emit_interaction_grid = emit_plan["emit_interaction_grid"].run
    interaction_grid_cfg = cfg.get("interaction_grid_report", None) or {}
    yield_consistency_cfg = cfg.get("yield_consistency", None) or {}
    feasibility_contract_projection_cfg = (
        cfg.get("feasibility_contract_projection", None) or {}
    )
    fx_report_cfg = cfg.get("fx_report", None) or {}
    feasibility_annexures_cfg = cfg.get("feasibility_annexures", None) or {}
    bankability_pack_cfg = cfg.get("bankability_pack", None) or {}
    gis_visual_emitter_cfg = cfg.get("gis_visual_emitter", None) or {}

    # #683 (a): optional CLI-overridable wind-resource knobs. A ``resource_overrides``
    # mapping (uncertainty budget / P50 haircut, air-density corrections, ...) is
    # deep-merged onto the scenario's ``resource`` block, so knobs already drivable in
    # the scenario YAML can also be set from the CLI. OFF by default (null) — when unset
    # the original scenario path flows straight through, byte-identical.
    resource_overrides = cfg.get("resource_overrides", None)

    # #745 slice-1: optional cross-technology headline-KPI comparison report emission (follows
    # emit_all); the compared scenarios are config-required (tech_comparison.scenarios list of
    # {label, config} entries), no default scenario pair is imposed. Each compared config is run
    # through the CANONICAL pipeline (strict), so every column reconciles to that config's own
    # committed headline KPIs (the lender-integrity basis, per #745).
    emit_tech_comparison = emit_plan["emit_tech_comparison"].run
    tech_comparison_cfg = cfg.get("tech_comparison", None) or {}

    # #884 D8: optional advisory grid-screening report emission (follows emit_all); the study is
    # advisory (bankable=false) and NEVER feeds finance, so the KPIs are byte-identical with it
    # on or off. Requires the scenario's grid block with study_enabled: true (under emit_all a
    # scenario without it is listed as not run; switched on explicitly, it fails loud). The heavy screens are on this
    # batch path only; a missing [grid] engine degrades gracefully (CASPER).
    emit_grid_screen = emit_plan["emit_grid_screen"].run
    emit_project_accounting = emit_plan["emit_project_accounting"].run
    grid_screen_cfg = cfg.get("grid_screen_report", None) or {}

    effective_config: str = str(config)
    # Temp patched-scenario files (resource-overrides then wind then solar) to clean up
    # in ``finally``.
    patched_scenario_paths: list[Path] = []
    # Resolved frozen wind-/solar-export path (if any), captured for the optional
    # Executive Workbook step so it can read the long_term_trend block from either
    # (#656 wind / #727 solar). The workbook fills ONE ResourceTrend sheet, wind-first.
    resolved_wind_json_path: Path | None = None
    resolved_solar_json_path: Path | None = None
    try:
        if run_intake_status.get("status") == "submitted" and run_intake_status.get(
            "path"
        ):
            config, era5_applied = _apply_run_intake_scenario_physical(
                config, str(run_intake_status["path"])
            )
            run_intake_status["scenario_physical_applied"] = era5_applied
            if era5_applied:
                run_intake_status["applied"] = True
                effective_config = str(config)
                patched_scenario_paths.append(Path(config))
        # #683 (a): apply CLI resource overrides FIRST so any subsequent wind/solar
        # patch builds on the overridden resource block. Empty/absent -> no-op ->
        # the original scenario path flows through unchanged (byte-identical).
        if resource_overrides:
            overrides_dict = OmegaConf.to_container(resource_overrides, resolve=True)
            if not isinstance(overrides_dict, Mapping):
                raise ValueError(
                    "resource_overrides must be a mapping (e.g. "
                    "'resource_overrides={uncertainty:{p50_haircut_pct:0.05}}'); "
                    f"got {type(overrides_dict).__name__}"
                )
            resource_patched_path = _apply_resource_overrides_to_scenario(
                scenario_path=config,
                resource_overrides=cast(Mapping[str, Any], overrides_dict),
            )
            patched_scenario_paths.append(resource_patched_path)
            config = str(resource_patched_path)
            effective_config = str(resource_patched_path)
        if wind_assessment_json or wind_auto_orchestrate:
            # Resolve the wind export path: either explicitly supplied or
            # produced via auto-orchestrate subprocess.
            if wind_assessment_json:
                wind_json_path = Path(str(wind_assessment_json))
                if not wind_json_path.exists():
                    raise FileNotFoundError(
                        f"wind_assessment_json={wind_json_path} does not exist"
                    )
            else:
                wind_json_path = _run_wind_producer(
                    scenario_yaml_path=config,
                    export_scenario=wind_export_scenario,
                    output_dir=Path(
                        str(cfg.get("export_dir", DEFAULT_PIPELINE_OUTPUT_ROOT))
                    )
                    / "wind_export",
                )

            resolved_wind_json_path = wind_json_path

            patched_scenario_path = _apply_wind_to_scenario(
                scenario_path=config,
                wind_export_path=wind_json_path,
                adapter_mode=adapter_mode,
                tolerance_pct=wind_tolerance_pct,
                scenario_name=wind_export_scenario,
            )
            patched_scenario_paths.append(patched_scenario_path)
            effective_config = str(patched_scenario_path)
    except WindAdapterDriftError as e:
        # Surface as structured error — lender CI should fail loudly.
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": "WindAdapterDriftError",
            "field": e.field,
            "wind_value": e.wind_value,
            "scenario_value": e.scenario_value,
            "drift_pct": e.drift_pct,
            "tolerance_pct": e.tolerance_pct,
            "adapter_mode": e.mode,
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Wind→scenario adapter raised drift error: %s", e)
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e
    except (FileNotFoundError, RuntimeError, ValueError) as e:
        # Catches: missing wind_assessment_json, [wind]-extra-missing subprocess
        # probe failure, malformed wind export JSON, scenario YAML parse error.
        # Surface as structured JSON consistent with the WindAdapterDriftError
        # branch above so CI can parse the failure uniformly.
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": type(e).__name__,
            "phase": "wind_resource_ingestion",
            "config": str(config),
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Wind→scenario ingestion failed: %s", e)
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e

    # ------------------------------------------------------------------
    # W4 (#614): optional solar-resource ingestion — chains on effective_config
    # (which already carries any wind patch), mirroring run_integrated_case's
    # wind-then-solar ordering. OFF unless solar_assessment_json is set.
    # ------------------------------------------------------------------
    try:
        if solar_assessment_json:
            solar_json_path = Path(str(solar_assessment_json))
            if not solar_json_path.exists():
                raise FileNotFoundError(
                    f"solar_assessment_json={solar_json_path} does not exist"
                )
            resolved_solar_json_path = solar_json_path
            patched_scenario_path = _apply_solar_to_scenario(
                scenario_path=effective_config,
                solar_export_path=solar_json_path,
                adapter_mode=solar_adapter_mode,
                tolerance_pct=solar_tolerance_pct,
                scenario_name=solar_export_scenario,
                technology=solar_technology,
            )
            patched_scenario_paths.append(patched_scenario_path)
            effective_config = str(patched_scenario_path)
    except SolarAdapterDriftError as e:
        # Surface as structured error — lender CI should fail loudly. Mirrors the
        # WindAdapterDriftError branch; note the solar detail field is ``solar_value``.
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": "SolarAdapterDriftError",
            "field": e.field,
            "solar_value": e.solar_value,
            "scenario_value": e.scenario_value,
            "drift_pct": e.drift_pct,
            "tolerance_pct": e.tolerance_pct,
            "adapter_mode": e.mode,
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Solar→scenario adapter raised drift error: %s", e)
        # A wind temp file may have been minted before solar failed — the pipeline
        # ``finally`` will not run because we exit here, so clean up now.
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e
    except (FileNotFoundError, RuntimeError, ValueError) as e:
        # Catches: missing solar_assessment_json, malformed solar export JSON,
        # scenario YAML parse error, a bad adapter_mode/scenario_name. Surface as
        # structured JSON consistent with the wind ingestion path so CI can parse the
        # failure uniformly.
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": type(e).__name__,
            "phase": "solar_resource_ingestion",
            "config": str(config),
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Solar→scenario ingestion failed: %s", e)
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e

    # ------------------------------------------------------------------
    # Phase 3 (#2634): optional mini-hydro frozen-export ingestion — chains
    # AFTER solar. OFF unless hydro_assessment_json is set.
    # ------------------------------------------------------------------
    try:
        if hydro_assessment_json is not None:
            if (
                not isinstance(hydro_assessment_json, str)
                or not hydro_assessment_json.strip()
            ):
                raise ValueError(
                    "hydro_assessment_json must be a non-empty string or null"
                )
            hydro_tolerance_pct: float | None
            if hydro_adapter_tolerance_raw is None:
                hydro_tolerance_pct = None
            elif isinstance(hydro_adapter_tolerance_raw, bool) or not isinstance(
                hydro_adapter_tolerance_raw, (int, float)
            ):
                raise ValueError(
                    "hydro_adapter_tolerance_pct must be a finite non-boolean number"
                )
            else:
                hydro_tolerance_pct = float(hydro_adapter_tolerance_raw)
            hydro_json_path = Path(hydro_assessment_json)
            if not hydro_json_path.exists():
                raise FileNotFoundError(
                    f"hydro_assessment_json={hydro_json_path} does not exist"
                )
            patched_scenario_path = _apply_hydro_to_scenario(
                scenario_path=effective_config,
                hydro_export_path=hydro_json_path,
                adapter_mode=hydro_adapter_mode,
                tolerance_pct=hydro_tolerance_pct,
                scenario_name=hydro_export_scenario,
                tech_key=hydro_tech_key,
            )
            patched_scenario_paths.append(patched_scenario_path)
            effective_config = str(patched_scenario_path)
    except HydroAdapterDriftError as e:
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": "HydroAdapterDriftError",
            "field": e.field,
            "hydro_value": e.hydro_value,
            "scenario_value": e.scenario_value,
            "drift_pct": e.drift_pct,
            "tolerance_pct": e.tolerance_pct,
            "adapter_mode": e.mode,
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Hydro→scenario adapter raised drift error: %s", e)
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e
    except (FileNotFoundError, RuntimeError, ValueError) as e:
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": type(e).__name__,
            "phase": "hydro_resource_ingestion",
            "config": str(config),
        }
        print(json.dumps(error_result, indent=2))
        logger.error("Hydro→scenario ingestion failed: %s", e)
        _cleanup_patched_scenarios(patched_scenario_paths)
        raise SystemExit(1) from e

    validation_mode = cfg.get("validation_mode", "strict")

    modules_raw = cfg.get("validation_modules", None)
    if isinstance(modules_raw, str):
        validation_modules = [m.strip() for m in modules_raw.split(",") if m.strip()]
    elif modules_raw is None:
        validation_modules = None
    else:
        validation_modules = list(modules_raw)

    try:
        result = run_v14_pipeline(
            config=effective_config,
            validation_mode=str(validation_mode),
            validation_modules=validation_modules,
        )

        # Stamp an auditable run manifest (resolved-config hash + engine version +
        # commit) so summary.json is reproducible and tamper-evident (ICAEW posture).
        # Stamp-if-absent (#577): the engine now stamps the manifest itself from the
        # RESOLVED config it evaluated, which is the binding stamp and wins here.
        _stamp_manifest_if_absent(result, effective_config, str(validation_mode))

        write_artifacts = bool(cfg.get("write_artifacts", False))
        export_dir_raw = cfg.get("export_dir", DEFAULT_PIPELINE_OUTPUT_ROOT)

        # #735 slice-2: resolve the artifact directory ONCE, up front, so every
        # pipeline artifact — the four report/workbook emitters below AND the
        # JSON/CSV dump block — co-scopes under the same directory. At the
        # default (run_scoped=False) the resolver returns export_dir_raw
        # unchanged, so committed runs write to exactly the same paths
        # (byte-identical); opt-in run-scoping (run_scoped/run_id cfg knobs,
        # default off) groups the whole run under one reproducible subdirectory
        # instead of scattering the JSON block into a scoped dir while the
        # reports land un-scoped. Only the DEFAULT report paths are derived from
        # this; an explicit user-supplied path still wins unchanged (below).
        export_dir_scoped = resolve_output_dir(
            export_dir_raw,
            run_scoped=bool(cfg.get("run_scoped", False)),
            run_id=cfg.get("run_id", None),
        )

        # #1756: the figures are written BEFORE the emitter plan and before any emitter runs, so
        # nothing an analysis does (planning included) can stop them being written (owner ruling
        # 2026-11-16 07:15Z). summary.json, which records the emitters' outcome, is written after.
        if write_artifacts:
            # #735: route through the single-source resolver. Default (run_scoped=False) returns
            # the configured root unchanged, so committed runs write to the same paths
            # (byte-identical). Slice-2: reuse the one export_dir_scoped resolved up front so the
            # JSON/CSV block co-scopes with the four report emitters under the same directory.
            export_dir = export_dir_scoped
            _safe_mkdir(export_dir)
            # #1760 assurance M-1: summary.json records this run's outcome and is written last,
            # so one left by an earlier run is removed now. A run that stops before the end
            # (an emitter switched on by name that fails) then leaves no summary that
            # describes another run beside this run's figures.
            stale_summary = export_dir / "summary.json"
            if stale_summary.is_file():
                stale_summary.unlink()
                logger.info(
                    "Removed the earlier run's summary.json from %s", export_dir
                )

            if isinstance(result, dict):
                if "kpis" in result:
                    _write_json(export_dir / "kpis.json", result.get("kpis"))
                    logger.info("Wrote kpis.json to %s", export_dir / "kpis.json")

                if "debt_result" in result:
                    _write_json(
                        export_dir / "debt_result.json", result.get("debt_result")
                    )
                    logger.info(
                        "Wrote debt_result.json to %s", export_dir / "debt_result.json"
                    )

                if "equity_distribution" in result:
                    _write_json(
                        export_dir / "equity_distribution.json",
                        result.get("equity_distribution"),
                    )
                    logger.info(
                        "Wrote equity_distribution.json to %s",
                        export_dir / "equity_distribution.json",
                    )

                if "annual_rows" in result:
                    _write_annual_rows_csv(
                        export_dir / "annual_rows.csv", result.get("annual_rows")
                    )
                    logger.info(
                        "Wrote annual_rows.csv to %s", export_dir / "annual_rows.csv"
                    )

        # #2873: run resource_assurance AFTER the #1756 figures-write block and
        # BEFORE summary.json so an unreadable scenario re-read never stops figures.
        if isinstance(result, dict):
            from wind_resource.resource_assurance import (
                assess_scenario_resource_assurance,
            )

            ra_cfg: Mapping[str, Any] | None = None
            if isinstance(effective_config, Mapping):
                ra_cfg = effective_config
            else:
                try:
                    ra_cfg = load_scenario_config(str(effective_config))
                except (
                    Exception
                ) as exc:  # noqa: BLE001 - recorded with its reason, never silent
                    logger.warning(
                        "Resource assurance scenario re-read failed (%s: %s)",
                        type(exc).__name__,
                        exc,
                    )
                    result["resource_assurance"] = {
                        "status": "unavailable",
                        "reason": (
                            "the effective scenario cannot be read again for resource "
                            f"assurance: {type(exc).__name__}: {exc}"
                        ),
                        "lender_reliance_granted": False,
                    }
            if ra_cfg is not None:
                result["resource_assurance"] = assess_scenario_resource_assurance(
                    ra_cfg
                )

        # #1756 / #2170: populate intake, cost-package, BESS contract-terms, and
        # feeder_data blocks AFTER figures are written and BEFORE emitters,
        # feasibility_inputs (which reads result["feeder_data"]), summary.json, and
        # write_pipeline_closed_native so sealed summaries match stdout and errors
        # abort before writing artifacts.
        if isinstance(result, dict):
            result["run_intake"] = run_intake_status
            if cost_registers is not None:
                result["cost_packages"] = cost_registers(effective_config)
            result["cost_package_statement"] = _run_cost_package_statement(
                effective_config, Path(str(config)).name, result.get("cost_packages")
            )
            # #2062: the open terms of the battery's contract, for a scenario that names one.
            from analytics.bess_contract_terms import contract_terms_result

            bess_terms = contract_terms_result(
                _load_yaml_scenario(effective_config),
                scenario=Path(str(config)).stem,
                answers=bess_answers,
            )
            if bess_terms is not None:
                result["bess_contract_terms"] = bess_terms
            if feeder_data is not None:
                result["feeder_data"] = feeder_data(effective_config)

        # #1756: under emit_all, decide which emitters apply to this run from the effective
        # scenario. One whose inputs are absent is recorded as not run with its reason; one that
        # applies runs and, if it fails, is recorded as failed (below). The plan is recorded under
        # result['emitters'] whenever emit_all is on, which is the default. With
        # emit_all=false, retain the legacy output unless a closed native receipt
        # explicitly requires the complete plan (including all-off decisions).
        if emit_all and isinstance(result, dict):
            # The engine read this scenario file earlier in the run; if it cannot be read
            # again, every emitter emit_all would switch on is listed as not run with the
            # reason, and the run goes on (#1760 assurance M-2 audit at cf357629).
            replan_error: str | None = None
            try:
                replan_scenario = dict(load_scenario_config(str(effective_config)))
            except (
                Exception
            ) as exc:  # noqa: BLE001 - listed with its reason, never silent
                replan_scenario = {}
                replan_error = (
                    "the effective scenario cannot be read again to plan the emitters: "
                    f"{type(exc).__name__}: {exc}"
                )
            if replan_error is None:
                validate_emitter_config_placement(cfg, replan_scenario)
            emit_plan = plan_emitters(
                cfg, replan_scenario, write_artifacts=write_artifacts
            )
            if replan_error is not None:
                emit_plan = {
                    flag: (
                        dataclasses.replace(
                            decision,
                            run=False,
                            status=STATUS_NOT_RUN,
                            reason=replan_error,
                        )
                        if decision.source == "emit_all"
                        else decision
                    )
                    for flag, decision in emit_plan.items()
                }
            emit_executive_workbook = emit_plan["emit_executive_workbook"].run
            emit_capital_risk_report = emit_plan["emit_capital_risk_report"].run
            emit_lender_report = emit_plan["emit_lender_report"].run
            emit_interaction_grid = emit_plan["emit_interaction_grid"].run
            emit_tech_comparison = emit_plan["emit_tech_comparison"].run
            emit_grid_screen = emit_plan["emit_grid_screen"].run
            emit_project_accounting = emit_plan["emit_project_accounting"].run
            result["emitters"] = plan_report(emit_plan)
            for decision in emit_plan.values():
                if decision.status == STATUS_NOT_RUN:
                    logger.info(
                        "emit_all: %s not run (%s)", decision.flag, decision.reason
                    )
        elif isinstance(result, dict) and (
            any(decision.run for decision in emit_plan.values())
            or cfg.get("lender_report") is not None
        ):
            validate_emitter_config_placement(
                cfg, dict(load_scenario_config(str(effective_config)))
            )

        if (
            native_receipt_path is not None
            and not emit_all
            and isinstance(result, dict)
        ):
            result["emitters"] = plan_report(emit_plan)

        # #1756 / #1760 (domain D-2, assurance M-1): which default-path files this run owns.
        # The default export directory is shared between runs. One rule decides what a run
        # does with an emitter's default-path outputs (the workbook, each report and its
        # companion files under export_dir):
        #
        # * Under emit_all, when the run writes its figures, every default path is this run's.
        #   All are cleared up front, before any emitter runs, so whatever is left there after
        #   the run was written by this run, even if an emitter switched on by name then stops
        #   it. Each emitter that ends without writing to its default path (not run, failed,
        #   switched off by name, or writing to a configured path) lists what was cleared under
        #   ``removed_stale_outputs``; one that failed is cleared again, of anything it wrote
        #   before failing.
        # * Otherwise (emit_all=false, or write_artifacts=false), an emitter that is attempted
        #   at its default path clears its own default-path outputs first, so a failure cannot
        #   leave an earlier run's file there; nothing else is touched.
        # * A configured path is the caller's and is never cleared. A default-path file beside
        #   it is cleared like any other (#1760 domain D-1 at 7c595118); if the emitter then
        #   writes a companion file there (the capital-risk PNG), it is this run's and is not
        #   listed as removed.
        from analytics.contracts_v14 import QSTS_SYNTHETIC_OUTPUT_CLASS

        unreadable: set[str] = set()

        def _read_optional(block: Any, key: str, default: Any, where: str) -> Any:
            # Every config read between the figures and summary.json that is not inside an
            # emitter goes through here (#1760 assurance M-2 at cf357629). These reads only
            # say which default-path files to keep or clear, so a value that cannot be read
            # (a malformed block, or an interpolation such as ${oc.env:...} that does not
            # resolve) falls back to the default and is logged; it never stops the run. An
            # emitter that runs reads the same key itself, inside _run_emitter, and fails
            # there as before (#1760 domain D-1 for malformed blocks).
            if not isinstance(block, Mapping):
                return default
            try:
                return block.get(key, default)
            except Exception as exc:  # noqa: BLE001 - logged, never silent
                unreadable.add(where)
                logger.warning(
                    "%s.%s cannot be read (%s: %s); using %r to decide which default"
                    " outputs to clear",
                    where,
                    key,
                    type(exc).__name__,
                    exc,
                    default,
                )
                return default

        configured_paths: dict[str, Any] = {
            "emit_executive_workbook": executive_workbook_path,
            "emit_capital_risk_report": _read_optional(
                capital_risk_report_cfg, "path", None, "capital_risk_report"
            ),
            "emit_lender_report": _read_optional(
                lender_report_cfg, "path", None, "lender_report"
            ),
            "emit_interaction_grid": _read_optional(
                interaction_grid_cfg, "path", None, "interaction_grid_report"
            ),
            "emit_tech_comparison": _read_optional(
                tech_comparison_cfg, "path", None, "tech_comparison"
            ),
            "emit_grid_screen": _read_optional(
                grid_screen_cfg, "path", None, "grid_screen_report"
            ),
            "emit_yield_consistency": _read_optional(
                yield_consistency_cfg, "path", None, "yield_consistency"
            ),
            "emit_feasibility_contract_projection": _read_optional(
                feasibility_contract_projection_cfg,
                "path",
                None,
                "feasibility_contract_projection",
            ),
            "emit_fx_report": _read_optional(fx_report_cfg, "path", None, "fx_report"),
            "emit_feasibility_annexures": _read_optional(
                feasibility_annexures_cfg,
                "path",
                None,
                "feasibility_annexures",
            ),
            "emit_bankability_pack": _read_optional(
                bankability_pack_cfg,
                "path",
                None,
                "bankability_pack",
            ),
            "emit_gis_visual_plates": _read_optional(
                gis_visual_emitter_cfg,
                "path",
                None,
                "gis_visual_emitter",
            ),
        }
        config_block_of = {
            "emit_capital_risk_report": "capital_risk_report",
            "emit_lender_report": "lender_report",
            "emit_interaction_grid": "interaction_grid_report",
            "emit_tech_comparison": "tech_comparison",
            "emit_grid_screen": "grid_screen_report",
            "emit_yield_consistency": "yield_consistency",
            "emit_feasibility_contract_projection": "feasibility_contract_projection",
            "emit_fx_report": "fx_report",
            "emit_feasibility_annexures": "feasibility_annexures",
            "emit_bankability_pack": "bankability_pack",
            "emit_gis_visual_plates": "gis_visual_emitter",
        }
        npv_metric = _read_optional(
            capital_risk_report_cfg, "npv_metric", "equity_npv", "capital_risk_report"
        )
        if not isinstance(npv_metric, str) or npv_metric not in (
            "equity_npv",
            "project_npv",
        ):
            raise ValueError(
                "capital_risk_report.npv_metric must be one of "
                f"('equity_npv', 'project_npv'); got {npv_metric!r}"
            )
        from analytics.gis.visual_emitter import (
            DEFAULT_GIS_VISUAL_DIR_NAME,
            DEFAULT_GIS_VISUAL_FILENAMES,
        )
        from app.reports.feasibility_annexures_emit import (
            DEFAULT_FEASIBILITY_ANNEXURES_NAME,
            annexure_artifact_files,
        )

        default_outputs: dict[str, list[Path]] = {
            "emit_executive_workbook": [export_dir_scoped / "executive_workbook.xlsx"],
            "emit_capital_risk_report": [
                export_dir_scoped / "capital_risk_report.html",
                export_dir_scoped / "npv_distribution_{}.png".format(npv_metric),
            ],
            "emit_lender_report": [
                export_dir_scoped / "lender_report.html",
                export_dir_scoped / "lender_report.pdf",
                export_dir_scoped
                / "lender_report_files"
                / "npv_distribution_{}.png".format(npv_metric),
            ],
            "emit_interaction_grid": [
                export_dir_scoped / "interaction_grid_report.html"
            ],
            "emit_tech_comparison": [export_dir_scoped / "tech_comparison_report.html"],
            "emit_grid_screen": [
                export_dir_scoped / "grid_screening_report.html",
                export_dir_scoped
                / QSTS_SYNTHETIC_OUTPUT_CLASS
                / "grid_screening_report.html",
            ],
            "emit_yield_consistency": [
                export_dir_scoped / "yield_consistency.certificate.json"
            ],
            "emit_feasibility_contract_projection": [
                export_dir_scoped / "feasibility_contract_projection.json"
            ],
            "emit_fx_report": [
                export_dir_scoped / "fx_report.json",
                export_dir_scoped / "fx_report.receipt.json",
            ],
            "emit_feasibility_annexures": annexure_artifact_files(
                export_dir_scoped / DEFAULT_FEASIBILITY_ANNEXURES_NAME
            ),
            "emit_bankability_pack": [
                export_dir_scoped / "bankability_pack.json",
            ],
            "emit_gis_visual_plates": [
                export_dir_scoped / DEFAULT_GIS_VISUAL_DIR_NAME / fname
                for fname in DEFAULT_GIS_VISUAL_FILENAMES
            ],
        }

        def _clear_default_outputs(flag: str) -> list[Path]:
            configured = configured_paths.get(flag)
            kept = (
                Path(configured.strip()).resolve()
                if isinstance(configured, str) and configured.strip()
                else None
            )
            export_root = export_dir_scoped.resolve()
            removed: list[Path] = []
            for stale in default_outputs.get(flag, []):
                if stale.is_symlink():
                    raise ValueError(
                        f"Refusing to unlink symlinked default output path: {stale}"
                    )
                if not stale.resolve().is_relative_to(export_root):
                    raise ValueError(
                        f"Refusing to unlink path outside export_dir: {stale}"
                    )
                # Only the configured file itself is the caller's (#1760 domain D-1 at
                # 7c595118); for the directory-valued GIS bundle, keep files directly
                # inside the explicitly targeted directory.
                if kept is not None and (
                    stale.resolve() == kept
                    or (
                        flag == "emit_gis_visual_plates"
                        and stale.parent.resolve() == kept
                    )
                ):
                    continue
                if stale.is_file() and not stale.is_symlink():
                    stale.unlink()
                    removed.append(stale)
            return removed

        def _shown(stale: Path) -> str:
            # Listed relative to the export directory, so the grid screen's two reports of
            # the same name stay apart (#1760 assurance L-1 at 7c595118).
            return stale.relative_to(export_dir_scoped).as_posix()

        owns_default_paths = (
            emit_all
            and write_artifacts
            and isinstance(result, dict)
            and isinstance(result.get("emitters"), dict)
        )
        cleared_up_front: dict[str, list[Path]] = {}
        if owns_default_paths:
            for flag in default_outputs:
                cleared_up_front[flag] = _clear_default_outputs(flag)

        # #1756: an emitter switched on by emit_all (the default) that raises is recorded as
        # failed, with its error, under result['emitters'] and logged as an error; the run
        # carries on, and its figures are already written. An emitter switched on explicitly
        # still stops the run on failure (FRAMEWORK-02), as before #1756.
        actual_emitter_outcomes: dict[str, dict[str, Any]] = {}

        def _run_emitter(flag: str, emit: Callable[[], dict[str, Any]]) -> None:
            # Outside emit_all's ownership, a default path is cleared only for an emitter that
            # is attempted there: not when a path is configured, nor when the configured path
            # could not be read (the emitter then fails reading it, as before #1756).
            if (
                not owns_default_paths
                and not configured_paths.get(flag)
                and config_block_of.get(flag) not in unreadable
            ):
                for stale in _clear_default_outputs(flag):
                    logger.info(
                        "%s: removed earlier output %s before running",
                        flag,
                        _shown(stale),
                    )
            if emit_plan[flag].source != "emit_all" or not isinstance(result, dict):
                outcome = emit()
                actual_emitter_outcomes[flag] = {"status": STATUS_SUCCEEDED, **outcome}
                return
            try:
                outcome = emit()
                actual_emitter_outcomes[flag] = {"status": STATUS_SUCCEEDED, **outcome}
            except Exception as exc:  # noqa: BLE001 - recorded and logged, never silent
                if flag == "emit_lender_report" and isinstance(
                    lender_report_cfg, Mapping
                ):
                    if lender_report_cfg.get("embed_gis_plates") is True:
                        raise
                    visual_cfg = lender_report_cfg.get("visuals")
                    if (
                        isinstance(visual_cfg, Mapping)
                        and visual_cfg.get("enabled") is True
                    ):
                        raise
                    dbpl_cfg = lender_report_cfg.get("dbpl")
                    if isinstance(dbpl_cfg, Mapping):
                        er_cfg = dbpl_cfg.get("evidence_readiness")
                        if (
                            isinstance(er_cfg, Mapping)
                            and er_cfg.get("enabled") is True
                        ):
                            raise
                reason = f"{type(exc).__name__}: {exc}"
                logger.error("emit_all: %s failed (%s)", flag, reason)
                actual_emitter_outcomes[flag] = {
                    "status": STATUS_FAILED,
                    "reason": reason,
                }
                result["emitters"][flag] = {
                    "status": STATUS_FAILED,
                    "source": "emit_all",
                    "reason": reason,
                }

        # Shared MC results are captured once by the capital-risk emitter; sidecar
        # report blocks and GIS plates are captured once by their emitters so the
        # combined single-binder lender report reuses them without recomputation (#3039).
        shared_capital_risk: list[Any] = []
        shared_mc_result: list[Any] = []
        shared_producer_evidence: dict[str, Any] = {}
        shared_interaction_grid: list[Any] = []
        shared_tech_comparison: list[Any] = []
        shared_grid_screen: list[Any] = []
        shared_gis_bundle: list[Any] = []

        def _shared_cohort_content_id() -> str | None:
            """Content identity of the run's shared MC cohort, re-derived (#2170).

            ``None`` when no capital-risk report published a cohort. When the MC
            result is held too, its trial vectors must hash to the report's recorded
            identity, so the receipt never names a cohort the run did not use.
            """
            if not shared_capital_risk:
                return None
            cohort = getattr(shared_capital_risk[0], "cohort_content_id", None)
            if cohort is None:
                return None
            if shared_mc_result:
                from analytics.mc.report_population import require_matching_cohort

                require_matching_cohort(shared_mc_result[0], cohort)
            return str(cohort)

        # #656 (slice 3): optional single-scenario Executive Workbook emission.
        # OFF unless emit_executive_workbook=true (committed scenarios leave it
        # off → byte-identical). Reads no live ERA5: the resource-trend sheet is
        # sourced only from a long_term_trend block riding in the frozen wind
        # export (when one was supplied). Fails loudly on error, since the caller
        # explicitly opted into the workbook (CESSPIT).
        if emit_executive_workbook and isinstance(result, dict):

            def _emit_executive_workbook() -> dict[str, Any]:
                workbook_out = (
                    Path(str(executive_workbook_path))
                    if executive_workbook_path
                    else export_dir_scoped / "executive_workbook.xlsx"
                )
                wind_export_payload = (
                    _read_wind_export_payload(resolved_wind_json_path)
                    if resolved_wind_json_path is not None
                    else None
                )
                # #727: a frozen solar export can ALSO carry a long_term_trend block (GHI
                # dimming/brightening). The workbook fills ONE ResourceTrend sheet; wind
                # takes precedence when both are present (see the HYBRID note in
                # emit_executive_workbook_from_pipeline). Solar-only runs fill it from solar.
                solar_export_payload = (
                    _read_solar_export_payload(resolved_solar_json_path)
                    if resolved_solar_json_path is not None
                    else None
                )
                mc_kwargs: dict[str, Any] = {}
                if executive_workbook_include_mc:
                    risk_outcome = actual_emitter_outcomes.get(
                        "emit_capital_risk_report", {}
                    )
                    if (
                        risk_outcome.get("status") == STATUS_SUCCEEDED
                        and shared_mc_result
                        and shared_capital_risk
                    ):
                        # There is no unguarded paired MC workbook fallback.
                        from scripts.emit_validated_mc_workbook import (
                            emit_validated_mc_workbook,
                        )
                        from scripts.verify_native_artifact_receipt import (
                            CohortPairExpectation,
                            ReceiptRunIdentity,
                            capture_cohort_pair,
                        )

                        evidence = shared_producer_evidence
                        if not evidence:
                            raise ValueError(
                                "missing successful capital-risk producer evidence"
                            )
                        workbook_out = workbook_out.absolute()
                        producer_path = Path(evidence["receipt_path"])
                        html_path = Path(evidence["html_path"])
                        if workbook_out.parent != html_path.parent:
                            raise ValueError(
                                "paired native outputs require sibling paths"
                            )
                        wb_receipt_path = workbook_out.with_suffix(".producer.json")
                        pair_path = workbook_out.with_suffix(".pair.json")
                        if os.path.lexists(pair_path):
                            raise ValueError("fresh pair receipt destination required")
                        # Check sidecar against the digest retained at producer return.
                        if (
                            hashlib.sha256(producer_path.read_bytes()).hexdigest()
                            != evidence["sha256"]
                        ):
                            raise ValueError("capital-risk producer receipt changed")
                        record = emit_validated_mc_workbook(
                            result,
                            Path(effective_config),
                            workbook_out,
                            wb_receipt_path,
                            mc_result=shared_mc_result[0],
                            capital_risk=shared_capital_risk[0],
                            expected_run_identity=evidence["run_identity"],
                            expected_cohort=evidence["cohort_content_id"],
                            expected_mc_metadata_sha256=evidence["mc_metadata_sha256"],
                            wind_export=wind_export_payload,
                            solar_export=solar_export_payload,
                        )
                        # The adapter has exclusively published a fresh pair of files.
                        # Under the quiescent-root contract, rollback only those newly
                        # created files if cross-artifact admission fails.
                        pair_created = False
                        try:
                            wb_sidecar_raw = record.receipt_path.read_bytes()
                            wb_sidecar = json.loads(wb_sidecar_raw)
                            if (
                                hashlib.sha256(wb_sidecar_raw).hexdigest()
                                != record.receipt_sha256
                            ):
                                raise ValueError("workbook producer receipt changed")
                            expected = CohortPairExpectation(
                                run_identity=ReceiptRunIdentity.model_validate(
                                    evidence["run_identity"]
                                ),
                                cohort_content_id=evidence["cohort_content_id"],
                                producer_receipt_sha256=evidence["sha256"],
                                workbook_sha256=record.workbook_sha256,
                                dscr_floor=wb_sidecar["risk_config"]["min_dscr"],
                                producer_receipt_path=producer_path.name,
                                html_path=html_path.name,
                                workbook_path=record.workbook_path.name,
                            )
                            pair = capture_cohort_pair(workbook_out.parent, expected)
                            with pair_path.open("xb") as stream:
                                pair_created = True
                                stream.write(pair.canonical_bytes())
                                stream.flush()
                                os.fsync(stream.fileno())
                        except BaseException:
                            if pair_created:
                                pair_path.unlink(missing_ok=True)
                            record.receipt_path.unlink(missing_ok=True)
                            record.workbook_path.unlink(missing_ok=True)
                            raise
                        result["executive_workbook_path"] = str(record.workbook_path)
                        result["mc_artifact_pair"] = {
                            "scope": "paired MC HTML and workbook only; no financial reliance",
                            "cohort_content_id": evidence["cohort_content_id"],
                            "producer_receipt_path": str(producer_path),
                            "producer_receipt_sha256": evidence["sha256"],
                            "workbook_receipt_path": str(record.receipt_path),
                            "workbook_receipt_sha256": record.receipt_sha256,
                            "workbook_sha256": record.workbook_sha256,
                            "pair_receipt_path": str(pair_path),
                            "pair_receipt_sha256": pair.digest(),
                        }
                        return {
                            "artifact_paths": [
                                str(record.workbook_path),
                                str(record.receipt_path),
                                str(pair_path),
                            ],
                            "mc_object_id": str(id(shared_mc_result[0])),
                            "cohort_content_id": evidence["cohort_content_id"],
                        }
                    else:
                        entry = (result.get("emitters") or {}).get(
                            "emit_capital_risk_report"
                        )
                        reason = risk_outcome.get("reason") or (
                            entry.get("reason") if isinstance(entry, Mapping) else None
                        )
                        mc_kwargs["mc_not_run_reason"] = str(
                            reason
                            or "No successfully published capital-risk report and shared cohort; workbook never starts a simulation."
                        )
                written = emit_executive_workbook_from_pipeline(
                    result,
                    workbook_out,
                    wind_export=wind_export_payload,
                    solar_export=solar_export_payload,
                    **mc_kwargs,
                )
                result["executive_workbook_path"] = str(written)
                logger.info("Wrote Executive Workbook to %s", written)
                outcome: dict[str, Any] = {"artifact_paths": [str(written)]}
                mc_result = mc_kwargs.get("mc_result")
                if mc_result is not None:
                    outcome["mc_object_id"] = str(id(mc_result))
                return outcome

            if not executive_workbook_include_mc:
                _run_emitter("emit_executive_workbook", _emit_executive_workbook)

        # #779: optional capital-risk (Monte-Carlo) report emission. OFF unless
        # emit_capital_risk_report=true (committed scenarios leave it off →
        # byte-identical). Runs the canonical MC (allow_toy_fallback forced false)
        # over a bounded n and renders a lender report with the capital-risk
        # section. Fails loud on error, since the caller explicitly opted in
        # (CESSPIT). Imported lazily so the report stack (jinja/matplotlib) is not
        # pulled onto the finance CLI's import path unless this step runs.
        # #1752: the capital-risk emitter hands its report here, so the lender report below
        # reuses this run's Monte Carlo rather than running a second one.
        if emit_capital_risk_report and isinstance(result, dict):

            def _emit_capital_risk_report() -> dict[str, Any]:
                from app.reports.capital_risk_emit import (
                    DEFAULT_CAPITAL_RISK_N_TRIALS,
                    emit_capital_risk_report_from_pipeline,
                )

                cr_path_raw = capital_risk_report_cfg.get("path", None)
                cr_out = (
                    Path(str(cr_path_raw))
                    if cr_path_raw
                    else export_dir_scoped / "capital_risk_report.html"
                )
                cr_seed_raw = capital_risk_report_cfg.get("seed", None)
                # Callbacks are provisional until native publication succeeds.
                pending_reports: list[Any] = []
                pending_mc: list[Any] = []
                receipt_kwargs: dict[str, Any] = {}
                paired = executive_workbook_include_mc and emit_executive_workbook
                if paired:
                    cr_out = cr_out.absolute()
                    receipt_kwargs["artifact_receipt_path"] = cr_out.with_suffix(
                        ".producer.json"
                    )
                cr_written = emit_capital_risk_report_from_pipeline(
                    result,
                    effective_config,
                    cr_out,
                    n_trials=int(
                        capital_risk_report_cfg.get(
                            "n_trials", DEFAULT_CAPITAL_RISK_N_TRIALS
                        )
                    ),
                    seed=int(cr_seed_raw) if cr_seed_raw is not None else None,
                    npv_metric=str(
                        capital_risk_report_cfg.get("npv_metric", "equity_npv")
                    ),
                    on_report=pending_reports.append,
                    on_mc_result=pending_mc.append,
                    **receipt_kwargs,
                )
                paths = [str(cr_written)]
                if paired:
                    from analytics.mc.report_population import require_matching_cohort
                    from analytics.run_identity import run_identity
                    from analytics.run_manifest import config_sha256 as resolved_hash
                    from scripts.verify_native_artifact_receipt import (
                        ReceiptRunIdentity,
                        _ProducerReceipt,
                    )

                    if len(pending_reports) != 1 or len(pending_mc) != 1:
                        raise ValueError(
                            "paired producer requires exactly one report and MC callback"
                        )
                    producer_path = receipt_kwargs["artifact_receipt_path"]
                    raw = producer_path.read_bytes()
                    producer = _ProducerReceipt.model_validate_json(raw)
                    require_matching_cohort(pending_mc[0], producer.cohort_content_id)
                    if (
                        producer.resolved_run_identity
                        != ReceiptRunIdentity.model_validate(
                            run_identity(result["run_manifest"], "CLI paired producer")
                        )
                    ):
                        raise ValueError("capital-risk producer run identity disagrees")
                    if (
                        pending_reports[0].cohort_content_id
                        != producer.cohort_content_id
                        or resolved_hash(pending_mc[0].metadata)
                        != producer.mc_metadata_sha256
                        or producer.artifact.path != cr_written.name
                        or producer.artifact.sha256
                        != hashlib.sha256(cr_written.read_bytes()).hexdigest()
                        or producer.artifact.size != cr_written.stat().st_size
                    ):
                        raise ValueError(
                            "successful capital-risk producer evidence disagrees"
                        )
                    shared_producer_evidence.update(
                        receipt_path=str(producer_path),
                        html_path=str(cr_written),
                        sha256=hashlib.sha256(raw).hexdigest(),
                        run_identity=producer.resolved_run_identity.model_dump(),
                        cohort_content_id=producer.cohort_content_id,
                        mc_metadata_sha256=producer.mc_metadata_sha256,
                    )
                    paths.append(str(producer_path))
                shared_capital_risk.extend(pending_reports)
                shared_mc_result.extend(pending_mc)
                result["capital_risk_report_path"] = str(cr_written)
                logger.info("Wrote capital-risk report to %s", cr_written)
                # #2170: the NPV-distribution chart is a published file of this emitter,
                # so a closed receipt must find it declared here.
                if pending_reports:
                    png = getattr(pending_reports[0], "npv_distribution_png", None)
                    if png is not None and Path(str(png)).is_file():
                        paths.append(str(png))
                mc_obj = (
                    shared_mc_result[0]
                    if shared_mc_result
                    else (shared_capital_risk[0] if shared_capital_risk else None)
                )
                return {
                    "artifact_paths": paths,
                    "mc_object_id": str(id(mc_obj)) if mc_obj is not None else None,
                    "cohort_content_id": _shared_cohort_content_id(),
                }

            _run_emitter("emit_capital_risk_report", _emit_capital_risk_report)

        if (
            executive_workbook_include_mc
            and emit_executive_workbook
            and isinstance(result, dict)
        ):
            _run_emitter("emit_executive_workbook", _emit_executive_workbook)

        # #739 slice-2: optional two-factor interaction-grid report emission. OFF unless
        # emit_interaction_grid=true (committed scenarios leave it off → byte-identical). Builds
        # the grid (N×M full-pipeline evaluations — heavy, batch-path only, never the synchronous
        # HTTP report route; the #645 latency ledger) from the config-required interaction_grid
        # block and renders a lender report with that section. Fails loud on a missing/malformed
        # block, since the caller explicitly opted in (CESSPIT). Imported lazily so the report
        # stack is not pulled onto the finance CLI's import path unless this step runs.
        if emit_interaction_grid and isinstance(result, dict):

            def _emit_interaction_grid() -> dict[str, Any]:
                from app.reports.interaction_grid_emit import (
                    emit_interaction_grid_report_from_pipeline,
                )

                ig_path_raw = interaction_grid_cfg.get("path", None)
                ig_out = (
                    Path(str(ig_path_raw))
                    if ig_path_raw
                    else export_dir_scoped / "interaction_grid_report.html"
                )
                pending_ig: list[Any] = []
                ig_written = emit_interaction_grid_report_from_pipeline(
                    result,
                    effective_config,
                    ig_out,
                    on_built=pending_ig.append,
                )
                shared_interaction_grid.extend(pending_ig)
                result["interaction_grid_report_path"] = str(ig_written)
                logger.info("Wrote interaction-grid report to %s", ig_written)
                return {"artifact_paths": [str(ig_written)]}

            _run_emitter("emit_interaction_grid", _emit_interaction_grid)

        # #745 slice-1: optional cross-technology headline-KPI comparison report emission. OFF
        # unless emit_tech_comparison=true (committed scenarios leave it off → byte-identical).
        # Runs the CANONICAL pipeline per compared config (heavy multi-run — batch-path only, never
        # the synchronous HTTP report route; the #645 latency ledger) so every column reconciles to
        # that config's own committed headline KPIs, and renders a lender report with that section.
        # Fails loud on an absent/empty/malformed scenarios list or a missing scenario path, since
        # the caller explicitly opted in (CESSPIT). Imported lazily so the report stack is not
        # pulled onto the finance CLI's import path unless this step runs.
        if emit_tech_comparison and isinstance(result, dict):

            def _emit_tech_comparison() -> dict[str, Any]:
                from app.reports.tech_comparison_emit import (
                    emit_tech_comparison_report_from_pipeline,
                )

                tc_path_raw = tech_comparison_cfg.get("path", None)
                tc_out = (
                    Path(str(tc_path_raw))
                    if tc_path_raw
                    else export_dir_scoped / "tech_comparison_report.html"
                )
                pending_tc: list[Any] = []
                tc_written = emit_tech_comparison_report_from_pipeline(
                    result,
                    effective_config,
                    tc_out,
                    scenarios=tech_comparison_cfg.get("scenarios", None),
                    on_built=pending_tc.append,
                )
                shared_tech_comparison.extend(pending_tc)
                result["tech_comparison_report_path"] = str(tc_written)
                logger.info("Wrote tech-comparison report to %s", tc_written)
                return {"artifact_paths": [str(tc_written)]}

            _run_emitter("emit_tech_comparison", _emit_tech_comparison)

        # #884 D8: optional advisory grid-screening report emission. OFF unless
        # emit_grid_screen=true (committed scenarios leave it off → byte-identical). The grid
        # study is ADVISORY (bankable=false) and NEVER feeds finance (CFADS/IRR/DSCR unchanged),
        # so emission derives no committed KPI. Composes the in-house grid screens and writes a
        # STANDALONE advisory HTML report carrying the un-suppressible SCREENING-not-bankable +
        # EMT-gap caveat + dependency/verification provenance. Fails loud on a missing/disabled
        # grid block, since the caller explicitly opted in (CESSPIT). Heavy screens (pandapower/
        # ANDES/OpenDSS) run here on the batch path only, never the synchronous HTTP report route
        # (the #645 latency ledger); a missing [grid] engine degrades that screen (CASPER), not
        # crashes. Imported lazily so the report stack is not pulled onto the finance CLI's import
        # path unless this step runs.
        if emit_grid_screen and isinstance(result, dict):

            def _emit_grid_screen() -> dict[str, Any]:
                from app.reports.grid_screening_emit import (
                    emit_grid_screening_report_from_pipeline,
                )

                gs_path_raw = grid_screen_cfg.get("path", None)
                gs_out = (
                    Path(str(gs_path_raw))
                    if gs_path_raw
                    else export_dir_scoped / "grid_screening_report.html"
                )
                pending_gs: list[Any] = []
                gs_written = emit_grid_screening_report_from_pipeline(
                    result,
                    effective_config,
                    gs_out,
                    on_built=pending_gs.append,
                )
                shared_grid_screen.extend(pending_gs)
                result["grid_screening_report_path"] = str(gs_written)
                logger.info("Wrote grid-screening report to %s", gs_written)
                return {"artifact_paths": [str(gs_written)]}

            _run_emitter("emit_grid_screen", _emit_grid_screen)

        # #2052: set before the accounting annexure, which lists the same rows.
        if accounting is not None and isinstance(result, dict):
            result["accounting_determinations"] = accounting(effective_config)
        # #1428: advisory, beside the main results and read by none of them.
        if carbon_credits is not None and isinstance(result, dict):
            result["carbon_credits"] = carbon_credits(effective_config)
        # #1991: set before the feasibility annexures, which list the same rows.
        if feasibility is not None and isinstance(result, dict):
            result["feasibility_inputs"] = feasibility(effective_config, result)

        if emit_project_accounting and isinstance(result, dict):

            def _emit_project_accounting() -> dict[str, Any]:
                from app.reports.project_accounting_emit import (
                    emit_project_accounting_from_pipeline,
                )

                request = cfg.get("project_accounting_request")
                destination = cfg.get("project_accounting_annexure_dir")
                if not request or not destination:
                    raise ValueError(
                        "explicit accounting request and private output directory required"
                    )
                result["internal_project_accounting_annexure"] = (
                    emit_project_accounting_from_pipeline(
                        result,
                        effective_config,
                        Path(str(request)),
                        Path(str(destination)),
                    )
                )
                return {"artifact_paths": [str(Path(str(destination)))]}

            _run_emitter("emit_project_accounting", _emit_project_accounting)
        # #2019: explicit internal-only risk-debt request; no default directory,
        # no implicit candidate lattice, and never overwrite a prior annexure.
        if emit_plan["emit_risk_debt"].run and isinstance(result, dict):

            def _emit_risk_debt() -> dict[str, Any]:
                from app.reports.risk_debt_emit import emit_risk_debt_from_pipeline

                summary = emit_risk_debt_from_pipeline(cfg, effective_config, result)
                return {"artifact_paths": [str(summary["directory"])]}

            _run_emitter("emit_risk_debt", _emit_risk_debt)

        if emit_plan["emit_joint_spv"].run and isinstance(result, dict):

            def _emit_joint_spv() -> dict[str, Any]:
                from app.reports.joint_spv_emit import emit_joint_spv_from_pipeline

                request = cfg.get("joint_spv_request")
                directory = cfg.get("joint_spv_annexure_dir")
                manifest = result.get("run_manifest")
                if (
                    not isinstance(request, str)
                    or not request.strip()
                    or not isinstance(directory, str)
                    or not directory.strip()
                ):
                    raise ValueError(
                        "explicit joint SPV request and private directory required"
                    )
                if not isinstance(manifest, Mapping) or not isinstance(
                    manifest.get("config_sha256"), str
                ):
                    raise ValueError("joint SPV requires pipeline manifest")
                result["internal_joint_spv_annexure"] = emit_joint_spv_from_pipeline(
                    str(effective_config),
                    request,
                    Path(directory),
                    expected_manifest_config_sha256=manifest["config_sha256"],
                )
                return {
                    "artifact_paths": [
                        str(result["internal_joint_spv_annexure"]["directory"])
                    ]
                }

            _run_emitter("emit_joint_spv", _emit_joint_spv)

        if emit_plan["emit_shared_bess"].run and isinstance(result, dict):

            def _emit_shared_bess() -> dict[str, Any]:
                from app.reports.shared_bess_emit import (
                    run_internal_shared_bess,
                )

                request = cfg.get("shared_bess_request")
                directory = cfg.get("shared_bess_annexure_dir")
                manifest = result.get("run_manifest")
                if (
                    not isinstance(request, str)
                    or not request.strip()
                    or not isinstance(directory, str)
                    or not directory.strip()
                ):
                    raise ValueError(
                        "explicit shared BESS request and private directory required"
                    )
                if not isinstance(manifest, Mapping) or not isinstance(
                    manifest.get("config_sha256"), str
                ):
                    raise ValueError("shared BESS requires pipeline manifest")
                integration = cfg.get("integrated_portfolio_request")
                if integration is not None and (
                    not isinstance(integration, str) or not integration.strip()
                ):
                    raise ValueError("invalid integrated portfolio request path")
                kwargs = {"expected_manifest_config_sha256": manifest["config_sha256"]}
                if integration is not None:
                    kwargs["integrated_request_path"] = integration
                result["internal_shared_bess_annexure"] = run_internal_shared_bess(
                    str(effective_config), request, Path(directory), **kwargs
                )
                return {
                    "artifact_paths": [
                        str(result["internal_shared_bess_annexure"]["directory"])
                    ]
                }

            _run_emitter("emit_shared_bess", _emit_shared_bess)

        if emit_plan["emit_ann_c_joint"].run and isinstance(result, dict):

            def _emit_ann_c_joint() -> dict[str, Any]:
                result["ann_c_joint"] = _run_ann_c_joint(
                    cfg,
                    run_intake_status,
                    export_dir_scoped,
                    _load_yaml_scenario(effective_config),
                )
                return {"artifact_paths": [result["ann_c_joint"]["directory"]]}

            _run_emitter("emit_ann_c_joint", _emit_ann_c_joint)

        if emit_plan["emit_yield_consistency"].run and isinstance(result, dict):

            def _emit_yield_consistency() -> dict[str, Any]:
                from app.reports.yield_consistency_emit import (
                    DEFAULT_YIELD_CERTIFICATE_NAME,
                    emit_yield_consistency_from_pipeline,
                )

                yc_block = cfg.get("yield_consistency", None)
                if yc_block is not None and not isinstance(yc_block, Mapping):
                    raise ValueError(
                        f"yield_consistency must be a mapping; got {type(yc_block).__name__}"
                    )
                yc_map: Mapping[str, Any] = (
                    yc_block if isinstance(yc_block, Mapping) else {}
                )
                yc_path_raw = yc_map.get("path", None)
                target = (
                    Path(str(yc_path_raw))
                    if isinstance(yc_path_raw, str) and yc_path_raw.strip()
                    else export_dir_scoped / DEFAULT_YIELD_CERTIFICATE_NAME
                )
                strict_req = yc_map.get("strict_require_reference", False)
                if type(strict_req) is not bool:
                    raise ValueError(
                        "yield_consistency.strict_require_reference must be a strict bool"
                    )
                scen_res = result.get("scenario_result")
                eval_cfg: Mapping[str, Any]
                if isinstance(scen_res, Mapping) and isinstance(
                    scen_res.get("config"), Mapping
                ):
                    eval_cfg = scen_res["config"]
                else:
                    eval_cfg = load_scenario_config(str(effective_config))
                wind_raw = cfg.get("wind_assessment_json", None)
                solar_raw = cfg.get("solar_assessment_json", None)
                written, cert = emit_yield_consistency_from_pipeline(
                    result,
                    eval_cfg,
                    target,
                    config_path=effective_config,
                    wind_export_path=(
                        Path(str(wind_raw))
                        if isinstance(wind_raw, str) and wind_raw.strip()
                        else None
                    ),
                    solar_export_path=(
                        Path(str(solar_raw))
                        if isinstance(solar_raw, str) and solar_raw.strip()
                        else None
                    ),
                    strict_require_reference=strict_req,
                )
                result["yield_consistency"] = {
                    "certificate_path": str(written),
                    "certificate_sha256": cert.certificate_sha256,
                    "overall_status": cert.overall_status,
                    "provenance_status": cert.provenance_status,
                    "schema_id": cert.schema_id,
                }
                return {"artifact_paths": [str(written)]}

            _run_emitter("emit_yield_consistency", _emit_yield_consistency)

        if emit_plan["emit_feasibility_contract_projection"].run and isinstance(
            result, dict
        ):

            def _emit_feasibility_contract_projection() -> dict[str, Any]:
                from app.reports.feasibility_contract_projection_emit import (
                    DEFAULT_FEASIBILITY_PROJECTION_NAME,
                    emit_feasibility_contract_projection_from_pipeline,
                )

                fcp_block = cfg.get("feasibility_contract_projection", None)
                if fcp_block is not None and not isinstance(fcp_block, Mapping):
                    raise ValueError(
                        "feasibility_contract_projection must be a mapping; "
                        f"got {type(fcp_block).__name__}"
                    )
                fcp_map: Mapping[str, Any] = (
                    fcp_block if isinstance(fcp_block, Mapping) else {}
                )
                fcp_path_raw = fcp_map.get("path", None)
                target = (
                    Path(str(fcp_path_raw))
                    if isinstance(fcp_path_raw, str) and fcp_path_raw.strip()
                    else export_dir_scoped / DEFAULT_FEASIBILITY_PROJECTION_NAME
                )
                written, proj = emit_feasibility_contract_projection_from_pipeline(
                    result, effective_config, target
                )
                result["feasibility_contract_projection"] = {
                    "projection_path": str(written),
                    "projection_sha256": proj.projection_sha256,
                    "run_manifest_sha256": proj.run_manifest_sha256,
                    "volume_inventory_sha256": proj.volume_inventory_sha256,
                    "yield_certificate_sha256": proj.yield_certificate_sha256,
                    "schema_id": proj.schema_id,
                    "report_go": False,
                    "release_authorized": False,
                }
                return {"artifact_paths": [str(written)]}

            _run_emitter(
                "emit_feasibility_contract_projection",
                _emit_feasibility_contract_projection,
            )

        if emit_plan["emit_fx_report"].run and isinstance(result, dict):

            def _emit_fx_report() -> dict[str, Any]:
                from app.reports.fx_report_emit import (
                    DEFAULT_FX_REPORT_NAME,
                    emit_fx_report_from_pipeline,
                )

                fxr_block = cfg.get("fx_report", None)
                if fxr_block is not None and not isinstance(fxr_block, Mapping):
                    raise ValueError(
                        f"fx_report must be a mapping; got {type(fxr_block).__name__}"
                    )
                fxr_map: Mapping[str, Any] = (
                    fxr_block if isinstance(fxr_block, Mapping) else {}
                )
                fxr_path_raw = fxr_map.get("path", None)
                target = (
                    Path(str(fxr_path_raw))
                    if isinstance(fxr_path_raw, str) and fxr_path_raw.strip()
                    else export_dir_scoped / DEFAULT_FX_REPORT_NAME
                )
                report_path, receipt_path, report, receipt = (
                    emit_fx_report_from_pipeline(result, effective_config, target)
                )
                result["fx_report"] = {
                    "report_path": str(report_path),
                    "receipt_path": str(receipt_path),
                    "report_sha256": report.report_sha256,
                    "receipt_sha256": receipt.receipt_sha256,
                    "numeraire_currency": report.numeraire_currency,
                    "reporting_currency": report.reporting_currency,
                    "schema_id": report.schema_id,
                    "f5_02_native_tranche_terms_admitted": False,
                    "release_authorized": False,
                }
                return {"artifact_paths": [str(report_path), str(receipt_path)]}

            _run_emitter("emit_fx_report", _emit_fx_report)

        if emit_plan["emit_feasibility_annexures"].run and isinstance(result, dict):

            def _emit_feasibility_annexures() -> dict[str, Any]:
                from app.reports.feasibility_annexures_emit import (
                    annexure_files_dir,
                    emit_feasibility_annexures_from_pipeline,
                )

                ann_block = cfg.get("feasibility_annexures", None)
                if ann_block is not None and not isinstance(ann_block, Mapping):
                    raise ValueError(
                        "feasibility_annexures must be a mapping; "
                        f"got {type(ann_block).__name__}"
                    )
                ann_map: Mapping[str, Any] = (
                    ann_block if isinstance(ann_block, Mapping) else {}
                )
                ann_path_raw = ann_map.get("path", None)
                target = (
                    Path(str(ann_path_raw))
                    if isinstance(ann_path_raw, str) and ann_path_raw.strip()
                    else export_dir_scoped / DEFAULT_FEASIBILITY_ANNEXURES_NAME
                )
                selected_raw = ann_map.get("annexures", ())
                if selected_raw is None:
                    selected: tuple[str, ...] = ()
                elif isinstance(
                    selected_raw, (str, bytes, bytearray)
                ) or not isinstance(selected_raw, Sequence):
                    raise ValueError(
                        "feasibility_annexures.annexures must be a sequence of "
                        "non-empty strings"
                    )
                else:
                    cleaned_annexures: list[str] = []
                    for item in selected_raw:
                        if type(item) is not str or not item.strip():
                            raise ValueError(
                                "feasibility_annexures.annexures entries must be "
                                f"non-empty strings; got {item!r}"
                            )
                        cleaned_annexures.append(item.strip())
                    selected = tuple(cleaned_annexures)
                scen_res = result.get("scenario_result")
                eval_cfg: Mapping[str, Any]
                if isinstance(scen_res, Mapping) and isinstance(
                    scen_res.get("config"), Mapping
                ):
                    eval_cfg = scen_res["config"]
                else:
                    eval_cfg = load_scenario_config(str(effective_config))
                bundle_path, bundle = emit_feasibility_annexures_from_pipeline(
                    result,
                    eval_cfg,
                    target,
                    selected_annexures=selected,
                    scenario_file=Path(effective_config),
                    quotations=_run_bank_quotations(
                        run_intake_status, str(scenario_file)
                    ),
                )
                result["feasibility_annexures"] = {
                    "bundle_path": str(bundle_path),
                    "bundle_sha256": bundle.bundle_sha256,
                    "schema_id": bundle.schema_id,
                    "selected_annexures": list(bundle.selected_annexures),
                    "statuses": {r.annexure_id: r.status for r in bundle.results},
                    "input_labels": {
                        r.annexure_id: r.input_label for r in bundle.results
                    },
                    "bank_quotations": {
                        r.annexure_id: [
                            row.model_dump(mode="json") for row in r.bank_quotations
                        ]
                        for r in bundle.results
                        if r.bank_quotations
                    },
                    "release_authorized": False,
                }
                for record in bundle.results:
                    if record.status == "refused":
                        logger.warning(
                            "emit_feasibility_annexures: %s refused (%s)",
                            record.annexure_id,
                            record.detail,
                        )
                files_dir = annexure_files_dir(bundle_path)
                return {
                    "artifact_paths": [
                        str(bundle_path),
                        *(
                            str(files_dir / name)
                            for record in bundle.results
                            for name in record.artifact_sha256
                        ),
                    ]
                }

            _run_emitter("emit_feasibility_annexures", _emit_feasibility_annexures)

        if emit_plan["emit_bankability_pack"].run and isinstance(result, dict):

            def _emit_bankability_pack() -> dict[str, Any]:
                from app.reports.bankability_pack_emit import (
                    DEFAULT_BANKABILITY_PACK_NAME,
                    emit_bankability_pack_from_pipeline,
                )

                bp_block = cfg.get("bankability_pack", None)
                if bp_block is not None and not isinstance(bp_block, Mapping):
                    raise ValueError(
                        "bankability_pack must be a mapping; "
                        f"got {type(bp_block).__name__}"
                    )
                bp_map: Mapping[str, Any] = (
                    bp_block if isinstance(bp_block, Mapping) else {}
                )
                bp_path_raw = bp_map.get("path", None)
                target = (
                    Path(str(bp_path_raw))
                    if isinstance(bp_path_raw, str) and bp_path_raw.strip()
                    else export_dir_scoped / DEFAULT_BANKABILITY_PACK_NAME
                )
                scen_res = result.get("scenario_result")
                eval_cfg: Mapping[str, Any]
                if isinstance(scen_res, Mapping) and isinstance(
                    scen_res.get("config"), Mapping
                ):
                    eval_cfg = scen_res["config"]
                else:
                    eval_cfg = load_scenario_config(str(effective_config))
                bp_overlay = {k: v for k, v in bp_map.items() if k != "path"}
                pack_cfg_arg: Mapping[str, Any] | None = (
                    bp_overlay if bp_overlay else None
                )
                pack_path, pack_receipt = emit_bankability_pack_from_pipeline(
                    result,
                    eval_cfg,
                    target,
                    pack_config=pack_cfg_arg,
                )
                result["bankability_pack"] = {
                    "pack_path": str(pack_path),
                    "pack_sha256": pack_receipt.pack_sha256,
                    "schema_id": pack_receipt.schema_id,
                    "included_sections": list(pack_receipt.included_sections),
                    "report_go": False,
                    "board_release_ready": False,
                    "release_authorized": False,
                    "external_certification_granted": False,
                    "finance_eligible": False,
                }
                return {"artifact_paths": [str(pack_path)]}

            _run_emitter("emit_bankability_pack", _emit_bankability_pack)

        if emit_plan["emit_gis_visual_plates"].run and isinstance(result, dict):

            def _emit_gis_visual_plates() -> dict[str, Any]:
                from analytics.gis.visual_emitter import (
                    DEFAULT_GIS_VISUAL_DIR_NAME,
                    emit_gis_visual_plates_from_pipeline,
                )

                gv_block = cfg.get("gis_visual_emitter", None)
                if gv_block is not None and not isinstance(gv_block, Mapping):
                    raise ValueError(
                        "gis_visual_emitter must be a mapping; "
                        f"got {type(gv_block).__name__}"
                    )
                gv_map: Mapping[str, Any] = (
                    gv_block if isinstance(gv_block, Mapping) else {}
                )
                gv_path_raw = gv_map.get("path", None)
                if gv_path_raw is None:
                    target = export_dir_scoped / DEFAULT_GIS_VISUAL_DIR_NAME
                elif type(gv_path_raw) is str and gv_path_raw.strip():
                    target = Path(gv_path_raw.strip())
                else:
                    raise ValueError(
                        "gis_visual_emitter.path must be a non-empty string; "
                        f"got {gv_path_raw!r}"
                    )
                scen_res = result.get("scenario_result")
                eval_cfg: Mapping[str, Any]
                if isinstance(scen_res, Mapping) and isinstance(
                    scen_res.get("config"), Mapping
                ):
                    eval_cfg = scen_res["config"]
                else:
                    eval_cfg = load_scenario_config(str(effective_config))
                gv_receipt, gv_status = emit_gis_visual_plates_from_pipeline(
                    result,
                    eval_cfg,
                    target,
                    emitter_config=gv_map if gv_map else None,
                )
                result["gis_visual_plates"] = gv_status
                if gv_receipt is None:
                    raise ImportError(str(gv_status["reason"]))
                shared_gis_bundle.append(gv_receipt)
                return {
                    "artifact_paths": [
                        *gv_receipt.plate_paths.values(),
                        gv_receipt.catalogue_path,
                        gv_receipt.manifest_path,
                    ]
                }

            _run_emitter("emit_gis_visual_plates", _emit_gis_visual_plates)

        # #1752 / #3039: the combined single-binder lender report, HTML and a DBPL-01 PDF.
        # Runs after interaction_grid, tech_comparison, grid_screen, and gis_visual_plates so
        # already-computed sidecar models and opt-in GIS plates are synthesized directly into
        # the combined binder with zero duplicate evaluations.
        if emit_lender_report and isinstance(result, dict):

            def _emit_lender_report() -> dict[str, Any]:
                from analytics.executive_workbook import (
                    resource_trend_block_from_export,
                )
                from app.reports.lender_report_emit import (
                    LENDER_REPORT_HTML_NAME,
                    build_default_evidence_readiness_input,
                    capital_structure_settings_from_config,
                    cost_storage_settings_from_config,
                    dbpl_settings_from_config,
                    emit_lender_report_from_pipeline,
                    lender_sensitivity_settings_from_config,
                    what_if_lender_risk_settings_from_config,
                )

                lr_path_raw = lender_report_cfg.get("path", None)
                lr_out = (
                    Path(str(lr_path_raw))
                    if lr_path_raw
                    else export_dir_scoped / LENDER_REPORT_HTML_NAME
                )
                cr_entry = (result.get("emitters") or {}).get(
                    "emit_capital_risk_report"
                )
                cr_not_run = None
                if not shared_capital_risk and isinstance(cr_entry, dict):
                    # Never re-attempt a Monte Carlo this run already declined or failed:
                    # list the capital-risk emitter's own reason instead.
                    if cr_entry.get("status") == STATUS_FAILED:
                        cr_not_run = (
                            "not run: the capital-risk Monte Carlo failed in this run ("
                            f"{cr_entry.get('reason')})"
                        )
                    elif cr_entry.get("status") == STATUS_NOT_RUN:
                        cr_not_run = f"not run: {cr_entry.get('reason')}"
                cr_seed_raw = capital_risk_report_cfg.get("seed", None)
                cr_trials_raw = capital_risk_report_cfg.get("n_trials", None)
                dbpl_er_settings = dbpl_settings_from_config(
                    lender_report_cfg.get("dbpl", None)
                    if isinstance(lender_report_cfg, Mapping)
                    else None
                )
                er_input = (
                    build_default_evidence_readiness_input(result, effective_config)
                    if dbpl_er_settings.enabled
                    else None
                )
                raw_embed_gis = (
                    lender_report_cfg.get("embed_gis_plates", False)
                    if isinstance(lender_report_cfg, Mapping)
                    else False
                )
                if type(raw_embed_gis) is not bool:
                    raise ValueError(
                        "lender_report.embed_gis_plates must be a strict Boolean "
                        f"(true/false); got {raw_embed_gis!r}"
                    )
                lr_wind_export = (
                    _read_wind_export_payload(resolved_wind_json_path)
                    if resolved_wind_json_path is not None
                    else None
                )
                lr_solar_export = (
                    _read_solar_export_payload(resolved_solar_json_path)
                    if resolved_solar_json_path is not None
                    else None
                )
                lr_resource_trend = resource_trend_block_from_export(
                    lr_wind_export, lr_solar_export
                )
                written = emit_lender_report_from_pipeline(
                    result,
                    effective_config,
                    lr_out,
                    capital_risk=(
                        shared_capital_risk[0] if shared_capital_risk else None
                    ),
                    capital_risk_not_run=cr_not_run,
                    interaction_grid=(
                        shared_interaction_grid[0] if shared_interaction_grid else None
                    ),
                    tech_comparison=(
                        shared_tech_comparison[0] if shared_tech_comparison else None
                    ),
                    grid_screen=(shared_grid_screen[0] if shared_grid_screen else None),
                    resource_trend=lr_resource_trend,
                    n_trials=int(cr_trials_raw) if cr_trials_raw is not None else None,
                    seed=int(cr_seed_raw) if cr_seed_raw is not None else None,
                    npv_metric=str(
                        capital_risk_report_cfg.get("npv_metric", "equity_npv")
                    ),
                    require_pdf=emit_plan["emit_lender_report"].source != "emit_all",
                    capital_structure=capital_structure_settings_from_config(
                        lender_report_cfg.get("capital_structure", None)
                    ),
                    sensitivities=lender_sensitivity_settings_from_config(
                        lender_report_cfg.get("sensitivities", None)
                    ),
                    cost_storage=cost_storage_settings_from_config(
                        lender_report_cfg.get("cost_storage", None)
                    ),
                    what_if_lender_risk=what_if_lender_risk_settings_from_config(
                        lender_report_cfg.get("what_if_lender_risk", None)
                    ),
                    mc_result=shared_mc_result[0] if shared_mc_result else None,
                    visual_settings=(
                        lender_report_cfg.get("visuals")
                        if isinstance(lender_report_cfg, Mapping)
                        else None
                    ),
                    visual_emit_all=emit_all,
                    embed_gis_plates=raw_embed_gis,
                    gis_visual_bundle=(
                        shared_gis_bundle[0] if shared_gis_bundle else None
                    ),
                    dbpl_evidence_readiness=dbpl_er_settings,
                    evidence_readiness_input=er_input,
                )
                result["lender_report"] = written.as_dict()
                logger.info("Wrote lender report to %s", written.html_path)
                if written.pdf_path is not None:
                    logger.info("Wrote lender report PDF to %s", written.pdf_path)
                else:
                    logger.warning(
                        "Lender report PDF not written: %s", written.pdf_not_written
                    )
                    lr_entry = (result.get("emitters") or {}).get("emit_lender_report")
                    if isinstance(lr_entry, dict):
                        lr_entry["pdf_not_written"] = written.pdf_not_written
                lr_artifacts = [str(written.html_path)]
                if written.pdf_path is not None:
                    lr_artifacts.append(str(written.pdf_path))
                visual_receipt = getattr(written, "visuals", None)
                if isinstance(visual_receipt, Mapping) and visual_receipt.get(
                    "manifest_path"
                ):
                    lr_artifacts.append(str(visual_receipt["manifest_path"]))
                observed_ids = tuple(getattr(written, "mc_object_ids", ()) or ())
                if len(observed_ids) > 1:
                    raise ValueError(
                        "emit_lender_report observed multiple distinct MonteCarloResult objects: "
                        + ", ".join(observed_ids)
                    )
                if observed_ids:
                    mc_object_id: str | None = observed_ids[0]
                else:
                    mc_obj = (
                        shared_mc_result[0]
                        if shared_mc_result
                        else (shared_capital_risk[0] if shared_capital_risk else None)
                    )
                    mc_object_id = str(id(mc_obj)) if mc_obj is not None else None
                # #2170: a cohort identity is claimed only for the shared cohort this
                # run's capital-risk emitter published; a report-local MC claims none.
                shared_obj = (
                    shared_mc_result[0]
                    if shared_mc_result
                    else (shared_capital_risk[0] if shared_capital_risk else None)
                )
                lr_cohort = (
                    _shared_cohort_content_id()
                    if shared_obj is not None and mc_object_id == str(id(shared_obj))
                    else None
                )
                return {
                    "artifact_paths": lr_artifacts,
                    "mc_object_id": mc_object_id,
                    "cohort_content_id": lr_cohort,
                }

            _run_emitter("emit_lender_report", _emit_lender_report)

        # #1756 / #1760: record, on each emitter that did not write to its default path, the
        # earlier outputs this run cleared there (the rule above).
        if owns_default_paths and isinstance(result, dict):
            for flag, entry in result["emitters"].items():
                if not isinstance(entry, dict):
                    continue
                source, status = entry.get("source"), entry.get("status")
                failed = source == "emit_all" and status == STATUS_FAILED
                if not (
                    (source == "emit_all" and status in (STATUS_NOT_RUN, STATUS_FAILED))
                    or (source == "explicit" and status == STATUS_OFF)
                    or configured_paths.get(flag)
                ):
                    continue
                # A cleared file that the emitter wrote again (a companion file beside a
                # configured path, such as the capital-risk PNG) is this run's, not stale.
                removed = [
                    _shown(stale)
                    for stale in cleared_up_front.get(flag, [])
                    if not stale.exists()
                ]
                if failed:
                    removed += [
                        _shown(stale)
                        for stale in _clear_default_outputs(flag)
                        if _shown(stale) not in removed
                    ]
                if removed:
                    entry["removed_stale_outputs"] = removed
                    logger.info(
                        "emit_all: %s %s; removed earlier output %s",
                        flag,
                        entry.get("status"),
                        ", ".join(removed),
                    )

        if isinstance(result, dict) and (
            emit_all
            or native_receipt_path is not None
            or any(decision.run for decision in emit_plan.values())
        ):
            cfg_container = (
                OmegaConf.to_container(cfg, resolve=False)
                if isinstance(cfg, DictConfig)
                else cfg
            )
            config_sha256 = hashlib.sha256(
                json.dumps(cfg_container, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
            emitter_receipt: EmitterRunReceipt = reconcile_emitter_outcomes(
                emit_plan,
                actual_emitter_outcomes,
                config_sha256=config_sha256,
                cli_exit_code=0,
            )
            result["emitter_receipt"] = emitter_receipt.as_dict()

        if write_artifacts:
            _write_json(export_dir_scoped / "summary.json", result)
            logger.info("Wrote summary.json to %s", export_dir_scoped / "summary.json")
            logger.info(
                "All artifacts written to: %s", str(export_dir_scoped.resolve())
            )

        if native_receipt_path is not None:
            # #2170: written after summary.json, detached and outside the run root,
            # so summary.json never carries its own digest. Self-attested: an
            # independent verifier supplies its own expectation and retained digest.
            from scripts.verify_native_artifact_receipt import (
                CLOSED_NATIVE_SCHEMA,
                PIPELINE_ATTESTATION,
                write_pipeline_closed_native,
            )

            _, receipt_sha256 = write_pipeline_closed_native(
                export_dir_scoped.resolve(strict=True), native_receipt_path
            )
            result["native_receipt"] = {
                "schema_version": CLOSED_NATIVE_SCHEMA,
                "attestation": PIPELINE_ATTESTATION,
                "path": str(native_receipt_path),
                "sha256": receipt_sha256,
            }
            logger.info("Wrote closed native receipt to %s", native_receipt_path)

            if dfi_workbook_path is not None:
                # #2541: built only from the run's own receipt, after it is written;
                # the adapter re-verifies the receipt and refuses a config whose hash
                # differs from the receipt's config_sha256.
                # Imported by name: scripts/ is checked by basename under its own mypy
                # gate, so following this import from the package-wide gate would
                # report the adapter's basename fallback imports as missing.
                emit_native_dfi_workbook = importlib.import_module(
                    "scripts.dfi_native_adapter"
                ).emit_native_dfi_workbook
                from scripts.verify_native_artifact_receipt import (
                    closed_native_expectation_from_summary,
                )

                native_root = export_dir_scoped.resolve(strict=True)
                scenario_res = result.get("scenario_result")
                if isinstance(scenario_res, dict) and isinstance(
                    scenario_res.get("config"), dict
                ):
                    resolved_config = scenario_res["config"]
                else:
                    resolved_config = _load_manifest_config(effective_config)
                project = resolved_config.get("project")
                project_name = (
                    str(project.get("name"))
                    if isinstance(project, dict) and project.get("name")
                    else Path(str(config)).stem
                )
                dfi = emit_native_dfi_workbook(
                    dfi_workbook_path,
                    config=resolved_config,
                    native_root=native_root,
                    native_receipt=native_receipt_path.read_bytes(),
                    trusted_receipt_sha256=receipt_sha256,
                    expected=closed_native_expectation_from_summary(native_root),
                    project_name=project_name,
                    scenario_name=Path(str(config)).stem,
                )
                result["dfi_workbook"] = {
                    "path": dfi["workbook_path"],
                    "sha256": dfi["workbook_sha256"],
                    "native_receipt_sha256": dfi["native_receipt_sha256"],
                    "input_count": dfi["input_count"],
                    "dfi_terms": dfi["dfi_terms"],
                    "finance_eligible": False,
                }
                logger.info("Wrote native DFI workbook to %s", dfi_workbook_path)

        print(json.dumps(result, indent=2, sort_keys=True))

    except Exception as e:
        error_result = {
            "status": "error",
            "error": str(e),
            "error_type": type(e).__name__,
            "config": str(config),
        }
        print(json.dumps(error_result, indent=2))
        logger.exception("Pipeline execution failed")
        raise SystemExit(1) from e
    finally:
        # Sprint 19 W.6 (#614: extended to wind + solar): clean up every temp
        # patched-scenario file (wind then solar). Done in a finally so it runs
        # whether the pipeline succeeded or raised.
        _cleanup_patched_scenarios(patched_scenario_paths)


if __name__ == "__main__":
    cli()
