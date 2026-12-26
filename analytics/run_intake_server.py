"""Local intake assistant server: wizard UI + scenario deletion API (#2541)."""

from __future__ import annotations

import html as html_lib
import json
import math
import os
import re
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence
from urllib.parse import urlparse

import yaml

from analytics.run_intake import (
    SCENARIO_DIR,
    RunIntakeError,
    list_scenarios,
    persist_intake_submission,
    render_intake_html,
)
from analytics.run_intake_evidence_guards import (
    evaluate_step2_evidence_guards,
    validate_evidence_submission_patch,
)
from analytics.scenario_lifecycle import (
    DeletionPlan,
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DEFAULTS_PATH = REPO_ROOT / "config" / "run_intake" / "server_defaults.yaml"
SERVER_DEFAULTS_SCHEMA = "dutchbay.run_intake.server_defaults.v1"
_SERVER_DEFAULT_KEYS = (
    "default_port",
    "ephemeral_port",
    "oneshot_idle_timeout_seconds",
    "idle_poll_interval_seconds",
)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BODY_BYTES = 1_048_576  # arch01: HTTP request body cap (1 MiB)
CSRF_HEADER = "X-Run-Intake-Token"


@dataclass(frozen=True)
class IntakeServeResult:
    """Outcome returned by :func:`serve_intake` when the HTTP loop exits."""

    finished: bool
    record: Optional[Dict[str, Any]]
    bound_port: int
    timed_out: bool


def load_server_defaults(path: Path = SERVER_DEFAULTS_PATH) -> Dict[str, Any]:
    """Load config-first run-intake HTTP server defaults fail-closed."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != SERVER_DEFAULTS_SCHEMA:
        raise ValueError(f"{path}: schema must be {SERVER_DEFAULTS_SCHEMA!r}")
    block = raw.get("defaults")
    if not isinstance(block, Mapping) or set(block) != set(_SERVER_DEFAULT_KEYS):
        raise ValueError(
            f"{path}: defaults must hold exactly {sorted(_SERVER_DEFAULT_KEYS)}"
        )
    out: Dict[str, Any] = {}
    for key in ("default_port", "ephemeral_port"):
        out[key] = _validate_port(block[key], f"{path}: defaults.{key}")
    for key in ("oneshot_idle_timeout_seconds", "idle_poll_interval_seconds"):
        val = block[key]
        if (
            isinstance(val, bool)
            or not isinstance(val, (int, float))
            or not math.isfinite(float(val))
            or float(val) <= 0.0
        ):
            raise ValueError(f"{path}: defaults.{key} must be a finite number > 0")
        out[key] = float(val)
    return out


_MAX_TCP_PORT = 65535  # arch01: RFC 793 maximum TCP port number


def _validate_port(value: Any, name: str = "port") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer in 0..{_MAX_TCP_PORT}")
    if not (0 <= value <= _MAX_TCP_PORT):
        raise ValueError(f"{name}={value!r} out of range; expected 0..{_MAX_TCP_PORT}")
    return int(value)


def _validate_idle_timeout(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise ValueError(
            f"idle_timeout_seconds={value!r} must be a finite positive number."
        )
    return float(value)


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)
    handler.wfile.flush()


_ABS_PATH_SCRUB_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s'\";,)]+|/(?:Users|Volumes|private|var|tmp|etc|home|opt|root|srv|usr)(?:/[^\s'\";,)]*)+)"
)
_MAX_CLIENT_ERROR_CHARS = 300  # arch01: sanitized HTTP error message character cap


def _is_clean_authority_url(parsed: Any) -> bool:
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.path != ""
        or parsed.params != ""
        or parsed.query != ""
        or parsed.fragment != ""
    ):
        return False
    try:
        _ = parsed.port
    except ValueError:
        return False
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def _is_loopback_host(header_value: str) -> bool:
    if not isinstance(header_value, str):
        return False
    cleaned = header_value.strip()
    if (
        not cleaned
        or "@" in cleaned
        or "\\" in cleaned
        or any(ch.isspace() or not ch.isprintable() for ch in cleaned)
    ):
        return False
    try:
        parsed = urlparse(f"http://{cleaned}")
    except ValueError:
        return False
    return _is_clean_authority_url(parsed)


def _is_loopback_origin(header_value: str) -> bool:
    if not isinstance(header_value, str):
        return False
    cleaned = header_value.strip()
    if (
        not cleaned
        or cleaned.lower() == "null"
        or "@" in cleaned
        or "\\" in cleaned
        or any(ch.isspace() or not ch.isprintable() for ch in cleaned)
    ):
        return False
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and _is_clean_authority_url(parsed)


def _sanitize_client_error(
    exc: Exception, *, sensitive_paths: Sequence[Path] = ()
) -> str:
    """Return a client-safe error summary stripped of host filesystem paths and IO internals."""
    if isinstance(exc, ImportError):
        return "required optional dependency unavailable"
    if isinstance(exc, yaml.YAMLError):
        return "invalid YAML payload"
    if isinstance(exc, FileNotFoundError):
        return "requested file or resource was not found"
    if isinstance(exc, OSError):
        return "filesystem operation failed"
    message = str(exc).strip() or "invalid request"
    for candidate in sensitive_paths:
        for variant in (str(candidate), str(candidate.resolve())):
            if variant and variant != "/":
                message = message.replace(variant, "<redacted-path>")
    message = _ABS_PATH_SCRUB_RE.sub("<redacted-path>", message)
    if len(message) > _MAX_CLIENT_ERROR_CHARS:
        message = message[:_MAX_CLIENT_ERROR_CHARS] + "..."
    return message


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
    initial_evidence_submissions: Optional[Mapping[str, Any]] = None,
    on_finish: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_activity: Optional[Callable[[], None]] = None,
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
    evidence_store: Dict[str, Any] = (
        dict(initial_evidence_submissions) if initial_evidence_submissions else {}
    )
    cache_lock = threading.Lock()
    evidence_lock = threading.Lock()

    sensitive_roots: tuple[Path, ...] = (root, rt_dir, scen_dir, curve_store)

    class IntakeHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _check_host_and_origin(self, *, require_origin: bool = False) -> bool:
            host_values = self.headers.get_all("Host") or []
            if len(host_values) != 1 or not _is_loopback_host(host_values[0]):
                _json_response(self, 403, {"error": "non-loopback Host refused"})
                return False
            origin_values = self.headers.get_all("Origin") or []
            if len(origin_values) > 1:
                _json_response(self, 403, {"error": "cross-origin request refused"})
                return False
            if len(origin_values) == 1:
                if not _is_loopback_origin(origin_values[0]):
                    _json_response(self, 403, {"error": "cross-origin request refused"})
                    return False
            elif require_origin:
                _json_response(self, 403, {"error": "cross-origin request refused"})
                return False
            return True

        def do_OPTIONS(self) -> None:
            _json_response(self, 405, {"error": "method not allowed"})

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                if not self._check_host_and_origin():
                    return
                if on_activity is not None:
                    on_activity()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(page)
                self.wfile.flush()
                return
            if path == "/api/health":
                if not self._check_host_and_origin():
                    return
                _json_response(self, 200, {"ok": True})
                return
            if path == "/api/evidence/status":
                if not self._check_host_and_origin():
                    return
                if on_activity is not None:
                    on_activity()
                with evidence_lock:
                    snapshot = dict(evidence_store)
                try:
                    report = evaluate_step2_evidence_guards(snapshot)
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    OSError,
                    yaml.YAMLError,
                ) as exc:
                    _json_response(
                        self,
                        400,
                        {
                            "error": _sanitize_client_error(
                                exc, sensitive_paths=sensitive_roots
                            )
                        },
                    )
                    return
                except Exception:  # noqa: BLE001 - never leak internal tracebacks
                    _json_response(self, 500, {"error": "internal server error"})
                    return
                _json_response(self, 200, report.to_dict())
                return
            if not self._check_host_and_origin():
                return
            _json_response(self, 404, {"error": "not found"})

        def _authorize_post(self) -> bool:
            if not self._check_host_and_origin():
                return False
            supplied = self.headers.get(CSRF_HEADER, "")
            if not supplied or not secrets.compare_digest(supplied, token):
                _json_response(self, 403, {"error": "missing or invalid CSRF token"})
                return False
            if on_activity is not None:
                on_activity()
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
                _json_response(
                    self,
                    400,
                    {
                        "error": _sanitize_client_error(
                            exc, sensitive_paths=sensitive_roots
                        )
                    },
                )
            except Exception:  # noqa: BLE001 - sanitize unexpected server exceptions
                _json_response(self, 500, {"error": "internal server error"})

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
            if path == "/api/evidence/submit":
                patch = validate_evidence_submission_patch(payload)
                with evidence_lock:
                    evidence_store.update(patch)
                    snapshot = dict(evidence_store)
                report = evaluate_step2_evidence_guards(snapshot)
                status_by_id = {
                    str(g["guard_id"]): str(g["status"]) for g in report.guards
                }
                submission_accepted = all(
                    status_by_id.get(gid) == "submitted" for gid in patch
                )
                _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "submission_accepted": submission_accepted,
                        "evidence_guards": report.to_dict(),
                    },
                )
                return
            if path == "/api/intake/finish":
                result = persist_intake_submission(
                    payload,
                    root,
                    scenario_dir=scen_dir,
                    runtime_dir=rt_dir,
                )
                with evidence_lock:
                    snapshot = dict(evidence_store)
                evidence_report = evaluate_step2_evidence_guards(snapshot)
                response_payload = {
                    "ok": True,
                    **result,
                    "evidence_guards": evidence_report.to_dict(),
                }
                _json_response(self, 200, response_payload)
                if on_finish is not None:
                    on_finish(response_payload)
                return
            _json_response(self, 404, {"error": "unknown endpoint"})

    return IntakeHandler


def serve_intake(
    *,
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    selected: Optional[str] = None,
    scenario_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    runtime_dir: Optional[Path] = None,
    curve_store_path: Optional[Path] = None,
    open_browser: bool = False,
    allow_non_loopback: bool = False,
    exit_on_finish: bool = False,
    idle_timeout_seconds: Optional[float] = None,
    on_finish_record: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_ready: Optional[Callable[[int, str], None]] = None,
) -> IntakeServeResult:
    """Run the loopback-only intake assistant with optional RFC-8252 one-shot exit."""
    if not allow_non_loopback and host.lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback host {host!r}; pass allow_non_loopback=True to override"
        )
    timeout = _validate_idle_timeout(idle_timeout_seconds)
    defaults = load_server_defaults()
    bind_port = (
        _validate_port(port, "port")
        if port is not None
        else int(
            defaults["ephemeral_port"] if exit_on_finish else defaults["default_port"]
        )
    )
    poll_interval = float(defaults["idle_poll_interval_seconds"])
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

    state_lock = threading.Lock()
    last_activity = time.monotonic()
    finished_event = threading.Event()
    timed_out_event = threading.Event()
    stop_watchdog = threading.Event()
    captured: Dict[str, Optional[Dict[str, Any]]] = {"record": None}
    shutdown_started = False
    server_ref: Dict[str, Optional[ThreadingHTTPServer]] = {"server": None}

    def _trigger_shutdown() -> None:
        nonlocal shutdown_started
        with state_lock:
            if shutdown_started:
                return
            shutdown_started = True
        srv = server_ref["server"]
        if srv is not None:
            threading.Thread(target=srv.shutdown, daemon=True).start()

    def _record_activity() -> None:
        nonlocal last_activity
        with state_lock:
            last_activity = time.monotonic()

    def _handle_finish(response_payload: Dict[str, Any]) -> None:
        with state_lock:
            if captured["record"] is None:
                captured["record"] = dict(response_payload)
                first_record = captured["record"]
            else:
                first_record = None
        if first_record is not None and on_finish_record is not None:
            on_finish_record(first_record)
        finished_event.set()
        if exit_on_finish:
            _trigger_shutdown()

    handler = make_handler(
        html=html,
        repo_root=root,
        csrf_token=csrf_token,
        runtime_dir=runtime_dir,
        scenario_dir=folder,
        curve_store_path=curve_store_path,
        on_finish=_handle_finish,
        on_activity=_record_activity,
    )
    with ThreadingHTTPServer((host, bind_port), handler) as server:
        server.daemon_threads = True
        server_ref["server"] = server
        server_addr = getattr(server, "server_address", None)
        bound_port = int(server_addr[1]) if server_addr is not None else bind_port
        url = f"http://{host}:{bound_port}/"
        watchdog: Optional[threading.Thread] = None
        try:
            if timeout is not None:

                def _watch_idle() -> None:
                    while not stop_watchdog.is_set() and not finished_event.is_set():
                        with state_lock:
                            elapsed = time.monotonic() - last_activity
                        remaining = timeout - elapsed
                        if remaining <= 0.0:
                            with state_lock:
                                if not finished_event.is_set():
                                    timed_out_event.set()
                            _trigger_shutdown()
                            return
                        stop_watchdog.wait(min(poll_interval, remaining))

                watchdog = threading.Thread(target=_watch_idle, daemon=True)
                watchdog.start()

            print(url, flush=True)
            if exit_on_finish:
                print(
                    "Intake assistant (one-shot mode, this computer only): exits after "
                    "a validated intake finish submission."
                )
            else:
                print(
                    "Intake assistant: guided pages, plain-language help, and scenario cleanup "
                    "(this computer only). Press Ctrl+C to stop."
                )
            if on_ready is not None:
                on_ready(bound_port, csrf_token)
            if open_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nStopped.")
        finally:
            stop_watchdog.set()
            if watchdog is not None:
                watchdog.join(timeout=1.0)

    return IntakeServeResult(
        finished=finished_event.is_set(),
        record=captured["record"],
        bound_port=bound_port,
        timed_out=timed_out_event.is_set(),
    )


__all__ = [
    "CSRF_HEADER",
    "IntakeServeResult",
    "LOOPBACK_HOSTS",
    "MAX_BODY_BYTES",
    "SERVER_DEFAULTS_PATH",
    "SERVER_DEFAULTS_SCHEMA",
    "load_server_defaults",
    "make_handler",
    "serve_intake",
]
