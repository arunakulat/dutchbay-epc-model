"""Opt-in validated native MC workbook producer boundary (#2176).

Requires the MC-capable native writer from #2129. This adapter never invokes
Monte Carlo or plotting. Caller must supply trusted run and MC identities
from its governed invocation and producer evidence, not candidate artifacts.
Only copied capital-risk tail statistics and IRR coverage are recomputed;
raw engine summary/metadata and deterministic finance results are not
independently authenticated. No default CLI wiring or financial reliance.
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, cast

import numpy as np
from openpyxl import load_workbook

from analytics.capital_risk_layer_v14 import (
    _MIN_TRIALS,
    CapitalRiskReport,
    _risk_config_from_scenario,
    _tail_report_from_trials,
)
from analytics.contracts_v14 import MonteCarloResult
from analytics.core.risk_metrics import RiskConfig
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import (
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    emit_executive_workbook_from_pipeline,
    read_workbook_run_manifest,
)
from analytics.mc.aggregate import IRR_METRICS, irr_exclusion_note
from analytics.mc.engine import _stable_config_hash
from analytics.mc.exports import population_disclosure
from analytics.mc.report_population import (
    require_matching_cohort,
    validated_lender_trial_vectors,
)
from analytics.run_identity import RUN_IDENTITY_FIELDS, run_identity
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config

SCHEMA = "dutchbay.validated-mc-workbook-producer.v1"
_HASH = r"[0-9a-f]{64}"
_REQUIRED = {
    "equity_irr",
    "project_irr",
    "equity_npv",
    "project_npv",
    "dscr_min",
    "llcr",
    "plcr",
}


def _identity(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or not set(RUN_IDENTITY_FIELDS) <= raw.keys():
        raise ValueError("complete run manifest required")
    identity = run_identity(raw, "validated workbook producer")
    for key, pattern in (("config_sha256", _HASH), ("git_sha", r"[0-9a-f]{40}")):
        if type(identity[key]) is not str or not re.fullmatch(pattern, identity[key]):
            raise ValueError("invalid run manifest hash")
    if (
        type(identity["engine_version"]) is not str
        or not identity["engine_version"].strip()
        or identity["engine_version"] != identity["engine_version"].strip()
        or identity["engine_version"] == "unknown"
        or identity["manifest_schema_version"] not in {"1.0", "1.1"}
        or identity["validation_mode"] != "strict"
        or (identity["seed"] is not None and type(identity["seed"]) is not int)
        or type(identity["generated_at"]) is not str
        or datetime.fromisoformat(identity["generated_at"]).utcoffset() is None
    ):
        raise ValueError("strict canonical run manifest required")
    return identity


def _canonical(value: Any, path: tuple[str, ...] = ()) -> Any:
    """Type-preserving canonical JSON; only canonical Sortino +inf is admitted."""
    if isinstance(value, dict):
        if any(type(k) is not str for k in value):
            raise ValueError("non-string derived-stat key")
        return {k: _canonical(v, (*path, k)) for k, v in value.items()}
    if value is None or type(value) in {str, int}:
        return value
    if type(value) is float:
        if math.isfinite(value):
            return value
        if path == ("equity_irr", "downside", "sortino_ratio") and value == math.inf:
            # Workbook represents the canonical infinite Sortino as a blank.
            return {"canonical_nonfinite": "positive_infinity"}
    raise ValueError("invalid derived-stat scalar")


def _bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode()


def validate_copied_statistics(
    mc: MonteCarloResult,
    report: CapitalRiskReport,
    risk_config: RiskConfig,
    *,
    expected_cohort: str,
) -> tuple[CapitalRiskReport, str]:
    """Return a canonical report copy and exact derived-stat digest."""
    require_matching_cohort(mc, expected_cohort)
    if (
        report.cohort_content_id != expected_cohort
        or type(report.n_trials) is not int
        or report.n_trials != mc.iterations
    ):
        raise ValueError("capital-risk report cohort/count mismatch")
    if report.engine_population_disclosure != population_disclosure(mc.metadata):
        raise ValueError("capital-risk report engine disclosure mismatch")
    config = risk_config.model_dump()
    if any(type(v) is not float or not math.isfinite(v) for v in config.values()):
        raise ValueError("invalid finite risk configuration")
    # Reject Pydantic model_copy/model_construct bypasses of config bounds.
    risk_config = RiskConfig.model_validate(config)
    arrays = validated_lender_trial_vectors(mc)
    if not _REQUIRED <= arrays.keys() or not _REQUIRED <= mc.trials.keys():
        raise ValueError("complete primary capital-risk vectors required")
    coverage: dict[str, dict[str, Any]] = {}
    for key in _REQUIRED:
        arr = arrays[key]
        if arr.size != mc.iterations or np.isinf(arr).any():
            raise ValueError("invalid capital-risk population")
        defined = int(np.isfinite(arr).sum())
        if key in IRR_METRICS:
            if defined < _MIN_TRIALS:
                raise ValueError("insufficient defined IRR trials")
            excluded = mc.iterations - defined
            coverage[key] = {
                "total_count": mc.iterations,
                "defined_count": defined,
                "excluded_count": excluded,
                "note": (
                    irr_exclusion_note(key, excluded, mc.iterations)
                    if excluded
                    else None
                ),
            }
            arrays[key] = arr[np.isfinite(arr)]
        elif defined != mc.iterations:
            raise ValueError("incomplete non-IRR population")
    if mc.iterations < _MIN_TRIALS:
        raise ValueError("insufficient capital-risk trials")
    canonical_tail = _tail_report_from_trials(arrays, risk_config)
    canonical_stats = _canonical(canonical_tail.model_dump())
    supplied_stats = _canonical(report.tail_report.model_dump())
    # JSON byte comparison preserves numeric types, unlike bool/int equality.
    if _bytes(supplied_stats) != _bytes(canonical_stats) or _bytes(
        _canonical(report.irr_coverage)
    ) != _bytes(_canonical(coverage)):
        raise ValueError(
            "capital-risk derived statistics disagree with canonical cohort"
        )
    digest = hashlib.sha256(
        _bytes(
            {
                "risk_config": config,
                "tail_report": canonical_stats,
                "irr_coverage": coverage,
            }
        )
    ).hexdigest()
    return replace(report, tail_report=canonical_tail, irr_coverage=coverage), digest


def _verify_native_statistics(path: Path, report: CapitalRiskReport) -> None:
    """Reopen actual XLSX and reconcile every copied tail/coverage cell."""
    expected: dict[tuple[str, str], Any] = {}

    def flatten(section: str, value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for name, item in value.items():
                flatten(section, item, f"{key}.{name}" if key else name)
        else:
            expected[section, key] = (
                None if type(value) is float and not math.isfinite(value) else value
            )

    flatten("Capital-risk report tail (defined-only)", report.tail_report.model_dump())
    flatten("Capital-risk report IRR coverage", report.irr_coverage)
    workbook = load_workbook(path, read_only=True, data_only=False)
    try:
        for name in ("Summary", "MC_Risk", "MC_Population"):
            if (
                name not in workbook.sheetnames
                or workbook[name].sheet_state != "visible"
                or workbook[name]["A1"].value != EXECUTIVE_WORKBOOK_F5_CAVEAT
            ):
                raise ValueError(
                    "native workbook risk sheets or non-reliance notice missing"
                )
        pop = workbook["MC_Population"]
        found: dict[tuple[str, str], Any] = {}
        for row in pop.iter_rows(min_row=5):
            if row[0].value not in {
                "Capital-risk report tail (defined-only)",
                "Capital-risk report IRR coverage",
            }:
                continue
            if any(c.data_type == "f" for c in row) or type(row[1].value) is not str:
                raise ValueError("native workbook derived statistics must be literal")
            key = (str(row[0].value), row[1].value)
            if key in found:
                raise ValueError("duplicate native workbook derived statistic")
            found[key] = row[2].value
        if found.keys() != expected.keys():
            raise ValueError("native workbook derived-stat inventory disagrees")
        for key, value in expected.items():
            actual = found[key]
            if type(value) is float:
                # Excel serializes binary floats to roughly 15 significant digits.
                equal = type(actual) in {float, int} and math.isclose(
                    actual, value, rel_tol=1e-14, abs_tol=0.0
                )
            else:
                equal = type(actual) is type(value) and actual == value
            if not equal:
                raise ValueError(f"native workbook derived statistic disagrees: {key}")
    finally:
        workbook.close()


@dataclass(frozen=True)
class WorkbookProducerReceipt:
    receipt_path: Path
    workbook_path: Path
    workbook_sha256: str
    receipt_sha256: str
    derived_statistics_sha256: str


def emit_validated_mc_workbook(
    result: Mapping[str, Any],
    scenario_path: Path,
    output_path: Path,
    receipt_path: Path,
    *,
    mc_result: MonteCarloResult,
    capital_risk: CapitalRiskReport,
    expected_run_identity: Mapping[str, Any],
    expected_cohort: str,
    expected_mc_metadata_sha256: str,
    wind_export: Mapping[str, Any] | None = None,
    solar_export: Mapping[str, Any] | None = None,
) -> WorkbookProducerReceipt:
    """Validate and invoke the real native MC writer, then publish a receipt.

    Caller-controlled fresh quiescent real sibling destinations, no overwrite.
    Receipt is success marker after XLSX publication; not a crash-atomic pair.
    Caller retains the receipt digest in a separate trusted channel.
    """
    identity = _identity(expected_run_identity)
    if _bytes(_identity(result.get("run_manifest"))) != _bytes(identity):
        raise ValueError("resolved run identity disagrees")
    if not re.fullmatch(_HASH, expected_mc_metadata_sha256):
        raise ValueError("trusted MC metadata digest required")
    # Snapshot the inputs before admission/serialization.
    result_copy = copy.deepcopy(dict(result))
    mc = copy.deepcopy(mc_result)
    report = copy.deepcopy(capital_risk)
    scenario = load_scenario_config(str(scenario_path))
    if config_sha256(evaluated_scenario_config(scenario)) != identity["config_sha256"]:
        raise ValueError("scenario does not match resolved run identity")
    raw_mc = scenario.get("monte_carlo")
    if not isinstance(raw_mc, Mapping):
        raise ValueError("canonical MC scenario configuration missing")
    # Match run_lender_grade_monte_carlo: the producer explicitly disables toy
    # fallback before hashing, even if the scenario omitted the setting.
    config_hash = _stable_config_hash(
        {**scenario, "monte_carlo": {**raw_mc, "allow_toy_fallback": False}}
    )
    if (
        mc.metadata.get("config_hash") != config_hash
        or mc.metadata.get("allow_toy_fallback") is not False
        or config_sha256(mc.metadata) != expected_mc_metadata_sha256
        or mc.failed_iterations != 0
        or type(mc.metadata.get("seed")) is not int
        or type(mc.metadata.get("n_trials_requested")) is not int
        or not 0 < mc.metadata["n_trials_requested"] <= mc.iterations
        or type(mc.metadata.get("n_trials_effective")) is not int
        or mc.metadata["n_trials_effective"] != mc.iterations
    ):
        raise ValueError("MC metadata disagrees with trusted producer evidence")
    risk = _risk_config_from_scenario(str(scenario_path))
    if config_sha256(load_scenario_config(str(scenario_path))) != config_sha256(
        scenario
    ):
        raise ValueError("scenario changed during validation")
    canonical, derived = validate_copied_statistics(
        mc, report, risk, expected_cohort=expected_cohort
    )
    writer = emit_executive_workbook_from_pipeline
    if not {"mc_result", "capital_risk", "mc_dscr_floor", "mc_risk_config"} <= set(
        inspect.signature(writer).parameters
    ):
        raise ValueError("native MC workbook writer dependency #2129 unavailable")
    if (
        not output_path.is_absolute()
        or not receipt_path.is_absolute()
        or output_path.parent != receipt_path.parent
        or output_path.parent.resolve(strict=True) != output_path.parent
        or output_path.suffix != ".xlsx"
        or receipt_path.suffix != ".json"
        or os.path.lexists(output_path)
        or os.path.lexists(receipt_path)
    ):
        raise ValueError("fresh real sibling workbook/receipt paths required")
    created: list[Path] = []
    with tempfile.TemporaryDirectory(
        dir=output_path.parent, prefix=".mc-workbook-"
    ) as directory:
        staged = Path(directory) / output_path.name
        staged_receipt = Path(directory) / receipt_path.name
        native = cast(Callable[..., Path], writer)
        native(
            result_copy,
            staged,
            mc_result=mc,
            capital_risk=canonical,
            mc_dscr_floor=risk.min_dscr,
            mc_risk_config=risk,
            wind_export=copy.deepcopy(wind_export),
            solar_export=copy.deepcopy(solar_export),
        )
        if _bytes(_identity(read_workbook_run_manifest(staged))) != _bytes(identity):
            raise ValueError("native workbook manifest disagrees")
        _verify_native_statistics(staged, canonical)
        require_matching_cohort(mc, expected_cohort)
        if config_sha256(mc.metadata) != expected_mc_metadata_sha256:
            raise ValueError("MC metadata changed during workbook emission")
        with staged.open("rb") as stream:
            raw = stream.read()
            os.fsync(stream.fileno())
        if not raw:
            raise ValueError("native workbook empty")
        digest = hashlib.sha256(raw).hexdigest()
        record = {
            "schema_version": SCHEMA,
            "resolved_run_identity": identity,
            "cohort_content_id": expected_cohort,
            "mc_metadata_sha256": expected_mc_metadata_sha256,
            "mc_engine_config_hash": config_hash,
            "mc_seed": mc.metadata["seed"],
            "effective_trials": mc.iterations,
            "requested_trials": mc.metadata["n_trials_requested"],
            "risk_config": risk.model_dump(),
            "derived_statistics_sha256": derived,
            "artifact": {"path": output_path.name, "size": len(raw), "sha256": digest},
            "scope": "canonical copied tail and IRR coverage; no raw engine or financial reliance qualification",
        }
        payload = _bytes(record)
        with staged_receipt.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            for src, dst in ((staged, output_path), (staged_receipt, receipt_path)):
                os.link(src, dst)
                created.append(dst)
                src.unlink()
            if output_path.read_bytes() != raw or receipt_path.read_bytes() != payload:
                raise ValueError("published workbook receipt bytes changed")
        except BaseException:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise
    return WorkbookProducerReceipt(
        receipt_path, output_path, digest, hashlib.sha256(payload).hexdigest(), derived
    )
