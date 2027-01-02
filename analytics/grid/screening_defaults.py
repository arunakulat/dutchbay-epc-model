"""The shared figures of the grid screens, for what a scenario does not declare (ARCH-01, #2697).

They stand in ``config/grid/screening_defaults.yaml``, each with its unit, its source and the
scenario key that takes precedence over it. They belong to no project. This module reads and
checks them, and resolves what more than one screen shares: the system frequency and the
grid strength limits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

SCREENING_DEFAULTS_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "grid" / "screening_defaults.yaml"
)
SCREENING_DEFAULTS_SCHEMA = "dutchbay.grid.screening_defaults.v1"
_KEYS: Tuple[str, ...] = (
    "nominal_frequency_hz",
    "continuous_frequency_low_hz",
    "continuous_frequency_high_hz",
    "governor_droop",
    "droop_deadband_hz",
    "droop_response_band_hz",
    "frequency_response_sustain_s",
    "flicker_pst_limit",
    "flicker_coefficient",
    "grid_voltage_low_pu",
    "grid_voltage_high_pu",
    "pv_fault_current_pu",
    "scr_weak_below",
    "scr_strong_above",
    "scr_emt_confirmation_below",
)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def load_screening_defaults(
    path: Path = SCREENING_DEFAULTS_PATH,
) -> Dict[str, float]:
    """Load the shared figures, fail-closed: each one, positive, and with its source."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != SCREENING_DEFAULTS_SCHEMA:
        raise ValueError(f"{path}: schema must be {SCREENING_DEFAULTS_SCHEMA}")
    block = raw.get("defaults")
    if not isinstance(block, Mapping) or set(block) != set(_KEYS):
        raise ValueError(f"{path}: defaults must hold exactly {list(_KEYS)}")
    values: Dict[str, float] = {}
    for key in _KEYS:
        entry = block[key]
        value = entry.get("value") if isinstance(entry, Mapping) else None
        if value is None or not _is_number(value) or value <= 0:
            raise ValueError(
                f"{path}: defaults.{key}.value must be a number above zero"
            )
        for name in ("source", "scenario_key"):
            if not str(entry.get(name) or "").strip():
                raise ValueError(f"{path}: defaults.{key}.{name} must not be empty")
        values[key] = float(value)
    return values


#: The shared figures, read once.
SCREENING_DEFAULTS: Mapping[str, float] = load_screening_defaults()


def nominal_frequency_hz(grid: Optional[Mapping[str, Any]]) -> float:
    """Return the system frequency (Hz): ``grid.nominal_frequency_hz``, else the shared one.

    Raises:
        ValueError: The scenario states a frequency that is not a number above zero.
    """
    stated = grid.get("nominal_frequency_hz") if isinstance(grid, Mapping) else None
    if stated is None:
        return SCREENING_DEFAULTS["nominal_frequency_hz"]
    if not _is_number(stated) or stated <= 0:
        raise ValueError(
            f"grid.nominal_frequency_hz must be a number above zero, got {stated!r}"
        )
    return float(stated)


def refuse_band_without_nominal(
    low_hz: float, high_hz: float, nominal_hz: float
) -> None:
    """Refuse a continuous band that does not hold the system frequency."""
    if not low_hz < nominal_hz < high_hz:
        raise ValueError(
            f"the continuous band {low_hz}-{high_hz} Hz must hold {nominal_hz} Hz, the "
            "system frequency: state grid.nominal_frequency_hz and "
            "grid.gridcode.freq_ride_through of the project's own grid"
        )


@dataclass(frozen=True)
class GridStrengthLimits:
    """The short-circuit ratios that a grid strength screen judges against.

    Attributes:
        weak_below: Below this ratio a grid-following inverter is at risk.
        strong_above: Above this ratio a grid-following inverter is comfortable.
        emt_confirmation_below: Below this ratio an EMT study must confirm the screen.
        shared_figures: Names of the shared figures used where the scenario states none.
    """

    weak_below: float
    strong_above: float
    emt_confirmation_below: float
    shared_figures: Tuple[str, ...] = ()

    @property
    def note(self) -> str:
        """The limits in words, and which of them the scenario does not declare."""
        text = (
            f"Judged against a short-circuit ratio of {self.weak_below:g} (weak below), "
            f"{self.strong_above:g} (strong above) and {self.emt_confirmation_below:g} "
            "(EMT confirmation below)."
        )
        shared = shared_figures_note(self.shared_figures)
        return f"{text} {shared}" if shared else text


def grid_strength_limits(grid: Optional[Mapping[str, Any]]) -> GridStrengthLimits:
    """Return the limits of ``grid.scr``, and the shared figure for each one not stated.

    A weak grid always needs EMT confirmation. A stated weak limit above the shared EMT
    limit therefore raises it, and a stated EMT limit below the weak limit is refused.

    Raises:
        ValueError: ``grid.scr`` is not a mapping, a stated limit is not a number above
            zero, or the limits contradict each other.
    """
    block = grid.get("scr") if isinstance(grid, Mapping) else None
    if block is None:
        block = {}
    if not isinstance(block, Mapping):
        raise ValueError(f"grid.scr must be a mapping, got {block!r}")
    shared: List[str] = []

    def figure(key: str, name: str) -> float:
        stated = block.get(key)
        if stated is None:
            shared.append(name)
            return SCREENING_DEFAULTS[name]
        if not _is_number(stated) or stated <= 0:
            raise ValueError(
                f"grid.scr.{key} must be a number above zero, got {stated!r}"
            )
        return float(stated)

    weak = figure("gfl_min", "scr_weak_below")
    strong = figure("gfl_comfortable", "scr_strong_above")
    if strong <= weak:
        raise ValueError(
            f"grid.scr.gfl_comfortable ({strong:g}) must be above grid.scr.gfl_min "
            f"({weak:g}): state both"
        )
    emt = figure("emt_confirmation_below", "scr_emt_confirmation_below")
    if emt < weak:
        if "scr_emt_confirmation_below" not in shared:
            raise ValueError(
                f"grid.scr.emt_confirmation_below ({emt:g}) must not be below "
                f"grid.scr.gfl_min ({weak:g}): a weak grid needs EMT confirmation"
            )
        shared.remove("scr_emt_confirmation_below")
        emt = weak
    return GridStrengthLimits(weak, strong, emt, tuple(shared))


def shared_figures_note(names: Sequence[str]) -> str:
    """Name the shared figures that a result used, or return an empty text."""
    if not names:
        return ""
    return (
        "ASSUMED, not declared by the scenario (config/grid/screening_defaults.yaml): "
        + "; ".join(f"{name} = {SCREENING_DEFAULTS[name]:g}" for name in names)
        + "."
    )


__all__ = [
    "GridStrengthLimits",
    "SCREENING_DEFAULTS",
    "SCREENING_DEFAULTS_PATH",
    "grid_strength_limits",
    "load_screening_defaults",
    "nominal_frequency_hz",
    "refuse_band_without_nominal",
    "shared_figures_note",
]
