"""Tests for the FastAPI /run-pipeline endpoint (api.pipeline_api).

These call the endpoint FUNCTION directly (run_pipeline(RunPipelineRequest(...))) rather
than going through Starlette's TestClient, which would require httpx2 (not a project dep)
— so they run anywhere the finance suite runs. The HTTP wiring itself (router mounted on
the app, live 200) is verified manually; this locks the request/response contract and the
serialisation of KPIs + sculpted debt + AEP.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from api.pipeline_api import RunPipelineRequest, run_pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = str(REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml")
HYBRID = str(REPO_ROOT / "scenarios" / "dutchbay_hybrid_windsolar_2025Q4.yaml")


def test_run_pipeline_returns_full_report() -> None:
    resp = run_pipeline(RunPipelineRequest(config_path=LENDER))

    # KPIs reproduce the canonical lender case after the #738 import-levy re-baseline
    # (PRUDENT posture: PAL+SSCL duties on the imported capex share capitalized, capex
    # VAT relieved, 18% opex VAT; revenue-SSCL statutory exemption reversed):
    # F5-01 COD-aligned operating FX: honest negative economics at the flat-LKR tariff.
    assert resp.kpis.project_irr == pytest.approx(-0.0058, abs=0.005)
    # #1397 re-baseline: debt is sized on levered-tax CFADS, so the facility grows
    # and absorbs most of the interest shield's benefit to equity (-0.0785 -> -0.0999).
    # #1396 part B: the balloon is refinanced, not cash-swept, and equity funds the
    # refinanced tranche's shortfall (-0.0999 -> -0.3054). #1504: the post-maturity senior
    # fee follows the refinanced balance actually outstanding (-0.3054 -> -0.2644).
    # #1505: the refinanced tranche's interest is deducted in the levered tax pass
    # (-0.2644 -> -0.2301). #1577 (14 turbines): -0.2337. #1845: the lender case sizes to
    # the annual covenant DSCR, a smaller facility with a smaller balloon (-0.2337 ->
    # -0.0776).
    assert resp.kpis.equity_irr == pytest.approx(-0.08324, abs=0.005)
    assert resp.kpis.project_npv_usd is not None
    # The headline is the fold-corrected year-1 minimum (#790); the extra gearing
    # #1397 supports pushes that fold under the 1.30 per-period sculpt target. #1845 sizes
    # the lender case to the annual covenant, so the fold holds 1.30.
    assert resp.kpis.min_dscr == pytest.approx(1.30, abs=0.02)

    # AEP (bankable, from the committed summary; post 2% P50 over-prediction haircut).
    # #1577: 14 turbines (464.3 / 404.4 for 15).
    assert resp.aep.net_p50_gwh == pytest.approx(417.1, abs=0.5)
    assert resp.aep.net_p90_gwh == pytest.approx(363.2, abs=1.0)
    assert resp.aep.capacity_factor == pytest.approx(0.324, abs=0.005)

    # Sculpted debt: DSCR-bound, three tranches, a per-period schedule. #738 grosses
    # the financed capex to ~$167.86M; F5-01's COD-aligned operating path plus #1397's
    # levered-tax coverage basis make the fee+levy-inclusive sculpt solve ~0.3775
    # gearing (debt ~$63.37M; was 0.355 / ~$59.59M on the pre-tax basis). #1577's 14
    # turbines shrink the financed capex to ~$159.12M and the sculpt to ~0.37 (~$58.87M).
    # #1845's annual-covenant sizing binds the year-1 fold too: ~0.3475 (~$55.29M).
    assert resp.debt.debt_total_usd == pytest.approx(52.91e6, rel=0.02)
    assert resp.debt.gearing == pytest.approx(0.3325, abs=0.01)
    assert resp.debt.binding_constraint == "P50"
    # Default P50-only solve (bind_downside unset): the P90 sizing-detail fields stay
    # absent (None) so the lender pack renders no P90 rows for this case (#613).
    assert resp.debt.binding_production_case == "P50"
    assert resp.debt.solved_gearing_p90 is None
    assert resp.debt.target_dscr_p90 is None
    assert set(resp.debt.tranches) == {"lkr", "usd", "dfi"}
    assert resp.debt.tranches["usd"].principal_usd > 0
    assert len(resp.debt.schedule) > 15  # full project timeline
    assert all(row.year >= 1 for row in resp.debt.schedule)


def test_debt_block_surfaces_p90_sizing_detail_when_bind_downside() -> None:
    """A bind_downside scenario serialises the P90 sizing detail into DebtBlock (#613).

    The committed hybrid case opts into Financing_Terms.bind_downside, so the lender pack
    surfaces both gearing solves (P50 vs P90), the resolved P90 DSCR target, and the real
    downside CFADS ratio + its source — all pure serialisation from debt_result['dual_dscr'].
    """
    resp = run_pipeline(RunPipelineRequest(config_path=HYBRID))
    d = resp.debt
    # P90 binds this deal (the downside deleverages below the P50 solve).
    assert d.binding_production_case == "P90"
    assert d.solved_gearing_p50 is not None and d.solved_gearing_p90 is not None
    assert d.solved_gearing_p90 < d.solved_gearing_p50
    # The resized gearing tracks the binding (P90) solve.
    assert d.gearing == pytest.approx(d.solved_gearing_p90, abs=1e-6)
    # P90 detail is present and sourced from the real bankable P90/P50 AEP ratio.
    assert d.target_dscr_p90 is not None
    assert d.downside_source == "p90_aep"
    assert d.downside_ratio == pytest.approx(
        443.9 / 507.0, abs=0.005
    )  # #1577 (471.0 / 538.1)


def test_overrides_change_economics() -> None:
    """Dotted-key overrides flow into the run — a lower tariff lowers the IRR."""
    base = run_pipeline(RunPipelineRequest(config_path=LENDER))
    cut = run_pipeline(
        RunPipelineRequest(config_path=LENDER, overrides={"tariff.lkr_per_kwh": 16.69})
    )
    assert cut.kpis.project_irr is not None and base.kpis.project_irr is not None
    assert cut.kpis.project_irr < base.kpis.project_irr  # 5c/kWh is worse than 6.1c


def test_inline_config_runs() -> None:
    """A full inline config (no path) runs the same engine."""
    from analytics.scenario_loader import load_scenario_config

    cfg = dict(load_scenario_config(LENDER))
    resp = run_pipeline(RunPipelineRequest(config=cfg))
    assert resp.kpis.project_irr == pytest.approx(-0.0058, abs=0.005)  # F5-01 canon
    assert resp.config_path is None


def test_requires_exactly_one_source() -> None:
    with pytest.raises(ValidationError):
        RunPipelineRequest()  # neither
    with pytest.raises(ValidationError):
        RunPipelineRequest(config_path=LENDER, config={"x": 1})  # both


def test_bad_config_path_raises_http_400() -> None:
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config_path="scenarios/does_not_exist.yaml"))
    assert exc.value.status_code == 400


@pytest.mark.parametrize("mode", ["off", "OFF", "lenient", "", None, False, ["strict"]])
def test_validation_mode_refuses_anything_but_strict(mode: object) -> None:
    """A caller cannot switch scenario validation off, and is told so (#2680)."""
    with pytest.raises(ValidationError, match="validation_mode must be 'strict'"):
        RunPipelineRequest.model_validate(
            {"config_path": LENDER, "validation_mode": mode}
        )


def test_validation_mode_schema_offers_only_strict() -> None:
    schema = RunPipelineRequest.model_json_schema()
    field = schema["properties"]["validation_mode"]
    assert field["const"] == "strict"
    assert field["default"] == "strict"


def test_naming_strict_gives_the_same_result_as_leaving_it_out() -> None:
    default = run_pipeline(RunPipelineRequest(config_path=LENDER))
    named = run_pipeline(
        RunPipelineRequest(config_path=LENDER, validation_mode="strict")
    )
    assert named.kpis == default.kpis
    assert named.debt == default.debt
    assert named.validation_mode == default.validation_mode == "strict"


def test_scenario_without_fx_depreciation_is_refused() -> None:
    """With validation off this scenario ran, at 0% LKR depreciation: project IRR 6.2%
    instead of -0.6%. No request can now reach that result (#2680)."""
    import yaml

    cfg = yaml.safe_load(Path(LENDER).read_text(encoding="utf-8"))
    del cfg["fx"]["annual_depr"]
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config=cfg))
    assert exc.value.status_code == 422
    assert "annual_depr" in str(exc.value.detail)  # the caller is told what to correct


