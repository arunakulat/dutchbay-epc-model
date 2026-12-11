"""Positive and negative oracles for every CAMP-MQM R3 remediation finding (D-01..D-08, N-01..N-11).

The predecessor oracles use fake subprocess seams and an explicit simulation of the release containment gates; separate tests exercise actual release containment.
The train test drives real Git against a throwaway repository with a local bare origin and
hostile hooks, so byte handling and hook suppression are observed, not assumed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import camp_mqm as core
import camp_mqm_ops as ops
import pytest
from conftest import (
    AUTHOR,
    BASE,
    HEAD,
    LANDED,
    MESSAGE,
    TREE,
    WRITER_SESSION,
    World,
    authority_comment,
    commit_raw,
    iso,
    record_comment,
)

HERE = Path(__file__).resolve().parent
REAL_RUN = subprocess.run
REAL_MUTATION_GATE = core.require_mutation_qualification
REAL_LANDING_GATE = core.require_automatic_landing
REAL_ACTION_SIGNATURE = core.verify_action_signature
REAL_ACTION_RESERVATION = core.reserve_signed_action


def events(state: Path) -> list[dict[str, Any]]:
    path = state / "events.jsonl"
    return (
        [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    )


def merged(world: World) -> bool:
    return any(c[:3] == ("gh", "pr", "merge") for c in world.calls)


# =========================================================================== D-08 / N-11
def test_d08_imports_resolve_only_to_frozen_candidate():
    gate = sys.modules["camp_mqm_review_pair"]
    for module in (core, ops, gate):
        assert Path(str(module.__file__)).resolve().parent == HERE
    assert str(core.ROOT) not in sys.path
    assert sys.modules[core.evaluate.__module__] is gate
    assert (
        hashlib.sha256(Path(str(gate.__file__)).read_bytes()).hexdigest()
        == core.REVIEW_PAIR_SHA256
    )


def test_n11_manifest_covers_tests_conftest_and_vendored_gate():
    manifest = core.release_manifest()
    assert set(manifest) == set(core.MANIFEST_FILES)
    assert {"conftest.py", "test_camp_mqm_gates.py", core.REVIEW_PAIR_FILE} <= set(
        manifest
    )
    assert manifest[core.REVIEW_PAIR_FILE]["blob"] == core.REVIEW_PAIR_UPSTREAM_BLOB
    for name, item in manifest.items():
        data = (HERE / name).read_bytes()
        assert item["blob"] == core.git_blob(data)
    lines = "".join(f"{p}\t{manifest[p]['blob']}\n" for p in sorted(manifest))
    assert core.manifest_digest(manifest) == hashlib.sha256(lines.encode()).hexdigest()


def test_d03_tampered_vendored_gate_refuses_to_load(tmp_path, monkeypatch):
    (tmp_path / core.REVIEW_PAIR_FILE).write_bytes(
        (HERE / core.REVIEW_PAIR_FILE).read_bytes() + b"\n# drift\n"
    )
    monkeypatch.setattr(core, "LOCAL", tmp_path)
    saved = sys.modules["camp_mqm_review_pair"]
    try:
        with pytest.raises(ImportError, match="pinned review-pair gate"):
            core._load_pinned_gate()
    finally:
        sys.modules["camp_mqm_review_pair"] = saved


def test_authority_body_fixture_is_the_pinned_owner_text():
    body = authority_comment()["body"]
    assert hashlib.sha256(body.encode()).hexdigest() == core.AUTH_BODY_SHA256
    assert "Rebase merge only" in body


# =========================================================================== D-01
def test_d01_log_never_collides_with_parameters(tmp_path):
    core.log(tmp_path, "E", state="RUNNING", event="x", at="y", role="domain")
    (line,) = events(tmp_path)
    assert line["event"] == "E" and line["state"] == "RUNNING"
    assert line["field_event"] == "x" and line["field_at"] == "y"


def recruitment(**over):
    value = {
        "schema": ops.RECRUIT_SCHEMA,
        "approved": True,
        "owner_authority": core.AUTH,
        "issued_at": iso(-1),
        "expires_at": iso(10),
        "role": "domain",
        "scope": "controller",
        "id": "lane1",
    }
    value.update(over)
    return value


def test_d01_d06_recruit_journals_and_fails_closed_without_isolation(
    world, monkeypatch
):
    def no_launch(*a, **k):
        pytest.fail("No reviewer process may launch without enforceable isolation")

    monkeypatch.setattr(ops.subprocess, "Popen", no_launch)
    with pytest.raises(core.Blocked, match="REVIEWER_ISOLATION_UNENFORCEABLE"):
        ops.recruit(recruitment())
    receipt = json.loads((world.state / "reviews/lane1/receipt.json").read_text())
    assert receipt["lifecycle"] == "FAILED" and receipt["launched"] is False
    assert (
        receipt["failure"] == "REVIEWER_ISOLATION_UNENFORCEABLE" and receipt["reasons"]
    )
    (blocked,) = [e for e in events(world.state) if e["event"] == "REVIEW_BLOCKED"]
    assert blocked["lifecycle"] == "FAILED" and blocked["role"] == "domain"
    with pytest.raises(core.Blocked, match="already used"):
        ops.recruit(recruitment())


def test_d06_isolation_report_is_explicit_and_negative():
    ok, reasons = ops.reviewer_isolation()
    assert ok is False and len(reasons) >= 3
    assert any("credential" in r for r in reasons)


def test_d02_recruit_requires_live_owner_authority(world):
    world.objects[f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}"] = (
        authority_comment(updated_at="2026-12-05T00:00:00Z")
    )
    with pytest.raises(core.Blocked, match="Authority receipt changed"):
        ops.recruit(recruitment())
    assert not (world.state / "reviews").exists()


class FakeProc:
    instances: list[FakeProc] = []

    def __init__(
        self, cmd, cwd=None, stdout=None, stderr=None, env=None, start_new_session=False
    ):
        self.cmd, self.cwd, self.env = cmd, cwd, env
        self.pid = 4242
        self.code: int | None = FakeProc.exit_code
        self.terminated = False
        FakeProc.instances.append(self)

    exit_code: int | None = 0

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            self.code = -15
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def kill(self):
        self.code = -9


@pytest.mark.parametrize(
    "exit_code,lifecycle", [(0, "COMPLETED"), (3, "FAILED"), (None, "INTERRUPTED")]
)
def test_d06_n10_supervised_lifecycle_outside_state(
    world, monkeypatch, tmp_path, exit_code, lifecycle
):
    """Exercises the launch path under a hypothetical enforcing backend (never the host)."""
    monkeypatch.setattr(ops, "reviewer_isolation", lambda: (True, []))
    monkeypatch.setattr(ops, "REVIEW_ROOT", tmp_path / "sandboxes")
    monkeypatch.setenv("GH_TOKEN", "secret-token")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    FakeProc.instances = []
    FakeProc.exit_code = 0
    monkeypatch.setattr(ops.subprocess, "Popen", FakeProc)
    started = ops.recruit(recruitment())
    assert started["lifecycle"] == "PLANNED" and started["supervisor_pid"] == 4242
    supervisor = FakeProc.instances[0]
    assert supervisor.cmd[-3:] == ["review-supervise", "--id", "lane1"]
    subject = tmp_path / "sandboxes/lane1/subject"
    assert not subject.is_relative_to(world.state)
    assert sorted(p.name for p in subject.iterdir()) == sorted(core.MANIFEST_FILES)
    assert all(not os.access(p, os.W_OK) for p in subject.iterdir())
    FakeProc.exit_code = exit_code
    monkeypatch.setattr(ops.time, "sleep", lambda s: None)
    receipt = ops.review_supervise(
        "lane1", max_seconds=0 if exit_code is None else 60, poll=0
    )
    reviewer = FakeProc.instances[1]
    assert receipt["lifecycle"] == lifecycle
    assert reviewer.terminated is (exit_code is None)
    assert Path(reviewer.cwd) == subject
    assert "GH_TOKEN" not in reviewer.env and "SSH_AUTH_SOCK" not in reviewer.env
    cmd = reviewer.cmd
    assert cmd[cmd.index("--mode") + 1] == "plan" and "--sandbox" in cmd
    assert cmd[cmd.index("--print-timeout") + 1] == "0"
    terminal = [e for e in events(world.state) if e["event"] == "REVIEW_TERMINAL"]
    assert terminal and terminal[-1]["lifecycle"] == lifecycle
    for chmod_back in subject.iterdir():
        chmod_back.chmod(0o600)
    subject.chmod(0o700)


def test_n10_reconcile_marks_dead_supervisor_interrupted(world):
    review = world.state / "reviews/x"
    review.mkdir(parents=True)
    ops.write_json(
        review / "receipt.json",
        {"lifecycle": "RUNNING", "pid": 999999, "supervisor_pid": 999998},
    )
    alive = world.state / "reviews/y"
    alive.mkdir()
    ops.write_json(
        alive / "receipt.json", {"lifecycle": "RUNNING", "supervisor_pid": os.getpid()}
    )
    assert ops.reconcile_reviews() == ["x"]
    assert (
        json.loads((review / "receipt.json").read_text())["lifecycle"] == "INTERRUPTED"
    )
    assert json.loads((alive / "receipt.json").read_text())["lifecycle"] == "RUNNING"


# =========================================================================== D-02
@pytest.mark.parametrize(
    "over,reason",
    [
        (
            {
                "user": {"login": "mallory", "id": 1, "type": "User"},
                "author_association": "NONE",
                "body": "unrelated chatter, no authority granted",
            },
            "not posted by the owner",
        ),
        ({"author_association": "COLLABORATOR"}, "not posted by the owner"),
        ({"updated_at": "2026-12-04T09:00:00Z"}, "changed"),
        ({"body": "Owner appointment. Squash allowed."}, "body differs"),
        (
            {"issue_url": f"https://api.github.com/repos/{core.EPC}/issues/1353"},
            "identity mismatch",
        ),
        ({"id": True}, "identity mismatch"),
    ],
)
def test_d02_authority_must_be_the_genuine_owner_receipt(world, over, reason):
    world.objects[f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}"] = (
        authority_comment(**over)
    )
    with pytest.raises(core.Blocked, match=reason):
        core.authenticate_authority(core.AUTH)


def test_d02_authority_positive_and_other_receipt_refused(world):
    assert (
        core.authenticate_authority(core.AUTH)["body_sha256"] == core.AUTH_BODY_SHA256
    )
    other = (
        "https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-1"
    )
    with pytest.raises(core.Blocked, match="not the pinned owner"):
        core.authenticate_authority(other)


def test_d02_execute_blocks_foreign_authority_before_merge(world):
    world.activate()
    approval = world.approval()
    world.objects[f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}"] = (
        authority_comment(
            user={"login": "mallory", "id": 7, "type": "User"},
            author_association="NONE",
        )
    )
    with pytest.raises(core.Blocked):
        core.execute(world.state, approval)
    assert not merged(world) and not (world.state / "pending.json").exists()


def test_d02_every_write_reauthenticates(world):
    """The shared write gate refuses even after earlier checks passed (edit mid-flight)."""
    world.objects[f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}"] = (
        authority_comment(body="edited")
    )
    with pytest.raises(core.Blocked, match="body differs"):
        core.mutate(
            world.state,
            "probe",
            "gh",
            "issue",
            "comment",
            "1353",
            "-R",
            core.EPC,
            "--body",
            "x",
        )
    assert not world.mutations()


def action(name: str, **over: Any) -> dict[str, Any]:
    value = {
        "schema": ops.ACTION_SCHEMA,
        "action": name,
        "approved": True,
        "owner_authority": core.AUTH,
        "coordinator": "coord-session",
        "issued_at": iso(-1),
        "expires_at": iso(10),
    }
    value.update(over)
    return value


@pytest.mark.parametrize(
    "name", ["train-build", "train-publish", "train-land", "promote", "cleanup"]
)
def test_d02_n07_all_actions_share_live_authority(world, name):
    world.activate()
    world.objects[f"repos/{core.EPC}/issues/comments/{core.AUTH_COMMENT_ID}"] = (
        authority_comment(author_association="NONE")
    )
    fn = {
        "train-build": ops.train_build,
        "train-publish": ops.train_publish,
        "train-land": ops.train_land,
        "promote": ops.promote,
        "cleanup": ops.cleanup,
    }[name]
    with pytest.raises(core.Blocked, match="not posted by the owner"):
        fn(action(name))
    assert not [c for c in world.calls if c[0] == "git"]


def test_n07_train_land_runs_controller_preflight(world):
    world.activate()
    world.git[("git", "remote", "get-url", "origin")] = (
        b"git@github.com:mallory/fork.git\n"
    )
    with pytest.raises(core.Blocked, match="Unexpected origin"):
        ops.train_land(action("train-land"))


def test_n09_preflight_rejects_linked_worktree(world):
    world.git[("git", "rev-parse", "--path-format=absolute", "--git-dir")] = (
        f"{core.ROOT}/.git/worktrees/x\n".encode()
    )
    with pytest.raises(core.Blocked, match="primary worktree"):
        core.controller_preflight()


def test_n06_preflight_requires_git_config_count_and_no_local_hooks(world):
    world.git[("git", "config", "--get", "core.commitGraph")] = b"true\n"
    with pytest.raises(core.Blocked, match="2.31"):
        core.git_preflight()
    world.git[("git", "config", "--get", "core.commitGraph")] = b"false\n"
    world.command_status = lambda *a, **k: (0, b".githooks\n")  # type: ignore[method-assign]
    core.command_status = world.command_status  # restored by monkeypatch at teardown
    with pytest.raises(core.Blocked, match="Repository-local core.hooksPath"):
        core.git_preflight()


# =========================================================================== D-03
def test_d03_activation_positive(world):
    world.activate()
    result = core.local_activation(world.state)
    assert result["subject_manifest_sha256"] == core.manifest_digest(
        core.release_manifest()
    )


def _evidence(world: World, name: str, text: str) -> dict[str, str]:
    path = world.tmp / name
    path.write_text(text)
    return {"path": str(path), "sha256": hashlib.sha256(text.encode()).hexdigest()}


def test_d03_one_non_review_file_cannot_serve_both_lanes(world):
    junk = _evidence(world, "junk.txt", "this file contains no disposition at all\n")
    reviews = [
        {"role": "domain", "session": "x", **junk},
        {"role": "assurance", "session": "y", **junk},
    ]
    world.activate(reviews=reviews)
    with pytest.raises(core.Blocked, match="exactly one 8< record block"):
        core.local_activation(world.state)


def test_d03_same_evidence_path_for_both_lanes(world):
    value = world.activate()
    value["reviews"][1] = dict(value["reviews"][0], role="assurance")
    world.activate(reviews=value["reviews"])
    with pytest.raises(core.Blocked, match="Review role differs|One evidence file"):
        core.local_activation(world.state)


def _mutate_review(world: World, index: int, old: str, new: str) -> None:
    value = world.activate()
    entry = value["reviews"][index]
    text = Path(entry["path"]).read_text().replace(old, new)
    Path(entry["path"]).write_text(text)
    entry["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    world.activate(reviews=value["reviews"])


@pytest.mark.parametrize(
    "index,old,new,reason",
    [
        (
            0,
            "Disposition: ACCEPT",
            "Disposition: CHANGES REQUESTED",
            "withholds acceptance",
        ),
        (
            1,
            "subject_manifest_sha256: ",
            "subject_manifest_sha256: 0",
            "not bound|repeated",
        ),
        (0, "Subject: camp-mqm-local-release", "Subject: other", "another subject"),
        (
            1,
            "Reviewer-Session: session_revasr",
            f"Reviewer-Session: {WRITER_SESSION}",
            "differs from evidence",
        ),
        (
            0,
            "Disposition: ACCEPT\n",
            "Disposition: ACCEPT\nDisposition: ACCEPT\n",
            "repeated",
        ),
    ],
)
def test_d03_evidence_is_parsed_not_transcribed(world, index, old, new, reason):
    _mutate_review(world, index, old, new)
    with pytest.raises(core.Blocked, match=reason):
        core.local_activation(world.state)


def test_d03_reviewer_cannot_be_writer_or_coordinator(world):
    value = world.activate()
    world.activate(writer_sessions=["session_revdom"], reviews=value["reviews"])
    with pytest.raises(core.Blocked, match="also a writer or the coordinator"):
        core.local_activation(world.state)
    world.activate(coordinator="session_revasr", reviews=value["reviews"])
    with pytest.raises(core.Blocked, match="also a writer or the coordinator"):
        core.local_activation(world.state)


def test_d03_reviewer_sessions_must_differ(world):
    _mutate_review(
        world, 1, "Reviewer-Session: session_revasr", "Reviewer-Session: session_revdom"
    )
    value = json.loads((world.state / "activation.json").read_text())
    value["reviews"][1]["session"] = "session_revdom"
    world.activate(reviews=value["reviews"])
    with pytest.raises(core.Blocked, match="independence"):
        core.local_activation(world.state)


def test_d03_local_owner_signature_verifies_without_github(world):
    world.activate()
    before = len(world.calls)
    result = core.local_activation(world.state)
    assert result["owner_activation"]["principal"] == core.OWNER_PRINCIPAL
    assert result["coordinator"] == "coord-session"
    assert not [c for c in world.calls[before:] if c[0] == "gh"]


@pytest.mark.parametrize("field", ["coordinator", "issued_at", "expires_at"])
def test_d03_activation_edit_after_owner_signature_blocks(world, field):
    value = world.activate()
    value[field] = (
        "someone-else"
        if field == "coordinator"
        else iso(1 if field == "expires_at" else -2)
    )
    (world.state / "activation.json").write_text(json.dumps(value))
    with pytest.raises(core.Blocked, match="signature verification failed"):
        core.local_activation(world.state)


def test_d03_local_owner_wrong_digest_blocks(world):
    value = world.activate()
    world.sign_activation(value, digest="0" * 64)
    (world.state / "activation.json").write_text(json.dumps(value))
    with pytest.raises(core.Blocked, match="signature verification failed"):
        core.local_activation(world.state)


def test_d03_local_owner_wrong_principal_blocks(world):
    value = world.activate()
    value["owner_activation_receipt"]["principal"] = "other"
    (world.state / "activation.json").write_text(json.dumps(value))
    with pytest.raises(core.Blocked, match="principal mismatch"):
        core.local_activation(world.state)


def test_d03_local_owner_missing_trust_anchor_blocks(world, monkeypatch):
    world.activate()
    monkeypatch.setattr(
        core,
        "owner_trust_anchor",
        lambda: (_ for _ in ()).throw(
            core.Blocked("Local owner trust anchor not provisioned")
        ),
    )
    with pytest.raises(core.Blocked, match="not provisioned"):
        core.local_activation(world.state)


@pytest.mark.parametrize("issued,expires", [(-10, -1), (-1, 10081), (1, 10)])
def test_d03_activation_window_blocks_even_with_valid_signature(world, issued, expires):
    world.activate(issued_at=iso(issued), expires_at=iso(expires))
    with pytest.raises(core.Blocked, match="expired|lifetime|future"):
        core.local_activation(world.state)


def test_d03_local_trust_anchor_rejects_untrusted_directory(tmp_path, monkeypatch):
    anchor = tmp_path / "allowed_signers"
    anchor.write_text("not a real trust anchor")
    monkeypatch.setattr(core, "OWNER_SIGNERS", anchor)
    with pytest.raises(core.Blocked, match="root-controlled|non-symlink"):
        core.owner_trust_anchor()


def test_d03_action_coordinator_bound_to_local_activation(world):
    world.activate()
    with pytest.raises(core.Blocked, match="differs from activated coordinator"):
        ops.authorize(action("cleanup", coordinator="foreign"), "cleanup")


def test_d03_boolean_owner_approval_is_not_accepted(world):
    value = world.activate()
    value["approved_by_owner"] = True
    (world.state / "activation.json").write_text(json.dumps(value))
    with pytest.raises(core.Blocked, match="Unexpected activation fields"):
        core.local_activation(world.state)


def test_d03_loaded_module_drift_blocks(world, monkeypatch):
    world.activate()
    monkeypatch.setitem(core._LOADED, "camp_mqm_ops.py", "0" * 64)
    with pytest.raises(core.Blocked, match="differs from the loaded bytes"):
        core.local_activation(world.state)


def test_d03_bytecode_shadow_blocks(world, monkeypatch):
    world.activate()
    monkeypatch.setattr(core, "_PYC_SHADOWS", {"camp_mqm.py"})
    with pytest.raises(core.Blocked, match="Bytecode cache"):
        core.local_activation(world.state)


def test_d03_toolchain_drift_blocks(world, monkeypatch):
    world.activate()
    real = core.toolchain()
    drift = json.loads(json.dumps(real))
    drift["gh"]["sha256"] = "0" * 64
    monkeypatch.setattr(core, "toolchain", lambda: drift)
    with pytest.raises(core.Blocked, match="toolchain changed"):
        core.local_activation(world.state)


def test_d03_kpi_block_pin(world, monkeypatch):
    skill = subprocess.run(
        [
            core.GIT,
            "-C",
            str(core.ROOT),
            "--no-optional-locks",
            "show",
            "6528c0b7949ad49e8c6948352e4ce9db5ea1746a:.agents/skills/steward/SKILL.md",
        ],
        capture_output=True,
        check=True,
        env=core.controlled_env(),
    ).stdout
    (world.state / "trains").mkdir()
    shown = {"skill": skill}
    monkeypatch.setattr(
        ops,
        "git_bytes",
        lambda *a: shown["skill"] if a[0] == "show" else pytest.fail(a),
    )
    seen: dict[str, Any] = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, env=kw["env"])
        kw["stdout"].write(b"TRAIN-01 KPI check: OK\n")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(ops.subprocess, "run", fake_run)
    proof = ops.kpi_proof({"base": BASE, "head": HEAD, "branch": "train/2026-12-04-1"})
    assert proof["sha256"] == hashlib.sha256(b"TRAIN-01 KPI check: OK\n").hexdigest()
    gitconfig = Path(seen["env"]["GIT_CONFIG_GLOBAL"])
    assert b"hooksPath = /dev/null" in gitconfig.read_bytes()
    check = REAL_RUN(["/bin/bash", "-n", "-c", seen["argv"][2]], capture_output=True)
    assert check.returncode == 0
    shown["skill"] = skill.replace(
        b'echo "TRAIN-01 KPI check: OK"', b'true; echo "TRAIN-01 KPI check: OK"'
    )
    with pytest.raises(core.Blocked, match="changed since qualification"):
        ops.kpi_proof({"base": BASE, "head": HEAD, "branch": "train/2026-12-04-2"})


# =========================================================================== D-04
def test_d04_success_binds_and_verifies_landed_message(world):
    world.activate()
    assert core.execute(world.state, world.approval()) == LANDED
    (merge,) = [c for c in world.calls if c[:3] == ("gh", "pr", "merge")]
    assert "--rebase" in merge and "--squash" not in merge
    assert not any(
        f in merge for f in ("--subject", "--body", "--body-file", "--merge")
    )
    assert ("git", "cat-file", "commit", LANDED) in world.calls
    verified = [e for e in events(world.state) if e["event"] == "LANDING_VERIFIED"]
    assert verified[0]["message_blob"] == core.git_blob(MESSAGE.encode())


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("blob", "Head message differs"),
        ("author", "Head author differs"),
        ("text", "Merge-boundary text absent"),
        ("subject", "R18"),
        ("api", "GitHub and Git disagree"),
    ],
)
def test_d04_premerge_message_gate(world, mutation, reason):
    world.activate()
    approval = world.approval()
    binding = approval["merge_message"]
    if mutation == "blob":
        binding["head_message_blob"] = "e" * 40
    elif mutation == "author":
        binding["head_author"] = "Other <other@example.com>"
    elif mutation == "text":
        binding["required_texts"] = ["HOLD: Board reliance remains withheld."]
    elif mutation == "subject":
        bad = "Tighten guard\n\nHOLD: lender reliance remains withheld.\n"
        world.git[("git", "cat-file", "commit", HEAD)] = commit_raw(TREE, [BASE], bad)
        binding["head_message_blob"] = core.git_blob(bad.encode())
        world.objects[f"repos/{core.EPC}/pulls/10/commits"][0]["commit"][
            "message"
        ] = bad
        approval["snapshot_sha256"] = core.digest(world.snapshot())
    elif mutation == "api":
        world.objects[f"repos/{core.EPC}/pulls/10/commits"][0]["commit"][
            "message"
        ] = "fix: other"
        approval["snapshot_sha256"] = core.digest(world.snapshot())
    with pytest.raises(core.Blocked, match=reason):
        core.execute(world.state, approval)
    assert not merged(world) and not (world.state / "pending.json").exists()


@pytest.mark.parametrize("mutation", ["message", "author", "date"])
def test_d04_postmerge_message_mismatch_retains_pending(world, mutation):
    world.activate()
    raw = world.git[("git", "cat-file", "commit", LANDED)]
    if mutation == "message":
        raw = raw.replace(b"tighten guard", b"tighten guard (#10)")
    elif mutation == "author":
        raw = raw.replace(AUTHOR.encode(), b"Squasher <s@example.com>")
    else:
        raw = raw.replace(b"1764800000 +0530", b"1764800001 +0530")
    world.git[("git", "cat-file", "commit", LANDED)] = raw
    with pytest.raises(core.Blocked, match="Landed (message|author)"):
        core.execute(world.state, world.approval())
    assert (world.state / "pending.json").exists()
    with pytest.raises(core.Blocked, match="Unresolved merge intent"):
        core.execute(world.state, world.approval())


def test_d04_crlf_message_bytes_are_compared_exactly(world):
    world.activate()
    raw = world.git[("git", "cat-file", "commit", LANDED)]
    world.git[("git", "cat-file", "commit", LANDED)] = raw.replace(
        b"remains withheld.\n", b"remains withheld.\r\n"
    )
    with pytest.raises(core.Blocked, match="Landed message"):
        core.execute(world.state, world.approval())


def test_d04_ambiguous_merge_is_journaled_and_not_retried(world):
    world.activate()

    def boom():
        raise subprocess.TimeoutExpired("gh", 180)

    world.on_merge = boom
    with pytest.raises(subprocess.TimeoutExpired):
        core.execute(world.state, world.approval())
    names = [e["event"] for e in events(world.state)]
    assert "MERGE_INTENT" in names and "WRITE_OUTCOME_AMBIGUOUS" in names
    assert sum(c[:3] == ("gh", "pr", "merge") for c in world.calls) == 1
    assert (world.state / "pending.json").exists()


def test_d04_pause_after_preflight_writes_no_pending(world, monkeypatch):
    world.activate()
    real = core.authenticate_authority
    calls = {"n": 0}

    def pause_on_write_gate(receipt):
        calls["n"] += 1
        if calls["n"] == 2:  # the shared write gate's re-authentication
            (world.state / "PAUSE").touch()
        return real(receipt)

    monkeypatch.setattr(core, "authenticate_authority", pause_on_write_gate)
    world.on_merge = None
    with pytest.raises(core.Blocked, match="pause"):
        core.execute(world.state, world.approval())
    assert not merged(world) and not (world.state / "pending.json").exists()


# =========================================================================== D-05 / N-02
@pytest.mark.parametrize(
    "over,reason",
    [
        ({"expires_at": "9999-12-31T23:59:59+00:00"}, "lifetime exceeds"),
        ({"issued_at": iso(-120), "expires_at": iso(10)}, "lifetime exceeds"),
        ({"issued_at": iso(30), "expires_at": iso(40)}, "future"),
        ({"expires_at": 123}, "must be a string"),
        ({"expires_at": "tomorrow"}, "ISO-8601"),
        ({"issued_at": "2026-12-04T10:00:00"}, "timezone"),
        ({"pr": True}, "positive integer"),
        ({"pr": "10"}, "positive integer"),
    ],
)
def test_d05_n02_bounded_and_typed_approval(world, over, reason):
    approval = world.approval(**over)
    with pytest.raises(core.Blocked, match=reason):
        core.approval_valid(approval, world.snapshot())


def test_n02_type_errors_are_fail_closed():
    assert TypeError in core.FAIL_CLOSED


def test_d05_snapshot_covers_reviews_threads_and_labels(world):
    snap = world.snapshot()
    assert {"reviews", "review_comments", "labels"} <= set(snap)
    reads = {c[4] for c in world.calls if c[:2] == ("gh", "api")}
    assert {
        f"repos/{core.EPC}/pulls/10/reviews",
        f"repos/{core.EPC}/pulls/10/comments",
    } <= reads


@pytest.mark.parametrize("surface", ["thread", "review", "label"])
def test_d05_post_approval_veto_invalidates(world, surface):
    world.activate()
    approval = world.approval()
    if surface == "thread":
        world.objects[f"repos/{core.EPC}/pulls/10/comments"] = [
            {"id": 5, "body": "HOLD: veto"}
        ]
        world.pr["review_comments"] = 1
    elif surface == "review":
        world.objects[f"repos/{core.EPC}/pulls/10/reviews"] = [
            {
                "id": 6,
                "state": "CHANGES_REQUESTED",
                "user": {"login": "arunakulat"},
                "body": "veto",
            }
        ]
    else:
        world.pr["labels"] = [{"name": "HOLD"}]
    with pytest.raises(core.Blocked):
        core.execute(world.state, approval)
    assert not merged(world)


@pytest.mark.parametrize(
    "snap_over,reason",
    [
        ({"labels": ["do-not-merge"]}, "label"),
        ({"title": "DO NOT MERGE | fix: x"}, "Title"),
        (
            {
                "reviews": [
                    {"state": "APPROVED", "user": {"login": "a"}},
                    {"state": "CHANGES_REQUESTED", "user": {"login": "b"}},
                ]
            },
            "requests changes",
        ),
    ],
)
def test_d05_adverse_gate(world, snap_over, reason):
    snap = dict(world.snapshot(), **snap_over)
    with pytest.raises(core.Blocked, match=reason):
        core.adverse_gate(snap)


def test_d05_adverse_gate_superseded_request_clears_only_by_same_reviewer(world):
    snap = dict(
        world.snapshot(),
        reviews=[
            {"state": "CHANGES_REQUESTED", "user": {"login": "b"}},
            {"state": "APPROVED", "user": {"login": "b"}},
        ],
    )
    core.adverse_gate(snap)


def test_d05_incomplete_pagination_blocks(world):
    world.pr["comments"] = 3
    with pytest.raises(core.Blocked, match="Incomplete PR conversation"):
        world.snapshot()


# =========================================================================== N-01
def test_n01_records_bind_exact_base_tree_and_manifest(world):
    records = core.verified_records(world.snapshot(), TREE, {"": world.manifest})
    assert {r["role"] for r in records} == {"domain", "assurance"}


@pytest.mark.parametrize(
    "kwargs,reason",
    [
        ({"manifest": "0" * 64}, "manifest digest"),
        ({"base": "e" * 40}, "base not bound"),
        ({"tree": "e" * 40}, "tree not bound"),
        ({"extra": "base_sha: " + "a" * 40 + "\n"}, "repeated"),
    ],
)
def test_n01_record_field_negatives(world, kwargs, reason):
    params = {"manifest": world.manifest, **kwargs}
    world.comments[1] = record_comment(
        world.tmp / "records", "assurance", "session_asr", cid=2, **params
    )
    with pytest.raises(core.Blocked, match=reason):
        core.verified_records(world.snapshot(), TREE, {"": world.manifest})


def test_n01_negated_base_mention_blocks(world):
    world.comments[0] = record_comment(
        world.tmp / "records",
        "domain",
        "session_dom",
        cid=1,
        manifest=world.manifest,
        base="f" * 40,
        extra=f"NOT reviewed against {BASE}\n",
    )
    with pytest.raises(core.Blocked, match="base not bound"):
        core.verified_records(world.snapshot(), TREE, {"": world.manifest})


def test_n01_execute_rejects_manifest_that_differs_from_head(world):
    world.activate()
    with pytest.raises(core.Blocked, match="Approved manifest differs"):
        core.execute(world.state, world.approval(subject_manifest_sha256="0" * 64))
    assert not merged(world)


def test_independence_coordinator_cannot_review(world):
    world.activate()
    with pytest.raises(
        core.Blocked,
        match="Coordinator cannot supply|differs from activated coordinator",
    ):
        core.execute(world.state, world.approval(coordinator="session_dom"))
    assert not merged(world)


# =========================================================================== D-07
class StopLoop(BaseException):
    pass


def run_daemon(
    world: World, monkeypatch, iterations: int = 2, inventory=None
) -> list[dict[str, Any]]:
    monkeypatch.setattr(core, "local_activation", lambda st: {"activation_sha256": "x"})
    monkeypatch.setattr(core, "inventory", inventory or (lambda repo: {"open": 0}))
    count = {"n": 0}

    def fake_sleep(_):
        count["n"] += 1
        if count["n"] >= iterations:
            raise StopLoop

    monkeypatch.setattr(ops.time, "sleep", fake_sleep)
    with pytest.raises(StopLoop):
        ops.daemon(15, True)
    return events(world.state)


def test_d07_malformed_packet_quarantined_once_and_queue_continues(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    raw = b"{not json \xff\r\n"
    (inbox / "a.json").write_bytes(raw)
    (inbox / "b.json").write_text(json.dumps({"action": "unknown"}))
    log = run_daemon(world, monkeypatch, iterations=3)
    blocked = world.state / "blocked"
    assert (blocked / "a.json").read_bytes() == raw
    record = json.loads((blocked / "a.json.record.json").read_text())
    assert (
        record["raw_sha256"] == hashlib.sha256(raw).hexdigest()
        and "not valid JSON" in record["error"]
    )
    assert (blocked / "b.json.record.json").exists()
    assert not list(inbox.iterdir()) and not list((world.state / "claimed").iterdir())
    assert [e["name"] for e in log if e["event"] == "ACTION_QUARANTINED"] == ["a.json"]
    assert not [e for e in log if e["event"] == "DAEMON_BLOCKED"]


@pytest.mark.parametrize(
    "raw",
    [
        b'{"action":"unknown","value":NaN}',
        b'{"action":"unknown","value":Infinity}',
        b'{"action":"unknown","value":-Infinity}',
        b'{"action":"unknown","value":1e999}',
        b'{"action":"unknown","action":"merge"}',
        b'{"action":"unknown","nested":{"x":1,"x":2}}',
        b'{"action":"unknown","nested":' + b"[" * 2000 + b"0" + b"]" * 2000 + b"}",
    ],
)
def test_strict_json_quarantine_and_queue_continuation(world, monkeypatch, raw):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_bytes(raw)
    (inbox / "b.json").write_text(json.dumps({"action": "unknown"}))
    log = run_daemon(world, monkeypatch, iterations=3)
    blocked = world.state / "blocked"
    assert (blocked / "a.json").read_bytes() == raw
    record = json.loads((blocked / "a.json.record.json").read_text())
    assert record["raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert "not valid JSON" in record["error"]
    assert (blocked / "b.json.record.json").exists()
    assert not list(inbox.iterdir())
    assert not list((world.state / "claimed").iterdir())
    assert [e["name"] for e in log if e["event"] == "ACTION_QUARANTINED"] == ["a.json"]
    assert not [e for e in log if e["event"] == "DAEMON_BLOCKED"]
    assert not [
        e for e in log if e["event"] == "ACTION_DISPATCHED" and e["name"] == "a.json"
    ]


@pytest.mark.parametrize(
    "raw",
    [b'{"a":NaN}', b'{"a":1e999}', b'{"a":1,"a":2}', b'{"a":{"b":1,"b":2}}'],
)
def test_strict_local_receipt_parser_rejects_ambiguous_json(world, raw):
    path = world.tmp / "ambiguous-receipt.json"
    path.write_bytes(raw)
    with pytest.raises(core.Blocked, match="not valid JSON"):
        core.read_json_file(path)


def test_strict_json_preserves_ordinary_packet():
    raw = b'{"action":"unknown","values":[null,true,1,-2,1.5],"nested":{"x":"y"}}'
    value, error = ops.parse_packet(raw)
    assert not error and value == json.loads(raw)


def test_d07_non_object_and_oversized_packets_quarantined(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_text("[1, 2]")
    (inbox / "b.json").write_bytes(b" " * (ops.MAX_PACKET_BYTES + 1))
    run_daemon(world, monkeypatch, iterations=3)
    assert (
        "JSON object"
        in json.loads((world.state / "blocked/a.json.record.json").read_text())["error"]
    )
    assert (
        "oversized"
        in json.loads((world.state / "blocked/b.json.record.json").read_text())["error"]
    )
    assert (world.state / "blocked/b.json").stat().st_size == ops.MAX_PACKET_BYTES + 1


def test_d07_replay_by_name_never_overwrites(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "c.json").write_text(json.dumps({"action": "cleanup", "n": 1}))
    run_daemon(world, monkeypatch, iterations=1)
    (inbox / "c.json").write_text(json.dumps({"action": "cleanup", "n": 2}))
    run_daemon(world, monkeypatch, iterations=1)
    stored = sorted(
        p.name
        for p in (world.state / "blocked").iterdir()
        if not p.name.endswith((".record.json", ".verified.json"))
    )
    assert len(stored) == 2 and "c.json" in stored
    bodies = {
        json.loads((world.state / "blocked" / s).read_text())["n"] for s in stored
    }
    assert bodies == {1, 2}


def test_d07_symlink_packet_quarantined_without_touching_target(
    world, monkeypatch, tmp_path
):
    inbox = world.state / "inbox"
    inbox.mkdir()
    target = tmp_path / "target.json"
    target.write_text("{}")
    (inbox / "s.json").symlink_to(target)
    run_daemon(world, monkeypatch, iterations=1)
    assert (world.state / "blocked/s.json").is_symlink() and target.read_text() == "{}"
    assert (
        "symlink"
        in json.loads((world.state / "blocked/s.json.record.json").read_text())["error"]
    )


def test_d07_dispatched_interruption_halts_without_retry(world, monkeypatch):
    claimed = world.state / "claimed"
    claimed.mkdir()
    (claimed / "20261204T000000Z-abcd--m.json.raw").write_text(
        json.dumps({"action": "merge"})
    )
    (claimed / "20261204T000000Z-abcd.dispatched").write_text("{}")
    (world.state / "inbox").mkdir()
    (world.state / "inbox/next.json").write_text(json.dumps({"action": "unknown"}))
    log = run_daemon(world, monkeypatch, iterations=2)
    reasons = [e["reason"] for e in log if e["event"] == "DAEMON_BLOCKED"]
    assert reasons and all("explicit reconciliation" in r for r in reasons)
    assert (world.state / "inbox/next.json").exists()


def test_d07_raw_only_claim_is_not_proof_of_no_dispatch(world, monkeypatch):
    claimed = world.state / "claimed"
    claimed.mkdir()
    raw = claimed / "20261204T000000Z-abcd--m.json.raw"
    raw.write_text(json.dumps({"action": "merge"}))
    before = raw.read_bytes()
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not execute"))
    with pytest.raises(core.Blocked, match="Residual claimed artifacts"):
        ops.consume_one()
    assert raw.read_bytes() == before
    assert not list((world.state / "blocked").iterdir())


def test_d07_control_wellformed_unauthorised_packet_blocked_once(world, monkeypatch):
    (world.state / "inbox").mkdir()
    (world.state / "inbox" / "c.json").write_text(json.dumps({"action": "cleanup"}))
    run_daemon(world, monkeypatch)
    assert (world.state / "blocked" / "c.json").exists()
    assert not list((world.state / "inbox").iterdir())


@pytest.mark.parametrize("dispatched", [False, True])
def test_d07_crash_after_record_before_move_records_exactly_once(
    world, monkeypatch, dispatched
):
    for d in ("claimed", "blocked", "inbox"):
        (world.state / d).mkdir()
    cid = "20261204T000000Z-beef"
    raw = world.state / "claimed" / f"{cid}--q.json.raw"
    raw.write_bytes(b"{bad")
    ops.write_json(
        world.state / "blocked/q.json.record.json",
        {
            "cid": cid,
            "stored": "q.json",
            "outcome": "blocked",
            "error": "x",
            "name": "q.json",
            "effect_disposition": "NOT_DISPATCHED",
            "raw_sha256": hashlib.sha256(b"{bad").hexdigest(),
        },
    )
    if dispatched:
        (world.state / f"claimed/{cid}.dispatched").write_text("{}")
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not execute"))
    log = run_daemon(world, monkeypatch, iterations=1)
    assert raw.read_bytes() == b"{bad"
    if dispatched:
        assert (world.state / f"claimed/{cid}.dispatched").exists()
    assert not (world.state / "blocked/q.json").exists()
    assert sorted(p.name for p in (world.state / "blocked").iterdir()) == [
        "q.json.record.json"
    ]
    assert any(e["event"] == "DAEMON_BLOCKED" for e in log)


# =========================================================================== D-06 / N-08
def test_d06_daemon_monitors_outside_controller_lock(world, monkeypatch):
    held = []

    def inventory(repo):
        with core.lock(world.state):
            held.append(repo)
        return {"open": 0}

    run_daemon(world, monkeypatch, iterations=1, inventory=inventory)
    assert held == [core.EPC, core.RAG]


def test_n08_monitor_cli_does_not_hold_controller_lock(world, monkeypatch, tmp_path):
    state = tmp_path / "monstate"
    seen = []

    def inventory(repo):
        with core.lock(state):
            seen.append(repo)
        return {"repo": repo}

    monkeypatch.setattr(core, "inventory", inventory)
    monkeypatch.setattr(
        sys, "argv", ["camp_mqm", "--state", str(state), "monitor", "--once"]
    )
    assert core.main() == 0
    assert seen == [core.EPC, core.RAG]
    with core.lock(state, "monitor.lock"):
        monkeypatch.setattr(
            sys, "argv", ["camp_mqm", "--state", str(state), "monitor", "--once"]
        )
        assert core.main() == 2  # a second monitor is excluded by its own lock


# =========================================================================== N-03
def cleanup_world(world: World) -> dict[str, Any]:
    world.activate()
    world.objects[f"repos/{core.EPC}/pulls/5"] = {
        "merged": True,
        "merged_at": "t",
        "merge_commit_sha": LANDED,
        "body": "Work item: #77\n",
        "head": {"sha": HEAD, "ref": "fix/x", "repo": {"full_name": core.EPC}},
        "base": {"ref": "main"},
    }
    world.objects[f"repos/{core.EPC}/pulls?state=open&base=fix%2Fx"] = []
    world.objects[f"repos/{core.EPC}/pulls?state=open&head=arunakulat%3Afix%2Fx"] = []
    world.git[("git", "remote", "get-url", "--push", "--all", "origin")] = (
        f"git@github.com:{core.EPC}.git\n".encode()
    )
    world.git.update(
        {
            ("git", "check-ref-format", "--branch", "fix/x"): b"fix/x\n",
            ("git", "merge-base", "--is-ancestor", LANDED, "origin/main"): b"",
            ("git", "for-each-ref", "--format=%(objectname)", "refs/heads/fix/x"): b"",
            (
                "git",
                "ls-remote",
                "origin",
                "refs/heads/fix/x",
            ): f"{HEAD}\trefs/heads/fix/x\n".encode(),
            (
                "git",
                "push",
                "origin",
                "--delete",
                f"--force-with-lease=refs/heads/fix/x:{HEAD}",
                "fix/x",
            ): b"",
            ("git", "worktree", "prune"): b"",
            ("git", "fetch", "--prune", "origin"): b"",
        }
    )
    return action(
        "cleanup",
        pr=5,
        head=HEAD,
        landed=LANDED,
        landing_verified=True,
        archive_verified=True,
        focused_issue=77,
        focused_issue_complete=True,
    )


def test_n03_cleanup_is_idempotent_and_prunes(world):
    packet = cleanup_world(world)
    first = ops.cleanup(packet)
    calls_after_first = list(world.calls)
    second = ops.cleanup(packet)
    assert first == second and first["remote_branch"] == "retired"
    later = world.calls[len(calls_after_first) :]
    assert not [
        c for c in later if c[:2] in {("gh", "issue"), ("gh", "pr")} or "push" in c
    ]
    tracker = [c for c in world.calls if c[:4] == ("gh", "issue", "comment", "1353")]
    assert len(tracker) == 1
    assert ("git", "worktree", "prune") in world.calls and (
        "git",
        "fetch",
        "--prune",
        "origin",
    ) in world.calls
    names = [e["event"] for e in events(world.state)]
    assert names.index("WRITE_INTENT") < names.index("WRITE_DONE")


def test_n03_ambiguous_cleanup_step_blocks_replay(world):
    packet = cleanup_world(world)
    world.git[
        (
            "git",
            "push",
            "origin",
            "--delete",
            f"--force-with-lease=refs/heads/fix/x:{HEAD}",
            "fix/x",
        )
    ] = lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 180))
    with pytest.raises(subprocess.TimeoutExpired):
        ops.cleanup(packet)
    with pytest.raises(core.Blocked, match="ambiguous"):
        ops.cleanup(packet)
    assert not [c for c in world.calls if c[:4] == ("gh", "issue", "comment", "1353")]


# =========================================================================== N-04
def test_n04_intake_body_has_canonical_fields():
    body = ops.intake_body(
        issue=50,
        base=BASE,
        sweep="#11 car, #12 car, #13 unrelated",
        risk="R2",
        cars="#11 x, #12 y",
        kpi="f" * 64,
    )
    ops.intake_body_ok(body, 50, [11, 12, 13])
    with pytest.raises(core.Blocked, match="omits"):
        ops.intake_body_ok(body, 50, [11, 12, 13, 14])
    with pytest.raises(core.Blocked, match="Silent receipt"):
        ops.intake_body_ok(body.replace("| pass |", "| |"), 50, [11, 12, 13])


def train_comment_fixture(world, issue, cid, body, **over):
    created = iso(-20)
    value = {
        "id": cid,
        "issue_url": f"https://api.github.com/repos/{core.EPC}/issues/{issue}",
        "html_url": f"https://github.com/{core.EPC}/issues/{issue}#issuecomment-{cid}",
        "author_association": "OWNER",
        "user": {"type": "User", "login": "train-coordinator", "id": 42},
        "created_at": created,
        "updated_at": created,
        "body": body,
    }
    value.update(over)
    world.objects[f"repos/{core.EPC}/issues/comments/{cid}"] = value
    return value


def train_tracker_fixture(world):
    world.objects[f"repos/{core.EPC}/issues/50"] = {
        "state": "open",
        "number": 50,
        "created_at": iso(-30),
    }
    train_comment_fixture(world, 1353, 555, "Train issue #50")
    return {
        "tracker_record": f"https://github.com/{core.EPC}/issues/1353#issuecomment-555"
    }


def test_n04_publish_pushes_before_pr_and_tracker(world, monkeypatch):
    world.activate()
    manifest = {
        "branch": "train/2026-12-04-1",
        "issue": 50,
        "base": BASE,
        "head": HEAD,
        "path": str(world.state / "trains" / "2026-12-04-1"),
        "cars": [
            {"pr": 11, "head": "1" * 40, "risk": "R2"},
            {"pr": 12, "head": "2" * 40, "risk": "R2"},
        ],
    }
    train_path = Path(manifest["path"])
    train_path.mkdir(parents=True)
    monkeypatch.setattr(ops, "train_manifest", lambda p: manifest)
    monkeypatch.setattr(ops, "verify_train", lambda m: None)
    monkeypatch.setattr(core, "controller_preflight", lambda: BASE)
    monkeypatch.setattr(
        ops,
        "kpi_proof",
        lambda m: {"sha256": "f" * 64, "path": "x", "base": BASE, "head": HEAD},
    )
    monkeypatch.setattr(
        core, "inventory", lambda repo: {"queue": [{"number": 11}, {"number": 12}]}
    )
    pushed = {"done": False}

    def ls_remote():
        return (
            f"{HEAD}\trefs/heads/train/2026-12-04-1\n".encode()
            if pushed["done"]
            else b""
        )

    def push():
        pushed["done"] = True
        return b""

    world.git.update(
        {
            ("git", "-C", str(train_path), "rev-parse", "HEAD"): f"{HEAD}\n".encode(),
            (
                "git",
                "-C",
                str(train_path),
                "rev-parse",
                "--show-toplevel",
            ): f"{train_path}\n".encode(),
            (
                "git",
                "-C",
                str(train_path),
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            ): f"{core.ROOT}/.git\n".encode(),
            (
                "git",
                "-C",
                str(train_path),
                "branch",
                "--show-current",
            ): b"train/2026-12-04-1\n",
            (
                "git",
                "-C",
                str(train_path),
                "remote",
                "get-url",
                "--all",
                "origin",
            ): f"git@github.com:{core.EPC}.git\n".encode(),
            (
                "git",
                "-C",
                str(train_path),
                "remote",
                "get-url",
                "--push",
                "--all",
                "origin",
            ): f"git@github.com:{core.EPC}.git\n".encode(),
            ("git", "-C", str(train_path), "status", "--porcelain"): b"",
            ("git", "ls-remote", "origin", "refs/heads/train/2026-12-04-1"): ls_remote,
            (
                "git",
                "-C",
                str(train_path),
                "push",
                "origin",
                f"{HEAD}:refs/heads/train/2026-12-04-1",
            ): push,
        }
    )
    tracker = train_tracker_fixture(world)
    manifest["intake"] = ops.train_intake(tracker, 50, iso(-5))
    packet = action(
        "train-publish",
        branch=manifest["branch"],
        head=HEAD,
        base=BASE,
        import_isolation_verified=True,
        merge_boundary_verified=True,
        coordinator_not_car_writer=True,
        open_pr_sweep="#11 car; #12 car",
        tracker_record=f"https://github.com/{core.EPC}/issues/1353#issuecomment-555",
    )
    ops.train_publish(packet)
    order = [
        c[:3]
        for c in world.calls
        if c[:3] in {("gh", "pr", "create"), ("gh", "issue", "comment")} or "push" in c
    ]
    assert [o for o in order] == [
        ("git", "-C", str(train_path)),
        ("gh", "pr", "create"),
        ("gh", "issue", "comment"),
    ]
    create = next(c for c in world.calls if c[:3] == ("gh", "pr", "create"))
    assert "--draft" not in create
    ops.intake_body_ok(create[create.index("--body") + 1], 50, [11, 12])


# =========================================================================== N-06 (real bytes)
def test_n06_command_preserves_crlf():
    assert core.command("printf", "a\\r\\nb\\n") == "a\r\nb\n"


def test_n06_controlled_env_suppresses_hooks_and_overrides(monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("GIT_SSH_COMMAND", "evil")
    monkeypatch.setenv("GH_HOST", "evil.example")
    env = core.controlled_env()
    assert (
        "GIT_DIR" not in env and "GIT_SSH_COMMAND" not in env and "GH_HOST" not in env
    )
    pairs = {
        env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(int(env["GIT_CONFIG_COUNT"]))
    }
    assert (
        pairs["core.hooksPath"] == "/dev/null" and pairs["core.commitGraph"] == "false"
    )


# =========================================================================== real-Git train (N-05, N-06, D-03 hooks)
def sh(cwd: Path, *args: str, stdin: bytes | None = None) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_AUTHOR_NAME="Setup",
        GIT_AUTHOR_EMAIL="setup@example.com",
        GIT_COMMITTER_NAME="Setup",
        GIT_COMMITTER_EMAIL="setup@example.com",
    )
    return subprocess.run(
        [core.GIT, *args],
        cwd=cwd,
        env=env,
        input=stdin,
        capture_output=True,
        check=True,
    ).stdout


@pytest.fixture
def real_repo(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    root = tmp_path / "root"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    sh(tmp_path, "init", "-q", "-b", "main", str(root))
    sh(root, "config", "user.name", "Controller")
    sh(root, "config", "user.email", "controller@example.com")
    (root / "base.txt").write_bytes(b"base\n")
    sh(root, "add", "base.txt")
    sh(root, "commit", "-q", "-m", "chore: base")
    sh(root, "remote", "add", "origin", str(origin))
    sh(root, "push", "-q", "origin", "main")
    base = sh(root, "rev-parse", "HEAD").decode().strip()
    heads = {}
    for pr, name, data in (
        (11, "crlf.txt", b"line one\r\nline two\r\n"),
        (12, "bin.dat", b"\x00\xff\x10binary"),
    ):
        sh(root, "checkout", "-q", "-b", f"car{pr}", base)
        (root / name).write_bytes(data)
        sh(root, "add", name)
        sh(root, "commit", "-q", "-m", f"feat: car {pr}")
        heads[pr] = sh(root, "rev-parse", "HEAD").decode().strip()
        sh(root, "push", "-q", "origin", f"HEAD:refs/pull/{pr}/head")
    sh(root, "checkout", "-q", "main")
    for pr in heads:
        sh(root, "branch", "-q", "-D", f"car{pr}")
    marker = tmp_path / "HOOK_RAN"
    for hook in (
        "pre-commit",
        "commit-msg",
        "post-checkout",
        "post-commit",
        "pre-push",
    ):
        path = root / ".git/hooks" / hook
        path.write_text(f"#!/bin/sh\necho {hook} >> '{marker}'\nexit 1\n")
        path.chmod(0o755)
    monkeypatch.setattr(core, "ROOT", root.resolve())
    monkeypatch.setattr(ops, "ROOT", root.resolve())
    monkeypatch.setattr(core, "ORIGINS", frozenset({str(origin)}))
    return {
        "root": root,
        "origin": origin,
        "base": base,
        "heads": heads,
        "marker": marker,
    }


def test_real_git_train_build_is_byte_exact_and_hook_free(
    tmp_path, monkeypatch, real_repo
):
    world = World(tmp_path / "w")
    world.install_owner_test_key(monkeypatch)
    world.install_simulated_execution(monkeypatch)
    real_bytes, real_status = core.command_bytes, core.command_status

    def seam(*args, **kw):
        return (
            world.command_bytes(*args, **kw)
            if args[0] == "gh"
            else real_bytes(*args, **kw)
        )

    monkeypatch.setattr(core, "command_bytes", seam)
    monkeypatch.setattr(core, "command_status", real_status)
    monkeypatch.setattr(ops, "STATE", world.state)
    world.activate()
    base, heads, root = real_repo["base"], real_repo["heads"], real_repo["root"]
    author = "Dev Person <42+dev@users.noreply.github.com>"
    world.objects["users/dev"] = {
        "login": "dev",
        "id": 42,
        "name": "Dev Person",
        "email": None,
    }
    records, cars = [], []
    for pr, path in ((11, "crlf.txt"), (12, "bin.dat")):
        head = heads[pr]
        tree = sh(root, "rev-parse", f"{head}^{{tree}}").decode().strip()
        manifest = core.subject_manifest(head, [path])
        rec_dir = tmp_path / f"rec{pr}"
        rec_dir.mkdir()
        comments = [
            record_comment(
                rec_dir,
                "domain",
                f"session_d{pr}",
                pr=pr,
                head=head,
                base=base,
                tree=tree,
                manifest=manifest,
                cid=pr * 10 + 1,
            ),
            record_comment(
                rec_dir,
                "assurance",
                f"session_a{pr}",
                pr=pr,
                head=head,
                base=base,
                tree=tree,
                manifest=manifest,
                cid=pr * 10 + 2,
            ),
        ]
        message = f"feat: car {pr} lands (#{pr})\n\nHOLD: no lender reliance.\n"
        pr_obj = {
            "number": pr,
            "head": {"sha": head, "ref": f"car{pr}", "repo": {"full_name": core.EPC}},
            "base": {"sha": base, "ref": "main"},
            "state": "open",
            "draft": True,
            "body": "Risk class: R2\nKPI impact: none\n",
            "user": {"login": "dev"},
            "title": f"feat: car {pr}",
            "labels": [],
            "comments": 2,
            "commits": 1,
            "review_comments": 0,
            "changed_files": 1,
        }
        world.objects.update(
            {
                f"repos/{core.EPC}/pulls/{pr}": pr_obj,
                f"repos/{core.EPC}/issues/{pr}/comments": comments,
                f"repos/{core.EPC}/pulls/{pr}/commits": [
                    {
                        "sha": head,
                        "parents": [{"sha": base}],
                        "commit": {"message": f"feat: car {pr}"},
                    }
                ],
                f"repos/{core.EPC}/pulls/{pr}/reviews": [],
                f"repos/{core.EPC}/pulls/{pr}/comments": [],
                f"repos/{core.EPC}/pulls/{pr}/files": [{"filename": path}],
            }
        )
        snap = core.snapshot(pr)
        msg_blob = core.git_blob(message.encode())
        author_blob = core.git_blob(author.encode() + b"\n")
        records.append(f"{pr}:{head}:{msg_blob}:{author_blob}")
        cars.append(
            {
                "pr": pr,
                "head": head,
                "snapshot_sha256": core.digest(snap),
                "message": message,
                "author": author,
            }
        )
    tracker = train_tracker_fixture(world)
    train_comment_fixture(
        world, 50, 777, "Cars recorded.\nTRAIN_CARS: " + " ".join(records) + "\n"
    )
    packet = action(
        "train-build",
        base=base,
        cars=cars,
        issue=50,
        train_record=777,
        **tracker,
        branch="train/2026-12-04-1",
        import_isolation_verified=True,
    )

    bad = json.loads(json.dumps(packet))
    bad["cars"][0]["message"] = cars[0]["message"].replace("HOLD", "Hold")
    with pytest.raises(core.Blocked, match="recorded blob"):
        ops.train_build(bad)
    assert not (world.state / "trains/2026-12-04-1").exists()

    result = ops.train_build(packet)
    assert not real_repo["marker"].exists(), real_repo["marker"].read_text()
    for car in result["cars"]:
        obj = core.commit_object(car["train_commit"])
        assert (
            obj["message_bytes"] == car["message"].encode() and obj["author"] == author
        )
    crlf = sh(root, "show", f"{result['cars'][0]['train_commit']}:crlf.txt")
    assert crlf == b"line one\r\nline two\r\n"
    assert sh(root, "show", f"{result['head']}:bin.dat") == b"\x00\xff\x10binary"
    ops.verify_train(result)

    swapped = json.loads(json.dumps(result))
    swapped["cars"][0]["record"], swapped["cars"][1]["record"] = (
        result["cars"][1]["record"],
        result["cars"][0]["record"],
    )
    with pytest.raises(core.Blocked):
        ops.verify_train(swapped)

    # Control: the hostile hooks are armed, so their silence above is meaningful.
    armed = subprocess.run(
        [core.GIT, "commit", "--allow-empty", "-q", "-m", "chore: probe"],
        cwd=root,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert armed.returncode != 0 and "pre-commit" in real_repo["marker"].read_text()


def test_write_revalidates_expired_packet_before_intent(world):
    world.activate()
    p = action("cleanup", issued_at=iso(-10), expires_at=iso(-1))
    before = []
    with pytest.raises(core.Blocked, match="Approval expired"):
        core.mutate(
            world.state,
            "probe",
            "gh",
            "issue",
            "close",
            "5",
            on_intent=lambda: before.append("intent"),
            packets=(p,),
        )
    assert before == [] and not world.mutations()


def test_write_revalidates_activation_removed_midflight(world):
    world.activate()
    p = action("cleanup")
    ops.authorize(p, "cleanup")
    (world.state / "activation.json").unlink()
    with pytest.raises(core.Blocked, match="activation missing"):
        core.mutate(world.state, "probe", "gh", "issue", "close", "5", packets=(p,))
    assert not world.mutations()


def test_write_refuses_missing_packet(world):
    world.activate()
    with pytest.raises(core.Blocked, match="explicit approval"):
        core.mutate(world.state, "probe", "gh", "issue", "close", "5")
    assert not world.mutations()


def test_write_rejects_second_expired_approval(world):
    world.activate()
    with pytest.raises(core.Blocked, match="Approval expired"):
        core.mutate(
            world.state,
            "probe",
            "gh",
            "issue",
            "close",
            "5",
            packets=(
                action("cleanup"),
                action("cleanup", issued_at=iso(-10), expires_at=iso(-1)),
            ),
        )
    assert not world.mutations()


def test_message_boundary_cannot_be_empty(world):
    p = world.approval()
    p["merge_message"]["required_texts"] = []
    with pytest.raises(core.Blocked, match="Merge-boundary texts"):
        core.approval_valid(p, world.snapshot())


@pytest.mark.parametrize("dependency", ["base=fix%2Fx", "head=arunakulat%3Afix%2Fx"])
def test_cleanup_preserves_open_pr_dependency(world, dependency):
    p = cleanup_world(world)
    world.objects[f"repos/{core.EPC}/pulls?state=open&{dependency}"] = [{"number": 777}]
    with pytest.raises(core.Blocked, match="Open PR depends"):
        ops.cleanup(p)
    assert not [c for c in world.calls if "push" in c]


def test_cleanup_rejects_foreign_pushurl(world):
    p = cleanup_world(world)
    world.git[("git", "remote", "get-url", "--push", "--all", "origin")] = (
        b"git@github.com:foreign/other.git\n"
    )
    with pytest.raises(core.Blocked, match="Unexpected cleanup push"):
        ops.cleanup(p)
    assert not [c for c in world.calls if "push" in c]


def test_cleanup_rejects_protected_main_branch(world):
    p = cleanup_world(world)
    world.objects[f"repos/{core.EPC}/pulls/5"]["head"]["ref"] = "main"
    with pytest.raises(core.Blocked, match="Protected or unrelated"):
        ops.cleanup(p)


def test_train_owned_path_rejects_forged_destination(world):
    manifest = {"branch": "train/2026-12-04-1", "path": str(world.tmp)}
    with pytest.raises(core.Blocked, match="dedicated controller worktree"):
        ops.train_owned_path(manifest)


def test_train_owned_path_rejects_foreign_remote(world):
    branch = "train/2026-12-04-1"
    path = world.state / "trains" / "2026-12-04-1"
    path.mkdir(parents=True)
    prefix = ("git", "-C", str(path))
    world.git[prefix + ("rev-parse", "--show-toplevel")] = f"{path}\n".encode()
    world.git[prefix + ("rev-parse", "--path-format=absolute", "--git-common-dir")] = (
        f"{core.ROOT}/.git\n".encode()
    )
    world.git[prefix + ("branch", "--show-current")] = f"{branch}\n".encode()
    world.git[prefix + ("remote", "get-url", "--all", "origin")] = (
        f"git@github.com:{core.EPC}.git\n".encode()
    )
    world.git[prefix + ("remote", "get-url", "--push", "--all", "origin")] = (
        b"git@github.com:foreign/fork.git\n"
    )
    with pytest.raises(core.Blocked, match="Unexpected train origin"):
        ops.train_owned_path({"branch": branch, "path": str(path)})


@pytest.mark.parametrize(
    "over",
    [
        {"author_association": "NONE"},
        {"user": {"type": "Bot", "login": "bot[bot]", "id": 42}},
        {"user": {"type": "User", "login": "fake", "id": True}},
        {"id": 556},
        {"html_url": "https://example.org/"},
        {"updated_at": "2026-12-04T00:00:00Z"},
        {"body": "Unrelated #51"},
    ],
)
def test_train_intake_rejects_bad_tracker_provenance(world, over):
    tracker = train_tracker_fixture(world)
    world.objects[f"repos/{core.EPC}/issues/comments/555"].update(over)
    with pytest.raises(core.Blocked):
        ops.train_intake(tracker, 50, iso(-5))
    assert not world.mutations()


@pytest.mark.parametrize("minutes", [-40, -1])
def test_train_intake_rejects_wrong_chronology(world, minutes):
    tracker = train_tracker_fixture(world)
    live = world.objects[f"repos/{core.EPC}/issues/comments/555"]
    live["created_at"] = live["updated_at"] = iso(minutes)
    with pytest.raises(core.Blocked, match="chronology"):
        ops.train_intake(tracker, 50, iso(-5))


def test_train_intake_binds_body_and_human_identity(world):
    tracker = train_tracker_fixture(world)
    first = ops.train_intake(tracker, 50, iso(-5))
    assert first == ops.train_intake(tracker, 50, first["build_authorized_at"])
    world.objects[f"repos/{core.EPC}/issues/comments/555"][
        "body"
    ] = "Different record #50"
    assert first != ops.train_intake(tracker, 50, first["build_authorized_at"])


@pytest.mark.parametrize(
    "action_name", ["train-build", "train-publish", "promote", "cleanup"]
)
def test_release_refuses_unqualified_action_even_with_signed_activation(
    world, monkeypatch, action_name
):
    world.activate()
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    fn = {
        "train-build": ops.train_build,
        "train-publish": ops.train_publish,
        "promote": ops.promote,
        "cleanup": ops.cleanup,
    }[action_name]
    with pytest.raises(core.Blocked, match="Advisory-only"):
        fn(action(action_name))
    assert not world.mutations()


def test_release_refuses_solo_and_train_landing_before_remote_call(world, monkeypatch):
    world.activate()
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    monkeypatch.setattr(core, "require_automatic_landing", REAL_LANDING_GATE)
    with pytest.raises(core.Blocked, match="atomic base/review/veto/check"):
        core.execute(world.state, world.approval())
    with pytest.raises(core.Blocked, match="atomic base/review/veto/check"):
        ops.train_land(action("train-land"))
    assert not world.mutations()
    assert not (world.state / "pending.json").exists()


def test_release_mutation_gate_has_no_packet_override(world, monkeypatch):
    world.activate()
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    p = action("cleanup", approved=True, atomic_preconditions=True, owner_override=True)
    with pytest.raises(core.Blocked, match="Advisory-only"):
        core.mutate(world.state, "probe", "git", "apply", "--index", "p", packets=(p,))
    assert not world.mutations()


def test_release_cannot_enable_execute_daemon(world, monkeypatch):
    world.activate()
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    with pytest.raises(core.Blocked, match="Advisory-only"):
        ops.daemon(30, True)


def test_mqm04_captured_byte_drift_preserves_both_artifacts_and_halts(
    world, monkeypatch
):
    inbox = world.state / "inbox"
    inbox.mkdir()
    raw = b'{"action":"cleanup","schema":"camp-mqm.action.v2","approved":true}'
    (inbox / "a.json").write_bytes(raw)
    (inbox / "b.json").write_bytes(raw)

    def mutate_claim(_):
        (target,) = (world.state / "claimed").glob("*.raw")
        target.write_bytes(b'{"action":"changed"}')
        return {"simulated": True}

    monkeypatch.setattr(ops, "dispatch", mutate_claim)
    with pytest.raises(core.Blocked, match="custody changed"):
        ops.consume_one()
    claimed = world.state / "claimed"
    (captured,) = claimed.glob("*.captured")
    (original,) = claimed.glob("*.raw")
    assert captured.read_bytes() == raw
    assert original.read_bytes() == b'{"action":"changed"}'
    assert list(claimed.glob("*.dispatched"))
    assert not list((world.state / "processed").iterdir())
    with pytest.raises(core.Blocked, match="explicit reconciliation"):
        ops.consume_one()
    assert (inbox / "b.json").exists()


def test_mqm04_descriptor_capture_refuses_symlink_and_oversize(tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b"{}")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(OSError):
        ops._capture_packet(link)
    target.write_bytes(b"x" * (ops.MAX_PACKET_BYTES + 1))
    with pytest.raises(core.Blocked, match="oversized"):
        ops._capture_packet(target)


def test_mqm04_recovery_rejects_digest_drift(world, monkeypatch):
    for d in ("claimed", "blocked", "inbox"):
        (world.state / d).mkdir()
    cid = "20261204T000000Z-beef"
    raw = world.state / "claimed" / f"{cid}--q.json.raw"
    raw.write_bytes(b"changed")
    ops.write_json(
        world.state / "blocked/q.json.record.json",
        {
            "cid": cid,
            "stored": "q.json",
            "outcome": "blocked",
            "raw_sha256": hashlib.sha256(b"original").hexdigest(),
        },
    )
    ops.write_json(
        world.state / "claimed" / f"{cid}.dispatched",
        {
            "cid": cid,
            "name": "q.json",
            "raw_sha256": hashlib.sha256(b"original").hexdigest(),
        },
    )
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not reexecute"))
    with pytest.raises(core.Blocked, match="digest differs"):
        ops.consume_one()
    assert raw.read_bytes() == b"changed"
    assert not (world.state / "blocked/q.json").exists()


def sign_test_action(world, packet, namespace=None):
    key = world.tmp / "synthetic-test-owner-key"
    result = REAL_RUN(
        [
            "/usr/bin/ssh-keygen",
            "-Y",
            "sign",
            "-f",
            str(key),
            "-n",
            namespace or core.ACTION_NAMESPACE,
        ],
        input=core.action_message(packet),
        capture_output=True,
        check=True,
        timeout=15,
    )
    packet["action_signature"] = {
        "principal": core.OWNER_PRINCIPAL,
        "signature": result.stdout.decode("ascii"),
    }
    return packet


@pytest.mark.parametrize(
    "mutation", [None, "target", "id", "activation", "namespace", "missing"]
)
def test_mqm03_action_signature_binds_exact_payload(world, monkeypatch, mutation):
    world.activate()
    activated = core.local_activation(world.state)
    monkeypatch.setattr(core, "verify_action_signature", REAL_ACTION_SIGNATURE)
    packet = action(
        "cleanup",
        action_id="a" * 32,
        activation_sha256=activated["activation_sha256"],
        pr=5,
    )
    sign_test_action(
        world, packet, core.OWNER_NAMESPACE if mutation == "namespace" else None
    )
    if mutation == "target":
        packet["pr"] = 6
    if mutation == "id":
        packet["action_id"] = "b" * 32
    if mutation == "activation":
        packet["activation_sha256"] = "0" * 64
    if mutation == "missing":
        del packet["action_signature"]
    if mutation is None:
        assert (
            core.verify_action_signature(activated, packet)["principal"]
            == core.OWNER_PRINCIPAL
        )
    else:
        with pytest.raises(core.Blocked):
            core.verify_action_signature(activated, packet)
    assert not world.mutations()


def test_mqm04_packet_record_is_not_mutated_by_dispatch(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    raw = b'{"action":"cleanup","schema":"camp-mqm.action.v2","approved":true,"pr":5}'
    (inbox / "a.json").write_bytes(raw)

    def change_parsed(packet):
        packet["pr"] = 6
        return {"simulated": True}

    monkeypatch.setattr(ops, "dispatch", change_parsed)
    with pytest.raises(core.Blocked, match="independent effect reconciliation"):
        ops.consume_one()
    record = json.loads((world.state / "processed/a.json.record.json").read_text())
    assert record["packet"] == json.loads(raw)
    assert (world.state / "processed/a.json").read_bytes() == raw


def test_mqm04_orphaned_dispatch_marker_blocks(world):
    for d in ("claimed", "blocked", "inbox"):
        (world.state / d).mkdir()
    (world.state / "claimed/20261204T000000Z-beef.dispatched").write_text("{}")
    with pytest.raises(core.Blocked, match="Missing outcome custody"):
        ops.consume_one()


@pytest.mark.parametrize(
    "run_id", ["../../outside", "/tmp/outside", "..", "a/b", "a\\b", "", "x" * 65]
)
def test_review_supervise_rejects_path_escape(world, tmp_path, run_id):
    outside = tmp_path / "outside"
    outside.mkdir()
    receipt = outside / "receipt.json"
    original = b'{"lifecycle":"PLANNED","role":"domain","subject":{}}'
    receipt.write_bytes(original)
    (world.state / "reviews").mkdir()
    with pytest.raises(core.Blocked, match="Invalid reviewer ID"):
        ops.review_supervise(run_id)
    assert receipt.read_bytes() == original


@pytest.mark.parametrize("kind", ["lane", "receipt", "root"])
def test_review_supervise_refuses_symlink_custody(world, tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    receipt = outside / "receipt.json"
    original = b'{"lifecycle":"PLANNED","role":"domain","subject":{}}'
    receipt.write_bytes(original)
    reviews = world.state / "reviews"
    if kind == "root":
        reviews.symlink_to(outside, target_is_directory=True)
    else:
        reviews.mkdir()
        lane = reviews / "x"
        if kind == "lane":
            lane.symlink_to(outside, target_is_directory=True)
        else:
            lane.mkdir()
            (lane / "receipt.json").symlink_to(receipt)
    with pytest.raises((core.Blocked, OSError)):
        ops.review_supervise("x")
    assert receipt.read_bytes() == original


def test_advisory_reviewer_entrypoints_and_reconciliation_do_not_write(
    world, monkeypatch
):
    reviews = world.state / "reviews"
    lane = reviews / "x"
    lane.mkdir(parents=True)
    receipt = lane / "receipt.json"
    original = b'{"lifecycle":"PLANNED","role":"domain","subject":{}}'
    receipt.write_bytes(original)
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    with pytest.raises(core.Blocked, match="Advisory-only"):
        ops.review_supervise("x")
    with pytest.raises(core.Blocked, match="Advisory-only"):
        ops.recruit(recruitment())
    assert ops.reconcile_reviews() == []
    assert receipt.read_bytes() == original
    assert not (reviews / "lane1").exists()


def test_reconciliation_skips_symlinked_lane(world, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    receipt = outside / "receipt.json"
    original = b'{"lifecycle":"RUNNING","supervisor_pid":999998}'
    receipt.write_bytes(original)
    reviews = world.state / "reviews"
    reviews.mkdir()
    (reviews / "x").symlink_to(outside, target_is_directory=True)
    assert ops.reconcile_reviews() == []
    assert receipt.read_bytes() == original


def test_signed_action_reservation_refuses_replay_and_preserves_receipt(
    world, monkeypatch
):
    world.activate()
    activated = core.local_activation(world.state)
    monkeypatch.setattr(core, "verify_action_signature", REAL_ACTION_SIGNATURE)
    monkeypatch.setattr(core, "reserve_signed_action", REAL_ACTION_RESERVATION)
    packet = sign_test_action(
        world,
        action(
            "cleanup",
            action_id="a" * 32,
            activation_sha256=activated["activation_sha256"],
            pr=5,
        ),
    )
    claim = core.reserve_signed_action(world.state, activated, packet)
    path = world.state / "action-claims" / ("a" * 32 + ".json")
    original = path.read_bytes()
    assert json.loads(original) == claim
    with pytest.raises(core.Blocked, match="already consumed"):
        core.reserve_signed_action(world.state, activated, packet)
    other = sign_test_action(world, {**packet, "pr": 6})
    with pytest.raises(core.Blocked, match="already consumed"):
        core.reserve_signed_action(world.state, activated, other)
    assert path.read_bytes() == original


def test_signed_action_reservation_refuses_symlink_claim_root(
    world, monkeypatch, tmp_path
):
    world.activate()
    activated = core.local_activation(world.state)
    monkeypatch.setattr(core, "verify_action_signature", REAL_ACTION_SIGNATURE)
    monkeypatch.setattr(core, "reserve_signed_action", REAL_ACTION_RESERVATION)
    packet = sign_test_action(
        world,
        action(
            "cleanup",
            action_id="b" * 32,
            activation_sha256=activated["activation_sha256"],
            pr=5,
        ),
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    (world.state / "action-claims").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        core.reserve_signed_action(world.state, activated, packet)
    assert not list(outside.iterdir())


@pytest.mark.parametrize(
    "kind",
    [
        "journal-symlink",
        "journal-hardlink",
        "lock-symlink",
        "lock-hardlink",
        "queue-symlink",
        "queue-hardlink",
        "root-symlink",
        "parent-symlink",
    ],
)
def test_q04_state_custody_refuses_escape(tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"sentinel\n")
    original = sentinel.read_bytes()
    state = tmp_path / "state"
    if kind == "root-symlink":
        state.symlink_to(outside, target_is_directory=True)
    elif kind == "parent-symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(outside, target_is_directory=True)
        state = alias / "state"
    else:
        state.mkdir()
        name = {
            "journal": "events.jsonl",
            "lock": "controller.lock",
            "queue": "queue.json",
        }[kind.split("-")[0]]
        if kind.endswith("symlink"):
            (state / name).symlink_to(sentinel)
        else:
            os.link(sentinel, state / name)
    with pytest.raises((core.Blocked, OSError)):
        if (
            kind.startswith("lock")
            or kind.endswith("root-symlink")
            or kind == "parent-symlink"
        ):
            with core.lock(state):
                pytest.fail("unsafe state lock admitted")
        elif kind.startswith("queue"):
            ops.observe_queues(state)
        else:
            core.log(state, "TEST")
    assert sentinel.read_bytes() == original
    assert sorted(p.name for p in outside.iterdir()) == ["sentinel"]


def test_q04_cli_refusal_has_no_state_side_effect(world, monkeypatch, tmp_path):
    sentinel = tmp_path / "outside"
    sentinel.write_bytes(b"sentinel")
    (world.state / "events.jsonl").symlink_to(sentinel)
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    monkeypatch.setattr(
        sys, "argv", ["camp_mqm_ops", "cleanup", "--packet", str(packet)]
    )
    assert ops.main() == 2
    assert sentinel.read_bytes() == b"sentinel"
    assert sorted(p.name for p in world.state.iterdir()) == ["events.jsonl"]


def test_q04_safe_journal_append_and_atomic_queue(tmp_path, monkeypatch):
    state = tmp_path / "state"
    generation = 1
    monkeypatch.setattr(core, "inventory", lambda repo: {"repo": repo, "n": generation})
    with core.lock(state):
        core.log(state, "ONE")
        core.log(state, "TWO")
    assert ops.observe_queues(state)[1]
    generation = 2
    assert ops.observe_queues(state)[1]
    assert not ops.observe_queues(state)[1]
    assert [
        json.loads(x)["event"]
        for x in (state / "events.jsonl").read_text().splitlines()
    ] == ["ONE", "TWO", "QUEUE_OBSERVED", "QUEUE_OBSERVED"]
    assert json.loads((state / "queue.json").read_text())["queues"] == [
        {"repo": repo, "n": 2} for repo in (core.EPC, core.RAG)
    ]


def test_advisory_direct_claim_and_consume_have_no_side_effect(world, monkeypatch):
    world.activate()
    activation = core.local_activation(world.state)
    packet = sign_test_action(
        world,
        action(
            "cleanup",
            action_id="a" * 32,
            activation_sha256=activation["activation_sha256"],
            pr=5,
        ),
    )
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_text("{}")
    before = sorted(str(p.relative_to(world.state)) for p in world.state.rglob("*"))
    monkeypatch.setattr(core, "require_mutation_qualification", REAL_MUTATION_GATE)
    monkeypatch.setattr(core, "reserve_signed_action", REAL_ACTION_RESERVATION)
    with pytest.raises(core.Blocked, match="Advisory-only"):
        core.reserve_signed_action(world.state, activation, packet)
    with pytest.raises(core.Blocked, match="Advisory-only"):
        ops.consume_one()
    assert before == sorted(
        str(p.relative_to(world.state)) for p in world.state.rglob("*")
    )
    assert (inbox / "a.json").read_text() == "{}"


def test_q05_terminal_receipt_rejects_artifact_or_record_drift(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_text(
        '{"action":"cleanup","schema":"camp-mqm.action.v2","approved":true}'
    )
    monkeypatch.setattr(ops, "dispatch", lambda p: {"simulated": True})
    with pytest.raises(core.Blocked, match="independent effect reconciliation"):
        ops.consume_one()
    processed = world.state / "processed"
    assert ops.verify_stored_outcome(processed, "a.json")["result"] == {
        "simulated": True
    }
    (processed / "a.json").write_text("{}")
    with pytest.raises(core.Blocked, match="custody mismatch"):
        ops.verify_stored_outcome(processed, "a.json")


def test_q05_destination_race_never_overwrites(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_text(
        '{"action":"cleanup","schema":"camp-mqm.action.v2","approved":true}'
    )
    monkeypatch.setattr(ops, "dispatch", lambda p: {"simulated": True})
    write = ops._write_captured

    def inject(path, raw):
        if path == world.state / "processed" / "a.json":
            path.write_bytes(b"other writer")
        write(path, raw)

    monkeypatch.setattr(ops, "_write_captured", inject)
    with pytest.raises(FileExistsError):
        ops.consume_one()
    assert (world.state / "processed/a.json").read_bytes() == b"other writer"
    assert not (world.state / "processed/a.json.verified.json").exists()
    assert list((world.state / "claimed").glob("*.dispatched"))
    with pytest.raises(core.Blocked, match="digest differs"):
        ops.consume_one()


@pytest.mark.parametrize("error_type", [TimeoutError, core.Blocked, RuntimeError])
def test_q05d_effect_then_exception_retains_pending_intent(
    world, monkeypatch, error_type
):
    inbox = world.state / "inbox"
    inbox.mkdir()
    packet = {"action": "cleanup", "schema": ops.ACTION_SCHEMA, "approved": True}
    raw = core.canonical(packet)
    (inbox / "a.json").write_bytes(raw)
    (inbox / "b.json").write_bytes(raw)
    effects = []

    def simulate(_):
        effects.append("synthetic effect")
        raise error_type("injected after effect")

    monkeypatch.setattr(ops, "dispatch", simulate)
    with pytest.raises(core.Blocked, match="Uncertain external effect"):
        ops.consume_one()
    claimed = world.state / "claimed"
    (marker,) = claimed.glob("*.dispatched")
    (ambiguity,) = claimed.glob("*.ambiguous.json")
    (original,) = claimed.glob("*.raw")
    (capture,) = claimed.glob("*.captured")
    assert original.read_bytes() == capture.read_bytes() == raw
    record = json.loads(ambiguity.read_text())
    assert record["effect_disposition"] == "UNCERTAIN_EXTERNAL_EFFECT"
    assert record["raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert not list((world.state / "blocked").iterdir())
    assert not list((world.state / "processed").iterdir())
    with pytest.raises(core.Blocked, match="explicit reconciliation"):
        ops.consume_one()
    assert marker.exists() and ambiguity.exists() and (inbox / "b.json").exists()
    assert effects == ["synthetic effect"]


@pytest.mark.parametrize(
    "kind", ["mismatch", "matching", "duplicate", "missing_record"]
)
def test_q05c_pending_dispatch_never_auto_completes(world, monkeypatch, kind):
    for name in ("claimed", "inbox", "blocked", "processed"):
        (world.state / name).mkdir()
    claimed = world.state / "claimed"
    cid = "20261205T003000Z-abcd"
    raw = b'{"action":"cleanup"}'
    digest = hashlib.sha256(raw).hexdigest()
    source = claimed / f"{cid}--q.json.raw"
    source.write_bytes(raw)
    (claimed / f"{cid}.captured").write_bytes(raw)
    marker = claimed / f"{cid}.dispatched"
    ops.write_json(
        marker,
        {
            "cid": cid,
            "name": "q.json",
            "capture": f"{cid}.captured",
            "raw_sha256": "0" * 64 if kind == "mismatch" else digest,
        },
    )
    record = {
        "cid": cid,
        "name": "q.json",
        "stored": "q.json",
        "outcome": "processed",
        "raw_sha256": digest,
        "effect_disposition": "RETURNED_NORMALLY_NOT_INDEPENDENTLY_VERIFIED",
    }
    if kind != "missing_record":
        ops.write_json(world.state / "processed/q.json.record.json", record)
    if kind == "duplicate":
        ops.write_json(
            world.state / "blocked/q.json.record.json", {**record, "outcome": "blocked"}
        )
    (world.state / "inbox/next.json").write_bytes(raw)
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not dispatch"))
    before = {
        str(p.relative_to(world.state)): p.read_bytes()
        for p in world.state.rglob("*")
        if p.is_file()
    }
    with pytest.raises(core.Blocked, match="explicit reconciliation"):
        ops.consume_one()
    after = {
        str(p.relative_to(world.state)): p.read_bytes()
        for p in world.state.rglob("*")
        if p.is_file()
    }
    assert after == before
    assert source.exists() and marker.exists()


def test_q05_pending_claim_halts_before_next_packet(world, monkeypatch):
    inbox = world.state / "inbox"
    inbox.mkdir()
    (inbox / "a.json").write_bytes(b"{}")
    claims = world.state / "action-claims"
    claims.mkdir()
    partial = claims / ("a" * 32 + ".json")
    partial.write_bytes(b"")
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not dispatch"))
    with pytest.raises(core.Blocked, match="claims require independent reconciliation"):
        ops.consume_one()
    assert partial.read_bytes() == b"" and (inbox / "a.json").read_bytes() == b"{}"


def test_q04b_exclusive_write_rejects_symlink_parent(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)
    with pytest.raises((core.Blocked, OSError)):
        core.write_exclusive(alias / "record.json", {"probe": True})
    assert not list(outside.iterdir())


@pytest.mark.parametrize("kind", ["hardlink", "parent-symlink"])
def test_q05a_capture_refuses_aliases(tmp_path, kind):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / "data"
    source.write_bytes(b"{}")
    alias = tmp_path / "alias"
    if kind == "hardlink":
        os.link(source, alias)
    else:
        alias.symlink_to(source_dir, target_is_directory=True)
        alias = alias / "data"
    with pytest.raises((core.Blocked, OSError)):
        ops._capture_packet(alias)
    assert source.read_bytes() == b"{}"


def test_q05b_source_swap_after_receipt_preserves_replacement(world, monkeypatch):
    for name in ("claimed", "processed"):
        (world.state / name).mkdir()
    source = world.state / "claimed" / "x.captured"
    source.write_bytes(b"{}")
    original = source.with_suffix(".saved")
    terminal = ops._terminal_outcome

    def swap(*args):
        terminal(*args)
        source.rename(original)
        source.write_bytes(b"replacement")

    monkeypatch.setattr(ops, "_terminal_outcome", swap)
    with pytest.raises(core.Blocked, match="source changed after marker"):
        ops._store(
            "processed",
            "x",
            "a.json",
            source,
            {"cid": "x", "raw_sha256": hashlib.sha256(b"{}").hexdigest()},
        )
    assert original.read_bytes() == b"{}" and source.read_bytes() == b"replacement"


@pytest.mark.parametrize(
    "name",
    [
        "x--q.json.raw",
        "x.dispatched.old",
        "x.captured.saved",
        "unknown.tmp",
        "x.ambiguous.json.old",
    ],
)
def test_q05_missing_or_renamed_intent_preserves_all_artifacts(
    world, monkeypatch, name
):
    for d in ("claimed", "inbox", "blocked", "processed"):
        (world.state / d).mkdir()
    artifact = world.state / "claimed" / name
    artifact.write_bytes(b"synthetic interrupted custody")
    next_packet = world.state / "inbox/next.json"
    next_packet.write_bytes(b"{}")
    monkeypatch.setattr(ops, "dispatch", lambda p: pytest.fail("must not dispatch"))
    before = {
        str(p.relative_to(world.state)): p.read_bytes()
        for p in world.state.rglob("*")
        if p.is_file()
    }
    with pytest.raises(core.Blocked, match="Residual claimed artifacts"):
        ops.consume_one()
    after = {
        str(p.relative_to(world.state)): p.read_bytes()
        for p in world.state.rglob("*")
        if p.is_file()
    }
    assert after == before


def test_q05_normal_return_retains_intent_until_independent_effect_review(
    world, monkeypatch
):
    inbox = world.state / "inbox"
    inbox.mkdir()
    raw = core.canonical(
        {"action": "cleanup", "schema": ops.ACTION_SCHEMA, "approved": True}
    )
    (inbox / "a.json").write_bytes(raw)
    (inbox / "b.json").write_bytes(raw)
    calls = []

    def simulated(_):
        calls.append("synthetic return")
        return {"ok": True}

    monkeypatch.setattr(ops, "dispatch", simulated)
    with pytest.raises(core.Blocked, match="independent effect reconciliation"):
        ops.consume_one()
    claimed = world.state / "claimed"
    (original,) = claimed.glob("*.raw")
    (capture,) = claimed.glob("*.captured")
    (marker,) = claimed.glob("*.dispatched")
    assert original.read_bytes() == capture.read_bytes() == raw
    assert marker.exists()
    assert (
        ops.verify_stored_outcome(world.state / "processed", "a.json")[
            "effect_disposition"
        ]
        == "RETURNED_NORMALLY_NOT_INDEPENDENTLY_VERIFIED"
    )
    before = {p.name: p.read_bytes() for p in claimed.iterdir()}
    with pytest.raises(core.Blocked, match="explicit reconciliation"):
        ops.consume_one()
    assert before == {p.name: p.read_bytes() for p in claimed.iterdir()}
    assert (inbox / "b.json").read_bytes() == raw
    assert calls == ["synthetic return"]
