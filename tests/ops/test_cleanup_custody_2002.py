"""Regression tests for CLEANUP-01 custody reconciliation & archive-gated retirement (#2002)."""

from __future__ import annotations

import inspect
from dataclasses import replace

import numpy as np
import pytest

from app.ops.cleanup_custody import (
    ArchiveVerification,
    WorktreeCustodyRecord,
    evaluate_cleanup_retirement,
)

_HEAD = "a" * 40
_TREE = "b" * 40
_OTHER_HEAD = "c" * 40
_OTHER_TREE = "d" * 40
_BUNDLE_SHA = "e" * 64


def _clean_merged_record() -> WorktreeCustodyRecord:
    return WorktreeCustodyRecord(
        resource_id="wt-1970",
        path="/tmp/worktrees/wt-1970",
        branch_ref="fix/1970-merged",
        observed_head_sha=_HEAD,
        observed_tree_sha=_TREE,
        expected_head_sha=_HEAD,
        expected_tree_sha=_TREE,
        custody_owner="coordinator-lane",
        lease_released=True,
        pr_merged_head_sha=_HEAD,
        is_ancestor_of_main=True,
        pr_head_ref="fix/1970-merged",
    )


def _valid_archive() -> ArchiveVerification:
    return ArchiveVerification(
        bundle_path="/tmp/archives/recovery-1970.bundle",
        bundle_sha256=_BUNDLE_SHA,
        restored_head_sha=_HEAD,
        restored_tree_sha=_TREE,
        strict_fsck_passed=True,
    )


def test_clean_exact_merged_worktree_and_branch_pass() -> None:
    """Positive control: clean, released, exact-head merged worktree and branch pass."""
    rec = _clean_merged_record()
    wt = evaluate_cleanup_retirement(
        rec,
        action="retire_worktree",
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
    )
    br = evaluate_cleanup_retirement(
        rec,
        action="retire_branch",
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
    )
    assert wt.allowed is True
    assert wt.refusal_reasons == ()
    assert br.allowed is True
    assert br.refusal_reasons == ()


def test_no_generic_override_parameter_exists() -> None:
    """CLEANUP-01 gate exposes no generic force/override parameter."""
    params = set(inspect.signature(evaluate_cleanup_retirement).parameters)
    assert not (params & {"force", "override", "bypass", "skip_checks"})


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"is_dirty": True}, "dirty"),
        ({"has_untracked_files": True}, "untracked"),
        ({"has_ignored_files": True}, "ignored"),
        ({"is_locked": True}, "locked"),
        ({"active_process_pids": (4242,)}, "active process"),
        ({"custody_owner": None}, "unknown custody"),
        ({"lease_released": False}, "lease"),
        ({"observed_head_sha": _OTHER_HEAD}, "stale exact head"),
        ({"observed_tree_sha": _OTHER_TREE}, "stale exact tree"),
        ({"pr_merged_head_sha": None}, "unmerged PR"),
        ({"pr_merged_head_sha": _OTHER_HEAD}, "merged-head mismatch"),
        ({"branch_ref": "main"}, "active base ref"),
        ({"branch_ref": "origin/main"}, "active base ref"),
        (
            {"path": "/Volumes/Data backup/MacMini_Downloads/Dutchbay_EPC_Model/.venv"},
            "protected persistent virtual environment",
        ),
        (
            {"unresolved_evidence_deps": ("evidence/manifest.json",)},
            "unresolved evidence",
        ),
    ],
)
def test_refusals_across_all_c05_failure_modes(
    overrides: dict[str, object],
    expected_fragment: str,
) -> None:
    """Every C05 negative condition fails closed with an explicit refusal reason."""
    rec = replace(_clean_merged_record(), **overrides)  # type: ignore[arg-type]
    decision = evaluate_cleanup_retirement(rec, action="retire_worktree")
    assert decision.allowed is False
    assert any(expected_fragment in r for r in decision.refusal_reasons)


