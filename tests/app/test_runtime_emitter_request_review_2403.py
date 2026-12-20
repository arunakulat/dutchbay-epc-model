from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from analytics.emit_selection import EMIT_FLAGS, plan_emitters, plan_report
from analytics.run_manifest import config_sha256
from scripts.runtime_emitter_request_review import main, review_emitter_requests
from scripts.verify_native_artifact_receipt import (
    ArtifactExpectation,
    ArtifactReceiptError,
    ExpectedEmitter,
    ReceiptRunIdentity,
    capture_closed_native,
)


def fixture(
    tmp_path: Path,
) -> tuple[Path, ArtifactExpectation, dict[str, Any], list[dict[str, Any]]]:
    root = tmp_path / "out"
    root.mkdir()
    cfg: dict[str, Any] = {}
    identity = ReceiptRunIdentity(
        config_sha256=config_sha256(cfg),
        git_sha="a" * 40,
        engine_version="15.37.0",
        generated_at="2026-01-01T00:00:00Z",
        manifest_schema_version="1.0",
        seed=None,
        validation_mode="strict",
    )
    plan = plan_report(plan_emitters({"emit_all": True}, cfg))
    expected = ArtifactExpectation(
        run_identity=identity,
        invocation_config_sha256="b" * 64,
        artifact_paths=tuple(
            sorted(
                [
                    "summary.json",
                    *[f"{f}.bin" for f in EMIT_FLAGS if plan[f]["status"] == "run"],
                ]
            )
        ),
        emitters=tuple(
            ExpectedEmitter(
                flag=f,
                planned_status=plan[f]["status"],
                source=plan[f]["source"],
                artifact_paths=(f"{f}.bin",) if plan[f]["status"] == "run" else (),
            )
            for f in sorted(EMIT_FLAGS)
        ),
    )
    outcomes = {}
    rows = []
    for f in EMIT_FLAGS:
        decision = plan[f]
        status = "succeeded" if decision["status"] == "run" else "not_run"
        paths = [str(root / f"{f}.bin")] if status == "succeeded" else []
        outcomes[f] = {
            "planned_status": decision["status"],
            "actual_status": status,
            "source": decision["source"],
            "reason": decision.get("reason"),
            "artifact_paths": paths,
        }
        rows.append(
            {
                "case": "fixture",
                "flag": f,
                "actual_status": status,
                "reason": decision.get("reason"),
                "receipt_config_sha256": expected.invocation_config_sha256,
            }
        )
        if paths:
            Path(paths[0]).write_bytes(b"synthetic payload")
    summary = {
        "status": "success",
        "scenario_result": {"config": cfg},
        "run_manifest": identity.model_dump(),
        "emitters": plan,
        "emitter_receipt": {
            "invocation_config_sha256": expected.invocation_config_sha256,
            "cli_exit_code": 0,
            "all_planned_succeeded": True,
            "full_output_coverage": False,
            "n_planned_run": 2,
            "n_succeeded": 2,
            "n_failed": 0,
            "n_not_run": len(EMIT_FLAGS) - 2,
            "n_off": 0,
            "outcomes": outcomes,
        },
    }
    (root / "summary.json").write_text(json.dumps(summary))
    return root, expected, summary, rows


def run(
    root: Path,
    expected: ArtifactExpectation,
    rows: list[dict[str, Any]],
    case: str = "fixture",
) -> dict[str, Any]:
    receipt = capture_closed_native(root, expected)
    raw = json.dumps(rows).encode()
    return review_emitter_requests(
        root,
        receipt.canonical_bytes(),
        trusted_sha256=receipt.digest(),
        expected=expected,
        case=case,
        review=raw,
        review_sha256=hashlib.sha256(raw).hexdigest(),
    )


