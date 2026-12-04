"""Bounded negative controls for initial CAMP-MQM executor."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import camp_mqm as mqm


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
        "schema": "camp-mqm.approval.v1",
        "approved": True,
        "snapshot_sha256": mqm.digest(snap),
        "repo": snap["repo"],
        "pr": snap["pr"],
        "head": snap["head"],
        "base": snap["base"],
        "coordinator": "independent-coordinator",
        "authority_receipt": "https://github.com/arunakulat/dutchbay-epc-model/issues/1713#issuecomment-123",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "semantic_gates_verified": True,
        "merge_message_verified": True,
        "custody_verified": True,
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
def test_executor_transaction(tmp_path, monkeypatch, failure):
    snap = candidate()
    approval = packet(snap)
    base, head, tree, landed = snap["base"], snap["head"], "c" * 40, "d" * 40
    calls = []
    merged = False

    def fake_command(*args, **kwargs):
        nonlocal merged
        calls.append(args)
        if args[:3] == ("git", "rev-parse", "--show-toplevel"):
            return str(mqm.ROOT)
        if args[:3] == ("git", "remote", "get-url"):
            return f"https://github.com/{mqm.EPC}.git"
        if args[:3] == ("git", "branch", "--show-current"):
            return "main"
        if args[:2] == ("git", "status"):
            return ""
        if args == ("git", "rev-parse", "HEAD"):
            return base
        if args == ("git", "show", f"{base}:camp_mqm.py"):
            return Path(mqm.__file__).read_text()
        if args[:3] == ("gh", "pr", "checks"):
            return mqm.json.dumps(
                [
                    {"name": "Independent review (RECRUIT-01)", "bucket": "pass"},
                    {
                        "name": "Test Summary",
                        "bucket": "fail" if failure == "ci" else "pass",
                    },
                ]
            )
        if args[:3] == ("gh", "pr", "view"):
            return mqm.json.dumps(
                {
                    "headRefOid": head,
                    "baseRefOid": base,
                    "mergeStateStatus": "CLEAN",
                    "isDraft": False,
                }
            )
        if args[:2] == ("git", "fetch"):
            return ""
        if args == ("git", "rev-parse", "FETCH_HEAD"):
            return head
        if args == ("git", "rev-parse", f"{head}^{{tree}}"):
            return tree
        if args[:3] == ("gh", "pr", "merge"):
            assert "--rebase" in args and "--squash" not in args
            assert args[-2:] == ("--match-head-commit", head)
            assert (tmp_path / "pending.json").exists()
            if failure == "merge":
                raise mqm.Blocked("unknown merge outcome")
            merged = True
            return ""
        if args == ("git", "rev-parse", "origin/main"):
            return landed
        if args == ("git", "show", "-s", "--format=%P", landed):
            return base
        if args == ("git", "rev-parse", f"{landed}^{{tree}}"):
            return "e" * 40 if failure == "landing" else tree
        pytest.fail(f"Unexpected command: {args}")

    def fake_api(repo, suffix, paged=False):
        if suffix.startswith("issues/comments/"):
            return {
                "issue_url": f"https://api.github.com/repos/{mqm.EPC}/issues/1713",
                "created_at": "same",
                "updated_at": "same",
            }
        assert suffix == "pulls/10"
        return {"merged": merged, "merge_commit_sha": landed}

    monkeypatch.setattr(mqm, "command", fake_command)
    monkeypatch.setattr(mqm, "snapshot", lambda number: snap)
    monkeypatch.setattr(mqm, "remote_main", lambda: landed if merged else base)
    monkeypatch.setattr(mqm, "api", fake_api)
    monkeypatch.setattr(mqm, "verified_records", lambda *args: None)
    if failure is None:
        assert mqm.execute(tmp_path, approval) == landed
        assert not (tmp_path / "pending.json").exists()
        assert "LANDING_VERIFIED" in (tmp_path / "events.jsonl").read_text()
    else:
        with pytest.raises(mqm.Blocked):
            mqm.execute(tmp_path, approval)
        assert (tmp_path / "pending.json").exists() == (failure != "ci")
        if failure == "ci":
            assert not any(args[:3] == ("gh", "pr", "merge") for args in calls)
