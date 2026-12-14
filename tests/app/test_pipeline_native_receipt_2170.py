"""Opt-in closed native receipt wired into ``run_full_pipeline_v14.py`` (#2170).

Synthetic roots check the self-attested expectation builder and its refusals;
two real CLI runs check the wiring: default off changes nothing, and an opt-in
run writes a detached receipt that an independent expectation verifies and a
byte mutation breaks. No project calibration, MC cohort or KPI claim.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from omegaconf import OmegaConf

import run_full_pipeline_v14 as rfp
from analytics.emit_selection import EMIT_FLAGS
from scripts.verify_native_artifact_receipt import (
    CLOSED_NATIVE_SCHEMA,
    PIPELINE_ATTESTATION,
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    closed_native_expectation_from_summary,
    verify_closed_native,
    write_pipeline_closed_native,
)

REPO = Path(__file__).resolve().parents[2]
_WORKBOOK = "emit_executive_workbook"
_IDENTITY = {
    "config_sha256": "a" * 64,
    "engine_version": "15.37.0",
    "git_sha": "b" * 40,
    "generated_at": "2026-12-10T00:00:00+00:00",
    "manifest_schema_version": "1.0",
    "seed": None,
    "validation_mode": "strict",
}


def _summary(root: Path) -> dict[str, Any]:
    """A successful native summary with one emitter run, the rest off."""
    planner: dict[str, Any] = {
        f: {"source": "explicit", "status": "off"} for f in EMIT_FLAGS
    }
    planner[_WORKBOOK] = {"source": "emit_all", "status": "run"}
    outcomes: dict[str, Any] = {
        f: {
            "actual_status": "off",
            "planned_status": "off",
            "source": "explicit",
            "artifact_paths": [],
        }
        for f in EMIT_FLAGS
    }
    outcomes[_WORKBOOK] = {
        "actual_status": "succeeded",
        "planned_status": "run",
        "source": "emit_all",
        "artifact_paths": [str(root / "executive_workbook.xlsx")],
    }
    return {
        "status": "success",
        "run_manifest": dict(_IDENTITY),
        "kpis": {"equity_irr": 0.1},
        "emitters": planner,
        "emitter_receipt": {
            "config_sha256": "c" * 64,
            "cli_exit_code": 0,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "n_planned_run": 1,
            "n_succeeded": 1,
            "n_failed": 0,
            "n_not_run": 0,
            "n_off": len(EMIT_FLAGS) - 1,
            "shared_mc_object_id": None,
            "outcomes": outcomes,
        },
    }


def _write(root: Path, summary: dict[str, Any]) -> None:
    (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "kpis.json").write_text(json.dumps(summary["kpis"]), encoding="utf-8")
    (root / "executive_workbook.xlsx").write_bytes(b"synthetic workbook bytes")


def _independent(root: Path) -> ArtifactExpectation:
    """What a verifier would assert without reading the run's own summary."""
    return ArtifactExpectation(
        run_identity=ReceiptRunIdentity.model_validate(_IDENTITY),
        invocation_config_sha256="c" * 64,
        artifact_paths=("executive_workbook.xlsx", "kpis.json", "summary.json"),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status="run" if f == _WORKBOOK else "off",
                source="emit_all" if f == _WORKBOOK else "explicit",
                artifact_paths=("executive_workbook.xlsx",) if f == _WORKBOOK else (),
            )
            for f in sorted(EMIT_FLAGS)
        ),
    )


@pytest.fixture
def run_root(tmp_path: Path) -> Path:
    root = (tmp_path / "run").resolve()
    root.mkdir()
    _write(root, _summary(root))
    return root


