"""Unit tests for ``finance.bess_revenue`` — BESS capacity-charge revenue.

Pins the capacity-charge model for the CEB standalone-BESS tender: a ``type: bess``
technology earns ``R x power_mw x 12 x availability_factor x dispatchable_ratio``
(LKR), flat over its contract term — NOT generation revenue. Fail-loud on a mis-keyed
BESS block (CESSPIT), and ``None``/``0.0`` when no BESS is present so wind/solar runs
stay byte-identical.
"""

from __future__ import annotations

import pytest

from finance.bess_revenue import (
    SUPPORTED_BESS_REVENUE_MODELS,
    _ld_availability_derate,
    _resolve_project_life_years,
    bess_augmentation_capex_lkr_for_year,
    bess_revenue_lkr_for_year,
    mdsc_soh_for_year,
    resolve_bess_specs,
)


def _cfg(**revenue_overrides) -> dict:
    """A one-BESS config; revenue kwargs override the capacity-charge defaults."""
    revenue = {
        "model": "capacity_charge",
        "capacity_charge_lkr_per_mw_month": 2_000_000,
    }
    revenue.update(revenue_overrides)
    return {
        "generation": {
            "technologies": {
                "bess_unit": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 10.0,
                    "energy_mwh": 40.0,
                    "revenue": revenue,
                }
            }
        }
    }


# ── resolution ────────────────────────────────────────────────────────────────


def test_none_without_generation_block():
    assert resolve_bess_specs({}) is None
    assert resolve_bess_specs({"project": {"capacity_mw": 10}}) is None


def test_none_when_only_generation_techs():
    cfg = {"generation": {"technologies": {"wind": {"capacity_factor": 0.34}}}}
    assert resolve_bess_specs(cfg) is None


def test_only_explicit_type_bess_is_picked_up():
    # a storage-shaped block WITHOUT an explicit type: bess is not a BESS here
    cfg = {"generation": {"technologies": {"b": {"power_mw": 10, "energy_mwh": 40}}}}
    assert resolve_bess_specs(cfg) is None


def test_resolves_spec_fields():
    specs = resolve_bess_specs(_cfg(contract_years=15))
    assert specs is not None and len(specs) == 1
    s = specs[0]
    assert s["technology"] == "bess_unit"
    assert s["power_mw"] == 10.0
    assert s["r_lkr_per_mw_month"] == 2_000_000
    assert s["contract_years"] == 15


def test_factor_and_contract_defaults():
    s = resolve_bess_specs(_cfg())[0]
    assert s["availability_factor"] == 1.0
    assert s["dispatchable_ratio"] == 1.0
    assert s["contract_years"] is None  # paid for full project life when unset


@pytest.mark.parametrize("field", ["availability_factor", "dispatchable_ratio"])
@pytest.mark.parametrize("bad", [1.5, -0.2, 97, "x"])
def test_derate_factors_out_of_range_fail_loud(field, bad):
    """Both downside levers must be in [0, 1] — a mis-keyed value (97 vs 0.97, or a
    stray sign) raises rather than silently inflating/negating the capacity charge."""
    with pytest.raises(ValueError, match=field):
        resolve_bess_specs(_cfg(**{field: bad}))


@pytest.mark.parametrize("field", ["availability_factor", "dispatchable_ratio"])
def test_derate_factors_accept_valid_range(field):
    spec = resolve_bess_specs(_cfg(**{field: 0.85}))[0]
    assert spec[field] == 0.85


@pytest.mark.parametrize("bad", [0, -5, 2.5, "ten"])
def test_contract_years_must_be_positive_whole_number(bad):
    with pytest.raises(ValueError, match="contract_years"):
        resolve_bess_specs(_cfg(contract_years=bad))


def test_energy_duration_cross_assert():
    # power 10 x duration 4 = 40 MWh -> ok; a mismatched energy_mwh raises
    ok = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "energy_mwh": 40.0,
                    "duration_h": 4.0,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1,
                    },
                }
            }
        }
    }
    assert resolve_bess_specs(ok) is not None
    bad = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "energy_mwh": 80.0,
                    "duration_h": 4.0,  # 80 != 40
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1,
                    },
                }
            }
        }
    }
    with pytest.raises(ValueError, match="reconcile"):
        resolve_bess_specs(bad)


