"""Persistent collection, transactional recovery, and read-only transport controls."""

from __future__ import annotations

import json
import os
import plistlib
import select
import signal
import sqlite3
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_persist as persist

NOW = 1796600000.0
N = len(persist.TRACKERS)


def comment(
    issue: int, ident: int, body: str = "untrusted tracker text"
) -> persist.Comment:
    return persist.Comment(
        issue,
        ident,
        persist.utc(NOW + ident),
        persist.utc(NOW + ident),
        f"https://github.com/{persist.REPO}/issues/{issue}#issuecomment-{ident}",
        body,
        "fixture",
    )


def raw(c: persist.Comment) -> dict[str, Any]:
    return {
        "id": c.id,
        "created_at": c.created,
        "updated_at": c.updated,
        "html_url": c.url,
        "body": c.body,
        "user": {"login": c.author},
        "issue_url": f"https://api.github.com/repos/{persist.REPO}/issues/{c.issue}",
    }


class FakeGitHub(persist.GitHub):
    def __init__(self) -> None:
        self.rows = {
            issue: [comment(issue, i + 1)] for i, issue in enumerate(persist.TRACKERS)
        }
        self.since: list[tuple[int, str | None]] = []
        self.err: persist.PollError | None = None
        self.partial = False
        self.drift = False
        self.anchor_reads = 0

    def anchors(self) -> dict[int, persist.Anchor]:
        self.anchor_reads += 1
        if self.err:
            raise self.err
        result = {}
        for issue, rows in self.rows.items():
            latest = max(rows, key=lambda c: (c.created, c.id), default=None)
            result[issue] = persist.Anchor(
                len(rows),
                latest.id if latest else None,
                latest.updated if latest else None,
            )
        if self.drift and self.anchor_reads % 2 == 0:
            result[1353] = persist.Anchor(999, 999, persist.utc(NOW))
        return result

    def comments(self, issue: int, since: str | None) -> list[persist.Comment]:
        self.since.append((issue, since))
        if self.partial and issue == 1713:
            return []
        return [c for c in self.rows[issue] if since is None or c.updated >= since]


def kinds(db: sqlite3.Connection) -> list[str]:
    return [row["kind"] for row in persist.events(db, None, 0, 1000)]


def test_multiple_changes_and_simultaneous_intervening_recovery(tmp_path: Path) -> None:
    api = FakeGitHub()
    with persist.connect(tmp_path) as db:

        def wait(_: float) -> bool:
            for issue in persist.TRACKERS:
                api.rows[issue].extend(
                    [
                        comment(issue, 100 + len(api.rows[issue])),
                        comment(issue, 101 + len(api.rows[issue])),
                    ]
                )
            return False

        persist.run(
            db, api, threading.Event(), max_polls=3, clock=lambda: NOW + 120, wait=wait
        )
        assert kinds(db).count("CREATED") == 5 * N
        assert kinds(db).count("STARTED") == kinds(db).count("STOPPED") == 1
        assert all(len(persist.stored(db, issue)) == 5 for issue in persist.TRACKERS)
        assert all(since is not None for _, since in api.since[N:])


def test_dedup_and_edits_deletions_anchor_gap(tmp_path: Path) -> None:
    api = FakeGitHub()
    with persist.connect(tmp_path) as db:
        persist.collect(db, api, NOW)
        persist.collect(db, api, NOW + 30)
        assert kinds(db) == ["CREATED"] * N
        original = api.rows[1353][0]
        api.rows[1353][0] = replace(
            original, body="edited", updated=persist.utc(NOW + 50)
        )
        persist.collect(db, api, NOW + 60)
        assert kinds(db)[-1] == "EDITED"
        api.rows[1353] = []
        persist.collect(db, api, NOW + 90)
        assert kinds(db)[-2:] == ["ANCHOR_MISSING", "DELETED_OR_HIDDEN"]
        assert persist.stored(db, 1353) == {}
        assert persist.health(db)["last_success"] == NOW + 90
        assert (1353, None) in api.since


