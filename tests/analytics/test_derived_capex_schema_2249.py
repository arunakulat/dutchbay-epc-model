"""Derived CAPEX strict preflight agrees with canonical financial consumption."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline_enhanced
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.debt_v14 import _extract_capex_base_usd


@pytest.fixture
def config():
    cfg = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )
    cfg["capex"] = {
        "derive_from_breakdown": True,
        "breakdown": {"other_fixture_usd": 119850000, "tower_usd": 150000},
    }
    return cfg


def validate(cfg):
    validate_config_for_v14(cfg, "synthetic-derived-capex", ["cashflow", "debt"])


def test_strict_breakdown_only_matches_flat_mirror(config):
    before = deepcopy(config)
    validate(config)
    assert config == before
    assert _extract_capex_base_usd(config) == 120000000
    mirror = deepcopy(config)
    mirror["capex"]["usd_total"] = 120000000
    a = run_v14_pipeline_enhanced(
        config, validation_mode="strict", enable_monitoring=False
    )
    b = run_v14_pipeline_enhanced(
        mirror, validation_mode="strict", enable_monitoring=False
    )
    assert a["status"] == b["status"] == "success"
    assert a["kpis"] == b["kpis"]
    assert a["annual_rows"] == b["annual_rows"]
    assert a["run_manifest"]["config_sha256"] != b["run_manifest"]["config_sha256"]
    assert config == before


@pytest.mark.parametrize(
    "breakdown",
    [
        None,
        [],
        {},
        {"tower": 0},
        {"tower": -1},
        {"tower": float("inf")},
        {"tower": float("nan")},
        {"tower": True},
        {"tower": "150000"},
        {"tower": 1, "civil": {}},
        {"tower": 1e308, "civil": 1e308},
    ],
)
def test_invalid_derived_breakdown_refused_even_with_flat(config, breakdown):
    config["capex"].update(breakdown=breakdown, usd_total=120000000)
    with pytest.raises(ConfigValidationError, match="epc_usd_total"):
        validate(config)
    with pytest.raises(ValueError, match="capex.breakdown"):
        _extract_capex_base_usd(config)


@pytest.mark.parametrize(
    "flat", [1, 0, -1, True, "120000000", float("nan"), float("inf")]
)
def test_conflicting_mirror_refused(config, flat):
    config["capex"]["usd_total"] = flat
    with pytest.raises(ConfigValidationError, match="epc_usd_total"):
        validate(config)


def test_missing_or_disabled_derive_does_not_accept_breakdown(config):
    config["capex"]["derive_from_breakdown"] = False
    with pytest.raises(ConfigValidationError, match="epc_usd_total"):
        validate(config)


def test_signed_adjustment_and_existing_tolerance_preserved(config):
    config["capex"]["breakdown"]["credit_usd"] = -1000
    config["capex"]["breakdown"]["zero_usd"] = 0
    config["capex"]["usd_total"] = 120000000
    validate(config)
    assert _extract_capex_base_usd(config) == 119999000


def test_legacy_metadata_does_not_change_derived_amount(config):
    config["capex"]["breakdown"].update(
        note="not an amount", label="fixture", included=True
    )
    before = deepcopy(config)
    validate(config)
    assert _extract_capex_base_usd(config) == 120000000
    assert config == before


@pytest.mark.parametrize(
    "key,value",
    [
        ("tower_usd", "150000"),
        ("tower_usd", True),
        ("note", {}),
        ("label", False),
        ("included", "true"),
    ],
)
def test_metadata_exception_cannot_hide_malformed_money(config, key, value):
    config["capex"]["breakdown"][key] = value
    with pytest.raises(ConfigValidationError, match="epc_usd_total"):
        validate(config)
    with pytest.raises(ValueError, match="capex.breakdown"):
        _extract_capex_base_usd(config)
