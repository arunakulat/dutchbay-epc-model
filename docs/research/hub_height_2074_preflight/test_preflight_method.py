"""Actual registry/config inventory plus synthetic review-control oracles."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf
from preflight_method import (
    BASE_CONTROLS,
    WIND_MODULES,
    ControlDecision,
    ModuleDecision,
    Review,
    check,
    inventory,
    main,
    review_digest,
)

from analytics.emit_selection import EMIT_FLAGS, plan_emitters

ROOT = Path(__file__).resolve().parents[3]
REGISTRY = ROOT / "config/module_roles.yaml"
SHA = "a" * 40


def configs() -> dict[str, Any]:
    return {
        label: yaml.safe_load((ROOT / name).read_text())
        for label, name in (
            ("finance", "conf/run_full_pipeline_v14.yaml"),
            ("wind", "conf/wind_analysis.yaml"),
            ("scenario", "scenarios/example_a.yaml"),
        )
    }


def set_path(bundle: dict[str, Any], path: str, value: Any) -> None:
    obj = bundle
    keys = path.split("/")[1:]
    for key in keys[:-1]:
        obj = obj[key]
    obj[keys[-1]] = value


def fixture() -> tuple[dict[str, Any], Review]:
    bundle = configs()
    for path, val in BASE_CONTROLS.items():
        set_path(bundle, path, val)
    bundle["finance"]["wind_assessment_json"] = "synthetic/frozen.json"
    bundle["finance"]["run_id"] = "synthetic-run"
    plan = plan_emitters(bundle["finance"], bundle["scenario"], write_artifacts=True)
    for flag in EMIT_FLAGS:
        bundle["finance"][flag] = plan[flag].run
    inv = inventory(bundle, REGISTRY)
    controls = tuple(
        ControlDecision(
            k,
            (
                "enable"
                if v is True
                else (
                    "exclude"
                    if k.startswith("/finance/emit_") and v is False
                    else "retain"
                )
            ),
            "synthetic review",
            v,
        )
        for k, v in inv["controls"].items()
    )
    modules = tuple(
        (
            ModuleDecision(
                name, "invoke", "synthetic", "synthetic invocation", ("receipt",)
            )
            if name in WIND_MODULES
            else ModuleDecision(name, "not_applicable", "synthetic test scope")
        )
        for name in inv["registered_modules"]
    )
    review = Review(
        SHA,
        inv["config_sha256"],
        inv["registry_sha256"],
        (),
        (),
        tuple(k for k, v in plan.items() if v.run),
        (),
        controls,
        modules,
    )
    return bundle, review


def run(bundle: dict[str, Any], review: Review) -> dict[str, Any]:
    return check(
        bundle,
        REGISTRY,
        review,
        approved_review_sha256=review_digest(review),
        actual_git_sha=SHA,
    )


def test_actual_repository_inventory() -> None:
    inv = inventory(configs(), REGISTRY)
    assert len(inv["registered_modules"]) >= 300
    assert WIND_MODULES <= set(inv["registered_modules"])
    assert inv["controls"]["/wind/analyze_trend"] is False
    assert inv["controls"]["/finance/wind_auto_orchestrate"] is False
    assert inv["controls"]["/finance/emit_lender_report"] is None
    assert (
        inv["controls"]["/finance/lender_report/sensitivities/sobol/enabled"] is False
    )
    assert "/scenario/tax/enhanced_allowance_applies" in inv["controls"]


def test_complete_review_preflight_only() -> None:
    bundle, review = fixture()
    out = run(bundle, review)
    assert out["status"] == "preflight_only"
    assert out["execution_authorized"] is False
    assert out["registered_count"] == len(review.modules)
    assert "emit_lender_report" in out["selected_emitters"]


def test_missing_or_duplicate_control_and_module_refused() -> None:
    bundle, review = fixture()
    with pytest.raises(ValueError, match="control dispositions"):
        run(bundle, replace(review, controls=review.controls[:-1]))
    with pytest.raises(ValueError, match="module dispositions"):
        run(bundle, replace(review, modules=review.modules[:-1]))
    with pytest.raises(ValueError, match="module dispositions"):
        run(bundle, replace(review, modules=review.modules + (review.modules[0],)))


def test_changed_config_and_review_hash_refused() -> None:
    bundle, review = fixture()
    with pytest.raises(ValueError, match="approval digest"):
        check(
            bundle,
            REGISTRY,
            review,
            approved_review_sha256="b" * 64,
            actual_git_sha=SHA,
        )
    changed = deepcopy(bundle)
    changed["scenario"]["tax"]["corporate_tax_rate"] = 0.99
    with pytest.raises(ValueError, match="changed after review"):
        run(changed, review)


def test_blocked_or_missing_wind_module_refused() -> None:
    bundle, review = fixture()
    name = "wind_resource.mcp"
    for action in ("blocked", "not_applicable"):
        modules = tuple(
            replace(d, action=action) if d.module == name else d for d in review.modules
        )
        with pytest.raises(ValueError, match="blocked module|required module"):
            run(bundle, replace(review, modules=modules))


def test_required_emitter_without_inputs_refused() -> None:
    bundle, review = fixture()
    assert "emit_grid_screen" not in review.required_emitters
    with pytest.raises(ValueError, match="missing prerequisites"):
        run(
            bundle,
            replace(
                review,
                required_emitters=review.required_emitters + ("emit_grid_screen",),
            ),
        )


def test_approved_disabled_trend_still_refused() -> None:
    bundle, review = fixture()
    bundle["wind"]["analyze_trend"] = False
    inv = inventory(bundle, REGISTRY)
    controls = tuple(
        (
            replace(d, expected=False, action="retain")
            if d.path == "/wind/analyze_trend"
            else d
        )
        for d in review.controls
    )
    with pytest.raises(ValueError, match="mandatory setting"):
        run(
            bundle,
            replace(review, controls=controls, config_sha256=inv["config_sha256"]),
        )


def test_semantic_audit_extra_control_and_missing_mode() -> None:
    bundle = configs()
    inv = inventory(bundle, REGISTRY, ("/scenario/tax/corporate_tax_rate",))
    assert (
        inv["controls"]["/scenario/tax/corporate_tax_rate"]
        == bundle["scenario"]["tax"]["corporate_tax_rate"]
    )
    with pytest.raises(ValueError, match="missing explicit control"):
        inventory(bundle, REGISTRY, ("/scenario/unknown",))


def _write_bundle(tmp_path: Path) -> Path:
    path = tmp_path / "effective.json"
    path.write_text(json.dumps(configs()), encoding="utf-8")
    return path


def test_hydra_main_matches_inventory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Hydra entry point emits exactly ``inventory`` for the same inputs."""
    bundle_path = _write_bundle(tmp_path)
    control = "/scenario/tax/corporate_tax_rate"
    cfg = OmegaConf.load(ROOT / "conf/hub_height_2074_preflight.yaml")
    cfg.bundle = str(bundle_path)
    cfg.registry = str(REGISTRY)
    cfg.additional_control = [control]
    main.__wrapped__(cfg)
    out = json.loads(capsys.readouterr().out)
    expected = inventory(configs(), REGISTRY, (control,))
    assert out == json.loads(json.dumps(expected, sort_keys=True, allow_nan=False))


def test_hydra_cli_overrides_read_only_subprocess(tmp_path: Path) -> None:
    """Real Hydra invocation: override syntax works and nothing is written."""
    bundle_path = _write_bundle(tmp_path)
    before = {p.name for p in tmp_path.iterdir()}
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "docs/research/hub_height_2074_preflight/preflight_method.py"),
            f"bundle={bundle_path}",
            f"registry={REGISTRY}",
            "additional_control=[/scenario/tax/corporate_tax_rate]",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert "/scenario/tax/corporate_tax_rate" in out["controls"]
    assert {p.name for p in tmp_path.iterdir()} == before  # no outputs/.hydra


def test_hydra_cli_requires_bundle(tmp_path: Path) -> None:
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "docs/research/hub_height_2074_preflight/preflight_method.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "bundle" in result.stderr
