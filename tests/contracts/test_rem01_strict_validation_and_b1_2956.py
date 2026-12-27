"""REM-01 (#2956): strict scalar/boolean validation and B1 contract/schema hardening.

Exercises independent positive and hostile negative-control oracles across all eight
Batch 1 findings (FIND-B01-01 through FIND-B01-08):
- Zero-dependency strict validator (`analytics.core.strict_validation`)
- FIND-B01-01: boolean & IEEE-754 non-finite rejection in cashflow/epc/wind/era5/grid schemas
- FIND-B01-02: schema_guard <-> cashflow resolver path-alias, None-skipping, and case parity
- FIND-B01-03: `capacity_factor_pct` uncoupled refusal, strict `evaluate_with_casper_tail_risk`,
  and `analytics.cost.mc_capex` routing through `evaluate_with_overrides`
- FIND-B01-04: CASPER strict JSON (`allow_nan=False`), `np.bool_` / `NaN` / `Inf` sanitization,
  `wacc_is_real` non-coercion, and `hold_union` / `report_go` forwarding
- FIND-B01-05: `WaccComponents`, `StrictFrozenModel`, `PackParameter`, `ProjectOverride`,
  and `run_identity.validate_display_matches_unit` finiteness & non-bool invariants
- FIND-B01-06: `scenarios/` single-document YAML parse & `validate_config_for_v14` census
- FIND-B01-07: jurisdiction-pack docstrings & YAML commentary live direct-tax wiring truth
- FIND-B01-08: ANN-C `@dataclass` `__post_init__` guards, `decimal_fraction_pct_paths`
  `[0, 1]` boundary enforcement, and gateway `ScenarioResult.hold_union` preservation
"""

from __future__ import annotations

import ast
import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from pydantic import ValidationError

