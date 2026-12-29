"""Tests for standalone read-only FX report and receipt emitter (#2632)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, cast

import pytest
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.emit_selection import (
    STATUS_NOT_RUN,
    STATUS_RUN,
    plan_emitters,
    validate_emitter_config_placement,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.fx.fx_history import FXHistorySeries
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from app.reports.fx_report_emit import (
    CANONICAL_NUMERAIRE,
    DEFAULT_FX_RECEIPT_NAME,
    DEFAULT_FX_REPORT_NAME,
    FX_RECEIPT_SCHEMA_ID,
    FX_REPORT_SCHEMA_ID,
    CalibratedRegimeSummary,
    CurrencyExposureRow,
    FXReportEmitError,
    FXReportPayload,
    FXReportReceipt,
    build_fx_report,
    emit_fx_report_from_pipeline,
    verify_fx_report,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
BLUE_WHALE_SCENARIO = REPO_ROOT / "scenarios" / "blue_whale_wind_lot5b_2026.yaml"


def _canon_sha(mapping: dict[str, Any]) -> str:
    raw = json.dumps(
        mapping, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _manifest(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "config_sha256": config_sha256(cfg),
        "engine_version": "15.39.0",
        "git_sha": "a" * 40,
        "generated_at": "2026-12-20T00:00:00Z",
        "manifest_schema_version": "1.0",
        "validation_mode": "strict",
        "seed": None,
    }


def _synthetic_history() -> FXHistorySeries:
    dates = (
        "2023-01-02",
        "2023-01-09",
        "2023-01-16",
        "2023-01-23",
        "2023-01-30",
        "2023-02-06",
    )
    rates = (334.0, 336.0, 335.0, 338.0, 340.0, 342.0)
    return FXHistorySeries(
        provider="BIS",
        frequency="daily",
        unit="LKR per 1 USD",
        dates=dates,
        rates=rates,
        fetched_as_of="2026-06-27",
        source_endpoint="offline://synthetic",
    )


def test_closed_form_exposure_hhi_curve_and_zero_network_reexecution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spot = 334.0
    annual_depr = 0.04
    cfg: dict[str, Any] = {
        "ppa": {"primary_currency": "LKR"},
        "fx": {
            "start_lkr_per_usd": spot,
            "annual_depr": annual_depr,
            "strategy": "blended",
            "reporting_currency": "USD",
            "hedging_coverage_pct": 20.0,
            "fx_match_ratio": 40.0,
            "uncertainty_pct": 0.10,
        },
        "capex": {"currency_shares": {"USD": 0.6, "LKR": 0.3, "CNY": 0.1}},
        "opex": {
            "currency_split": {
                "components": [
                    {"usd_per_year": 300_000.0, "usd_share": 0.5},
                    {"usd_per_year": 100_000.0, "usd_share": 0.0},
                ]
            }
        },
    }
    rev_lkr = 334_000_000.0  # 1,000,000 USD equiv at 334.0
    rev_usd = 250_000.0
    debt_result = {
        "principal_by_tranche": {
            "lkr": 40_000_000.0,
            "usd": 30_000_000.0,
            "dfi": 20_000_000.0,
            "cny": 10_000_000.0,
        }
    }
    annual_rows = [
        {"year": 0, "revenue_lkr": rev_lkr, "revenue_usd": rev_usd, "fx_rate": spot},
        {
            "year": 1,
            "revenue_lkr": rev_lkr,
            "revenue_usd": rev_usd,
            "fx_rate": spot * (1.0 + annual_depr),
        },
        {
            "year": 2,
            "revenue_lkr": rev_lkr,
            "revenue_usd": rev_usd,
            "fx_rate": spot * (1.0 + annual_depr) ** 2,
        },
    ]
    run_result: dict[str, Any] = {
        "run_manifest": _manifest(cfg),
        "debt_result": debt_result,
        "annual_rows": annual_rows,
    }

    # Prove zero network and zero finance re-execution.
    import analytics.evaluation_v14 as eval_mod
    import analytics.pipeline_v14_enhanced as pipe_mod

    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("forbidden network or finance re-execution")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid)
    monkeypatch.setattr(pipe_mod, "run_v14_pipeline", _forbid)
    monkeypatch.setattr(eval_mod, "evaluate_with_overrides", _forbid)

    out_path = tmp_path / DEFAULT_FX_REPORT_NAME
    rep_p, rec_p, report, receipt = emit_fx_report_from_pipeline(
        run_result, cfg, out_path, history_series=_synthetic_history()
    )
    assert rep_p == out_path
    assert rec_p == tmp_path / DEFAULT_FX_RECEIPT_NAME
    assert rep_p.is_file() and rec_p.is_file()

    # Cross-verify persisted JSON and independent hand-derived oracles.
    rep_json = json.loads(rep_p.read_text(encoding="utf-8"))
    rec_json = json.loads(rec_p.read_text(encoding="utf-8"))
    assert verify_fx_report(rep_json, rec_json) == report
    assert report.schema_id == FX_REPORT_SCHEMA_ID
    assert receipt.schema_id == FX_RECEIPT_SCHEMA_ID
    assert report.numeraire_currency == CANONICAL_NUMERAIRE
    assert report.reporting_currency == "USD"
    assert report.hold_union == HOLD_UNION
    assert report.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert (
        report.f5_02_native_tranche_terms_admitted is False
        and report.release_authorized is False
        and receipt.f5_02_native_tranche_terms_admitted is False
        and receipt.release_authorized is False
    )

    by_ccy = {r.currency_code: r for r in report.currency_exposures}
    assert list(by_ccy) == ["CNY", "LKR", "USD"]
    # Debt shares: CNY 10%, LKR 40%, USD 50% (usd 30M + dfi 20M).
    assert by_ccy["CNY"].debt_share_pct == pytest.approx(10.0)
    assert by_ccy["LKR"].debt_share_pct == pytest.approx(40.0)
    assert by_ccy["USD"].debt_share_pct == pytest.approx(50.0)
    # Revenue shares: LKR 1.0M / 1.25M = 80%, USD 0.25M / 1.25M = 20%.
    assert by_ccy["LKR"].revenue_share_pct == pytest.approx(80.0)
    assert by_ccy["USD"].revenue_share_pct == pytest.approx(20.0)
    assert by_ccy["LKR"].year1_revenue_usd_equiv == pytest.approx(1_000_000.0)
    assert by_ccy["LKR"].net_mismatch_usd == pytest.approx(1_000_000.0 - 40_000_000.0)
    assert by_ccy["USD"].net_mismatch_usd == pytest.approx(250_000.0 - 50_000_000.0)
    # OPEX shares: USD 150k / 400k = 37.5%, LKR 250k / 400k = 62.5%.
    assert by_ccy["USD"].opex_share_pct == pytest.approx(37.5)
    assert by_ccy["LKR"].opex_share_pct == pytest.approx(62.5)
    # CAPEX shares: USD 60%, LKR 30%, CNY 10%.
    assert by_ccy["USD"].capex_share_pct == pytest.approx(60.0)
    assert by_ccy["LKR"].capex_share_pct == pytest.approx(30.0)
    assert by_ccy["CNY"].capex_share_pct == pytest.approx(10.0)
    # Share-sum conservation across every category.
    for field in (
        "capex_share_pct",
        "opex_share_pct",
        "revenue_share_pct",
        "debt_share_pct",
    ):
        assert sum(
            getattr(r, field) for r in report.currency_exposures
        ) == pytest.approx(100.0)
    # HHI = 0.4^2 + 0.5^2 + 0.1^2 = 0.42; VaR = (60M * 0.8) * 0.10 = 4.8M, CVaR = 7.2M.
    assert report.debt_concentration_hhi == pytest.approx(0.42)
    assert report.var_95_usd_million == pytest.approx(4.8)
    assert report.cvar_95_usd_million == pytest.approx(7.2)
    # Geometric curve check.
    assert list(report.fx_curve_years) == [0, 1, 2]
    assert list(report.fx_curve_lkr_per_usd) == pytest.approx(
        [spot, spot * (1.0 + annual_depr), spot * (1.0 + annual_depr) ** 2]
    )
    # Independent digest checks.
    assert report.report_sha256 == _canon_sha(
        {k: v for k, v in rep_json.items() if k != "report_sha256"}
    )
    assert receipt.receipt_sha256 == _canon_sha(
        {k: v for k, v in rec_json.items() if k != "receipt_sha256"}
    )
    assert report.calibrated_regime_summary.n_observations == 6
    assert report.calibrated_regime_summary.provider == "BIS"


def test_real_scenario_dict_proxy_and_offline_pinned_history(tmp_path: Path) -> None:
    bw_res = cast(
        dict[str, Any],
        evaluate_with_overrides(BLUE_WHALE_SCENARIO, return_full_result=True),
    )
    eff_cfg = bw_res["scenario_result"]["config"]
    out_file = tmp_path / "bw_fx.out"
    rep_p, rec_p, report, receipt = emit_fx_report_from_pipeline(
        bw_res, BLUE_WHALE_SCENARIO, out_file
    )
    assert rec_p == tmp_path / "bw_fx.out.receipt.json"
    assert rep_p.is_file() and rec_p.is_file()
    verify_fx_report(report, receipt)
    assert report.calibrated_regime_summary.provider == "BIS"
    assert report.calibrated_regime_summary.n_observations >= 100
    assert report.debt_concentration_hhi >= 0.0

    # MappingProxyType / DictConfig + capex/opex usd_share fallbacks + empty rows.
    cfg_split: dict[str, Any] = {
        "capex": {"currency_split": {"usd_share": 0.7}},
        "opex": {"currency_split": {"usd_share": 0.25}},
    }
    res_split = MappingProxyType(
        {"run_manifest": MappingProxyType(_manifest(cfg_split))}
    )
    rep_split, rec_split = build_fx_report(
        res_split,
        OmegaConf.create(cfg_split),
        history_series=_synthetic_history(),
    )
    verify_fx_report(rep_split, rec_split)
    by_ccy = {r.currency_code: r for r in rep_split.currency_exposures}
    assert by_ccy["USD"].capex_share_pct == pytest.approx(70.0)
    assert by_ccy["LKR"].capex_share_pct == pytest.approx(30.0)
    assert by_ccy["USD"].opex_share_pct == pytest.approx(25.0)
    assert by_ccy["LKR"].opex_share_pct == pytest.approx(75.0)
    assert rep_split.fx_curve_years == ()
    assert rep_split.fx_curve_lkr_per_usd == ()

    # Path-loader & mapping branches when result omits scenario_result.
    no_scen = {k: v for k, v in bw_res.items() if k != "scenario_result"}
    emit_fx_report_from_pipeline(no_scen, eff_cfg, tmp_path / "loaded_from_map.json")
    import yaml

    from analytics.scenario_loader import load_scenario_config

    tmp_scen = tmp_path / "tmp_scen.yaml"
    tmp_scen.write_text(yaml.safe_dump(cfg_split), encoding="utf-8")
    loaded_tmp_cfg = load_scenario_config(str(tmp_scen))
    emit_fx_report_from_pipeline(
        {"run_manifest": _manifest(loaded_tmp_cfg)},
        tmp_scen,
        tmp_path / "loaded_from_yaml.json",
        history_series=_synthetic_history(),
    )


def test_numeraire_tamper_schema_and_io_hostile_controls(tmp_path: Path) -> None:
    cfg: dict[str, Any] = {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}
    manifest = _manifest(cfg)
    hist = _synthetic_history()
    base_rep, base_rec = build_fx_report(
        {"run_manifest": manifest}, cfg, history_series=hist
    )
    rep_map = base_rep.model_dump(mode="json")
    rec_map = base_rec.model_dump(mode="json")

    # Numéraire violation on builder fails closed.
    bad_num_cfg = {**cfg, "ppa": {"primary_currency": "USD"}}
    with pytest.raises(FXReportEmitError, match="primary_currency"):
        build_fx_report(
            {"run_manifest": _manifest(bad_num_cfg)}, bad_num_cfg, history_series=hist
        )

    # Tamper controls on report & receipt.
    rep_tamper_cases: tuple[tuple[str, Callable[[dict[str, Any]], Any], bool], ...] = (
        ("numeraire", lambda d: d.__setitem__("numeraire_currency", "USD"), True),
        ("hold", lambda d: d.__setitem__("hold_union", ["F-5"]), True),
        ("notice", lambda d: d.__setitem__("non_reliance_notice", "BAD"), True),
        (
            "tranche_flag",
            lambda d: d.__setitem__("f5_02_native_tranche_terms_admitted", True),
            True,
        ),
        ("release", lambda d: d.__setitem__("release_authorized", True), True),
        ("cvar_lt_var", lambda d: d.__setitem__("var_95_usd_million", 5.0), True),
        ("sha", lambda d: d.__setitem__("report_sha256", "0" * 64), False),
        ("bad_iso", lambda d: d.__setitem__("reporting_currency", "usd"), True),
        ("bad_curve", lambda d: d.__setitem__("fx_curve_lkr_per_usd", [-1.0]), True),
        ("curve_len", lambda d: d.__setitem__("fx_curve_years", [0]), True),
        ("bad_hhi", lambda d: d.__setitem__("debt_concentration_hhi", 1.5), True),
        ("empty_exp", lambda d: d.__setitem__("currency_exposures", []), True),
        (
            "dup_ccy",
            lambda d: d.__setitem__(
                "currency_exposures",
                [d["currency_exposures"][0], copy.deepcopy(d["currency_exposures"][0])],
            ),
            True,
        ),
        (
            "unsorted_ccy",
            lambda d: d.__setitem__(
                "currency_exposures", list(reversed(d["currency_exposures"]))
            ),
            True,
        ),
        (
            "bad_share_sum",
            lambda d: d["currency_exposures"][0].__setitem__("capex_share_pct", 50.0),
            True,
        ),
        ("extra", lambda d: d.__setitem__("extra", 1), False),
        ("blank_eng", lambda d: d.__setitem__("engine_version", "  "), True),
        ("bad_hex", lambda d: d.__setitem__("config_sha256", "xyz"), True),
        ("neg_hedge", lambda d: d.__setitem__("hedging_coverage_pct", -1.0), True),
        ("over_match", lambda d: d.__setitem__("fx_match_ratio_pct", 101.0), True),
        ("bad_spot", lambda d: d.__setitem__("start_spot_lkr_per_usd", 0.0), True),
    )
    for label, mutate, recompute in rep_tamper_cases:
        tampered = copy.deepcopy(rep_map)
        mutate(tampered)
        if recompute:
            tampered["report_sha256"] = _canon_sha(
                {k: v for k, v in tampered.items() if k != "report_sha256"}
            )
        with pytest.raises(FXReportEmitError):
            verify_fx_report(tampered)
        assert label

    for label, mutate, recompute in (
        ("hold", lambda d: d.__setitem__("hold_union", ["F-5"]), True),
        ("notice", lambda d: d.__setitem__("non_reliance_notice", "BAD"), True),
        (
            "tranche",
            lambda d: d.__setitem__("f5_02_native_tranche_terms_admitted", True),
            True,
        ),
        ("release", lambda d: d.__setitem__("release_authorized", True), True),
        ("bad_sha", lambda d: d.__setitem__("receipt_sha256", "0" * 64), False),
        ("cross_sha", lambda d: d.__setitem__("report_sha256", "f" * 64), True),
    ):
        trec = copy.deepcopy(rec_map)
        mutate(trec)
        if recompute:
            trec["receipt_sha256"] = _canon_sha(
                {k: v for k, v in trec.items() if k != "receipt_sha256"}
            )
        with pytest.raises(FXReportEmitError):
            verify_fx_report(base_rep, trec)
        assert label

    with pytest.raises(FXReportEmitError, match="mapping"):
        verify_fx_report("bad")  # type: ignore[arg-type]
    with pytest.raises(FXReportEmitError, match="mapping"):
        verify_fx_report(base_rep, "bad")  # type: ignore[arg-type]

    # Direct Pydantic hostile inputs (ISO-4217, bool, NaN, bounds).
    for bad_ccy in ("usd", "US", "US1"):
        with pytest.raises(ValidationError):
            CurrencyExposureRow(
                currency_code=bad_ccy,
                capex_share_pct=0.0,
                opex_share_pct=0.0,
                revenue_share_pct=0.0,
                debt_share_pct=0.0,
                debt_principal_usd_equiv=0.0,
                year1_revenue_usd_equiv=0.0,
                net_mismatch_usd=0.0,
            )
    with pytest.raises(ValidationError):
        CurrencyExposureRow(
            currency_code="USD",
            capex_share_pct=True,
            opex_share_pct=0.0,
            revenue_share_pct=0.0,
            debt_share_pct=0.0,
            debt_principal_usd_equiv=0.0,
            year1_revenue_usd_equiv=0.0,
            net_mismatch_usd=0.0,
        )
    with pytest.raises(ValidationError):
        CurrencyExposureRow(
            currency_code="USD",
            capex_share_pct=float("nan"),
            opex_share_pct=0.0,
            revenue_share_pct=0.0,
            debt_share_pct=0.0,
            debt_principal_usd_equiv=0.0,
            year1_revenue_usd_equiv=0.0,
            net_mismatch_usd=0.0,
        )
    with pytest.raises(ValidationError):
        CurrencyExposureRow(
            currency_code="USD",
            capex_share_pct=105.0,
            opex_share_pct=0.0,
            revenue_share_pct=0.0,
            debt_share_pct=0.0,
            debt_principal_usd_equiv=0.0,
            year1_revenue_usd_equiv=0.0,
            net_mismatch_usd=0.0,
        )
    with pytest.raises(ValidationError):
        CurrencyExposureRow(
            currency_code="USD",
            capex_share_pct=0.0,
            opex_share_pct=0.0,
            revenue_share_pct=0.0,
            debt_share_pct=0.0,
            debt_principal_usd_equiv=-1.0,
            year1_revenue_usd_equiv=0.0,
            net_mismatch_usd=0.0,
        )
    with pytest.raises(ValidationError):
        CalibratedRegimeSummary(
            pinned_spot_lkr_per_usd=0.0,
            provider="BIS",
            frequency="weekly",
            n_observations=5,
            date_range=("2023-01-01", "2023-02-01"),
            long_run_drift_annual=0.0,
            annual_depr=0.0,
            crisis_prob=0.0,
            crisis_log_shift=0.0,
            sigma_normal_1y=0.0,
            sigma_crisis_1y=0.0,
            depreciation_band_95_low=0.0,
            depreciation_band_95_high=0.0,
        )
    with pytest.raises(ValidationError):
        CalibratedRegimeSummary(
            pinned_spot_lkr_per_usd=334.0,
            provider="  ",
            frequency="weekly",
            n_observations=5,
            date_range=("2023-01-01", "2023-02-01"),
            long_run_drift_annual=0.0,
            annual_depr=0.0,
            crisis_prob=0.0,
            crisis_log_shift=0.0,
            sigma_normal_1y=0.0,
            sigma_crisis_1y=0.0,
            depreciation_band_95_low=0.0,
            depreciation_band_95_high=0.0,
        )
    with pytest.raises(ValidationError):
        FXReportPayload.model_validate({**rep_map, "fx_curve_lkr_per_usd": "not-a-seq"})
    with pytest.raises(ValidationError):
        FXReportPayload.model_validate(
            {**rep_map, "fx_curve_lkr_per_usd": [float("inf")]}
        )
    with pytest.raises(ValidationError):
        FXReportReceipt.model_validate({**rec_map, "receipt_sha256": "bad"})

    # Builder fail-closed cases.
    for bad_res, bad_cfg in (
        ("bad", cfg),
        ({"run_manifest": manifest}, "bad"),
        ({}, cfg),
        ({"run_manifest": {"config_sha256": "0" * 64}}, cfg),
        ({"run_manifest": {**manifest, "config_sha256": "0" * 64}}, cfg),
        ({"run_manifest": {**manifest, "seed": float("nan")}}, cfg),
        (
            {
                "run_manifest": _manifest(
                    {"capex": {"currency_shares": {"USD": -0.5, "LKR": 1.5}}}
                )
            },
            {"capex": {"currency_shares": {"USD": -0.5, "LKR": 1.5}}},
        ),
        (
            {
                "run_manifest": _manifest(
                    {"capex": {"currency_split": {"usd_share": 2.0}}}
                )
            },
            {"capex": {"currency_split": {"usd_share": 2.0}}},
        ),
        (
            {
                "run_manifest": _manifest(
                    {
                        "opex": {
                            "currency_split": {
                                "components": [{"usd_per_year": -1.0, "usd_share": 0.5}]
                            }
                        }
                    }
                )
            },
            {
                "opex": {
                    "currency_split": {
                        "components": [{"usd_per_year": -1.0, "usd_share": 0.5}]
                    }
                }
            },
        ),
        (
            {
                "run_manifest": _manifest(
                    {"opex": {"currency_split": {"usd_share": 1.5}}}
                )
            },
            {"opex": {"currency_split": {"usd_share": 1.5}}},
        ),
    ):
        with pytest.raises(FXReportEmitError):
            build_fx_report(
                bad_res,  # type: ignore[arg-type]
                bad_cfg,  # type: ignore[arg-type]
                history_series=hist,
            )

    # Too-short history triggers offline calibration error.
    short_hist = FXHistorySeries(
        provider="BIS",
        frequency="daily",
        unit="LKR per 1 USD",
        dates=("2023-01-02",),
        rates=(334.0,),
        fetched_as_of="2026-06-27",
        source_endpoint="offline://short",
    )
    with pytest.raises(FXReportEmitError, match="calibrate"):
        build_fx_report({"run_manifest": manifest}, cfg, history_series=short_hist)

    # Symlink / FIFO / cleanup when receipt target is a FIFO.
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")
    sym_file = tmp_path / "sym.json"
    sym_file.symlink_to(real_file)
    fifo_file = tmp_path / "out.fifo"
    os.mkfifo(fifo_file)
    for target in (sym_file, fifo_file):
        with pytest.raises(FXReportEmitError):
            emit_fx_report_from_pipeline(
                {"run_manifest": manifest}, cfg, target, history_series=hist
            )
    dangling_rep = tmp_path / "dangling.json"
    dangling_rec_fifo = tmp_path / "dangling.receipt.json"
    os.mkfifo(dangling_rec_fifo)
    with pytest.raises(FXReportEmitError):
        emit_fx_report_from_pipeline(
            {"run_manifest": manifest}, cfg, dangling_rep, history_series=hist
        )
    assert not dangling_rep.exists()

    with pytest.raises(FXReportEmitError, match="mapping"):
        emit_fx_report_from_pipeline(
            "bad",  # type: ignore[arg-type]
            cfg,
            tmp_path / "x.json",
            history_series=hist,
        )

    # Emitter selection & placement validation.
    assert (
        plan_emitters({"emit_all": True}, {})["emit_fx_report"].status == STATUS_NOT_RUN
    )
    assert (
        plan_emitters({"emit_all": True, "fx_report": {"enabled": True}}, {})[
            "emit_fx_report"
        ].status
        == STATUS_RUN
    )
    validate_emitter_config_placement(
        {"emit_all": True, "fx_report": {"enabled": False, "path": None}}, {}
    )
    for bad_run_cfg, bad_scen in (
        ({"emit_all": True}, {"fx_report": {}}),
        ({"fx_report": "bad"}, {}),
        ({"fx_report": {"bogus": 1}}, {}),
        ({"fx_report": {"enabled": "yes"}}, {}),
        ({"fx_report": {"path": "   "}}, {}),
    ):
        with pytest.raises(ValueError):
            validate_emitter_config_placement(bad_run_cfg, bad_scen)


@pytest.mark.parametrize(
    "scenario_path",
    [LENDER_SCENARIO, BLUE_WHALE_SCENARIO],
    ids=["lender", "blue_whale"],
)
def test_end_to_end_pipeline_default_off_and_opt_in_kpis_invariant(
    tmp_path: Path, scenario_path: Path
) -> None:
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    off_dir = tmp_path / "off"
    on_dir = tmp_path / "on"
    for out_dir, extra in (
        (off_dir, []),
        (on_dir, ["emit_fx_report=true"]),
    ):
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "run_full_pipeline_v14.py"),
                f"config={scenario_path}",
                f"export_dir={out_dir}",
                "emit_all=false",
                *extra,
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    assert (off_dir / "kpis.json").read_text(encoding="utf-8") == (
        on_dir / "kpis.json"
    ).read_text(encoding="utf-8")
    assert not (off_dir / DEFAULT_FX_REPORT_NAME).exists()
    assert not (off_dir / DEFAULT_FX_RECEIPT_NAME).exists()

    rep_file = on_dir / DEFAULT_FX_REPORT_NAME
    rec_file = on_dir / DEFAULT_FX_RECEIPT_NAME
    assert rep_file.is_file() and rec_file.is_file()
    report = verify_fx_report(
        json.loads(rep_file.read_text(encoding="utf-8")),
        json.loads(rec_file.read_text(encoding="utf-8")),
    )
    assert report.numeraire_currency == "LKR"
    assert report.f5_02_native_tranche_terms_admitted is False
    assert report.release_authorized is False


def test_extra_edge_branches_for_bounds_and_component_fallbacks() -> None:
    cfg: dict[str, Any] = {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}
    manifest = _manifest(cfg)
    hist = _synthetic_history()

    # CurrencyExposureRow negative revenue & CalibratedRegimeSummary validation edges.
    with pytest.raises(ValidationError):
        CurrencyExposureRow(
            currency_code="USD",
            capex_share_pct=0.0,
            opex_share_pct=0.0,
            revenue_share_pct=0.0,
            debt_share_pct=0.0,
            debt_principal_usd_equiv=0.0,
            year1_revenue_usd_equiv=-1.0,
            net_mismatch_usd=0.0,
        )
    for regime_override in (
        {"pinned_spot_lkr_per_usd": True},
        {"n_observations": 1},
        {"crisis_prob": 1.5},
        {"sigma_normal_1y": -0.1},
    ):
        kwargs: dict[str, Any] = {
            "pinned_spot_lkr_per_usd": 334.0,
            "provider": "BIS",
            "frequency": "weekly",
            "n_observations": 5,
            "date_range": ("2023-01-01", "2023-02-01"),
            "long_run_drift_annual": 0.0,
            "annual_depr": 0.0,
            "crisis_prob": 0.0,
            "crisis_log_shift": 0.0,
            "sigma_normal_1y": 0.0,
            "sigma_crisis_1y": 0.0,
            "depreciation_band_95_low": 0.0,
            "depreciation_band_95_high": 0.0,
        }
        kwargs.update(regime_override)
        with pytest.raises(ValidationError):
            CalibratedRegimeSummary(**kwargs)

    # raw_block & raw_curve provided while raw_risk is absent (triggers fallback rebuild).
    base_rep, _ = build_fx_report({"run_manifest": manifest}, cfg, history_series=hist)
    rep_partial, rec_partial = build_fx_report(
        {
            "run_manifest": manifest,
            "scenario_result": {
                "fx_block": {
                    "strategy": "blended",
                    "reporting_currency": "USD",
                    "hedging_coverage_pct": 0.0,
                    "fx_match_ratio": 0.0,
                    "volumetry": [],
                },
                "fx_curve": {
                    "years": [0],
                    "lkr_usd": [334.0],
                },
            },
        },
        cfg,
        history_series=hist,
    )
    verify_fx_report(rep_partial, rec_partial)
    assert rep_partial.fx_curve_years == (0,)
    assert base_rep.numeraire_currency == "LKR"

    # Zero-sum capex currency_shares -> 0% shares; undeclared opex split -> None (partial status).
    cfg_zero: dict[str, Any] = {
        "capex": {"currency_shares": {"USD": 0.0, "LKR": 0.0}},
    }
    rep_zero, _ = build_fx_report(
        {"run_manifest": _manifest(cfg_zero)}, cfg_zero, history_series=hist
    )
    assert rep_zero.currency_split_status == "partial"
    assert all(r.capex_share_pct == 0.0 for r in rep_zero.currency_exposures)
    assert all(r.opex_share_pct is None for r in rep_zero.currency_exposures)

    # C1-D-02: usd_per_unit_year * units support & strict fail-closed component validation.
    cfg_unit: dict[str, Any] = {
        "opex": {
            "currency_split": {
                "components": [
                    {
                        "name": "wind_om",
                        "usd_per_unit_year": 50_000.0,
                        "units": 4,
                        "usd_share": 0.75,
                    },
                    {
                        "name": "local_admin",
                        "usd_per_year": 200_000.0,
                        "usd_share": 0.0,
                    },
                ]
            }
        }
    }
    rep_unit, _ = build_fx_report(
        {"run_manifest": _manifest(cfg_unit)}, cfg_unit, history_series=hist
    )
    unit_ccy = {r.currency_code: r for r in rep_unit.currency_exposures}
    assert unit_ccy["USD"].opex_share_pct == pytest.approx(37.5)
    assert unit_ccy["LKR"].opex_share_pct == pytest.approx(62.5)

    for bad_comps in (
        [],
        "not-a-list",
        ["skip_me"],
        [{"name": "bad", "usd_per_year": 100.0, "unknown": 1, "usd_share": 0.5}],
        [{"name": " ", "usd_per_year": 100.0, "usd_share": 0.5}],
        [
            {"name": "dup", "usd_per_year": 100.0, "usd_share": 0.5},
            {"name": "dup", "usd_per_year": 100.0, "usd_share": 0.5},
        ],
        [{"usd_per_year": 100.0}],
        [{"usd_share": 0.5}],
        [
            {
                "usd_per_year": 100.0,
                "usd_per_unit_year": 10.0,
                "units": 2,
                "usd_share": 0.5,
            }
        ],
        [{"usd_per_unit_year": 10.0, "usd_share": 0.5}],
        [{"usd_per_unit_year": -10.0, "units": 2, "usd_share": 0.5}],
        [{"usd_per_year": 100.0, "usd_share": 1.5}],
        [{"usd_per_year": 0.0, "usd_share": 0.5}],
    ):
        bad_c: dict[str, Any] = {"opex": {"currency_split": {"components": bad_comps}}}
        with pytest.raises(FXReportEmitError):
            build_fx_report(
                {"run_manifest": _manifest(bad_c)}, bad_c, history_series=hist
            )

    # C1-D-01: financial-close anchor spot stays separate from construction-advanced Y1 FX.
    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    lender_eff_cfg = lender_res["scenario_result"]["config"]
    lender_rep, lender_rec = build_fx_report(
        lender_res, lender_eff_cfg, history_series=hist
    )
    verify_fx_report(lender_rep, lender_rec)
    anchor_spot = float(lender_eff_cfg["fx"]["start_lkr_per_usd"])
    y1_fx = float(lender_res["annual_rows"][0]["fx_rate"])
    assert y1_fx > anchor_spot
    assert lender_rep.start_spot_lkr_per_usd == pytest.approx(anchor_spot)
    assert (
        lender_rep.calibrated_regime_summary.pinned_spot_lkr_per_usd
        == pytest.approx(anchor_spot)
    )
    assert lender_rep.fx_curve_lkr_per_usd[0] == pytest.approx(y1_fx)
    lender_lkr = next(
        r for r in lender_rep.currency_exposures if r.currency_code == "LKR"
    )
    assert lender_lkr.year1_revenue_usd_equiv == pytest.approx(
        float(lender_res["annual_rows"][0]["revenue_lkr"]) / y1_fx
    )

    # N3/A2638-01 & N4: strict int curve years, pre-validated volumetry, band & spot parity.
    with pytest.raises(FXReportEmitError, match="strict int"):
        build_fx_report(
            {
                "run_manifest": manifest,
                "scenario_result": {
                    "fx_block": {"strategy": "blended", "volumetry": []},
                    "fx_curve": {"years": [True], "lkr_usd": [334.0]},
                    "fx_risk_profile": {
                        "var_95_usd_million": 0.0,
                        "cvar_95_usd_million": 0.0,
                        "debt_concentration_hhi": 0.5,
                    },
                },
            },
            cfg,
            history_series=hist,
        )
    for bad_vol in (
        ["bad"],
        [{"total_debt_lkr": float("nan")}],
        [{"total_debt_lkr": -1.0}],
    ):
        with pytest.raises(FXReportEmitError):
            build_fx_report(
                {
                    "run_manifest": manifest,
                    "scenario_result": {
                        "fx_block": {"strategy": "blended", "volumetry": bad_vol},
                        "fx_curve": {"years": [0], "lkr_usd": [334.0]},
                        "fx_risk_profile": {
                            "var_95_usd_million": 0.0,
                            "cvar_95_usd_million": 0.0,
                            "debt_concentration_hhi": 0.5,
                        },
                    },
                },
                cfg,
                history_series=hist,
            )
    with pytest.raises(ValidationError):
        CalibratedRegimeSummary(
            pinned_spot_lkr_per_usd=334.0,
            provider="BIS",
            frequency="weekly",
            n_observations=5,
            date_range=("2023-01-01", "2023-02-01"),
            long_run_drift_annual=0.0,
            annual_depr=0.0,
            crisis_prob=0.0,
            crisis_log_shift=0.0,
            sigma_normal_1y=0.0,
            sigma_crisis_1y=0.0,
            depreciation_band_95_low=0.10,
            depreciation_band_95_high=0.02,
        )
    mismatch_map = base_rep.model_dump(mode="json")
    mismatch_map["calibrated_regime_summary"]["pinned_spot_lkr_per_usd"] = 350.0
    mismatch_map["report_sha256"] = _canon_sha(
        {k: v for k, v in mismatch_map.items() if k != "report_sha256"}
    )
    with pytest.raises(FXReportEmitError, match="pinned_spot"):
        verify_fx_report(mismatch_map)

    # Invalid fx_curve spot / mismatched curve lengths / invalid strategy / non-dict block.
    bad_spot_cfg: dict[str, Any] = {"fx": {"curve": {"spot_lkr_usd": -1.0}}}
    with pytest.raises(FXReportEmitError):
        build_fx_report(
            {"run_manifest": _manifest(bad_spot_cfg)}, bad_spot_cfg, history_series=hist
        )
    with pytest.raises(FXReportEmitError):
        build_fx_report(
            {
                "run_manifest": manifest,
                "scenario_result": {
                    "fx_block": "not-a-dict",
                    "fx_curve": {"years": [0], "lkr_usd": [334.0]},
                    "fx_risk_profile": {
                        "var_95_usd_million": 0.0,
                        "cvar_95_usd_million": 0.0,
                        "debt_concentration_hhi": 1.0,
                    },
                },
            },
            cfg,
            history_series=hist,
        )
    with pytest.raises(FXReportEmitError, match="lengths"):
        build_fx_report(
            {
                "run_manifest": manifest,
                "scenario_result": {
                    "fx_block": {"strategy": "blended", "volumetry": []},
                    "fx_curve": {"years": [0, 1], "lkr_usd": [334.0]},
                    "fx_risk_profile": {
                        "var_95_usd_million": 0.0,
                        "cvar_95_usd_million": 0.0,
                        "debt_concentration_hhi": 1.0,
                    },
                },
            },
            cfg,
            history_series=hist,
        )
    with pytest.raises(FXReportEmitError, match="strategy"):
        build_fx_report(
            {
                "run_manifest": manifest,
                "scenario_result": {
                    "fx_block": {"strategy": "bogus", "volumetry": []},
                    "fx_curve": {"years": [0], "lkr_usd": [334.0]},
                    "fx_risk_profile": {
                        "var_95_usd_million": 0.0,
                        "cvar_95_usd_million": 0.0,
                        "debt_concentration_hhi": 1.0,
                    },
                },
            },
            cfg,
            history_series=hist,
        )


def test_opt_in_multi_currency_ledger_integration() -> None:
    hist = _synthetic_history()
    # Default-off (enabled=False) leaves multi_currency_ledger=None.
    cfg_off: dict[str, Any] = {
        "multi_currency_ledger": {"enabled": False, "periods": [1]}
    }
    rep_off, rec_off = build_fx_report(
        {"run_manifest": _manifest(cfg_off)}, cfg_off, history_series=hist
    )
    verify_fx_report(rep_off, rec_off)
    assert rep_off.multi_currency_ledger is None

    # Opt-in (enabled=True) embeds verified LKR-numeraire ledger.
    cfg_on: dict[str, Any] = {
        "multi_currency_ledger": {
            "enabled": True,
            "periods": [1],
            "fx_quotes": [
                {
                    "period": 1,
                    "quote_currency": "USD",
                    "numeraire_currency": "LKR",
                    "numeraire_per_quote": 334.0,
                }
            ],
            "currency_legs": [
                {
                    "leg_id": "rev",
                    "category": "revenue",
                    "currency_code": "LKR",
                    "native_amounts_by_period": {1: 500_000.0},
                }
            ],
        }
    }
    rep_on, rec_on = build_fx_report(
        {"run_manifest": _manifest(cfg_on)}, cfg_on, history_series=hist
    )
    verify_fx_report(rep_on, rec_on)
    assert rep_on.multi_currency_ledger is not None
    assert rep_on.multi_currency_ledger["total_revenue_numeraire"] == pytest.approx(
        500_000.0
    )

    # Tampered embedded ledger rejected even with recomputed report_sha256
    # AND directly by FXReportPayload.model_validate().
    tampered = rep_on.model_dump(mode="json")
    tampered["multi_currency_ledger"]["total_revenue_numeraire"] = 1.0
    tampered["report_sha256"] = _canon_sha(
        {k: v for k, v in tampered.items() if k != "report_sha256"}
    )
    with pytest.raises(ValidationError, match="total_revenue_numeraire"):
        FXReportPayload.model_validate(tampered)
    with pytest.raises(FXReportEmitError, match="total_revenue_numeraire"):
        verify_fx_report(tampered)

    # Reporting currency mismatch between report and embedded ledger fails closed.
    eur_mcl_cfg: dict[str, Any] = {
        "multi_currency_ledger": {
            "enabled": True,
            "reporting_currency": "EUR",
            "periods": [1],
            "fx_quotes": [
                {
                    "period": 1,
                    "quote_currency": "EUR",
                    "numeraire_currency": "LKR",
                    "numeraire_per_quote": 360.0,
                }
            ],
        }
    }
    with pytest.raises(FXReportEmitError, match="reporting_currency"):
        build_fx_report(
            {"run_manifest": _manifest(eur_mcl_cfg)}, eur_mcl_cfg, history_series=hist
        )

    # Direct FXReportPayload rejects mismatched reporting_currency on embedded ledger.
    from finance.multi_currency_ledger import evaluate_multi_currency_ledger_from_config

    bad_rep_ccy = rep_on.model_dump(mode="json")
    bad_rep_ccy["multi_currency_ledger"] = evaluate_multi_currency_ledger_from_config(
        eur_mcl_cfg["multi_currency_ledger"]
    ).model_dump(mode="json")
    with pytest.raises(ValidationError, match="reporting_currency"):
        FXReportPayload.model_validate(bad_rep_ccy)

    # Non-mapping, non-bool enabled, invalid spec, and non-LKR numeraire all fail closed.
    for bad_mcl in (
        "bad",
        {"enabled": "yes", "periods": [1]},
        {"enabled": True, "periods": []},
        {
            "enabled": True,
            "numeraire_currency": "USD",
            "allow_non_lkr_numeraire_sandbox": True,
            "periods": [1],
        },
    ):
        bad_cfg: dict[str, Any] = {"multi_currency_ledger": bad_mcl}
        with pytest.raises(FXReportEmitError):
            build_fx_report(
                {"run_manifest": _manifest(bad_cfg)}, bad_cfg, history_series=hist
            )
