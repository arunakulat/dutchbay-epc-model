"""Tests and independent exact-rational oracles for finance.multi_currency_ledger (#2632)."""

from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable

import pytest
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.multi_currency_ledger import (
    MULTI_CURRENCY_LEDGER_SCHEMA_ID,
    CrossFXQuote,
    CurrencyLeg,
    HedgeInstrumentSpec,
    InflationIndexedTariffSpec,
    MultiCurrencyLedgerError,
    MultiCurrencyLedgerSpec,
    NativeDebtTrancheSpec,
    TransactionFXQuote,
    _to_fraction,
    evaluate_multi_currency_ledger,
    evaluate_multi_currency_ledger_from_config,
    verify_multi_currency_ledger,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _canon_sha(mapping: dict[str, Any]) -> str:
    raw = json.dumps(
        mapping, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def test_three_currency_triplet_conservation_and_capex_exclusion() -> None:
    # Independent exact-rational TEST-01 oracle:
    # USD senior debt + EUR EPC/O&M + LKR inflation-indexed tariff revenue.
    fx_usd = {1: Fraction("334"), 2: Fraction("350")}
    fx_eur = {1: Fraction("360"), 2: Fraction("385")}
    cross_eur_usd = {p: fx_eur[p] / fx_usd[p] for p in (1, 2)}

    spec = MultiCurrencyLedgerSpec(
        periods=(2, 1),
        fx_quotes=(
            TransactionFXQuote(
                period=1,
                quote_currency="USD",
                numeraire_currency="LKR",
                numeraire_per_quote=334.0,
            ),
            TransactionFXQuote(
                period=2,
                quote_currency="USD",
                numeraire_currency="LKR",
                numeraire_per_quote=350.0,
            ),
            TransactionFXQuote(
                period=1,
                quote_currency="EUR",
                numeraire_currency="LKR",
                numeraire_per_quote=360.0,
            ),
            TransactionFXQuote(
                period=2,
                quote_currency="EUR",
                numeraire_currency="LKR",
                numeraire_per_quote=385.0,
            ),
            TransactionFXQuote(
                period=1,
                quote_currency="LKR",
                numeraire_currency="LKR",
                numeraire_per_quote=1.0,
            ),
        ),
        cross_fx_quotes=(
            CrossFXQuote(
                period=1,
                base_currency="EUR",
                quote_currency="USD",
                quote_per_base=float(cross_eur_usd[1]),
            ),
            CrossFXQuote(
                period=2,
                base_currency="EUR",
                quote_currency="USD",
                quote_per_base=float(cross_eur_usd[2]),
            ),
        ),
        tariffs=(
            InflationIndexedTariffSpec(
                tariff_id="ppa_lkr",
                billing_currency="LKR",
                base_tariff_per_mwh=50_000.0,
                base_period=1,
                cpi_index_by_period={1: 100.0, 2: 110.0},
                base_cpi_index=100.0,
                pass_through_share=0.5,
                generation_mwh_by_period={1: 1000.0, 2: 980.0},
            ),
        ),
        currency_legs=(
            CurrencyLeg(
                leg_id="eur_om",
                category="opex",
                currency_code="EUR",
                native_amounts_by_period={1: 10_000.0, 2: 12_000.0},
            ),
            CurrencyLeg(
                leg_id="lkr_tax",
                category="tax",
                currency_code="LKR",
                native_amounts_by_period={1: 2_000_000.0, 2: 2_500_000.0},
            ),
            CurrencyLeg(
                leg_id="eur_epc",
                category="capex",
                currency_code="EUR",
                native_amounts_by_period={1: 50_000.0},
            ),
        ),
        debt_tranches=(
            NativeDebtTrancheSpec(
                tranche_id="f5_01_dfi_usd",
                tranche_role="senior_debt",
                denomination_currency="USD",
                principal_repayment_native_by_period={1: 20_000.0, 2: 25_000.0},
                interest_native_by_period={1: 5_000.0, 2: 4_000.0},
                fees_native_by_period={1: 500.0},
                tranche_family="F5-01",
            ),
            NativeDebtTrancheSpec(
                tranche_id="f5_02_lkr_bank",
                tranche_role="senior_debt",
                denomination_currency="LKR",
                principal_repayment_native_by_period={1: 1_000_000.0, 2: 1_000_000.0},
                interest_native_by_period={1: 300_000.0, 2: 250_000.0},
                tranche_family="F5-02",
            ),
        ),
    )

    res = verify_multi_currency_ledger(evaluate_multi_currency_ledger(spec))
    assert res.schema_id == MULTI_CURRENCY_LEDGER_SCHEMA_ID
    assert res.numeraire_currency == "LKR"
    assert res.reporting_currency == "USD"
    assert res.lkr_primary_compliant is True
    assert res.periods == (1, 2)
    assert res.max_conservation_residual_numeraire == 0.0
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert res.f5_02_native_tranche_terms_admitted is False
    assert res.f5_01_f5_02_netted is False
    assert res.t7_2295_structural_only is True
    assert res.release_authorized is False
    assert len(res.tranche_schedules) == 2
    assert {ts.tranche_family for ts in res.tranche_schedules} == {"F5-01", "F5-02"}

    # Independent pure-Fraction verification per period (and CAPEX excluded from CFADS).
    exp_rev_1 = Fraction(1000) * Fraction(50_000) * Fraction(1)
    exp_rev_2 = (
        Fraction(980)
        * Fraction(50_000)
        * (Fraction(1) + Fraction("0.5") * Fraction("0.1"))
    )
    exp_opex_1 = Fraction(10_000) * fx_eur[1]
    exp_opex_2 = Fraction(12_000) * fx_eur[2]
    exp_tax_1 = Fraction(2_000_000)
    exp_tax_2 = Fraction(2_500_000)
    exp_capex_1 = Fraction(50_000) * fx_eur[1]
    exp_cfads_1 = exp_rev_1 - exp_opex_1 - exp_tax_1
    exp_cfads_2 = exp_rev_2 - exp_opex_2 - exp_tax_2
    exp_ds_1 = Fraction(25_500) * fx_usd[1] + Fraction(1_300_000)
    exp_ds_2 = Fraction(29_000) * fx_usd[2] + Fraction(1_250_000)

    r1, r2 = res.period_rows
    assert r1.revenue_numeraire == pytest.approx(float(exp_rev_1))
    assert r1.capex_numeraire == pytest.approx(float(exp_capex_1))
    assert r1.cfads_numeraire == pytest.approx(float(exp_cfads_1))
    assert r1.debt_service_numeraire == pytest.approx(float(exp_ds_1))
    assert r1.cfads_reporting == pytest.approx(float(exp_cfads_1 / fx_usd[1]))
    assert r2.revenue_numeraire == pytest.approx(float(exp_rev_2))
    assert r2.cfads_numeraire == pytest.approx(float(exp_cfads_2))
    assert r2.debt_service_numeraire == pytest.approx(float(exp_ds_2))
    assert res.total_cfads_numeraire == pytest.approx(float(exp_cfads_1 + exp_cfads_2))
    assert res.total_capex_numeraire == pytest.approx(float(exp_capex_1))


def test_forward_lock_in_invariance_and_unhedged_responsiveness() -> None:
    strike = Fraction(340)
    points = Fraction(5)
    notional = Fraction(100_000)
    locked_rate = strike + points

    effective_costs: list[float] = []
    unhedged_cfads: list[float] = []
    for spot_val in (310.0, 340.0, 390.0):
        base_kwargs: dict[str, Any] = {
            "periods": (1,),
            "fx_quotes": (
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=spot_val,
                ),
            ),
            "currency_legs": (
                CurrencyLeg(
                    leg_id="rev",
                    category="revenue",
                    currency_code="LKR",
                    native_amounts_by_period={1: 100_000_000.0},
                ),
                CurrencyLeg(
                    leg_id="usd_opex",
                    category="opex",
                    currency_code="USD",
                    native_amounts_by_period={1: float(notional)},
                ),
            ),
        }
        unhedged = evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(**base_kwargs)
        )
        hedged = evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(
                **base_kwargs,
                hedges=(
                    HedgeInstrumentSpec(
                        hedge_id="fwd_buy",
                        instrument_type="forward",
                        direction="buy_underlying",
                        underlying_currency="USD",
                        settlement_currency="LKR",
                        notional_by_period={1: float(notional)},
                        strike_numeraire_per_underlying=float(strike),
                        forward_points_numeraire_per_underlying=float(points),
                    ),
                ),
            )
        )
        row = hedged.period_rows[0]
        effective_outflow = row.opex_numeraire - row.net_hedge_impact_numeraire
        assert effective_outflow == pytest.approx(float(notional * locked_rate))
        effective_costs.append(effective_outflow)
        unhedged_cfads.append(unhedged.period_rows[0].cfads_numeraire)

    # Zero variance across spot path for hedged cost; unhedged responds to spot.
    assert max(effective_costs) - min(effective_costs) == 0.0
    assert unhedged_cfads[0] > unhedged_cfads[1] > unhedged_cfads[2]

    # Sell-underlying forward locks inflow at N * (strike + points).
    sell_res = evaluate_multi_currency_ledger(
        MultiCurrencyLedgerSpec(
            periods=(1,),
            fx_quotes=(
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=355.0,
                ),
            ),
            currency_legs=(
                CurrencyLeg(
                    leg_id="usd_rev",
                    category="revenue",
                    currency_code="USD",
                    native_amounts_by_period={1: 100_000.0},
                ),
            ),
            hedges=(
                HedgeInstrumentSpec(
                    hedge_id="fwd_sell",
                    instrument_type="forward",
                    direction="sell_underlying",
                    underlying_currency="USD",
                    settlement_currency="USD",
                    notional_by_period={1: 100_000.0},
                    strike_numeraire_per_underlying=340.0,
                    forward_points_numeraire_per_underlying=5.0,
                ),
            ),
        )
    )
    sr = sell_res.period_rows[0]
    assert sr.revenue_numeraire + sr.net_hedge_impact_numeraire == pytest.approx(
        float(notional * locked_rate)
    )


