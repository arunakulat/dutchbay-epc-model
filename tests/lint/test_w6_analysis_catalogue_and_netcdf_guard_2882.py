"""Independent TEST-01 suite for W6 (#2882): analysis catalogue & NetCDF ABI ingress guard."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from analytics.netcdf_abi_guard import NetcdfAbiGuardError
from scripts.list_analyses import (
    CATALOGUE_SCHEMA,
    VALID_FAMILIES,
    filter_analyses,
    load_analysis_catalogue,
)
from wind_resource.era5_retrieval import _ensure_netcdf_abi_qualified
from wind_resource.netcdf_import_qualify import NativeImportQualificationError

REPO_ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = REPO_ROOT / "docs" / "MODULE_COVERAGE_MAP.md"
_SCRIPT_ROW_RE = re.compile(r"^\| `([^`]+)` \| script \| `([^`]+)` \|")


def _script_rows_from_coverage_map() -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in MAP_PATH.read_text(encoding="utf-8").splitlines():
        match = _SCRIPT_ROW_RE.match(line)
        if match:
            mod, entry = match.groups()
            rows[mod] = entry
    return rows


def test_analysis_catalogue_has_exact_1to1_parity_with_coverage_map() -> None:
    catalogue = load_analysis_catalogue()
    assert catalogue["schema"] == CATALOGUE_SCHEMA
    expected = _script_rows_from_coverage_map()
    assert len(expected) >= 46

    entries = catalogue["entries"]
    actual_modules = {e["module"] for e in entries}
    assert actual_modules == set(expected), (
        f"missing={sorted(set(expected) - actual_modules)}, "
        f"stale={sorted(actual_modules - set(expected))}"
    )
    required_keys = {
        "id",
        "module",
        "entrypoint",
        "family",
        "applicable_technologies",
        "required_inputs",
        "optional_dependencies",
        "output_contract",
        "private_output_required",
    }
    seen_ids: set[str] = set()
    for entry in entries:
        assert set(entry) == required_keys
        assert entry["id"] not in seen_ids
        seen_ids.add(entry["id"])
        assert entry["entrypoint"] == expected[entry["module"]]
        assert entry["family"] in VALID_FAMILIES
        assert (
            isinstance(entry["applicable_technologies"], list)
            and len(entry["applicable_technologies"]) >= 1
        )
        assert (
            isinstance(entry["required_inputs"], list)
            and len(entry["required_inputs"]) >= 1
        )
        assert isinstance(entry["optional_dependencies"], list)
        assert isinstance(entry["output_contract"], str) and entry["output_contract"]
        assert isinstance(entry["private_output_required"], bool)


def test_list_analyses_cli_filters_json() -> None:
    cat = load_analysis_catalogue()
    gis = filter_analyses(cat, family="gis_terrain")
    assert gis["count"] > 0
    assert all(e["family"] == "gis_terrain" for e in gis["entries"])

    hydro = filter_analyses(cat, technology="hydro")
    hydro_mods = {e["module"] for e in hydro["entries"]}
    assert "hydro_resource.hydro_producer" in hydro_mods

    proc = subprocess.run(
        [
            sys.executable,
            "scripts/list_analyses.py",
            "family=resource_producer",
            "technology=wind",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["schema"] == CATALOGUE_SCHEMA
    assert payload["count"] == len(payload["entries"]) and payload["count"] > 0
    assert all(e["family"] == "resource_producer" for e in payload["entries"])

    bad_tech_proc = subprocess.run(
        [sys.executable, "scripts/list_analyses.py", "technology=nuclear"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_tech_proc.returncode == 2
    tech_err = json.loads(bad_tech_proc.stderr)["error"]
    assert "Invalid technology filter" in tech_err
    for expected_tech in ("all", "bess", "hydro", "solar", "wind"):
        assert expected_tech in tech_err

    for valid_tech in ("all", "bess", "hydro", "solar", "wind"):
        res = filter_analyses(cat, technology=valid_tech)
        assert res["count"] > 0

    bad = subprocess.run(
        [sys.executable, "scripts/list_analyses.py", "family=nonexistent"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2
    assert "Invalid family filter" in bad.stderr


def test_netcdf_ingress_guard_fails_loud_and_passes_healthy() -> None:
    def _healthy_importer(name: str) -> Any:
        if name == "numpy":
            return SimpleNamespace(__version__="2.1.0")
        if name == "netCDF4":
            return SimpleNamespace(
                __version__="1.7.2",
                __netcdf4libversion__="4.9.2",
                __hdf5libversion__="1.14.5",
                Dataset=object,
            )
        if name == "xarray":
            return SimpleNamespace(__version__="2025.1.0")
        raise ModuleNotFoundError(name)

    imp_rcpt, abi_rcpt = _ensure_netcdf_abi_qualified(
        importer=_healthy_importer, verify_roundtrip=False
    )
    assert imp_rcpt.qualified is True
    assert imp_rcpt.xarray_version == "2025.1.0"
    assert abi_rcpt.abi_compatible is True
    assert abi_rcpt.bankable is False

    # Broken netCDF4 import fails loudly on ABI guard (called first).
    def _broken_nc(name: str) -> Any:
        if name == "netCDF4":
            raise ImportError("libhdf5.so missing")
        return _healthy_importer(name)

    with pytest.raises(NetcdfAbiGuardError, match="netCDF4"):
        _ensure_netcdf_abi_qualified(importer=_broken_nc, verify_roundtrip=False)

    # Broken xarray import fails loudly with NativeImportQualificationError.
    def _broken_xr(name: str) -> Any:
        if name == "xarray":
            raise ImportError("xarray missing")
        return _healthy_importer(name)

    with pytest.raises(NativeImportQualificationError, match="xarray"):
        _ensure_netcdf_abi_qualified(importer=_broken_xr, verify_roundtrip=False)

    # Simulated RuntimeWarning("numpy.ndarray size changed") on COLD import (call == 1)
    # MUST be caught because qualify_netcdf_abi runs FIRST.
    calls = {"nc": 0}
    order: list[str] = []

    def _warn_on_cold_import(name: str) -> Any:
        order.append(name)
        if name == "netCDF4":
            calls["nc"] += 1
            if calls["nc"] == 1:
                warnings.warn(
                    "numpy.ndarray size changed", RuntimeWarning, stacklevel=1
                )
        return _healthy_importer(name)

    with pytest.raises(NetcdfAbiGuardError, match="numpy.ndarray size changed"):
        _ensure_netcdf_abi_qualified(
            importer=_warn_on_cold_import, verify_roundtrip=False
        )
    assert calls["nc"] == 1
    assert order == ["numpy", "netCDF4"]

    # Confirm healthy call order: qualify_netcdf_abi (numpy, netCDF4) before xarray check.
    healthy_order: list[str] = []

    def _recording_importer(name: str) -> Any:
        healthy_order.append(name)
        return _healthy_importer(name)

    _ensure_netcdf_abi_qualified(importer=_recording_importer, verify_roundtrip=False)
    assert healthy_order.index("netCDF4") < healthy_order.index("xarray")


def test_default_roundtrip_qualification_and_process_era5_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default _ensure_netcdf_abi_qualified() executes a real round-trip probe."""
    imp_rcpt, abi_rcpt = _ensure_netcdf_abi_qualified()
    assert imp_rcpt.qualified is True
    assert abi_rcpt.abi_compatible is True
    assert abi_rcpt.roundtrip_verified is True

    # scripts/process_era5_wind_data.py must fail closed before xr.open_dataset.
    import importlib.util
    import types

    script_path = REPO_ROOT / "scripts" / "process_era5_wind_data.py"
    spec = importlib.util.spec_from_file_location(
        "process_era5_wind_data_w6b", script_path
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    opened = {"called": False}
    fake_xr = types.ModuleType("xarray")

    def _forbidden_open(_path: Any) -> Any:
        opened["called"] = True
        raise AssertionError("xr.open_dataset must not be called on ABI failure")

    fake_xr.open_dataset = _forbidden_open  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "xarray", fake_xr)

    def _fail_abi() -> Any:
        raise NetcdfAbiGuardError("simulated ABI failure")

    monkeypatch.setattr(mod, "_ensure_netcdf_abi_qualified", _fail_abi)
    with pytest.raises(NetcdfAbiGuardError, match="simulated ABI failure"):
        mod.load_era5_netcdf("ignored.nc")
    assert opened["called"] is False


