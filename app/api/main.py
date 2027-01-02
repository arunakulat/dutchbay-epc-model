"""Unified FastAPI application for the DutchBay EPC model.

Composes the existing surfaces under one app and adds the wizard-facing
``POST /v1/cases`` endpoint. The whole client-data surface is version-pinned under
``/v1`` (#841 contract freeze) so the public contract is stable and future changes
are additive (a breaking change lands as ``/v2``, never a mutation of ``/v1``):

* ``POST /v1/cases``        — run a lender case from a ``WindFarmInputs`` submission
                              (synchronous, frozen-AEP; returns ``CaseResult``).
* ``POST /v1/cases/surface`` — the same run, projected into the wizard result surface
                              (``CaseSurface``: KPI cards + tornado/global-SA charts +
                              capital-risk headline + artifact links) — #844.
* ``POST /v1/cases/report.html`` — the same run, rendered as an HTML report.
* ``POST /v1/cases/report.pdf``  — the same run, rendered as a PDF (optional WeasyPrint).
* ``POST /v1/cases/report.xlsx`` — the same run, emitted as the executive workbook (.xlsx) — #844.
* ``POST /v1/jobs`` + ``/v1/jobs/{id}`` + ``/v1/jobs/{id}/events`` — the async live-ERA5 path.
* ``POST /v1/run-pipeline`` — the lower-level inline-config route (``api.pipeline_api``).
* ``/v1/sensitivity/*``     — the tornado/sensitivity surface (``api.sensitivity_api``).
* ``POST /v1/token``        — exchange credentials for a bearer JWT.
* ``GET /health``           — liveness probe (deliberately UNVERSIONED infra endpoint;
                              self-reports the body-level ``API_CONTRACT_VERSION``).
* ``GET /health/readiness`` — readiness diagnostic (#995): reports whether runtime-critical
                              config (the Copernicus CDS endpoint + credential) is PRESENT,
                              as booleans only — it never echoes a value. Also reports the
                              CASPER availability of the deployed optional extras and the
                              runtime identity, so a deployment can be verified without shell
                              or deploy access; ``?deep=true`` additionally import-checks each
                              package, catching installed-but-unimportable native deps.

The endpoint only orchestrates: it validates inputs (Pydantic), maps the form to
a scenario (``WindFarmInputs.to_scenario_config``), and delegates the compute to
the canonical engine via the service seam (``run_finance_case``). No finance
logic here (Dolphin).

Serve with: ``uvicorn app.api.main:app``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import re
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Optional, TypeVar

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from analytics.aep_provenance import AepProvenanceError
from analytics.aep_reconciliation import AepReconciliationError
from analytics.executive_workbook import emit_executive_workbook_from_pipeline
from analytics.schema_guard import ConfigValidationError
from api.pipeline_api import (
    configure_compute_runner as configure_pipeline_compute_runner,
)
from api.pipeline_api import router as pipeline_router
from api.request_limits import RequestSizeMiddleware
from api.sensitivity_api import SensitivityInput, SensitivityTornadoRow, run_tornado
from app.api.auth import (
    SignOutRecordsUnavailable,
    ensure_revocation_store_ready,
    extract_client_ip,
    get_current_subject,
    rate_limited_login_for_access_token,
    security_posture_booleans,
)
from app.api.commercial_router import router as commercial_router
from app.api.config import (
    SYNC_ROUTE_MAX_CONCURRENCY,
    SYNC_ROUTE_TIMEOUT_SECONDS,
    load_serving_security_limits,
)
from app.api.jobs_router import router as jobs_router
from app.api.responses import API_CONTRACT_VERSION, CaseResult
from app.api.screening_router import router as screening_router
from app.api.security import SecurityHeadersMiddleware
from app.api.surface import CaseSurface
from app.api.workspaces_router import router as workspaces_router
from app.models.inputs import CaseRequestInputs
from app.ops.extras import DEFAULT_DISTRIBUTION, probe_extras
from app.reports.renderer import (
    ReportDependencyError,
    render_report_html,
    render_report_pdf,
    require_pdf_backend,
)
from app.reports.report_model import ReportContext
from app.reports.report_orchestration import (
    build_report_context_from_case,
    compute_report_sensitivity,
    run_report_case,
)
from app.services.form_edits import refuse_edits_without_effect
from app.services.pipeline_service import refusals_as_config_errors, run_finance_case

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize configured durable sign-out records eagerly on application startup."""
    try:
        ensure_revocation_store_ready()
    except SignOutRecordsUnavailable:
        logger.warning(
            "Sign-out records could not be opened at startup; "
            "authenticated routes and logins will fail closed with HTTP 503."
        )
    yield


