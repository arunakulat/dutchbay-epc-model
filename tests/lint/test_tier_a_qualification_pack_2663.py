"""Tests for the Tier-A platform qualification pack (#2663).

The history and tamper cases run in a small generated repository, so they behave the
same in a full clone and in the depth-1 checkouts the sharded CI jobs use. The committed
pack is verified in full by a step in the required ``fastlane`` job; a depth-1 shard can
only show that the verifier refuses to call its own partial check complete.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from analysis_tools.tier_a_qualification_pack import (
    AuthorityFlags,
    QualificationPackError,
    freshness_report,
    load_manifest,
    parse_manifest,
    parse_policy,
    render_dossier,
    verify_pack,
    write_dossier,
)
from scripts.tier_a_qualification_pack import run

ROOT = Path(__file__).resolve().parents[2]
RAW_POLICY = yaml.safe_load((ROOT / "conf/tier_a_qualification_pack.yaml").read_text())[
    "policy"
]
POLICY = parse_policy(RAW_POLICY)
RAW = yaml.safe_load((ROOT / POLICY.manifest_path).read_text(encoding="utf-8"))
AUDIT = ROOT / "docs/audit/2026-08-controlled-successor"
WORKFLOW = ROOT / ".github/workflows/ci_v14_fastlane.yml"
CI_COMMAND = "python -m scripts.tier_a_qualification_pack mode=verify"
NOT_CHECKED = "not_checked_shallow_history"
Edit = Callable[[dict[str, Any]], None]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _config_bytes(path: str) -> str:
    """Build gate configuration from the issue list, not from the live checkout."""
    if path == POLICY.profile_path:
        site = [d["profile_gate_id"] for d in RAW["deal_items"] if d["profile_gate_id"]]
        platform = [
            g["gate_id"] for g in RAW["external_gates"] if g["gate_id"][0] == "#"
        ]
        return yaml.safe_dump(
            {
                "platform_gate_ids": [POLICY.programme_hold_gate, *platform],
                "site_specific_gate_ids": site,
            }
        )
    quoted = {g["gate_id"]: g["configured_description"] for g in RAW["external_gates"]}
    quoted |= {
        d["profile_gate_id"]: d["configured_description"]
        for d in RAW["deal_items"]
        if d["profile_gate_id"]
    }
    wanted = {
        k: v for k, v in quoted.items() if (k[0] == "#") == ("tier_b" not in path)
    }
    return yaml.safe_dump(
        {"gates": [{"gate_id": k, "description": v} for k, v in wanted.items()]}
    )


@pytest.fixture(scope="module")
def pack_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, dict[str, Any]]:
    """A valid pack in its own repository, with the same items as the real one.

    Each control keeps only its first source, plus the gate configuration.
    """
    repo = tmp_path_factory.mktemp("pack") / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "root")
    raw = copy.deepcopy(RAW)
    special = {POLICY.profile_path, *POLICY.gate_inventory_paths}
    for control in raw["engine_controls"]:
        control["sources"] = control["sources"][:1] + [
            s for s in control["sources"][1:] if s["path"] in special
        ]
        for source in control["sources"]:
            text = (
                _config_bytes(source["path"])
                if source["path"] in special
                else f"content of {source['path']}\n"
            )
            target = repo / source["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode())
            source["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "subject")
    head = _git(repo, "rev-parse", "HEAD")
    for control in raw["engine_controls"]:
        path = control["sources"][0]["path"]
        control["commits"] = [
            {"commit": head, "path": path, "introduced": f"content of {path}"}
        ]
    raw["subject"]["commit"] = head
    raw["subject"]["tree"] = _git(repo, "rev-parse", "HEAD^{tree}")
    _publish(repo, raw)
    return repo, raw


@pytest.fixture
def pack(
    pack_template: tuple[Path, dict[str, Any]], tmp_path: Path
) -> tuple[Path, dict[str, Any]]:
    """A private copy of the generated pack that a test may edit."""
    repo = tmp_path / "repo"
    shutil.copytree(pack_template[0], repo)
    return repo, copy.deepcopy(pack_template[1])


def _publish(repo: Path, raw: dict[str, Any], *, render: bool = True) -> None:
    path = repo / POLICY.manifest_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    if render:
        run("render", RAW_POLICY, repo)


def _commit(repo: Path, path: str, text: str) -> str:
    (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"change {path}")
    return _git(repo, "rev-parse", "HEAD")


def _item(raw: dict[str, Any], section: str, key: str, value: Any) -> dict[str, Any]:
    found: dict[str, Any] = next(i for i in raw[section] if i[key] == value)
    return found


# --- the committed pack -----------------------------------------------------------


def test_committed_pack_is_complete_only_with_full_history() -> None:
    receipt = verify_pack(ROOT, POLICY)
    assert receipt["release_authorized"] is False
    if _git(ROOT, "rev-parse", "--is-shallow-repository") == "false":
        assert receipt["subject_check"] == receipt["lineage_check"] == "verified"
        assert receipt["binding_state"] == "verified_at_subject_commit"
        assert receipt["unverified_files"] == []
        assert receipt["complete"] is True
        return
    # A shard proves nothing about landing commits, and must say so. This is not a pass
    # of the pack: the fastlane step checks the same bytes against full history.
    assert receipt["lineage_check"] == NOT_CHECKED
    assert receipt["complete"] is False
    if receipt["subject_check"] == NOT_CHECKED:
        current = freshness_report(ROOT, POLICY)
        assert set(receipt["unverified_files"]) == {
            *current["changed_since_subject"],
            *current["absent_from_checkout"],
        }


def test_digests_agree_with_earlier_independent_records() -> None:
    """The August 2026 records hashed some of the same files long before this pack."""
    bound = {
        s["path"]: s["sha256"] for c in RAW["engine_controls"] for s in c["sources"]
    }
    earlier = json.loads(
        (AUDIT / "qa/P01_RECOVERY_IMPLEMENTER_SELF_CHECK_2026-08-24.json").read_text()
    )["tested_snapshot"]
    assert len(earlier) == 4
    assert {p: bound[p] for p in earlier} == earlier


def test_every_checklist_line_is_unticked() -> None:
    dossier = (ROOT / POLICY.dossier_path).read_text(encoding="utf-8")
    assert dossier.count("- [ ] **") == len(RAW["signoff_checklist"])
    assert "[x]" not in dossier.lower()


# --- schema and population negative controls --------------------------------------


@pytest.mark.parametrize("flag", sorted(AuthorityFlags.model_fields))
@pytest.mark.parametrize("value", [True, 0, "false", None])
def test_authority_flags_accept_only_false(flag: str, value: Any) -> None:
    raw = copy.deepcopy(RAW)
    raw["authority"][flag] = value
    with pytest.raises(QualificationPackError, match=flag):
        parse_manifest(raw, POLICY)


@pytest.mark.parametrize("gate_id", POLICY.required_external_gates)
@pytest.mark.parametrize(
    ("field", "value"),
    [("status", "complete"), ("external_attestation_recorded", True)],
)
def test_external_gate_cannot_be_laundered(
    gate_id: str, field: str, value: Any
) -> None:
    raw = copy.deepcopy(RAW)
    _item(raw, "external_gates", "gate_id", gate_id)[field] = value
    with pytest.raises(QualificationPackError, match=field):
        parse_manifest(raw, POLICY)


@pytest.mark.parametrize(
    ("section", "key", "values", "label"),
    [
        ("external_gates", "gate_id", POLICY.required_external_gates, "external gates"),
        ("deal_items", "issue", POLICY.required_deal_issues, "deal items"),
    ],
)
def test_missing_item_is_refused(
    section: str, key: str, values: list[Any], label: str
) -> None:
    for value in values:
        raw = copy.deepcopy(RAW)
        raw[section].remove(_item(raw, section, key, value))
        with pytest.raises(QualificationPackError, match=f"{label}: missing"):
            parse_manifest(raw, POLICY)


def _drop_finding(raw: dict[str, Any]) -> None:
    raw["findings"].remove(_item(raw, "findings", "id", "D-19"))


def _drop_engine_issue(raw: dict[str, Any]) -> None:
    for control in raw["engine_controls"]:
        control["issues"] = [i for i in control["issues"] if i != 1160] or [1]


def _drop_hold(raw: dict[str, Any]) -> None:
    raw["holds_retained"].remove("HOLD-79-80")


def _tick(raw: dict[str, Any]) -> None:
    raw["signoff_checklist"][0]["ticked"] = True


def _inflate_failed_control(raw: dict[str, Any]) -> None:
    _item(raw, "engine_controls", "id", "EC-10")["status"] = "verified_on_main"


def _hide_not_run_reason(raw: dict[str, Any]) -> None:
    _item(raw, "receipts", "id", "R-23")["result"] = "ok"


def _claim_not_run_passed(raw: dict[str, Any]) -> None:
    _item(raw, "receipts", "id", "R-23")["outcome"] = "passed"


def _hide_closed_issue(raw: dict[str, Any]) -> None:
    _item(raw, "deal_items", "issue", 1077)["status"] = "open_deal_gate"


def _unexplained_unmapped_item(raw: dict[str, Any]) -> None:
    _item(raw, "deal_items", "issue", 1399)["findings"] = []


def _two_digests(raw: dict[str, Any]) -> None:
    first = raw["engine_controls"][0]["sources"][0]
    raw["engine_controls"][1]["sources"].append({**first, "sha256": "0" * 64})


def _escape(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["sources"][0]["path"] = "../outside"


def _private_path(raw: dict[str, Any]) -> None:
    raw["limitations"].append("see /Users/someone/file")


def _dangling(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["receipts"] = ["R-99"]


def _duplicate(raw: dict[str, Any]) -> None:
    raw["receipts"].append(raw["receipts"][0])


def _unknown_field(raw: dict[str, Any]) -> None:
    raw["approved_by"] = "someone"


def _short_commit(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["commits"][0]["commit"] = "63b67eb6"


def _landing_path_not_bound(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["commits"][0]["path"] = "README.md"


def _gate_without_issue(raw: dict[str, Any]) -> None:
    raw["external_gates"][0]["issue"] = None


def _description_without_gate(raw: dict[str, Any]) -> None:
    _item(raw, "deal_items", "issue", 1399)["configured_description"] = "x"


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (_drop_finding, "findings: missing"),
        (_drop_engine_issue, "engine issues: missing"),
        (_drop_hold, "holds: missing"),
        (_tick, "ticked"),
        (_inflate_failed_control, "does not follow from its receipts"),
        (_hide_not_run_reason, "not run - reason"),
        (_claim_not_run_passed, "disagree on not_run"),
        (_hide_closed_issue, "state and status disagree"),
        (_unexplained_unmapped_item, "unmapped item needs a finding"),
        (_two_digests, "two different digests"),
        (_escape, "unsafe relative path"),
        (_private_path, "forbidden text"),
        (_dangling, "unknown reference"),
        (_duplicate, "duplicate receipt"),
        (_unknown_field, "approved_by"),
        (_short_commit, "should match pattern"),
        (_landing_path_not_bound, "unknown reference"),
        (_gate_without_issue, "issue fields disagree"),
        (_description_without_gate, "must go together"),
    ],
)
def test_invalid_manifest_is_refused(edit: Edit, message: str) -> None:
    raw = copy.deepcopy(RAW)
    edit(raw)
    with pytest.raises(QualificationPackError, match=message):
        parse_manifest(raw, POLICY)


def test_policy_must_be_complete_and_path_safe() -> None:
    with pytest.raises(QualificationPackError, match="required_findings"):
        parse_policy({k: v for k, v in RAW_POLICY.items() if k != "required_findings"})
    with pytest.raises(QualificationPackError, match="unsafe relative path"):
        parse_policy({**RAW_POLICY, "dossier_path": "/tmp/dossier.md"})


# --- bindings, mapping and dossier, in a generated repository -----------------------


def test_generated_pack_verifies(pack: tuple[Path, dict[str, Any]]) -> None:
    receipt = run("verify", RAW_POLICY, pack[0])
    assert receipt["binding_state"] == "verified_at_subject_commit"
    assert receipt["subject_check"] == receipt["lineage_check"] == "verified"
    assert receipt["complete"] is True


def _bad_digest(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["sources"][0]["sha256"] = "0" * 64


def _bad_tree(raw: dict[str, Any]) -> None:
    raw["subject"]["tree"] = "0" * 40


def _bad_subject(raw: dict[str, Any]) -> None:
    raw["subject"]["commit"] = "0" * 40


def _bad_landing_commit(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["commits"][0]["commit"] = "0" * 40


def _bad_quote(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["commits"][0]["introduced"] = "never in the file"


def _absent_source(raw: dict[str, Any]) -> None:
    raw["engine_controls"][0]["sources"][0]["path"] = "no/such/file"
    raw["engine_controls"][0]["commits"][0]["path"] = "no/such/file"


def _false_mapping(raw: dict[str, Any]) -> None:
    item = _item(raw, "deal_items", "issue", 1399)
    item["profile_gate_id"] = "#1399"
    item["configured_description"] = "claimed"


def _misquoted_deal(raw: dict[str, Any]) -> None:
    _item(raw, "deal_items", "issue", 1077)["configured_description"] = "claimed"


def _misquoted_gate(raw: dict[str, Any]) -> None:
    _item(raw, "external_gates", "gate_id", "#2295")["configured_description"] = "x"


def _unbound_profile(raw: dict[str, Any]) -> None:
    for control in raw["engine_controls"]:
        control["sources"] = [
            s for s in control["sources"] if s["path"] != POLICY.profile_path
        ]


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (_bad_digest, "SHA-256 mismatch"),
        (_bad_tree, "subject tree"),
        (_bad_subject, "not in this repository"),
        (_bad_landing_commit, "not in the subject's history"),
        (_bad_quote, "did not introduce the quoted text"),
        (_absent_source, "not present at the subject commit"),
        (_false_mapping, "profile gate is None"),
        (_misquoted_deal, "#1077: description is misquoted"),
        (_misquoted_gate, "#2295: description is misquoted"),
        (_unbound_profile, "gate configuration is not bound"),
    ],
)
def test_false_binding_is_refused(
    pack: tuple[Path, dict[str, Any]], edit: Edit, message: str
) -> None:
    repo, raw = pack
    edit(raw)
    _publish(repo, raw, render=False)
    with pytest.raises(QualificationPackError, match=message):
        verify_pack(repo, POLICY)


def _rebind(repo: Path, raw: dict[str, Any], path: str) -> None:
    """Move the subject to HEAD and take the control's digest for ``path`` there."""
    raw["subject"]["commit"] = _git(repo, "rev-parse", "HEAD")
    raw["subject"]["tree"] = _git(repo, "rev-parse", "HEAD^{tree}")
    for control in raw["engine_controls"]:
        for source in control["sources"]:
            if source["path"] == path:
                payload = (repo / path).read_bytes()
                source["sha256"] = hashlib.sha256(payload).hexdigest()


