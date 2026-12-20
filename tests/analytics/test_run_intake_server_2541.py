"""Security and API regression tests for the run intake HTTP server (#2541)."""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from analytics.run_intake import load_intake_catalog, synthetic_submission
from analytics.run_intake_server import (
    CSRF_HEADER,
    MAX_BODY_BYTES,
    REPO_ROOT,
    _resolve_curve_store_path,
    make_handler,
    serve_intake,
)
from analytics.run_intake_wizard_script import RUN_INTAKE_WIZARD_SCRIPT


@pytest.fixture
def live_server(tmp_path: Path) -> Iterator[tuple[int, str, Path, Path]]:
    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    (scen_dir / "obsolete.yaml").write_text(
        "project:\n  name: Obsolete\n", encoding="utf-8"
    )
    rt_dir = tmp_path / "outputs" / "run_intake"
    token = "test-csrf-token-123456"
    handler = make_handler(
        html="<!DOCTYPE html><html><head><title>T</title></head><body>OK</body></html>",
        repo_root=tmp_path,
        csrf_token=token,
        runtime_dir=rt_dir,
        scenario_dir=scen_dir,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port, token, tmp_path, rt_dir
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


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


def test_get_routes_no_static_read_and_no_wildcard_cors(
    live_server: tuple[int, str, Path, Path],
) -> None:
    port, token, _root, _rt = live_server
    status, hdrs, body = _req(port, "GET", "/")
    assert status == 200
    assert token.encode() in body
    assert "access-control-allow-origin" not in hdrs

    status, _hdrs, body = _req(port, "GET", "/api/health")
    assert status == 200 and json.loads(body) == {"ok": True}

    for blocked in (
        "/scenarios/obsolete.yaml",
        "/../../etc/passwd",
        "/api/capabilities",
    ):
        status, _hdrs, _body = _req(port, "GET", blocked)
        assert status == 404

    status, hdrs, _body = _req(port, "OPTIONS", "/api/deletion/plan")
    assert status == 405
    assert "access-control-allow-origin" not in hdrs


def test_serve_intake_refuses_non_loopback_host() -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        serve_intake(host="0.0.0.0", port=0)


def test_post_csrf_origin_host_and_body_guards(
    live_server: tuple[int, str, Path, Path],
) -> None:
    port, token, _root, _rt = live_server
    # Missing or wrong CSRF token -> 403.
    status, _h, _b = _req(port, "POST", "/api/deletion/plan", body=b"{}")
    assert status == 403
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"{}",
        headers={CSRF_HEADER: "wrong"},
    )
    assert status == 403

    # Cross-origin Origin and non-loopback Host -> 403.
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"{}",
        headers={CSRF_HEADER: token, "Origin": "https://evil.example"},
    )
    assert status == 403
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"{}",
        headers={CSRF_HEADER: token, "Host": "evil.example:8765"},
    )
    assert status == 403

    # Transfer-Encoding, bad Content-Length, negative, oversized, bad UTF-8/JSON.
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"{}",
        headers={CSRF_HEADER: token, "Transfer-Encoding": "chunked"},
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        headers={CSRF_HEADER: token, "Content-Length": "abc"},
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        headers={CSRF_HEADER: token, "Content-Length": "-1"},
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        headers={CSRF_HEADER: token, "Content-Length": str(MAX_BODY_BYTES + 1)},
    )
    assert status == 413
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"\xff\xfe",
        headers={CSRF_HEADER: token, "Content-Length": "2"},
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=b"[]",
        headers={CSRF_HEADER: token, "Content-Length": "2"},
    )
    assert status == 400


