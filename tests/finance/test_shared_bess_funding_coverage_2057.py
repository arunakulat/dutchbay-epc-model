"""Refusal and validation guards of shared BESS capital allocation (#2057 coverage)."""

import copy
from dataclasses import replace
from datetime import date
from fractions import Fraction as F

import pytest

from finance.shared_bess_funding import (
    SettlementFX,
    allocate_capital,
    canonical_funding_delta,
    exact_fx,
    reconcile_component_funding,
)
from tests.analytics.test_shared_bess_funding_r11 import config, plan
from tests.analytics.test_shared_capital_wbs_w03_w05 import wbs_config, wbs_plan

DAY = date(2025, 1, 1)


# ---------------------------------------------------------------- SettlementFX
@pytest.mark.parametrize(
    "args",
    [
        ("2025-01-01", F(300), "src"),
        (DAY, 300, "src"),
        (DAY, F(0), "src"),
        (DAY, F(-1), "src"),
        (DAY, F(300), ""),
        (DAY, F(300), "   "),
        (DAY, F(300), None),
    ],
)
def test_settlement_fx_requires_positive_dated_sourced_quote(args):
    with pytest.raises(ValueError, match="explicit positive dated FX and source"):
        SettlementFX(*args)


def test_settlement_fx_payload_is_exact_string_mapping():
    q = SettlementFX(DAY, F(601, 2), "central bank")
    assert q.payload() == {
        "date": "2025-01-01",
        "lkr_per_usd": "601/2",
        "source": "central bank",
    }


def test_exact_fx_indexes_and_requires_exact_cover():
    q1 = SettlementFX(DAY, F(300), "a")
    q2 = SettlementFX(date(2025, 2, 1), F(310), "b")
    assert exact_fx([q1, q2], {DAY, date(2025, 2, 1)}) == {
        DAY: q1,
        date(2025, 2, 1): q2,
    }
    with pytest.raises(ValueError, match="duplicate or invalid dated FX"):
        exact_fx([q1, q1], {DAY})
    with pytest.raises(ValueError, match="duplicate or invalid dated FX"):
        exact_fx(["not a quote"], {DAY})  # type: ignore[list-item]
    with pytest.raises(ValueError, match="exactly cover foreign settlement dates"):
        exact_fx([q1], {DAY, date(2025, 2, 1)})
    with pytest.raises(ValueError, match="exactly cover foreign settlement dates"):
        exact_fx([q1, q2], {DAY})


# --------------------------------------------------------- flat capital refusals
@pytest.mark.parametrize(
    "change,message",
    [
        (lambda p: "not a plan", "explicit capital plan"),
        (lambda p: replace(p, source=""), "explicit capital plan"),
        (lambda p: replace(p, source=5), "explicit capital plan"),
        (lambda p: replace(p, events=()), "explicit capital plan"),
        (lambda p: replace(p, depreciation_years=0), "explicit capital plan"),
        (lambda p: replace(p, depreciation_years=True), "explicit capital plan"),
        (lambda p: replace(p, depreciation_years=2.5), "explicit capital plan"),
        (
            lambda p: replace(
                p, events=(replace(p.events[0], kind="opex"), p.events[1])
            ),
            "positive CAPEX dated at common close",
        ),
    ],
)
def test_flat_plan_refusals(change, message):
    with pytest.raises(ValueError, match=message):
        allocate_capital(change(plan()), config(), config())


def test_flat_missing_sections_refused():
    for section in ("capex", "tax", "project", "fx"):
        cfg = config()
        cfg.pop(section)
        with pytest.raises(
            ValueError, match="explicit flat capex, tax, project and FX"
        ):
            allocate_capital(plan(), cfg, config())


