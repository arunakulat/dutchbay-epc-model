"""Fail-closed shared lender reporting ingress, without changing MC calculations."""

from __future__ import annotations

import hashlib
import math
import struct
from collections.abc import Mapping
from typing import Any

import numpy as np


def _count(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"invalid MC population {name}: expected nonnegative integer")
    return value


def trial_vector(values: Any, key: str) -> np.ndarray:
    """Return a one-dimensional numeric vector; preserve unavailable values as NaN."""
    try:
        raw = np.asarray(values, dtype=object)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid trial vector for {key}") from exc
    if raw.ndim != 1:
        raise ValueError(f"invalid trial vector rank for {key}: expected one dimension")
    for value in raw:
        if value is None:
            continue
        if isinstance(value, (bool, np.bool_)) or not isinstance(
            value, (int, float, np.integer, np.floating)
        ):
            raise ValueError(
                f"invalid trial observation for {key}: expected numeric or null"
            )
    try:
        return np.asarray(raw, dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid trial vector for {key}") from exc


def validated_lender_trial_vectors(result: Any) -> dict[str, np.ndarray]:
    """Return a validated numeric snapshot before lender artifacts are built.

    A versioned v1 declaration requires full core counters and agrees with the
    actual result. Unversioned historical evidence is checked where present,
    not promoted into a v1 declaration. Absent legacy counts remain unknown.
    """
    metadata = getattr(result, "metadata", None)
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, Mapping):
        raise ValueError("invalid MC population metadata")
    legacy_toy = (
        _count(metadata["toy_fallback_count"], "toy_fallback_count")
        if "toy_fallback_count" in metadata
        else None
    )
    if legacy_toy:
        raise ValueError(
            f"MonteCarloResult has {legacy_toy} toy-fallback trial(s): lender-grade outputs refuse fabricated fallback trials."
        )
    population = metadata.get("trial_population")
    if population is not None and not isinstance(population, Mapping):
        raise ValueError("invalid MC population declaration")
    declared: int | None = None
    if isinstance(population, Mapping):
        schema = population.get("schema")
        if "schema" in population and schema != "dutchbay.mc.trial_population.v1":
            raise ValueError("invalid MC population schema")
        versioned = schema == "dutchbay.mc.trial_population.v1"
        if versioned or "effective_count" in population:
            declared = _count(population.get("effective_count"), "effective_count")
        if versioned or "toy_count" in population:
            raw_toy = population.get("toy_count")
            if type(raw_toy) is not int or raw_toy < 0:
                raise ValueError(
                    "capital-risk engine toy count disagrees with valid population"
                )
            if legacy_toy is not None and raw_toy != legacy_toy:
                raise ValueError(
                    "capital-risk engine toy count disagrees with legacy count"
                )
            if raw_toy:
                raise ValueError(
                    "MC population contains toy-fallback trial(s): lender-grade outputs refuse fabricated fallback trials."
                )
        if population.get("requested_count") is not None:
            if _count(population["requested_count"], "requested_count") == 0:
                raise ValueError("invalid MC population requested_count")
        if versioned:
            assert declared is not None
            iterations = _count(getattr(result, "iterations", None), "iterations")
            failed = _count(
                getattr(result, "failed_iterations", None), "failed_iterations"
            )
            counts = {
                name: _count(population.get(name), name)
                for name in (
                    "nondegraded_count",
                    "failed_or_degraded_count",
                    "invalid_trial_count",
                    "partial_trial_count",
                )
            }
            if (
                iterations != declared
                or failed != counts["failed_or_degraded_count"]
                or counts["nondegraded_count"] + failed != declared
                or any(count > declared for count in counts.values())
                or counts["invalid_trial_count"] > failed
            ):
                raise ValueError("MC population disagrees with result counters")
            for name in ("evaluation_exception_count", "non_mapping_result_count"):
                if (
                    population.get(name) is not None
                    and _count(population[name], name) > declared
                ):
                    raise ValueError(f"MC population disagrees with {name}")
        elif declared is not None:
            # Historical results may omit iterations (the dataclass default is zero).
            iterations = getattr(result, "iterations", 0)
            if iterations != 0 and _count(iterations, "iterations") != declared:
                raise ValueError("MC population disagrees with result iterations")
    statistics = metadata.get("statistic_population")
    if statistics is not None:
        if not isinstance(statistics, Mapping):
            raise ValueError("invalid MC statistic population")
        for key, facts in statistics.items():
            if not isinstance(facts, Mapping):
                raise ValueError("invalid MC statistic population row")
            if "defined_toy_count" in facts and _count(
                facts["defined_toy_count"], f"{key}.defined_toy_count"
            ):
                raise ValueError(
                    "MC statistic population contains toy-fallback trial(s)"
                )
    # Exports support both storage locations. Validate the union, not just the
    # primary mapping: a fallback-only metric must not evade the lender guard.
    # Duplicate metrics are acceptable only if their normalized vectors agree.
    iterations = _count(getattr(result, "iterations", 0), "iterations")
    vectors: dict[str, np.ndarray] = {}
    for location, source in (
        ("trials", getattr(result, "trials", None)),
        ("metadata.trials", metadata.get("trials")),
    ):
        if source is None:
            continue
        if not isinstance(source, Mapping):
            raise ValueError(f"invalid MC population {location}")
        for key, values in source.items():
            if type(key) is not str:
                raise ValueError(f"invalid MC population metric key in {location}")
            vector = trial_vector(values, key)
            if key in vectors and not np.array_equal(
                vectors[key], vector, equal_nan=True
            ):
                raise ValueError(f"MC population conflicting trial vectors for {key}")
            vectors[key] = vector

    if (
        declared is not None
        and not vectors
        and isinstance(population, Mapping)
        and population.get("schema") == "dutchbay.mc.trial_population.v1"
    ):
        raise ValueError("MC population disagrees with missing trial arrays")
    lengths = {key: int(vector.size) for key, vector in vectors.items()}
    # Legacy zero iterations is the historical unspecified sentinel. Positive
    # iteration claims, like a v1 effective count, are binding when vectors exist.
    expected = declared if declared is not None else iterations or None
    if len(set(lengths.values())) > 1 or (
        expected is not None and any(length != expected for length in lengths.values())
    ):
        raise ValueError("capital-risk engine population disagrees with trial arrays")

    return vectors


