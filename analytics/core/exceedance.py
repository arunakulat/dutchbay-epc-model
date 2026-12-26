"""Shared exceedance-probability primitives (P50/P75/P90 build-up).

A single, dependency-free home for the normal-distribution exceedance z-scores and
the P_x formula used by BOTH resource producers' IEC-style uncertainty build-ups
(``wind_resource.bankable_aep`` and ``solar_resource.exceedance``). Keeping one table
here — rather than a copy per technology — means a future edit can never let the wind
and solar exceedance maths silently diverge (DRY / CCCDIR). A parity test pins both
producers to this table.

Convention (matching IEC 61400-15-2 for wind and IEC 61724-1 / IEA-PVPS Task 13 for
solar): exceedance levels are normal-distribution quantiles applied to a P50 mean with a
relative (percent-of-P50) 1-sigma::

    P_x = P50 * (1 - z_x * sigma_pct / 100)

so a higher exceedance probability (P90 ⊃ P75 ⊃ P50) yields a *lower* energy. This is
the bankable (lender) convention; it is deliberately the normal, not lognormal, model —
the same choice both producers make.

The one-sigma figures themselves are inputs. A scenario states its own; for those it leaves
out, :func:`shared_sigma_defaults` reads the shared ones from ``config/defaults.yaml``. The
code holds none (ARCH-01, #2697).
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Dict, Mapping, Tuple

__all__ = ["EXCEEDANCE_Z", "exceedance_value", "shared_sigma_defaults"]

_DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"

#: Normal-distribution z-scores for one-sided exceedance probabilities P_x.
#: ``z_50 = 0`` (the mean), ``z_90 = 1.2816`` (the lender-standard downside), etc.
EXCEEDANCE_Z: Mapping[int, float] = {
    50: 0.0,
    75: 0.6745,
    90: 1.2816,
    95: 1.6449,
    99: 2.3263,
}


def exceedance_value(p50: float, sigma_pct: float, z: float) -> float:
    """Return the P_x value for a P50 mean, a relative 1-sigma, and a z-score.

    Args:
        p50: The P50 (median/mean) quantity (any unit; GWh in the producers).
        sigma_pct: The combined 1-sigma uncertainty as a percent of ``p50``.
        z: The exceedance z-score (e.g. ``EXCEEDANCE_Z[90]``).

    Returns:
        ``p50 * (1 - z * sigma_pct / 100)`` — the same unit as ``p50``.
    """
    return p50 * (1.0 - z * sigma_pct / 100.0)


@lru_cache(maxsize=None)
def _read_sigma_defaults(
    path: Path, resource: str, names: Tuple[str, ...]
) -> Tuple[Tuple[str, float], ...]:
    import yaml  # only a run that needs the shared figures reads them

    where = f"defaults.{resource}.uncertainty_sigma_pct in {path.name}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        block = data["defaults"][resource]["uncertainty_sigma_pct"]
    except (KeyError, TypeError):
        block = None
    if not isinstance(block, Mapping):
        raise ValueError(f"{where} is missing")
    if set(block) != set(names):
        raise ValueError(
            f"{where} must state exactly {sorted(names)}; "
            f"differs in {sorted(set(block) ^ set(names), key=str)}"
        )
    for name, value in block.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(f"{where}: {name} must be a number >= 0, got {value!r}")
    return tuple((name, float(block[name])) for name in names)


def shared_sigma_defaults(resource: str, names: Tuple[str, ...]) -> Dict[str, float]:
    """The shared one-sigma figures (% of P50) for a scenario that states none.

    Args:
        resource: The block of ``config/defaults.yaml``, ``wind_resource`` or
            ``solar_resource``.
        names: The figures that the caller's budget needs. The file must state exactly these.

    Raises:
        ValueError: If the file leaves one out, names another or holds no usable number.
    """
    return dict(_read_sigma_defaults(_DEFAULTS_PATH, resource, names))
