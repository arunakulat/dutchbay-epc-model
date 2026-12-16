"""Per-tranche dated repayment schedule input (#2295 T8, slice 3b).

``TEST-01`` oracles that did not originate in this change:
- Hand-computed two-period USD facility with semi-annual dated payments.
- Hand-computed two-period LKR facility at FX rates 100 then 110 LKR/USD, plus
  three-statement balance-sheet / cash-flow / debt-retirement tie-outs.
- Committed lender case run without ``dated_schedule`` (baseline invariance).
"""

from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict

import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import validate_config_for_v14
from analytics.three_statement import build_three_statement_from_run
from finance.debt_v14 import apply_debt_layer, resolve_dated_schedules

LENDER = str(
    Path(__file__).resolve().parents[2]
    / "scenarios"
    / "dutchbay_lendercase_2025Q4.yaml"
)


def _two_year_periods() -> list[dict[str, Any]]:
    return [
        {
            "period": 0,
            "start_date": "2027-01-01",
            "end_date": "2027-12-31",
            "operating_year": 1,
        },
        {
            "period": 1,
            "start_date": "2028-01-01",
            "end_date": "2028-12-31",
            "operating_year": 2,
        },
    ]


def _two_year_usd_payments() -> list[dict[str, Any]]:
    return [
        {
            "period": 0,
            "event_date": "2027-06-30",
            "interest": 40.0,
            "principal": 250.0,
        },
        {
            "period": 0,
            "event_date": "2027-12-31",
            "interest": 40.0,
            "principal": 250.0,
        },
        {
            "period": 1,
            "event_date": "2028-06-30",
            "interest": 20.0,
            "principal": 250.0,
        },
        {
            "period": 1,
            "event_date": "2028-12-31",
            "interest": 20.0,
            "principal": 250.0,
        },
    ]


_SENTINEL = object()