from analytics import evaluation_v14
from analytics.casper.casper_payload import build_casper_payload
from analytics.casper.casper_v14 import evaluate_with_casper_tail_risk_and_payload
from analytics.config_schema import get_required_fields
from analytics.contracts.ann_c_cost import CoverageKey, EvidenceKind, EvidenceRef
from analytics.contracts.ann_c_escalation_preview import EscalationSpec
from analytics.contracts_v14 import (
    CasperResult,
    ScenarioResult,
    WaccComponents,
    WaccResult,
)
from analytics.core.strict_validation import (
    is_boolean_scalar,
    is_finite_real,
    is_strict_int,
    require_finite_real,
    require_nonnegative_finite_real,
    require_positive_finite_real,
    require_strict_bool,
    require_strict_int,
    validate_dataclass_scalars,
)
from analytics.feasibility_report_contract.project_case import (
    ContractSupportStatus,
    JurisdictionBinding,
    JurisdictionSubject,
)
from analytics.grid.grid_interface_schema import _is_number as grid_is_number
from analytics.jurisdiction_packs import (
    EffectiveFromBasis,
    JurisdictionRefusal,
    PackParameter,
    ParameterStatus,
    ParameterUnit,
    ProjectOverride,
    RefusalReason,
    SourceCitation,
    load_registered_pack,
    resolve,
)
from analytics.jurisdiction_packs.resolver import InMemoryPackSource
from analytics.pipeline_v14_enhanced import (
    PipelineValidationError,
    run_v14_pipeline,
)
from analytics.run_identity import HOLD_UNION, validate_display_matches_unit
from analytics.run_intake_field_semantics import (
    _decimal_fraction_pct_paths,
    validate_decimal_fraction_pct_value,
    value_in_plain_units,
)
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import (
    ConfigValidationError,
    _ensure_module_registered,
    _first_resolved_value,
    validate_config_for_v14,
)
from analytics.wind.era5_interface_schema import _is_number as era5_is_number
from analytics.wind.wind_interface_schema import _is_number as wind_is_number
from finance.cashflow_v14_params import (
    OPEX_USD_PER_YEAR_PATHS,
    TARIFF_SCHEMA_PATHS,
    _build_cashflow_params,
)
from finance.cashflow_v14_tax import CORPORATE_TAX_RATE_PATHS, TaxConfig
from finance.cashflow_v14_utils import (
    CAPACITY_FACTOR_PATHS,
    CAPACITY_MW_PATHS,
    as_float,
    as_float_or_none,
    as_path_tuples,
    resolve_first,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_PATH = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
EXAMPLE_A_PATH = REPO_ROOT / "scenarios" / "example_a.yaml"

HOSTILE_SCALARS: tuple[Any, ...] = (
    True,
    False,
    np.bool_(True),
    np.bool_(False),
    float("nan"),
    float("inf"),
    float("-inf"),
    np.float64("nan"),
    np.float64("inf"),
)


def _example_cfg() -> dict[str, Any]:
    return copy.deepcopy(dict(load_scenario_config(EXAMPLE_A_PATH)))


# ---------------------------------------------------------------------------
# 1. Shared Zero-Dependency Strict Validator (`analytics/core/strict_validation.py`)
# ---------------------------------------------------------------------------


def test_strict_validation_primitives_accept_valid_and_reject_hostile_scalars() -> None:
    """Verify strict scalar, bool, and int validators reject booleans and NaN/Inf."""
    assert is_boolean_scalar(True) is True
    assert is_boolean_scalar(False) is True
    assert is_boolean_scalar(np.bool_(True)) is True
    assert is_boolean_scalar(1) is False
    assert is_boolean_scalar(0.0) is False

    assert is_finite_real(0) is True
    assert is_finite_real(-3.5) is True
    assert is_finite_real(Decimal("2.25")) is True
    assert is_finite_real(np.float64(1.25)) is True
    for bad in (*HOSTILE_SCALARS, "1.5", None, Decimal("NaN"), Decimal("Infinity")):
        assert is_finite_real(bad) is False
        with pytest.raises(ValueError):
            require_finite_real(bad, "probe")

    assert require_positive_finite_real(0.5, "pos") == pytest.approx(0.5)
    for non_pos in (0, 0.0, -1.0, *HOSTILE_SCALARS):
        with pytest.raises(ValueError):
            require_positive_finite_real(non_pos, "pos")

    assert require_nonnegative_finite_real(0.0, "nonneg") == 0.0
    for neg in (-0.01, *HOSTILE_SCALARS):
        with pytest.raises(ValueError):
            require_nonnegative_finite_real(neg, "nonneg")

    assert require_strict_bool(True, "flag") is True
    assert require_strict_bool(False, "flag") is False
    for bad_bool in (1, 0, "true", np.bool_(True), None):
        with pytest.raises(ValueError):
            require_strict_bool(bad_bool, "flag")

    assert is_strict_int(7) is True
    assert is_strict_int(np.int64(7)) is True
    assert require_strict_int(7, "count", minimum=1, maximum=10) == 7
    for bad_int in (True, False, np.bool_(True), 1.0, "7", None):
        assert is_strict_int(bad_int) is False
        with pytest.raises(ValueError):
            require_strict_int(bad_int, "count")
    with pytest.raises(ValueError):
        require_strict_int(0, "count", minimum=1)
    with pytest.raises(ValueError):
        require_strict_int(11, "count", maximum=10)


# ---------------------------------------------------------------------------
# 2. FIND-B01-01: Boolean & Non-Finite Rejection Across B1 Validators & Engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", HOSTILE_SCALARS)
def test_find_b01_01_interface_schemas_and_cfutils_reject_bool_and_nonfinite(
    bad: Any,
) -> None:
    """Wind, ERA5, and Grid `_is_number` and `as_float*` reject bools, NaN, and Inf."""
    assert wind_is_number(bad) is False
    assert era5_is_number(bad) is False
    assert grid_is_number(bad) is False
    assert as_float_or_none(bad) is None
    with pytest.raises(ValueError):
        as_float(bad, key="probe")


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("project", "capacity_mw"),
        ("project", "capacity_factor_pct"),
        ("tariff", "lkr_per_kwh"),
        ("opex", "usd_per_year"),
        ("capex", "usd_total"),
        ("fx", "start_lkr_per_usd"),
        ("tax", "corporate_tax_rate"),
    ],
)
@pytest.mark.parametrize(
    "bad", [True, False, np.bool_(True), float("nan"), float("inf"), float("-inf")]
)
def test_find_b01_01_schema_guard_and_pipeline_reject_bool_and_nonfinite_inputs(
    section: str, key: str, bad: Any
) -> None:
    """RequiredFieldSpec validators and strict pipeline reject bool/NaN/Inf on all core fields."""
    cfg = _example_cfg()
    cfg[section][key] = bad
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(
            raw_config=cfg, config_path="hostile.yaml", modules=["cashflow", "debt"]
        )
    with pytest.raises((PipelineValidationError, ConfigValidationError, ValueError)):
        run_v14_pipeline(config=cfg, validation_mode="strict")


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("project", "capacity_mw"),
        ("project", "capacity_factor_pct"),
        ("tariff", "lkr_per_kwh"),
        ("opex", "usd_per_year"),
    ],
)
@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf")])
def test_find_b01_01_direct_cashflow_params_and_tax_reject_bool_and_nonfinite(
    section: str, key: str, bad: Any
) -> None:
    """Direct `_build_cashflow_params` and `TaxConfig` calls also fail closed without schema_guard."""
    cfg = _example_cfg()
    cfg[section][key] = bad
    with pytest.raises(ValueError):
        _build_cashflow_params(cfg)

    tax_cfg = _example_cfg()
    del tax_cfg["project"]["jurisdiction"]
    tax_cfg["tax"]["corporate_tax_rate"] = bad
    with pytest.raises(ValueError):
        TaxConfig.from_yaml(tax_cfg)