@pytest.mark.parametrize(
    "mutator,message",
    [
        (lambda c: c["capex"].update(extra=1), "unencumbered flat CAPEX"),
        (lambda c: c["capex"].update(usd_total="6e7"), "unencumbered flat CAPEX"),
        (lambda c: c["capex"].update(usd_total=0), "unencumbered flat CAPEX"),
        (
            lambda c: c["capex"].update(usd_total=float("inf")),
            "unencumbered flat CAPEX",
        ),
        (lambda c: c["finance"].update(capex_extra=1), "ambiguous capital aliases"),
        (lambda c: c.update(capex_alias=1), "ambiguous capital aliases"),
        (
            lambda c: c["tax"].update(plant_capex_share=0.5),
            "same explicit unenhanced straight-line tax life",
        ),
        (
            lambda c: c["tax"].update(enhanced_allowance_applies=True),
            "same explicit unenhanced straight-line tax life",
        ),
        (
            lambda c: c["tax"].update(depreciation_method="declining"),
            "same explicit unenhanced straight-line tax life",
        ),
        (
            lambda c: c["tax"].update(depreciation_start_year=2),
            "same explicit unenhanced straight-line tax life",
        ),
        (
            lambda c: c["project"].update(cod_year=2030),
            "does not align with model financial-close calendar",
        ),
        (
            lambda c: c["project"].update(cod_month=2),
            "does not align with model financial-close calendar",
        ),
        (
            lambda c: c["project"].update(cod_day=2),
            "does not align with model financial-close calendar",
        ),
        (
            lambda c: c["project"].update(cod_year="2027"),
            "does not align with model financial-close calendar",
        ),
        (
            lambda c: c["fx"].update(start_lkr_per_usd=250.0),
            "capital and model financial-close FX disagree",
        ),
        (
            lambda c: c["fx"].update(start_lkr_per_usd="300"),
            "capital and model financial-close FX disagree",
        ),
    ],
)
def test_flat_config_refusals(mutator, message):
    cfg = config()
    cfg.setdefault("finance", {})
    mutator(cfg)
    with pytest.raises(ValueError, match=message):
        allocate_capital(plan(), cfg, config())
    # The same fault in the second entity is refused equally.
    with pytest.raises(ValueError, match=message):
        allocate_capital(plan(), config(), cfg)


def test_flat_capital_receipt_is_digest_bound_and_conserves_minor_units():
    cfg = config()
    before = copy.deepcopy(cfg)
    ca, cb, receipt = allocate_capital(plan(), cfg, cfg)
    assert cfg == before
    assert receipt["schema"] == "shared-capital-close-v1"
    assert receipt["declared_nonoverlap"] is True
    rows = receipt["events"]
    # USD invoice: 100,000,000 minor units; 40% / 60% at 300 LKR per USD.
    usd = next(r for r in rows if r["currency"] == "USD")
    assert (usd["a_native_minor"], usd["b_native_minor"]) == (40000000, 60000000)
    assert F(usd["a_lkr_minor"]) == 40000000 * 300
    lkr = next(r for r in rows if r["currency"] == "LKR")
    assert (lkr["a_native_minor"], lkr["b_native_minor"]) == (1200000000, 1800000000)
    assert F(receipt["allocation_lkr_minor"]["A"]) + F(
        receipt["allocation_lkr_minor"]["B"]
    ) == F(receipt["allocation_lkr_minor"]["total"])
    assert len(receipt["receipt_sha256"]) == 64
    assert len(receipt["funded_config_digests"]) == 2
    assert ca["capex"]["usd_total"] > cfg["capex"]["usd_total"]
    assert cb["capex"]["usd_total"] > ca["capex"]["usd_total"]


# -------------------------------------------------------- component path refusals
def components(p=None):
    return (p or wbs_plan()).components


