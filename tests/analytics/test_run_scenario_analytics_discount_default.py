"""Regression tests for the batch discount-rate default consolidation (#586).

Before #586 the batch default discount rate was stated three times with two
different values: a silent ``0.10`` code fallback in
``run_scenario_analytics_v14.py``, the authoritative ``0.12`` in
``conf/run_scenario_analytics_v14.yaml``, and a ``0.10`` constructor default in
``analytics/scenario_analytics.py``. These tests pin the consolidated contract:

- the packaged YAML remains the authoritative batch value (explicit ``0.12``);
- the CLI fails loudly if the key is missing (no silent code fallback,
  CESSPIT: config explicit);
- invalid values are still rejected with the pre-existing ``ValueError``;
- the class built directly has no rate of its own (#2697).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from analytics.scenario_analytics import ScenarioAnalytics
from run_scenario_analytics_v14 import _resolve_default_discount_rate

REPO_ROOT = Path(__file__).resolve().parents[2]
BATCH_CONFIG = REPO_ROOT / "conf" / "run_scenario_analytics_v14.yaml"


def test_missing_key_fails_loud() -> None:
    """A config without the key raises instead of silently defaulting."""
    with pytest.raises(ValueError, match="Missing 'default_discount_rate'"):
        _resolve_default_discount_rate({})


def test_none_value_still_rejected() -> None:
    """An explicit null keeps the pre-existing invalid-value ValueError."""
    with pytest.raises(ValueError, match="Invalid default_discount_rate"):
        _resolve_default_discount_rate({"default_discount_rate": None})


def test_non_numeric_value_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid default_discount_rate"):
        _resolve_default_discount_rate({"default_discount_rate": "not-a-rate"})


def test_valid_values_coerced_to_float() -> None:
    resolved = _resolve_default_discount_rate({"default_discount_rate": 0.12})
    assert resolved == pytest.approx(0.12)
    resolved_str = _resolve_default_discount_rate({"default_discount_rate": "0.12"})
    assert resolved_str == pytest.approx(0.12)


def test_packaged_yaml_is_explicit_and_authoritative() -> None:
    """The committed batch config must carry the key explicitly, at 0.12.

    Deleting the key now fails loudly at runtime; MOVING the value would move
    every batch scenario's default-discounted NPV, i.e. a conscious KPI
    decision — this test pins the committed 0.12 so it cannot drift silently.
    """
    cfg = yaml.safe_load(BATCH_CONFIG.read_text())
    assert isinstance(cfg, dict)
    assert "default_discount_rate" in cfg
    assert cfg["default_discount_rate"] == pytest.approx(0.12)
    assert _resolve_default_discount_rate(cfg) == pytest.approx(0.12)


def test_constructor_holds_no_rate_of_its_own(tmp_path: Path) -> None:
    """#2697: a scenario without a rate is refused, not discounted at a code default."""
    sa = ScenarioAnalytics(scenarios_dir=tmp_path)
    assert sa.global_default_discount_rate is None
    with pytest.raises(ValueError, match="returns.project_discount_rate is required"):
        sa._effective_discount_rate({"project": {"name": "any"}})
    assert sa._effective_discount_rate({"discount_rate": 0.07}) == pytest.approx(0.07)


def test_without_a_batch_rate_each_scenario_keeps_its_own(tmp_path: Path) -> None:
    """#2697: two scenarios, two stated rates; a batch rate still compares them at one."""
    first = {"returns": {"project_discount_rate": 0.09}}
    second = {"returns": {"project_discount_rate": 0.11}}
    own = ScenarioAnalytics(scenarios_dir=tmp_path)
    assert own._effective_discount_rate(first) == pytest.approx(0.09)
    assert own._effective_discount_rate(second) == pytest.approx(0.11)
    batch = ScenarioAnalytics(scenarios_dir=tmp_path, global_default_discount_rate=0.12)
    assert batch._effective_discount_rate(first) == pytest.approx(0.12)
    assert batch._effective_discount_rate(second) == pytest.approx(0.12)
