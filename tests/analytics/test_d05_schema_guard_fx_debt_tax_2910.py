"""D-05 (#2910): strict schema_guard alignment for FX, funded debt rates, and tax booleans.

Covers:
1. ``fx.annual_depr`` vs ``fx.annual_depr_pct`` parity with ``finance.cashflow_v14_fx._fx_curve``,
   closed-form geometric FX oracle ``S_t = S_0 * (1 + d)^(t + offset)``, ``(0.0, 1.0]`` 100x
   scale-ambiguity refusal, hostile ``bool``/``np.bool_``/``NaN``/``inf``/contradictory
   co-declaration refusal, and ``allow_flat_fx=True`` keyword vs hostile YAML bypass refusal.
2. Funded debt tranche-rate pre-flight (``resolve_funded_debt_tranche_rates`` and
   ``validate_config_for_v14(..., ["cashflow", "debt"])``): missing/zero/unfunded-only tranche
   rate refusal when ``debt_ratio > 0`` without ``allow_toy_fallback``, positive acceptance
   across ``Financing_Terms.rates``, ``financing.rates``, ``debt.*`` scalar/tranche paths, and
   top-level shapes, plus unlevered (``debt_ratio == 0``), ``allow_toy_fallback=True``, and
   EPC-only (``kolonnawa_epc_100mw.yaml``) pass-through.
3. Explicit Python ``bool`` ``tax.interest_deductibility`` pre-flight enforcement: missing,
   ``int`` ``0``/``1``, ``np.bool_``, ``None``, string ``"true"``/``"false"``, and wrong-case
   refusals vs explicit ``True``/``False`` acceptance, paired with a ``TEST-01`` closed-form
   interest-shield tax responsiveness oracle.
4. Recursive committed-scenario strict pre-flight sweep across valid operating YAMLs under
   ``scenarios/`` and SHA-256 byte-pin invariance on the 3 pinned scenarios.
"""

from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import (
    ConfigValidationError,
    _validate_fx_section,
    _validate_tax_interest_deductibility,
    validate_config_for_v14,
)
from finance.cashflow_v14 import build_annual_rows
from finance.cashflow_v14_fx import _fx_curve
from finance.debt_v14 import (
    apply_debt_layer,
    resolve_funded_debt_tranche_rates,
)
from finance.epc_margin import epc_only_result, is_epc_only_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "scenarios"

BYTE_PINNED_SCENARIO_SHA256: dict[str, str] = {
    "scenarios/blue_whale_wind_lot5b_2026.yaml": (
        "c5daa73959e094a969183521f754c52a6f778bb68d6ef1f0085e242f9e3113ac"
    ),
    "scenarios/blue_whale_solar_bess_lot5b_2026.yaml": (
        "085db228a7f5d961aab37ff30dc4dbb32e7a32a73aa4e98de2dd40f6384397f2"
    ),
    "scenarios/dutchbay_lendercase_2025Q4.yaml": (
        "d830d4954e50deb9cb747fb629e9137185ee2bfdc75bc1607f30b5d960181a67"
    ),
}

_NON_OPERATING_OR_NEGATIVE_SCENARIOS = frozenset(
    {
        "bad_missing_tax.yaml",
        "contracts_edgecase_base_v14.yaml",
        "dscr_sensitivity_example.yaml",
        "dutchbay_mc_enhanced_2025Q4.yaml",
        "dutchbay_sprint17_enhanced.yaml",
        "example_fx_structured_blocks.yaml",
        "kolonnawa_epc_100mw.yaml",
        "sensitivity_parameters_examples.yaml",
    }
)
_PARTIAL_SCENARIO_DIRS = frozenset({"overrides", "what_if", "_scrtch"})


def _base_operating_config() -> dict[str, Any]:
    """Return a clean, deep-copied operating v14 config for targeted mutations."""
    raw = load_scenario_config(SCENARIOS_DIR / "good_unit_test.yaml")
    return copy.deepcopy(dict(raw))


