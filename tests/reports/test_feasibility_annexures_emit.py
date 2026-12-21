"""Tests for opt-in feasibility annexure dispatcher and bundle emitter (#2541)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.emit_selection import STATUS_NOT_RUN, STATUS_RUN, plan_emitters
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.reports.feasibility_annexures_emit import (
    ANNEXURE_REGISTRY,
    BUNDLE_SCHEMA_ID,
    AnnexureDispatchSpec,
    FeasibilityAnnexuresError,
    emit_feasibility_annexures,
    emit_feasibility_annexures_from_pipeline,
    list_registered_annexures,
    verify_feasibility_annexures_bundle,
)

_EXPECTED_IDS = {
    "feasibility_execution",
    "hub_height_finance",
    "held_equity_returns",
    "trade_finance_assessment",
    "trade_finance_postcod",
    "climate_risk_disclosure",
    "tender_gap_dossier",
    "trade_finance_annexure",
    "trade_finance_extended_emit",
    "trade_finance_core",
    "trade_finance_structures",
    "trade_finance_extended",
    "trade_finance_evidence_guard",
    "solar_long_term_trend",
}
_CFG_DIGEST = "c" * 64


def test_registry_covers_all_14_bucket2_modules() -> None:
    entries = list_registered_annexures()
    assert len(entries) == 14
    assert {e.annexure_id for e in entries} == _EXPECTED_IDS
    assert set(ANNEXURE_REGISTRY) == _EXPECTED_IDS
    assert [e.annexure_id for e in entries] == sorted(_EXPECTED_IDS)


def test_empty_default_dispatch_and_pipeline_default_off(tmp_path: Path) -> None:
    # Default-off in emit_selection under emit_all=True.
    plan_default = plan_emitters({"emit_all": True}, {})
    assert plan_default["emit_feasibility_annexures"].status == STATUS_NOT_RUN
    assert plan_default["emit_feasibility_annexures"].run is False

    # Opt-in enabled via config block or explicit switch.
    plan_opt_in = plan_emitters(
        {"emit_all": True, "feasibility_annexures": {"enabled": True}}, {}
    )
    assert plan_opt_in["emit_feasibility_annexures"].status == STATUS_RUN
    plan_explicit = plan_emitters(
        {"emit_all": False, "emit_feasibility_annexures": True}, {}
    )
    assert plan_explicit["emit_feasibility_annexures"].status == STATUS_RUN

    # Empty dispatch still writes a sealed fail-closed bundle.
    out_file = tmp_path / "empty_bundle.json"
    written, bundle = emit_feasibility_annexures(
        AnnexureDispatchSpec(config_sha256=_CFG_DIGEST), out_file
    )
    assert written == out_file.resolve()
    verified = verify_feasibility_annexures_bundle(bundle)
    assert verified.schema_id == BUNDLE_SCHEMA_ID
    assert verified.selected_annexures == ()
    assert verified.results == ()
    assert verified.hold_union == HOLD_UNION
    assert verified.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert verified.release_authorized is False


def test_real_annexure_dispatch_and_skipped_no_input(tmp_path: Path) -> None:
    # Dispatches 3 real zero-external-file annexures plus verifies clean skipped_no_input
    # for the remaining 11 when their caller-supplied inputs are omitted.
    ordered = (
        "trade_finance_extended",
        "trade_finance_evidence_guard",
        "hub_height_finance",
        "feasibility_execution",
        "held_equity_returns",
        "trade_finance_assessment",
        "trade_finance_postcod",
        "climate_risk_disclosure",
        "tender_gap_dossier",
        "trade_finance_annexure",
        "trade_finance_extended_emit",
        "trade_finance_core",
        "trade_finance_structures",
        "solar_long_term_trend",
    )
    out_file = tmp_path / "full_bundle.json"
    _, bundle = emit_feasibility_annexures_from_pipeline(
        {"run_manifest": {"config_sha256": _CFG_DIGEST}},
        {"project": {"capacity_mw": 10.0}},
        out_file,
        selected_annexures=ordered,
    )
    verified = verify_feasibility_annexures_bundle(bundle)
    by_id = {r.annexure_id: r for r in verified.results}

    assert by_id["trade_finance_extended"].status == "executed"
    assert by_id["trade_finance_extended"].summary["execution_eligible"] is False
    assert by_id["trade_finance_evidence_guard"].status == "executed"
    assert by_id["trade_finance_evidence_guard"].summary["bankable"] is False
    assert by_id["hub_height_finance"].status == "executed"
    assert by_id["hub_height_finance"].summary["screening_enabled"] is False

    for skipped_id in ordered[3:]:
        assert by_id[skipped_id].status == "skipped_no_input"


def test_validation_symlinks_and_tamper_refusals(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="unknown annexure_id"):
        AnnexureDispatchSpec(selected_annexures=("not_real",))
    with pytest.raises(ValidationError, match="duplicate annexure_id"):
        AnnexureDispatchSpec(
            selected_annexures=("hub_height_finance", "hub_height_finance")
        )
    with pytest.raises(ValidationError, match="unknown annexure option"):
        AnnexureDispatchSpec(options={"bad_key": {}})
    with pytest.raises(ValidationError, match="strict bool"):
        AnnexureDispatchSpec(enabled="yes")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="64-char lowercase hex"):
        AnnexureDispatchSpec(config_sha256=_CFG_DIGEST + "\n")
    with pytest.raises(FeasibilityAnnexuresError, match="AnnexureDispatchSpec"):
        emit_feasibility_annexures({}, tmp_path / "x.json")  # type: ignore[arg-type]

    with pytest.raises(FeasibilityAnnexuresError, match="mapping"):
        emit_feasibility_annexures_from_pipeline(
            "bad", {}, tmp_path / "x.json"  # type: ignore[arg-type]
        )
    with pytest.raises(FeasibilityAnnexuresError, match="mapping"):
        emit_feasibility_annexures_from_pipeline(
            {}, "bad", tmp_path / "x.json"  # type: ignore[arg-type]
        )

    # Symlinked output_path and output_dir refused.
    real_file = tmp_path / "real.json"
    real_file.write_text("{}", encoding="utf-8")
    link_file = tmp_path / "link.json"
    link_file.symlink_to(real_file)
    with pytest.raises(FeasibilityAnnexuresError, match="symlinked"):
        emit_feasibility_annexures(AnnexureDispatchSpec(), link_file)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    with pytest.raises(FeasibilityAnnexuresError, match="symlinked output_dir"):
        emit_feasibility_annexures(AnnexureDispatchSpec(), link_dir / "bundle.json")

    dir_target = tmp_path / "a_dir"
    dir_target.mkdir()
    with pytest.raises(FeasibilityAnnexuresError, match="regular file"):
        emit_feasibility_annexures(AnnexureDispatchSpec(), dir_target)

    # Tampered bundle verification failures.
    _, bundle = emit_feasibility_annexures(
        AnnexureDispatchSpec(selected_annexures=("trade_finance_extended",)),
        tmp_path / "ok.json",
    )
    raw: dict[str, Any] = bundle.model_dump(mode="json")
    for field, bad_val in (
        ("bundle_sha256", "0" * 64),
        ("hold_union", ["#1110"]),
        ("non_reliance_notice", "tampered"),
        ("selected_annexures", ()),
    ):
        tampered = copy.deepcopy(raw)
        tampered[field] = bad_val
        with pytest.raises(FeasibilityAnnexuresError):
            verify_feasibility_annexures_bundle(tampered)
    bad_flag = copy.deepcopy(raw)
    bad_flag["release_authorized"] = True
    with pytest.raises(ValidationError):
        verify_feasibility_annexures_bundle(bad_flag)
    with pytest.raises(FeasibilityAnnexuresError, match="or mapping"):
        verify_feasibility_annexures_bundle("bad")  # type: ignore[arg-type]


def test_real_trade_finance_core_structure_and_html_markdown_annexures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise remaining branch lines via lightweight real/stubbed handler calls."""
    import app.reports.feasibility_annexures_emit as fae

    # Cover climate_risk_disclosure HTML write + artifact SHA-256 recording.
    monkeypatch.setattr(
        "app.reports.climate_risk_disclosure.render_climate_risk_disclosure_html",
        lambda ctx: "<html>climate</html>",
    )
    monkeypatch.setattr(
        "app.reports.tender_gap_dossier_emit.build_dossier",
        lambda **kw: {"ok": True},
    )
    monkeypatch.setattr(
        "app.reports.tender_gap_dossier_emit.render_dossier_markdown",
        lambda d: "# dossier\n",
    )
    monkeypatch.setattr(
        "analytics.feasibility_execution.execute_evaluation_request",
        lambda **kw: {"ok": True},
    )
    monkeypatch.setattr(
        "analytics.mc.held_equity_returns.evaluate_held_equity_cohort",
        lambda **kw: {"ok": True},
    )
    monkeypatch.setattr(
        "analytics.trade_finance_assessment.assess",
        lambda **kw: {"ok": True},
    )
    monkeypatch.setattr(
        "analytics.trade_finance_postcod.replay",
        lambda **kw: {"ok": True},
    )
    monkeypatch.setattr(
        "finance.trade_finance.evaluate",
        lambda terms, require_verified=False: {"ok": True},
    )
    monkeypatch.setattr(
        "finance.trade_finance_structures.from_security",
        lambda screen: {"ok": True},
    )
    monkeypatch.setattr(
        "solar_resource.long_term_trend.analyze_long_term_solar_resource",
        lambda series, **kw: {"ok": True},
    )
    out_file = tmp_path / "exec_bundle.json"
    spec = AnnexureDispatchSpec(
        selected_annexures=(
            "climate_risk_disclosure",
            "tender_gap_dossier",
            "feasibility_execution",
            "held_equity_returns",
            "trade_finance_assessment",
            "trade_finance_postcod",
            "trade_finance_core",
            "trade_finance_structures",
            "solar_long_term_trend",
        ),
        options={
            "climate_risk_disclosure": {"context": object()},
            "tender_gap_dossier": {"kwargs": {}},
            "feasibility_execution": {"kwargs": {}},
            "held_equity_returns": {"cohort_kwargs": {}},
            "trade_finance_assessment": {"kwargs": {}},
            "trade_finance_postcod": {"replay_kwargs": {}},
            "trade_finance_core": {"terms": object()},
            "trade_finance_structures": {"screen": object()},
            "solar_long_term_trend": {"series": object()},
        },
    )
    _, bundle = emit_feasibility_annexures(spec, out_file)
    verified = fae.verify_feasibility_annexures_bundle(bundle)
    assert all(r.status == "executed" for r in verified.results)
    by_id = {r.annexure_id: r for r in verified.results}
    assert Path(by_id["climate_risk_disclosure"].artifact_paths[0]).is_file()
    assert Path(by_id["tender_gap_dossier"].artifact_paths[0]).is_file()