app = FastAPI(
    title="DutchBay EPC Model API",
    version="1.0.0",
    description=(
        "Lender-grade multi-technology (wind, solar, BESS, mini-hydro, hybrid) "
        "project-finance engine, served as a web API."
    ),
    lifespan=_lifespan,
)

#: The canonical public URL prefix (#841 contract freeze). Every client-data route is
#: mounted under ``/v1``, so the whole public surface is version-pinned at the URL: a
#: future breaking change lands additively as a ``/v2`` mount rather than mutating
#: ``/v1`` in place. ``/health`` is deliberately left UNVERSIONED (an infra liveness
#: probe, not a client-data contract; it self-reports :data:`API_CONTRACT_VERSION` in
#: its body). The URL prefix pins the *surface*; the body-level ``API_CONTRACT_VERSION``
#: and the pinned ``operation_id``s pin the response *shape* and the SDK method names.
API_V1_PREFIX = "/v1"

app.add_middleware(
    RequestSizeMiddleware,
    measurement_paths=frozenset({f"{API_V1_PREFIX}/measurements/qc"}),
)

# Production hardening (#944): stamp security headers on every response and, in the #858
# production posture, take the interactive docs (/docs, /redoc, /openapi.json) offline.
# Added as the outermost middleware so its header injection covers every route — the
# versioned /v1 API, the HTMX wizard, /static, and /health alike — and its production
# docs gate short-circuits before routing. Pure-ASGI (see app.api.security) so it does
# not buffer the streaming SSE job-events response.
app.add_middleware(SecurityHeadersMiddleware)

# ``public_router`` carries the versioned endpoints defined directly in this module
# (token + the /cases* case runs + the sensitivity tornado). It is mounted once, under
# /v1, alongside the pre-existing routers — one canonical surface, no forked copies to
# drift, and no duplicate OpenAPI operationIds (CASPER: one clear, predictable surface).
public_router = APIRouter()

# Unify the pre-existing surfaces under one app (Sprint 1 roadmap), all under /v1. Every
# compute surface is auth-gated via Depends(get_current_subject); only /health (infra,
# unversioned) and /v1/token are public. The /sensitivity surface is composed here as
# gated routes rather than a mounted sub-app: a mount is an opaque ASGI boundary that does
# NOT inherit the parent's auth dependency, which is how /sensitivity/* was reachable
# anonymously.
app.include_router(
    pipeline_router,
    prefix=API_V1_PREFIX,
    tags=["pipeline"],
    dependencies=[Depends(get_current_subject)],
)
app.include_router(
    jobs_router, prefix=API_V1_PREFIX
)  # async live-ERA5 job path (Sprint 2 PR E)
app.include_router(
    workspaces_router, prefix=API_V1_PREFIX
)  # multi-tenant workspace & token revocation routes (#3049)
app.include_router(
    commercial_router, prefix=API_V1_PREFIX
)  # commercial org quotas, pack credits, API keys, webhooks & batch exports (#3058)
app.include_router(
    screening_router, prefix=API_V1_PREFIX
)  # open-data screening badges & measurement QC routes (#3056)

# Serve the HTMX wizard's static assets (CSS + vendored htmx.min.js) under /static. The
# directory is resolved from this file's location (``app/api/main.py`` → ``app/web/static``)
# so it is independent of the process working directory. This is the wizard UI (#843), a
# server-rendered surface layered on top of the versioned /v1 JSON API; the mount and the
# web router below are purely additive and do not touch any /v1 route or /health.
_WEB_STATIC_DIR = Path(__file__).resolve().parents[1] / "web" / "static"
app.mount("/static", StaticFiles(directory=str(_WEB_STATIC_DIR)), name="static")


@app.get("/health", tags=["ops"])
def health() -> dict[str, str]:
    """Liveness probe + the public API contract version (#841)."""
    return {"status": "ok", "contract_version": API_CONTRACT_VERSION}


