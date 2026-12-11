"""Higher-level Timeline abstraction for DutchBay v14.

Composes construction periods, optional bridge, and operating years (which may be
subdivided by the existing PeriodGrid). This is a **skeleton** introduced in the
first institutional-hardening PR. It does not yet replace existing period indexing;
it provides a typed, single-source foundation that later phases will wire into the
cash-flow, debt, and tax engines.

Design notes
------------
- Builds on `finance.period_grid_v14.PeriodGrid` (operating sub-period resolution).
- Compatible with `finance.event_calendar_v14.EventCalendar` for within-year discrete events.
- Construction and bridge live outside the operating PeriodGrid (as documented in period_grid_v14).
- Frozen dataclasses; no config I/O.

Author: DutchBay institutional hardening
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .period_grid_v14 import PeriodGrid, ANNUAL


@dataclass(frozen=True)
class Timeline:
    """Canonical project timeline.

    Attributes:
        construction_periods: Number of construction periods before COD.
        has_bridge: Whether a synthetic bridge period exists between construction and operating year 1.
        operating_years: Number of operating years.
        operating_grid: PeriodGrid that subdivides each operating year (default annual).
    """

    construction_periods: int
    has_bridge: bool
    operating_years: int
    operating_grid: PeriodGrid = ANNUAL

    def __post_init__(self) -> None:
        if self.construction_periods < 0:
            raise ValueError("construction_periods must be >= 0")
        if self.operating_years < 0:
            raise ValueError("operating_years must be >= 0")

    @property
    def total_periods(self) -> int:
        """Total periods across construction + optional bridge + operating sub-periods."""
        operating = self.operating_years * self.operating_grid.periods_per_year
        return self.construction_periods + (1 if self.has_bridge else 0) + operating

    def operating_period_range(self) -> range:
        """Zero-based indices of the operating sub-periods."""
        start = self.construction_periods + (1 if self.has_bridge else 0)
        return range(start, self.total_periods)

    def year_index_for_operating_period(self, period_index: int) -> int:
        """Map an operating sub-period index (relative to operating start) to year index."""
        return period_index // self.operating_grid.periods_per_year


def build_timeline(
    construction_periods: int,
    operating_years: int,
    *,
    has_bridge: bool = False,
    operating_grid: PeriodGrid = ANNUAL,
) -> Timeline:
    """Factory for a Timeline. Preferred constructor."""
    return Timeline(
        construction_periods=construction_periods,
        has_bridge=has_bridge,
        operating_years=operating_years,
        operating_grid=operating_grid,
    )