# ---------------------------------------------------------------------------
# 1. FX annual_depr vs annual_depr_pct alignment & TEST-01 geometric oracle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pct_val", "dec_val"),
    [
        (0.0, 0.0),
        (2.5, 0.025),
        (5.89, 0.0589),
        (100.0, 1.0),
    ],
)
def test_fx_annual_depr_pct_matches_annual_depr_and_closed_form_oracle(
    pct_val: float,
    dec_val: float,
) -> None:
    """Equivalent annual_depr and annual_depr_pct pass pre-flight and match closed-form S_t."""
    cfg_dec = _base_operating_config()
    cfg_dec["fx"] = {"start_lkr_per_usd": 320.0, "annual_depr": dec_val}

    cfg_pct = _base_operating_config()
    cfg_pct["fx"] = {"start_lkr_per_usd": 320.0, "annual_depr_pct": pct_val}

    validate_config_for_v14(cfg_dec, "dec.yaml", ["cashflow", "debt"])
    validate_config_for_v14(cfg_pct, "pct.yaml", ["cashflow", "debt"])

    years = 10
    offset = 2
    curve_dec = _fx_curve(cfg_dec, years, period_offset=offset)
    curve_pct = _fx_curve(cfg_pct, years, period_offset=offset)
    oracle = [320.0 * ((1.0 + dec_val) ** (t + offset)) for t in range(years)]

    for c_d, c_p, c_o in zip(curve_dec, curve_pct, oracle, strict=True):
        assert math.isclose(c_d, c_o, rel_tol=1e-12, abs_tol=1e-12)
        assert math.isclose(c_p, c_o, rel_tol=1e-12, abs_tol=1e-12)

    rows_dec = build_annual_rows(cfg_dec)
    rows_pct = build_annual_rows(cfg_pct)
    assert len(rows_dec) == len(rows_pct)
    for r_d, r_p in zip(rows_dec, rows_pct, strict=True):
        assert math.isclose(
            float(r_d["cfads_usd"]),
            float(r_p["cfads_usd"]),
            rel_tol=1e-12,
            abs_tol=1e-9,
        )


def test_fx_per_year_annual_depr_list_passes_and_matches_engine() -> None:
    """Non-empty per-year decimal annual_depr list passes schema_guard and compounds accurately."""
    cfg = _base_operating_config()
    rates = [0.02, 0.03, 0.04, 0.05]
    cfg["fx"] = {"start_lkr_per_usd": 300.0, "annual_depr": rates}
    validate_config_for_v14(cfg, "per_year_fx.yaml", ["cashflow", "debt"])

    curve = _fx_curve(cfg, 4, period_offset=0)
    expected = [
        300.0,
        300.0 * 1.02,
        300.0 * 1.02 * 1.03,
        300.0 * 1.02 * 1.03 * 1.04,
    ]
    for got, want in zip(curve, expected, strict=True):
        assert math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-12)


@pytest.mark.parametrize(
    ("bad_fx", "match_pattern"),
    [
        # Ambiguous (0, 1.0] scale band on annual_depr_pct (100x corruption trap)
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": 0.03},
            r"ambiguous \(0\.0, 1\.0\]",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": 0.5},
            r"ambiguous \(0\.0, 1\.0\]",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": 1.0},
            r"ambiguous \(0\.0, 1\.0\]",
        ),
        # Negative and >100% bounds on annual_depr_pct
        ({"start_lkr_per_usd": 300.0, "annual_depr_pct": -2.0}, r"cannot be negative"),
        ({"start_lkr_per_usd": 300.0, "annual_depr_pct": 100.5}, r"out of range"),
        # <= -1.0 decimal depreciation (non-positive FX spot collapse)
        ({"start_lkr_per_usd": 300.0, "annual_depr": -1.0}, r"must exceed -1\.0"),
        ({"start_lkr_per_usd": 300.0, "annual_depr": -1.25}, r"must exceed -1\.0"),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": [0.02, -1.0]},
            r"annual_depr\[1\]",
        ),
        ({"start_lkr_per_usd": 300.0, "annual_depr": []}, r"must not be empty"),
        # Hostile booleans (Python bool & NumPy np.bool_), NaN, Inf, non-numeric, None
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": True},
            r"annual_depr.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": False},
            r"annual_depr.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": np.bool_(True)},
            r"annual_depr.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": True},
            r"annual_depr_pct.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": np.bool_(False)},
            r"annual_depr_pct.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": float("nan")},
            r"annual_depr_pct.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr_pct": float("inf")},
            r"annual_depr_pct.*finite number",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": float("-inf")},
            r"annual_depr.*finite number",
        ),
        (
            {"start_lkr_per_usd": np.bool_(True), "annual_depr": 0.02},
            r"start_lkr_per_usd.*finite number",
        ),
        ({"start_lkr_per_usd": None, "annual_depr": 0.02}, r"missing required key"),
        ({"start_lkr_per_usd": 300.0, "annual_depr": None}, r"missing required key"),
        # Contradictory co-declared depreciation values
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": 0.02, "annual_depr_pct": 5.0},
            r"contradictory.*fx\.annual_depr.*fx\.annual_depr_pct",
        ),
        (
            {"start_lkr_per_usd": 300.0, "annual_depr": 0.0, "annual_depr_pct": 3.0},
            r"contradictory.*fx\.annual_depr.*fx\.annual_depr_pct",
        ),
        (
            {
                "start_lkr_per_usd": 300.0,
                "annual_depr": [0.03, 0.03],
                "annual_depr_pct": 3.0,
            },
            r"co-declares per-year list",
        ),
        (
            {
                "start_lkr_per_usd": 300.0,
                "annual_depr_pct": 3.0,
                "depr_pct": 5.0,
            },
            r"contradictory.*fx\.annual_depr_pct.*fx\.depr_pct",
        ),
        # Hostile YAML allow_flat_fx key must NOT bypass missing depreciation
        ({"start_lkr_per_usd": 300.0, "allow_flat_fx": True}, r"missing required key"),
    ],
)
def test_fx_hostile_inputs_and_contradictory_codeclarations_refused(
    bad_fx: dict[str, Any],
    match_pattern: str,
) -> None:
    """Hostile FX types, scale traps, and contradictory co-declarations fail loud at pre-flight."""
    cfg = _base_operating_config()
    cfg["fx"] = bad_fx
    with pytest.raises(ConfigValidationError, match=match_pattern):
        validate_config_for_v14(cfg, "hostile_fx.yaml", ["cashflow", "debt"])