def test_inline_config_with_divergent_fx_spot_rejected() -> None:
    """An inline/API config that bypasses load_scenario_config still gets the FX spot
    cross-assert (round-2 gap): divergent fx.rates/start/pinned -> 422, not a
    self-inconsistent lender pack. (MC/sensitivity perturbations go straight to
    run_v14_pipeline and are intentionally NOT cross-asserted.)"""
    import yaml
    from fastapi import HTTPException

    cfg = yaml.safe_load(Path(LENDER).read_text())
    cfg["fx"]["rates"]["lkr_per_usd"] = 250.0  # diverge from start_lkr_per_usd
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config=cfg))
    assert exc.value.status_code == 422
    assert "inconsistent LKR/USD spot" in str(exc.value.detail)


def test_single_fx_spot_override_fans_out_to_all_pinned_keys() -> None:
    """The documented single-lever fx.start_lkr_per_usd override is fanned out to
    fx.rates.lkr_per_usd and fx.source.pinned_rate, so it stays self-consistent and runs
    (it previously tripped the spot cross-assert -> 422). Round-3 fix."""
    resp = run_pipeline(
        RunPipelineRequest(
            config_path=LENDER, overrides={"fx.start_lkr_per_usd": 360.0}
        )
    )
    assert resp.scenario_name  # ran to completion, no 422