@pytest.mark.parametrize(
    "change",
    [
        lambda c: replace(c, settlement_identity=5),
        lambda c: replace(c, wbs_key="Shared_BESS_x_usd"),
        lambda c: replace(c, wbs_key="turbines_usd"),
        lambda c: replace(c, wbs_key=3),
        lambda c: replace(c, imported_fraction=1),
        lambda c: replace(c, imported_fraction=F(3, 2)),
        lambda c: replace(c, imported_fraction=F(-1, 2)),
        lambda c: replace(c, tax_class="land"),
        lambda c: replace(c, source_reference="  "),
        lambda c: replace(c, source_reference=None),
        lambda c: "not a component",
    ],
)
def test_component_classification_refusals(change):
    p = wbs_plan()
    bad = replace(p, components=(change(p.components[0]), p.components[1]))
    with pytest.raises(
        ValueError,
        match="invalid or duplicate explicit shared component classification|WBS key",
    ):
        allocate_capital(bad, wbs_config(), wbs_config())


def test_component_events_must_be_capex_at_close():
    p = wbs_plan()
    bad = replace(p, events=(replace(p.events[0], kind="opex"), p.events[1]))
    with pytest.raises(ValueError, match="positive CAPEX dated at common close"):
        allocate_capital(bad, wbs_config(), wbs_config())


def test_component_conflicting_classification_within_wbs_line():
    p = wbs_plan()
    bad = replace(
        p,
        components=(
            p.components[0],
            replace(
                p.components[1],
                wbs_key=p.components[0].wbs_key,
                tax_class="civil",
            ),
        ),
    )
    with pytest.raises(ValueError, match="conflicting component classification"):
        allocate_capital(bad, wbs_config(), wbs_config())


def test_component_same_wbs_line_with_identical_classification_is_allowed():
    p = wbs_plan()
    same = replace(
        p,
        components=(
            p.components[0],
            replace(
                p.components[1],
                wbs_key=p.components[0].wbs_key,
                tax_class=p.components[0].tax_class,
                imported_fraction=p.components[0].imported_fraction,
            ),
        ),
    )
    ca, _, r = allocate_capital(same, wbs_config(), wbs_config())
    # Both invoices accumulate on one WBS line: 400,000 + 40,000 USD pre-levy.
    assert ca["capex"]["breakdown"]["shared_bess_battery_usd"] == pytest.approx(440000)
    assert r["schema"] == "shared-capital-wbs-v2"


@pytest.mark.parametrize(
    "mutator,message",
    [
        (lambda c: c.pop("capex"), "explicit WBS, tax, project and FX required"),
        (lambda c: c.pop("tax"), "explicit WBS, tax, project and FX required"),
        (lambda c: c.pop("fx"), "explicit WBS, tax, project and FX required"),
        (lambda c: c["capex"].update(Extra=1), "unsupported WBS pricing"),
        (lambda c: c["capex"].update(cost_basis_year=2024), "cost basis must match"),
        (
            lambda c: c["capex"].update(derive_from_breakdown="yes"),
            "explicit boolean WBS authority",
        ),
        (lambda c: c.update(capex_alias=1), "ambiguous capital aliases"),
        (lambda c: c["project"].update(cod_year=2030), "calendar/FX mismatch"),
        (lambda c: c["fx"].update(start_lkr_per_usd=250), "calendar/FX mismatch"),
        (lambda c: c["fx"].update(start_lkr_per_usd=-1), "nonnegative finite numeric"),
        (lambda c: c["capex"].update(usd_total=True), "nonnegative finite numeric"),
        (lambda c: c["capex"].update(breakdown={}), "explicit complete USD WBS"),
        (lambda c: c["capex"].update(breakdown=[]), "explicit complete USD WBS"),
        (
            lambda c: c["capex"].update(breakdown={"BadKey": 60000000}),
            "explicit complete USD WBS",
        ),
        (lambda c: c["tax"].update(Mixed=1), "canonical lowercase tax keys"),
        (
            lambda c: c["tax"].update(depreciable_capex_lkr=1.0, dep_base_lkr=1.0),
            "ambiguous explicit tax base aliases",
        ),
        (
            lambda c: c["tax"].update(depreciable_capex_lkr=1e15),
            "pre-levy depreciable base exceeds capital cost",
        ),
        (
            lambda c: c["tax"].update(depreciation_start_year=2),
            "explicit unenhanced canonical plant/civil tax bases",
        ),
        (
            lambda c: c.pop("taxes_indirect"),
            "explicit canonical indirect-tax policy required",
        ),
    ],
)
def test_component_config_refusals(mutator, message):
    cfg = wbs_config()
    cfg.setdefault("finance", {})
    mutator(cfg)
    with pytest.raises(ValueError, match=message):
        allocate_capital(wbs_plan(), cfg, wbs_config())