def test_trade_finance_subdir_emitters_contract_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A2649-01 / C1-D-02 + C1-D-03: non-existing sub_dir, digest cross-check, metadata."""
    import hashlib

    def _fake_emit(data: Any, output_dir: Path) -> dict[str, str]:
        output_dir.mkdir(parents=True, exist_ok=False)
        j = output_dir / "trade_finance.json"
        p = output_dir / "trade_finance_dbpl.pdf"
        x = output_dir / "trade_finance.xlsx"
        j.write_bytes(b'{"ok":true}\n')
        p.write_bytes(b"%PDF-1.4\n")
        x.write_bytes(b"PK\x03\x04")
        return {
            "json_sha256": hashlib.sha256(j.read_bytes()).hexdigest(),
            "pdf_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "xlsx_sha256": hashlib.sha256(x.read_bytes()).hexdigest(),
            "pdf_font_provenance": "bundled",
        }

    def _fake_emit_ext(data: Any, output_dir: Path) -> dict[str, str]:
        output_dir.mkdir(parents=True, exist_ok=False)
        j = output_dir / "trade_finance_extension.json"
        p = output_dir / "trade_finance_extension_dbpl.pdf"
        x = output_dir / "trade_finance_extension.xlsx"
        j.write_bytes(b'{"ext":true}\n')
        p.write_bytes(b"%PDF-1.4-ext\n")
        x.write_bytes(b"PK\x03\x04ext")
        return {
            "json_sha256": hashlib.sha256(j.read_bytes()).hexdigest(),
            "pdf_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "xlsx_sha256": hashlib.sha256(x.read_bytes()).hexdigest(),
        }

    monkeypatch.setattr(
        "app.reports.trade_finance_annexure.compute", lambda p, repo_root: {}
    )
    monkeypatch.setattr("app.reports.trade_finance_annexure.emit", _fake_emit)
    monkeypatch.setattr(
        "app.reports.trade_finance_extended_emit.compute_extension",
        lambda p, repo_root: {},
    )
    monkeypatch.setattr(
        "app.reports.trade_finance_extended_emit.emit_extension", _fake_emit_ext
    )

    out_dir = tmp_path / "tf_run"
    spec = AnnexureDispatchSpec(
        selected_annexures=("trade_finance_annexure", "trade_finance_extended_emit"),
        options={
            "trade_finance_annexure": {
                "config_path": str(tmp_path / "c.yaml"),
                "repo_root": str(tmp_path),
            },
            "trade_finance_extended_emit": {
                "config_path": str(tmp_path / "c2.yaml"),
                "repo_root": str(tmp_path),
            },
        },
    )
    _, bundle = emit_feasibility_annexures(spec, out_dir / "bundle.json")
    verified = verify_feasibility_annexures_bundle(bundle)
    by_id = {r.annexure_id: r for r in verified.results}

    tf = by_id["trade_finance_annexure"]
    assert tf.status == "executed"
    assert len(tf.artifact_paths) == 3
    assert set(tf.artifact_sha256) == set(tf.artifact_paths)
    assert tf.summary["pdf_font_provenance"] == "bundled"
    assert tf.summary["artifact_count"] == 3
    for apath in tf.artifact_paths:
        assert Path(apath).is_file()
        assert (
            hashlib.sha256(Path(apath).read_bytes()).hexdigest()
            == tf.artifact_sha256[apath]
        )

    tfe = by_id["trade_finance_extended_emit"]
    assert tfe.status == "executed"
    assert len(tfe.artifact_paths) == 3
    assert set(tfe.artifact_sha256) == set(tfe.artifact_paths)

    # Pre-existing sub_dir must fail closed with FeasibilityAnnexuresError.
    with pytest.raises(FeasibilityAnnexuresError, match="pre-existing"):
        emit_feasibility_annexures(spec, out_dir / "bundle2.json")

    # Digest mismatch from emitter fails loudly.
    bad_dir = tmp_path / "tf_bad"

    def _bad_emit(data: Any, output_dir: Path) -> dict[str, str]:
        res = _fake_emit(data, output_dir)
        res["json_sha256"] = "0" * 64
        return res

    monkeypatch.setattr("app.reports.trade_finance_annexure.emit", _bad_emit)
    with pytest.raises(FeasibilityAnnexuresError, match="does not match"):
        emit_feasibility_annexures(
            AnnexureDispatchSpec(
                selected_annexures=("trade_finance_annexure",),
                options={
                    "trade_finance_annexure": {
                        "config_path": str(tmp_path / "c.yaml"),
                        "repo_root": str(tmp_path),
                    }
                },
            ),
            bad_dir / "bundle.json",
        )


def test_result_record_metadata_and_polish_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A2649-03 & A2649-R1: duplicate/mismatch/hex64/require_verified/manifest checks."""
    from app.reports.feasibility_annexures_emit import AnnexureResultRecord

    with pytest.raises(ValidationError, match="duplicates"):
        AnnexureResultRecord(
            annexure_id="trade_finance_extended",
            module_path="finance.trade_finance_extended",
            entrypoint="commercial_evidence_status",
            status="executed",
            artifact_paths=("/a", "/a"),
            artifact_sha256={"/a": "a" * 64},
        )
    with pytest.raises(ValidationError, match="match artifact_paths"):
        AnnexureResultRecord(
            annexure_id="trade_finance_extended",
            module_path="finance.trade_finance_extended",
            entrypoint="commercial_evidence_status",
            status="executed",
            artifact_paths=("/a",),
            artifact_sha256={"/b": "a" * 64},
        )
    with pytest.raises(ValidationError, match="64-char lowercase hex"):
        AnnexureResultRecord(
            annexure_id="trade_finance_extended",
            module_path="finance.trade_finance_extended",
            entrypoint="commercial_evidence_status",
            status="executed",
            artifact_paths=("/a",),
            artifact_sha256={"/a": "Z" * 64},
        )

    _, bundle = emit_feasibility_annexures(
        AnnexureDispatchSpec(selected_annexures=("trade_finance_extended",)),
        tmp_path / "b.json",
    )
    raw = bundle.model_dump(mode="json")

    bad_mod = copy.deepcopy(raw)
    bad_mod["results"][0]["module_path"] = "evil.module"
    with pytest.raises(FeasibilityAnnexuresError, match="metadata mismatch"):
        verify_feasibility_annexures_bundle(bad_mod)

    bad_ep = copy.deepcopy(raw)
    bad_ep["results"][0]["entrypoint"] = "evil_func"
    with pytest.raises(FeasibilityAnnexuresError, match="metadata mismatch"):
        verify_feasibility_annexures_bundle(bad_ep)

    dup_bundle = copy.deepcopy(raw)
    dup_bundle["selected_annexures"] = [
        "trade_finance_extended",
        "trade_finance_extended",
    ]
    dup_bundle["results"] = [raw["results"][0], raw["results"][0]]
    with pytest.raises(FeasibilityAnnexuresError, match="duplicates"):
        verify_feasibility_annexures_bundle(dup_bundle)

    # A2649-R1: non-bool require_verified and invalid run_manifest config_sha256.
    with pytest.raises(FeasibilityAnnexuresError, match="strict bool"):
        emit_feasibility_annexures(
            AnnexureDispatchSpec(
                selected_annexures=("trade_finance_core",),
                options={
                    "trade_finance_core": {
                        "terms": object(),
                        "require_verified": "yes",
                    }
                },
            ),
            tmp_path / "rv.json",
        )
    with pytest.raises(FeasibilityAnnexuresError, match="config_sha256"):
        emit_feasibility_annexures_from_pipeline(
            {"run_manifest": {"config_sha256": "not-hex"}},
            {},
            tmp_path / "bad_sha.json",
        )


