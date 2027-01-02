"""Comprehensive positive oracles, driver responsiveness & negative controls for PR-B (#3061).

Covers:
1. W1-H1-B01 (F4-B02 full closure): `finance/covenant_replay_verify.py`
   - Refuses negative `distribution_usd` (no phantom cash manufacturing via `cash -= row.distribution_usd`,
     no covenant lockup bypass).
   - Enforces closed exact key sets across root, period rows, and summary before hashing `ledger_sha256`.
   - Rejects Python `bool`, NumPy `bool_`, and non-finite `NaN`/`Inf` scalars across root, rows, and summary.
2. W1-H1-M01: `finance/wacc_v14.py` & `finance/cashflow_v14_params.py`
   - Refuses `bool` WACC inputs (`True == 100.0%` / `True == 1.0` no longer passes).
   - Refuses non-mapping `wacc` / `wacc.build_up` inputs with `ValueError` (never unhandled `AttributeError`).
   - Case-insensitive duplicate-key and alias detection (`COST_OF_EQUITY_PCT: 6.0`, `COST_OF_DEBT_PCT`, etc.).
3. W1-H1-M02: `finance/cashflow_v14_utils.py`
   - `_same_statement` rejects `bool`-vs-number (`True` vs `1` / `1.0`, `False` vs `0` / `0.0`, NumPy `bool_`).
   - `get_nested` and `resolve_first` support `MappingProxyType` cleanly.
4. W1-H1-M03: `finance/setting_names.py`
   - `_refuse_two` rejects `bool`-vs-numeric conflation (`(True, 1)`, `(False, 0)`).
   - `TECHNOLOGY_NAMES` includes `("wacc", "cost_of_equity_pct")` and `("wacc", "target_equity_return_pct")`.
5. W1-H1-M05: `finance/cashflow_v14_params.py`
   - `with_overridden_names_replaced` fails closed (`ValueError`) on invalid `bool` / non-numeric rate,
     CAPEX, or capacity-factor overrides instead of laundering `True` onto the canonical key.
6. W1-H1-M04: `finance/debt/terms.py` & `finance/debt/helpers.py`
   - `_refuse_repeated_debt_terms` and `_refuse_two_spellings` catch case-variant `Rates`, `USD_NOMINAL_PCT`,
     and equal-value case-variant duplicates (`usd_nominal` + `USD_NOMINAL`, `DEBT_PCT` + `debt_ratio`)
     even on direct `apply_debt_layer` calls.
   - `_config_at_debt_ratio` pops case-variant gearing keys (`DEBT_PCT`, `Debt_Ratio`, etc.) and accepts
     `MappingProxyType` `Financing_Terms`.
"""

from __future__ import annotations

import copy
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest

from analytics.loader.unique_keys import DuplicateKeyError
from finance import debt_v14
from finance.cashflow_v14_params import (
    refuse_any_setting_written_twice,
    with_overridden_names_replaced,
)
from finance.cashflow_v14_utils import (
    OneSettingWrittenTwiceError,
    _same_statement,
    get_nested,
    resolve_first,
)
from finance.covenant_replay_verify import (
    EXPECTED_SCHEMA_VERSION,
    CovenantReplayError,
    verify_covenant_replay_ledger,
)
from finance.debt.helpers import _config_at_debt_ratio, _refuse_two_spellings
from finance.debt.terms import _refuse_repeated_debt_terms
from finance.setting_names import TECHNOLOGY_NAMES, refuse_settings_written_twice
from finance.wacc_v14 import refuse_repeated_wacc_inputs


def _base_covenant_ledger() -> dict[str, Any]:
    return {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "scenario_id": "prb_covenant_oracle",
        "lockup_dscr_threshold": 1.20,
        "default_dscr_threshold": 1.05,
        "opening_reserve_balance_usd": 25.0,
        "periods": [
            {
                "period_index": 1,
                "cfads_usd": 110.0,
                "debt_service_usd": 100.0,
                "dscr": 1.10,
                "covenant_locked": True,
                "reserve_balance_usd": 25.0,
                "distribution_usd": 0.0,
            },
            {
                "period_index": 2,
                "cfads_usd": 200.0,
                "debt_service_usd": 100.0,
                "dscr": 2.00,
                "covenant_locked": False,
                "reserve_balance_usd": 25.0,
                "distribution_usd": 110.0,
            },
        ],
        "summary": {
            "period_count": 2,
            "min_dscr": 1.10,
            "lockup_period_count": 1,
            "default_breach_count": 0,
        },
    }