def test_fx_consistent_codeclaration_and_allow_flat_fx_keyword_parity() -> None:
    """Agreeing co-declaration (0.03 == 3.0%) and explicit allow_flat_fx=True keyword match D-01."""
    cfg_agree = _base_operating_config()
    cfg_agree["fx"] = {
        "start_lkr_per_usd": 300.0,
        "annual_depr": 0.03,
        "annual_depr_pct": 3.0,
    }
    validate_config_for_v14(cfg_agree, "agree_fx.yaml", ["cashflow", "debt"])

    # Explicit Python keyword allow_flat_fx=True mirrors cashflow_v14_fx._fx_curve(..., allow_flat_fx=True)
    cfg_flat_spot = _base_operating_config()
    cfg_flat_spot["fx"] = {"start_lkr_per_usd": 300.0}
    with pytest.raises(ConfigValidationError, match="missing required key"):
        validate_config_for_v14(cfg_flat_spot, "flat_spot.yaml", ["cashflow", "debt"])
    validate_config_for_v14(
        cfg_flat_spot, "flat_spot.yaml", ["cashflow", "debt"], allow_flat_fx=True
    )
    assert _fx_curve(cfg_flat_spot, 3, allow_flat_fx=True) == [300.0, 300.0, 300.0]

    cfg_no_fx = _base_operating_config()
    cfg_no_fx.pop("fx")
    validate_config_for_v14(
        cfg_no_fx, "no_fx.yaml", ["cashflow", "debt"], allow_flat_fx=True
    )

    # Non-bool allow_flat_fx keyword argument is rejected strictly (no truthy int/np.bool_ coercion)
    for bad_flag in (1, 0, "true", np.bool_(True)):
        errors: list[str] = []
        _validate_fx_section(
            {"fx": {"start_lkr_per_usd": 300.0}},
            errors,
            allow_flat_fx=bad_flag,  # type: ignore[arg-type]
        )
        assert any("allow_flat_fx" in e for e in errors)


# ---------------------------------------------------------------------------
# 2. Funded debt tranche-rate pre-flight
# ---------------------------------------------------------------------------


