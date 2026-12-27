"""
analytics.sensitivity.tax

Tax sensitivity utilities.

Placeholder module:
- Provides small wrappers for common tax-related sensitivity parameters
- No direct pipeline imports; use engine orchestration

Typical tax knobs (examples; adapt to your schema):
- tax.corporate_rate
- tax.holiday_years
- tax.wht_dividends
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping

from analytics.contracts_v14 import ParameterRangeConfig, SensitivitySuite
from analytics.sensitivity.engine import (
    SensitivityRunConfig,
    build_one_way_sensitivity_suite,
)

_REGIME_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")
_CIT_PARAM_NAMES = frozenset({"tax.corporate_tax_rate", "tax.corporate_rate"})
_RATE_MATCH_TOL: float = 1e-12  # arch01: float equality tolerance for CIT rate check


@dataclass(frozen=True)
class TaxSensitivityConfig:
    metric_key: str = "project_irr"
    tax_regime_id: str | None = None


# Module-level singletons: shared read-only defaults built once at import time
# (both configs are frozen) — behaviour-identical to the old argument-default
# `= X()` calls but B008-compliant (#753).
_DEFAULT_TAX_SENSITIVITY_CONFIG = TaxSensitivityConfig()
_DEFAULT_SENSITIVITY_RUN_CONFIG = SensitivityRunConfig()


def run_tax_one_way(
    *,
    base_config: Mapping[str, Any],
    parameter: ParameterRangeConfig,
    cfg: TaxSensitivityConfig = _DEFAULT_TAX_SENSITIVITY_CONFIG,
    run_cfg: SensitivityRunConfig = _DEFAULT_SENSITIVITY_RUN_CONFIG,
) -> SensitivitySuite:
    """
    Convenience wrapper: one-way sensitivity for a tax parameter on a chosen metric.
    """
    effective_config: Mapping[str, Any] = base_config
    if cfg.tax_regime_id is not None:
        if not isinstance(cfg.tax_regime_id, str) or not _REGIME_SLUG_RE.fullmatch(
            cfg.tax_regime_id
        ):
            raise ValueError(
                "tax_regime_id must be a non-empty lowercase regime slug string"
            )
        # Lazy function-scoped import preserves the analytics -> evaluation_v14
        # CCCDIR boundary (tests/lint/test_no_direct_finance_pipeline_imports.py).
        from finance.tax_regime_registry import get_tax_regime

        regime = get_tax_regime(cfg.tax_regime_id)
        regime_rate = float(regime.statutory_cit_rate)
        if parameter.variable_name in _CIT_PARAM_NAMES:
            if isinstance(parameter.base_value, bool) or not math.isfinite(
                float(parameter.base_value)
            ):
                raise ValueError(
                    "parameter.base_value must be a finite non-boolean number"
                )
            if abs(float(parameter.base_value) - regime_rate) > _RATE_MATCH_TOL:
                raise ValueError(
                    f"parameter.base_value ({parameter.base_value}) disagrees with "
                    f"tax_regime_id={cfg.tax_regime_id!r} statutory CIT rate ({regime_rate})"
                )
        copied = copy.deepcopy(dict(base_config))
        existing_tax = copied.get("tax")
        if existing_tax is None:
            tax_block: dict[str, Any] = {}
        elif isinstance(existing_tax, Mapping):
            tax_block = dict(existing_tax)
        else:
            raise ValueError("base_config['tax'] must be a mapping")
        tax_key = (
            "corporate_rate"
            if parameter.variable_name == "tax.corporate_rate"
            else "corporate_tax_rate"
        )
        if parameter.variable_name == "tax.corporate_rate":
            tax_block.pop("corporate_tax_rate", None)
        elif parameter.variable_name == "tax.corporate_tax_rate":
            tax_block.pop("corporate_rate", None)
        tax_block[tax_key] = regime_rate
        copied["tax"] = tax_block
        effective_config = copied
    return build_one_way_sensitivity_suite(
        base_config=effective_config,
        parameter=parameter,
        metric_key=cfg.metric_key,
        run_cfg=run_cfg,
    )