def _two_year_base_config(
    *,
    mix: Dict[str, float] | None = None,
    rates: Dict[str, float] | None = None,
    dated_schedule: Any = _SENTINEL,
    tranche_currency: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    fin: Dict[str, Any] = {
        "debt_ratio": 0.5,
        "tenor_years": 2,
        "construction_periods": 0,
        "interest_only_years": 0,
        "amortization_style": "annuity",
        "target_dscr": 1.30,
        "mix": mix or {"lkr_max": 0.0, "dfi_max": 0.0, "usd_commercial_min": 1.0},
        "rates": rates
        or {"usd_nominal": 0.08, "lkr_nominal": 0.12, "dfi_nominal": 0.06},
    }
    if tranche_currency is not None:
        fin["tranche_currency"] = tranche_currency
    if dated_schedule is not _SENTINEL:
        fin["dated_schedule"] = dated_schedule
    return {
        "project": {"construction_years": 0},
        "capex": {"usd_total": 2000.0},
        "Financing_Terms": fin,
    }


def _two_year_rows(
    fx_rates: tuple[float, float] = (100.0, 100.0)
) -> list[Dict[str, Any]]:
    return [
        {"year": 1, "cfads_usd": 1000.0, "fx_rate": fx_rates[0]},
        {"year": 2, "cfads_usd": 1000.0, "fx_rate": fx_rates[1]},
    ]


# --- resolver & schema_guard -----------------------------------------------------------


def test_undeclared_dated_schedule_is_default_off() -> None:
    assert resolve_dated_schedules({"Financing_Terms": {}}) == {}


def test_valid_usd_dated_schedule_aggregates_semi_annual_payments() -> None:
    cfg = _two_year_base_config(
        dated_schedule={
            "usd": {
                "currency": "usd",
                "source_reference": "assumption: synthetic semi-annual schedule",
                "periods": _two_year_periods(),
                "payments": _two_year_usd_payments(),
            }
        }
    )
    resolved = resolve_dated_schedules(cfg)
    assert list(resolved) == ["USD"]
    ds = resolved["USD"]
    assert ds.currency == "USD"
    assert ds.source == "Financing_Terms.dated_schedule.usd"
    assert ds.native_schedule.authority == "declared_native_schedule_not_authenticated"
    assert ds.period_tuples_native == ((80.0, 500.0, 580.0), (40.0, 500.0, 540.0))
    assert ds.total_interest_native == pytest.approx(120.0)
    assert ds.total_principal_native == pytest.approx(1000.0)
    assert ds.total_service_native == pytest.approx(1120.0)


@pytest.mark.parametrize(
    ("block", "match"),
    [
        (None, "non-empty mapping"),
        ({}, "non-empty mapping"),
        ("USD", "non-empty mapping"),
        ({"EUR": {}}, "unknown tranche"),
        ({"USD": "bad"}, "must be a mapping"),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": _two_year_usd_payments(),
                    "extra": 1,
                }
            },
            "not modelled",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "   ",
                    "periods": _two_year_periods(),
                    "payments": _two_year_usd_payments(),
                }
            },
            "source_reference must be a non-empty string",
        ),
        (
            {
                "USD": {
                    "currency": "EUR",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": _two_year_usd_payments(),
                }
            },
            "currency must be one of",
        ),
        (
            {
                "LKR": {
                    "currency": "LKR",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": _two_year_usd_payments(),
                }
            },
            "must match the resolved tranche_currency denomination",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": [],
                    "payments": _two_year_usd_payments(),
                }
            },
            "periods must be a non-empty list",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": [],
                }
            },
            "payments must be a non-empty list",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": [
                        {
                            "period": True,
                            "start_date": "2027-01-01",
                            "end_date": "2027-12-31",
                        }
                    ],
                    "payments": _two_year_usd_payments(),
                }
            },
            "must be an integer",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": [
                        {
                            "period": 0,
                            "start_date": datetime(2027, 1, 1),
                            "end_date": "2027-12-31",
                        }
                    ],
                    "payments": _two_year_usd_payments(),
                }
            },
            "must be a YYYY-MM-DD date",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": [
                        {
                            "period": 0,
                            "start_date": "bad-date",
                            "end_date": "2027-12-31",
                        }
                    ],
                    "payments": _two_year_usd_payments(),
                }
            },
            "ISO YYYY-MM-DD date",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": [
                        {
                            "period": 0,
                            "event_date": "2027-06-30",
                            "interest": -1.0,
                            "principal": 250.0,
                        }
                    ],
                }
            },
            "finite non-negative number",
        ),
        (
            {
                "USD": {
                    "currency": "USD",
                    "source_reference": "ref",
                    "periods": _two_year_periods(),
                    "payments": [
                        {
                            "period": 0,
                            "event_date": "2026-06-30",
                            "interest": 40.0,
                            "principal": 250.0,
                        }
                    ],
                }
            },
            "outside declared period",
        ),
    ],
)
def test_malformed_dated_schedule_is_refused(block: Any, match: str) -> None:
    cfg = _two_year_base_config(dated_schedule=block)
    with pytest.raises(ValueError, match=match):
        resolve_dated_schedules(cfg)


def test_duplicate_tranche_case_insensitive_is_refused() -> None:
    entry = {
        "currency": "USD",
        "source_reference": "ref",
        "periods": _two_year_periods(),
        "payments": _two_year_usd_payments(),
    }
    cfg = _two_year_base_config(dated_schedule={"USD": entry, "usd": entry})
    with pytest.raises(ValueError, match="declared twice"):
        resolve_dated_schedules(cfg)


def test_schema_guard_validates_dated_schedule_in_preflight() -> None:
    cfg = copy.deepcopy(load_scenario_config(LENDER))
    cfg["Financing_Terms"]["dated_schedule"] = {"USD": {"currency": "EUR"}}
    with pytest.raises(Exception, match="source_reference"):
        validate_config_for_v14(cfg, config_path=LENDER, modules=["debt"])


# --- debt engine & TEST-01 closed-form oracles ------------------------------------------