def test_ccs_collar_and_inflation_pass_through_oracles() -> None:
    # Cross-currency swap exact Fraction check (buy & sell directions + bps fee above CFADS).
    ccs_res = evaluate_multi_currency_ledger(
        MultiCurrencyLedgerSpec(
            periods=(1, 2),
            fx_quotes=(
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=350.0,
                ),
                TransactionFXQuote(
                    period=2,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=360.0,
                ),
            ),
            hedges=(
                HedgeInstrumentSpec(
                    hedge_id="ccs_1",
                    instrument_type="cross_currency_swap",
                    direction="buy_underlying",
                    underlying_currency="USD",
                    settlement_currency="LKR",
                    notional_by_period={1: 1_000_000.0, 2: 0.0},
                    strike_numeraire_per_underlying=334.0,
                    swap_fixed_pay_rate_annual=0.12,
                    swap_fixed_receive_rate_annual=0.05,
                    swap_fee_bps_annual=25.0,
                    principal_exchange_by_period={1: 200_000.0},
                ),
            ),
        )
    )
    exp_recv = Fraction(1_000_000) * Fraction("0.05") * Fraction(350)
    exp_pay = Fraction(1_000_000) * Fraction(334) * Fraction("0.12")
    exp_princ = Fraction(200_000) * (Fraction(350) - Fraction(334))
    exp_fee = Fraction(1_000_000) * Fraction(334) * Fraction(25, 10_000)
    cr1, cr2 = ccs_res.period_rows
    assert cr1.gross_hedge_payoff_numeraire == pytest.approx(
        float((exp_recv - exp_pay) + exp_princ)
    )
    assert cr1.explicit_hedge_cost_numeraire == pytest.approx(float(exp_fee))
    assert cr1.cfads_numeraire == pytest.approx(
        float((exp_recv - exp_pay) + exp_princ - exp_fee)
    )
    assert cr2.gross_hedge_payoff_numeraire == 0.0

    # Collar payoff envelope oracle across S < floor, floor <= S <= cap, S > cap.
    floor, cap, prem, n = 330.0, 360.0, 2.0, 10_000.0
    for direction in ("buy_underlying", "sell_underlying"):
        for spot_val, expected_eff_rate in (
            (310.0, floor),
            (345.0, 345.0),
            (390.0, cap),
        ):
            leg_cat = "opex" if direction == "buy_underlying" else "revenue"
            c_res = evaluate_multi_currency_ledger(
                MultiCurrencyLedgerSpec(
                    periods=(1,),
                    fx_quotes=(
                        TransactionFXQuote(
                            period=1,
                            quote_currency="USD",
                            numeraire_currency="LKR",
                            numeraire_per_quote=spot_val,
                        ),
                    ),
                    currency_legs=(
                        CurrencyLeg(
                            leg_id="leg",
                            category=leg_cat,  # type: ignore[arg-type]
                            currency_code="USD",
                            native_amounts_by_period={1: n},
                        ),
                    ),
                    hedges=(
                        HedgeInstrumentSpec(
                            hedge_id="col",
                            instrument_type="collar",
                            direction=direction,
                            underlying_currency="USD",
                            settlement_currency="LKR",
                            notional_by_period={1: n},
                            collar_floor_numeraire_per_underlying=floor,
                            collar_cap_numeraire_per_underlying=cap,
                            collar_premium_numeraire_per_underlying=prem,
                        ),
                    ),
                )
            )
            row = c_res.period_rows[0]
            assert row.explicit_hedge_cost_numeraire == pytest.approx(n * prem)
            if direction == "buy_underlying":
                assert (
                    row.opex_numeraire - row.gross_hedge_payoff_numeraire
                    == pytest.approx(n * expected_eff_rate)
                )
            else:
                assert (
                    row.revenue_numeraire + row.gross_hedge_payoff_numeraire
                    == pytest.approx(n * expected_eff_rate)
                )

    # Inflation pass-through oracle for {0.0, 0.5, 1.0}.
    for share, exp_ratio in (
        (0.0, Fraction(1)),
        (0.5, Fraction("1.1")),
        (1.0, Fraction("1.2")),
    ):
        t_res = evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(
                periods=(1,),
                fx_quotes=(
                    TransactionFXQuote(
                        period=1,
                        quote_currency="USD",
                        numeraire_currency="LKR",
                        numeraire_per_quote=334.0,
                    ),
                ),
                tariffs=(
                    InflationIndexedTariffSpec(
                        tariff_id="t",
                        billing_currency="LKR",
                        base_tariff_per_mwh=10_000.0,
                        base_period=0,
                        cpi_index_by_period={1: 120.0},
                        base_cpi_index=100.0,
                        pass_through_share=share,
                        generation_mwh_by_period={1: 500.0},
                    ),
                ),
            )
        )
        assert t_res.total_revenue_numeraire == pytest.approx(
            float(Fraction(500) * Fraction(10_000) * exp_ratio)
        )