def test_bess_revenue_model_without_type_fails_loud():
    """A block declaring a BESS revenue model but not typed bess is a mis-key that would
    silently earn zero — it must raise."""
    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "power_mw": 10.0,  # no type: bess
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1,
                    },
                }
            }
        }
    }
    with pytest.raises(ValueError, match="not type"):
        resolve_bess_specs(cfg)


@pytest.mark.parametrize(
    "block, match",
    [
        (
            {
                "type": "bess",
                "revenue": {
                    "model": "capacity_charge",
                    "capacity_charge_lkr_per_mw_month": 1,
                },
            },
            "power_mw",
        ),
        ({"type": "bess", "duration_h": 4.0, "power_mw": 10}, "revenue"),
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "revenue": {"model": "arbitrage"},
            },
            "model",
        ),
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "revenue": {"model": "capacity_charge"},
            },
            "capacity_charge_lkr_per_mw_month",
        ),
    ],
)
def test_malformed_bess_fails_loud(block, match):
    cfg = {"generation": {"technologies": {"b": block}}}
    with pytest.raises(ValueError, match=match):
        resolve_bess_specs(cfg)


def test_supported_models():
    assert SUPPORTED_BESS_REVENUE_MODELS == (
        "capacity_charge",
        "energy_tariff",
        "held",
        "capacity_charge_plus_night_peak",
    )


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_power_mw_is_rejected(bad):
    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": bad,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1,
                    },
                }
            }
        }
    }
    with pytest.raises(ValueError, match="power_mw"):
        resolve_bess_specs(cfg)


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_capacity_charge_rate_is_rejected(bad):
    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 10,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": bad,
                    },
                }
            }
        }
    }
    with pytest.raises(ValueError, match="capacity_charge_lkr_per_mw_month"):
        resolve_bess_specs(cfg)


# ── the annual charge ───────────────────────────────────────────────────────────


def test_charge_is_r_times_mw_times_12():
    specs = resolve_bess_specs(_cfg(contract_years=15))
    assert bess_revenue_lkr_for_year(specs, 0) == pytest.approx(2_000_000 * 10 * 12)


def test_charge_is_flat_across_the_contract_then_zero():
    specs = resolve_bess_specs(_cfg(contract_years=15))
    full = 2_000_000 * 10 * 12
    assert bess_revenue_lkr_for_year(specs, 0) == pytest.approx(full)
    assert bess_revenue_lkr_for_year(specs, 14) == pytest.approx(full)  # last yr
    assert bess_revenue_lkr_for_year(specs, 15) == 0.0  # contract expired


def test_charge_factors_derate():
    specs = resolve_bess_specs(_cfg(availability_factor=0.9, dispatchable_ratio=0.8))
    assert bess_revenue_lkr_for_year(specs, 0) == pytest.approx(
        2_000_000 * 10 * 12 * 0.9 * 0.8
    )


def test_none_and_empty_are_zero():
    assert bess_revenue_lkr_for_year(None, 0) == 0.0
    assert bess_revenue_lkr_for_year([], 3) == 0.0


def test_multiple_bess_are_summed():
    cfg = {
        "generation": {
            "technologies": {
                "b1": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 10,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 1_000_000,
                    },
                },
                "b2": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 5,
                    "revenue": {
                        "model": "capacity_charge",
                        "capacity_charge_lkr_per_mw_month": 2_000_000,
                    },
                },
            }
        }
    }
    specs = resolve_bess_specs(cfg)
    assert bess_revenue_lkr_for_year(specs, 0) == pytest.approx(
        (10 * 1_000_000 + 5 * 2_000_000) * 12
    )


# ── energy_tariff model (night-peak Solar+BESS) ─────────────────────────────────