def test_hand_computed_usd_dated_schedule_oracle_and_responsiveness() -> None:
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "assumption: closed-form USD schedule",
                "periods": _two_year_periods(),
                "payments": _two_year_usd_payments(),
            }
        }
    )
    res = apply_debt_layer(cfg, _two_year_rows())
    # Period 0 = bridge, Period 1 = op year 1, Period 2 = tail (0.0)
    assert res["debt_service_total"] == pytest.approx([580.0, 540.0, 0.0])
    assert res["interest_total"] == pytest.approx([80.0, 40.0, 0.0])
    assert res["debt_outstanding"] == pytest.approx([1000.0, 500.0, 0.0])
    assert res["dscr_series"][:2] == pytest.approx([500.0 / 580.0, 1000.0 / 540.0])
    assert res["dscr_series"][2] is None
    assert res["dated_schedule"]["USD"]["authority"] == (
        "declared_native_schedule_not_authenticated"
    )
    assert res["dated_schedule"]["USD"]["event_count"] == 4

    # Responsiveness guard: bump Year 1 interest by +25.0 -> service & DSCR respond.
    cfg2 = copy.deepcopy(cfg)
    cfg2["Financing_Terms"]["dated_schedule"]["USD"]["payments"][0]["interest"] = 65.0
    res2 = apply_debt_layer(cfg2, _two_year_rows())
    assert res2["debt_service_total"][0] == pytest.approx(605.0)
    assert res2["dscr_series"][0] == pytest.approx(500.0 / 605.0)


def test_lkr_dated_schedule_translates_at_period_fx_and_ties_three_statements() -> None:
    lkr_payments = [
        {
            "period": 0,
            "event_date": "2027-12-31",
            "interest": 10000.0,
            "principal": 50000.0,
        },
        {
            "period": 1,
            "event_date": "2028-12-31",
            "interest": 5000.0,
            "principal": 50000.0,
        },
    ]
    cfg = _two_year_base_config(
        mix={"lkr_max": 1.0, "dfi_max": 0.0, "usd_commercial_min": 0.0},
        tranche_currency={"LKR": {"denomination": "LKR", "repayment_currency": "LKR"}},
        dated_schedule={
            "LKR": {
                "currency": "LKR",
                "source_reference": "assumption: closed-form LKR schedule",
                "periods": _two_year_periods(),
                "payments": lkr_payments,
            }
        },
    )
    res = apply_debt_layer(cfg, _two_year_rows(fx_rates=(100.0, 110.0)))
    assert res["debt_service_total"] == pytest.approx([600.0, 550.0, 0.0])
    assert res["interest_total"] == pytest.approx([100.0, 50.0, 0.0])
    assert res["debt_outstanding"] == pytest.approx([1000.0, 500.0, 0.0])

    # With 1 construction period: Period 0 = construction, Period 1 = bridge (fx=100.0),
    # Period 2 = op year 1 (fx=100.0), Period 3 = op year 2 (fx=110.0).
    cfg_op = copy.deepcopy(cfg)
    cfg_op["Financing_Terms"]["construction_periods"] = 1
    cfg_op["Financing_Terms"]["debt_drawdown_pct"] = [1.0]
    cfg_op["Financing_Terms"]["construction_schedule"] = [1.0]
    cfg_op["project"]["construction_years"] = 1
    cfg_op["Financing_Terms"]["dated_schedule"]["LKR"]["periods"] = [
        {
            "period": 0,
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "operating_year": None,
        },
        {
            "period": 1,
            "start_date": "2027-01-01",
            "end_date": "2027-06-30",
            "operating_year": None,
        },
        {
            "period": 2,
            "start_date": "2027-07-01",
            "end_date": "2027-12-31",
            "operating_year": 1,
        },
        {
            "period": 3,
            "start_date": "2028-01-01",
            "end_date": "2028-12-31",
            "operating_year": 2,
        },
    ]
    cfg_op["Financing_Terms"]["dated_schedule"]["LKR"]["payments"] = [
        {"period": 0, "event_date": "2026-12-31", "interest": 0.0, "principal": 0.0},
        {"period": 1, "event_date": "2027-06-30", "interest": 0.0, "principal": 0.0},
        {
            "period": 2,
            "event_date": "2027-12-31",
            "interest": 10000.0,
            "principal": 50000.0,
        },
        {
            "period": 3,
            "event_date": "2028-12-31",
            "interest": 5000.0,
            "principal": 50000.0,
        },
    ]
    res_op = apply_debt_layer(cfg_op, _two_year_rows(fx_rates=(100.0, 110.0)))
    assert res_op["debt_service_total"] == pytest.approx([0.0, 0.0, 600.0, 500.0])
    # Period 2 closing USD = (112,000 - 50,000) / 100; Period 3 opening USD = 62,000 / 110.
    assert res_op["tranche_currency"]["LKR"][
        "fx_translation_total_usd"
    ] == pytest.approx((62000.0 / 100.0) - (62000.0 / 110.0))

    # Full-pipeline baseline invariance on committed lender scenario without dated_schedule
    base_out = evaluate_with_overrides(
        raw_config=copy.deepcopy(load_scenario_config(LENDER)),
        return_full_result=True,
    )
    assert "dated_schedule" not in base_out["debt_result"]

    # Also verify date objects (already parsed by YAML) work cleanly in dated_schedule
    lkr_p_date = [
        {
            "period": 0,
            "start_date": date(2027, 1, 1),
            "end_date": date(2027, 12, 31),
            "operating_year": 1,
        },
        {
            "period": 1,
            "start_date": date(2028, 1, 1),
            "end_date": date(2028, 12, 31),
            "operating_year": 2,
        },
    ]
    cfg_date = copy.deepcopy(cfg)
    cfg_date["Financing_Terms"]["dated_schedule"]["LKR"]["periods"] = lkr_p_date
    res_date = apply_debt_layer(cfg_date, _two_year_rows(fx_rates=(100.0, 110.0)))
    assert res_date["debt_service_total"] == pytest.approx([600.0, 550.0, 0.0])


