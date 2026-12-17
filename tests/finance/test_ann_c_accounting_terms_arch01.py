"""ARCH-01: ANN-C synthetic accounting terms come from config, not literals."""

from __future__ import annotations

import hashlib
from dataclasses import fields
from fractions import Fraction as F
from pathlib import Path

import pytest
import yaml

from finance.ann_c_accounting_risk import SyntheticAccountingStress
from finance.ann_c_accounting_terms import (
    TERMS_PATH,
    accounting_terms,
    load_accounting_terms,
)
from scripts.ci.check_magic_constants import scan_file

ROOT = Path(__file__).resolve().parents[2]
MODULES = (
    "finance/ann_c_accounting_fixture.py",
    "finance/ann_c_accounting_risk.py",
    "finance/ann_c_accounting_stress_books.py",
    "finance/ann_c_accounting_terms.py",
    "finance/ann_c_impairment_lifecycle.py",
    "finance/ann_c_lifecycle_books.py",
    "finance/ann_c_statement_schedules.py",
    "finance/ann_c_tax_finance_feedback.py",
)


def _write(tmp_path: Path, mutate) -> Path:
    doc = yaml.safe_load(TERMS_PATH.read_text(encoding="utf-8"))
    mutate(doc)
    path = tmp_path / "terms.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def test_governed_terms_and_derived_calendar():
    t = accounting_terms()
    assert t.source_sha256 == hashlib.sha256(TERMS_PATH.read_bytes()).hexdigest()
    assert t.fixture_years == (2030, 2031, 2032)
    assert t.plant_available_year == 2032
    assert t.final_operating_year == 2051
    assert t.wind_end_year == 2052
    assert t.bess_end_year == 2042
    assert t.transmission_end_year == 2033
    assert t.note_maturity_year == 2036
    assert t.construction_fx == 300
    assert t.closing_fx == (F(300), F(309), F("318.27"))
    assert 1 - t.tax_depreciation_rate == F(9, 10)


def test_stress_defaults_come_from_config():
    defaults = accounting_terms().stress_defaults
    stress = SyntheticAccountingStress()
    for f in fields(SyntheticAccountingStress):
        if f.name == "tax_rate":
            assert stress.tax_rate is None
        else:
            assert getattr(stress, f.name) == defaults[f.name], f.name
    assert stress.restoration_rate == F(8, 100)
    assert stress.revision_year == 2036


def test_fx_for_refuses_years_outside_fixture():
    with pytest.raises(ValueError, match="initial book years"):
        accounting_terms().fx_for(2033)


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(schema="x"), "schema"),
        (lambda d: d.update(synthetic_only=False), "schema"),
        (lambda d: d["fixture"].pop("build_year"), "exact ANN-C fixture"),
        (lambda d: d["stress"]["defaults"].pop("lease_rate"), "stress default"),
        (lambda d: d["fixture"].update(closing_fx_lkr_per_usd=["300"]), "three"),
        (lambda d: d["fixture"].update(transmission_parent_share="5/4"), r"\(0, 1\)"),
        (lambda d: d["fixture"].update(land_purchase_lkr="-1"), "whole"),
        (lambda d: d["stress"]["defaults"].update(debt_eir="3/2"), r"\(0, 1\)"),
        (lambda d: d["stress"]["defaults"].update(lease_rate=0.09), "rational"),
    ],
)
def test_malformed_terms_refused(tmp_path, mutate, match):
    with pytest.raises(ValueError, match=match):
        load_accounting_terms(_write(tmp_path, mutate))


@pytest.mark.parametrize("module", MODULES)
def test_accounting_modules_have_no_flagged_literals(module):
    assert scan_file(ROOT / module) == []
