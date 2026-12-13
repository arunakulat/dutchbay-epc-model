"""Actual multi-producer canonical synthetic gateway, not project calibration."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from analytics.contracts.ann_c_multi_pipeline import (
    SyntheticAnnMultiRequest,
    SyntheticBessIngress,
)
from analytics.contracts.ann_c_pipeline import (
    FIXTURE_SHA256,
    prepare_synthetic_ann_config,
)
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    run_v14_pipeline_enhanced,
)
from analytics.run_manifest import config_sha256
from finance.cashflow_v14_fx import _fx_curve
from tests.contracts import test_ann_c_bess_boq_2226 as bf
from tests.contracts import test_ann_c_bess_lifecycle_2226 as life
from tests.contracts import test_ann_c_civil_boq_2226 as cf
from tests.contracts import test_ann_c_electrical_boq_2226 as elf
from tests.contracts import test_ann_c_erection_boq_2226 as ef
from tests.contracts import test_ann_c_logistics_boq_2226 as lf
from tests.contracts import test_ann_c_service_opex_2226 as sf
from tests.contracts import test_ann_c_tower_boq_2226 as tf


@pytest.fixture
def cfg():
    return yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )


def request(cfg, variant=False, with_bess=False):
    ci = cf.inputs()
    ei = elf.inputs()
    if variant:
        ci = cf.pin(
            ci.plan,
            replace(
                ci.geometry, foundation_m=(Decimal(10), Decimal(10), Decimal("2.5"))
            ),
            ci.rates,
        )
        ei = elf.pin(
            ei.plan,
            replace(
                ei.schedule,
                routes=(replace(ei.schedule.routes[0], length_m=Decimal(1100)),),
            ),
            ei.rates,
        )
    bess = None
    if with_bess:
        initial = bf.fixture()
        plan = initial.plan
        lifecycle_input = life.fixture()
        lifecycle_input = life.bind(
            replace(
                lifecycle_input.plan,
                asset_id=plan.asset_id,
                owners=plan.owners,
                owner_a_bps=plan.owner_a_bps,
            ),
            replace(
                lifecycle_input.schedule,
                asset_id=plan.asset_id,
                life_years=cfg["project"]["life_years"],
                annual_fx_lkr_per_usd=tuple(
                    Decimal(str(v)).quantize(Decimal("0.000000000001"))
                    for v in _fx_curve(
                        cfg,
                        cfg["project"]["life_years"],
                        period_offset=cfg["Financing_Terms"]["construction_periods"],
                    )
                ),
            ),
        )
        s = sf.fixture(9)
        s = sf.bind(
            replace(
                s.plan,
                asset_id=plan.asset_id,
                owners=plan.owners,
                owner_a_bps=plan.owner_a_bps,
            ),
            replace(
                s.schedule,
                asset_id=plan.asset_id,
                entries=tuple(
                    replace(e, line_id="bess_" + e.line_id) for e in s.schedule.entries
                ),
            ),
        )
        s = sf.bind(
            replace(
                s.plan, expected_line_ids=tuple(e.line_id for e in s.schedule.entries)
            ),
            s.schedule,
        )
        bess = SyntheticBessIngress(
            bf.request(initial),
            life.request(lifecycle_input),
            sf.request(s),
            1000000,
            15,
        )
    return SyntheticAnnMultiRequest(
        FIXTURE_SHA256,
        config_sha256(cfg),
        (150000, 9000, 45640, 19200, 392000),
        tf.request(tf.inputs(mass="50" if variant else "40")),
        lf.request(lf.inputs()),
        cf.request(ci),
        ef.request(ef.inputs()),
        elf.request(ei),
        bess=bess,
    )


def evaluate(cfg, request=None):
    return run_v14_pipeline_enhanced(
        cfg,
        validation_mode="strict",
        enable_monitoring=False,
        ann_synthetic_request=request,
    )


def test_actual_five_package_gateway(cfg):
    before = deepcopy(cfg)
    base = evaluate(cfg)
    a = evaluate(cfg, request(cfg))
    b = evaluate(cfg, request(cfg, True))
    ra = a["ann_c_synthetic_receipt"]
    rb = b["ann_c_synthetic_receipt"]
    assert a["annual_rows"] == base["annual_rows"] and a["kpis"] == base["kpis"]
    assert sum(len(x["claims"]) for x in ra["producer_receipts"]) == 15
    assert (
        ra["pre_levy_capex_usd"] == 120000000 and rb["pre_levy_capex_usd"] == 120048200
    )
    assert b["debt_result"]["debt_total"] - a["debt_result"][
        "debt_total"
    ] == pytest.approx(36150)
    assert b["kpis"]["project_npv"] < a["kpis"]["project_npv"]
    assert cfg == before and ra["finance_eligible"] is False


def test_actual_joint_bess_lifecycle_gateway(cfg):
    wind = evaluate(cfg, request(cfg))
    r = evaluate(cfg, request(cfg, with_bess=True))
    receipt = r["ann_c_synthetic_receipt"]
    rows = r["annual_rows"]
    assert receipt["pre_levy_capex_usd"] == 121960000
    assert receipt["annual_opex_usd"] == 10132000
    assert len(receipt["producer_receipts"]) == 8
    assert r["debt_result"]["debt_total"] - wind["debt_result"][
        "debt_total"
    ] == pytest.approx(1470000)
    assert rows[0]["generation_revenue_lkr"] == pytest.approx(
        wind["annual_rows"][0]["generation_revenue_lkr"]
    )
    assert rows[0]["bess_revenue_lkr"] == pytest.approx(120000000)
    assert rows[2]["bess_augmentation_capex_lkr"] == pytest.approx(
        500000 * rows[2]["fx_rate"]
    )
    assert rows[4]["bess_augmentation_capex_lkr"] == pytest.approx(
        1600000 * rows[4]["fx_rate"]
    )
    assert sum(x["bess_augmentation_capex_lkr"] > 0 for x in rows) == 2
    assert all(x["bess_revenue_lkr"] == 0 for x in rows[15:])
    assert receipt["finance_eligible"] is False


@pytest.mark.parametrize(
    "kind", ["hash", "budget", "wrong_package", "wrong_owner", "wrong_fx"]
)
def test_bad_multi_inputs_refused(cfg, kind):
    r = request(cfg, with_bess=kind in ("wrong_owner", "wrong_fx"))
    if kind == "hash":
        r = replace(r, base_config_sha256="0" * 64)
    elif kind == "budget":
        r = replace(r, replaced_capex_usd=(0, 9000, 45640, 19200, 392000))
    elif kind == "wrong_package":
        r = replace(r, civil=r.tower)
    elif kind == "wrong_owner":
        b = r.bess
        lifecycle_input = b.lifecycle.inputs
        lifecycle_input = life.bind(
            replace(lifecycle_input.plan, owner_a_bps=3333), lifecycle_input.schedule
        )
        r = replace(r, bess=replace(b, lifecycle=life.request(lifecycle_input)))
    else:
        b = r.bess
        lifecycle_input = b.lifecycle.inputs
        lifecycle_input = life.bind(
            lifecycle_input.plan,
            replace(
                lifecycle_input.schedule,
                annual_fx_lkr_per_usd=(
                    Decimal(300),
                    *lifecycle_input.schedule.annual_fx_lkr_per_usd[1:],
                ),
            ),
        )
        r = replace(r, bess=replace(b, lifecycle=life.request(lifecycle_input)))
    with pytest.raises((ValueError, PipelineValidationError)):
        prepare_synthetic_ann_config(cfg, r)


def test_wind_service_fx_mismatch_refused(cfg):
    r = request(cfg, with_bess=True)
    ws = r.bess.service
    ws_inputs = sf.bind(
        replace(
            ws.inputs.plan,
            package=8,
            asset_id="wind-fixture",
            owners=("owner-a",),
            owner_a_bps=10000,
        ),
        replace(
            ws.inputs.schedule,
            package=8,
            asset_id="wind-fixture",
            fx_lkr_per_usd=Decimal("600"),
        ),
    )
    bad = replace(
        r,
        wind_service=sf.request(ws_inputs),
        replaced_wind_opex_usd=132_000,
    )
    with pytest.raises(ValueError, match="wind service FX mismatch"):
        prepare_synthetic_ann_config(cfg, bad)


def test_capex_package_fx_mismatch_refused(cfg):
    r = request(cfg)
    bad_tower = replace(
        r,
        tower=replace(
            r.tower,
            inputs=replace(
                r.tower.inputs,
                fx=replace(r.tower.inputs.fx, lkr_per_usd=Decimal("600")),
            ),
        ),
    )
    with pytest.raises(ValueError, match="tower FX mismatch"):
        prepare_synthetic_ann_config(cfg, bad_tower)
    bad_civil = replace(
        r,
        civil=cf.request(
            cf.pin(
                r.civil.inputs.plan,
                r.civil.inputs.geometry,
                replace(r.civil.inputs.rates, lkr_per_usd=Decimal("600")),
            )
        ),
    )
    with pytest.raises(ValueError, match="civil FX mismatch"):
        prepare_synthetic_ann_config(cfg, bad_civil)
