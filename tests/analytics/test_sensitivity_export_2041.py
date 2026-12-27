"""Unit tests for analytics.sensitivity.export (#2041)."""

from __future__ import annotations

import pandas as pd

from analytics.contracts_v14 import SensitivitySuite, ShockResult, TornadoResult
from analytics.sensitivity import export as export_mod


def _sample_suite(*, include_base_kpis: bool = True) -> SensitivitySuite:
    tornado_with_shock = TornadoResult(
        metric_name="capex_usd",
        label="CAPEX (USD)",
        base_metric=0.12,
        impact_abs=0.04,
        shock_results=[
            ShockResult(
                variable_name="capex_usd",
                low_case=0.14,
                high_case=0.10,
                impact=0.04,
                impact_abs=0.04,
            )
        ],
    )
    tornado_no_shock = TornadoResult(
        metric_name="opex_usd",
        label=None,
        base_metric=0.12,
        impact_abs=0.0,
        shock_results=[],
    )
    return SensitivitySuite(
        base_config_path="scenarios/synthetic.yaml",
        metric="project_irr",
        tornado_results=[tornado_with_shock, tornado_no_shock],
        base_kpis={"project_irr": 0.12, "min_dscr": 1.35} if include_base_kpis else {},
    )


def test_suite_to_records_full_and_empty_shock_fallback() -> None:
    suite = _sample_suite(include_base_kpis=True)
    out = export_mod.suite_to_records(suite)

    assert out["metadata"] == {
        "metric": "project_irr",
        "base_config_path": "scenarios/synthetic.yaml",
        "base_kpis": {"project_irr": 0.12, "min_dscr": 1.35},
    }
    # Verify base_kpis dict is copied rather than aliased
    out["metadata"]["base_kpis"]["project_irr"] = 0.99
    assert suite.base_kpis["project_irr"] == 0.12

    rows = out["tornado_rows"]
    assert len(rows) == 2
    assert rows[0] == {
        "parameter": "capex_usd",
        "label": "CAPEX (USD)",
        "metric": "project_irr",
        "base_value": 0.12,
        "low_value": 0.14,
        "high_value": 0.10,
        "impact": 0.04,
        "impact_abs": 0.04,
    }
    assert rows[1] == {
        "parameter": "opex_usd",
        "label": "opex_usd",
        "metric": "project_irr",
        "base_value": 0.12,
        "low_value": None,
        "high_value": None,
        "impact": None,
        "impact_abs": None,
    }


def test_suite_to_records_without_base_kpis_or_rows() -> None:
    suite = SensitivitySuite(
        base_config_path=None,
        metric="equity_irr",
        tornado_results=[],
        base_kpis={},
    )
    out = export_mod.suite_to_records(suite)

    assert out["metadata"] == {
        "metric": "equity_irr",
        "base_config_path": None,
    }
    assert "base_kpis" not in out["metadata"]
    assert out["tornado_rows"] == []


def test_suite_to_tables_returns_dataframe_when_pandas_available() -> None:
    suite = _sample_suite(include_base_kpis=True)
    tables = export_mod.suite_to_tables(suite)

    assert tables["metadata"] == {
        "metric": "project_irr",
        "base_config_path": "scenarios/synthetic.yaml",
        "base_kpis": {"project_irr": 0.12, "min_dscr": 1.35},
    }
    df = tables["tornado_rows"]
    assert isinstance(df, pd.DataFrame)
    assert list(df["parameter"]) == ["capex_usd", "opex_usd"]
    assert list(df["label"]) == ["CAPEX (USD)", "opex_usd"]
    assert df["impact"].iloc[0] == 0.04
    assert pd.isna(df["impact"].iloc[1])


def test_suite_to_tables_falls_back_to_records_without_pandas(monkeypatch) -> None:
    suite = _sample_suite(include_base_kpis=False)
    monkeypatch.setattr(export_mod, "pd", None)

    tables = export_mod.suite_to_tables(suite)

    assert isinstance(tables["tornado_rows"], list)
    assert tables == export_mod.suite_to_records(suite)