def test_funded_debt_missing_or_zero_tranche_rates_refused_at_preflight() -> None:
    """Active funded debt (debt_ratio > 0) without positive funded tranche rate fails pre-flight."""
    # Case A: Financing_Terms without rates block
    cfg_no_rates = _base_operating_config()
    cfg_no_rates["Financing_Terms"].pop("rates", None)
    with pytest.raises(ConfigValidationError, match="Funded debt is active"):
        validate_config_for_v14(cfg_no_rates, "no_rates.yaml", ["cashflow", "debt"])

    # Case B: Financing_Terms with explicit 0.0 rate on the sole funded tranche
    cfg_zero_rate = _base_operating_config()
    cfg_zero_rate["Financing_Terms"]["rates"] = {"usd_nominal": 0.0}
    with pytest.raises(ConfigValidationError, match="0.0 interest rate"):
        validate_config_for_v14(cfg_zero_rate, "zero_rate.yaml", ["cashflow", "debt"])

    # Case C: Positive rate declared ONLY on an UNFUNDED tranche (LKR=0%, USD=100% funded at 0.0)
    cfg_unfunded_only = _base_operating_config()
    cfg_unfunded_only["Financing_Terms"]["mix"] = {
        "lkr_max": 0.0,
        "dfi_max": 0.0,
        "usd_commercial_min": 1.0,
    }
    cfg_unfunded_only["Financing_Terms"]["rates"] = {"lkr_nominal": 0.1339}
    with pytest.raises(ConfigValidationError, match="0.0 interest rate"):
        validate_config_for_v14(
            cfg_unfunded_only, "unfunded_only.yaml", ["cashflow", "debt"]
        )
    # Parity check: apply_debt_layer also refuses this exact unfunded-only config
    with pytest.raises(ValueError, match="0.0 interest rate"):
        apply_debt_layer(
            params=cfg_unfunded_only,
            annual_rows=[{"year": 1, "cfads_usd": 10e6}],
        )

    # Case D: Compact `debt:` block with debt_ratio > 0 and no rate key
    cfg_debt_block = _base_operating_config()
    cfg_debt_block.pop("Financing_Terms")
    cfg_debt_block["debt"] = {
        "debt_ratio": 0.65,
        "target_dscr": 1.25,
        "tenor_years": 15,
        "construction_periods": 2,
        "dsra_months": 6,
    }
    with pytest.raises(ConfigValidationError, match="Funded debt is active"):
        validate_config_for_v14(
            cfg_debt_block, "debt_no_rate.yaml", ["cashflow", "debt"]
        )


@pytest.mark.parametrize(
    "bad_rate",
    [True, False, np.bool_(True), float("nan"), float("inf"), -0.05, 120.0, "bad"],
)
def test_funded_debt_hostile_rate_scalars_refused(bad_rate: Any) -> None:
    """Hostile booleans, NaN/Inf, negative, >100, and string tranche rates fail pre-flight."""
    cfg = _base_operating_config()
    cfg["Financing_Terms"]["rates"]["usd_nominal"] = bad_rate
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(cfg, "bad_tranche_rate.yaml", ["cashflow", "debt"])


def test_funded_debt_valid_paths_unlevered_toy_and_epc_only_pass() -> None:
    """Valid rate paths, unlevered (debt_ratio == 0), allow_toy_fallback, and EPC-only pass."""
    # 1. Unlevered (debt_ratio == 0.0) with no rates block passes pre-flight
    cfg_unlevered = _base_operating_config()
    cfg_unlevered["Financing_Terms"]["debt_ratio"] = 0.0
    cfg_unlevered["Financing_Terms"].pop("rates", None)
    validate_config_for_v14(cfg_unlevered, "unlevered.yaml", ["cashflow", "debt"])
    assert resolve_funded_debt_tranche_rates(cfg_unlevered) == {}

    # 2. allow_toy_fallback=True bypasses missing rate requirement (matching apply_debt_layer)
    cfg_toy = _base_operating_config()
    cfg_toy["Financing_Terms"].pop("rates", None)
    cfg_toy["allow_toy_fallback"] = True
    validate_config_for_v14(cfg_toy, "toy.yaml", ["cashflow", "debt"])
    assert resolve_funded_debt_tranche_rates(cfg_toy) == {}

    # 3. Compact `debt:` block with legacy scalar aliases (`interest_rate_nominal`, `coupon`, `interest_rate_pct`)
    for rate_key, raw_rate, expected_dec in (
        ("interest_rate_pct", 7.5, 0.075),
        ("interest_rate", 0.075, 0.075),
        ("interest_rate_nominal", 0.075, 0.075),
        ("coupon", 0.075, 0.075),
    ):
        cfg_debt = _base_operating_config()
        cfg_debt.pop("Financing_Terms")
        cfg_debt["debt"] = {
            "debt_ratio": 0.70,
            "target_dscr": 1.25,
            "tenor_years": 15,
            "construction_periods": 2,
            "dsra_months": 6,
            rate_key: raw_rate,
        }
        validate_config_for_v14(cfg_debt, f"debt_{rate_key}.yaml", ["cashflow", "debt"])
        resolved = resolve_funded_debt_tranche_rates(cfg_debt)
        assert resolved["USD"] == pytest.approx(expected_dec, rel=1e-12)

    # 4. EPC-only scenario (kolonnawa_epc_100mw.yaml) has no operating debt or tax
    epc_path = SCENARIOS_DIR / "kolonnawa_epc_100mw.yaml"
    epc_cfg = yaml.safe_load(epc_path.read_text(encoding="utf-8"))
    assert is_epc_only_scenario(epc_cfg) is True
    assert resolve_funded_debt_tranche_rates(epc_cfg) == {}
    epc_res = epc_only_result(epc_cfg, str(epc_path))
    assert epc_res["status"] == "success"


