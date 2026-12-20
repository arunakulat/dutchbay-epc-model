"""Tests for opt-in read-only feasibility contract projection emitter (#2631)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.emit_selection import (
    STATUS_NOT_RUN,
    STATUS_RUN,
    plan_emitters,
    validate_emitter_config_placement,
)
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from analytics.yield_consistency import (
    build_yield_consistency_certificate,
    verify_yield_consistency_certificate,
)
from app.reports.feasibility_contract_projection_emit import (
    DEFAULT_FEASIBILITY_PROJECTION_NAME,
    PROJECTION_SCHEMA_ID,
    FeasibilityContractProjection,
    FeasibilityContractProjectionError,
    KpiHeadlineSnapshot,
    build_feasibility_contract_projection,
    emit_feasibility_contract_projection_from_pipeline,
    verify_feasibility_contract_projection,
)
from app.reports.feasibility_volume_plan import project_volume_inventory
from app.reports.yield_consistency_emit import (
    DEFAULT_YIELD_CERTIFICATE_NAME,
    emit_yield_consistency_from_pipeline,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
BLUE_WHALE_SCENARIO = REPO_ROOT / "scenarios" / "blue_whale_wind_lot5b_2026.yaml"


def _canon_sha(mapping: dict[str, Any]) -> str:
    raw = json.dumps(
        mapping, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _synthetic_manifest(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "config_sha256": config_sha256(cfg),
        "engine_version": "15.38.0",
        "git_sha": "a" * 40,
        "generated_at": "2026-12-20T00:00:00Z",
        "manifest_schema_version": "1.0",
        "validation_mode": "strict",
        "seed": None,
    }


def test_independent_digest_chain_and_zero_finance_reexecution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    eff_cfg = lender_res["scenario_result"]["config"]
    cert_path = tmp_path / DEFAULT_YIELD_CERTIFICATE_NAME
    _, cert = emit_yield_consistency_from_pipeline(
        lender_res, eff_cfg, cert_path, config_path=LENDER_SCENARIO
    )
    run_result = copy.deepcopy(lender_res)
    run_result["yield_consistency"] = {
        "certificate_path": str(cert_path),
        "certificate_sha256": cert.certificate_sha256,
        "overall_status": cert.overall_status,
        "provenance_status": cert.provenance_status,
        "schema_id": cert.schema_id,
    }
    run_result["emitters"] = {
        "emit_yield_consistency": {"status": "run", "source": "explicit"},
        "emit_feasibility_contract_projection": "run",
    }

    # Prove zero finance re-execution during emission.
    import analytics.evaluation_v14 as eval_mod
    import analytics.pipeline_v14_enhanced as pipe_mod

    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not re-run finance")

    monkeypatch.setattr(pipe_mod, "run_v14_pipeline", _forbid)
    monkeypatch.setattr(eval_mod, "evaluate_with_overrides", _forbid)

    out_path = tmp_path / DEFAULT_FEASIBILITY_PROJECTION_NAME
    written, proj = emit_feasibility_contract_projection_from_pipeline(
        run_result, LENDER_SCENARIO, out_path
    )
    assert written == out_path
    verified = verify_feasibility_contract_projection(
        json.loads(out_path.read_text(encoding="utf-8"))
    )
    assert verified == proj
    assert verify_feasibility_contract_projection(proj) == proj

    # Independent oracle digest chain & schema-v2 count checks.
    expected_inv = project_volume_inventory(eff_cfg)
    expected_inv_sha = _canon_sha(expected_inv.model_dump(mode="json"))
    expected_manifest_sha = _canon_sha(run_result["run_manifest"])
    raw_proj = json.loads(out_path.read_text(encoding="utf-8"))
    unsigned = {k: v for k, v in raw_proj.items() if k != "projection_sha256"}
    assert proj.schema_id == PROJECTION_SCHEMA_ID
    assert proj.config_sha256 == run_result["run_manifest"]["config_sha256"]
    assert proj.run_manifest_sha256 == expected_manifest_sha
    assert proj.yield_certificate_sha256 == cert.certificate_sha256
    assert proj.yield_overall_status == cert.overall_status
    assert proj.volume_plan_sha256 == expected_inv.plan_sha256
    assert proj.taxonomy_sha256 == expected_inv.taxonomy_sha256
    assert proj.volume_inventory_sha256 == expected_inv_sha
    assert (proj.volume_count, proj.annex_count, proj.register_count) == (5, 4, 2)
    assert sum(proj.section_declaration_counts.values()) == 20
    assert proj.emitter_plan_summary == {
        "emit_feasibility_contract_projection": "run",
        "emit_yield_consistency": "run",
    }
    assert proj.kpi_headline.project_irr == pytest.approx(
        lender_res["kpis"]["project_irr"]
    )
    assert proj.kpi_headline.project_npv_usd == pytest.approx(
        lender_res["kpis"]["project_npv"]
    )
    assert proj.projection_sha256 == _canon_sha(unsigned)
    assert proj.hold_union == HOLD_UNION
    assert proj.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert (
        proj.allocation_authorized is False
        and proj.report_go is False
        and proj.evidence_admitted is False
        and proj.release_authorized is False
    )


def test_direct_yield_cert_mapping_proxy_and_loader_branches(
    tmp_path: Path,
) -> None:
    cfg: dict[str, Any] = {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}
    manifest = _synthetic_manifest(cfg)
    cert = build_yield_consistency_certificate(cfg)
    proxy_res = MappingProxyType(
        {
            "run_manifest": MappingProxyType(manifest),
            "kpis": MappingProxyType(
                {
                    "project_irr": 0.12,
                    "equity_irr": 0.15,
                    "project_npv_usd": 1_000_000.0,
                    "project_npv": 1_000_000.0,
                    "equity_npv_usd": 500_000.0,
                    "min_dscr": 1.25,
                    "avg_dscr": 1.45,
                    "llcr": 1.35,
                    "plcr": 1.50,
                }
            ),
            "emitters": MappingProxyType(
                {"emit_lender_report": MappingProxyType({"planned_status": "run"})}
            ),
        }
    )
    proj = build_feasibility_contract_projection(
        proxy_res,
        OmegaConf.create(cfg),  # type: ignore[arg-type]
        yield_certificate=cert,
    )
    assert proj.yield_certificate_sha256 == cert.certificate_sha256
    assert proj.yield_overall_status == "SKIPPED_NO_REFERENCE"
    assert proj.kpi_headline.llcr == 1.35

    # Without scenario_result in result, emitter loads effective_config path or mapping.
    out_map = tmp_path / "from_map.json"
    _, proj_map = emit_feasibility_contract_projection_from_pipeline(
        {"run_manifest": manifest}, cfg, out_map
    )
    assert proj_map.yield_certificate_sha256 is None
    assert proj_map.yield_overall_status is None

    lender_res = cast(
        dict[str, Any],
        evaluate_with_overrides(LENDER_SCENARIO, return_full_result=True),
    )
    no_scen_res = {k: v for k, v in lender_res.items() if k != "scenario_result"}
    out_path = tmp_path / "from_path.json"
    _, proj_path = emit_feasibility_contract_projection_from_pipeline(
        no_scen_res, LENDER_SCENARIO, out_path
    )
    assert proj_path.config_sha256 == lender_res["run_manifest"]["config_sha256"]


def test_tamper_mismatch_and_hostile_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg: dict[str, Any] = {"project": {"capacity_mw": 10.0, "capacity_factor": 0.3}}
    manifest = _synthetic_manifest(cfg)
    cert = build_yield_consistency_certificate(cfg)
    base_proj = build_feasibility_contract_projection(
        {"run_manifest": manifest}, cfg, yield_certificate=cert
    )
    base_map = base_proj.model_dump(mode="json")

    # Tamper controls — even when projection_sha256 is recomputed where applicable.
    for label, mutate, recompute in (
        ("config_sha", lambda d: d.__setitem__("config_sha256", "0" * 64), False),
        (
            "kpi",
            lambda d: d["kpi_headline"].__setitem__("project_irr", 0.99),
            False,
        ),
        (
            "notice",
            lambda d: d.__setitem__("non_reliance_notice", "TAMPERED"),
            True,
        ),
        ("hold", lambda d: d.__setitem__("hold_union", ["F-5"]), True),
        ("report_go", lambda d: d.__setitem__("report_go", True), False),
        (
            "release",
            lambda d: d.__setitem__("release_authorized", True),
            False,
        ),
        (
            "yield_sha",
            lambda d: d.__setitem__("yield_certificate_sha256", "f" * 64),
            False,
        ),
        (
            "proj_sha",
            lambda d: d.__setitem__("projection_sha256", "0" * 64),
            False,
        ),
        ("extra", lambda d: d.__setitem__("extra_key", 1), False),
        (
            "yield_pair",
            lambda d: d.__setitem__("yield_overall_status", None),
            True,
        ),
        ("vol_count", lambda d: d.__setitem__("volume_count", 4), True),
        ("annex_count", lambda d: d.__setitem__("annex_count", 3), True),
        ("reg_count", lambda d: d.__setitem__("register_count", 1), True),
        (
            "bad_state",
            lambda d: d["section_declaration_counts"].__setitem__("bogus", 1),
            True,
        ),
        (
            "neg_count",
            lambda d: d["section_declaration_counts"].__setitem__("missing", -1),
            True,
        ),
        (
            "bad_flag",
            lambda d: d["emitter_plan_summary"].__setitem__("emit_bogus", "run"),
            True,
        ),
        (
            "blank_status",
            lambda d: d["emitter_plan_summary"].__setitem__(
                "emit_lender_report", "   "
            ),
            True,
        ),
        ("blank_git", lambda d: d.__setitem__("git_sha", "   "), True),
        ("bad_hex", lambda d: d.__setitem__("config_sha256", "xyz"), True),
    ):
        tampered = copy.deepcopy(base_map)
        mutate(tampered)
        if recompute:
            tampered["projection_sha256"] = _canon_sha(
                {k: v for k, v in tampered.items() if k != "projection_sha256"}
            )
        with pytest.raises(FeasibilityContractProjectionError, match="."):
            verify_feasibility_contract_projection(tampered)
        assert label

    with pytest.raises(FeasibilityContractProjectionError, match="mapping"):
        verify_feasibility_contract_projection("bad")  # type: ignore[arg-type]

    # Direct Pydantic KPI validation rejects bool and NaN/Inf.
    for bad_kpi in (True, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            KpiHeadlineSnapshot(project_irr=bad_kpi)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        FeasibilityContractProjection.model_validate(
            {**base_map, "engine_version": "   "}
        )

    # Builder fail-closed cases.
    for bad_args in (
        ("bad", cfg, {}),
        ({"run_manifest": manifest}, "bad", {}),
        ({}, cfg, {}),
        ({"run_manifest": {"config_sha256": "0" * 64}}, cfg, {}),
        (
            {"run_manifest": {**manifest, "engine_version": "   "}},
            cfg,
            {},
        ),
        (
            {"run_manifest": {**manifest, "config_sha256": "0" * 64}},
            cfg,
            {},
        ),
        (
            {"run_manifest": {**manifest, "seed": float("nan")}},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "kpis": "bad"},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "kpis": {"project_irr": True}},
            cfg,
            {},
        ),
        (
            {
                "run_manifest": manifest,
                "kpis": {"project_npv_usd": 100.0, "project_npv": 200.0},
            },
            cfg,
            {},
        ),
        (
            {
                "run_manifest": manifest,
                "kpis": {"project_npv_usd": True, "project_npv": 1.0},
            },
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "emitters": "bad"},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "emitters": {"emit_bogus": "run"}},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "emitters": {"emit_lender_report": 123}},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "emitters": {"emit_lender_report": {}}},
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest, "yield_consistency": "bad"},
            cfg,
            {},
        ),
        (
            {
                "run_manifest": manifest,
                "yield_consistency": {"certificate_sha256": "a" * 64},
            },
            cfg,
            {},
        ),
        (
            {"run_manifest": manifest},
            cfg,
            {"yield_certificate": {"bad": 1}},
        ),
        (
            {"run_manifest": manifest},
            cfg,
            {
                "yield_certificate": build_yield_consistency_certificate(
                    {"project": {"capacity_mw": 99.0, "capacity_factor": 0.4}}
                )
            },
        ),
        (
            {"run_manifest": manifest},
            cfg,
            {"plan_bytes": b"schema_id: bad\n"},
        ),
    ):
        res_arg, cfg_arg, kw = bad_args
        with pytest.raises(FeasibilityContractProjectionError):
            build_feasibility_contract_projection(
                res_arg,  # type: ignore[arg-type]
                cfg_arg,  # type: ignore[arg-type]
                **kw,  # type: ignore[arg-type]
            )

    # Tampered on-disk yield certificate & sha256 mismatch refused.
    tampered_cert = tmp_path / "tampered_cert.json"
    tampered_payload = cert.model_dump(mode="json")
    tampered_payload["overall_status"] = "VERIFIED"
    tampered_cert.write_text(json.dumps(tampered_payload), encoding="utf-8")
    with pytest.raises(FeasibilityContractProjectionError, match="failed to verify"):
        build_feasibility_contract_projection(
            {
                "run_manifest": manifest,
                "yield_consistency": {"certificate_path": str(tampered_cert)},
            },
            cfg,
        )
    valid_cert = tmp_path / "valid_cert.json"
    valid_cert.write_text(json.dumps(cert.model_dump(mode="json")), encoding="utf-8")
    with pytest.raises(FeasibilityContractProjectionError, match="disagrees"):
        build_feasibility_contract_projection(
            {
                "run_manifest": manifest,
                "yield_consistency": {
                    "certificate_path": str(valid_cert),
                    "certificate_sha256": "0" * 64,
                },
            },
            cfg,
        )

    # Authority-flag violation on projected inventory fails closed.
    import app.reports.feasibility_contract_projection_emit as fcp_mod

    fake_inv = project_volume_inventory(cfg)
    bad_inv = fake_inv.model_copy(update={"report_go": True})
    monkeypatch.setattr(fcp_mod, "project_volume_inventory", lambda *a, **k: bad_inv)
    with pytest.raises(FeasibilityContractProjectionError, match="authority flags"):
        build_feasibility_contract_projection({"run_manifest": manifest}, cfg)
    monkeypatch.setattr(fcp_mod, "project_volume_inventory", project_volume_inventory)

    # Emitter non-mapping result + symlink / FIFO refusal.
    with pytest.raises(FeasibilityContractProjectionError, match="mapping"):
        emit_feasibility_contract_projection_from_pipeline(
            "bad", cfg, tmp_path / "x.json"  # type: ignore[arg-type]
        )
    sym = tmp_path / "sym.json"
    sym.symlink_to(valid_cert)
    fifo = tmp_path / "out.fifo"
    os.mkfifo(fifo)
    for target in (sym, fifo):
        with pytest.raises(FeasibilityContractProjectionError):
            emit_feasibility_contract_projection_from_pipeline(
                {"run_manifest": manifest}, cfg, target
            )

    # Emitter placement & opt-in selection checks.
    default_plan = plan_emitters({"emit_all": True}, {})
    assert default_plan["emit_feasibility_contract_projection"].status == STATUS_NOT_RUN
    opt_in_plan = plan_emitters(
        {"emit_all": True, "feasibility_contract_projection": {"enabled": True}}, {}
    )
    assert opt_in_plan["emit_feasibility_contract_projection"].status == STATUS_RUN
    validate_emitter_config_placement(
        {
            "emit_all": True,
            "feasibility_contract_projection": {"enabled": False, "path": None},
        },
        {},
    )
    for bad_run_cfg, bad_scen in (
        ({"emit_all": True}, {"feasibility_contract_projection": {}}),
        ({"feasibility_contract_projection": "bad"}, {}),
        ({"feasibility_contract_projection": {"bogus": 1}}, {}),
        ({"feasibility_contract_projection": {"enabled": "yes"}}, {}),
        ({"feasibility_contract_projection": {"path": "   "}}, {}),
    ):
        with pytest.raises(ValueError):
            validate_emitter_config_placement(bad_run_cfg, bad_scen)


@pytest.mark.parametrize(
    "scenario_path",
    [LENDER_SCENARIO, BLUE_WHALE_SCENARIO],
    ids=["lender", "blue_whale"],
)
def test_end_to_end_pipeline_default_off_and_combined_opt_in_kpis_invariant(
    tmp_path: Path, scenario_path: Path
) -> None:
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    off_dir = tmp_path / "off"
    on_dir = tmp_path / "on"
    for out_dir, extra in (
        (off_dir, []),
        (
            on_dir,
            [
                "emit_yield_consistency=true",
                "emit_feasibility_contract_projection=true",
            ],
        ),
    ):
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "run_full_pipeline_v14.py"),
                f"config={scenario_path}",
                f"export_dir={out_dir}",
                "emit_all=false",
                *extra,
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    assert (off_dir / "kpis.json").read_text(encoding="utf-8") == (
        on_dir / "kpis.json"
    ).read_text(encoding="utf-8")
    assert not (off_dir / DEFAULT_FEASIBILITY_PROJECTION_NAME).exists()

    cert_file = on_dir / DEFAULT_YIELD_CERTIFICATE_NAME
    proj_file = on_dir / DEFAULT_FEASIBILITY_PROJECTION_NAME
    assert cert_file.is_file() and proj_file.is_file()
    cert = verify_yield_consistency_certificate(
        json.loads(cert_file.read_text(encoding="utf-8"))
    )
    proj = verify_feasibility_contract_projection(
        json.loads(proj_file.read_text(encoding="utf-8"))
    )
    assert proj.yield_certificate_sha256 == cert.certificate_sha256
    assert proj.yield_overall_status == cert.overall_status
    assert (proj.volume_count, proj.annex_count, proj.register_count) == (5, 4, 2)
    assert sum(proj.section_declaration_counts.values()) == 20
    assert proj.report_go is False and proj.release_authorized is False