# ---------------------------------------------------------------------------
# 3. FIND-B01-02: Schema-Guard <-> Engine Resolver Path & Semantics Parity
# ---------------------------------------------------------------------------


def test_find_b01_02_schema_guard_paths_and_lookup_semantics_match_engine() -> None:
    """RequiredFieldSpec path lists derive directly from canonical resolver constants."""
    _ensure_module_registered("cashflow")
    specs_by_name = {spec.name: spec for spec in get_required_fields("cashflow")}

    assert specs_by_name["capacity_mw"].paths == as_path_tuples(CAPACITY_MW_PATHS)
    assert specs_by_name["capacity_factor"].paths == as_path_tuples(
        CAPACITY_FACTOR_PATHS
    )
    assert specs_by_name["tariff_lkr_per_kwh"].paths == TARIFF_SCHEMA_PATHS
    assert specs_by_name["opex_usd_per_year"].paths == as_path_tuples(
        OPEX_USD_PER_YEAR_PATHS
    )
    assert specs_by_name["corporate_tax_rate"].paths == CORPORATE_TAX_RATE_PATHS

    # Dead parameters.* aliases that engine resolvers never read must be rejected at pre-flight.
    for dead_key, section_to_drop in (
        ("tariff_lkr_per_kwh", "tariff"),
        ("opex_usd_per_year", "opex"),
    ):
        cfg = _example_cfg()
        del cfg[section_to_drop]
        cfg["parameters"] = {dead_key: 10.0}
        with pytest.raises(ConfigValidationError):
            validate_config_for_v14(
                raw_config=cfg, config_path="dead_alias.yaml", modules=["cashflow"]
            )

    cfg_dead_tax = _example_cfg()
    del cfg_dead_tax["project"]["jurisdiction"]
    del cfg_dead_tax["tax"]["corporate_tax_rate"]
    cfg_dead_tax["parameters"] = {"corporate_tax_rate": 0.24}
    with pytest.raises(ConfigValidationError):
        validate_config_for_v14(
            raw_config=cfg_dead_tax,
            config_path="dead_tax_alias.yaml",
            modules=["cashflow"],
        )

    # Engine-consumed aliases (production.capacity_factor_net, costs.opex_annual_usd,
    # revenue.tariff_lkr_kwh, tariff.usd_per_mwh) + case-insensitivity + None-skipping pass both.
    cfg_aliases = _example_cfg()
    cfg_aliases["project"]["capacity_factor_pct"] = None
    cfg_aliases["PRODUCTION"] = {"capacity_factor_net": 0.45}
    del cfg_aliases["opex"]
    cfg_aliases["Costs"] = {"opex_annual_usd": 10_000_000.0}
    del cfg_aliases["tariff"]
    cfg_aliases["tariff"] = {"lkr_per_kwh": None, "usd_per_mwh": 100.0}

    assert _first_resolved_value(
        cfg_aliases, as_path_tuples(CAPACITY_FACTOR_PATHS)
    ) == resolve_first(cfg_aliases, *CAPACITY_FACTOR_PATHS)
    validate_config_for_v14(
        raw_config=cfg_aliases, config_path="engine_aliases.yaml", modules=["cashflow"]
    )
    params = _build_cashflow_params(cfg_aliases)
    assert params.capacity_factor == pytest.approx(0.45)
    assert params.opex_usd_per_year == pytest.approx(10_000_000.0)
    assert params.tariff_lkr_per_kwh == pytest.approx(30.0)  # 100 USD/MWh * 300 / 1000


