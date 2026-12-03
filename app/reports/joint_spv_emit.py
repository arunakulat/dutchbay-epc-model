"""Opt-in internal joint-SPV population emitter for ``run_full_pipeline_v14`` (#2020)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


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
    import analytics.cli.cli_capital_structure_optimize_hydra as risk_cli

    return risk_cli.run_internal_joint_spv(
        config_a_path,
        request_path,
        annexure_dir,
        expected_manifest_config_sha256=expected_manifest_config_sha256,
    )
