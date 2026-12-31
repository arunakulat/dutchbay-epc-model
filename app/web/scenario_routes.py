"""Begin, save, reopen and run a new scenario for a country (#3061).

``GET /wizard`` sends the user here when the chosen country has no scenario of its own for the
chosen technology. The scenario starts from the country's pack (jurisdiction, currency and
direct tax) and from the user's own answers; nothing is taken from another country. It is saved
under the signed-in user's account, and running and reporting use the same functions as every
other wizard case.

======================================  ================================================
``GET  /wizard/new-scenario``           The form, empty or with a saved scenario's answers.
``POST /wizard/new-scenario/save``      Save what has been filled in so far.
``POST /wizard/new-scenario/run``       Save a complete scenario and run it.
``POST /wizard/new-scenario/report.*``  The HTML, PDF or workbook of a saved revision.
======================================  ================================================
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse

from analytics.aep_provenance import AepProvenanceError
from analytics.aep_reconciliation import AepReconciliationError
from analytics.run_identity import HOLD_UNION
from analytics.schema_guard import ConfigValidationError
from app.api.scenario_access import web_scenario_account
from app.api.workspaces_router import get_workspace_store, workspace_store_is_kept
from app.models.inputs import (
    NoOwnScenarioError,
    default_variant_for,
    technology_catalog,
)
from app.models.new_scenario import (
    NewScenarioError,
    NewScenarioForm,
    NewScenarioRun,
    build_scenario,
    check_draft,
    clean_answers,
    new_scenario_form,
)
from app.services.saved_scenarios import (
    SavedScenario,
    find_saved_scenario,
    save_scenario,
)
from app.web.auth_cookie import require_same_origin
from app.web.routes import (
    _HTTP_422_UNPROCESSABLE,
    _case_runners,
    _engine_error_fragment,
    _field_error_fragment,
    _http_error_fragment,
    _message_error_fragment,
    _parse_form,
    _render,
    _run_wizard_compute,
    _run_wizard_report_or_error,
)

router = APIRouter(tags=["web"])

_NO_SUCH_SCENARIO = "There is no such scenario in your account."


class _NotFound(LookupError):
    """The user has no scenario with the given id."""


def _is_first(jurisdiction: str, technology: str) -> bool:
    """Whether the country has no offered scenario of its own for the technology."""
    try:
        default_variant_for(technology, jurisdiction)
    except NoOwnScenarioError:
        return True
    return False


def _refused(exc: NewScenarioError) -> HTMLResponse:
    return _field_error_fragment(
        [{"field": field, "message": why} for field, why in exc.problems],
        status_code=_HTTP_422_UNPROCESSABLE,
    )


def _not_found() -> HTMLResponse:
    return _message_error_fragment(
        _NO_SUCH_SCENARIO, status_code=status.HTTP_404_NOT_FOUND
    )


@router.get(
    "/wizard/new-scenario", response_class=HTMLResponse, include_in_schema=False
)
def new_scenario_page(
    jurisdiction: str = "",
    technology: str = "",
    saved: str = "",
    subject: str = Depends(web_scenario_account),
) -> HTMLResponse:
    """The form for a new scenario, or a saved one filled with its answers."""
    store = get_workspace_store()
    held: Optional[SavedScenario] = None
    if saved:
        held = find_saved_scenario(store, subject, saved)
        if held is None:
            return _not_found()
        jurisdiction, technology = held.jurisdiction, held.technology
    try:
        form = new_scenario_form(jurisdiction, technology)
    except NewScenarioError as exc:
        return _refused(exc)
    return HTMLResponse(
        content=_render(
            "new_scenario.html.j2",
            form=form,
            technology_label=technology_catalog()[technology]["label"],
            saved=held,
            first=_is_first(jurisdiction, technology),
            answers=held.answers if held else {},
            kept=workspace_store_is_kept(),
            hold_union=HOLD_UNION,
        )
    )


def _save(
    subject: str, given: Dict[str, str], *, run: bool
) -> Tuple[NewScenarioForm, SavedScenario, Optional[Dict[str, Any]]]:
    """Check and save one submitted form; with ``run`` it must be complete."""
    answers = dict(given)
    scenario_id = answers.pop("scenario_id", "")
    form = new_scenario_form(
        answers.pop("jurisdiction", ""), answers.pop("technology", "")
    )
    store = get_workspace_store()
    previous = None
    if scenario_id:
        previous = find_saved_scenario(store, subject, scenario_id)
        if previous is None or (previous.jurisdiction, previous.technology) != (
            form.jurisdiction,
            form.technology,
        ):
            raise _NotFound(scenario_id)
    cleaned = clean_answers(form, answers)
    check_draft(form, cleaned)
    try:
        scenario = build_scenario(form, cleaned)
    except NewScenarioError:
        if run:
            raise
        scenario = None
    saved = save_scenario(
        store, subject, form, cleaned, scenario=scenario, previous=previous
    )
    return form, saved, scenario


def _saved_response(
    saved: SavedScenario, content: str, *, status_code: int = status.HTTP_200_OK
) -> HTMLResponse:
    """A fragment that also tells the page which saved scenario it now shows."""
    return HTMLResponse(
        status_code=status_code,
        content=content + _render("_saved_id.html.j2", scenario_id=saved.scenario_id),
        headers={"HX-Push-Url": f"/wizard/new-scenario?saved={saved.scenario_id}"},
    )


def _saved_error(saved: SavedScenario, error: HTMLResponse) -> HTMLResponse:
    return _saved_response(
        saved, bytes(error.body).decode("utf-8"), status_code=error.status_code
    )


@router.post(
    "/wizard/new-scenario/save",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def new_scenario_save(
    request: Request, subject: str = Depends(web_scenario_account)
) -> HTMLResponse:
    """Save the form as it stands; a scenario may be unfinished."""
    given = await _parse_form(request)
    try:
        _, saved, _ = await run_in_threadpool(_save, subject, given, run=False)
    except NewScenarioError as exc:
        return _refused(exc)
    except _NotFound:
        return _not_found()
    return _saved_response(
        saved,
        _render("_scenario_saved.html.j2", saved=saved, kept=workspace_store_is_kept()),
    )


@router.post(
    "/wizard/new-scenario/run",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def new_scenario_run(
    request: Request, subject: str = Depends(web_scenario_account)
) -> HTMLResponse:
    """Save a complete scenario, run it and show its results."""
    given = await _parse_form(request)
    try:
        form, saved, scenario = await run_in_threadpool(_save, subject, given, run=True)
    except NewScenarioError as exc:
        return _refused(exc)
    except _NotFound:
        return _not_found()
    assert scenario is not None  # nosec B101 - a run is saved only when complete
    try:
        surface = await _run_wizard_compute(
            _case_runners().build_case_surface, _run_of(saved, scenario)
        )
    except (ConfigValidationError, AepReconciliationError, AepProvenanceError) as exc:
        return _saved_error(saved, _engine_error_fragment(exc))
    except HTTPException as exc:
        # The scenario is saved already, so the page must learn its id even when the run
        # is refused or has no room; otherwise the next save would begin a second one.
        return _saved_error(saved, _http_error_fragment(exc))
    country = form.country
    return _saved_response(
        saved,
        _render(
            "_results.html.j2",
            surface=surface,
            saved=saved,
            hold_union=HOLD_UNION,
            left_out=form.left_out,
            screening_context={
                **country,
                "country_label": country["label"],
                "technology_label": technology_catalog()[form.technology]["label"],
            },
        ),
    )


def _run_of(saved: SavedScenario, scenario: Dict[str, Any]) -> Any:
    return NewScenarioRun(scenario, f"{saved.name} (revision {saved.revision})")


async def _report(
    request: Request, subject: str, runner: Callable[[Any], Response]
) -> Response:
    given = await _parse_form(request)

    def _load() -> Any:
        saved = find_saved_scenario(
            get_workspace_store(),
            subject,
            given.get("scenario_id", ""),
            given.get("revision_id", ""),
        )
        if saved is None:
            raise _NotFound
        # Built again from the answers, so that only what the form can say is ever run.
        form = new_scenario_form(saved.jurisdiction, saved.technology)
        return _run_of(saved, build_scenario(form, clean_answers(form, saved.answers)))

    try:
        inputs = await run_in_threadpool(_load)
    except NewScenarioError as exc:
        return _refused(exc)
    except _NotFound:
        return _not_found()
    return await _run_wizard_report_or_error(runner, inputs)


@router.post(
    "/wizard/new-scenario/report.html",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def new_scenario_report_html(
    request: Request, subject: str = Depends(web_scenario_account)
) -> Response:
    """The full HTML report of one saved revision."""
    return await _report(request, subject, _case_runners().run_case_report_html)


@router.post(
    "/wizard/new-scenario/report.pdf",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def new_scenario_report_pdf(
    request: Request, subject: str = Depends(web_scenario_account)
) -> Response:
    """The PDF report of one saved revision."""
    return await _report(request, subject, _case_runners().run_case_report_pdf)


@router.post(
    "/wizard/new-scenario/report.xlsx",
    include_in_schema=False,
    dependencies=[Depends(require_same_origin)],
)
async def new_scenario_report_xlsx(
    request: Request, subject: str = Depends(web_scenario_account)
) -> Response:
    """The workbook of one saved revision."""
    return await _report(request, subject, _case_runners().run_case_workbook)