def _energy_cfg(**revenue_overrides) -> dict:
    revenue = {
        "model": "energy_tariff",
        "tariff_lkr_per_kwh": 45.80,
        "cycles_per_year": 365,
        "round_trip_efficiency": 0.90,  # explicit override (NOT the 0.85 default); formula test below uses this same value
    }
    revenue.update(revenue_overrides)
    return {
        "generation": {
            "technologies": {
                "bess_pv": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 10.0,
                    "energy_mwh": 40.0,
                    "revenue": revenue,
                }
            }
        }
    }


def test_energy_tariff_revenue_formula():
    specs = resolve_bess_specs(_energy_cfg(contract_years=10))
    assert specs[0]["model"] == "energy_tariff"
    # energy_mwh × 1000 × cycles × RTE × availability × tariff
    expected = 40.0 * 1000 * 365 * 0.90 * 1.0 * 45.80
    assert bess_revenue_lkr_for_year(specs, 0) == pytest.approx(expected)
    assert bess_revenue_lkr_for_year(specs, 9) == pytest.approx(expected)  # last yr
    assert bess_revenue_lkr_for_year(specs, 10) == 0.0  # contract expired


def test_energy_tariff_defaults_cycles_and_rte():
    s = resolve_bess_specs(
        {
            "generation": {
                "technologies": {
                    "b": {
                        "type": "bess",
                        "duration_h": 4.0,
                        "power_mw": 10.0,
                        "energy_mwh": 40.0,
                        "revenue": {
                            "model": "energy_tariff",
                            "tariff_lkr_per_kwh": 45.80,
                        },
                    }
                }
            }
        }
    )[0]
    assert s["cycles_per_year"] == 365.0  # one cycle/day default
    assert s["round_trip_efficiency"] == 0.85  # default RTE (NREL ATB 2024, #588)


@pytest.mark.parametrize(
    "block, match",
    [
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "energy_mwh": None,
                "revenue": {"model": "energy_tariff"},
            },
            "energy_mwh",
        ),
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "energy_mwh": 40,
                "revenue": {"model": "energy_tariff"},
            },
            "tariff_lkr_per_kwh",
        ),
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "energy_mwh": 40,
                "revenue": {
                    "model": "energy_tariff",
                    "tariff_lkr_per_kwh": 45.8,
                    "cycles_per_year": 0,
                },
            },
            "cycles_per_year",
        ),
        (
            {
                "type": "bess",
                "duration_h": 4.0,
                "power_mw": 10,
                "energy_mwh": 40,
                "revenue": {
                    "model": "energy_tariff",
                    "tariff_lkr_per_kwh": 45.8,
                    "round_trip_efficiency": 1.5,
                },
            },
            "round_trip_efficiency",
        ),
    ],
)
def test_energy_tariff_malformed_fails_loud(block, match):
    with pytest.raises(ValueError, match=match):
        resolve_bess_specs({"generation": {"technologies": {"b": block}}})


# ── MDSC degradation (#470 BESS-1a) ─────────────────────────────────────────────


def test_mdsc_defaults_are_no_fade():
    # Absent keys -> no fade (byte-identical) + the documented 0.70 floor default.
    spec = resolve_bess_specs(_cfg())[0]
    assert spec["mdsc_fade_pct_annual"] == 0.0
    assert spec["mdsc_floor_soh"] == pytest.approx(0.70)


def test_mdsc_soh_identity_when_no_fade():
    spec = resolve_bess_specs(_cfg())[0]
    assert all(mdsc_soh_for_year(spec, t) == 1.0 for t in (0, 1, 5, 10, 20))


def test_mdsc_soh_declines_with_fade():
    spec = resolve_bess_specs(_cfg(mdsc_fade_pct_annual=0.011))[0]
    assert mdsc_soh_for_year(spec, 0) == pytest.approx(1.0)  # year 1 undiminished
    assert mdsc_soh_for_year(spec, 1) == pytest.approx(0.989)
    assert mdsc_soh_for_year(spec, 10) == pytest.approx(0.989**10)
    assert mdsc_soh_for_year(spec, 5) < mdsc_soh_for_year(spec, 1)


