"""Run intake wind_era5 scenario_physical fields (#2541, stacked on ARCH-01 #2612)."""

from __future__ import annotations

import copy

import pytest
import yaml

from analytics.run_intake import (
    APPLIED_SCENARIO_PHYSICAL,
    apply_intake_to_scenario,
    build_intake_record,
    load_intake_catalog,
    prefill_from_scenario,
    synthetic_submission,
)
from wind_resource.era5_retrieval import SHEAR_DEFAULTS

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
LENDER = "dutchbay_lendercase_2025Q4.yaml"


@pytest.fixture(scope="module")
def cat():
    return load_intake_catalog()


@pytest.fixture(scope="module")
def lender():
    return yaml.safe_load((ROOT / "scenarios" / LENDER).read_text(encoding="utf-8"))


def test_wind_era5_synthetics_match_governed_shear_config(cat):
    by_id = {f.id: f for f in cat.fields}
    assert set(by_id) >= APPLIED_SCENARIO_PHYSICAL
    assert by_id["wind_era5.alpha_min"].synthetic == SHEAR_DEFAULTS["alpha_min"]
    assert by_id["wind_era5.alpha_max"].synthetic == SHEAR_DEFAULTS["alpha_max"]
    assert by_id["wind_era5.alpha_default"].synthetic == SHEAR_DEFAULTS["alpha_default"]


def test_lender_prefills_era5_reference_window(cat, lender):
    pre = prefill_from_scenario(cat, lender)
    assert pre["wind_era5.reference_mode"] == "fixed"
    assert pre["wind_era5.start_year"] == 2005
    assert pre["wind_era5.end_year"] == 2024


def test_apply_intake_to_scenario_merges_provided_answers(cat, lender):
    sub = synthetic_submission(cat, LENDER)
    sub["answers"]["wind_era5.alpha_min"] = {"status": "provided", "value": 0.06}
    record = build_intake_record(sub, catalog=cat, scenario_config=lender)
    scenario = copy.deepcopy(lender)
    scenario, applied = apply_intake_to_scenario(scenario, record)
    assert applied == ["wind_era5.alpha_min"]
    assert scenario["resource"]["era5"]["alpha_min"] == 0.06


def test_deferred_list_excludes_scenario_physical(cat, lender):
    sub = synthetic_submission(cat, LENDER)
    sub["answers"]["wind_era5.alpha_max"] = {"status": "provided", "value": 0.35}
    sub["answers"]["group_cash.valuation_year"] = {"status": "provided", "value": 2026}
    record = build_intake_record(sub, catalog=cat, scenario_config=lender)
    assert "wind_era5.alpha_max" not in record["summary"]["deferred_answers"]
    assert "group_cash.valuation_year" in record["summary"]["deferred_answers"]