def test_governance_hostile_inputs_and_config_entry() -> None:
    # Triangular FX arbitrage inconsistency fails closed.
    with pytest.raises(MultiCurrencyLedgerError, match="triangular"):
        evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(
                periods=(1,),
                fx_quotes=(
                    TransactionFXQuote(
                        period=1,
                        quote_currency="USD",
                        numeraire_currency="LKR",
                        numeraire_per_quote=334.0,
                    ),
                    TransactionFXQuote(
                        period=1,
                        quote_currency="EUR",
                        numeraire_currency="LKR",
                        numeraire_per_quote=360.0,
                    ),
                ),
                cross_fx_quotes=(
                    CrossFXQuote(
                        period=1,
                        base_currency="EUR",
                        quote_currency="USD",
                        quote_per_base=1.25,
                    ),
                ),
            )
        )

    # F5-02 authenticated_term_sheet refused under #1110 / #2295 T7 HOLD.
    with pytest.raises(MultiCurrencyLedgerError, match="F5-02"):
        evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(
                periods=(1,),
                allow_authenticated_admission=True,
                debt_tranches=(
                    NativeDebtTrancheSpec(
                        tranche_id="t_f502",
                        tranche_role="senior_debt",
                        denomination_currency="LKR",
                        principal_repayment_native_by_period={1: 100.0},
                        interest_native_by_period={1: 10.0},
                        term_sheet_evidence_status="authenticated_term_sheet",
                        tranche_family="F5-02",
                        authenticated_evidence_sha256="a" * 64,
                    ),
                ),
            )
        )

    # Non-F5-02 authenticated_term_sheet requires explicit flag + 64-hex hash.
    with pytest.raises(MultiCurrencyLedgerError, match="allow_authenticated_admission"):
        evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(
                periods=(1,),
                debt_tranches=(
                    NativeDebtTrancheSpec(
                        tranche_id="t_std",
                        tranche_role="senior_debt",
                        denomination_currency="LKR",
                        principal_repayment_native_by_period={1: 100.0},
                        interest_native_by_period={1: 10.0},
                        term_sheet_evidence_status="authenticated_term_sheet",
                    ),
                ),
            )
        )

    # Non-LKR numeraire refused unless sandbox flag explicitly set.
    with pytest.raises(MultiCurrencyLedgerError, match="numeraire_currency"):
        evaluate_multi_currency_ledger(
            MultiCurrencyLedgerSpec(numeraire_currency="USD", periods=(1,))
        )
    sb_res = evaluate_multi_currency_ledger(
        MultiCurrencyLedgerSpec(
            numeraire_currency="USD",
            reporting_currency="USD",
            allow_non_lkr_numeraire_sandbox=True,
            periods=(1,),
        )
    )
    assert sb_res.lkr_primary_compliant is False

    # Config-driven evaluation (MappingProxyType & OmegaConf DictConfig).
    cfg_raw = MappingProxyType(
        {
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
                    "native_amounts_by_period": {1: 1_000_000.0},
                }
            ],
        }
    )
    cfg_res = evaluate_multi_currency_ledger_from_config(cfg_raw)
    assert cfg_res.total_revenue_numeraire == pytest.approx(1_000_000.0)
    assert evaluate_multi_currency_ledger_from_config(
        OmegaConf.create(
            {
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
            }
        )
    ).periods == (1,)

    # Hostile config / schema / verify tamper controls.
    bad_cfgs: tuple[Any, ...] = (
        "bad",
        {"enabled": "yes", "periods": [1]},
        {"periods": []},
    )
    for bad_cfg in bad_cfgs:
        with pytest.raises(MultiCurrencyLedgerError):
            evaluate_multi_currency_ledger_from_config(bad_cfg)

    for bad_fn in (
        lambda: TransactionFXQuote(
            period=1,
            quote_currency="usd",
            numeraire_currency="LKR",
            numeraire_per_quote=334.0,
        ),
        lambda: TransactionFXQuote(
            period=1,
            quote_currency="LKR",
            numeraire_currency="LKR",
            numeraire_per_quote=2.0,
        ),
        lambda: TransactionFXQuote(
            period=1,
            quote_currency="USD",
            numeraire_currency="LKR",
            numeraire_per_quote=True,
        ),
        lambda: TransactionFXQuote(
            period=1,
            quote_currency="USD",
            numeraire_currency="LKR",
            numeraire_per_quote=-1.0,
        ),
        lambda: CrossFXQuote(
            period=1,
            base_currency="USD",
            quote_currency="USD",
            quote_per_base=1.5,
        ),
        lambda: CrossFXQuote(
            period=1,
            base_currency="USD",
            quote_currency="EUR",
            quote_per_base=float("nan"),
        ),
        lambda: CurrencyLeg(
            leg_id="x",
            category="opex",
            currency_code="USD",
            native_amounts_by_period={1: -5.0},
        ),
        lambda: CurrencyLeg(
            leg_id=" ",
            category="opex",
            currency_code="USD",
            native_amounts_by_period={1: 5.0},
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="bad_fwd",
            instrument_type="forward",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 100.0},
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="bad_fwd_pts",
            instrument_type="forward",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 100.0},
            strike_numeraire_per_underlying=10.0,
            forward_points_numeraire_per_underlying=-20.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="bad_col",
            instrument_type="collar",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 100.0},
            collar_floor_numeraire_per_underlying=360.0,
            collar_cap_numeraire_per_underlying=330.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="bad_ccs",
            instrument_type="cross_currency_swap",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 100.0},
        ),
        lambda: NativeDebtTrancheSpec(
            tranche_id="neg",
            tranche_role="senior_debt",
            denomination_currency="USD",
            principal_repayment_native_by_period={1: -10.0},
            interest_native_by_period={},
        ),
        lambda: NativeDebtTrancheSpec(
            tranche_id="bad_sha",
            tranche_role="senior_debt",
            denomination_currency="USD",
            principal_repayment_native_by_period={1: 10.0},
            interest_native_by_period={},
            authenticated_evidence_sha256="not-hex",
        ),
    ):
        with pytest.raises(ValidationError):
            bad_fn()

    # Duplicate periods, missing FX quote, out-of-scope period, missing CPI.
    for bad_spec in (
        MultiCurrencyLedgerSpec(periods=(1, 1)),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            currency_legs=(
                CurrencyLeg(
                    leg_id="a",
                    category="opex",
                    currency_code="EUR",
                    native_amounts_by_period={1: 10.0},
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            currency_legs=(
                CurrencyLeg(
                    leg_id="a",
                    category="opex",
                    currency_code="LKR",
                    native_amounts_by_period={2: 10.0},
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            tariffs=(
                InflationIndexedTariffSpec(
                    tariff_id="t",
                    billing_currency="LKR",
                    base_tariff_per_mwh=10.0,
                    base_period=0,
                    cpi_index_by_period={},
                    base_cpi_index=100.0,
                    pass_through_share=0.5,
                    generation_mwh_by_period={1: 10.0},
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            currency_legs=(
                CurrencyLeg(
                    leg_id="Dup",
                    category="opex",
                    currency_code="LKR",
                    native_amounts_by_period={1: 1.0},
                ),
                CurrencyLeg(
                    leg_id="dup",
                    category="opex",
                    currency_code="LKR",
                    native_amounts_by_period={1: 1.0},
                ),
            ),
        ),
    ):
        with pytest.raises(MultiCurrencyLedgerError):
            evaluate_multi_currency_ledger(bad_spec)

    # _to_fraction hostile guards + verify_multi_currency_ledger tamper controls.
    assert _to_fraction(Decimal("1.5"), "d") == Fraction(3, 2)
    for bad_num in (True, float("nan"), Decimal("NaN"), "1.5"):
        with pytest.raises(MultiCurrencyLedgerError):
            _to_fraction(bad_num, "x")

    base_map = cfg_res.model_dump(mode="json")
    tamper_cases: tuple[tuple[Callable[[dict[str, Any]], Any], bool], ...] = (
        (lambda d: d.__setitem__("ledger_sha256", "0" * 64), False),
        (lambda d: d.__setitem__("hold_union", ["F-5"]), True),
        (lambda d: d.__setitem__("non_reliance_notice", "BAD"), True),
        (lambda d: d.__setitem__("f5_02_native_tranche_terms_admitted", True), True),
        (lambda d: d.__setitem__("f5_01_f5_02_netted", True), True),
        (lambda d: d.__setitem__("t7_2295_structural_only", False), True),
        (lambda d: d.__setitem__("release_authorized", True), True),
        (lambda d: d.__setitem__("max_conservation_residual_numeraire", 1.0), True),
        (
            lambda d: d["period_rows"][0].__setitem__("cfads_numeraire", 999.0),
            True,
        ),
    )
    for mutate, recompute in tamper_cases:
        tampered = copy.deepcopy(base_map)
        mutate(tampered)
        if recompute:
            tampered["ledger_sha256"] = _canon_sha(
                {k: v for k, v in tampered.items() if k != "ledger_sha256"}
            )
        with pytest.raises(MultiCurrencyLedgerError):
            verify_multi_currency_ledger(tampered)

    with pytest.raises(MultiCurrencyLedgerError, match="mapping"):
        verify_multi_currency_ledger("bad")  # type: ignore[arg-type]


def test_default_lender_scenario_kpis_unchanged() -> None:
    from analytics.pipeline_v14_enhanced import run_v14_pipeline

    out_a = run_v14_pipeline(LENDER_SCENARIO, validation_mode="strict")
    out_b = run_v14_pipeline(LENDER_SCENARIO, validation_mode="strict")
    assert out_a["status"] == "success"
    assert out_a["kpis"] == out_b["kpis"]
    assert isinstance(out_a["kpis"]["project_irr"], float)
    assert isinstance(out_a["kpis"]["min_dscr"], float)


def test_branch_edge_guards_and_ccs_sell() -> None:
    # _to_fraction Fraction passthrough & CCS sell-underlying principal exchange.
    assert _to_fraction(Fraction(2, 3), "f") == Fraction(2, 3)
    ccs_sell = evaluate_multi_currency_ledger(
        MultiCurrencyLedgerSpec(
            periods=(1,),
            fx_quotes=(
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=350.0,
                ),
            ),
            hedges=(
                HedgeInstrumentSpec(
                    hedge_id="ccs_sell",
                    instrument_type="cross_currency_swap",
                    direction="sell_underlying",
                    underlying_currency="USD",
                    settlement_currency="LKR",
                    notional_by_period={1: 10_000.0},
                    strike_numeraire_per_underlying=334.0,
                    swap_fixed_pay_rate_annual=0.05,
                    swap_fixed_receive_rate_annual=0.08,
                    swap_fee_bps_annual=10.0,
                    principal_exchange_by_period={1: 5_000.0},
                ),
            ),
        )
    )
    # Independent exact-rational oracle for CCS sell_underlying (C1-D-01):
    # recv numeraire fixed leg (N * x0 * recv_rate), pay foreign fixed leg (N * pay_rate * spot).
    exp_sell_recv = Fraction(10_000) * Fraction(334) * Fraction("0.08")
    exp_sell_pay = Fraction(10_000) * Fraction("0.05") * Fraction(350)
    exp_sell_princ = Fraction(5_000) * (Fraction(334) - Fraction(350))
    exp_sell_fee = Fraction(10_000) * Fraction(334) * Fraction(10, 10_000)
    exp_sell_gross = (exp_sell_recv - exp_sell_pay) + exp_sell_princ
    sell_row = ccs_sell.period_rows[0]
    assert sell_row.gross_hedge_payoff_numeraire == pytest.approx(float(exp_sell_gross))
    assert sell_row.explicit_hedge_cost_numeraire == pytest.approx(float(exp_sell_fee))
    assert sell_row.net_hedge_impact_numeraire == pytest.approx(
        float(exp_sell_gross - exp_sell_fee)
    )
    assert sell_row.cfads_numeraire == pytest.approx(
        float(exp_sell_gross - exp_sell_fee)
    )

    # Validation branches across TransactionFXQuote, Tariff, Leg, Hedge, Tranche, Spec.
    for bad_builder in (
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=True,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id=" ",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=-1.0,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=0.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=100.0,
            pass_through_share=1.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=0,
            cpi_index_by_period={1: 0.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        ),
        lambda: InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=0,
            cpi_index_by_period={1: 100.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: -5.0},
        ),
        lambda: CurrencyLeg(
            leg_id="l",
            category="opex",
            currency_code="LKR",
            native_amounts_by_period="not-a-map",  # type: ignore[arg-type]
        ),
        lambda: CurrencyLeg(
            leg_id="l",
            category="opex",
            currency_code="LKR",
            native_amounts_by_period={"1": 10.0},  # type: ignore[dict-item]
        ),
        lambda: CurrencyLeg(
            leg_id="l",
            category="opex",
            currency_code="LKR",
            native_amounts_by_period={1: True},
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="h",
            instrument_type="forward",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 10.0},
            strike_numeraire_per_underlying=True,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id=" ",
            instrument_type="forward",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 10.0},
            strike_numeraire_per_underlying=334.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="h",
            instrument_type="forward",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: -10.0},
            strike_numeraire_per_underlying=334.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="h",
            instrument_type="cross_currency_swap",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 10.0},
            principal_exchange_by_period={1: -1.0},
            strike_numeraire_per_underlying=334.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="h",
            instrument_type="cross_currency_swap",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 10.0},
            strike_numeraire_per_underlying=334.0,
            swap_fee_bps_annual=-1.0,
        ),
        lambda: HedgeInstrumentSpec(
            hedge_id="h",
            instrument_type="collar",
            underlying_currency="USD",
            settlement_currency="LKR",
            notional_by_period={1: 10.0},
            collar_floor_numeraire_per_underlying=330.0,
            collar_cap_numeraire_per_underlying=360.0,
            collar_premium_numeraire_per_underlying=-1.0,
        ),
        lambda: NativeDebtTrancheSpec(
            tranche_id=" ",
            tranche_role="senior_debt",
            denomination_currency="USD",
            principal_repayment_native_by_period={},
            interest_native_by_period={},
        ),
        lambda: MultiCurrencyLedgerSpec(numeraire_currency="usd", periods=(1,)),
        lambda: CrossFXQuote(
            period=1,
            base_currency="USD",
            quote_currency="EUR",
            quote_per_base=-1.0,
        ),
    ):
        with pytest.raises(ValidationError):
            bad_builder()

    # _build_fx_table & non-spec & tuple-config & row-residual guards.
    with pytest.raises(MultiCurrencyLedgerError, match="MultiCurrencyLedgerSpec"):
        evaluate_multi_currency_ledger("bad")  # type: ignore[arg-type]

    for bad_fx_spec in (
        MultiCurrencyLedgerSpec(
            periods=(1,),
            fx_quotes=(
                TransactionFXQuote(
                    period=2,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=334.0,
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            fx_quotes=(
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="EUR",
                    numeraire_per_quote=0.9,
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            fx_quotes=(
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=334.0,
                ),
                TransactionFXQuote(
                    period=1,
                    quote_currency="USD",
                    numeraire_currency="LKR",
                    numeraire_per_quote=335.0,
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            cross_fx_quotes=(
                CrossFXQuote(
                    period=2,
                    base_currency="EUR",
                    quote_currency="USD",
                    quote_per_base=1.1,
                ),
            ),
        ),
        MultiCurrencyLedgerSpec(
            periods=(1,),
            cross_fx_quotes=(
                CrossFXQuote(
                    period=1,
                    base_currency="EUR",
                    quote_currency="USD",
                    quote_per_base=1.1,
                ),
            ),
        ),
    ):
        with pytest.raises(MultiCurrencyLedgerError):
            evaluate_multi_currency_ledger(bad_fx_spec)

    # Tuple passthrough inside evaluate_multi_currency_ledger_from_config.
    t_res = evaluate_multi_currency_ledger_from_config(
        {
            "periods": (1,),
            "fx_quotes": (
                {
                    "period": 1,
                    "quote_currency": "USD",
                    "numeraire_currency": "LKR",
                    "numeraire_per_quote": 334.0,
                },
            ),
        }
    )
    assert t_res.periods == (1,)

    # Tampered row conservation_residual_numeraire rejected by verify_multi_currency_ledger.
    bad_row_res = t_res.model_dump(mode="json")
    bad_row_res["period_rows"][0]["conservation_residual_numeraire"] = 1.0
    bad_row_res["ledger_sha256"] = _canon_sha(
        {k: v for k, v in bad_row_res.items() if k != "ledger_sha256"}
    )
    with pytest.raises(MultiCurrencyLedgerError, match="conservation_residual"):
        verify_multi_currency_ledger(bad_row_res)


def test_billion_lkr_scale_roundtrip_and_cycle2_verifier_hardening() -> None:
    # C1-D-03: billion-LKR project scale with non-dyadic FX 333.79 & 361.47.
    big_spec = MultiCurrencyLedgerSpec(
        periods=(1, 2),
        fx_quotes=(
            TransactionFXQuote(
                period=1,
                quote_currency="USD",
                numeraire_currency="LKR",
                numeraire_per_quote=333.79,
            ),
            TransactionFXQuote(
                period=2,
                quote_currency="USD",
                numeraire_currency="LKR",
                numeraire_per_quote=347.14,
            ),
            TransactionFXQuote(
                period=1,
                quote_currency="EUR",
                numeraire_currency="LKR",
                numeraire_per_quote=361.47,
            ),
            TransactionFXQuote(
                period=2,
                quote_currency="EUR",
                numeraire_currency="LKR",
                numeraire_per_quote=375.93,
            ),
        ),
        currency_legs=(
            CurrencyLeg(
                leg_id="ppa_rev",
                category="revenue",
                currency_code="LKR",
                native_amounts_by_period={1: 8_500_000_000.0, 2: 8_700_000_000.0},
            ),
            CurrencyLeg(
                leg_id="eur_om",
                category="opex",
                currency_code="EUR",
                native_amounts_by_period={1: 1_200_000.0, 2: 1_250_000.0},
            ),
            CurrencyLeg(
                leg_id="lkr_tax",
                category="tax",
                currency_code="LKR",
                native_amounts_by_period={1: 450_000_000.0, 2: 470_000_000.0},
            ),
            CurrencyLeg(
                leg_id="capex_usd",
                category="capex",
                currency_code="USD",
                native_amounts_by_period={1: 12_000_000.0},
            ),
        ),
        hedges=(
            HedgeInstrumentSpec(
                hedge_id="fwd_eur",
                instrument_type="forward",
                direction="buy_underlying",
                underlying_currency="EUR",
                settlement_currency="LKR",
                notional_by_period={1: 1_200_000.0, 2: 1_250_000.0},
                strike_numeraire_per_underlying=360.0,
                forward_points_numeraire_per_underlying=4.5,
            ),
        ),
        debt_tranches=(
            NativeDebtTrancheSpec(
                tranche_id="t_f501_usd",
                tranche_role="senior_debt",
                denomination_currency="USD",
                principal_repayment_native_by_period={1: 30_000_000.0, 2: 30_000_000.0},
                interest_native_by_period={1: 6_000_000.0, 2: 5_000_000.0},
                fees_native_by_period={1: 150_000.0},
                tranche_family="F5-01",
            ),
            NativeDebtTrancheSpec(
                tranche_id="t_f502_lkr",
                tranche_role="senior_debt",
                denomination_currency="LKR",
                principal_repayment_native_by_period={
                    1: 13_500_000_000.0,
                    2: 13_500_000_000.0,
                },
                interest_native_by_period={1: 3_100_000_000.0, 2: 2_800_000_000.0},
                tranche_family="F5-02",
            ),
        ),
    )
    big_res = evaluate_multi_currency_ledger(big_spec)
    big_roundtrip = json.loads(json.dumps(big_res.model_dump(mode="json")))
    verified_big = verify_multi_currency_ledger(big_roundtrip)
    assert verified_big.max_conservation_residual_numeraire == 0.0
    assert verified_big.total_debt_service_numeraire > 2.7e10

    # N2 & N4 & A2639-03(v): base_period CPI mismatch, duplicate/inverse cross quotes, enabled=False.
    with pytest.raises(ValidationError, match="base_cpi_index"):
        InflationIndexedTariffSpec(
            tariff_id="t",
            billing_currency="LKR",
            base_tariff_per_mwh=10.0,
            base_period=1,
            cpi_index_by_period={1: 105.0},
            base_cpi_index=100.0,
            pass_through_share=0.5,
            generation_mwh_by_period={1: 10.0},
        )
    for bad_cross in (
        (
            CrossFXQuote(
                period=1, base_currency="EUR", quote_currency="USD", quote_per_base=1.1
            ),
            CrossFXQuote(
                period=1, base_currency="EUR", quote_currency="USD", quote_per_base=1.1
            ),
        ),
        (
            CrossFXQuote(
                period=1, base_currency="EUR", quote_currency="USD", quote_per_base=1.1
            ),
            CrossFXQuote(
                period=1,
                base_currency="USD",
                quote_currency="EUR",
                quote_per_base=1.0 / 1.1,
            ),
        ),
    ):
        with pytest.raises(MultiCurrencyLedgerError, match="cross FX quote"):
            evaluate_multi_currency_ledger(
                MultiCurrencyLedgerSpec(
                    periods=(1,),
                    fx_quotes=(
                        TransactionFXQuote(
                            period=1,
                            quote_currency="USD",
                            numeraire_currency="LKR",
                            numeraire_per_quote=330.0,
                        ),
                        TransactionFXQuote(
                            period=1,
                            quote_currency="EUR",
                            numeraire_currency="LKR",
                            numeraire_per_quote=363.0,
                        ),
                    ),
                    cross_fx_quotes=bad_cross,
                )
            )
    with pytest.raises(MultiCurrencyLedgerError, match="enabled must be True"):
        evaluate_multi_currency_ledger_from_config({"enabled": False, "periods": [1]})

    # C1-D-02 & A2639-01/02: re-signed tampered payloads rejected by verify_multi_currency_ledger.
    base_map = big_res.model_dump(mode="json")

    def _resign(payload: dict[str, Any]) -> dict[str, Any]:
        payload["ledger_sha256"] = _canon_sha(
            {k: v for k, v in payload.items() if k != "ledger_sha256"}
        )
        return payload

    verifier_tampers: tuple[Callable[[dict[str, Any]], Any], ...] = (
        lambda d: d["tranche_schedules"][1].__setitem__(
            "term_sheet_evidence_status", "authenticated_term_sheet"
        ),
        lambda d: d["tranche_schedules"][0]["principal_native_by_period"].__setitem__(
            "1", -5.0
        ),
        lambda d: d["tranche_schedules"][0]["principal_native_by_period"].__setitem__(
            "01", 1.0
        ),
        lambda d: d["tranche_schedules"][0]["principal_native_by_period"].pop("2"),
        lambda d: d["tranche_schedules"][0].__setitem__(
            "total_debt_service_native", 1.0
        ),
        lambda d: d["tranche_schedules"][0].__setitem__(
            "total_debt_service_numeraire", 1.0
        ),
        lambda d: d["tranche_schedules"][0].__setitem__(
            "total_debt_service_native", True
        ),
        lambda d: d["tranche_schedules"][0].__setitem__(
            "total_debt_service_native", -1.0
        ),
        lambda d: d["tranche_schedules"][0].__setitem__("tranche_id", "  "),
        lambda d: d["tranche_schedules"][0].__setitem__("denomination_currency", "usd"),
        lambda d: d["period_rows"][0].__setitem__("revenue_numeraire", True),
        lambda d: d["period_rows"][0].__setitem__("revenue_numeraire", -1.0),
        lambda d: d["period_rows"][0].__setitem__("debt_service_numeraire", 1.0),
        lambda d: d.__setitem__("total_revenue_numeraire", 1.0),
        lambda d: d.__setitem__("total_revenue_numeraire", True),
        lambda d: d.__setitem__("max_conservation_residual_numeraire", 1e-10),
        lambda d: d.__setitem__("max_conservation_residual_numeraire", -1e-10),
        lambda d: d.__setitem__("lkr_primary_compliant", False),
        lambda d: d.__setitem__("numeraire_currency", "USD"),
        lambda d: d.__setitem__("periods", [2, 1]),
        lambda d: d["period_rows"].reverse(),
        lambda d: d["tranche_schedules"].__setitem__(
            1, {**d["tranche_schedules"][1], "tranche_id": "T_F501_USD"}
        ),
    )
    for mutate in verifier_tampers:
        tampered = copy.deepcopy(base_map)
        mutate(tampered)
        try:
            _resign(tampered)
        except (TypeError, ValueError):
            pass
        with pytest.raises(MultiCurrencyLedgerError):
            verify_multi_currency_ledger(tampered)

    # Non-LKR sandbox ledger rejected unless allow_non_lkr_numeraire_sandbox=True.
    sb = evaluate_multi_currency_ledger(
        MultiCurrencyLedgerSpec(
            numeraire_currency="USD",
            reporting_currency="USD",
            allow_non_lkr_numeraire_sandbox=True,
            periods=(1,),
        )
    )
    with pytest.raises(MultiCurrencyLedgerError, match="numeraire_currency"):
        verify_multi_currency_ledger(sb)
    assert (
        verify_multi_currency_ledger(
            sb, allow_non_lkr_numeraire_sandbox=True
        ).lkr_primary_compliant
        is False
    )
