"""Synthetic controls for actual PyWake mixed-height screening."""

import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, replace
from math import fsum
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf

import scripts.run_wind_analysis_v14 as runner
from analytics.contracts_v14 import CANONICAL_WIND_INTERFACE_FIELDS
from wind_resource.bankable_aep import (
    HeightScreenResource,
    HeightScreenTurbine,
    model_wake_loss,
    run_hub_height_screen,
    screen_mixed_heights,
)

CURVE = (0.0, 3.0, 5.0, 8.0, 11.0, 15.0, 25.0, 30.0)
POWER = (0.0, 0.0, 100.0, 500.0, 1500.0, 2000.0, 2000.0, 0.0)
CT = (0.0, 0.8, 0.8, 0.8, 0.7, 0.3, 0.1, 0.0)
RESOURCE = HeightScreenResource(
    "synthetic", 100.0, (0.25,) * 4, (8.0,) * 4, (2.0,) * 4, 0.0, 0.1
)
A = HeightScreenTurbine(
    "a", "owner-a", 0.0, 0.0, 100.0, 80.0, CURVE, POWER, CT, "fixture"
)
B = replace(A, turbine_id="b", owner_id="owner-b", x_m=500.0)


def test_homogeneous_parity_with_existing_wake_engine() -> None:
    result = screen_mixed_heights((A, B), RESOURCE)
    reference = model_wake_loss(
        wind_speed_ms=CURVE,
        power_kw=POWER,
        thrust_coefficient=CT,
        rotor_diameter_m=80.0,
        hub_height_m=100.0,
        layout_x_m=(0.0, 500.0),
        layout_y_m=(0.0, 0.0),
        weibull_a=8.0,
        weibull_k=2.0,
        wind_rose_freq=(0.25,) * 4,
        turbulence_intensity=0.1,
    )
    assert result.total.gross_gwh == pytest.approx(reference.aep_gross_gwh, rel=1e-10)
    assert result.total.waked_gwh == pytest.approx(reference.aep_wake_gwh, rel=1e-10)


def test_mixed_height_shear_and_single_turbine_no_wake() -> None:
    resource = replace(RESOURCE, shear_alpha=0.2)
    low = screen_mixed_heights((A,), resource)
    high = screen_mixed_heights((replace(A, hub_height_m=150.0),), resource)
    assert low.total.waked_gwh == pytest.approx(low.total.gross_gwh)
    assert high.total.waked_gwh == pytest.approx(high.total.gross_gwh)
    assert high.total.gross_gwh > low.total.gross_gwh
    # At the reference height, changing shear alone cannot change gross AEP.
    assert low.total.gross_gwh == pytest.approx(
        screen_mixed_heights((A,), RESOURCE).total.gross_gwh
    )


def test_reciprocal_owner_ledger_and_order_invariance() -> None:
    high = replace(B, hub_height_m=120.0)
    r = screen_mixed_heights((A, high), replace(RESOURCE, shear_alpha=0.15))
    reverse = screen_mixed_heights((high, A), replace(RESOURCE, shear_alpha=0.15))
    assert r.total.waked_gwh == pytest.approx(reverse.total.waked_gwh)
    assert r.total.gross_gwh == pytest.approx(fsum(e.gross_gwh for _, e in r.owners))
    assert r.total.waked_gwh == pytest.approx(fsum(e.waked_gwh for _, e in r.owners))
    assert all(e.waked_gwh < e.gross_gwh for _, e in r.owners)


def test_duplicate_physical_turbine_and_coordinate_refused() -> None:
    with pytest.raises(ValueError, match="population"):
        screen_mixed_heights((A, A), RESOURCE)
    with pytest.raises(ValueError, match="coordinates"):
        screen_mixed_heights((A, replace(B, x_m=0.0)), RESOURCE)


@pytest.mark.parametrize(
    "resource",
    [
        replace(RESOURCE, reference_height_m=0.0),
        replace(RESOURCE, sector_frequency=(0.1,) * 4),
        replace(RESOURCE, shear_alpha=float("nan")),
        replace(RESOURCE, turbulence_intensity=0.0),
    ],
)
def test_invalid_resource_refused(resource: HeightScreenResource) -> None:
    with pytest.raises(ValueError):
        screen_mixed_heights((A,), resource)


def test_invalid_geometry_and_curve_refused() -> None:
    with pytest.raises(ValueError, match="geometry"):
        screen_mixed_heights((replace(A, hub_height_m=30.0),), RESOURCE)
    with pytest.raises(ValueError, match="curve"):
        screen_mixed_heights((replace(A, power_kw=(1.0,)),), RESOURCE)


def _payload() -> dict[str, Any]:
    return {
        "schema": "dutchbay.hub_height_screen.input.v1",
        "coordinate_basis_id": "synthetic-local-metres",
        "curve_density_kgm3": 1.225,
        "resource": asdict(replace(RESOURCE, shear_alpha=0.2)),
        "turbines": [asdict(A), asdict(B)],
        "baseline_id": "base",
        "candidates": [
            {"candidate_id": "base", "heights_m": {"a": 100.0, "b": 100.0}},
            {"candidate_id": "mixed", "heights_m": {"a": 100.0, "b": 140.0}},
        ],
    }


