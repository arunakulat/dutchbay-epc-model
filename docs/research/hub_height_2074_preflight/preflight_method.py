"""HH05a read-only effective-config and full-option review preflight.

This is not Hydra composition, source admission, a production runner, or
proof of owner authority. It checks a separately composed JSON-safe bundle
against an independently approved plan digest and explicit semantic audit.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import hydra
from omegaconf import DictConfig

from analytics.emit_selection import EMIT_FLAGS, plan_emitters
from app.reports.module_ledger import load_module_role_registry

BASE_CONTROLS: dict[str, Any] = {
    "/finance/emit_all": True,
    "/finance/write_artifacts": True,
    "/finance/run_scoped": True,
    "/finance/validation_mode": "strict",
    "/finance/adapter_mode": "validate_only",
    # This preflight deliberately selects a separately run, frozen export path.
    "/finance/wind_auto_orchestrate": False,
    "/wind/analyze_trend": True,
    "/finance/lender_report/capital_structure/enabled": True,
    "/finance/lender_report/sensitivities/enabled": True,
    "/finance/lender_report/sensitivities/sobol/enabled": True,
    "/finance/lender_report/cost_storage/enabled": True,
    "/finance/lender_report/what_if_lender_risk/enabled": True,
}
EXTRA_CONTROLS = (
    "/finance/wind_assessment_json",
    "/finance/wind_export_scenario",
    "/finance/run_id",
)
WIND_MODULES = frozenset(
    {
        "wind_resource.wind_pipeline",
        "wind_resource.era5_retrieval",
        "wind_resource.crossval",
        "wind_resource.mcp",
        "analytics.wind.met_mast_transfer",
        "wind_resource.bankable_aep",
        "wind_resource.layout_optimizer",
        "wind_resource.long_term_trend",
        "wind_resource.aep_summary",
        "wind_resource.cashflow_adapter",
        "analytics.gis.shadow_flicker",
    }
)


@dataclass(frozen=True)
class ControlDecision:
    path: str
    action: Literal["enable", "retain", "exclude", "select", "blocked"]
    reason: str
    expected: Any


@dataclass(frozen=True)
class ModuleDecision:
    module: str
    action: Literal["invoke", "dependency", "not_applicable", "blocked"]
    reason: str
    invocation: str | None = None
    outputs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Review:
    git_sha: str
    config_sha256: str
    registry_sha256: str
    external_modules: tuple[str, ...]
    required_modules: tuple[str, ...]
    required_emitters: tuple[str, ...]
    additional_controls: tuple[str, ...]
    controls: tuple[ControlDecision, ...]
    modules: tuple[ModuleDecision, ...]


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {label}")
    return value


def _hex(value: Any, length: int) -> str:
    text = _text(value, "identity")
    if len(text) != length or any(c not in "0123456789abcdef" for c in text):
        raise ValueError("invalid identity")
    return text


def digest(value: Any) -> str:
    """Strict JSON-safe digest; no implicit coercion of unresolved objects."""
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"missing {label}")
    return value


def _escape(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def _leaves(value: Any, path: str = "") -> dict[str, Any]:
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("config keys must be strings")
            out.update(_leaves(child, path + "/" + _escape(key)))
        return out
    if isinstance(value, list):
        out = {}
        for i, child in enumerate(value):
            out.update(_leaves(child, path + "/" + str(i)))
        return out
    if value is None or isinstance(value, (str, bool, int, float)):
        return {path: value}
    raise ValueError("config bundle must be resolved JSON data")


def inventory(
    bundle: Mapping[str, Any],
    registry_path: Path,
    additional_controls: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Inventory every boolean/null leaf, known controls and audited additions.

    A bool/null leaf is a review candidate, NOT necessarily an opt-in. Some
    must remain off. Non-boolean modes and external dependencies need semantic
    audit; this cannot automatically discover all runtime feature switches.
    """
    leaves = _leaves(bundle)
    explicit = (
        set(BASE_CONTROLS)
        | set(EXTRA_CONTROLS)
        | {"/finance/" + flag for flag in EMIT_FLAGS}
        | set(additional_controls)
    )
    missing = explicit - leaves.keys()
    if missing:
        raise ValueError(
            "missing explicit control paths: " + ", ".join(sorted(missing))
        )
    registry = load_module_role_registry(registry_path)
    return {
        "config_sha256": digest(bundle),
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(),
        "registered_modules": sorted(registry.by_path),
        "controls": {
            k: v
            for k, v in sorted(leaves.items())
            if type(v) is bool or v is None or k in explicit
        },
    }


def review_digest(review: Review) -> str:
    return digest(asdict(review))