def test_mdsc_soh_floored():
    # A steep fade hits the floor and stops there.
    spec = resolve_bess_specs(_cfg(mdsc_fade_pct_annual=0.10, mdsc_floor_soh=0.80))[0]
    assert mdsc_soh_for_year(spec, 50) == pytest.approx(0.80)


def test_revenue_flat_when_no_fade_byte_identical():
    specs = resolve_bess_specs(_cfg())
    y0 = bess_revenue_lkr_for_year(specs, 0)
    assert all(bess_revenue_lkr_for_year(specs, t) == y0 for t in (1, 5, 10))


def test_revenue_declines_with_fade():
    specs = resolve_bess_specs(_cfg(mdsc_fade_pct_annual=0.011))
    y0 = bess_revenue_lkr_for_year(specs, 0)
    y10 = bess_revenue_lkr_for_year(specs, 10)
    assert y10 < y0
    assert y10 == pytest.approx(y0 * (0.989**10))


@pytest.mark.parametrize("bad", [1.0, 1.1, -0.1])
def test_fade_rate_out_of_range_fails_loud(bad):
    with pytest.raises(ValueError, match="mdsc_fade_pct_annual"):
        resolve_bess_specs(_cfg(mdsc_fade_pct_annual=bad))


def test_floor_soh_out_of_range_fails_loud():
    with pytest.raises(ValueError, match="mdsc_floor_soh"):
        resolve_bess_specs(_cfg(mdsc_floor_soh=1.5))


def test_fade_applies_to_energy_tariff_model_too():
    cfg = {
        "generation": {
            "technologies": {
                "b": {
                    "type": "bess",
                    "duration_h": 4.0,
                    "power_mw": 10.0,
                    "energy_mwh": 40.0,
                    "revenue": {
                        "model": "energy_tariff",
                        "tariff_lkr_per_kwh": 45.8,
                        "mdsc_fade_pct_annual": 0.005,
                    },
                }
            }
        }
    }
    specs = resolve_bess_specs(cfg)
    assert bess_revenue_lkr_for_year(specs, 10) < bess_revenue_lkr_for_year(specs, 0)


# ── Augmentation (#470 BESS-1b) ─────────────────────────────────────────────────


def test_augmentation_default_is_empty_byte_identical():
    spec = resolve_bess_specs(_cfg())[0]
    assert spec["augmentation_events"] == []
    # No schedule -> no capex any year, soh unaffected by augmentation.
    assert bess_augmentation_capex_lkr_for_year([spec], 9, 300.0) == 0.0


def test_augmentation_schedule_parsed_and_sorted():
    spec = resolve_bess_specs(
        _cfg(
            augmentation_schedule=[
                {"year": 10, "capex_usd": 5_000_000},
                {"year": 5, "capex_usd": 1_000_000, "restore_to_soh": 0.95},
            ]
        )
    )[0]
    evs = spec["augmentation_events"]
    assert [e["year"] for e in evs] == [5, 10]  # sorted ascending
    assert evs[0]["restore_to_soh"] == 0.95
    assert evs[1]["restore_to_soh"] == 1.0  # default full restore


def test_augmentation_capex_lands_in_the_event_year_only():
    specs = resolve_bess_specs(
        _cfg(augmentation_schedule=[{"year": 10, "capex_usd": 5_000_000}])
    )
    # Year 10 is 0-based index 9; capex = 5e6 USD * fx.
    assert bess_augmentation_capex_lkr_for_year(specs, 9, 300.0) == pytest.approx(
        5_000_000 * 300.0
    )
    assert bess_augmentation_capex_lkr_for_year(specs, 8, 300.0) == 0.0
    assert bess_augmentation_capex_lkr_for_year(specs, 10, 300.0) == 0.0


def test_augmentation_restores_soh():
    spec = resolve_bess_specs(
        _cfg(
            mdsc_fade_pct_annual=0.05,
            augmentation_schedule=[{"year": 11, "capex_usd": 5_000_000}],
        )
    )[0]
    soh_y10 = mdsc_soh_for_year(spec, 9)  # operating year 10, pre-augmentation
    soh_y11 = mdsc_soh_for_year(spec, 10)  # operating year 11, the augmentation year
    assert soh_y11 == pytest.approx(1.0)  # restored to full at the event
    assert soh_y11 > soh_y10  # the curve jumps back up
    # ...then re-fades from the restore point.
    assert mdsc_soh_for_year(spec, 12) < soh_y11