# ---------------------------------------------------------------------------
# 4. FIND-B01-03: Gateway `capacity_factor_pct`, Strict Tail-Risk, & `mc_capex`
# ---------------------------------------------------------------------------


def test_find_b01_03_refuses_uncoupled_capacity_factor_pct_and_routes_mc_capex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`refuse_uncoupled_capacity_factor` catches `capacity_factor_pct` and `mc_capex` uses gateway."""
    hybrid_cfg = dict(
        load_scenario_config(
            REPO_ROOT / "scenarios" / "dutchbay_hybrid_windsolar_2025Q4.yaml"
        )
    )
    with pytest.raises(ValueError, match="project.capacity_factor_pct is overridden"):
        evaluation_v14.merge_evaluation_overrides(
            hybrid_cfg, {"project.capacity_factor_pct": 55.0}
        )

    # evaluate_with_casper_tail_risk refuses unknown/non-string validation_mode values
    # and malformed MC YAML, while preserving marked validation_mode="off" (#2680).
    for invalid_mode in ("lenient", "relaxed", "warn", "", 123, True, None):
        with pytest.raises(
            ValueError, match="validation_mode must be 'strict' or 'off'"
        ):
            evaluation_v14.evaluate_with_casper_tail_risk(
                config_path=str(EXAMPLE_A_PATH),
                validation_mode=invalid_mode,  # type: ignore[arg-type]
            )
    casper_off, payload_off = evaluate_with_casper_tail_risk_and_payload(
        config_path=str(EXAMPLE_A_PATH),
        validation_mode="off",
    )
    assert (
        casper_off.scenario is not None
        and not isinstance(casper_off.scenario, str)
        and casper_off.scenario.validation_mode == "off"
    )
    assert payload_off["scenario"]["validation_mode"] == "off"

    bad_mc = tmp_path / "bad_mc.yaml"
    bad_mc.write_text("monte_carlo:\n  iterations: not_an_int\n", encoding="utf-8")
    monkeypatch.setattr(
        evaluation_v14,
        "run_v14_pipeline",
        lambda **_kw: {
            "kpis": {"project_irr": 0.12},
            "scenario_result": {
                "scenario_name": "probe",
                "config_path": str(EXAMPLE_A_PATH),
                "project_npv": 1.0,
                "project_irr": 0.12,
                "dscr_series": [1.3],
                "min_dscr": 1.3,
                "max_debt_usd": 10.0,
            },
        },
    )
    with pytest.raises(ValueError, match="monte_carlo.iterations"):
        evaluation_v14.evaluate_with_casper_tail_risk(
            config_path=str(EXAMPLE_A_PATH),
            monte_carlo_config_path=str(bad_mc),
        )

    # Top-level n_trials / seed (conf/cli_monte_carlo.yaml shape) resolves cleanly.
    cli_shape_mc = tmp_path / "cli_mc.yaml"
    cli_shape_mc.write_text("n_trials: 8\nseed: 77\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    def _fake_mc(*, base_config: Any, n_trials: int, seed: int) -> Any:
        from analytics.contracts_v14 import MonteCarloResult

        captured["n_trials"] = n_trials
        captured["seed"] = seed
        return MonteCarloResult(
            scenario_name="probe",
            iterations=n_trials,
            failed_iterations=0,
            project_irr_mean=0.12,
            project_irr_std=0.01,
            project_irr_p10=0.11,
            project_irr_p50=0.12,
            project_irr_p90=0.13,
            project_npv_mean=1.0,
            project_npv_p10=0.5,
            project_npv_p50=1.0,
            project_npv_p90=1.5,
            dscr_min_p10=1.25,
            dscr_min_p50=1.30,
        )

    monkeypatch.setattr(evaluation_v14, "run_monte_carlo_analysis", _fake_mc)
    res = evaluation_v14.evaluate_with_casper_tail_risk(
        config_path=str(EXAMPLE_A_PATH),
        monte_carlo_config_path=str(cli_shape_mc),
    )
    assert captured == {"n_trials": 8, "seed": 77}
    assert res.monte_carlo is not None and res.monte_carlo.iterations == 8

    # Verify analytics/cost/mc_capex.py has zero direct imports of pipeline_v14_enhanced
    # and routes trials through evaluation_v14.evaluate_with_overrides.
    mc_capex_src = (REPO_ROOT / "analytics" / "cost" / "mc_capex.py").read_text(
        encoding="utf-8"
    )
    assert "pipeline_v14_enhanced" not in mc_capex_src
    assert "evaluate_with_overrides" in mc_capex_src


# ---------------------------------------------------------------------------
# 5. FIND-B01-04: CASPER Payload Strict JSON (`allow_nan=False`) & Hold Forwarding
# ---------------------------------------------------------------------------


def test_find_b01_04_casper_payload_sanitizes_nan_np_bool_and_forwards_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CASPER payload never leaks NaN/Inf/np.bool_ and includes canonical hold_union/report_go."""
    scen = ScenarioResult(
        scenario_name="casper_probe",
        config_path="scenarios/example_a.yaml",
        project_npv=float("nan"),
        project_irr=0.125,
        dscr_series=[1.30, float("nan")],
        min_dscr=float("nan"),
        max_debt_usd=float("inf"),
        wacc_is_real=False,
        kpis={
            "project_irr": 0.125,
            "min_dscr": float("nan"),
            "inf_kpi": float("inf"),
            "wacc_is_real": False,
            "np_flag": np.bool_(True),
        },
    )
    payload = build_casper_payload(
        scenario=scen,
        metadata={"np_flag": np.bool_(True), "bad_num": float("nan")},
    )
    # Must serialize under strict RFC-8259 JSON (allow_nan=False)!
    encoded = json.dumps(payload, allow_nan=False)
    decoded = json.loads(encoded)

    assert decoded["baseline_kpis"] == {"project_irr": 0.125}
    assert "wacc_is_real" not in decoded["baseline_kpis"]
    assert "np_flag" not in decoded["baseline_kpis"]
    assert decoded["scenario"]["min_dscr"] is None
    assert decoded["scenario"]["max_debt_usd"] is None
    assert decoded["scenario"]["hold_union"] == list(HOLD_UNION)
    assert decoded["scenario"]["report_go"] is False
    assert decoded["metadata"] == {"np_flag": True, "bad_num": None}

    # Verify casper_v14 -> CasperResult.baseline_kpis & payload['baseline_kpis'] agree
    # (no wacc_is_real=1.0 leaked into CasperResult.baseline_kpis).
    monkeypatch.setattr(
        evaluation_v14,
        "run_v14_pipeline",
        lambda **_kw: {
            "kpis": {
                "project_irr": 0.14,
                "wacc_is_real": True,
                "np_flag": np.bool_(True),
                "nan_metric": float("nan"),
            },
            "scenario_result": {
                "scenario_name": "probe",
                "config_path": str(EXAMPLE_A_PATH),
                "project_npv": 100.0,
                "project_irr": 0.14,
                "dscr_series": [1.35],
                "min_dscr": 1.35,
                "max_debt_usd": 50.0,
                "kpis": {
                    "project_irr": 0.14,
                    "wacc_is_real": True,
                    "np_flag": np.bool_(True),
                    "nan_metric": float("nan"),
                },
            },
        },
    )
    casper_res, casper_payload = evaluate_with_casper_tail_risk_and_payload(
        config_path=str(EXAMPLE_A_PATH)
    )
    assert casper_res.baseline_kpis == {"project_irr": 0.14}
    assert casper_payload["baseline_kpis"] == {"project_irr": 0.14}
    json.dumps(casper_payload, allow_nan=False)

    # Direct CasperResult construction with NaN in baseline_kpis is also sanitized.
    direct = CasperResult(
        scenario="sentinel",
        baseline_kpis={"ok": 0.1, "bad": float("nan")},
    )
    from analytics.casper.casper_payload import _casper_to_dict

    direct_dict = _casper_to_dict(direct)
    assert direct_dict["baseline_kpis"] == {"ok": 0.1}
    json.dumps(direct_dict, allow_nan=False)


