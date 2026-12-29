"""Which optional emitters a ``run_full_pipeline_v14`` run writes (#1756).

Each emitter has its own ``emit_*`` switch in ``conf/run_full_pipeline_v14.yaml``. ``emit_all``
turns them all on at once. The rules:

- A switch set explicitly (``true`` or ``false``) wins over ``emit_all``. So
  ``emit_all=true emit_grid_screen=false`` runs everything except grid screening.
- A switch left unset (``null``) follows ``emit_all``, which is on by default (owner ruling,
  2026-11-16: the analyses run for every scenario unless switched off). ``emit_all=false``
  with every switch unset runs no emitter, as before this module.
- Under ``emit_all``, an emitter whose inputs the run does not have is not run, and the plan
  records why: no ``monte_carlo.parameters`` the Monte Carlo engine can read, no
  ``interaction_grid`` block and fewer than two of the general sensitivity drivers, no
  well-formed ``tech_comparison`` block (a mapping whose ``scenarios`` list holds
  ``{label, config}`` entries naming files that exist), or no grid block with
  ``study_enabled: true``.
- The CLI writes the run's figures before any emitter runs. An emitter that ran under
  ``emit_all`` and raised is recorded as ``failed`` with its error under
  ``result['emitters']`` and logged as an error; the run still completes.
- An emitter switched on explicitly is always attempted, and its failure stops the run
  (``FRAMEWORK-02``), as it did before this module.

The Monte Carlo parameters are read with the engine's own parser, and the ``tech_comparison``
block is checked by the emitter's own rules. The other applicability checks look only for the
presence of an emitter's inputs; a declared but malformed block is the emitter's to refuse. The lender guards in
the emitters themselves (the capital-risk report's trial floor and forced fail-loud Monte Carlo)
are untouched.

``EMIT_FLAGS`` lists every ``emit_*`` switch. A lint test ties it to the switches the CLI reads
and the conf declares, so a new emitter cannot be left out of ``emit_all``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

#: Every optional emitter switch, in the order the CLI runs them.
EMIT_FLAGS: Tuple[str, ...] = (
    "emit_executive_workbook",
    "emit_capital_risk_report",
    "emit_interaction_grid",
    "emit_tech_comparison",
    "emit_grid_screen",
    "emit_project_accounting",
    "emit_risk_debt",
    "emit_joint_spv",
    "emit_shared_bess",
    "emit_ann_c_joint",
    "emit_yield_consistency",
    "emit_feasibility_contract_projection",
    "emit_fx_report",
    "emit_feasibility_annexures",
    "emit_bankability_pack",
    "emit_gis_visual_plates",
    "emit_lender_report",
)

#: Plan statuses. ``failed`` is set by the CLI, not the plan: an emitter that ran under
#: ``emit_all`` and raised.
STATUS_RUN = "run"
STATUS_NOT_RUN = "not_run"
STATUS_OFF = "off"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class EmitterDecision:
    """One emitter's decision: whether it runs, and why."""

    flag: str
    run: bool
    status: str
    source: str
    reason: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        """Return the decision as a JSON-ready mapping."""
        out: Dict[str, Any] = {"status": self.status, "source": self.source}
        if self.reason is not None:
            out["reason"] = self.reason
        return out


def _get(cfg: Any, key: str) -> Any:
    getter = getattr(cfg, "get", None)
    if getter is None:
        raise TypeError(f"run config must be a mapping; got {type(cfg).__name__}")
    return getter(key, None)


def _switch(cfg: Any, key: str) -> Optional[bool]:
    """Return an explicit switch value, or ``None`` when the switch is unset."""
    value = _get(cfg, key)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    raise ValueError(f"{key} must be true, false or null; got {value!r}")


#: ``emit_all`` when the run config leaves it unset. On, by the owner's ruling of 2026-11-16.
EMIT_ALL_DEFAULT = True


def emit_all_requested(cfg: Any) -> bool:
    """Return the ``emit_all`` switch (:data:`EMIT_ALL_DEFAULT` when unset)."""
    value = _switch(cfg, "emit_all")
    return EMIT_ALL_DEFAULT if value is None else value


