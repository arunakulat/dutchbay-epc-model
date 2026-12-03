"""Single-snapshot SHA-256 curve digest binding regressions for site wind screening (#2004)."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = (
    REPO_ROOT / "docs" / "research" / "envision14_wariyapola_2026_11_24" / "tools"
)
SCRIPT_PATH = TOOLS_DIR / "reproduce_wind_screening.py"


def _load_module() -> Any:
    sys.path.insert(0, str(TOOLS_DIR))
    try:
        spec = importlib.util.spec_from_file_location(
            "reproduce_wind_screening_2004", SCRIPT_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if str(TOOLS_DIR) in sys.path:
            sys.path.remove(str(TOOLS_DIR))


def _synthetic_curve_csv(*, mid_scale: float = 1.0) -> bytes:
    lines = ["wind_speed_ms,power_kw,thrust_coefficient"]
    for i in range(45):
        ws = 3.0 + 0.5 * i
        frac = min(1.0, max(0.0, (ws - 3.0) / 8.0))
        kw = 10500.0 if ws >= 11.0 else round(10500.0 * (frac**2) * mid_scale, 3)
        ct = round(max(0.08, min(0.85, 0.82 - 0.025 * (ws - 3.0))), 4)
        lines.append(f"{ws:.1f},{kw:.3f},{ct:.4f}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_load_curve_accepts_matching_digest_and_clips_derate(tmp_path: Path) -> None:
    mod = _load_module()
    raw = _synthetic_curve_csv(mid_scale=1.0)
    digest = hashlib.sha256(raw).hexdigest()
    curve = tmp_path / "syn_curve_a.csv"
    curve.write_bytes(raw)
    ws, power_kw, ct = mod._load_curve(
        curve, 9500.0, 10500.0, expected_sha256=digest
    )
    assert len(ws) == 45
    assert float(power_kw.max()) == pytest.approx(9500.0)
    assert float(ct.max()) < 1.0


def test_load_curve_refuses_plausible_substituted_curve(tmp_path: Path) -> None:
    """Two distinct plausible 45-row curves must fail closed when pinned to curve A's digest."""
    mod = _load_module()
    raw_a = _synthetic_curve_csv(mid_scale=1.0)
    raw_b = _synthetic_curve_csv(mid_scale=0.95)
    assert raw_a != raw_b
    digest_a = hashlib.sha256(raw_a).hexdigest()
    curve_b = tmp_path / "syn_curve_b.csv"
    curve_b.write_bytes(raw_b)
    with pytest.raises(ValueError, match="SHA256 digest mismatch"):
        mod._load_curve(curve_b, 9500.0, 10500.0, expected_sha256=digest_a)


@pytest.mark.parametrize("bad_digest", ["", "not-a-digest", "a" * 63, "g" * 64, None])
def test_load_curve_refuses_missing_or_malformed_digest(
    tmp_path: Path, bad_digest: Any
) -> None:
    mod = _load_module()
    curve = tmp_path / "syn_curve.csv"
    curve.write_bytes(_synthetic_curve_csv())
    with pytest.raises(ValueError, match="expected_sha256"):
        mod._load_curve(curve, 9500.0, 10500.0, expected_sha256=bad_digest)


def test_execute_validates_digest_before_reading_resource_or_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct callers to execute() cannot bypass digest validation even if resource/layout paths are absent."""
    mod = _load_module()
    curve = tmp_path / "syn_curve.csv"
    curve.write_bytes(_synthetic_curve_csv())
    monkeypatch.delenv("SYN_CURVE_SHA256_ENV", raising=False)
    cfg = {
        "turbine": {
            "curve_sha256_environment": "SYN_CURVE_SHA256_ENV",
            "derate_clip_kw": 9500.0,
            "nameplate_kw": 10500.0,
        },
        "resource": {"rose_csv": "nonexistent_rose.csv"},
        "site_layout": "nonexistent_layout.yaml",
    }
    with pytest.raises(ValueError, match="expected_sha256"):
        mod.execute(cfg, curve, tmp_path)


def test_load_curve_reads_file_once_immutable_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    raw = _synthetic_curve_csv()
    digest = hashlib.sha256(raw).hexdigest()
    curve = tmp_path / "syn_curve_once.csv"
    curve.write_bytes(raw)

    reads = 0
    orig_read_bytes = Path.read_bytes

    def counting_read_bytes(self: Path) -> bytes:
        nonlocal reads
        if self == curve:
            reads += 1
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    mod._load_curve(curve, 9500.0, 10500.0, expected_sha256=digest)
    assert reads == 1
