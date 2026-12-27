"""Governed calendar bounds for synthetic ANN-C group cash validation (#2617)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from analytics.core.strict_validation import validate_dataclass_scalars

BOUNDS_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "ann_c" / "group_cash_bounds.yaml"
)
SCHEMA = "dutchbay.ann_c.group_cash_bounds.v1"


@dataclass(frozen=True, slots=True)
class GroupCashBounds:
    min_calendar_year: int
    max_calendar_year: int

    def __post_init__(self) -> None:
        validate_dataclass_scalars(self)


def load_group_cash_bounds(path: Path | str = BOUNDS_PATH) -> GroupCashBounds:
    """Load and validate group cash calendar bounds."""
    raw = yaml.safe_load(Path(path).read_bytes())
    if (
        not isinstance(raw, dict)
        or raw.get("schema") != SCHEMA
        or raw.get("synthetic_only") is not True
    ):
        raise ValueError(f"group cash bounds must use schema {SCHEMA}")
    lo = raw.get("min_calendar_year")
    hi = raw.get("max_calendar_year")
    if type(lo) is not int or type(hi) is not int or lo >= hi:
        raise ValueError(
            "min_calendar_year and max_calendar_year must be ints with lo < hi"
        )
    return GroupCashBounds(min_calendar_year=lo, max_calendar_year=hi)


@lru_cache(maxsize=1)
def committed_group_cash_bounds() -> GroupCashBounds:
    """Cached committed bounds."""
    return load_group_cash_bounds()


def calendar_year_in_range(year: int, bounds: GroupCashBounds | None = None) -> bool:
    """Return whether ``year`` lies in the governed synthetic calendar range."""
    b = bounds or committed_group_cash_bounds()
    return type(year) is int and b.min_calendar_year <= year <= b.max_calendar_year