# ---------------------------------------------------------------------------
# 3. Explicit boolean tax.interest_deductibility & TEST-01 tax-shield oracle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_val",
    [0, 1, np.bool_(True), np.bool_(False), None, "true", "false", "yes", 1.0, []],
)
def test_tax_interest_deductibility_non_bool_and_missing_refused(bad_val: Any) -> None:
    """Missing or non-bool tax.interest_deductibility fails pre-flight strictly."""
    cfg = _base_operating_config()
    cfg["tax"]["interest_deductibility"] = bad_val
    with pytest.raises(ConfigValidationError, match=r"tax\.interest_deductibility"):
        validate_config_for_v14(cfg, "bad_tax_bool.yaml", ["cashflow", "debt"])

    # Also enforced when modules=[] if tax section is declared
    with pytest.raises(ConfigValidationError, match=r"tax\.interest_deductibility"):
        validate_config_for_v14(cfg, "bad_tax_bool_no_mod.yaml", [])


def test_tax_interest_deductibility_missing_and_wrong_case_refused() -> None:
    """Omitted tax.interest_deductibility or wrong-case spelling fails pre-flight."""
    cfg_missing = _base_operating_config()
    cfg_missing["tax"].pop("interest_deductibility")
    with pytest.raises(
        ConfigValidationError, match=r"tax\.interest_deductibility is required"
    ):
        validate_config_for_v14(cfg_missing, "missing_id.yaml", ["cashflow", "debt"])

    cfg_wrong_case = _base_operating_config()
    cfg_wrong_case["tax"].pop("interest_deductibility")
    cfg_wrong_case["tax"]["Interest_Deductibility"] = True
    with pytest.raises(
        ConfigValidationError, match=r"must be spelled `tax\.interest_deductibility`"
    ):
        validate_config_for_v14(
            cfg_wrong_case, "wrong_case_id.yaml", ["cashflow", "debt"]
        )


def test_tax_interest_deductibility_true_vs_false_closed_form_shield_oracle() -> None:
    """TEST-01 oracle: toggling explicit True vs False passes pre-flight and moves CIT by I * tau."""
    cfg_true = _base_operating_config()
    # Configure a zero-holiday, positive-taxable-income operating window so every year is taxed
    cfg_true["tax"]["tax_holiday_years"] = 0
    cfg_true["tax"]["depreciation_years"] = 20
    cfg_true["tax"]["interest_deductibility"] = True

    cfg_false = copy.deepcopy(cfg_true)
    cfg_false["tax"]["interest_deductibility"] = False

    validate_config_for_v14(cfg_true, "shield_on.yaml", ["cashflow", "debt"])
    validate_config_for_v14(cfg_false, "shield_off.yaml", ["cashflow", "debt"])

    # Independent closed-form single-series oracle: holding the interest series fixed,
    # Delta_tax_lkr[t] = tax_off[t] - tax_on[t] == interest_lkr[t] * corporate_tax_rate
    interest_lkr = [200_000_000.0] * 20
    rows_on = build_annual_rows(cfg_true, interest_expense_series=interest_lkr)
    rows_off = build_annual_rows(cfg_false, interest_expense_series=interest_lkr)

    # Note: good_unit_test binds the Sri Lanka jurisdiction pack (30% statutory CIT) unless
    # overridden; read effective statutory rate directly from TaxConfig.from_yaml for exactness.
    from finance.cashflow_v14_tax import TaxConfig

    tau = TaxConfig.from_yaml(cfg_true).corporate_tax_rate
    assert tau > 0.0
    for idx, (r_on, r_off) in enumerate(zip(rows_on, rows_off, strict=True)):
        delta_tax = float(r_off["tax_lkr"]) - float(r_on["tax_lkr"])
        expected_shield = interest_lkr[idx] * tau
        assert math.isclose(delta_tax, expected_shield, rel_tol=1e-9, abs_tol=1e-3), idx

    # Full pipeline responsiveness guard: levered run with interest_deductibility=True achieves
    # strictly higher after-tax project CFADS / equity IRR than interest_deductibility=False.
    res_on = run_v14_pipeline(cfg_true)
    res_off = run_v14_pipeline(cfg_false)
    assert res_on["kpis"]["equity_irr"] > res_off["kpis"]["equity_irr"]