def check(
    bundle: Mapping[str, Any],
    registry_path: Path,
    review: Review,
    *,
    approved_review_sha256: str,
    actual_git_sha: str,
) -> dict[str, Any]:
    """Validate exact review and explicit applicable options; never execute."""
    _hex(actual_git_sha, 40)
    if review.git_sha != actual_git_sha:
        raise ValueError("code identity changed after review")
    if review_digest(review) != _hex(approved_review_sha256, 64):
        raise ValueError("review approval digest mismatch")
    inv = inventory(bundle, registry_path, review.additional_controls)
    if (
        review.config_sha256 != inv["config_sha256"]
        or review.registry_sha256 != inv["registry_sha256"]
    ):
        raise ValueError("effective configuration or registry changed after review")
    finance = _mapping(bundle.get("finance"), "effective finance config")
    scenario = _mapping(bundle.get("scenario"), "effective scenario")
    selected = inv["controls"]
    decisions = {d.path: d for d in review.controls}
    if len(decisions) != len(review.controls) or set(decisions) != set(selected):
        raise ValueError("incomplete or duplicate control dispositions")
    for path, d in decisions.items():
        _text(d.reason, "control rationale")
        if type(d.expected) is not type(selected[path]) or d.expected != selected[path]:
            raise ValueError(f"reviewed control differs: {path}")
        if d.action == "blocked":
            raise ValueError(f"blocked control: {path}")
        if d.action not in ("enable", "retain", "exclude", "select"):
            raise ValueError(f"invalid control disposition: {path}")
        if d.action == "enable" and d.expected is not True:
            raise ValueError(f"required opt-in not explicitly enabled: {path}")
        if d.action == "exclude" and d.expected is not False and d.expected is not None:
            raise ValueError(f"excluded control still selected: {path}")
    for path, required in BASE_CONTROLS.items():
        if type(selected[path]) is not type(required) or selected[path] != required:
            raise ValueError(f"mandatory setting not selected: {path}")
        if required is True and decisions[path].action != "enable":
            raise ValueError(f"mandatory opt-in lacks explicit enable decision: {path}")
    _text(finance.get("wind_assessment_json"), "frozen wind export path")
    _text(finance.get("run_id"), "unique run ID")
    if finance.get("wind_export_scenario") not in ("P50", "P75", "P90"):
        raise ValueError("explicit wind P-level required")
    # Determine actual applicability with the canonical planner, independent of
    # explicit flags (which otherwise bypass prerequisites).
    auto = {**finance, **{flag: None for flag in EMIT_FLAGS}, "emit_all": True}
    natural = plan_emitters(auto, scenario, write_artifacts=True)
    if len(set(review.required_emitters)) != len(review.required_emitters) or not set(
        review.required_emitters
    ) <= set(EMIT_FLAGS):
        raise ValueError("invalid required emitter inventory")
    required_emitters = set(review.required_emitters) | {
        k for k, d in natural.items() if d.run
    }
    for flag in EMIT_FLAGS:
        path = "/finance/" + flag
        if flag in required_emitters:
            if not natural[flag].run:
                raise ValueError(
                    f"required emitter missing prerequisites: {flag}: {natural[flag].reason}"
                )
            if finance.get(flag) is not True or decisions[path].action != "enable":
                raise ValueError(f"applicable emitter not explicitly enabled: {flag}")
        elif finance.get(flag) is not False or decisions[path].action != "exclude":
            raise ValueError(
                f"inapplicable emitter requires explicit exclusion: {flag}"
            )
    actual_plan = plan_emitters(finance, scenario, write_artifacts=True)
    if {k for k, d in actual_plan.items() if d.run} != required_emitters:
        raise ValueError("canonical emitter plan mismatch")
    registered = set(inv["registered_modules"])
    external = set(review.external_modules)
    if (
        len(external) != len(review.external_modules)
        or external & registered
        or any(not isinstance(x, str) or not x.strip() for x in external)
    ):
        raise ValueError("invalid external module inventory")
    module_ids = registered | external
    modules = {d.module: d for d in review.modules}
    if len(modules) != len(review.modules) or set(modules) != module_ids:
        raise ValueError("incomplete or duplicate module dispositions")
    required = set(review.required_modules) | WIND_MODULES
    if (
        len(set(review.required_modules)) != len(review.required_modules)
        or not required <= module_ids
    ):
        raise ValueError("unknown required module or missing mandatory wind module")
    for name, module_decision in modules.items():
        _text(module_decision.reason, "module rationale")
        if module_decision.action == "blocked":
            raise ValueError(f"blocked module: {name}")
        if module_decision.action in ("invoke", "dependency"):
            _text(module_decision.invocation, "module invocation")
            if not module_decision.outputs or any(
                not isinstance(o, str) or not o.strip() for o in module_decision.outputs
            ):
                raise ValueError(f"expected outputs missing: {name}")
        elif module_decision.action != "not_applicable" or name in required:
            raise ValueError(
                f"required module not executable or invalid disposition: {name}"
            )
    return {
        "status": "preflight_only",
        "review_sha256": approved_review_sha256,
        "git_sha": actual_git_sha,
        "config_sha256": inv["config_sha256"],
        "registry_sha256": inv["registry_sha256"],
        "registered_count": len(registered),
        "external_count": len(external),
        "control_count": len(decisions),
        "selected_emitters": sorted(required_emitters),
        "module_actions": {name: d.action for name, d in sorted(modules.items())},
        "execution_authorized": False,
    }


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate JSON key: {k}")
        result[k] = v
    return result


@hydra.main(
    version_base="1.3",
    config_path="../../../conf",
    config_name="hub_height_2074_preflight",
)
def main(cfg: DictConfig) -> None:
    """Read-only inventory CLI; emits JSON to stdout, writes nothing.

    Overrides: ``bundle=<path>`` (required), ``registry=<path>`` (default
    ``config/module_roles.yaml``) and ``additional_control=[<pointer>,...]``.
    """
    bundle_path = Path(str(cfg.bundle))
    registry = Path(str(cfg.registry))
    controls = tuple(str(c) for c in cfg.additional_control)
    bundle = _mapping(
        json.loads(bundle_path.read_text(), object_pairs_hook=_unique_pairs),
        "effective config bundle",
    )
    print(
        json.dumps(
            inventory(bundle, registry, controls),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
