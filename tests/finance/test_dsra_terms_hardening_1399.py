"""Hardening tests for DSRA terms evidence register and key strictness (#1399)."""

from __future__ import annotations

from typing import Any

import pytest

from finance.debt.dsra_terms import (
    resolve_dsra_funding_form,
    resolve_dsra_lc_fee_rate,
    resolve_dsra_terms_basis,
)


def _with_entries(entries: Any) -> dict[str, Any]:
    return {
        "Financing_Terms": {"reserves": {"dsra_months": 6}},
        "evidence_register": {"entries": entries},
    }


def test_list_entries_reject_duplicate_assumption_keys() -> None:
    cfg = _with_entries(
        [
            {"assumption": "debt_terms", "tier": "assumption"},
            {
                "assumption": "debt_terms",
                "tier": "contracted",
                "evidence_ref": "TS-OVERWRITE",
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicates assumption"):
        resolve_dsra_terms_basis(cfg)


def test_list_entries_reject_case_and_whitespace_duplicate_assumption_keys() -> None:
    cfg = _with_entries(
        [
            {"assumption": "debt_terms", "tier": "assumption"},
            {
                "assumption": " DEBT_TERMS ",
                "tier": "contracted",
                "evidence_ref": "TS-OVERWRITE",
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicates assumption"):
        resolve_dsra_terms_basis(cfg)


def test_list_entries_reject_blank_assumption_name() -> None:
    cfg = _with_entries([{"assumption": "   ", "tier": "assumption"}])
    with pytest.raises(ValueError, match="non-empty string 'assumption'"):
        resolve_dsra_terms_basis(cfg)


def test_mapping_entries_reject_non_canonical_debt_terms_key() -> None:
    cfg = _with_entries(
        {" DEBT_TERMS ": {"tier": "contracted", "evidence_ref": "TS-01"}}
    )
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_terms_basis(cfg)


@pytest.mark.parametrize(
    "bad_dsra",
    [
        {"Funding_Form": "cash_at_close"},
        {" fund_at_close ": True},
        {"LC_FEE_PCT": 0.015},
    ],
)
def test_dsra_block_rejects_non_canonical_keys(bad_dsra: dict[str, Any]) -> None:
    cfg: dict[str, Any] = {
        "Financing_Terms": {"reserves": {"dsra_months": 6}, "dsra": bad_dsra}
    }
    with pytest.raises(ValueError, match="non-canonical key"):
        resolve_dsra_funding_form(cfg)


def test_lc_fee_rate_rejects_overflow_and_nonfinite_strings() -> None:
    for raw_fee in (10**400, "nan", "inf", "-inf", "   "):
        cfg: dict[str, Any] = {
            "Financing_Terms": {
                "dsra": {"funding_form": "letter_of_credit", "lc_fee_pct": raw_fee}
            }
        }
        with pytest.raises(ValueError):
            resolve_dsra_lc_fee_rate(cfg)


@pytest.mark.parametrize("bad_assumption", [" DEBT_TERMS ", "Debt_Terms"])
def test_list_form_non_canonical_debt_terms_assumption_rejected(
    bad_assumption: str,
) -> None:
    """Single non-canonical list-form debt_terms assumption must be refused."""
    config = {
        "evidence_register": {
            "entries": [
                {
                    "assumption": bad_assumption,
                    "tier": "contracted",
                    "evidence_ref": "TS-01",
                }
            ]
        }
    }
    with pytest.raises(
        ValueError,
        match=r"evidence_register\.entries contains non-canonical key",
    ):
        resolve_dsra_terms_basis(config)


@pytest.mark.parametrize(
    ("config", "expected_pattern"),
    [
        (
            {"Financing_Terms": {"DSRA": {"funding_form": "cash_at_close"}}},
            r"Financing_Terms contains non-canonical key 'DSRA'; use 'dsra'\.",
        ),
        (
            {"Financing_Terms": {" dsra ": {"funding_form": "cash_at_close"}}},
            r"Financing_Terms contains non-canonical key ' dsra '; use 'dsra'\.",
        ),
        (
            {"DSRA": {"funding_form": "cash_at_close"}},
            r"config contains non-canonical key 'DSRA'; use 'dsra'\.",
        ),
    ],
)
def test_non_canonical_dsra_container_keys_rejected(
    config: dict[str, object],
    expected_pattern: str,
) -> None:
    """Non-canonical dsra container keys must be refused instead of defaulting."""
    with pytest.raises(ValueError, match=expected_pattern):
        resolve_dsra_funding_form(config)


@pytest.mark.parametrize(
    ("config", "expected_pattern"),
    [
        (
            {"Evidence_Register": {"entries": []}},
            r"config contains non-canonical key 'Evidence_Register'; "
            r"use 'evidence_register'\.",
        ),
        (
            {"evidence_register": {"Entries": []}},
            r"evidence_register contains non-canonical key 'Entries'; "
            r"use 'entries'\.",
        ),
        (
            {"evidence_register": {" entries ": []}},
            r"evidence_register contains non-canonical key ' entries '; "
            r"use 'entries'\.",
        ),
    ],
)
def test_non_canonical_evidence_register_container_keys_rejected(
    config: dict[str, object],
    expected_pattern: str,
) -> None:
    """Non-canonical evidence_register / entries container keys must be refused."""
    with pytest.raises(ValueError, match=expected_pattern):
        resolve_dsra_terms_basis(config)


# ---------------------------------------------------------------------------
# EP-10 (#1399 DOM-1): financing DSRA vs equity.min_reserve_months consistency
# ---------------------------------------------------------------------------

_REPO_ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
_SCENARIOS_DIR = _REPO_ROOT / "scenarios"
_PARTIAL_SCENARIO_DIRS = frozenset({"overrides", "what_if", "_scrtch"})
_NON_STRICT_SCENARIO_NAMES = frozenset(
    {
        "bad_missing_tax.yaml",
        "blue_whale_wind_10mw_2032.yaml",
        "contracts_edgecase_base_v14.yaml",
        "dscr_sensitivity_example.yaml",
        "dutchbay_consolidated_130mw_2032.yaml",
        "dutchbay_mc_enhanced_2025Q4.yaml",
        "dutchbay_sprint17_enhanced.yaml",
        "dutchbay_spv_t15_10mw_2032.yaml",
        "example_fx_structured_blocks.yaml",
        "kolonnawa_epc_100mw.yaml",
        "sensitivity_parameters_examples.yaml",
    }
)


def _base_lender_cfg() -> dict[str, Any]:
    import copy

    from analytics.scenario_loader import load_scenario_config

    return copy.deepcopy(
        dict(
            load_scenario_config(
                str(_SCENARIOS_DIR / "dutchbay_lendercase_2025Q4.yaml")
            )
        )
    )


def test_committed_scenarios_pass_dsra_equity_consistency_preflight() -> None:
    """All strict-valid committed scenarios pass preflight and omit explicit override."""
    from analytics.scenario_loader import load_scenario_config
    from analytics.schema_guard import validate_config_for_v14
    from finance.debt_v14 import resolve_dsra_target_months
    from finance.equity_distribution_v14_hydra import (
        _named_equity_section,
        resolve_equity_min_reserve_months,
    )

    checked = 0
    for path in sorted(_SCENARIOS_DIR.rglob("*.y*ml")):
        rel_parts = path.relative_to(_SCENARIOS_DIR).parts
        if _PARTIAL_SCENARIO_DIRS.intersection(rel_parts):
            continue
        if path.name in _NON_STRICT_SCENARIO_NAMES:
            continue
        cfg = dict(load_scenario_config(str(path)))
        eq_name, eq_sec = _named_equity_section(cfg)
        assert not (
            eq_name and any(str(k).lower() == "min_reserve_months" for k in eq_sec)
        ), f"Unexpected explicit min_reserve_months in {path}"
        validate_config_for_v14(
            cfg, str(path.relative_to(_REPO_ROOT)), ["cashflow", "debt"]
        )
        dsra_months, dsra_source = resolve_dsra_target_months(cfg)
        eq_months, eq_source = resolve_equity_min_reserve_months(cfg)
        assert eq_months == pytest.approx(dsra_months, rel=0.0, abs=1e-9)
        assert eq_source == dsra_source
        checked += 1
    assert checked >= 28


@pytest.mark.parametrize(
    ("dsra_patch", "expected_dsra_path"),
    [
        (
            {"dsra": {"target_months": 9}},
            "Financing_Terms.dsra.target_months",
        ),
        (
            {"dsra_months": 9},
            "Financing_Terms.dsra_months",
        ),
        (
            {"reserves": {"dsra_months": 9}},
            "Financing_Terms.reserves.dsra_months",
        ),
    ],
)
@pytest.mark.parametrize("equity_section_key", ["equity", "equity_distribution"])
def test_unequal_dsra_and_equity_reserve_months_fail_closed_naming_both_paths(
    dsra_patch: dict[str, Any],
    expected_dsra_path: str,
    equity_section_key: str,
) -> None:
    """Authored unequal DSRA and equity reserve months fail preflight naming both paths."""
    from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["Financing_Terms"] = {**cfg["Financing_Terms"], **dsra_patch}
    cfg[equity_section_key] = {"min_reserve_months": 6}

    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config_for_v14(cfg, "mismatch.yaml", ["cashflow", "debt"])
    msg = str(exc_info.value)
    assert expected_dsra_path in msg
    assert f"{equity_section_key}.min_reserve_months" in msg
    assert f"{equity_section_key}.allow_distinct_reserve_months: true" in msg


def test_equal_authored_dsra_and_equity_reserve_months_pass() -> None:
    """Explicit equal dsra_months and equity.min_reserve_months pass preflight."""
    from analytics.schema_guard import validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["Financing_Terms"]["reserves"] = {"dsra_months": 9}
    cfg["equity"] = {"min_reserve_months": 9.0}
    validate_config_for_v14(cfg, "equal.yaml", ["cashflow", "debt"])


def test_omitted_equity_reserve_months_inherits_dsra_months_in_strict_pipeline() -> (
    None
):
    """Omitting equity.min_reserve_months inherits Financing_Terms.dsra_months=9 cleanly."""
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from finance.equity_distribution_v14_hydra import resolve_equity_min_reserve_months

    cfg = _base_lender_cfg()
    cfg["Financing_Terms"]["dsra_months"] = 9
    assert "equity" not in cfg
    months, source = resolve_equity_min_reserve_months(cfg)
    assert months == pytest.approx(9.0)
    assert source == "Financing_Terms.dsra_months"

    result = run_v14_pipeline(config=cfg, validation_mode="strict")
    assert result["status"] == "success"
    summary = result["equity_distribution"]["equity_summary"]
    assert summary["min_reserve_months"] == pytest.approx(9.0)
    assert summary["min_reserve_months_source"] == "Financing_Terms.dsra_months"


def test_explicit_allow_distinct_reserve_months_preserves_distinct_values_and_moves_kpi() -> (
    None
):
    """Explicit allow_distinct_reserve_months: true passes preflight and preserves distinct values."""
    from analytics.pipeline_v14_enhanced import run_v14_pipeline
    from analytics.schema_guard import validate_config_for_v14

    cfg_inherited = _base_lender_cfg()
    cfg_inherited["Financing_Terms"]["reserves"] = {"dsra_months": 9}
    res_inherited = run_v14_pipeline(config=cfg_inherited, validation_mode="strict")

    cfg_distinct = _base_lender_cfg()
    cfg_distinct["Financing_Terms"]["reserves"] = {"dsra_months": 9}
    cfg_distinct["equity"] = {
        "min_reserve_months": 6,
        "allow_distinct_reserve_months": True,
    }
    validate_config_for_v14(cfg_distinct, "distinct.yaml", ["cashflow", "debt"])
    res_distinct = run_v14_pipeline(config=cfg_distinct, validation_mode="strict")

    assert res_distinct["debt_result"]["funding"][
        "dsra_target_months"
    ] == pytest.approx(9.0)
    assert res_distinct["equity_distribution"]["equity_summary"][
        "min_reserve_months"
    ] == pytest.approx(6.0)
    assert (
        res_distinct["equity_distribution"]["equity_summary"][
            "min_reserve_months_source"
        ]
        == "equity.min_reserve_months"
    )
    assert res_distinct["kpis"]["equity_npv"] != pytest.approx(
        res_inherited["kpis"]["equity_npv"], rel=0.0, abs=1.0
    )


@pytest.mark.parametrize(
    "bad_flag",
    ["true", "false", 1, 0, None, 1.0, []],
)
def test_non_bool_allow_distinct_reserve_months_fails_closed(bad_flag: Any) -> None:
    """Non-boolean allow_distinct_reserve_months fails strict preflight."""
    from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["equity"] = {
        "min_reserve_months": 6,
        "allow_distinct_reserve_months": bad_flag,
    }
    with pytest.raises(
        ConfigValidationError,
        match=r"equity\.allow_distinct_reserve_months must be an explicit boolean",
    ):
        validate_config_for_v14(cfg, "bad_flag.yaml", ["cashflow", "debt"])


def test_explicit_false_allow_distinct_still_refuses_mismatch() -> None:
    """Explicit allow_distinct_reserve_months: false still fails closed on mismatch."""
    from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["Financing_Terms"]["reserves"] = {"dsra_months": 9}
    cfg["equity"] = {
        "min_reserve_months": 6,
        "allow_distinct_reserve_months": False,
    }
    with pytest.raises(ConfigValidationError, match=r"Inconsistent reserve months"):
        validate_config_for_v14(cfg, "false_flag.yaml", ["cashflow", "debt"])


def test_conflicting_case_allow_distinct_reserve_months_fails_closed() -> None:
    """Conflicting case-variant allow_distinct_reserve_months keys fail closed."""
    from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["equity"] = {
        "allow_distinct_reserve_months": True,
        "Allow_Distinct_Reserve_Months": False,
    }
    with pytest.raises(ConfigValidationError, match=r"Conflicting case-variant keys"):
        validate_config_for_v14(cfg, "case_conflict.yaml", ["cashflow", "debt"])


def test_missing_dsra_months_with_explicit_equity_reserve_reports_dsra_error() -> None:
    """When financing DSRA months are absent, preflight reports the DSRA error without crashing."""
    from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

    cfg = _base_lender_cfg()
    cfg["Financing_Terms"]["reserves"] = {}
    cfg["equity"] = {"min_reserve_months": 6}
    with pytest.raises(
        ConfigValidationError, match=r"Financing_Terms\.reserves\.dsra_months"
    ):
        validate_config_for_v14(cfg, "missing_dsra.yaml", ["cashflow", "debt"])