# ---------------------------------------------------------------------------
# 6. FIND-B01-05: Contracts, Jurisdiction Packs, StrictFrozenModel & Unit Oracle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), True])
def test_find_b01_05_contracts_packs_and_unit_oracle_refuse_nan_inf_and_bool(
    bad: Any,
) -> None:
    """WaccComponents, PackParameter, ProjectOverride, and validate_display_matches_unit fail closed."""
    with pytest.raises(ValueError):
        WaccComponents(
            mode="nominal",
            wacc_nominal=0.08,
            target_debt_to_value=bad,
        )
    valid_base = WaccComponents(
        mode="nominal", wacc_nominal=0.08, target_debt_to_value=0.6
    )
    with pytest.raises(ValueError):
        WaccResult(base=valid_base, prudential_rate=bad)

    source = SourceCitation(
        instrument="Test Act",
        repository_record="finance/cashflow_v14_tax.py",
    )
    with pytest.raises(ValidationError):
        PackParameter(
            parameter_id="lk.test.years",
            subject=JurisdictionSubject.TAX,
            scenario_key="tax.loss_carryforward_years",
            value=bad,
            unit=ParameterUnit.YEARS,
            effective_from=date(2026, 1, 1),
            effective_from_basis=EffectiveFromBasis.IN_FORCE_BY,
            recorded_at=date(2026, 1, 1),
            status=ParameterStatus.AS_RECORDED,
            sources=(source,),
        )

    if not isinstance(bad, bool):
        with pytest.raises(ValidationError):
            ProjectOverride(
                parameter_id="lk.tax_loss.carryforward_years",
                value=bad,
                provenance="test override",
            )

    # Resolving an override against ParameterUnit.YEARS (including bool True or post-init NaN/Inf)
    # fails closed via _check_override_value -> JurisdictionRefusal(INVALID_OVERRIDE).
    pack = load_registered_pack("LK", "1.0.0")
    ovr = ProjectOverride(
        parameter_id="lk.tax_loss.carryforward_years",
        value=True if isinstance(bad, bool) else 5,
        provenance="test override",
    )
    if not isinstance(bad, bool):
        object.__setattr__(ovr, "value", bad)
    binding = JurisdictionBinding(
        binding_id="jb:lk:tax",
        jurisdiction_code="LK",
        subject=JurisdictionSubject.TAX,
        support_status=ContractSupportStatus.DECLARED,
        contract_pack_id="dutchbay.jurisdiction.lk",
        contract_pack_version="1.0.0",
    )
    with pytest.raises(JurisdictionRefusal) as exc_info:
        resolve(
            bindings=(binding,),
            valuation_dates=(date(2027, 12, 31),),
            overrides=(ovr,),
            source=InMemoryPackSource([pack]),
        )
    assert exc_info.value.reason is RefusalReason.INVALID_OVERRIDE

    with pytest.raises(ValueError):
        validate_display_matches_unit(
            key="project_irr",
            value=bad,
            unit="pct",
            display="12.00%",
            surface="probe",
        )
    with pytest.raises(ValueError):
        validate_display_matches_unit(
            key="project_npv",
            value=bad,
            unit="usd",
            display="$1,000",
            surface="probe",
        )