def test_self_attested_receipt_matches_independent_expectation(
    run_root: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "receipt.json"
    closed, digest = write_pipeline_closed_native(run_root, destination)
    raw = destination.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest == closed.digest()
    assert closed.schema_version == CLOSED_NATIVE_SCHEMA
    assert closed_native_expectation_from_summary(run_root) == _independent(run_root)
    verified = verify_closed_native(
        run_root, raw, trusted_sha256=digest, expected=_independent(run_root)
    )
    assert [a.path for a in verified.native.artifacts] == [
        "executive_workbook.xlsx",
        "kpis.json",
        "summary.json",
    ]


def test_independent_expectation_disagreement_is_refused(
    run_root: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "receipt.json"
    _, digest = write_pipeline_closed_native(run_root, destination)
    other = _independent(run_root).model_copy(
        update={"invocation_config_sha256": "d" * 64}
    )
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_closed_native(
            run_root, destination.read_bytes(), trusted_sha256=digest, expected=other
        )


def test_unlisted_file_in_root_is_refused(run_root: Path, tmp_path: Path) -> None:
    (run_root / "stale_report.html").write_bytes(b"earlier run")
    destination = tmp_path / "receipt.json"
    with pytest.raises(ArtifactReceiptError, match="inventory differs"):
        write_pipeline_closed_native(run_root, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda s, r: s["emitters"][_WORKBOOK].update(status="failed"),
            "cannot express",
        ),
        (
            lambda s, r: s["emitter_receipt"]["outcomes"][_WORKBOOK].update(
                artifact_paths=["executive_workbook.xlsx"]
            ),
            "must be absolute",
        ),
        (
            lambda s, r: s["emitter_receipt"]["outcomes"][_WORKBOOK].update(
                artifact_paths=[str(r.parent / "elsewhere.xlsx")]
            ),
            "outside the run root",
        ),
        (lambda s, r: s.pop("emitters"), "lacks planner record"),
        (lambda s, r: s["run_manifest"].pop("git_sha"), "identity fields"),
        (
            lambda s, r: s["emitter_receipt"].update(config_sha256="short"),
            "cannot express",
        ),
    ],
    ids=["failed", "relative", "outside", "no-planner", "identity", "bad-hash"],
)
def test_summary_that_cannot_close_is_refused(
    run_root: Path, tmp_path: Path, mutate: Any, match: str
) -> None:
    summary = _summary(run_root)
    mutate(summary, run_root)
    _write(run_root, summary)
    destination = tmp_path / "receipt.json"
    with pytest.raises(ArtifactReceiptError, match=match):
        write_pipeline_closed_native(run_root, destination)
    assert not destination.exists()


def test_succeeded_monte_carlo_emitter_is_refused(
    run_root: Path, tmp_path: Path
) -> None:
    flag = "emit_capital_risk_report"
    summary = _summary(run_root)
    summary["emitters"][flag] = {"source": "emit_all", "status": "run"}
    summary["emitter_receipt"]["outcomes"][flag] = {
        "actual_status": "succeeded",
        "planned_status": "run",
        "source": "emit_all",
        "artifact_paths": [str(run_root / "capital_risk_report.html")],
    }
    summary["emitter_receipt"].update(
        n_planned_run=2, n_succeeded=2, n_off=len(EMIT_FLAGS) - 2
    )
    _write(run_root, summary)
    (run_root / "capital_risk_report.html").write_bytes(b"<html></html>")
    with pytest.raises(ArtifactReceiptError, match="cohort receipt unavailable"):
        write_pipeline_closed_native(run_root, tmp_path / "receipt.json")


def test_destination_must_be_fresh_absolute_and_outside_root(
    run_root: Path, tmp_path: Path
) -> None:
    with pytest.raises(ArtifactReceiptError, match="outside the artifact root"):
        write_pipeline_closed_native(run_root, run_root / "receipt.json")
    with pytest.raises(ArtifactReceiptError, match="must be absolute"):
        write_pipeline_closed_native(run_root, Path("receipt.json"))
    existing = tmp_path / "receipt.json"
    existing.write_bytes(b"prior trusted receipt")
    with pytest.raises(FileExistsError):
        write_pipeline_closed_native(run_root, existing)
    assert existing.read_bytes() == b"prior trusted receipt"


def _cfg(tmp_path: Path, **overrides: Any) -> Any:
    base: dict[str, Any] = {
        "write_artifacts": True,
        "export_dir": str(tmp_path / "out"),
        "native_receipt": {"path": str(tmp_path / "receipt.json")},
    }
    base.update(overrides)
    return OmegaConf.create(base)


