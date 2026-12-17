"""Owner review of every original value and calculation outside the run intake (#2541)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from analytics.value_review import (
    CALCULATIONS,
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
