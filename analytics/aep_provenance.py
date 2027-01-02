"""AEP source-provenance guard for the financed run (#18 — lender-grade).

The bankable AEP that backs a financed run derives from a turbine power curve, and a
lender requires that curve to come from an **approved, traceable source** — a certified
OEM curve or a vetted community reference — never an un-vetted or placeholder curve when
a certified one exists. ``analytics.loader.aep_loader`` already encodes that control
(``validate_config_aep_provenance`` + the ``APPROVED_SOURCES`` manifest, IEC-standard
tracking, placeholder detection), but it was **enforced only in tests** — no live
entrypoint called it, so a real run trusted whatever ``resource.power_curve.source_id``
the scenario declared. This module is the thin LIVE wrapper that folds that dormant
control into the financed path.

It mirrors :mod:`analytics.aep_reconciliation` deliberately:

- **Config-first policy** (CESSPIT / CCCDIR — never a Python literal). Resolution order::

      scenario ``aep_provenance.{enforce,require_source_id,allow_placeholder}``  →  else
      ``config/defaults.yaml`` ``defaults.aep_provenance.*``

- **Runs at AUTHORED-scenario LOAD time** (``analytics.scenario_loader``) and on authored
  configs **at the API boundary** (``api.pipeline_api``), NOT on every derived run — so
  deliberate sensitivity / Monte-Carlo perturbations (in-memory dicts, never re-loaded)
  are unaffected.

- **Pure detector**: it raises or it is a no-op; it changes no computed number, so it
  preserves byte-identical economics.

Graceful by design: a scenario that declares no ``resource.power_curve.source_id`` (a
simplified base case, a test fixture, an inline API config) is **skipped**, not rejected —
unless the policy sets ``require_source_id``. When a ``source_id`` IS present the dormant
guard fires for real: an unapproved source raises, and a placeholder source raises while a
certified OEM curve is available (the #18 lender control), unless ``allow_placeholder``.

Why a separate module and not folded into ``aep_reconciliation``: provenance (where did the
curve come from?) and reconciliation (does capacity×CF match the bankable AEP?) are
orthogonal controls with independent config knobs; keeping them apart keeps each guard's
contract and failure message single-purpose (CCCDIR).
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

import yaml

from analytics.loader.aep_loader import (
    APPROVED_SOURCES,
    IEC_STANDARDS,
    builtin_approved_sources_manifest,
    validate_config_aep_provenance,
)
from analytics.loader.unique_keys import DuplicateKeyError, load_unique_yaml

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULTS_PATH = _REPO_ROOT / "config" / "defaults.yaml"
_MAX_APPROVED_SOURCES_BYTES = 1024 * 1024  # arch01: 1 MiB safety cap for YAML manifest


class AepProvenanceError(ValueError):
    """Raised when a financed scenario's AEP source provenance is not lender-grade."""


@dataclass(frozen=True)
class ProvenancePolicy:
    """Resolved provenance-enforcement policy for a scenario.

    Attributes:
        enforce: Run the provenance guard at all (default True — it is a no-op when the
            scenario declares no source, so disabling is rarely needed).
        require_source_id: When True, a scenario that declares no
            ``resource.power_curve.source_id`` is rejected rather than skipped.
        allow_placeholder: When True, a placeholder / un-certified source is permitted even
            when a certified OEM curve exists (escape hatch for early-stage scenarios).
    """

    enforce: bool
    require_source_id: bool
    allow_placeholder: bool


def _require_strict_bool(block: Mapping[str, Any], key: str, prefix: str) -> bool:
    if key not in block:
        raise KeyError(key)
    value = block[key]
    if not isinstance(value, bool):
        raise ValueError(f"{prefix}.{key} must be a boolean; got {value!r}")
    return value


