"""Coverage-focused tests for ``finance.cashflow_v14_params``.

These exercise the parameter resolvers and validators along their multi-path
precedence branches and documented ``ValueError`` raises. No economic magic
numbers are hardcoded: every expected value is either DERIVED from the engine's
own config-sourced FX fallback (queried in the test) or computed from first
principles, and structural assertions (signs, ranges, membership, raises) carry
the rest.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.fx.fx_fetch import default_fx_lkr_per_usd
from finance.cashflow_v14_params import (
    PROJECT_LIFE_FIELDS,
    _build_cashflow_params,
    _extract_parameters,
    _extract_project_life_years,
    _resolve_fx_start,
    _resolve_tariff_lkr_per_kwh,
    validate_parameters,
    with_project_life,
)
from finance.cashflow_v14_tax import TaxConfig

# A minimal v14-compliant cashflow config used as the clean baseline that each
# negative-path test perturbs in exactly one place.
BASE_CONFIG: Dict[str, Any] = {
    "project": {
        "capacity_mw": 100.0,
        "capacity_factor": 0.40,
        "project_life_years": 20,
    },
    "tariff": {"lkr_per_kwh": 20.0},
    "opex": {"usd_per_year": 3_000_000.0},
    "tax": {"corporate_tax_rate": 0.30, "depreciation_years": 15},
}


def _cfg() -> Dict[str, Any]:
    """Return a deep copy of the compliant baseline for safe mutation."""
    return copy.deepcopy(BASE_CONFIG)


def _validate_error(cfg: Dict[str, Any]) -> str:
    """Run strict validation expecting failure; return the raised message."""
    with pytest.raises(ValueError) as excinfo:
        validate_parameters(cfg)
    return str(excinfo.value)


# ---------------------------------------------------------------------------
# _resolve_fx_start
# ---------------------------------------------------------------------------


def test_fx_start_prefers_explicit_positive_rate() -> None:
    """An explicit positive ``fx.start_lkr_per_usd`` is returned verbatim (line 84)."""
    explicit = 305.5
    assert _resolve_fx_start({"fx": {"start_lkr_per_usd": explicit}}) == explicit


def test_fx_start_falls_back_to_config_default() -> None:
    """With no fx block the config-sourced reference rate is used, not a literal."""
    assert _resolve_fx_start({}) == default_fx_lkr_per_usd()


def test_fx_start_refuses_a_non_positive_rate() -> None:
    """A stated rate of zero is refused, not swapped for the config default (#3061)."""
    with pytest.raises(ValueError, match=r"fx\.start_lkr_per_usd.*above 0"):
        _resolve_fx_start({"fx": {"start_lkr_per_usd": 0.0}})


# ---------------------------------------------------------------------------
# _resolve_tariff_lkr_per_kwh — precedence across LKR / USD-MWh / USD-kWh
# ---------------------------------------------------------------------------


def test_tariff_lkr_direct_passthrough() -> None:
    """A direct LKR/kWh tariff is returned unchanged."""
    assert _resolve_tariff_lkr_per_kwh({"tariff": {"lkr_per_kwh": 22.5}}) == 22.5


def test_tariff_usd_per_mwh_converted_via_fx() -> None:
    """USD/MWh converts to LKR/kWh via fx_start / 1000 (first-principles check)."""
    usd_mwh = 75.0
    fx = _resolve_fx_start({})
    got = _resolve_tariff_lkr_per_kwh({"tariff": {"usd_per_mwh": usd_mwh}})
    assert got == pytest.approx(usd_mwh * fx / 1000.0)


def test_tariff_usd_per_kwh_converted_via_fx() -> None:
    """USD/kWh converts to LKR/kWh by multiplying fx_start (line 134)."""
    usd_kwh = 0.06
    fx = _resolve_fx_start({})
    got = _resolve_tariff_lkr_per_kwh({"tariff": {"usd_per_kwh": usd_kwh}})
    assert got == pytest.approx(usd_kwh * fx)


def test_tariff_missing_returns_none() -> None:
    """No tariff in any supported unit resolves to None."""
    assert _resolve_tariff_lkr_per_kwh({"project": {}}) is None


# ---------------------------------------------------------------------------
# _extract_project_life_years — stated by the scenario, never worked out (#2712)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", PROJECT_LIFE_FIELDS)
@pytest.mark.parametrize("value", [27, 27.0, "27"])
def test_life_from_each_field_that_states_it(path: tuple[str, str], value: Any) -> None:
    assert _extract_project_life_years({path[0]: {path[1]: value}}, log=True) == 27


@pytest.mark.parametrize(
    "scenario",
    [
        {"project": {}},
        {"Financing_Terms": {"tenor_years": 18}},
        {"project": {"construction_years": 2, "operating_years": 20}},
        {"timeline": {"ops_years": 20}},
        {"schedule": [{"unrelated": 3}, {"operating_life_years": 25}]},
    ],
)
def test_life_is_not_guessed(scenario: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="does not state the project life"):
        _extract_project_life_years(scenario, log=False)


@pytest.mark.parametrize("bad", [0, 4, 61, 20.5, True, "long", float("nan")])
def test_a_faulty_life_is_refused_by_name(bad: Any) -> None:
    scenario = {"project": {"life_years": 20}, "returns": {"project_life_years": bad}}
    with pytest.raises(ValueError, match="returns.project_life_years must be a whole"):
        _extract_project_life_years(scenario, log=False)


@pytest.mark.parametrize(
    "other",
    [
        ("returns", "project_life_years"),
        ("timeline", "ops_years"),
        ("project", "operating_years"),
    ],
)
def test_lives_that_disagree_are_refused(other: tuple[str, str]) -> None:
    scenario: dict[str, Any] = {"project": {"life_years": 25}}
    scenario.setdefault(other[0], {})[other[1]] = 20
    with pytest.raises(ValueError, match="project.life_years = 25, .* = 20"):
        _extract_project_life_years(scenario, log=False)


# ---------------------------------------------------------------------------
# _build_cashflow_params — degradation handling + required-field guard
# ---------------------------------------------------------------------------


def test_build_negative_degradation_raises() -> None:
    """A negative degradation_pct raises before params are assembled (line 237)."""
    cfg = _cfg()
    cfg["project"]["degradation_pct"] = -5.0
    with pytest.raises(ValueError, match="degradation_pct"):
        _build_cashflow_params(cfg)


def test_build_high_degradation_warns_but_builds() -> None:
    """A high degradation_pct (>5%) still builds; per-year fraction > 0.05 (line 242)."""
    cfg = _cfg()
    cfg["project"]["degradation_pct"] = 6.0
    params = _build_cashflow_params(cfg)
    # 6% -> 0.06/yr, which exceeds the 0.05 warning threshold.
    assert params.degradation == pytest.approx(0.06)
    assert params.degradation > 0.05


def test_build_missing_required_field_raises() -> None:
    """A zero capacity trips the required-field guard (lines 452, 474)."""
    cfg = _cfg()
    cfg["project"]["capacity_mw"] = 0.0
    with pytest.raises(ValueError, match="capacity_mw"):
        _build_cashflow_params(cfg)


def test_build_clean_config_passes_required_guard() -> None:
    """The compliant baseline assembles without tripping the guard."""
    params = _build_cashflow_params(_cfg())
    assert params.project_life_years == 20
    assert params.capacity_mw == 100.0
    assert 0.0 < params.capacity_factor <= 1.0


# ---------------------------------------------------------------------------
# enhanced_capital_allowance_multiple — resolved + validated by the LIVE TaxConfig path
#
# Re-audit #1: the parallel resolution that once lived in _build_cashflow_params fed a
# CashflowParams field NO computation read (the live depreciation path reads
# tax_config.enhanced_capital_allowance_multiple). That dead second source of truth was
# removed; the multiplier is now resolved + validated exactly once, in
# cashflow_v14_tax.TaxConfig. These pins moved with it.
# ---------------------------------------------------------------------------


def _tax_config(**overrides: Any) -> TaxConfig:
    """A valid TaxConfig; override individual fields for the assertion under test."""
    base: Dict[str, Any] = dict(
        corporate_tax_rate=0.30,
        depreciation_method="straight_line",
        depreciation_start_year=1,
        depreciation_years=10,
        enhanced_allowance_applies=True,
        enhanced_capital_allowance_multiple=1.0,
        loss_carryforward_years=6,
        tax_holiday_start_year=1,
        tax_holiday_years=0,
        wht_on_interest_to_nonresidents=0.0,
        wht_on_interest_enabled=False,
        wht_gross_up=False,
    )
    base.update(overrides)
    return TaxConfig(**base)


def test_enhanced_allowance_multiplier_taken_as_is() -> None:
    """A 1.5 (150% enhanced) multiplier is taken as-is, NOT the old buggy 0.015."""
    assert (
        _tax_config(
            enhanced_capital_allowance_multiple=1.5
        ).enhanced_capital_allowance_multiple
        == 1.5
    )


def test_enhanced_allowance_zero_is_preserved_not_defaulted() -> None:
    """A legitimate 0.0 is preserved (CESSPIT), not coerced to 1.0."""
    assert (
        _tax_config(
            enhanced_capital_allowance_multiple=0.0
        ).enhanced_capital_allowance_multiple
        == 0.0
    )


def test_enhanced_allowance_negative_raises_in_taxconfig() -> None:
    """A negative multiplier fails loud in TaxConfig.__post_init__ (the live single source)."""
    with pytest.raises(ValueError, match="enhanced_capital_allowance_multiple"):
        _tax_config(enhanced_capital_allowance_multiple=-0.5)


def test_enhanced_allowance_is_not_a_cashflowparams_field() -> None:
    """The dead second source of truth is gone: CashflowParams no longer carries it."""
    import dataclasses

    from finance.cashflow_v14_contracts import CashflowParams

    field_names = {f.name for f in dataclasses.fields(CashflowParams)}
    assert "enhanced_capital_allowance_multiple" not in field_names
    assert "enhanced_capital_allowance_pct" not in field_names


# ---------------------------------------------------------------------------
# _extract_parameters
# ---------------------------------------------------------------------------


def test_extract_parameters_returns_plain_dict() -> None:
    """_extract_parameters returns the dataclass fields as a plain dict (484-485)."""
    out = _extract_parameters(_cfg())
    assert isinstance(out, dict)
    assert out["project_life_years"] == 20
    assert out["capacity_mw"] == 100.0


# ---------------------------------------------------------------------------
# validate_parameters — each negative branch
# ---------------------------------------------------------------------------


def test_validate_clean_config() -> None:
    """The compliant baseline validates with no errors."""
    assert validate_parameters(_cfg()) == []


def test_validate_tax_rate_out_of_range() -> None:
    """An out-of-range corporate tax rate is reported (line 508)."""
    cfg = _cfg()
    cfg["tax"]["corporate_tax_rate"] = 150.0  # 150% even after pct->decimal is >1.0
    assert "corporate_tax_rate" in _validate_error(cfg)


def test_validate_capacity_factor_out_of_range() -> None:
    """A capacity factor above 1.0 (and above 100%) is reported (line 547)."""
    cfg = _cfg()
    cfg["project"]["capacity_factor"] = 200.0
    assert "capacity_factor" in _validate_error(cfg)


def test_validate_negative_degradation() -> None:
    """A negative degradation_pct is reported (line 573)."""
    cfg = _cfg()
    cfg["project"]["degradation_pct"] = -1.0
    msg = _validate_error(cfg)
    assert "degradation_pct" in msg and "must be >= 0" in msg


def test_validate_implausible_degradation() -> None:
    """A degradation_pct above 30%/yr is flagged as a likely unit error (line 577)."""
    cfg = _cfg()
    cfg["project"]["degradation_pct"] = 50.0
    assert "implausibly high" in _validate_error(cfg)


def test_validate_grid_loss_out_of_range() -> None:
    """A grid_loss decimal at/above 1.0 is reported (line 587)."""
    cfg = _cfg()
    cfg["project"]["grid_loss_pct"] = 150.0  # -> 1.5 after pct->decimal
    msg = _validate_error(cfg)
    assert "grid_loss_pct" in msg and "out of range" in msg


def test_validate_risk_haircut_out_of_range() -> None:
    """A risk haircut decimal at/above 1.0 is reported (line 601)."""
    cfg = _cfg()
    cfg["risk_adjustment"] = {"cfads_haircut_pct": 150.0}
    msg = _validate_error(cfg)
    assert "risk_haircut_pct" in msg and "out of range" in msg


def test_validate_depreciation_years_too_small() -> None:
    """A depreciation horizon below 1 year is reported (line 607)."""
    cfg = _cfg()
    cfg["tax"]["depreciation_years"] = 0
    msg = _validate_error(cfg)
    assert "depreciation_years" in msg and "must be >= 1" in msg


def test_validate_depreciation_years_malformed_is_named_error() -> None:
    """A present-but-non-coercible depreciation_years is a NAMED validation error (#585).

    Previously ``as_int`` swallowed the coercion failure, so a malformed value
    silently PASSED validation. The validator converts the new fail-loud raise
    into a collected, field-named error (keeping its report-all contract).
    """
    cfg = _cfg()
    cfg["tax"]["depreciation_years"] = "twelve-ish"
    msg = _validate_error(cfg)
    assert "depreciation_years" in msg and "cannot convert" in msg


def test_validate_fx_block_invalid() -> None:
    """An fx block lacking both a start rate and a curve list is reported (line 616)."""
    cfg = _cfg()
    cfg["fx"] = {"unrelated_key": 1}
    assert "fx: invalid" in _validate_error(cfg)


def test_validate_fx_block_with_curve_ok() -> None:
    """An fx block carrying an explicit curve list is accepted."""
    cfg = _cfg()
    cfg["fx"] = {"curve": [300.0, 310.0, 320.0]}
    assert validate_parameters(cfg) == []


def test_validate_missing_tax_rate_reported() -> None:
    """A missing corporate tax rate is reported as a required field."""
    cfg = _cfg()
    cfg["tax"].pop("corporate_tax_rate")
    assert "corporate_tax_rate" in _validate_error(cfg)


def test_enhanced_allowance_percent_typo_rejected_in_taxconfig() -> None:
    """A percent-style value (150 meaning 1.5) is a unit error: > 3.0 fails loud so a
    latent typo can't silently inflate the depreciable base ~100x."""
    with pytest.raises(ValueError, match="looks like a PERCENT"):
        _tax_config(enhanced_capital_allowance_multiple=150.0)
    # a real enhanced multiplier (<= 3.0) is accepted
    assert (
        _tax_config(
            enhanced_capital_allowance_multiple=1.5
        ).enhanced_capital_allowance_multiple
        == 1.5
    )


def test_an_edited_life_reaches_every_field_that_states_it() -> None:
    scenario = {
        "project": {"life_years": 20, "name": "A"},
        "returns": {"project_life_years": 20, "equity_discount_rate": 0.12},
        "timeline": {"ops_years": 20, "construction_years": 2},
    }
    edited = with_project_life(scenario, 25)
    assert _extract_project_life_years(edited, log=False) == 25
    assert edited["returns"] == {"project_life_years": 25, "equity_discount_rate": 0.12}
    assert edited["timeline"] == {"ops_years": 25, "construction_years": 2}
    assert scenario["project"]["life_years"] == 20
    assert with_project_life({}, 25) == {"project": {"life_years": 25}}


SCENARIO_DIR = Path(__file__).resolve().parents[2] / "scenarios"
#: Building blocks without a complete project: they were refused before #2712 as well.
NOT_A_WHOLE_PROJECT = {
    "dutchbay_sprint17_enhanced",
    "kolonnawa_epc_100mw",
    "sensitivity_parameters_examples",
}


@pytest.mark.parametrize(
    "path", sorted(SCENARIO_DIR.glob("*.yaml")), ids=lambda path: path.stem
)
def test_every_committed_scenario_states_one_life(path: Path) -> None:
    documents = yaml.safe_load_all(path.read_text(encoding="utf-8"))
    scenario = next(doc for doc in documents if isinstance(doc, dict))
    if path.stem in NOT_A_WHOLE_PROJECT:
        with pytest.raises(ValueError, match="does not state the project life"):
            _extract_project_life_years(scenario, log=False)
        return
    assert 5 <= _extract_project_life_years(scenario, log=False) <= 60