def test_failed_archive_and_concurrent_toctou_drift_refused() -> None:
    """Failed strict fsck, archive head mismatch, and concurrent TOCTOU drift fail closed."""
    bad_archive = replace(_valid_archive(), strict_fsck_passed=False)
    rec = replace(
        _clean_merged_record(),
        pr_merged_head_sha=None,
        is_ancestor_of_main=False,
        archive=bad_archive,
    )
    dec_archive = evaluate_cleanup_retirement(rec, action="retire_worktree")
    assert dec_archive.allowed is False
    assert any("strict fsck" in r for r in dec_archive.refusal_reasons)

    dec_toctou = evaluate_cleanup_retirement(
        _clean_merged_record(),
        action="retire_worktree",
        current_head_sha=_OTHER_HEAD,
        current_tree_sha=_OTHER_TREE,
    )
    assert dec_toctou.allowed is False
    assert any("concurrent state change" in r for r in dec_toctou.refusal_reasons)


def test_archive_gated_historical_branch_requires_explicit_owner_exception() -> None:
    """Branch deletion when local head != merged head requires BOTH verified archive AND owner exception."""
    unmerged_with_archive = replace(
        _clean_merged_record(),
        pr_merged_head_sha=_OTHER_HEAD,
        is_ancestor_of_main=False,
        archive=_valid_archive(),
    )
    # Worktree retirement passes with verified recovery archive
    wt = evaluate_cleanup_retirement(unmerged_with_archive, action="retire_worktree")
    assert wt.allowed is True

    # Branch deletion refuses without explicit owner exception
    br_no_exc = evaluate_cleanup_retirement(
        unmerged_with_archive, action="retire_branch"
    )
    assert br_no_exc.allowed is False
    assert any(
        "owner_branch_deletion_exception_id" in r for r in br_no_exc.refusal_reasons
    )

    # Branch deletion passes only when paired with explicit owner exception ID
    br_with_exc = evaluate_cleanup_retirement(
        replace(
            unmerged_with_archive,
            owner_branch_deletion_exception_id="OWNER-EXC-2002-01",
        ),
        action="retire_branch",
    )
    assert br_with_exc.allowed is True


def test_refuses_blank_identifiers_and_case_insensitive_base_and_dotdot_venv() -> None:
    """Reject blank resource_id/path/branch_ref, case-variant base refs, and ../.venv traversal."""
    blank_id = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), resource_id="   "), action="retire_worktree"
    )
    assert blank_id.allowed is False
    assert any("resource_id is empty" in r for r in blank_id.refusal_reasons)

    blank_path = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), path=""),
        action="retire_worktree",
        protected_venv_paths=["/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"],
    )
    assert blank_path.allowed is False
    assert any("target path is empty" in r for r in blank_path.refusal_reasons)
    assert not any("virtual environment" in r for r in blank_path.refusal_reasons)

    none_branch = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), branch_ref=None), action="retire_branch"
    )
    assert none_branch.allowed is False
    assert any("branch_ref is required" in r for r in none_branch.refusal_reasons)

    dotdot_venv = evaluate_cleanup_retirement(
        replace(
            _clean_merged_record(),
            path="/Users/aruna/Downloads/Dutchbay_EPC_Model/sub/../.venv",
        ),
        action="retire_worktree",
        protected_venv_paths=["/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"],
    )
    assert dotdot_venv.allowed is False
    assert any("virtual environment" in r for r in dotdot_venv.refusal_reasons)

    case_main = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), branch_ref="Main"), action="retire_branch"
    )
    assert case_main.allowed is False
    assert any("active base ref" in r for r in case_main.refusal_reasons)