#: Runtime-critical config keys the readiness probe reports on. Presence only — the CDS
#: endpoint URL is non-secret but the credential is, so the probe deliberately reports a
#: BOOLEAN for each (never the value), which is safe to expose on an unauthenticated infra
#: route. Live ERA5 retrieval reads these via the ``cdsapi`` client (see
#: :mod:`wind_resource.era5_fetcher`); the values are injected as Fly ``[env]`` (URL) and
#: ``fly secrets set`` (key) — see ``docs/deploy/DEPLOY.md``.
def _distribution_version() -> str | None:
    """Installed version of this project, or ``None`` in a bare source checkout.

    CASPER: a source tree with no recorded metadata is a legitimate state (local dev), so the
    absence degrades to ``None`` rather than failing an infra route.
    """
    try:
        import importlib.metadata as _md

        return _md.version(DEFAULT_DISTRIBUTION)
    except Exception:  # noqa: BLE001 - never crash a health route over provenance
        return None


_READINESS_ENV_KEYS = ("CDSAPI_URL", "CDSAPI_KEY")


def _without_error_text(extra: str, status: dict[str, Any]) -> dict[str, Any]:
    """Keep the kind of each package error and write its text to the server log only.

    The route answers without a login, and the text can hold paths of the server.
    """
    for package in status["packages"]:
        for key in ("import_error", "marker_error"):
            text = package.get(key)
            if text:
                logger.warning(
                    "Extra %s, package %s: %s", extra, package["distribution"], text
                )
                kind = str(text).split(":", 1)[0]
                package[key] = (
                    f"{kind if kind.isidentifier() else 'error'}; see the server log"
                )
    return status


@app.get("/health/readiness", tags=["ops"])
def readiness(deep: bool = False) -> dict[str, Any]:
    """Readiness diagnostic (#995): confirm runtime-critical config is present without
    exposing any value.

    Reports a boolean per key in :data:`_READINESS_ENV_KEYS` — ``true`` iff the environment
    variable is set and non-blank — so an operator (or a deploy smoke check) can confirm the
    Copernicus CDS endpoint *and* credential are wired into the staging/production runtime
    without the route ever echoing a secret. ``ready`` is the AND of every check; the route
    itself always returns 200 (it is a diagnostic, not a gate — a liveness ``/health`` failure
    is what pulls the instance).

    Also reports the CASPER availability of the optional extras the deployed image installs
    (``Dockerfile``: ``.[api,jobs,report]``), so the running instance can be verified WITHOUT
    shell or deploy access to the machine. ``runtime`` carries the interpreter/platform identity
    for the same reason.

    ``deep=true`` additionally imports each installed package, catching the
    installed-but-unimportable case — WeasyPrint present while the pango/cairo system libraries
    are missing from the image is the failure this exists to detect. It costs real import time,
    so it is opt-in and never runs on the default probe.

    ``ready`` deliberately keeps its original meaning — the AND of the environment checks only.
    Extras are reported as diagnosis, not folded into the gate, so this addition cannot change
    the behaviour of any existing caller.
    """
    checks = {
        key.lower(): bool(os.environ.get(key, "").strip())
        for key in _READINESS_ENV_KEYS
    }
    # CASPER at the CALL SITE too, not only inside the probe. The probe guards each package
    # individually, but a catastrophic failure (an unreadable metadata store, or a defect here)
    # must still not take down an infra route whose whole job is to be reachable when things are
    # wrong. A probe failure degrades to an explicit error record, never a 5xx.
    try:
        extras: dict[str, Any] = {
            st.extra: _without_error_text(st.extra, st.as_dict())
            for st in probe_extras(deep=deep)
        }
        extras_error: Optional[str] = None
    except (
        Exception
    ) as exc:  # noqa: BLE001 - a diagnostic must never be the thing that breaks
        logger.warning("The readiness probe of the extras failed", exc_info=True)
        extras, extras_error = {}, f"{type(exc).__name__}; see the server log"
    return {
        "status": "ok",
        "contract_version": API_CONTRACT_VERSION,
        "ready": all(checks.values()),
        "checks": checks,
        "extras": extras,
        # Unknown is not the same as healthy: a failed probe reports False, not a vacuous True
        # from an empty mapping.
        "extras_available": bool(extras)
        and all(st["available"] for st in extras.values()),
        "extras_error": extras_error,
        "security_posture": security_posture_booleans(
            app_docs_disabled=app.docs_url is None
        ),
        "runtime": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "distribution": DEFAULT_DISTRIBUTION,
            "version": _distribution_version(),
        },
    }


