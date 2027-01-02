"""Run the web service on this Mac, for its owner only (#788).

``set-login``  choose a user name and type a password; writes the private settings file
``start``      start Redis, the web app and the background worker, and wait until all answer
``status``     say which of the three are running
``stop``       stop the three processes that ``start`` started

Everything listens on 127.0.0.1, so no other device can connect. Nothing starts by itself
after a restart of the Mac. Settings, job data, saved workspaces and logs stay in one
owner-only folder outside the repository (``config/serving/local_web_service.yaml``;
``DUTCHBAY_LOCAL_WEB_HOME`` names another folder). The password is stored only as a hash.

This is the development posture of ``app/api/auth.py``: plain HTTP on one computer. It is
not a model for a deployment; see ``docs/deploy/DEPLOY.md``.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "serving" / "local_web_service.yaml"
SCHEMA_VERSION = "dutchbay_local_web_service_v1"
HOME_ENV = "DUTCHBAY_LOCAL_WEB_HOME"
#: Deliberately not configurable: the service must never listen on another interface.
HOST = "127.0.0.1"
#: Start order. ``stop`` uses the reverse.
SERVICES = ("redis", "worker", "web")
SETTING_KEYS = frozenset(
    {"DUTCHBAY_JWT_SECRET", "DUTCHBAY_API_USERS", "LOCAL_REDIS_PASSWORD"}
)
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,63}")


class LocalWebError(Exception):
    """A problem the operator can act on. The message is shown as it is."""


@dataclass(frozen=True)
class Config:
    """Validated contents of ``config/serving/local_web_service.yaml``."""

    web_port: int
    redis_port: int
    state_dir: Path
    min_password_length: int
    generated_secret_bytes: int
    start_timeout_seconds: float
    stop_timeout_seconds: float
    poll_seconds: float
    probe_timeout_seconds: float
    run_time_limit_seconds: float
    jwt_issuer: str
    jwt_audience: str

    @property
    def settings_file(self) -> Path:
        return self.state_dir / "settings.env"

    @property
    def processes_file(self) -> Path:
        return self.state_dir / "processes.json"

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.web_port}"

    def log_file(self, service: str) -> Path:
        return self.state_dir / "logs" / f"{service}.log"


def load_config(path: Path = CONFIG_PATH) -> Config:
    """Read the settings strictly: every key present, none unknown."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.pop("schema_version", None) != SCHEMA_VERSION:
        raise LocalWebError(f"{path.name}: schema_version must be {SCHEMA_VERSION}")
    expected = set(Config.__dataclass_fields__)
    if set(raw) != expected:
        wrong = ", ".join(sorted(set(raw) ^ expected))
        raise LocalWebError(f"{path.name}: missing or unknown settings: {wrong}")
    override = os.environ.get(HOME_ENV, "").strip()
    state_dir = Path(override or str(raw["state_dir"])).expanduser().resolve()
    if state_dir == REPO_ROOT or REPO_ROOT in state_dir.parents:
        raise LocalWebError("the private folder must be outside the repository")
    config = Config(**{**raw, "state_dir": state_dir})
    if config.web_port == config.redis_port:
        raise LocalWebError(f"{path.name}: web_port and redis_port must differ")
    return config


# --------------------------------------------------------------------------- #
# Private files.
# --------------------------------------------------------------------------- #
def ensure_private_dir(path: Path) -> None:
    """Create ``path`` for the owner only, and refuse one that others can open."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise LocalWebError(
            f"{path} must belong to you and be closed to others (chmod 700)"
        )


def write_private(path: Path, text: str) -> None:
    """Replace ``path`` in one step with a file that only the owner can read."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def read_settings(config: Config) -> dict[str, str]:
    """Return the private settings, or say how to create them."""
    path = config.settings_file
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise LocalWebError(
            "no sign-in has been set yet; run set-login first"
        ) from None
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
        raise LocalWebError(
            f"{path} must be a plain file only you can read (chmod 600)"
        )
    settings: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        settings[key] = value
    if set(settings) != SETTING_KEYS or not all(settings.values()):
        raise LocalWebError(f"{path} is incomplete; run set-login again")
    return settings


