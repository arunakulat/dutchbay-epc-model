"""Host-local read-only STEWARD ACK watchdog; never dispatches or grants custody."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import logging
import os
import plistlib
import pwd
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import backup, launch, recovery
from .config import Config, private_dir

KINDS = ("CREATED", "EDITED", "DELETED_OR_HIDDEN", "ANCHOR_MISSING")
ACK_WARN = 180
ACK_ESCALATE = 600
COOLDOWN = 1800
STALE = 90
LABEL = "org.dutchbay.steward-dispatch"


def snapshot(cfg: Config, now: float) -> dict[str, Any]:
    journal = cfg.journal_dir / "events.sqlite3"
    if journal.is_symlink() or not journal.is_file():
        raise ValueError("journal missing or symlink")
    with closing(
        sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        h = db.execute(
            "SELECT stopped,gap,last_success,retry_not_before,heartbeat FROM health WHERE singleton=1"
        ).fetchone()
        started = db.execute(
            "SELECT observed FROM events WHERE kind='STARTED' ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        latest = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        if latest < cfg.monitor_after:
            raise ValueError("journal watermark regressed")
        bridge = cfg.journal_dir / "epoch-bridge.json"
        checkpoint = cfg.camp_dir / "steward-delta.json"
        if any(p.is_symlink() or not p.is_file() for p in (bridge, checkpoint)):
            raise ValueError("continuity inputs missing or symlink")
        identity = backup.identity(journal)
        if json.loads(bridge.read_bytes())["identity"] != identity:
            raise ValueError("epoch identity mismatch")
        recovery.verify_prefix(db, json.loads(checkpoint.read_bytes()), identity)
        fresh = bool(
            h
            and started
            and h[0] == 0
            and h[1] is None
            and h[2] is not None
            and h[2] >= started[0]
            and 0 <= now - h[2] <= STALE
        )
        result = {
            "observed_at": now,
            "journal_max_seq": latest,
            "monitor_after": cfg.monitor_after,
            "collector_fresh": fresh,
            "collector_last_success": h[2] if h else None,
            "collector_retry_not_before": h[3] if h else None,
            "collector_state": (
                "FRESH"
                if fresh
                else (
                    "BOUNDED_RETRY"
                    if h
                    and not h[0]
                    and h[3] is not None
                    and h[1]
                    in (
                        "anchor_changed_during_scan",
                        "incomplete_or_changed_pagination",
                        "pagination_deadline",
                        "incomplete_snapshot",
                    )
                    and h[4] is not None
                    and 0 <= now - h[4] <= STALE
                    and now <= h[3] <= now + 300
                    else "UNHEALTHY"
                )
            ),
            "roles": {},
        }
        for role in cfg.roles:
            count, first, last, oldest = db.execute(
                "SELECT COUNT(*),MIN(e.seq),MAX(e.seq),MIN(e.observed) FROM events e "
                "WHERE e.seq>? AND e.kind IN (?,?,?,?) AND e.issue IN (?,?,?) "
                "AND NOT EXISTS (SELECT 1 FROM acknowledgements a WHERE a.consumer=? AND a.seq=e.seq)",
                (cfg.monitor_after, *KINDS, *cfg.tracker_ids, role),
            ).fetchone()
            ack = db.execute(
                "SELECT MAX(seq) FROM acknowledgements WHERE consumer=?", (role,)
            ).fetchone()[0]
            age = max(0, int(now - oldest)) if oldest is not None else 0
            status = (
                "COLLECTOR_UNHEALTHY"
                if not fresh
                else (
                    "OVERDUE"
                    if count and age >= ACK_ESCALATE
                    else (
                        "ACK_DELAY"
                        if count and age >= ACK_WARN
                        else "PENDING"
                        if count
                        else "CLEAR"
                    )
                )
            )
            result["roles"][role] = {
                "unread": count,
                "first_seq": first,
                "last_seq": last,
                "oldest_age_seconds": age,
                "last_ack_seq": ack,
                "status": status,
            }
        db.rollback()
    return result


def service_loaded(label: str) -> bool:
    return (
        subprocess.run(
            ["/bin/launchctl", "print", f"gui/{os.getuid()}/{label}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).returncode
        == 0
    )


def controls(cfg: Config, now: float) -> dict[str, Any]:
    paths = (
        cfg.journal_dir,
        cfg.journal_dir / "events.sqlite3",
        cfg.journal_dir / "epoch-bridge.json",
        cfg.collector_plist,
    )
    if sys.platform != "darwin":
        raise ValueError("launchd and ACL checks require macOS")
    guards = {
        p.name: launch.guard_present(p, pwd.getpwuid(os.getuid()).pw_name)
        for p in paths
    }
    health = "UNKNOWN"
    try:
        s = json.loads((cfg.local_backup / "status.json").read_bytes())
        finished = dt.datetime.fromisoformat(s["finished"]).timestamp()
        if s["status"] == "OK" and 0 <= now - finished <= 1800:
            backup.check_mount(cfg)
            a = cfg.local_backup / s["local"] / "manifest.json"
            b = cfg.external_backup / s["external"] / "manifest.json"
            if not backup.NAME.fullmatch(s["local"]) or s["local"] != s["external"]:
                raise ValueError("unexpected snapshot identity")
            health = (
                "OK"
                if not a.is_symlink()
                and not b.is_symlink()
                and backup.digest(a) == backup.digest(b)
                else "FAILED"
            )
        else:
            health = "FAILED"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        health = "FAILED"
    return {
        "guards": guards,
        "collector_loaded": service_loaded("org.dutchbay.steward-persist"),
        "backup_status": health,
    }


def read_state(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ValueError("state symlink")
    if not path.exists():
        return {}
    return dict(json.loads(path.read_text()))


def write_state(path: Path, value: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".watchdog-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        backup.syncdir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def alert_decisions(
    report: dict[str, Any], old: dict[str, Any], now: float
) -> tuple[dict[str, Any], list[str]]:
    # Suppress duplicates for 30 min per condition, allow severity escalation.
    history = dict(old.get("alerts", {}))
    conditions = {}
    if (
        report.get("collector_state") != "BOUNDED_RETRY"
        and not report["collector_fresh"]
    ):
        conditions["collector"] = "UNHEALTHY"
    else:
        for role, data in report["roles"].items():
            if data["status"] in ("ACK_DELAY", "OVERDUE"):
                conditions[role] = data["status"]
        if conditions and not report["dispatcher_loaded"]:
            conditions["dispatcher"] = "NOT_LOADED"
    if report.get("guards") and not all(report["guards"].values()):
        conditions["deletion_guard"] = "MISSING"
    if report.get("collector_loaded") is False:
        conditions["collector_service"] = "NOT_LOADED"
    if report.get("backup_status") == "FAILED":
        conditions["backup"] = "FAILED"
    messages = []
    for key, severity in conditions.items():
        prior = history.get(key, {})
        if (
            prior.get("severity") != severity
            or now - float(prior.get("time", 0)) >= COOLDOWN
        ):
            messages.append(f"{key}: {severity}")
            history[key] = {"severity": severity, "time": now}
    return {k: v for k, v in history.items() if k in conditions}, messages


CHATGPT_APP = Path("/Applications/ChatGPT.app")
DIALOG_EXPIRY = 60
DIALOG_TIMEOUT = 70
DISMISS = "Dismiss"
OPEN = "Bring ChatGPT forward"
# Fixed text only: no journal text, identifiers, secrets or executable event content.
DIALOG = (
    'set r to display dialog "STEWARD has overdue tracker acknowledgements or an '
    'unhealthy service. Check local watchdog status." with title "DutchBay STEWARD" '
    f'buttons {{"{DISMISS}", "{OPEN}"}} default button "{DISMISS}" '
    f"giving up after {DIALOG_EXPIRY}\n"
    'return (button returned of r) & "|" & (gave up of r)'
)
FRONTMOST = (
    'tell application "System Events" to get bundle identifier of '
    "first application process whose frontmost is true"
)


def _osascript(script: str, timeout: float) -> str | None:
    try:
        done = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _bundle_id(app: Path) -> str | None:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as fh:
            value = plistlib.load(fh).get("CFBundleIdentifier")
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return value if isinstance(value, str) and value else None


def bring_forward(app: Path | None = None) -> str:
    """Open the installed ChatGPT app and confirm it is frontmost.

    Never guesses a conversation, submits a prompt or passes event content.
    """
    app = CHATGPT_APP if app is None else app
    expected = _bundle_id(app)
    if expected is None:
        return "open_failed"
    try:
        opened = subprocess.run(
            ["/usr/bin/open", "-a", str(app)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "open_failed"
    if opened.returncode != 0:
        return "open_failed"
    for _ in range(5):
        if _osascript(FRONTMOST, 5) == expected:
            return "opened"
        time.sleep(0.5)
    return "open_unverified"


def notify(messages: list[str]) -> str:
    """Ask before acting: explicit Dismiss (default) or bring ChatGPT forward.

    Returns the observed outcome: not_needed, dismissed, expired, opened,
    open_unverified, open_failed or failed. A banner is never used, because
    clicking an osascript banner opens Script Editor instead of STEWARD.
    """
    if not messages:
        return "not_needed"
    answer = _osascript(DIALOG, DIALOG_TIMEOUT)
    if answer is None:
        return "failed"
    button, _, gave_up = answer.partition("|")
    if gave_up.strip().lower() == "true":
        return "expired"
    if button == OPEN:
        return bring_forward()
    if button == DISMISS:
        return "dismissed"
    return "failed"


def run(cfg: Config, no_notify: bool) -> int:
    root = cfg.watchdog_dir
    private_dir(root)
    log = logging.getLogger("watchdog")
    log.setLevel(logging.INFO)
    if any(
        (root / name).is_symlink()
        for name in ("watchdog.log", "watchdog.log.1", "watchdog.log.2")
    ):
        raise ValueError("watchdog log symlink")
    handler = RotatingFileHandler(root / "watchdog.log", maxBytes=262144, backupCount=2)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    lock = os.open(
        root / "watchdog.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        state = root / "status.json"
        old = read_state(state)
        now = time.time()
        try:
            report = snapshot(cfg, now)
            report["dispatcher_loaded"] = service_loaded(LABEL)
            report.update(controls(cfg, now))
            report["alerts"], messages = alert_decisions(report, old, now)
            report["tick_count"] = int(old.get("tick_count", 0)) + 1
            report["notification"] = (
                "suppressed"
                if no_notify
                else notify(messages)
                if messages
                else "not_needed"
            )
            report["mode"] = "read_only_observer"
            write_state(state, report)
            log.info(
                "tick=%s max_seq=%s fresh=%s dispatch_loaded=%s alerts=%s notification=%s",
                report["tick_count"],
                report["journal_max_seq"],
                report["collector_fresh"],
                report["dispatcher_loaded"],
                ",".join(messages) or "-",
                report["notification"],
            )
            return int(
                report["collector_state"] == "UNHEALTHY"
                or not report["collector_loaded"]
                or not all(report["guards"].values())
                or report["backup_status"] != "OK"
            )
        except (
            sqlite3.Error,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
        ) as exc:
            report = {
                "observed_at": now,
                "mode": "read_only_observer",
                "error_type": type(exc).__name__,
                "tick_count": int(old.get("tick_count", 0)) + 1,
                "collector_fresh": False,
                "roles": {},
                "dispatcher_loaded": False,
            }
            try:
                report.update(controls(cfg, now))
            except (OSError, ValueError, subprocess.SubprocessError):
                report["control_check"] = "UNAVAILABLE"
            report["alerts"], messages = alert_decisions(report, old, now)
            report["notification"] = (
                "suppressed"
                if no_notify
                else notify(messages)
                if messages
                else "not_needed"
            )
            write_state(state, report)
            log.error("snapshot failed: %s", type(exc).__name__)
            return 1
    finally:
        os.close(lock)
        log.removeHandler(handler)
        handler.close()
