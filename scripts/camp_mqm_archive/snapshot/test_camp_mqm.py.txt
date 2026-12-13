"""Bounded negative controls for the CAMP-MQM executor (original suite, v2 interfaces).

Every original assertion is retained. Fixtures carry the v2 approval fields (bounded
window, rebase-only message binding, manifest digest). ``test_executor_transaction`` now
runs the real activation, authority, snapshot, review-record and message gates through
the fake GitHub/Git world instead of mocking ``local_activation``/``verified_records``.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import camp_mqm as mqm
import pytest
from conftest import HEAD, LANDED, TREE


def candidate():
    base, head = "a" * 40, "b" * 40
    return {
        "repo": mqm.EPC,
        "pr": 10,
        "head": head,
        "base": base,
        "head_ref": "feat/example",
        "base_ref": "main",
        "head_repo": mqm.EPC,
        "state": "open",
        "draft": False,
        "author": "developer",
        "risk": "R3",
        "commits": [{"sha": head, "parents": [{"sha": base}]}],
    }


def packet(snap):
    return {
        "schema": mqm.APPROVAL_SCHEMA,
        "approved": True,
        "snapshot_sha256": mqm.digest(snap),
        "repo": snap["repo"],
        "pr": snap["pr"],
        "head": snap["head"],
        "base": snap["base"],
        "coordinator": "independent-coordinator",
        "authority_receipt": mqm.AUTH,
        "issued_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "semantic_gates_verified": True,
        "merge_message_verified": True,
        "custody_verified": True,
        "merge_method": "rebase",
        "merge_message": {
            "head_message_blob": "e" * 40,
            "head_author": "A <a@example.com>",
            "required_texts": ["HOLD: no reliance"],
        },
        "subject_manifest_sha256": "f" * 64,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("draft", True),
        ("state", "closed"),
        ("base_ref", "other"),
        ("head_ref", "train/example"),
        ("head_repo", "someone/other"),
        ("author", "dependabot[bot]"),
        ("commits", []),
        ("head", "invalid"),
    ],
)
def test_solo_rejects_invalid_shape(field, value):
    snap = candidate()
    snap[field] = value
    with pytest.raises(mqm.Blocked):
        mqm.solo_shape(snap)


def test_valid_solo_and_packet():
    snap = candidate()
    mqm.solo_shape(snap)
    mqm.approval_valid(packet(snap), snap)


@pytest.mark.parametrize(
    "field,value",
    [
        ("approved", False),
        ("snapshot_sha256", "changed"),
        ("base", "c" * 40),
        ("head", "c" * 40),
        ("semantic_gates_verified", False),
        ("merge_message_verified", False),
        ("custody_verified", False),
        ("authority_receipt", "https://example.com"),
        ("expires_at", "2000-01-01T00:00:00+00:00"),
        ("coordinator", ""),
        # v2 additions
        (
            "authority_receipt",
            "https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-123",
        ),
        ("merge_method", "squash"),
        ("merge_message", None),
        (
            "merge_message",
            {"head_message_blob": "x", "head_author": "A", "required_texts": []},
        ),
        ("subject_manifest_sha256", "absent"),
        ("pr", True),
        ("expires_at", 123),
        ("issued_at", "2026-12-04T00:00:00"),
    ],
)
def test_packet_rejects_invalid_approval(field, value):
    snap = candidate()
    approval = packet(snap)
    approval[field] = value
    with pytest.raises(mqm.Blocked):
        mqm.approval_valid(approval, snap)


def test_new_comment_invalidates_snapshot():
    snap = candidate()
    approval = packet(snap)
    snap["comments"] = [{"body": "adverse finding"}]
    with pytest.raises(mqm.Blocked, match="snapshot changed"):
        mqm.approval_valid(approval, snap)


@pytest.mark.parametrize("flag", ["PAUSE", "pending.json"])
def test_execution_stops_before_network(tmp_path: Path, monkeypatch, flag):
    (tmp_path / flag).touch()

    def unexpected(*args, **kwargs):
        pytest.fail("Must not call any network command")

    monkeypatch.setattr(mqm, "command", unexpected)
    monkeypatch.setattr(mqm, "command_bytes", unexpected)
    with pytest.raises(mqm.Blocked):
        mqm.execute(tmp_path, {})


def test_lock_exclusive(tmp_path: Path):
    with mqm.lock(tmp_path):
        with pytest.raises(mqm.Blocked):
            with mqm.lock(tmp_path):
                pytest.fail("Duplicate controller acquired lock")


def test_journal(tmp_path: Path):
    mqm.log(tmp_path, "TEST", pr=10)
    assert '"event":"TEST"' in (tmp_path / "events.jsonl").read_text()


@pytest.mark.parametrize("failure", [None, "ci", "merge", "landing"])
def test_executor_transaction(world, failure):
    world.activate()
    approval = world.approval()
    if failure == "ci":
        world.checks[1]["bucket"] = "fail"
    if failure == "merge":

        def unknown():
            raise mqm.Blocked("unknown merge outcome")

        world.on_merge = unknown
    if failure == "landing":
        world.git[("git", "cat-file", "commit", LANDED)] = world.git[
            ("git", "cat-file", "commit", LANDED)
        ].replace(TREE.encode(), b"e" * 40)
    state = world.state
    if failure is None:
        assert mqm.execute(state, approval) == LANDED
        assert not (state / "pending.json").exists()
        assert "LANDING_VERIFIED" in (state / "events.jsonl").read_text()
    else:
        with pytest.raises(mqm.Blocked):
            mqm.execute(state, approval)
        assert (state / "pending.json").exists() == (failure != "ci")
        if failure == "ci":
            assert not any(args[:3] == ("gh", "pr", "merge") for args in world.calls)
    merges = [c for c in world.calls if c[:3] == ("gh", "pr", "merge")]
    for merge in merges:
        assert "--rebase" in merge and "--squash" not in merge
        assert merge[-2:] == ("--match-head-commit", HEAD)