# ---------------------------------------------------------------------------
# 4. Full committed-scenario sweep & byte-pinned scenario SHA-256 invariance
# ---------------------------------------------------------------------------


def _valid_operating_scenario_paths() -> list[Path]:
    paths: list[Path] = []
    for path in sorted(SCENARIOS_DIR.rglob("*.y*ml")):
        rel_parts = path.relative_to(SCENARIOS_DIR).parts
        if _PARTIAL_SCENARIO_DIRS.intersection(rel_parts):
            continue
        if path.name in _NON_OPERATING_OR_NEGATIVE_SCENARIOS:
            continue
        paths.append(path)
    return paths


def test_all_committed_operating_scenarios_pass_strict_preflight() -> None:
    """Every valid operating scenario YAML in scenarios/ passes strict D-05 pre-flight."""
    paths = _valid_operating_scenario_paths()
    assert len(paths) >= 32, f"Expected >= 32 operating scenarios, found {len(paths)}"
    for path in paths:
        cfg = dict(load_scenario_config(str(path)))
        assert isinstance(cfg.get("tax"), dict), path
        assert isinstance(cfg["tax"].get("interest_deductibility"), bool), path
        validate_config_for_v14(
            cfg, str(path.relative_to(REPO_ROOT)), ["cashflow", "debt"]
        )


def test_intentionally_invalid_fixture_stays_refused() -> None:
    """Negative fixture scenarios/bad_missing_tax.yaml remains untouched and refused."""
    bad_path = SCENARIOS_DIR / "bad_missing_tax.yaml"
    bad_cfg = dict(load_scenario_config(str(bad_path)))
    assert "interest_deductibility" not in bad_cfg["tax"]
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(bad_cfg, str(bad_path), ["cashflow", "debt"])


def test_byte_pinned_scenarios_are_bit_identical() -> None:
    """The 3 byte-pinned scenarios are completely untouched (exact SHA-256 match)."""
    for rel_path, expected_sha256 in BYTE_PINNED_SCENARIO_SHA256.items():
        digest = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest()
        assert digest == expected_sha256, f"Byte-pinned scenario mutated: {rel_path}"