def test_independent_acknowledgements_and_atomic_unknown(tmp_path: Path) -> None:
    with persist.connect(tmp_path) as db:
        persist.collect(db, FakeGitHub(), NOW)
        persist.acknowledge(db, "role-a", [2], NOW)
        persist.acknowledge(db, "role-a", [2], NOW + 1)
        assert [r["seq"] for r in persist.events(db, "role-a", 0, 10)] == [
            1,
            *range(3, N + 1),
        ]
        assert [r["seq"] for r in persist.events(db, "role-b", 0, 10)] == list(
            range(1, N + 1)
        )
        with pytest.raises(ValueError, match="unknown"):
            persist.acknowledge(db, "role-b", [1, 999], NOW)
        assert len(persist.events(db, "role-b", 0, 10)) == N
    with persist.connect(tmp_path) as reopened:
        assert [r["seq"] for r in persist.events(reopened, "role-a", 0, 10)] == [
            1,
            *range(3, N + 1),
        ]


@pytest.mark.parametrize("when", ["before", "after"])
def test_real_process_crash_atomic_commit(tmp_path: Path, when: str) -> None:
    code = """
import os, runpy, sys
from pathlib import Path
from scripts import steward_persist as p
fixture = runpy.run_path(sys.argv[1])
with p.connect(Path(sys.argv[2])) as db:
    p.collect(db, fixture['FakeGitHub'](), fixture['NOW'],
              before_commit=(lambda: os._exit(41)) if sys.argv[3] == 'before' else lambda: None)
    os._exit(42)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            code,
            str(Path(__file__).resolve()),
            str(tmp_path),
            when,
        ],
        check=False,
        timeout=20,
    )
    assert result.returncode == (41 if when == "before" else 42)
    with persist.connect(tmp_path) as db:
        assert len(persist.events(db, None, 0, 100)) == (0 if when == "before" else N)
        assert db.execute("SELECT count(*) FROM anchors").fetchone()[0] == (
            0 if when == "before" else N
        )
        persist.collect(db, FakeGitHub(), NOW + 1)
        assert kinds(db) == ["CREATED"] * N


def test_restart_catchup_downtime(tmp_path: Path) -> None:
    api = FakeGitHub()
    with persist.connect(tmp_path) as db:
        persist.run(db, api, threading.Event(), max_polls=1, clock=lambda: NOW)
    api.rows[1713].extend([comment(1713, 8), comment(1713, 9)])
    with persist.connect(tmp_path) as db:
        persist.run(db, api, threading.Event(), max_polls=1, clock=lambda: NOW + 300)
        assert kinds(db).count("CREATED") == N + 2
        assert "MONITORING_GAP" in kinds(db)
        assert "RECOVERED" in kinds(db)
        assert persist.health(db)["gap"] is None


@pytest.mark.parametrize("failure", ["partial", "drift"])
def test_no_partial_cursor_advance(tmp_path: Path, failure: str) -> None:
    api = FakeGitHub()
    with persist.connect(tmp_path) as db:
        persist.collect(db, api, NOW)
        api.rows[1353].append(comment(1353, 99))
        api.rows[1713].append(comment(1713, 100))
        setattr(api, failure, True)
        with pytest.raises(persist.PollError):
            persist.collect(db, api, NOW + 30)
        assert kinds(db) == ["CREATED"] * N
        assert persist.health(db)["last_success"] == NOW


@pytest.mark.parametrize(
    "reason,minimum",
    [
        ("network_or_cli_failure", 60),
        ("authentication_or_access", 300),
        ("rate_limited", 900),
    ],
)
def test_failure_retry_restart_and_recovery(
    tmp_path: Path, reason: str, minimum: int
) -> None:
    api = FakeGitHub()
    now = NOW
    with persist.connect(tmp_path) as db:
        persist.collect(db, api, now)
        api.err = persist.PollError(reason, minimum)
        persist.run(db, api, threading.Event(), max_polls=1, clock=lambda: now)
        assert persist.health(db)["retry_not_before"] >= now + minimum
        assert persist.health(db)["gap"] == reason
        assert kinds(db).count("MONITORING_GAP") == 1
    api.err = None
    with persist.connect(tmp_path) as db:
        waited = []

        def wait(seconds: float) -> bool:
            nonlocal now
            waited.append(seconds)
            now += seconds
            return False

        persist.run(
            db, api, threading.Event(), max_polls=1, clock=lambda: now, wait=wait
        )
        assert sum(waited) >= minimum
        assert max(waited) <= 30
        assert persist.health(db)["retry_not_before"] is None
        assert "RECOVERED" in kinds(db)


def test_stale_gap_and_complete_poll_time(tmp_path: Path) -> None:
    with persist.connect(tmp_path) as db:
        persist.collect(db, FakeGitHub(), NOW, completed_at=lambda: NOW + 2)
        persist.collect(db, FakeGitHub(), NOW + 120, completed_at=lambda: NOW + 125)
        assert "MONITORING_GAP" in kinds(db)
        assert "RECOVERED" in kinds(db)
        h = persist.health(db)
        assert h["cursor_started"] == NOW + 120
        assert h["last_success"] == h["heartbeat"] == NOW + 125


def test_pagination_and_identical_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    api = persist.GitHub()
    first, second = comment(1353, 1), comment(1353, 2)
    calls: list[list[str]] = []

    def request(args: list[str], timeout: float) -> tuple[Any, dict[str, str]]:
        calls.append(args)
        assert 0 < timeout <= persist.QUERY_TIMEOUT
        assert args[:2] == ["--method", "GET"]
        assert "since=" in args[2]
        if len(calls) == 1:
            return [raw(first)], {
                "link": '<https://api.github.com/repos/example/issues/1353/comments?page=2>; rel="next"'
            }
        return [raw(first), raw(second)], {}

    monkeypatch.setattr(api, "request", request)
    assert api.comments(1353, persist.utc(NOW)) == [first, second]
    assert len(calls) == 2


@pytest.mark.parametrize(
    "variant",
    ["bad_link", "duplicate_edit", "bad_url", "bad_timestamp", "wrong_issue", "bad_id"],
)
def test_invalid_pagination_and_comment(
    monkeypatch: pytest.MonkeyPatch, variant: str
) -> None:
    api = persist.GitHub()
    value = raw(comment(1353, 1))
    if variant == "bad_url":
        value["html_url"] = "https://example.com"
    elif variant == "bad_timestamp":
        value["updated_at"] = "yesterday"
    elif variant == "wrong_issue":
        value["issue_url"] = "https://api.github.com/repos/other/other/issues/1"
    elif variant == "bad_id":
        value["id"] = True
    rows = [value]
    headers = {}
    if variant == "bad_link":
        headers["link"] = '<https://example.com/?page=2>; rel="next"'
    if variant == "duplicate_edit":
        rows.append({**value, "body": "different"})
    monkeypatch.setattr(api, "request", lambda *args: (rows, headers))
    with pytest.raises(persist.PollError):
        api.comments(1353, None)


@pytest.mark.parametrize(
    "status,headers,reason",
    [
        (401, "", "authentication_or_access"),
        (429, "Retry-After: 123\r\n", "rate_limited"),
        (500, "", "github_request_failed"),
    ],
)
def test_transport_failures(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: str, reason: str
) -> None:
    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args[:5] == ["gh", "api", "--hostname", "github.com", "--include"]
        assert args[5:7] == ["--method", "GET"]
        assert kwargs["timeout"] == 20
        return subprocess.CompletedProcess(
            args,
            1,
            f"HTTP/2.0 {status} error\r\n{headers}\r\n{{}}",
            "never log raw stderr",
        )

    monkeypatch.setattr(persist.subprocess, "run", run)
    with pytest.raises(persist.PollError, match=reason) as exc:
        persist.GitHub().comments(1353, None)
    if status == 429:
        assert exc.value.retry_after >= 123


def test_graphql_partial_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    api = persist.GitHub()

    def request(args: list[str]) -> tuple[Any, dict[str, str]]:
        assert args[:4] == ["graphql", "--method", "POST", "-f"]
        assert args[4] == f"query={persist.QUERY}"
        assert "mutation" not in persist.QUERY
        return {"data": {}, "errors": [{"message": "partial response"}]}, {}

    monkeypatch.setattr(api, "request", request)
    with pytest.raises(persist.PollError, match="partial"):
        api.anchors()


def test_network_timeout_and_no_write_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args[5:9] == ["graphql", "--method", "POST", "-f"]
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(persist.subprocess, "run", run)
    with pytest.raises(persist.PollError, match="network"):
        persist.GitHub().anchors()


def test_singleton_real_process(tmp_path: Path) -> None:
    code = "from scripts.steward_persist import singleton; from pathlib import Path; import sys;\nwith singleton(Path(sys.argv[1])): print('acquired')"
    with persist.singleton(tmp_path):
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(tmp_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        assert result.returncode != 0
        assert "collector already active" in result.stderr
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    assert result.stdout.strip() == "acquired"


def test_actual_sigterm_shutdown(tmp_path: Path) -> None:
    # Fake API in a real child process; never contacts GitHub.
    code = """
