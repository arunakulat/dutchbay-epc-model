"""Independent mixed-currency WBS, indirect levy and class allocation oracles."""

from dataclasses import replace
from fractions import Fraction as F

import pytest

from finance.shared_bess_funding import (
    CapitalComponent,
    allocate_capital,
    canonical_funding_delta,
    reconcile_component_funding,
)
from tests.analytics.test_shared_bess_funding_r11 import config, plan


def wbs_config():
    c = config()
    c["capex"] = {
        "usd_total": 60000000,
        "derive_from_breakdown": True,
        "cost_basis_year": 2025,
        "breakdown": {
            "turbines_usd": 36000000,
            "civil_works_usd": 18000000,
            "grid_usd": 6000000,
        },
    }
    c["tax"].update(
        plant_capex_share=0.7, plant_depreciation_years=5, civil_depreciation_years=20
    )
    c["tax"]["tax_holiday_years"] = 0
    c["taxes_indirect"] = {
        "import_share_pct": 0.6,
        "cid_pct": 0.1,
        "pal_pct": 0.05,
        "sscl_import_pct": 0.025,
        "vat_capex_pct": 0.18,
        "vat_on_duties": True,
        "vat_on_full_capex": False,
    }
    return c


def wbs_plan():
    return replace(
        plan(),
        components=(
            CapitalComponent(
                "capex-usd",
                "shared_bess_battery_usd",
                F(1),
                "plant",
                "synthetic invoice classification",
            ),
            CapitalComponent(
                "capex-lkr",
                "shared_bess_civils_usd",
                F(0),
                "civil",
                "synthetic invoice classification",
            ),
        ),
    )


def test_wbs_levies_class_and_canonical_sources():
    a = wbs_config()
    b = wbs_config()
    # Entity B has declared bonded duty relief and capex VAT relief.
    b["taxes_indirect"]["relief"] = {"bonded_scheme": True, "vat_capex_relieved": True}
    ca, cb, r = allocate_capital(wbs_plan(), a, b)
    assert ca["capex"]["usd_total"] == 60440000
    assert cb["capex"]["usd_total"] == 60660000
    assert a["capex"]["usd_total"] == 60000000
    assert ca["capex"]["breakdown"]["shared_bess_battery_usd"] == 400000
    assert ca["capex"]["breakdown"]["shared_bess_civils_usd"] == 40000
    # A: 400k imported plant: CID 40k, PAL 20k, statutory base = 1.10*400k + 60k = 500k,
    # parallel SSCL 12.5k, VAT 90k (total levies 162.5k); domestic civils untaxed.
    A = r["entities"]["A"]
    B = r["entities"]["B"]
    assert A["components"][0]["levies_usd"] == pytest.approx(
        {
            "cid_usd": 40000,
            "pal_usd": 20000,
            "sscl_import_usd": 12500,
            "vat_capex_usd": 90000,
            "total_usd": 162500,
        }
    )
    assert A["gross_delta_usd"] == 602500
    assert B["gross_delta_usd"] == 660000
    assert A["plant_delta_lkr"] == 562500 * 300
    assert A["civil_delta_lkr"] == 40000 * 300
    assert ca["taxes_indirect"]["import_share_pct"] == pytest.approx(
        36400000 / 60440000
    )
    assert r["allocation_lkr_minor"]["total"] == "33000000000"
    funding = {"A": canonical_funding_delta(a, ca), "B": canonical_funding_delta(b, cb)}
    attr = reconcile_component_funding(r, funding)
    for e, expected in (("A", 602500), ("B", 660000)):
        assert funding[e]["uses_delta_usd"]["capex_usd"] == pytest.approx(expected)
        assert sum(funding[e]["uses_delta_usd"].values()) == pytest.approx(
            sum(funding[e]["sources_delta_usd"].values())
        )
        for basis in ("sources_delta_usd", "uses_delta_usd"):
            for k, v in funding[e][basis].items():
                assert sum(F(row[basis][k]) for row in attr["entities"][e]) == F(str(v))
    assert funding["A"]["depreciation_delta_lkr"] == pytest.approx(
        [562500 * 300 / 5 + 40000 * 300 / 20] * 5 + [40000 * 300 / 20] * 15
    )
    assert funding["B"]["depreciation_delta_lkr"] == pytest.approx(
        [600000 * 300 / 5 + 60000 * 300 / 20] * 5 + [60000 * 300 / 20] * 15
    )


def test_wbs_hostile_inputs_and_vat_basis():
    a = wbs_config()
    p = wbs_plan()
    with pytest.raises(ValueError, match="exactly cover"):
        allocate_capital(replace(p, components=p.components[:1]), a, a)
    with pytest.raises(ValueError, match="duplicate"):
        allocate_capital(
            replace(p, components=(p.components[0], p.components[0])), a, a
        )
    b = wbs_config()
    b["capex"]["breakdown"]["grid_usd"] += 1
    with pytest.raises(ValueError, match="exactly reconcile"):
        allocate_capital(p, b, a)
    b = wbs_config()
    b["capex"]["contingency"] = {"method": "qra"}
    with pytest.raises(ValueError, match="pricing/contingency"):
        allocate_capital(p, b, a)
    b = wbs_config()
    b["tax"]["enhanced_allowance_applies"] = True
    with pytest.raises(ValueError, match="unenhanced"):
        allocate_capital(p, b, a)
    b = wbs_config()
    b["taxes_indirect"]["vat_on_full_capex"] = True
    _, _, r = allocate_capital(p, b, b)
    assert r["entities"]["A"]["components"][1]["levies_usd"]["vat_capex_usd"] == 7200
    assert r["entities"]["A"]["gross_delta_usd"] == 609700


def test_explicit_tax_basis_and_partial_import_no_double_levy():
    a = wbs_config()
    a["tax"]["depreciable_capex_lkr"] = 12000000000
    a["capex"]["derive_from_breakdown"] = False
    p = wbs_plan()
    p = replace(
        p,
        components=(
            replace(p.components[0], imported_fraction=F(1, 2)),
            p.components[1],
        ),
    )
    ca, cb, r = allocate_capital(p, a, a)
    assert ca["tax"]["depreciable_capex_lkr"] == 12132000000
    assert r["entities"]["A"]["gross_delta_usd"] == 521250
    f = {"A": canonical_funding_delta(a, ca), "B": canonical_funding_delta(a, cb)}
    reconcile_component_funding(r, f)
    assert f["A"]["import_levies_in_capex_delta_usd"] == pytest.approx(81250)
    assert f["A"]["uses_delta_usd"]["capex_usd"] == pytest.approx(521250)
    assert "import_levies_usd" not in f["A"]["uses_delta_usd"]


def test_component_duplicate_existing_line_and_bad_source():
    a = wbs_config()
    p = wbs_plan()
    a["capex"]["breakdown"]["shared_bess_battery_usd"] = 0
    with pytest.raises(ValueError, match="already present"):
        allocate_capital(p, a, wbs_config())
    with pytest.raises(ValueError, match="classification"):
        allocate_capital(
            replace(
                p,
                components=(
                    replace(p.components[0], source_reference=""),
                    p.components[1],
                ),
            ),
            wbs_config(),
            wbs_config(),
        )