def validate_lender_population(result: Any) -> None:
    """Reject invalid or contradictory populations at lender ingress."""
    validated_lender_trial_vectors(result)


_COHORT_SCHEMA = "dutchbay.mc.cohort-content.v1"
_COHORT_PREFIX = _COHORT_SCHEMA + ":sha256:"


def _cohort_content_id(vectors: Mapping[str, np.ndarray]) -> str:
    """Hash an already validated snapshot, not mutable result metadata.

    Binary format: ASCII schema plus NUL, unsigned big-endian 64-bit key
    count, then lexically sorted UTF-8 metric keys (length-prefixed), each
    vector's unsigned 64-bit length, and ordered observations. NaN/None
    encode as N, other values as D plus big-endian IEEE-754 binary64.
    Signed zero is canonicalized; infinities retain their sign and are
    distinct from missing observations. This binds normalized content,
    not source authenticity, trial IDs, run provenance or estimator settings.
    """
    if not vectors or not next(iter(vectors.values())).size:
        raise ValueError("MC cohort content unavailable: empty trial vectors")
    digest = hashlib.sha256()
    digest.update(_COHORT_SCHEMA.encode("ascii") + b"\0")
    digest.update(struct.pack(">Q", len(vectors)))
    for key in sorted(vectors):
        encoded = key.encode("utf-8")
        vector = vectors[key]
        digest.update(struct.pack(">Q", len(encoded)))
        digest.update(encoded)
        digest.update(struct.pack(">Q", vector.size))
        for value in vector:
            number = float(value)
            if math.isnan(number):
                digest.update(b"N")
            else:
                digest.update(b"D" + struct.pack(">d", number if number != 0 else 0.0))
    return _COHORT_PREFIX + digest.hexdigest()


def cohort_content_id(result: Any) -> str:
    """Compute the lender cohort identity from current validated trial vectors."""
    return _cohort_content_id(validated_lender_trial_vectors(result))


def require_matching_cohort(result: Any, expected: str | None) -> str:
    """Recompute content and refuse absent or mismatching producer evidence."""
    if type(expected) is not str or not expected.startswith(_COHORT_PREFIX):
        raise ValueError("MC cohort content identity missing or unsupported")
    actual = cohort_content_id(result)
    if actual != expected:
        raise ValueError("MC cohort content disagrees with producer identity")
    return actual