def test_find_b01_05_validate_display_matches_unit_rejects_nan_display_string() -> None:
    """`nan%` and `inf%` display strings cannot slip past `abs(rendered - expected) > tol`."""
    for bad_disp in ("nan%", "inf%", "-inf%"):
        with pytest.raises(ValueError):
            validate_display_matches_unit(
                key="project_irr",
                value=0.12,
                unit="pct",
                display=bad_disp,
                surface="probe",
            )


# ---------------------------------------------------------------------------
# 7. FIND-B01-06 & FIND-B01-07: `scenarios/` Hygiene & Jurisdiction Docs Truth
# ---------------------------------------------------------------------------


def test_find_b01_06_all_scenarios_yaml_parse_as_single_document_and_classify() -> None:
    """Every `scenarios/*.yaml` parses via `yaml.safe_load` and offered scenarios pass schema_guard."""
    web_reg = yaml.safe_load(
        (REPO_ROOT / "conf" / "web_base_scenarios.yaml").read_text(encoding="utf-8")
    )
    offered = set(web_reg["variants"].values())
    not_offered = set(web_reg["not_offered"].keys())

    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict), f"{rel} must parse to a single YAML mapping"
        assert rel in offered or rel in not_offered, f"unclassified scenario file {rel}"
        if rel in offered:
            loaded = load_scenario_config(path)
            validate_config_for_v14(
                raw_config=loaded,
                config_path=str(path),
                modules=["cashflow", "debt"],
            )