@contextlib.contextmanager
def single_operation(config: Config) -> Iterator[None]:
    """Let one command change things at a time."""
    ensure_private_dir(config.state_dir)
    handle = os.open(config.state_dir / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LocalWebError("another start, stop or set-login is running") from None
        yield
    finally:
        os.close(handle)


# --------------------------------------------------------------------------- #
# Processes.
# --------------------------------------------------------------------------- #
def process_started_at(pid: int) -> str | None:
    """Return when ``pid`` started, or ``None`` when it is gone (or a zombie)."""
    result = subprocess.run(
        ["/bin/ps", "-o", "stat=,lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
        env={"LC_ALL": "C", "TZ": "UTC"},
    )
    state, _, started = result.stdout.strip().partition(" ")
    return started.strip() if started and not state.startswith("Z") else None


def running_processes(config: Config) -> dict[str, int]:
    """Return the recorded processes that are still the ones ``start`` started.

    The start time is compared as well as the number, because macOS reuses numbers.
    """
    try:
        recorded = json.loads(config.processes_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {
        name: entry["pid"]
        for name, entry in recorded.items()
        if process_started_at(entry["pid"]) == entry["started"]
    }


def record_processes(config: Config, processes: Mapping[str, int]) -> None:
    entries = {
        name: {"pid": pid, "started": process_started_at(pid)}
        for name, pid in processes.items()
    }
    write_private(config.processes_file, json.dumps(entries, indent=2) + "\n")


def stop_processes(config: Config, processes: Mapping[str, int]) -> None:
    """Ask each process to end, web first and Redis last; force one that does not."""
    for name in reversed(SERVICES):
        pid = processes.get(name)
        if pid is None:
            continue
        started = process_started_at(pid)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if started is None or process_started_at(pid) != started:
                break
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sig)
            deadline = time.monotonic() + config.stop_timeout_seconds
            while time.monotonic() < deadline and process_started_at(pid) == started:
                with contextlib.suppress(ChildProcessError):
                    os.waitpid(pid, os.WNOHANG)
                time.sleep(config.poll_seconds)
        if started is not None and process_started_at(pid) == started:
            raise LocalWebError(f"{name} (process {pid}) did not stop")


def port_is_taken(config: Config, port: int) -> bool:
    """Return whether anything on this Mac already uses ``port``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(config.probe_timeout_seconds)
        if probe.connect_ex((HOST, port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return True
    return False


def service_environment(config: Config, settings: Mapping[str, str]) -> dict[str, str]:
    """Return the environment of the web app and the worker.

    Inherited ``DUTCHBAY_*`` values are dropped, so a shell set up for something else
    cannot change how this service runs.
    """
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("DUTCHBAY_")
    }
    password = settings["LOCAL_REDIS_PASSWORD"]
    environment.update(
        PYTHONPATH=str(REPO_ROOT),
        PYTHONDONTWRITEBYTECODE="1",
        DUTCHBAY_ENV="development",
        DUTCHBAY_JWT_SECRET=settings["DUTCHBAY_JWT_SECRET"],
        DUTCHBAY_API_USERS=settings["DUTCHBAY_API_USERS"],
        DUTCHBAY_JWT_ISSUER=config.jwt_issuer,
        DUTCHBAY_JWT_AUDIENCE=config.jwt_audience,
        DUTCHBAY_JOBS_BACKEND="redis",
        DUTCHBAY_REDIS_URL=f"redis://:{password}@{HOST}:{config.redis_port}/0",
        DUTCHBAY_WORKSPACE_DB_PATH=str(config.state_dir / "workspaces.sqlite3"),
        DUTCHBAY_SYNC_ROUTE_TIMEOUT=str(config.run_time_limit_seconds),
    )
    return environment


def redis_configuration(config: Config, password: str) -> str:
    """Return the Redis settings, given to it on standard input so that the password
    is neither in a file of its own nor in the process list."""
    return "\n".join(
        (
            f"bind {HOST}",
            f"port {config.redis_port}",
            "protected-mode yes",
            f"requirepass {password}",
            "daemonize no",
            "appendonly yes",
            f'dir "{config.state_dir / "redis"}"',
            "",
        )
    )


def service_command(config: Config, service: str) -> list[str]:
    if service == "redis":
        executable = shutil.which("redis-server") or shutil.which(
            "redis-server", path="/opt/homebrew/bin:/usr/local/bin"
        )
        if executable is None:
            raise LocalWebError("redis-server was not found (brew install redis)")
        return [executable, "-"]
    python = [sys.executable, "-B", "-m"]
    if service == "worker":
        return [*python, "arq", "app.jobs.worker.WorkerSettings"]
    web = [*python, "uvicorn", "app.api.main:app", "--host", HOST]
    return [*web, "--port", str(config.web_port)]


def launch(
    config: Config, service: str, environment: Mapping[str, str], redis_config: str
) -> int:
    """Start one service on its own, writing to its log, and return its number."""
    command = service_command(config, service)
    log = os.open(
        config.log_file(service), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
    )
    try:
        process = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=dict(environment),
            stdin=subprocess.PIPE if service == "redis" else subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        os.close(log)
    if process.stdin is not None:
        with contextlib.suppress(BrokenPipeError), process.stdin as stream:
            stream.write(redis_config.encode())
    return process.pid


def readiness_probes(redis_url: str, config: Config) -> dict[str, Callable[[], bool]]:
    """Return one check per service that is true only when the service answers."""
    import redis

    from app.jobs.config import JOBS_QUEUE

    client = redis.Redis.from_url(
        redis_url, socket_timeout=config.probe_timeout_seconds
    )
    worker_key = f"{JOBS_QUEUE}:health-check"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def redis_ready() -> bool:
        try:
            # Drop the mark an earlier worker left, so only the new one can set it.
            client.delete(worker_key)
        except redis.exceptions.RedisError:
            return False
        return True

    def worker_ready() -> bool:
        return bool(client.exists(worker_key))

    def web_ready() -> bool:
        try:
            with opener.open(
                f"{config.url}/health", timeout=config.probe_timeout_seconds
            ) as reply:
                return bool(reply.status == 200)
        except OSError:
            return False

    return {"redis": redis_ready, "worker": worker_ready, "web": web_ready}


def wait_until_ready(
    config: Config, service: str, pid: int, ready: Callable[[], bool]
) -> None:
    deadline = time.monotonic() + config.start_timeout_seconds
    log = config.log_file(service)
    while time.monotonic() < deadline:
        if process_started_at(pid) is None:
            raise LocalWebError(f"{service} stopped while starting; see {log}")
        if ready():
            return
        time.sleep(config.poll_seconds)
    raise LocalWebError(f"{service} did not answer in time; see {log}")


# --------------------------------------------------------------------------- #
# Commands.
# --------------------------------------------------------------------------- #
def set_login(config: Config) -> None:
    """Ask for one user name and password and write new private settings."""
    from app.api.auth import hash_password

    if not sys.stdin.isatty():
        raise LocalWebError("set-login must be run in a terminal window")
    with single_operation(config):
        if running_processes(config):
            raise LocalWebError("stop the web service before changing the sign-in")
        print("User name: ", end="", flush=True)
        username = sys.stdin.readline().strip()
        if not _USERNAME.fullmatch(username):
            raise LocalWebError(
                "use letters, digits and . _ @ - for the user name (at most 64)"
            )
        password = getpass.getpass("Password (not shown): ")
        if len(password) < config.min_password_length:
            raise LocalWebError(
                f"the password needs at least {config.min_password_length} characters"
            )
        if getpass.getpass("Password again: ") != password:
            raise LocalWebError("the two passwords differ; nothing was saved")
        settings = {
            "DUTCHBAY_JWT_SECRET": secrets.token_urlsafe(config.generated_secret_bytes),
            "DUTCHBAY_API_USERS": f"{username}:{hash_password(password)}",
            "LOCAL_REDIS_PASSWORD": secrets.token_urlsafe(
                config.generated_secret_bytes
            ),
        }
        write_private(
            config.settings_file,
            "".join(f"{key}={value}\n" for key, value in settings.items()),
        )
    print(f"Saved. {username} can sign in after the next start.")


def start(config: Config) -> None:
    """Start the three services, or leave nothing running when one fails."""
    with single_operation(config):
        settings = read_settings(config)
        running = running_processes(config)
        if len(running) == len(SERVICES):
            print(f"Already running: {config.url}")
            return
        if running:
            raise LocalWebError(
                f"only {', '.join(sorted(running))} is running; run stop, then start"
            )
        for name, port in (
            ("the web app", config.web_port),
            ("Redis", config.redis_port),
        ):
            if port_is_taken(config, port):
                raise LocalWebError(
                    f"port {port} for {name} is in use by another program; "
                    "nothing was started"
                )
        ensure_private_dir(config.state_dir / "logs")
        ensure_private_dir(config.state_dir / "redis")
        environment = service_environment(config, settings)
        redis_config = redis_configuration(config, settings["LOCAL_REDIS_PASSWORD"])
        probes = readiness_probes(environment["DUTCHBAY_REDIS_URL"], config)
        started: dict[str, int] = {}
        previous_mask = os.umask(0o077)
        try:
            for service in SERVICES:
                started[service] = launch(config, service, environment, redis_config)
                record_processes(config, started)
                wait_until_ready(config, service, started[service], probes[service])
        except BaseException:
            stop_processes(config, started)
            config.processes_file.unlink(missing_ok=True)
            raise
        finally:
            os.umask(previous_mask)
    print(f"Running. Open {config.url} in a browser on this Mac.")


def status(config: Config) -> None:
    running = running_processes(config)
    for service in SERVICES:
        print(f"{service}: {'running' if service in running else 'stopped'}")
    if len(running) == len(SERVICES):
        print(f"Open {config.url}")


def stop(config: Config) -> None:
    with single_operation(config):
        running = running_processes(config)
        stop_processes(config, running)
        config.processes_file.unlink(missing_ok=True)
    print("Stopped." if running else "Nothing was running.")


COMMANDS: dict[str, Callable[[Config], None]] = {
    "set-login": set_login,
    "start": start,
    "status": status,
    "stop": stop,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the web service on this Mac.")
    parser.add_argument("command", choices=tuple(COMMANDS))
    command = parser.parse_args(argv).command
    try:
        COMMANDS[command](load_config())
    except LocalWebError as problem:
        print(f"{command}: {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
