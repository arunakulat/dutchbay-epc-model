"""Persistent, read-only STEWARD event collection; never execution authority."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib
import json
import logging
import logging.handlers
import math
import os
import plistlib
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import parse_qs, urlparse


class _SupervisedWatcher(Protocol):
    """Typed interface to the unchanged canonical sibling."""

    INTERVAL_SECONDS: float
    REPO: str
    TRACKERS: tuple[int, ...]

    def _validate_url(self, issue: int, url: str) -> str: ...


# scripts/ is a namespace directory, not a regular package. The hosted mypy
# directory gate names its files as top-level modules; importing the same
# sibling statically as scripts.steward_tracker_watch creates a duplicate.
# Resolve the fixed sibling in the actual invocation namespace instead.
_supervised = cast(
    _SupervisedWatcher,
    importlib.import_module(
        f"{__package__}.steward_tracker_watch"
        if __package__
        else "steward_tracker_watch"
    ),
)
INTERVAL_SECONDS = _supervised.INTERVAL_SECONDS
REPO = _supervised.REPO
TRACKERS = _supervised.TRACKERS
_validate_url = _supervised._validate_url

AUDIT_SECONDS = 900  # arch01: operational persist audit interval (seconds)
STALE_SECONDS = 90  # arch01: operational persist lease stale timeout (seconds)
MAX_PAGES = 100  # arch01: operational GitHub API pagination cap
SCAN_TIMEOUT = 120.0  # arch01: operational persist scan timeout (seconds)
QUERY_TIMEOUT = 20.0  # arch01: operational GitHub API query timeout (seconds)
LABEL = "org.dutchbay.steward-persist"
SEMANTIC_HEALTH = "semantic-projection.json"
#: One aliased anchor per tracker in config/trackers.json (#2541 roll-over).
QUERY = (
    'query { repository(owner:"arunakulat",name:"dutchbay-epc-model") {\n'
    + "".join(
        f"t{issue}:issue(number:{issue})"
        "{comments(last:1){totalCount nodes{databaseId updatedAt}}}\n"
        for issue in TRACKERS
    )
    + "}}"
)
LOG = logging.getLogger("steward-persist")


class PollError(RuntimeError):
    """Sanitized diagnostic; raw API output is never logged."""

    def __init__(self, reason: str, retry_after: float = 0) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


def utc(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def stamp(value: object) -> str:
    if not isinstance(value, str):
        raise PollError("invalid_timestamp")
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise PollError("invalid_timestamp") from exc
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise PollError("invalid_integer")
    return value


@dataclass(frozen=True)
class Anchor:
    count: int
    id: int | None
    updated: str | None


@dataclass(frozen=True)
class Comment:
    issue: int
    id: int
    created: str
    updated: str
    url: str
    body: str
    author: str | None

    @property
    def payload(self) -> str:
        return json.dumps(self.__dict__, sort_keys=True, ensure_ascii=False)


def decode_comment(issue: int, value: Any) -> Comment:
    if not isinstance(value, dict):
        raise PollError("invalid_comment")
    ident = integer(value.get("id"), 1)
    url = value.get("html_url")
    if not isinstance(url, str):
        raise PollError("invalid_comment_url")
    try:
        _validate_url(issue, url)
    except ValueError as exc:
        raise PollError("invalid_comment_url") from exc
    if not url.endswith(f"#issuecomment-{ident}"):
        raise PollError("comment_identity_mismatch")
    if value.get("issue_url") != f"https://api.github.com/repos/{REPO}/issues/{issue}":
        raise PollError("comment_issue_mismatch")
    body = value.get("body")
    user = value.get("user")
    author = user.get("login") if isinstance(user, dict) else None
    if not isinstance(body, str) or (
        author is not None and not isinstance(author, str)
    ):
        raise PollError("invalid_comment_content")
    created, updated = stamp(value.get("created_at")), stamp(value.get("updated_at"))
    if updated < created:
        raise PollError("invalid_comment_order")
    return Comment(issue, ident, created, updated, url, body, author)


def response(stdout: str) -> tuple[int, dict[str, str], str]:
    # gh --include emits a status line, headers and the JSON body.
    header, sep, body = stdout.replace("\r\n", "\n").partition("\n\n")
    lines = header.splitlines()
    if not sep or not lines or not lines[0].startswith("HTTP/"):
        raise PollError("invalid_http_response")
    try:
        status = int(lines[0].split()[1])
    except (IndexError, ValueError) as exc:
        raise PollError("invalid_http_status") from exc
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, colon, value = line.partition(":")
        if colon:
            headers[key.lower()] = value.strip()
    return status, headers, body


class GitHub:
    """Fixed GraphQL query and REST GET endpoints, bounded subprocesses."""

    def __init__(self, gh: str = "gh", stop: threading.Event | None = None) -> None:
        self.gh = gh
        self.stop = stop

    def request(
        self, args: list[str], timeout: float = QUERY_TIMEOUT
    ) -> tuple[Any, dict[str, str]]:
        if self.stop is not None and self.stop.is_set():
            raise PollError("shutdown_requested")
        try:
            result = subprocess.run(
                [self.gh, "api", "--hostname", "github.com", "--include", *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env={
                    **os.environ,
                    "GH_PROMPT_DISABLED": "1",
                    "GH_NO_UPDATE_NOTIFIER": "1",
                },
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PollError("network_or_cli_failure") from exc
        if self.stop is not None and self.stop.is_set():
            raise PollError("shutdown_requested")
        status, headers, body = response(result.stdout)
        if status in (403, 429) and (
            status == 429
            or "retry-after" in headers
            or headers.get("x-ratelimit-remaining") == "0"
            or "rate limit" in body.lower()
        ):
            retry = 60.0
            try:
                retry = max(retry, float(headers.get("retry-after", "0")))
                if headers.get("x-ratelimit-remaining") == "0":
                    retry = max(
                        retry, float(headers["x-ratelimit-reset"]) - time.time()
                    )
            except (ValueError, KeyError):
                pass
            if not math.isfinite(retry):
                retry = 3600.0
            raise PollError("rate_limited", retry)
        if status in (401, 403, 404):
            raise PollError("authentication_or_access", 300)
        if status != 200 or result.returncode:
            raise PollError("github_request_failed")
        try:
            return json.loads(body), headers
        except ValueError as exc:
            raise PollError("invalid_json") from exc

    def anchors(self) -> dict[int, Anchor]:
        payload, _ = self.request(
            ["graphql", "--method", "POST", "-f", f"query={QUERY}"]
        )
        try:
            if payload.get("errors"):
                if any(
                    isinstance(error, dict) and error.get("type") == "RATE_LIMITED"
                    for error in payload["errors"]
                ):
                    raise PollError("rate_limited", 60)
                raise PollError("graphql_partial_or_error")
            repo = payload["data"]["repository"]
            found = {}
            for issue in TRACKERS:
                connection = repo[f"t{issue}"]["comments"]
                count = integer(connection["totalCount"])
                nodes = connection["nodes"]
                if not isinstance(nodes, list) or len(nodes) != min(count, 1):
                    raise PollError("incomplete_anchor")
                found[issue] = (
                    Anchor(
                        count,
                        integer(nodes[0]["databaseId"], 1),
                        stamp(nodes[0]["updatedAt"]),
                    )
                    if count
                    else Anchor(0, None, None)
                )
            return found
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise PollError("incomplete_anchor") from exc

    def comments(self, issue: int, since: str | None) -> list[Comment]:
        if issue not in TRACKERS:
            raise PollError("unexpected_tracker")
        deadline = time.monotonic() + SCAN_TIMEOUT
        comments: dict[int, Comment] = {}
        for page in range(1, MAX_PAGES + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PollError("pagination_deadline")
            endpoint = f"repos/{REPO}/issues/{issue}/comments?per_page=100&page={page}"
            if since is not None:
                endpoint += f"&since={stamp(since)}"
            rows, headers = self.request(
                ["--method", "GET", endpoint], min(QUERY_TIMEOUT, remaining)
            )
            if not isinstance(rows, list) or len(rows) > 100:
                raise PollError("invalid_page")
            for row in rows:
                comment = decode_comment(issue, row)
                previous = comments.get(comment.id)
                if previous is not None and previous != comment:
                    raise PollError("inconsistent_duplicate")
                comments[comment.id] = comment
            links = headers.get("link", "")
            if 'rel="next"' not in links:
                return sorted(comments.values(), key=lambda c: (c.created, c.id))
            next_links = [
                item.strip() for item in links.split(",") if 'rel="next"' in item
            ]
            if len(next_links) != 1 or not next_links[0].startswith("<"):
                raise PollError("invalid_pagination_link")
            target = urlparse(next_links[0][1:].split(">", 1)[0])
            if (
                target.scheme != "https"
                or target.netloc != "api.github.com"
                or parse_qs(target.query).get("page") != [str(page + 1)]
            ):
                raise PollError("invalid_pagination_link")
            if not rows:
                raise PollError("empty_intermediate_page")
        raise PollError("pagination_bound")


SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, issue INTEGER,
 observed REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS comments(
 issue INTEGER NOT NULL, id INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(issue,id));
CREATE TABLE IF NOT EXISTS anchors(
 issue INTEGER PRIMARY KEY, count INTEGER NOT NULL, id INTEGER, updated TEXT);
CREATE TABLE IF NOT EXISTS acknowledgements(
 consumer TEXT NOT NULL, seq INTEGER NOT NULL REFERENCES events(seq),
 acknowledged REAL NOT NULL, PRIMARY KEY(consumer,seq));
CREATE TABLE IF NOT EXISTS health(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), heartbeat REAL,
 last_success REAL, last_audit REAL, gap TEXT, stopped INTEGER NOT NULL,
 cursor_started REAL, retry_not_before REAL, collector_pid INTEGER);
INSERT OR IGNORE INTO health VALUES(1,NULL,NULL,NULL,NULL,1,NULL,NULL,NULL);
"""