def test_cli_request_validation(tmp_path: Path) -> None:
    assert rfp._native_receipt_destination(OmegaConf.create({})) is None
    assert (
        rfp._native_receipt_destination(_cfg(tmp_path, native_receipt={"path": None}))
        is None
    )
    assert rfp._native_receipt_destination(_cfg(tmp_path)) == tmp_path / "receipt.json"
    (tmp_path / "taken.json").write_bytes(b"x")
    refused: dict[str, dict[str, Any]] = {
        "absolute": {"native_receipt": {"path": "receipt.json"}},
        "not exist": {"native_receipt": {"path": str(tmp_path / "taken.json")}},
        "write_artifacts": {"write_artifacts": False},
        "absolute export_dir": {"export_dir": "_out/relative"},
        "outside export_dir": {
            "native_receipt": {"path": str(tmp_path / "out" / "receipt.json")}
        },
        "unknown key": {"native_receipt": {"path": None, "pth": "x"}},
        "mapping": {"native_receipt": "receipt.json"},
        "non-empty": {"native_receipt": {"path": " "}},
    }
    for match, overrides in refused.items():
        with pytest.raises(ValueError, match=match):
            rfp._native_receipt_destination(_cfg(tmp_path, **overrides))


# Cheap deterministic run: emitters that need a Monte Carlo, a grid block or
# extra scenarios are off by name, so only the Executive Workbook runs.
_QUIET = [
    "config=scenarios/example_a.yaml",
    "emit_lender_report=false",
    "emit_capital_risk_report=false",
    "emit_interaction_grid=false",
    "emit_tech_comparison=false",
    "emit_grid_screen=false",
    "run_scoped=true",
    "run_id=run",
]


def _cli(*overrides: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "run_full_pipeline_v14.py", *_QUIET, *overrides],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    # Hydra logs (and a failure traceback) share stdout; the result is the last
    # top-level JSON object printed.
    start = proc.stdout.rfind("\n{\n") + 1  # 0 when the output starts with it
    payload, _ = json.JSONDecoder().raw_decode(proc.stdout[start:])
    return proc.returncode, payload


