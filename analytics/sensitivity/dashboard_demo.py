"""Retired sensitivity dashboard demo helper, kept import-safe on canonical v14 APIs."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Sequence

from analytics.contracts_v14 import ParameterRangeConfig, SensitivitySuite
from analytics.sensitivity import (
    SensitivityRunConfig,
    TailRiskConfig,
    enrich_suite_with_tail_risk,
    run_sensitivity_analysis,
    suite_to_tables,
)


def build_demo_sensitivity_tables(
    base_config: Mapping[str, Any],
    parameters: Sequence[ParameterRangeConfig],
    *,
    metric_key: str = "project_irr",
    base_config_path: str = "<demo>",
) -> Dict[str, Any]:
    """Run a one-way sensitivity suite and return exported tables with tail-risk metadata."""
    suite: SensitivitySuite = run_sensitivity_analysis(
        base_config=base_config,
        base_config_path=base_config_path,
        parameters=parameters,
        metric_keys=[metric_key],
        run_cfg=SensitivityRunConfig(enrich_tail_risk=False),
    )
    enriched = enrich_suite_with_tail_risk(
        suite=suite,
        base_config=base_config,
        run_cfg=TailRiskConfig(enabled=True),
    )
    return suite_to_tables(enriched)


__all__ = ["build_demo_sensitivity_tables"]