import runpy,sys,threading,signal
from pathlib import Path
from scripts import steward_persist as p
f=runpy.run_path(sys.argv[1])
stop=threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
with p.singleton(Path(sys.argv[2])), p.connect(Path(sys.argv[2])) as db:
    def wait(seconds):
        print('ready',flush=True)
        return stop.wait(seconds)
    p.run(db, f['FakeGitHub'](), stop, wait=wait)
"""
    child = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-c",
            code,
            str(Path(__file__).resolve()),
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # The child says "ready" after its first poll. Opening the journal earlier can meet
        # it half made, because the child is still writing its tables.
        assert child.stdout is not None
        readable, _, _ = select.select([child.stdout], [], [], 15)
        if not readable:
            pytest.fail("collector did not complete a poll")
        if child.stdout.readline() != "ready\n":
            pytest.fail("child exited before ready")
        with persist.connect(tmp_path) as db:
            assert persist.health(db)["last_success"] is not None
        child.send_signal(signal.SIGTERM)
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, (stdout, stderr)
        with persist.connect(tmp_path) as db:
            assert persist.health(db)["stopped"] == 1
            assert kinds(db)[-1] == "STOPPED"
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)


def test_launch_agent_plist_no_install(tmp_path: Path) -> None:
    value = plistlib.loads(
        persist.launch_agent(
            tmp_path,
            Path(sys.executable),
            Path("/opt/homebrew/bin/gh"),
            Path("/pinned source"),
            "abc",
        )
    )
    assert value["Label"] == persist.LABEL
    assert value["RunAtLoad"] and value["KeepAlive"]
    assert value["ThrottleInterval"] == 30
    assert value["WorkingDirectory"] == "/pinned source"
    assert value["ProgramArguments"][-2:] == ["--expected-source", "abc"]
    assert value["ProgramArguments"][0] == sys.executable


def test_private_state_and_symlink_refusal(tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    assert persist.state_directory(private) == private.resolve()
    (private / "collector.lock").symlink_to(tmp_path / "other")
    with pytest.raises(ValueError, match="symlink"):
        persist.state_directory(private)
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)  # Explicit unsafe fixture, independent of ambient umask.
    with pytest.raises(ValueError, match="private"):
        persist.state_directory(shared)


def test_cli_health_unread_history_ack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Use the actual CLI dispatch with an isolated private database.
    base = ["--state-dir", str(tmp_path)]
    previous = os.umask(0o077)
    try:
        with persist.connect(tmp_path) as db:
            persist.collect(db, FakeGitHub(), NOW)
        assert persist.main([*base, "unread", "--consumer", "a"]) == 0
        assert len(json.loads(capsys.readouterr().out)) == N
        assert persist.main([*base, "ack", "--consumer", "a", "1"]) == 0
        capsys.readouterr()
        assert persist.main([*base, "unread", "--consumer", "b"]) == 0
        assert len(json.loads(capsys.readouterr().out)) == N
        assert persist.main([*base, "history", "--limit", "1"]) == 0
        assert len(json.loads(capsys.readouterr().out)) == 1
        assert persist.main([*base, "health"]) == 0
        assert json.loads(capsys.readouterr().out)["stale"]
        assert persist.main([*base, "anchors"]) == 0
        assert len(json.loads(capsys.readouterr().out)) == N
    finally:
        os.umask(previous)


def test_periodic_full_audit_recovers_old_revision(tmp_path: Path) -> None:
    api = FakeGitHub()
    api.rows[1353].append(comment(1353, 1000))
    with persist.connect(tmp_path) as db:
        persist.collect(db, api, NOW)
        old = api.rows[1353][0]
        api.rows[1353][0] = replace(
            old, body="old revision", updated=persist.utc(NOW + 10)
        )
        persist.collect(db, api, NOW + 30)
        assert "EDITED" not in kinds(db)
        persist.collect(db, api, NOW + persist.AUDIT_SECONDS)
        assert "EDITED" in kinds(db)
        assert persist.stored(db, 1353)[old.id].body == "old revision"


def test_shutdown_blocks_new_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()
    stop.set()

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("network requested after shutdown")

    monkeypatch.setattr(persist.subprocess, "run", forbidden)
    with pytest.raises(persist.PollError, match="shutdown_requested"):
        persist.GitHub(stop=stop).anchors()


def test_rotating_log_retention(tmp_path: Path) -> None:
    import logging.handlers

    handler = logging.handlers.RotatingFileHandler(
        tmp_path / "collector.log", maxBytes=1024, backupCount=2
    )
    try:
        for _ in range(40):
            handler.emit(
                logging.LogRecord(
                    "fixture", logging.WARNING, "", 0, "x" * 200, (), None
                )
            )
    finally:
        handler.close()
    logs = list(tmp_path.glob("collector.log*"))
    assert len(logs) == 3
    assert all(p.stat().st_size <= 1024 for p in logs)


def test_readonly_consumer_cannot_mutate_journal(tmp_path: Path) -> None:
    with persist.connect(tmp_path) as db:
        persist.collect(db, FakeGitHub(), NOW)
    with persist.connect(tmp_path, readonly=True) as db:
        assert len(persist.events(db, None, 0, 100)) == N
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            persist.acknowledge(db, "a", [1], NOW)


@pytest.mark.parametrize("as_module", [False, True])
def test_cli_resolves_canonical_sibling_without_pythonpath(as_module: bool) -> None:
    root = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-E", "-s", "-B"]
    command += (
        ["-m", "scripts.steward_persist"]
        if as_module
        else [str(root / "scripts/steward_persist.py")]
    )
    result = subprocess.run(
        [*command, "--help"],
        cwd=root,
        env={
            k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "MYPYPATH")
        },
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    assert "Persistent, read-only STEWARD" in result.stdout


def test_canonical_supervised_interface_identity() -> None:
    from scripts import steward_tracker_watch as supervised

    assert persist.REPO == supervised.REPO
    assert persist.TRACKERS == supervised.TRACKERS
    assert persist.INTERVAL_SECONDS == supervised.INTERVAL_SECONDS
    assert persist._validate_url is supervised._validate_url