def test_cleanup01_branch_deletion_gates_and_malformed_inputs() -> None:
    """Enforce pr_head_ref, remote_head_sha, is_open_pr_base, and safe malformed-input handling."""
    # pr_head_ref mismatch
    head_ref_mismatch = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), pr_head_ref="feat/other-branch"),
        action="retire_branch",
    )
    assert head_ref_mismatch.allowed is False
    assert any(
        "PR head.ref does not match branch_ref" in r
        for r in head_ref_mismatch.refusal_reasons
    )

    # remote_ref_exists=True with mismatched remote_head_sha
    remote_drift = evaluate_cleanup_retirement(
        replace(
            _clean_merged_record(),
            remote_ref_exists=True,
            remote_head_sha=_OTHER_HEAD,
        ),
        action="retire_branch",
    )
    assert remote_drift.allowed is False
    assert any("remote ref head SHA" in r for r in remote_drift.refusal_reasons)

    # is_open_pr_base=True
    open_base = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), is_open_pr_base=True),
        action="retire_branch",
    )
    assert open_base.allowed is False
    assert any("open PR base" in r for r in open_base.refusal_reasons)

    # Non-ancestor merged head diagnostic
    non_ancestor = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), is_ancestor_of_main=False),
        action="retire_worktree",
    )
    assert non_ancestor.allowed is False
    assert any(
        "not an ancestor of origin/main" in r for r in non_ancestor.refusal_reasons
    )

    # Malformed non-string current_head_sha / current_tree_sha / archive fields
    malformed_archive = ArchiveVerification(
        bundle_path=None,  # type: ignore[arg-type]
        bundle_sha256="bad",
        restored_head_sha=123,  # type: ignore[arg-type]
        restored_tree_sha=456,  # type: ignore[arg-type]
        strict_fsck_passed=True,
    )
    malformed = evaluate_cleanup_retirement(
        replace(
            _clean_merged_record(),
            is_ancestor_of_main=False,
            archive=malformed_archive,
        ),
        action="retire_worktree",
        current_head_sha=123,  # type: ignore[arg-type]
        current_tree_sha=456,  # type: ignore[arg-type]
    )
    assert malformed.allowed is False
    assert any("live head SHA drifted" in r for r in malformed.refusal_reasons)
    assert any("live tree SHA drifted" in r for r in malformed.refusal_reasons)


def test_merged_branch_requires_pr_head_ref_and_guards_nonstring_expected_sha() -> None:
    """Merged-PR branch retirement requires pr_head_ref; non-string expected_*_sha and APFS venvs fail closed."""
    # exact_merged=True with pr_head_ref=None must refuse retire_branch (B2099-R3-02 / D2099-R3-01)
    missing_pr_head = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), pr_head_ref=None),
        action="retire_branch",
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
    )
    assert missing_pr_head.allowed is False
    assert any("pr_head_ref is required" in r for r in missing_pr_head.refusal_reasons)

    # Non-string expected_head_sha / expected_tree_sha paired with valid comparators must not raise AttributeError (D2099-R3-02)
    none_expected = evaluate_cleanup_retirement(
        replace(
            _clean_merged_record(),
            expected_head_sha=None,  # type: ignore[arg-type]
            expected_tree_sha=None,  # type: ignore[arg-type]
            remote_ref_exists=True,
            remote_head_sha=_HEAD,
            archive=_valid_archive(),
        ),
        action="retire_worktree",
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
    )
    assert none_expected.allowed is False
    assert any("invalid 40-char head SHA" in r for r in none_expected.refusal_reasons)
    assert any("invalid 40-char tree SHA" in r for r in none_expected.refusal_reasons)

    # 'refs/heads/' empty normalized branch name fails closed
    empty_norm_branch = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), branch_ref="refs/heads/"),
        action="retire_branch",
    )
    assert empty_norm_branch.allowed is False
    assert any("branch_ref is required" in r for r in empty_norm_branch.refusal_reasons)

    # Case-insensitive APFS venv & multiple leading slashes fail closed
    apfs_venv = evaluate_cleanup_retirement(
        replace(
            _clean_merged_record(),
            path="///Users/aruna/Downloads/dutchbay_epc_model/.VENV",
        ),
        action="retire_worktree",
        protected_venv_paths=["/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"],
    )
    assert apfs_venv.allowed is False
    assert any("virtual environment" in r for r in apfs_venv.refusal_reasons)


_BAD_BOOLS = [
    pytest.param("false", id="str-false"),
    pytest.param("true", id="str-true"),
    pytest.param("", id="empty-str"),
    pytest.param(1, id="int-1"),
    pytest.param(0, id="int-0"),
    pytest.param(None, id="none"),
    pytest.param(np.bool_(True), id="np-true"),
    pytest.param(np.bool_(False), id="np-false"),
]

#: Every bool the gate reads, with the literal-bool value that is the safe/passing one.
_FLAG_PASSING = {
    "lease_released": True,
    "is_dirty": False,
    "has_untracked_files": False,
    "has_ignored_files": False,
    "is_locked": False,
    "is_ancestor_of_main": True,
    "remote_ref_exists": False,
    "is_open_pr_base": False,
}


