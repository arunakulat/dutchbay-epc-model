"""Noise-tolerant covenant-breach probability primitives (single source of truth).

A dual-DSCR sculpt sets each year's debt service so the binding DSCR equals the
covenant floor, which pins every trial's *minimum* DSCR at that floor to within
floating-point representation noise (values like ``1.2999999999999996``). A
strict ``arr < floor`` comparison miscounts that sub-ULP noise as covenant
breaches and fabricates an 85-93% breach probability on a case whose TRUE breach
probability is ``0.0`` (#657, Fable blocker; the same latent bug lived in four
sibling paths, #725).

Every covenant-breach probability in the codebase must route through
:func:`prob_breach` so a ``covenant == sculpt-floor`` case is never reported as a
spurious lender risk, and lender-facing surfaces should disclose the degeneracy
via :func:`is_floor_pinned` (a structural ``0.0`` carries no distributional
signal). Kept as a pure-``numpy`` leaf (no intra-package imports) so it can be
imported from anywhere in ``analytics`` without risking an import cycle.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

# 1e-9 relative: many orders of magnitude above the ~1e-16 pin scatter yet far
# below any economically-meaningful DSCR margin (0.001 of a 1.30 covenant is
# 0.0013), so a value counts as a breach only if it is below the floor by more
# than representation noise. Mirrors ``numpy.isclose``'s default ``rtol`` scale.
PROB_BREACH_RTOL: float = 1e-9


def _validate_floor(floor: Any) -> float:
    if isinstance(floor, (bool, np.bool_)):
        raise TypeError(f"floor must be a finite real number, not bool: {floor!r}")
    try:
        floor_f = float(floor)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"floor must be a finite real number, got {floor!r}") from exc
    if not math.isfinite(floor_f):
        raise ValueError(f"floor must be finite, got {floor!r}")
    return floor_f


def _coerce_non_bool_float_array(arr: Any, caller: str) -> np.ndarray:
    raw = np.asarray(arr)
    if raw.dtype == np.bool_:
        raise TypeError(f"{caller} array must not contain boolean values")
    if raw.dtype == object and any(isinstance(v, (bool, np.bool_)) for v in raw.flat):
        raise TypeError(f"{caller} array must not contain boolean values")
    return np.asarray(raw, dtype=float)


def prob_breach(arr: np.ndarray, floor: float) -> float:
    """Fraction of trials that breach ``floor``, robust to floating-point pin noise.

    A trial counts as a breach only when it sits below ``floor`` by *more than*
    representation noise: ``arr < floor`` **and not** ``np.isclose(arr, floor)``
    at :data:`PROB_BREACH_RTOL`. Without the tolerance a sculpted-amortization
    DSCR array pinned at the covenant floor (all trials within ~1e-16 of the
    floor, some just below it) would report a spurious 85-93% breach probability
    where the true value is ``0.0``. The tolerance is representation-noise-scale,
    far tighter than any real DSCR margin, so genuine breaches below the floor
    are still counted.

    Args:
        arr: Per-trial metric values (e.g. per-trial minimum DSCR).
        floor: Covenant floor to test against.

    Returns:
        The breach fraction in ``[0, 1]``, or ``nan`` for an empty array.
    """
    floor_f = _validate_floor(floor)
    arr = _coerce_non_bool_float_array(arr, "prob_breach")
    if arr.size == 0:
        return float("nan")
    if not np.isfinite(arr).all():
        raise ValueError(
            "prob_breach requires finite per-metric observations; select defined "
            "values and disclose their coverage denominator instead of treating "
            "undefined/non-finite observations as non-breaches."
        )
    below = arr < floor_f
    at_floor = np.isclose(arr, floor_f, rtol=PROB_BREACH_RTOL, atol=0.0)
    return float(np.mean(below & ~at_floor))


def is_floor_pinned(arr: np.ndarray, floor: float) -> bool:
    """Whether every trial sits at ``floor`` within noise (sculpt degeneracy).

    A dual-DSCR sculpt makes the per-trial minimum DSCR invariant at the covenant
    floor by construction. When that holds the min-DSCR breach probability is a
    structural ``0.0`` and carries no distributional signal, so a lender-facing
    caller should disclose the degeneracy rather than present an uninformative
    statistic as a risk read. Uses the same :data:`PROB_BREACH_RTOL`
    representation-noise scale as :func:`prob_breach`.

    Args:
        arr: Per-trial metric values (e.g. per-trial minimum DSCR).
        floor: Covenant floor to test against.

    Returns:
        ``True`` if every value is within noise of ``floor``; ``False`` for an
        empty array or any value more than noise away from the floor.
    """
    floor_f = _validate_floor(floor)
    arr = _coerce_non_bool_float_array(arr, "is_floor_pinned")
    if arr.size == 0:
        return False
    if not np.isfinite(arr).all():
        return False
    return bool(np.all(np.isclose(arr, floor_f, rtol=PROB_BREACH_RTOL, atol=0.0)))
