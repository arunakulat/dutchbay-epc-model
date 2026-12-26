"""Independent TEST-01 suite for W8 (#2897): opt-in GIS visual plates pipeline emitter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.emit_selection import (
    STATUS_FAILED,
    STATUS_NOT_RUN,
    STATUS_OFF,
    STATUS_RUN,
    plan_emitters,
)
from analytics.gis import visual_emitter as ve
from analytics.gis.visual_emitter import (
    DEFAULT_GIS_VISUAL_DIR_NAME,
    build_gis_visual_spec_from_configs,
    emit_gis_visual_plates_from_pipeline,
)
from analytics.run_identity import HOLD_UNION
from app.reports.visual_provenance_verify import verify_gis_visual_bundle

_SYNTH_SHA256 = "a" * 64


def _synthetic_scenario(*, enabled: bool = True) -> dict[str, Any]:
    return {
        "project": {"name": "Synthetic Basin Wind 10 MW"},
        "gis_visual_emitter": {
            "enabled": enabled,
            "pads": [
                {
                    "pad_id": "T1",
                    "entity": "SPV_A",
                    "lat_deg": 25.000,
                    "lon_deg": 45.000,
                    "wake_loss_pct": 4.2,
                    "net_aep_gwh": 3.1,
                },
                {
                    "pad_id": "T2",
                    "entity": "SPV_A",
                    "lat_deg": 25.004,
                    "lon_deg": 45.005,
                    "wake_loss_pct": 5.8,
                    "net_aep_gwh": 2.9,
                },
            ],
            "corridor_waypoints": [
                {"name": "Substation_A", "lat_deg": 25.000, "lon_deg": 45.000},
                {"name": "Grid_POC", "lat_deg": 25.012, "lon_deg": 45.018},
            ],
            "width_px": 640,
            "height_px": 360,
            "dpi": 100,
        },
    }


def test_gis_visual_plates_enabled_emits_verified_bundle(tmp_path: Path) -> None:
    scenario = _synthetic_scenario(enabled=True)
    pipeline_result: dict[str, Any] = {
        "run_manifest": {"config_sha256": _SYNTH_SHA256},
    }
    out_dir = tmp_path / DEFAULT_GIS_VISUAL_DIR_NAME
    receipt, status = emit_gis_visual_plates_from_pipeline(
        pipeline_result, scenario, out_dir
    )
    assert receipt is not None
    assert status["status"] == "ok"
    assert len(receipt.plate_paths) == 4
    assert status["admission"] == "candidate"
    assert status["visual_review"] == "unreviewed"
    assert status["release_authorized"] is False
    assert receipt.release_authorized is False
    assert tuple(status["hold_union"]) == HOLD_UNION

    verified = verify_gis_visual_bundle(Path(receipt.manifest_path))
    assert verified.asset_count == 4
    cat = json.loads(Path(receipt.catalogue_path).read_text(encoding="utf-8"))
    for asset in cat["assets"]:
        assert asset["admission"] == "candidate"
        assert asset["visual_review"] == "unreviewed"
    assert _SYNTH_SHA256 in json.dumps(cat)


def test_gis_visual_plates_default_off_and_plan_matrix() -> None:
    # Default-off: scenario without gis_visual_emitter skips cleanly under emit_all=True.
    p_default = plan_emitters({"emit_all": True}, {})
    assert p_default["emit_gis_visual_plates"].run is False
    assert p_default["emit_gis_visual_plates"].status == STATUS_NOT_RUN

    # Scenario opt-in enables under emit_all=True.
    p_scen = plan_emitters({"emit_all": True}, _synthetic_scenario(enabled=True))
    assert p_scen["emit_gis_visual_plates"].run is True
    assert p_scen["emit_gis_visual_plates"].status == STATUS_RUN

    # Run-config enabled=False overrides scenario enabled=True.
    p_override = plan_emitters(
        {"emit_all": True, "gis_visual_emitter": {"enabled": False}},
        _synthetic_scenario(enabled=True),
    )
    assert p_override["emit_gis_visual_plates"].run is False
    assert p_override["emit_gis_visual_plates"].status == STATUS_NOT_RUN

    # Explicit emit_gis_visual_plates=True overrides emit_all=False.
    p_explicit = plan_emitters(
        {"emit_all": False, "emit_gis_visual_plates": True},
        {},
    )
    assert p_explicit["emit_gis_visual_plates"].run is True
    assert p_explicit["emit_gis_visual_plates"].status == STATUS_RUN

    # Explicit emit_gis_visual_plates=False turns it off even when scenario opts in.
    p_off = plan_emitters(
        {"emit_all": True, "emit_gis_visual_plates": False},
        _synthetic_scenario(enabled=True),
    )
    assert p_off["emit_gis_visual_plates"].run is False
    assert p_off["emit_gis_visual_plates"].status == STATUS_OFF


@pytest.mark.parametrize("bad_enabled", [1, 0, "true", "yes", []])
def test_non_boolean_enabled_rejected_everywhere(bad_enabled: Any) -> None:
    from analytics.emit_selection import _needs_gis_visual_plates_opt_in

    # plan_emitters catches applicability errors per owner ruling 2026-11-16 and
    # refuses to enable with the exact validation error recorded in reason.
    d_cfg = plan_emitters(
        {"emit_all": True, "gis_visual_emitter": {"enabled": bad_enabled}}, {}
    )["emit_gis_visual_plates"]
    assert d_cfg.run is False
    assert d_cfg.status == STATUS_NOT_RUN
    assert d_cfg.reason is not None and "must be a boolean" in d_cfg.reason

    d_scen = plan_emitters(
        {"emit_all": True},
        {"gis_visual_emitter": {"enabled": bad_enabled}},
    )["emit_gis_visual_plates"]
    assert d_scen.run is False
    assert d_scen.status == STATUS_NOT_RUN
    assert d_scen.reason is not None and "must be a boolean" in d_scen.reason

    with pytest.raises(ValueError, match="must be a boolean"):
        _needs_gis_visual_plates_opt_in(
            {}, {"gis_visual_emitter": {"enabled": bad_enabled}}
        )
    with pytest.raises(ValueError, match="must be a boolean"):
        _needs_gis_visual_plates_opt_in(
            {"gis_visual_emitter": {"enabled": bad_enabled}}, {}
        )
    with pytest.raises(ValueError, match="must be a boolean"):
        build_gis_visual_spec_from_configs(
            {
                "project": {"name": "Synthetic"},
                "gis_visual_emitter": {
                    "enabled": bad_enabled,
                    "pads": [
                        {
                            "pad_id": "T1",
                            "entity": "SPV_A",
                            "lat_deg": 25.0,
                            "lon_deg": 45.0,
                        }
                    ],
                },
            }
        )


def test_malformed_specs_fail_loudly_even_when_plotting_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ImportError("matplotlib unavailable")

    monkeypatch.setattr(ve, "emit_gis_visual_plates", boom)

    # Duplicate pad_id.
    dup = _synthetic_scenario()
    dup["gis_visual_emitter"]["pads"].append(dict(dup["gis_visual_emitter"]["pads"][0]))
    with pytest.raises(ValidationError, match="Duplicate pad_id"):
        emit_gis_visual_plates_from_pipeline({}, dup, tmp_path / "dup")

    # Partial jetty coordinates.
    partial_jetty = _synthetic_scenario()
    partial_jetty["gis_visual_emitter"]["jetty_lat_deg"] = 25.01
    with pytest.raises(ValidationError, match="jetty_lat_deg and jetty_lon_deg"):
        emit_gis_visual_plates_from_pipeline({}, partial_jetty, tmp_path / "jetty")

    # Unknown extra key.
    extra = _synthetic_scenario()
    extra["gis_visual_emitter"]["unexpected_key"] = 123
    with pytest.raises(ValueError, match="Unknown gis_visual_emitter field"):
        emit_gis_visual_plates_from_pipeline({}, extra, tmp_path / "extra")

    # Out-of-range latitude.
    bad_lat = _synthetic_scenario()
    bad_lat["gis_visual_emitter"]["pads"][0]["lat_deg"] = 120.0
    with pytest.raises(ValidationError):
        emit_gis_visual_plates_from_pipeline({}, bad_lat, tmp_path / "bad_lat")

    # Non-sequence pads.
    bad_pads = _synthetic_scenario()
    bad_pads["gis_visual_emitter"]["pads"] = "not-a-list"
    with pytest.raises(ValueError, match="pads must be a sequence"):
        emit_gis_visual_plates_from_pipeline({}, bad_pads, tmp_path / "bad_pads")


def test_missing_plotting_dependency_records_unavailable_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A2897-02: monkeypatch _load_plotting_deps on the REAL emit_gis_visual_plates
    # so we prove mkdir runs ONLY AFTER optional imports succeed.
    def boom() -> Any:
        raise ImportError("No module named 'matplotlib'")

    monkeypatch.setattr(ve, "_load_plotting_deps", boom)
    target = tmp_path / "plates"
    receipt, status = emit_gis_visual_plates_from_pipeline(
        {}, _synthetic_scenario(enabled=True), target
    )
    assert receipt is None
    assert not target.exists()
    assert status["status"] == "unavailable"
    assert "ImportError" in status["reason"]
    assert status["admission"] == "candidate"
    assert status["visual_review"] == "unreviewed"
    assert status["release_authorized"] is False
    assert tuple(status["hold_union"]) == HOLD_UNION


def test_symlinked_output_dir_and_ancestor_refused(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)
    scenario = _synthetic_scenario(enabled=True)

    with pytest.raises(ValueError, match="symlinked output_dir"):
        emit_gis_visual_plates_from_pipeline({}, scenario, link_dir)

    with pytest.raises(ValueError, match="ancestor must not be a symlink"):
        emit_gis_visual_plates_from_pipeline({}, scenario, link_dir / "nested")

    # Home-level volume-mount symlink (e.g., /Users/<user>/Downloads -> /Volumes/...)
    # must remain accepted as an ancestor, while a nested symlink below it is refused.
    home_dl = Path.home() / "Downloads"
    repo_candidate = home_dl / "dutchbay-epc-model"
    if home_dl.is_symlink() and home_dl.resolve().parts[:2] == ("/", "Volumes"):
        ve._assert_no_symlink_ancestors(repo_candidate / "tmp_nonexistent_w8_probe")
    nested_evil = repo_candidate / "nested_link"
    assert not ve._is_allowed_host_mount_symlink(nested_evil)


def test_pipeline_cli_emit_all_records_unavailable_and_keeps_core_kpis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.analytics.test_emit_selection import (
        _STUB_RESULT,
        _install_recording_emitters,
        _run_cli,
    )

    calls: list[str] = []
    real_from_pipeline = ve.emit_gis_visual_plates_from_pipeline
    _install_recording_emitters(monkeypatch, calls)
    monkeypatch.setattr(ve, "emit_gis_visual_plates_from_pipeline", real_from_pipeline)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ImportError("No module named 'matplotlib'")

    monkeypatch.setattr(ve, "emit_gis_visual_plates", boom)
    _run_cli(tmp_path, _synthetic_scenario(enabled=True))
    out = json.loads(capsys.readouterr().out)
    assert out["kpis"] == _STUB_RESULT["kpis"]
    assert out["gis_visual_plates"]["status"] == "unavailable"
    assert out["gis_visual_plates"]["release_authorized"] is False
    assert out["emitters"]["emit_gis_visual_plates"]["status"] == STATUS_FAILED
    assert "ImportError" in out["emitters"]["emit_gis_visual_plates"]["reason"]


def test_stale_default_gis_outputs_cleared_or_preserved_and_strict_config_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.analytics.test_emit_selection import (
        _install_recording_emitters,
        _run_cli,
    )

    # 1. A2897-01: stale default GIS bundle files are cleared & reported when not run.
    run_dir = tmp_path / "run"
    stale_dir = run_dir / DEFAULT_GIS_VISUAL_DIR_NAME
    stale_dir.mkdir(parents=True)
    stale_png = stale_dir / "pad_layout.png"
    stale_manifest = stale_dir / "MANIFEST.sha256"
    stale_png.write_bytes(b"old")
    stale_manifest.write_text("old", encoding="utf-8")

    calls: list[str] = []
    _install_recording_emitters(monkeypatch, calls)
    _run_cli(tmp_path, {"project": {"name": "Synthetic"}})
    out = json.loads(capsys.readouterr().out)
    assert not stale_png.exists()
    assert not stale_manifest.exists()
    removed = out["emitters"]["emit_gis_visual_plates"]["removed_stale_outputs"]
    assert f"{DEFAULT_GIS_VISUAL_DIR_NAME}/pad_layout.png" in removed
    assert f"{DEFAULT_GIS_VISUAL_DIR_NAME}/MANIFEST.sha256" in removed

    # 2. A2897-01: explicitly targeting the same directory preserves files during clear.
    stale_png.write_bytes(b"keep")
    stale_manifest.write_text("keep", encoding="utf-8")
    _run_cli(
        tmp_path,
        _synthetic_scenario(enabled=True),
        gis_visual_emitter={"enabled": True, "path": str(stale_dir)},
    )
    capsys.readouterr()
    assert stale_png.exists()
    assert stale_manifest.exists()

    # 3. A2897-03: blank / non-string path in run config fails loud under explicit mode.
    for bad_path in ("", "   ", 123):
        with pytest.raises(SystemExit) as exc_info:
            _run_cli(
                tmp_path,
                _synthetic_scenario(enabled=True),
                emit_all=False,
                emit_gis_visual_plates=True,
                gis_visual_emitter={"enabled": True, "path": bad_path},
            )
        assert exc_info.value.code == 1
        err_payload = json.loads(capsys.readouterr().out)
        assert err_payload["error_type"] == "ValueError"
        assert "path must be a non-empty string" in err_payload["error"]

    # 4. N-2897-02/03: scenario-level path, non-str keys, malformed/conflicting sha256.
    scen_path = _synthetic_scenario(enabled=True)
    scen_path["gis_visual_emitter"]["path"] = "/tmp/ignored"
    with pytest.raises(ValueError, match="must be set in run config"):
        build_gis_visual_spec_from_configs(scen_path)

    bad_key_scen = _synthetic_scenario(enabled=True)
    bad_key_scen["gis_visual_emitter"][42] = "bad"
    with pytest.raises(ValueError, match="keys must be strings"):
        build_gis_visual_spec_from_configs(bad_key_scen)

    with pytest.raises(ValueError, match="run_manifest.config_sha256"):
        emit_gis_visual_plates_from_pipeline(
            {"run_manifest": {"config_sha256": "NOT_HEX"}},
            _synthetic_scenario(enabled=True),
            tmp_path / "bad_sha",
        )

    conflict_scen = _synthetic_scenario(enabled=True)
    conflict_scen["gis_visual_emitter"]["config_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="disagrees with run_manifest.config_sha256"):
        emit_gis_visual_plates_from_pipeline(
            {"run_manifest": {"config_sha256": "a" * 64}},
            conflict_scen,
            tmp_path / "conflict_sha",
        )