@pytest.mark.parametrize("action", ["retire_worktree", "retire_branch"])
@pytest.mark.parametrize("bad", _BAD_BOOLS)
@pytest.mark.parametrize("flag", sorted(_FLAG_PASSING))
def test_non_bool_gate_flags_fail_closed(flag: str, bad: object, action: str) -> None:
    """A non-literal-bool gate flag (string, int, None, numpy bool) must refuse."""
    rec = replace(_clean_merged_record(), **{flag: bad})
    decision = evaluate_cleanup_retirement(rec, action=action)
    assert decision.allowed is False
    assert decision.refusal_reasons


@pytest.mark.parametrize("flag", sorted(_FLAG_PASSING))
def test_literal_bool_passing_flags_still_allowed(flag: str) -> None:
    rec = replace(_clean_merged_record(), **{flag: _FLAG_PASSING[flag]})
    for action in ("retire_worktree", "retire_branch"):
        assert evaluate_cleanup_retirement(rec, action=action).allowed is True


@pytest.mark.parametrize("bad", ["false", 1, 0, None, np.bool_(True)])
def test_non_bool_archive_fsck_flag_refuses(bad: object) -> None:
    rec = replace(
        _clean_merged_record(),
        pr_merged_head_sha=None,
        is_ancestor_of_main=False,
        archive=replace(_valid_archive(), strict_fsck_passed=bad),  # type: ignore[arg-type]
    )
    decision = evaluate_cleanup_retirement(rec, action="retire_worktree")
    assert decision.allowed is False
    assert any("strict_fsck_passed" in r for r in decision.refusal_reasons)


@pytest.mark.parametrize("field", ["active_process_pids", "unresolved_evidence_deps"])
@pytest.mark.parametrize("bad", [None, [], "", 0, ["x"], [1], frozenset(), {1}])
def test_non_tuple_collections_refuse(field: str, bad: object) -> None:
    rec = replace(_clean_merged_record(), **{field: bad})
    decision = evaluate_cleanup_retirement(rec, action="retire_worktree")
    assert decision.allowed is False
    assert any(field in r for r in decision.refusal_reasons)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "//",
        "///",
        "/Users",
        "/Users/",
        "/Users/aruna",
        "/Users/aruna/Downloads",
        "/Users/aruna/Downloads/Dutchbay_EPC_Model",
        "/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv",
        "/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv/bin",
    ],
)
def test_protected_venv_ancestors_including_root_refuse(path: str) -> None:
    rec = replace(_clean_merged_record(), path=path)
    decision = evaluate_cleanup_retirement(
        rec,
        action="retire_worktree",
        protected_venv_paths=["/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"],
    )
    assert decision.allowed is False
    assert any("virtual environment" in r for r in decision.refusal_reasons)


def test_unrelated_sibling_path_not_flagged_as_venv() -> None:
    rec = replace(_clean_merged_record(), path="/Users/aruna/Downloads/other-tree")
    decision = evaluate_cleanup_retirement(
        rec,
        action="retire_worktree",
        protected_venv_paths=["/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv"],
    )
    assert decision.allowed is True


@pytest.mark.parametrize("path", [".", "..", "Downloads", "./x", "../x", "a/b"])
def test_relative_paths_refuse(path: str) -> None:
    rec = replace(_clean_merged_record(), path=path)
    for kwargs in ({}, {"protected_venv_paths": ["/Users/aruna/x/.venv"]}):
        decision = evaluate_cleanup_retirement(
            rec, action="retire_worktree", **kwargs  # type: ignore[arg-type]
        )
        assert decision.allowed is False
        assert any("absolute" in r for r in decision.refusal_reasons)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/Users",
        "/Users/aruna",
        "/Users/aruna/Downloads",
        "/Users/aruna/Downloads/Dutchbay_EPC_Model",
        "/Users/aruna/Downloads/Dutchbay_EPC_Model/.venv",
        "/Volumes",
        "/Volumes/Data backup",
        "/Volumes/Data backup/MacMini_Downloads",
        "/Volumes/Data backup/MacMini_Downloads/Dutchbay_EPC_Model/.venv/bin",
    ],
)
def test_canonical_venv_protected_with_no_list(path: str) -> None:
    decision = evaluate_cleanup_retirement(
        replace(_clean_merged_record(), path=path), action="retire_worktree"
    )
    assert decision.allowed is False
    assert any("virtual environment" in r for r in decision.refusal_reasons)