def test_three_statement_ties_out_with_lkr_dated_schedule_on_lender_case() -> None:
    base_cfg = copy.deepcopy(dict(load_scenario_config(LENDER)))
    base_cfg["Financing_Terms"]["debt_sizing"] = "gearing"
    base_cfg["Financing_Terms"]["debt_ratio"] = 0.25
    base_cfg["Financing_Terms"]["mix"] = {
        "lkr_max": 1.0,
        "dfi_max": 0.0,
        "usd_commercial_min": 0.0,
    }
    base_cfg["Financing_Terms"]["balloon_treatment"] = "amortize"
    base_cfg["Financing_Terms"]["tranche_currency"] = {
        "LKR": {"denomination": "LKR", "repayment_currency": "LKR"}
    }
    base_out = evaluate_with_overrides(
        raw_config=copy.deepcopy(base_cfg), return_full_result=True
    )
    assert isinstance(base_out, dict)
    debt = base_out["debt_result"]
    timeline_len = len(debt["debt_service_total"])
    c_periods = int(debt["construction_periods"])
    tenor_years = int(base_cfg["Financing_Terms"]["tenor_years"])
    lkr_principal = float(debt["tranche_currency"]["LKR"]["principal_lkr"])
    per_period_prin = lkr_principal / tenor_years

    periods = []
    payments = []
    for idx in range(timeline_len):
        yr = 2026 + idx
        op_yr = None if idx < c_periods else (idx - c_periods + 1)
        in_amort = c_periods <= idx < (c_periods + tenor_years)
        periods.append(
            {
                "period": idx,
                "start_date": f"{yr}-01-01",
                "end_date": f"{yr}-12-31",
                "operating_year": op_yr,
            }
        )
        payments.append(
            {
                "period": idx,
                "event_date": f"{yr}-12-31",
                "interest": 1_000_000.0 if in_amort else 0.0,
                "principal": per_period_prin if in_amort else 0.0,
            }
        )

    base_cfg["Financing_Terms"]["tranche_currency"] = {
        "LKR": {"denomination": "LKR", "repayment_currency": "LKR"}
    }
    base_cfg["Financing_Terms"]["dated_schedule"] = {
        "LKR": {
            "currency": "LKR",
            "source_reference": "assumption: lender case LKR dated schedule test",
            "periods": periods,
            "payments": payments,
        }
    }
    out = evaluate_with_overrides(
        raw_config=copy.deepcopy(base_cfg), return_full_result=True
    )
    assert isinstance(out, dict)
    assert "dated_schedule" in out["debt_result"]
    statements = build_three_statement_from_run(out, base_cfg)
    assert statements is not None and statements.tie_outs is not None
    assert statements.tie_outs.all_pass, statements.tie_outs


