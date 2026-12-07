"""#1487: the report tornado shows an undefined point as "undefined", with a note.

#1457 maps an undefined sweep point (``nan``) to ``None``. Before #1487 the tornado
printed it with the em-dash the report uses for an absent value, so a reader could not
tell "no rate solves this case" from "not computed". The KPI table has rendered a
present-but-``None`` value as "undefined" since #1436; the tornado now does the same and
adds a note naming the undefined points and drivers.
"""

from __future__ import annotations

import re

import pytest

from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import (
    _ABSENT,
    LenderSensitivityBlock,
    LenderTornado,
    build_report_context,
    fmt_ratio_pct,
    fmt_ratio_pct_or_undefined,
    fmt_usd,
    fmt_usd_or_undefined,
    fmt_x,
    fmt_x_or_undefined,
)
from app.services.report_tornado import TornadoBlock, TornadoRow

GENERATED_AT = "2026-06-22T12:00:00+00:00"
_KPIS: dict[str, float | None] = {
    "project_irr": 0.0422,
    "equity_irr": -0.0246,
    "project_npv": -57994285.93,
    "min_dscr": 1.30,
    "discount_rate_used": 0.0854,
    "balloon_pct": 0.3467,
}
_NOTE_CLASS = "tornado-undefined-note"


def _tornado_section(tornado: TornadoBlock) -> str:
    case = CaseResult(
        status="success", scenario_variant="lendercase", kpis=_KPIS, run_manifest=None
    )
    html = render_report_html(
        build_report_context(case, generated_at=GENERATED_AT, tornado=tornado)
    )
    start = html.index("Sensitivity Tornado")
    end = html.index("</section>", start)
    return html[start:end]


def _note_text(section: str) -> str:
    """The note's rendered text with HTML whitespace collapsed, as a reader sees it."""
    start = section.index(_NOTE_CLASS)
    note = section[section.index(">", start) + 1 : section.index("</p>", start)]
    return re.sub(r"\s+", " ", note).strip()


def _defined_row(label: str = "Tariff") -> TornadoRow:
    return TornadoRow(
        label=label, base=0.0116, low_case=-0.0031, high_case=0.0249, impact_abs=0.0280
    )


def test_formatter_marks_none_undefined_and_keeps_numbers() -> None:
    assert fmt_ratio_pct_or_undefined(None) == "undefined"
    assert fmt_ratio_pct_or_undefined(None) != _ABSENT
    # A zero is a number, not an undefined point.
    assert fmt_ratio_pct_or_undefined(0.0) == "0.00%"
    for value in (0.0280, -0.0031, 0.0116):
        assert fmt_ratio_pct_or_undefined(value) == fmt_ratio_pct(value)


def test_undefined_cells_render_as_undefined_with_a_note() -> None:
    undefined_row = TornadoRow(
        label="Debt Tenor",
        base=0.0116,
        low_case=None,
        high_case=0.0101,
        impact_abs=None,
    )
    section = _tornado_section(
        TornadoBlock(
            metric="project_irr",
            rows=[_defined_row(), undefined_row],
            undefined_points=1,
            undefined_drivers=["Debt Tenor"],
        )
    )
    row_html = section[
        section.index("Debt Tenor") : section.index(
            "</tr>", section.index("Debt Tenor")
        )
    ]
    assert row_html.count(">undefined<") == 2  # downside and swing
    assert "1.01%" in row_html  # the defined upside still prints
    # No cell prints the absent-value em-dash. Checked per cell, so a literal "—" in
    # the section heading cannot trip it (#1692 assurance AS-L2).
    assert f">{_ABSENT}<" not in section
    assert _NOTE_CLASS in section
    assert "Undefined points: 1." in section
    assert "Drivers with an undefined point:" in section
    note = _note_text(section)
    # The sentences are joined with a space: the report's Jinja environment trims
    # block whitespace, which once printed "1.Drivers" (#1692 domain D-1).
    assert note.endswith(
        "a value left out. Undefined points: 1. Drivers with an undefined point: "
        "Debt Tenor."
    )
    assert re.search(r"\.\S", note.replace("&rsquo;", "'")) is None
    # The wording claims no more than the solver shows, matching the #1494
    # Project IRR note (#1692 domain D-2).
    assert "resolved no single rate" in note
    assert "no rate solves" not in note


