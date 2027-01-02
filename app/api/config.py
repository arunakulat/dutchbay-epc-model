"""Operational knobs for the synchronous web routes (CCCDIR: env-overridable defaults).

These are deployment/operational limits — not finance inputs — so they read from the
environment with documented defaults rather than living in a scenario/report YAML, mirroring
:mod:`app.jobs.config`. Every consumer also takes the value as an explicit parameter
(defaulting to these), so tests stay deterministic without touching the environment.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

import yaml

SERVING_SECURITY_LIMITS_PATH = (
    Path(__file__).resolve().parents[2]
    / "config"
    / "serving"
    / "security_and_compute_limits.yaml"
)
SERVING_SECURITY_LIMITS_SCHEMA = "dutchbay_serving_security_and_compute_limits_v1"


@dataclass(frozen=True)
class ServingSecurityLimits:
    """Config-sourced physical input caps, per-subject job quota, audit limits, and login rate limits."""

    max_num_turbines: int
    max_hub_height_m: float
    max_active_jobs_per_subject: int
    quota_retry_after_seconds: int
    max_audit_ledger_bytes: int
    default_audit_read_limit: int
    max_audit_read_limit: int
    login_max_failed_attempts: int
    login_window_seconds: float
    login_max_tracked_keys: int
    login_max_failed_attempts_per_ip: int


_YAML_CACHE: dict[Path, tuple[int, Mapping[str, object]]] = {}


def _is_bool_like(value: object) -> bool:
    return isinstance(value, bool) or (
        type(value).__name__ in ("bool", "bool_")
        and type(value).__module__.startswith("numpy")
    )


def _require_mapping_exact_keys(
    raw: object, expected: set[str], *, context: str
) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{context} must be a mapping")
    non_str = [k for k in raw if not isinstance(k, str)]
    if non_str:
        raise ValueError(
            f"{context} keys must be strings, got {sorted(repr(k) for k in non_str)}"
        )
    actual = set(raw)
    if actual != expected:
        missing = sorted(expected - actual)
        unknown = sorted(actual - expected)
        raise ValueError(
            f"{context} keys mismatch; missing={missing}, unknown={unknown}"
        )
    return raw


def _require_positive_int(raw: object, *, context: str) -> int:
    if _is_bool_like(raw) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(f"{context} must be a positive integer, got {raw!r}")
    return int(raw)


def _require_non_negative_int(raw: object, *, context: str) -> int:
    if _is_bool_like(raw) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"{context} must be a non-negative integer, got {raw!r}")
    return int(raw)


def _require_positive_float(raw: object, *, context: str) -> float:
    if _is_bool_like(raw) or not isinstance(raw, (int, float)):
        raise ValueError(f"{context} must be a finite positive number, got {raw!r}")
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{context} must be a finite positive number, got {raw!r}")
    return val


def _positive_int_env_override(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return fallback
    text = raw.strip()
    try:
        parsed = int(text)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer, got {raw!r}") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be > 0, got {parsed}")
    return parsed


def _non_negative_int_env_override(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return fallback
    text = raw.strip()
    try:
        parsed = int(text)
    except ValueError as exc:
        raise ValueError(f"{name} must be a non-negative integer, got {raw!r}") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be >= 0, got {parsed}")
    return parsed


def _positive_float_env_override(name: str, fallback: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return fallback
    text = raw.strip()
    try:
        parsed = float(text)
    except ValueError as exc:
        raise ValueError(
            f"{name} must be a finite positive number, got {raw!r}"
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {parsed!r}")
    return parsed


def _read_cached_limits_yaml(path: Path) -> Mapping[str, object]:
    resolved = path.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError as exc:
        raise ValueError(
            f"Cannot read serving security limits config {resolved}: {exc}"
        ) from exc
    cached = _YAML_CACHE.get(resolved)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    try:
        loaded = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(
            f"Invalid serving security limits YAML {resolved}: {exc}"
        ) from exc
    root = _require_mapping_exact_keys(
        loaded,
        {
            "schema_version",
            "physical_bounds",
            "jobs_quota",
            "jobs_audit",
            "login_rate_limit",
        },
        context="security_and_compute_limits",
    )
    if root["schema_version"] != SERVING_SECURITY_LIMITS_SCHEMA:
        raise ValueError(
            "security_and_compute_limits.schema_version must equal "
            f"{SERVING_SECURITY_LIMITS_SCHEMA!r}"
        )
    _YAML_CACHE[resolved] = (mtime_ns, root)
    return root


def load_serving_security_limits(
    path: Optional[Path] = None,
) -> ServingSecurityLimits:
    """Load and validate serving security & compute bounds from canonical YAML (ARCH-01)."""
    cfg_path = path if path is not None else SERVING_SECURITY_LIMITS_PATH
    root = _read_cached_limits_yaml(cfg_path)
    phys = _require_mapping_exact_keys(
        root["physical_bounds"],
        {"max_num_turbines", "max_hub_height_m"},
        context="physical_bounds",
    )
    quota = _require_mapping_exact_keys(
        root["jobs_quota"],
        {"max_active_jobs_per_subject", "quota_retry_after_seconds"},
        context="jobs_quota",
    )
    audit = _require_mapping_exact_keys(
        root["jobs_audit"],
        {
            "max_audit_ledger_bytes",
            "default_audit_read_limit",
            "max_audit_read_limit",
        },
        context="jobs_audit",
    )
    if not isinstance(login_raw := root["login_rate_limit"], Mapping):
        raise ValueError("login_rate_limit must be a mapping")
    login_non_str = [k for k in login_raw if not isinstance(k, str)]
    if login_non_str:
        raise ValueError(
            f"login_rate_limit keys must be strings, got {sorted(repr(k) for k in login_non_str)}"
        )
    login_required = {"max_failed_attempts", "window_seconds", "max_tracked_keys"}
    login_allowed = login_required | {"max_failed_attempts_per_ip"}
    login_actual = set(login_raw)
    if not login_required.issubset(login_actual) or not login_actual.issubset(
        login_allowed
    ):
        missing = sorted(login_required - login_actual)
        unknown = sorted(login_actual - login_allowed)
        raise ValueError(
            f"login_rate_limit keys mismatch; missing={missing}, unknown={unknown}"
        )
    login = login_raw
    max_turb = _positive_int_env_override(
        "DUTCHBAY_MAX_NUM_TURBINES",
        _require_positive_int(
            phys["max_num_turbines"], context="physical_bounds.max_num_turbines"
        ),
    )
    max_hub = _positive_float_env_override(
        "DUTCHBAY_MAX_HUB_HEIGHT_M",
        _require_positive_float(
            phys["max_hub_height_m"], context="physical_bounds.max_hub_height_m"
        ),
    )
    max_active_jobs = _positive_int_env_override(
        "DUTCHBAY_MAX_ACTIVE_JOBS_PER_SUBJECT",
        _require_positive_int(
            quota["max_active_jobs_per_subject"],
            context="jobs_quota.max_active_jobs_per_subject",
        ),
    )
    quota_retry_after = _positive_int_env_override(
        "DUTCHBAY_JOBS_QUOTA_RETRY_AFTER_SECONDS",
        _require_positive_int(
            quota["quota_retry_after_seconds"],
            context="jobs_quota.quota_retry_after_seconds",
        ),
    )
    max_audit_ledger_bytes = _non_negative_int_env_override(
        "DUTCHBAY_JOBS_AUDIT_MAX_BYTES",
        _require_non_negative_int(
            audit["max_audit_ledger_bytes"],
            context="jobs_audit.max_audit_ledger_bytes",
        ),
    )
    default_audit_read_limit = _positive_int_env_override(
        "DUTCHBAY_JOBS_AUDIT_DEFAULT_LIMIT",
        _require_positive_int(
            audit["default_audit_read_limit"],
            context="jobs_audit.default_audit_read_limit",
        ),
    )
    max_audit_read_limit = _positive_int_env_override(
        "DUTCHBAY_JOBS_AUDIT_MAX_LIMIT",
        _require_positive_int(
            audit["max_audit_read_limit"],
            context="jobs_audit.max_audit_read_limit",
        ),
    )
    if default_audit_read_limit > max_audit_read_limit:
        raise ValueError(
            "jobs_audit.default_audit_read_limit "
            f"({default_audit_read_limit}) must be <= max_audit_read_limit "
            f"({max_audit_read_limit})"
        )
    login_attempts = _positive_int_env_override(
        "DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS",
        _require_positive_int(
            login["max_failed_attempts"],
            context="login_rate_limit.max_failed_attempts",
        ),
    )
    login_window = _positive_float_env_override(
        "DUTCHBAY_LOGIN_WINDOW_SECONDS",
        _require_positive_float(
            login["window_seconds"], context="login_rate_limit.window_seconds"
        ),
    )
    login_max_keys = _positive_int_env_override(
        "DUTCHBAY_LOGIN_MAX_TRACKED_KEYS",
        _require_positive_int(
            login["max_tracked_keys"], context="login_rate_limit.max_tracked_keys"
        ),
    )
    raw_per_ip = login.get("max_failed_attempts_per_ip")
    base_per_ip = (
        _require_positive_int(
            raw_per_ip, context="login_rate_limit.max_failed_attempts_per_ip"
        )
        if raw_per_ip is not None
        else login_attempts
    )
    login_attempts_per_ip = _positive_int_env_override(
        "DUTCHBAY_LOGIN_MAX_FAILED_ATTEMPTS_PER_IP",
        base_per_ip,
    )
    return ServingSecurityLimits(
        max_num_turbines=max_turb,
        max_hub_height_m=max_hub,
        max_active_jobs_per_subject=max_active_jobs,
        quota_retry_after_seconds=quota_retry_after,
        max_audit_ledger_bytes=max_audit_ledger_bytes,
        default_audit_read_limit=default_audit_read_limit,
        max_audit_read_limit=max_audit_read_limit,
        login_max_failed_attempts=login_attempts,
        login_window_seconds=login_window,
        login_max_tracked_keys=login_max_keys,
        login_max_failed_attempts_per_ip=login_attempts_per_ip,
    )


def _float_env(name: str, default: float) -> float:
    """Read a float from the environment, falling back to ``default``."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _int_env(name: str, default: int) -> int:
    """Read an int from the environment, falling back to ``default``."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


#: Wall-clock ceiling (seconds) for the synchronous ``/cases*`` compute routes. Bounds the
#: client wait and frees the request on a pathological hang. Generous by default so a normal
#: run — including the report routes' tornado + Morris sweeps — never trips it. NOTE: the
#: underlying worker thread cannot be force-cancelled (see
#: :func:`app.api.main._run_with_timeout`), so the ceiling bounds the client wait, not the
#: computation itself.
SYNC_ROUTE_TIMEOUT_SECONDS = _float_env("DUTCHBAY_SYNC_ROUTE_TIMEOUT", 120.0)

#: Max concurrent synchronous ``/cases*`` computations. Because a timed-out compute keeps
#: running on its worker thread (see :func:`app.api.main._run_with_timeout`), it continues to
#: count against this bound until it actually finishes — so a slow client cannot accumulate
#: unbounded background compute (the bound a timeout alone would otherwise defeat). When every
#: slot is occupied the route sheds load with ``503`` rather than queueing. ``<= 0`` disables
#: the explicit bound (falling back to the threadpool's own limiter).
SYNC_ROUTE_MAX_CONCURRENCY = _int_env("DUTCHBAY_SYNC_ROUTE_MAX_CONCURRENCY", 8)
