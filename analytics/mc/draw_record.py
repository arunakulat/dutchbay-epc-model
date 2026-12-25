"""What a Monte Carlo run drew, step by step, and a check that repeats it (#1991 R10).

A run records one SHA-256 digest after each step between the random draws and the figures
that its trials run with (:data:`STEPS`). :func:`check_draws` draws again from the scenario and
the record, without evaluating a trial, and names the first step that differs.

The digests cover exact floating-point values. A machine with another maths library may round
a step's last digit differently; the check then names that step, and the difference is real.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Mapping, Optional, Sequence

import numpy as np

from analytics.mc.correlation import CorrelationSpec

#: The steps in order: the draws as generated, after correlation, after each parameter's
#: distribution shape, after the figures that follow a drawn one (cost lines, capacity factors
#: per technology), after the exchange-rate transform, and the final inputs of each trial.
STEPS = ("generated", "correlated", "shaped", "linked", "exchange_rate", "trial_inputs")


class DrawMismatchError(ValueError):
    """A repeated run does not draw what the record says."""


class DrawRecorder:
    """Collects the digests while a run draws its trials."""

    def __init__(self) -> None:
        self._steps = {step: hashlib.sha256() for step in STEPS}

    def matrix(self, step: str, names: Sequence[str], samples: np.ndarray) -> None:
        """Record all trials of one step at once, with the parameter each column holds."""
        header = json.dumps([list(names), list(samples.shape)])
        self._steps[step].update(header.encode("utf-8"))
        self._steps[step].update(np.ascontiguousarray(samples, dtype="<f8").tobytes())

    def trial(self, step: str, inputs: Mapping[str, Any]) -> None:
        """Record one trial's inputs at one step; trials are recorded in order."""
        text = json.dumps(inputs, sort_keys=True, default=float)
        self._steps[step].update(text.encode("utf-8") + b"\n")

    def as_dict(self) -> Dict[str, str]:
        """The digest of every step, in :data:`STEPS` order."""
        return {step: digest.hexdigest() for step, digest in self._steps.items()}


def check_draws(
    base_config: Mapping[str, Any],
    metadata: Mapping[str, Any],
    *,
    correlation: Optional[CorrelationSpec] = None,
) -> None:
    """Draw a recorded run again and compare each step. No trial is evaluated.

    Args:
        base_config: The scenario that the run used.
        metadata: ``MonteCarloResult.metadata`` of the run.
        correlation: The correlation given to the run, when it was not the scenario's own.

    Raises:
        DrawMismatchError: The record is incomplete, the scenario is another one, or a step
            differs; the message names the first step that does.
    """
    from analytics.mc.engine import MonteCarloEngine

    recorded, run = metadata.get("draws"), metadata.get("run_meta")
    if not isinstance(recorded, Mapping) or set(recorded) != set(STEPS):
        raise DrawMismatchError("the run has no complete record of its draws")
    if not isinstance(run, Mapping):
        raise DrawMismatchError("the run does not record its seed and sampler")
    engine = MonteCarloEngine(
        base_config=base_config,
        seed=run["seed"],
        common_random_numbers=run["common_random_numbers"],
        correlation=correlation,
    )
    own = engine.describe_run(n_trials=run["n_trials"])
    for key, value in own.items():
        if run.get(key) != value:
            raise DrawMismatchError(
                f"the run's {key} is {run.get(key)!r}; this scenario gives {value!r}"
            )
    repeated = engine.repeat_draws(n_trials=run["n_trials"])
    for step in STEPS:
        if repeated[step] != recorded[step]:
            raise DrawMismatchError(f"the draws differ from the step {step!r} on")
