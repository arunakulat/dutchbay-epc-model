"""Tests for superseded-writer retirement proposal bundle verifier (#2277)."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from app.ops.cleanup_custody import (
    ArchiveVerification,
    RetirementAcceptance,
    SupersededWriterEvidence,
    WorktreeCustodyRecord,
    superseded_writer_subject,
)
from app.ops.superseded_writer_verify import (
    BUNDLE_SCHEMA_VERSION,
    LiveRecheckObservation,
    SupersededWriterBundleError,
    verify_superseded_writer_bundle,
)

_ORIG_HEAD = "1" * 40
_ORIG_TREE = "2" * 40
_FINAL_HEAD = "3" * 40
_SQUASH_SHA = "4" * 40
_SQUASH_TREE = "5" * 40
_MAIN_SHA = "6" * 40


def _valid_bundle_dict() -> dict[str, Any]:
    archive = ArchiveVerification(
        bundle_path="/tmp/recovery-2277.bundle",
        bundle_sha256="a" * 64,
        restored_head_sha=_ORIG_HEAD,
        restored_tree_sha=_ORIG_TREE,
        strict_fsck_passed=True,
    )
    record = WorktreeCustodyRecord(
        resource_id="wt-2277-test",
        path="/tmp/dutchbay-wt-2277",
        branch_ref="feat/2277-sample-superseded",
        observed_head_sha=_ORIG_HEAD,
        observed_tree_sha=_ORIG_TREE,
        expected_head_sha=_ORIG_HEAD,
        expected_tree_sha=_ORIG_TREE,
        custody_owner="coordinator-a",
        lease_released=True,
        pr_merged_head_sha=_FINAL_HEAD,
        is_ancestor_of_main=False,
        archive=archive,
        pr_head_ref="feat/2277-sample-superseded",
        remote_ref_exists=False,
        remote_head_sha=None,
        is_open_pr_base=False,
    )
    evidence = SupersededWriterEvidence(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=2100,
        pr_head_ref="feat/2277-sample-superseded",
        merged_at="2026-12-10T12:00:00Z",
        original_head_sha=_ORIG_HEAD,
        original_tree_sha=_ORIG_TREE,
        original_premerge_receipt_sha256="b" * 64,
        original_recorded_at="2026-12-10T10:00:00Z",
        final_head_sha=_FINAL_HEAD,
        final_tree_sha=_SQUASH_TREE,
        squash_sha=_SQUASH_SHA,
        squash_tree_sha=_SQUASH_TREE,
        protected_main_sha=_MAIN_SHA,
        squash_parent_count=1,
        squash_on_protected_main=True,
        lineage_receipt_sha256="c" * 64,
        disposition_receipt_sha256="d" * 64,
        archive_restore_receipt_sha256="e" * 64,
        owner_authorization_receipt_sha256="f" * 64,
        open_pr_head_or_base=False,
        remote_ref_absent=True,
        writer_id="writer-alpha",
        coordinator_id="coord-beta",
    )
    subject = superseded_writer_subject(record, evidence)
    acceptances = [
        asdict(
            RetirementAcceptance(
                role="domain",
                reviewer_id="domain-gamma",
                subject_sha256=subject,
                receipt_sha256="7" * 64,
                accepted=True,
            )
        ),
        asdict(
            RetirementAcceptance(
                role="assurance",
                reviewer_id="assurance-delta",
                subject_sha256=subject,
                receipt_sha256="8" * 64,
                accepted=True,
            )
        ),
    ]
    rec_dict = asdict(record)
    rec_dict["active_process_pids"] = list(record.active_process_pids)
    rec_dict["unresolved_evidence_deps"] = list(record.unresolved_evidence_deps)
    return {
        "schema": BUNDLE_SCHEMA_VERSION,
        "record": rec_dict,
        "evidence": asdict(evidence),
        "acceptances": acceptances,
    }


def _valid_live() -> LiveRecheckObservation:
    return LiveRecheckObservation(
        current_head_sha=_ORIG_HEAD,
        current_tree_sha=_ORIG_TREE,
        current_main_sha=_MAIN_SHA,
        current_remote_ref_absent=True,
        current_open_pr_head_or_base=False,
        current_custody_released=True,
        current_worktree_clear=True,
    )


def test_valid_superseded_writer_bundle_passes_read_only_gate(tmp_path: Path) -> None:
    bundle = tmp_path / "proposal.json"
    bundle.write_text(json.dumps(_valid_bundle_dict()), encoding="utf-8")

    report = verify_superseded_writer_bundle(bundle, live=_valid_live())
    assert report.allowed is True
    assert report.refusal_reasons == ()
    assert len(report.subject_sha256) == 64
    assert report.deletion_executed is False
    assert report.auto_delete_authorized is False
    assert report.remote_delete_permitted is False
    assert report.independent_r3_approved is False


def test_stale_live_main_sha_or_remote_ref_refuses_fail_closed(tmp_path: Path) -> None:
    bundle = tmp_path / "proposal.json"
    bundle.write_text(json.dumps(_valid_bundle_dict()), encoding="utf-8")

    drifted_live = LiveRecheckObservation(
        current_head_sha=_ORIG_HEAD,
        current_tree_sha=_ORIG_TREE,
        current_main_sha="9" * 40,
        current_remote_ref_absent=False,
        current_open_pr_head_or_base=False,
        current_custody_released=True,
        current_worktree_clear=True,
    )
    report = verify_superseded_writer_bundle(bundle, live=drifted_live)
    assert report.allowed is False
    assert any("main" in r for r in report.refusal_reasons)
    assert any("remote ref" in r for r in report.refusal_reasons)


def test_hostile_symlink_duplicate_keys_and_unknown_fields_fail_closed(
    tmp_path: Path,
) -> None:
    real_file = tmp_path / "real.json"
    real_file.write_text(json.dumps(_valid_bundle_dict()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real_file)

    with pytest.raises(SupersededWriterBundleError, match="O_NOFOLLOW"):
        verify_superseded_writer_bundle(link, live=_valid_live())

    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"schema": "a", "schema": "b"}', encoding="utf-8")
    with pytest.raises(SupersededWriterBundleError, match="duplicate JSON key"):
        verify_superseded_writer_bundle(dup_file, live=_valid_live())

    extra = _valid_bundle_dict()
    extra["force_delete"] = True
    extra_file = tmp_path / "extra.json"
    extra_file.write_text(json.dumps(extra), encoding="utf-8")
    with pytest.raises(SupersededWriterBundleError, match="top-level key mismatch"):
        verify_superseded_writer_bundle(extra_file, live=_valid_live())


def test_hostile_self_approval_and_tampered_subject_refuse(tmp_path: Path) -> None:
    data = _valid_bundle_dict()
    data["acceptances"][0]["reviewer_id"] = "writer-alpha"
    bad_reviewer = tmp_path / "self_approve.json"
    bad_reviewer.write_text(json.dumps(data), encoding="utf-8")
    report = verify_superseded_writer_bundle(bad_reviewer, live=_valid_live())
    assert report.allowed is False
    assert any("distinct" in r for r in report.refusal_reasons)

    data2 = _valid_bundle_dict()
    data2["acceptances"][1]["subject_sha256"] = "0" * 64
    stale_subj = tmp_path / "stale_subj.json"
    stale_subj.write_text(json.dumps(data2), encoding="utf-8")
    report2 = verify_superseded_writer_bundle(stale_subj, live=_valid_live())
    assert report2.allowed is False
    assert any("stale independent acceptance" in r for r in report2.refusal_reasons)


def test_bundle_parser_type_and_boundary_guards(tmp_path: Path) -> None:
    from app.ops.superseded_writer_verify import (
        SupersededWriterBundleError,
        _as_mapping,
        _opt_bool,
        _opt_int_tuple,
        _opt_str,
        _opt_str_tuple,
        _parse_archive,
        _read_regular_file_nofollow,
        _reject_non_finite_constant,
        _req_bool,
        _req_int,
        _req_str,
    )

    with pytest.raises(SupersededWriterBundleError, match="non-finite JSON constant"):
        _reject_non_finite_constant("NaN")

    d = tmp_path / "subdir"
    d.mkdir()
    with pytest.raises(SupersededWriterBundleError, match="must be a regular file"):
        _read_regular_file_nofollow(d)

    with pytest.raises(SupersededWriterBundleError, match="must be a JSON object"):
        _as_mapping(["not-dict"], "root")

    with pytest.raises(SupersededWriterBundleError, match="keys must be strings"):
        _as_mapping({1: "v"}, "root")  # type: ignore[dict-item]

    with pytest.raises(SupersededWriterBundleError, match="must be a string"):
        _req_str({"k": 1}, "k", "ctx")

    assert _opt_str({"k": None}, "k", "ctx") is None
    with pytest.raises(SupersededWriterBundleError, match="string or null"):
        _opt_str({"k": 1}, "k", "ctx")

    with pytest.raises(SupersededWriterBundleError, match="must be a boolean"):
        _req_bool({"k": 1}, "k", "ctx")

    assert _opt_bool({}, "k", True, "ctx") is True
    assert _opt_bool({"k": False}, "k", True, "ctx") is False

    with pytest.raises(SupersededWriterBundleError, match="must be an integer"):
        _req_int({"k": True}, "k", "ctx")

    assert _opt_int_tuple({}, "k", "ctx") == ()
    assert _opt_int_tuple({"k": [1, 2]}, "k", "ctx") == (1, 2)
    with pytest.raises(SupersededWriterBundleError, match="list of integers"):
        _opt_int_tuple({"k": "bad"}, "k", "ctx")
    with pytest.raises(SupersededWriterBundleError, match="must be an integer"):
        _opt_int_tuple({"k": [True]}, "k", "ctx")

    assert _opt_str_tuple({}, "k", "ctx") == ()
    assert _opt_str_tuple({"k": ["a"]}, "k", "ctx") == ("a",)
    with pytest.raises(SupersededWriterBundleError, match="list of strings"):
        _opt_str_tuple({"k": "bad"}, "k", "ctx")
    with pytest.raises(SupersededWriterBundleError, match="must be a string"):
        _opt_str_tuple({"k": [123]}, "k", "ctx")

    with pytest.raises(SupersededWriterBundleError, match="key mismatch"):
        _parse_archive({"bundle_path": "x"})


def test_bundle_section_and_schema_validation_guards(tmp_path: Path) -> None:
    from app.ops.superseded_writer_verify import (
        SupersededWriterBundleError,
        _opt_str,
        _parse_acceptances,
        _parse_evidence,
        _parse_record,
        verify_superseded_writer_bundle,
    )

    assert _opt_str({"k": "ok"}, "k", "ctx") == "ok"

    with pytest.raises(SupersededWriterBundleError, match="record key mismatch"):
        _parse_record({"resource_id": "only-one"})

    with pytest.raises(SupersededWriterBundleError, match="evidence key mismatch"):
        _parse_evidence({"repository": "only-one"})

    with pytest.raises(SupersededWriterBundleError, match="must be a JSON list"):
        _parse_acceptances({"not": "a-list"})

    with pytest.raises(SupersededWriterBundleError, match="key mismatch"):
        _parse_acceptances([{"role": "domain"}])

    bundle_file = tmp_path / "valid.json"
    bundle_file.write_text(json.dumps(_valid_bundle_dict()), encoding="utf-8")
    with pytest.raises(
        SupersededWriterBundleError, match="exact LiveRecheckObservation"
    ):
        verify_superseded_writer_bundle(
            bundle_file, live="not-live"  # type: ignore[arg-type]
        )

    bad_json = tmp_path / "bad.json"
    bad_json.write_bytes(b"\xff\xfe{not-utf8")
    with pytest.raises(SupersededWriterBundleError, match="invalid UTF-8/JSON"):
        verify_superseded_writer_bundle(bad_json, live=_valid_live())

    bad_schema = _valid_bundle_dict()
    bad_schema["schema"] = "wrong.schema.v0"
    bad_schema_file = tmp_path / "bad_schema.json"
    bad_schema_file.write_text(json.dumps(bad_schema), encoding="utf-8")
    with pytest.raises(SupersededWriterBundleError, match="unsupported bundle schema"):
        verify_superseded_writer_bundle(bad_schema_file, live=_valid_live())
