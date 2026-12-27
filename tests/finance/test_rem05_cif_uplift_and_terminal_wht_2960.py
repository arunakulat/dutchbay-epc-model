"""REM-05 (#2960) independent mathematical oracles for statutory CIF uplift & terminal-value WHT.

Covers:
1. FIND-B02C-02 (finance/import_levies.py):
   - Exact rational parity with finance.lk_statutory_ledger.import_ledger and
     docs/research/lk_statutory_2026_12_02/screening.import_value_and_cost under the
     Sri Lanka statutory 10% CIF uplift & parallel SSCL/VAT base (1.10 * CIF + CID + PAL).
   - CIF = 1,000,000, CID = 0%, PAL = 5%, SSCL = 2.5%, VAT = 18% -> PAL = 50,000,
     SSCL = 28,750, VAT = 207,000, total = 285,750.00 (28.575% of CIF).
   - Non-zero CID, relief toggles (bonded_scheme, vat_capex_relieved), vat_on_duties=False,
     vat_on_full_capex=True (domestic share excluded from 10% import uplift), and
     IndirectTaxes.duty_rate exactness.
   - Config-first ARCH-01 responsiveness guard against terms.import_value_uplift and
     strict fail-closed rejection of bool / np.bool_ / NaN / Inf rates.
2. FIND-B02A-13 (finance/equity_distribution_v14_hydra.py + analytics/three_statement.py):
   - Gross terminal_value_usd subject to div_wht_rate when wht_on_dividends_enabled=True,
     with explicit next-line terminal_value_net_of_tax_usd immediately following
     terminal_value_usd in both annual_distributions rows and equity_summary.
   - Closed-form probe: cf_pre_debt=50, terminal_value_usd=100, div_wht=15% ->
     wht_on_dividends_usd=22.5, terminal_value_usd=100.0 (gross), next-line
     terminal_value_net_of_tax_usd=85.0, terminal_value_wht_usd=15.0, and net
     equity_distribution_usd=127.5 (vs 150.0 when WHT is disabled).
   - Three-statement articulation & waterfall tie-out (balance_residual == 0.0,
     closing_cash[-1] == 0.0) on both pre-computed and rebuilt schedules, plus
     held_equity_returns cash-conservation parity.
"""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest

import finance.import_levies as import_levies_mod
from analytics.mc.held_equity_returns import _assert_cash_conservation
from analytics.three_statement import (
    build_three_statement,
    build_three_statement_from_run,
    verify_three_statement_waterfall_tieout,
)
from finance.equity_distribution_v14_hydra import (
    EquityDistributionConfig,
    build_equity_distribution_schedule,
    calculate_equity_distribution_from_pipeline,
)
from finance.import_levies import (
    capex_uplift_lines_usd,
    compute_capex_uplift_usd,
    resolve_indirect_taxes,
)
from finance.irr import irr, npv
from finance.lk_statutory_ledger import (
    ImportInvoice,
    ProjectTaxScope,
    default_terms,
    import_ledger,
)


