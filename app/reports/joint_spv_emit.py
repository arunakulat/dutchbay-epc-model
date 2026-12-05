"""Opt-in internal joint-SPV population emitter for ``run_full_pipeline_v14`` (#2020)."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from analytics.casper.casper_payload import build_internal_joint_spv_casper
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import emit_joint_spv_workbook
from analytics.mc.joint_population import (
    Binding,
    Driver,
    Field,
    Population,
    bind_population,
    correlate,
    evaluate_paired_committed,
    paired_receipt,
)
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.lender_report_emit import emit_internal_joint_spv_dbpl


def _load_joint_spv_request(
    config_a_path: str,
    request_path: str,
    *,
    expected_manifest_config_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any], Population, list[Field], dict[str, Any]]:
    """One parser for both independent paired screening and integrated settlement."""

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
    """Execute an explicit paired internal joint-SPV screening request.

    Args:
        config_a_path: Path to SPV A's effective scenario YAML configuration.
        request_path: Path to the internal joint-SPV JSON request.
        annexure_dir: Explicit private output directory for internal annexures.
        expected_manifest_config_sha256: Pipeline A config SHA-256 digest to bind.

    Returns:
        Summary dictionary containing ``receipt_sha256``, ``non_reliance_notice``,
        ``directory``, and ``basis``.

    Raises:
        ValueError: On invalid request schema, non-numeric realizations, or manifest mismatch.
        FileExistsError: If ``annexure_dir`` already exists (non-overwrite guard).
    """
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


def emit_joint_spv_from_pipeline(
    config_a_path: str,
    request_path: str,
    annexure_dir: Path,
    *,
    expected_manifest_config_sha256: str,
) -> dict[str, Any]:
    """Run the internal paired joint-SPV emitter from a pipeline config manifest.

    Args:
        config_a_path: Path to SPV A's effective scenario YAML configuration.
        request_path: Path to the internal joint-SPV JSON request.
        annexure_dir: Explicit private output directory for internal annexures.
        expected_manifest_config_sha256: Pipeline A config SHA-256 digest to bind.

    Returns:
        Summary dictionary returned by ``run_internal_joint_spv``.
    """
    return run_internal_joint_spv(
        config_a_path,
        request_path,
        annexure_dir,
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
