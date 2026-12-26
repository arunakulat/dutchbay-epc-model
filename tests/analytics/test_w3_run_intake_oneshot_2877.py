"""Independent TEST-01 integration tests for W3 (#2877): RFC-8252 one-shot intake."""

from __future__ import annotations

import http.client
import io
import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from analytics.run_intake import synthetic_submission
from analytics.run_intake_server import (
    CSRF_HEADER,
    IntakeServeResult,
    load_server_defaults,
    serve_intake,
)
from scripts import run_intake as run_intake_cli


def _req(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _valid_submission() -> dict[str, Any]:
    return synthetic_submission()


def test_oneshot_survives_errors_and_intermediate_routes_then_exits_on_200(
    tmp_path: Path,
) -> None:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    (scen_dir / "obsolete.yaml").write_text(
        "project:\n  name: Obsolete\n", encoding="utf-8"
    )
    rt_dir = tmp_path / "outputs" / "run_intake"
    ready = threading.Event()
    ready_info: dict[str, Any] = {}
    outcome: dict[str, IntakeServeResult] = {}

    def _on_ready(port: int, token: str) -> None:
        ready_info["port"] = port
        ready_info["token"] = token
        ready.set()

    def _run() -> None:
        outcome["result"] = serve_intake(
            host="127.0.0.1",
            port=0,
            scenario_dir=scen_dir,
            repo_root=tmp_path,
            runtime_dir=rt_dir,
            exit_on_finish=True,
            idle_timeout_seconds=15.0,
            on_ready=_on_ready,
        )

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    port = int(ready_info["port"])
    token = str(ready_info["token"])
    assert port > 0

    # 1. Missing/invalid CSRF token returns 403 and keeps server alive.
    st, _, _ = _req(port, "POST", "/api/intake/finish", body=b"{}")
    assert st == 403
    st, _, _ = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=b"{}",
        headers={CSRF_HEADER: "invalid"},
    )
    assert st == 403

    # 2. Non-loopback Host/Origin returns 403 and keeps server alive.
    st, _, _ = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=b"{}",
        headers={CSRF_HEADER: token, "Host": "evil.example:8765"},
    )
    assert st == 403
    st, _, _ = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=b"{}",
        headers={CSRF_HEADER: token, "Origin": "https://evil.example"},
    )
    assert st == 403

    # 3. Intermediate wizard routes keep server alive.
    st, _, body = _req(port, "GET", "/api/health")
    assert st == 200 and json.loads(body) == {"ok": True}
    st, _, _ = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=json.dumps({"scenario_files": ["obsolete.yaml"]}).encode("utf-8"),
        headers={CSRF_HEADER: token, "Content-Type": "application/json"},
    )
    assert st == 200

    # 4. Invalid /api/intake/finish (400) keeps server alive so user can retry.
    st, _, _ = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=b'{"bad": true}',
        headers={CSRF_HEADER: token, "Content-Type": "application/json"},
    )
    assert st == 400
    assert thread.is_alive()

    # 5. Valid /api/intake/finish returns 200 OK JSON and triggers clean exit (< 2s).
    t0 = time.monotonic()
    payload = _valid_submission()
    st, _, body = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=json.dumps(payload).encode("utf-8"),
        headers={CSRF_HEADER: token, "Content-Type": "application/json"},
    )
    assert st == 200
    parsed = json.loads(body)
    assert parsed["ok"] is True
    assert Path(parsed["record_stamped"]).is_file()

    thread.join(timeout=2.0)
    elapsed = time.monotonic() - t0
    assert not thread.is_alive()
    assert elapsed < 2.0
    res = outcome["result"]
    assert res.finished is True
    assert res.timed_out is False
    assert res.bound_port == port
    assert res.record is not None
    assert res.record["record_stamped"] == parsed["record_stamped"]


def test_oneshot_idle_timeout_exits_cleanly_and_rejects_bad_timeout(
    tmp_path: Path,
) -> None:
    for bad in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="idle_timeout_seconds"):
            serve_intake(
                host="127.0.0.1",
                port=0,
                scenario_dir=tmp_path,
                repo_root=tmp_path,
                runtime_dir=tmp_path / "rt",
                exit_on_finish=True,
                idle_timeout_seconds=bad,  # type: ignore[arg-type]
            )

    t0 = time.monotonic()
    res = serve_intake(
        host="127.0.0.1",
        port=0,
        scenario_dir=tmp_path,
        repo_root=tmp_path,
        runtime_dir=tmp_path / "rt",
        exit_on_finish=True,
        idle_timeout_seconds=0.25,
    )
    elapsed = time.monotonic() - t0
    assert res.timed_out is True
    assert res.finished is False
    assert res.record is None
    assert res.bound_port > 0
    assert elapsed < 3.0