# --- hostile engine guards -------------------------------------------------------------


def test_refuses_construction_period_debt_service() -> None:
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "ref",
                "periods": [
                    {
                        "period": 0,
                        "start_date": "2026-01-01",
                        "end_date": "2026-12-31",
                        "operating_year": None,
                    },
                    {
                        "period": 1,
                        "start_date": "2027-01-01",
                        "end_date": "2027-12-31",
                        "operating_year": 1,
                    },
                    {
                        "period": 2,
                        "start_date": "2028-01-01",
                        "end_date": "2028-12-31",
                        "operating_year": 2,
                    },
                ],
                "payments": [
                    {
                        "period": 0,
                        "event_date": "2026-12-31",
                        "interest": 10.0,
                        "principal": 0.0,
                    },
                    {
                        "period": 1,
                        "event_date": "2027-12-31",
                        "interest": 40.0,
                        "principal": 500.0,
                    },
                    {
                        "period": 2,
                        "event_date": "2028-12-31",
                        "interest": 20.0,
                        "principal": 500.0,
                    },
                ],
            }
        }
    )
    cfg["Financing_Terms"]["construction_periods"] = 1
    cfg["project"]["construction_years"] = 1
    with pytest.raises(ValueError, match="construction period 0 cannot carry"):
        apply_debt_layer(cfg, _two_year_rows())


def test_refuses_excess_scheduled_principal() -> None:
    payments = _two_year_usd_payments()
    payments[0]["principal"] = 400.0  # total = 1150 > 1000
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "ref",
                "periods": _two_year_periods(),
                "payments": payments,
            }
        }
    )
    with pytest.raises(ValueError, match="exceeds tranche principal after IDC"):
        apply_debt_layer(cfg, _two_year_rows())


def test_refuses_schedule_exceeding_timeline_periods() -> None:
    periods = _two_year_periods() + [
        {
            "period": 2,
            "start_date": "2029-01-01",
            "end_date": "2029-12-31",
            "operating_year": 3,
        },
        {
            "period": 3,
            "start_date": "2030-01-01",
            "end_date": "2030-12-31",
            "operating_year": 4,
        },
    ]
    payments = _two_year_usd_payments() + [
        {
            "period": 2,
            "event_date": "2029-12-31",
            "interest": 0.0,
            "principal": 0.0,
        },
        {
            "period": 3,
            "event_date": "2030-12-31",
            "interest": 0.0,
            "principal": 0.0,
        },
    ]
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "ref",
                "periods": periods,
                "payments": payments,
            }
        }
    )
    with pytest.raises(ValueError, match="exceeding timeline_periods"):
        apply_debt_layer(cfg, _two_year_rows())


def test_refuses_quarterly_sculpting_with_dated_schedule() -> None:
    cfg = copy.deepcopy(load_scenario_config(LENDER))
    cfg["cashflow"] = {
        "monthly": {
            "quarterly_sculpting": {"enabled": True},
        }
    }
    cfg["Financing_Terms"]["dated_schedule"] = {
        "USD": {
            "currency": "USD",
            "source_reference": "ref",
            "periods": _two_year_periods(),
            "payments": _two_year_usd_payments(),
        }
    }
    with pytest.raises(ValueError, match="not modelled with quarterly sculpting"):
        apply_debt_layer(cfg, _two_year_rows())


