"""The wind and ERA5 interface schemas are enforced by live pipeline validation (#1615).

Every live caller validates ``["cashflow", "debt"]`` and never names ``wind`` or
``era5``. ``analytics.schema_guard`` adds those modules itself whenever the scenario
declares ``resource.wind`` or ``resource.era5``. These tests pin that behaviour on the
lender case through the same module list the strict pipeline uses, so the schemas cannot
fall dormant again without a red test. (The crossval block's equivalent is pinned in
``tests/wind/test_crossval.py``.)
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_CONFIG = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"

#: The module list the strict pipeline passes (analytics.pipeline_v14_enhanced).
LIVE_MODULES = ["cashflow", "debt"]


@pytest.fixture
def cfg() -> Dict[str, Any]:
    loaded: Dict[str, Any] = yaml.safe_load(LENDER_CONFIG.read_text())
    return loaded


def _validate(config: Dict[str, Any]) -> None:
    validate_config_for_v14(config, str(LENDER_CONFIG), LIVE_MODULES)


def test_lender_case_passes_live_validation(cfg: Dict[str, Any]) -> None:
    assert isinstance(cfg["resource"]["wind"], dict)
    assert isinstance(cfg["resource"]["era5"], dict)
    _validate(cfg)  # must not raise


@pytest.mark.parametrize(
    ("block", "field", "value"),
    [
        ("wind", "ws150_mean_ms", None),
        ("wind", "capacity_factor", 1.7),
        ("wind", "source_id", "NOT_IN_MANIFEST"),
        ("era5", "latitude", None),
        ("era5", "latitude", 123.0),
        ("era5", "hub_height_m", -5),
    ],
)
def test_malformed_block_fails_live_validation(
    cfg: Dict[str, Any], block: str, field: str, value: Any
) -> None:
    broken = copy.deepcopy(cfg)
    if value is None:
        del broken["resource"][block][field]
    else:
        broken["resource"][block][field] = value
    with pytest.raises(ConfigValidationError, match=field):
        _validate(broken)


def test_absent_blocks_are_not_required(cfg: Dict[str, Any]) -> None:
    trimmed = copy.deepcopy(cfg)
    del trimmed["resource"]["wind"]
    del trimmed["resource"]["era5"]
    _validate(trimmed)  # opt-in: a scenario without the blocks is untouched
