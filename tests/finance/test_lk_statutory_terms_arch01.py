"""ARCH-01: the Sri Lankan statutory ledger reads every statutory value from config."""

from __future__ import annotations

import ast
import hashlib
import json
from dataclasses import asdict, replace
from fractions import Fraction as F
from pathlib import Path

import pytest
import yaml

from analytics.jurisdiction_packs.schema import load_pack_file
from finance.lk_statutory_ledger import (
    TERMS_PATH,
    assess,
    default_terms,
    financial_cost_ledger,
    import_ledger,
    load_statutory_terms,
    run_request,
)
from tests.finance.test_lk_statutory_ledger_1841 import (
    asset,
    cost,
    income,
    invoice,
    scope,
)

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs/research/lk_statutory_2026_12_02/source_manifest.json"
PACK = ROOT / "conf/jurisdiction_packs/lk/1.1.0.yaml"


def _write(tmp_path: Path, mutate) -> Path:
    doc = yaml.safe_load(TERMS_PATH.read_text(encoding="utf-8"))
    mutate(doc)
    path = tmp_path / "terms.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def test_governed_terms_load_with_hash_and_known_sources():
    t = default_terms()
    assert t.source_sha256 == hashlib.sha256(TERMS_PATH.read_bytes()).hexdigest()
    assert t.cit_standard_rate == F(3, 10)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    doc = yaml.safe_load(TERMS_PATH.read_text(encoding="utf-8"))
    for name, entry in doc["terms"].items():
        assert entry["clause"].strip(), name
        assert set(entry["sources"]) <= set(manifest), name


def test_terms_agree_with_lk_jurisdiction_pack():
    pack = {p.parameter_id: p.value for p in load_pack_file(PACK).parameters}
    t = default_terms()
    assert F(str(pack["lk.cit.standard_rate"])) == t.cit_standard_rate
    assert pack["lk.tax_loss.carryforward_years"] == t.ordinary_loss_carryforward_years
    assert pack["lk.depreciation.plant_machinery_years"] == t.class_1_3_life_years
    assert pack["lk.depreciation.buildings_civils_years"] == t.class_4_life_years


def test_cit_rate_comes_from_terms():
    years = [income(2026, 1000)]
    base = assess(scope(), years, [asset()])[0]
    quarter = assess(
        scope(),
        years,
        [asset()],
        terms=replace(default_terms(), cit_standard_rate=F(1, 4)),
    )[0]
    assert base.taxable_income == quarter.taxable_income
    assert base.current_tax == base.taxable_income * F(3, 10)
    assert quarter.current_tax == quarter.taxable_income * F(1, 4)


def test_loss_window_and_lives_come_from_terms():
    t = replace(default_terms(), ordinary_loss_carryforward_years=2)
    rows = assess(scope(), [income(2026, 0), income(2027, 0)], [asset()], terms=t)
    assert rows[0].closing_losses == ((2026, 2028, F(200)),)
    t = replace(default_terms(), class_1_3_life_years=4)
    rows = assess(scope(), [income(2026, 1000)], [asset()], terms=t)
    assert rows[0].ordinary_allowance == F(250)


def test_financial_cost_multiple_and_window_come_from_terms():
    periods = [cost(2026, 100, 800, 100), cost(2027), cost(2028)]
    t = replace(default_terms(), financial_cost_equity_multiple=F(8))
    assert financial_cost_ledger(periods, t)[0].current_limit == F(100)
    capped = [cost(y, 100, 800, 100) for y in (2026, 2027, 2028)]
    assert financial_cost_ledger(capped)[2].expired == 0
    t = replace(default_terms(), financial_cost_carryforward_years=1)
    rows = financial_cost_ledger(capped, t)
    assert rows[2].expired == rows[0].current_denial == F(50)


def test_import_uplift_comes_from_terms():
    t = replace(default_terms(), import_value_uplift=F(6, 5))
    i = invoice()
    row = import_ledger(scope(), [i], t)[0]
    levies = i.duty_lkr + i.cess_lkr + i.pal_lkr + i.excise_lkr + i.surcharge_lkr
    assert row.tax_value_lkr == i.cif_lkr * F(6, 5) + levies


def test_receipt_records_terms_hash():
    request = {
        "scope": asdict(scope()),
        "years": [asdict(income(2026, 1000))],
        "assets": [asdict(asset())],
        "claims": [],
        "invoices": [asdict(invoice())],
    }
    r = run_request(json.dumps(request, default=str).encode())
    assert r["statutory_terms"] == {
        "path": "config/lk_statutory/terms.yaml",
        "sha256": default_terms().source_sha256,
    }


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(schema="other"), "schema"),
        (lambda d: d["terms"].pop("cit_standard_rate"), "exact statutory term"),
        (lambda d: d["terms"].update(extra=d["terms"]["cit_standard_rate"]), "exact"),
        (lambda d: d["terms"]["cit_standard_rate"].update(value=0.3), "string value"),
        (lambda d: d["terms"]["cit_standard_rate"].update(value="3/2"), r"\(0, 1\)"),
        (lambda d: d["terms"]["class_4_life_years"].update(value="2.5"), "whole"),
        (lambda d: d["terms"]["eca_large_threshold_usd"].update(value="1"), "bands"),
        (lambda d: d["terms"]["cit_standard_rate"].update(clause=" "), "source"),
    ],
)
def test_malformed_terms_refused(tmp_path, mutate, match):
    with pytest.raises(ValueError, match=match):
        load_statutory_terms(_write(tmp_path, mutate))


def test_ledger_module_has_no_statutory_literals():
    tree = ast.parse((ROOT / "finance/lk_statutory_ledger.py").read_text("utf-8"))
    bad = [
        (n.lineno, n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and type(n.value) in (int, float)
        and n.value not in (0, 1, 2, 3, 4, 6, 8, 10, 100)  # 100: input length bound
    ]
    assert bad == []