def test_pipeline_cli_passes_omegaconf_listconfig_annexures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A2649-02 / C1-D-01: Hydra ListConfig annexures must not be silently dropped."""
    from omegaconf import OmegaConf

    import app.reports.feasibility_annexures_emit as fae
    from tests.analytics.test_emit_selection import (
        _install_recording_emitters,
        _run_cli,
    )

    seen: list[tuple[str, ...]] = []
    calls: list[str] = []
    _install_recording_emitters(monkeypatch, calls)

    def _capture(
        result: Any,
        effective_config: Any,
        output_path: Any,
        *,
        selected_annexures: Any = (),
        options: Any = None,
    ) -> Any:
        seen.append(tuple(selected_annexures))
        return emit_feasibility_annexures(
            AnnexureDispatchSpec(selected_annexures=tuple(selected_annexures)),
            Path(str(output_path)),
            effective_config=effective_config,
        )

    monkeypatch.setattr(fae, "emit_feasibility_annexures_from_pipeline", _capture)
    cfg_list = OmegaConf.create(
        {"enabled": True, "annexures": ["trade_finance_extended", "hub_height_finance"]}
    )
    _run_cli(
        tmp_path,
        {"scenario_name": "t"},
        emit_all=False,
        emit_feasibility_annexures=True,
        feasibility_annexures=cfg_list,
    )
    assert seen == [("trade_finance_extended", "hub_height_finance")]

    bad_str_dir = tmp_path / "bad_str"
    bad_str_dir.mkdir()
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc_str:
        _run_cli(
            bad_str_dir,
            {"scenario_name": "t"},
            emit_all=False,
            emit_feasibility_annexures=True,
            feasibility_annexures={
                "enabled": True,
                "annexures": "trade_finance_extended",
            },
        )
    assert exc_str.value.code == 1
    assert "sequence of non-empty strings" in capsys.readouterr().out
    bad_item_dir = tmp_path / "bad_item"
    bad_item_dir.mkdir()
    with pytest.raises(SystemExit) as exc_item:
        _run_cli(
            bad_item_dir,
            {"scenario_name": "t"},
            emit_all=False,
            emit_feasibility_annexures=True,
            feasibility_annexures={"enabled": True, "annexures": [123]},
        )
    assert exc_item.value.code == 1
    assert "non-empty strings" in capsys.readouterr().out