@lru_cache(maxsize=1)
def default_provenance_policy() -> ProvenancePolicy:
    """The single config-sourced provenance policy (``config/defaults.yaml``)."""
    data = load_unique_yaml(
        _DEFAULTS_PATH.read_text(encoding="utf-8"), label=_DEFAULTS_PATH
    )
    try:
        block = data["defaults"]["aep_provenance"]
        if not isinstance(block, Mapping):
            raise TypeError("defaults.aep_provenance must be a mapping")
        return ProvenancePolicy(
            enforce=_require_strict_bool(block, "enforce", "defaults.aep_provenance"),
            require_source_id=_require_strict_bool(
                block, "require_source_id", "defaults.aep_provenance"
            ),
            allow_placeholder=_require_strict_bool(
                block, "allow_placeholder", "defaults.aep_provenance"
            ),
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config/defaults.yaml missing defaults.aep_provenance "
            "{enforce, require_source_id, allow_placeholder} "
            f"({_DEFAULTS_PATH})"
        ) from exc


def _resolve_bool(block: Mapping[str, Any], key: str, fallback: bool) -> bool:
    """Read a strictly-boolean override from a scenario block, else the fallback."""
    if key not in block:
        return fallback
    return _require_strict_bool(block, key, "aep_provenance")


def resolve_provenance_policy(config: Mapping[str, Any]) -> ProvenancePolicy:
    """Resolve the provenance policy for a scenario.

    Prefers the scenario's explicit ``aep_provenance.{enforce,require_source_id,
    allow_placeholder}`` keys (each individually); falls back per-key to the single
    config-sourced default. Raises if an explicit value is not a boolean.
    """
    default = default_provenance_policy()
    block = config.get("aep_provenance")
    if not isinstance(block, Mapping):
        return default
    return ProvenancePolicy(
        enforce=_resolve_bool(block, "enforce", default.enforce),
        require_source_id=_resolve_bool(
            block, "require_source_id", default.require_source_id
        ),
        allow_placeholder=_resolve_bool(
            block, "allow_placeholder", default.allow_placeholder
        ),
    )


def _declared_source_id(config: Mapping[str, Any]) -> Any:
    """Return the raw ``resource.power_curve.source_id`` (or None if not declared).

    Returns the value verbatim — the caller validates it is a usable string — so a
    malformed non-scalar source_id (a list/dict) becomes a clean guard error rather
    than an unhashable-type ``TypeError`` inside the manifest membership test.
    """
    resource = config.get("resource")
    if not isinstance(resource, Mapping):
        return None
    power_curve = resource.get("power_curve")
    if not isinstance(power_curve, Mapping):
        return None
    source_id = power_curve.get("source_id")
    if source_id is None or source_id == "":
        return None
    return source_id


def _declared_approved_sources_yaml(config: Mapping[str, Any]) -> Any:
    """Return the raw ``resource.power_curve.approved_sources_yaml`` (or None).

    Returns the value verbatim so a malformed non-string declaration becomes a clean
    guard error in :func:`register_scenario_approved_sources` rather than a downstream
    ``TypeError`` — mirroring :func:`_declared_source_id`.
    """
    resource = config.get("resource")
    if not isinstance(resource, Mapping):
        return None
    power_curve = resource.get("power_curve")
    if not isinstance(power_curve, Mapping):
        return None
    value = power_curve.get("approved_sources_yaml")
    if value is None or value == "":
        return None
    return value


def _is_trusted_os_symlink_ancestor(ancestor: Path) -> bool:
    """Allow standard macOS OS-level root/home firmlinks (/tmp, /var, ~/Downloads)."""
    if sys.platform != "darwin":
        return False
    try:
        resolved = ancestor.resolve()
    except OSError:
        return False
    if ancestor.parent == Path("/") and resolved == Path("/private") / ancestor.name:
        return True
    home = Path.home()
    if ancestor.parent in (home, home.resolve()) and resolved.is_relative_to(
        Path("/Volumes")
    ):
        return True
    return False


