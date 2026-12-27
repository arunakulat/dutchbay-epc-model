"""Opt-in production caller for the capital-risk (Monte-Carlo) report section (#779).

The lender report already *renders* a :class:`~app.reports.report_model.CapitalRiskBlock`
render-when-present (#776, surfacing #657) — but nothing ran the Monte-Carlo and supplied a
:class:`~analytics.capital_risk_layer_v14.CapitalRiskReport` in production, so the section never
appeared for a lender. This module is the missing "separate call": it runs the **canonical** MC
engine (``analytics.mc.engine`` — LHS + Iman-Conover correlation, reading the scenario's
``monte_carlo.parameters``), assembles the report, and renders a lender HTML report that includes
the capital-risk section.

It follows the ``analytics.executive_workbook.emit_executive_workbook_from_pipeline`` precedent:
a pure emitter, invoked opt-in and default-off from the batch CLI (``run_full_pipeline_v14.py``)
after a successful finance run. The heavy MC belongs in the batch / async-job path — never the
synchronous HTTP report route (that route passes ``capital_risk=None`` → section omitted → fast,
byte-identical). Leaving the CLI flag off keeps committed-scenario output byte-identical.

Lender-grade posture:
    - The MC runs with ``monte_carlo.allow_toy_fallback: false`` **forced on** regardless of the
      scenario's default: a failed trial then RAISES rather than substituting a fabricated toy
      metric that would poison the covenant-breach / VaR-CVaR / NPV numbers with no disclosure.
      :func:`~analytics.capital_risk_layer_v14.build_capital_risk_report_from_mc_result`
      double-guards by refusing any ``toy_fallback_count > 0`` result.
    - The trial count is a **bounded** report-appropriate ``n`` (config-first), NOT the scenario's
      ``monte_carlo.n_scenarios`` (100k) — a lender report needs a stable VaR/CVaR tail, not a
      research-grade sample.

Scope (deliberately narrow — this is the capital-risk caller, not a full report-parity build):
    the assembled context carries the core lender sections + the capital-risk block; the local
    sensitivity tornado and the Morris / PAWN global-SA screenings (each a heavy multi-evaluation
    sweep the synchronous API report computes) are **not** recomputed here and render omitted.

GWTF:
    - CESSPIT: fail-loud on a scenario without a ``monte_carlo.parameters`` list; the caller opted
      in, so an error surfaces rather than a silently empty report.
    - CCCDIR/ARCH: consumes the canonical engine + the ``build_report_context`` gateway only.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from analytics.capital_risk_layer_v14 import (
    NPV_METRICS,
    CapitalRiskReport,
    build_capital_risk_report_from_mc_result,
)
from analytics.contracts_v14 import MonteCarloResult
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.executive_workbook import EXECUTIVE_WORKBOOK_F5_CAVEAT
from analytics.mc.engine import _stable_config_hash, run_monte_carlo_analysis
from analytics.mc.report_population import cohort_content_id, require_matching_cohort
from analytics.random_seeds import scenario_seed
from analytics.reproducible_workbook import (
    write_exclusive_regular_file_bytes,
    write_regular_file_text,
)
from analytics.run_identity import RUN_IDENTITY_FIELDS, run_identity
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.api.responses import CaseResult
from app.reports.renderer import render_report_html
from app.reports.report_model import build_report_context

__all__ = [
    "DEFAULT_CAPITAL_RISK_N_TRIALS",
    "LENDER_GRADE_MIN_TRIALS",
    "build_capital_risk_report_for_scenario",
    "emit_capital_risk_report_from_pipeline",
    "run_lender_grade_monte_carlo",
]

#: Lender-grade minimum trial count (CESSPIT floor). A capital-risk report shown to a lender must
#: not be built on a statistically inadequate sample — below this the ~5% VaR/CVaR tail is too thin
#: for a defensible number (the engine's own :data:`analytics.capital_risk_layer_v14._MIN_TRIALS`
#: = 20 only guards against an index crash, not statistical adequacy).
#: :func:`build_capital_risk_report_for_scenario` fails loud when ``n_trials`` is below ``min_trials``
#: (this floor by default). A caller may lower ``min_trials`` ONLY for a deliberately
#: sub-lender-grade wiring smoke (e.g. the fast integration test) — never on the production CLI path,
#: which always applies this floor.
LENDER_GRADE_MIN_TRIALS = 1000

#: Bounded, report-appropriate default trial count (config-first override:
#: ``capital_risk_report.n_trials``). Deliberately far below the scenario's research-grade
#: ``monte_carlo.n_scenarios`` (100k) — a lender report needs a stable ~5% VaR/CVaR tail, not a
#: converged research sample, and every trial is a full v14 evaluation. Sits comfortably above
#: :data:`LENDER_GRADE_MIN_TRIALS`.
DEFAULT_CAPITAL_RISK_N_TRIALS = 2000


def run_lender_grade_monte_carlo(
    scenario: str | Path | Mapping[str, Any],
    *,
    n_trials: int = DEFAULT_CAPITAL_RISK_N_TRIALS,
    min_trials: int = LENDER_GRADE_MIN_TRIALS,
    seed: Optional[int] = None,
) -> MonteCarloResult:
    """Run the canonical MC under the lender guards (#779, #1825 slice iv).

    Enforces ``n_trials >= min_trials`` (default :data:`LENDER_GRADE_MIN_TRIALS`),
    requires ``monte_carlo.parameters``, forces ``monte_carlo.allow_toy_fallback`` off,
    and refuses any result with ``toy_fallback_count > 0``.
    """
    if int(n_trials) < int(min_trials):
        # Fail loud (CESSPIT) rather than emit a lender-grade risk number off a thin tail.
        raise ValueError(
            f"capital-risk report needs >= {min_trials} trials for a lender-grade VaR/CVaR tail; "
            f"got n_trials={n_trials}. Raise capital_risk_report.n_trials (only a non-lender-grade "
            "smoke may lower min_trials explicitly)."
        )
    if isinstance(scenario, Mapping):
        scenario_dict = dict(scenario)
        scenario_label = str(
            (scenario_dict.get("project") or {}).get("name") or "<scenario>"
        )
    else:
        scenario_dict = dict(load_scenario_config(str(scenario)))
        scenario_label = str(scenario)
    mc_block = scenario_dict.get("monte_carlo")
    if not isinstance(mc_block, Mapping) or not mc_block.get("parameters"):
        raise ValueError(
            "capital-risk report needs a monte_carlo.parameters list to sample lender risk "
            f"drivers; scenario {scenario_label} declares none"
        )

    # Force fail-loud (no fabricated toy trials) regardless of the scenario default, via a shallow
    # copy so the caller's ``scenario`` mapping is left untouched.
    mc_base = {
        **scenario_dict,
        "monte_carlo": {**dict(mc_block), "allow_toy_fallback": False},
    }
    mc_seed = (
        int(seed) if seed is not None else scenario_seed(scenario_dict, "monte_carlo")
    )
    mc_result = run_monte_carlo_analysis(
        base_config=mc_base, n_trials=int(n_trials), seed=mc_seed
    )
    from analytics.mc.report_population import validate_lender_population

    validate_lender_population(mc_result)
    return mc_result


def build_capital_risk_report_for_scenario(
    scenario_config_path: str | Path,
    output_dir: str | Path,
    *,
    n_trials: int = DEFAULT_CAPITAL_RISK_N_TRIALS,
    min_trials: int = LENDER_GRADE_MIN_TRIALS,
    seed: Optional[int] = None,
    npv_metric: str = "equity_npv",
    on_mc_result: Optional[Callable[[MonteCarloResult], None]] = None,
) -> CapitalRiskReport:
    """Run the canonical MC on a scenario and assemble its :class:`CapitalRiskReport` (#779).

    Loads the resolved scenario, runs ``analytics.mc.engine`` with
    ``monte_carlo.allow_toy_fallback: false`` forced on (lender-grade — no fabricated trials) over
    a bounded ``n_trials``, and feeds the result to
    :func:`~analytics.capital_risk_layer_v14.build_capital_risk_report_from_mc_result` (covenant
    floors sourced config-first from the same scenario). The NPV-distribution PNG is written under
    ``output_dir``.

    Args:
        scenario_config_path: Path to the scenario YAML/JSON (resolved via
            :func:`analytics.scenario_loader.load_scenario_config`).
        output_dir: Directory for the NPV-distribution PNG (created if absent).
        n_trials: Bounded trial count for the report tail; must be >= ``min_trials``.
        min_trials: Lender-grade floor below which the report refuses to build (CESSPIT); defaults
            to :data:`LENDER_GRADE_MIN_TRIALS`. Lower it ONLY for a deliberately sub-lender-grade
            wiring smoke — the production CLI path always uses the default.
        seed: MC seed; defaults to the scenario's ``monte_carlo.seed`` (else the engine default).
        npv_metric: Which NPV bucket the distribution plots (``equity_npv`` or ``project_npv``).
        on_mc_result: Optional callback receiving the :class:`MonteCarloResult` before
            report assembly, so downstream blocks in the same run can reuse the trials.

    Returns:
        The unified :class:`CapitalRiskReport`.

    Raises:
        ValueError: if ``n_trials`` is below ``min_trials`` (a lender-grade VaR/CVaR tail needs an
            adequate sample), or if the scenario carries no ``monte_carlo.parameters`` list to
            sample (a lender-grade capital-risk report needs sampled risk drivers).
    """
    # Fail FAST (CESSPIT pre-flight) on a mistyped npv_metric — before the bounded MC runs, rather
    # than after (the downstream renderer guards the same NPV_METRICS set, but only post-run).
    if npv_metric not in NPV_METRICS:
        raise ValueError(f"npv_metric must be one of {NPV_METRICS}; got {npv_metric!r}")
    mc_result = run_lender_grade_monte_carlo(
        scenario_config_path,
        n_trials=int(n_trials),
        min_trials=int(min_trials),
        seed=seed,
    )
    if on_mc_result is not None:
        on_mc_result(mc_result)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    return build_capital_risk_report_from_mc_result(
        mc_result,
        out_dir,
        config_path=str(scenario_config_path),
        npv_metric=npv_metric,
    )


def _receipt_run_identity(
    result: Mapping[str, Any], scenario: Mapping[str, Any]
) -> dict[str, Any]:
    """Bind the resolved deterministic run, not the Hydra invocation."""
    manifest = result.get("run_manifest")
    identity = run_identity(manifest, "capital-risk receipt")
    if (
        not isinstance(manifest, Mapping)
        or not set(RUN_IDENTITY_FIELDS) <= manifest.keys()
    ):
        raise ValueError("capital-risk receipt requires complete run identity")
    if (
        type(identity["config_sha256"]) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", identity["config_sha256"])
        or identity["config_sha256"]
        != config_sha256(evaluated_scenario_config(scenario))
        or type(identity["git_sha"]) is not str
        or not re.fullmatch(r"[0-9a-f]{40}", identity["git_sha"])
        or type(identity["engine_version"]) is not str
        or not identity["engine_version"].strip()
        or identity["engine_version"] != identity["engine_version"].strip()
        or identity["engine_version"] == "unknown"
        or any(
            unicodedata.category(c) in {"Cc", "Cf", "Cs"}
            for c in identity["engine_version"]
        )
        or identity["manifest_schema_version"] not in {"1.0", "1.1"}
        or identity["validation_mode"] != "strict"
        or (identity["seed"] is not None and type(identity["seed"]) is not int)
        or type(identity["generated_at"]) is not str
    ):
        raise ValueError(
            "capital-risk receipt requires matching strict resolved run identity"
        )
    try:
        timestamp = datetime.fromisoformat(identity["generated_at"])
    except ValueError as exc:
        raise ValueError("invalid run identity timestamp") from exc
    if timestamp.utcoffset() is None:
        raise ValueError("run identity timestamp requires timezone")
    return identity


def _publish_receipt_pair(
    html_path: Path, receipt_path: Path, html: bytes, receipt: bytes
) -> None:
    """Publish exclusively into a fresh, quiescent output directory.

    A complete receipt is the success marker, written only after the HTML
    is closed and fsynced. This is not an atomic multi-file transaction.
    """
    created: list[Path] = []
    try:
        for path, payload in ((html_path, html), (receipt_path, receipt)):
            write_exclusive_regular_file_bytes(
                path, payload, label="capital_risk_receipt"
            )
            created.append(path)
        if html_path.read_bytes() != html or receipt_path.read_bytes() != receipt:
            raise ValueError("capital-risk receipt publication bytes changed")
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def emit_capital_risk_report_from_pipeline(
    result: Mapping[str, Any],
    scenario_config_path: str | Path,
    output_html_path: str | Path,
    *,
    n_trials: int = DEFAULT_CAPITAL_RISK_N_TRIALS,
    min_trials: int = LENDER_GRADE_MIN_TRIALS,
    seed: Optional[int] = None,
    npv_metric: str = "equity_npv",
    scenario_variant: Optional[str] = None,
    generated_at: Optional[str] = None,
    on_report: Optional[Callable[[CapitalRiskReport], None]] = None,
    on_mc_result: Optional[Callable[[MonteCarloResult], None]] = None,
    artifact_receipt_path: Optional[Path] = None,
) -> Path:
    """Render a lender HTML report with the capital-risk section from a finance run (#779).

    The opt-in production caller wired into ``run_full_pipeline_v14.py``: it runs the canonical MC
    on the scenario (:func:`build_capital_risk_report_for_scenario`) and renders a lender report
    that includes the resulting capital-risk block, alongside the core KPI / finance /
    readiness / three-statement sections built from the already-computed pipeline ``result``.

    Args:
        result: The finance pipeline result dict (``kpis`` / ``debt_result`` / ``annual_rows`` …),
            as produced by ``run_v14_pipeline`` and consumed by the executive-workbook emitter.
        scenario_config_path: Path to the (possibly wind/solar-patched) effective scenario.
        output_html_path: Where to write the rendered HTML report (parents created).
        n_trials: Bounded MC trial count (see :func:`build_capital_risk_report_for_scenario`).
        min_trials: Lender-grade floor; the report refuses to build below it (see
            :data:`LENDER_GRADE_MIN_TRIALS`). Lower only for a sub-lender-grade smoke.
        seed: MC seed; defaults to the scenario's ``monte_carlo.seed``.
        npv_metric: NPV bucket for the distribution chart.
        scenario_variant: Report label; defaults to the scenario file stem.
        generated_at: ISO timestamp stamped on the report; defaults to ``now(UTC)`` (this is a
            production edge, so the wall-clock is stamped here rather than inside the pure builder).
        on_report: Called with the built :class:`CapitalRiskReport` before rendering, so the
            command-line lender report (#1752) reuses this run's Monte Carlo instead of running
            a second one. ``None`` (the default) changes nothing.

        artifact_receipt_path: Optional sibling detached JSON success receipt. Requires
            a fresh, quiescent output directory and a strict matching run manifest.
            The caller must retain the receipt digest independently. It binds this
            emitter's HTML only, not a complete CLI run or authentication.

    Returns:
        The path the HTML report was written to.
    """
    out_path = Path(output_html_path)
    captured: list[tuple[MonteCarloResult, str]] = []
    identity: dict[str, Any] | None = None
    scenario_before: dict[str, Any] | None = None
    resolved_seed: int | None = None
    mc_config_hash: str | None = None
    metadata_hash: str | None = None
    callback = on_mc_result
    receipt_stamp: str | None = None
    if artifact_receipt_path is not None:
        receipt_path = Path(artifact_receipt_path)
        if (
            type(n_trials) is not int
            or type(min_trials) is not int
            or not 0 < min_trials <= n_trials
        ):
            raise ValueError(
                "capital-risk receipt requires positive integer requested/minimum trial counts"
            )
        if generated_at is None:
            receipt_stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        elif type(generated_at) is not str:
            raise ValueError("capital-risk receipt assembly timestamp must be text")
        else:
            receipt_stamp = generated_at
        try:
            parsed_stamp = datetime.fromisoformat(receipt_stamp)
        except ValueError as exc:
            raise ValueError("invalid capital-risk receipt assembly timestamp") from exc
        if parsed_stamp.utcoffset() is None:
            raise ValueError(
                "capital-risk receipt assembly timestamp requires timezone"
            )
        if (
            receipt_path.resolve().parent != out_path.resolve().parent
            or receipt_path.resolve() == out_path.resolve()
            or os.path.lexists(out_path)
            or os.path.lexists(receipt_path)
            or receipt_path.suffix != ".json"
            or out_path.suffix != ".html"
        ):
            raise ValueError(
                "capital-risk receipt requires fresh distinct sibling HTML/JSON paths"
            )
        scenario_before = dict(load_scenario_config(str(scenario_config_path)))
        identity = _receipt_run_identity(result, scenario_before)
        mc = scenario_before.get("monte_carlo", {})
        if not isinstance(mc, Mapping):
            raise ValueError("capital-risk receipt requires Monte Carlo configuration")
        raw_seed = (
            seed if seed is not None else scenario_seed(scenario_before, "monte_carlo")
        )
        if (
            type(raw_seed) is not int
            or type(n_trials) is not int
            or type(min_trials) is not int
        ):
            raise ValueError(
                "capital-risk receipt requires integer MC seed and sample sizes"
            )
        resolved_seed = raw_seed
        mc_base = {
            **scenario_before,
            "monte_carlo": {**dict(mc), "allow_toy_fallback": False},
        }
        mc_config_hash = _stable_config_hash(mc_base)

        def validate_mc_meta(mc_result: MonteCarloResult) -> None:
            metadata = mc_result.metadata
            for key, expected_value in (
                ("seed", raw_seed),
                ("n_trials_requested", n_trials),
                ("n_trials_effective", mc_result.iterations),
            ):
                if (
                    type(metadata.get(key)) is not int
                    or metadata[key] != expected_value
                ):
                    raise ValueError(
                        f"capital-risk receipt MC metadata mismatch: {key}"
                    )
            if (
                metadata.get("config_hash") != mc_config_hash
                or metadata.get("allow_toy_fallback") is not False
                or mc_result.iterations < n_trials
            ):
                raise ValueError(
                    "capital-risk receipt MC configuration or population mismatch"
                )

        def capture_mc(mc_result: MonteCarloResult) -> None:
            nonlocal metadata_hash
            if captured:
                raise ValueError("capital-risk receipt observed more than one cohort")
            expected = cohort_content_id(mc_result)
            validate_mc_meta(mc_result)
            metadata_hash = config_sha256(mc_result.metadata)
            captured.append((mc_result, expected))
            if on_mc_result is not None:
                # Preserve shared-object semantics but refuse mutation of the
                # admitted normalized observations before report construction.
                on_mc_result(mc_result)
            require_matching_cohort(mc_result, expected)
            if config_sha256(mc_result.metadata) != metadata_hash:
                raise ValueError("capital-risk receipt MC metadata changed in callback")

        callback = capture_mc

    report = build_capital_risk_report_for_scenario(
        scenario_config_path,
        Path(output_html_path).parent,
        n_trials=n_trials,
        min_trials=min_trials,
        seed=seed,
        npv_metric=npv_metric,
        on_mc_result=callback,
    )
    if artifact_receipt_path is not None:
        if len(captured) != 1:
            raise ValueError("capital-risk receipt missing canonical MC cohort")
        mc_result, expected_cohort = captured[0]
        require_matching_cohort(mc_result, report.cohort_content_id)
        if report.cohort_content_id != expected_cohort:
            raise ValueError(
                "capital-risk receipt cohort changed before report assembly"
            )
    if on_report is not None:
        # A receipt-bearing report is rendered from the producer's object, not
        # an object whose nested mutable fields a callback can rewrite.
        on_report(
            copy.deepcopy(report) if artifact_receipt_path is not None else report
        )

    variant = scenario_variant or Path(str(scenario_config_path)).stem
    case_result = CaseResult.from_pipeline_result(result, scenario_variant=variant)
    stamp = (
        receipt_stamp
        if receipt_stamp is not None
        else (generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    )

    # Re-load a clean scenario dict for the report context (the MC copy forced
    # allow_toy_fallback:false, but the report layer never reads the monte_carlo block, so a fresh
    # load keeps provenance honest). Tornado / global-SA are intentionally omitted (see module
    # docstring) — this caller's remit is the capital-risk surface.
    scenario_dict = dict(load_scenario_config(str(scenario_config_path)))
    context = build_report_context(
        case_result,
        generated_at=stamp,
        scenario_config=scenario_dict,
        debt_result=result.get("debt_result"),
        annual_rows=result.get("annual_rows"),
        capital_risk=report,
        run_result=result,
    )
    # #1760: every capital-risk report carries the F-5 non-reliance notice on its cover, the same
    # text as the executive workbook's first sheet (owner ruling 2026-11-16 07:19Z; domain review
    # F-3). A run that writes its figures writes this report by default, and the release asset
    # ships it.
    context = context.model_copy(update={"f5_notice": EXECUTIVE_WORKBOOK_F5_CAVEAT})
    html = render_report_html(context)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if artifact_receipt_path is None:
        return write_regular_file_text(out_path, html, label="capital_risk_html")

    assert (
        identity is not None
        and scenario_before is not None
        and resolved_seed is not None
    )
    mc_result, expected_cohort = captured[0]
    require_matching_cohort(mc_result, expected_cohort)
    if (
        report.n_trials != mc_result.iterations
        or config_sha256(mc_result.metadata) != metadata_hash
    ):
        raise ValueError("capital-risk receipt MC metadata or report count changed")
    if (
        config_sha256(scenario_dict) != config_sha256(scenario_before)
        or config_sha256(dict(load_scenario_config(str(scenario_config_path))))
        != config_sha256(scenario_before)
        or _receipt_run_identity(result, scenario_dict) != identity
    ):
        raise ValueError(
            "capital-risk receipt scenario or run identity changed during emission"
        )
    html_bytes = html.encode("utf-8")
    receipt = {
        "schema_version": "dutchbay.capital-risk-html-receipt.v1",
        "resolved_run_identity": identity,
        "cohort_content_id": expected_cohort,
        "mc_seed": resolved_seed,
        "mc_engine_config_hash": mc_config_hash,
        "mc_metadata_sha256": metadata_hash,
        "requested_trials": n_trials,
        "configured_minimum_trials": min_trials,
        "production_trial_floor": LENDER_GRADE_MIN_TRIALS,
        "effective_trials": report.n_trials,
        "npv_metric": report.npv_metric,
        "assembled_at": stamp,
        "artifact": {
            "path": out_path.name,
            "size": len(html_bytes),
            "sha256": hashlib.sha256(html_bytes).hexdigest(),
        },
        "scope": "capital-risk HTML only; no producer authentication or reliance",
    }
    receipt_bytes = (
        json.dumps(
            receipt,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    _publish_receipt_pair(
        out_path, Path(artifact_receipt_path), html_bytes, receipt_bytes
    )
    return out_path
