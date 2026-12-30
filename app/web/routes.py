"""HTMX wizard routes — the ``#843`` backend-for-frontend, mounted at the app root.

This :class:`fastapi.APIRouter` is the human-facing web UI: a cookie-authenticated login
flow and a four-step wind-farm case wizard. Every compute action **reuses the exact
in-process functions the versioned ``/v1`` JSON API calls** — :func:`build_case_surface`
for the on-page results, and :func:`run_case_report_html` / :func:`run_case_report_pdf` /
:func:`run_case_workbook` for the downloads — so there is zero duplicated finance logic
(Dolphin / CCCDIR). The finance engine is never touched here; this module only maps a
submitted HTML form to :class:`app.models.inputs.WindFarmInputs` and renders the result.

Route surface (all at the application root, *no* ``/v1`` prefix — the versioned data API
owns ``/v1``; this is the UI):

======================  =========================================================
``GET  /``              ``303`` redirect to ``/wizard``.
``GET  /login``         The login page (already-authed visitors are sent to ``/wizard``).
``POST /login``         Authenticate; on success set the session cookie + ``303`` to
                        ``/wizard``; on failure re-render the login page with a ``401``
                        banner and *no* cookie.
``POST /logout``        Clear the session cookie + ``303`` to ``/login``.
``GET  /wizard``        The multi-step wizard page (cookie-auth).
``POST /wizard/run``    Parse the form → run the case → render the results *fragment*
                        (cookie-auth). Bad user input renders the error fragment, never
                        a ``500``.
``POST /wizard/report.{html,pdf,xlsx}``
                        Re-run statelessly and stream the corresponding artifact
                        (cookie-auth).
======================  =========================================================

**Form parsing without ``python-multipart``.** The strict ``requirements.txt`` lock does
not include ``python-multipart``, and Starlette's ``request.form()`` hard-requires it even
for ``application/x-www-form-urlencoded`` bodies. Rather than add a dependency (which would
also disturb the ``pip-audit`` gate), this module parses the urlencoded body itself with
the stdlib (:func:`urllib.parse.parse_qsl`) — the same "stdlib-only, no new dependency"
discipline :mod:`app.api.auth` already follows. Empty-string fields (an HTML form submits
``debt_ratio=`` for a blank optional) are dropped so Pydantic applies the field default or
``None`` instead of failing to coerce ``""`` to a number.

**Autoescaping.** The Jinja2 environment is built with ``autoescape=True`` set explicitly
(a ``.j2`` extension defeats ``select_autoescape``; the report renderer once shipped that
gap). User-supplied fields — the site name and location — are therefore always HTML-escaped.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Dict, Literal, Optional, TypeVar, cast
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from analytics.aep_provenance import AepProvenanceError
from analytics.aep_reconciliation import AepReconciliationError
from analytics.measurement_qc import InstrumentKind, run_measurement_qc
from analytics.open_data_screening import (
    TechnologyKind,
    evaluate_site_screening_badges,
    load_open_data_registry,
)
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from analytics.schema_guard import ConfigValidationError
from app.api.auth import (
    AuthError,
    extract_client_ip,
    rate_limited_login_for_access_token,
)
from app.api.screening_router import (
    MeasurementQcRequest,
    ScreeningBadgesRequest,
)
from app.api.workspaces_router import get_workspace_store
from app.models.inputs import (
    CaseRequestInputs,
    ProjectInputs,
    WindFarmInputs,
    default_variant_for,
    infer_technology_for_variant,
    scenario_form_values,
    scenario_labels,
    south_asia_countries,
    technology_catalog,
    variant_scenario_paths,
)
from app.web.auth_cookie import (
    clear_session_cookie,
    require_same_origin,
    require_web_user,
    set_session_cookie,
)
from app.web.wizard_lender_metadata import (
    load_wizard_lender_metadata,
    parse_wizard_evidence_tiers,
    split_wizard_evidence_form,
)
from app.workspace.models import (
    CaseRevision,
    Organization,
    Project,
    Site,
    WorkspaceMembership,
    WorkspaceRole,
    WorkspaceUser,
    canonical_config_digest,
    role_allows,
)
from app.workspace.store import WorkspaceStore

# NOTE on the deliberately *lazy* import of the case-run functions
# (``build_case_surface`` / ``run_case_report_html`` / ``run_case_report_pdf`` /
# ``run_case_workbook``): they live in :mod:`app.api.main`, which in turn imports *this*
# module at the bottom of its file to mount the wizard router. Importing them here at module
# top-level would form an import cycle that breaks whenever ``app.web.routes`` is imported
# before ``app.api.main`` (e.g. a test importing the router directly). Resolving them inside
# each handler — after both modules are fully initialised at request time — keeps the reuse
# (one finance path, no forked logic; Dolphin/CCCDIR) without the fragile cycle. See
# :func:`_case_runners`.


def _case_runners() -> Any:
    """Return the :mod:`app.api.main` module, imported lazily to avoid an import cycle.

    :mod:`app.api.main` imports this module to mount the wizard router, so a top-level
    import back into it would be circular. Deferring the import to call time (both modules
    are fully loaded by the time a request runs) lets the handlers reuse the canonical
    case-run functions — :func:`app.api.main.build_case_surface`,
    :func:`app.api.main.run_case_report_html`, :func:`app.api.main.run_case_report_pdf`, and
    :func:`app.api.main.run_case_workbook` — without duplicating any of them.

    Returns:
        The imported :mod:`app.api.main` module.
    """
    import app.api.main as case_api

    return case_api


# --------------------------------------------------------------------------- #
# Template environment (autoescape forced ON — user input is HTML-escaped).
# --------------------------------------------------------------------------- #
#: Directory of the wizard's Jinja2 templates, resolved relative to this file so it is
#: independent of the process working directory.
_TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
_STATIC_DIR = Path(__file__).resolve().parent / "static"

_PWA_MANIFEST: Dict[str, Any] = {
    "id": "/screening?source=pwa",
    "name": "DutchBay Renewable Energy Platform",
    "short_name": "DutchBay",
    "description": (
        "Sovereign open-data screening, measurement QA/QC, and project finance workspace."
    ),
    "start_url": "/screening?source=pwa",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#f4f5f7",
    "theme_color": "#1f3a5f",
    "icons": [
        {
            "src": "/static/icons/icon.svg",
            "sizes": "any",
            "type": "image/svg+xml",
            "purpose": "any maskable",
        },
        {
            "src": "/static/icons/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any",
        },
        {
            "src": "/static/icons/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any maskable",
        },
    ],
    "shortcuts": [
        {
            "name": "Site Screening",
            "short_name": "Screening",
            "description": "Open map-first site screening and measurement QA/QC.",
            "url": "/screening",
            "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}],
        },
        {
            "name": "Finance Wizard",
            "short_name": "Wizard",
            "description": "Run a multi-technology project finance case.",
            "url": "/",
            "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}],
        },
    ],
}

#: The Jinja2 template registry. Constructed as :class:`fastapi.templating.Jinja2Templates`
#: (per the #843 design) with autoescaping *explicitly* enabled on the underlying
#: environment: a ``.j2`` filename would otherwise slip past ``select_autoescape`` and leave
#: ``site_name`` / ``location`` un-escaped (the exact XSS gap the report renderer once had).
templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))
templates.env.autoescape = True
templates.env.trim_blocks = True
templates.env.lstrip_blocks = True

router = APIRouter(tags=["web"])

#: HTTP 422 (Unprocessable Content) for a bad-input error fragment. Kept as the integer
#: literal — matching :mod:`api.pipeline_api` — because Starlette has deprecated its
#: ``HTTP_422_UNPROCESSABLE_ENTITY`` name (accessing the constant emits a deprecation
#: warning), and the numeric code is stable regardless of the constant's churn.
_HTTP_422_UNPROCESSABLE = 422
_MAX_FORM_BODY_BYTES: int = 1024 * 1024  # arch01: bounded URL-encoded form body limit


# --------------------------------------------------------------------------- #
# Rendering + form-parsing helpers.
# --------------------------------------------------------------------------- #
def _render(template_name: str, **context: Any) -> str:
    """Render a wizard template to a string through the autoescaping environment.

    Rendering goes via ``templates.env`` directly (rather than
    :meth:`Jinja2Templates.TemplateResponse`) so no ``request`` object has to thread
    through the template context; the caller wraps the returned string in the response
    type it needs (a full :class:`HTMLResponse` page or an HTMX fragment).

    Args:
        template_name: The template file name within ``app/web/templates``.
        **context: Template variables (all string-valued user input is auto-escaped).

    Returns:
        The rendered HTML as a string.
    """
    return templates.env.get_template(template_name).render(**context)


async def _parse_form(request: Request) -> Dict[str, str]:
    """Parse an ``application/x-www-form-urlencoded`` request body with the stdlib.

    Reads the raw body and decodes it with :func:`urllib.parse.parse_qsl` — avoiding
    Starlette's ``request.form()`` (which requires the un-vendored ``python-multipart``).
    Empty-string values are *dropped*: an HTML form posts ``debt_ratio=`` for a blank
    optional number, and forwarding ``""`` would make Pydantic raise "unable to parse
    string as a number" instead of applying the field's default/``None``. Fields the user
    genuinely left blank thus fall back to their model default; a truly missing *required*
    field still fails validation and routes to the error fragment.

    Args:
        request: The incoming ``POST`` whose body carries the urlencoded form.

    Returns:
        A ``{field: value}`` mapping with empty values omitted. On a duplicated key the
        last value wins (standard HTML form semantics).
    """
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Invalid Content-Length header."
            ) from exc
        if declared_size > _MAX_FORM_BODY_BYTES:
            raise HTTPException(
                status_code=413, detail="Form body exceeds maximum allowed size."
            )
    raw = await request.body()
    if len(raw) > _MAX_FORM_BODY_BYTES:
        raise HTTPException(
            status_code=413, detail="Form body exceeds maximum allowed size."
        )
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=400, detail="Form body must be valid UTF-8."
        ) from exc
    pairs = parse_qsl(decoded, keep_blank_values=True)
    return {key: value for key, value in pairs if value != ""}


#: Fields the SYNC wizard must carry. ``capacity_mw`` / ``capacity_factor`` are Optional on
#: :class:`WindFarmInputs` only so the ASYNC live-ERA5 path (#1023) may derive them from the
#: turbine layout + p_level; the sync wizard re-derives nothing, so it still requires both.
_SYNC_REQUIRED_FIELDS = ("capacity_mw", "capacity_factor")

_MULTI_TECH_FORM_FIELDS = frozenset(
    {
        "technology",
        "jurisdiction",
        "solar_capacity_mw",
        "solar_capacity_factor",
        "solar_dc_ac_ratio",
        "bess_power_mw",
        "bess_energy_mwh",
        "hydro_gross_head_m",
        "hydro_design_flow_m3s",
        "hydro_efficiency",
        "corporate_tax_rate",
    }
)


def _inputs_from_form(form: Dict[str, str]) -> CaseRequestInputs:
    """Validate a parsed form mapping into :class:`ProjectInputs` or :class:`WindFarmInputs`.

    Multi-technology or South Asia jurisdiction submissions route to :class:`ProjectInputs`;
    legacy wind-only form submissions preserve exact :class:`WindFarmInputs` and
    ``_SYNC_REQUIRED_FIELDS`` semantics.
    """
    if any(key in form for key in _MULTI_TECH_FORM_FIELDS):
        return ProjectInputs.model_validate(form)

    inputs = WindFarmInputs.model_validate(form)
    # A battery scenario has no capacity factor to ask for.
    held = scenario_form_values(inputs.scenario_variant)
    missing = [
        name
        for name in _SYNC_REQUIRED_FIELDS
        if getattr(inputs, name) is None and name in held
    ]
    if missing:
        raise ValidationError.from_exception_data(
            WindFarmInputs.__name__,
            [{"type": "missing", "loc": (name,), "input": form} for name in missing],
        )
    return inputs


def _field_error_fragment(
    field_errors: list[Dict[str, str]], *, status_code: int
) -> HTMLResponse:
    """Render the ``_error`` fragment from per-field validation errors.

    Shows only the field location and human-readable message from each Pydantic error —
    never a traceback or internal detail — via the template's ``field_errors`` block.
    Returned with a client-error status (``422``) so the response is honest, while HTMX
    still swaps the fragment into ``#results`` (htmx swaps on non-2xx too).

    Args:
        field_errors: Normalised ``{"field": ..., "message": ...}`` rows to display.
        status_code: The HTTP status for the response (``422`` for bad input).

    Returns:
        The rendered error fragment as an :class:`HTMLResponse`.
    """
    return HTMLResponse(
        content=_render("_error.html.j2", field_errors=field_errors),
        status_code=status_code,
    )


def _message_error_fragment(message: str, *, status_code: int) -> HTMLResponse:
    """Render the ``_error`` fragment from a single domain-error summary line.

    Used for an engine integrity rejection (a scenario the finance engine refuses), which
    surfaces as one contract message rather than per-field errors. Fed to the template's
    ``message`` block.

    Args:
        message: The sanitised summary line to display.
        status_code: The HTTP status for the response (``422`` for bad input).

    Returns:
        The rendered error fragment as an :class:`HTMLResponse`.
    """
    return HTMLResponse(
        content=_render("_error.html.j2", message=message),
        status_code=status_code,
    )


def _normalise_validation_error(exc: ValidationError) -> list[Dict[str, str]]:
    """Reduce a :class:`pydantic.ValidationError` to safe ``{field, message}`` rows.

    Args:
        exc: The validation error raised while building :class:`WindFarmInputs`.

    Returns:
        One row per underlying error, each with a dotted field path and the message.
    """
    rows: list[Dict[str, str]] = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err.get("loc", ())) or "(form)"
        rows.append(
            {"field": location, "message": str(err.get("msg", "invalid value"))}
        )
    return rows


async def _inputs_or_error(
    request: Request,
) -> tuple[Optional[CaseRequestInputs], Optional[HTMLResponse]]:
    """Parse + validate the request form, returning either the inputs or an error fragment.

    Centralises the "parse the form, and on bad input hand back the ``_error`` fragment
    instead of a ``500``" contract shared by ``/wizard/run`` and the three download routes.

    Args:
        request: The incoming ``POST`` carrying the wizard form.

    Returns:
        ``(inputs, None)`` when the form validates, or ``(None, error_response)`` when it
        does not (the caller returns the error response as-is).
    """
    form = await _parse_form(request)
    try:
        return _inputs_from_form(form), None
    except ValidationError as exc:
        return None, _field_error_fragment(
            _normalise_validation_error(exc),
            status_code=_HTTP_422_UNPROCESSABLE,
        )


# --------------------------------------------------------------------------- #
# Installable PWA shell routes (#788 / #925 P2-1 — strictly static & public).
# --------------------------------------------------------------------------- #
@router.get("/manifest.webmanifest", include_in_schema=False)
def pwa_manifest() -> Response:
    """Serve the W3C Web App Manifest for iOS/Android home-screen installation."""
    return Response(
        content=json.dumps(_PWA_MANIFEST, indent=2) + "\n",
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/sw.js", include_in_schema=False)
def pwa_service_worker() -> Response:
    """Serve the static-asset-only root-scoped Service Worker with strict no-cache headers."""
    sw_source = (_STATIC_DIR / "sw.js").read_text(encoding="utf-8")
    return Response(
        content=sw_source,
        media_type="application/javascript; charset=utf-8",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.get("/offline", response_class=HTMLResponse, include_in_schema=False)
def pwa_offline_fallback() -> HTMLResponse:
    """Serve the public offline fallback page (zero PII, zero client-side model logic)."""
    return HTMLResponse(
        content=_render("offline.html.j2"),
        headers={"Cache-Control": "public, max-age=3600"},
    )


# --------------------------------------------------------------------------- #
# Login / logout.
# --------------------------------------------------------------------------- #
@router.get("/", include_in_schema=False)
def index() -> RedirectResponse:
    """Redirect the site root to the wizard (which itself gates on the session cookie)."""
    return RedirectResponse(url="/wizard", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_page(request: Request) -> Response:
    """Render the login page, or bounce an already-authenticated visitor to the wizard.

    If a valid session cookie is already present there is no reason to show the form, so
    the visitor is redirected straight to ``/wizard``. The cookie check reuses
    :func:`require_web_user` semantics but must not itself redirect *here* (an invalid
    cookie should render the login form, not loop), so it is called defensively.

    Args:
        request: The incoming request (its cookies decide authed-vs-anonymous).

    Returns:
        A ``303`` redirect to ``/wizard`` when already authed, else the login page.
    """
    if _has_valid_session(request):
        return RedirectResponse(url="/wizard", status_code=status.HTTP_303_SEE_OTHER)
    return HTMLResponse(content=_render("login.html.j2", error=None))


@router.post(
    "/login",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def login_submit(request: Request) -> Response:
    """Authenticate submitted credentials; set the session cookie on success.

    On valid credentials, mint a JWT via :func:`app.api.auth.login_for_access_token`
    (reused — no auth logic here), attach it as the ``httpOnly`` session cookie, and
    ``303``-redirect to ``/wizard``. On bad credentials, re-render the login page with an
    error banner and a ``401`` status, and set *no* cookie. A ``500`` from an unconfigured
    signing secret propagates unchanged (fail-closed).

    Args:
        request: The incoming ``POST`` carrying ``username`` and ``password``.

    Returns:
        A ``303`` redirect (success, with the cookie) or the ``401`` login page (failure).
    """
    form = await _parse_form(request)
    username = form.get("username", "")
    password = form.get("password", "")
    try:
        token = rate_limited_login_for_access_token(
            username,
            password,
            client_ip=extract_client_ip(request),
        )
    except AuthError:
        # Defensive: login_for_access_token raises HTTPException(401), not AuthError, but a
        # future refactor could surface AuthError — treat both as a failed login, not a 500.
        return _login_failure()
    except (
        Exception
    ) as exc:  # noqa: BLE001 — narrow immediately below; re-raise otherwise.
        if _is_rate_limited(exc):
            return _login_throttled(exc)
        if _is_bad_credentials(exc):
            return _login_failure()
        raise
    response = RedirectResponse(url="/wizard", status_code=status.HTTP_303_SEE_OTHER)
    set_session_cookie(response, token)
    return response


@router.post(
    "/logout",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
def logout() -> Response:
    """Clear the session cookie and redirect to the login page."""
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    clear_session_cookie(response)
    return response


# --------------------------------------------------------------------------- #
# Wizard page + run + downloads (all cookie-gated via require_web_user).
# --------------------------------------------------------------------------- #
@router.get("/wizard", response_class=HTMLResponse, include_in_schema=False)
def wizard_page(
    scenario_variant: str = "",
    technology: str = "",
    jurisdiction: str = "",
    site_name: str = "",
    capacity_mw: str = "",
    subject: str = Depends(require_web_user),
) -> HTMLResponse:
    """Render the multi-step wizard, filled with the chosen scenario or preset figures."""
    countries = south_asia_countries()
    technologies = technology_catalog()
    if scenario_variant and scenario_variant not in variant_scenario_paths():
        return _message_error_fragment(
            f"Unknown scenario: {scenario_variant}",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if technology and technology not in technologies:
        return _message_error_fragment(
            f"Unknown technology: {technology}",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if jurisdiction and jurisdiction not in countries:
        return _message_error_fragment(
            f"Unknown jurisdiction: {jurisdiction}",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    selected_country = jurisdiction or "LK"
    if not scenario_variant and (technology or jurisdiction):
        selected_technology = technology or "wind"
        resolved_variant = default_variant_for(selected_technology, selected_country)
    else:
        resolved_variant = scenario_variant
        selected_technology = technology or (
            infer_technology_for_variant(resolved_variant)
            if resolved_variant
            else "wind"
        )

    prefilled_values: Dict[str, Any] = (
        dict(scenario_form_values(resolved_variant)) if resolved_variant else {}
    )
    cleaned_site_name = site_name.strip(" ")
    if (
        cleaned_site_name
        and len(cleaned_site_name) <= _MAX_SCENARIO_NAME_LEN
        and not _contains_control_chars(cleaned_site_name)
    ):
        prefilled_values["site_name"] = cleaned_site_name
    cleaned_capacity = capacity_mw.strip(" ")
    if cleaned_capacity:
        try:
            parsed_cap = float(cleaned_capacity)
        except ValueError:
            parsed_cap = 0.0
        if math.isfinite(parsed_cap) and 0.0 < parsed_cap <= _MAX_PIN_CAPACITY_MW:
            prefilled_values["capacity_mw"] = parsed_cap

    return HTMLResponse(
        content=_render(
            "wizard.html.j2",
            lender_metadata=load_wizard_lender_metadata(),
            scenarios=scenario_labels(),
            countries=countries,
            technologies=technologies,
            selected_country=selected_country,
            selected_technology=selected_technology,
            country_info=countries[selected_country],
            hold_union=HOLD_UNION,
            variant=resolved_variant,
            values=prefilled_values,
        )
    )


@router.post(
    "/wizard/run",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def wizard_run(
    request: Request, subject: str = Depends(require_web_user)
) -> HTMLResponse:
    """Run a case from the submitted form and render the results *fragment*.

    The wizard's Run button posts here with ``hx-target="#results"
    hx-swap="innerHTML"``. The form is parsed and validated into
    :class:`WindFarmInputs`; the case is projected via :func:`build_case_surface` (the same
    function ``POST /v1/cases/surface`` uses) off the event loop with
    :func:`run_in_threadpool`; and the ``_results`` fragment is returned. Any bad-input
    failure renders the ``_error`` fragment with a client-error status, never a ``500``:

    * Pydantic :class:`ValidationError` (handled in :func:`_inputs_or_error`), and
    * an engine integrity rejection — :class:`ConfigValidationError` /
      :class:`AepReconciliationError` / :class:`AepProvenanceError`. ``build_case_surface``
      already *wraps* these as an ``HTTPException(400, "Invalid scenario: …")`` (its
      ``/v1`` contract), so both the wrapped ``400`` and the bare exception types are
      caught here and re-rendered as the ``_error`` fragment (a JSON ``400`` swapped into
      ``#results`` would be poor UX).

    Args:
        request: The (authenticated) ``POST`` carrying the wizard form.
        subject: The authenticated subject, injected by :func:`require_web_user`.

    Returns:
        The ``_results`` fragment on success, or the ``_error`` fragment on bad input.
    """
    raw_form = await _parse_form(request)
    model_form, evidence_form = split_wizard_evidence_form(raw_form)
    try:
        inputs = _inputs_from_form(model_form)
    except ValidationError as exc:
        return _field_error_fragment(
            _normalise_validation_error(exc),
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    lender_metadata = load_wizard_lender_metadata()
    try:
        evidence_tiers = parse_wizard_evidence_tiers(evidence_form, lender_metadata)
    except ValueError as exc:
        return _message_error_fragment(str(exc), status_code=_HTTP_422_UNPROCESSABLE)
    try:
        surface = await _run_wizard_compute(_case_runners().build_case_surface, inputs)
    except (
        ConfigValidationError,
        AepReconciliationError,
        AepProvenanceError,
    ) as exc:
        # Defensive: build_case_surface currently wraps these as HTTPException(400) (caught
        # below), but a future refactor could let a bare engine error through — treat it as
        # bad input either way, never a 500.
        return _engine_error_fragment(exc)
    except HTTPException as exc:
        # The bad-scenario 400 (and any 422) that build_case_surface raises for an engine
        # rejection is user-fixable input — render the error fragment. A non-input failure
        # (e.g. a 503 capacity-shed, or a 500 misconfiguration) is re-raised unchanged so it
        # keeps its real HTTP semantics rather than masquerading as a validation error.
        if exc.status_code in (
            status.HTTP_400_BAD_REQUEST,
            _HTTP_422_UNPROCESSABLE,
        ):
            return _http_error_fragment(exc)
        raise
    # The template consumes ``surface`` (the CaseSurface) for the KPIs/charts and the raw
    # ``inputs`` model for the hidden download fields (its ``hidden_inputs`` macro reads the
    # attributes and their ``is not none`` state directly). Bar widths are computed inside
    # the template, so nothing else is passed.
    screening_context = (
        inputs.screening_context() if isinstance(inputs, ProjectInputs) else None
    )
    return HTMLResponse(
        content=_render(
            "_results.html.j2",
            surface=surface,
            inputs=inputs,
            evidence_tiers=evidence_tiers,
            lender_metadata=lender_metadata,
            hold_union=HOLD_UNION,
            screening_context=screening_context,
        )
    )


@router.post(
    "/wizard/report.html",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def wizard_report_html(
    request: Request, subject: str = Depends(require_web_user)
) -> Response:
    """Re-run statelessly and return the full HTML report (opened in a new tab).

    Reuses :func:`run_case_report_html`. Bad user input renders the ``_error`` fragment
    rather than erroring, matching ``/wizard/run``.

    Args:
        request: The (authenticated) ``POST`` carrying the same submitted inputs.
        subject: The authenticated subject, injected by :func:`require_web_user`.

    Returns:
        The HTML report, or the ``_error`` fragment on bad input.
    """
    inputs, error = await _inputs_or_error(request)
    if error is not None:
        return error
    assert inputs is not None
    return await _run_wizard_report_or_error(
        _case_runners().run_case_report_html, inputs
    )


@router.post(
    "/wizard/report.pdf",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def wizard_report_pdf(
    request: Request, subject: str = Depends(require_web_user)
) -> Response:
    """Re-run statelessly and return the PDF report.

    Reuses :func:`run_case_report_pdf` (which itself returns a ``503`` when the optional
    WeasyPrint backend is absent). Bad user input renders the ``_error`` fragment.

    Args:
        request: The (authenticated) ``POST`` carrying the same submitted inputs.
        subject: The authenticated subject, injected by :func:`require_web_user`.

    Returns:
        The PDF report, or the ``_error`` fragment on bad input.
    """
    inputs, error = await _inputs_or_error(request)
    if error is not None:
        return error
    assert inputs is not None
    return await _run_wizard_report_or_error(
        _case_runners().run_case_report_pdf, inputs
    )


@router.post(
    "/wizard/report.xlsx",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def wizard_report_xlsx(
    request: Request, subject: str = Depends(require_web_user)
) -> Response:
    """Re-run statelessly and return the executive workbook (.xlsx).

    Reuses :func:`run_case_workbook`. Bad user input renders the ``_error`` fragment.

    Args:
        request: The (authenticated) ``POST`` carrying the same submitted inputs.
        subject: The authenticated subject, injected by :func:`require_web_user`.

    Returns:
        The workbook, or the ``_error`` fragment on bad input.
    """
    inputs, error = await _inputs_or_error(request)
    if error is not None:
        return error
    assert inputs is not None
    return await _run_wizard_report_or_error(_case_runners().run_case_workbook, inputs)


# --------------------------------------------------------------------------- #
# Map-first open-data screening, BYO measurement QA/QC, & 1-tap workspace
# scenario creation UI (#3056, #788 / #925 P2-2).
# --------------------------------------------------------------------------- #
_DEFAULT_SCREENING_LAT = 8.16  # arch01: Sri Lanka UI reference latitude
_DEFAULT_SCREENING_LON = 79.82  # arch01: Sri Lanka UI reference longitude
_DEFAULT_SCREENING_CAPACITY_MW = 50.0  # arch01: UI screening form placeholder MW
_MIN_PIN_LAT_DEG = -90.0  # arch01: WGS-84 south pole latitude bound
_MAX_PIN_LAT_DEG = 90.0  # arch01: WGS-84 north pole latitude bound
_MIN_PIN_LON_DEG = -180.0  # arch01: WGS-84 west antimeridian bound
_MAX_PIN_LON_DEG = 180.0  # arch01: WGS-84 east antimeridian bound
_MAX_PIN_CAPACITY_MW = 10_000.0  # arch01: API upper guard for screening plant MW
_MAX_SCENARIO_NAME_LEN = 120  # arch01: API max character length for draft scenario name
_MAX_SCREENING_SUMMARY_LEN = 500  # arch01: API max character length for screening notes
_MAX_WORKSPACE_ID_LEN = 96  # arch01: API max character length for workspace entity IDs
_PERSONAL_SLUG_DIGEST_LEN = (
    12  # arch01: SHA-256 prefix characters for personal org slug
)
_ASCII_SPACE_CODE = 0x20  # arch01: ASCII printable floor codepoint
_ASCII_DEL_CODE = 0x7F  # arch01: ASCII DEL control codepoint
_C1_CONTROL_MAX_CODE = 0x9F  # arch01: Unicode C1 control ceiling codepoint
_HTTP_201_CREATED = 201  # arch01: HTTP Created status code
_HTTP_401_UNAUTHORIZED = 401  # arch01: HTTP Unauthorized status code
_HTTP_403_FORBIDDEN = 403  # arch01: HTTP Forbidden status code
_HTTP_404_NOT_FOUND = 404  # arch01: HTTP Not Found status code
_HTTP_413_PAYLOAD_TOO_LARGE = 413  # arch01: HTTP Payload Too Large status code

_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"
_WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")
_PROHIBITED_SCREENING_TOKENS: tuple[str, ...] = ("solargis", "grdc")

_SCREENING_JURISDICTIONS: Dict[str, str] = {
    "LK": "Sri Lanka (LK)",
    "IN": "India (IN)",
    "BD": "Bangladesh (BD)",
    "PK": "Pakistan (PK)",
    "NP": "Nepal (NP)",
    "BT": "Bhutan (BT)",
    "MV": "Maldives (MV)",
    "VN": "Vietnam (VN)",
    "ID": "Indonesia (ID)",
    "PH": "Philippines (PH)",
    "GLOBAL": "Global Custom (GLOBAL)",
}

ScreeningJurisdictionCode = Literal[
    "LK",
    "IN",
    "BD",
    "PK",
    "NP",
    "BT",
    "MV",
    "VN",
    "ID",
    "PH",
    "GLOBAL",
]


def _engine_version() -> str:
    """Read the canonical engine version string from ``VERSION``."""
    return _VERSION_FILE.read_text(encoding="utf-8").strip()


def _contains_control_chars(text: str) -> bool:
    """Return True if ``text`` contains C0 controls, CR/LF, ASCII DEL, or Unicode C1 controls."""
    for ch in text:
        code = ord(ch)
        if code < _ASCII_SPACE_CODE or (
            _ASCII_DEL_CODE <= code <= _C1_CONTROL_MAX_CODE
        ):
            return True
    return False


def _sanitize_single_line_screening_text(
    raw: str, *, field_name: str, max_len: int
) -> str:
    """Validate single-line screening text without silently stripping C1 control chars."""
    if _contains_control_chars(raw):
        raise ValueError(
            f"{field_name} must be single-line printable text without control characters"
        )
    cleaned = raw.strip(" ")
    if not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} must not exceed {max_len} characters")
    lowered = cleaned.casefold()
    for banned in _PROHIBITED_SCREENING_TOKENS:
        if banned in lowered:
            raise ValueError(
                f"{field_name} references prohibited upstream source {banned!r}"
            )
    check_no_hold_withdrawal(cleaned, field_name)
    return cleaned


def _reject_json_non_finite_constant(token: str) -> Any:
    raise ValueError(f"JSON payload must not contain non-finite constant {token!r}")


class CreatePinScenarioRequest(BaseModel):
    """Strict request contract for ``POST /screening/create-scenario`` (#788 P2-2)."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    latitude_deg: float
    longitude_deg: float
    jurisdiction: ScreeningJurisdictionCode
    technology: TechnologyKind
    capacity_mw: float
    scenario_name: str
    org_id: Optional[str] = None
    project_id: Optional[str] = None
    screening_summary: Optional[str] = None

    @field_validator("latitude_deg", "longitude_deg", "capacity_mw", mode="before")
    @classmethod
    def _reject_bool_numeric(cls, value: Any, info: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be numeric, not bool")
        return value

    @field_validator("scenario_name")
    @classmethod
    def _validate_scenario_name(cls, value: str) -> str:
        return _sanitize_single_line_screening_text(
            value,
            field_name="scenario_name",
            max_len=_MAX_SCENARIO_NAME_LEN,
        )

    @field_validator("screening_summary")
    @classmethod
    def _validate_screening_summary(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _sanitize_single_line_screening_text(
            value,
            field_name="screening_summary",
            max_len=_MAX_SCREENING_SUMMARY_LEN,
        )

    @field_validator("org_id", "project_id")
    @classmethod
    def _validate_workspace_ids(cls, value: Optional[str], info: Any) -> Optional[str]:
        if value is None:
            return None
        if (
            _contains_control_chars(value)
            or len(value) > _MAX_WORKSPACE_ID_LEN
            or not _WORKSPACE_ID_RE.fullmatch(value)
        ):
            raise ValueError(f"{info.field_name} is not a valid workspace identifier")
        return value

    @model_validator(mode="after")
    def _validate_physical_bounds(self) -> CreatePinScenarioRequest:
        if (
            not math.isfinite(self.latitude_deg)
            or self.latitude_deg < _MIN_PIN_LAT_DEG
            or self.latitude_deg > _MAX_PIN_LAT_DEG
        ):
            raise ValueError("latitude_deg must be finite within [-90, 90]")
        if (
            not math.isfinite(self.longitude_deg)
            or self.longitude_deg < _MIN_PIN_LON_DEG
            or self.longitude_deg > _MAX_PIN_LON_DEG
        ):
            raise ValueError("longitude_deg must be finite within [-180, 180]")
        if (
            not math.isfinite(self.capacity_mw)
            or self.capacity_mw <= 0.0
            or self.capacity_mw > _MAX_PIN_CAPACITY_MW
        ):
            raise ValueError("capacity_mw must be finite within (0, 10000]")
        if self.project_id is not None and self.org_id is None:
            raise ValueError("org_id is required when project_id is supplied")
        return self


class CreatedPinScenarioReceipt(BaseModel):
    """Immutable receipt returned when a pinned site scenario is saved to WorkspaceStore."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    org_id: str
    project_id: str
    site_id: str
    revision_id: str
    config_sha256: str
    engine_version: str
    scenario_name: str
    jurisdiction: ScreeningJurisdictionCode
    technology: TechnologyKind
    capacity_mw: float
    latitude_deg: float
    longitude_deg: float
    wizard_url: str
    screening_tier: Literal["SCREENING_ONLY"] = "SCREENING_ONLY"
    data_classification: Literal["OPEN_DATA_SCREENING_DRAFT"] = (
        "OPEN_DATA_SCREENING_DRAFT"
    )
    bankable: Literal[False] = False
    release_authorized: Literal[False] = False
    hold_union: tuple[str, ...] = Field(default_factory=lambda: HOLD_UNION)
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE


def _require_web_user_401(request: Request) -> str:
    """Authenticate web session cookie and fail closed with HTTP 401 (never 303) on POST actions."""
    try:
        return require_web_user(request)
    except HTTPException as exc:
        if exc.status_code in (
            status.HTTP_303_SEE_OTHER,
            status.HTTP_401_UNAUTHORIZED,
        ):
            raise HTTPException(
                status_code=_HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"HX-Redirect": "/login"},
            ) from exc
        raise


def _parse_strict_form_float(raw: str, field_name: str) -> float:
    if _contains_control_chars(raw):
        raise ValueError(f"{field_name} contains invalid control characters")
    token = raw.strip(" ")
    if not token or token.casefold() in {
        "true",
        "false",
        "nan",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        "+infinity",
        "-infinity",
    }:
        raise ValueError(f"{field_name} must be a finite decimal number")
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"{field_name} must be finite")
    return value


_CREATE_SCENARIO_FORM_KEYS = frozenset(
    {
        "latitude_deg",
        "longitude_deg",
        "jurisdiction",
        "technology",
        "capacity_mw",
        "scenario_name",
        "org_id",
        "project_id",
        "screening_summary",
    }
)


async def _parse_create_scenario_payload(
    request: Request,
) -> tuple[CreatePinScenarioRequest, bool]:
    """Parse strict JSON or URL-encoded form body into :class:`CreatePinScenarioRequest`."""
    content_type = (request.headers.get("content-type") or "").casefold()
    accept = (request.headers.get("accept") or "").casefold()
    is_json = "application/json" in content_type
    wants_json = is_json or (
        "application/json" in accept and "HX-Request" not in request.headers
    )

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            ) from exc
        if declared_size > _MAX_FORM_BODY_BYTES:
            raise HTTPException(
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,
                detail="Request body exceeds maximum allowed size.",
            )

    raw = await request.body()
    if len(raw) > _MAX_FORM_BODY_BYTES:
        raise HTTPException(
            status_code=_HTTP_413_PAYLOAD_TOO_LARGE,
            detail="Request body exceeds maximum allowed size.",
        )
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Request body must be valid UTF-8.",
        ) from exc

    if is_json:
        try:
            parsed_json = json.loads(
                decoded, parse_constant=_reject_json_non_finite_constant
            )
        except ValueError as exc:
            raise ValueError(f"Malformed JSON payload: {exc}") from exc
        if not isinstance(parsed_json, dict):
            raise ValueError("JSON payload must be an object")
        return CreatePinScenarioRequest.model_validate(parsed_json), wants_json

    pairs = parse_qsl(decoded, keep_blank_values=True)
    raw_map: Dict[str, Any] = {}
    for key, val in pairs:
        if key not in _CREATE_SCENARIO_FORM_KEYS:
            # Preserve unknown keys so strict extra='forbid' rejects them fail-closed.
            raw_map[key] = val
            continue
        if val == "":
            continue
        raw_map[key] = val

    for num_field in ("latitude_deg", "longitude_deg", "capacity_mw"):
        if num_field in raw_map and isinstance(raw_map[num_field], str):
            raw_map[num_field] = _parse_strict_form_float(raw_map[num_field], num_field)

    return CreatePinScenarioRequest.model_validate(raw_map), wants_json


def _resolve_or_provision_org_for_subject(
    store: WorkspaceStore,
    *,
    subject: str,
    requested_org_id: Optional[str],
    now_iso: str,
) -> Organization:
    """Enforce RBAC on ``requested_org_id`` or idempotently provision a personal org."""
    if requested_org_id is not None:
        user = store.get_user_by_subject(subject)
        if user is None:
            raise HTTPException(
                status_code=_HTTP_403_FORBIDDEN,
                detail="Insufficient workspace permissions for organization.",
            )
        membership = store.get_membership(requested_org_id, user.user_id)
        if membership is None or not role_allows(
            membership.role, WorkspaceRole.ANALYST
        ):
            raise HTTPException(
                status_code=_HTTP_403_FORBIDDEN,
                detail="Insufficient workspace permissions for organization.",
            )
        org = store.get_organization(requested_org_id)
        if org is None:
            raise HTTPException(
                status_code=_HTTP_404_NOT_FOUND,
                detail="Workspace organization not found.",
            )
        return org

    existing_user = store.get_user_by_subject(subject)
    user = store.upsert_user(
        WorkspaceUser(
            user_id=(
                existing_user.user_id
                if existing_user is not None
                else f"usr-{uuid.uuid4().hex}"
            ),
            subject=subject,
            display_name=(
                existing_user.display_name if existing_user is not None else subject
            ),
            email=existing_user.email if existing_user is not None else None,
            created_at=(
                existing_user.created_at if existing_user is not None else now_iso
            ),
        )
    )
    for candidate_org in store.list_organizations_for_subject(subject):
        mem = store.get_membership(candidate_org.org_id, user.user_id)
        if mem is not None and role_allows(mem.role, WorkspaceRole.ANALYST):
            return candidate_org

    digest_prefix = hashlib.sha256(subject.encode("utf-8")).hexdigest()[
        :_PERSONAL_SLUG_DIGEST_LEN
    ]
    personal_slug = f"personal-{digest_prefix}"
    existing_slug_org = store.get_organization_by_slug(personal_slug)
    if existing_slug_org is not None:
        mem = store.get_membership(existing_slug_org.org_id, user.user_id)
        if mem is not None and role_allows(mem.role, WorkspaceRole.ANALYST):
            return existing_slug_org
        personal_slug = f"personal-{uuid.uuid4().hex[:_PERSONAL_SLUG_DIGEST_LEN]}"

    created_org = store.create_organization(
        Organization(
            org_id=f"org-{uuid.uuid4().hex}",
            slug=personal_slug,
            name=f"{subject} Screening Workspace",
            created_at=now_iso,
        )
    )
    store.set_membership(
        WorkspaceMembership(
            org_id=created_org.org_id,
            user_id=user.user_id,
            role=WorkspaceRole.OWNER,
            created_at=now_iso,
        )
    )
    return created_org


def _build_wizard_prefill_url(req: CreatePinScenarioRequest) -> str:
    """Build a clean ``/wizard`` query URL pre-populated from the pinned site draft."""
    params: Dict[str, str] = {
        "technology": req.technology,
        "site_name": req.scenario_name,
        "capacity_mw": f"{req.capacity_mw:g}",
    }
    if req.jurisdiction in south_asia_countries():
        params["jurisdiction"] = req.jurisdiction
    return f"/wizard?{urlencode(params)}"


@router.get("/screening", response_class=HTMLResponse, include_in_schema=False)
def screening_page(
    subject: str = Depends(require_web_user),
) -> HTMLResponse:
    """Render the map-first open-data site screening & BYO measurement QA/QC UI."""
    del subject
    registry = load_open_data_registry()
    default_tech: TechnologyKind = "wind"
    portfolio = evaluate_site_screening_badges(
        latitude=_DEFAULT_SCREENING_LAT,
        longitude=_DEFAULT_SCREENING_LON,
        technology=default_tech,
        registry=registry,
    )
    return HTMLResponse(
        content=_render(
            "screening.html",
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            sources=tuple(registry.values()),
            portfolio=portfolio,
            default_latitude=_DEFAULT_SCREENING_LAT,
            default_longitude=_DEFAULT_SCREENING_LON,
            default_technology=default_tech,
            default_capacity_mw=_DEFAULT_SCREENING_CAPACITY_MW,
            screening_jurisdictions=_SCREENING_JURISDICTIONS,
            technologies=technology_catalog(),
            instruments=[kind.value for kind in InstrumentKind],
        )
    )


@router.post(
    "/screening/badges",
    response_class=HTMLResponse,
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def screening_badges_submit(
    request: Request,
    subject: str = Depends(require_web_user),
) -> HTMLResponse:
    """Evaluate open-data screening badges from the map form (renders HTML fragment)."""
    del subject
    try:
        form = await _parse_form(request)
    except HTTPException as exc:
        return _http_error_fragment(exc)

    raw_byo = form.get("known_byo_sources", "")
    byo_list = [item.strip() for item in raw_byo.split(",") if item.strip()]
    try:
        req = ScreeningBadgesRequest.model_validate(
            {
                "latitude": form.get("latitude"),
                "longitude": form.get("longitude"),
                "technology": form.get("technology"),
                "known_byo_sources": byo_list,
            }
        )
        portfolio = evaluate_site_screening_badges(
            latitude=req.latitude,
            longitude=req.longitude,
            technology=req.technology,
            known_byo_sources=req.known_byo_sources,
        )
    except ValidationError as exc:
        return _field_error_fragment(
            _normalise_validation_error(exc),
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    except ValueError as exc:
        return _message_error_fragment(str(exc), status_code=_HTTP_422_UNPROCESSABLE)
    return HTMLResponse(content=_render("_screening_badges.html", portfolio=portfolio))


@router.post(
    "/screening/qc",
    response_class=HTMLResponse,
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def screening_qc_submit(
    request: Request,
    subject: str = Depends(require_web_user),
) -> HTMLResponse:
    """Run BYO measurement CSV QA/QC from the web preview form (renders HTML fragment)."""
    del subject
    try:
        form = await _parse_form(request)
    except HTTPException as exc:
        return _http_error_fragment(exc)

    csv_text = form.get("csv_text", "")
    raw_bytes = csv_text.encode("utf-8")

    payload: dict[str, Any] = {
        "filename": form.get("filename", ""),
        "instrument": form.get("instrument", ""),
        "csv_text": csv_text,
        "timestamp_column": form.get("timestamp_column", "timestamp_utc"),
        "value_column": form.get("value_column", "value"),
    }
    if "expected_interval_seconds" in form:
        payload["expected_interval_seconds"] = form["expected_interval_seconds"]

    try:
        req = MeasurementQcRequest.model_validate(payload)
        receipt = run_measurement_qc(
            raw_bytes,
            filename=req.filename,
            instrument=req.instrument,
            timestamp_column=req.timestamp_column,
            value_column=req.value_column,
            expected_interval_seconds=req.expected_interval_seconds,
        )
    except ValidationError as exc:
        return _field_error_fragment(
            _normalise_validation_error(exc),
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    except csv.Error:
        return _message_error_fragment(
            "Malformed Measurement CSV or field exceeds maximum cell length.",
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    except OverflowError:
        return _message_error_fragment(
            "Measurement CSV timestamp or interval exceeds supported range.",
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    except ValueError as exc:
        return _message_error_fragment(str(exc), status_code=_HTTP_422_UNPROCESSABLE)
    return HTMLResponse(content=_render("_screening_qc.html", receipt=receipt))


@router.post(
    "/screening/create-scenario",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def screening_create_scenario_submit(
    request: Request,
    subject: Annotated[str, Depends(_require_web_user_401)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> Response:
    """Persist an immutable ``SCREENING_ONLY`` workspace draft scenario from a map pin."""
    wants_json = (
        "application/json"
        in (
            (request.headers.get("content-type") or "")
            + " "
            + (request.headers.get("accept") or "")
        ).casefold()
    )
    try:
        req, wants_json = await _parse_create_scenario_payload(request)
    except HTTPException as exc:
        if wants_json:
            raise
        return _http_error_fragment(exc)
    except ValidationError as exc:
        if wants_json:
            return JSONResponse(
                status_code=_HTTP_422_UNPROCESSABLE,
                content={"detail": _normalise_validation_error(exc)},
            )
        return _field_error_fragment(
            _normalise_validation_error(exc),
            status_code=_HTTP_422_UNPROCESSABLE,
        )
    except ValueError as exc:
        if wants_json:
            return JSONResponse(
                status_code=_HTTP_422_UNPROCESSABLE,
                content={"detail": str(exc)},
            )
        return _message_error_fragment(str(exc), status_code=_HTTP_422_UNPROCESSABLE)

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        org = _resolve_or_provision_org_for_subject(
            store,
            subject=subject,
            requested_org_id=req.org_id,
            now_iso=now_iso,
        )

        if req.project_id is not None:
            existing_project = store.get_project(org.org_id, req.project_id)
            if existing_project is None:
                raise HTTPException(
                    status_code=_HTTP_404_NOT_FOUND,
                    detail="Workspace project not found.",
                )
            project = existing_project
        else:
            country_code = "GL" if req.jurisdiction == "GLOBAL" else req.jurisdiction
            project = store.create_project(
                Project(
                    project_id=f"prj-{uuid.uuid4().hex}",
                    org_id=org.org_id,
                    name=req.scenario_name,
                    country_code=country_code,
                    technology=req.technology,
                    created_by=subject,
                    created_at=now_iso,
                )
            )
    except HTTPException as exc:
        if wants_json:
            raise
        return _http_error_fragment(exc)

    portfolio = evaluate_site_screening_badges(
        latitude=req.latitude_deg,
        longitude=req.longitude_deg,
        technology=req.technology,
    )
    existing_site: Optional[Site] = None
    for candidate_site in store.list_sites(org.org_id, project.project_id):
        if (
            candidate_site.latitude == req.latitude_deg
            and candidate_site.longitude == req.longitude_deg
            and candidate_site.name == req.scenario_name
        ):
            existing_site = candidate_site
            break
    site = (
        existing_site
        if existing_site is not None
        else store.create_site(
            Site(
                site_id=f"sit-{uuid.uuid4().hex}",
                org_id=org.org_id,
                project_id=project.project_id,
                name=req.scenario_name,
                latitude=req.latitude_deg,
                longitude=req.longitude_deg,
                created_at=now_iso,
            )
        )
    )

    draft_config: Dict[str, Any] = {
        "schema": "dutchbay.pinned_screening_scenario_draft.v1",
        "screening_tier": "SCREENING_ONLY",
        "data_classification": "OPEN_DATA_SCREENING_DRAFT",
        "bankable": False,
        "release_authorized": False,
        "hold_union": list(HOLD_UNION),
        "non_reliance_notice": F5_NON_RELIANCE_NOTICE,
        "scenario_name": req.scenario_name,
        "jurisdiction": req.jurisdiction,
        "technology": req.technology,
        "capacity_mw": req.capacity_mw,
        "coordinates": {
            "latitude_deg": req.latitude_deg,
            "longitude_deg": req.longitude_deg,
        },
        "open_data_badges": {
            "known_count": portfolio.known_count,
            "modelled_count": portfolio.modelled_count,
            "missing_count": portfolio.missing_count,
            "source_ids": [badge.source_id for badge in portfolio.badges],
        },
    }
    if req.screening_summary is not None:
        draft_config["screening_summary"] = req.screening_summary

    canonical_json, config_sha256 = canonical_config_digest(draft_config)
    engine_ver = _engine_version()
    existing_rev = store.get_case_revision_by_sha256(
        org.org_id, project.project_id, config_sha256
    )
    revision = (
        existing_rev
        if existing_rev is not None
        else store.record_case_revision(
            CaseRevision(
                revision_id=f"rev-{uuid.uuid4().hex}",
                org_id=org.org_id,
                project_id=project.project_id,
                site_id=site.site_id,
                config_sha256=config_sha256,
                engine_version=engine_ver,
                canonical_config_json=canonical_json,
                created_by=subject,
                created_at=now_iso,
            )
        )
    )

    wizard_url = _build_wizard_prefill_url(req)
    receipt = CreatedPinScenarioReceipt(
        org_id=org.org_id,
        project_id=project.project_id,
        site_id=revision.site_id or site.site_id,
        revision_id=revision.revision_id,
        config_sha256=revision.config_sha256,
        engine_version=revision.engine_version,
        scenario_name=req.scenario_name,
        jurisdiction=req.jurisdiction,
        technology=req.technology,
        capacity_mw=req.capacity_mw,
        latitude_deg=req.latitude_deg,
        longitude_deg=req.longitude_deg,
        wizard_url=wizard_url,
    )
    if wants_json:
        return JSONResponse(
            status_code=_HTTP_201_CREATED,
            content=receipt.model_dump(mode="json"),
        )
    return HTMLResponse(
        status_code=_HTTP_201_CREATED,
        content=_render("_screening_scenario_created.html.j2", receipt=receipt),
    )


# --------------------------------------------------------------------------- #
# Auth helpers (reuse app.web.auth_cookie / app.api.auth — no forked logic).
# --------------------------------------------------------------------------- #
def _has_valid_session(request: Request) -> bool:
    """Return whether the request carries a valid session cookie (no redirect raised).

    Used by the login page to decide whether to bounce an already-authed visitor to the
    wizard. A ``500`` from an unconfigured secret is *not* swallowed — that must still
    surface — but an ordinary "no/invalid cookie" is reported as ``False`` so the login
    form renders instead of redirect-looping.

    Args:
        request: The incoming request to inspect.

    Returns:
        ``True`` iff :func:`require_web_user` accepts the cookie.
    """
    try:
        require_web_user(request)
        return True
    except (
        Exception
    ) as exc:  # noqa: BLE001 — re-raise a misconfiguration, else "not authed".
        if _is_server_misconfig(exc):
            raise
        return False


_W = TypeVar("_W")


async def _run_wizard_compute(
    func: Callable[[CaseRequestInputs], _W], inputs: CaseRequestInputs
) -> _W:
    """Execute a wizard compute action under :func:`app.api.main._run_with_timeout`."""
    runners = _case_runners()
    return cast(_W, await runners._run_with_timeout(func, inputs))


async def _run_wizard_report_or_error(
    func: Callable[[CaseRequestInputs], Response], inputs: CaseRequestInputs
) -> Response:
    """Run a wizard artifact generator with bounded concurrency/timeout and friendly 400/422 UX."""
    try:
        return await _run_wizard_compute(func, inputs)
    except (
        ConfigValidationError,
        AepReconciliationError,
        AepProvenanceError,
    ) as exc:
        return _engine_error_fragment(exc)
    except HTTPException as exc:
        if exc.status_code in (
            status.HTTP_400_BAD_REQUEST,
            _HTTP_422_UNPROCESSABLE,
        ):
            return _http_error_fragment(exc)
        raise


def _login_failure() -> HTMLResponse:
    """Render the login page with an error banner and a ``401`` status (no cookie set)."""
    return HTMLResponse(
        content=_render("login.html.j2", error="Incorrect username or password."),
        status_code=status.HTTP_401_UNAUTHORIZED,
    )


def _login_throttled(exc: Exception) -> HTMLResponse:
    """Render the login page with a ``429`` status and ``Retry-After`` header (no cookie set)."""
    raw_headers = getattr(exc, "headers", None)
    headers = dict(raw_headers) if isinstance(raw_headers, dict) else {}
    return HTMLResponse(
        content=_render(
            "login.html.j2",
            error="Too many failed login attempts. Please wait before retrying.",
        ),
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        headers=headers,
    )


def _is_rate_limited(exc: Exception) -> bool:
    """Return whether ``exc`` is an HTTP 429 rate-limit exception."""
    return getattr(exc, "status_code", None) == status.HTTP_429_TOO_MANY_REQUESTS


def _is_bad_credentials(exc: Exception) -> bool:
    """Return whether ``exc`` is the ``401`` bad-credentials failure (vs a ``500``).

    :func:`app.api.auth.login_for_access_token` raises ``HTTPException(401)`` for bad
    credentials and ``HTTPException(500)`` (via ``_jwt_secret``) for an unconfigured secret.
    Only the former should become the re-rendered login page; a ``500`` must propagate.

    Args:
        exc: The exception raised by the login attempt.

    Returns:
        ``True`` for a ``401`` credentials failure, ``False`` otherwise.
    """
    return getattr(exc, "status_code", None) == status.HTTP_401_UNAUTHORIZED


def _is_server_misconfig(exc: Exception) -> bool:
    """Return whether ``exc`` is a ``500`` server-misconfiguration (must not be swallowed)."""
    return getattr(exc, "status_code", None) == status.HTTP_500_INTERNAL_SERVER_ERROR


def _engine_error_fragment(exc: Exception) -> HTMLResponse:
    """Render the ``_error`` fragment for an engine integrity rejection (bad scenario).

    :class:`ConfigValidationError` / :class:`AepReconciliationError` /
    :class:`AepProvenanceError` mean the user's edits produced a scenario the engine
    refuses (e.g. a capacity/CF change beyond the AEP reconciliation tolerance). That is
    bad *input*, so it renders the error fragment (as a single summary ``message``) with a
    ``422`` — never a ``500``.

    Args:
        exc: The engine rejection to surface.

    Returns:
        The ``_error`` fragment as an :class:`HTMLResponse`.
    """
    return _message_error_fragment(str(exc), status_code=_HTTP_422_UNPROCESSABLE)


def _http_error_fragment(exc: HTTPException) -> HTMLResponse:
    """Render the ``_error`` fragment from a bad-input :class:`fastapi.HTTPException`.

    ``build_case_surface`` reports an engine-rejected scenario as an
    ``HTTPException(400, "Invalid scenario: …")``. That ``detail`` is already a sanitised,
    human-readable string (no traceback), so it is shown as the fragment's summary
    ``message``. The fragment carries the exception's own status code (``400``/``422``).

    Args:
        exc: The bad-input HTTP exception raised by the reused case-run function.

    Returns:
        The ``_error`` fragment as an :class:`HTMLResponse`.
    """
    detail = exc.detail if isinstance(exc.detail, str) else "The scenario was rejected."
    return _message_error_fragment(detail, status_code=exc.status_code)