def _verify_no_untrusted_symlinks(path: Path, raw_path: str, where: str) -> None:
    if path.is_symlink():
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} must not be a symlink{where}."
        )
    ancestor = path.parent
    while ancestor != ancestor.parent:
        if ancestor.is_symlink() and not _is_trusted_os_symlink_ancestor(ancestor):
            raise AepProvenanceError(
                f"resource.power_curve.approved_sources_yaml {raw_path!r} must not traverse "
                f"a symlinked directory{where}."
            )
        ancestor = ancestor.parent


def _allowed_approved_sources_roots(
    config_path: str | None, repo_root: Path | None = None
) -> tuple[Path, ...]:
    base_root = (repo_root if repo_root is not None else _REPO_ROOT).resolve()
    roots: list[Path] = [base_root]
    if config_path and not config_path.startswith("<"):
        cfg_file = Path(config_path)
        if not cfg_file.is_symlink():
            if cfg_file.is_file():
                roots.append(cfg_file.resolve().parent)
            elif cfg_file.is_dir():
                roots.append(cfg_file.resolve())
            elif cfg_file.parent.exists() and not cfg_file.parent.is_symlink():
                roots.append(cfg_file.parent.resolve())
    return tuple(roots)


def _resolve_approved_sources_path(
    raw_path: str, config_path: str | None, *, repo_root: Path | None = None
) -> Path:
    """Resolve and strictly confine ``approved_sources_yaml`` without traversal or symlinks."""
    where = f" in '{config_path}'" if config_path else ""
    if not raw_path.strip() or "\x00" in raw_path:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} must be a non-empty path{where}."
        )
    candidate = Path(raw_path)
    if ".." in candidate.parts:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} must not contain '..' "
            f"parent-directory traversal{where}."
        )

    base_root = repo_root if repo_root is not None else _REPO_ROOT
    if candidate.is_absolute():
        target = candidate
    else:
        default_target = base_root / candidate
        target = default_target
        if config_path and not config_path.startswith("<"):
            base = Path(config_path)
            cfg_dir = (
                base
                if base.is_dir()
                else base.parent if (base.is_file() or base.parent.exists()) else None
            )
            if cfg_dir is not None:
                sibling = cfg_dir / candidate
                if sibling.exists() or not default_target.exists():
                    target = sibling

    _verify_no_untrusted_symlinks(target, raw_path, where)
    resolved = target.resolve(strict=False)
    allowed_roots = _allowed_approved_sources_roots(config_path, repo_root=repo_root)
    if not any(
        resolved == root or resolved.is_relative_to(root) for root in allowed_roots
    ):
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} resolves outside "
            f"allowed repository/scenario roots{where}."
        )
    return target


def _read_approved_sources_text(path: Path, raw_path: str, where: str) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AepProvenanceError(
                f"resource.power_curve.approved_sources_yaml {raw_path!r} is declared"
                + where
                + " but does not resolve to a readable regular file."
            )
        if info.st_size > _MAX_APPROVED_SOURCES_BYTES:
            raise AepProvenanceError(
                f"resource.power_curve.approved_sources_yaml {raw_path!r} exceeds maximum "
                f"manifest size ({_MAX_APPROVED_SOURCES_BYTES} bytes){where}."
            )
        raw_bytes = os.read(fd, _MAX_APPROVED_SOURCES_BYTES + 1)
        if len(raw_bytes) > _MAX_APPROVED_SOURCES_BYTES:
            raise AepProvenanceError(
                f"resource.power_curve.approved_sources_yaml {raw_path!r} exceeds maximum "
                f"manifest size ({_MAX_APPROVED_SOURCES_BYTES} bytes){where}."
            )
        return raw_bytes.decode("utf-8")
    except FileNotFoundError as exc:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} is declared"
            + where
            + " but does not resolve to a readable file. A declared "
            "approved-sources manifest must load — refusing to silently skip it (CESSPIT)."
        ) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} could not be "
            f"read as UTF-8 YAML{where}."
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)


