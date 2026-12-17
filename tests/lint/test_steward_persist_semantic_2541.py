"""Collector post-commit semantic projection (#2541/7817812555, API from #2596).

The projection is a separate stage: its failure is recorded privately and
retried, never marks the raw collector unhealthy and never acknowledges any
consumer. Real SQLite journal, history and general-registry files throughout.
"""

from __future__ import annotations

import json
import logging
import plistlib
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from scripts import steward_persist as persist
from scripts import steward_registry as registry
from scripts import tracker_lineage
from tests.lint.test_steward_persist import FakeGitHub
from tests.lint.test_steward_semantic_ingest import emit, fixture

NOW = 1796600000.0
PUBLIC = tuple(tracker_lineage.load_registry().all_trackers())


def _state(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A collector state dir whose journal and history are the #2596 fixtures."""
    journal, history = fixture(tmp_path)
    with sqlite3.connect(journal) as j:
        j.execute("DELETE FROM anchors")  # the #2596 fixture's 10/11 lineage
        for issue in PUBLIC:
            j.execute("INSERT OR IGNORE INTO anchors VALUES(?,0,NULL,NULL)", (issue,))
    return journal.parent, history, journal.parent / "general.sqlite3"


def _semantic(directory: Path) -> dict[str, Any]:
    data = json.loads((directory / persist.SEMANTIC_HEALTH).read_text())
    assert isinstance(data, dict)
    return data


def test_real_projection_and_general_registry(tmp_path: Path) -> None:
    directory, history, general = _state(tmp_path)
    tracker = PUBLIC[-1]
    seq = emit(directory / "events.sqlite3", tracker, 1, "public text", 1, "CREATED")
    project = persist.semantic_projection(directory, history, general)
    assert persist.after_commit(directory, project, NOW) is True
    record = _semantic(directory)
    assert record["status"] == "OK" and record["general_registry_refreshed"] is True
    assert (directory / persist.SEMANTIC_HEALTH).stat().st_mode & 0o077 == 0
    with sqlite3.connect(history) as h:
        assert h.execute(
            "SELECT count(*) FROM sources WHERE tracker=?", (str(tracker),)
        ).fetchone() == (1,)
    with sqlite3.connect(general) as g:
        g.row_factory = sqlite3.Row
        assert registry.verify(g, "general")["lane"] == "general"
        trackers = {r[0] for r in g.execute("SELECT DISTINCT tracker FROM evidence")}
    assert "84" not in trackers  # restricted source never reaches the general lane
    # Idempotent second cycle: no new source versions, registry still verified.
    assert persist.after_commit(directory, project, NOW + 60) is True
    with sqlite3.connect(directory / "events.sqlite3") as j:
        assert j.execute("SELECT count(*) FROM acknowledgements").fetchone() == (0,)
        assert j.execute("SELECT max(seq) FROM events").fetchone() == (seq,)


def test_failure_is_isolated_sanitized_and_keeps_last_success(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    directory = tmp_path.resolve()
    persist.after_commit(directory, lambda: {}, NOW)

    def broken() -> dict[str, Any]:
        raise OSError("/private/path secret comment body")

    with caplog.at_level(logging.WARNING, logger="steward-persist"):
        assert persist.after_commit(directory, broken, NOW + 30) is False
    record = _semantic(directory)
    assert record == {
        "status": "RETRY",
        "attempted": persist.utc(NOW + 30),
        "reason": "OSError",
        "last_success": persist.utc(NOW),
    }
    text = caplog.text + json.dumps(record)
    assert "secret" not in text and "/private" not in text
    # An unreadable earlier record does not stop the next failure being recorded.
    (directory / persist.SEMANTIC_HEALTH).write_text("{not json")
    assert persist.after_commit(directory, broken, NOW + 60) is False
    assert _semantic(directory)["last_success"] is None


def test_run_projects_at_startup_and_after_each_commit(tmp_path: Path) -> None:
    directory = tmp_path.resolve()
    calls: list[int] = []

    def flaky() -> dict[str, Any]:
        calls.append(len(calls))
        if len(calls) < 3:  # startup refusal and the first retry both fail
            raise ValueError("anchors not initialized")
        return {"general_registry_refreshed": True}

    with persist.connect(directory) as db:
        persist.run(
            db,
            FakeGitHub(),
            threading.Event(),
            max_polls=3,
            clock=lambda: NOW,
            wait=lambda _s: False,
            project=flaky,
            state=directory,
        )
        status = persist.health(db)
    assert len(calls) == 4  # startup + one per successful collection
    assert status["gap"] is None and status["retry_not_before"] is None
    assert status["last_success"] is not None
    assert _semantic(directory)["status"] == "OK"


def test_projection_skipped_when_collection_fails(tmp_path: Path) -> None:
    directory = tmp_path.resolve()
    api = FakeGitHub()
    api.err = persist.PollError("synthetic_transport")
    calls: list[int] = []
    with persist.connect(directory) as db:
        persist.run(
            db,
            api,
            threading.Event(),
            max_polls=1,
            clock=lambda: NOW,
            wait=lambda _s: False,
            project=lambda: calls.append(1) or {},
            state=directory,
        )
    assert calls == [1]  # startup only; nothing new was committed


def test_run_requires_state_with_projection(tmp_path: Path) -> None:
    with persist.connect(tmp_path.resolve()) as db, pytest.raises(ValueError):
        persist.run(db, FakeGitHub(), threading.Event(), max_polls=1, project=dict)


def test_semantic_paths_validation(tmp_path: Path) -> None:
    d = tmp_path.resolve()
    assert persist.semantic_paths(d, None, None) is None
    pair = (d / "h.sqlite3", d / "g.sqlite3")
    assert persist.semantic_paths(d, *pair) == pair
    for history, general in (
        (pair[0], None),
        (None, pair[1]),
        (Path("rel.sqlite3"), pair[1]),
        (pair[0], pair[0]),
        (d / "events.sqlite3", pair[1]),
    ):
        with pytest.raises(ValueError):
            persist.semantic_paths(d, history, general)


def test_launch_agent_carries_semantic_options(tmp_path: Path) -> None:
    d = tmp_path.resolve()
    args = (d, Path("/usr/bin/python3"), Path("/usr/bin/gh"), d, "digest")
    plain = plistlib.loads(persist.launch_agent(*args))["ProgramArguments"]
    assert "--semantic-history" not in plain
    pair = (d / "h.sqlite3", d / "g.sqlite3")
    extended = plistlib.loads(persist.launch_agent(*args, semantic=pair))
    tail = extended["ProgramArguments"][-4:]
    assert tail == [
        "--semantic-history",
        str(pair[0]),
        "--general-registry",
        str(pair[1]),
    ]


def test_cli_health_reports_projection_beside_staleness(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path.resolve()
    directory.chmod(0o700)
    with persist.connect(directory) as db:
        persist.collect(db, FakeGitHub(), NOW)
    (directory / "events.sqlite3").chmod(0o600)  # main() runs under umask 077
    persist.after_commit(directory, lambda: {}, NOW)
    assert persist.main(["--state-dir", str(directory), "health"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["semantic_projection"]["status"] == "OK"
    (directory / persist.SEMANTIC_HEALTH).write_text("{broken")
    assert persist.main(["--state-dir", str(directory), "health"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["semantic_projection"] == {"status": "UNREADABLE"}
    assert second["stale"] == first["stale"]  # projection never changes staleness


def test_cli_run_refuses_half_configured_projection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path.resolve()
    code = persist.main(
        [
            "--state-dir",
            str(directory),
            "run",
            "--semantic-history",
            str(directory / "h.sqlite3"),
        ]
    )
    assert code == 2
    assert "operation refused" in capsys.readouterr().err