def _superseded_fixture():
    from app.ops.cleanup_custody import (
        RetirementAcceptance,
        SupersededWriterEvidence,
        superseded_writer_subject,
    )

    rec = replace(
        _clean_merged_record(),
        pr_merged_head_sha=_OTHER_HEAD,
        is_ancestor_of_main=False,
        archive=_valid_archive(),
    )
    ev = SupersededWriterEvidence(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=2277,
        pr_head_ref=rec.branch_ref,
        merged_at="2026-12-10T01:00:00Z",
        original_head_sha=_HEAD,
        original_tree_sha=_TREE,
        original_premerge_receipt_sha256="1" * 64,
        original_recorded_at="2026-12-09T20:00:00Z",
        final_head_sha=_OTHER_HEAD,
        final_tree_sha=_OTHER_TREE,
        squash_sha="1" * 40,
        squash_tree_sha=_OTHER_TREE,
        protected_main_sha="2" * 40,
        squash_parent_count=1,
        squash_on_protected_main=True,
        lineage_receipt_sha256="2" * 64,
        disposition_receipt_sha256="3" * 64,
        archive_restore_receipt_sha256="4" * 64,
        owner_authorization_receipt_sha256="5" * 64,
        open_pr_head_or_base=False,
        remote_ref_absent=True,
        writer_id="writer",
        coordinator_id="coordinator",
    )
    subject = superseded_writer_subject(rec, ev)
    approvals = (
        RetirementAcceptance("domain", "domain-reviewer", subject, "6" * 64, True),
        RetirementAcceptance(
            "assurance", "assurance-reviewer", subject, "7" * 64, True
        ),
    )
    live = dict(
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
        current_main_sha="2" * 40,
        current_remote_ref_absent=True,
        current_open_pr_head_or_base=False,
        current_custody_released=True,
        current_worktree_clear=True,
    )
    return rec, ev, approvals, live


def test_superseded_writer_route_positive_and_ordinary_gate_unchanged():
    """A narrow local-only route accepts independently reviewed recovery proof."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    rec, ev, approvals, live = _superseded_fixture()
    assert not evaluate_cleanup_retirement(rec, action="retire_branch").allowed
    assert evaluate_superseded_writer_retirement(rec, ev, approvals, **live).allowed


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository", "fork/repo"),
        ("pr_number", True),
        ("merged_at", ""),
        ("merged_at", "2026-99-10T01:00:00Z"),
        ("original_recorded_at", "2026-12-10T01:00:00Z"),
        ("original_recorded_at", "2026-12-11T01:00:00Z"),
        ("original_recorded_at", "invalid"),
        ("pr_head_ref", "other"),
        ("original_head_sha", _OTHER_HEAD),
        ("original_tree_sha", _OTHER_TREE),
        ("final_head_sha", _HEAD),
        ("squash_parent_count", 2),
        ("squash_on_protected_main", False),
        ("squash_tree_sha", _TREE),
        ("protected_main_sha", _HEAD),
        ("remote_ref_absent", False),
        ("open_pr_head_or_base", True),
        ("lineage_receipt_sha256", ""),
        ("disposition_receipt_sha256", ""),
        ("archive_restore_receipt_sha256", ""),
        ("owner_authorization_receipt_sha256", ""),
        ("original_premerge_receipt_sha256", ""),
        ("writer_id", "coordinator"),
    ],
)
def test_superseded_evidence_refusals(field, value):
    """Each missing or inconsistent landing, lineage or authority proof refuses."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    rec, ev, approvals, live = _superseded_fixture()
    assert not evaluate_superseded_writer_retirement(
        rec, replace(ev, **{field: value}), approvals, **live
    ).allowed


@pytest.mark.parametrize(
    "field,value",
    [
        ("current_head_sha", _OTHER_HEAD),
        ("current_tree_sha", _OTHER_TREE),
        ("current_main_sha", _HEAD),
        ("current_remote_ref_absent", False),
        ("current_open_pr_head_or_base", True),
        ("current_custody_released", False),
        ("current_worktree_clear", False),
        ("current_worktree_clear", 1),
    ],
)
def test_superseded_fresh_rechecks(field, value):
    """Fresh observation drift or unknown state refuses."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    rec, ev, approvals, live = _superseded_fixture()
    live[field] = value
    assert not evaluate_superseded_writer_retirement(rec, ev, approvals, **live).allowed


@pytest.mark.parametrize(
    "field,value",
    [
        ("archive", None),
        ("lease_released", False),
        ("is_dirty", True),
        ("has_untracked_files", True),
        ("has_ignored_files", True),
        ("active_process_pids", (1,)),
        ("is_locked", True),
        ("unresolved_evidence_deps", ("evidence",)),
        ("remote_ref_exists", True),
        ("custody_owner", None),
        ("branch_ref", "main"),
    ],
)
def test_superseded_common_gates(field, value):
    """The new route cannot bypass existing common custody controls."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    rec, ev, approvals, live = _superseded_fixture()
    assert not evaluate_superseded_writer_retirement(
        replace(rec, **{field: value}), ev, approvals, **live
    ).allowed