def _screening_module() -> Any:
    path = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "research"
        / "lk_statutory_2026_12_02"
        / "screening.py"
    )
    spec = importlib.util.spec_from_file_location("lk_statutory_screening", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lk_scope() -> ProjectTaxScope:
    return ProjectTaxScope(
        project_id="rem05-oracle",
        taxpayer_id="spv-lk-01",
        jurisdiction="LK",
        source_pack="lk_statutory_2026_12_02",
        applicability_reference="VAT Act s.6; SSCL Act No. 25 of 2022",
        complete_population_reference="synthetic-single-invoice-oracle",
        ordinary_single_business_no_relief=True,
    )


def test_import_levies_exact_parity_with_lk_statutory_ledger_1m_cif() -> None:
    """CIF=1,000,000, PAL=5%, SSCL=2.5%, VAT=18% -> total 285,750.00 across all 3 implementations."""
    cif_usd = 1_000_000.0
    indirect = resolve_indirect_taxes(
        {
            "taxes_indirect": {
                "import_share_pct": 1.0,
                "cid_pct": 0.0,
                "pal_pct": 0.05,
                "sscl_import_pct": 0.025,
                "vat_capex_pct": 0.18,
                "vat_on_duties": True,
                "vat_on_full_capex": False,
                "relief": {
                    "bonded_scheme": False,
                    "vat_capex_relieved": False,
                    "vat_opex_relieved": False,
                },
            }
        }
    )
    assert indirect is not None
    lines = capex_uplift_lines_usd(cif_usd, indirect)

    assert lines["cid_usd"] == 0.0
    assert lines["pal_usd"] == pytest.approx(50_000.0, abs=1e-12)
    assert lines["sscl_import_usd"] == pytest.approx(28_750.0, abs=1e-12)
    assert lines["vat_capex_usd"] == pytest.approx(207_000.0, abs=1e-12)
    assert lines["total_usd"] == pytest.approx(285_750.0, abs=1e-12)
    assert compute_capex_uplift_usd(cif_usd, indirect) == pytest.approx(
        285_750.0, abs=1e-12
    )
    assert cif_usd * indirect.duty_rate == pytest.approx(
        lines["cid_usd"] + lines["pal_usd"] + lines["sscl_import_usd"],
        rel=1e-12,
        abs=1e-12,
    )

    # Independent oracle 1: canonical exact-rational finance.lk_statutory_ledger.import_ledger
    ledger = import_ledger(
        _lk_scope(),
        [
            ImportInvoice(
                event_id="wtg-01",
                project_id="rem05-oracle",
                day=date(2026, 6, 1),
                hs_code="850231",
                origin="CN",
                cif_lkr=Fraction(1_000_000),
                duty_lkr=Fraction(0),
                cess_lkr=Fraction(0),
                pal_lkr=Fraction(50_000),
                excise_lkr=Fraction(0),
                surcharge_lkr=Fraction(0),
                vat_rate=Fraction(18, 100),
                sscl_rate=Fraction(25, 1000),
                recoverable_vat_fraction=Fraction(0),
                customs_evidence="Customs Tariff 2026 Ch.85 preamble pp.11-12",
                vat_evidence="VAT Act s.6; Act 14/2026",
                ordinary_valuation_no_suspension=True,
            )
        ],
    )
    row = ledger[0]
    assert float(row.tax_value_lkr) == pytest.approx(1_150_000.0, abs=1e-12)
    assert float(row.sscl_lkr) == pytest.approx(lines["sscl_import_usd"], abs=1e-12)
    assert float(row.vat_lkr) == pytest.approx(lines["vat_capex_usd"], abs=1e-12)
    assert float(row.net_acquisition_cost_lkr - Fraction(1_000_000)) == pytest.approx(
        lines["total_usd"], abs=1e-12
    )

    # Independent oracle 2: research screening rational oracle
    screen = _screening_module().import_value_and_cost(
        cif=Fraction(1_000_000),
        duty=Fraction(0),
        cess=Fraction(0),
        pal=Fraction(50_000),
        excise=Fraction(0),
        surcharge=Fraction(0),
        vat_rate=Fraction(18, 100),
        sscl_rate=Fraction(25, 1000),
        recoverable_vat_share=Fraction(0),
    )
    assert float(screen["sscl"]) == pytest.approx(lines["sscl_import_usd"], abs=1e-12)
    assert float(screen["vat"]) == pytest.approx(lines["vat_capex_usd"], abs=1e-12)
    assert float(
        screen["cost_excluding_recoverable_vat"] - Fraction(1_000_000)
    ) == pytest.approx(lines["total_usd"], abs=1e-12)


@pytest.mark.parametrize(
    ("cid_pct", "pal_pct", "sscl_pct", "vat_pct", "bonded", "vat_relieved"),
    [
        (0.10, 0.075, 0.025, 0.18, False, False),
        (0.20, 0.10, 0.025, 0.18, False, True),
        (0.10, 0.05, 0.025, 0.18, True, False),
        (0.10, 0.05, 0.025, 0.18, True, True),
        (0.0, 0.0, 0.025, 0.18, False, True),
    ],
)
def test_import_levies_grid_matches_statutory_ledger(
    cid_pct: float,
    pal_pct: float,
    sscl_pct: float,
    vat_pct: float,
    bonded: bool,
    vat_relieved: bool,
) -> None:
    """Every combination of CID, PAL, SSCL, VAT, bonded_scheme, and vat_capex_relieved matches import_ledger."""
    base_usd = 2_000_000.0
    share = 0.65
    cif = Fraction(1_300_000)
    indirect = resolve_indirect_taxes(
        {
            "taxes_indirect": {
                "import_share_pct": share,
                "cid_pct": cid_pct,
                "pal_pct": pal_pct,
                "sscl_import_pct": sscl_pct,
                "vat_capex_pct": vat_pct,
                "vat_on_duties": True,
                "vat_on_full_capex": False,
                "relief": {
                    "bonded_scheme": bonded,
                    "vat_capex_relieved": vat_relieved,
                },
            }
        }
    )
    assert indirect is not None
    lines = capex_uplift_lines_usd(base_usd, indirect)

    duty_lkr = Fraction(0) if bonded else cif * Fraction(str(cid_pct))
    pal_lkr = Fraction(0) if bonded else cif * Fraction(str(pal_pct))
    eff_vat_rate = Fraction(0) if vat_relieved else Fraction(str(vat_pct))
    eff_sscl_rate = Fraction(0) if bonded else Fraction(str(sscl_pct))
    ledger = import_ledger(
        _lk_scope(),
        [
            ImportInvoice(
                event_id="eq-01",
                project_id="rem05-oracle",
                day=date(2026, 7, 1),
                hs_code="85076090",
                origin="CN",
                cif_lkr=cif,
                duty_lkr=duty_lkr,
                cess_lkr=Fraction(0),
                pal_lkr=pal_lkr,
                excise_lkr=Fraction(0),
                surcharge_lkr=Fraction(0),
                vat_rate=eff_vat_rate,
                sscl_rate=eff_sscl_rate,
                recoverable_vat_fraction=Fraction(0),
                customs_evidence="Customs Tariff 2026 Ch.85",
                vat_evidence="VAT Act s.6",
                ordinary_valuation_no_suspension=True,
            )
        ],
    )
    row = ledger[0]
    assert lines["cid_usd"] == pytest.approx(float(duty_lkr), rel=1e-12, abs=1e-12)
    assert lines["pal_usd"] == pytest.approx(float(pal_lkr), rel=1e-12, abs=1e-12)
    assert lines["sscl_import_usd"] == pytest.approx(
        float(row.sscl_lkr), rel=1e-12, abs=1e-12
    )
    assert lines["vat_capex_usd"] == pytest.approx(
        float(row.vat_lkr), rel=1e-12, abs=1e-12
    )
    assert float(cif) * indirect.duty_rate == pytest.approx(
        lines["cid_usd"] + lines["pal_usd"] + lines["sscl_import_usd"],
        rel=1e-12,
        abs=1e-12,
    )


def test_import_levies_domestic_share_and_config_first_responsiveness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Domestic capex share receives no 10% CIF uplift, and uplift responds to governed terms."""
    indirect_full = resolve_indirect_taxes(
        {
            "taxes_indirect": {
                "import_share_pct": 0.60,
                "cid_pct": 0.10,
                "pal_pct": 0.05,
                "sscl_import_pct": 0.025,
                "vat_capex_pct": 0.18,
                "vat_on_duties": True,
                "vat_on_full_capex": True,
            }
        }
    )
    assert indirect_full is not None
    lines = capex_uplift_lines_usd(1_000_000.0, indirect_full)
    # Import share = 600k: CID=60k, PAL=30k, statutory import base = 1.10*600k + 90k = 750k.
    # Domestic share = 400k (no 10% uplift) -> VAT base = 750k + 400k = 1,150k -> VAT = 207k.
    assert lines["sscl_import_usd"] == pytest.approx(750_000.0 * 0.025, abs=1e-12)
    assert lines["vat_capex_usd"] == pytest.approx(1_150_000.0 * 0.18, abs=1e-12)

    # ARCH-01 responsiveness guard: shifting governed import_value_uplift from 11/10 to 12/10
    # shifts both SSCL, VAT, and duty_rate without any code edit.
    real_terms = default_terms()
    bumped_terms = replace(real_terms, import_value_uplift=Fraction(12, 10))
    monkeypatch.setattr(import_levies_mod, "default_terms", lambda: bumped_terms)
    lines_bumped = capex_uplift_lines_usd(1_000_000.0, indirect_full)
    # Statutory import base becomes 1.20*600k + 90k = 810k (+60k).
    assert lines_bumped["sscl_import_usd"] - lines["sscl_import_usd"] == pytest.approx(
        60_000.0 * 0.025, abs=1e-12
    )
    assert lines_bumped["vat_capex_usd"] - lines["vat_capex_usd"] == pytest.approx(
        60_000.0 * 0.18, abs=1e-12
    )
    assert indirect_full.duty_rate == pytest.approx(
        0.15 + (1.20 + 0.15) * 0.025, abs=1e-12
    )


@pytest.mark.parametrize(
    "bad_val",
    [
        True,
        False,
        np.bool_(True),
        float("nan"),
        float("inf"),
        float("-inf"),
        -0.01,
        1.0,
    ],
)
def test_import_levies_rejects_bool_nan_inf_and_out_of_range(bad_val: Any) -> None:
    """Strict fail-closed rejection on bool, np.bool_, NaN, Inf, and out-of-range rates."""
    with pytest.raises(ValueError, match="taxes_indirect"):
        resolve_indirect_taxes(
            {"taxes_indirect": {"import_share_pct": 0.5, "pal_pct": bad_val}}
        )
    if bad_val != 1.0:
        with pytest.raises(ValueError, match="taxes_indirect"):
            resolve_indirect_taxes(
                {"taxes_indirect": {"import_share_pct": bad_val, "pal_pct": 0.05}}
            )


def test_terminal_value_gross_and_next_line_net_of_dividend_wht_oracle() -> None:
    """Owner ruling (#2960): gross terminal_value_usd taxed at div_wht_rate + next-line net field."""
    base_cfg: Dict[str, Any] = {
        "tax": {
            "wht_on_dividends_enabled": True,
            "wht_on_dividends": 0.15,
        },
        "equity_distribution": {
            "scenario_name": "rem05-tv-wht-probe",
            "equity_investment_usd": 100.0,
            "terminal_value_usd": 100.0,
            "min_dscr_threshold": 0.0,
            "min_reserve_months": 0.0,
            "discount_rate": 0.10,
        },
    }
    rows = [{"year": 1, "cf_pre_debt": 50.0, "debt_service_total": 0.0}]

    res_wht = calculate_equity_distribution_from_pipeline(
        config=base_cfg, annual_rows=rows, debt_result={}
    )
    assert res_wht["success"] is True
    last_row = res_wht["annual_distributions"][-1]
    summary = res_wht["equity_summary"]

    # Closed-form hand check:
    # Operating distribution pre-WHT = 50.0 -> WHT = 7.5, net = 42.5
    # Terminal value gross = 100.0 -> WHT = 15.0, net = 85.0
    # Total WHT = 22.5, total net equity distribution = 127.5
    assert last_row["terminal_value_usd"] == pytest.approx(100.0, abs=1e-12)
    assert last_row["terminal_value_net_of_tax_usd"] == pytest.approx(85.0, abs=1e-12)
    assert last_row["terminal_value_wht_usd"] == pytest.approx(15.0, abs=1e-12)
    assert last_row["wht_on_dividends_usd"] == pytest.approx(22.5, abs=1e-12)
    assert last_row["equity_distribution_usd"] == pytest.approx(127.5, abs=1e-12)
    assert res_wht["equity_cashflows_usd"] == pytest.approx([-100.0, 127.5], abs=1e-12)

    # Exact adjacent field ordering: terminal_value_net_of_tax_usd MUST immediately follow terminal_value_usd
    row_keys = list(last_row.keys())
    tv_row_idx = row_keys.index("terminal_value_usd")
    assert row_keys[tv_row_idx + 1] == "terminal_value_net_of_tax_usd"

    sum_keys = list(summary.keys())
    tv_sum_idx = sum_keys.index("terminal_value_usd")
    assert sum_keys[tv_sum_idx + 1] == "terminal_value_net_of_tax_usd"
    assert summary["terminal_value_usd"] == pytest.approx(100.0, abs=1e-12)
    assert summary["terminal_value_net_of_tax_usd"] == pytest.approx(85.0, abs=1e-12)
    assert summary["terminal_value_wht_usd"] == pytest.approx(15.0, abs=1e-12)
    assert summary["total_wht_on_dividends_usd"] == pytest.approx(22.5, abs=1e-12)
    assert summary["total_equity_distributed_usd"] == pytest.approx(127.5, abs=1e-12)

    # Closed-form IRR & NPV check against finance.irr singleton:
    assert summary["equity_irr"] == pytest.approx(0.275, abs=1e-12)
    assert summary["equity_irr"] == pytest.approx(irr([-100.0, 127.5]), abs=1e-12)
    assert summary["equity_npv"] == pytest.approx(npv(0.10, [-100.0, 127.5]), abs=1e-12)

    # WHT disabled control: gross == net == 100.0, total distributed == 150.0
    cfg_no_wht = {
        **base_cfg,
        "tax": {"wht_on_dividends_enabled": False, "wht_on_dividends": 0.15},
    }
    res_no_wht = calculate_equity_distribution_from_pipeline(
        config=cfg_no_wht, annual_rows=rows, debt_result={}
    )
    last_no_wht = res_no_wht["annual_distributions"][-1]
    assert last_no_wht["terminal_value_usd"] == pytest.approx(100.0, abs=1e-12)
    assert last_no_wht["terminal_value_net_of_tax_usd"] == pytest.approx(
        100.0, abs=1e-12
    )
    assert last_no_wht["terminal_value_wht_usd"] == 0.0
    assert last_no_wht["wht_on_dividends_usd"] == 0.0
    assert last_no_wht["equity_distribution_usd"] == pytest.approx(150.0, abs=1e-12)


def test_terminal_value_wht_three_statement_and_cash_conservation_tieout() -> None:
    """Three-statement & held-equity conservation reconcile to 0.00 residual with terminal_value + WHT."""
    cfg: Dict[str, Any] = {
        "capex": {"usd_total": 1000.0},
        "fx": {"start_lkr_per_usd": 300.0},
        "tax": {
            "corporate_tax_rate": 0.30,
            "wht_on_dividends_enabled": True,
            "wht_on_dividends": 0.15,
        },
        "equity_distribution": {
            "scenario_name": "rem05-3s-tv-wht",
            "min_dscr_threshold": 1.10,
            "min_reserve_months": 6.0,
            "terminal_value_usd": 200.0,
            "discount_rate": 0.12,
        },
    }
    annual_rows = [
        {
            "year": 1,
            "fx_rate": 300.0,
            "revenue_lkr": 150_000.0,
            "opex_lkr": 30_000.0,
            "ebitda_lkr": 120_000.0,
            "total_depreciation_lkr": 150_000.0,
            "tax_lkr": 0.0,
            "interest_usd": 30.0,
            "debt_service_total": 230.0,
            "balloon_resolution": 0.0,
            "cf_pre_debt": 400.0,
            "dscr": 400.0 / 230.0,
        },
        {
            "year": 2,
            "fx_rate": 300.0,
            "revenue_lkr": 150_000.0,
            "opex_lkr": 30_000.0,
            "ebitda_lkr": 120_000.0,
            "total_depreciation_lkr": 150_000.0,
            "tax_lkr": 0.0,
            "interest_usd": 15.0,
            "debt_service_total": 215.0,
            "balloon_resolution": 0.0,
            "cf_pre_debt": 400.0,
            "dscr": 400.0 / 215.0,
        },
    ]
    debt_result = {
        "debt_total": 400.0,
        "max_debt_usd": 400.0,
        "total_idc": 0.0,
        "balloon_residual": 0.0,
        "construction_years": 0,
        "debt_outstanding": [200.0, 0.0],
    }

    ed = calculate_equity_distribution_from_pipeline(
        config=cfg, annual_rows=annual_rows, debt_result=debt_result
    )
    assert ed["success"] is True

    # 1. Held-equity signed cash conservation check:
    gap = _assert_cash_conservation(
        annual_distributions=ed["annual_distributions"],
        cashflows=ed["equity_cashflows_usd"],
        equity_investment_usd=600.0,
        construction_years=0,
        initial_dsra_usd=0.0,
        terminal_value_usd=200.0,
        role="rem05_tv_wht",
    )
    assert gap == pytest.approx(0.0, abs=1e-9)

    # 2. Direct build_three_statement + verify_three_statement_waterfall_tieout:
    ts_direct = build_three_statement(
        annual_rows,
        debt_drawn=400.0,
        balloon_residual=0.0,
        gross_capitalised_cost=1000.0,
        equity_rows=annual_rows,
        equity_schedule=ed["annual_distributions"],
    )
    assert ts_direct.tie_outs is not None
    assert ts_direct.tie_outs.all_pass is True
    assert ts_direct.tie_outs.max_abs_balance_residual == pytest.approx(0.0, abs=1e-9)
    assert ts_direct.tie_outs.max_abs_waterfall_residual == pytest.approx(0.0, abs=1e-9)
    verify_three_statement_waterfall_tieout(ts_direct, ed, opening_cash=0.0)
    assert ts_direct.cash_flow[-1].terminal_value_usd == pytest.approx(200.0, abs=1e-12)
    assert ts_direct.cash_flow[-1].terminal_value_net_of_tax_usd == pytest.approx(
        170.0, abs=1e-12
    )
    assert ts_direct.cash_flow[-1].terminal_value_wht_usd == pytest.approx(
        30.0, abs=1e-12
    )

    # 3. Fallback build_three_statement_from_run WITHOUT pre-populated equity_distribution
    # (exercises _resolve_equity_rows_and_schedule -> build_equity_distribution_schedule):
    ts_rebuilt = build_three_statement_from_run(
        {
            "annual_rows": annual_rows,
            "equity_rows": annual_rows,
            "debt_result": debt_result,
        },
        cfg,
    )
    assert ts_rebuilt is not None
    assert ts_rebuilt.tie_outs is not None
    assert ts_rebuilt.tie_outs.all_pass is True
    assert ts_rebuilt.tie_outs.max_abs_balance_residual == pytest.approx(0.0, abs=1e-9)
    verify_three_statement_waterfall_tieout(ts_rebuilt, ed, opening_cash=0.0)

    # 4. Direct build_equity_distribution_schedule call also populates gross & net terminal value:
    direct_sched = build_equity_distribution_schedule(
        annual_rows=annual_rows,
        debt_result=debt_result,
        distribution_config=EquityDistributionConfig(
            min_dscr_threshold=1.10,
            min_reserve_months=6.0,
            wht_on_dividends_enabled=True,
            wht_on_dividends_rate=0.20,
            terminal_value_usd=50.0,
        ),
    )
    assert direct_sched[-1]["terminal_value_usd"] == pytest.approx(50.0, abs=1e-12)
    assert direct_sched[-1]["terminal_value_net_of_tax_usd"] == pytest.approx(
        40.0, abs=1e-12
    )
    assert direct_sched[-1]["terminal_value_wht_usd"] == pytest.approx(10.0, abs=1e-12)
