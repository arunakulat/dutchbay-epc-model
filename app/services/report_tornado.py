"""Compute the lender report's sensitivity tornado (RPT-1).

The report embeds a one-at-a-time (OAT) tornado over the standard financial drivers
(tariff, CAPEX, OPEX, capacity factor, tax, …). The canonical sweep engine
``analytics.core.sensitivity_runner.run_sensitivity_analysis`` is **path-based** (it
re-reads the scenario from disk per shock), so this adapter writes the in-memory
wizard scenario to a private temp file, runs the canonical sweep — building its
default driver library from the config — and maps the resulting ``SensitivitySuite``
to a small render-ready block. No tornado logic is reimplemented here (CCCDIR).

CASPER — the tornado is a *supplementary* visualisation that costs N extra pipeline
runs; a failure in it must never sink the core report, so the compute is best-effort:
it returns ``None`` (and logs) on any error. The CORE report blocks stay fail-loud.
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
from typing import Any, Callable, List, Mapping, Optional

import yaml
from pydantic import BaseModel, Field, model_validator

from analytics.contracts_v14 import SensitivitySuite
from analytics.core.sensitivity_runner import run_sensitivity_analysis
from analytics.run_identity import metric_unit

logger = logging.getLogger(__name__)

#: ``(config_path, *, metric) -> SensitivitySuite`` — the sweep engine, injectable so
#: tests exercise this adapter without running the real (slow) multi-shock pipeline.
SweepRunner = Callable[..., SensitivitySuite]


class TornadoRow(BaseModel):
    """One driver's one-at-a-time impact on the target metric."""

    label: str
    base: Optional[float] = None
    low_case: Optional[float] = None
    high_case: Optional[float] = None
    impact_abs: Optional[float] = None  # |swing| = how far the metric moves
    #: Why this driver's bar was not computed (#1817), e.g. the trial path refused its
    #: shock; ``None`` for a computed bar. A not-computed bar has no values at all.
    not_computed: Optional[str] = None


#: Display names for the metrics a report tornado sweeps (#1487: the heading named the
#: project IRR whatever was swept). Rate metrics format as percentages; currency
#: metrics (#1819 NPV fallback when IRR does not rank) format as USD; coverage multiples
#: format as ``x``.
METRIC_LABELS: Mapping[str, str] = {
    "project_irr": "Project IRR",
    "equity_irr": "Equity IRR",
    "project_npv": "Project NPV",
    "equity_npv": "Equity NPV",
    "min_dscr": "Minimum DSCR",
    "min_dscr_period": "Minimum period DSCR",
    "llcr": "LLCR",
    "plcr": "PLCR",
    "max_debt_usd": "Debt capacity (sized debt)",
}

CURRENCY_METRICS: frozenset[str] = frozenset({"project_npv", "equity_npv"})


class TornadoBlock(BaseModel):
    """The report tornado: the target metric and its drivers, widest swing first.

    A driver whose swing is undefined has no magnitude to rank, so it is listed after
    every driver whose swing is defined (#1487).
    """

    metric: str
    rows: List[TornadoRow]
    undefined_base: bool = False
    undefined_points: int = 0
    undefined_drivers: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _reconcile_undefined_fields(self) -> "TornadoBlock":
        """Keep undefined counters and driver names consistent with ``rows`` (#1487)."""
        inferred_base = self.undefined_base or any(r.base is None for r in self.rows)
        inferred_points = (1 if inferred_base else 0) + sum(
            int(r.low_case is None) + int(r.high_case is None)
            for r in self.rows
            if r.not_computed is None
        )
        inferred_drivers = [
            r.label
            for r in self.rows
            if r.not_computed is None
            and (r.low_case is None or r.high_case is None or r.impact_abs is None)
        ]
        self.undefined_base = inferred_base
        self.undefined_points = max(self.undefined_points, inferred_points)
        if not self.undefined_drivers and inferred_drivers:
            self.undefined_drivers = inferred_drivers
        return self

    @property
    def not_computed_rows(self) -> List[TornadoRow]:
        """Rows whose bar was not computed (#1817), with the reason on each."""
        return [row for row in self.rows if row.not_computed is not None]

    @property
    def metric_label(self) -> str:
        """The swept metric's display name, for the heading and caption (#1487)."""
        return METRIC_LABELS.get(self.metric, self.metric)

    @property
    def is_currency(self) -> bool:
        """True when the swept metric is a USD amount rather than a rate (#1819)."""
        return self.metric in CURRENCY_METRICS or metric_unit(self.metric) == "usd"

    @property
    def is_multiple(self) -> bool:
        """True when the swept metric is a coverage/return multiple (e.g. DSCR)."""
        return metric_unit(self.metric) == "multiple"

    @property
    def metric_unit_label(self) -> str:
        """Human-readable unit label for the swept metric (#1487)."""
        unit = metric_unit(self.metric)
        if unit == "usd" or self.is_currency:
            return "USD"
        if unit == "multiple":
            return "x (multiple)"
        if unit == "lkr":
            return "LKR"
        return "%"

    @property
    def has_undefined(self) -> bool:
        """True when base, swing, or any point in the tornado arrived undefined (#1488)."""
        if self.undefined_base or self.undefined_points > 0 or self.undefined_drivers:
            return True
        return any(
            row.base is None
            or row.low_case is None
            or row.high_case is None
            or row.impact_abs is None
            for row in self.rows
            if row.not_computed is None
        )


