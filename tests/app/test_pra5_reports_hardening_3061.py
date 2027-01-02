"""Adversarial regression suite for PR-A5 Reports Part 2A Hardening (#3061).

Covers all 6 verified Wave 1 findings across ``solar_assessment.py``,
``lender_report_emit.py``, and ``visual_augmentation.py``:
  1. W1-H6-B03 (R2): NASA POWER ``ANN`` validated as finite non-bool real strictly
     inside ``(0.0, 12.0)`` kWh/m2/day (refusing ``-999.0`` fill sentinel, ``NaN``,
     ``Inf``, ``bool``, ``<= 0``, ``>= 12.0``) + ``allow_nan=False`` on ``results.json``.
  2. W1-H6-M03 (R2): ``solar_assessment.as_dbpl_document`` stamps canonical
     ``HOLD_UNION`` and ``F5_NON_RELIANCE_NOTICE`` in ``banner``, ``headline_caveat``,
     and ``section_caveat`` with zero retired ``F-5`` wording.
  3. W1-H6-M04 (R2): ``_defined_sample`` refuses ``bool`` scalars (Python & NumPy),
     ``make_location_map`` guards ``step_deg`` / ``half_width``, ``_gearing`` matches
     optimizer points with ``math.isclose``, and ``write_report`` / ``run_assessment``
     refuse symlinked output directories and symlinked output files before writing.
  4. W1-H6-M07 (R2): ``lender_report_emit._plain_report_file_metadata`` passes
     ``timeout=10`` to ``/bin/ls`` and ``/usr/bin/xattr`` (converting
     ``subprocess.TimeoutExpired`` to ``OSError``), all 4 internal DBPL emitters and
     ``_validate_report_destinations`` refuse symlinked directories/ancestors before
     ``mkdir``, and ``emit_lender_report_from_pipeline`` verifies
     ``run_manifest["config_sha256"]`` on the default ``er_settings.enabled=False`` path.
  5. W1-H6-M02 (R2): ``emit_integrated_portfolio_dbpl`` formats ``HOLD_UNION``
     dynamically without hardcoded hold strings or retired ``F-5`` wording.
  6. W1-H6-M08 (R2): ``visual_augmentation._persist`` checks ``output_root``, ``root``,
     and ancestors for symlinks BEFORE ``root.mkdir(parents=True, exist_ok=True)``.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import inspect
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

import app.reports.lender_report_emit as lre
import app.reports.solar_assessment as sa
import app.reports.visual_augmentation as va
from analytics.evaluation_v14 import evaluated_scenario_config
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.run_manifest import config_sha256
from analytics.scenario_loader import load_scenario_config
from app.reports.dbpl import DbplDependencyError
from app.reports.dbpl_evidence_readiness import DbplEvidenceReadinessError
from app.reports.report_orchestration import (
    ORDINARY_REPORT_SENSITIVITY_PROFILE,
    compute_report_sensitivity,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


# --------------------------------------------------------------------------- #
# 1. W1-H6-B03 (R2): NASA POWER ANN Physical Range & allow_nan=False
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_ann",
    [
        -999.0,  # NASA POWER missing-value fill sentinel
        -999,
        0.0,
        -0.01,
        12.0,
        15.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        np.bool_(True),
        "5.2",
        None,
    ],
)
def test_w1_h6_b03_nasa_power_annual_ghi_rejects_sentinels_booleans_and_out_of_range(
    monkeypatch: pytest.MonkeyPatch,
    bad_ann: Any,
) -> None:
    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            self.close()

    payload = {
        "properties": {
            "parameter": {
                "ALLSKY_SFC_SW_DWN": {
                    "ANN": (
                        5.0
                        if isinstance(bad_ann, float) and not np.isfinite(bad_ann)
                        else (
                            bool(bad_ann) if isinstance(bad_ann, np.bool_) else bad_ann
                        )
                    )
                }
            }
        }
    }
    # Test direct validator on every bad input (including NaN/Inf/np.bool_):
    with pytest.raises(ValueError):
        sa._validate_nasa_power_daily_ghi(bad_ann)

    # Test end-to-end _nasa_power_annual_ghi URL fetch seam on JSON-serializable bad payload:
    if not (isinstance(bad_ann, float) and not np.isfinite(bad_ann)) and not isinstance(
        bad_ann, np.bool_
    ):
        raw_bytes = json.dumps(payload).encode("utf-8")
        monkeypatch.setattr(
            sa.urllib.request, "urlopen", lambda url, timeout=20: _FakeResp(raw_bytes)
        )
        with pytest.raises(ValueError):
            sa._nasa_power_annual_ghi(7.95, 79.85)

    # Missing ANN key in response also fails closed with ValueError:
    monkeypatch.setattr(
        sa.urllib.request, "urlopen", lambda url, timeout=20: _FakeResp(b"{}")
    )
    with pytest.raises(ValueError, match="missing properties.parameter"):
        sa._nasa_power_annual_ghi(7.95, 79.85)

    # Positive control + responsiveness oracle: 5.5 kWh/m2/day -> 2007.5 kWh/m2/yr
    good_bytes = json.dumps(
        {"properties": {"parameter": {"ALLSKY_SFC_SW_DWN": {"ANN": 5.5}}}}
    ).encode("utf-8")
    monkeypatch.setattr(
        sa.urllib.request, "urlopen", lambda url, timeout=20: _FakeResp(good_bytes)
    )
    assert sa._nasa_power_annual_ghi(7.95, 79.85) == pytest.approx(5.5 * 365.0)


def test_w1_h6_b03_write_report_forbids_nan_in_results_json_and_ast_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # AST guard: every json.dumps in solar_assessment.py passes allow_nan=False
    source = Path(inspect.getsourcefile(sa) or "").read_text(encoding="utf-8")
    tree = ast.parse(source)
    dumps_calls = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "json"
            and node.func.attr == "dumps"
        ):
            dumps_calls += 1
            kw_map = {kw.arg: kw.value for kw in node.keywords}
            assert "allow_nan" in kw_map
            assert isinstance(kw_map["allow_nan"], ast.Constant)
            assert kw_map["allow_nan"].value is False
    assert dumps_calls >= 1

    # Runtime refusal when run_assessment returns a NaN float:
    scen = tmp_path / "scen.yaml"
    scen.write_text("project:\n  name: TestSolar\n", encoding="utf-8")
    monkeypatch.setattr(
        sa,
        "run_assessment",
        lambda path, *, trials, work_dir: {
            "scenario_path": str(path),
            "scenario_name": "TestSolar",
            "trials": trials,
            "not_run": [],
            "corrupted_nan": float("nan"),
        },
    )
    monkeypatch.setattr(sa, "make_charts", lambda r, charts: {})
    with pytest.raises(ValueError):
        sa.write_report(
            scen,
            tmp_path / "out_nan",
            trials=2,
            issue_date="2026-12-30",
            draw_maps=False,
        )


# --------------------------------------------------------------------------- #
# 2. W1-H6-M03 (R2): HOLD_UNION & F5_NON_RELIANCE_NOTICE in as_dbpl_document
# --------------------------------------------------------------------------- #


def test_w1_h6_m03_solar_assessment_as_dbpl_document_carries_hold_union_and_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = sa.as_dbpl_document(
        {
            "scenario_path": "scenarios/synthetic_solar.yaml",
            "scenario_name": "Synthetic Solar Screen",
            "not_run": [],
        },
        {},
        issue_date="2026-12-30",
    )
    assert doc["headline_caveat"].startswith(F5_NON_RELIANCE_NOTICE)
    for hold in HOLD_UNION:
        assert hold in doc["banner"]
        assert hold in doc["headline_caveat"]
        assert hold in doc["section_caveat"]
    assert "F-5" not in doc["banner"]
    assert "F-5" not in doc["headline_caveat"]
    assert "F-5" not in doc["section_caveat"]

    # Dynamic responsiveness guard: mutating HOLD_UNION updates banner & section_caveat
    monkeypatch.setattr(sa, "HOLD_UNION", ("#1110", "v15.6.1", "HOLD-SYNTH-99"))
    doc_dyn = sa.as_dbpl_document(
        {
            "scenario_path": "scenarios/synthetic_solar.yaml",
            "scenario_name": "Synthetic Solar Screen",
            "not_run": [],
        },
        {},
        issue_date="2026-12-30",
    )
    assert "HOLD-SYNTH-99" in doc_dyn["banner"]
    assert "HOLD-SYNTH-99" in doc_dyn["section_caveat"]


# --------------------------------------------------------------------------- #
# 3. W1-H6-M04 (R2): _defined_sample, step_deg, _gearing math.isclose, Symlinks
# --------------------------------------------------------------------------- #


def test_w1_h6_m04_defined_sample_step_deg_gearing_isclose_and_symlink_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. _defined_sample rejects Python bool and NumPy bool_ while filtering None/NaN/Inf
    assert sa._defined_sample([None, 0.12, float("nan"), float("inf"), -0.05]) == [
        0.12,
        -0.05,
    ]
    for bad_sample in ([True, 0.1], [False, 0.1], [np.bool_(True), 0.1], ["0.1"]):
        with pytest.raises(ValueError, match="real number"):
            sa._defined_sample(bad_sample)

    # 2. make_location_map guards step_deg <= 0 / NaN / bool before division
    base_ranges = sa._effective_solar_ranges(None)
    for bad_step in (0.0, -0.25, float("nan"), float("inf"), True):
        bad_r = dataclasses.replace(base_ranges, map_step_deg=bad_step)
        monkeypatch.setattr(sa, "_effective_solar_ranges", lambda _cfg, r=bad_r: r)
        with pytest.raises(ValueError, match="map_step_deg"):
            sa.make_location_map(
                7.9, 79.8, tmp_path / "charts", fetch=lambda a, b: 1800.0
            )
    bad_hw = dataclasses.replace(base_ranges, map_half_width_deg=-1.0)
    monkeypatch.setattr(sa, "_effective_solar_ranges", lambda _cfg: bad_hw)
    with pytest.raises(ValueError, match="map_half_width_deg"):
        sa.make_location_map(7.9, 79.8, tmp_path / "charts", fetch=lambda a, b: 1800.0)
    monkeypatch.setattr(sa, "_effective_solar_ranges", lambda cfg: base_ranges)

    # 3. _gearing matches perturbed IEEE-754 float x values cleanly via math.isclose
    fake_cfg: dict[str, Any] = {"Financing_Terms": {"debt_sizing": "sculpted"}}
    monkeypatch.setattr(sa, "scenario_covenant", lambda _c: 1.30)
    monkeypatch.setattr(sa, "scenario_capex", lambda _c: 100.0)
    monkeypatch.setattr(
        sa,
        "kpis",
        lambda c: {
            "max_debt_usd": 60.0 if c["Financing_Terms"]["debt_ratio"] > 0.5 else 30.0,
            "equity_irr": 0.12,
            "equity_irr_caveat": None,
            "equity_irr_ranks_reliably": True,
            "equity_sponsor_cure_usd": 0.0,
        },
    )
    import analytics.optimization_v14 as opt_mod

    # 0.1 + 0.2 != 0.3 in binary64, proving math.isclose prevents StopIteration!
    fake_opt = SimpleNamespace(
        curve=[
            SimpleNamespace(value=0.30, objective=10.0, feasible=True),
            SimpleNamespace(value=0.60, objective=25.0, feasible=True),
        ],
        best=SimpleNamespace(value=0.1 + 0.2 + 0.3, objective=25.0),
    )
    assert (0.1 + 0.2 + 0.3) != 0.60  # confirm exact IEEE-754 inequality!
    monkeypatch.setattr(opt_mod, "optimize_parameter", lambda *a, **kw: fake_opt)
    gearing_res = sa._gearing("dummy.yaml", fake_cfg)
    assert gearing_res["cap_binds"] is True
    assert gearing_res["best"] is not None
    assert gearing_res["best"]["x"] == pytest.approx(0.60)

    # 4. write_report refuses symlinked out_dir, symlinked ancestor, and symlinked results.json
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    symlink_out = tmp_path / "symlink_out"
    symlink_out.symlink_to(real_target)
    scen = tmp_path / "s.yaml"
    scen.write_text("project:\n  name: Clean\n", encoding="utf-8")

    with pytest.raises(ValueError, match="symlink"):
        sa.write_report(
            scen, symlink_out, trials=1, issue_date="2026-12-30", draw_maps=False
        )
    with pytest.raises(ValueError, match="symlink"):
        sa.write_report(
            scen,
            symlink_out / "nested_child",
            trials=1,
            issue_date="2026-12-30",
            draw_maps=False,
        )

    valid_out = tmp_path / "valid_out"
    valid_out.mkdir()
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
    (valid_out / "results.json").symlink_to(secret_file)
    monkeypatch.setattr(
        sa,
        "run_assessment",
        lambda path, *, trials, work_dir: {
            "scenario_path": str(path),
            "scenario_name": "Clean",
            "trials": trials,
            "not_run": [],
        },
    )
    monkeypatch.setattr(sa, "make_charts", lambda r, charts: {})
    with pytest.raises(ValueError, match="symlink"):
        sa.write_report(
            scen, valid_out, trials=1, issue_date="2026-12-30", draw_maps=False
        )
    assert secret_file.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

    # Positive happy-path write_report with stubbed PDF renderer:
    clean_out = tmp_path / "clean_out"
    import app.reports.dbpl as dbpl_mod

    monkeypatch.setattr(dbpl_mod, "dbpl_render_provenance", lambda: ("stub-prov",))
    monkeypatch.setattr(
        dbpl_mod,
        "render_dbpl_pdf",
        lambda html, base_url=None: SimpleNamespace(pdf=b"%PDF-1.4\n%stub\n"),
    )
    written = sa.write_report(
        scen, clean_out, trials=1, issue_date="2026-12-30", draw_maps=False
    )
    assert written["results"].is_file()
    assert written["html"].is_file()
    assert written["pdf"].read_bytes().startswith(b"%PDF-")


# --------------------------------------------------------------------------- #
# 4. W1-H6-M07 & W1-H6-M02 (R2): lender_report_emit Timeouts, Symlinks,
#    config_sha256 Verification, and Dynamic HOLD_UNION
# --------------------------------------------------------------------------- #


def test_w1_h6_m07_metadata_probe_timeouts_and_timeout_expired_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe_file = tmp_path / "staged.html"
    probe_file.write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(sys, "platform", "darwin")
    seen_timeouts: list[float | int | None] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen_timeouts.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=b"-rw-------@ 1 user staff 13 Dec 30 00:00 staged.html\n\tcom.apple.provenance\t11\n",
            stderr=b"",
        )

    def _fake_check_output(cmd: list[str], **kwargs: Any) -> bytes:
        seen_timeouts.append(kwargs.get("timeout"))
        return b"0102"

    monkeypatch.setattr(lre.subprocess, "run", _fake_run)
    monkeypatch.setattr(lre.subprocess, "check_output", _fake_check_output)
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda self: SimpleNamespace(st_mode=0o100600, st_flags=0, st_uid=0, st_gid=0),
    )

    _, prov = lre._plain_report_file_metadata(probe_file)
    assert prov == b"0102"
    assert seen_timeouts == [10, 10]

    # TimeoutExpired on /bin/ls converts cleanly to OSError:
    def _timeout_run(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(lre.subprocess, "run", _timeout_run)
    with pytest.raises(OSError, match="Timed out probing report security metadata"):
        lre._plain_report_file_metadata(probe_file)

    # TimeoutExpired on /usr/bin/xattr converts cleanly to OSError:
    monkeypatch.setattr(lre.subprocess, "run", _fake_run)

    def _timeout_xattr(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=10)

    monkeypatch.setattr(lre.subprocess, "check_output", _timeout_xattr)
    with pytest.raises(OSError, match="Timed out reading com.apple.provenance"):
        lre._plain_report_file_metadata(probe_file)


def test_w1_h6_m07_default_path_config_sha256_verification_and_symlink_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = dict(load_scenario_config(str(LENDER_SCENARIO)))
    expected_sha = config_sha256(evaluated_scenario_config(copy.deepcopy(cfg)))
    base_result: dict[str, Any] = {
        "kpis": {
            "project_irr": 0.09,
            "equity_irr": 0.12,
            "min_dscr": 1.35,
            "avg_dscr": 1.50,
            "project_npv": 1_000_000.0,
            "equity_npv": 500_000.0,
        },
        "debt_result": {
            "max_debt_usd": 50_000_000.0,
            "min_dscr": 1.35,
            "avg_dscr": 1.50,
        },
        "annual_rows": [],
        "equity_distribution": {},
        "run_manifest": {"config_sha256": expected_sha},
    }
    monkeypatch.setattr(
        lre,
        "_render_pdf",
        lambda *_a, **_kw: (_ for _ in ()).throw(DbplDependencyError("skip pdf")),
    )

    def stub_sens(s: Any, *, profile: Any) -> Any:
        return compute_report_sensitivity(
            s,
            profile=ORDINARY_REPORT_SENSITIVITY_PROFILE,
            tornado_computer=lambda _s: None,
            morris_computer=lambda _s, *, n_trajectories: None,
            pawn_computer=lambda _s, *, n, s: None,
        )

    # 1. Matching config_sha256 on default er_settings.enabled=False path succeeds:
    ok_out = lre.emit_lender_report_from_pipeline(
        base_result,
        LENDER_SCENARIO,
        tmp_path / "ok" / "lender_report.html",
        capital_risk_not_run="not run: unit test",
        require_pdf=False,
        sensitivity_computer=stub_sens,
        recomputed_p90_builder=lambda _s, _r: "not run: unit test",
    )
    assert ok_out.html_path.is_file()

    # 2. Mismatched 64-hex config_sha256 fails closed even when er_settings.enabled=False!
    tampered_sha = copy.deepcopy(base_result)
    tampered_sha["run_manifest"] = {"config_sha256": "0" * 64}
    with pytest.raises(ValueError, match="disagrees with run_manifest.config_sha256"):
        lre.emit_lender_report_from_pipeline(
            tampered_sha,
            LENDER_SCENARIO,
            tmp_path / "bad_sha" / "lender_report.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=stub_sens,
            recomputed_p90_builder=lambda _s, _r: "not run: unit test",
        )

    # 3. Malformed non-hex config_sha256 fails closed:
    malformed_sha = copy.deepcopy(base_result)
    malformed_sha["run_manifest"] = {"config_sha256": "not-a-64-hex-digest"}
    with pytest.raises(ValueError, match="64-character lowercase hex"):
        lre.emit_lender_report_from_pipeline(
            malformed_sha,
            LENDER_SCENARIO,
            tmp_path / "malformed_sha" / "lender_report.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=stub_sens,
            recomputed_p90_builder=lambda _s, _r: "not run: unit test",
        )

    # 4. Non-mapping run_manifest fails closed on default path too:
    bad_manifest = copy.deepcopy(base_result)
    bad_manifest["run_manifest"] = ["not-a-mapping"]
    with pytest.raises(DbplEvidenceReadinessError, match="must be a mapping"):
        lre.emit_lender_report_from_pipeline(
            bad_manifest,
            LENDER_SCENARIO,
            tmp_path / "bad_manifest" / "lender_report.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=stub_sens,
            recomputed_p90_builder=lambda _s, _r: "not run: unit test",
        )

    # 5. Symlinked ancestor directory for output_html_path fails closed before staging:
    real_dir = tmp_path / "real_dest"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dest"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlinked ancestor"):
        lre.emit_lender_report_from_pipeline(
            base_result,
            LENDER_SCENARIO,
            sym_dir / "lender_report.html",
            capital_risk_not_run="not run: unit test",
            require_pdf=False,
            sensitivity_computer=stub_sens,
            recomputed_p90_builder=lambda _s, _r: "not run: unit test",
        )


def test_w1_h6_m07_and_m02_internal_dbpl_emitters_refuse_symlinks_and_format_hold_union(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.reports.dbpl as dbpl_mod

    monkeypatch.setattr(dbpl_mod, "dbpl_render_provenance", lambda: ("stub-prov",))
    monkeypatch.setattr(
        dbpl_mod,
        "render_dbpl_pdf",
        lambda html, **kw: SimpleNamespace(pdf=b"%PDF-1.4\n%stub\n"),
    )

    real_dir = tmp_path / "real_internal"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_internal"
    sym_dir.symlink_to(real_dir)

    # Minimal receipts for the 4 internal DBPL emitters:
    import analytics.mc.risk_constrained_debt as rcd

    monkeypatch.setattr(
        rcd, "model_search_summary", lambda s, h: {"receipt_sha256": "a" * 64}
    )
    fake_search = SimpleNamespace(
        base_config_digest="b" * 64,
        financing_basis="model_usd_equivalent",
        selection=SimpleNamespace(
            cohort_digest="c" * 64,
            constraint=SimpleNamespace(maximum_breach_fraction=0.1, dscr_floor=1.15),
            selected=None,
            scores=(),
        ),
    )
    joint_receipt: dict[str, Any] = {
        "receipt_sha256": "d" * 64,
        "population_identity": "e" * 64,
        "basis": "model_usd",
        "schedule_digests": ["1" * 64, "2" * 64],
        "counts": {"n": 2, "a": 0, "b": 0, "union": 0, "intersection": 0},
        "floors": [1.15, 1.15],
        "empirical_probabilities": {
            "a": 0.0,
            "b": 0.0,
            "union": 0.0,
            "intersection": 0.0,
        },
        "weakest_normalized_dscr_quantiles": {"p10": 1.2},
    }
    bess_receipt: dict[str, Any] = {
        "receipt_sha256": "f" * 64,
        "input_sha256": "3" * 64,
        "asset_identity": "BESS-1",
        "revenue_basis": "declared",
        "hours": 24,
        "feasible": True,
        "energy": {"discharged_mwh": "10"},
        "currency_totals": {
            "USD": {"external_net_minor": 100, "a_net_minor": 50, "b_net_minor": 50}
        },
    }
    integrated_receipt: dict[str, Any] = {
        "receipt_sha256": "9" * 64,
        "population_identity": "8" * 64,
        "limitations": "Screening only.",
        "operating_adjustments": {"A": []},
        "paired": {"counts": {"n": 2, "a": 0, "b": 0, "union": 0, "intersection": 0}},
        "debt_search": {"candidates": []},
    }

    # Every one of the 4 emitters refuses both direct symlinked output_dir and symlinked ancestor BEFORE mkdir!
    for bad_target in (sym_dir, sym_dir / "child_never_created"):
        with pytest.raises(ValueError, match="symlink"):
            lre.emit_internal_risk_debt_dbpl(
                fake_search, None, scenario="scen", output_dir=bad_target  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="symlink"):
            lre.emit_internal_joint_spv_dbpl(
                joint_receipt, scenario="scen", output_dir=bad_target
            )
        with pytest.raises(ValueError, match="symlink"):
            lre.emit_internal_shared_bess_dbpl(
                bess_receipt, scenario="scen", output_dir=bad_target
            )
        with pytest.raises(ValueError, match="symlink"):
            lre.emit_integrated_portfolio_dbpl(
                integrated_receipt, scenario="scen", output_dir=bad_target
            )
    assert not (real_dir / "child_never_created").exists()

    # W1-H6-M02: dynamic HOLD_UNION formatting in emit_integrated_portfolio_dbpl (zero F-5 tokens)
    monkeypatch.setattr(lre, "HOLD_UNION", ("#1110", "v15.6.1", "HOLD-DYN-77"))
    hp, pp = lre.emit_integrated_portfolio_dbpl(
        integrated_receipt, scenario="scen", output_dir=tmp_path / "clean_integrated"
    )
    html_text = hp.read_text(encoding="utf-8")
    assert "Active HOLDs (#1110, v15.6.1, HOLD-DYN-77) remain unchanged." in html_text
    assert "HOLD-DYN-77" in html_text
    assert "F-5" not in html_text
    assert pp.read_bytes().startswith(b"%PDF-")


# --------------------------------------------------------------------------- #
# 5. W1-H6-M08 (R2): visual_augmentation._persist Pre-mkdir Symlink Guard
# --------------------------------------------------------------------------- #


def test_w1_h6_m08_visual_augmentation_persist_checks_symlinks_before_mkdir(
    tmp_path: Path,
) -> None:
    manifest = va.VisualManifest(
        policy_id="pol-pra5",
        policy_sha256="b" * 64,
        config_sha256="a" * 64,
        run_manifest_sha256="c" * 64,
        computed_at="2026-12-30T00:00:00+00:00",
        engine_version="16.2.3",
        git_sha="d" * 40,
        scenario_variant="synthetic",
        scope="synthetic fixture only",
        audience="private",
        report_grade="screening",
        assembly_id="e" * 64,
        input_document_sha256=(("combined", "1" * 64),),
        output_document_sha256=(("combined", "2" * 64),),
        figures=(),
        decisions=(),
    )

    # 1. Symlinked output_root MUST be refused BEFORE creating any directory inside real_target!
    real_target = tmp_path / "real_vis_target"
    real_target.mkdir()
    sym_output_root = tmp_path / "sym_output_root"
    sym_output_root.symlink_to(real_target)

    with pytest.raises(va.VisualAugmentationError, match="symlink refused"):
        va._persist(sym_output_root, manifest, {})
    assert not (real_target / "visuals").exists()

    # 2. Symlinked ancestor above output_root MUST also be refused before mkdir!
    with pytest.raises(va.VisualAugmentationError, match="symlink refused"):
        va._persist(sym_output_root / "nested_sub", manifest, {})
    assert not (real_target / "nested_sub").exists()

    # 3. Direct symlink at output_root / "visuals" MUST be refused!
    clean_root = tmp_path / "clean_vis_root"
    clean_root.mkdir()
    (clean_root / "visuals").symlink_to(real_target)
    with pytest.raises(va.VisualAugmentationError, match="symlink refused"):
        va._persist(clean_root, manifest, {})

    # 4. Positive control: regular non-symlink directory persists manifest cleanly:
    ok_root = tmp_path / "ok_vis_root"
    manifest_path = va._persist(ok_root, manifest, {"plate.svg": b"<svg/>"})
    assert manifest_path.is_file()
    assert (manifest_path.parent / "plate.svg").read_bytes() == b"<svg/>"
