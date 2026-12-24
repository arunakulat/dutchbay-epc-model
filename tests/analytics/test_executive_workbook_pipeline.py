"""Live-caller wiring for the single-scenario Executive Workbook (#656, slice 3).

``analytics.executive_workbook.build_executive_workbook`` shipped orphaned in
PR #179 — its only caller was a unit test. This module pins the wiring that gives
it a genuine live caller:

* ``frames_from_pipeline_result`` assembles the five finance sheets from a plain
  ``run_v14_pipeline`` result (shape pinned against a REAL pipeline run so it
  cannot silently drift);
* ``serialize_resource_trend`` / ``resource_trend_df_from_wind_export`` are exact
  inverses, so a long-term-trend block round-trips through a frozen wind export
  and reaches the "ResourceTrend" sheet unchanged — sourced from the REAL
  ``wind_resource.long_term_trend.analyze_long_term_resource`` output, never a
  fabricated table;
* ``emit_executive_workbook_from_pipeline`` writes all five sheets, adding
  "ResourceTrend" only when the export carries the trend;
* the opt-in ``run_full_pipeline_v14.py`` step writes the workbook when
  ``emit_executive_workbook=true`` and is a pure no-op (byte-identical result)
  when left off.

Framework: TEST-01 golden pin for the new opt-in surface; CESSPIT fail-loud;
CCCDIR one-source (no financial value derived here).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.executive_workbook import (
    EXECUTIVE_WORKBOOK_F5_CAVEAT,
    emit_executive_workbook_from_pipeline,
    frames_from_pipeline_result,
    resource_trend_df_from_wind_export,
    serialize_resource_trend,
)
from solar_resource.long_term_trend import build_solar_resource_trend_export_block
from wind_resource.era5_retrieval import ERA5RequestConfig
from wind_resource.long_term_trend import analyze_long_term_resource

openpyxl = pytest.importorskip("openpyxl")

_EXPECTED_SHEETS = ["Summary", "Cashflow", "DebtService", "Ratios", "ScenarioSummary"]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def pipeline_result() -> dict[str, Any]:
    """A synthetic result mirroring the real ``run_v14_pipeline`` surface keys."""
    return {
        "status": "success",
        "kpis": {
            "scenario_name": "unit",
            "project_irr": 0.0268,
            "equity_irr": -0.0486,
            "project_npv": -65_460_000.0,
            "equity_npv": -12_000_000.0,
            "min_dscr": 1.30,
            "min_dscr_period": 1.30,
            "avg_dscr": 1.90,
            "dscr_mean": 1.90,
            "dscr_median": 1.80,
            "dscr_min": 1.30,
            "dscr_max": 2.60,
            "dscr_p10": 1.40,
            "dscr_p90": 2.40,
            "dscr_std": 0.30,
            "llcr": 1.50,
            "plcr": 1.60,
            "max_debt_usd": 83_043_199.88,
            "total_idc_usd": 5_000_000.0,
            "balloon_pct": 0.413,
            "balloon_residual": 34_291_332.7,
            "balloon_covenant_breach": True,
            "wacc_label": "nominal",
            # A list-valued KPI must NOT leak into the Metric/Value Summary sheet.
            "dscr_series": [1.30, 2.60, 1.90],
        },
        "annual_rows": [
            {"year": 1, "revenue_usd": 100.0, "cfads_usd": 22_071_078.66},
            {"year": 2, "revenue_usd": 110.0, "cfads_usd": 20_576_252.02},
        ],
        "debt_result": {
            "timeline_periods": 3,
            "debt_outstanding": [83_043_199.88, 83_043_199.88, 40_000_000.0],
            "interest_total": [0.0, 0.0, 5_000_000.0],
            "debt_service_total": [0.0, 0.0, 12_000_000.0],
            "total_service": [0.0, 0.0, 12_000_000.0],
            "balloon_resolution": [0.0, 0.0, 0.0],
            "raw_dscr_series": [None, None, 1.30],
            # len==3 but NOT in the debt-period allow-list → excluded from the sheet.
            "dscr_series": [1.30, 2.60, 1.90],
        },
        "scenario_result": {
            "debt_covenants": {
                "dscr_threshold": 1.30,
                "years_below_threshold": 3,
                "first_breach_year": 5,
                "last_breach_year": 11,
                "balloon_flag": True,
                "audit_status": "FAIL",
                "notes": "Significant breach in 3 year(s)",
            },
        },
    }


def _real_trend_analysis() -> dict[str, Any]:
    """Run the REAL long-term trend analysis on a synthetic 20-yr hub series."""
    cfg = ERA5RequestConfig(
        project_name="UnitSite",
        latitude=8.27,
        longitude=79.75,
        start_year=2005,
        end_year=2024,
        hub_height_m=150.0,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
        losses={"availability_pct": 97.0},
    )
    idx = pd.date_range("2005-01-01", "2024-12-31 23:00", freq="h")
    rng = np.random.default_rng(7)
    series = pd.DataFrame({"ws_150m": rng.weibull(2.5, len(idx)) * 8.0}, index=idx)
    return analyze_long_term_resource(cfg, series=series)


# ---------------------------------------------------------------------------
# Frame assembly
# ---------------------------------------------------------------------------


class TestFramesFromPipelineResult:
    def test_five_frames_present(self, pipeline_result) -> None:
        frames = frames_from_pipeline_result(pipeline_result)
        assert set(frames) == {
            "summary",
            "cashflow",
            "debt",
            "ratios",
            "scenario_summary",
        }

    def test_summary_is_scalar_metric_value(self, pipeline_result) -> None:
        summary = frames_from_pipeline_result(pipeline_result)["summary"]
        assert list(summary.columns) == ["Metric", "Value"]
        metrics = set(summary["Metric"])
        assert "project_irr" in metrics
        # list-valued KPI excluded from the Metric/Value table
        assert "dscr_series" not in metrics

    def test_cashflow_year_first(self, pipeline_result) -> None:
        cashflow = frames_from_pipeline_result(pipeline_result)["cashflow"]
        assert cashflow.columns[0] == "year"
        assert len(cashflow) == 2

    def test_debt_schedule_period_indexed_allowlisted(self, pipeline_result) -> None:
        debt = frames_from_pipeline_result(pipeline_result)["debt"]
        assert list(debt["period"]) == [0, 1, 2]
        assert "debt_outstanding" in debt.columns
        assert "raw_dscr_series" in debt.columns
        # a non-allow-listed same-length series must not leak into the schedule
        assert "dscr_series" not in debt.columns

    def test_ratios_pull_kpis_and_covenants(self, pipeline_result) -> None:
        ratios = frames_from_pipeline_result(pipeline_result)["ratios"]
        assert list(ratios.columns) == ["Metric", "Value"]
        metrics = set(ratios["Metric"])
        # min_dscr_period (the per-period sculpt floor) is surfaced alongside the
        # fold-corrected min_dscr headline since #806, so both export.
        assert {"min_dscr", "min_dscr_period", "llcr", "plcr"} <= metrics  # from kpis
        assert {"dscr_threshold", "audit_status"} <= metrics  # from covenants

    def test_scenario_summary_single_row(self, pipeline_result) -> None:
        summary = frames_from_pipeline_result(pipeline_result)["scenario_summary"]
        assert len(summary) == 1
        assert summary.iloc[0]["scenario_name"] == "unit"
        assert "project_irr" in summary.columns

    def test_missing_blocks_degrade_to_empty(self) -> None:
        frames = frames_from_pipeline_result({})
        assert frames["cashflow"].empty
        assert frames["debt"].empty
        assert frames["summary"].empty


class TestFramesAgainstRealPipeline:
    """Shape-drift guard: the assembler must consume a genuine pipeline result."""

    def test_real_result_yields_non_empty_frames(self) -> None:
        from analytics.pipeline_v14_enhanced import run_v14_pipeline

        result = run_v14_pipeline(
            config="scenarios/dutchbay_lendercase_2025Q4.yaml",
            validation_mode="strict",
        )
        frames = frames_from_pipeline_result(result)
        assert not frames["summary"].empty
        assert not frames["cashflow"].empty
        assert not frames["debt"].empty
        assert "period" in frames["debt"].columns
        assert not frames["ratios"].empty
        assert len(frames["scenario_summary"]) == 1


@pytest.mark.filterwarnings(
    "error:The behavior of DataFrame concatenation with empty or all-NA entries:FutureWarning"
)
class TestRatioDtypeCompatibility:
    """Preserve the pre-change dtype and null contracts without concat warnings."""

    @pytest.mark.parametrize("reverse", [False, True])
    @pytest.mark.parametrize("dtype", ["float32", "float64"])
    @pytest.mark.parametrize(
        "nat", [pd.NaT, np.datetime64("NaT"), np.timedelta64("NaT")]
    )
    @pytest.mark.parametrize("tail", [[], [None], [np.nan], [pd.NA]])
    def test_temporal_missing_sentinels_are_not_numeric_nan(
        self, reverse: bool, dtype: str, nat: Any, tail: list[Any]
    ) -> None:
        populated = [np.dtype(dtype).type(1.3)]
        missing = [nat] + tail
        # A temporal block infers NaT; adding pd.NA instead keeps object scalars.
        expected_missing = (
            [nat, pd.NA] if tail and tail[0] is pd.NA else [pd.NaT] * len(missing)
        )
        left, right = (missing, populated) if reverse else (populated, missing)
        values = (
            expected_missing + [float(populated[0])]
            if reverse
            else [float(populated[0])] + expected_missing
        )
        self._assert_ratios(left, right, values, "object")

    @pytest.mark.parametrize("reverse", [False, True])
    @pytest.mark.parametrize("dtype", ["float32", "float64"])
    @pytest.mark.parametrize(
        "missing",
        [
            [],
            [None],
            [np.nan],
            [pd.NA],
            [None, None],
            [pd.NA, np.nan],
            [complex(np.nan, 0)],
            [complex(0, np.nan)],
        ],
    )
    @pytest.mark.parametrize("with_nan", [False, True])
    def test_missing_block_uses_populated_float_dtype(
        self, reverse: bool, dtype: str, missing: list[Any], with_nan: bool
    ) -> None:
        populated = [np.dtype(dtype).type(1.3)]
        if with_nan:
            populated.append(np.dtype(dtype).type(np.nan))
        left, right = (missing, populated) if reverse else (populated, missing)
        expected_values = (
            [np.nan] * len(missing) + populated
            if reverse
            else populated + [np.nan] * len(missing)
        )
        self._assert_ratios(left, right, expected_values, dtype)

    @pytest.mark.parametrize("reverse", [False, True])
    @pytest.mark.parametrize(
        "left,right,expected,dtype",
        [
            ([], [], [], "object"),
            ([None], [pd.NA], [None, pd.NA], "object"),
            ([None], [np.nan], [None, np.nan], "object"),
            ([pd.NA], [np.nan], [np.nan, np.nan], "object"),
            ([None], [None], [None, None], "object"),
            ([np.nan], [np.nan], [np.nan, np.nan], "float64"),
            ([1], [], [1], "object"),
            ([True], [], [True], "object"),
            (["PASS"], [], ["PASS"], "object"),
            ([1], [None], [1, None], "object"),
            ([True], [pd.NA], [True, pd.NA], "object"),
            (["PASS"], [None], ["PASS", None], "object"),
            ([1], [2], [1, 2], "int64"),
            ([True], [False], [True, False], "bool"),
            ([1.3], [2], [1.3, 2.0], "float64"),
            ([1.3], ["PASS"], [1.3, "PASS"], "object"),
        ],
    )
    def test_other_blocks_keep_dtype_and_null_sentinels(
        self,
        reverse: bool,
        left: list[Any],
        right: list[Any],
        expected: list[Any],
        dtype: str,
    ) -> None:
        if reverse:
            left, right = right, left
            expected = expected[len(right) :] + expected[: len(right)]
        self._assert_ratios(left, right, expected, dtype)

    @staticmethod
    def _assert_ratios(
        left: list[Any], right: list[Any], values: list[Any], dtype: str
    ) -> None:
        """Check exact frame structure and scalar sentinels through the public caller."""
        kpi_keys = ["min_dscr", "llcr"][: len(left)]
        covenant_keys = ["first_breach_year", "last_breach_year"][: len(right)]
        result = {
            "kpis": dict(zip(kpi_keys, left, strict=True)),
            "scenario_result": {
                "debt_covenants": dict(zip(covenant_keys, right, strict=True))
            },
        }
        expected = pd.DataFrame(
            {
                "Metric": pd.Series(kpi_keys + covenant_keys, dtype=object),
                "Value": pd.Series(values, dtype=dtype),
            }
        )
        actual = frames_from_pipeline_result(result)["ratios"]
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        # assert_frame_equal can tolerate different null sentinels in object cells.
        assert [(type(v), repr(v)) for v in actual["Value"]] == [
            (type(v), repr(v)) for v in expected["Value"]
        ]

    def test_undefined_covenant_rows_remain_in_workbook(self, tmp_path: Path) -> None:
        result = {
            "kpis": {"min_dscr": 1.3},
            "scenario_result": {
                "debt_covenants": {
                    "first_breach_year": None,
                    "last_breach_year": None,
                }
            },
        }
        path = emit_executive_workbook_from_pipeline(
            result, tmp_path / "undefined.xlsx"
        )
        workbook = openpyxl.load_workbook(path)
        assert list(workbook["Ratios"].values) == [
            ("Metric", "Value"),
            ("min_dscr", 1.3),
            ("first_breach_year", None),
            ("last_breach_year", None),
        ]
        workbook.close()


# ---------------------------------------------------------------------------
# Resource-trend round-trip (producer encoder <-> consumer decoder)
# ---------------------------------------------------------------------------


class TestResourceTrendRoundTrip:
    def test_serialize_then_read_equals_live_summary_df(self) -> None:
        analysis = _real_trend_analysis()
        block = serialize_resource_trend(analysis)
        assert block["analyzed"] is True
        export = {"long_term_trend": block}
        got = resource_trend_df_from_wind_export(export)
        assert got is not None
        pd.testing.assert_frame_equal(
            got.reset_index(drop=True),
            analysis["summary_df"].reset_index(drop=True),
        )

    def test_read_from_nested_cashflow_export(self) -> None:
        block = serialize_resource_trend(_real_trend_analysis())
        export = {"cashflow_export": {"long_term_trend": block}}
        assert resource_trend_df_from_wind_export(export) is not None

    def test_serialize_passes_through_degraded_block(self) -> None:
        degraded = {"analyzed": False, "reason": "series too short"}
        assert serialize_resource_trend(degraded) == degraded

    def test_serialize_requires_summary_df(self) -> None:
        with pytest.raises(TypeError, match="summary_df"):
            serialize_resource_trend({"analyzed": True})

    @pytest.mark.parametrize(
        "export",
        [
            None,
            {},
            {"long_term_trend": {"analyzed": False, "reason": "short"}},
            {"long_term_trend": {"analyzed": True, "summary_records": []}},
            {"long_term_trend": "not-a-dict"},
        ],
    )
    def test_absent_or_degraded_returns_none(self, export) -> None:
        assert resource_trend_df_from_wind_export(export) is None


# ---------------------------------------------------------------------------
# End-to-end emission
# ---------------------------------------------------------------------------


class TestEmitFromPipeline:
    def test_writes_five_sheets_without_trend(self, tmp_path, pipeline_result) -> None:
        out = emit_executive_workbook_from_pipeline(
            pipeline_result, tmp_path / "wb.xlsx"
        )
        names = openpyxl.load_workbook(out).sheetnames
        assert names == _EXPECTED_SHEETS
        assert "ResourceTrend" not in names

    def test_adds_resource_trend_when_export_carries_it(
        self, tmp_path, pipeline_result
    ) -> None:
        export = {"long_term_trend": serialize_resource_trend(_real_trend_analysis())}
        out = emit_executive_workbook_from_pipeline(
            pipeline_result, tmp_path / "wb.xlsx", wind_export=export
        )
        wb = openpyxl.load_workbook(out)
        assert "ResourceTrend" in wb.sheetnames
        header = [c.value for c in wb["ResourceTrend"][1]]
        assert header == ["Metric", "Value"]


class TestF5NonRelianceNotice:
    """Owner ruling 2026-11-16 07:19Z (#1760): the F-5 caveat sits on sheet one."""

    def test_wording_is_pinned(self) -> None:
        assert EXECUTIVE_WORKBOOK_F5_CAVEAT == (
            "HOLD (#1110, v15.6.1): Non-reliance notice (F-5 lifted by Owner directive "
            "2026-12-21, #2541#issuecomment-7913946984). These are model outputs for "
            "internal engineering and screening review only; #1110 and v15.6.1 remain "
            "in force with no lender reliance and no covenant, IC, or Board release "
            "authority, and no quarterly CFADS or intra-year DSCR figure may be used "
            "for covenant purposes."
        )

    def test_first_sheet_opens_with_the_notice_above_the_kpi_table(
        self, tmp_path, pipeline_result
    ) -> None:
        out = emit_executive_workbook_from_pipeline(
            pipeline_result, tmp_path / "wb.xlsx"
        )
        wb = openpyxl.load_workbook(out)
        first = wb.worksheets[0]
        assert first.title == "Summary"
        # Row 1 is the notice, row 2 is blank, and the KPI table starts at row 3
        # (domain review L-1 at 43a58859: visible on opening).
        assert first["A1"].value == EXECUTIVE_WORKBOOK_F5_CAVEAT
        assert [c.value for c in first[2]] == [None] * len(first[2])
        assert [c.value for c in first[3]][:2] == ["Metric", "Value"]
        column_a = [row[0].value for row in first.iter_rows()]
        assert column_a.count(EXECUTIVE_WORKBOOK_F5_CAVEAT) == 1
        # The table itself is the Summary frame, unchanged.
        summary = frames_from_pipeline_result(pipeline_result)["summary"]
        table = pd.read_excel(out, sheet_name="Summary", header=2)
        pd.testing.assert_frame_equal(
            table.reset_index(drop=True),
            summary.reset_index(drop=True),
            check_dtype=False,
        )
        # No other sheet carries it: one notice, on the first sheet.
        for ws in wb.worksheets[1:]:
            values = {c.value for row in ws.iter_rows() for c in row}
            assert EXECUTIVE_WORKBOOK_F5_CAVEAT not in values, ws.title

    def test_short_summary_still_carries_the_notice_first(self, tmp_path) -> None:
        out = emit_executive_workbook_from_pipeline({}, tmp_path / "wb.xlsx")
        first = openpyxl.load_workbook(out).worksheets[0]
        assert first["A1"].value == EXECUTIVE_WORKBOOK_F5_CAVEAT
        assert first.max_row >= 5


# ---------------------------------------------------------------------------
# CLI wiring (opt-in; default-off no-op)
# ---------------------------------------------------------------------------


def _run_cli(overrides: dict[str, Any]) -> None:
    """Drive the undecorated Hydra cli() with a plain OmegaConf config."""
    base = {
        "config": overrides.pop("config", ""),
        "validation_mode": "off",
        "validation_modules": None,
        "export_dir": overrides.pop("export_dir", "_out/test"),
        "write_artifacts": False,
        # emit_all is on by default (#1756); this harness tests one switch at a time, and
        # tests/analytics/test_emit_selection.py covers the default.
        "emit_all": False,
        "wind_assessment_json": None,
        "wind_auto_orchestrate": False,
        "adapter_mode": "fill_if_absent",
        "wind_tolerance_pct": 0.5,
        "wind_export_scenario": "P75",
        "solar_assessment_json": None,
        "solar_adapter_mode": "fill_if_absent",
        "solar_tolerance_pct": 0.5,
        "solar_export_scenario": "P50",
        "solar_technology": "solar",
        "emit_executive_workbook": False,
        "executive_workbook_path": None,
    }
    base.update(overrides)
    rfp.cli.__wrapped__(OmegaConf.create(base))


class TestCliEmitWiring:
    def _fake_engine_returning(self, result):
        def _engine(*, config, validation_mode, validation_modules):
            return dict(result)

        return _engine

    def test_default_off_is_noop(
        self, tmp_path, pipeline_result, monkeypatch, capsys
    ) -> None:
        import json

        monkeypatch.setattr(
            rfp, "run_v14_pipeline", self._fake_engine_returning(pipeline_result)
        )
        _run_cli({"config": "scenarios/example_a.yaml"})
        out = json.loads(capsys.readouterr().out)
        assert "executive_workbook_path" not in out

    def test_emit_on_writes_workbook_and_echoes_path(
        self, tmp_path, pipeline_result, monkeypatch, capsys
    ) -> None:
        import json

        wb_path = tmp_path / "exec.xlsx"
        monkeypatch.setattr(
            rfp, "run_v14_pipeline", self._fake_engine_returning(pipeline_result)
        )
        _run_cli(
            {
                "config": "scenarios/example_a.yaml",
                "emit_executive_workbook": True,
                "executive_workbook_path": str(wb_path),
            }
        )
        out = json.loads(capsys.readouterr().out)
        assert out["executive_workbook_path"] == str(wb_path)
        assert wb_path.exists()
        # A real run carries its manifest, so the workbook adds the Manifest sheet (#1815).
        assert openpyxl.load_workbook(wb_path).sheetnames == [
            *_EXPECTED_SHEETS,
            "Manifest",
        ]

    def test_emit_on_defaults_path_under_export_dir(
        self, tmp_path, pipeline_result, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            rfp, "run_v14_pipeline", self._fake_engine_returning(pipeline_result)
        )
        _run_cli(
            {
                "config": "scenarios/example_a.yaml",
                "export_dir": str(tmp_path / "run"),
                "emit_executive_workbook": True,
            }
        )
        assert (tmp_path / "run" / "executive_workbook.xlsx").exists()

    def test_emit_on_surfaces_wind_export_trend(
        self, tmp_path, pipeline_result, monkeypatch, capsys
    ) -> None:
        """A frozen wind export carrying a trend reaches the ResourceTrend sheet."""
        import json

        # Frozen wind export on disk carrying the JSON-safe trend block.
        export = {
            "cashflow_export": {"scenario": "P75"},
            "long_term_trend": serialize_resource_trend(_real_trend_analysis()),
        }
        wind_json = tmp_path / "wind_export_P75.json"
        wind_json.write_text(json.dumps(export), encoding="utf-8")

        # Isolate the workbook-trend glue from the wind ADAPTER contract: bypass
        # _apply_wind_to_scenario with a throwaway patched-file copy (the real
        # adapter is exercised in tests/api/test_run_full_pipeline_v14_lender_stack.py).
        patched = tmp_path / "patched.yaml"
        patched.write_text("project: {}\n", encoding="utf-8")
        monkeypatch.setattr(rfp, "_apply_wind_to_scenario", lambda **_kw: patched)
        monkeypatch.setattr(
            rfp, "run_v14_pipeline", self._fake_engine_returning(pipeline_result)
        )

        wb_path = tmp_path / "exec.xlsx"
        _run_cli(
            {
                "config": "scenarios/example_a.yaml",
                "wind_assessment_json": str(wind_json),
                "emit_executive_workbook": True,
                "executive_workbook_path": str(wb_path),
            }
        )
        assert "ResourceTrend" in openpyxl.load_workbook(wb_path).sheetnames

    def test_emit_on_surfaces_solar_export_trend(
        self, tmp_path, pipeline_result, monkeypatch, capsys
    ) -> None:
        """A frozen SOLAR export carrying a GHI trend reaches the ResourceTrend sheet (#727)."""
        import json

        import numpy as np
        import pandas as pd

        years = np.arange(1995, 2025)
        rng = np.random.default_rng(3)
        vals = 2000.0 + 3.0 * (years - 1995) + rng.normal(0.0, 5.0, len(years))
        ghi_series = pd.DataFrame(
            {"ghi_kwh_m2": vals},
            index=pd.to_datetime([f"{y}-12-31" for y in years]),
        )
        export = {
            "cashflow_export": {"scenario": "P50"},
            "long_term_trend": build_solar_resource_trend_export_block(ghi_series),
        }
        solar_json = tmp_path / "solar_export_P50.json"
        solar_json.write_text(json.dumps(export), encoding="utf-8")

        # Isolate the workbook-trend glue from the solar ADAPTER contract: bypass
        # _apply_solar_to_scenario with a throwaway patched-file copy (the real adapter
        # is exercised in tests/api/test_run_full_pipeline_v14_solar_ingestion.py).
        patched = tmp_path / "patched.yaml"
        patched.write_text("project: {}\n", encoding="utf-8")
        monkeypatch.setattr(rfp, "_apply_solar_to_scenario", lambda **_kw: patched)
        monkeypatch.setattr(
            rfp, "run_v14_pipeline", self._fake_engine_returning(pipeline_result)
        )

        wb_path = tmp_path / "exec.xlsx"
        _run_cli(
            {
                "config": "scenarios/example_a.yaml",
                "solar_assessment_json": str(solar_json),
                "emit_executive_workbook": True,
                "executive_workbook_path": str(wb_path),
            }
        )
        assert "ResourceTrend" in openpyxl.load_workbook(wb_path).sheetnames