def test_w1_h1_b01_refuses_negative_distribution_phantom_cash_exploit() -> None:
    """F4-B02 exploit reproduction: negative distribution_usd must fail closed."""
    valid = _base_covenant_ledger()
    receipt = verify_covenant_replay_ledger(valid)
    assert receipt.period_count == 2
    assert receipt.lockup_period_count == 1

    # Exploit vector: Period 1 locked with distribution_usd = -10_000_000 manufacturing
    # +$10M phantom cash to fund Period 2 $9,999,999 distribution.
    exploit = copy.deepcopy(valid)
    exploit["periods"][0]["distribution_usd"] = -10_000_000.0
    exploit["periods"][1]["distribution_usd"] = 9_999_999.0
    with pytest.raises(CovenantReplayError, match="distribution_usd must be >= 0.0"):
        verify_covenant_replay_ledger(exploit)

    # Tiny negative distribution under unlocked period also refused.
    unlocked_neg = copy.deepcopy(valid)
    unlocked_neg["periods"][1]["distribution_usd"] = -0.01
    with pytest.raises(CovenantReplayError, match="distribution_usd must be >= 0.0"):
        verify_covenant_replay_ledger(unlocked_neg)


def test_w1_h1_b01_enforces_closed_key_sets_across_root_rows_and_summary() -> None:
    """Unknown extra keys and missing required keys fail closed before hashing."""
    extra_root = _base_covenant_ledger()
    extra_root["waiver_override"] = True
    with pytest.raises(
        CovenantReplayError, match="payload contains unknown keys: 'waiver_override'"
    ):
        verify_covenant_replay_ledger(extra_root)

    extra_row = _base_covenant_ledger()
    extra_row["periods"][0]["untracked_cure_usd"] = 500.0
    with pytest.raises(
        CovenantReplayError,
        match=r"periods\[0\] contains unknown keys: 'untracked_cure_usd'",
    ):
        verify_covenant_replay_ledger(extra_row)

    extra_summary = _base_covenant_ledger()
    extra_summary["summary"]["extra_claim"] = "approved"
    with pytest.raises(
        CovenantReplayError, match="summary contains unknown keys: 'extra_claim'"
    ):
        verify_covenant_replay_ledger(extra_summary)

    missing_root = _base_covenant_ledger()
    del missing_root["summary"]
    with pytest.raises(
        CovenantReplayError, match="payload is missing required keys: 'summary'"
    ):
        verify_covenant_replay_ledger(missing_root)

    missing_row = _base_covenant_ledger()
    del missing_row["periods"][0]["distribution_usd"]
    with pytest.raises(
        CovenantReplayError,
        match=r"periods\[0\] is missing required keys: 'distribution_usd'",
    ):
        verify_covenant_replay_ledger(missing_row)

    missing_summary = _base_covenant_ledger()
    del missing_summary["summary"]["default_breach_count"]
    with pytest.raises(
        CovenantReplayError,
        match="summary is missing required keys: 'default_breach_count'",
    ):
        verify_covenant_replay_ledger(missing_summary)

    non_str_key_payload: dict[Any, Any] = dict(_base_covenant_ledger())
    non_str_key_payload[99] = "bad"
    with pytest.raises(CovenantReplayError, match="keys must all be strings"):
        verify_covenant_replay_ledger(non_str_key_payload)