@pytest.mark.parametrize(
    "bad, match",
    [
        ([{"year": 0, "capex_usd": 1}], "year"),
        ([{"year": 2.5, "capex_usd": 1}], "year"),
        ([{"year": 5, "capex_usd": -1}], "capex_usd"),
        ([{"year": 5, "capex_usd": 1, "restore_to_soh": 1.5}], "restore_to_soh"),
        ({"year": 5, "capex_usd": 1}, "must be a list"),
    ],
)
def test_augmentation_schedule_malformed_fails_loud(bad, match):
    with pytest.raises(ValueError, match=match):
        resolve_bess_specs(_cfg(augmentation_schedule=bad))


# ── #606: opt-in NREL-BLAST separable calendar+cycle SoH model ──────────────────


def test_soh_model_defaults_to_geometric_byte_identical():
    # Absent revenue.soh_model -> the geometric curve is tagged and byte-identical.
    spec = resolve_bess_specs(_cfg())[0]
    assert spec["soh_model"] == "geometric"
    assert spec["mdsc_fade_pct_annual"] == 0.0
    assert all(mdsc_soh_for_year(spec, t) == 1.0 for t in (0, 1, 5, 10, 20))


def test_explicit_geometric_matches_default_curve():
    # An explicit soh_model: geometric behaves exactly like the absent default (compounding).
    spec = resolve_bess_specs(_cfg(soh_model="geometric", mdsc_fade_pct_annual=0.011))[
        0
    ]
    assert spec["soh_model"] == "geometric"
    assert mdsc_soh_for_year(spec, 1) == pytest.approx(0.989)
    assert mdsc_soh_for_year(spec, 10) == pytest.approx(
        0.989**10
    )  # compounding, not linear


def test_separable_calendar_only_is_linear():
    # Calendar-only fade: soh(n) = 1 - calendar * n (linear, NOT compounding).
    spec = resolve_bess_specs(
        _cfg(soh_model="separable_calendar_cycle", calendar_fade_pct_annual=0.02)
    )[0]
    assert spec["soh_model"] == "separable_calendar_cycle"
    assert spec["mdsc_fade_pct_annual"] == pytest.approx(0.02)  # no cycle channel
    assert mdsc_soh_for_year(spec, 0) == pytest.approx(1.0)
    assert mdsc_soh_for_year(spec, 5) == pytest.approx(0.90)  # 1 - 0.02*5, linear
    assert mdsc_soh_for_year(spec, 10) == pytest.approx(0.80)  # 1 - 0.02*10


def test_separable_cycle_only_scales_with_efc_throughput():
    # Cycle-only fade: annual rate = per_efc * cycles/yr * DoD. A capacity-charge BESS
    # defaults to 365 cycles/yr at 0.80 DoD -> 292 EFC/yr.
    spec = resolve_bess_specs(
        _cfg(soh_model="separable_calendar_cycle", cycle_fade_pct_per_efc=0.00005)
    )[0]
    assert spec["mdsc_fade_pct_annual"] == pytest.approx(0.00005 * 365 * 0.80)
    assert mdsc_soh_for_year(spec, 1) == pytest.approx(1.0 - 0.00005 * 292.0)


def test_separable_uses_declared_cycles_and_dod_for_efc():
    # Explicit cycles_per_year / depth_of_discharge override the per-model EFC defaults.
    spec = resolve_bess_specs(
        _cfg(
            soh_model="separable_calendar_cycle",
            cycle_fade_pct_per_efc=0.0001,
            cycles_per_year=200,
            depth_of_discharge=0.5,
        )
    )[0]
    assert spec["mdsc_fade_pct_annual"] == pytest.approx(0.0001 * 200 * 0.5)  # 0.01/yr


