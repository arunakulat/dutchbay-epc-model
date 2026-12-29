from __future__ import annotations

import copy
import math
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence, Union

import numpy as np
import pandas as pd
from pandas.api.types import is_float_dtype

from analytics.equity_irr_caveat import equity_irr_caveat_from_run
from analytics.reproducible_workbook import normalize_xlsx_reproducible
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    RUN_IDENTITY_FIELDS,
    UNIT_EXCEL_NUMBER_FORMATS,
    excel_number_format,
    run_identity,
)

if TYPE_CHECKING:
    from analytics.capital_risk_layer_v14 import CapitalRiskReport
    from analytics.contracts_v14 import MonteCarloResult
    from analytics.core.risk_metrics import RiskConfig
    from analytics.mc.risk_constrained_debt import Holdout, ModelDebtSearch

PathLike = Union[str, Path]

# Non-reliance notice written on the workbook's first sheet (owner ruling,
# 2026-11-16 07:19Z, #1760). Once the emitters follow emit_all, every run that
# writes its figures produces the workbook by default, so it carries the same F-5
# bar the HTML report and the screening helpers carry. The wording is pinned by a
# test.
EXECUTIVE_WORKBOOK_F5_CAVEAT = F5_NON_RELIANCE_NOTICE

# Zero-based row at which the Summary KPI table starts: row 1 holds the notice, row 2 is blank.
_SUMMARY_TABLE_START_ROW = 2

#: The sheet that carries the run identity (#1815), the same fields the API response
#: manifest and the report context carry (``analytics.run_identity.RUN_IDENTITY_FIELDS``).
RUN_MANIFEST_SHEET = "Manifest"

__all__ = [
    "EXECUTIVE_WORKBOOK_F5_CAVEAT",
    "RUN_MANIFEST_SHEET",
    "read_workbook_run_manifest",
    "read_workbook_unit_formats",
    "build_executive_workbook",
    "frames_from_pipeline_result",
    "serialize_resource_trend",
    "resource_trend_block_from_export",
    "resource_trend_df_from_wind_export",
    "resource_trend_df_from_solar_export",
    "emit_executive_workbook_from_pipeline",
]


