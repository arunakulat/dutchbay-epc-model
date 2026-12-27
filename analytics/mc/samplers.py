"""
analytics.mc.samplers

Sampling utilities (LHS baseline + optional Sobol QMC).
Keep the module top-level import-light: numpy only. Sobol imports scipy.stats.qmc
lazily inside the function (CASPER: an optional facility fails at call-time, not import,
so an install without the QMC path still imports this module).
"""

from __future__ import annotations

import math
import warnings
from typing import Optional, Sequence, Tuple

import numpy as np

from analytics.core.strict_validation import (
    require_finite_real,
    require_strict_bool,
    require_strict_int,
)
from analytics.random_seeds import SEEDS


def _validate_bounds(
    bounds: Sequence[Tuple[float, float]],
) -> list[Tuple[float, float]]:
    if not bounds:
        raise ValueError("bounds must be non-empty")
    validated: list[Tuple[float, float]] = []
    for j, pair in enumerate(bounds):
        lo, hi = pair
        lo_f = require_finite_real(lo, name=f"bounds[{j}].low")
        hi_f = require_finite_real(hi, name=f"bounds[{j}].high")
        if lo_f > hi_f:
            raise ValueError(f"bounds[{j}] low ({lo_f}) must be <= high ({hi_f})")
        validated.append((lo_f, hi_f))
    return validated


def generate_lhs_samples(
    *,
    n_trials: int,
    bounds: Sequence[Tuple[float, float]],
    seed: int = SEEDS["monte_carlo"],
    shared_permutation_stream: Optional[bool] = None,
    common_random_numbers: Optional[bool] = None,
) -> np.ndarray:
    """
    Latin Hypercube sampler — the canonical, tested LHS implementation: one stratified
    draw per [i/n, (i+1)/n] interval per dimension (no column reuse).

    ``shared_permutation_stream`` (default True) controls where the per-dimension
    column permutations are drawn from: True draws them sequentially from the single
    ``seed``-seeded generator (the whole sample set is one deterministic stream —
    what the MC engine's common-random-numbers feature relies on); False derives an
    independent generator per dimension (``seed + j``), so dimension ``j``'s
    permutation is invariant to the number/order of other dimensions. Either way the
    output is a pure function of ``seed`` and ``bounds`` (MRM-01 reproducibility).

    ``common_random_numbers`` is the DEPRECATED former name of this flag, kept as a
    backward-compatible alias (#586, MOVE→SHIM): the name was misleading at sampler
    level — CRN across runs comes from passing the same ``seed``, not from this flag,
    which only selects the permutation-stream derivation above. Passing it emits a
    DeprecationWarning; passing both names with conflicting values raises ValueError.
    (The engine-level ``common_random_numbers`` config/API name is unchanged — at that
    level it genuinely toggles the CRN feature, see ``analytics.mc.engine``.)

    Returns: array shape [n_trials, n_params] sampled uniformly within bounds.
    """
    if common_random_numbers is not None:
        crn_flag = require_strict_bool(
            common_random_numbers, name="common_random_numbers"
        )
        warnings.warn(
            "generate_lhs_samples(common_random_numbers=...) is deprecated; "
            "use shared_permutation_stream=... (same semantics). See #586.",
            DeprecationWarning,
            stacklevel=2,
        )
        if shared_permutation_stream is None:
            shared_permutation_stream = crn_flag
        else:
            sps_flag = require_strict_bool(
                shared_permutation_stream, name="shared_permutation_stream"
            )
            if sps_flag != crn_flag:
                raise ValueError(
                    "Conflicting values for shared_permutation_stream and its "
                    "deprecated alias common_random_numbers"
                )
    if shared_permutation_stream is None:
        shared_permutation_stream = True
    else:
        shared_permutation_stream = require_strict_bool(
            shared_permutation_stream, name="shared_permutation_stream"
        )

    n = require_strict_int(n_trials, name="n_trials")
    if n <= 0:
        raise ValueError(f"n_trials must be > 0, got {n}")
    seed_val = require_strict_int(seed, name="seed")
    clean_bounds = _validate_bounds(bounds)
    k = len(clean_bounds)

    rng = np.random.default_rng(seed_val)

    # LHS in [0,1]
    cut = np.linspace(0.0, 1.0, n + 1)
    u = rng.uniform(size=(n, k))
    a = cut[:n]
    b = cut[1:]
    pts = (
        u * (b - a)[:, None] + a[:, None]
    )  # [n,1] broadcast -> [n,k] via later operations

    # independent random permutations per dimension
    lhs = np.zeros((n, k), dtype=float)
    for j in range(k):
        perm = (
            rng.permutation(n)
            if shared_permutation_stream
            else np.random.default_rng(int(seed_val + j)).permutation(n)
        )
        # Take dimension j's OWN stratified column (was column 0 for every j, which made
        # every dimension reuse the same stratified values — a degenerate Latin Hypercube
        # where all parameters were perfectly correlated; audit R1).
        lhs[:, j] = pts[perm, j]

    # scale to bounds
    out = np.empty_like(lhs)
    for j, (lo, hi) in enumerate(clean_bounds):
        out[:, j] = lo + lhs[:, j] * (hi - lo)

    return out