def test_post_endpoints_use_cached_plan_and_runtime_dir(
    live_server: tuple[int, str, Path, Path],
) -> None:
    port, token, root, rt_dir = live_server
    hdrs = {CSRF_HEADER: token, "Content-Type": "application/json"}

    # Forged uncached deletion token rejected.
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/apply",
        body=json.dumps({"approval_token": "DELETE-000000000000"}).encode(),
        headers=hdrs,
    )
    assert status == 403

    # Plan then apply using server-cached plan.
    status, _h, body = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=json.dumps({"scenario_files": ["obsolete.yaml"]}).encode(),
        headers=hdrs,
    )
    assert status == 200
    plan_token = json.loads(body)["plan"]["approval_token"]
    status, _h, body = _req(
        port,
        "POST",
        "/api/deletion/apply",
        body=json.dumps({"approval_token": plan_token}).encode(),
        headers=hdrs,
    )
    assert status == 200 and json.loads(body)["ok"] is True
    assert not (root / "scenarios" / "obsolete.yaml").exists()

    # Grid POI writes to runtime_dir.
    status, _h, body = _req(
        port,
        "POST",
        "/api/grid-poi/add",
        body=json.dumps({"label": "Runtime GSS", "voltage_kv": 132}).encode(),
        headers=hdrs,
    )
    assert status == 200 and (rt_dir / "grid_poi_user.yaml").is_file()

    # Power curve upload writes to runtime_dir (outside repo).
    curve_payload: dict[str, Any] = {
        "mode": "upload",
        "key": "rt_5mw",
        "manufacturer": "Test",
        "model": "T-5",
        "rated_capacity_kw": 5000,
        "wind_speeds_ms": [0, 3, 12, 25],
        "power_kw": [0, 0, 5000, 0],
    }
    status, _h, _b = _req(
        port,
        "POST",
        "/api/power-curve/add",
        body=json.dumps(curve_payload).encode(),
        headers=hdrs,
    )
    assert status == 200 and (rt_dir / "power_curves_user.yaml").is_file()

    status, _h, _b = _req(
        port,
        "POST",
        "/api/power-curve/add",
        body=json.dumps({"mode": "bad"}).encode(),
        headers=hdrs,
    )
    assert status == 400

    # Intake finish writes under runtime_dir.
    sub = synthetic_submission(load_intake_catalog())
    status, _h, body = _req(
        port,
        "POST",
        "/api/intake/finish",
        body=json.dumps(sub).encode(),
        headers=hdrs,
    )
    assert status == 200
    saved = json.loads(body)
    assert Path(saved["record_latest"]).parent == rt_dir

    # Unknown endpoint -> 404.
    status, _h, _b = _req(port, "POST", "/api/nope", body=b"{}", headers=hdrs)
    assert status == 404

    # Additional GET /index.html and error branches.
    status, _h, _b = _req(port, "GET", "/index.html")
    assert status == 200
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=json.dumps({"scenario_files": "not-a-list"}).encode(),
        headers=hdrs,
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/apply",
        body=json.dumps({"approval_token": ""}).encode(),
        headers=hdrs,
    )
    assert status == 400
    status, _h, _b = _req(
        port,
        "POST",
        "/api/deletion/plan",
        body=json.dumps({"scenario_files": ["../escape.yaml"]}).encode(),
        headers=hdrs,
    )
    assert status == 400


def test_serve_intake_wires_context_managed_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from analytics import run_intake_server as mod

    scen_dir = tmp_path / "scenarios"
    scen_dir.mkdir()
    (scen_dir / "s.yaml").write_text("project:\n  name: Demo\n", encoding="utf-8")
    opened: list[str] = []

    class _FakeServer:
        def __init__(self, addr: tuple[str, int], _handler: Any) -> None:
            self.addr = addr
            self.daemon_threads = False

        def __enter__(self) -> _FakeServer:
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

    monkeypatch.setattr(mod, "ThreadingHTTPServer", _FakeServer)
    monkeypatch.setattr(mod.webbrowser, "open", lambda url: opened.append(url) or True)
    serve_intake(
        host="127.0.0.1",
        port=0,
        scenario_dir=scen_dir,
        repo_root=tmp_path,
        runtime_dir=tmp_path / "rt",
        open_browser=True,
    )
    assert opened == ["http://127.0.0.1:0/"]
    assert "run-intake-csrf" in mod._inject_csrf_meta("<body>x</body>", "tok")


def test_wizard_script_security_and_regex_fixes() -> None:
    js = RUN_INTAKE_WIZARD_SCRIPT
    assert "&#39;" in js
    assert "CSS.escape" in js
    assert "X-Run-Intake-Token" in js
    assert r"t.split(/[,;\s]+/)" in js
    assert r"t.split(/[,;\\s]+/)" not in js
    assert "Kalpitiya" not in js
    assert "Puttalam" not in js
    assert "Blue Whale" not in js
    assert "html += '<option value=\"' + esc(c.key) + '\"'" in js


def test_default_runtime_dir_power_curve_writes_to_xdg_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", raising=False)
    expected_store = (
        tmp_path / "dutchbay_epc_model" / "run_intake" / "power_curves_user.yaml"
    )
    repo_store = REPO_ROOT / "outputs" / "run_intake" / "power_curves_user.yaml"
    had_repo_store = repo_store.exists()
    token = "default-rt-csrf-token"
    handler = make_handler(
        html="<!DOCTYPE html><html><head></head><body>OK</body></html>",
        repo_root=REPO_ROOT,
        csrf_token=token,
        runtime_dir=None,
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload: dict[str, Any] = {
            "mode": "upload",
            "key": "xdg_5mw",
            "manufacturer": "Test",
            "model": "T-5",
            "rated_capacity_kw": 5000,
            "wind_speeds_ms": [0, 3, 12, 25],
            "power_kw": [0, 0, 5000, 0],
        }
        status, _hdrs, body = _req(
            port,
            "POST",
            "/api/power-curve/add",
            body=json.dumps(payload).encode(),
            headers={CSRF_HEADER: token, "Content-Type": "application/json"},
        )
        assert status == 200, body.decode("utf-8", errors="replace")
        assert json.loads(body)["ok"] is True
        assert expected_store.is_file()
        assert repo_store.exists() == had_repo_store
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # Env override and explicit curve_store_path take precedence over XDG cache.
    env_store = tmp_path / "env_curves.yaml"
    monkeypatch.setenv("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", str(env_store))
    assert (
        _resolve_curve_store_path(runtime_dir=None, curve_store_path=None) == env_store
    )
    explicit_store = tmp_path / "explicit_curves.yaml"
    assert (
        _resolve_curve_store_path(runtime_dir=None, curve_store_path=explicit_store)
        == explicit_store
    )
