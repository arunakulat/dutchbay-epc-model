"""Interactive tornado-sensitivity explorer and read-only Contract Projection Viewer.

Runs the canonical engine
``analytics.core.sensitivity_runner.run_sensitivity_analysis`` — the same engine the
FastAPI ``/run-tornado/`` endpoint uses — and renders the result via
``analytics.sensitivity.export.suite_to_records``. Also exposes a read-only Contract
Projection Viewer tab backed by ``verify_feasibility_contract_projection`` with zero
finance recomputation and config-first display localization metadata (#2635).

Run with:
    DUTCHBAY_DASHBOARD_SCENARIO=scenarios/<scenario>.yaml \\
        streamlit run analytics/dashboard/streamlit_app.py
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List

from analytics.contracts_v14 import ParameterRangeConfig
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.yield_consistency import load_strict_json_object
from app.api.localization import LocalizationSpec, load_default_localization_spec
from app.reports.feasibility_contract_projection_emit import (
    FeasibilityContractProjection,
    verify_feasibility_contract_projection,
)


def load_and_validate_contract_projection(
    path_or_payload: str | Path | Mapping[str, Any],
) -> FeasibilityContractProjection:
    """Load and strictly verify a ``dutchbay.feasibility_contract_projection.v1`` artifact.

    Accepts either an in-memory mapping or a filesystem path to a regular non-symlink
    JSON file. Never recomputes any finance, debt, cashflow, or resource model.
    """
    if isinstance(path_or_payload, Mapping):
        return verify_feasibility_contract_projection(path_or_payload)
    if isinstance(path_or_payload, (str, Path)):
        raw_path = str(path_or_payload).strip()
        if not raw_path:
            raise ValueError("contract projection path must be non-empty")
        data, _digest = load_strict_json_object(
            Path(raw_path), label="contract_projection"
        )
        return verify_feasibility_contract_projection(data)
    raise TypeError(
        "path_or_payload must be a str, Path, or Mapping; "
        f"got {type(path_or_payload).__name__}"
    )


def summarize_contract_projection(
    projection: FeasibilityContractProjection,
    localization: LocalizationSpec | None = None,
) -> dict[str, Any]:
    """Build a display-ready, read-only summary envelope for the dashboard viewer."""
    loc = localization if localization is not None else load_default_localization_spec()
    kpis = projection.kpi_headline.model_dump()
    kpi_rows = [{"metric": key, "value": val} for key, val in kpis.items()]
    return {
        "schema_id": projection.schema_id,
        "engine_version": projection.engine_version,
        "config_sha256": projection.config_sha256,
        "projection_sha256": projection.projection_sha256,
        "yield_overall_status": projection.yield_overall_status,
        "volume_count": projection.volume_count,
        "annex_count": projection.annex_count,
        "register_count": projection.register_count,
        "kpi_rows": kpi_rows,
        "localization": loc.model_dump(),
        "hold_union": HOLD_UNION,
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "release_authorized": False,
    }


def _build_params(df: Any) -> List[ParameterRangeConfig]:
    out: List[ParameterRangeConfig] = []
    for _, row in df.iterrows():
        name = str(row.get("variable_name") or "").strip()
        if not name:
            continue
        out.append(
            ParameterRangeConfig(
                variable_name=name,
                base_value=float(row["base_value"]),
                low_value=float(row["low_value"]),
                high_value=float(row["high_value"]),
            )
        )
    return out


def _render_tornado_tab(st: Any, pd: Any) -> None:
    from analytics.core.sensitivity_runner import run_sensitivity_analysis
    from analytics.sensitivity.export import suite_to_records

    st.caption(
        "One-way tornado over the canonical v14 finance engine. Same engine as the "
        "FastAPI /run-tornado/ endpoint (analytics.core.sensitivity_runner)."
    )
    config_path = st.text_input(
        "Scenario config path", os.environ.get("DUTCHBAY_DASHBOARD_SCENARIO", "")
    )
    if not config_path:
        st.info(
            "Enter the scenario YAML to analyse (or set DUTCHBAY_DASHBOARD_SCENARIO)."
        )
        return
    metric = st.selectbox(
        "Target metric",
        ["project_irr", "equity_irr", "project_npv", "min_dscr", "llcr", "plcr"],
        index=0,
    )
    st.markdown(
        "**Driver ranges** — edit base/low/high (absolute values); add rows as needed."
    )
    default_params = pd.DataFrame(
        [
            {
                "variable_name": "tariff.lkr_per_kwh",
                "base_value": 20.3,
                "low_value": 16.0,
                "high_value": 24.0,
            },
            {
                "variable_name": "project.capacity_factor",
                "base_value": 0.339,
                "low_value": 0.30,
                "high_value": 0.37,
            },
            {
                "variable_name": "fx.start_lkr_per_usd",
                "base_value": 333.79,
                "low_value": 300.0,
                "high_value": 367.0,
            },
        ]
    )
    params_df = st.data_editor(default_params, num_rows="dynamic", width="stretch")

    if st.button("Run sensitivity", type="primary"):
        try:
            params = _build_params(params_df)
            if not params:
                st.warning("Add at least one driver with a variable_name.")
            else:
                suite = run_sensitivity_analysis(
                    config_path, metric=metric, parameters=params
                )
                records: Dict[str, Any] = suite_to_records(suite)
                rows = records.get("tornado_rows", [])
                if not rows:
                    st.warning(
                        "No tornado rows produced — check the config path and drivers."
                    )
                else:
                    df = pd.DataFrame(rows).sort_values("impact_abs", ascending=False)
                    base = float(df["base_value"].iloc[0])
                    st.subheader(f"Tornado — {metric} (base = {base:.4g})")
                    st.dataframe(
                        df[
                            [
                                "parameter",
                                "base_value",
                                "low_value",
                                "high_value",
                                "impact_abs",
                            ]
                        ],
                        width="stretch",
                    )
                    st.bar_chart(df.set_index("parameter")["impact_abs"])
        except Exception as exc:
            st.error(f"Sensitivity run failed: {exc}")
            st.exception(exc)


def _render_contract_projection_tab(st: Any, pd: Any) -> None:
    st.warning(F5_NON_RELIANCE_NOTICE)
    st.caption(
        f"Active HOLDs: {', '.join(HOLD_UNION)} | Read-only verification only "
        "(zero finance recomputation; display localization never converts units)."
    )
    projection_path = st.text_input(
        "Contract projection JSON path",
        os.environ.get("DUTCHBAY_CONTRACT_PROJECTION_JSON", ""),
    )
    if not projection_path:
        st.info(
            "Enter a feasibility_contract_projection.json path "
            "(or set DUTCHBAY_CONTRACT_PROJECTION_JSON)."
        )
        return
    try:
        projection = load_and_validate_contract_projection(projection_path)
        summary = summarize_contract_projection(projection)
    except Exception as exc:
        st.error(f"Contract projection verification failed: {exc}")
        return

    st.subheader("Verified projection identity")
    st.json(
        {
            "schema_id": summary["schema_id"],
            "engine_version": summary["engine_version"],
            "config_sha256": summary["config_sha256"],
            "projection_sha256": summary["projection_sha256"],
            "yield_overall_status": summary["yield_overall_status"],
            "localization": summary["localization"],
            "release_authorized": summary["release_authorized"],
        }
    )
    st.subheader("Headline KPIs (read-only snapshot)")
    st.dataframe(pd.DataFrame(summary["kpi_rows"]), width="stretch")


def main() -> None:
    """Launch the Streamlit dashboard application."""
    import pandas as pd
    import streamlit as st

    st.set_page_config(
        page_title="DutchBay v14 — Sensitivity & Contract Viewer", layout="wide"
    )
    st.title("DutchBay v14 — Sensitivity Explorer & Contract Projection Viewer")
    tornado_tab, projection_tab = st.tabs(
        ["Tornado Sensitivity Explorer", "Contract Projection Viewer"]
    )
    with tornado_tab:
        _render_tornado_tab(st, pd)
    with projection_tab:
        _render_contract_projection_tab(st, pd)


if __name__ == "__main__":
    main()