class TokenRequest(BaseModel):
    """Credentials submitted to ``POST /token`` to obtain a bearer token.

    A JSON body (not an OAuth2 form) so the feature needs no ``python-multipart``
    dependency — keeping the strict requirements lock + security gate intact.
    """

    model_config = ConfigDict(extra="forbid")

    username: str
    password: str


class TokenResponse(BaseModel):
    """The bearer token issued by ``POST /token``."""

    access_token: str
    token_type: str = "bearer"


@public_router.post("/token", response_model=TokenResponse, tags=["auth"])
def issue_token(credentials: TokenRequest, request: Request) -> TokenResponse:
    """Exchange a username + password for a short-lived bearer JWT.

    Returns a 401 on bad credentials, a 429 (with ``Retry-After``) when the
    ``(client_ip, username)`` sliding-window rate limit is exceeded, and a 500
    if the server's signing secret (``DUTCHBAY_JWT_SECRET``) is unconfigured.
    """
    token = rate_limited_login_for_access_token(
        credentials.username,
        credentials.password,
        client_ip=extract_client_ip(request),
    )
    return TokenResponse(access_token=token)


_T = TypeVar("_T")


def _sanitise_filename_component(value: str) -> str:
    """Reduce an arbitrary label to a safe ASCII filename component.

    Keeps only ``[A-Za-z0-9._-]`` (collapsing any run of other characters to a single
    underscore) so the value can be interpolated into a ``Content-Disposition`` header
    without breaking the quoted string or injecting header bytes (CR/LF). Defence in depth:
    the only current caller passes a constrained scenario-variant literal, but the report
    context's variant is a free string at the type level. Returns ``"report"`` when nothing
    printable survives.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned or "report"


#: Per-loop concurrency limiter for the synchronous ``/cases*`` computes. ``asyncio`` primitives
#: bind to the loop that first awaits them (3.10+), so rather than construct one at import (which
#: would fail a test suite that spins up several loops) it is created lazily and rebound if the
#: running loop changes. Under uvicorn there is one loop per worker, so it is created once and
#: shared across requests — exactly the bound we want.
_compute_semaphore: Optional[asyncio.Semaphore] = None
_compute_semaphore_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_compute_semaphore() -> Optional[asyncio.Semaphore]:
    """Return the concurrency limiter bound to the running loop (``None`` when disabled)."""
    global _compute_semaphore, _compute_semaphore_loop
    if SYNC_ROUTE_MAX_CONCURRENCY <= 0:
        return None
    loop = asyncio.get_running_loop()
    if _compute_semaphore is None or _compute_semaphore_loop is not loop:
        _compute_semaphore = asyncio.Semaphore(SYNC_ROUTE_MAX_CONCURRENCY)
        _compute_semaphore_loop = loop
    return _compute_semaphore


def _discard_task_result(task: "asyncio.Future[Any]") -> None:
    """Retrieve a (possibly orphaned) task's outcome so asyncio does not warn it was unread."""
    if not task.cancelled():
        task.exception()