def test_additional_hostile_branches_for_complete_diff_coverage() -> None:
    """Exercise remaining structural/case-conflict/non-mapping hostile branches (#2910)."""
    # Legacy depr_pct co-declaration conflicts with scalar or list annual_depr
    cfg_leg_scalar = _base_operating_config()
    cfg_leg_scalar["fx"] = {
        "start_lkr_per_usd": 300.0,
        "annual_depr": 0.02,
        "depr_pct": 5.0,
    }
    with pytest.raises(ConfigValidationError, match=r"fx\.annual_depr.*fx\.depr_pct"):
        validate_config_for_v14(cfg_leg_scalar, "leg_scalar.yaml", ["cashflow", "debt"])

    cfg_leg_list = _base_operating_config()
    cfg_leg_list["fx"] = {
        "start_lkr_per_usd": 300.0,
        "annual_depr": [0.02, 0.03],
        "depr_pct": 3.0,
    }
    with pytest.raises(ConfigValidationError, match=r"per-year list.*fx\.depr_pct"):
        validate_config_for_v14(cfg_leg_list, "leg_list.yaml", ["cashflow", "debt"])

    # Tax section structural/case-conflict guards
    errs: list[str] = []
    _validate_tax_interest_deductibility("not-a-mapping", errs, require_tax=True)  # type: ignore[arg-type]
    assert errs == []

    epc_cfg = yaml.safe_load((SCENARIOS_DIR / "kolonnawa_epc_100mw.yaml").read_text())
    _validate_tax_interest_deductibility(epc_cfg, errs, require_tax=True)
    assert errs == []

    # Empty tax dict with require_tax=False (e.g. FX-only call) is inert; with require_tax=True fails
    validate_config_for_v14(
        {"fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02}, "tax": {}},
        "empty_tax_no_cf.yaml",
        [],
    )
    cfg_no_tax = _base_operating_config()
    cfg_no_tax.pop("tax")
    with pytest.raises(ConfigValidationError, match="Missing `tax` section"):
        validate_config_for_v14(cfg_no_tax, "no_tax.yaml", ["cashflow", "debt"])

    cfg_dup_tax = _base_operating_config()
    cfg_dup_tax["Tax"] = {"interest_deductibility": True}
    with pytest.raises(ConfigValidationError, match="Conflicting case-variant tax"):
        validate_config_for_v14(cfg_dup_tax, "dup_tax.yaml", [])

    cfg_bad_tax_type = _base_operating_config()
    cfg_bad_tax_type["tax"] = ["not-a-dict"]
    with pytest.raises(ConfigValidationError, match="Invalid `tax` section"):
        validate_config_for_v14(cfg_bad_tax_type, "bad_tax_type.yaml", ["cashflow"])

    cfg_dup_id = _base_operating_config()
    cfg_dup_id["tax"]["Interest_Deductibility"] = False
    with pytest.raises(ConfigValidationError, match="Conflicting case-variant keys"):
        validate_config_for_v14(cfg_dup_id, "dup_id.yaml", ["cashflow"])

    # Debt mix/rates structural and percentage-alias branches in resolve_funded_debt_tranche_rates
    assert resolve_funded_debt_tranche_rates("not-a-mapping") == {}  # type: ignore[arg-type]

    for bad_mix in (
        "not-a-dict",
        {"lkr_max": True},
        {"lkr_max": "bad"},
        {"lkr_max": -0.1},
    ):
        cfg_m = _base_operating_config()
        cfg_m["Financing_Terms"]["mix"] = bad_mix
        with pytest.raises(ValueError, match="mix"):
            resolve_funded_debt_tranche_rates(cfg_m)

    cfg_bad_rates = _base_operating_config()
    cfg_bad_rates["Financing_Terms"]["rates"] = [0.08]
    with pytest.raises(ValueError, match="rates must be a mapping"):
        resolve_funded_debt_tranche_rates(cfg_bad_rates)

    for non_num_gearing in ("not-a-number", float("nan"), True, None):
        cfg_g = _base_operating_config()
        cfg_g["Financing_Terms"]["debt_ratio"] = non_num_gearing
        assert resolve_funded_debt_tranche_rates(cfg_g) == {}

    cfg_pct_gearing = _base_operating_config()
    cfg_pct_gearing["Financing_Terms"].pop("debt_ratio")
    cfg_pct_gearing["Financing_Terms"]["debt_pct"] = 70.0
    resolved_pct = resolve_funded_debt_tranche_rates(cfg_pct_gearing)
    assert resolved_pct["USD"] == pytest.approx(0.08, rel=1e-12)


@pytest.mark.parametrize("str_rate", ["0", "0.0", "0.00", "0.08"])
@pytest.mark.parametrize(
    ("nominal_key", "min_key"),
    [
        ("lkr_nominal", "lkr_min"),
        ("usd_nominal", "usd_commercial_min"),
        ("dfi_nominal", "dfi_min"),
    ],
)
def test_funded_debt_string_nominal_rates_refused_across_tranches_and_debt_rates(
    str_rate: str,
    nominal_key: str,
    min_key: str,
) -> None:
    """String nominal rates ('0', '0.0', '0.00', '0.08') paired with *_min fail pre-flight."""
    # 1. Financing_Terms.rates path
    cfg_ft = _base_operating_config()
    cfg_ft["Financing_Terms"]["mix"] = {
        "lkr_max": 0.4,
        "dfi_max": 0.2,
        "usd_commercial_min": 0.4,
    }
    cfg_ft["Financing_Terms"]["rates"] = {
        "lkr_nominal": 0.12,
        "usd_nominal": 0.08,
        "dfi_nominal": 0.05,
        nominal_key: str_rate,
        min_key: 0.11,
    }
    with pytest.raises(ValueError, match="real numeric"):
        resolve_funded_debt_tranche_rates(cfg_ft)
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(cfg_ft, "str_rate_ft.yaml", ["cashflow", "debt"])

    # 2. Compact debt.rates path
    cfg_debt = _base_operating_config()
    cfg_debt.pop("Financing_Terms")
    cfg_debt["debt"] = {
        "debt_ratio": 0.70,
        "target_dscr": 1.30,
        "tenor_years": 15,
        "construction_periods": 2,
        "dsra_months": 6,
        "mix": {"lkr_max": 0.4, "dfi_max": 0.2, "usd_commercial_min": 0.4},
        "rates": {
            "lkr_nominal": 0.12,
            "usd_nominal": 0.08,
            "dfi_nominal": 0.05,
            nominal_key: str_rate,
            min_key: 0.11,
        },
    }
    with pytest.raises(ValueError, match="real numeric"):
        resolve_funded_debt_tranche_rates(cfg_debt)
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(cfg_debt, "str_rate_debt.yaml", ["cashflow", "debt"])


@pytest.mark.parametrize("str_rate", ["0", "0.0", "0.00"])
def test_solve_mix_defense_in_depth_parses_numeric_positive_nominal_rate(
    str_rate: str,
) -> None:
    """_solve_mix falls back to *_min when nominal parses to <= 0.0 rather than using truthiness."""
    from finance.debt.schedules import _solve_mix

    tranches = _solve_mix(
        {
            "mix": {"lkr_max": 0.5, "dfi_max": 0.2, "usd_commercial_min": 0.3},
            "rates": {
                "lkr_nominal": str_rate,
                "lkr_min": 0.12,
                "usd_nominal": str_rate,
                "usd_commercial_min": 0.08,
                "dfi_nominal": str_rate,
                "dfi_min": 0.05,
            },
            "interest_only_years": 0,
        },
        100.0,
    )
    assert tranches["LKR"].rate == pytest.approx(0.12)
    assert tranches["USD"].rate == pytest.approx(0.08)
    assert tranches["DFI"].rate == pytest.approx(0.05)

    # Also verify explicit None rates/mix do not raise AttributeError inside _solve_mix
    none_tranches = _solve_mix({"mix": None, "rates": None}, 100.0)
    assert none_tranches["USD"].rate == 0.0


def test_explicit_null_rates_and_mix_refused_fail_closed() -> None:
    """Explicit `rates: null` or `mix: null` (present key with None) fails pre-flight."""
    # 1. Compact debt block with positive scalar interest_rate_pct + explicit rates: None
    cfg_debt_null_rates = _base_operating_config()
    cfg_debt_null_rates.pop("Financing_Terms")
    cfg_debt_null_rates["debt"] = {
        "debt_ratio": 0.70,
        "target_dscr": 1.30,
        "tenor_years": 15,
        "construction_periods": 2,
        "dsra_months": 6,
        "interest_rate_pct": 7.5,
        "rates": None,
    }
    with pytest.raises(ValueError, match=r"debt\.rates must be a mapping"):
        resolve_funded_debt_tranche_rates(cfg_debt_null_rates)
    with pytest.raises(ConfigValidationError, match=r"debt\.rates must be a mapping"):
        validate_config_for_v14(
            cfg_debt_null_rates, "debt_null_rates.yaml", ["cashflow", "debt"]
        )

    # 2. Compact debt block with explicit mix: None
    cfg_debt_null_mix = _base_operating_config()
    cfg_debt_null_mix.pop("Financing_Terms")
    cfg_debt_null_mix["debt"] = {
        "debt_ratio": 0.70,
        "target_dscr": 1.30,
        "tenor_years": 15,
        "construction_periods": 2,
        "dsra_months": 6,
        "interest_rate_pct": 7.5,
        "mix": None,
    }
    with pytest.raises(ValueError, match=r"debt\.mix must be a mapping"):
        resolve_funded_debt_tranche_rates(cfg_debt_null_mix)
    with pytest.raises(ConfigValidationError, match=r"debt\.mix must be a mapping"):
        validate_config_for_v14(
            cfg_debt_null_mix, "debt_null_mix.yaml", ["cashflow", "debt"]
        )

    # 3. Financing_Terms with explicit rates: None or mix: None (even unlevered)
    for key in ("rates", "mix"):
        cfg_ft_null = _base_operating_config()
        cfg_ft_null["Financing_Terms"]["debt_ratio"] = 0.0
        cfg_ft_null["Financing_Terms"][key] = None
        with pytest.raises(
            ValueError, match=rf"Financing_Terms\.{key} must be a mapping"
        ):
            resolve_funded_debt_tranche_rates(cfg_ft_null)
        with pytest.raises(
            ConfigValidationError, match=rf"Financing_Terms\.{key} must be a mapping"
        ):
            validate_config_for_v14(
                cfg_ft_null, f"ft_null_{key}.yaml", ["cashflow", "debt"]
            )