def test_separable_calendar_plus_cycle_superpose_linearly():
    spec = resolve_bess_specs(
        _cfg(
            soh_model="separable_calendar_cycle",
            calendar_fade_pct_annual=0.008,
            cycle_fade_pct_per_efc=0.00003,
            cycles_per_year=365,
            depth_of_discharge=0.40,
        )
    )[0]
    expected = 0.008 + 0.00003 * 365 * 0.40  # 0.008 + 0.004380
    assert spec["mdsc_fade_pct_annual"] == pytest.approx(expected)
    assert mdsc_soh_for_year(spec, 3) == pytest.approx(1.0 - expected * 3)


def test_separable_curve_is_floored():
    spec = resolve_bess_specs(
        _cfg(
            soh_model="separable_calendar_cycle",
            calendar_fade_pct_annual=0.10,
            mdsc_floor_soh=0.80,
        )
    )[0]
    # 1 - 0.10*n would fall below 0.80 by year 3, but the floor bounds it.
    assert mdsc_soh_for_year(spec, 50) == pytest.approx(0.80)
    assert mdsc_soh_for_year(spec, 3) == pytest.approx(0.80)


def test_separable_augmentation_resets_the_fade_origin():
    # An augmentation restores SoH to restore_to_soh at its year, then re-fades LINEARLY.
    spec = resolve_bess_specs(
        _cfg(
            soh_model="separable_calendar_cycle",
            calendar_fade_pct_annual=0.02,
            augmentation_schedule=[{"year": 11, "capex_usd": 5_000_000}],
        )
    )[0]
    soh_y10 = mdsc_soh_for_year(spec, 9)  # operating year 10, pre-augmentation
    assert soh_y10 == pytest.approx(1.0 - 0.02 * 9)  # 0.82
    assert mdsc_soh_for_year(spec, 10) == pytest.approx(1.0)  # restored at the event
    assert mdsc_soh_for_year(spec, 12) == pytest.approx(
        1.0 - 0.02 * 2
    )  # re-fades from origin


def test_separable_revenue_declines_linearly():
    specs = resolve_bess_specs(
        _cfg(soh_model="separable_calendar_cycle", calendar_fade_pct_annual=0.02)
    )
    y0 = bess_revenue_lkr_for_year(specs, 0)
    y5 = bess_revenue_lkr_for_year(specs, 5)
    assert y5 == pytest.approx(y0 * 0.90)  # linear, not (1-0.02)^5


def test_separable_applies_to_energy_tariff_model_too():
    spec = resolve_bess_specs(
        _energy_cfg(
            soh_model="separable_calendar_cycle",
            calendar_fade_pct_annual=0.01,
        )
    )[0]
    assert spec["soh_model"] == "separable_calendar_cycle"
    assert mdsc_soh_for_year(spec, 4) == pytest.approx(1.0 - 0.01 * 4)


def test_unknown_soh_model_fails_loud():
    with pytest.raises(ValueError, match="soh_model"):
        resolve_bess_specs(_cfg(soh_model="linear"))


def test_geometric_with_separable_key_fails_loud():
    # A separable key under the (default) geometric model is a mis-config, not silent.
    with pytest.raises(ValueError, match="calendar_fade_pct_annual"):
        resolve_bess_specs(_cfg(calendar_fade_pct_annual=0.02))
    with pytest.raises(ValueError, match="cycle_fade_pct_per_efc"):
        resolve_bess_specs(_cfg(soh_model="geometric", cycle_fade_pct_per_efc=0.0001))


def test_separable_with_geometric_key_fails_loud():
    with pytest.raises(ValueError, match="mdsc_fade_pct_annual"):
        resolve_bess_specs(
            _cfg(
                soh_model="separable_calendar_cycle",
                calendar_fade_pct_annual=0.02,
                mdsc_fade_pct_annual=0.011,
            )
        )


@pytest.mark.parametrize(
    "field", ["calendar_fade_pct_annual", "cycle_fade_pct_per_efc"]
)
@pytest.mark.parametrize("bad", [1.0, 1.1, -0.1, "x"])
def test_separable_fade_rate_out_of_range_fails_loud(field, bad):
    with pytest.raises(ValueError, match=field):
        resolve_bess_specs(_cfg(soh_model="separable_calendar_cycle", **{field: bad}))


