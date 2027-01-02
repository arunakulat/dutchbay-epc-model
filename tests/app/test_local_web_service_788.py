"""The local web service stays private to one Mac and touches only its own processes (#788).

No test here starts Redis, the web app or the worker; the processes used are plain
``sleep`` commands that the tests start themselves.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from app.api.auth import verify_password
from scripts import local_web_service as local

SETTINGS = {
    "DUTCHBAY_JWT_SECRET": "signing-value",
    "DUTCHBAY_API_USERS": "owner:pbkdf2_sha256$1$a=$b=",
    "LOCAL_REDIS_PASSWORD": "redis-value",
}


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> local.Config:
    monkeypatch.setenv(local.HOME_ENV, str(tmp_path / "home"))
    loaded = replace(local.load_config(), stop_timeout_seconds=5.0)
    local.ensure_private_dir(loaded.state_dir)
    return loaded


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(["/bin/sleep", "60"])
    yield process
    process.kill()
    process.wait()


def _save(config: local.Config, settings: dict[str, str] = SETTINGS) -> None:
    text = "".join(f"{key}={value}\n" for key, value in settings.items())
    local.write_private(config.settings_file, text)


def test_every_service_is_told_to_listen_on_this_mac_only(config: local.Config) -> None:
    web = local.service_command(config, "web")
    assert web[web.index("--host") + 1] == "127.0.0.1"
    lines = local.redis_configuration(config, "redis-value").splitlines()
    assert [line for line in lines if line.startswith("bind")] == ["bind 127.0.0.1"]
    assert "requirepass redis-value" in lines
    raw = yaml.safe_load(local.CONFIG_PATH.read_text(encoding="utf-8"))
    assert not {"host", "bind", "address"} & set(raw)


def test_secrets_are_not_in_any_command(
    config: local.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local.shutil, "which", lambda *_a, **_k: "/bin/redis-server")
    commands = " ".join(
        part
        for service in local.SERVICES
        for part in local.service_command(config, service)
    )
    assert not [value for value in SETTINGS.values() if value in commands]


def test_environment_drops_inherited_settings(
    config: local.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DUTCHBAY_ENV", "production")
    monkeypatch.setenv("DUTCHBAY_JOBS_AUDIT_LOG", "/elsewhere")
    monkeypatch.setenv("DUTCHBAY_SYNC_ROUTE_TIMEOUT", "1")
    environment = local.service_environment(config, SETTINGS)
    assert environment["DUTCHBAY_ENV"] == "development"
    assert "DUTCHBAY_JOBS_AUDIT_LOG" not in environment
    assert float(environment["DUTCHBAY_SYNC_ROUTE_TIMEOUT"]) == (
        config.run_time_limit_seconds
    )
    assert environment["DUTCHBAY_REDIS_URL"] == (
        f"redis://:redis-value@127.0.0.1:{config.redis_port}/0"
    )


def test_settings_file_round_trip_and_mode(config: local.Config) -> None:
    _save(config)
    assert stat.S_IMODE(config.settings_file.stat().st_mode) == 0o600
    assert local.read_settings(config) == SETTINGS


def test_settings_others_can_read_are_refused(config: local.Config) -> None:
    _save(config)
    config.settings_file.chmod(0o644)
    with pytest.raises(local.LocalWebError, match="only you can read"):
        local.read_settings(config)


def test_linked_settings_file_is_refused(config: local.Config, tmp_path: Path) -> None:
    target = tmp_path / "target"
    local.write_private(target, "x=y\n")
    config.settings_file.symlink_to(target)
    with pytest.raises(local.LocalWebError, match="plain file"):
        local.read_settings(config)


def test_incomplete_or_missing_settings_are_refused(config: local.Config) -> None:
    with pytest.raises(local.LocalWebError, match="set-login first"):
        local.read_settings(config)
    _save(config, {**SETTINGS, "DUTCHBAY_API_USERS": ""})
    with pytest.raises(local.LocalWebError, match="incomplete"):
        local.read_settings(config)


def test_open_private_folder_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "open"
    folder.mkdir()
    folder.chmod(0o755)
    with pytest.raises(local.LocalWebError, match="closed to others"):
        local.ensure_private_dir(folder)


def test_private_folder_inside_the_repository_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(local.HOME_ENV, str(local.REPO_ROOT / "outputs"))
    with pytest.raises(local.LocalWebError, match="outside the repository"):
        local.load_config()


@pytest.mark.parametrize(
    "change", [{"host": "0.0.0.0"}, {"web_port": None}, {"schema_version": "other"}]
)
def test_unknown_missing_or_foreign_config_is_refused(
    tmp_path: Path, change: dict[str, object]
) -> None:
    raw = yaml.safe_load(local.CONFIG_PATH.read_text(encoding="utf-8"))
    raw.update(change)
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump({k: v for k, v in raw.items() if v is not None}),
        encoding="utf-8",
    )
    with pytest.raises(local.LocalWebError):
        local.load_config(path)


def test_taken_port_stops_the_start_before_anything_runs(
    config: local.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(config)
    launched: list[str] = []

    def record_launch(_config: object, service: str, *_rest: object) -> int:
        launched.append(service)
        return 0

    monkeypatch.setattr(local, "launch", record_launch)
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        with pytest.raises(local.LocalWebError, match=f"port {port} for the web app"):
            local.start(replace(config, web_port=port))
    assert launched == []
    assert not config.processes_file.exists()


def test_failed_start_stops_what_it_started(
    config: local.Config,
    monkeypatch: pytest.MonkeyPatch,
    sleeper: subprocess.Popen[bytes],
) -> None:
    _save(config)

    def never_ready(*_args: object) -> None:
        raise local.LocalWebError("redis did not answer in time")

    monkeypatch.setattr(local, "port_is_taken", lambda *_a: False)
    monkeypatch.setattr(local, "launch", lambda *_a: sleeper.pid)
    monkeypatch.setattr(
        local, "readiness_probes", lambda *_a: dict.fromkeys(local.SERVICES)
    )
    monkeypatch.setattr(local, "wait_until_ready", never_ready)
    with pytest.raises(local.LocalWebError, match="did not answer"):
        local.start(config)
    assert local.process_started_at(sleeper.pid) is None
    assert not config.processes_file.exists()


def test_stop_ends_a_recorded_process(
    config: local.Config, sleeper: subprocess.Popen[bytes]
) -> None:
    local.record_processes(config, {"web": sleeper.pid})
    assert local.running_processes(config) == {"web": sleeper.pid}
    local.stop(config)
    assert local.process_started_at(sleeper.pid) is None
    assert not config.processes_file.exists()


def test_stop_leaves_a_process_that_reused_the_number(
    config: local.Config, sleeper: subprocess.Popen[bytes]
) -> None:
    entry = {"web": {"pid": sleeper.pid, "started": "Thu Jan  1 00:00:00 1970"}}
    local.write_private(config.processes_file, json.dumps(entry))
    local.stop(config)
    assert sleeper.poll() is None


def test_only_one_command_changes_things_at_a_time(config: local.Config) -> None:
    with local.single_operation(config):
        with pytest.raises(local.LocalWebError, match="another"):
            local.stop(config)


def _answers(monkeypatch: pytest.MonkeyPatch, name: str, *passwords: str) -> None:
    class Terminal:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            return f"{name}\n"

    replies = iter(passwords)
    monkeypatch.setattr(local.sys, "stdin", Terminal())
    monkeypatch.setattr(local.getpass, "getpass", lambda _prompt: next(replies))


def test_set_login_stores_only_a_hash(
    config: local.Config,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    password = "correct horse battery"
    _answers(monkeypatch, "owner", password, password)
    local.set_login(config)
    settings = local.read_settings(config)
    name, _, encoded = settings["DUTCHBAY_API_USERS"].partition(":")
    assert name == "owner" and verify_password(password, encoded)
    assert password not in config.settings_file.read_text(encoding="utf-8")
    shown = capsys.readouterr().out
    assert not [value for value in (password, *settings.values()) if value in shown]


@pytest.mark.parametrize(
    ("name", "passwords", "message"),
    [
        ("a:b", (), "user name"),
        ("a,b", (), "user name"),
        ("owner", ("8 chars.",), "at least 9"),
        ("owner", ("long enough one", "long enough two"), "differ"),
    ],
)
def test_set_login_refuses_bad_answers(
    config: local.Config,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    passwords: tuple[str, ...],
    message: str,
) -> None:
    _answers(monkeypatch, name, *passwords)
    with pytest.raises(local.LocalWebError, match=message):
        local.set_login(config)
    assert not config.settings_file.exists()


def test_nine_characters_are_enough(
    config: local.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, "owner", "9 chars.!", "9 chars.!")
    local.set_login(config)
    assert local.read_settings(config)["DUTCHBAY_API_USERS"].startswith("owner:")


def test_main_reports_a_problem_without_a_traceback(
    config: local.Config, capsys: pytest.CaptureFixture[str]
) -> None:
    assert local.main(["start"]) == 1
    assert "run set-login first" in capsys.readouterr().err


def test_wrapper_can_be_run() -> None:
    assert os.access(local.REPO_ROOT / "scripts" / "local_web.sh", os.X_OK)