async def _run_with_timeout(
    func: Callable[..., _T],
    *args: Any,
    timeout: Optional[float] = None,
) -> _T:
    """Run a blocking callable in the threadpool, concurrency-bounded and time-limited.

    Concurrency is capped by ``_compute_semaphore``: when every slot is occupied the call sheds
    load with ``HTTPException(503)`` rather than queueing. The slot is held by a *shielded* task
    for the worker thread's FULL lifetime, so a compute that exceeds ``timeout`` keeps its slot
    until the (uncancellable) thread actually finishes. That is the crucial property — a bare
    ``wait_for(run_in_threadpool(...))`` would release the threadpool's limiter token on the
    timeout cancellation while the thread ran on, letting slow clients accumulate unbounded
    background compute; holding the slot via ``shield`` preserves real backpressure.

    Returns the callable's result, or raises ``HTTPException(504)`` when it does not finish
    within ``timeout`` seconds. The worker thread cannot be force-cancelled (Python threads are
    not killable), so on timeout the computation runs to completion in the background — the
    ceiling bounds the *client* wait, not the work (honest: no silent over-promise). Exceptions
    raised by ``func`` (e.g. the fail-loud ``HTTPException(400)``) propagate unchanged.
    """
    effective_timeout = SYNC_ROUTE_TIMEOUT_SECONDS if timeout is None else timeout
    sem = _get_compute_semaphore()
    if sem is not None:
        if sem.locked():
            # Every slot taken (including timed-out computes still running) — shed, don't queue.
            raise HTTPException(
                status_code=503,
                detail="Server is at compute capacity; please retry shortly.",
            )
        # Synchronously claim a slot before yielding/scheduling so same-tick concurrent
        # bursts cannot pass sem.locked() together and queue behind the semaphore.
        await sem.acquire()

    async def _guarded() -> _T:
        try:
            return await run_in_threadpool(func, *args)
        finally:
            if sem is not None:
                sem.release()

    try:
        task: "asyncio.Task[_T]" = asyncio.ensure_future(_guarded())
    except BaseException:
        if sem is not None:
            sem.release()
        raise
    task.add_done_callback(_discard_task_result)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=effective_timeout)
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=(
                f"Computation exceeded the {effective_timeout:g}s server time limit."
            ),
        ) from exc


def _pipeline_compute_runner(func: Callable[..., Any], payload: Any) -> Awaitable[Any]:
    """Bind ``api.pipeline_api`` HTTP routes to ``_run_with_timeout``."""
    return _run_with_timeout(func, payload)


configure_pipeline_compute_runner(_pipeline_compute_runner)


def _finance_case(scenario: Mapping[str, Any]) -> dict[str, Any]:
    """Run the finance case; a scenario the engine finds inconsistent is a refusal."""
    with refusals_as_config_errors():
        return run_finance_case(scenario)


def run_case(inputs: CaseRequestInputs) -> CaseResult:
    """Run a lender case from a wizard submission (synchronous, frozen-AEP).

    The request body is validated as ``WindFarmInputs`` or ``ProjectInputs`` by
    FastAPI (a 422 is returned automatically on malformed input). A scenario that the
    engine rejects in strict validation surfaces as a 400 (fail-loud, but graceful).
    Kept as a plain synchronous core so it is directly unit-testable; the HTTP
    endpoint wraps it with auth + a wall-clock timeout.
    """
    try:
        scenario = inputs.to_scenario_config()
        result = _finance_case(scenario)
        refuse_edits_without_effect(
            inputs, result, lambda other: _finance_case(other.to_scenario_config())
        )
    except (
        ConfigValidationError,
        AepReconciliationError,
        AepProvenanceError,
    ) as exc:
        # All three are engine integrity rejections (the AEP guards subclass ValueError
        # but NOT ConfigValidationError): a wizard capacity/CF edit beyond the AEP
        # reconciliation tolerance must surface as a graceful 400, not an uncaught 500.
        raise HTTPException(status_code=400, detail=f"Invalid scenario: {exc}") from exc
    return CaseResult.from_pipeline_result(
        result, scenario_variant=inputs.scenario_variant
    )


def _build_report_context(inputs: CaseRequestInputs) -> ReportContext:
    """Compose the typed case, sensitivity, and context seams for production.

    Maps an engine-rejected scenario to a 400 (fail-loud, graceful), mirroring
    ``run_case``. The ``generated_at`` timestamp is stamped here (production edge)
    so the report-case and context builders stay deterministic.  Production uses
    the full historical sensitivity profile; ordinary tests can exercise each
    seam independently without changing these production defaults.
    """
    try:
        report_case = run_report_case(
            inputs,
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            finance_runner=_finance_case,
        )
    except (
        ConfigValidationError,
        AepReconciliationError,
        AepProvenanceError,
    ) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid scenario: {exc}") from exc
    sensitivity = compute_report_sensitivity(report_case.scenario_config)
    return build_report_context_from_case(report_case, sensitivity)