def test_separable_combined_rate_out_of_range_fails_loud():
    # Individually-valid channels whose SUPERPOSITION exceeds [0, 1) still fail loud.
    with pytest.raises(ValueError, match="separable annual fade rate"):
        resolve_bess_specs(
            _cfg(
                soh_model="separable_calendar_cycle",
                calendar_fade_pct_annual=0.5,
                cycle_fade_pct_per_efc=0.5,
            )
        )


def test_separable_bad_cycles_and_dod_fail_loud():
    with pytest.raises(ValueError, match="cycles_per_year"):
        resolve_bess_specs(
            _cfg(
                soh_model="separable_calendar_cycle",
                calendar_fade_pct_annual=0.01,
                cycles_per_year=-1,
            )
        )
    with pytest.raises(ValueError, match="depth_of_discharge"):
        resolve_bess_specs(
            _cfg(
                soh_model="separable_calendar_cycle",
                cycle_fade_pct_per_efc=0.0001,
                depth_of_discharge=80,
            )
        )


# ── BESS-2 (#486): opt-in liquidated-damages availability derate ────────────────


def test_ld_availability_derate_formula():
    # at/above the 97% guarantee -> no penalty, capped at 1.0
    assert _ld_availability_derate(97.0, tech="b") == 1.0
    assert _ld_availability_derate(99.5, tech="b") == 1.0
    # below the guarantee -> 2x-per-point derate
    assert _ld_availability_derate(94.0, tech="b") == pytest.approx(0.94)
    assert _ld_availability_derate(90.0, tech="b") == pytest.approx(0.86)
    # clipped at 0 for a catastrophic month
    assert _ld_availability_derate(0.0, tech="b") == 0.0


@pytest.mark.parametrize("bad", [-1.0, 100.1, "x", None])
def test_ld_availability_derate_out_of_range_fails_loud(bad):
    with pytest.raises(ValueError, match="monthly_availability_pct"):
        _ld_availability_derate(bad, tech="b")


def test_monthly_availability_pct_opts_into_ld_derate():
    # a 94% availability month -> 0.94 derate, replacing the static availability_factor
    spec = resolve_bess_specs(_cfg(monthly_availability_pct=94.0))[0]
    assert spec["availability_factor"] == pytest.approx(0.94)


def test_static_availability_factor_used_when_no_monthly_pct():
    # absent monthly_availability_pct -> the static factor path is byte-identical
    spec = resolve_bess_specs(_cfg(availability_factor=0.9))[0]
    assert spec["availability_factor"] == 0.9


# ── BESS-5 (#486): contract_years must not exceed the project life ──────────────


def _cfg_with_life(life_years, **revenue_overrides) -> dict:
    cfg = _cfg(**revenue_overrides)
    cfg["project"] = {"capacity_mw": 10.0, "life_years": life_years}
    return cfg


def test_contract_years_exceeding_project_life_fails_loud():
    with pytest.raises(ValueError, match="exceeds the project life"):
        resolve_bess_specs(_cfg_with_life(15, contract_years=20))


def test_contract_years_within_project_life_ok():
    spec = resolve_bess_specs(_cfg_with_life(15, contract_years=15))[0]
    assert spec["contract_years"] == 15


def test_contract_years_guard_is_noop_without_a_declared_life():
    # no project life anywhere -> the guard cannot false-positive on a minimal config
    assert _resolve_project_life_years(_cfg(contract_years=99)) is None
    spec = resolve_bess_specs(_cfg(contract_years=99))[0]
    assert spec["contract_years"] == 99


@pytest.mark.parametrize(
    "path",
    [
        ("project", "life_years"),
        ("returns", "project_life_years"),
        ("timeline", "ops_years"),
        ("project", "project_life_years"),
    ],
)
def test_resolve_project_life_reads_each_standard_path(path):
    cfg = {path[0]: {path[1]: 12}}
    assert _resolve_project_life_years(cfg) == 12
