"""Local intake assistant server: wizard UI + scenario deletion API (#2541)."""

from __future__ import annotations

import html as html_lib
import json
import os
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import yaml

from analytics.run_intake import (
    SCENARIO_DIR,
    RunIntakeError,
    list_scenarios,
    persist_intake_submission,
    render_intake_html,
)
from analytics.scenario_lifecycle import (
    DeletionPlan,
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BODY_BYTES = 1_048_576  # arch01: HTTP request body cap (1 MiB)
CSRF_HEADER = "X-Run-Intake-Token"


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


def _is_loopback_host(header_value: str) -> bool:
    if not header_value:
        return True
    parsed = urlparse(f"http://{header_value}")
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def _is_loopback_origin(header_value: str) -> bool:
    if not header_value:
        return True
    parsed = urlparse(header_value)
    return parsed.scheme in ("http", "https") and (
        (parsed.hostname or "").lower() in LOOPBACK_HOSTS
    )


def _inject_csrf_meta(page_html: str, token: str) -> str:
    if 'name="run-intake-csrf"' in page_html:
        return page_html
    meta = (
        f'<meta name="run-intake-csrf" content="{html_lib.escape(token, quote=True)}">'
    )
    if "</head>" in page_html:
        return page_html.replace("</head>", f"{meta}</head>", 1)
    return meta + page_html


def _resolve_curve_store_path(
    *,
    runtime_dir: Optional[Path],
    curve_store_path: Optional[Path],
) -> Path:
    """Resolve a writable power-curve store path outside ``REPO_ROOT`` by default."""
    if curve_store_path is not None:
        return Path(curve_store_path)
    if runtime_dir is not None and not Path(runtime_dir).resolve().is_relative_to(
        REPO_ROOT.resolve()
    ):
        return Path(runtime_dir) / "power_curves_user.yaml"
    env_store = os.environ.get("DUTCHBAY_PRIVATE_POWER_CURVE_STORE", "").strip()
    if env_store:
        return Path(env_store)
    cache_home = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(cache_home) if cache_home else (Path.home() / ".cache")
    return base / "dutchbay_epc_model" / "run_intake" / "power_curves_user.yaml"


def make_handler(
    *,
    html: str,
    repo_root: Path,
    csrf_token: Optional[str] = None,
    runtime_dir: Optional[Path] = None,
    scenario_dir: Optional[Path] = None,
    curve_store_path: Optional[Path] = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a hardened HTTP request handler scoped to loopback and ``runtime_dir``."""
    token = csrf_token or secrets.token_urlsafe(32)
    root = Path(repo_root).resolve()
    rt_dir = Path(runtime_dir or (root / "outputs" / "run_intake"))
    scen_dir = Path(scenario_dir or (root / "scenarios"))
    curve_store = _resolve_curve_store_path(
        runtime_dir=runtime_dir, curve_store_path=curve_store_path
    )
    page = _inject_csrf_meta(html, token).encode("utf-8")
    plan_cache: Dict[str, DeletionPlan] = {}
    cache_lock = threading.Lock()

    class IntakeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_OPTIONS(self) -> None:
            _json_response(self, 405, {"error": "method not allowed"})

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(page)
                return
            if path == "/api/health":
                _json_response(self, 200, {"ok": True})
                return
            _json_response(self, 404, {"error": "not found"})

        def _authorize_post(self) -> bool:
            host_hdr = self.headers.get("Host", "")
            if not _is_loopback_host(host_hdr):
                _json_response(self, 403, {"error": "non-loopback Host refused"})
                return False
            origin_hdr = self.headers.get("Origin", "")
            if origin_hdr and not _is_loopback_origin(origin_hdr):
                _json_response(self, 403, {"error": "cross-origin request refused"})
                return False
            supplied = self.headers.get(CSRF_HEADER, "")
            if not supplied or not secrets.compare_digest(supplied, token):
                _json_response(self, 403, {"error": "missing or invalid CSRF token"})
                return False
            return True

        def _read_json_object(self) -> Optional[Dict[str, Any]]:
            if self.headers.get("Transfer-Encoding"):
                _json_response(self, 400, {"error": "Transfer-Encoding not supported"})
                return None
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len)
            except ValueError:
                _json_response(self, 400, {"error": "invalid Content-Length"})
                return None
            if length < 0:
                _json_response(self, 400, {"error": "negative Content-Length"})
                return None
            if length > MAX_BODY_BYTES:
                _json_response(self, 413, {"error": "request body exceeds limit"})
                return None
            raw = self.rfile.read(length) if length else b"{}"
            try:
                decoded = raw.decode("utf-8")
                payload = json.loads(decoded)
            except (UnicodeDecodeError, json.JSONDecodeError):
                _json_response(self, 400, {"error": "invalid UTF-8 JSON body"})
                return None
            if not isinstance(payload, dict):
                _json_response(self, 400, {"error": "JSON body must be an object"})
                return None
            return payload

        def do_POST(self) -> None:
            if not self._authorize_post():
                return
            path = urlparse(self.path).path
            payload = self._read_json_object()
            if payload is None:
                return
            try:
                self._dispatch_post(path, payload)
            except (
                RunIntakeError,
                ScenarioLifecycleError,
                ValueError,
                KeyError,
                TypeError,
                ImportError,
                FileNotFoundError,
                OSError,
                yaml.YAMLError,
            ) as exc:
                _json_response(self, 400, {"error": str(exc)})

        def _dispatch_post(self, path: str, payload: Dict[str, Any]) -> None:
            if path == "/api/deletion/plan":
                files = payload.get("scenario_files") or []
                if not isinstance(files, list) or not all(
                    isinstance(item, str) for item in files
                ):
                    _json_response(
                        self, 400, {"error": "scenario_files must be a list of strings"}
                    )
                    return
                plan = plan_scenario_deletion(files, repo_root=root)
                with cache_lock:
                    plan_cache[plan.approval_token] = plan
                _json_response(
                    self,
                    200,
                    {
                        "plan": plan.to_dict(),
                        "summary_plain": format_deletion_plan_markdown(plan),
                    },
                )
                return
            if path == "/api/deletion/apply":
                approval = payload.get("approval_token")
                if not isinstance(approval, str) or not approval.strip():
                    _json_response(self, 400, {"error": "approval_token required"})
                    return
                with cache_lock:
                    cached = plan_cache.get(approval)
                if cached is None:
                    _json_response(
                        self, 403, {"error": "unknown or expired deletion plan token"}
                    )
                    return
                actions = apply_scenario_deletion(
                    cached,
                    approval_token=approval,
                    delete_remote_branches=bool(payload.get("delete_remote_branches")),
                )
                with cache_lock:
                    plan_cache.pop(approval, None)
                _json_response(self, 200, {"ok": True, "actions": actions})
                return
            if path == "/api/grid-poi/add":
                from analytics.run_intake_grid_poi import add_grid_poi_entry

                added = add_grid_poi_entry(
                    payload, user_catalog_path=rt_dir / "grid_poi_user.yaml"
                )
                _json_response(self, 200, {"ok": True, **added})
                return
            if path == "/api/power-curve/add":
                from analytics.run_intake_power_curves import (
                    add_library_curve,
                    add_manual_curve,
                )

                mode = str(payload.get("mode") or "")
                if not curve_store.resolve().is_relative_to(REPO_ROOT.resolve()):
                    curve_store.parent.mkdir(parents=True, exist_ok=True)
                if mode == "upload":
                    added = add_manual_curve(payload, store_path=curve_store)
                elif mode == "library":
                    added = add_library_curve(payload, store_path=curve_store)
                else:
                    _json_response(
                        self, 400, {"error": "mode must be upload or library"}
                    )
                    return
                _json_response(self, 200, {"ok": True, **added})
                return
            if path == "/api/intake/finish":
                result = persist_intake_submission(
                    payload,
                    root,
                    scenario_dir=scen_dir,
                    runtime_dir=rt_dir,
                )
                _json_response(self, 200, {"ok": True, **result})
                return
            _json_response(self, 404, {"error": "unknown endpoint"})

    return IntakeHandler


def serve_intake(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    selected: Optional[str] = None,
    scenario_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    runtime_dir: Optional[Path] = None,
    curve_store_path: Optional[Path] = None,
    open_browser: bool = False,
    allow_non_loopback: bool = False,
) -> None:
    """Run the loopback-only intake assistant until interrupted."""
    if not allow_non_loopback and host.lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback host {host!r}; pass allow_non_loopback=True to override"
        )
    root = Path(repo_root or REPO_ROOT).resolve()
    folder = Path(scenario_dir or SCENARIO_DIR)
    csrf_token = secrets.token_urlsafe(32)
    html = render_intake_html(
        scenarios=list_scenarios(folder),
        selected=selected,
        intake_assistant_mode=True,
        scenario_dir=folder,
        csrf_token=csrf_token,
    )
    handler = make_handler(
        html=html,
        repo_root=root,
        csrf_token=csrf_token,
        runtime_dir=runtime_dir,
        scenario_dir=folder,
        curve_store_path=curve_store_path,
    )
    with ThreadingHTTPServer((host, port), handler) as server:
        server.daemon_threads = True
        url = f"http://{host}:{port}/"
        print(url)
        print(
            "Intake assistant: guided pages, plain-language help, and scenario cleanup "
            "(this computer only). Press Ctrl+C to stop."
        )
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")


__all__ = [
    "CSRF_HEADER",
    "LOOPBACK_HOSTS",
    "MAX_BODY_BYTES",
    "make_handler",
    "serve_intake",
]