def state_directory(directory: Path) -> Path:
    directory = directory.expanduser().resolve()
    if directory.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("state must be outside the source tree")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise ValueError("state directory must be private and owned by service user")
    for name in (
        "collector.lock",
        "events.sqlite3",
        "events.sqlite3-wal",
        "events.sqlite3-shm",
        "collector.log",
        SEMANTIC_HEALTH,
        *(f"collector.log.{i}" for i in range(1, 11)),
    ):
        candidate = directory / name
        if candidate.is_symlink():
            raise ValueError("state file must not be a symlink")
        if candidate.exists():
            info = candidate.stat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise ValueError("state file must be private and regular")
    return directory


@contextlib.contextmanager
def singleton(directory: Path) -> Iterator[None]:
    with (directory / "collector.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("collector already active") from exc
        yield


@contextlib.contextmanager
def connect(directory: Path, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    journal = directory / "events.sqlite3"
    db = (
        sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        if readonly
        else sqlite3.connect(journal, timeout=10)
    )
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1) or (readonly and version != 1):
            raise ValueError("unsupported journal schema")
        if not readonly:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            if version == 0:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone():
                    raise ValueError("unversioned journal must not be overwritten")
                db.executescript(
                    "BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=1;\nCOMMIT;"
                )
        yield db
    finally:
        db.close()


def emit(
    db: sqlite3.Connection, kind: str, issue: int | None, now: float, payload: str
) -> None:
    db.execute(
        "INSERT INTO events(kind,issue,observed,payload) VALUES(?,?,?,?)",
        (kind, issue, now, payload),
    )


def health(db: sqlite3.Connection) -> dict[str, Any]:
    row = db.execute("SELECT * FROM health WHERE singleton=1").fetchone()
    return dict(row)


def stored(db: sqlite3.Connection, issue: int) -> dict[int, Comment]:
    return {
        row["id"]: Comment(**json.loads(row["payload"]))
        for row in db.execute("SELECT id,payload FROM comments WHERE issue=?", (issue,))
    }


def matching(rows: dict[int, Comment], anchor: Anchor) -> bool:
    if len(rows) != anchor.count:
        return False
    if not rows:
        return anchor == Anchor(0, None, None)
    latest = max(rows.values(), key=lambda c: (c.created, c.id))
    return latest.id == anchor.id and latest.updated == anchor.updated


def collect(
    db: sqlite3.Connection,
    api: GitHub,
    now: float,
    *,
    force_full: bool = False,
    before_commit: Callable[[], None] = lambda: None,
    completed_at: Callable[[], float] | None = None,
) -> None:
    """Network outside transaction; all three observed cursors commit together."""
    old_health = health(db)
    old = {issue: stored(db, issue) for issue in TRACKERS}
    full = (
        force_full
        or old_health["last_audit"] is None
        or now - old_health["last_audit"] >= AUDIT_SECONDS
        or old_health["cursor_started"] is None
        or now < old_health["cursor_started"]
    )
    first = api.anchors()
    if set(first) != set(TRACKERS):
        raise PollError("incomplete_snapshot")

    def read(issue: int) -> tuple[int, dict[int, Comment], bool]:
        watermark = max((c.updated for c in old[issue].values()), default=None)
        since = None
        if not full and watermark is not None:
            remote_time = (
                dt.datetime.strptime(watermark, "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=dt.timezone.utc)
                .timestamp()
            )
            since = utc(max(0, remote_time - 120))
        delta = {c.id: c for c in api.comments(issue, since)}
        if any(c.issue != issue for c in delta.values()):
            raise PollError("comment_issue_mismatch")
        combined = delta if full else {**old[issue], **delta}
        audited = full
        if not matching(combined, first[issue]) and not full:
            combined = {c.id: c for c in api.comments(issue, None)}
            audited = True
        if not matching(combined, first[issue]):
            raise PollError("incomplete_or_changed_pagination")
        return issue, combined, audited

    with ThreadPoolExecutor(max_workers=len(TRACKERS)) as pool:
        observed = list(pool.map(read, TRACKERS))
    if api.anchors() != first:
        raise PollError("anchor_changed_during_scan")

    completed = now if completed_at is None else completed_at()
    with db:
        if (
            old_health["last_success"] is not None
            and completed - old_health["last_success"] > STALE_SECONDS
            and old_health["gap"] is None
        ):
            emit(
                db,
                "MONITORING_GAP",
                None,
                completed,
                json.dumps({"reason": "stale_poll_interval"}),
            )
            emit(
                db,
                "RECOVERED",
                None,
                completed,
                json.dumps({"prior": "stale_poll_interval"}),
            )
        for issue, rows, _ in observed:
            previous = old[issue]
            prior_anchor = db.execute(
                "SELECT id FROM anchors WHERE issue=?", (issue,)
            ).fetchone()
            if (
                prior_anchor
                and prior_anchor["id"] is not None
                and prior_anchor["id"] not in rows
            ):
                emit(
                    db,
                    "ANCHOR_MISSING",
                    issue,
                    now,
                    json.dumps({"id": prior_anchor["id"]}),
                )
            for ident in sorted(previous.keys() - rows.keys()):
                emit(db, "DELETED_OR_HIDDEN", issue, now, previous[ident].payload)
                db.execute(
                    "DELETE FROM comments WHERE issue=? AND id=?", (issue, ident)
                )
            for ident, comment in sorted(rows.items()):
                prev = previous.get(ident)
                if prev != comment:
                    emit(
                        db,
                        "CREATED" if prev is None else "EDITED",
                        issue,
                        now,
                        comment.payload,
                    )
                    db.execute(
                        "INSERT INTO comments VALUES(?,?,?) ON CONFLICT(issue,id) DO UPDATE SET payload=excluded.payload",
                        (issue, ident, comment.payload),
                    )
            anchor = first[issue]
            db.execute(
                "INSERT INTO anchors VALUES(?,?,?,?) ON CONFLICT(issue) DO UPDATE SET count=excluded.count,id=excluded.id,updated=excluded.updated",
                (issue, anchor.count, anchor.id, anchor.updated),
            )
        if old_health["gap"] is not None:
            emit(db, "RECOVERED", None, now, json.dumps({"prior": old_health["gap"]}))
        db.execute(
            "UPDATE health SET heartbeat=?,last_success=?,last_audit=?,gap=NULL,stopped=0,cursor_started=?,retry_not_before=NULL WHERE singleton=1",
            (
                completed,
                completed,
                (
                    completed
                    if all(a for _, _, a in observed)
                    else old_health["last_audit"]
                ),
                now,
            ),
        )
        before_commit()


def failure(
    db: sqlite3.Connection, now: float, reason: str, retry_not_before: float
) -> None:
    with db:
        old = health(db)
        if old["gap"] != reason:
            emit(db, "MONITORING_GAP", None, now, json.dumps({"reason": reason}))
        db.execute(
            "UPDATE health SET heartbeat=?,gap=?,stopped=0,retry_not_before=? WHERE singleton=1",
            (now, reason, retry_not_before),
        )


def lifecycle(db: sqlite3.Connection, stop: bool, now: float) -> None:
    with db:
        old = health(db)
        if (
            not stop
            and old["last_success"] is not None
            and now - old["last_success"] > STALE_SECONDS
        ):
            emit(
                db,
                "MONITORING_GAP",
                None,
                now,
                json.dumps({"reason": "downtime", "last_success": old["last_success"]}),
            )
            db.execute("UPDATE health SET gap='downtime' WHERE singleton=1")
        emit(
            db,
            "STOPPED" if stop else "STARTED",
            None,
            now,
            json.dumps({"service": LABEL, "pid": os.getpid()}),
        )
        db.execute(
            "UPDATE health SET heartbeat=?,stopped=?,collector_pid=? WHERE singleton=1",
            (now, int(stop), None if stop else os.getpid()),
        )


def _sibling(name: str) -> Any:
    """Import a fixed scripts/ sibling in the actual invocation namespace."""
    return importlib.import_module(f"{__package__}.{name}" if __package__ else name)


def semantic_paths(
    directory: Path, history: Path | None, general: Path | None
) -> tuple[Path, Path] | None:
    """Validate the optional post-commit projection targets (both or neither)."""
    if history is None and general is None:
        return None
    if history is None or general is None:
        raise ValueError("semantic projection needs both history and registry")
    if not (history.is_absolute() and general.is_absolute()):
        raise ValueError("absolute semantic paths required")
    journal = (directory / "events.sqlite3").resolve()
    targets = {journal, history.resolve(), general.resolve()}
    if len(targets) != 3:
        raise ValueError("semantic paths must be distinct from the journal")
    return history, general


def semantic_projection(
    directory: Path, history: Path, general: Path
) -> Callable[[], dict[str, Any]]:
    """Collector-side call of the #2596 post-commit API (no ACK, no dispatch).

    Public trackers come from config/trackers.json (every lineage, predecessors
    included); the restricted tracker from the registry's lane map. The trusted
    callback rebuilds and then verifies the **general** registry only.
    """
    ingest = _sibling("steward_semantic_ingest")
    registry = _sibling("steward_registry")
    lineage = _sibling("tracker_lineage")
    (restricted,) = registry.PRIVATE_TRACKERS
    public = tuple(lineage.load_registry().all_trackers())

    def refresh_general() -> None:
        registry.build(history, general, "general")
        with contextlib.closing(registry.ro(general)) as c:
            registry.verify(c, "general")

    def project() -> dict[str, Any]:
        return cast(
            dict[str, Any],
            ingest.post_commit(
                directory / "events.sqlite3",
                history,
                public_trackers=public,
                restricted_tracker=int(restricted),
                refresh_general=refresh_general,
            ),
        )

    return project


def _write_private(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def after_commit(
    directory: Path, project: Callable[[], dict[str, Any]], now: float
) -> bool:
    """Run the separate projection stage; its failure never touches collector health.

    Only sanitized fields are kept: a status, the time and the exception class.
    No comment body, path or raw error text is logged or stored.
    """
    path = directory / SEMANTIC_HEALTH
    try:
        result = project()
    except Exception as exc:  # isolated stage: any failure is retried next cycle
        reason = type(exc).__name__
        LOG.warning("semantic_projection_failure reason=%s", reason)
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = {}
        last_ok = previous.get("last_success") if isinstance(previous, dict) else None
        _write_private(
            path,
            {
                "status": "RETRY",
                "attempted": utc(now),
                "reason": reason,
                "last_success": last_ok,
            },
        )
        return False
    _write_private(
        path,
        {
            "status": "OK",
            "attempted": utc(now),
            "last_success": utc(now),
            "general_registry_refreshed": bool(
                result.get("general_registry_refreshed")
            ),
        },
    )
    return True


def run(
    db: sqlite3.Connection,
    api: GitHub,
    stop: threading.Event,
    *,
    max_polls: int | None = None,
    clock: Callable[[], float] = time.time,
    wait: Callable[[float], bool] | None = None,
    project: Callable[[], dict[str, Any]] | None = None,
    state: Path | None = None,
) -> None:
    lifecycle(db, False, clock())
    if project is not None:
        if state is None:
            raise ValueError("semantic projection needs the state directory")
        # Startup replay against the already committed journal (refused, and
        # recorded for retry, until a consistent collection has committed).
        after_commit(state, project, clock())
    count = errors = 0
    first = True
    pause = wait or stop.wait
    try:
        while not stop.is_set() and (max_polls is None or count < max_polls):
            retry = health(db)["retry_not_before"]
            while retry is not None and retry > clock() and not stop.is_set():
                with db:
                    db.execute(
                        "UPDATE health SET heartbeat=? WHERE singleton=1", (clock(),)
                    )
                if pause(min(30.0, retry - clock())):
                    stop.set()
                    break
            if stop.is_set():
                break
            start = time.monotonic()
            delay = INTERVAL_SECONDS
            retry_delay = False
            try:
                collect(db, api, clock(), force_full=first, completed_at=clock)
                first = False
                errors = 0
                if project is not None and state is not None:
                    after_commit(state, project, clock())
            except PollError as exc:
                if stop.is_set():
                    break
                errors += 1
                delay = max(min(300.0, 30.0 * 2 ** min(errors, 4)), exc.retry_after)
                failure(db, clock(), str(exc), clock() + delay)
                retry_delay = True
                LOG.warning("poll_failure reason=%s retry_seconds=%s", exc, delay)
            count += 1
            if max_polls is not None and count >= max_polls:
                break
            # The persisted retry deadline is honored even after restart; no retry burst.
            if not retry_delay and pause(max(0.0, delay - (time.monotonic() - start))):
                break
    finally:
        lifecycle(db, True, clock())


def events(
    db: sqlite3.Connection, consumer: str | None, after: int, limit: int
) -> list[dict[str, Any]]:
    sql = "SELECT e.* FROM events e WHERE e.seq>?"
    args: list[Any] = [after]
    if consumer is not None:
        sql += " AND NOT EXISTS(SELECT 1 FROM acknowledgements a WHERE a.seq=e.seq AND a.consumer=?)"
        args.append(consumer)
    args.append(limit)
    return [dict(row) for row in db.execute(sql + " ORDER BY e.seq LIMIT ?", args)]


def acknowledge(
    db: sqlite3.Connection, consumer: str, ids: list[int], now: float
) -> None:
    with db:
        for ident in ids:
            if (
                db.execute("SELECT 1 FROM events WHERE seq=?", (ident,)).fetchone()
                is None
            ):
                raise ValueError("unknown event")
            db.execute(
                "INSERT OR IGNORE INTO acknowledgements VALUES(?,?,?)",
                (consumer, ident, now),
            )


def source_digest() -> str:
    """Pin every file the collector executes or reads as configuration.

    Includes the post-commit projection siblings and the tracker registry, so a
    pinned LaunchAgent refuses a release whose projection or lineage changed.
    """
    digest = hashlib.sha256()
    here = Path(__file__)
    for path in (
        *(
            here.with_name(name)
            for name in (
                "steward_persist.py",
                "steward_tracker_watch.py",
                "steward_semantic_ingest.py",
                "steward_registry.py",
                "steward_volume.py",
                "tracker_lineage.py",
            )
        ),
        here.resolve().parents[1] / "config" / "trackers.json",
    ):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def launch_agent(
    directory: Path,
    python: Path,
    gh: Path,
    source: Path,
    digest: str,
    *,
    semantic: tuple[Path, Path] | None = None,
) -> bytes:
    if not all(p.is_absolute() for p in (directory, python, gh, source)):
        raise ValueError("absolute paths required")
    extra = (
        []
        if semantic is None
        else [
            "--semantic-history",
            str(semantic[0]),
            "--general-registry",
            str(semantic[1]),
        ]
    )
    return plistlib.dumps(
        {
            "Label": LABEL,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 30,
            "ExitTimeOut": 45,
            "ProgramArguments": [
                str(python),
                "-E",
                "-s",
                "-B",
                "-m",
                "scripts.steward_persist",
                "--state-dir",
                str(directory),
                "--gh",
                str(gh),
                "run",
                "--expected-source",
                digest,
                *extra,
            ],
            "WorkingDirectory": str(source),
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": "/dev/null",
            "EnvironmentVariables": {
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "GH_PROMPT_DISABLED": "1",
            },
        }
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--gh", default="gh")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("run")
    serve.add_argument("--expected-source")
    serve.add_argument("--log-bytes", type=int, default=1_000_000)
    serve.add_argument("--log-backups", type=int, default=3)
    serve.add_argument("--semantic-history", type=Path)
    serve.add_argument("--general-registry", type=Path)
    for name in ("unread", "history"):
        command = commands.add_parser(name)
        if name == "unread":
            command.add_argument("--consumer", required=True)
        command.add_argument("--after", type=int, default=0)
        command.add_argument("--limit", type=int, default=100)
    ack = commands.add_parser("ack")
    ack.add_argument("--consumer", required=True)
    ack.add_argument("ids", type=int, nargs="+")
    commands.add_parser("health")
    commands.add_parser("anchors")
    commands.add_parser("source-digest")
    plist = commands.add_parser("launch-agent")
    plist.add_argument("--python", type=Path, required=True)
    plist.add_argument("--source", type=Path, required=True)
    plist.add_argument("--semantic-history", type=Path)
    plist.add_argument("--general-registry", type=Path)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        directory = state_directory(args.state_dir)
        if args.command == "source-digest":
            print(source_digest())
            return 0
        if args.command == "launch-agent":
            if args.source.resolve() != Path(__file__).resolve().parents[1]:
                raise ValueError("source must match this verified checkout")
            if not args.python.is_file() or not Path(args.gh).is_file():
                raise ValueError("verified executable paths required")
            sys.stdout.buffer.write(
                launch_agent(
                    directory,
                    args.python,
                    Path(args.gh),
                    args.source,
                    source_digest(),
                    semantic=semantic_paths(
                        directory, args.semantic_history, args.general_registry
                    ),
                )
            )
            return 0
        if args.command == "run":
            if args.expected_source and args.expected_source != source_digest():
                raise ValueError("pinned source digest mismatch")
            if (
                not 1024 <= args.log_bytes <= 10_000_000
                or not 1 <= args.log_backups <= 10
            ):
                raise ValueError("invalid log bounds")
            targets = semantic_paths(
                directory, args.semantic_history, args.general_registry
            )
            project = semantic_projection(directory, *targets) if targets else None
            stop = threading.Event()

            def halt(signum: int, frame: object) -> None:
                stop.set()

            old = {s: signal.signal(s, halt) for s in (signal.SIGINT, signal.SIGTERM)}
            try:
                with singleton(directory), connect(directory) as db:
                    handler = logging.handlers.RotatingFileHandler(
                        directory / "collector.log",
                        maxBytes=args.log_bytes,
                        backupCount=args.log_backups,
                    )
                    handler.setFormatter(
                        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
                    )
                    LOG.addHandler(handler)
                    LOG.setLevel(logging.INFO)
                    LOG.propagate = False
                    LOG.info("collector_started")
                    try:
                        run(
                            db,
                            GitHub(args.gh, stop),
                            stop,
                            project=project,
                            state=directory,
                        )
                    finally:
                        LOG.info("collector_stopped")
                        LOG.removeHandler(handler)
                        handler.close()
            finally:
                for sig, previous in old.items():
                    signal.signal(sig, previous)
            return 0
        if not (directory / "events.sqlite3").is_file():
            raise ValueError("collector journal not initialized")
        with connect(directory, readonly=args.command != "ack") as db:
            data: Any
            if args.command == "health":
                data = health(db)
                data["stale"] = (
                    data["stopped"] != 0
                    or data["gap"] is not None
                    or data["last_success"] is None
                    or time.time() - data["last_success"] > STALE_SECONDS
                )
                # Reported beside, never folded into, collector staleness.
                semantic = directory / SEMANTIC_HEALTH
                if semantic.is_file():
                    try:
                        data["semantic_projection"] = json.loads(
                            semantic.read_text(encoding="utf-8")
                        )
                    except ValueError:
                        data["semantic_projection"] = {"status": "UNREADABLE"}
            elif args.command == "anchors":
                data = [
                    dict(row)
                    for row in db.execute("SELECT * FROM anchors ORDER BY issue")
                ]
            elif args.command == "ack":
                if not args.consumer.strip():
                    raise ValueError("empty consumer")
                acknowledge(db, args.consumer, args.ids, time.time())
                data = {"acknowledged": args.ids, "consumer": args.consumer}
            else:
                if not 1 <= args.limit <= 1000 or args.after < 0:
                    raise ValueError("invalid event bounds")
                consumer = getattr(args, "consumer", None)
                if consumer is not None and not consumer.strip():
                    raise ValueError("empty consumer")
                data = events(db, consumer, args.after, args.limit)
            print(json.dumps(data, ensure_ascii=False, sort_keys=True))
        return 0
    except (ValueError, OSError, sqlite3.Error, PollError):
        print(
            "STEWARD-PERSIST: operation refused; inspect local health and configuration",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