def test_debt_schedule_dscr_aligns_with_outstanding_and_avg_dscr_nonnull() -> None:
    """Round-4: the debt schedule must align DSCR with debt_outstanding/service (use the
    full-timeline raw_dscr_series, not the compacted operating-only series) and avg_dscr must
    be derived (was structurally null — read a nonexistent dscr_mean key)."""
    resp = run_pipeline(RunPipelineRequest(config_path=LENDER))
    assert resp.debt.avg_dscr is not None and resp.debt.avg_dscr > 1.0
    # construction-period rows (no debt service yet) carry DSCR None — proving the per-row
    # DSCR shares the full timeline with outstanding/service (not the compacted operating
    # series, which would have put an operating DSCR on construction row 1).
    con = [r for r in resp.debt.schedule if (r.debt_service_usd or 0) == 0.0]
    assert con and all(r.dscr is None for r in con)
    op = [r for r in resp.debt.schedule if (r.debt_service_usd or 0) > 0]
    assert op and all(r.dscr is not None for r in op)


def test_contradictory_fx_spot_override_is_rejected_not_silently_collapsed() -> None:
    """Round-4: two FX-spot keys overridden to DIFFERENT values must NOT be silently
    collapsed to one — the contradiction reaches _assert_fx_spot_consistency -> 422."""
    import yaml
    from fastapi import HTTPException

    cfg = yaml.safe_load(Path(LENDER).read_text())
    with pytest.raises(HTTPException) as exc:
        run_pipeline(
            RunPipelineRequest(
                config=cfg,
                overrides={
                    "fx.rates.lkr_per_usd": 350.0,
                    "fx.source.pinned_rate": 400.0,
                },
            )
        )
    assert exc.value.status_code == 422


def test_unexpected_engine_error_is_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected (non-authored) engine error must not echo its raw message: it can
    embed internal paths/config. Only the exception class + a generic 'see the server
    logs' pointer is returned (mirrors the async job runner scrub)."""
    import api.pipeline_api as papi

    def _boom(*_a: object, **_k: object) -> dict:
        raise RuntimeError("/abs/secret/path/leak.yaml blew up (secret=hunter2)")

    monkeypatch.setattr(papi, "run_v14_pipeline", _boom)
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config_path=LENDER))
    assert exc.value.status_code == 422
    detail = str(exc.value.detail)
    assert "RuntimeError" in detail
    assert "see the server logs" in detail
    assert "secret" not in detail and "/abs/secret" not in detail


def test_authored_validation_error_is_surfaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deliberately-authored ValueError from the validators keeps its actionable
    message (it does not leak internals); only unexpected errors are scrubbed."""
    import api.pipeline_api as papi

    def _boom(*_a: object, **_k: object) -> None:
        raise ValueError("capacity_factor 0.5 diverges from bankable AEP by >2%")

    monkeypatch.setattr(papi, "reconcile_capacity_factor_with_bankable_aep", _boom)
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config_path=LENDER))
    assert exc.value.status_code == 422
    assert "diverges from bankable AEP" in str(exc.value.detail)


def _construction_only_scenarios() -> dict[str, dict]:
    committed = REPO_ROOT / "scenarios" / "kolonnawa_epc_100mw.yaml"
    return {
        "committed": yaml.safe_load(committed.read_text(encoding="utf-8")),
        "second": {
            "scenario_kind": "epc_only",
            "epc": {
                "contract_value_usd": 2_000_000,
                "cost": {"equipment_usd": 850_000},
                "construction_months": 15,
                "payment_schedule": [{"month": 0, "pct": 1.0}],
            },
        },
    }


@pytest.mark.parametrize("name", ["committed", "second"])
@pytest.mark.parametrize("overrides", [None, {"fx.start_lkr_per_usd": 350.0}])
def test_a_construction_only_scenario_gets_its_reason(
    name: str, overrides: dict | None
) -> None:
    """#2698: the client is told the kind, also when it sends an override."""
    with pytest.raises(HTTPException) as exc:
        run_pipeline(
            RunPipelineRequest(
                config=_construction_only_scenarios()[name], overrides=overrides
            )
        )
    assert exc.value.status_code == 422
    assert "construction-only scenario" in str(exc.value.detail)
    assert "server logs" not in str(exc.value.detail)


def test_the_committed_construction_only_file_gets_its_reason() -> None:
    path = str(REPO_ROOT / "scenarios" / "kolonnawa_epc_100mw.yaml")
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config_path=path))
    assert "construction-only scenario" in str(exc.value.detail)


@pytest.mark.parametrize("name", ["committed", "second"])
def test_a_contradictory_kind_gets_its_reason(name: str) -> None:
    config = {**_construction_only_scenarios()[name], "project": {}}
    with pytest.raises(HTTPException) as exc:
        run_pipeline(RunPipelineRequest(config=config))
    assert exc.value.status_code == 422
    assert "operating block(s) ['project']" in str(exc.value.detail)