def generate_sobol_samples(
    *,
    n_trials: int,
    bounds: Sequence[Tuple[float, float]],
    seed: int = SEEDS["monte_carlo"],
) -> np.ndarray:
    """
    Sobol' low-discrepancy (quasi-Monte-Carlo) sampler — an OPT-IN alternative to LHS.

    Why opt-in, not the default: a scrambled Sobol' net has star-discrepancy ~O((log n)^d / n)
    versus plain Monte-Carlo's O(n^-1/2) RMSE, an advantage realised for *smooth, low-effective-
    dimension* integrands. DutchBay's binding KPIs are NOT smooth in the drivers — min_dscr is
    clamped at the covenant floor and equity_irr kinks where debt is sized — so QMC buys little
    there and can even alias against the sequence's structure. Kept as an honest convergence
    *option* for the smoother KPIs (project_npv, mean project_irr), never the silent default.
    See #589 and the 2026-07-02 SOTA link-research digest (which flags the naive "O(1/N)" gloss).

    Power-of-two contract: a scrambled Sobol' net keeps its balance/discrepancy guarantee only
    at ``n = 2**m`` (SciPy warns, and the property is genuinely lost, if you truncate to a
    non-power-of-2 subset). So a requested ``n_trials`` is rounded UP to the next power of two
    and ALL 2**m points are returned — truncating back would discard exactly the low-discrepancy
    advantage the caller opted in for. The engine records requested-vs-used n in metadata.

    Caveat — correlation: if the engine subsequently applies a correlation matrix (Iman-Conover
    rank-reordering), the per-column *marginals* survive but the *joint* low-discrepancy structure
    is destroyed. The engine emits a one-time warning when Sobol is combined with an enabled
    correlation block; the balance benefit then only accrues to the marginals.

    Returns: array shape [2**ceil(log2(n_trials)), n_params], scaled uniformly within bounds.
    A pinned dimension (lo == hi, an accepted config shape) yields a constant column — the same
    affine map LHS uses, so Sobol never fails on a config LHS accepts.
    """
    n = require_strict_int(n_trials, name="n_trials")
    if n <= 0:
        raise ValueError(f"n_trials must be > 0, got {n}")
    seed_val = require_strict_int(seed, name="seed")
    clean_bounds = _validate_bounds(bounds)
    k = len(clean_bounds)

    try:
        from scipy.stats import qmc  # lazy: keep module import numpy-only (CASPER)
    except ImportError as exc:  # pragma: no cover - scipy is a core dep in practice
        raise RuntimeError(
            "Sobol QMC sampling requires SciPy (scipy.stats.qmc). Install scipy, "
            "or use the default monte_carlo.sampler: lhs."
        ) from exc

    m = max(0, int(math.ceil(math.log2(n))))  # smallest m with 2**m >= n
    engine = qmc.Sobol(d=k, scramble=True, rng=np.random.default_rng(seed_val))
    unit = engine.random_base2(m)  # exactly 2**m points, balance preserved

    # Scale with the SAME per-dimension affine map generate_lhs_samples uses (lo + u*(hi-lo))
    # rather than qmc.scale: qmc.scale requires STRICT lo < hi and raises a raw, param-anonymous
    # ValueError on a pinned driver (lo == hi), which the engine's bounds validator explicitly
    # accepts (low <= high). The affine map handles a pinned dimension exactly (constant column),
    # so Sobol never crashes on a config LHS runs fine on (CASPER; Fable review #589).
    out = np.empty_like(unit)
    for j, (lo, hi) in enumerate(clean_bounds):
        out[:, j] = lo + unit[:, j] * (hi - lo)
    return out
