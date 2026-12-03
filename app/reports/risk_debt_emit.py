"""Opt-in internal risk-constrained debt emitter for ``run_full_pipeline_v14`` (#2019)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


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
    import analytics.cli.cli_capital_structure_optimize_hydra as risk_cli

    payload = risk_cli._run_model_risk_debt(
        config_path,
        request_path,
        risk_cli._parse_constraints(raw_constraints),
        annexure_dir,
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
    return {
        "receipt_sha256": payload["receipt_sha256"],
        "non_reliance_notice": payload["non_reliance_notice"],
        "directory": payload["internal_annexures"],
        "basis": payload["financing_basis"],
    }