def test_find_b01_07_jurisdiction_pack_docs_reflect_live_direct_tax_wiring() -> None:
    """Stale 'nothing in the engine reads a pack yet' claims are absent from pack modules/configs."""
    checked_paths = (
        "analytics/jurisdiction_packs/__init__.py",
        "analytics/jurisdiction_packs/resolver.py",
        "analytics/jurisdiction_packs/scenario_binding.py",
        "analytics/jurisdiction_packs/schema.py",
        "conf/jurisdiction_scenario_bindings.yaml",
        "conf/jurisdiction_packs/lk/1.0.0.yaml",
    )
    stale_phrases = (
        "nothing in the engine reads",
        "nothing reads this file yet",
        "nothing in the engine calls it yet",
        "the engine does not call it yet",
    )
    for rel in checked_paths:
        lower = (REPO_ROOT / rel).read_text(encoding="utf-8").lower()
        for phrase in stale_phrases:
            assert phrase not in lower, f"stale non-wiring claim {phrase!r} in {rel}"
        assert (
            "cashflow_v14_tax" in lower
        ), f"{rel} should cite live cashflow_v14_tax wiring"


# ---------------------------------------------------------------------------
# 8. FIND-B01-08: ANN-C Dataclass Guards, Decimal-Fraction `*_pct`, & Hold Union
# ---------------------------------------------------------------------------