def test_undefined_base_reads_undefined_in_the_caption() -> None:
    row = TornadoRow(
        label="Tariff", base=None, low_case=None, high_case=None, impact_abs=None
    )
    section = _tornado_section(
        TornadoBlock(
            metric="project_irr",
            rows=[row],
            undefined_base=True,
            undefined_points=3,
            undefined_drivers=["Tariff"],
        )
    )
    assert "(base undefined)" in section
    assert "Undefined points: 3." in section
    assert f">{_ABSENT}<" not in section


def test_fully_defined_tornado_has_no_note() -> None:
    section = _tornado_section(
        TornadoBlock(metric="project_irr", rows=[_defined_row(), _defined_row("CAPEX")])
    )
    assert _NOTE_CLASS not in section
    assert "undefined" not in section
    assert "2.80%" in section


@pytest.mark.parametrize("points", [0, 2])
def test_note_count_shows_only_when_positive(points: int) -> None:
    """The note never prints "Undefined points: 0" when only drivers are recorded."""
    section = _tornado_section(
        TornadoBlock(
            metric="project_irr",
            rows=[_defined_row()],
            undefined_points=points,
            undefined_drivers=["Tariff"],
        )
    )
    assert _NOTE_CLASS in section
    assert ("Undefined points:" in section) is (points > 0)
    assert "Undefined points: 0" not in section
    note = _note_text(section)
    expected_tail = (
        "a value left out. Undefined points: 2. Drivers with an undefined point: Tariff."
        if points
        else "a value left out. Drivers with an undefined point: Tariff."
    )
    assert note.endswith(expected_tail)


# ------------------------------------------- the #1487 follow-ups (bundle A2)


def _caption(section: str) -> str:
    start = section.index('<p class="muted">')
    text = section[start : section.index("</p>", start)]
    return re.sub(r"\s+", " ", text)


def test_heading_names_the_swept_metric() -> None:
    """The heading said "Project IRR" whatever was swept."""
    for metric, label in (("project_irr", "Project IRR"), ("equity_irr", "Equity IRR")):
        section = _tornado_section(TornadoBlock(metric=metric, rows=[_defined_row()]))
        assert section.startswith(f"Sensitivity Tornado &mdash; {label}</h2>")
        assert f"sensitivity of the {label} to each" in _caption(section)


def test_caption_says_undefined_swings_are_listed_last_only_when_one_is() -> None:
    undefined = TornadoRow(
        label="OPEX", base=0.0116, low_case=None, high_case=0.02, impact_abs=None
    )
    rows = [_defined_row(), undefined]
    with_undefined = _caption(
        _tornado_section(TornadoBlock(metric="project_irr", rows=rows))
    )
    assert "widest first, and drivers whose swing is undefined last." in with_undefined
    defined_only = _caption(
        _tornado_section(TornadoBlock(metric="project_irr", rows=[_defined_row()]))
    )
    assert defined_only.endswith("widest first.")


def test_an_undefined_swing_sorts_after_a_defined_zero_swing() -> None:
    """Treating an undefined swing as 0.0 left its place among the zero swings to chance."""
    from analytics.contracts_v14 import SensitivitySuite, ShockResult, TornadoResult
    from app.services.report_tornado import compute_report_tornado

    def result(label: str, low: float, high: float, swing: float) -> TornadoResult:
        return TornadoResult(
            metric_name="project_irr",
            base_metric=0.01,
            impact_abs=swing,
            shock_results=[
                ShockResult(label=label, low_case=low, high_case=high, base_case=0.01)
            ],
        )

    nan = float("nan")
    suite = SensitivitySuite(
        tornado_results=[
            result("Undefined", nan, 0.02, nan),
            result("Flat", 0.01, 0.01, 0.0),
            result("Wide", 0.0, 0.03, 0.03),
            result("Narrow", 0.009, 0.011, 0.002),
        ]
    )
    block = compute_report_tornado(
        {"project": {"name": "t"}}, runner=lambda _path, *, metric: suite
    )
    assert block is not None
    assert [r.label for r in block.rows] == ["Wide", "Narrow", "Flat", "Undefined"]


