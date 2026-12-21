"""Tests for pure import-safe helpers in analytics.dashboard.streamlit_app (#2635)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

import pandas as pd
import pytest

from analytics.dashboard.streamlit_app import (
    _build_params,
    load_and_validate_contract_projection,
    summarize_contract_projection,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.yield_consistency import (
    YieldConsistencyError,
    build_yield_consistency_certificate,
)
from app.api.localization import LocalizationSpec
from app.reports.feasibility_contract_projection_emit import (
    FeasibilityContractProjectionError,
    build_feasibility_contract_projection,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _sample_projection_dict() -> dict[str, Any]:
    res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    eff_cfg = res["scenario_result"]["config"]
    cert = build_yield_consistency_certificate(
        eff_cfg, config_path=LENDER_SCENARIO, pipeline_result=res
    )
    proj = build_feasibility_contract_projection(res, eff_cfg, yield_certificate=cert)
    return proj.model_dump(mode="json")


def test_load_validate_and_summarize_projection(tmp_path: Path) -> None:
    proj_dict = _sample_projection_dict()

    # In-memory mapping validation.
    proj_mem = load_and_validate_contract_projection(proj_dict)
    assert proj_mem.release_authorized is False
    assert proj_mem.hold_union == HOLD_UNION

    # Regular JSON file validation.
    proj_file = tmp_path / "projection.json"
    proj_file.write_text(json.dumps(proj_dict), encoding="utf-8")
    proj_disk = load_and_validate_contract_projection(proj_file)
    assert proj_disk.projection_sha256 == proj_mem.projection_sha256

    # Summary helper with default and overridden localization metadata.
    summary = summarize_contract_projection(proj_disk)
    assert summary["release_authorized"] is False
    assert summary["hold_union"] == HOLD_UNION
    assert summary["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert summary["localization"]["unit_conversion_applied"] is False
    assert len(summary["kpi_rows"]) == 8

    custom_loc = LocalizationSpec(
        fiscal_year_start_month=4,
        reporting_currency="EUR",
        accounting_standard_label="IFRS",
        market_tariff_regime="CfD",
    )
    summary_custom = summarize_contract_projection(proj_disk, localization=custom_loc)
    assert summary_custom["localization"]["reporting_currency"] == "EUR"
    assert summary_custom["localization"]["unit_conversion_applied"] is False


def test_loader_rejects_symlinks_tampering_and_bad_types(tmp_path: Path) -> None:
    proj_dict = _sample_projection_dict()
    real_file = tmp_path / "real.json"
    real_file.write_text(json.dumps(proj_dict), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real_file)

    with pytest.raises(YieldConsistencyError, match="regular non-symlink"):
        load_and_validate_contract_projection(link)
    with pytest.raises(ValueError, match="non-empty"):
        load_and_validate_contract_projection("   ")
    with pytest.raises(TypeError, match="str, Path, or Mapping"):
        load_and_validate_contract_projection(123)  # type: ignore[arg-type]

    tampered = copy.deepcopy(proj_dict)
    tampered["kpi_headline"]["project_npv_usd"] = 1.23
    with pytest.raises(FeasibilityContractProjectionError, match="projection_sha256"):
        load_and_validate_contract_projection(tampered)

    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(YieldConsistencyError, match="duplicate JSON key"):
        load_and_validate_contract_projection(dup_file)


def test_build_params_skips_blank_variable_names() -> None:
    df = pd.DataFrame(
        [
            {
                "variable_name": "  ",
                "base_value": 1.0,
                "low_value": 0.5,
                "high_value": 1.5,
            },
            {
                "variable_name": "tariff.lkr_per_kwh",
                "base_value": 20.0,
                "low_value": 16.0,
                "high_value": 24.0,
            },
        ]
    )
    params = _build_params(df)
    assert len(params) == 1
    assert params[0].variable_name == "tariff.lkr_per_kwh"