def test_find_b01_08_every_ann_c_dataclass_defines_post_init_and_rejects_nan_bool() -> (
    None
):
    """Every validated ANN-C contract `@dataclass` enforces `__post_init__` scalar guards.

    The 15 raw input-declaration carrier dataclasses below are intentionally constructed
    with hostile `NaN`/`bool` inputs in `tests/contracts/test_ann_c_*_2226.py` before
    being passed into their module's explicit `validate_*` / `prepare_*` / `preview_*`
    admission gate; every remaining contract/receipt/preview/register dataclass across
    all 35 `ann_c_*.py` dataclass modules enforces `__post_init__` at construction.
    """
    raw_input_carrier_allowlist = {
        "ann_c_bess_boq.py:BessEquipmentSchedule",
        "ann_c_bess_boq.py:BessPlan",
        "ann_c_bess_lifecycle.py:LifecyclePlan",
        "ann_c_bess_lifecycle.py:LifecycleSchedule",
        "ann_c_civil_boq.py:BarGroup",
        "ann_c_civil_boq.py:CivilGeometry",
        "ann_c_cost.py:AnnCCostLine",
        "ann_c_development_cost.py:DevelopmentCost",
        "ann_c_electrical_boq.py:CableRoute",
        "ann_c_erection_boq.py:LiftGroup",
        "ann_c_logistics_boq.py:Cargo",
        "ann_c_risk_preview.py:RiskSpec",
        "ann_c_service_opex.py:ServiceCost",
        "ann_c_spv_preview.py:TransferLeg",
        "ann_c_tower_boq.py:TowerRate",
    }
    ann_c_files = sorted((REPO_ROOT / "analytics" / "contracts").glob("ann_c_*.py"))
    assert len(ann_c_files) >= 36
    missing: set[str] = set()
    guarded_count = 0
    modules_with_post_init = 0
    for path in ann_c_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        mod_has_post_init = False
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            is_dc = any("dataclass" in ast.unparse(dec) for dec in node.decorator_list)
            if not is_dc:
                continue
            has_post_init = any(
                isinstance(stmt, ast.FunctionDef) and stmt.name == "__post_init__"
                for stmt in node.body
            )
            if has_post_init:
                guarded_count += 1
                mod_has_post_init = True
            else:
                missing.add(f"{path.name}:{node.name}")
        if mod_has_post_init:
            modules_with_post_init += 1
    assert (
        missing == raw_input_carrier_allowlist
    ), f"Unexpected ANN-C dataclasses missing __post_init__: {sorted(missing ^ raw_input_carrier_allowlist)}"
    assert guarded_count >= 130
    assert modules_with_post_init >= 35

    # Runtime counterexamples: bool passed to int field, non-finite float/Decimal rejected.
    with pytest.raises(ValueError, match="boolean"):
        CoverageKey(physical_asset_id="A1", event_year=True, coverage_id="C1")
    assert (
        CoverageKey(
            physical_asset_id="A1", event_year=2027, coverage_id="C1"
        ).event_year
        == 2027
    )
    assert (
        EvidenceRef(
            kind=EvidenceKind.MISSING,
            source_sha256=None,
            source_date=None,
            locator=None,
        ).kind
        is EvidenceKind.MISSING
    )
    with pytest.raises(ValueError):
        EscalationSpec(
            currency="LKR",
            price_vintage=date(2026, 1, 1),
            price_basis_id="PB1",
            adjustment_basis_id="AB1",
            escalation_pct=float("nan"),
            fixture_source="synthetic",
        )
    with pytest.raises(ValueError):
        validate_dataclass_scalars(type)

    @dataclass
    class _ScalarTreeProbe:
        flag: bool
        optional_flag: bool | None
        dec: Decimal
        real_scalar: Any
        seq: tuple[Any, ...]
        meta: dict[str, Any]

        def __post_init__(self) -> None:
            validate_dataclass_scalars(self)

    ok_probe = _ScalarTreeProbe(
        flag=True,
        optional_flag=False,
        dec=Decimal("1.25"),
        real_scalar=np.float64(2.5),
        seq=(None, 1.5, Decimal("3.0")),
        meta={"ok": True, "val": 4.0},
    )
    assert ok_probe.flag is True
    with pytest.raises(ValueError, match="explicit bool"):
        _ScalarTreeProbe(
            flag=np.bool_(True),  # type: ignore[arg-type]
            optional_flag=None,
            dec=Decimal("1.0"),
            real_scalar=1.0,
            seq=(),
            meta={},
        )
    with pytest.raises(ValueError, match="native Python bool"):
        _ScalarTreeProbe(
            flag=True,
            optional_flag=None,
            dec=Decimal("1.0"),
            real_scalar=np.bool_(False),
            seq=(),
            meta={},
        )
    with pytest.raises(ValueError, match="finite Decimal"):
        _ScalarTreeProbe(
            flag=True,
            optional_flag=None,
            dec=Decimal("NaN"),
            real_scalar=1.0,
            seq=(),
            meta={},
        )
    with pytest.raises(ValueError, match="finite real"):
        _ScalarTreeProbe(
            flag=True,
            optional_flag=None,
            dec=Decimal("1.0"),
            real_scalar=np.float32("inf"),
            seq=(),
            meta={},
        )
    with pytest.raises(ValueError, match="must be finite"):
        _ScalarTreeProbe(
            flag=True,
            optional_flag=None,
            dec=Decimal("1.0"),
            real_scalar=1.0,
            seq=(1.0, float("nan")),
            meta={},
        )
    with pytest.raises(ValueError, match="must be finite"):
        _ScalarTreeProbe(
            flag=True,
            optional_flag=None,
            dec=Decimal("1.0"),
            real_scalar=1.0,
            seq=(),
            meta={"bad": float("inf")},
        )


def test_find_b01_08_decimal_fraction_pct_boundary_and_gateway_hold_union() -> None:
    """`decimal_fraction_pct_paths` guards `[0, 1]` and `evaluate_with_overrides` populates `hold_union`."""
    paths = _decimal_fraction_pct_paths()
    assert len(paths) == 19
    sample_path = "taxes_indirect.vat_capex_pct"
    assert sample_path in paths
    assert validate_decimal_fraction_pct_value(sample_path, 0.18) == pytest.approx(0.18)
    for bad_pct in (18.0, -0.05, True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            validate_decimal_fraction_pct_value(sample_path, bad_pct)
    assert "out of [0, 1] range" in value_in_plain_units(sample_path, 18.0)
    assert value_in_plain_units(sample_path, float("nan")) == ""

    full = evaluation_v14.evaluate_with_overrides(
        config_path=EXAMPLE_A_PATH, return_full_result=True
    )
    assert isinstance(full, dict)
    assert full["hold_union"] == HOLD_UNION
    assert full["report_go"] is False
    scen_res = full["scenario_result"]
    assert isinstance(scen_res, Mapping)
    assert scen_res["hold_union"] == HOLD_UNION
    assert scen_res["report_go"] is False