def test_superseded_independent_subject_binding():
    """Reject stale subjects, duplicated reviewers, withheld or self-review."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    rec, ev, approvals, live = _superseded_fixture()
    for pair in (
        (),
        approvals[:1],
        (approvals[0], approvals[0]),
        (replace(approvals[0], reviewer_id="writer"), approvals[1]),
        (replace(approvals[0], accepted=False), approvals[1]),
        (replace(approvals[0], subject_sha256="0" * 64), approvals[1]),
        (
            replace(approvals[0], receipt_sha256=approvals[1].receipt_sha256),
            approvals[1],
        ),
    ):
        assert not evaluate_superseded_writer_retirement(rec, ev, pair, **live).allowed
    assert not evaluate_superseded_writer_retirement(
        rec, replace(ev, disposition_receipt_sha256="8" * 64), approvals, **live
    ).allowed


@pytest.mark.parametrize(
    "ref",
    [
        "heads/main",
        "HEADS/MAIN",
        "refs//heads//main",
        "/main",
        "main/",
        "remotes/origin/main",
        "refs/remotes/upstream/master",
        "refs/remotes/origin/HEAD",
        "origin/HEAD",
        "HEAD",
        "@",
        "FETCH_HEAD",
        "main~0",
        "main^{commit}",
        "main@{0}",
        "main\u200b",
        "ma in",
        "heads\\main",
    ],
)
def test_every_spelling_of_a_base_ref_is_refused(ref: str) -> None:
    """Both routes refuse a base ref, however it is written."""
    from app.ops.cleanup_custody import evaluate_superseded_writer_retirement

    record = replace(_clean_merged_record(), branch_ref=ref, pr_head_ref=ref)
    for action in ("retire_worktree", "retire_branch"):
        decision = evaluate_cleanup_retirement(
            record,
            action=action,
            current_head_sha=_HEAD,
            current_tree_sha=_TREE,
        )
        assert not decision.allowed
        assert any("active base ref" in reason for reason in decision.refusal_reasons)

    rec, ev, _, live = _superseded_fixture()
    decision = evaluate_superseded_writer_retirement(
        replace(rec, branch_ref=ref, pr_head_ref=ref),
        replace(ev, pr_head_ref=ref),
        (),
        **live,
    )
    assert "exact non-protected same-PR local branch required" in (
        decision.refusal_reasons
    )


@pytest.mark.parametrize(
    "ref", ["fix/main-page", "claude/domain", "refs/heads/feat/master-data", "heads-up"]
)
def test_a_working_branch_with_a_similar_name_still_passes(ref: str) -> None:
    record = replace(_clean_merged_record(), branch_ref=ref, pr_head_ref=ref)
    assert evaluate_cleanup_retirement(
        record,
        action="retire_branch",
        current_head_sha=_HEAD,
        current_tree_sha=_TREE,
    ).allowed


def test_one_commit_in_other_capitals_is_not_another_commit() -> None:
    """The writer's, the final and the squash commit must be three commits."""
    from app.ops.cleanup_custody import (
        evaluate_superseded_writer_retirement,
        superseded_writer_subject,
    )

    rec, ev, approvals, live = _superseded_fixture()
    rec = replace(rec, pr_merged_head_sha="A" * 40)
    ev = replace(ev, final_head_sha="A" * 40, squash_sha="Aa" * 20)
    subject = superseded_writer_subject(rec, ev)
    pair = tuple(replace(item, subject_sha256=subject) for item in approvals)
    decision = evaluate_superseded_writer_retirement(rec, ev, pair, **live)
    assert not decision.allowed
    assert "invalid final_head_sha" in decision.refusal_reasons
    assert "invalid squash_sha" in decision.refusal_reasons
