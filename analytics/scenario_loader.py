"""Universal scenario configuration loader for v13/v14 compatibility.

Responsibilities:
- Load YAML and JSON config files.
- Perform light structural checks only; no over-eager schema enforcement.
- Provide a strict FX resolver used by tests and higher layers.

Deliberate design:
- This loader does not require v14-only sections such as ``debt`` or
  ``generation``. Those rules live with the financial core and validators.
- Explicit FX configs are validated when ``_resolve_fx`` is used.
- The loader does not silently invent FX when the caller asks for it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from analytics.aep_provenance import (
    enforce_aep_provenance,
    register_scenario_approved_sources,
)
from analytics.aep_reconciliation import (
    fill_figures_from_study,
    reconcile_capacity_factor_with_bankable_aep,
)
from analytics.conditions_precedent import validate_conditions_precedent
from analytics.development_readiness import validate_development_readiness
from analytics.evidence_register import validate_evidence_register
from analytics.feasibility_sections import validate_feasibility_sections
from analytics.loader.aep_loader import builtin_approved_sources_manifest
from analytics.loader.unique_keys import (
    DuplicateKeyError,
    load_unique_json,
    load_unique_yaml,
)

logger = logging.getLogger(__name__)


class ScenarioConfigError(ValueError):
    """Configuration-level error for scenario loading."""


# ---------------------------------------------------------------------------
# Core helpers
# ---------------------------------------------------------------------------


def _try_config_paths(base_path: Path) -> Path:
    """Return an existing config path, trying common suffixes when omitted.

    If ``base_path`` exists as-is, it is returned immediately. Otherwise, when
    the user did not provide a suffix, ``.yaml``, ``.yml``, and ``.json`` are
    tried in that order.
    """
    if base_path.exists():
        return base_path

    if base_path.suffix:
        raise FileNotFoundError(f"Scenario config not found: {base_path}")

    candidates = [
        base_path.with_suffix(".yaml"),
        base_path.with_suffix(".yml"),
        base_path.with_suffix(".json"),
    ]

    for candidate in candidates:
        if candidate.exists():
            logger.debug("Inferred config path: %s from %s", candidate, base_path)
            return candidate

    tried = ", ".join(str(candidate) for candidate in candidates)
    raise FileNotFoundError(f"Scenario config not found: {base_path} (tried: {tried})")


class _DispatchLexicalLoader(yaml.SafeLoader):
    """Diagnostic timestamp-preserving view; never mutate the global resolver."""


def _timestamp_lexeme(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    if not isinstance(node, yaml.ScalarNode):
        raise yaml.constructor.ConstructorError(
            None, None, "expected a scalar timestamp", node.start_mark
        )
    return loader.construct_scalar(node)


_DispatchLexicalLoader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp_lexeme)


def _legacy_hourly_timestamp(raw: Any, parsed: Any) -> Any:
    if type(raw) is not str or type(parsed) is not datetime:
        return raw
    # Use the actual SafeLoader grammar, including its terminal-LF semantics.
    # The native constructor has already validated the date and offset.
    match = yaml.constructor.SafeConstructor.timestamp_regexp.match(raw)
    if match is None or any(c != "0" for c in (match.group("fraction") or "")[6:]):
        return raw
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return parsed
    return raw


def _load_yaml_preserving_dispatch_times(source: str) -> Any:
    data = load_unique_yaml(source)
    if not isinstance(data, dict):
        return data
    block = data.get("chronological_dispatch")
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return data
    inputs = block.get("inputs")
    if not isinstance(inputs, dict) or "timestamps_utc" not in inputs:
        return data
    loader = _DispatchLexicalLoader(source)
    try:
        lexical = loader.get_single_data()
    finally:
        loader.dispose()
    timestamps = lexical["chronological_dispatch"]["inputs"]["timestamps_utc"]
    # Only YAML's own losslessly parsed hourly datetimes may recover legacy
    # spellings (e.g. unpadded dates). Quoted strings and quarter-hour inputs
    # retain their original lexical contract. Never restore truncated precision.
    parsed = inputs["timestamps_utc"]
    if (
        type(inputs.get("step_h")) in (int, float)
        and inputs["step_h"] == 1.0
        and isinstance(parsed, list)
        and isinstance(timestamps, list)
        and len(parsed) == len(timestamps)
    ):
        timestamps = [
            _legacy_hourly_timestamp(raw, value)
            for raw, value in zip(timestamps, parsed, strict=True)
        ]
    # Copy before replacement, so YAML aliases do not change other fields.
    data = dict(data)
    data["chronological_dispatch"] = {
        **block,
        "inputs": {**inputs, "timestamps_utc": timestamps},
    }
    return data


def _load_raw_config(
    path: Path, *, verified_bytes: bytes | None = None
) -> dict[str, Any]:
    """Load a raw scenario mapping from the path or caller-verified exact bytes."""
    resolved_path = _try_config_paths(path)
    suffix = resolved_path.suffix.lower()
    if verified_bytes is not None and type(verified_bytes) is not bytes:
        raise ScenarioConfigError("verified scenario bytes must be exact bytes")
    if suffix not in {".yml", ".yaml", ".json"}:
        raise ScenarioConfigError(
            f"Unsupported scenario config extension '{suffix}' for {resolved_path}"
        )
    if verified_bytes is None:
        source_text = resolved_path.read_text(encoding="utf-8")
    else:
        try:
            source_text = verified_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ScenarioConfigError("scenario verified bytes are not UTF-8") from exc
    try:
        data = (
            _load_yaml_preserving_dispatch_times(source_text)
            if suffix in {".yml", ".yaml"}
            else load_unique_json(source_text)
        )
    except DuplicateKeyError as exc:
        raise ScenarioConfigError(f"{resolved_path}: {exc}") from exc

    if data is None:
        raise ScenarioConfigError(f"Empty configuration in file: {resolved_path}")

    if not isinstance(data, dict):
        raise ScenarioConfigError(
            f"Expected a mapping at top level of {resolved_path}, "
            f"got {type(data).__name__}"
        )

    return data


def _ensure_meta_source(cfg: dict[str, Any], path: Path) -> None:
    """Attach a lightweight ``meta.source_path`` breadcrumb when absent."""
    meta = cfg.setdefault("meta", {})
    if not isinstance(meta, dict):
        raise ScenarioConfigError("Expected 'meta' to be a mapping when provided")
    meta.setdefault("source_path", str(path))


# ---------------------------------------------------------------------------
# FX handling
# ---------------------------------------------------------------------------


def _resolve_fx(config: dict[str, Any]) -> dict[str, float]:
    """Resolve FX configuration into a normalized mapping.

    Contract enforced by tests:
    - missing ``fx`` raises ``ValueError``;
    - scalar ``fx`` raises ``ValueError``;
    - mapping ``fx`` must contain ``start_lkr_per_usd``;
    - ``annual_depr`` is optional and defaults to 0.0.
    """
    if "fx" not in config:
        raise ValueError(
            "FX configuration missing; expected 'fx.start_lkr_per_usd' mapping"
        )

    fx_cfg = config["fx"]

    if isinstance(fx_cfg, (int, float)):
        raise ValueError(
            "Scalar 'fx' not supported; use mapping with "
            "'start_lkr_per_usd' and 'annual_depr'"
        )

    if not isinstance(fx_cfg, dict):
        raise ValueError(
            "FX configuration must be a mapping with "
            "'start_lkr_per_usd' and optional 'annual_depr'"
        )

    if "start_lkr_per_usd" not in fx_cfg:
        raise ValueError(
            "FX configuration missing; expected 'fx.start_lkr_per_usd' mapping"
        )

    try:
        start = float(fx_cfg["start_lkr_per_usd"])
    except (TypeError, ValueError) as exc:
        raise ValueError("fx.start_lkr_per_usd must be a valid number") from exc

    try:
        annual = float(fx_cfg.get("annual_depr", 0.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("fx.annual_depr must be a valid number if provided") from exc

    # When an explicit config-driven FX source block is present, validate it through
    # the FX routine: this enforces the mode contract and the cross-assert that
    # fx.start_lkr_per_usd == fx.source.pinned_rate (single source of truth, no drift
    # between the two). Scenarios without a source block keep the legacy contract.
    if isinstance(fx_cfg.get("source"), dict):
        from analytics.fx.fx_fetch import FXRequestConfig

        FXRequestConfig.from_scenario(config)

    result = {
        "start_lkr_per_usd": start,
        "annual_depr": annual,
    }

    logger.debug(
        "Resolved FX config: start_lkr_per_usd=%s, annual_depr=%s",
        result["start_lkr_per_usd"],
        result["annual_depr"],
    )
    return result


# ---------------------------------------------------------------------------
# Public loader
# ---------------------------------------------------------------------------


def _assert_fx_spot_consistency(config: dict[str, Any], label: str) -> None:
    """Fail loud if a scenario pins the LKR/USD spot in more than one place inconsistently.

    The same spot is read by two LIVE paths with different key precedence — the cashflow
    USD-reporting curve (``finance.cashflow_v14_fx`` reads ``fx.start_lkr_per_usd``) and the
    FX reporting block (``analytics.fx.fx_builder`` reads ``fx.rates.lkr_per_usd`` first).
    If a scenario sets ``fx.rates.lkr_per_usd``, ``fx.start_lkr_per_usd`` and
    ``fx.source.pinned_rate`` and they DISAGREE, the lender pack's headline USD economics
    and its FX curve would be computed at different rates (the #236 stale-FX class). The
    scenario YAML documents these as "cross-asserted"; enforce it here so the two sources of
    truth cannot silently diverge. No-op when fewer than two are present.
    """
    fx = config.get("fx")
    if not isinstance(fx, Mapping):
        return
    rates = fx.get("rates")
    candidates: dict[str, float] = {}
    if isinstance(rates, Mapping) and rates.get("lkr_per_usd") is not None:
        try:
            candidates["fx.rates.lkr_per_usd"] = float(rates["lkr_per_usd"])
        except (TypeError, ValueError):
            pass
    if fx.get("start_lkr_per_usd") is not None:
        try:
            candidates["fx.start_lkr_per_usd"] = float(fx["start_lkr_per_usd"])
        except (TypeError, ValueError):
            pass
    source = fx.get("source")
    if isinstance(source, Mapping) and source.get("pinned_rate") is not None:
        try:
            candidates["fx.source.pinned_rate"] = float(source["pinned_rate"])
        except (TypeError, ValueError):
            pass
    if len(candidates) < 2:
        return
    lo, hi = min(candidates.values()), max(candidates.values())
    # Relative tolerance: pinned vintages are exact equals; allow FP noise only.
    if hi - lo > 1e-6 * max(1.0, abs(hi)):
        detail = ", ".join(f"{k}={v}" for k, v in sorted(candidates.items()))
        raise ValueError(
            f"Scenario '{label}': inconsistent LKR/USD spot across FX keys ({detail}). "
            "These must be equal (cross-asserted) — the cashflow USD economics read "
            "fx.start_lkr_per_usd while the FX reporting block reads fx.rates.lkr_per_usd, "
            "so a mismatch yields a self-inconsistent lender pack."
        )


def load_scenario_config(
    path: str | Path,
    *,
    verified_bytes: bytes | None = None,
    allow_external_approved_sources: bool = True,
) -> dict[str, Any]:
    """Load and lightly normalize a scenario configuration.

    Behavior:
    - loads YAML or JSON and ensures a top-level mapping;
    - attaches ``meta.source_path`` for traceability;
    - does not enforce v14-only sections such as ``debt`` or ``generation``;
    - does not require FX unless callers explicitly ask via ``_resolve_fx``;
    - rejects scalar ``fx`` when present, preserving the no-scalar-FX policy.
    - when external approved sources are disabled, validates AEP provenance only against
      the immutable code-owned built-in source manifest.
    """
    config_path = Path(path)
    if type(allow_external_approved_sources) is not bool:
        raise ScenarioConfigError(
            "allow_external_approved_sources must be an exact boolean"
        )
    cfg = _load_raw_config(config_path, verified_bytes=verified_bytes)
    _ensure_meta_source(cfg, config_path)

    fx_cfg = cfg.get("fx")
    if isinstance(fx_cfg, (int, float)):
        raise ValueError(
            "Invalid FX configuration: scalar 'fx' not supported; "
            "expected mapping with 'start_lkr_per_usd' and 'annual_depr'"
        )
    # The USD opex FX reference belongs to the override gateways (#1578 N-4). A call-time
    # import keeps the loader off finance at module level (the #36 boundary guard).
    from finance.cashflow_v14_params import refuse_authored_usd_fx_reference

    refuse_authored_usd_fx_reference(cfg, str(config_path))

    # The wake loss, and any energy that follows from it, comes from the output of the study
    # the scenario names, never from a typed-in copy. A study of another plant, or a different stated figure, is refused.
    fill_figures_from_study(cfg, str(config_path))

    # An AUTHORED scenario's capacity_mw × capacity_factor (the engine's revenue basis)
    # must reconcile with any bankable net AEP it also declares — caught here at load
    # time, NOT on every derived run, so deliberate sensitivity/Monte-Carlo perturbations
    # of capacity_factor (which pass in-memory dicts, never re-loaded) are unaffected.
    reconcile_capacity_factor_with_bankable_aep(cfg, str(config_path))

    resource = cfg.get("resource")
    power_curve = resource.get("power_curve") if isinstance(resource, dict) else None
    declared_sources_manifest = (
        power_curve.get("approved_sources_yaml")
        if isinstance(power_curve, dict)
        else None
    )
    if (
        declared_sources_manifest is not None
        and declared_sources_manifest != ""
        and not allow_external_approved_sources
    ):
        raise ScenarioConfigError(
            "external approved-sources manifests are forbidden at this execution boundary"
        )

    # Register any per-project approved AEP sources the scenario declares
    # (resource.power_curve.approved_sources_yaml) into the process-global manifest BEFORE
    # the provenance guard runs, so a project can admit its own vetted turbine/source from
    # config (ARCH-01) rather than editing the code registry. No-op (byte-identical) unless
    # the key is declared; fails loud on a missing/malformed manifest (CESSPIT). The YAML
    # path resolves relative to this scenario file.
    if allow_external_approved_sources:
        register_scenario_approved_sources(cfg, str(config_path))

    # A scenario that names a turbine power-curve source must name an APPROVED one — the
    # #18 lender-grade provenance control. No-op when no source_id is declared (graceful
    # for simplified base cases / fixtures); fails loud on an unapproved or refused
    # placeholder source. Changes no computed number (byte-identical economics).
    enforce_aep_provenance(
        cfg,
        str(config_path),
        approved_sources_manifest=(
            None
            if allow_external_approved_sources
            else builtin_approved_sources_manifest()
        ),
    )

    # Validate the assumption EVIDENCE register (#C5): every material assumption a scenario
    # declares should carry provenance {source, as_of, tier}. SOFT by default (warns, never
    # blocks) and a no-op when no register is declared; a lender-grade scenario opts in to
    # hard enforcement via its own evidence_register block. Changes no computed number.
    validate_evidence_register(cfg, str(config_path))

    # Validate the DEVELOPMENT-READINESS / E&S register (#C11): a scenario's per-workstream
    # R/A/G status (land, permits, ESIA, grid, PPA, EPC, financing). SOFT by default and a
    # no-op when none is declared; a lender-grade scenario opts in to hard enforcement.
    # Changes no computed number.
    validate_development_readiness(cfg, str(config_path))

    # Validate the CONDITIONS-PRECEDENT checklist (#616): the named first-drawdown CP line
    # items (PPA executed, ESIA approved, EPC signed, security perfected, ...) each to a
    # satisfied/waived/pending status. SOFT by default and a no-op when none is declared; a
    # lender-grade scenario opts in to hard enforcement. Changes no computed number.
    validate_conditions_precedent(cfg, str(config_path))

    # Validate the FEASIBILITY-REPORT section declarations (#616 slice 1): a scenario's
    # authored coverage of the canonical 20-section IC skeleton, each section to a
    # complete/draft/not_applicable status. SOFT by default and a no-op when none is
    # declared; an IC-grade scenario opts in to hard enforcement. Changes no computed number.
    validate_feasibility_sections(cfg, str(config_path))

    # Cross-assert the LKR/USD spot pinned under fx.rates / fx.start / fx.source so the
    # cashflow economics and the FX reporting block cannot read divergent rates.
    _assert_fx_spot_consistency(cfg, str(config_path))

    return cfg


__all__ = [
    "ScenarioConfigError",
    "load_scenario_config",
    "_resolve_fx",
]
