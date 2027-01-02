"""Adversarial regression suite for Phase 3 PR-A3 security & schema hardening (#3061).

Covers all 7 verified Wave 1 findings:
1. ``W1-H2-B04`` — ``analytics/aep_provenance.py`` pre-resolution traversal/symlink/root-containment
   on ``approved_sources_yaml`` and detached per-run manifests (no process-global
   ``APPROVED_SOURCES`` pollution across independent runs).
2. ``W1-H2-M06`` — ``analytics/aep_provenance.py:default_provenance_policy`` strict boolean
   validation (``"false"`` does not coerce to ``True``) and explicit UTF-8 reading.
3. ``W1-H2-M07`` — ``analytics/aep_reconciliation.py`` intermediate-directory symlink rejection,
   ``..`` traversal refusal, out-of-root absolute-path refusal, and UTF-8 regular-file reads.
4. ``W1-H4-M01`` — ``analytics/jurisdiction_packs/schema.py`` and ``scenario_binding.py``
   duplicate-YAML-key refusal via ``load_unique_yaml``.
5. ``W1-H4-M02`` — ``analytics/loader/unique_keys.py:load_unique_json`` fail-closed refusal of
   non-standard ``NaN``, ``Infinity``, and ``-Infinity`` JSON constants.
6. ``W1-H4-M06`` — ``analytics/loader/aep_loader.py`` ``allow_nan=False`` checksum guard,
   finite non-``bool`` physically bounded scalar validation, duplicate-key YAML refusal,
   UTC-aware ``validation_date``, and unsupported export suffix refusal.
7. ``W1-H4-M08`` — ``analytics/schema_guard.py`` narrowed hydro/validator exception catches
   (programming bugs are not masked as config errors) and surfaced jurisdiction-pack
   tax-resolution refusal diagnostics.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

import analytics.aep_provenance as aep_prov
from analytics.aep_provenance import (
    AepProvenanceError,
    build_scenario_approved_sources_manifest,
    default_provenance_policy,
    enforce_aep_provenance,
    register_scenario_approved_sources,
)
from analytics.aep_reconciliation import (
    AepReconciliationError,
    collect_bankable_net_aep_gwh,
    collect_bankable_net_aep_p90_gwh,
)
from analytics.config_schema import RequiredFieldSpec, register_required_fields
from analytics.jurisdiction_packs import scenario_binding as jp_binding
from analytics.jurisdiction_packs import schema as jp_schema
from analytics.loader import aep_loader
from analytics.loader.aep_loader import (
    APPROVED_SOURCES,
    compute_checksum_sha256,
    export_provenance_report,
    load_aep_from_summary,
    load_approved_sources_from_yaml,
)
from analytics.loader.unique_keys import DuplicateKeyError, load_unique_json
from analytics.schema_guard import ConfigValidationError, validate_config_for_v14

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. W1-H2-B04 & W1-H2-M06: analytics/aep_provenance.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hostile_path",
    [
        "/etc/hosts",
        "../../etc/hosts",
        "scenarios/../../../etc/passwd",
        "   ",
        "bad\x00path.yaml",
    ],
)
def test_aep_provenance_rejects_traversal_and_outside_root_paths(
    hostile_path: str,
) -> None:
    cfg: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": "OEM_TEST_PRA3_PC",
                "approved_sources_yaml": hostile_path,
            }
        }
    }
    with pytest.raises(AepProvenanceError):
        register_scenario_approved_sources(cfg, "<hostile>")


def test_aep_provenance_rejects_file_and_directory_symlinks(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_manifest = real_dir / "approved.yaml"
    real_manifest.write_text(
        "OEM_PRA3_REAL_PC:\n"
        "  type: OEM\n"
        "  description: Vetted project curve\n"
        "  iec_standard: '61400-12-1:2022'\n",
        encoding="utf-8",
    )

    # Direct file symlink
    file_link = tmp_path / "link_approved.yaml"
    file_link.symlink_to(real_manifest)
    cfg_file_link: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": "OEM_PRA3_REAL_PC",
                "approved_sources_yaml": str(file_link),
            }
        }
    }
    with pytest.raises(AepProvenanceError, match="symlink"):
        register_scenario_approved_sources(
            cfg_file_link, "<file-symlink>", repo_root=tmp_path
        )

    # Intermediate directory symlink
    dir_link = tmp_path / "link_dir"
    dir_link.symlink_to(real_dir)
    cfg_dir_link: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": "OEM_PRA3_REAL_PC",
                "approved_sources_yaml": str(dir_link / "approved.yaml"),
            }
        }
    }
    with pytest.raises(AepProvenanceError, match="symlink"):
        register_scenario_approved_sources(
            cfg_dir_link, "<dir-symlink>", repo_root=tmp_path
        )

    # Directory passed instead of a regular file
    cfg_is_dir: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": "OEM_PRA3_REAL_PC",
                "approved_sources_yaml": str(real_dir),
            }
        }
    }
    with pytest.raises(AepProvenanceError):
        register_scenario_approved_sources(
            cfg_is_dir, "<dir-not-file>", repo_root=tmp_path
        )

    # World-writable temp paths are NOT trusted by default without explicit repo_root / scenario config_path!
    cfg_unanchored_tmp: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": "OEM_PRA3_REAL_PC",
                "approved_sources_yaml": str(real_manifest),
            }
        }
    }
    with pytest.raises(AepProvenanceError, match="outside allowed"):
        register_scenario_approved_sources(cfg_unanchored_tmp, "<inline>")
    with pytest.raises(AepProvenanceError, match="outside allowed"):
        register_scenario_approved_sources(cfg_unanchored_tmp, None)


def test_aep_provenance_does_not_pollute_global_approved_sources_across_runs(
    tmp_path: Path,
) -> None:
    custom_id = "OEM_ISOLATED_PRA3_SOURCE_PC"
    assert custom_id not in APPROVED_SOURCES

    manifest = tmp_path / "isolated_sources.yaml"
    manifest.write_text(
        f"{custom_id}:\n"
        "  type: OEM\n"
        "  description: Isolated per-scenario turbine curve\n"
        "  iec_standard: '61400-12-1:2022'\n",
        encoding="utf-8",
    )
    cfg_a: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": custom_id,
                "approved_sources_yaml": str(manifest),
            }
        }
    }
    registered = register_scenario_approved_sources(
        cfg_a, "<run-a>", repo_root=tmp_path
    )
    assert registered == [custom_id]
    # Global registry MUST remain unpolluted!
    assert custom_id not in APPROVED_SOURCES
    # Run A passes enforce_aep_provenance via its own declared manifest:
    enforce_aep_provenance(cfg_a, "<run-a>", repo_root=tmp_path)

    # Subsequent unrelated Run B (which declares NO approved_sources_yaml) MUST reject custom_id!
    cfg_b: dict[str, Any] = {"resource": {"power_curve": {"source_id": custom_id}}}
    with pytest.raises(AepProvenanceError, match="not lender-grade"):
        enforce_aep_provenance(cfg_b, "<run-b>")

    # Duplicate YAML key inside approved_sources_yaml is also refused fail-closed:
    dup_manifest = tmp_path / "dup_sources.yaml"
    dup_manifest.write_text(
        f"{custom_id}:\n"
        "  type: OEM\n"
        "  description: First\n"
        "  iec_standard: '61400-12-1:2022'\n"
        f"{custom_id}:\n"
        "  type: OEM\n"
        "  description: Second\n"
        "  iec_standard: '61400-12-1:2022'\n",
        encoding="utf-8",
    )
    cfg_dup: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": custom_id,
                "approved_sources_yaml": "dup_sources.yaml",
            }
        }
    }
    with pytest.raises(AepProvenanceError, match="written twice") as dup_exc:
        build_scenario_approved_sources_manifest(cfg_dup, "<dup>", repo_root=tmp_path)
    assert str(tmp_path) not in str(dup_exc.value)

    # Non-YAML / malformed file contents and resolved filesystem paths MUST NEVER be quoted!
    non_yaml = tmp_path / "secret_table.md"
    non_yaml.write_text(
        "# Confidential Table\n| Field | Value |\n|---|---|\n| SecretToken99 | [unclosed: {bad |\n",
        encoding="utf-8",
    )
    cfg_non_yaml: dict[str, Any] = {
        "resource": {
            "power_curve": {
                "source_id": custom_id,
                "approved_sources_yaml": "secret_table.md",
            }
        }
    }
    with pytest.raises(
        AepProvenanceError, match="could not be read as YAML"
    ) as bad_exc:
        build_scenario_approved_sources_manifest(
            cfg_non_yaml, "<non-yaml>", repo_root=tmp_path
        )
    msg = str(bad_exc.value)
    for forbidden in ("| Field |", "SecretToken99", "column", str(tmp_path)):
        assert forbidden not in msg


@pytest.mark.parametrize(
    "bad_defaults_yaml",
    [
        "defaults:\n  aep_provenance:\n    enforce: 'false'\n    require_source_id: false\n    allow_placeholder: false\n",
        "defaults:\n  aep_provenance:\n    enforce: true\n    require_source_id: 'no'\n    allow_placeholder: false\n",
        "defaults:\n  aep_provenance:\n    enforce: true\n    require_source_id: false\n    allow_placeholder: 0\n",
        "defaults:\n  aep_provenance: not_a_mapping\n",
    ],
)
def test_default_provenance_policy_rejects_string_false_and_non_booleans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_defaults_yaml: str
) -> None:
    bad_file = tmp_path / "defaults.yaml"
    bad_file.write_text(bad_defaults_yaml, encoding="utf-8")
    monkeypatch.setattr(aep_prov, "_DEFAULTS_PATH", bad_file)
    default_provenance_policy.cache_clear()
    try:
        with pytest.raises(ValueError):
            default_provenance_policy()
    finally:
        default_provenance_policy.cache_clear()


# ---------------------------------------------------------------------------
# 2. W1-H2-M07: analytics/aep_reconciliation.py
# ---------------------------------------------------------------------------


def test_aep_reconciliation_rejects_ancestor_symlinks_and_outside_root(
    tmp_path: Path,
) -> None:
    repo_sandbox = tmp_path / "sandbox_repo"
    (repo_sandbox / "scenarios").mkdir(parents=True)
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    outside_json = outside_dir / "summary.json"
    outside_json.write_text(
        json.dumps(
            {"net_site_aep_gwh": 100.0, "exceedance": {"net_aep_p90_1yr_gwh": 90.0}}
        ),
        encoding="utf-8",
    )

    # 1. Absolute path outside explicit repo_root AND outside default _REPO_ROOT
    cfg_outside = {"resource": {"aep_summary_path": str(outside_json)}}
    with pytest.raises(AepReconciliationError, match="outside allowed"):
        collect_bankable_net_aep_gwh(cfg_outside)
    with pytest.raises(AepReconciliationError, match="outside allowed"):
        collect_bankable_net_aep_p90_gwh(cfg_outside)
    with pytest.raises(AepReconciliationError, match="outside allowed"):
        collect_bankable_net_aep_gwh(cfg_outside, repo_root=repo_sandbox)
    with pytest.raises(AepReconciliationError, match="outside allowed"):
        collect_bankable_net_aep_p90_gwh(cfg_outside, repo_root=repo_sandbox)

    # 2. Intermediate directory symlink inside scenarios/ pointing outside
    link_dir = repo_sandbox / "scenarios" / "linked_subdir"
    link_dir.symlink_to(outside_dir)
    cfg_dir_symlink = {
        "resource": {"aep_summary_path": "scenarios/linked_subdir/summary.json"}
    }
    with pytest.raises(AepReconciliationError, match="symlinks"):
        collect_bankable_net_aep_gwh(cfg_dir_symlink, repo_root=repo_sandbox)
    with pytest.raises(AepReconciliationError, match="symlinks"):
        collect_bankable_net_aep_p90_gwh(cfg_dir_symlink, repo_root=repo_sandbox)

    # 3. Direct file symlink inside scenarios/
    in_repo_json = repo_sandbox / "scenarios" / "valid.json"
    in_repo_json.write_text(
        json.dumps(
            {"net_site_aep_gwh": 120.0, "exceedance": {"net_aep_p90_1yr_gwh": 108.0}}
        ),
        encoding="utf-8",
    )
    file_symlink = repo_sandbox / "scenarios" / "link_file.json"
    file_symlink.symlink_to(in_repo_json)
    cfg_file_symlink = {"resource": {"aep_summary_path": "scenarios/link_file.json"}}
    with pytest.raises(AepReconciliationError, match="symlinks"):
        collect_bankable_net_aep_gwh(cfg_file_symlink, repo_root=repo_sandbox)

    # 4. Positive control: valid regular file inside repo_sandbox succeeds
    cfg_valid = {"resource": {"aep_summary_path": "scenarios/valid.json"}}
    p50_refs = collect_bankable_net_aep_gwh(cfg_valid, repo_root=repo_sandbox)
    p90_refs = collect_bankable_net_aep_p90_gwh(cfg_valid, repo_root=repo_sandbox)
    assert p50_refs["scenarios/valid.json:net_site_aep_gwh"] == pytest.approx(120.0)
    assert p90_refs[
        "scenarios/valid.json:exceedance.net_aep_p90_1yr_gwh"
    ] == pytest.approx(108.0)


# ---------------------------------------------------------------------------
# 3. W1-H4-M01: analytics/jurisdiction_packs/{schema,scenario_binding}.py
# ---------------------------------------------------------------------------


def test_jurisdiction_pack_and_binding_registry_reject_duplicate_yaml_keys(
    tmp_path: Path,
) -> None:
    jp_schema._pack_json.cache_clear()
    vn_pack_text = (jp_schema.PACKS_ROOT / "vn" / "1.0.0.yaml").read_text(
        encoding="utf-8"
    )
    dup_pack = tmp_path / "dup_vn_pack.yaml"
    dup_pack.write_text(
        vn_pack_text + "\njurisdiction_name: FakeOverwrittenCountry\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError, match="jurisdiction_name"):
        jp_schema.load_pack_file(dup_pack)

    bindings_text = jp_binding.SCENARIO_BINDINGS_PATH.read_text(encoding="utf-8")
    dup_bindings = tmp_path / "dup_bindings.yaml"
    dup_bindings.write_text(
        bindings_text + "\nschema_id: dutchbay.jurisdiction_scenario_bindings.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError, match="schema_id"):
        jp_binding.load_scenario_binding_registry(dup_bindings)


# ---------------------------------------------------------------------------
# 4. W1-H4-M02: analytics/loader/unique_keys.py (load_unique_json NaN/Inf)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "non_finite_json",
    [
        '{"a": NaN}',
        '{"b": Infinity}',
        '{"c": -Infinity}',
    ],
)
def test_load_unique_json_rejects_non_finite_constants(non_finite_json: str) -> None:
    with pytest.raises(ValueError, match="non-finite constant"):
        load_unique_json(non_finite_json, label="hostile.json")


# ---------------------------------------------------------------------------
# 5. W1-H4-M06: analytics/loader/aep_loader.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
def test_compute_checksum_sha256_rejects_non_finite_floats(bad_val: float) -> None:
    with pytest.raises(ValueError):
        compute_checksum_sha256({"x": bad_val})


@pytest.mark.parametrize(
    ("overrides", "expected_match"),
    [
        ({"capacity_factor": True}, "capacity_factor"),
        ({"capacity_factor": 1.25}, "capacity_factor"),
        ({"capacity_factor": -0.01}, "capacity_factor"),
        ({"net_site_aep_gwh": -10.0}, "net_site_aep_gwh"),
        ({"net_site_aep_gwh": False}, "net_site_aep_gwh"),
        ({"n_turbines": True}, "n_turbines"),
        ({"n_turbines": 0}, "n_turbines"),
        ({"n_turbines": -3}, "n_turbines"),
        ({"n_turbines": 12.5}, "n_turbines"),
        ({"rated_power_kw": False}, "rated_power_kw"),
        ({"rated_power_kw": 0.0}, "rated_power_kw"),
        ({"rated_power_kw": -5000.0}, "rated_power_kw"),
        ({"gross_aep_gwh": -1.0}, "gross_aep_gwh"),
        ({"source_id": "   "}, "source_id"),
    ],
)
def test_load_aep_from_summary_rejects_invalid_scalars(
    tmp_path: Path, overrides: dict[str, Any], expected_match: str
) -> None:
    payload: dict[str, Any] = {
        "capacity_factor": 0.35,
        "net_site_aep_gwh": 300.0,
        "gross_aep_gwh": 340.0,
        "n_turbines": 15,
        "rated_power_kw": 6500.0,
        "source_id": "OEM_ENVISION_EN171_65_PC",
    }
    payload.update(overrides)
    target = tmp_path / "bad_summary.json"
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=expected_match):
        load_aep_from_summary(str(target), validate_manifest=False)


def test_load_aep_from_summary_rejects_nan_json_duplicate_keys_and_emits_utc(
    tmp_path: Path,
) -> None:
    nan_file = tmp_path / "nan_summary.json"
    nan_file.write_text(
        '{"capacity_factor": NaN, "net_site_aep_gwh": 300.0, '
        '"n_turbines": 15, "rated_power_kw": 6500.0, "source_id": "OEM_ENVISION_EN171_65_PC"}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-finite"):
        load_aep_from_summary(str(nan_file), validate_manifest=False)

    dup_file = tmp_path / "dup_summary.json"
    dup_file.write_text(
        '{"capacity_factor": 0.35, "capacity_factor": 0.40, "net_site_aep_gwh": 300.0, '
        '"n_turbines": 15, "rated_power_kw": 6500.0, "source_id": "OEM_ENVISION_EN171_65_PC"}',
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError, match="capacity_factor"):
        load_aep_from_summary(str(dup_file), validate_manifest=False)

    valid_file = tmp_path / "VALID_SUMMARY.JSON"
    valid_file.write_text(
        json.dumps(
            {
                "capacity_factor": 0.35,
                "net_site_aep_gwh": 300.0,
                "n_turbines": 15,
                "rated_power_kw": 6500.0,
                "source_id": "OEM_ENVISION_EN171_65_PC",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_aep_from_summary(str(valid_file), validate_manifest=True)
    parsed_dt = dt.datetime.fromisoformat(loaded["provenance"]["validation_date"])
    assert parsed_dt.tzinfo == dt.timezone.utc

    # Unsupported provenance report extension raises ValueError instead of silent no-op:
    with pytest.raises(ValueError, match="Unsupported provenance report format"):
        export_provenance_report(loaded, str(tmp_path / "report.txt"))

    # Duplicate YAML key in load_approved_sources_from_yaml is refused:
    dup_yml = tmp_path / "dup_approved.yaml"
    dup_yml.write_text(
        "SRC_A:\n"
        "  type: OEM\n"
        "  description: First\n"
        "  iec_standard: '61400-12-1:2022'\n"
        "SRC_A:\n"
        "  type: OEM\n"
        "  description: Second\n"
        "  iec_standard: '61400-12-1:2022'\n",
        encoding="utf-8",
    )
    snapshot = copy.deepcopy(aep_loader.APPROVED_SOURCES)
    try:
        with pytest.raises(DuplicateKeyError, match="SRC_A"):
            load_approved_sources_from_yaml(str(dup_yml))
    finally:
        aep_loader.APPROVED_SOURCES.clear()
        aep_loader.APPROVED_SOURCES.update(snapshot)


# ---------------------------------------------------------------------------
# 6. W1-H4-M08: analytics/schema_guard.py diagnostic surfacing & narrow catches
# ---------------------------------------------------------------------------


def _minimal_cashflow_config_without_explicit_cit() -> dict[str, Any]:
    return {
        "project": {
            "name": "pra3_tax_diag_probe",
            "jurisdiction": "Sri Lanka",
            "capacity_mw": 50.0,
            "capacity_factor": 0.35,
            "project_life_years": 20,
        },
        "capex": {"usd_total": 60_000_000.0},
        "opex": {"usd_per_year": 1_200_000.0},
        "tariff": {"lkr_per_kwh": 25.0},
        "fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02},
        "returns": {"project_discount_rate": 0.10},
        "tax": {
            "interest_deductibility": True,
            "pack_overrides": {
                # Missing provenance triggers DirectTaxJurisdictionError (not_run_conflict)
                "corporate_tax_rate": {"value": 0.25, "provenance": ""}
            },
        },
    }


def test_schema_guard_surfaces_jurisdiction_pack_tax_resolution_refusal() -> None:
    cfg = _minimal_cashflow_config_without_explicit_cit()
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config_for_v14(cfg, "tax_conflict.yaml", ["cashflow"])
    msg = str(exc_info.value)
    assert "corporate_tax_rate" in msg
    assert "jurisdiction pack resolution failed" in msg
    assert "not_run_conflict" in msg


def test_schema_guard_surfaces_validator_exception_details_and_propagates_bugs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_domain = "_pra3_domain_exc_mod"
    register_required_fields(
        mod_domain,
        [
            RequiredFieldSpec(
                module=mod_domain,
                name="domain_checked_field",
                paths=[("fx", "start_lkr_per_usd")],
                required=True,
                severity="error",
                validator=lambda _v: (_ for _ in ()).throw(
                    ValueError("explicit domain validator refusal")
                ),
            )
        ],
    )
    with pytest.raises(ConfigValidationError) as exc_info:
        validate_config_for_v14(
            {"fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02}},
            "validator_diag.yaml",
            [mod_domain],
        )
    assert "explicit domain validator refusal" in str(exc_info.value)

    # Unexpected programming errors (e.g., AttributeError) inside a validator or hydro
    # wiring MUST propagate rather than being disguised as ConfigValidationError!
    mod_bug = "_pra3_programming_bug_mod"
    register_required_fields(
        mod_bug,
        [
            RequiredFieldSpec(
                module=mod_bug,
                name="buggy_validator_field",
                paths=[("fx", "start_lkr_per_usd")],
                required=True,
                severity="error",
                validator=lambda _v: (_ for _ in ()).throw(
                    AttributeError("unexpected internal programming defect")
                ),
            )
        ],
    )
    with pytest.raises(AttributeError, match="unexpected internal programming defect"):
        validate_config_for_v14(
            {"fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02}},
            "bug.yaml",
            [mod_bug],
        )

    import analytics.hydro_wiring as hw

    monkeypatch.setattr(
        hw,
        "validate_hydro_block_for_schema_guard",
        lambda _cfg: (_ for _ in ()).throw(
            AttributeError("unexpected hydro internal defect")
        ),
    )
    with pytest.raises(AttributeError, match="unexpected hydro internal defect"):
        validate_config_for_v14(
            {"fx": {"start_lkr_per_usd": 300.0, "annual_depr": 0.02}},
            "hydro_bug.yaml",
            [],
        )


def test_pra3_edge_branches_for_provenance_reconciliation_and_aep_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import analytics.aep_reconciliation as aep_rec

    # 1. Missing required key inside defaults.aep_provenance
    missing_key_yaml = tmp_path / "defaults_missing_key.yaml"
    missing_key_yaml.write_text(
        "defaults:\n  aep_provenance:\n    enforce: true\n", encoding="utf-8"
    )
    monkeypatch.setattr(aep_prov, "_DEFAULTS_PATH", missing_key_yaml)
    default_provenance_policy.cache_clear()
    try:
        with pytest.raises(ValueError, match="missing defaults.aep_provenance"):
            default_provenance_policy()
    finally:
        default_provenance_policy.cache_clear()

    # 2. Relative approved_sources_yaml with config_path=None resolves against _REPO_ROOT
    with pytest.raises(AepProvenanceError, match="does not resolve to a readable file"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": "scenarios/__nonexistent_pra3_sources__.yaml",
                    }
                }
            },
            None,
        )

    # 3. Non-UTF8 bytes, oversized manifest, empty YAML, non-dict YAML, non-mapping entry,
    #    missing entry fields, and explicit mutate_global=True (cleaned up immediately)
    bad_utf8_yml = tmp_path / "bad_utf8.yaml"
    bad_utf8_yml.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(AepProvenanceError, match="UTF-8"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": str(bad_utf8_yml),
                    }
                }
            },
            "<bad-utf8>",
            repo_root=tmp_path,
        )

    monkeypatch.setattr(aep_prov, "_MAX_APPROVED_SOURCES_BYTES", 16)
    big_yml = tmp_path / "oversized.yaml"
    big_yml.write_text("A" * 64, encoding="utf-8")
    with pytest.raises(AepProvenanceError, match="exceeds maximum"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": str(big_yml),
                    }
                }
            },
            "<oversized>",
            repo_root=tmp_path,
        )
    monkeypatch.undo()

    empty_yml = tmp_path / "empty.yaml"
    empty_yml.write_text("", encoding="utf-8")
    assert (
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": str(empty_yml),
                    }
                }
            },
            "<empty>",
            repo_root=tmp_path,
        )
        == []
    )
    assert load_approved_sources_from_yaml(str(empty_yml)) == []

    list_yml = tmp_path / "list_root.yaml"
    list_yml.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(AepProvenanceError, match="must be a mapping"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": str(list_yml),
                    }
                }
            },
            "<list-root>",
            repo_root=tmp_path,
        )

    scalar_entry_yml = tmp_path / "scalar_entry.yaml"
    scalar_entry_yml.write_text("SRC_SCALAR: not_a_mapping\n", encoding="utf-8")
    with pytest.raises(AepProvenanceError, match="must be a mapping"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "SRC_SCALAR",
                        "approved_sources_yaml": str(scalar_entry_yml),
                    }
                }
            },
            "<scalar-entry>",
            repo_root=tmp_path,
        )

    missing_fields_yml = tmp_path / "missing_fields.yaml"
    missing_fields_yml.write_text("SRC_MISSING:\n  type: OEM\n", encoding="utf-8")
    with pytest.raises(AepProvenanceError, match="missing required field"):
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "SRC_MISSING",
                        "approved_sources_yaml": str(missing_fields_yml),
                    }
                }
            },
            "<missing-fields>",
            repo_root=tmp_path,
        )

    opt_in_yml = tmp_path / "opt_in_global.yaml"
    opt_in_yml.write_text(
        "OEM_OPTIN_PRA3_PC:\n"
        "  type: OEM\n"
        "  description: Explicit opt-in test\n"
        "  iec_standard: '61400-12-1:2022'\n",
        encoding="utf-8",
    )
    snapshot = copy.deepcopy(aep_loader.APPROVED_SOURCES)
    try:
        reg_ids = register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_OPTIN_PRA3_PC",
                        "approved_sources_yaml": str(opt_in_yml),
                    }
                }
            },
            "<opt-in>",
            mutate_global=True,
            repo_root=tmp_path,
        )
        assert reg_ids == ["OEM_OPTIN_PRA3_PC"]
        assert "OEM_OPTIN_PRA3_PC" in aep_loader.APPROVED_SOURCES
    finally:
        aep_loader.APPROVED_SOURCES.clear()
        aep_loader.APPROVED_SOURCES.update(snapshot)

    # 4. Non-darwin trusted-symlink helper returns False deterministically
    monkeypatch.setattr(aep_prov.sys, "platform", "linux")
    assert aep_prov._is_trusted_os_symlink_ancestor(tmp_path) is False
    monkeypatch.setattr(aep_rec.sys, "platform", "linux")
    assert aep_rec._is_trusted_os_symlink_ancestor(tmp_path) is False
    monkeypatch.undo()

    # 5. aep_reconciliation blank/null-byte path, directory target, and size cap
    for bad_sum_path in ("   ", "bad\x00.json", "../escape.json"):
        with pytest.raises(AepReconciliationError):
            collect_bankable_net_aep_gwh(
                {"resource": {"aep_summary_path": bad_sum_path}}
            )

    dir_target = tmp_path / "not_a_regular_file"
    dir_target.mkdir()
    with pytest.raises(AepReconciliationError, match="regular file"):
        collect_bankable_net_aep_gwh(
            {"resource": {"aep_summary_path": str(dir_target)}},
            repo_root=tmp_path,
        )

    monkeypatch.setattr(aep_rec, "_MAX_AEP_SUMMARY_BYTES", 16)
    big_sum = tmp_path / "big_summary.json"
    big_sum.write_text(json.dumps({"net_site_aep_gwh": 123.45}), encoding="utf-8")
    with pytest.raises(AepReconciliationError, match="exceeds maximum"):
        collect_bankable_net_aep_gwh(
            {"resource": {"aep_summary_path": str(big_sum)}},
            repo_root=tmp_path,
        )
    monkeypatch.undo()

    # Also exercise config_path-anchored directory & file branches in both guards
    rel_sum_cfg = {"resource": {"aep_summary_path": big_sum.name}}
    assert (
        collect_bankable_net_aep_gwh(rel_sum_cfg, config_path=str(tmp_path))[
            f"{big_sum.name}:net_site_aep_gwh"
        ]
        == 123.45
    )
    assert (
        collect_bankable_net_aep_gwh(
            rel_sum_cfg, config_path=str(tmp_path / "uncreated_scen.yaml")
        )[f"{big_sum.name}:net_site_aep_gwh"]
        == 123.45
    )
    assert (
        register_scenario_approved_sources(
            {
                "resource": {
                    "power_curve": {
                        "source_id": "OEM_TEST_PC",
                        "approved_sources_yaml": empty_yml.name,
                    }
                }
            },
            str(tmp_path),
        )
        == []
    )

    # 6. aep_loader CSV NaN/integral-float n_turbines/non-int n_turbines & JSON list root
    list_json = tmp_path / "list_summary.json"
    list_json.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        load_aep_from_summary(str(list_json), validate_manifest=False)

    non_int_turb_json = tmp_path / "str_turb.json"
    non_int_turb_json.write_text(
        json.dumps(
            {
                "capacity_factor": 0.35,
                "net_site_aep_gwh": 300.0,
                "n_turbines": "fifteen",
                "rated_power_kw": 6500.0,
                "source_id": "OEM_ENVISION_EN171_65_PC",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="n_turbines"):
        load_aep_from_summary(str(non_int_turb_json), validate_manifest=False)

    float_int_turb_json = tmp_path / "float_int_turb.json"
    float_int_turb_json.write_text(
        json.dumps(
            {
                "capacity_factor": 0.35,
                "net_site_aep_gwh": 300.0,
                "n_turbines": 15.0,
                "rated_power_kw": 6500.0,
                "source_id": "OEM_ENVISION_EN171_65_PC",
            }
        ),
        encoding="utf-8",
    )
    loaded_float_int = load_aep_from_summary(
        str(float_int_turb_json), validate_manifest=False
    )
    assert loaded_float_int["n_turbines"] == 15

    csv_nan = tmp_path / "nan_summary.csv"
    csv_nan.write_text(
        "capacity_factor,net_site_aep_gwh,n_turbines,rated_power_kw,source_id\n"
        ",300.0,15,6500.0,OEM_ENVISION_EN171_65_PC\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="capacity_factor"):
        load_aep_from_summary(str(csv_nan), validate_manifest=False)