def _needs_monte_carlo_parameters(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    mc = scenario.get("monte_carlo")
    if not (isinstance(mc, Mapping) and mc.get("parameters")):
        return "the scenario declares no monte_carlo.parameters to sample"
    # Read the parameters with the Monte Carlo engine's own parser before the run, so a block
    # the engine would refuse is listed with the engine's reason instead of failing the run
    # after the figures (FRAMEWORK-02 pre-flight). Imported here to keep the engine off the
    # CLI's import path when no Monte Carlo is planned.
    from analytics.mc.engine import MonteCarloEngine

    # Any parser error is listed, not only MonteCarloConfigError: a non-numeric bound such as
    # ``low: null`` reaches ``float(...)`` and raises TypeError or ValueError, and a default run
    # must still complete (owner ruling 2026-11-16 07:15Z).
    try:
        names, _, kinds, _, _ = MonteCarloEngine._extract_param_definitions(scenario)
        MonteCarloEngine._refuse_native_capex_conflicts(scenario, names, kinds)
        MonteCarloEngine._refuse_bare_capex_on_full_scenario(scenario, names)
    except Exception as exc:  # noqa: BLE001 - listed with its reason, never silent
        return (
            "the Monte Carlo engine cannot read monte_carlo.parameters: "
            f"{type(exc).__name__}: {exc}"
        )
    return None


def _needs_interaction_grid(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    if isinstance(scenario.get("interaction_grid"), Mapping):
        return None
    if scenario.get("interaction_grid") is not None:
        return "the scenario's interaction_grid block is not a mapping"
    # Without a block the general ranges apply (#2698). Imported here to keep the engine off
    # the CLI's import path when no grid is planned.
    from analytics.sensitivity.general_grid import why_not_applicable

    return why_not_applicable(scenario)


def _needs_tech_comparison_scenarios(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    """Check the whole ``tech_comparison`` block's shape, as the emitter would.

    Every malformed shape is listed with its reason rather than raised: this check also runs
    before the finance run, and a default run must still write its figures (owner ruling
    2026-11-16 07:15Z). The rules are those of
    :func:`app.reports.tech_comparison_emit.resolve_tech_comparison_scenarios`, which is not
    imported here so that the report stack stays off the CLI's import path; a test holds the
    two to the same verdicts.
    """
    block = _get(cfg, "tech_comparison")
    if block is None:
        return "the run config lists no tech_comparison.scenarios"
    # OmegaConf's DictConfig is a Mapping; its ListConfig is not, and ListConfig.get takes an
    # index, so a list-shaped block must be refused before any .get (#1760 domain D-1).
    if not isinstance(block, Mapping):
        return (
            "tech_comparison must be a mapping with a scenarios list; "
            f"got {type(block).__name__}"
        )
    entries = block.get("scenarios", None)
    if entries is None:
        return "the run config lists no tech_comparison.scenarios"
    if isinstance(entries, (str, bytes, Mapping)) or not isinstance(entries, Sequence):
        return (
            "tech_comparison.scenarios must be a list of {label, config} entries; "
            f"got {type(entries).__name__}"
        )
    if not len(entries):
        return "the run config lists no tech_comparison.scenarios"
    for i, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            return (
                f"tech_comparison.scenarios[{i}] must be a mapping with 'label' and "
                f"'config'; got {type(entry).__name__}"
            )
        label = entry.get("label", None)
        if not isinstance(label, str) or not label:
            return f"tech_comparison.scenarios[{i}] must declare a non-empty 'label'"
        config = entry.get("config", None)
        if not isinstance(config, str) or not config:
            return f"tech_comparison.scenarios[{i}] ('{label}') must declare a 'config' path"
        if not Path(config).exists():
            return (
                f"tech_comparison.scenarios[{i}] ('{label}') config path does not exist: "
                f"{config}"
            )
    return None


def _needs_enabled_grid_study(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    grid = scenario.get("grid")
    if isinstance(grid, Mapping) and grid.get("study_enabled") is True:
        return None
    return "the scenario declares no grid block with study_enabled: true"


def _needs_internal_risk_request(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    request = _get(cfg, "risk_debt_request")
    directory = _get(cfg, "risk_debt_annexure_dir")
    if not isinstance(request, str) or not request.strip():
        return "no explicit internal risk_debt_request JSON supplied"
    if not isinstance(directory, str) or not directory.strip():
        return "no explicit private risk_debt_annexure_dir supplied"
    return None


def _needs_joint_spv_request(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    if (
        not isinstance(_get(cfg, "joint_spv_request"), str)
        or not _get(cfg, "joint_spv_request").strip()
    ):
        return "no explicit joint_spv_request JSON supplied"
    if (
        not isinstance(_get(cfg, "joint_spv_annexure_dir"), str)
        or not _get(cfg, "joint_spv_annexure_dir").strip()
    ):
        return "no explicit private joint_spv_annexure_dir supplied"
    return None


def _needs_shared_bess_request(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    if (
        not isinstance(_get(cfg, "shared_bess_request"), str)
        or not _get(cfg, "shared_bess_request").strip()
    ):
        return "no explicit shared_bess_request JSON supplied"
    if (
        not isinstance(_get(cfg, "shared_bess_annexure_dir"), str)
        or not _get(cfg, "shared_bess_annexure_dir").strip()
    ):
        return "no explicit private shared_bess_annexure_dir supplied"
    return None


def _needs_ann_c_joint_plan(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    block = _get(cfg, "ann_c_joint")
    getter = getattr(block, "get", None)
    plan = getter("plan", None) if getter is not None else None
    directory = getter("directory", None) if getter is not None else None
    if not isinstance(plan, str) or not plan.strip():
        return "no explicit ann_c_joint.plan (module:function) supplied"
    if not isinstance(directory, str) or not directory.strip():
        return "no explicit private ann_c_joint.directory supplied"
    return None


def _needs_yield_consistency_opt_in(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    block = _get(cfg, "yield_consistency")
    getter = getattr(block, "get", None)
    if (
        isinstance(block, Mapping)
        and getter is not None
        and getter("enabled", False) is True
    ):
        return None
    return "yield_consistency.enabled is not true (opt-in certificate emitter)"


def _needs_feasibility_contract_projection_opt_in(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    block = _get(cfg, "feasibility_contract_projection")
    getter = getattr(block, "get", None)
    if (
        isinstance(block, Mapping)
        and getter is not None
        and getter("enabled", False) is True
    ):
        return None
    return (
        "feasibility_contract_projection.enabled is not true "
        "(opt-in contract projection emitter)"
    )


def _needs_fx_report_opt_in(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    block = _get(cfg, "fx_report")
    getter = getattr(block, "get", None)
    if (
        isinstance(block, Mapping)
        and getter is not None
        and getter("enabled", False) is True
    ):
        return None
    return "fx_report.enabled is not true (opt-in FX report emitter)"


def _needs_feasibility_annexures_opt_in(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    block = _get(cfg, "feasibility_annexures")
    getter = getattr(block, "get", None)
    if (
        isinstance(block, Mapping)
        and getter is not None
        and getter("enabled", False) is True
    ):
        return None
    return (
        "feasibility_annexures.enabled is not true "
        "(opt-in feasibility annexure bundle emitter)"
    )


def _needs_bankability_pack_opt_in(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    cfg_block = _get(cfg, "bankability_pack")
    cfg_getter = getattr(cfg_block, "get", None)
    if isinstance(cfg_block, Mapping) and cfg_getter is not None:
        cfg_enabled = cfg_getter("enabled", None)
        if cfg_enabled is False:
            return (
                "bankability_pack.enabled is false in run config "
                "(opt-in unified bankability pack emitter)"
            )
        if cfg_enabled is True:
            return None
    scen_block = _get(scenario, "bankability_pack")
    scen_getter = getattr(scen_block, "get", None)
    if (
        isinstance(scen_block, Mapping)
        and scen_getter is not None
        and scen_getter("enabled", False) is True
    ):
        return None
    return (
        "bankability_pack.enabled is not true "
        "(opt-in unified bankability pack emitter)"
    )


def _needs_gis_visual_plates_opt_in(
    scenario: Mapping[str, Any], cfg: Any
) -> Optional[str]:
    cfg_block = _get(cfg, "gis_visual_emitter")
    if cfg_block is not None and not isinstance(cfg_block, Mapping):
        raise ValueError(
            f"gis_visual_emitter must be a mapping; got {type(cfg_block).__name__}"
        )
    if isinstance(cfg_block, Mapping):
        cfg_enabled = cfg_block.get("enabled", None)
        if cfg_enabled is not None and type(cfg_enabled) is not bool:
            raise ValueError(
                f"gis_visual_emitter.enabled must be a boolean; got {cfg_enabled!r}"
            )
        if cfg_enabled is False:
            return (
                "gis_visual_emitter.enabled is false in run config "
                "(opt-in DBPL-02 GIS visual plates emitter)"
            )
        if cfg_enabled is True:
            return None
    scen_block = _get(scenario, "gis_visual_emitter")
    if scen_block is not None and not isinstance(scen_block, Mapping):
        raise ValueError(
            f"gis_visual_emitter must be a mapping; got {type(scen_block).__name__}"
        )
    if isinstance(scen_block, Mapping):
        scen_enabled = scen_block.get("enabled", False)
        if type(scen_enabled) is not bool:
            raise ValueError(
                f"gis_visual_emitter.enabled must be a boolean; got {scen_enabled!r}"
            )
        if scen_enabled is True:
            return None
    return (
        "gis_visual_emitter.enabled is not true "
        "(opt-in DBPL-02 GIS visual plates emitter)"
    )


def _always(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    return None


#: For each switch, a check that returns ``None`` when the run has the emitter's inputs, or the
#: reason it does not.
def _needs_accounting_request(scenario: Mapping[str, Any], cfg: Any) -> Optional[str]:
    req = _get(cfg, "project_accounting_request")
    out = _get(cfg, "project_accounting_annexure_dir")
    if not isinstance(req, str) or not req.strip():
        return "explicit project_accounting_request and private annexure directory required"
    if not isinstance(out, str) or not out.strip():
        return "explicit project_accounting_request and private annexure directory required"
    return None


APPLICABILITY: Dict[str, Callable[[Mapping[str, Any], Any], Optional[str]]] = {
    "emit_executive_workbook": _always,
    "emit_capital_risk_report": _needs_monte_carlo_parameters,
    # The combined lender report (#1752) lists any section it cannot build, with its reason,
    # so it applies to every run with figures.
    "emit_lender_report": _always,
    "emit_interaction_grid": _needs_interaction_grid,
    "emit_tech_comparison": _needs_tech_comparison_scenarios,
    "emit_grid_screen": _needs_enabled_grid_study,
    "emit_project_accounting": _needs_accounting_request,
    "emit_risk_debt": _needs_internal_risk_request,
    "emit_joint_spv": _needs_joint_spv_request,
    "emit_shared_bess": _needs_shared_bess_request,
    "emit_ann_c_joint": _needs_ann_c_joint_plan,
    "emit_yield_consistency": _needs_yield_consistency_opt_in,
    "emit_feasibility_contract_projection": (
        _needs_feasibility_contract_projection_opt_in
    ),
    "emit_fx_report": _needs_fx_report_opt_in,
    "emit_feasibility_annexures": _needs_feasibility_annexures_opt_in,
    "emit_bankability_pack": _needs_bankability_pack_opt_in,
    "emit_gis_visual_plates": _needs_gis_visual_plates_opt_in,
}


WRITE_ARTIFACTS_OFF_REASON = (
    "write_artifacts is false, so emit_all writes no files; switch an emitter on by name"
    " to write it"
)


def plan_emitters(
    cfg: Any,
    scenario: Optional[Mapping[str, Any]] = None,
    *,
    write_artifacts: bool = True,
) -> Dict[str, EmitterDecision]:
    """Decide which emitters run.

    Args:
        cfg: The run config (``DictConfig`` or mapping).
        scenario: The effective scenario mapping. Required when ``emit_all`` is on, any
            switch is unset and ``write_artifacts`` is true, because applicability is read
            from it; ignored otherwise.
        write_artifacts: Whether the run writes files (#1760 assurance L-1). When false,
            ``emit_all`` switches nothing on: every unset switch is listed as not run with
            :data:`WRITE_ARTIFACTS_OFF_REASON`, so a run that writes no figures writes no
            report either. A switch set by name still runs, as before #1756.

    Returns:
        One :class:`EmitterDecision` per entry in :data:`EMIT_FLAGS`, in that order.
    """
    emit_all = emit_all_requested(cfg)
    plan: Dict[str, EmitterDecision] = {}
    for flag in EMIT_FLAGS:
        explicit = _switch(cfg, flag)
        if explicit is not None:
            plan[flag] = EmitterDecision(
                flag=flag,
                run=explicit,
                status=STATUS_RUN if explicit else STATUS_OFF,
                source="explicit",
            )
            continue
        if not emit_all:
            plan[flag] = EmitterDecision(
                flag=flag, run=False, status=STATUS_OFF, source="default"
            )
            continue
        if not write_artifacts:
            plan[flag] = EmitterDecision(
                flag=flag,
                run=False,
                status=STATUS_NOT_RUN,
                source="emit_all",
                reason=WRITE_ARTIFACTS_OFF_REASON,
            )
            continue
        if scenario is None:
            raise ValueError(
                "emit_all needs the effective scenario to decide which emitters apply"
            )
        # Any error from an applicability check is listed with its reason, not raised: the
        # plan is read before the finance run, and a default run must still write its figures
        # (owner ruling 2026-11-16 07:15Z). An OmegaConf interpolation that cannot resolve, for
        # example, raises on first read (#1760 domain D-2 at 7c595118).
        try:
            reason = APPLICABILITY[flag](scenario, cfg)
        except Exception as exc:  # noqa: BLE001 - listed with its reason, never silent
            reason = (
                f"the run config's inputs for {flag} cannot be read: "
                f"{type(exc).__name__}: {exc}"
            )
        plan[flag] = EmitterDecision(
            flag=flag,
            run=reason is None,
            status=STATUS_RUN if reason is None else STATUS_NOT_RUN,
            source="emit_all",
            reason=reason,
        )
    return plan


def plan_report(plan: Mapping[str, EmitterDecision]) -> Dict[str, Dict[str, Any]]:
    """Return the plan as the JSON block a run records under ``result['emitters']``."""
    return {flag: decision.as_dict() for flag, decision in plan.items()}


#: Actual runtime execution status for an emitter that ran and wrote its artifacts (#2033).
STATUS_SUCCEEDED = "succeeded"

#: Keys that belong strictly in ``conf/run_full_pipeline_v14.yaml``, never nested inside a
#: scenario YAML (#2033, CAMP-07).
RUN_LEVEL_ONLY_KEYS: Tuple[str, ...] = (
    "emit_all",
    "tech_comparison",
    "lender_report",
    "capital_risk_report",
    "interaction_grid_report",
    "grid_screen_report",
    "executive_workbook_path",
    "yield_consistency",
    "feasibility_contract_projection",
    "fx_report",
    "feasibility_annexures",
    *EMIT_FLAGS,
)

#: Canonical opt-in lender report annexures (#2033, CAMP-07).
OPT_IN_ANNEXURES: Tuple[str, ...] = (
    "capital_structure",
    "sensitivities",
    "cost_storage",
    "what_if_lender_risk",
)

#: Emitters that consume or produce the shared Monte Carlo object (#2033, CAMP-07).
_COHORT_CONTENT_PREFIX = "dutchbay.mc.cohort-content.v1:sha256:"
_COHORT_CONTENT_ID = re.compile(re.escape(_COHORT_CONTENT_PREFIX) + r"[0-9a-f]{64}")

MC_CONSUMING_EMITTERS: frozenset[str] = frozenset(
    {
        "emit_capital_risk_report",
        "emit_lender_report",
    }
)


def validate_emitter_config_placement(
    run_cfg: Any,
    scenario: Mapping[str, Any],
) -> Dict[str, bool]:
    """Fail closed on misplaced emitter/tech_comparison keys and validate opt-in annexures.

    Args:
        run_cfg: Run-level config mapping (``conf/run_full_pipeline_v14.yaml``).
        scenario: Scenario YAML mapping.

    Returns:
        Resolved ``{annexure_name: bool}`` mapping for :data:`OPT_IN_ANNEXURES`.
    """
    if not isinstance(scenario, Mapping):
        raise TypeError(f"scenario must be a mapping; got {type(scenario).__name__}")
    for key in RUN_LEVEL_ONLY_KEYS:
        if key in scenario:
            raise ValueError(
                f"Run-level emitter config key '{key}' must be declared in "
                "conf/run_full_pipeline_v14.yaml, not nested inside the scenario YAML"
            )

    lender_block = _get(run_cfg, "lender_report")
    if lender_block is not None and not isinstance(lender_block, Mapping):
        raise ValueError(
            f"lender_report must be a mapping; got {type(lender_block).__name__}"
        )

    yc_block = _get(run_cfg, "yield_consistency")
    if yc_block is not None:
        if not isinstance(yc_block, Mapping):
            raise ValueError(
                f"yield_consistency must be a mapping; got {type(yc_block).__name__}"
            )
        allowed_yc_keys = {"enabled", "path", "strict_require_reference"}
        unknown_yc_keys = sorted(
            str(k) for k in yc_block.keys() if str(k) not in allowed_yc_keys
        )
        if unknown_yc_keys:
            raise ValueError(
                f"Unknown yield_consistency key(s): {', '.join(unknown_yc_keys)}; "
                f"allowed keys are {sorted(allowed_yc_keys)}"
            )
        for bool_key in ("enabled", "strict_require_reference"):
            if bool_key in yc_block and type(yc_block[bool_key]) is not bool:
                raise ValueError(
                    f"yield_consistency.{bool_key} must be a strict bool; "
                    f"got {yc_block[bool_key]!r}"
                )
        if "path" in yc_block and yc_block["path"] is not None:
            if not isinstance(yc_block["path"], str) or not yc_block["path"].strip():
                raise ValueError(
                    "yield_consistency.path must be a non-empty string or null"
                )

    fcp_block = _get(run_cfg, "feasibility_contract_projection")
    if fcp_block is not None:
        if not isinstance(fcp_block, Mapping):
            raise ValueError(
                "feasibility_contract_projection must be a mapping; "
                f"got {type(fcp_block).__name__}"
            )
        allowed_fcp_keys = {"enabled", "path"}
        unknown_fcp_keys = sorted(
            str(k) for k in fcp_block.keys() if str(k) not in allowed_fcp_keys
        )
        if unknown_fcp_keys:
            raise ValueError(
                "Unknown feasibility_contract_projection key(s): "
                f"{', '.join(unknown_fcp_keys)}; "
                f"allowed keys are {sorted(allowed_fcp_keys)}"
            )
        if "enabled" in fcp_block and type(fcp_block["enabled"]) is not bool:
            raise ValueError(
                "feasibility_contract_projection.enabled must be a strict bool; "
                f"got {fcp_block['enabled']!r}"
            )
        if "path" in fcp_block and fcp_block["path"] is not None:
            if not isinstance(fcp_block["path"], str) or not fcp_block["path"].strip():
                raise ValueError(
                    "feasibility_contract_projection.path must be a non-empty string or null"
                )

    fxr_block = _get(run_cfg, "fx_report")
    if fxr_block is not None:
        if not isinstance(fxr_block, Mapping):
            raise ValueError(
                f"fx_report must be a mapping; got {type(fxr_block).__name__}"
            )
        allowed_fxr_keys = {"enabled", "path"}
        unknown_fxr_keys = sorted(
            str(k) for k in fxr_block.keys() if str(k) not in allowed_fxr_keys
        )
        if unknown_fxr_keys:
            raise ValueError(
                f"Unknown fx_report key(s): {', '.join(unknown_fxr_keys)}; "
                f"allowed keys are {sorted(allowed_fxr_keys)}"
            )
        if "enabled" in fxr_block and type(fxr_block["enabled"]) is not bool:
            raise ValueError(
                f"fx_report.enabled must be a strict bool; got {fxr_block['enabled']!r}"
            )
        if "path" in fxr_block and fxr_block["path"] is not None:
            if not isinstance(fxr_block["path"], str) or not fxr_block["path"].strip():
                raise ValueError("fx_report.path must be a non-empty string or null")

    if isinstance(lender_block, Mapping):
        allowed_lender_keys = {
            "path",
            "visuals",
            "embed_gis_plates",
            "dbpl",
            *OPT_IN_ANNEXURES,
        }
        unknown_lender_keys = sorted(
            str(k) for k in lender_block.keys() if str(k) not in allowed_lender_keys
        )
        if unknown_lender_keys:
            raise ValueError(
                f"Unknown lender_report key(s): {', '.join(unknown_lender_keys)}; "
                f"allowed keys are {sorted(allowed_lender_keys)}"
            )
        if "embed_gis_plates" in lender_block:
            raw_embed = lender_block["embed_gis_plates"]
            if type(raw_embed) is not bool:
                raise ValueError(
                    "lender_report.embed_gis_plates must be a strict Boolean "
                    f"(true/false); got {raw_embed!r}"
                )
            parent = _switch(run_cfg, "emit_lender_report")
            if raw_embed is True and (
                parent is False
                or (
                    parent is None
                    and (
                        not emit_all_requested(run_cfg)
                        or _get(run_cfg, "write_artifacts") is False
                    )
                )
            ):
                raise ValueError(
                    "explicit lender_report.embed_gis_plates opt-in "
                    "requires an active lender report"
                )

    if isinstance(lender_block, Mapping) and lender_block.get("dbpl") is not None:
        dbpl_cfg = lender_block["dbpl"]
        if not isinstance(dbpl_cfg, Mapping):
            raise ValueError(
                f"lender_report.dbpl must be a mapping; got {type(dbpl_cfg).__name__}"
            )
        unknown_dbpl_keys = sorted(
            str(k) for k in dbpl_cfg.keys() if str(k) != "evidence_readiness"
        )
        if unknown_dbpl_keys:
            raise ValueError(
                f"Unknown lender_report.dbpl key(s): {', '.join(unknown_dbpl_keys)}; "
                "allowed keys are ['evidence_readiness']"
            )
        er_cfg = dbpl_cfg.get("evidence_readiness")
        if er_cfg is not None:
            if not isinstance(er_cfg, Mapping):
                raise ValueError(
                    "lender_report.dbpl.evidence_readiness must be a mapping; "
                    f"got {type(er_cfg).__name__}"
                )
            allowed_er_keys = {"enabled", "compact_automated_missing"}
            unknown_er_keys = sorted(
                str(k) for k in er_cfg.keys() if str(k) not in allowed_er_keys
            )
            if unknown_er_keys:
                raise ValueError(
                    "Unknown lender_report.dbpl.evidence_readiness key(s): "
                    f"{', '.join(unknown_er_keys)}; "
                    f"allowed keys are {sorted(allowed_er_keys)}"
                )
            if "enabled" in er_cfg and type(er_cfg["enabled"]) is not bool:
                raise ValueError(
                    "lender_report.dbpl.evidence_readiness.enabled must be a "
                    f"strict Boolean (true/false); got {er_cfg['enabled']!r}"
                )
            if (
                "compact_automated_missing" in er_cfg
                and type(er_cfg["compact_automated_missing"]) is not bool
            ):
                raise ValueError(
                    "lender_report.dbpl.evidence_readiness.compact_automated_missing "
                    f"must be a strict Boolean (true/false); "
                    f"got {er_cfg['compact_automated_missing']!r}"
                )
            parent = _switch(run_cfg, "emit_lender_report")
            if er_cfg.get("enabled") is True and (
                parent is False
                or (
                    parent is None
                    and (
                        not emit_all_requested(run_cfg)
                        or _get(run_cfg, "write_artifacts") is False
                    )
                )
            ):
                raise ValueError(
                    "explicit lender_report.dbpl.evidence_readiness opt-in "
                    "requires an active lender report"
                )

    if isinstance(lender_block, Mapping) and lender_block.get("visuals") is not None:
        visual_config = lender_block["visuals"]
        if not isinstance(visual_config, Mapping):
            raise ValueError("lender_report.visuals must be a mapping")
        enabled = visual_config.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("lender_report.visuals.enabled must be a boolean or null")
        parent = _switch(run_cfg, "emit_lender_report")
        if enabled is True and (
            parent is False
            or (
                parent is None
                and (
                    not emit_all_requested(run_cfg)
                    or _get(run_cfg, "write_artifacts") is False
                )
            )
        ):
            raise ValueError("explicit visuals opt-in requires an active lender report")

    resolved: Dict[str, bool] = {}
    for annex in OPT_IN_ANNEXURES:
        raw = lender_block.get(annex) if isinstance(lender_block, Mapping) else None
        if raw is None:
            resolved[annex] = False
        elif isinstance(raw, Mapping):
            enabled = raw.get("enabled", False)
            if not isinstance(enabled, bool):
                raise ValueError(
                    f"lender_report.{annex}.enabled must be a boolean; got {enabled!r}"
                )
            resolved[annex] = enabled
        else:
            raise ValueError(
                f"lender_report.{annex} must be a mapping; got {type(raw).__name__}"
            )
    return resolved


@dataclass(frozen=True)
class EmitterOutcomeReceipt:
    """Reconciled planned vs actual runtime outcome for one emitter (#2033)."""

    flag: str
    planned_status: str
    actual_status: str
    source: str
    reason: Optional[str] = None
    error: Optional[str] = None
    artifact_paths: Tuple[str, ...] = ()
    mc_object_id: Optional[str] = None
    #: Content identity of the MC cohort this emitter consumed (#2170): the
    #: ``dutchbay.mc.cohort-content.v1:sha256:<hex>`` digest of the normalized trial
    #: vectors. Unlike the process-local ``mc_object_id`` it is stable across runs.
    cohort_content_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "planned_status": self.planned_status,
            "actual_status": self.actual_status,
            "source": self.source,
            "artifact_paths": list(self.artifact_paths),
        }
        if self.reason is not None:
            out["reason"] = self.reason
        if self.error is not None:
            out["error"] = self.error
        if self.mc_object_id is not None:
            out["mc_object_id"] = self.mc_object_id
        if self.cohort_content_id is not None:
            out["cohort_content_id"] = self.cohort_content_id
        return out


@dataclass(frozen=True)
class EmitterRunReceipt:
    """Complete planner-vs-actual emitter execution receipt for a pipeline run (#2033)."""

    config_sha256: str
    cli_exit_code: int
    n_planned_run: int
    n_succeeded: int
    n_failed: int
    n_not_run: int
    n_off: int
    all_planned_succeeded: bool
    full_output_coverage: bool
    shared_mc_object_id: Optional[str]
    outcomes: Dict[str, EmitterOutcomeReceipt]
    #: The single MC cohort content identity shared by every succeeded MC-consuming
    #: emitter (#2170), or ``None`` when no emitter reported one. Serialized only when
    #: set, so runs without a Monte Carlo keep their receipt bytes.
    shared_cohort_content_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "config_sha256": self.config_sha256,
            # #2170: explicit invocation key distinguishing CLI invocation config from
            # run_manifest.config_sha256 while preserving legacy config_sha256 readers.
            "invocation_config_sha256": self.config_sha256,
            "cli_exit_code": self.cli_exit_code,
            "n_planned_run": self.n_planned_run,
            "n_succeeded": self.n_succeeded,
            "n_failed": self.n_failed,
            "n_not_run": self.n_not_run,
            "n_off": self.n_off,
            "all_planned_succeeded": self.all_planned_succeeded,
            "full_output_coverage": self.full_output_coverage,
            "shared_mc_object_id": self.shared_mc_object_id,
            "outcomes": {flag: rec.as_dict() for flag, rec in self.outcomes.items()},
        }
        if self.shared_cohort_content_id is not None:
            out["shared_cohort_content_id"] = self.shared_cohort_content_id
        return out


def reconcile_emitter_outcomes(
    plan: Mapping[str, EmitterDecision],
    actual_outcomes: Mapping[str, Mapping[str, Any]],
    *,
    config_sha256: str,
    cli_exit_code: int = 0,
) -> EmitterRunReceipt:
    """Reconcile planned emitters against actual runtime outcomes (#2033, CAMP-07).

    Enforces:
    - Every planned emitter must have an explicit actual outcome (no silent pass on exit 0).
    - No unknown or unplanned emitters may appear in ``actual_outcomes``.
    - All succeeded MC-consuming emitters must share a single exact ``mc_object_id``.
    - A reported ``cohort_content_id`` must be a ``dutchbay.mc.cohort-content.v1``
      digest, may only accompany an ``mc_object_id`` on a succeeded emitter, and every
      emitter that reports one must report the same one (#2170).
    - ``full_output_coverage`` is True only when ``plan`` is non-empty, every emitter
      succeeded, and CLI exited 0.

    Args:
        plan: Mapping of emitter flag names to ``EmitterDecision`` objects.
        actual_outcomes: Mapping of executed emitter flag names to outcome mappings.
        config_sha256: 64-character hexadecimal SHA-256 digest of the run configuration.
        cli_exit_code: Integer exit code from the CLI process (strictly non-boolean).

    Returns:
        Reconciled ``EmitterRunReceipt`` summarizing planned vs. actual execution.

    Raises:
        ValueError: On invalid ``config_sha256``/``cli_exit_code``, unknown or unplanned
            outcomes, missing planned outcomes, invalid status/artifact/error fields, or
            shared Monte Carlo object mismatches.
        TypeError: If an actual outcome entry is not a mapping.
    """
    if isinstance(cli_exit_code, bool) or not isinstance(cli_exit_code, int):
        raise ValueError(
            f"cli_exit_code must be a non-boolean int; got {cli_exit_code!r}"
        )
    if (
        not isinstance(config_sha256, str)
        or len(config_sha256) != 64
        or any(ch not in "0123456789abcdefABCDEF" for ch in config_sha256)
    ):
        raise ValueError(
            f"config_sha256 must be a 64-character hex digest; got {config_sha256!r}"
        )

    unknown_flags = sorted(set(actual_outcomes) - set(plan))
    if unknown_flags:
        raise ValueError(
            f"Unknown emitter outcome(s) not in plan: {', '.join(unknown_flags)}"
        )

    outcomes: Dict[str, EmitterOutcomeReceipt] = {}
    shared_mc_id: Optional[str] = None
    shared_cohort: Optional[str] = None
    succeeded_mc_emitters: list[tuple[str, Optional[str]]] = []
    n_planned_run = 0
    n_succeeded = 0
    n_failed = 0
    n_not_run = 0
    n_off = 0

    for flag, decision in plan.items():
        if decision.run:
            n_planned_run += 1
            if flag not in actual_outcomes:
                raise ValueError(
                    f"Emitter '{flag}' was planned to run but is missing actual outcome receipt"
                )
            raw = actual_outcomes[flag]
            if not isinstance(raw, Mapping):
                raise TypeError(
                    f"Actual outcome for '{flag}' must be a mapping; got {type(raw).__name__}"
                )
            actual_status = raw.get("status")
            if actual_status not in (STATUS_SUCCEEDED, STATUS_FAILED):
                raise ValueError(
                    f"Emitter '{flag}' actual status must be '{STATUS_SUCCEEDED}' or "
                    f"'{STATUS_FAILED}'; got {actual_status!r}"
                )
            raw_paths = raw.get("artifact_paths", ())
            if isinstance(raw_paths, (str, bytes)) or not isinstance(
                raw_paths, Sequence
            ):
                raise ValueError(
                    f"Emitter '{flag}' artifact_paths must be a sequence of paths"
                )
            artifact_paths = tuple(str(p) for p in raw_paths)
            raw_error = raw.get("error")
            if raw_error is None:
                raw_error = raw.get("reason")
            error: Optional[str]
            if raw_error is not None and not isinstance(raw_error, str):
                error = str(raw_error)
            else:
                error = raw_error

            if actual_status == STATUS_SUCCEEDED:
                if not artifact_paths:
                    raise ValueError(
                        f"Emitter '{flag}' reported '{STATUS_SUCCEEDED}' without non-empty artifact_paths"
                    )
                if error is not None:
                    raise ValueError(
                        f"Emitter '{flag}' reported '{STATUS_SUCCEEDED}' with non-null error: {error!r}"
                    )
            else:
                if not isinstance(error, str) or not error.strip():
                    raise ValueError(
                        f"Emitter '{flag}' reported '{STATUS_FAILED}' without a non-empty error/reason"
                    )

            mc_id = raw.get("mc_object_id")
            if mc_id is not None:
                if not isinstance(mc_id, str) or not mc_id.strip():
                    raise ValueError(
                        f"Emitter '{flag}' mc_object_id must be a non-empty string"
                    )
                if shared_mc_id is None:
                    shared_mc_id = mc_id
                elif mc_id != shared_mc_id:
                    raise ValueError(
                        f"Shared Monte Carlo object violation (second MC detected): "
                        f"expected {shared_mc_id!r}, got {mc_id!r} for '{flag}'"
                    )

            cohort = raw.get("cohort_content_id")
            if cohort is not None:
                if not isinstance(cohort, str) or not _COHORT_CONTENT_ID.fullmatch(
                    cohort
                ):
                    raise ValueError(
                        f"Emitter '{flag}' cohort_content_id must be a "
                        f"'{_COHORT_CONTENT_PREFIX}<64 hex>' digest; got {cohort!r}"
                    )
                if actual_status != STATUS_SUCCEEDED or mc_id is None:
                    raise ValueError(
                        f"Emitter '{flag}' cohort_content_id requires a succeeded "
                        "emitter with an mc_object_id"
                    )
                if shared_cohort is None:
                    shared_cohort = cohort
                elif cohort != shared_cohort:
                    raise ValueError(
                        f"Shared Monte Carlo cohort violation: expected "
                        f"{shared_cohort!r}, got {cohort!r} for '{flag}'"
                    )

            if actual_status == STATUS_SUCCEEDED and flag in MC_CONSUMING_EMITTERS:
                succeeded_mc_emitters.append((flag, mc_id))

            if actual_status == STATUS_SUCCEEDED:
                n_succeeded += 1
            else:
                n_failed += 1

            outcomes[flag] = EmitterOutcomeReceipt(
                flag=flag,
                planned_status=decision.status,
                actual_status=actual_status,
                source=decision.source,
                reason=decision.reason,
                error=error,
                artifact_paths=artifact_paths,
                mc_object_id=mc_id,
                cohort_content_id=cohort,
            )
        else:
            if flag in actual_outcomes:
                raise ValueError(
                    f"Unplanned emitter '{flag}' (planned status '{decision.status}') "
                    "cannot appear in actual_outcomes"
                )
            if decision.status == STATUS_NOT_RUN:
                n_not_run += 1
            else:
                n_off += 1
            outcomes[flag] = EmitterOutcomeReceipt(
                flag=flag,
                planned_status=decision.status,
                actual_status=decision.status,
                source=decision.source,
                reason=decision.reason,
            )

    if len(succeeded_mc_emitters) > 1:
        missing_mc = [
            mc_flag for mc_flag, mc_val in succeeded_mc_emitters if mc_val is None
        ]
        if missing_mc:
            raise ValueError(
                "Shared Monte Carlo object violation: multiple MC-consuming emitters "
                f"succeeded ({[f for f, _ in succeeded_mc_emitters]}), but "
                f"{missing_mc} is missing mc_object_id"
            )

    all_planned_succeeded = n_failed == 0 and n_succeeded == n_planned_run
    full_output_coverage = (
        cli_exit_code == 0
        and len(plan) > 0
        and n_failed == 0
        and n_not_run == 0
        and n_off == 0
        and n_succeeded == len(plan)
    )
    return EmitterRunReceipt(
        config_sha256=config_sha256,
        cli_exit_code=cli_exit_code,
        n_planned_run=n_planned_run,
        n_succeeded=n_succeeded,
        n_failed=n_failed,
        n_not_run=n_not_run,
        n_off=n_off,
        all_planned_succeeded=all_planned_succeeded,
        full_output_coverage=full_output_coverage,
        shared_mc_object_id=shared_mc_id,
        outcomes=outcomes,
        shared_cohort_content_id=shared_cohort,
    )
