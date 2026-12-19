"""Local intake assistant server: wizard UI + scenario deletion API (#2541)."""

from __future__ import annotations

import json
import mimetypes
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from analytics.run_intake import (
    SCENARIO_DIR,
    RunIntakeError,
    list_scenarios,
    persist_intake_submission,
    render_intake_html,
)
from analytics.scenario_lifecycle import (
    ScenarioLifecycleError,
    apply_scenario_deletion,
    format_deletion_plan_markdown,
    plan_scenario_deletion,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(
    *,
    html: str,
    repo_root: Path,
) -> type[BaseHTTPRequestHandler]:
    page = html.encode("utf-8")

    class IntakeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/run_intake.html", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            if path == "/api/capabilities":
                _json_response(
                    self,
                    200,
                    {
                        "intake_assistant": True,
                        "deletion_api": True,
                        "intake_finish_api": True,
                        "repo_root": str(repo_root),
                    },
                )
                return
            candidate = repo_root / path.lstrip("/")
            if candidate.is_file() and ".." not in path:
                data = candidate.read_bytes()
                ctype = (
                    mimetypes.guess_type(str(candidate))[0]
                    or "application/octet-stream"
                )
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                _json_response(self, 400, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                _json_response(self, 400, {"error": "JSON body must be an object"})
                return
            if path == "/api/deletion/plan":
                files = payload.get("scenario_files") or []
                if not isinstance(files, list):
                    _json_response(
                        self, 400, {"error": "scenario_files must be a list"}
                    )
                    return
                try:
                    plan = plan_scenario_deletion(files, repo_root=repo_root)
                    _json_response(
                        self,
                        200,
                        {
                            "plan": plan.to_dict(),
                            "summary_plain": format_deletion_plan_markdown(plan),
                        },
                    )
                except ScenarioLifecycleError as exc:
                    _json_response(self, 400, {"error": str(exc)})
                return
            if path == "/api/deletion/apply":
                plan_dict = payload.get("plan")
                token = payload.get("approval_token")
                if not isinstance(plan_dict, dict) or not isinstance(token, str):
                    _json_response(
                        self, 400, {"error": "plan and approval_token required"}
                    )
                    return
                from analytics.scenario_lifecycle import DeletionPlan

                plan = DeletionPlan(
                    repo_root=str(plan_dict.get("repo_root") or repo_root),
                    scenario_files=tuple(plan_dict.get("scenario_files") or ()),
                    scenario_paths=tuple(plan_dict.get("scenario_paths") or ()),
                    protected_skip=tuple(plan_dict.get("protected_skip") or ()),
                    repository_references=tuple(
                        plan_dict.get("repository_references") or ()
                    ),
                    shared_reference_blockers=tuple(
                        plan_dict.get("shared_reference_blockers") or ()
                    ),
                    worktrees=tuple(plan_dict.get("worktrees") or ()),
                    local_branches=tuple(plan_dict.get("local_branches") or ()),
                    remote_branches=tuple(plan_dict.get("remote_branches") or ()),
                    local_venvs=tuple(plan_dict.get("local_venvs") or ()),
                    bundle_dependents=tuple(plan_dict.get("bundle_dependents") or ()),
                    remote_main_note=str(plan_dict.get("remote_main_note") or ""),
                    approval_token=str(plan_dict.get("approval_token") or ""),
                )
                try:
                    actions = apply_scenario_deletion(
                        plan,
                        approval_token=token,
                        delete_remote_branches=bool(
                            payload.get("delete_remote_branches")
                        ),
                    )
                    _json_response(self, 200, {"ok": True, "actions": actions})
                except ScenarioLifecycleError as exc:
                    _json_response(self, 400, {"error": str(exc)})
                return
            if path == "/api/grid-poi/add":
                from analytics.run_intake_grid_poi import add_grid_poi_entry

                try:
                    added = add_grid_poi_entry(payload)
                except (KeyError, ValueError, TypeError) as exc:
                    _json_response(self, 400, {"error": str(exc)})
                    return
                _json_response(self, 200, {"ok": True, **added})
                return
            if path == "/api/power-curve/add":
                from analytics.run_intake_power_curves import (
                    add_library_curve,
                    add_manual_curve,
                )

                mode = str(payload.get("mode") or "")
                try:
                    if mode == "upload":
                        added = add_manual_curve(payload)
                    elif mode == "library":
                        added = add_library_curve(payload)
                    else:
                        _json_response(
                            self, 400, {"error": "mode must be upload or library"}
                        )
                        return
                except (KeyError, ValueError, ImportError, TypeError) as exc:
                    _json_response(self, 400, {"error": str(exc)})
                    return
                _json_response(self, 200, {"ok": True, **added})
                return
            if path == "/api/intake/finish":
                if not isinstance(payload, dict):
                    _json_response(self, 400, {"error": "submission object required"})
                    return
                try:
                    result = persist_intake_submission(payload, repo_root)
                    _json_response(self, 200, {"ok": True, **result})
                except RunIntakeError as exc:
                    _json_response(self, 400, {"error": str(exc)})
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
    open_browser: bool = False,
) -> None:
    """Run the intake assistant until interrupted."""
    root = Path(repo_root or REPO_ROOT)
    folder = Path(scenario_dir or SCENARIO_DIR)
    html = render_intake_html(
        scenarios=list_scenarios(folder),
        selected=selected,
        intake_assistant_mode=True,
    )
    handler = make_handler(html=html, repo_root=root)
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{port}/"
    print(url)
    print(
        "Intake assistant: guided pages, plain-language help, and scenario cleanup "
        "(this computer only). Press Ctrl+C to stop."
    )
    if open_browser:
        subprocess.run(["open", url], check=False)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


__all__ = ["serve_intake"]
