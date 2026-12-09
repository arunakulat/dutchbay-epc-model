import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from analytics.contracts import ann_c_hub_height_binding as m
from analytics.contracts.ann_c_cost import (
    SCHEMA_VERSION,
    AnnCCostLine,
    AnnCCostRegister,
    CostStatus,
    CoverageKey,
    EvidenceKind,
    EvidenceRef,
    Incoterm,
    Ledger,
    QuantityUnit,
    SyntheticApproval,
    line_sha256,
    validate_ann_c_register,
)
from tests.wind import test_hub_height_engineering as w
from wind_resource.hub_height_engineering import (
    AssetScope,
    CostCategory,
    EngineeringDisposition,
    NativeWbsLine,
)

DAY = date(2030, 1, 1)
VINTAGE = date.fromisoformat(w.PRICE_VINTAGE_DATE)
D = Decimal
SCOPE = tuple(
    m.HubHeightCostScope(p, "T01", c)
    for p, c in enumerate(("tower", "freight", "civil", "crane", "collection"), 1)
)


def candidate(cid, height, amount, blocked=False):
    raw = ("synthetic cost " + cid).encode()
    sha = hashlib.sha256(raw).hexdigest()
    lines = []
    for scope in SCOPE:
        currency = "LKR" if scope.package == 3 else "USD"
        value = D(amount) if scope.package == 1 else D(scope.package)
        owner = (("SPV_A", D(1)),)
        native = NativeWbsLine(
            scope.asset_id,
            AssetScope.TURBINE,
            scope.component_id,
            CostCategory.CAPEX,
            currency,
            VINTAGE.isoformat(),
            w.PRICE_BASIS_ID,
            value,
            sha,
            owner,
        )
        lines.append(
            AnnCCostLine(
                scope.component_id,
                scope.package,
                CostStatus.SYNTHETIC,
                Ledger.PHYSICAL_CAPEX,
                scope.asset_id,
                AssetScope.TURBINE,
                scope.component_id,
                "cost-" + scope.component_id,
                2030,
                DAY,
                (scope.component_id,),
                D(1),
                QuantityUnit.ITEM,
                value,
                QuantityUnit.ITEM,
                currency,
                value,
                VINTAGE,
                w.PRICE_BASIS_ID,
                EvidenceRef(EvidenceKind.SYNTHETIC, sha, DAY, scope.component_id),
                Incoterm.NOT_APPLICABLE,
                None,
                None,
                (),
                "fixture",
                "fixture",
                owner,
                native,
            )
        )
    reg = AnnCCostRegister(
        SCHEMA_VERSION,
        tuple(
            CoverageKey(x.physical_asset_id, x.event_year, x.coverage_ids[0])
            for x in lines
        ),
        tuple(lines),
    )
    approvals = {
        x.line_id: SyntheticApproval("fixture", line_sha256(x), sha) for x in lines
    }
    source = {sha: raw}
    digest = validate_ann_c_register(
        reg, source_bytes=source, approvals=approvals
    ).manifest_sha256
    geom = w._geometry("T01", "SPV_A", height, tower_config_id=cid)
    checks = w._external_checks(
        {"ext:structural_load": EngineeringDisposition.BLOCKED} if blocked else None
    )
    engineering = {}

    def bind(record):
        payload = m.synthetic_engineering_bytes(record)
        key = hashlib.sha256(payload).hexdigest()
        engineering[key] = payload
        return replace(record, evidence_id=key)

    return digest, m.SyntheticHubHeightInput(
        cid,
        reg,
        source,
        approvals,
        (bind(geom),),
        tuple(bind(c) for c in checks),
        engineering,
    )


def fixture(blocked=False):
    a, x = candidate("baseline", 115.0, "100")
    b, y = candidate("alternative", 120.0, "120", blocked)
    plan = m.HubHeightBindingPlan(
        (("baseline", a), ("alternative", b)),
        "baseline",
        2030,
        VINTAGE,
        w.PRICE_BASIS_ID,
        SCOPE,
        ("T01",),
        ("SPV_A",),
        w.DATUM_ID,
        w.REQUIRED_EXTERNAL_KEYS,
    )
    return plan, (x, y)


def test_actual_screen_and_native_cost_deltas():
    plan, items = fixture()
    r = m.bind_hub_height_candidates(plan, items)
    assert r.finance_eligible is False
    assert r.report.feasible_candidate_ids == ("alternative", "baseline")
    ev = next(e for e in r.report.evaluations if e.candidate_id == "alternative")
    assert {
        d.currency: (d.baseline_amount, d.candidate_amount, d.delta_amount)
        for d in ev.wbs_reconciliation.deltas
    } == {"USD": (D(111), D(131), D(20)), "LKR": (D(3), D(3), D(0))}
    assert all(len(h) == 5 for _, h in r.candidate_line_hashes)


def test_blocked_cannot_select_optimum():
    plan, items = fixture(True)
    r = m.bind_hub_height_candidates(plan, items)
    assert r.report.blocked_candidate_ids == ("alternative",)
    assert r.report.optimum_selection_allowed is False


@pytest.mark.parametrize(
    "change",
    [
        "manifest",
        "scope",
        "package",
        "year",
        "missing",
        "duplicate",
        "geometry",
        "source",
        "extra",
    ],
)
def test_rejects_unbound_input(change):
    p, (a, b) = fixture()
    if change == "manifest":
        p = replace(p, candidates=(("baseline", "0" * 64), p.candidates[1]))
    elif change == "scope":
        p = replace(p, expected_scope=p.expected_scope[:-1])
    elif change == "package":
        p = replace(
            p,
            expected_scope=(
                replace(p.expected_scope[0], package=2),
                *p.expected_scope[1:],
            ),
        )
    elif change == "year":
        p = replace(p, event_year=2031)
    elif change == "missing":
        with pytest.raises(ValueError):
            m.bind_hub_height_candidates(p, (a,))
        return
    elif change == "duplicate":
        b = a
    elif change == "geometry":
        b = replace(b, geometries=(replace(b.geometries[0], hub_height_m=121.0),))
    elif change == "source":
        b = replace(b, engineering_sources={})
    else:
        b = replace(b, engineering_sources={**b.engineering_sources, "other": b"x"})
    with pytest.raises(ValueError):
        m.bind_hub_height_candidates(p, (a, b))


@pytest.mark.parametrize("change", ["identity", "population", "delta", "complete"])
def test_refuses_drifted_producer(change, monkeypatch):
    p, items = fixture()
    original = m.screen_hub_height_candidates

    def bad(**kw):
        r = original(**kw)
        if change == "identity":
            return replace(r, baseline_candidate_id="wrong")
        if change == "population":
            return replace(r, feasible_candidate_ids=())
        if change == "complete":
            return replace(r, complete=False)
        ev = r.evaluations[0]
        wbs = ev.wbs_reconciliation
        d = replace(wbs.deltas[0], delta_amount=D(999))
        return replace(
            r,
            evaluations=(
                replace(
                    ev, wbs_reconciliation=replace(wbs, deltas=(d, *wbs.deltas[1:]))
                ),
                *r.evaluations[1:],
            ),
        )

    monkeypatch.setattr(m, "screen_hub_height_candidates", bad)
    with pytest.raises(ValueError):
        m.bind_hub_height_candidates(p, items)