# ------------------------------------------- remaining #1487 residuals


def test_usd_and_multiple_formatters_mark_none_undefined_and_distinct_from_absent() -> (
    None
):
    assert fmt_usd_or_undefined(None) == "undefined"
    assert fmt_usd_or_undefined(None) != _ABSENT
    assert fmt_usd_or_undefined(1_250.0) == fmt_usd(1_250.0)
    assert fmt_x_or_undefined(None) == "undefined"
    assert fmt_x_or_undefined(None) != _ABSENT
    assert fmt_x_or_undefined(1.3) == fmt_x(1.3)


@pytest.mark.parametrize(
    ("metric", "label", "unit_label", "note_phrase"),
    [
        ("project_irr", "Project IRR", "%", "project cash flows"),
        ("equity_irr", "Equity IRR", "%", "equity cash flows"),
        ("project_npv", "Project NPV", "USD", "Project NPV could not be defined"),
        (
            "min_dscr_period",
            "Minimum period DSCR",
            "x (multiple)",
            "Minimum period DSCR could not be defined",
        ),
    ],
)
def test_tornado_discloses_selected_metric_units_and_metric_accurate_legend(
    metric: str, label: str, unit_label: str, note_phrase: str
) -> None:
    undefined_row = TornadoRow(
        label="Debt Tenor",
        base=1.3 if metric == "min_dscr_period" else 0.0116,
        low_case=None,
        high_case=1.4 if metric == "min_dscr_period" else 0.02,
        impact_abs=None,
    )
    section = _tornado_section(
        TornadoBlock(metric=metric, rows=[_defined_row(), undefined_row])
    )
    assert f"Sensitivity Tornado &mdash; {label}</h2>" in section
    caption = _caption(section)
    assert f"units: {unit_label};" in caption
    assert "no magnitude to rank" in caption
    note = _note_text(section)
    assert note_phrase in note
    assert "&ldquo;&mdash;&rdquo; for an absent value" in note
    assert "&ldquo;not computed&rdquo; for a refused shock" in note
    assert "Undefined points: 1." in note
    assert "Drivers with an undefined point: Debt Tenor." in note
    assert f">{_ABSENT}<" not in section
    assert re.search(r"\.\S", note.replace("&rsquo;", "'")) is None


def test_ordering_rationale_omitted_when_no_undefined_swings() -> None:
    defined_section = _tornado_section(
        TornadoBlock(metric="project_irr", rows=[_defined_row()])
    )
    assert "no magnitude to rank" not in defined_section
    assert _NOTE_CLASS not in defined_section

    not_computed_only = _tornado_section(
        TornadoBlock(
            metric="project_irr",
            rows=[
                _defined_row(),
                TornadoRow(label="CAPEX", base=0.0116, not_computed="refused"),
            ],
        )
    )
    assert "no magnitude to rank" not in not_computed_only
    assert _NOTE_CLASS not in not_computed_only
    assert "tornado-not-computed-note" in not_computed_only


def test_empty_metadata_drivers_does_not_drop_undefined_drivers_from_legend() -> None:
    from analytics.contracts_v14 import SensitivitySuite, ShockResult, TornadoResult
    from app.services.report_tornado import compute_report_tornado

    nan = float("nan")
    suite = SensitivitySuite(
        tornado_results=[
            TornadoResult(
                metric_name="project_irr",
                base_metric=0.02,
                impact_abs=nan,
                shock_results=[
                    ShockResult(
                        label="Tariff",
                        low_case=nan,
                        high_case=0.04,
                        base_case=0.02,
                    )
                ],
            )
        ],
        metadata={"undefined_points": 1, "undefined_drivers": []},
    )
    block = compute_report_tornado(
        {"project": {"name": "t"}}, runner=lambda _path, *, metric: suite
    )
    assert block is not None
    assert block.undefined_points == 1
    assert block.undefined_drivers == ["Tariff"]
    section = _tornado_section(block)
    assert "Drivers with an undefined point: Tariff." in _note_text(section)