def test_replay(tmp_path: Path) -> None:
    root, expected, _, rows = fixture(tmp_path)
    result = run(root, expected, rows)
    assert result["counts"] == {
        "VERIFIED_DIRECT_SUCCESS": 2,
        "HELD_NOT_RUN": len(EMIT_FLAGS) - 2,
    }
    assert result["new_requests_generated"] == result["new_executions"] == 0
    assert result["invocation_reconstructed"] is False and result["release"] == "HOLD"


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("reason", "historical review mismatch"),
        ("status", "historical review mismatch"),
        ("hash", "historical review mismatch"),
        ("missing", "incomplete review census"),
        ("duplicate", "duplicate review"),
        ("case", "incomplete review census"),
        ("unknown", "invalid review identity"),
    ],
)
def test_review_refusal(tmp_path: Path, defect: str, message: str) -> None:
    root, expected, _, rows = fixture(tmp_path)
    if defect == "reason":
        rows[0]["reason"] = "invented"
    elif defect == "status":
        rows[0]["actual_status"] = "failed"
    elif defect == "hash":
        rows[0]["receipt_config_sha256"] = "0" * 64
    elif defect == "missing":
        rows.pop()
    elif defect == "duplicate":
        rows.append(rows[0].copy())
    elif defect == "case":
        rows[0]["case"] = "other"
    elif defect == "unknown":
        rows[0]["flag"] = "unknown"
    with pytest.raises(ArtifactReceiptError, match=message):
        run(root, expected, rows)


def test_replay_mismatch(tmp_path: Path) -> None:
    root, expected, summary, rows = fixture(tmp_path)
    flag = "emit_grid_screen"
    summary["emitters"][flag]["reason"] = "invented"
    summary["emitter_receipt"]["outcomes"][flag]["reason"] = "invented"
    rows[next(i for i, r in enumerate(rows) if r["flag"] == flag)][
        "reason"
    ] = "invented"
    (root / "summary.json").write_text(json.dumps(summary))
    with pytest.raises(ArtifactReceiptError, match="counterfactual planner mismatch"):
        run(root, expected, rows)


def test_failure_refusal(tmp_path: Path) -> None:
    root, expected, summary, rows = fixture(tmp_path)
    summary["emitter_receipt"]["outcomes"]["emit_grid_screen"][
        "actual_status"
    ] = "failed"
    (root / "summary.json").write_text(json.dumps(summary))
    with pytest.raises(ArtifactReceiptError):
        run(root, expected, rows)


def test_digest_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, expected, _, rows = fixture(tmp_path)
    receipt = capture_closed_native(root, expected)
    review = json.dumps(rows).encode()
    with pytest.raises(ArtifactReceiptError, match="review digest"):
        review_emitter_requests(
            root,
            receipt.canonical_bytes(),
            trusted_sha256=receipt.digest(),
            expected=expected,
            case="fixture",
            review=review,
            review_sha256="0" * 64,
        )
    r, e, v = (
        tmp_path / "receipt.json",
        tmp_path / "expected.json",
        tmp_path / "review.json",
    )
    r.write_bytes(receipt.canonical_bytes())
    e.write_text(expected.model_dump_json())
    v.write_bytes(review)
    monkeypatch.setattr(
        "sys.argv",
        [
            "review",
            "--root",
            str(root),
            "--receipt",
            str(r),
            "--receipt-sha256",
            receipt.digest(),
            "--expectation",
            str(e),
            "--case",
            "fixture",
            "--review",
            str(v),
            "--review-sha256",
            hashlib.sha256(review).hexdigest(),
        ],
    )
    main()
    assert json.loads(capsys.readouterr().out)["effective_values_admitted"] == 0


@pytest.mark.parametrize(
    "flag",
    [
        "emit_interaction_grid",
        "emit_tech_comparison",
        "emit_grid_screen",
        "emit_project_accounting",
        "emit_risk_debt",
        "emit_joint_spv",
        "emit_shared_bess",
    ],
)
def test_synthetic_prerequisite_shapes(tmp_path: Path, flag: str) -> None:
    cfg: dict[str, Any] = {"emit_all": True}
    scenario: dict[str, Any] = {}
    assert plan_emitters(cfg, scenario)[flag].status == "not_run"
    if flag == "emit_interaction_grid":
        scenario["interaction_grid"] = {}
    elif flag == "emit_grid_screen":
        scenario["grid"] = {"study_enabled": True}
    elif flag == "emit_tech_comparison":
        placeholder = tmp_path / "synthetic.yaml"
        placeholder.write_text("{}")
        cfg["tech_comparison"] = {
            "scenarios": [{"label": "synthetic", "config": str(placeholder)}]
        }
    else:
        stem = flag.removeprefix("emit_")
        cfg[f"{stem}_request"] = "synthetic-placeholder.json"
        assert plan_emitters(cfg, scenario)[flag].status == "not_run"
        cfg[f"{stem}_annexure_dir"] = "synthetic-placeholder-dir"
    assert plan_emitters(cfg, scenario)[flag].status == "run"