def build_case_surface(inputs: CaseRequestInputs) -> CaseSurface:
    """Project a completed run into the wizard result surface (#844, synchronous core).

    Reuses the SAME ``ReportContext`` the HTML/PDF report routes build, so the KPI cards,
    tornado, both global-SA charts, and the capital-risk headline the client shows are the
    identical numbers the PDF renders. Pure re-shaping (Dolphin) — no finance recompute — so
    it is KPI-neutral. Kept as a plain synchronous core so it is directly unit-testable; the
    HTTP endpoint wraps it with auth + a wall-clock timeout.
    """
    context = _build_report_context(inputs)
    return CaseSurface.from_report_context(context)


def run_case_workbook(inputs: CaseRequestInputs) -> Response:
    """Build the executive workbook (.xlsx) for a lender case (synchronous core).

    Runs the case (mapping an engine-rejected scenario to a graceful 400, mirroring
    ``run_case``) and emits the existing single-scenario Executive Workbook via the canonical
    ``emit_executive_workbook_from_pipeline`` — no workbook logic is added here (Dolphin). The
    emitter is path-based, so the bytes are read from a private temp file that is always
    unlinked. The download filename is sanitised before it is interpolated into the
    ``Content-Disposition`` header. Kept as a plain synchronous core; the HTTP endpoint wraps
    it with auth + a wall-clock timeout.
    """
    try:
        scenario = inputs.to_scenario_config()
        result = _finance_case(scenario)
        refuse_edits_without_effect(
            inputs, result, lambda other: _finance_case(other.to_scenario_config())
        )
    except (
        ConfigValidationError,
        AepReconciliationError,
        AepProvenanceError,
    ) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid scenario: {exc}") from exc
    fd, path = tempfile.mkstemp(suffix=".xlsx", prefix="dutchbay_workbook_")
    os.close(fd)
    try:
        emit_executive_workbook_from_pipeline(result, path)
        with open(path, "rb") as fh:
            xlsx_bytes = fh.read()
    finally:
        if os.path.exists(path):
            os.unlink(path)
    safe_variant = _sanitise_filename_component(inputs.scenario_variant)
    filename = f"dutchbay_{safe_variant}_workbook.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def run_case_report_html(inputs: CaseRequestInputs) -> HTMLResponse:
    """Build the HTML report for a lender case (synchronous core).

    Kept as a plain synchronous core so it is directly unit-testable; the HTTP
    endpoint wraps it with auth + a wall-clock timeout.
    """
    context = _build_report_context(inputs)
    return HTMLResponse(content=render_report_html(context))


def run_case_report_pdf(inputs: CaseRequestInputs) -> Response:
    """Build the PDF report for a lender case (synchronous core).

    Returns a 503 when the optional WeasyPrint backend is not installed
    (``pip install -e '.[report]'``); the HTML route is unaffected. The download
    filename is sanitised (``_sanitise_filename_component``) before it is
    interpolated into the ``Content-Disposition`` header. Kept as a plain
    synchronous core; the HTTP endpoint wraps it with auth + a wall-clock timeout.
    """
    # Availability is checked before scenario loading, finance, or supplemental
    # sensitivity so a missing optional backend cannot spend ~380 model evaluations
    # before returning the deterministic dependency response.
    try:
        require_pdf_backend()
    except ReportDependencyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    context = _build_report_context(inputs)
    try:
        pdf_bytes = render_report_pdf(context)
    except ReportDependencyError as exc:
        # Retain the established fail-loud map if the backend becomes unavailable
        # between the preflight and rendering calls.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    safe_variant = _sanitise_filename_component(context.scenario_variant)
    filename = f"dutchbay_{safe_variant}_report.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# The ``operation_id``s are pinned (not auto-derived from the function name) so the route's
# client-facing contract is decoupled from internal renames — a generated-SDK method name no
# longer churns when a handler is refactored (CASPER: stable, predictable surface).
@public_router.post(
    "/cases",
    response_model=CaseResult,
    tags=["cases"],
    operation_id="run_case",
)
async def run_case_endpoint(
    inputs: CaseRequestInputs, subject: str = Depends(get_current_subject)
) -> CaseResult:
    """Run a lender case (auth-gated; bounded by the sync-route timeout)."""
    return await _run_with_timeout(run_case, inputs)