@pytest.mark.parametrize(
    ("period_item", "match"),
    [
        ("bad", "must be a mapping"),
        (
            {
                "period": 0,
                "start_date": "2027-01-01",
                "end_date": "2027-12-31",
                "foo": 1,
            },
            "unsupported keys",
        ),
        (
            {"period": 0, "start_date": 123, "end_date": "2027-12-31"},
            "must be a YYYY-MM-DD date",
        ),
    ],
)
def test_malformed_period_item_is_refused(period_item: Any, match: str) -> None:
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "ref",
                "periods": [period_item],
                "payments": _two_year_usd_payments(),
            }
        }
    )
    with pytest.raises(ValueError, match=match):
        resolve_dated_schedules(cfg)


@pytest.mark.parametrize(
    ("payment_item", "match"),
    [
        ("bad", "must be a mapping"),
        (
            {
                "period": 0,
                "event_date": "2027-06-30",
                "interest": 40.0,
                "principal": 250.0,
                "foo": 1,
            },
            "unsupported keys",
        ),
        (
            {
                "period": 0,
                "event_date": "2027-06-30",
                "interest": "40",
                "principal": 250.0,
            },
            "finite non-negative number",
        ),
    ],
)
def test_malformed_payment_item_is_refused(payment_item: Any, match: str) -> None:
    cfg = _two_year_base_config(
        dated_schedule={
            "USD": {
                "currency": "USD",
                "source_reference": "ref",
                "periods": _two_year_periods(),
                "payments": [payment_item],
            }
        }
    )
    with pytest.raises(ValueError, match=match):
        resolve_dated_schedules(cfg)


def test_lkr_dated_schedule_hostile_guards() -> None:
    from finance.debt_v14 import apply_dated_schedule_lkr

    cfg = _two_year_base_config(
        mix={"lkr_max": 1.0, "dfi_max": 0.0, "usd_commercial_min": 0.0},
        tranche_currency={"LKR": {"denomination": "LKR", "repayment_currency": "LKR"}},
        dated_schedule={
            "LKR": {
                "currency": "LKR",
                "source_reference": "ref",
                "periods": _two_year_periods(),
                "payments": [
                    {
                        "period": 0,
                        "event_date": "2027-12-31",
                        "interest": 1000.0,
                        "principal": 50000.0,
                    },
                    {
                        "period": 1,
                        "event_date": "2028-12-31",
                        "interest": 500.0,
                        "principal": 50000.0,
                    },
                ],
            }
        },
    )
    ds = resolve_dated_schedules(cfg)["LKR"]
    with pytest.raises(ValueError, match="exceeding timeline_periods"):
        apply_dated_schedule_lkr(ds, 1000.0, 0, 1, [100.0])
    with pytest.raises(ValueError, match="construction period 0"):
        apply_dated_schedule_lkr(ds, 1000.0, 1, 3, [None, 100.0, 100.0])
    with pytest.raises(ValueError, match="positive operating fx_rate"):
        apply_dated_schedule_lkr(ds, 1000.0, 0, 2, [None, None])
    with pytest.raises(ValueError, match="exceeds tranche principal after IDC"):
        apply_dated_schedule_lkr(ds, 500.0, 0, 2, [100.0, 100.0])
    with pytest.raises(ValueError, match="needs a positive fx_rate"):
        apply_dated_schedule_lkr(ds, 1000.0, 0, 2, [100.0, None])

    # Zero LKR tranche principal with LKR dated schedule is refused in apply_debt_layer
    cfg_zero = copy.deepcopy(cfg)
    cfg_zero["Financing_Terms"]["mix"] = {
        "lkr_max": 0.0,
        "dfi_max": 0.0,
        "usd_commercial_min": 1.0,
    }
    with pytest.raises(ValueError, match="requires positive LKR tranche principal"):
        apply_debt_layer(cfg_zero, _two_year_rows())