def _defined(value: Optional[float]) -> Optional[float]:
    """``None`` for a value the sweep could not define (#1457: it arrives as ``nan``).

    The report renders ``None`` here as "undefined" (#1487); a ``nan`` would print as
    ``nan%`` and, as a sort key, scramble the widest-first order of every defined row.
    """
    return value if value is not None and math.isfinite(value) else None


def _to_row(tornado: Any) -> Optional[TornadoRow]:
    """Map one canonical ``TornadoResult`` to a render row (None if unlabelled)."""
    shocks = tornado.shock_results or []
    first = shocks[0] if shocks else None
    label = (
        (
            (getattr(first, "label", None) or getattr(first, "variable_name", None))
            if first is not None
            else None
        )
        or tornado.label
        or tornado.metric_name
    )
    if not label:
        return None
    metadata = getattr(tornado, "metadata", None) or {}
    not_computed = metadata.get("not_computed")
    if not_computed is not None:
        return TornadoRow(
            label=str(label),
            base=_defined(tornado.base_metric),
            not_computed=str(not_computed),
        )
    return TornadoRow(
        label=str(label),
        base=_defined(tornado.base_metric),
        low_case=_defined(getattr(first, "low_case", None)),
        high_case=_defined(getattr(first, "high_case", None)),
        impact_abs=_defined(tornado.impact_abs),
    )


def compute_report_tornado(
    scenario_config: Mapping[str, Any],
    *,
    metric: str = "project_irr",
    runner: SweepRunner = run_sensitivity_analysis,
) -> Optional[TornadoBlock]:
    """Run an OAT tornado over the standard drivers, or ``None`` on failure.

    Args:
        scenario_config: The resolved scenario to sweep (written to a private temp
            file because the canonical runner is path-based).
        metric: The target KPI to sweep (default ``"project_irr"``).
        runner: The sweep engine; injectable so tests need not run the real pipeline.

    Returns:
        A render-ready :class:`TornadoBlock` with drivers sorted widest-swing first, or
        ``None`` if the sweep raised or produced no usable rows — the supplementary
        tornado never sinks the core report (CASPER).
    """
    path: Optional[str] = None
    try:
        fd, path = tempfile.mkstemp(suffix=".yaml", prefix="dutchbay_tornado_")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(dict(scenario_config), fh)
        suite = runner(path, metric=metric)
        base_kpis = getattr(suite, "base_kpis", None) or {}
        if metric in ("project_irr", "equity_irr") and (
            base_kpis.get("equity_irr_ranks_reliably") is False
            or (
                base_kpis.get("project_irr_status") == "undefined"
                and not any(
                    math.isfinite(tr.impact_abs) for tr in (suite.tornado_results or ())
                )
            )
        ):
            # #1819: follow the run's own ranking flag, not the scenario name (#1456).
            metric = "equity_npv" if metric == "equity_irr" else "project_npv"
            suite = runner(path, metric=metric)
    except Exception:  # noqa: BLE001
        # Supplementary section: log + degrade, never 500 the report.
        logger.exception("Report tornado sweep failed; rendering report without it")
        return None
    finally:
        if path is not None and os.path.exists(path):
            os.unlink(path)

    rows = [r for r in (_to_row(tr) for tr in suite.tornado_results) if r is not None]
    # Widest defined swing first; an undefined swing has no magnitude, so it goes after
    # every defined one, including a defined zero swing (#1487); a bar that was not
    # computed at all goes last (#1817).
    rows.sort(
        key=lambda r: (
            r.not_computed is not None,
            r.impact_abs is None,
            -(r.impact_abs or 0.0),
        ),
    )
    if not rows:
        return None
    md = getattr(suite, "metadata", None) or {}
    undefined_base = bool(md.get("undefined_base", False)) or any(
        r.base is None for r in rows
    )
    inferred_undefined_points = (1 if undefined_base else 0) + sum(
        int(r.low_case is None) + int(r.high_case is None)
        for r in rows
        if r.not_computed is None
    )
    raw_undefined_points = int(md.get("undefined_points", 0) or 0)
    undefined_points = max(raw_undefined_points, inferred_undefined_points)
    inferred_drivers = [
        r.label
        for r in rows
        if r.not_computed is None
        and (r.low_case is None or r.high_case is None or r.impact_abs is None)
    ]
    raw_drivers = md.get("undefined_drivers")
    if isinstance(raw_drivers, list) and raw_drivers:
        undefined_drivers = [str(d) for d in raw_drivers]
    else:
        undefined_drivers = inferred_drivers
    return TornadoBlock(
        metric=metric,
        rows=rows,
        undefined_base=undefined_base,
        undefined_points=undefined_points,
        undefined_drivers=undefined_drivers,
    )