@public_router.post(
    "/cases/report.html",
    response_class=HTMLResponse,
    tags=["cases"],
    operation_id="run_case_report_html",
)
async def run_case_report_html_endpoint(
    inputs: CaseRequestInputs, subject: str = Depends(get_current_subject)
) -> HTMLResponse:
    """Run a lender case and return an HTML report (auth-gated; timeout-bounded)."""
    return await _run_with_timeout(run_case_report_html, inputs)


@public_router.post(
    "/cases/report.pdf",
    tags=["cases"],
    operation_id="run_case_report_pdf",
)
async def run_case_report_pdf_endpoint(
    inputs: CaseRequestInputs, subject: str = Depends(get_current_subject)
) -> Response:
    """Run a lender case and return a PDF report (auth-gated; timeout-bounded)."""
    return await _run_with_timeout(run_case_report_pdf, inputs)


@public_router.post(
    "/cases/surface",
    response_model=CaseSurface,
    tags=["cases"],
    operation_id="run_case_surface",
)
async def run_case_surface_endpoint(
    inputs: CaseRequestInputs, subject: str = Depends(get_current_subject)
) -> CaseSurface:
    """Run a lender case and return the wizard result surface (#844; auth-gated, bounded).

    The typed, chart-ready contract a future frontend (#843) consumes: KPI cards, the
    tornado + both global-SA charts, the #657 capital-risk headline, and the artifact
    download links — projected from the same report context the PDF renders.
    """
    return await _run_with_timeout(build_case_surface, inputs)


@public_router.post(
    "/cases/report.xlsx",
    tags=["cases"],
    operation_id="run_case_workbook",
)
async def run_case_workbook_endpoint(
    inputs: CaseRequestInputs, subject: str = Depends(get_current_subject)
) -> Response:
    """Run a lender case and return the executive workbook (.xlsx; auth-gated, bounded)."""
    return await _run_with_timeout(run_case_workbook, inputs)


@public_router.post(
    "/sensitivity/run-tornado/",
    response_model=list[SensitivityTornadoRow],
    tags=["sensitivity"],
    operation_id="run_sensitivity_tornado",
)
async def run_sensitivity_tornado_endpoint(
    payload: SensitivityInput, subject: str = Depends(get_current_subject)
) -> list[SensitivityTornadoRow]:
    """Single-metric tornado sensitivity (auth-gated; sync-route timeout-bounded).

    Delegates to the thin ``api.sensitivity_api.run_tornado`` adapter, wrapped in
    the same wall-clock timeout + concurrency limiter as ``/cases`` so a heavy
    multi-evaluation sweep cannot run unbounded. Previously this route lived on a
    mounted sub-app that bypassed BOTH auth and that limiter.
    """
    return await _run_with_timeout(run_tornado, payload)


# Mount the module-defined public endpoints under the canonical /v1 prefix (#841).
# Registered AFTER the handlers are defined so every route above is on public_router
# before it is attached to the app.
app.include_router(public_router, prefix=API_V1_PREFIX)

from starlette.responses import JSONResponse  # noqa: E402

from app.jobs.store import JobStoreCapacityError  # noqa: E402

# Mount the HTMX wizard UI (#843) at the application root (no /v1 prefix — the versioned
# data API owns /v1; this is the human-facing surface). The import is deliberately placed
# HERE, at the bottom of the module: ``app.web.routes`` reuses the case-run functions defined
# above (``build_case_surface`` / ``run_case_report_*`` / ``run_case_workbook``), so importing
# it only once those names are bound avoids a circular import. Purely additive — it registers
# new root routes and changes no existing /v1 route or /health.
from app.web.routes import router as web_router  # noqa: E402 — see the comment above.
from app.web.routes import sign_out_records_unavailable  # noqa: E402


def _job_store_capacity_exhausted(
    _request: Request, exc: JobStoreCapacityError
) -> JSONResponse:
    retry_after = str(load_serving_security_limits().quota_retry_after_seconds)
    return JSONResponse(
        status_code=503,
        content={
            "detail": (
                f"Job queue capacity ({exc.max_retained}) is temporarily saturated by "
                "in-flight jobs; retry shortly."
            )
        },
        headers={"Retry-After": retry_after},
    )


app.add_exception_handler(SignOutRecordsUnavailable, sign_out_records_unavailable)
app.add_exception_handler(JobStoreCapacityError, _job_store_capacity_exhausted)  # type: ignore[arg-type]
app.include_router(web_router)