def _independent_invocation_sha256(*overrides: str) -> str:
    """Compute invocation_config_sha256 independently from the composed Hydra config."""
    from hydra import compose, initialize_config_dir

    with initialize_config_dir(
        version_base="1.3", config_dir=str((REPO / "conf").resolve())
    ):
        composed = compose(
            config_name="run_full_pipeline_v14",
            overrides=[*_QUIET, *overrides],
        )
    container = OmegaConf.to_container(composed, resolve=False)
    return hashlib.sha256(
        json.dumps(container, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


@pytest.mark.slow
def test_cli_default_off_and_opt_in_receipt(tmp_path: Path) -> None:
    code, plain = _cli(f"export_dir={tmp_path / 'plain'}")
    assert code == 0 and "native_receipt" not in plain

    root = (tmp_path / "out" / "run").resolve()
    destination = tmp_path / "receipt.json"
    cli_overrides = (
        f"export_dir={tmp_path / 'out'}",
        f"native_receipt.path={destination}",
    )
    independent_invocation_sha256 = _independent_invocation_sha256(*cli_overrides)
    code, result = _cli(*cli_overrides)
    assert code == 0
    record = result["native_receipt"]
    raw = destination.read_bytes()
    assert record == {
        "schema_version": CLOSED_NATIVE_SCHEMA,
        "attestation": PIPELINE_ATTESTATION,
        "path": str(destination),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    assert "native_receipt" not in summary
    assert summary["kpis"] == plain["kpis"]
    assert (
        summary["emitter_receipt"]["invocation_config_sha256"]
        == summary["emitter_receipt"]["config_sha256"]
        == independent_invocation_sha256
    )

    # An independent verifier asserts the workbook-only plan and invocation hash
    # without copying emitter_receipt.config_sha256 from summary.json.
    expected = ArtifactExpectation(
        run_identity=ReceiptRunIdentity.model_validate(
            {k: summary["run_manifest"][k] for k in _IDENTITY}
        ),
        invocation_config_sha256=independent_invocation_sha256,
        artifact_paths=(
            "annual_rows.csv",
            "debt_result.json",
            "equity_distribution.json",
            "executive_workbook.xlsx",
            "kpis.json",
            "summary.json",
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status=summary["emitters"][f]["status"],
                source=summary["emitters"][f]["source"],
                artifact_paths=("executive_workbook.xlsx",) if f == _WORKBOOK else (),
            )
            for f in sorted(EMIT_FLAGS)
        ),
    )
    assert summary["emitters"][_WORKBOOK]["status"] == "run"
    verify_closed_native(root, raw, trusted_sha256=record["sha256"], expected=expected)

    mutated_invocation_sha256 = _independent_invocation_sha256(
        *cli_overrides, "run_id=mutated"
    )
    assert mutated_invocation_sha256 != independent_invocation_sha256
    with pytest.raises(ArtifactReceiptError, match="expectation mismatch"):
        verify_closed_native(
            root,
            raw,
            trusted_sha256=record["sha256"],
            expected=expected.model_copy(
                update={"invocation_config_sha256": mutated_invocation_sha256}
            ),
        )

    with (root / "kpis.json").open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ArtifactReceiptError, match="differ"):
        verify_closed_native(
            root, raw, trusted_sha256=record["sha256"], expected=expected
        )


@pytest.mark.slow
def test_cli_refuses_root_with_stale_file(tmp_path: Path) -> None:
    root = tmp_path / "out" / "run"
    root.mkdir(parents=True)
    (root / "leftover.html").write_bytes(b"earlier run")
    destination = tmp_path / "receipt.json"
    code, result = _cli(
        f"export_dir={tmp_path / 'out'}", f"native_receipt.path={destination}"
    )
    assert code == 1
    assert result["status"] == "error" and "inventory differs" in result["error"]
    assert not destination.exists()


def test_cli_refuses_bad_request_before_running(tmp_path: Path) -> None:
    code, result = _cli(
        "export_dir=_out/relative", f"native_receipt.path={tmp_path / 'r.json'}"
    )
    assert code == 1
    assert result == {
        "status": "error",
        "error": "native_receipt requires an absolute export_dir",
        "config": "scenarios/example_a.yaml",
    }


@pytest.mark.slow
@pytest.mark.parametrize("workbook", [True, False])
def test_explicit_only_closed_native_receipt(tmp_path: Path, workbook: bool) -> None:
    overrides = (
        "emit_all=false",
        f"emit_executive_workbook={str(workbook).lower()}",
        f"export_dir={tmp_path / 'out'}",
        f"native_receipt.path={tmp_path / 'receipt.json'}",
    )
    code, result = _cli(*overrides)
    if not workbook:
        assert code == 1 and "no successful native emitters" in result["error"]
        assert not (tmp_path / "receipt.json").exists()
        return
    assert code == 0, result
    root = (tmp_path / "out" / "run").resolve()
    summary = json.loads((root / "summary.json").read_text())
    assert set(summary["emitters"]) == set(EMIT_FLAGS)
    expected = ArtifactExpectation(
        run_identity=ReceiptRunIdentity.model_validate(
            {k: summary["run_manifest"][k] for k in _IDENTITY}
        ),
        invocation_config_sha256=_independent_invocation_sha256(*overrides),
        artifact_paths=tuple(
            sorted(
                (
                    "annual_rows.csv",
                    "debt_result.json",
                    "equity_distribution.json",
                    "kpis.json",
                    "summary.json",
                )
                + (("executive_workbook.xlsx",) if workbook else ())
            )
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status="run" if workbook and f == _WORKBOOK else "off",
                source=(
                    "explicit"
                    if f
                    in (
                        _WORKBOOK,
                        "emit_lender_report",
                        "emit_capital_risk_report",
                        "emit_interaction_grid",
                        "emit_tech_comparison",
                        "emit_grid_screen",
                    )
                    else "default"
                ),
                artifact_paths=(
                    ("executive_workbook.xlsx",) if workbook and f == _WORKBOOK else ()
                ),
            )
            for f in sorted(EMIT_FLAGS)
        ),
    )
    verify_closed_native(
        root,
        (tmp_path / "receipt.json").read_bytes(),
        trusted_sha256=result["native_receipt"]["sha256"],
        expected=expected,
    )