def test_component_capex_per_kw_scales_with_funded_total():
    cfg = wbs_config()
    cfg["capex"]["capex_per_kw_usd"] = 1000.0
    ca, _, _ = allocate_capital(wbs_plan(), cfg, wbs_config())
    # 60,000,000 + 440,000 pre-levy USD: per-kW basis scales by the same ratio.
    assert ca["capex"]["capex_per_kw_usd"] == pytest.approx(
        1000.0 * 60440000 / 60000000
    )


# ------------------------------------------------ reconcile_component_funding
def funded():
    a, b = wbs_config(), wbs_config()
    ca, cb, r = allocate_capital(wbs_plan(), a, b)
    return r, {"A": canonical_funding_delta(a, ca), "B": canonical_funding_delta(b, cb)}


def test_reconcile_weights_are_gross_shares_and_conserve_lines():
    r, f = funded()
    out = reconcile_component_funding(r, f)
    rows = out["entities"]["A"]
    assert [x["settlement_identity"] for x in rows] == ["capex-usd", "capex-lkr"]
    assert sum(F(x["gross_weight"]) for x in rows) == 1
    # Gross USD 562,500 + 40,000 for entity A (plant incl. statutory 1.10*CIF levies, civil domestic).
    assert F(rows[0]["gross_weight"]) == F(str(562500.0)) / F(str(602500.0))
    assert out["basis"] == r["financing_attribution_policy"]


@pytest.mark.parametrize(
    "mutate,message",
    [
        (
            lambda r, f: f["A"]["uses_delta_usd"].update(capex_usd=1.0),
            "component gross CAPEX differs from canonical funding delta",
        ),
        (
            lambda r, f: f["A"].update(import_levies_in_capex_delta_usd=1.0),
            "component levy disclosure differs from canonical funding delta",
        ),
        (
            lambda r, f: f["B"]["depreciation_delta_lkr"].__setitem__(0, 1.0),
            "canonical component depreciation delta mismatch",
        ),
    ],
)
def test_reconcile_refusals(mutate, message):
    r, f = funded()
    mutate(r, f)
    with pytest.raises(ValueError, match=message):
        reconcile_component_funding(r, f)


def test_reconcile_zero_allocation_requires_zero_funding_delta():
    r, f = funded()
    for row in r["entities"]["A"]["components"]:
        row["gross_usd"] = 0.0
        row["levies_usd"]["total_usd"] = 0.0
    r["entities"]["A"].update(
        gross_delta_usd=0.0, plant_delta_lkr=0.0, civil_delta_lkr=0.0
    )
    f["A"]["uses_delta_usd"]["capex_usd"] = 0.0
    f["A"]["import_levies_in_capex_delta_usd"] = 0.0
    f["A"]["depreciation_delta_lkr"] = [0.0] * len(f["A"]["depreciation_delta_lkr"])
    with pytest.raises(ValueError, match="zero shared allocation has nonzero funding"):
        reconcile_component_funding(r, f)
    for basis in ("sources_delta_usd", "uses_delta_usd"):
        f["A"][basis] = {k: 0.0 for k in f["A"][basis]}
    out = reconcile_component_funding(r, f)
    assert all(x["gross_weight"] == "0" for x in out["entities"]["A"])