def test_lender_sensitivities_tornado_renders_undefined_and_not_computed_not_dash() -> (
    None
):
    case = CaseResult(
        status="success", scenario_variant="lendercase", kpis=_KPIS, run_manifest=None
    )
    lender_sens = LenderSensitivityBlock(
        committed_min_dscr_period=1.30,
        committed_debt_usd=50_000_000.0,
        tornadoes=[
            LenderTornado(
                metric="min_dscr_period",
                label="Minimum period DSCR",
                unit="ratio",
                committed=1.30,
                rows=[
                    TornadoRow(
                        label="Tariff",
                        base=1.30,
                        low_case=1.25,
                        high_case=1.35,
                        impact_abs=0.10,
                    ),
                    TornadoRow(
                        label="Debt Tenor",
                        base=1.30,
                        low_case=None,
                        high_case=1.32,
                        impact_abs=None,
                    ),
                    TornadoRow(
                        label="CAPEX",
                        base=1.30,
                        not_computed="breakdown mismatch",
                    ),
                ],
            )
        ],
    )
    ctx = build_report_context(case, generated_at=GENERATED_AT).model_copy(
        update={"lender_sensitivities": lender_sens}
    )
    html = render_report_html(ctx)
    section = html.split("<h2>Lender Sensitivities</h2>", 1)[1].split("</section>", 1)[
        0
    ]
    assert "units: x (multiple)" in section
    assert "no magnitude to rank" in section
    assert f">{_ABSENT}<" not in section
    tenor_row = section[
        section.index("Debt Tenor") : section.index(
            "</tr>", section.index("Debt Tenor")
        )
    ]
    assert tenor_row.count(">undefined<") == 2
    assert "1.32x" in tenor_row
    capex_row = section[
        section.index("CAPEX") : section.index("</tr>", section.index("CAPEX"))
    ]
    assert ">not computed<" in capex_row
    assert _NOTE_CLASS in section
    assert "tornado-not-computed-note" in section


def test_hybrid_capacity_factor_undefined_point_survives_and_sorts_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coupled hybrid CF shock with an undefined point stays visible and named in legend."""
    from analytics.sensitivity import engine
    from app.services.report_tornado import compute_report_tornado

    hybrid_cfg = {
        "project": {
            "name": "Hybrid",
            "capacity_mw": 20.0,
            "capacity_factor": 0.30,
        },
        "generation": {
            "technologies": {
                "wind": {"capacity_mw": 10.0, "capacity_factor": 0.40},
                "solar": {"capacity_mw": 10.0, "capacity_factor": 0.20},
            }
        },
        "tariff": {"lkr_per_kwh": 20.0},
    }

    def _fake_eval(
        *, config_path: object, raw_config: object, overrides: dict[str, float]
    ) -> dict[str, float]:
        del config_path, raw_config
        cf = overrides.get("project.capacity_factor")
        if cf is not None:
            # Verify coupled per-tech CFs accompanied the project CF shock.
            assert "generation.technologies.wind.capacity_factor" in overrides
            assert "generation.technologies.solar.capacity_factor" in overrides
            if cf < 0.30:
                return {"project_npv": -1.0}  # project_irr undefined at low CF
            return {"project_irr": 0.08}
        tariff = overrides.get("tariff.lkr_per_kwh")
        if tariff is not None:
            return {"project_irr": 0.06 if tariff < 20.0 else 0.10}
        return {"project_irr": 0.07}

    monkeypatch.setattr(engine, "evaluate_with_overrides", _fake_eval)
    block = compute_report_tornado(hybrid_cfg, metric="project_irr")
    assert block is not None
    assert [r.label for r in block.rows] == ["Tariff", "Capacity Factor"]
    cf_row = block.rows[-1]
    assert cf_row.low_case is None
    assert cf_row.high_case == pytest.approx(0.08)
    assert cf_row.impact_abs is None
    assert block.undefined_points == 1
    assert block.undefined_drivers == ["Capacity Factor"]
    section = _tornado_section(block)
    assert f">{_ABSENT}<" not in section
    assert "Drivers with an undefined point: Capacity Factor." in _note_text(section)