def _validate_project_source_entry(
    source_id: str,
    meta: Any,
    baseline_manifest: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(meta, Mapping):
        raise TypeError(
            f"Approved source {source_id!r} metadata must be a mapping; got {type(meta).__name__}"
        )
    required = ("type", "description", "iec_standard")
    missing = [k for k in required if k not in meta]
    if missing:
        raise ValueError(
            f"Approved source {source_id!r} is missing required field(s): {missing}"
        )
    if meta["iec_standard"] not in IEC_STANDARDS:
        raise ValueError(
            f"Approved source {source_id!r} names unknown IEC standard "
            f"{meta['iec_standard']!r}; valid: {sorted(IEC_STANDARDS)}"
        )
    normalized = dict(meta)
    existing = baseline_manifest.get(source_id)
    if existing is not None and normalized != dict(existing):
        raise ValueError(
            f"Approved source {source_id!r} already registered "
            "(pass overwrite=True to replace)."
        )
    return normalized


def build_scenario_approved_sources_manifest(
    config: Mapping[str, Any],
    config_path: str | None = None,
    *,
    base_manifest: Mapping[str, Any] | None = None,
    repo_root: Path | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Build a detached per-run approved-sources manifest without mutating global state.

    Validates ``resource.power_curve.approved_sources_yaml`` (when declared) with strict
    path containment, symlink rejection, UTF-8 decoding, unique-key YAML parsing, and
    built-in entry immutability, returning ``(merged_manifest, registered_ids)``.
    """
    where = f" in '{config_path}'" if config_path else ""
    seed = (
        {sid: dict(meta) for sid, meta in base_manifest.items()}
        if base_manifest is not None
        else {sid: dict(meta) for sid, meta in APPROVED_SOURCES.items()}
    )
    raw_path = _declared_approved_sources_yaml(config)
    if raw_path is None:
        return seed, []

    if not isinstance(raw_path, str):
        raise AepProvenanceError(
            "resource.power_curve.approved_sources_yaml must be a string path"
            + where
            + f"; got {type(raw_path).__name__}."
        )

    resolved = _resolve_approved_sources_path(
        raw_path, config_path, repo_root=repo_root
    )
    yaml_text = _read_approved_sources_text(resolved, raw_path, where)
    try:
        data = load_unique_yaml(yaml_text)
    except DuplicateKeyError as exc:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} could not be "
            f"read as YAML{where}: {exc}"
        ) from exc
    except (ValueError, yaml.YAMLError) as exc:
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} could not be "
            f"read as YAML{where}."
        ) from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise AepProvenanceError(
            f"resource.power_curve.approved_sources_yaml {raw_path!r} must be a mapping "
            f"of source_id -> metadata{where}; got {type(data).__name__}."
        )

    builtin = builtin_approved_sources_manifest()
    registered: list[str] = []
    for raw_id, meta in data.items():
        source_id = str(raw_id)
        try:
            # Always protect code-owned built-ins AND any already-present differing entry.
            combined_guard = {**seed, **builtin}
            normalized = _validate_project_source_entry(source_id, meta, combined_guard)
        except (TypeError, ValueError) as exc:
            raise AepProvenanceError(
                f"resource.power_curve.approved_sources_yaml {raw_path!r} could not be "
                f"loaded{where}: {exc}"
            ) from exc
        seed[source_id] = normalized
        registered.append(source_id)

    return seed, registered


def register_scenario_approved_sources(
    config: dict[str, Any],
    config_path: str | None = None,
    *,
    mutate_global: bool = False,
    repo_root: Path | None = None,
) -> list[str]:
    """Validate a scenario's ``approved_sources_yaml`` without polluting global state.

    By default (``mutate_global=False``), validates the scenario's declared manifest and
    returns the list of admitted ``source_id`` values while keeping process-global
    ``APPROVED_SOURCES`` untouched so one scenario/request cannot widen provenance
    approval for subsequent unrelated runs in the same process. :func:`enforce_aep_provenance`
    automatically resolves the detached per-scenario manifest when ``approved_sources_yaml``
    is declared on ``config``. Pass ``mutate_global=True`` only when explicit process-wide
    registration is requested.
    """
    where = f" in '{config_path}'" if config_path else ""
    merged, registered = build_scenario_approved_sources_manifest(
        config, config_path, repo_root=repo_root
    )
    if mutate_global and registered:
        for source_id in registered:
            APPROVED_SOURCES[source_id] = dict(merged[source_id])
    if registered:
        logger.debug(
            "AEP provenance: validated %d project source(s) from %s%s: %s",
            len(registered),
            _declared_approved_sources_yaml(config),
            where,
            registered,
        )
    return registered


def enforce_aep_provenance(
    config: dict[str, Any],
    config_path: str | None = None,
    *,
    approved_sources_manifest: dict[str, Any] | None = None,
    repo_root: Path | None = None,
) -> None:
    """Fail loud if a financed scenario's AEP source is not lender-grade.

    Folds the dormant ``aep_loader.validate_config_aep_provenance`` control into the live
    path. No-op when provenance enforcement is disabled by policy, or when the scenario
    declares no ``resource.power_curve.source_id`` and the policy does not require one.
    Otherwise asserts the declared source is in the approved manifest and (unless
    ``allow_placeholder``) is not a placeholder while a certified OEM curve exists.

    ``approved_sources_manifest`` narrows validation to a caller-owned detached manifest.
    This lets a held execution boundary refuse process-global sources registered by an
    earlier, unrelated scenario load.

    Raises:
        AepProvenanceError: If a required source is missing, unapproved, or a refused
            placeholder. (Wraps the loader's ``KeyError`` / ``ValueError`` with the
            offending ``config_path`` for a single, actionable failure.)
    """
    policy = resolve_provenance_policy(config)
    where = f" in '{config_path}'" if config_path else ""

    if not policy.enforce:
        logger.debug("AEP provenance enforcement disabled by policy%s", where)
        return

    source_id = _declared_source_id(config)
    if source_id is None:
        if policy.require_source_id:
            raise AepProvenanceError(
                "Scenario declares no resource.power_curve.source_id"
                + where
                + ", but aep_provenance.require_source_id is set — a lender-grade run "
                "must name an approved AEP source (see analytics.loader.aep_loader."
                "APPROVED_SOURCES)."
            )
        logger.debug(
            "AEP provenance: no resource.power_curve.source_id%s; skipped (not required).",
            where,
        )
        return

    if not isinstance(source_id, str):
        # A non-scalar source_id would crash the manifest membership test with an
        # unhashable-type TypeError that escapes the except below; reject it cleanly.
        raise AepProvenanceError(
            "resource.power_curve.source_id must be a string"
            + where
            + f"; got {type(source_id).__name__} — a malformed AEP source cannot be "
            "provenance-checked."
        )

    effective_manifest = approved_sources_manifest
    if (
        effective_manifest is None
        and _declared_approved_sources_yaml(config) is not None
    ):
        effective_manifest, _ = build_scenario_approved_sources_manifest(
            config, config_path, repo_root=repo_root
        )

    try:
        block = validate_config_aep_provenance(
            config,
            manifest=effective_manifest,
            allow_placeholder=policy.allow_placeholder,
        )
    except (KeyError, ValueError) as exc:
        # KeyError/ValueError carry the manifest/placeholder detail; re-raise as the
        # module's own error type with the offending config for an actionable message.
        raise AepProvenanceError(
            f"AEP source provenance is not lender-grade{where}: {exc}"
        ) from exc

    logger.debug(
        "AEP provenance OK%s: source=%s type=%s placeholder=%s",
        where,
        block.get("aep_source_id"),
        block.get("source_type"),
        block.get("is_placeholder"),
    )


__all__ = [
    "AepProvenanceError",
    "ProvenancePolicy",
    "build_scenario_approved_sources_manifest",
    "default_provenance_policy",
    "resolve_provenance_policy",
    "register_scenario_approved_sources",
    "enforce_aep_provenance",
]