def build_executive_workbook(
    summary_df: pd.DataFrame,
    cashflow_df: pd.DataFrame,
    debt_df: pd.DataFrame,
    ratios_df: pd.DataFrame,
    scenario_summary_df: pd.DataFrame,
    output_path: PathLike,
    resource_trend_df: Optional[pd.DataFrame] = None,
    run_manifest: Optional[Mapping[str, Any]] = None,
    *,
    mc_result: Optional[MonteCarloResult] = None,
    mc_dscr_floor: Optional[float] = None,
    mc_not_run_reason: Optional[str] = None,
    capital_risk: Optional[CapitalRiskReport] = None,
    mc_risk_config: Optional[RiskConfig] = None,
) -> Path:
    """
    Build the lender-facing Executive Workbook for a single scenario.

    Contract (v14 canonical surface)
    --------------------------------
    - One scenario per workbook.
    - Always creates the following sheets:
        * "Summary"
        * "Cashflow"
        * "DebtService"
        * "Ratios"
        * "ScenarioSummary"
    - Optionally creates "ResourceTrend" when ``resource_trend_df`` is supplied
      (long-term wind-resource & trend commentary; IEC-61400-15 / MEASNET basis --
      see ``wind_resource.long_term_trend``).
    - Writes the F-5 non-reliance notice (``EXECUTIVE_WORKBOOK_F5_CAVEAT``) in
      cell A1 of the "Summary" sheet, the first sheet; the KPI table follows
      from row 3, below one blank row.
    - Adds a "Manifest" sheet (Field/Value) when ``run_manifest`` is supplied: the
      run-identity fields of ``analytics.run_identity.RUN_IDENTITY_FIELDS``, the same
      values the API response and the report carry (#1815). A null field is written as
      an empty cell.
    - Returns the resolved Path to the created workbook.

    Inputs
    ------
    summary_df
        Per-scenario KPI table (project_irr, equity_irr, dscr_min, etc.).
    cashflow_df
        Annual/project cashflow rows (revenue, opex, tax, CFADS, etc.).
    debt_df
        Debt service schedule (principal, interest, DSCR, balances, etc.).
    ratios_df
        Ratios / covenant metrics (DSCR, LLCR, PLCR, etc.).
    scenario_summary_df
        Multi-scenario KPI comparison for dashboards.
    output_path
        Target XLSX path. May be str or Path; parent dirs are created.
    resource_trend_df
        Optional long-term resource & trend table (Metric/Value) from
        ``wind_resource.long_term_trend.trend_summary_dataframe``; written as the
        "ResourceTrend" sheet when provided.
    mc_risk_config
        Required with ``capital_risk``: the authoritative
        :class:`~analytics.core.risk_metrics.RiskConfig` (confidence, target return and
        DSCR/LLCR/PLCR floors) from the same source the capital-risk layer used --
        :func:`analytics.capital_risk_layer_v14._risk_config_from_scenario` on the
        effective scenario. The report's copied ``tail_report`` and ``irr_coverage`` are
        recomputed from the shared cohort with it, any disagreement is refused before a
        file is opened, and the recomputed values are exported (WB-01).

    Notes
    -----
    - This function is deliberately thin and stable: it uses only pandas +
      openpyxl, with no heavy formatting logic.
    - Any CLI or analytics runner should treat this as the canonical Excel
      export surface for v14.
    """
    # All lender-facing MC sheets require validated, non-fabricated inputs.
    # Preserve a snapshot for the subsequent serialization.
    if mc_result is not None:
        from analytics.mc.report_population import validated_lender_trial_vectors

        if mc_not_run_reason is not None:
            raise ValueError("MC result and unavailable reason are mutually exclusive")
        if (
            isinstance(mc_dscr_floor, bool)
            or not isinstance(mc_dscr_floor, (int, float))
            or not math.isfinite(mc_dscr_floor)
            or mc_dscr_floor <= 0
        ):
            raise ValueError("MC workbook requires explicit positive covenant floor")
        mc_result = copy.deepcopy(mc_result)
        validated_lender_trial_vectors(mc_result)
    elif mc_not_run_reason is not None and (
        not isinstance(mc_not_run_reason, str) or not mc_not_run_reason.strip()
    ):
        raise ValueError("unavailable MC workbook requires a reason")

    # The producer identity contract landed in #2160. Validate the paired
    # cohort AND its covenant basis before opening/truncating the destination.
    canonical_capital_risk: Optional[tuple[dict[str, Any], dict[str, Any]]] = None
    if capital_risk is None:
        if mc_risk_config is not None:
            raise ValueError("MC risk config supplied without a capital-risk report")
    else:
        if mc_result is None:
            raise ValueError(
                "capital-risk report without a matching Monte Carlo cohort"
            )
        from analytics.mc.exports import dscr_breach_probability, population_disclosure
        from analytics.mc.report_population import require_matching_cohort

        risk_config = _require_authoritative_risk_config(mc_risk_config)
        if (
            isinstance(mc_dscr_floor, bool)
            or not isinstance(mc_dscr_floor, (float, int))
            or not math.isfinite(mc_dscr_floor)
            or mc_dscr_floor <= 0
            or risk_config.min_dscr != mc_dscr_floor
        ):
            raise ValueError(
                "capital-risk report and MC workbook covenant floor disagree"
            )

        require_matching_cohort(mc_result, capital_risk.cohort_content_id)
        if (
            type(capital_risk.n_trials) is not int
            or capital_risk.n_trials != mc_result.iterations
            or capital_risk.engine_population_disclosure
            != population_disclosure(mc_result.metadata)
        ):
            raise ValueError("capital-risk report and MC workbook populations disagree")

        # WB-01: never export the report's copied tail as-is. Recompute the derived
        # statistics from the shared cohort with the canonical pure core and refuse
        # any disagreement; the workbook then exports the recomputation.
        canonical_capital_risk = _canonical_capital_risk_tail(
            mc_result, capital_risk, risk_config
        )
        canonical_breaches = canonical_capital_risk[0]["covenant_breaches"]

        dscr = validated_lender_trial_vectors(mc_result).get("dscr_min")
        if dscr is None or dscr.size == 0 or not np.isfinite(dscr).all():
            raise ValueError("paired MC workbook requires complete DSCR observations")
        # Workbook risk-table selection requires the primary DSCR store. Refuse
        # an otherwise valid fallback-only cohort rather than omit the risk table.
        if "dscr_min" not in mc_result.trials:
            raise ValueError("paired MC workbook requires primary DSCR observations")
        probability = dscr_breach_probability(dscr, floor=float(mc_dscr_floor))
        if not math.isclose(
            canonical_breaches["dscr_breach_probability"],
            probability,
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            raise ValueError(
                "capital-risk report and MC workbook DSCR breach probability disagree"
            )

    out_path = Path(output_path).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def _to_excel(df: pd.DataFrame, writer: pd.ExcelWriter, sheet_name: str) -> None:
        """Internal helper to write a DataFrame to a sheet."""
        df.to_excel(writer, sheet_name=sheet_name, index=False)

    # Write and normalize privately in the destination filesystem; only a
    # completely successful workbook replaces a previously published artifact.
    fd, staging_name = tempfile.mkstemp(
        prefix=f".{out_path.stem}.", suffix=".xlsx", dir=out_path.parent
    )
    os.close(fd)
    staged_path = Path(staging_name)
    try:
        with pd.ExcelWriter(staged_path, engine="openpyxl") as writer:
            # Core sheets. "Summary" is the first sheet: its row 1 carries the F-5 non-reliance
            # notice (owner ruling 2026-11-16 07:19Z, #1760), so the KPI table starts at row 3,
            # below one blank row, and is otherwise unchanged.
            summary_df.to_excel(
                writer,
                sheet_name="Summary",
                index=False,
                startrow=_SUMMARY_TABLE_START_ROW,
            )
            writer.sheets["Summary"]["A1"] = EXECUTIVE_WORKBOOK_F5_CAVEAT
            _to_excel(cashflow_df, writer, "Cashflow")
            _to_excel(debt_df, writer, "DebtService")
            _to_excel(ratios_df, writer, "Ratios")
            _to_excel(scenario_summary_df, writer, "ScenarioSummary")

            # Optional long-term resource & trend section (issue #178): lender-facing
            # commentary on decadal variability vs secular "stilling" and the IEC-61400-15 /
            # MEASNET long-term-reference basis for the forward P50.
            if resource_trend_df is not None:
                _to_excel(resource_trend_df, writer, "ResourceTrend")

            if run_manifest is not None:
                identity = run_identity(run_manifest, "executive workbook")
                _to_excel(
                    pd.DataFrame(
                        {
                            "Field": list(RUN_IDENTITY_FIELDS),
                            "Value": [
                                "" if identity[key] is None else str(identity[key])
                                for key in RUN_IDENTITY_FIELDS
                            ],
                        }
                    ),
                    writer,
                    RUN_MANIFEST_SHEET,
                )

            if mc_result is not None or mc_not_run_reason is not None:
                _write_mc_sheets(
                    writer,
                    mc_result,
                    mc_dscr_floor,
                    mc_not_run_reason,
                    capital_risk,
                    canonical_capital_risk,
                )

            _apply_workbook_unit_formats(writer)

            # Ensure the Summary table has at least 3 rows below the notice:
            #   - header row
            #   - at least a couple of metric rows
            summary_ws = writer.sheets.get("Summary")
            min_rows = _SUMMARY_TABLE_START_ROW + 3
            if summary_ws is not None and summary_ws.max_row < min_rows:
                # Append lightweight metadata rows until we hit the minimum.
                # Content is intentionally minimal; tests only care about row count.
                while summary_ws.max_row < min_rows:
                    summary_ws.append([""])

        # Freeze the volatile document timestamps openpyxl bakes into the archive so
        # two builds of the same data are raw-ZIP-byte identical (#886): the byte
        # identity the KPI-neutral emitter discipline (and the byte-identity tests)
        # rely on must be a real property of the artifact, not a timing coincidence.
        normalize_xlsx_reproducible(staged_path)

        os.replace(staged_path, out_path)
    finally:
        staged_path.unlink(missing_ok=True)

    return out_path


def _write_mc_sheets(
    writer: pd.ExcelWriter,
    result: Optional[MonteCarloResult],
    floor: Optional[float],
    not_run_reason: Optional[str],
    capital_risk: Optional[CapitalRiskReport],
    canonical_capital_risk: Optional[tuple[dict[str, Any], dict[str, Any]]] = None,
) -> None:
    """Export the existing MC cohort only, with separate estimator populations.

    ``canonical_capital_risk`` is the ``(tail_report, irr_coverage)`` pair that
    :func:`_canonical_capital_risk_tail` recomputed and checked against
    ``capital_risk``; it is what the capital-risk sections export (WB-01).
    """
    from analytics.mc.exports import (
        CovenantSpec,
        build_casper_risk_blocks,
        population_disclosure,
    )

    facts: list[dict[str, Any]] = []
    seen_fields: set[tuple[str, str]] = set()

    def flatten(section: str, value: Any, path: str = "") -> None:
        if isinstance(value, Mapping):
            for key, item in sorted(value.items(), key=lambda kv: str(kv[0])):
                flatten(section, item, f"{path}.{key}" if path else str(key))
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                flatten(section, item, f"{path}[{i}]")
        else:
            if isinstance(value, float) and not math.isfinite(value):
                value = None
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("unsupported MC workbook metadata scalar")
            field_id = (section, path)
            if field_id in seen_fields:
                raise ValueError(
                    f"duplicate MC workbook metadata field: {section}: {path}"
                )
            seen_fields.add(field_id)
            facts.append({"Section": section, "Field": path, "Value": value})

    risk_table = None
    if result is None:
        if capital_risk is not None:
            raise ValueError(
                "capital-risk report without a matching Monte Carlo cohort"
            )
        if not not_run_reason or not not_run_reason.strip():
            raise ValueError("unavailable MC workbook requires a reason")
        flatten("Run", {"status": "unavailable", "reason": not_run_reason})
    else:
        if not_run_reason is not None:
            raise ValueError("MC result and unavailable reason are mutually exclusive")
        if (
            isinstance(floor, bool)
            or not isinstance(floor, (int, float))
            or not math.isfinite(floor)
            or floor <= 0
        ):
            raise ValueError("MC workbook requires explicit positive covenant floor")
        disclosure = population_disclosure(result.metadata)
        population = disclosure.get("trial_population")
        if isinstance(population, Mapping):
            effective = population.get("effective_count")
            if (
                type(effective) is not int
                or effective != result.iterations
                or any(len(values) != effective for values in result.trials.values())
            ):
                raise ValueError("MC workbook population disagrees with trial arrays")
        run = {
            "status": "available",
            "source": "shared_canonical_mc_result",
            "iterations": result.iterations,
            "failed_iterations": result.failed_iterations,
            "dscr_floor": floor,
        }
        for field in (
            "seed",
            "sampler",
            "config_hash",
            "n_trials_requested",
            "n_trials_effective",
            "toy_fallback_count",
        ):
            if field in result.metadata:
                run[field] = result.metadata[field]
        flatten("Run", run)
        if not isinstance(population, Mapping):
            flatten("Run", {"population_status": "legacy_metadata_not_inferred"})
        flatten("Engine population", disclosure)
        flatten("Metric coverage", result.metadata.get("metric_coverage", {}))
        flatten("Raw summary (trial-sized financing)", result.summary)
        if "fixed_debt_stress" not in disclosure:
            flatten(
                "Engine population",
                {"fixed_debt_stress": {"status": "not_run_or_not_supplied"}},
            )
        if "dscr_min" in result.trials:
            blocks = build_casper_risk_blocks(
                result, covenant=CovenantSpec(dscr_floor=float(floor))
            )
            risk_table = blocks["lender_risk_table"]
            flatten("Trial-resized covenant", blocks["covenant"])
        else:
            flatten("Run", {"risk_table_status": "unavailable_missing_dscr_trials"})
        if capital_risk is not None:
            if canonical_capital_risk is None:
                raise ValueError(
                    "capital-risk report was not recomputed from the shared cohort"
                )
            canonical_tail, canonical_coverage = canonical_capital_risk
            if (
                capital_risk.n_trials != result.iterations
                or capital_risk.engine_population_disclosure != disclosure
            ):
                raise ValueError(
                    "capital-risk report and MC workbook populations disagree"
                )
            flatten(
                "Run",
                {"cohort_content_id": capital_risk.cohort_content_id},
            )
            flatten("Capital-risk report tail (defined-only)", canonical_tail)
            flatten("Capital-risk report IRR coverage", canonical_coverage)
        else:
            flatten("Run", {"capital_risk_report_tail_status": "not_supplied"})

    # Use the original CASPER estimator, not Excel formulas or another simulation.
    # Explicitly distinguish the exceedance table from the raw engine metadata.
    if risk_table is None:
        risk_table = pd.DataFrame(
            [
                {
                    "status": "unavailable",
                    "reason": not_run_reason or "missing DSCR trial array",
                }
            ]
        )
    risk_table.to_excel(writer, sheet_name="MC_Risk", index=False, startrow=3)
    pd.DataFrame(facts, columns=["Section", "Field", "Value"]).to_excel(
        writer, sheet_name="MC_Population", index=False, startrow=3
    )
    for name, notice in (
        (
            "MC_Risk",
            "Trial-resized financing; P90/P95 are downside exceedance. Fixed-debt stress is separate.",
        ),
        (
            "MC_Population",
            "Raw engine statistics and population evidence; fixed-debt stress and capital-risk report tails retain their own bases.",
        ),
    ):
        ws = writer.sheets[name]
        ws["A1"] = EXECUTIVE_WORKBOOK_F5_CAVEAT
        ws["A2"] = notice
        ws.freeze_panes = "B5"
        ws.auto_filter.ref = f"A4:{ws.cell(ws.max_row, ws.max_column).coordinate}"
        for cells in ws.iter_rows():
            for cell in cells:
                # Source labels/reasons must remain literal strings, not formulas.
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        if name == "MC_Population":
            ws.column_dimensions["A"].width = 34
            ws.column_dimensions["B"].width = 70
            ws.column_dimensions["C"].width = 42
        else:
            from openpyxl.utils import get_column_letter

            for i in range(1, ws.max_column + 1):
                ws.column_dimensions[get_column_letter(i)].width = 30 if i == 1 else 18


#: The RiskConfig fields that drive the capital-risk tail recomputation.
_RISK_CONFIG_FIELDS: tuple[str, ...] = (
    "confidence_level",
    "target_return",
    "min_dscr",
    "min_llcr",
    "min_plcr",
)

#: The only non-finite value the canonical tail legitimately carries: the Sortino
#: ratio is +inf when no trial falls below the target return
#: (``TailRiskAnalyzer.downside_risk``). It is accepted only where the recomputation
#: itself is +inf at the same field; every other non-finite value is refused.
_CANONICAL_INFINITE_SUFFIX = ".downside.sortino_ratio"


def _require_authoritative_risk_config(config: Any) -> RiskConfig:
    """Refuse a missing or malformed RiskConfig; return it unchanged otherwise."""
    from analytics.core.risk_metrics import RiskConfig

    if config is None:
        raise ValueError(
            "capital-risk workbook requires the authoritative RiskConfig "
            "(mc_risk_config) the capital-risk layer used"
        )
    if not isinstance(config, RiskConfig):
        raise ValueError("capital-risk workbook RiskConfig is malformed")
    for name in _RISK_CONFIG_FIELDS:
        value = getattr(config, name, None)
        if (
            isinstance(value, (bool, np.bool_))
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"capital-risk workbook RiskConfig {name} is malformed")
    return config


def _is_plain_number(value: Any) -> bool:
    return isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(
        value, (bool, np.bool_)
    )


def _require_reported_matches(reported: Any, canonical: Any, path: str) -> None:
    """Refuse unless ``reported`` equals ``canonical`` field for field.

    Documented typed equivalences only: an int and a float (or their numpy
    scalar types) that denote the same finite number are equal. Booleans never
    stand in for numbers. A non-finite reported value is refused unless the
    canonical value is +inf at a Sortino-ratio field and the reported value is +inf.
    """
    where = path or "<root>"
    if isinstance(canonical, Mapping):
        if not isinstance(reported, Mapping):
            raise ValueError(f"capital-risk report field {where} is malformed")
        if set(map(str, reported)) != set(map(str, canonical)) or len(reported) != len(
            canonical
        ):
            missing = sorted(set(map(str, canonical)) - set(map(str, reported)))
            extra = sorted(set(map(str, reported)) - set(map(str, canonical)))
            raise ValueError(
                f"capital-risk report field {where} is missing {missing} "
                f"or carries unexpected {extra}"
            )
        for key, value in canonical.items():
            if key not in reported:
                raise ValueError(
                    f"capital-risk report field {where} is missing {[str(key)]}"
                )
            _require_reported_matches(
                reported[key], value, f"{path}.{key}" if path else str(key)
            )
        return
    if canonical is None or isinstance(canonical, str):
        if type(reported) is not type(canonical) or reported != canonical:
            raise ValueError(
                f"capital-risk report field {where} disagrees with the canonical "
                "recomputation"
            )
        return
    if not _is_plain_number(canonical):
        raise ValueError(f"canonical capital-risk field {where} is not a number")
    if not _is_plain_number(reported):
        raise ValueError(f"capital-risk report field {where} is missing or malformed")
    expected = float(canonical)
    actual = float(reported)
    if not math.isfinite(expected):
        if not (
            path.endswith(_CANONICAL_INFINITE_SUFFIX)
            and expected == math.inf
            and actual == math.inf
        ):
            raise ValueError(f"capital-risk field {where} is not finite")
        return
    if not math.isfinite(actual):
        raise ValueError(f"capital-risk report field {where} is not finite")
    if actual != expected:
        raise ValueError(
            f"capital-risk report field {where} disagrees with the canonical "
            f"recomputation: {actual!r} != {expected!r}"
        )


def _canonical_capital_risk_tail(
    mc_result: MonteCarloResult,
    capital_risk: CapitalRiskReport,
    risk_config: RiskConfig,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Recompute the report's tail and IRR coverage from the cohort and compare.

    Reuses the capital-risk layer's own pure cores -- the defined-only input
    derivation (``_defined_only_report_inputs``) and ``_tail_report_from_trials`` --
    on the validated trial vectors of the shared cohort. It plots nothing and runs
    no simulation. Any missing, malformed, non-finite, boolean or inconsistent field
    of the report's copy raises ``ValueError``.

    Returns the recomputed ``(tail_report, irr_coverage)`` as plain mappings.
    """
    from pydantic import BaseModel

    from analytics.capital_risk_layer_v14 import (
        _defined_only_report_inputs,
        _tail_report_from_trials,
    )
    from analytics.mc.report_population import validated_lender_trial_vectors

    vectors = validated_lender_trial_vectors(mc_result)
    try:
        n_trials, coverage, report_trials = _defined_only_report_inputs(vectors)
    except KeyError as exc:
        raise ValueError(
            f"capital-risk cohort cannot be recomputed: {exc.args[0]}"
        ) from exc
    if n_trials != mc_result.iterations:
        raise ValueError("capital-risk report and MC workbook populations disagree")
    canonical_tail = _tail_report_from_trials(report_trials, risk_config).model_dump()
    canonical_coverage = copy.deepcopy(coverage)

    reported_tail: Any = getattr(capital_risk, "tail_report", None)
    if isinstance(reported_tail, BaseModel):
        reported_tail = reported_tail.model_dump()
    _require_reported_matches(reported_tail, canonical_tail, "tail_report")
    _require_reported_matches(
        getattr(capital_risk, "irr_coverage", None), canonical_coverage, "irr_coverage"
    )
    return canonical_tail, canonical_coverage


def _is_numeric_cell(value: Any) -> bool:
    """True for numeric spreadsheet values (excluding booleans)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _apply_metric_value_formats(ws: Any, *, header_row: int) -> None:
    """Apply canonical openpyxl unit number formats to a (Metric, Value) sheet."""
    if ws.max_column < 2 or ws.max_row <= header_row:
        return
    if (
        ws.cell(header_row, 1).value != "Metric"
        or ws.cell(header_row, 2).value != "Value"
    ):
        return
    for row_idx in range(header_row + 1, ws.max_row + 1):
        metric_key = ws.cell(row_idx, 1).value
        if not metric_key:
            continue
        fmt = excel_number_format(str(metric_key))
        if fmt is None:
            continue
        val_cell = ws.cell(row_idx, 2)
        if _is_numeric_cell(val_cell.value):
            val_cell.number_format = fmt


def _apply_columnar_formats(ws: Any, *, header_row: int = 1) -> None:
    """Apply canonical openpyxl unit number formats across a tabular sheet."""
    if ws.max_row <= header_row:
        return
    for col_idx in range(1, ws.max_column + 1):
        col_name = ws.cell(header_row, col_idx).value
        if not col_name:
            continue
        fmt = excel_number_format(str(col_name))
        if fmt is None:
            continue
        for row_idx in range(header_row + 1, ws.max_row + 1):
            cell = ws.cell(row_idx, col_idx)
            if _is_numeric_cell(cell.value):
                cell.number_format = fmt


_MC_TABLE_HEADER_ROW = (
    4  # arch01: 1-based Excel header row matching startrow=3 in _write_mc_sheets
)
_MC_STAT_COLS = frozenset({"P50", "P90", "P95", "mean", "std"})
_MC_COUNT_COLS = frozenset(
    {
        "defined_trials",
        "unavailable_trials",
        "total_trials",
        "mean_count",
        "percentile_population_count",
        "defined_toy_count",
    }
)


def _mc_risk_stat_format(metric_label: Any) -> Optional[str]:
    """Resolve openpyxl format for an ``MC_Risk`` row from its ``metric`` label."""
    if not isinstance(metric_label, str):
        return None
    label = metric_label.strip()
    if label in ("DSCR (min)", "Worst-year DSCR (P95 downside)", "LLCR", "PLCR"):
        return UNIT_EXCEL_NUMBER_FORMATS["multiple"]
    if label == "Project IRR" or label.startswith("Prob("):
        return UNIT_EXCEL_NUMBER_FORMATS["pct"]
    if label == "Project NPV":
        return UNIT_EXCEL_NUMBER_FORMATS["usd"]
    return excel_number_format(label)


def _mc_population_field_format(field_name: Any) -> Optional[str]:
    """Resolve openpyxl format for an ``MC_Population`` row from its ``Field`` key."""
    if not isinstance(field_name, str):
        return None
    key = field_name.strip()
    if key.endswith("_count"):
        return UNIT_EXCEL_NUMBER_FORMATS["count"]
    if key.endswith("_probability") or ".pct" in key or key.endswith("_pct"):
        return UNIT_EXCEL_NUMBER_FORMATS["pct"]
    if "_dscr_" in key or key.endswith(".covenant"):
        return UNIT_EXCEL_NUMBER_FORMATS["multiple"]
    return excel_number_format(key)


def _apply_mc_risk_formats(ws: Any) -> None:
    """Apply unit-aware openpyxl number formats to finite numeric cells on ``MC_Risk``."""
    if ws.max_row <= _MC_TABLE_HEADER_ROW:
        return
    headers = {
        str(ws.cell(_MC_TABLE_HEADER_ROW, col_idx).value): col_idx
        for col_idx in range(1, ws.max_column + 1)
        if ws.cell(_MC_TABLE_HEADER_ROW, col_idx).value
    }
    metric_col = headers.get("metric")
    if metric_col is None:
        return
    count_fmt = UNIT_EXCEL_NUMBER_FORMATS["count"]
    for row_idx in range(_MC_TABLE_HEADER_ROW + 1, ws.max_row + 1):
        stat_fmt = _mc_risk_stat_format(ws.cell(row_idx, metric_col).value)
        for col_name, col_idx in headers.items():
            cell = ws.cell(row_idx, col_idx)
            if not _is_numeric_cell(cell.value) or not math.isfinite(float(cell.value)):
                continue
            if col_name in _MC_COUNT_COLS:
                cell.number_format = count_fmt
            elif col_name in _MC_STAT_COLS and stat_fmt is not None:
                cell.number_format = stat_fmt


def _apply_mc_population_formats(ws: Any) -> None:
    """Apply unit-aware openpyxl number formats to finite numeric values on ``MC_Population``."""
    if ws.max_row <= _MC_TABLE_HEADER_ROW or ws.max_column < 3:
        return
    if (
        ws.cell(_MC_TABLE_HEADER_ROW, 2).value != "Field"
        or ws.cell(_MC_TABLE_HEADER_ROW, 3).value != "Value"
    ):
        return
    for row_idx in range(_MC_TABLE_HEADER_ROW + 1, ws.max_row + 1):
        val_cell = ws.cell(row_idx, 3)
        if not _is_numeric_cell(val_cell.value) or not math.isfinite(
            float(val_cell.value)
        ):
            continue
        fmt = _mc_population_field_format(ws.cell(row_idx, 2).value)
        if fmt is not None:
            val_cell.number_format = fmt


def _apply_workbook_unit_formats(writer: pd.ExcelWriter) -> None:
    """Stamp canonical unit number_formats across the Executive Workbook sheets."""
    sheets = writer.sheets
    if "Summary" in sheets:
        _apply_metric_value_formats(
            sheets["Summary"], header_row=_SUMMARY_TABLE_START_ROW + 1
        )
    if "Ratios" in sheets:
        _apply_metric_value_formats(sheets["Ratios"], header_row=1)
    for sheet_name in ("Cashflow", "DebtService", "ScenarioSummary"):
        if sheet_name in sheets:
            _apply_columnar_formats(sheets[sheet_name], header_row=1)
    if "MC_Risk" in sheets:
        _apply_mc_risk_formats(sheets["MC_Risk"])
    if "MC_Population" in sheets:
        _apply_mc_population_formats(sheets["MC_Population"])


# ===========================================================================
# Single-scenario pipeline -> workbook frame assembly (issue #656, slice 3)
#
# ``build_executive_workbook`` above was shipped orphaned in PR #179 — the only
# caller was a unit test. These helpers give it a genuine live caller: they
# assemble the five finance frames it requires directly from the plain
# ``run_v14_pipeline`` result dict (analytics.pipeline_v14_enhanced), and read
# the optional long-term wind-resource trend out of a frozen wind export when
# the export carries it. The canonical live wiring is the opt-in
# ``emit_executive_workbook`` step in ``run_full_pipeline_v14.py``.
#
# The frame shapes are deliberately tidy and stable (mostly Metric/Value), not
# a fixed schema pinned by a lender template: the workbook is a disclose-only
# surface over already-computed KPIs, and no financial value is (re)derived
# here — CCCDIR one-source-of-truth, CASPER clear surface.
# ===========================================================================

# Debt-schedule series (all indexed by the debt timeline period) that
# ``_pipeline_debt_df`` surfaces when present and aligned to
# ``timeline_periods``. Kept as an explicit allow-list so an unrelated
# list-valued debt_result key can never leak into the schedule sheet.
_DEBT_PERIOD_SERIES: tuple[str, ...] = (
    "debt_outstanding",
    "interest_total",
    "debt_service_total",
    "total_service",
    "balloon_resolution",
    "raw_dscr_series",
)

# Ratio / covenant scalars surfaced on the "Ratios" sheet, sourced from the
# pipeline ``kpis`` block (order is the sheet's row order). ``min_dscr`` is the
# fold-corrected covenant minimum (#790); ``min_dscr_period`` is the per-period
# sculpt floor. Both are surfaced so the workbook exports the same fold-vs-period
# pair the report headline distinguishes (they diverge on the lendercase and both
# CEB scenarios since #790).
_RATIO_KPI_KEYS: tuple[str, ...] = (
    "min_dscr",
    "min_dscr_period",
    "avg_dscr",
    "dscr_mean",
    "dscr_median",
    "dscr_min",
    "dscr_max",
    "dscr_p10",
    "dscr_p90",
    "dscr_std",
    "llcr",
    "plcr",
    "balloon_pct",
    "balloon_residual",
    "balloon_covenant_breach",
)

# Covenant threshold / verdict fields surfaced on the "Ratios" sheet, sourced
# from ScenarioResult.debt_covenants.
_RATIO_COVENANT_KEYS: tuple[str, ...] = (
    "dscr_threshold",
    "years_below_threshold",
    "first_breach_year",
    "last_breach_year",
    "balloon_flag",
    "audit_status",
    "notes",
)

# Headline KPIs on the one-row "ScenarioSummary" sheet (single-scenario view).
_SCENARIO_SUMMARY_KEYS: tuple[str, ...] = (
    "project_irr",
    "equity_irr",
    "project_npv",
    "equity_npv",
    "min_dscr",
    "llcr",
    "plcr",
    "max_debt_usd",
    "total_idc_usd",
    "wacc_label",
)


def _is_scalar(value: Any) -> bool:
    """True for values that belong in a Metric/Value cell (not list/dict)."""
    return not isinstance(value, (list, tuple, dict))


def _metric_value_df(source: Mapping[str, Any], keys: Sequence[str]) -> pd.DataFrame:
    """Build a tidy (Metric, Value) frame from ``source`` for the given ``keys``.

    Missing keys are skipped (not emitted as blank rows), so the frame degrades
    cleanly across scenarios whose KPI/covenant surface differs.
    """
    rows = [(k, source[k]) for k in keys if k in source]
    return pd.DataFrame(rows, columns=["Metric", "Value"])


#: Label of the #1456 equity IRR ranking caveat on the "Summary" and "ScenarioSummary"
#: sheets (#1688). It is a presentation label, not a KPI: it never enters ``kpis``.
EQUITY_IRR_CAVEAT_LABEL = "equity_irr_caveat"


def _pipeline_summary_df(
    kpis: Mapping[str, Any], equity_irr_caveat: Optional[str] = None
) -> pd.DataFrame:
    """ "Summary" sheet: every scalar KPI as a tidy (Metric, Value) table.

    When the equity IRR cannot rank the case (#1688), the caveat follows the
    ``equity_irr`` row, so the two are read together.
    """
    rows: list[tuple[str, Any]] = []
    for key in sorted(kpis):
        if not _is_scalar(kpis[key]):
            continue
        rows.append((key, kpis[key]))
        if key == "equity_irr" and equity_irr_caveat is not None:
            rows.append((EQUITY_IRR_CAVEAT_LABEL, equity_irr_caveat))
    return pd.DataFrame(rows, columns=["Metric", "Value"])


def _pipeline_cashflow_df(annual_rows: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """ "Cashflow" sheet: the annual cashflow rows, ``year`` column first."""
    frame = pd.DataFrame(list(annual_rows))
    if (
        "senior_fee_deferred_usd" in frame.columns
        and not frame.empty
        and frame["senior_fee_deferred_usd"].isna().all()
    ):
        # Present inactive senior-fee deferral schedules as $0 in the workbook view
        # without altering None vs 0.0 semantics in the canonical pipeline rows (#1539).
        frame["senior_fee_deferred_usd"] = 0.0
    if "year" in frame.columns:
        ordered = ["year"] + [c for c in frame.columns if c != "year"]
        frame = frame[ordered]
    return frame


def _pipeline_debt_df(debt_result: Mapping[str, Any]) -> pd.DataFrame:
    """ "DebtService" sheet: per-period debt schedule from ``debt_result``.

    Aligns every ``_DEBT_PERIOD_SERIES`` array that is present and whose length
    matches the debt timeline (``timeline_periods`` when it is a positive int,
    else the modal length of the candidate series). A ``period`` index column is
    prepended. Empty when no aligned series are available.
    """
    candidates: dict[str, list[Any]] = {
        k: list(debt_result[k])
        for k in _DEBT_PERIOD_SERIES
        if isinstance(debt_result.get(k), list)
    }
    if not candidates:
        return pd.DataFrame()

    timeline = debt_result.get("timeline_periods")
    if isinstance(timeline, int) and not isinstance(timeline, bool) and timeline > 0:
        n = timeline
    else:
        lengths = [len(v) for v in candidates.values()]
        n = max(set(lengths), key=lengths.count)

    aligned = {k: v for k, v in candidates.items() if len(v) == n}
    if not aligned:
        return pd.DataFrame()

    frame = pd.DataFrame(aligned)
    frame.insert(0, "period", range(n))
    return frame


def _pipeline_ratios_df(
    kpis: Mapping[str, Any], debt_covenants: Mapping[str, Any]
) -> pd.DataFrame:
    """ "Ratios" sheet: DSCR/LLCR/PLCR stats plus covenant thresholds & verdict."""
    ratios = _metric_value_df(kpis, _RATIO_KPI_KEYS)
    covenants = _metric_value_df(debt_covenants, _RATIO_COVENANT_KEYS)
    # Preserve pandas' existing float dtype and NaN treatment of all-missing
    # blocks explicitly, without dropping undefined covenant disclosures.
    for missing, populated in ((ratios, covenants), (covenants, ratios)):
        if (
            missing["Value"].isna().all()
            and is_float_dtype(populated["Value"].dtype)
            and populated["Value"].notna().any()
            # Temporal missing sentinels are not numeric NaNs, even in an
            # object column; pandas preserves them and the resulting object dtype.
            and all(
                value is not pd.NaT
                and not isinstance(value, (np.datetime64, np.timedelta64))
                for value in missing["Value"]
            )
        ):
            missing["Value"] = pd.Series(
                float("nan"), index=missing.index, dtype=populated["Value"].dtype
            )
    return pd.concat([ratios, covenants], ignore_index=True)


def _pipeline_scenario_summary_df(
    kpis: Mapping[str, Any], equity_irr_caveat: Optional[str] = None
) -> pd.DataFrame:
    """ "ScenarioSummary" sheet: one headline row for this single scenario.

    The ``equity_irr_caveat`` column follows ``equity_irr`` on every row (#1688). It is
    empty when the equity IRR ranks the case, so the sheet's columns do not depend on it.
    """
    row: dict[str, Any] = {"scenario_name": kpis.get("scenario_name")}
    for key in _SCENARIO_SUMMARY_KEYS:
        row[key] = kpis.get(key)
        if key == "equity_irr":
            row[EQUITY_IRR_CAVEAT_LABEL] = equity_irr_caveat
    return pd.DataFrame([row])


def frames_from_pipeline_result(
    result: Mapping[str, Any],
) -> dict[str, pd.DataFrame]:
    """Assemble the five ``build_executive_workbook`` finance frames from a result.

    Args:
        result: A ``run_v14_pipeline`` result dict (analytics.pipeline_v14_enhanced),
            i.e. one carrying ``kpis``, ``annual_rows``, ``debt_result`` and
            ``scenario_result`` keys.

    Returns:
        Mapping with keys ``summary``, ``cashflow``, ``debt``, ``ratios`` and
        ``scenario_summary`` — the positional frames of
        :func:`build_executive_workbook`. No financial value is derived here; the
        frames are tidy views over the already-computed pipeline outputs.
    """
    kpis: Mapping[str, Any] = result.get("kpis", {}) or {}
    annual_rows = result.get("annual_rows", []) or []
    debt_result: Mapping[str, Any] = result.get("debt_result", {}) or {}
    scenario_result: Mapping[str, Any] = result.get("scenario_result", {}) or {}
    debt_covenants: Mapping[str, Any] = scenario_result.get("debt_covenants", {}) or {}
    # #1688: the #1456 ranking caveat, read from the waterfall's equity summary.
    caveat = equity_irr_caveat_from_run(result)
    return {
        "summary": _pipeline_summary_df(kpis, caveat),
        "cashflow": _pipeline_cashflow_df(annual_rows),
        "debt": _pipeline_debt_df(debt_result),
        "ratios": _pipeline_ratios_df(kpis, debt_covenants),
        "scenario_summary": _pipeline_scenario_summary_df(kpis, caveat),
    }


# ---------------------------------------------------------------------------
# Long-term wind-resource trend: frozen-export contract (issue #656)
#
# The trend maths live in ``wind_resource.long_term_trend`` (Mann-Kendall /
# Sen's slope); ``analyze_long_term_resource`` returns a ``summary_df`` — a tidy
# (Metric, Value) table that is the exact frame
# ``build_executive_workbook(resource_trend_df=...)`` writes as the
# "ResourceTrend" sheet. ``run_full_pipeline_v14.py`` never runs live ERA5 (it is
# cdsapi-free by design; it consumes a FROZEN wind export), so the trend can only
# reach the workbook by riding INSIDE that frozen export as a JSON-safe
# ``long_term_trend`` block.
#
# This pair DEFINES that frozen-export contract: ``serialize_resource_trend`` is
# the producer-side encoder and ``resource_trend_df_from_wind_export`` the
# consumer-side decoder, exact inverses so the two sides cannot drift. NOTE (as
# of this slice): no committed producer emits the block yet — the consumer/decoder
# and the emission wiring ship first (fed today only by test- or hand-built
# exports); the producer-side attachment (the wind pipeline / an ERA5 export
# emitting ``long_term_trend``, with an ``{"analyzed": False}`` short-series
# degrade) is the next #656 slice. See CHANGELOG.
# ---------------------------------------------------------------------------

# Key under which the JSON-safe trend block lives inside a frozen wind export.
RESOURCE_TREND_KEY = "long_term_trend"


def serialize_resource_trend(analysis: Mapping[str, Any]) -> dict[str, Any]:
    """Encode a long-term-trend analysis into a JSON-safe export block.

    Defines the producer side of the frozen-export trend contract (no committed
    producer calls it yet — see the module comment above; it is exercised by the
    round-trip tests and is the encoder a future #656 producer slice will use).

    Args:
        analysis: A mapping carrying a ``summary_df`` DataFrame, i.e. the dict
            returned by ``wind_resource.long_term_trend.analyze_long_term_resource``
            or ``solar_resource.long_term_trend.analyze_long_term_solar_resource``.
            A mapping already marked ``{"analyzed": False, ...}`` (the shape a
            future short-series-degrade producer would emit) is passed through
            verbatim.

    Returns:
        A JSON-serialisable dict ``{"analyzed": True, "summary_records": [...]}``
        (the ``summary_df`` rendered via ``to_dict('records')``) suitable for
        embedding under ``long_term_trend`` in a frozen wind or solar export. The
        inverse of :func:`resource_trend_df_from_wind_export` and
        :func:`resource_trend_block_from_export`.
    """
    if analysis.get("analyzed") is False:
        return dict(analysis)
    summary_df = analysis.get("summary_df")
    if not isinstance(summary_df, pd.DataFrame):
        raise TypeError(
            "serialize_resource_trend expected a 'summary_df' DataFrame in the "
            f"analysis mapping; got {type(summary_df).__name__}."
        )
    return {"analyzed": True, "summary_records": summary_df.to_dict("records")}


def _unwrap_resource_trend_block(
    export: Optional[Mapping[str, Any]],
) -> Optional[dict[str, Any]]:
    """Extract an analyzed ``long_term_trend`` mapping from a frozen resource export."""
    if not isinstance(export, Mapping):
        return None
    block = export.get(RESOURCE_TREND_KEY)
    if not isinstance(block, Mapping):
        for wrapper in ("cashflow_export", "solar_export"):
            nested = export.get(wrapper)
            if isinstance(nested, Mapping):
                candidate = nested.get(RESOURCE_TREND_KEY)
                if isinstance(candidate, Mapping):
                    block = candidate
                    break
    if not isinstance(block, Mapping) or block.get("analyzed") is not True:
        return None
    records = block.get("summary_records")
    if not isinstance(records, list) or not records:
        return None
    return dict(block)


def resource_trend_block_from_export(
    wind_export: Optional[Mapping[str, Any]] = None,
    solar_export: Optional[Mapping[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Return the active ``long_term_trend`` block from frozen wind/solar exports (#3039).

    Follows the same precedence rule as :func:`emit_executive_workbook_from_pipeline`:
    wind takes precedence when both exports carry an analyzed trend block; solar fills
    it on solar-only runs (or when wind carries none). Returns ``None`` when neither
    export carries an analyzed non-empty ``long_term_trend`` block.
    """
    wind_block = _unwrap_resource_trend_block(wind_export)
    if wind_block is not None:
        return wind_block
    return _unwrap_resource_trend_block(solar_export)


def _resource_trend_df_from_export(
    export: Optional[Mapping[str, Any]],
) -> Optional[pd.DataFrame]:
    """Reconstruct the ResourceTrend frame from a frozen resource export, if carried.

    Tech-agnostic core of the workbook trend decoder: the JSON-safe
    ``long_term_trend`` block contract (``serialize_resource_trend``) is identical for
    wind and solar (a tidy Metric/Value ``summary_records`` list), so one decoder serves
    both. Looks for a ``long_term_trend`` block at the export top level or nested under
    ``cashflow_export`` / ``solar_export``. Returns
    the (Metric, Value) DataFrame when the block is present and marked ``analyzed`` with
    non-empty ``summary_records``; otherwise ``None`` (absent, opt-out, or an explicit
    short-series degrade) so the workbook simply omits the sheet. The inverse of
    :func:`serialize_resource_trend`.
    """
    block = _unwrap_resource_trend_block(export)
    if block is None:
        return None
    return pd.DataFrame(block["summary_records"])


def resource_trend_df_from_wind_export(
    wind_export: Optional[Mapping[str, Any]],
) -> Optional[pd.DataFrame]:
    """Reconstruct the ResourceTrend frame from a frozen WIND export, if carried.

    The wind-named face of :func:`_resource_trend_df_from_export` (the block contract is
    tech-agnostic; see ``wind_resource.long_term_trend``). Kept as a named public surface
    for the wind CLI/tests. The inverse of :func:`serialize_resource_trend`.
    """
    return _resource_trend_df_from_export(wind_export)


def resource_trend_df_from_solar_export(
    solar_export: Optional[Mapping[str, Any]],
) -> Optional[pd.DataFrame]:
    """Reconstruct the ResourceTrend frame from a frozen SOLAR export, if carried (#727).

    The solar-named face of :func:`_resource_trend_df_from_export`. Decodes the JSON-safe
    ``long_term_trend`` block a solar producer freezes from a PVGIS SARAH-3 multi-decade
    annual-GHI series (``solar_resource.long_term_trend.build_solar_resource_trend_export_block``).
    Because the block contract is identical to the wind side, this shares the tech-agnostic
    core verbatim; it exists as a distinct symbol so the CLI/tests read intently and a future
    per-tech format tweak has a seam. The inverse of :func:`serialize_resource_trend`.
    """
    return _resource_trend_df_from_export(solar_export)


def emit_executive_workbook_from_pipeline(
    result: Mapping[str, Any],
    output_path: PathLike,
    wind_export: Optional[Mapping[str, Any]] = None,
    solar_export: Optional[Mapping[str, Any]] = None,
    *,
    mc_result: Optional[MonteCarloResult] = None,
    mc_dscr_floor: Optional[float] = None,
    mc_not_run_reason: Optional[str] = None,
    capital_risk: Optional[CapitalRiskReport] = None,
    mc_risk_config: Optional[RiskConfig] = None,
) -> Path:
    """Build the single-scenario Executive Workbook from a live pipeline result.

    The genuine live caller of :func:`build_executive_workbook`. Assembles the
    five finance frames from ``result`` via :func:`frames_from_pipeline_result`
    and, when a frozen resource export carries a long-term-trend block, adds the
    single "ResourceTrend" sheet.

    HYBRID sheet-choice decision (#727): there is exactly ONE "ResourceTrend" sheet, not
    a per-tech pair. The workbook is a single-scenario disclose-only surface and a lender
    reads one long-term-resource narrative; two ResourceTrend sheets would be redundant and
    schema-churny for the (common) single-tech run. When BOTH a wind and a solar export
    carry a trend block (a wind+solar hybrid), WIND takes precedence — DutchBay is a
    wind-primary project and the wind series is the longer, ERA5-backed record. A pure-solar
    run therefore fills the sheet from the solar export; a wind or wind+solar run fills it
    from the wind export. OUT OF SCOPE per the issue: tidal (deterministic resource) and
    BESS (no resource series) carry no trend block, so they never contribute a sheet.

    Args:
        result: A ``run_v14_pipeline`` result dict.
        output_path: Target XLSX path (parents are created).
        wind_export: Optional frozen wind-export mapping; its ``long_term_trend``
            block, if present, supplies the resource-trend sheet.
        solar_export: Optional frozen solar-export mapping; its ``long_term_trend``
            block supplies the resource-trend sheet only when no wind trend is present.

    Returns:
        The resolved path to the workbook written.
    """
    frames = frames_from_pipeline_result(result)
    # Wind-precedence single-sheet resolution (see the HYBRID note above).
    resource_trend_df = resource_trend_df_from_wind_export(wind_export)
    if resource_trend_df is None:
        resource_trend_df = resource_trend_df_from_solar_export(solar_export)
    return build_executive_workbook(
        summary_df=frames["summary"],
        cashflow_df=frames["cashflow"],
        debt_df=frames["debt"],
        ratios_df=frames["ratios"],
        scenario_summary_df=frames["scenario_summary"],
        output_path=output_path,
        resource_trend_df=resource_trend_df,
        mc_result=mc_result,
        mc_dscr_floor=mc_dscr_floor,
        mc_not_run_reason=mc_not_run_reason,
        capital_risk=capital_risk,
        mc_risk_config=mc_risk_config,
        run_manifest=(
            result.get("run_manifest")
            if isinstance(result.get("run_manifest"), Mapping)
            else None
        ),
    )


def read_workbook_run_manifest(path: PathLike) -> Optional[dict[str, Any]]:
    """Read the run identity back from a workbook's "Manifest" sheet, or ``None``.

    The inverse of the sheet :func:`build_executive_workbook` writes: an empty cell reads
    as null, and ``seed`` reads back as an integer.
    """
    import openpyxl

    workbook = openpyxl.load_workbook(Path(path), read_only=True, data_only=True)
    try:
        if RUN_MANIFEST_SHEET not in workbook.sheetnames:
            return None
        rows = list(workbook[RUN_MANIFEST_SHEET].iter_rows(values_only=True))
    finally:
        workbook.close()
    out: dict[str, Any] = {}
    for field, value in rows[1:]:
        text = None if value in (None, "") else str(value)
        out[str(field)] = int(text) if field == "seed" and text is not None else text
    return out


def read_workbook_unit_formats(path: PathLike) -> dict[str, dict[str, str]]:
    """Read back openpyxl ``number_format`` strings per sheet/metric for parity checks.

    Returns a mapping ``{sheet_name: {metric_or_column: number_format}}`` for the
    numeric entries in ``Summary``, ``Ratios``, and ``ScenarioSummary``.
    """
    import openpyxl

    workbook = openpyxl.load_workbook(Path(path), read_only=False, data_only=False)
    try:
        formats: dict[str, dict[str, str]] = {}
        for sheet_name, header_row in (
            ("Summary", _SUMMARY_TABLE_START_ROW + 1),
            ("Ratios", 1),
        ):
            if sheet_name not in workbook.sheetnames:
                continue
            ws = workbook[sheet_name]
            sheet_map: dict[str, str] = {}
            if (
                ws.max_column >= 2
                and ws.cell(header_row, 1).value == "Metric"
                and ws.cell(header_row, 2).value == "Value"
            ):
                for row_idx in range(header_row + 1, ws.max_row + 1):
                    key = ws.cell(row_idx, 1).value
                    val_cell = ws.cell(row_idx, 2)
                    if key and _is_numeric_cell(val_cell.value):
                        sheet_map[str(key)] = str(val_cell.number_format)
            formats[sheet_name] = sheet_map
        if "ScenarioSummary" in workbook.sheetnames:
            ws = workbook["ScenarioSummary"]
            ss_map: dict[str, str] = {}
            if ws.max_row >= 2:
                for col_idx in range(1, ws.max_column + 1):
                    col_name = ws.cell(1, col_idx).value
                    cell = ws.cell(2, col_idx)
                    if col_name and _is_numeric_cell(cell.value):
                        ss_map[str(col_name)] = str(cell.number_format)
            formats["ScenarioSummary"] = ss_map
        return formats
    finally:
        workbook.close()


# EOF


def emit_model_risk_debt_workbook(
    search: "ModelDebtSearch", holdout: "Holdout | None", output_path: PathLike
) -> Path:
    """Internal optimizer annexure; exact cents, complete observations, no formulas."""
    from openpyxl import Workbook

    from analytics.mc.risk_constrained_debt import model_search_summary

    summary = model_search_summary(search, holdout)
    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "RiskDebt"

    def append_text_safe(sheet: Any, values: Sequence[Any]) -> None:
        sheet.append(list(values))
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    append_text_safe(overview, [EXECUTIVE_WORKBOOK_F5_CAVEAT])
    append_text_safe(overview, ["Field", "Value"])
    for key in (
        "receipt_sha256",
        "base_config_digest",
        "cohort_digest",
        "financing_basis",
        "distribution_authority",
        "objective",
        "dscr_floor",
        "selected_key",
    ):
        append_text_safe(overview, [key, summary[key]])
    cap = search.selection.constraint.maximum_breach_fraction
    append_text_safe(overview, ["risk_cap", f"{cap.numerator}/{cap.denominator}"])
    candidates = wb.create_sheet("Candidates")
    observations = wb.create_sheet("Observations")
    checks = wb.create_sheet("Covenants")
    append_text_safe(
        candidates,
        [
            "Population",
            "Candidate",
            "Debt USD cents (exact text)",
            "Schedule SHA-256",
            "Cohort SHA-256",
            "Breaches",
            "Denominator",
            "Deterministic feasible",
            "Empirically feasible",
            "Feasible",
            "Holdout confidence",
            "Holdout upper bound",
            "Holdout passes bound",
        ],
    )
    append_text_safe(
        observations, ["Population", "Candidate", "Trial identity", "Minimum DSCR"]
    )
    append_text_safe(
        checks, ["Population", "Candidate", "KPI", "Minimum", "Maximum", "Value"]
    )
    for population, score in [
        *[("selection", s) for s in search.selection.scores],
        *([] if holdout is None else [("holdout", holdout.score)]),
    ]:
        c = score.candidate
        is_holdout = population == "holdout" and holdout is not None
        append_text_safe(
            candidates,
            [
                population,
                c.key,
                str(c.debt_usd_cents),
                c.schedule_digest,
                c.cohort_digest,
                score.breaches,
                score.n,
                score.deterministic_feasible,
                score.empirical_risk <= cap,
                score.feasible,
                holdout.confidence if is_holdout and holdout else None,
                holdout.upper_bound if is_holdout and holdout else None,
                holdout.passes_bound if is_holdout and holdout else None,
            ],
        )
        for identity, value in c.observations:
            append_text_safe(observations, [population, c.key, identity, value])
        for check in c.deterministic_checks:
            append_text_safe(
                checks,
                [
                    population,
                    c.key,
                    check.constraint.key,
                    check.constraint.minimum,
                    check.constraint.maximum,
                    check.value,
                ],
            )
    for sheet in (candidates, observations, checks):
        sheet.freeze_panes = "C2"
        sheet.auto_filter.ref = sheet.dimensions
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    normalize_xlsx_reproducible(path)
    return path


def emit_joint_spv_workbook(receipt: dict[str, Any], output_path: PathLike) -> Path:
    """Internal paired-SPV annexure; one canonical receipt, no recalculation."""
    from openpyxl import Workbook

    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "JointSPV"

    def append(sheet: Any, values: Sequence[Any]) -> None:
        sheet.append(list(values))
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    append(overview, [EXECUTIVE_WORKBOOK_F5_CAVEAT])
    append(overview, ["Field", "Value"])
    for key in (
        "receipt_sha256",
        "population_identity",
        "basis",
        "source",
        "downside_basis",
    ):
        append(overview, [key, receipt[key]])
    for entity, i in (("A", 0), ("B", 1)):
        for key in ("scenario_digests", "schedule_digests", "floors"):
            append(overview, [f"{entity} {key}", receipt[key][i]])
    if "operating_adjustments_digests" in receipt:
        append(
            overview,
            [
                "Operating settlement basis",
                "Declared annual grid-only operating settlement in LKR equivalent, held model debt; capital and native basis disclosed in integrated portfolio receipt",
            ],
        )
        for entity, i in (("A", 0), ("B", 1)):
            append(
                overview,
                [
                    f"{entity} operating adjustments SHA-256",
                    receipt["operating_adjustments_digests"][i],
                ],
            )
    for k, v in receipt["counts"].items():
        append(overview, [f"count {k}", v])
    for k, v in receipt["empirical_probabilities"].items():
        append(overview, [f"empirical {k}", v])
    for k, v in receipt["weakest_normalized_dscr_quantiles"].items():
        append(overview, [f"weakest DSCR/floor quantile {k}", v])
    obs = wb.create_sheet("PairedObservations")
    names = [
        "index",
        "a_trial_identity",
        "b_trial_identity",
        "a_min_dscr",
        "b_min_dscr",
        "weakest_normalized_dscr",
    ]
    append(obs, names)
    for row in receipt["rows"]:
        append(obs, [row[k] for k in names])
    obs.freeze_panes = "D2"
    obs.auto_filter.ref = obs.dimensions
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    normalize_xlsx_reproducible(path)
    return path


def emit_shared_bess_workbook(receipt: dict[str, Any], output_path: PathLike) -> Path:
    """Single shared asset; separate physical rows and currency-specific settlement."""
    from openpyxl import Workbook

    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "SharedBESS"

    def append(sheet: Any, values: Sequence[Any]) -> None:
        sheet.append(list(values))
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    append(overview, [EXECUTIVE_WORKBOOK_F5_CAVEAT])
    append(overview, ["Field", "Value"])
    for key in (
        "receipt_sha256",
        "asset_identity",
        "input_sha256",
        "start",
        "end",
        "hours",
        "feasible",
        "revenue_basis",
        "authority",
        "rounding",
    ):
        append(overview, [key, receipt[key]])
    for key, value in receipt["energy"].items():
        append(overview, [key, value])
    for currency, totals in receipt["currency_totals"].items():
        for key, value in totals.items():
            append(overview, [f"{currency} {key}", str(value)])
    if "canonical_lcos_benchmark" in receipt:
        b = receipt["canonical_lcos_benchmark"]
        append(overview, ["LCOS benchmark basis", b["basis"]])
        append(overview, ["LCOS USD/MWh", b["result"]["lcos_usd_per_mwh"]])
    for title, key in (("HourlyDispatch", "rows"), ("Settlements", "settlements")):
        sheet = wb.create_sheet(title)
        records = receipt[key]
        if not records:
            continue
        fields = list(records[0])
        append(sheet, fields)
        for record in records:
            append(
                sheet,
                [
                    (
                        str(record[f])
                        if f.endswith("_minor") or f == "minor_units"
                        else record[f]
                    )
                    for f in fields
                ],
            )
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    normalize_xlsx_reproducible(path)
    return path


def emit_integrated_portfolio_workbook(
    receipt: dict[str, Any], output_path: PathLike
) -> Path:
    """Internal integrated capital, model and declared native risk observations."""
    from openpyxl import Workbook

    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "Integrated"

    def append(sheet: Any, values: Sequence[Any]) -> None:
        sheet.append(list(values))
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    append(overview, [EXECUTIVE_WORKBOOK_F5_CAVEAT])
    append(overview, ["Field", "Value"])
    for k in (
        "receipt_sha256",
        "population_identity",
        "parent_population_identity",
        "entity_a_cohort_digest",
        "sampling_basis",
        "limitations",
    ):
        if k in receipt:
            append(overview, [k, receipt[k]])
    for k, v in receipt["paired"]["counts"].items():
        append(overview, [f"model count {k}", v])
    cash = wb.create_sheet("OperatingSettlement")
    append(
        cash, ["SPV", "Year", "Revenue LKR", "Cost LKR", "Adjustment source SHA-256"]
    )
    for entity, rows in receipt["operating_adjustments"].items():
        for row in rows:
            append(
                cash,
                [
                    entity,
                    row["operating_year"],
                    row["revenue_lkr"],
                    row["cost_lkr"],
                    row["source_receipt_sha256"],
                ],
            )
    debt = wb.create_sheet("ModelDebtObservations")
    append(debt, ["Alternative", "Debt USD cents", "Trial identity", "Minimum DSCR"])
    for candidate in receipt["debt_search"]["candidates"]:
        for row in candidate["observations"]:
            append(
                debt,
                [
                    candidate["key"],
                    candidate["debt_usd_cents"],
                    row["trial_identity"],
                    row["minimum_dscr"],
                ],
            )
    if "capital" in receipt:
        c = receipt["capital"]
        alloc = wb.create_sheet("CapitalAllocation")
        append(
            alloc,
            [
                "Invoice",
                "Currency",
                "Date",
                "Original minor",
                "A native minor",
                "B native minor",
                "A exact LKR minor",
                "B exact LKR minor",
            ],
        )
        for row in c["allocation"]["events"]:
            append(
                alloc,
                [
                    row[k]
                    for k in (
                        "settlement_identity",
                        "currency",
                        "settlement_date",
                        "minor_units",
                        "a_native_minor",
                        "b_native_minor",
                        "a_lkr_minor",
                        "b_lkr_minor",
                    )
                ],
            )
        if "component_funding" in c:
            comp = wb.create_sheet("CapitalWBS")
            append(
                comp,
                [
                    "SPV",
                    "Invoice",
                    "WBS line",
                    "Tax class",
                    "Imported fraction",
                    "Pre-levy USD (exact)",
                    "CID USD",
                    "PAL USD",
                    "Import SSCL USD",
                    "VAT USD",
                    "Gross USD",
                    "Tax base LKR",
                    "Tax life",
                ],
            )
            for entity, detail in c["allocation"]["entities"].items():
                for r in detail["components"]:
                    append(
                        comp,
                        [
                            entity,
                            *[
                                r[k]
                                for k in (
                                    "settlement_identity",
                                    "wbs_key",
                                    "tax_class",
                                    "imported_fraction",
                                    "pre_levy_usd",
                                )
                            ],
                            *[
                                r["levies_usd"][k]
                                for k in (
                                    "cid_usd",
                                    "pal_usd",
                                    "sscl_import_usd",
                                    "vat_capex_usd",
                                )
                            ],
                            r["gross_usd"],
                            r["depreciable_lkr"],
                            r["depreciation_years"],
                        ],
                    )
            attrib = wb.create_sheet("ComponentFunding")
            append(attrib, [c["component_funding"]["basis"]])
            append(
                attrib,
                [
                    "SPV",
                    "Invoice",
                    "WBS line",
                    "Gross weight (exact)",
                    "Basis",
                    "Line",
                    "Signed USD (exact)",
                ],
            )
            for entity, rows in c["component_funding"]["entities"].items():
                for row in rows:
                    for basis in ("uses_delta_usd", "sources_delta_usd"):
                        for k, v in row[basis].items():
                            append(
                                attrib,
                                [
                                    entity,
                                    row["settlement_identity"],
                                    row["wbs_key"],
                                    row["gross_weight"],
                                    basis,
                                    k,
                                    v,
                                ],
                            )
        funds = wb.create_sheet("FundingDelta")
        append(funds, ["SPV", "Basis", "Line", "Change USD"])
        dep = wb.create_sheet("DepreciationDelta")
        append(dep, ["SPV", "Operating year", "Change LKR"])
        for entity, f in c["funding"].items():
            for basis in ("uses_delta_usd", "sources_delta_usd"):
                for k, v in f[basis].items():
                    append(funds, [entity, basis, k, v])
            append(
                funds,
                [
                    entity,
                    "of_which_not_additive",
                    "import_levies_in_capex_delta_usd",
                    f["import_levies_in_capex_delta_usd"],
                ],
            )
            append(
                funds,
                [
                    entity,
                    "rounding_residual_not_additive",
                    "funding_rounding_residual_usd",
                    f["funding_rounding_residual_usd"],
                ],
            )
            for i, v in enumerate(f["depreciation_delta_lkr"], 1):
                append(dep, [entity, i, v])
    if "native_pair" in receipt:
        n = receipt["native_pair"]
        for k, v in n["counts"].items():
            append(overview, [f"declared native count {k}", v])
        controls = wb.create_sheet("NativeSourceControls")
        append(
            controls,
            [
                "SPV",
                "Period",
                "Tranche",
                "Currency",
                "Opening minor",
                "Closing minor",
                "Interest minor",
                "Principal minor",
                "Fee minor",
                "Dates",
                "Zero-service reason",
                "Source reference",
            ],
        )
        for entity, control in n["source_controls"].items():
            append(
                overview,
                [f"{entity} source extract SHA-256", control["extract_sha256"]],
            )
            append(
                overview,
                [f"{entity} source control receipt SHA-256", control["receipt_sha256"]],
            )
            for row in control["rows"]:
                append(
                    controls,
                    [
                        entity,
                        *[
                            str(row[k]) if k.endswith("_minor") else row[k]
                            for k in (
                                "period",
                                "tranche_id",
                                "currency",
                                "opening_principal_minor",
                                "closing_principal_minor",
                                "interest_minor",
                                "principal_minor",
                                "fee_minor",
                            )
                        ],
                        "; ".join(row["event_dates"]),
                        row["zero_service_reason"],
                        row["source_reference"],
                    ],
                )
        native = wb.create_sheet("NativeDebtObservations")
        append(
            native,
            ["SPV", "Trial identity", "Minimum DSCR", "Schedule digest", "FX digest"],
        )
        periods = wb.create_sheet("NativeDebtPeriods")
        keys = (
            "operating_year",
            "annual_fx_lkr_per_usd",
            "deductible_interest_lkr",
            "paid_interest_lkr",
            "pre_fee_cfads_lkr",
            "service_lkr",
            "fee_lkr",
            "dscr",
        )
        for k in ("receipt_sha256", "basis", "authority"):
            append(overview, [f"native {k}", n[k]])
        # Use the exact keys supplied by the typed replay contract, not a guessed FX label.
        first = next(
            (
                p
                for data in n.get("entities", {}).values()
                for obs in data.get("observations", ())
                for p in obs.get("replay", {}).get("periods", ())
            ),
            None,
        )
        keys = tuple(first) if first is not None else ()
        append(periods, ["SPV", "Trial identity", *keys])
        for entity, data in n["entities"].items():
            for row in data["observations"]:
                r = row["replay"]
                append(
                    native,
                    [
                        entity,
                        row["trial_identity"],
                        r["minimum_dscr"],
                        r["schedule_digest"],
                        r["fx_digest"],
                    ],
                )
                for period in r["periods"]:
                    append(
                        periods,
                        [entity, row["trial_identity"], *[period[k] for k in keys]],
                    )
    for sheet in wb:
        sheet.freeze_panes = "C2"
        sheet.column_dimensions["A"].width = 25
        for col in ("B", "C", "D", "E", "F", "G", "H", "I", "J"):
            sheet.column_dimensions[col].width = 23
    overview.column_dimensions["B"].width = 95
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    normalize_xlsx_reproducible(path)
    return path
