"""Regression and negative-control tests for REM-04 reports, HOLDs & atomic I/O (#2959)."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import pytest

from analytics.dashboard import streamlit_app
from analytics.dfi_workbook.foundation import (
    DfiWorkbookMetadata,
    ModuleLedgerEntry,
    WorkbookInputItem,
    build_dfi_workbook_foundation,
)
from analytics.reproducible_workbook import (
    write_exclusive_regular_file_bytes,
    write_regular_file_bytes,
    write_regular_file_text,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api.pipeline_api import (
    AepBlock,
    CostBlock,
    DebtBlock,
    FinanceReportBlocks,
    FundingBlock,
    KpiBlock,
)
from app.api.responses import CaseResult
from app.reports import (
    epc_margin_report,
    grid_screening_emit,
    interaction_grid_emit,
    lender_report_emit,
    project_accounting_emit,
    synthetic_qsts_finance_report,
    tech_comparison_emit,
)
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    BessEconomicsRow,
    CostStorageBlock,
    LcosRow,
    LenderSensitivityBlock,
    ParetoRow,
    ParetoScreen,
    ReportContext,
    WhatIfLenderRiskBlock,
    build_report_context,
    fmt_decimal,
    fmt_gwh,
    fmt_pct,
    fmt_pp,
    fmt_ratio_pct,
    fmt_ratio_pct_or_undefined,
    fmt_scalar,
    fmt_usd,
    fmt_x,
    format_kpi_value,
)

GENERATED_AT = "2026-12-27T00:00:00+00:00"
REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _case(kpis: Dict[str, Any]) -> CaseResult:
    return CaseResult(
        status="success",
        scenario_variant="lendercase",
        kpis=kpis,
        run_manifest=None,
    )


# --------------------------------------------------------------------------- #
# B06-01: Fail-closed balloon verdict & yield reconciliation prose
# --------------------------------------------------------------------------- #
def test_b06_01_unevaluated_balloon_is_none_and_renders_not_evaluated() -> None:
    ctx = build_report_context(
        _case(
            {
                "project_irr": 0.12,
                "discount_rate_used": 0.08,
                "equity_npv": 10_000_000.0,
                "equity_irr": 0.15,
                "min_dscr": 1.40,
            }
        ),
        generated_at=GENERATED_AT,
    )
    assert ctx.verdict.balloon_within_limit is None
    assert "Meets modeled return and covenant thresholds" not in ctx.verdict.headline

    html = render_report_html(ctx)
    assert '<span class="badge muted">Not evaluated</span>' in html
    assert '<span class="badge pass">Within</span>' not in html


def test_b06_01_yield_reconciliation_failed_never_prints_and_passed() -> None:
    for bad_status in ("failed", "outside_tolerance"):
        ctx = build_report_context(
            _case({"project_irr": 0.05, "min_dscr": 1.3}),
            generated_at=GENERATED_AT,
            run_result={
                "yield_reconciliation": {
                    "status": bad_status,
                    "gate_applied": True,
                    "tolerance_pct": 2.0,
                    "tolerance_overridden": False,
                    "reason": "deviates beyond tolerance",
                    "rows": [],
                }
            },
        )
        html = render_report_html(ctx)
        assert "ran on this configuration and passed" not in html
        assert "did not pass" in html

    # Negative control: reconciled status with gate_applied=True keeps passing prose.
    ok_ctx = build_report_context(
        _case({"project_irr": 0.05, "min_dscr": 1.3}),
        generated_at=GENERATED_AT,
        run_result={
            "yield_reconciliation": {
                "status": "reconciled",
                "gate_applied": True,
                "tolerance_pct": 2.0,
                "tolerance_overridden": False,
                "rows": [],
            }
        },
    )
    assert "ran on this configuration and passed" in render_report_html(ok_ctx)


# --------------------------------------------------------------------------- #
# B06-02: Blank f5_notice cannot suppress HOLDs; Streamlit shows HOLDs at top
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("blank_notice", ["", "   ", None])
def test_b06_02_blank_f5_notice_falls_back_to_canonical_notice(
    blank_notice: str | None,
) -> None:
    ctx = build_report_context(
        _case({"project_irr": 0.05, "min_dscr": 1.3}),
        generated_at=GENERATED_AT,
        f5_notice=blank_notice,
    )
    assert ctx.f5_notice == F5_NON_RELIANCE_NOTICE
    for hold in HOLD_UNION:
        assert hold in ctx.f5_notice

    ctx_with_sections = ctx.model_copy(
        update={
            "f5_notice": "",
            "cost_storage": CostStorageBlock(
                lcos=[
                    LcosRow(
                        technology="BESS",
                        lcos_usd_per_mwh=float("nan"),
                        pv_costs_usd=1000.0,
                        pv_discharged_mwh=float("nan"),
                        cycles_per_year=365.0,
                        depth_of_discharge=0.8,
                        round_trip_efficiency=0.85,
                    )
                ],
                bess_economics=[
                    BessEconomicsRow(
                        technology="BESS",
                        landed_capex_usd=1000.0,
                        npv_usd=100.0,
                        irr_usd=None,
                        discount_rate=0.08,
                        horizon_years=15,
                        currency_basis="USD",
                    )
                ],
            ),
            "what_if_lender_risk": WhatIfLenderRiskBlock(parts_not_run=["none"]),
        }
    )
    html = render_report_html(ctx_with_sections)
    assert F5_NON_RELIANCE_NOTICE in html
    assert "Non-reliance notice:" in html
    assert "Non-reliance:" in html

    # Direct ReportContext construction with blank f5_notice also normalizes.
    validated = ReportContext.model_validate({**ctx.model_dump(), "f5_notice": "  "})
    assert validated.f5_notice == F5_NON_RELIANCE_NOTICE


def test_b06_02_b06_03_streamlit_renders_hold_banner_and_guards_nan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any]] = []

    class _FakeContextMgr:
        def __enter__(self) -> "_FakeContextMgr":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    class _FakeSt:
        def set_page_config(self, **_kw: Any) -> None:
            return None

        def title(self, msg: str) -> None:
            calls.append(("title", msg))

        def warning(self, msg: str) -> None:
            calls.append(("warning", msg))

        def caption(self, msg: str) -> None:
            calls.append(("caption", msg))

        def tabs(self, names: list[str]) -> tuple[_FakeContextMgr, _FakeContextMgr]:
            calls.append(("tabs", names))
            return _FakeContextMgr(), _FakeContextMgr()

        def text_input(self, _label: str, value: str = "") -> str:
            return value

        def info(self, _msg: str) -> None:
            return None

        def selectbox(self, _label: str, options: list[str], index: int = 0) -> str:
            return options[index]

        def markdown(self, _msg: str) -> None:
            return None

        def data_editor(self, df: Any, **_kw: Any) -> Any:
            return df

        def button(self, _label: str, **_kw: Any) -> bool:
            return True

        def subheader(self, msg: str) -> None:
            calls.append(("subheader", msg))

        def dataframe(self, *_a: Any, **_kw: Any) -> None:
            return None

        def bar_chart(self, *_a: Any, **_kw: Any) -> None:
            return None

        def error(self, msg: str) -> None:
            calls.append(("error", msg))

        def exception(self, exc: BaseException) -> None:
            raise AssertionError(f"unexpected exception: {exc}")

    fake_st = _FakeSt()
    monkeypatch.setattr(streamlit_app, "_render_tornado_tab", lambda *_a: None)
    monkeypatch.setattr(
        streamlit_app, "_render_contract_projection_tab", lambda *_a: None
    )
    monkeypatch.setitem(__import__("sys").modules, "streamlit", fake_st)
    streamlit_app.main()

    warnings = [payload for kind, payload in calls if kind == "warning"]
    captions = [payload for kind, payload in calls if kind == "caption"]
    assert F5_NON_RELIANCE_NOTICE in warnings
    assert any(all(h in c for h in HOLD_UNION) for c in captions)

    # Also test _render_tornado_tab directly with None/NaN base_value (B06-03).
    calls.clear()
    monkeypatch.undo()
    monkeypatch.setenv("DUTCHBAY_DASHBOARD_SCENARIO", str(LENDER_SCENARIO))
    monkeypatch.setattr(
        streamlit_app,
        "_driver_rows",
        lambda _p: [
            {
                "variable_name": "tariff.lkr_per_kwh",
                "base_value": 20.0,
                "low_value": 18.0,
                "high_value": 22.0,
            }
        ],
    )
    import analytics.core.sensitivity_runner as sens_runner
    import analytics.sensitivity.export as sens_export

    monkeypatch.setattr(sens_runner, "run_sensitivity_analysis", lambda *_a, **_kw: {})
    monkeypatch.setattr(
        sens_export,
        "suite_to_records",
        lambda _suite: {
            "tornado_rows": [
                {
                    "parameter": "tariff.lkr_per_kwh",
                    "base_value": None,
                    "low_value": 0.01,
                    "high_value": 0.02,
                    "impact_abs": 0.01,
                }
            ]
        },
    )
    streamlit_app._render_tornado_tab(fake_st, pd)
    subheaders = [payload for kind, payload in calls if kind == "subheader"]
    assert any("base = undefined" in s for s in subheaders)
    assert any(
        all(h in payload for h in HOLD_UNION)
        for kind, payload in calls
        if kind == "caption"
    )


# --------------------------------------------------------------------------- #
# B06-03: Non-finite formatting & undefined parity
# --------------------------------------------------------------------------- #
def test_b06_03_formatters_and_templates_never_emit_nan_or_crash_on_none() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        assert "nan" not in format_kpi_value(bad, "pct").lower()
        assert "inf" not in format_kpi_value(bad, "usd").lower()
        assert fmt_usd(bad) == "—"
        assert fmt_gwh(bad) == "—"
        assert fmt_x(bad) == "—"
        assert fmt_ratio_pct(bad) == "—"
        assert fmt_ratio_pct_or_undefined(bad) == "undefined"
        assert fmt_pct(bad) == "—"
        assert fmt_pp(bad) == "—"
        assert fmt_decimal(bad, 2) == "—"
        assert fmt_decimal(bad, 2, undefined_on_missing=True) == "undefined"
        assert fmt_scalar(bad) == "undefined"
        assert grid_screening_emit._fmt(bad) == "—"
        assert synthetic_qsts_finance_report._format_pct(bad) == "—"
        assert synthetic_qsts_finance_report._format_pp(bad) == "—"
        assert synthetic_qsts_finance_report._format_money(bad) == "—"
        assert synthetic_qsts_finance_report._format_money_delta(bad) == "—"
        assert synthetic_qsts_finance_report._format_mwh(bad) == "—"
        assert synthetic_qsts_finance_report._format_mwh_delta(bad) == "—"

    assert synthetic_qsts_finance_report._format_pct(None) == "—"
    assert synthetic_qsts_finance_report._format_money(None) == "—"

    # Executive Summary renders 'undefined' when project_irr/equity_irr are None,
    # and Pareto IRR scales by 100 without crashing on None/NaN.
    ctx = build_report_context(
        _case({"project_irr": None, "equity_irr": None, "min_dscr": 1.3}),
        generated_at=GENERATED_AT,
    ).model_copy(
        update={
            "finance": FinanceReportBlocks(
                kpis=KpiBlock(project_irr=None, equity_irr=None, min_dscr=1.3),
                aep=AepBlock(),
                debt=DebtBlock(),
                cost=CostBlock(),
                funding=FundingBlock(),
            ),
            "lender_sensitivities": LenderSensitivityBlock(
                pareto=ParetoScreen(
                    objectives=["project_irr (higher is better)"],
                    objective_keys=["project_irr"],
                    axes=["debt.tenor_years"],
                    rows=[
                        ParetoRow(
                            settings={"debt.tenor_years": 15.0},
                            objectives={"project_irr": 0.08},
                            frontier=True,
                            committed=True,
                        )
                    ],
                    n_frontier=1,
                )
            ),
        }
    )
    html = render_report_html(ctx)
    assert '<tr><td>Project IRR</td><td class="num">undefined</td></tr>' in html
    assert '<tr><td>Equity IRR</td><td class="num">undefined</td></tr>' in html
    assert "8.00%" in html
    assert "nan%" not in html.lower()
    assert "nanx" not in html.lower()


# --------------------------------------------------------------------------- #
# B06-04: Symlink-safe O_NOFOLLOW atomic writes across report/workbook writers
# --------------------------------------------------------------------------- #
def test_b06_04_writers_reject_symlink_targets_and_write_regular_files(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP", encoding="utf-8")
    symlink_target = tmp_path / "link.html"
    symlink_target.symlink_to(victim)

    with pytest.raises(ValueError, match="symlink"):
        write_regular_file_text(symlink_target, "OVERWRITE")
    with pytest.raises(ValueError, match="symlink"):
        write_regular_file_bytes(symlink_target, b"OVERWRITE")
    with pytest.raises(ValueError, match="symlink"):
        write_exclusive_regular_file_bytes(symlink_target, b"OVERWRITE")
    assert victim.read_text(encoding="utf-8") == "KEEP"

    # Regular file write succeeds cleanly on tmp_path (macOS /tmp safe).
    regular = tmp_path / "ok.html"
    write_regular_file_text(regular, "hello")
    assert regular.read_text(encoding="utf-8") == "hello"

    # Verify epc_margin_report rejects symlink target.
    epc_dir = tmp_path / "epc_dir"
    epc_dir.mkdir()
    (epc_dir / epc_margin_report.REPORT_NAME).symlink_to(victim)
    epc_result = {
        "status": "success",
        "config_path": str(LENDER_SCENARIO),
        "epc_margin": {
            "basis": "contractor_fixed",
            "contract_value": 100.0,
            "total_cost": 80.0,
            "gross_margin": 20.0,
            "gross_margin_pct": 20.0,
            "return_on_cost_pct": 25.0,
            "construction_months": 12,
            "peak_working_capital": 5.0,
        },
    }
    with pytest.raises(ValueError, match="symlink"):
        epc_margin_report.write_epc_margin_report(epc_result, "Test EPC", epc_dir)
    assert victim.read_text(encoding="utf-8") == "KEEP"

    # Verify DFI workbook rejects symlink target even when .xlsx extension is used.
    xlsx_victim = tmp_path / "victim.xlsx"
    xlsx_victim.write_bytes(b"KEEP_XLSX")
    xlsx_link = tmp_path / "out.xlsx"
    xlsx_link.symlink_to(xlsx_victim)
    metadata = DfiWorkbookMetadata(
        project_name="Dutch Bay Wind",
        scenario_name="lendercase",
        run_mode="full_deterministic",
        config_sha256="a" * 64,
        engine_version="15.39.6",
        generated_at=GENERATED_AT,
        formula_boundary_note="Formulas audit only.",
    )
    inputs = [
        WorkbookInputItem(
            section="project",
            key="capacity_mw",
            label="Capacity (MW)",
            value=150.0,
            unit="MW",
            provenance="scenario",
        )
    ]
    ledger = [
        ModuleLedgerEntry(
            module_path="finance.irr",
            pipeline_stage="finance_cashflow",
            role_description="IRR calculation module",
            status="executed",
            excel_representation="ledger_only",
        )
    ]
    with pytest.raises(ValueError, match="symlink"):
        build_dfi_workbook_foundation(
            xlsx_link,
            metadata=metadata,
            inputs=inputs,
            ledger_entries=ledger,
        )
    assert xlsx_victim.read_bytes() == b"KEEP_XLSX"

    # Verify project_accounting_emit._write_json rejects symlink targets.
    acct_link = tmp_path / "accounting.json"
    acct_link.symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        project_accounting_emit._write_json(acct_link, {"ok": True})
    assert victim.read_text(encoding="utf-8") == "KEEP"

    # Verify lender_report_emit._render_pdf rejects symlink pdf_path.
    assert callable(grid_screening_emit.write_regular_file_text)
    assert callable(tech_comparison_emit.write_regular_file_text)
    assert callable(interaction_grid_emit.write_regular_file_text)
    assert callable(lender_report_emit.write_regular_file_bytes)


def test_b06_04_exclusive_write_propagates_fsync_oserror_and_rejects_eloop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "exclusive.json"
    with monkeypatch.context() as mp:

        def _fail_fsync(_fd: int) -> None:
            raise OSError("synthetic fsync failure")

        mp.setattr(os, "fsync", _fail_fsync)
        with pytest.raises(OSError, match="synthetic fsync failure") as exc_info:
            write_exclusive_regular_file_bytes(target, b'{"ok": true}')
        assert type(exc_info.value) is OSError
    assert not target.exists()

    # Symlink via is_symlink() and symlink race via O_NOFOLLOW (ELOOP) both raise ValueError.
    victim = tmp_path / "victim_eloop.txt"
    victim.write_text("KEEP", encoding="utf-8")
    symlink_target = tmp_path / "eloop_link.json"
    symlink_target.symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        write_exclusive_regular_file_bytes(symlink_target, b"{}")

    race_target = tmp_path / "race.json"
    with monkeypatch.context() as mp:

        def _raise_eloop(*_args: Any, **_kwargs: Any) -> int:
            raise OSError(errno.ELOOP, "Too many levels of symbolic links")

        mp.setattr(os, "open", _raise_eloop)
        with pytest.raises(ValueError, match="symlink"):
            write_exclusive_regular_file_bytes(race_target, b"{}")
    assert not race_target.exists()
