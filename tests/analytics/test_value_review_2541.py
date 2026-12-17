"""Owner review of every original value and calculation outside the run intake (#2541)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from analytics.value_review import (
    CALCULATIONS,
    ECHOED_INPUTS,
    ValueReviewError,
    build_inventory,
    build_review_record,
    plan_values,
    render_review_html,
    verify_review_record,
)
from tests.analytics.test_ann_c_joint_mc_2249 import case

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def built():
    cfg, plan = case()
    return cfg, plan, build_inventory(plan, cfg)


def _sub(inv, reviews, reviewer="ak"):
    return {
        "schema": "dutchbay.value_review.submission.v1",
        "inventory_sha256": inv["inventory_sha256"],
        "reviewer": reviewer,
        "reviews": reviews,
    }


def test_inventory_covers_every_package_and_calculation(built):
    _, plan, inv = built
    groups = {r["group"] for r in inv["rows"]}
    for g in (
        "plant.tower",
        "plant.logistics",
        "plant.civil",
        "plant.erection",
        "plant.electrical",
        "plant.wind_service",
        "plant.bess",
        "development",
        "import_cost",
        "transmission",
        "funding",
        "spv",
    ):
        assert g in groups, g
    assert set(CALCULATIONS) - {"group_npv"} <= groups
    assert len(inv["rows"]) > 3000
    by_path = {r["path"]: r for r in inv["rows"]}
    tower = plan.request.plant.tower.inputs
    mass = by_path["plant.tower.inputs.design.sections[0].mass_each_t"]
    assert mass["value"] == str(tower.design.sections[0].mass_each_t)
    assert mass["unit"] == "tonnes"
    assert by_path["plant.tower.inputs.rate.rate_per_t"]["value"] == "1500"
    assert by_path["plant_capex_usd"]["kind"] == "calculated"


def test_bindings_and_intake_questions_are_left_out(built):
    _, plan, inv = built
    paths = [r["path"] for r in inv["rows"] if r["kind"] == "input"]
    for p in paths:
        last = p.rsplit(".", 1)[-1].split("[")[0]
        assert not last.endswith(("sha256", "_id", "_ids")), p
        assert ".source_bytes" not in p and ".approvals" not in p, p
        assert ".coverage." not in p, p
    for asked in (
        "group_cash_scope.valuation_year",
        "group_cash_scope.common_project_rate",
        "vat_bridge_terms[0].annual_rate",
        "escalation.escalation_pct",
        "risk.method",
        "replaced_invoice_cif_usd",
    ):
        assert asked not in paths
    # what #2552 does not ask stays in
    assert "escalation.currency" in paths
    assert "vat_bridge_terms[0].source" in paths


def test_intake_covered_paths_match_the_run_intake_catalog(built):
    from analytics.run_intake import load_intake_catalog

    _, plan, _ = built
    every = {r.path for r in plan_values(plan)}
    intake = {f.id for f in load_intake_catalog().fields}
    mapped = {
        "group_cash.valuation_year": "group_cash_scope.valuation_year",
        "vat_bridge.draw_date": "vat_bridge_terms[0].draw_date",
        "escalation.price_vintage": "escalation.price_vintage",
        "risk.confidence": "risk.confidence",
        "replaced_amounts.development_opex_usd": "replaced_development_opex_usd",
    }
    assert set(mapped) <= intake
    assert not set(mapped.values()) & every


def test_inventory_is_deterministic(built):
    cfg, plan, inv = built
    assert build_inventory(plan, cfg)["inventory_sha256"] == inv["inventory_sha256"]
    assert build_inventory(plan)["inventory_sha256"] != inv["inventory_sha256"]


def test_review_record_counts_and_lists_changes(built):
    _, _, inv = built
    a, b, c = (r["key"] for r in inv["rows"][:3])
    record = build_review_record(
        _sub(
            inv,
            {
                a: {"status": "verified"},
                b: {"status": "needs_change", "proposed": "42", "note": "per quote"},
                c: {"status": "unreviewed", "note": "ask EPC"},
            },
        ),
        inv,
    )
    verify_review_record(record, inv)
    s = record["summary"]
    assert (s["verified"], s["needs_change_count"]) == (1, 1)
    assert s["unreviewed"] == len(inv["rows"]) - 2
    assert s["needs_change"][0]["key"] == b and s["needs_change"][0]["proposed"] == "42"
    assert record["reviews"][c] == {"status": "unreviewed", "note": "ask EPC"}
    assert record["finance_eligible"] is False


@pytest.mark.parametrize(
    "reviews,match",
    [
        ({"input:nope": {"status": "verified"}}, "unknown values"),
        ({"KEY": {"status": "maybe"}}, "status must be"),
        ({"KEY": {"status": "needs_change"}}, "proposed value or a note"),
        ({"KEY": {"status": "verified", "proposed": "1"}}, "takes no proposed"),
        ({"KEY": {"status": "verified", "extra": 1}}, "must be"),
    ],
)
def test_bad_reviews_are_refused(built, reviews, match):
    _, _, inv = built
    key = inv["rows"][0]["key"]
    reviews = {key if k == "KEY" else k: v for k, v in reviews.items()}
    with pytest.raises(ValueReviewError, match=match):
        build_review_record(_sub(inv, reviews), inv)


def test_stale_or_unsigned_reviews_are_refused(built):
    _, _, inv = built
    stale = _sub(inv, {})
    stale["inventory_sha256"] = "0" * 64
    with pytest.raises(ValueReviewError, match="different values"):
        build_review_record(stale, inv)
    with pytest.raises(ValueReviewError, match="reviewer"):
        build_review_record(_sub(inv, {}, reviewer=" "), inv)
    tampered = dict(inv, rows=inv["rows"][1:])
    with pytest.raises(ValueReviewError, match="not intact"):
        build_review_record(_sub(inv, {}), tampered)


def test_page_embeds_the_inventory(built):
    _, _, inv = built
    page = render_review_html(inv)
    data = page.split('<script type="application/json" id="inventory">', 1)[1]
    payload = json.loads(data.split("</script>", 1)[0])
    assert payload["inventory_sha256"] == inv["inventory_sha256"]
    assert len(payload["rows"]) == len(inv["rows"])
    assert payload["calculations"]["vat_bridge"] == CALCULATIONS["vat_bridge"]


def test_cli_render_and_build(tmp_path, built):
    _, _, inv = built
    cmd = [sys.executable, str(ROOT / "scripts" / "value_review.py")]
    page = tmp_path / "values.html"
    subprocess.run([*cmd, "render", "--out", str(page)], check=True, cwd=ROOT)
    assert inv["inventory_sha256"] in page.read_text()
    key = inv["rows"][0]["key"]
    src = tmp_path / "review.json"
    src.write_text(json.dumps(_sub(inv, {key: {"status": "verified"}})))
    out = tmp_path / "record.json"
    subprocess.run([*cmd, "build", str(src), "--out", str(out)], check=True, cwd=ROOT)
    verify_review_record(json.loads(out.read_text()), inv)


def test_units_follow_meaning_not_only_suffix(built):
    """Domain review c27dc461 (1): money named *_m, flags, minor units, unsuffixed money."""
    _, _, inv = built
    unit = {r["path"]: r["unit"] for r in inv["rows"]}
    assert unit
    for tranche in ("usd", "lkr", "dfi"):
        for name in ("principal", "principal_m", "idc", "idc_m"):
            assert unit[f"plant_debt_result.{tranche}.{name}"].startswith("USD")
    assert unit["plant_debt_result.total_idc_m"].startswith("USD")
    assert not any(u == "metres" for p, u in unit.items() if p.startswith("plant_"))
    assert unit["plant_kpis.project_irr_status"] == ""
    assert unit["plant_kpis.project_irr"] == "ratio"
    flags = [r for r in inv["rows"] if r["value"] in ("True", "False")]
    assert flags and {r["unit"] for r in flags} == {"yes/no"}
    assert unit["spv.book_ppe_minor"].startswith("minor currency units")
    for path in (
        "plant_kpis.npv",
        "plant_kpis.project_npv",
        "plant_kpis.equity_npv",
        "plant_debt_result.debt_total",
        "plant_debt_result.debt_outstanding[0]",
    ):
        assert unit[path] == "USD", path
    assert unit["plant_debt_result.dscr_by_year.1.0"] == "ratio (DSCR)"
    assert unit["vat_bridge.events[0].liability[0].opening"] == "LKR"
    assert unit["vat_bridge.events[0].liability[0].year"] == "year"
    assert unit["plant_annual_rows[0].grid_loss"] == "kWh"
    assert unit["plant_annual_rows[0].fx_rate"] == "LKR per USD"
    assert unit["plant.tower.inputs.rate.rate_per_t"].endswith("per tonne")
    assert unit["plant.bess.capacity_charge_lkr_per_mw_month"] == (
        "LKR per MW per month"
    )
    assert unit["plant.tower.inputs.design.hub_height_m"] == "metres"
    numeric_without_unit = [
        r["path"]
        for r in inv["rows"]
        if r["unit"] == ""
        and r["value"].replace(".", "", 1).replace("-", "", 1).isdigit()
    ]
    assert numeric_without_unit == []


def test_calculation_notes_cover_capex_build_up_and_echoes(built):
    """Domain review c27dc461 (2): every capex line explained; echoed inputs not calculated."""
    _, _, inv = built
    groups = {r["group"] for r in inv["rows"]}
    for g in (
        "input_binding.plant_capex_breakdown_usd",
        "input_binding.imports",
        "input_binding.risk",
        "input_binding.plant.lifecycle_rows",
    ):
        assert g in groups and g in inv["calculations"], g
    capex_note = CALCULATIONS["plant_capex_usd"]
    for part in ("development", "CIF", "levies", "escalation", "QRA", "financing fees"):
        assert part in capex_note, part
    assert "retained other capex" in capex_note
    assert "development opex" in CALCULATIONS["plant_annual_opex_usd"]
    kinds = {r["path"]: r["kind"] for r in inv["rows"]}
    for path, kind in kinds.items():
        if any(p.match(path) for p in ECHOED_INPUTS):
            assert kind == "echoed", path
    assert kinds["vat_bridge.events[0].terms.annual_rate"] == "echoed"
    assert kinds["group_cash_projection.scope.common_project_rate"] == "echoed"
    assert kinds["vat_bridge.events[0].interest_lkr"] == "calculated"
    page = render_review_html(inv)
    assert 'value="echoed"' in page


@pytest.mark.parametrize("proposed", [0, 0.0, False, "0"])
def test_zero_and_false_proposed_values_are_kept(built, proposed):
    """Domain review c27dc461 (3): a proposed 0, 0.0 or False is a value, not blank."""
    _, _, inv = built
    key = inv["rows"][0]["key"]
    record = build_review_record(
        _sub(inv, {key: {"status": "needs_change", "proposed": proposed}}), inv
    )
    assert record["reviews"][key]["proposed"] == str(proposed)
    with pytest.raises(ValueReviewError, match="takes no proposed"):
        build_review_record(
            _sub(inv, {key: {"status": "verified", "proposed": proposed}}), inv
        )


def test_specific_unit_fixes_and_negative_controls(built):
    _, plan, inv = built
    unit = {r["path"]: r["unit"] for r in inv["rows"]}
    assert unit

    # 1. kg_per_m
    reinforcement_units = [
        r["unit"]
        for r in inv["rows"]
        if "reinforcement" in r["path"] and r["path"].endswith(".kg_per_m")
    ]
    assert reinforcement_units
    assert all(u == "kg per metre" for u in reinforcement_units)

    # 2. wht_on_interest
    wht_units = [
        r["unit"] for r in inv["rows"] if r["path"].endswith(".wht_on_interest")
    ]
    assert wht_units
    assert all(u == "LKR" for u in wht_units)

    # 3. idc_by_year_cents
    idc_zero = [
        r["unit"]
        for r in inv["rows"]
        if "idc_by_year_cents" in r["path"] and r["path"].endswith("[0]")
    ]
    idc_one = [
        r["unit"]
        for r in inv["rows"]
        if "idc_by_year_cents" in r["path"] and r["path"].endswith("[1]")
    ]
    assert idc_zero
    assert idc_one
    assert all(u == "year" for u in idc_zero)
    assert all(u == "US cents" for u in idc_one)

    # 4. balloon_pct / max_balloon_pct / risk_haircut_pct
    frac_units = [
        r["unit"]
        for r in inv["rows"]
        if r["path"].endswith(("balloon_pct", "max_balloon_pct", "risk_haircut_pct"))
    ]
    assert frac_units
    assert all(u == "fraction (0-1)" for u in frac_units)

    # 5. unsettled_funding_difference
    diff_units = [
        r["unit"]
        for r in inv["rows"]
        if r["path"].endswith(".unsettled_funding_difference")
    ]
    assert diff_units
    assert all(
        u == "functional currency (see the row's functional_currency)"
        for u in diff_units
    )

    # 6. min_dscr_period
    dscr_period_units = [
        r["unit"] for r in inv["rows"] if r["path"].endswith("min_dscr_period")
    ]
    assert dscr_period_units
    assert all(u == "ratio (DSCR)" for u in dscr_period_units)

    # 7. functional_per_invoice
    inv_rate_units = [
        r["unit"] for r in inv["rows"] if r["path"].endswith("functional_per_invoice")
    ]
    assert inv_rate_units
    assert all(u == "functional currency per invoice currency" for u in inv_rate_units)

    # Negative controls for Mapping guards / verify_review_record
    record = build_review_record(_sub(inv, {}), inv)

    # Non-Mapping inventory
    with pytest.raises(ValueReviewError, match="inventory must be a JSON object"):
        verify_review_record(record, "not-a-mapping")  # type: ignore

    # Non-Mapping record
    with pytest.raises(ValueReviewError, match="review record must be a JSON object"):
        verify_review_record("not-a-mapping", inv)  # type: ignore

    # Tampered record / wrong record_sha256
    bad_record = dict(record)
    bad_record["reviewer"] = "someone-else"
    with pytest.raises(ValueReviewError, match="review record is not intact"):
        verify_review_record(bad_record, inv)

    # finance_eligible != False
    bad_record2 = dict(record)
    bad_record2["finance_eligible"] = True
    # recompute hash for bad_record2 body
    from analytics.value_review import config_sha256

    body = {k: v for k, v in bad_record2.items() if k != "record_sha256"}
    bad_record2["record_sha256"] = config_sha256({"value_review_record": body})
    with pytest.raises(ValueReviewError, match="review record is not intact"):
        verify_review_record(bad_record2, inv)

    # Mismatched inventory_sha256
    bad_record3 = dict(record)
    bad_record3["inventory_sha256"] = "deadbeef" * 8
    body = {k: v for k, v in bad_record3.items() if k != "record_sha256"}
    bad_record3["record_sha256"] = config_sha256({"value_review_record": body})
    with pytest.raises(ValueReviewError, match="review record is not intact"):
        verify_review_record(bad_record3, inv)

    # Wrong schema
    bad_record4 = dict(record)
    bad_record4["schema"] = "dutchbay.value_review.submission.v99"
    body = {k: v for k, v in bad_record4.items() if k != "record_sha256"}
    bad_record4["record_sha256"] = config_sha256({"value_review_record": body})
    with pytest.raises(ValueReviewError, match="review record is not intact"):
        verify_review_record(bad_record4, inv)