@pytest.mark.parametrize(
    "bad_scalar",
    [
        True,
        False,
        np.bool_(True),
        np.bool_(False),
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_w1_h1_b01_rejects_bool_and_nonfinite_scalars_in_rows_and_summary(
    bad_scalar: Any,
) -> None:
    bad_dist = _base_covenant_ledger()
    bad_dist["periods"][1]["distribution_usd"] = bad_scalar
    with pytest.raises(CovenantReplayError):
        verify_covenant_replay_ledger(bad_dist)

    bad_min_dscr = _base_covenant_ledger()
    bad_min_dscr["summary"]["min_dscr"] = bad_scalar
    with pytest.raises(CovenantReplayError):
        verify_covenant_replay_ledger(bad_min_dscr)

    bad_count = _base_covenant_ledger()
    bad_count["summary"]["period_count"] = bad_scalar
    with pytest.raises(CovenantReplayError):
        verify_covenant_replay_ledger(bad_count)


def test_w1_h1_m01_wacc_refuses_bool_non_mapping_and_case_variants() -> None:
    """W1-H1-M01: bool, non-mapping wacc/build_up, and case-insensitive WACC keys."""
    # Positive oracle: consistent decimal and percent cost_of_equity passes cleanly.
    refuse_repeated_wacc_inputs({"cost_of_equity": 0.15, "cost_of_equity_pct": 15.0})

    # Non-mapping wacc raises ValueError (never AttributeError).
    for non_map in (True, False, "0.10", 42, [1, 2]):
        with pytest.raises(ValueError, match="wacc configuration must be a mapping"):
            refuse_repeated_wacc_inputs(non_map)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="wacc configuration must be a mapping"):
            refuse_any_setting_written_twice({"wacc": non_map})

    # Non-mapping build_up raises ValueError.
    with pytest.raises(ValueError, match=r"wacc\.build_up must be a mapping"):
        refuse_repeated_wacc_inputs({"build_up": True})

    # Boolean WACC numeric inputs are refused (True == 100.0% / 1.0 no longer passes).
    for bad_wacc in (
        {"cost_of_equity": True, "cost_of_equity_pct": 100.0},
        {"cost_of_equity": True, "target_equity_return": 1.0},
        {"asset_beta": True, "beta": 1.0},
        {"asset_beta": False, "beta": 0.0},
        {"cost_of_equity": np.bool_(True)},
        {"build_up": {"risk_free_pct": True, "risk_free": 0.01}},
    ):
        with pytest.raises(ValueError, match="boolean"):
            refuse_repeated_wacc_inputs(bad_wacc)

    # Case-insensitive mismatch detection: COST_OF_EQUITY_PCT: 6.0 vs cost_of_equity: 0.155.
    with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
        refuse_repeated_wacc_inputs(
            {"cost_of_equity": 0.155, "COST_OF_EQUITY_PCT": 6.0}
        )
    with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
        refuse_any_setting_written_twice(
            {"WACC": {"cost_of_equity": 0.155, "COST_OF_EQUITY_PCT": 6.0}}
        )

    # Equal-value case-variant duplicate of same key refused via DuplicateKeyError.
    with pytest.raises(DuplicateKeyError, match="written twice"):
        refuse_repeated_wacc_inputs({"cost_of_equity": 0.15, "COST_OF_EQUITY": 0.15})

    # String mismatches and null values in WACC inputs.
    with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
        refuse_repeated_wacc_inputs(
            {"cost_of_equity": "bad_a", "target_equity_return": "bad_b"}
        )
    refuse_repeated_wacc_inputs({"cost_of_equity": None, "target_equity_return": 0.15})

    # Case-insensitive _refuse_two_debt_costs check.
    with pytest.raises(OneSettingWrittenTwiceError, match="cost_of_debt"):
        refuse_repeated_wacc_inputs(
            {"COST_OF_DEBT_PCT": 9.0, "BASE_RATE": 0.05, "MARGIN_PCT": 2.0}
        )
    refuse_repeated_wacc_inputs(
        {"COST_OF_DEBT_PCT": 7.0, "BASE_RATE": 0.05, "MARGIN_PCT": 2.0}
    )


def test_w1_h1_m02_same_statement_bool_guard_and_mapping_proxy_support() -> None:
    """W1-H1-M02: True != 1 in _same_statement, and MappingProxyType works in resolve_first."""
    assert _same_statement("a_pct", 30.0, "a", 0.30) is True
    assert _same_statement("a", 1, "b", 1.0) is True
    assert _same_statement("a", True, "b", True) is True

    for b_val, num_val in (
        (True, 1),
        (True, 1.0),
        (True, 100.0),
        (False, 0),
        (False, 0.0),
        (np.bool_(True), 1),
        (np.bool_(False), 0),
    ):
        assert _same_statement("x", b_val, "y", num_val) is False
        assert _same_statement("x_pct", num_val, "x", b_val) is False
        with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
            resolve_first(
                {"a": b_val, "b": num_val},
                ("a",),
                ("b",),
            )

    # MappingProxyType support across nested sections in get_nested and resolve_first.
    frozen_cfg = MappingProxyType(
        {
            "Project": MappingProxyType(
                {
                    "capacity_factor_pct": 35.0,
                    "capacity_factor": 0.35,
                }
            )
        }
    )
    assert get_nested(frozen_cfg, ("project", "capacity_factor")) == pytest.approx(0.35)
    assert (
        get_nested(
            {"project": "not-a-mapping"}, ("project", "capacity_factor"), "fallback"
        )
        == "fallback"
    )
    assert resolve_first(
        {"project": "not-a-mapping", "capacity_factor": 0.35},
        ("project", "capacity_factor"),
        ("capacity_factor",),
    ) == pytest.approx(0.35)
    assert _same_statement("x_pct", "bad_str", "x", 0.35) is False
    assert resolve_first(
        frozen_cfg,
        ("project", "capacity_factor_pct"),
        ("project", "capacity_factor"),
    ) == pytest.approx(35.0)

    frozen_conflict = MappingProxyType(
        {
            "project": MappingProxyType(
                {
                    "capacity_factor_pct": 40.0,
                    "capacity_factor": 0.35,
                }
            )
        }
    )
    with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
        resolve_first(
            frozen_conflict,
            ("project", "capacity_factor_pct"),
            ("project", "capacity_factor"),
        )


def test_w1_h1_m03_setting_names_refuses_bool_conflation_and_checks_tech_wacc_pct() -> (
    None
):
    """W1-H1-M03: _refuse_two rejects (True, 1) and TECHNOLOGY_NAMES covers *_pct WACC keys."""
    assert (
        ("wacc", "cost_of_equity_pct"),
        ("wacc", "target_equity_return_pct"),
        ("wacc", "cost_of_equity"),
        ("wacc", "target_equity_return"),
    ) in TECHNOLOGY_NAMES

    # Tax allowance: True vs 1 and False vs 0 must be refused.
    for b_val, num_val in ((True, 1), (False, 0), (np.bool_(True), 1)):
        with pytest.raises(OneSettingWrittenTwiceError, match="written twice"):
            refuse_settings_written_twice(
                {
                    "tax": {
                        "enhanced_capital_allowance_multiple": b_val,
                        "enhanced_capital_allowance_pct": num_val,
                    }
                }
            )

    # Monte Carlo driver: low=True vs min=1 refused.
    with pytest.raises(OneSettingWrittenTwiceError, match="driver 1: .* written twice"):
        refuse_settings_written_twice(
            {
                "monte_carlo": {
                    "parameters": [
                        {
                            "name": "project.capacity_factor",
                            "low": True,
                            "min": 1,
                            "high": 2,
                        }
                    ]
                }
            }
        )

    # Per-technology WACC *_pct vs decimal: consistent passes, conflicting refuses.
    consistent_tech = MappingProxyType(
        {
            "generation": MappingProxyType(
                {
                    "technologies": MappingProxyType(
                        {
                            "wind": MappingProxyType(
                                {
                                    "wacc": MappingProxyType(
                                        {
                                            "cost_of_equity_pct": 14.0,
                                            "cost_of_equity": 0.14,
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            )
        }
    )
    refuse_settings_written_twice(consistent_tech)

    for conflicting_wacc in (
        {"cost_of_equity_pct": 14.0, "cost_of_equity": 0.16},
        {"target_equity_return_pct": 12.0, "cost_of_equity": 0.15},
        {"cost_of_equity_pct": True, "cost_of_equity": 1},
    ):
        with pytest.raises(
            OneSettingWrittenTwiceError,
            match=r"generation\.technologies\.wind: .* written twice",
        ):
            refuse_settings_written_twice(
                {"generation": {"technologies": {"wind": {"wacc": conflicting_wacc}}}}
            )


def test_w1_h1_m05_with_overridden_names_replaced_refuses_bool_laundering() -> None:
    """W1-H1-M05: invalid bool/non-numeric overrides fail closed instead of laundering."""
    # Positive responsiveness oracle: valid numeric percent override scales and replaces.
    merged_valid = {
        "wacc": {"cost_of_equity": 0.15, "cost_of_equity_pct": 12.0},
        "capex": {"usd_total": 100_000_000.0},
        "finance": {"capex_usd": 120_000_000.0},
    }
    overrides_valid = MappingProxyType(
        {
            "wacc": MappingProxyType({"cost_of_equity_pct": 12.0}),
            "finance": MappingProxyType({"capex_usd": 120_000_000.0}),
        }
    )
    replaced = with_overridden_names_replaced(merged_valid, overrides_valid)
    assert replaced["wacc"] == {"cost_of_equity": pytest.approx(0.12)}
    assert replaced["capex"] == {"usd_total": pytest.approx(120_000_000.0)}
    assert replaced["finance"] == {}

    # Hostile negative controls: bool / non-finite / string overrides fail closed with ValueError.
    for bad_val in (True, False, np.bool_(True), float("nan"), float("inf"), "not-num"):
        merged_wacc = {"wacc": {"cost_of_equity": 0.15, "cost_of_equity_pct": bad_val}}
        with pytest.raises(ValueError, match=r"wacc\.cost_of_equity_pct"):
            with_overridden_names_replaced(
                merged_wacc, {"wacc": {"cost_of_equity_pct": bad_val}}
            )

        merged_capex = {
            "capex": {"usd_total": 100.0},
            "finance": {"capex_usd": bad_val},
        }
        with pytest.raises(ValueError, match=r"finance\.capex_usd"):
            with_overridden_names_replaced(
                merged_capex, {"finance": {"capex_usd": bad_val}}
            )

        merged_cf = {
            "project": {"capacity_factor": 0.35, "capacity_factor_pct": bad_val}
        }
        with pytest.raises(ValueError, match=r"project\.capacity_factor_pct"):
            with_overridden_names_replaced(
                merged_cf, {"project": {"capacity_factor_pct": bad_val}}
            )


def test_w1_h1_m04_debt_terms_and_trial_gearing_handle_case_variants() -> None:
    """W1-H1-M04: direct debt guards catch Rates / USD_NOMINAL_PCT and trial ratio pops DEBT_PCT."""
    # 1. Case-variant `Rates` and `USD_NOMINAL_PCT` caught directly by _refuse_repeated_debt_terms
    #    and on direct `apply_debt_layer` calls.
    bad_rates_cfg = {
        "Financing_Terms": {
            "debt_ratio": 0.70,
            "tenor_years": 15,
            "target_dscr": 1.30,
            "downside_factor": 0.80,
            "construction_periods": 1,
            "capacity_discount_rate": 0.08,
            "mix": {"usd_commercial": 1.0, "lkr": 0.0, "dfi": 0.0},
            "Rates": {"usd_nominal": 0.075, "USD_NOMINAL_PCT": 12.0},
        }
    }
    with pytest.raises(
        ValueError,
        match=r"Financing_Terms\.rates\.usd_nominal and Financing_Terms\.rates\.USD_NOMINAL_PCT are one setting written twice",
    ):
        _refuse_repeated_debt_terms(bad_rates_cfg)

    annual_rows = [
        {"year": 1, "cfads": 15_000_000.0, "cfads_lkr": 4_500_000_000.0}
        for _ in range(15)
    ]
    with pytest.raises(ValueError, match="written twice"):
        debt_v14.apply_debt_layer(params=bad_rates_cfg, annual_rows=annual_rows)

    # 2. Equal-value case-variant duplicate of same key caught by _refuse_two_spellings.
    with pytest.raises(
        ValueError,
        match=r"Financing_Terms\.rates\.usd_nominal and Financing_Terms\.rates\.USD_NOMINAL are one setting written twice",
    ):
        _refuse_two_spellings(
            {"usd_nominal": 0.08, "USD_NOMINAL": 0.08},
            ("usd_nominal", "usd_nominal_pct"),
            "Financing_Terms.rates.",
        )

    with pytest.raises(
        ValueError,
        match=r"Financing_Terms\.debt_ratio and Financing_Terms\.DEBT_PCT are one setting written twice",
    ):
        _refuse_repeated_debt_terms(
            {"Financing_Terms": {"debt_ratio": 0.70, "DEBT_PCT": 70.0}}
        )

    # 3. _config_at_debt_ratio pops case-variant gearing keys (`DEBT_PCT`, `Debt_Ratio`)
    #    both inside `Financing_Terms` (dict or MappingProxyType) and at top level.
    case_gearing_cfg: dict[str, Any] = {
        "Financing_Terms": {"DEBT_PCT": 70.0, "tenor_years": 15}
    }
    trial_cfg = _config_at_debt_ratio(case_gearing_cfg, 0.55)
    assert trial_cfg["Financing_Terms"] == {"debt_ratio": 0.55, "tenor_years": 15}
    assert case_gearing_cfg["Financing_Terms"] == {"DEBT_PCT": 70.0, "tenor_years": 15}
    _refuse_repeated_debt_terms(trial_cfg)

    proxy_gearing_cfg: dict[str, Any] = {
        "financing_terms": MappingProxyType({"Leverage_Pct": 65.0, "tenor_years": 12})
    }
    trial_proxy_cfg = _config_at_debt_ratio(proxy_gearing_cfg, 0.50)
    assert trial_proxy_cfg["financing_terms"] == {"debt_ratio": 0.50, "tenor_years": 12}

    flat_case_cfg: dict[str, Any] = {"DEBT_PCT": 70.0, "Financing_Terms": None}
    trial_flat_cfg = _config_at_debt_ratio(flat_case_cfg, 0.45)
    assert "DEBT_PCT" not in trial_flat_cfg
    assert trial_flat_cfg["debt_ratio"] == 0.45
    assert flat_case_cfg["DEBT_PCT"] == 70.0