def test_cli_once_tty_guard_ephemeral_port_out_copy_and_pipeline_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    defaults = load_server_defaults()
    assert defaults["ephemeral_port"] == 0
    assert defaults["default_port"] == 8765

    # Non-TTY without --allow-non-tty refuses cleanly.
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    rc = run_intake_cli.main(["serve", "--once"])
    assert rc == 2
    assert "TTY" in capsys.readouterr().err

    # --run-pipeline without --once refuses cleanly.
    rc = run_intake_cli.main(["serve", "--run-pipeline"])
    assert rc == 2
    assert "--once" in capsys.readouterr().err

    # With --once --allow-non-tty --out --run-pipeline: defaults to ephemeral port=0,
    # copies saved record to --out, and dispatches run_full_pipeline_v14.py.
    saved_record = tmp_path / "saved_record.json"
    saved_record.write_text('{"schema":"test","ok":true}\n', encoding="utf-8")
    out_record = tmp_path / "copied_record.json"
    seen_serve: dict[str, Any] = {}
    seen_cmd: list[str] = []

    def _fake_serve(**kwargs: Any) -> IntakeServeResult:
        seen_serve.update(kwargs)
        return IntakeServeResult(
            finished=True,
            record={"ok": True, "record_stamped": str(saved_record)},
            bound_port=54321,
            timed_out=False,
        )

    def _fake_run(
        cmd: list[str], *, check: bool = False
    ) -> subprocess.CompletedProcess[str]:
        assert check is False
        seen_cmd.extend(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr("analytics.run_intake_server.serve_intake", _fake_serve)
    monkeypatch.setattr("scripts.run_intake.subprocess.run", _fake_run)

    rc = run_intake_cli.main(
        [
            "serve",
            "--once",
            "--allow-non-tty",
            "--timeout-seconds",
            "30",
            "--out",
            str(out_record),
            "--run-pipeline",
        ]
    )
    assert rc == 0
    assert seen_serve["port"] == 0
    assert seen_serve["exit_on_finish"] is True
    assert seen_serve["idle_timeout_seconds"] == pytest.approx(30.0)
    assert out_record.read_text(encoding="utf-8") == '{"schema":"test","ok":true}\n'
    assert seen_cmd == [
        run_intake_cli.sys.executable,
        str(run_intake_cli.ROOT / "run_full_pipeline_v14.py"),
        f"run_intake.path={out_record}",
    ]


def test_health_get_and_bad_host_do_not_reset_idle_timeout_and_port_bounds(
    tmp_path: Path,
) -> None:
    for bad_port in (-1, 65536, True):
        with pytest.raises(ValueError, match="port"):
            serve_intake(
                host="127.0.0.1",
                port=bad_port,  # type: ignore[arg-type]
                scenario_dir=tmp_path,
                repo_root=tmp_path,
                runtime_dir=tmp_path / "rt",
                exit_on_finish=True,
                idle_timeout_seconds=1.0,
            )

    ready = threading.Event()
    ready_info: dict[str, Any] = {}
    outcome: dict[str, IntakeServeResult] = {}

    def _on_ready(port: int, token: str) -> None:
        ready_info["port"] = port
        ready_info["token"] = token
        ready.set()

    def _run() -> None:
        outcome["result"] = serve_intake(
            host="127.0.0.1",
            port=0,
            scenario_dir=tmp_path,
            repo_root=tmp_path,
            runtime_dir=tmp_path / "rt2",
            exit_on_finish=True,
            idle_timeout_seconds=0.35,
            on_ready=_on_ready,
        )

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    port = int(ready_info["port"])

    # Non-loopback Host on GET / returns 403 and does not extend idle timeout.
    st, _, _ = _req(port, "GET", "/", headers={"Host": "evil.example:8765"})
    assert st == 403

    # Repeated GET /api/health calls must not prevent idle timeout from firing.
    deadline = time.monotonic() + 2.0
    while thread.is_alive() and time.monotonic() < deadline:
        try:
            st, _, _ = _req(port, "GET", "/api/health")
            assert st == 200
        except OSError:
            break
        time.sleep(0.05)

    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert outcome["result"].timed_out is True
    assert outcome["result"].finished is False
