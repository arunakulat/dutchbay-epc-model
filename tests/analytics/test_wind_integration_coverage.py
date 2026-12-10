#!/usr/bin/env python
"""Coverage suite for analytics.wind.wind_integration.

Exercises the wind-to-EPC integration bridge end to end:
- AEP loading wrapper (modules-available and disabled branches)
- Capacity-factor reverse derivation (valid, warn, and raise paths)
- Config integration across both documented modes
- The #1615 retirement of the standalone AEP Monte Carlo wrappers

The wind-analytics dependency (``load_aep_from_summary``) is monkeypatched on
the module namespace, so no network, file I/O, or heavy simulation runs here.
Deterministic.

Run:
    pytest tests/analytics/test_wind_integration_coverage.py -q \
        --cov=analytics.wind.wind_integration
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

import analytics.wind.wind_integration as wi

REPO_ROOT = Path(__file__).resolve().parents[2]


# ═════════════════════════════════════════════════════════════════════════════
# FIXTURES
# ═════════════════════════════════════════════════════════════════════════════


@pytest.fixture
def aep_data() -> Dict[str, Any]:
    """Synthetic AEP summary as returned by the loader."""
    return {
        "net_site_aep_gwh": 473.8,
        "capacity_factor": 0.339,
        "n_turbines": 15,
        "rated_power_kw": 10000,
        "source_id": "ECMWF_ERA5_2020_2024_DUTCHBAY",
        "source_type": "ECMWF",
        "provenance": {"iec_standard_version": "61400-12-1:2022"},
    }


@pytest.fixture
def base_config() -> Dict[str, Any]:
    """Minimal finance config with project capacity."""
    return {"project": {"capacity_mw": 150.0}, "tariff": {"usd_per_mwh": 80.0}}


# ═════════════════════════════════════════════════════════════════════════════
# load_aep_for_project
# ═════════════════════════════════════════════════════════════════════════════


def test_load_aep_for_project_happy_path(
    monkeypatch: pytest.MonkeyPatch, aep_data: Dict[str, Any]
) -> None:
    captured: Dict[str, Any] = {}

    def fake_loader(path: str, validate_manifest: bool) -> Dict[str, Any]:
        captured["path"] = path
        captured["validate_manifest"] = validate_manifest
        return aep_data

    monkeypatch.setattr(wi, "WIND_MODULES_AVAILABLE", True)
    monkeypatch.setattr(wi, "load_aep_from_summary", fake_loader, raising=False)

    result = wi.load_aep_for_project("some/aep_summary.json", validate_manifest=False)

    assert result is aep_data
    assert captured["path"] == "some/aep_summary.json"
    assert captured["validate_manifest"] is False


def test_load_aep_for_project_raises_when_modules_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wi, "WIND_MODULES_AVAILABLE", False)
    with pytest.raises(ImportError, match="Wind analytics modules not available"):
        wi.load_aep_for_project("anything.json")


# ═════════════════════════════════════════════════════════════════════════════
# derive_capacity_factor_from_aep
# ═════════════════════════════════════════════════════════════════════════════


def test_derive_capacity_factor_typical() -> None:
    cf = wi.derive_capacity_factor_from_aep(net_aep_gwh=473.8, capacity_mw=150.0)
    # 473.8 / (150 * 8.760) == 0.3606...
    assert cf == pytest.approx(473.8 / (150.0 * 8.760))
    assert 0.15 <= cf <= 0.60


def test_derive_capacity_factor_zero_capacity_raises() -> None:
    with pytest.raises(ValueError, match="capacity_mw must be positive"):
        wi.derive_capacity_factor_from_aep(net_aep_gwh=100.0, capacity_mw=0.0)


def test_derive_capacity_factor_negative_aep_raises() -> None:
    with pytest.raises(ValueError, match="net_aep_gwh cannot be negative"):
        wi.derive_capacity_factor_from_aep(net_aep_gwh=-1.0, capacity_mw=150.0)


def test_derive_capacity_factor_above_one_raises() -> None:
    # AEP far exceeds the 100%-CF ceiling -> CF > 1 -> raise.
    with pytest.raises(ValueError, match="outside valid range"):
        wi.derive_capacity_factor_from_aep(net_aep_gwh=10_000.0, capacity_mw=1.0)


def test_derive_capacity_factor_low_cf_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # CF ~= 0.076, below the typical 15% floor -> warning, no raise.
    with caplog.at_level("WARNING", logger=wi.logger.name):
        cf = wi.derive_capacity_factor_from_aep(net_aep_gwh=100.0, capacity_mw=150.0)
    assert cf < 0.15
    assert any("outside typical wind range" in r.message for r in caplog.records)


# ═════════════════════════════════════════════════════════════════════════════
# integrate_aep_into_config
# ═════════════════════════════════════════════════════════════════════════════


def test_integrate_mode1_direct_injection(
    base_config: Dict[str, Any], aep_data: Dict[str, Any]
) -> None:
    out = wi.integrate_aep_into_config(config=base_config, aep_data=aep_data)

    assert "aep" not in base_config  # input not mutated
    block = out["aep"]
    assert block["net_aep_gwh"] == 473.8
    assert block["source_id"] == aep_data["source_id"]
    assert block["source_type"] == aep_data["source_type"]
    assert block["provenance"] == aep_data["provenance"]
    assert "monte_carlo_results" not in block
    assert block["capacity_factor_derived"] == pytest.approx(473.8 / (150.0 * 8.760))


def test_integrate_mode2_load_from_data_lake(
    monkeypatch: pytest.MonkeyPatch,
    base_config: Dict[str, Any],
    aep_data: Dict[str, Any],
) -> None:
    monkeypatch.setattr(wi, "WIND_MODULES_AVAILABLE", True)
    monkeypatch.setattr(
        wi,
        "load_aep_from_summary",
        lambda path, validate_manifest: aep_data,
        raising=False,
    )
    out = wi.integrate_aep_into_config(config=base_config, aep_summary_path="aep.json")
    assert out["aep"]["net_aep_gwh"] == 473.8
    assert out["aep"]["source_id"] == aep_data["source_id"]


def test_integrate_no_aep_returns_config_unchanged(
    base_config: Dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger=wi.logger.name):
        out = wi.integrate_aep_into_config(config=base_config)
    assert "aep" not in out
    assert out == base_config
    assert any("No AEP data provided" in r.message for r in caplog.records)


def test_integrate_capacity_from_parameters_path(aep_data: Dict[str, Any]) -> None:
    # Capacity resolved from the parameters.capacity_mw fallback path.
    config = {"parameters": {"capacity_mw": 149.5}}
    out = wi.integrate_aep_into_config(config=config, aep_data=aep_data)
    assert out["aep"]["capacity_factor_derived"] == pytest.approx(
        473.8 / (149.5 * 8.760)
    )


def test_integrate_missing_capacity_raises(aep_data: Dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="capacity_mw not found"):
        wi.integrate_aep_into_config(config={"project": {}}, aep_data=aep_data)


# ═════════════════════════════════════════════════════════════════════════════
# Module-level import-fallback (graceful degradation)
# ═════════════════════════════════════════════════════════════════════════════


def test_import_fallback_disables_wind_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reimport the module with its wind deps broken to hit the except branch.

    Forces ``ImportError`` on the two optional submodules the module pulls in at
    load time, then reloads it: ``WIND_MODULES_AVAILABLE`` must flip to ``False``
    and a warning is emitted. The original module object is restored afterwards
    so other tests keep their live wind dependencies.
    """
    broken = "analytics.loader.aep_loader"
    original = sys.modules.get(broken)
    # A module object lacking ``load_aep_from_summary`` triggers the ImportError
    # raised by ``from ... import load_aep_from_summary``.
    monkeypatch.setitem(
        sys.modules,
        broken,
        importlib.util.module_from_spec(
            importlib.machinery.ModuleSpec(broken, loader=None)
        ),
    )
    try:
        reloaded = importlib.reload(wi)
        assert reloaded.WIND_MODULES_AVAILABLE is False
    finally:
        if original is not None:
            sys.modules[broken] = original
        importlib.reload(wi)

    # Sanity: after restoration the live module is healthy again.
    assert wi.WIND_MODULES_AVAILABLE is True


# ═════════════════════════════════════════════════════════════════════════════
# #1615: standalone AEP Monte Carlo retired
# ═════════════════════════════════════════════════════════════════════════════


def test_standalone_aep_monte_carlo_is_retired(base_config: Dict[str, Any]) -> None:
    """#1615: the off-path MC driver and its wrappers are gone, not silently ignored."""
    try:
        spec = importlib.util.find_spec("analytics.simulation.monte_carlo_aep")
    except ModuleNotFoundError:  # the analytics.simulation package went with it
        spec = None
    assert spec is None
    for name in ("run_aep_monte_carlo", "compute_aep_p_values"):
        assert not hasattr(wi, name)
        assert name not in wi.__all__
    with pytest.raises(TypeError, match="monte_carlo_config"):
        wi.integrate_aep_into_config(  # type: ignore[call-arg]
            config=base_config, monte_carlo_config={"use_p_value": 90}
        )