def _write(tmp_path: Path, data: dict[str, Any]) -> tuple[Path, str]:
    path = tmp_path / "fixture.json"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def test_frozen_candidate_batch_matches_kernel(tmp_path: Path) -> None:
    path, digest = _write(tmp_path, _payload())
    out = run_hub_height_screen(path, digest)
    assert out["canonical_finance_eligible"] is False
    assert out["finance_wiring_enabled"] is False
    assert not CANONICAL_WIND_INTERFACE_FIELDS.intersection(out)
    assert "cashflow_export" not in out
    assert [r["candidate_id"] for r in out["candidates"]] == ["base", "mixed"]
    expected = screen_mixed_heights(
        (A, replace(B, hub_height_m=140.0)), replace(RESOURCE, shear_alpha=0.2)
    )
    assert out["candidates"][1]["distribution_energy"] == asdict(expected)


@pytest.mark.parametrize(
    "mutation, match",
    [
        ("missing", "coverage"),
        ("baseline", "baseline"),
        ("duplicate", "configuration"),
        ("boolean", "finite number"),
        ("invalid_geometry", "geometry"),
        ("extra", "expected exactly"),
    ],
)
def test_invalid_batch_fails_before_any_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str, match: str
) -> None:
    data = _payload()
    if mutation == "missing":
        del data["candidates"][1]["heights_m"]["a"]
    elif mutation == "baseline":
        data["baseline_id"] = "missing"
    elif mutation == "duplicate":
        data["candidates"][1]["heights_m"] = data["candidates"][0]["heights_m"]
    elif mutation == "boolean":
        data["candidates"][1]["heights_m"]["a"] = True
    elif mutation == "invalid_geometry":
        data["candidates"][1]["heights_m"]["a"] = 20.0
    else:
        data["candidates"][1]["capex_usd"] = 1
    path, digest = _write(tmp_path, data)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("invalid candidate reached PyWake")

    monkeypatch.setattr("wind_resource.bankable_aep.screen_mixed_heights", forbidden)
    with pytest.raises(ValueError, match=match):
        run_hub_height_screen(path, digest)


def test_changed_input_and_duplicate_json_key(tmp_path: Path) -> None:
    path, digest = _write(tmp_path, _payload())
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        run_hub_height_screen(path, "0" * 64)
    raw = b'{"schema":"first","schema":"second"}'
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="duplicate height-screen JSON key"):
        run_hub_height_screen(path, hashlib.sha256(raw).hexdigest())
    assert digest != hashlib.sha256(raw).hexdigest()


def test_cli_opt_in_segregated_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, digest = _write(tmp_path, _payload())

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("screening mode invoked legacy bankable wind pipeline")

    monkeypatch.setattr(runner, "WindPipeline", forbidden)
    cfg = OmegaConf.create(
        {
            "hub_height_screen": {
                "enabled": True,
                "input_json": str(path),
                "input_sha256": digest,
            }
        }
    )
    runner.cli.__wrapped__(cfg)
    out = json.loads(capsys.readouterr().out)
    assert out["output_class"] == "distribution_screening_only"
    assert out["canonical_finance_eligible"] is False
    assert "cashflow_export" not in out


def test_cli_missing_digest_fails_loud(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = OmegaConf.create(
        {
            "hub_height_screen": {
                "enabled": True,
                "input_json": "never-read.json",
                "input_sha256": None,
            }
        }
    )
    with pytest.raises(SystemExit) as exc:
        runner.cli.__wrapped__(cfg)
    assert exc.value.code == 1
    assert "input_sha256" in json.loads(capsys.readouterr().out)["error"]


def test_cli_default_off_preserves_legacy_missing_location(
    capsys: pytest.CaptureFixture[str],
) -> None:
    legacy = OmegaConf.create({})
    with pytest.raises(SystemExit):
        runner.cli.__wrapped__(legacy)
    expected = json.loads(capsys.readouterr().out)
    cfg = OmegaConf.load(
        Path(__file__).resolve().parents[2] / "conf/wind_analysis.yaml"
    )
    assert cfg.hub_height_screen.enabled is False
    with pytest.raises(SystemExit):
        runner.cli.__wrapped__(cfg)
    assert json.loads(capsys.readouterr().out) == expected


def test_real_hydra_cli_opt_in(tmp_path: Path) -> None:
    path, digest = _write(tmp_path, _payload())
    root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/run_wind_analysis_v14.py"),
            "hub_height_screen.enabled=true",
            f"hub_height_screen.input_json={path}",
            f"hub_height_screen.input_sha256={digest}",
            f"hydra.run.dir={tmp_path / 'hydra'}",
            "hydra.output_subdir=null",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=90,
    )
    out = json.loads(proc.stdout)
    assert out["schema"] == "dutchbay.hub_height_screen.output.v1"
    assert out["baseline_id"] == "base"
    assert len(out["candidates"]) == 2
    assert "cashflow_export" not in out