def test_list_analyses_cli_and_loader_hardening(tmp_path: Path) -> None:
    cat = load_analysis_catalogue()
    # Empty / whitespace-only filters raise ValueError instead of silently dropping filter.
    for bad_tech in ("", "   "):
        with pytest.raises(ValueError, match="technology filter"):
            filter_analyses(cat, technology=bad_tech)
    for bad_fam in ("", "   "):
        with pytest.raises(ValueError, match="family filter"):
            filter_analyses(cat, family=bad_fam)

    # Interpolation syntax rejected without resolving env secret values.
    env = {"HOME": str(tmp_path), "TEST_SECRET_VALUE": "do-not-leak-xyz"}
    for bad_args in (
        ["family=${oc.env:TEST_SECRET_VALUE}"],
        ["technology=${oc.env:TEST_SECRET_VALUE}"],
        ["--help"],
        ["not_a_kv_pair"],
        ["family=123"],
    ):
        proc = subprocess.run(
            [sys.executable, "scripts/list_analyses.py", *bad_args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert (
            proc.returncode == 2
        ), f"expected exit 2 for {bad_args}, got {proc.returncode}"
        assert "do-not-leak-xyz" not in proc.stderr
        assert "do-not-leak-xyz" not in proc.stdout
        assert json.loads(proc.stderr)["error"]

    # Duplicate YAML keys rejected.
    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text(
        "schema: dutchbay.analysis_catalogue.v1\nschema: dutchbay.analysis_catalogue.v1\nentries: []\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_analysis_catalogue(dup_yaml)

    # Symlinked YAML file rejected.
    real_yaml = tmp_path / "real.yaml"
    real_yaml.write_text(
        "schema: dutchbay.analysis_catalogue.v1\nentries: []\n",
        encoding="utf-8",
    )
    link_yaml = tmp_path / "link.yaml"
    link_yaml.symlink_to(real_yaml)
    with pytest.raises(ValueError, match="symlink"):
        load_analysis_catalogue(link_yaml)

    # Bad schema (missing/extra keys, wrong types) rejected inside loader.
    bad_schema_yaml = tmp_path / "bad.yaml"
    bad_schema_yaml.write_text(
        """
schema: dutchbay.analysis_catalogue.v1
entries:
  - id: bad_entry
    module: analytics.bad
    entrypoint: analytics.bad
    family: gis_terrain
    applicable_technologies: [wind]
    required_inputs: [scenario_config]
    optional_dependencies: []
    output_contract: json
    private_output_required: "false"
    unexpected_extra: 1
""".lstrip(),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="schema key mismatch"):
        load_analysis_catalogue(bad_schema_yaml)

    bad_type_yaml = tmp_path / "bad_type.yaml"
    bad_type_yaml.write_text(
        """
schema: dutchbay.analysis_catalogue.v1
entries:
  - id: bad_entry
    module: analytics.bad
    entrypoint: analytics.bad
    family: gis_terrain
    applicable_technologies: [wind]
    required_inputs: [scenario_config]
    optional_dependencies: []
    output_contract: json
    private_output_required: "false"
""".lstrip(),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="private_output_required must be a boolean"):
        load_analysis_catalogue(bad_type_yaml)