def test_landing_commit_must_introduce_what_the_control_rests_on(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    """Touching the right file is not enough: the wrong EC-18 citation did that."""
    repo, raw = pack
    control = raw["engine_controls"][0]
    [first] = control["commits"]
    path = first["path"]
    unrelated = _commit(repo, "unrelated.txt", "x\n")
    old = (repo / path).read_text(encoding="utf-8")
    comment = _commit(repo, path, f"{old}# a comment\n")
    floor = _commit(repo, path, f"{old}# a comment\ncoverage floor 95\n")
    _rebind(repo, raw, path)

    control["commits"].append(
        {"commit": floor, "path": path, "introduced": "coverage floor 95"}
    )
    _publish(repo, raw)
    assert verify_pack(repo, POLICY)["complete"] is True

    for wrong in (comment, unrelated):
        control["commits"][1]["commit"] = wrong
        with pytest.raises(QualificationPackError, match="did not introduce"):
            _publish(repo, raw)
    # Text that was already there before the commit was not delivered by it.
    control["commits"][1] = {**first, "commit": floor}
    with pytest.raises(QualificationPackError, match="did not introduce"):
        _publish(repo, raw)


def test_landing_text_must_survive_to_the_subject(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    repo, raw = pack
    path = raw["engine_controls"][0]["commits"][0]["path"]
    _commit(repo, path, "rewritten later\n")
    _rebind(repo, raw, path)
    with pytest.raises(QualificationPackError, match="is gone from"):
        _publish(repo, raw)


def test_every_bound_source_needs_a_landing_commit(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    repo, raw = pack
    _commit(repo, "extra.txt", "a source no listed commit changed\n")
    raw["engine_controls"][0]["sources"].append({"path": "extra.txt", "sha256": ""})
    _rebind(repo, raw, "extra.txt")
    with pytest.raises(QualificationPackError, match=r"no listed commit changed .*ext"):
        _publish(repo, raw)


def test_subject_must_be_on_the_current_branch(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    repo, _ = pack
    _git(repo, "checkout", "-q", "--orphan", "other")
    _commit(repo, "unrelated.txt", "x\n")
    with pytest.raises(QualificationPackError, match="not an ancestor of HEAD"):
        verify_pack(repo, POLICY)


def test_dossier_drift_is_refused(pack: tuple[Path, dict[str, Any]]) -> None:
    repo, raw = pack
    dossier = repo / POLICY.dossier_path
    text = dossier.read_text(encoding="utf-8")
    dossier.write_text(text.replace("- [ ]", "- [x]", 1), encoding="utf-8")
    with pytest.raises(QualificationPackError, match="dossier does not match"):
        verify_pack(repo, POLICY)
    # A manifest edit that nobody rendered is drift too.
    dossier.write_text(text, encoding="utf-8")
    raw["limitations"].append("a new limitation")
    _publish(repo, raw, render=False)
    with pytest.raises(QualificationPackError, match="dossier does not match"):
        verify_pack(repo, POLICY)
    dossier.unlink()
    with pytest.raises(QualificationPackError, match="dossier does not match"):
        verify_pack(repo, POLICY)


def test_later_commits_are_reported_and_do_not_fail(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    repo, raw = pack
    changed = raw["engine_controls"][0]["sources"][0]["path"]
    removed = raw["engine_controls"][2]["sources"][0]["path"]
    (repo / removed).unlink()
    _commit(repo, changed, "a later version\n")
    assert verify_pack(repo, POLICY)["complete"] is True
    report = run("freshness", RAW_POLICY, repo)
    assert report["current"] is False
    assert report["changed_since_subject"] == [changed]
    assert report["absent_from_checkout"] == [removed]


def _clone(repo: Path, target: Path, depth: int | None = None) -> Path:
    """Clone over file://, because Git ignores --depth for a plain local path."""
    shallow = ["--depth", str(depth)] if depth else []
    _git(repo, "clone", "-q", *shallow, f"file://{repo}", str(target))
    expected = "true" if depth else "false"
    assert _git(target, "rev-parse", "--is-shallow-repository") == expected
    return target


def _forge(repo: Path, raw: dict[str, Any], edit: Edit) -> None:
    """Edit the manifest and re-render, as a careful forger would, then commit."""
    edit(raw)
    _publish(repo, raw, render=False)
    write_dossier(repo, POLICY, render_dossier(*load_manifest(repo, POLICY)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "publish")


def test_clone_without_the_subject_commit_is_not_complete(
    pack: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    repo, _ = pack
    _commit(repo, "unrelated.txt", "x\n")
    clone = _clone(repo, tmp_path / "same", depth=1)
    same = verify_pack(clone, POLICY)
    assert same["binding_state"] == "verified_from_checkout"
    assert same["unverified_files"] == []
    assert same["subject_check"] == same["lineage_check"] == NOT_CHECKED
    assert same["complete"] is False
    with pytest.raises(QualificationPackError, match="needs the subject commit"):
        run("render", RAW_POLICY, clone)

    changed = POLICY.profile_path
    _commit(repo, changed, "platform_gate_ids: []\n")
    receipt = verify_pack(_clone(repo, tmp_path / "changed", depth=1), POLICY)
    assert receipt["binding_state"] == "incomplete_shallow_history"
    assert receipt["unverified_files"] == [changed]
    assert receipt["gate_mapping_checked"] is False
    assert receipt["complete"] is False


def test_clone_with_the_subject_but_not_its_history_is_not_complete(
    pack: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    repo, raw = pack
    _commit(repo, "unrelated.txt", "x\n")
    clone = _clone(repo, tmp_path / "partial", depth=2)
    assert _git(clone, "cat-file", "-t", raw["subject"]["commit"]) == "commit"
    receipt = verify_pack(clone, POLICY)
    assert receipt["binding_state"] == "verified_at_subject_commit"
    assert receipt["subject_check"] == "verified"
    assert receipt["lineage_check"] == NOT_CHECKED
    assert receipt["complete"] is False
    with pytest.raises(QualificationPackError, match="needs the subject commit"):
        run("render", RAW_POLICY, clone)


@pytest.mark.parametrize("depth", [1, 2])
@pytest.mark.parametrize(
    "edit", [_bad_digest, _bad_tree, _bad_subject, _bad_landing_commit, _bad_quote]
)
def test_forged_pack_is_never_complete_in_a_shallow_clone(
    pack: tuple[Path, dict[str, Any]], tmp_path: Path, edit: Edit, depth: int
) -> None:
    repo, raw = pack
    _forge(repo, raw, edit)
    clone = _clone(repo, tmp_path / "forged", depth=depth)
    try:
        receipt = verify_pack(clone, POLICY)
    except QualificationPackError:
        return
    assert receipt["complete"] is False


def test_render_refuses_a_symbolic_link(
    pack: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    repo, _ = pack
    dossier = repo / POLICY.dossier_path
    outside = tmp_path / "outside.md"
    outside.write_text("keep\n", encoding="utf-8")
    dossier.unlink()
    dossier.symlink_to(outside)
    with pytest.raises(QualificationPackError, match="symbolic link"):
        run("render", RAW_POLICY, repo)
    assert outside.read_text(encoding="utf-8") == "keep\n"


# --- the CI step that verifies the committed pack against full history -------------


def _check_ci_step(doc: dict[Any, Any]) -> None:
    """Require the step to run, and to be able to fail, on every pull request and main."""
    triggers = doc[True]  # YAML 1.1 reads the bare key ``on`` as true.
    assert triggers["push"] == {"branches": ["main"]}
    # No paths or types filter: drafts and documentation-only changes run it too.
    assert triggers["pull_request"] == {"branches": ["main", "develop"]}
    job = doc["jobs"]["fastlane"]
    assert not {"if", "needs", "continue-on-error"} & set(job)
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"fetch-depth": 0}
    [step] = [
        s for s in job["steps"] if "tier_a_qualification_pack" in s.get("run", "")
    ]
    assert set(step) == {"name", "run"}
    assert step["run"].strip() == CI_COMMAND


def _set_job(key: str, value: Any) -> Edit:
    return lambda doc: doc["jobs"]["fastlane"].__setitem__(key, value)


def _set_step(key: str, value: Any) -> Edit:
    def _edit(doc: dict[Any, Any]) -> None:
        for step in doc["jobs"]["fastlane"]["steps"]:
            if step.get("run", "").strip() == CI_COMMAND:
                step[key] = value

    return _edit


def _set_pull_request(key: str, value: Any) -> Edit:
    return lambda doc: doc[True]["pull_request"].__setitem__(key, value)  # type: ignore[index]


def test_ci_step_runs_on_every_change() -> None:
    _check_ci_step(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    "edit",
    [
        lambda doc: doc["jobs"]["fastlane"]["steps"][0].pop("with"),
        _set_step("if", "false"),
        _set_step("continue-on-error", True),
        _set_step("run", f"{CI_COMMAND} || true"),
        _set_step("run", CI_COMMAND.replace("verify", "freshness")),
        _set_job("if", "false"),
        _set_job("continue-on-error", True),
        _set_pull_request("paths", ["docs/**"]),
        _set_pull_request("types", ["ready_for_review"]),
    ],
)
def test_ci_step_that_could_be_skipped_is_refused(edit: Edit) -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    edit(doc)
    with pytest.raises((AssertionError, KeyError, ValueError)):
        _check_ci_step(doc)


def _run_ci_step(clone: Path) -> tuple[int, dict[str, Any]]:
    """Run the workflow's own command in ``clone``, with this checkout's packages."""
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    [command] = [
        s["run"]
        for s in doc["jobs"]["fastlane"]["steps"]
        if "tier_a_qualification_pack" in s.get("run", "")
    ]
    bin_dir = str(Path(sys.executable).parent)
    done = subprocess.run(
        ["bash", "-e", "-c", command],
        cwd=clone,
        env={
            **os.environ,
            "PATH": os.pathsep.join([bin_dir, os.environ["PATH"]]),
            "PYTHONPATH": str(ROOT),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, json.loads(done.stdout)


def test_ci_step_passes_a_sound_pack_and_fails_a_forged_one(
    pack: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    repo, raw = pack
    # The command resolves its repository from the script's location.
    for name in (
        "scripts/tier_a_qualification_pack.py",
        "conf/tier_a_qualification_pack.yaml",
    ):
        (repo / name).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / name, repo / name)
    # Later commits change one bound file and delete another, as they will on main.
    sources = [c["sources"][0]["path"] for c in raw["engine_controls"]]
    (repo / sources[2]).unlink()
    _commit(repo, sources[0], "a later version\n")
    code, receipt = _run_ci_step(_clone(repo, tmp_path / "sound"))
    manifest = (repo / POLICY.manifest_path).read_bytes()
    assert receipt["manifest_sha256"] == hashlib.sha256(manifest).hexdigest()
    assert (code, receipt["complete"]) == (0, True)

    # The same sound pack without history is refused, so a lost fetch-depth is loud.
    code, receipt = _run_ci_step(_clone(repo, tmp_path / "shallow", depth=1))
    assert (code, receipt["complete"]) == (1, False)

    _forge(repo, raw, _bad_digest)
    code, receipt = _run_ci_step(_clone(repo, tmp_path / "forged"))
    assert (code, receipt["complete"]) == (1, False)
    assert "SHA-256 mismatch" in receipt["error"]


def test_unreadable_manifests_and_unknown_modes_are_refused(
    pack: tuple[Path, dict[str, Any]],
) -> None:
    repo, _ = pack
    with pytest.raises(QualificationPackError, match="unknown mode"):
        run("approve", RAW_POLICY, repo)
    path = repo / POLICY.manifest_path
    path.write_text("schema_id: a\nschema_id: b\n", encoding="utf-8")
    with pytest.raises(QualificationPackError, match="duplicate key"):
        load_manifest(repo, POLICY)
    path.unlink()
    with pytest.raises(QualificationPackError, match="cannot read pack manifest"):
        load_manifest(repo, POLICY)


def test_cli_prints_json_and_fails_closed() -> None:
    def _cli(*args: str) -> tuple[int, dict[str, Any]]:
        done = subprocess.run(
            [sys.executable, "-m", "scripts.tier_a_qualification_pack", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, json.loads(done.stdout)

    code, receipt = _cli("mode=freshness")
    assert code == 0
    assert receipt["subject_commit"] == RAW["subject"]["commit"]
    code, receipt = _cli("mode=verify", "policy.manifest_path=no/such.yaml")
    assert code == 1
    assert receipt["complete"] is False
