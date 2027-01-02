"""Phase 4 PR-A4 adversarial regression suite for report_model, trade_finance_annexure & lender_sensitivity_section (#3061).

Covers all five verified Wave 1 findings:
  - W1-H6-B01: report_model NaN/bool KPI rows, strict balloon_covenant_breach, NaN-safe IC red flags
  - W1-H6-M06: report_model _optional_float, _parse_trend_bool, NaN interaction-grid heatmap clamp,
    and strict finite/bool checks in _build_grid_screen_summary, _build_resource_trend, _build_refinance_coverage
  - W1-H6-B02: trade_finance_annexure root-relative path containment & symlink/traversal refusal
  - W1-H6-M05: trade_finance_annexure _display NaN/Inf/bool handling, non-empty q()/trials>=1/bounds,
    and truthful automated/configured revision-table ``prepared`` attribution
  - W1-H6-M01: lender_sensitivity_section strict booleans, mapping validation, and unknown-key refusal
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pdfplumber
import pytest
import yaml

from analytics.contracts_v14 import TwoFactorInteractionGrid
from app.reports import lender_sensitivity_section as lss
from app.reports import report_model as rm
from app.reports import trade_finance_annexure as tfa
from app.reports.report_config import load_report_config

ROOT = Path(__file__).resolve().parents[2]
TF_CONFIG = ROOT / "conf" / "trade_finance_assessment_2060.yaml"
LENDER_SCENARIO = "scenarios/dutchbay_lendercase_2025Q4.yaml"


# --------------------------------------------------------------------------- #
# 1. W1-H6-B01: report_model KPI rows, verdict, and IC red-flag NaN/bool safety
# --------------------------------------------------------------------------- #


def test_w1_h6_b01_kpi_rows_refuse_bool_and_nonfinite_scalars() -> None:
    cfg = load_report_config()
    hostile_kpis: dict[str, Any] = {
        "project_irr": True,
        "min_dscr": False,
        "equity_irr": np.bool_(True),
        "project_npv": float("nan"),
        "equity_npv": float("inf"),
        "llcr": 1.45,
    }
    rows = rm._build_kpi_rows(hostile_kpis, cfg)
    by_key = {row.key: row for row in rows}
    for key in ("project_irr", "min_dscr", "equity_irr", "project_npv", "equity_npv"):
        assert by_key[key].value is None
        assert by_key[key].display == "undefined"
    assert by_key["llcr"].value == pytest.approx(1.45)
    assert by_key["llcr"].display == "1.45x"


def test_w1_h6_b01_verdict_strict_balloon_breach_refuses_string_false_flip() -> None:
    covenants = load_report_config().covenants
    base_kpis: dict[str, Any] = {
        "project_irr": 0.12,
        "discount_rate_used": 0.08,
        "equity_npv": 10_000_000.0,
        "equity_irr": 0.14,
        "min_dscr": 1.45,
        "balloon_pct": 0.20,  # <= 0.40 ceiling
    }
    # String "false" must NOT coerce via `not bool("false") -> False`!
    kpis_str_false: dict[str, Any] = {
        **base_kpis,
        "balloon_covenant_breach": "false",
    }
    v_str = rm._build_verdict(kpis_str_false, covenants)
    assert v_str.balloon_within_limit is True

    # Absent balloon_pct + bogus string breach flag stays None (unevaluated).
    kpis_no_pct: dict[str, Any] = {
        k: v for k, v in base_kpis.items() if k != "balloon_pct"
    }
    kpis_no_pct["balloon_covenant_breach"] = "false"
    v_none = rm._build_verdict(kpis_no_pct, covenants)
    assert v_none.balloon_within_limit is None

    # Legitimate bool and 0.0 / 1.0 numeric engine flags remain honored.
    assert (
        rm._build_verdict(
            {**base_kpis, "balloon_covenant_breach": True}, covenants
        ).balloon_within_limit
        is False
    )
    assert (
        rm._build_verdict(
            {**base_kpis, "balloon_covenant_breach": False}, covenants
        ).balloon_within_limit
        is True
    )
    assert (
        rm._build_verdict(
            {**base_kpis, "balloon_covenant_breach": 1.0}, covenants
        ).balloon_within_limit
        is False
    )
    assert (
        rm._build_verdict(
            {**base_kpis, "balloon_covenant_breach": 0.0}, covenants
        ).balloon_within_limit
        is True
    )
    # Non-binary float (e.g. 0.5 or NaN) is ignored rather than truthy-coerced.
    assert (
        rm._strict_balloon_breach_flag(0.5) is None
        and rm._strict_balloon_breach_flag(float("nan")) is None
    )


def test_w1_h6_b01_ic_summary_never_fabricates_red_flags_on_nan_or_bool_kpis() -> None:
    covenants = load_report_config().covenants
    nan = float("nan")
    nan_kpis: dict[str, Any] = {
        "min_dscr": nan,
        "balloon_pct": nan,
        "project_irr": nan,
        "discount_rate_used": nan,
        "equity_irr": nan,
        "equity_npv": nan,
    }
    verdict = rm._build_verdict(nan_kpis, covenants)
    ic = rm._build_ic_summary(nan_kpis, verdict, None, [])
    assert ic.red_flags == []

    # Even if engine explicitly flagged balloon_covenant_breach=True while balloon_pct is NaN,
    # the breach flag fires WITHOUT printing "(nan% of debt)".
    kpis_breach_nan_pct = {**nan_kpis, "balloon_covenant_breach": True}
    v2 = rm._build_verdict(kpis_breach_nan_pct, covenants)
    ic2 = rm._build_ic_summary(kpis_breach_nan_pct, v2, None, [])
    assert len(ic2.red_flags) == 1
    assert "nan%" not in ic2.red_flags[0].detail
    assert ic2.red_flags[0].detail.endswith("covenant.")

    # Boolean values in KPI slots must not trigger negative/breach flags either.
    bool_kpis: dict[str, Any] = {
        "min_dscr": False,
        "balloon_pct": True,
        "project_irr": False,
        "discount_rate_used": True,
        "equity_irr": False,
        "equity_npv": False,
    }
    v_bool = rm._build_verdict(bool_kpis, covenants)
    ic_bool = rm._build_ic_summary(bool_kpis, v_bool, None, [])
    assert ic_bool.red_flags == []


# --------------------------------------------------------------------------- #
# 2. W1-H6-M06: report_model _optional_float, _parse_trend_bool, heatmap & sub-builders
# --------------------------------------------------------------------------- #


def test_w1_h6_m06_optional_float_and_parse_trend_bool_strict() -> None:
    assert rm._optional_float(12.5) == pytest.approx(12.5)
    assert rm._optional_float(7) == pytest.approx(7.0)
    for invalid in (
        None,
        True,
        False,
        np.bool_(True),
        float("nan"),
        float("inf"),
        float("-inf"),
        "12.5",
    ):
        assert rm._optional_float(invalid) is None

    assert rm._parse_trend_bool(True) is True
    assert rm._parse_trend_bool(False) is False
    assert rm._parse_trend_bool(np.bool_(True)) is True
    assert rm._parse_trend_bool("  Significant ") is True
    assert rm._parse_trend_bool("not significant") is False
    bad_trend_bools: tuple[Any, ...] = ("maybe", "unknown", "", 1, 0, None, [])
    for bad in bad_trend_bools:
        with pytest.raises(ValueError, match="unrecognized trend boolean"):
            rm._parse_trend_bool(bad)


def test_w1_h6_m06_interaction_grid_nan_max_abs_never_clamps_to_one() -> None:
    nan = float("nan")
    grid = TwoFactorInteractionGrid(
        metric_name="project_irr",
        param_a_name="a",
        param_b_name="b",
        a_labels=["a0", "a1"],
        b_labels=["b0", "b1"],
        values=[[0.08, 0.09], [0.07, nan]],
        interaction=[[0.0, 0.005], [-0.004, nan]],
        base_metric=nan,
        max_abs_interaction=nan,
        metadata={
            "n_failed_cells": 1,
            "base_mismatch": False,
            "n_evaluations": 4,
        },
    )
    block = rm._build_interaction_grid(grid)
    assert block is not None
    assert block.max_abs_interaction is None
    assert block.base_metric is None
    for row in block.rows:
        for cell in row.cells:
            assert cell.intensity is None

    # Hostile metadata boolean/int coercion is refused fail-closed.
    bad_meta_grid = TwoFactorInteractionGrid(
        metric_name="project_irr",
        param_a_name="a",
        param_b_name="b",
        a_labels=["a0"],
        b_labels=["b0"],
        values=[[0.08]],
        interaction=[[0.0]],
        base_metric=0.08,
        max_abs_interaction=0.0,
        metadata={"base_mismatch": "false"},
    )
    with pytest.raises(ValueError, match="base_mismatch must be a boolean"):
        rm._build_interaction_grid(bad_meta_grid)

    bad_int_grid = TwoFactorInteractionGrid(
        metric_name="project_irr",
        param_a_name="a",
        param_b_name="b",
        a_labels=["a0"],
        b_labels=["b0"],
        values=[[0.08]],
        interaction=[[0.0]],
        base_metric=0.08,
        max_abs_interaction=0.0,
        metadata={"n_failed_cells": True},
    )
    with pytest.raises(ValueError, match="n_failed_cells must be an integer"):
        rm._build_interaction_grid(bad_int_grid)


def test_w1_h6_m06_grid_screen_resource_trend_and_refinance_reject_nonfinite_and_nonbool() -> (
    None
):
    # 1. _build_grid_screen_summary rejects NaN SCR and string booleans.
    strength = SimpleNamespace(
        scr=float("nan"),
        scr_band="WEAK",
        gfl_gfm_recommendation="GFM",
        fault_level_poc_mva=300.0,
        fault_level_poc_max_mva=None,
        plant_rating_mva=100.0,
        method="IEC_60909",
        emt_confirmation_required=True,
    )
    fake_gs = SimpleNamespace(
        poc_bus_name="POC",
        study=SimpleNamespace(strength=strength, reactive=None),
        harmonics=None,
        emt_confirmation_stamp=None,
        degraded_screens={},
        mandatory_caveat="SCREENING",
        emt_gap_caveat="EMT GAP",
    )
    with pytest.raises(ValueError, match="scr must be a finite real number"):
        rm._build_grid_screen_summary(fake_gs)

    strength.scr = 4.2
    strength.emt_confirmation_required = "false"
    with pytest.raises(ValueError, match="emt_confirmation_required must be a boolean"):
        rm._build_grid_screen_summary(fake_gs)

    strength.emt_confirmation_required = False
    fake_gs.study.reactive = SimpleNamespace(
        inside_pq_box="false", mvar_shortfall=float("nan")
    )
    with pytest.raises(ValueError, match="inside_pq_box must be a boolean"):
        rm._build_grid_screen_summary(fake_gs)

    fake_gs.study.reactive = SimpleNamespace(
        inside_pq_box=True, mvar_shortfall=float("nan")
    )
    fake_gs.harmonics = SimpleNamespace(
        thd_voltage_pct=float("inf"),
        thd_voltage_limit_pct=5.0,
        harmonic_within_limits=True,
        flicker_pst=float("nan"),
        flicker_pst_limit=0.8,
        flicker_within_limits=False,
    )
    gs_ok = rm._build_grid_screen_summary(fake_gs)
    assert gs_ok is not None
    assert gs_ok.mvar_shortfall is None
    assert gs_ok.thd_voltage_pct is None
    assert gs_ok.flicker_pst is None

    # 2. _build_resource_trend rejects NaN statistics, bool-as-int years, and bogus significant flag.
    summary_records = [
        {"Metric": "Reference period", "Value": "2000-2020 (21 yr)"},
        {"Metric": "Classification", "Value": "stationary"},
        {"Metric": "Trend significant (5%)", "Value": "false"},
        {"Metric": "Mann-Kendall tau", "Value": "nan"},
        {"Metric": "Mann-Kendall p-value", "Value": "0.5"},
        {"Metric": "Sen slope (m/s/decade)", "Value": "0.01"},
        {"Metric": "OLS R2", "Value": "0.02"},
    ]
    with pytest.raises(ValueError, match="Mann-Kendall tau.*finite real number"):
        rm._build_resource_trend({"analyzed": True, "summary_records": summary_records})

    with pytest.raises(ValueError, match="start_year must be an integer"):
        rm._build_resource_trend(
            {
                "analyzed": True,
                "summary_records": [
                    {**r, "Value": "0.1"} if r["Metric"] == "Mann-Kendall tau" else r
                    for r in summary_records
                ],
                "trend": {
                    "start_year": True,
                    "end_year": 2020,
                    "n_years": 20,
                    "classification": "stationary",
                    "classification_note": "ok",
                    "significant": False,
                    "mk_tau": 0.1,
                    "mk_pvalue": 0.5,
                    "sen_slope_per_decade": 0.01,
                    "ols_r2": 0.02,
                },
            }
        )

    obj_trend = SimpleNamespace(
        start_year=2000,
        end_year=2020,
        n_years=21,
        classification="stationary",
        classification_note="ok",
        significant="maybe",
        mk_tau=0.1,
        mk_pvalue=0.5,
        sen_slope_per_decade=0.01,
        ols_r2=0.02,
    )
    with pytest.raises(ValueError, match="unrecognized trend boolean"):
        rm._build_resource_trend(
            {
                "analyzed": True,
                "summary_records": [
                    {**r, "Value": "0.1"} if r["Metric"] == "Mann-Kendall tau" else r
                    for r in summary_records
                ],
                "trend": obj_trend,
            }
        )

    # 3. _build_refinance_coverage rejects NaN amounts and bool-as-int tenor/period.
    base_debt: dict[str, Any] = {
        "annual_row_debt_period_map": [{"debt_period": 1, "year": 1}],
        "refinance": {
            "tenor_years": 5,
            "rate_premium": 0.01,
            "rate": 0.07,
            "principal_usd": 1_000_000.0,
            "total_service_usd": 1_200_000.0,
            "total_interest_usd": 200_000.0,
            "min_coverage": 1.35,
            "coverage_floor": 1.20,
            "coverage_breach": False,
            "coverage_by_period": [
                {
                    "period": 1,
                    "service_usd": 240_000.0,
                    "interest_usd": 40_000.0,
                    "principal_usd": 200_000.0,
                    "cash_available_usd": 324_000.0,
                    "coverage": 1.35,
                }
            ],
        },
    }
    refi_ok = rm._build_refinance_coverage(base_debt)
    assert refi_ok is not None and refi_ok.min_coverage == pytest.approx(1.35)

    bad_nan_debt = json.loads(json.dumps(base_debt))
    bad_nan_debt["refinance"]["principal_usd"] = float("nan")
    with pytest.raises(ValueError, match="principal_usd must be a finite real number"):
        rm._build_refinance_coverage(bad_nan_debt)

    bad_bool_debt = json.loads(json.dumps(base_debt))
    bad_bool_debt["refinance"]["tenor_years"] = True
    with pytest.raises(ValueError, match="tenor_years must be an integer"):
        rm._build_refinance_coverage(bad_bool_debt)


# --------------------------------------------------------------------------- #
# 3. W1-H6-B02 & W1-H6-M05: trade_finance_annexure path containment, _display, q(), attribution
# --------------------------------------------------------------------------- #


def _write_tf_cfg(tmp_path: Path, **overrides: Any) -> Path:
    cfg = yaml.safe_load(TF_CONFIG.read_text(encoding="utf-8"))
    cfg["monte_carlo"]["trials"] = 2
    cfg.update(overrides)
    out = tmp_path / "tf_case.yaml"
    out.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return out


def test_w1_h6_b02_trade_finance_refuses_traversal_absolute_and_symlink_escapes(
    tmp_path: Path,
) -> None:
    outside_file = tmp_path / "outside.yaml"
    outside_file.write_text("project: {}\n", encoding="utf-8")

    # 1. Parent traversal (`..`) refused for scenario, quote, and intake_record.
    with pytest.raises(ValueError, match="parent traversal refused in scenario"):
        tfa.compute(
            _write_tf_cfg(tmp_path),
            repo_root=ROOT,
            scenario="../../etc/hosts",
        )
    with pytest.raises(ValueError, match="parent traversal refused in quote"):
        tfa.compute(
            _write_tf_cfg(tmp_path, quote="../outside.json"),
            repo_root=ROOT,
            scenario=LENDER_SCENARIO,
        )
    with pytest.raises(ValueError, match="parent traversal refused in intake_record"):
        tfa.compute(
            _write_tf_cfg(tmp_path, intake_record="../outside.json"),
            repo_root=ROOT,
            scenario=LENDER_SCENARIO,
        )

    # 2. Absolute paths outside repo_root refused for scenario and quote.
    with pytest.raises(
        ValueError, match="scenario must be a relative path within repo_root"
    ):
        tfa.compute(
            _write_tf_cfg(tmp_path),
            repo_root=ROOT,
            scenario=str(outside_file),
        )
    with pytest.raises(
        ValueError, match="quote must be a relative path within repo_root"
    ):
        tfa.compute(
            _write_tf_cfg(tmp_path, quote=str(outside_file)),
            repo_root=ROOT,
            scenario=LENDER_SCENARIO,
        )

    # 3. Unsafe URL scheme / NUL byte / backslash refused.
    for bad_raw in (
        "file:///etc/hosts",
        "scenarios\\bad.yaml",
        "scenarios/\x00bad.yaml",
    ):
        with pytest.raises(ValueError, match="unsafe scenario path"):
            tfa._resolve_repo_contained_path(ROOT, bad_raw, label="scenario")

    # 4. Symlink inside repo_root pointing outside is refused (both direct and intermediate dir).
    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "scenarios").mkdir(parents=True)
    link_scen = fake_repo / "scenarios" / "escape.yaml"
    link_scen.symlink_to(outside_file)
    with pytest.raises(ValueError, match="symlink refused in scenario"):
        tfa._resolve_repo_contained_path(
            fake_repo, "scenarios/escape.yaml", label="scenario"
        )

    # Absolute path inside repo_root with symlink component is also refused.
    with pytest.raises(ValueError, match="symlink refused in scenario"):
        tfa._resolve_repo_contained_path(fake_repo, str(link_scen), label="scenario")

    # Symlinked external intake_record is refused even when allow_external_regular_file=True.
    rec_target = tmp_path / "real_record.json"
    rec_target.write_text("{}", encoding="utf-8")
    rec_link = tmp_path / "link_record.json"
    rec_link.symlink_to(rec_target)
    with pytest.raises(ValueError, match="symlink refused in intake_record"):
        tfa._resolve_repo_contained_path(
            fake_repo,
            str(rec_link),
            label="intake_record",
            allow_external_regular_file=True,
        )

    # Symlinked config_path itself is refused by _read_regular_file_bytes.
    cfg_path = _write_tf_cfg(tmp_path)
    cfg_link = tmp_path / "cfg_link.yaml"
    cfg_link.symlink_to(cfg_path)
    with pytest.raises(ValueError, match="cannot read regular non-symlink config"):
        tfa.compute(cfg_link, repo_root=ROOT, scenario=LENDER_SCENARIO)


def test_w1_h6_m05_trade_finance_display_mc_bounds_and_truthful_prepared_attribution(
    tmp_path: Path,
) -> None:
    # 1. _display refuses NaN, Inf, -Inf, bool, np.bool_ cleanly -> "Undefined".
    for bad in (
        None,
        True,
        False,
        np.bool_(True),
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        for unit in ("%", "x", "USD"):
            assert tfa._display(bad, unit) == "Undefined"
    assert tfa._display(0.0425, "%") == "4.250%"
    assert tfa._display(1.35, "x") == "1.350"
    assert tfa._display(1_250_000.0, "USD") == "1,250,000"

    # Empty-sample and invalid-probability quantile guards fail closed with ValueError (never IndexError).
    with pytest.raises(ValueError, match="empty sample"):
        tfa._quantile([], 0.5)
    for bad_p in (True, False, -0.1, 1.1, float("nan"), "0.5"):
        with pytest.raises(ValueError, match="quantile probability"):
            tfa._quantile([10.0, 20.0], bad_p)  # type: ignore[arg-type]
    assert tfa._quantile([10.0, 20.0, 30.0], 0.5) == pytest.approx(20.0)

    # 2. Monte Carlo trials, seed, and multiplier bounds reject zero/bool/NaN/inverted bounds.
    base_mc = {
        "trials": 2,
        "seed": 2060,
        "fee_multiplier_bounds": [0.8, 1.2],
        "interest_multiplier_bounds": [0.8, 1.2],
    }
    for bad_mc, err_match in [
        ({**base_mc, "trials": 0}, "trials must be an integer >= 1"),
        ({**base_mc, "trials": True}, "trials must be an integer >= 1"),
        ({**base_mc, "seed": False}, "seed must be an integer"),
        (
            {**base_mc, "fee_multiplier_bounds": [1.3, 0.8]},
            "0 <= low <= high",
        ),
        (
            {**base_mc, "fee_multiplier_bounds": [-0.1, 1.2]},
            "0 <= low <= high",
        ),
        (
            {**base_mc, "interest_multiplier_bounds": [0.8, float("nan")]},
            "finite real numbers",
        ),
        (
            {**base_mc, "interest_multiplier_bounds": [True, 1.2]},
            "finite real numbers",
        ),
    ]:
        with pytest.raises(ValueError, match=err_match):
            tfa.compute(
                _write_tf_cfg(tmp_path, monte_carlo=bad_mc),
                repo_root=ROOT,
                scenario=LENDER_SCENARIO,
            )

    # Duplicate YAML key in config fails closed via load_unique_yaml.
    dup_cfg = tmp_path / "dup.yaml"
    dup_cfg.write_text(
        TF_CONFIG.read_text(encoding="utf-8") + "\nas_of: '2026-12-03'\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="written twice"):
        tfa.compute(dup_cfg, repo_root=ROOT, scenario=LENDER_SCENARIO)

    # Invalid `prepared` field (empty or multiline) fails closed.
    for bad_prepared in ("", "   ", "Line 1\nLine 2"):
        with pytest.raises(ValueError, match="prepared must be a single-line"):
            tfa.compute(
                _write_tf_cfg(tmp_path, prepared=bad_prepared),
                repo_root=ROOT,
                scenario=LENDER_SCENARIO,
            )

    # 3. End-to-end compute + emit carries truthful automated attribution (zero "Native ChatGPT")
    # and rejects symlinked output_dir.
    result = tfa.compute(
        _write_tf_cfg(tmp_path),
        repo_root=ROOT,
        scenario=LENDER_SCENARIO,
    )
    assert result["prepared"] == "DutchBay EPC Model (automated)"

    real_out = tmp_path / "real_out"
    link_out = tmp_path / "link_out"
    link_out.symlink_to(real_out)
    with pytest.raises(ValueError, match="symlink output_dir refused"):
        tfa.emit(result, link_out)

    out_dir = tmp_path / "emitted"
    tfa.emit(result, out_dir)
    with pdfplumber.open(out_dir / "trade_finance_dbpl.pdf") as pdf:
        pdf_text = " ".join(
            " ".join((p.extract_text() or "").split()) for p in pdf.pages
        )
    assert "Native ChatGPT" not in pdf_text
    assert "DutchBay EPC Model" in pdf_text and "(automated)" in pdf_text

    # Custom configured `prepared` value flows through compute -> emit, and emit() also
    # falls back to _DEFAULT_PREPARED_BY or rejects invalid `prepared` when called directly.
    custom = tfa.compute(
        _write_tf_cfg(tmp_path, prepared="Treasury Screening Desk"),
        repo_root=ROOT,
        scenario=LENDER_SCENARIO,
    )
    assert custom["prepared"] == "Treasury Screening Desk"
    no_prep = {k: v for k, v in custom.items() if k != "prepared"}
    tfa.emit(no_prep, tmp_path / "emitted_default")
    with pytest.raises(ValueError, match="single-line non-empty string"):
        tfa.emit({**custom, "prepared": "bad\nline"}, tmp_path / "emitted_bad")

    # Additional trade_finance_annexure helper & edge-case negative controls:
    with pytest.raises(ValueError, match="path must be a Path"):
        tfa._read_regular_file_bytes("not_a_path")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be a regular file"):
        tfa._read_regular_file_bytes(tmp_path)
    small_file = tmp_path / "oversize.txt"
    small_file.write_bytes(b"abcdef")
    with pytest.raises(ValueError, match="exceeds 3 byte limit"):
        tfa._read_regular_file_bytes(small_file, max_bytes=3)

    # Streaming artifact _sha() hashes > _MAX_INPUT_BYTES cleanly while still refusing
    # non-Path, directories, symlinks, and files exceeding max_bytes.
    with pytest.raises(ValueError, match="path must be a Path"):
        tfa._sha("not_a_path")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be a regular file"):
        tfa._sha(tmp_path)
    with pytest.raises(ValueError, match="exceeds 3 byte limit"):
        tfa._sha(small_file, max_bytes=3)
    sha_link = tmp_path / "sha_link.txt"
    sha_link.symlink_to(small_file)
    with pytest.raises(ValueError, match="cannot read regular non-symlink artifact"):
        tfa._sha(sha_link)
    large_artifact = tmp_path / "large_18mib.bin"
    large_payload = b"D" * (tfa._MAX_INPUT_BYTES + 2 * 1024 * 1024)
    large_artifact.write_bytes(large_payload)
    import hashlib as _hashlib

    assert tfa._sha(large_artifact) == _hashlib.sha256(large_payload).hexdigest()

    for bad_path in ("", "   ", None):
        with pytest.raises(ValueError, match="non-empty file path string"):
            tfa._resolve_repo_contained_path(ROOT, bad_path, label="scenario")

    # Absolute path inside repo_root (with no symlinks) resolves cleanly.
    abs_inside = ROOT / LENDER_SCENARIO
    assert (
        tfa._resolve_repo_contained_path(ROOT, str(abs_inside), label="scenario")
        == abs_inside.resolve()
    )
    # Absolute path inside fake_repo with intermediate directory symlink is refused.
    fake_repo2 = tmp_path / "fake_repo2"
    real_sub = tmp_path / "real_sub"
    real_sub.mkdir()
    real_target = real_sub / "s.yaml"
    real_target.write_text("x: 1\n", encoding="utf-8")
    fake_repo2.mkdir()
    # Create regular subdir inside fake_repo2 and a symlink inside fake_repo2 pointing to real_target inside fake_repo2
    inner_dir = fake_repo2 / "inner"
    inner_dir.mkdir()
    inner_file = inner_dir / "target.yaml"
    inner_file.write_text("x: 1\n", encoding="utf-8")
    alias_dir = fake_repo2 / "alias_dir"
    alias_dir.symlink_to(inner_dir)
    # Unresolved absolute path containing symlink component inside fake_repo2:
    unres_abs = str(fake_repo2.resolve() / "alias_dir" / "target.yaml")
    with pytest.raises(ValueError, match="symlink refused in scenario"):
        tfa._resolve_repo_contained_path(fake_repo2, unres_abs, label="scenario")

    with pytest.raises(ValueError, match="two fee bounds required"):
        tfa._validate_multiplier_bounds([0.8], label="fee")
    with pytest.raises(ValueError, match="finite real numbers"):
        tfa._validate_multiplier_bounds([0.8, True], label="fee")

    non_map_cfg = tmp_path / "list_cfg.yaml"
    non_map_cfg.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        tfa.compute(non_map_cfg, repo_root=ROOT, scenario=LENDER_SCENARIO)

    with pytest.raises(ValueError, match="record_sha256"):
        tfa.compute(
            _write_tf_cfg(tmp_path),
            repo_root=ROOT,
            scenario=LENDER_SCENARIO,
            intake_record={"answers": {}},
        )


# --------------------------------------------------------------------------- #
# 4. W1-H6-M01: lender_sensitivity_section strict bools, mappings & unknown keys
# --------------------------------------------------------------------------- #


def test_w1_h6_m01_lender_sensitivity_settings_strict_bool_mapping_and_unknown_keys() -> (
    None
):
    # 1. String "false", int 0/1, None on enabled / sobol.enabled MUST fail closed.
    bad_bools: tuple[Any, ...] = ("false", "true", "0", "1", 0, 1, None, [])
    for bad_bool in bad_bools:
        with pytest.raises(ValueError, match="enabled must be a boolean"):
            lss.settings_from_config({"enabled": bad_bool})
        with pytest.raises(ValueError, match="sobol.enabled must be a boolean"):
            lss.settings_from_config({"enabled": True, "sobol": {"enabled": bad_bool}})

    # 2. Non-mapping top-level or sub-blocks fail closed.
    with pytest.raises(ValueError, match="must be a mapping"):
        lss.settings_from_config(["enabled"])  # type: ignore[arg-type]
    for sub_key in ("fx", "pareto", "sobol"):
        with pytest.raises(ValueError, match=f"{sub_key} must be a mapping"):
            lss.settings_from_config({"enabled": True, sub_key: "invalid"})

    # 3. Unknown keys at top-level, fx, pareto, sobol, objectives, and grid fail closed.
    bad_cfgs: list[tuple[dict[str, Any], str]] = [
        ({"enabled": True, "typo_key": 1}, "sensitivities: unknown key"),
        ({"enabled": True, "fx": {"typo": 1}}, "fx: unknown key"),
        ({"enabled": True, "pareto": {"typo": 1}}, "pareto: unknown key"),
        ({"enabled": True, "sobol": {"typo": 1}}, "sobol: unknown key"),
        (
            {
                "enabled": True,
                "pareto": {
                    "objectives": [
                        {"metric": "equity_npv", "extra": 1},
                        {"metric": "max_debt_usd"},
                    ]
                },
            },
            "pareto.objectives: unknown key",
        ),
        (
            {
                "enabled": True,
                "pareto": {
                    "grid": [
                        {
                            "key": "Financing_Terms.tenor_years",
                            "offsets": [-1, 1],
                            "extra": 1,
                        }
                    ]
                },
            },
            "pareto.grid: unknown key",
        ),
        (
            {"enabled": True, "sobol": {"metrics": "equity_npv"}},
            "sobol.metrics must be a sequence",
        ),
        (
            {"enabled": True, "sobol": {"metrics": []}},
            "sobol.metrics must not be empty",
        ),
        (
            {"enabled": True, "sobol": {"metrics": [""]}},
            "non-empty strings",
        ),
    ]
    for bad_cfg, err_match in bad_cfgs:
        with pytest.raises(ValueError, match=err_match):
            lss.settings_from_config(bad_cfg)

    # 4. _number rejects both bool and np.bool_ and non-finite floats.
    assert lss._number(True) is None
    assert lss._number(np.bool_(False)) is None
    assert lss._number(float("nan")) is None
    assert lss._number(float("inf")) is None
    assert lss._number(0.15) == pytest.approx(0.15)

    # 5. _fx and _sobol reject non-boolean scenario fx.enabled and driver interactive flags.
    msg = lss._fx(
        "s.yaml",
        {"fx": {"enabled": False, "start_lkr_per_usd": 300.0}},
        {},
        lss.LenderSensitivitySettings(enabled=True),
        lambda _p: None,
    )
    assert isinstance(msg, str) and "no enabled fx block" in msg

    with pytest.raises(ValueError, match="fx.enabled must be a boolean"):
        lss._fx(
            "s.yaml",
            {"fx": {"enabled": "false", "start_lkr_per_usd": 300.0}},
            {},
            lss.LenderSensitivitySettings(enabled=True),
            lambda _p: None,
        )

    with pytest.raises(ValueError, match="interactive flag must be a boolean"):
        lss._sobol(
            "s.yaml",
            {"monte_carlo": {"parameters": {"capex": {}}}},
            lss.LenderSensitivitySettings(
                enabled=True, sobol_enabled=True, sobol_metrics=("equity_npv",)
            ),
            lambda _p, **_kw: {
                "n_runs": 16,
                "metrics": {
                    "equity_npv": {
                        "drivers": {
                            "capex": {"S1": 0.4, "ST": 0.5, "interactive": "false"}
                        }
                    }
                },
            },
            lambda _p, _o: {},
        )

    # 6. Additional pareto objectives/grid, sobol_metrics, ke_band & driver container negative controls.
    for bad_sens, match_str in [
        (
            {"enabled": True, "pareto": {"objectives": "bad"}},
            "pareto.objectives must be a sequence",
        ),
        (
            {"enabled": True, "pareto": {"objectives": 123}},
            "pareto.objectives must be a sequence",
        ),
        (
            {"enabled": True, "pareto": {"objectives": ["not_map", "not_map2"]}},
            "entries must be mappings",
        ),
        (
            {
                "enabled": True,
                "pareto": {"objectives": [{"metric": ""}, {"metric": "b"}]},
            },
            "non-empty string 'metric'",
        ),
        (
            {
                "enabled": True,
                "pareto": {
                    "objectives": [{"metric": "a", "direction": 1}, {"metric": "b"}]
                },
            },
            "direction must be 'max' or 'min'",
        ),
        (
            {"enabled": True, "pareto": {"grid": "bad"}},
            "pareto.grid must be a sequence",
        ),
        ({"enabled": True, "pareto": {"grid": 123}}, "pareto.grid must be a sequence"),
        (
            {"enabled": True, "pareto": {"grid": ["not_map"]}},
            "pareto.grid entries must be mappings",
        ),
        (
            {"enabled": True, "pareto": {"grid": [{"key": "", "offsets": [-1, 1]}]}},
            "non-empty string 'key'",
        ),
        (
            {"enabled": True, "sobol": {"metrics": 123}},
            "sobol.metrics must be a sequence",
        ),
    ]:
        with pytest.raises(ValueError, match=match_str):
            lss.settings_from_config(bad_sens)

    with pytest.raises(ValueError, match="non-finite ke"):
        lss._ke_band(
            "s.yaml",
            {
                "wacc": {
                    "mode": "build_up",
                    "drives_discount_rate": True,
                    "cost_of_equity": 0.15,
                }
            },
            {},
            lss.LenderSensitivitySettings(enabled=True, ke_values=(0.15,)),
            lambda _p, _v: [{"ke": float("nan"), "wacc": 0.08}],
        )

    with pytest.raises(ValueError, match="entry must be a mapping"):
        lss._sobol(
            "s.yaml",
            {"monte_carlo": {"parameters": {"capex": {}}}},
            lss.LenderSensitivitySettings(
                enabled=True, sobol_enabled=True, sobol_metrics=("equity_npv",)
            ),
            lambda _p, **_kw: {
                "n_runs": 16,
                "metrics": {"equity_npv": {"drivers": {"capex": "not-a-mapping"}}},
            },
            lambda _p, _o: {},
        )
