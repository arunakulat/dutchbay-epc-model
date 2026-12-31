"""Independent TEST-01 suite for W5 (#2881): subperiod view, tech comparison preset & basis note."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from analytics.emit_selection import _needs_tech_comparison_scenarios
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.scenario_loader import load_scenario_config
from app.reports.bankability_pack_emit import (
    BankabilityPackError,
    _canonical_sha256,
    build_bankability_pack,
    verify_bankability_pack_receipt,
)
from finance.cashflow_v14 import build_annual_rows
from finance.subperiod_coverage_v14 import COVENANT_USE as SUBPERIOD_COVENANT_USE

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
PRESET = REPO_ROOT / "conf" / "tech_comparison" / "wind_vs_bess_2032.yaml"
BASIS_YAML = REPO_ROOT / "scenarios" / "dutchbay_spv_blue_whale_basis_2026.yaml"


def _sizing_coverage_rows(
    cfg: dict[str, Any], debt_result: dict[str, Any]
) -> list[dict[str, Any]]:
    interest_by_row: dict[int, float] = {}
    interest_total = list(debt_result.get("interest_total") or [])
    for entry in debt_result["annual_row_debt_period_map"]:
        p = int(entry["debt_period"])
        r = int(entry["annual_row_index"])
        interest_by_row[r] = (
            float(interest_total[p]) if 0 <= p < len(interest_total) else 0.0
        )
    rows = build_annual_rows(copy.deepcopy(cfg))
    n = len(debt_result["annual_row_debt_period_map"])
    # Build matching levered coverage rows using the engine's published cfads_usd map.
    cov_rows: list[dict[str, Any]] = []
    map_by_idx = {
        int(e["annual_row_index"]): e for e in debt_result["annual_row_debt_period_map"]
    }
    for idx in range(n):
        row = dict(rows[idx])
        row["cfads_usd"] = float(map_by_idx[idx]["cfads_usd"])
        cov_rows.append(row)
    return cov_rows


def test_bankability_pack_subperiod_coverage_opt_in_conservation_and_default_off() -> (
    None
):
    cfg = dict(load_scenario_config(str(LENDER)))
    res = run_v14_pipeline(config=copy.deepcopy(cfg))
    debt = res["scenario_result"]["debt_result"]
    cov_rows = _sizing_coverage_rows(cfg, debt)

    # Default-off: calling with default False vs omitting produces byte-identical pack.
    pack_default_a = build_bankability_pack(
        scenario_config=cfg, pipeline_result=res["scenario_result"]
    )
    pack_default_b = build_bankability_pack(
        scenario_config=cfg,
        pipeline_result=res["scenario_result"],
        subperiod_coverage_enabled=False,
    )
    assert "subperiod_coverage" not in pack_default_a.sections
    assert pack_default_a.pack_sha256 == pack_default_b.pack_sha256

    # Opt-in: attaches verified non-covenant quarterly sub-period view with < 1e-6 conservation.
    pack_on = build_bankability_pack(
        scenario_config=cfg,
        pack_config={
            "subperiod_coverage": {
                "enabled": True,
                "resolution": "quarterly",
                "coverage_rows": cov_rows,
                "debt_result": debt,
            }
        },
        pipeline_result=res["scenario_result"],
    )
    verified = verify_bankability_pack_receipt(pack_on)
    assert "subperiod_coverage" in verified.sections
    sub = verified.sections["subperiod_coverage"]
    assert sub["covenant_use"] == SUBPERIOD_COVENANT_USE
    assert sub["replaces_annual_min_dscr"] is False
    assert sub["resolution"] == "quarterly"
    assert sub["periods_per_year"] == 4
    assert sub["period_count"] == len(cov_rows) * 4
    assert sub["max_cfads_conservation_err_usd"] < 1e-6
    assert sub["max_debt_service_conservation_err_usd"] < 1e-6
    assert sub["assumptions"]
    assert any(SUBPERIOD_COVENANT_USE in w for w in sub["warnings"])

    # Tampering with non-covenant flag fails verification loudly.
    tampered = verified.model_dump(mode="json")
    tampered["sections"]["subperiod_coverage"]["replaces_annual_min_dscr"] = True
    with pytest.raises(BankabilityPackError, match="replaces_annual_min_dscr"):
        verify_bankability_pack_receipt(tampered)


def _reseal(payload: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(payload)
    out.pop("pack_sha256", None)
    out["pack_sha256"] = _canonical_sha256(out)
    return out


def test_subperiod_coverage_fail_closed_edge_cases_and_verifier_invariants() -> None:
    cfg = dict(load_scenario_config(str(LENDER)))
    res = run_v14_pipeline(config=copy.deepcopy(cfg))
    debt = copy.deepcopy(res["scenario_result"]["debt_result"])
    cov_rows = _sizing_coverage_rows(cfg, debt)

    # A2881-01: bool coercion on subperiod_coverage_enabled and non-str resolution rejected.
    with pytest.raises(BankabilityPackError, match="must be a boolean"):
        build_bankability_pack(
            scenario_config=cfg,
            pipeline_result=res["scenario_result"],
            subperiod_coverage_enabled=1,  # type: ignore[arg-type]
        )
    with pytest.raises(BankabilityPackError, match="resolution must be a string"):
        build_bankability_pack(
            scenario_config=cfg,
            pack_config={
                "subperiod_coverage": {
                    "enabled": True,
                    "resolution": 4,
                    "coverage_rows": cov_rows,
                    "debt_result": debt,
                }
            },
            pipeline_result=res["scenario_result"],
        )

    # A2881-01: empty annual_row_debt_period_map MUST fail loudly.
    debt_empty_map = copy.deepcopy(debt)
    debt_empty_map["annual_row_debt_period_map"] = []
    with pytest.raises(BankabilityPackError):
        build_bankability_pack(
            scenario_config=cfg,
            pack_config={
                "subperiod_coverage": {
                    "enabled": True,
                    "resolution": "quarterly",
                    "coverage_rows": cov_rows,
                    "debt_result": debt_empty_map,
                }
            },
            pipeline_result=res["scenario_result"],
        )

    # A2881-01: NaN cfads_usd and debt_service_total values rejected as BankabilityPackError.
    debt_nan_cfads = copy.deepcopy(debt)
    debt_nan_cfads["annual_row_debt_period_map"][0]["cfads_usd"] = float("nan")
    with pytest.raises(BankabilityPackError):
        build_bankability_pack(
            scenario_config=cfg,
            pack_config={
                "subperiod_coverage": {
                    "enabled": True,
                    "resolution": "quarterly",
                    "coverage_rows": cov_rows,
                    "debt_result": debt_nan_cfads,
                }
            },
            pipeline_result=res["scenario_result"],
        )
    debt_nan_ds = copy.deepcopy(debt)
    first_dp = int(debt_nan_ds["annual_row_debt_period_map"][0]["debt_period"])
    debt_nan_ds["debt_service_total"][first_dp] = float("nan")
    with pytest.raises(BankabilityPackError):
        build_bankability_pack(
            scenario_config=cfg,
            pack_config={
                "subperiod_coverage": {
                    "enabled": True,
                    "resolution": "quarterly",
                    "coverage_rows": cov_rows,
                    "debt_result": debt_nan_ds,
                }
            },
            pipeline_result=res["scenario_result"],
        )

    # A2881-01: out-of-bounds annual_row_index and bool annual_row_index/debt_period rejected.
    debt_oob = copy.deepcopy(debt)
    debt_oob["annual_row_debt_period_map"][0]["annual_row_index"] = len(cov_rows) + 5
    with pytest.raises(BankabilityPackError):
        build_bankability_pack(
            scenario_config=cfg,
            pack_config={
                "subperiod_coverage": {
                    "enabled": True,
                    "resolution": "quarterly",
                    "coverage_rows": cov_rows,
                    "debt_result": debt_oob,
                }
            },
            pipeline_result=res["scenario_result"],
        )
    for bad_idx in (True, np.bool_(True)):
        debt_bool = copy.deepcopy(debt)
        debt_bool["annual_row_debt_period_map"][0]["debt_period"] = bad_idx
        with pytest.raises(BankabilityPackError):
            build_bankability_pack(
                scenario_config=cfg,
                pack_config={
                    "subperiod_coverage": {
                        "enabled": True,
                        "resolution": "quarterly",
                        "coverage_rows": cov_rows,
                        "debt_result": debt_bool,
                    }
                },
                pipeline_result=res["scenario_result"],
            )

    # A2881-02: re-sealed tampered max_cfads_conservation_err_usd, resolution, period_count fail.
    pack_on = build_bankability_pack(
        scenario_config=cfg,
        pack_config={
            "subperiod_coverage": {
                "enabled": True,
                "resolution": "quarterly",
                "coverage_rows": cov_rows,
                "debt_result": debt,
            }
        },
        pipeline_result=res["scenario_result"],
    )
    valid_dict = pack_on.model_dump(mode="json")
    for field, bad_val, match in (
        ("resolution", "monthly", "resolution"),
        ("period_count", 1, "period_count"),
        ("period_count", True, "period_count"),
        ("max_cfads_conservation_err_usd", 1.0e9, "out of bounds"),
        ("max_cfads_conservation_err_usd", -1.0, "out of bounds"),
        ("max_cfads_conservation_err_usd", True, "finite real number"),
        ("max_debt_service_conservation_err_usd", 1.0e9, "out of bounds"),
    ):
        tampered = copy.deepcopy(valid_dict)
        tampered["sections"]["subperiod_coverage"][field] = bad_val
        with pytest.raises(BankabilityPackError, match=match):
            verify_bankability_pack_receipt(_reseal(tampered))


def test_hydra_tech_comparison_preset_satisfies_emit_selection() -> None:
    raw = yaml.safe_load(PRESET.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    assert "tech_comparison" in raw
    entries = raw["tech_comparison"]["scenarios"]
    assert len(entries) >= 3
    for entry in entries:
        assert (REPO_ROOT / entry["config"]).is_file()
    # Execute _needs_tech_comparison_scenarios from repo root (matching CLI cwd).
    reason = _needs_tech_comparison_scenarios({}, raw)
    assert reason is None, f"Preset failed emit_selection check: {reason}"


def test_standalone_unwaked_basis_yaml_labelled_and_kpi_unchanged() -> None:
    text = BASIS_YAML.read_text(encoding="utf-8")
    assert "Standalone Unwaked 130 m Lot 5B Basis" in text
    assert "dutchbay_spv_t15_10mw_2032.yaml" in text
    assert "0.454035" in text
    assert "Owner Decision #4" in text or "OWNER DECISION #4" in text

    cfg = dict(load_scenario_config(str(BASIS_YAML)))
    assert cfg["project"]["capacity_factor"] == pytest.approx(0.48756, rel=1e-12)
    assert cfg["generation"]["technologies"]["wind"][
        "capacity_factor"
    ] == pytest.approx(0.48756, rel=1e-12)


@pytest.mark.parametrize(
    "scenario", ["dutchbay_lendercase_2025Q4.yaml", "dutchbay_basecase_2025Q4.yaml"]
)
def test_debt_service_outside_the_schedule_is_refused(scenario: str) -> None:
    """A period with no debt service to compare must not count as checked."""
    cfg = dict(load_scenario_config(str(REPO_ROOT / "scenarios" / scenario)))
    result = run_v14_pipeline(config=copy.deepcopy(cfg))["scenario_result"]
    rows = _sizing_coverage_rows(cfg, result["debt_result"])

    def build(debt: dict[str, Any]) -> Any:
        block = {
            "enabled": True,
            "resolution": "quarterly",
            "coverage_rows": rows,
            "debt_result": debt,
        }
        return build_bankability_pack(
            scenario_config=cfg,
            pack_config={"subperiod_coverage": block},
            pipeline_result=result,
        )

    assert "subperiod_coverage" in build(result["debt_result"]).sections
    for period in (99, -1):
        debt = copy.deepcopy(result["debt_result"])
        debt["annual_row_debt_period_map"][0]["debt_period"] = period
        with pytest.raises(BankabilityPackError, match="outside debt_service_total"):
            build(debt)
    empty = copy.deepcopy(result["debt_result"])
    empty["debt_service_total"] = []
    with pytest.raises(BankabilityPackError, match="outside debt_service_total"):
        build(empty)


@pytest.mark.parametrize(
    "scenario",
    ["dutchbay_lendercase_2025Q4.yaml", "ceb_bess_10mw_capacity_charge.yaml"],
)
def test_each_debt_period_with_service_is_checked_once(scenario: str) -> None:
    """One project builds for two years and the other for one, so their bridges differ."""
    cfg = dict(load_scenario_config(str(REPO_ROOT / "scenarios" / scenario)))
    result = run_v14_pipeline(config=copy.deepcopy(cfg))["scenario_result"]
    rows = _sizing_coverage_rows(cfg, result["debt_result"])
    honest = result["debt_result"]["annual_row_debt_period_map"]

    def build(periods: list[int], count: int | None = None) -> Any:
        debt = copy.deepcopy(result["debt_result"])
        debt["annual_row_debt_period_map"] = [
            {**entry, "debt_period": period}
            for entry, period in zip(honest[:count], periods[:count], strict=True)
        ]
        block = {"enabled": True, "coverage_rows": rows[:count], "debt_result": debt}
        return build_bankability_pack(
            scenario_config=cfg,
            pack_config={"subperiod_coverage": block},
            pipeline_result=result,
        )

    right = [entry["debt_period"] for entry in honest]
    assert "subperiod_coverage" in build(right).sections
    for wrong, reason in (
        ([right[0]] * len(right), "another year"),
        ([period - 1 for period in right], "the bridge"),
        ([*right[1:], right[0] - 2], "leaves out debt period"),
    ):
        with pytest.raises(BankabilityPackError, match=reason):
            build(wrong)
    with pytest.raises(BankabilityPackError, match="leaves out debt period"):
        build(right, count=3)
