"""Scenarios that a web user began, kept under that user's own account (#3061).

Each user has one personal organization in the workspace store. A scenario is a project in
it, and every save is a new, unchangeable revision. The organization is found from the signed-in
user alone, never from the request, so a scenario of someone else and one that does not exist
give the same answer: nothing.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from analytics.run_manifest import engine_version
from app.models.new_scenario import (
    ANSWERS_KEY,
    NEW_SCENARIO_SCHEMA_ID,
    NewScenarioForm,
    with_answers,
)
from app.workspace.models import (
    CaseRevision,
    Organization,
    Project,
    WorkspaceMembership,
    WorkspaceRole,
    WorkspaceUser,
    canonical_config_digest,
)
from app.workspace.store import WorkspaceConflictError, WorkspaceStore


@dataclass(frozen=True)
class SavedScenario:
    """One saved scenario at one of its revisions."""

    scenario_id: str
    revision_id: str
    revision: int
    name: str
    jurisdiction: str
    technology: str
    complete: bool
    answers: Mapping[str, str]
    saved_at: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _personal_org_id(subject: str) -> str:
    return "own-" + hashlib.sha256(subject.encode("utf-8")).hexdigest()


def _ensure_personal_org(store: WorkspaceStore, subject: str) -> str:
    """The id of the user's own organization, made with its owner on first use."""
    org_id = _personal_org_id(subject)
    now = _now()
    if store.get_organization(org_id) is None:
        try:
            store.create_organization(
                Organization(
                    org_id=org_id,
                    slug=f"own-{uuid.uuid4().hex}",
                    name="My scenarios",
                    created_at=now,
                )
            )
        except WorkspaceConflictError:
            pass  # Another request of the same user made it first.
    user = store.get_user_by_subject(subject) or store.upsert_user(
        WorkspaceUser(
            user_id=f"user-{uuid.uuid4().hex}",
            subject=subject,
            display_name=subject,
            created_at=now,
        )
    )
    if store.get_membership(org_id, user.user_id) is None:
        store.set_membership(
            WorkspaceMembership(
                org_id=org_id,
                user_id=user.user_id,
                role=WorkspaceRole.OWNER,
                created_at=now,
            )
        )
    return org_id


def _saved(revision: CaseRevision) -> Optional[SavedScenario]:
    """The scenario a revision holds; ``None`` for a revision this form did not make."""
    metadata = json.loads(revision.canonical_config_json).get("metadata")
    held = metadata.get(ANSWERS_KEY) if isinstance(metadata, dict) else None
    if not isinstance(held, dict) or held.get("schema_id") != NEW_SCENARIO_SCHEMA_ID:
        return None
    answers = held.get("answers")
    if not isinstance(answers, dict) or not isinstance(held.get("revision"), int):
        return None
    return SavedScenario(
        scenario_id=revision.project_id,
        revision_id=revision.revision_id,
        revision=held["revision"],
        name=str(answers.get("site_name") or "Scenario without a name"),
        jurisdiction=str(held.get("jurisdiction")),
        technology=str(held.get("technology")),
        complete=held.get("complete") is True,
        answers={str(k): str(v) for k, v in answers.items()},
        saved_at=revision.created_at,
    )


def list_saved_scenarios(store: WorkspaceStore, subject: str) -> List[SavedScenario]:
    """The user's scenarios, each at its latest revision, the last saved first."""
    latest: Dict[str, SavedScenario] = {}
    for revision in store.list_case_revisions(_personal_org_id(subject)):
        saved = _saved(revision)
        if saved is None:
            continue
        held = latest.get(saved.scenario_id)
        if held is None or saved.revision > held.revision:
            latest[saved.scenario_id] = saved
    return sorted(latest.values(), key=lambda s: s.saved_at, reverse=True)


def find_saved_scenario(
    store: WorkspaceStore, subject: str, scenario_id: str, revision_id: str = ""
) -> Optional[SavedScenario]:
    """One of the user's scenarios, at ``revision_id`` or else its latest revision."""
    org_id = _personal_org_id(subject)
    if revision_id:
        revision = store.get_case_revision(org_id, revision_id)
        if revision is None or revision.project_id != scenario_id:
            return None
        return _saved(revision)
    found = [
        saved
        for saved in map(_saved, store.list_case_revisions(org_id, scenario_id))
        if saved is not None
    ]
    return max(found, key=lambda s: s.revision, default=None)


def save_scenario(
    store: WorkspaceStore,
    subject: str,
    form: NewScenarioForm,
    answers: Mapping[str, str],
    *,
    scenario: Optional[Mapping[str, Any]] = None,
    previous: Optional[SavedScenario] = None,
) -> SavedScenario:
    """Save the answers, and the scenario they make once it is complete.

    ``previous`` is the user's own saved scenario that this one continues. Saving the same
    thing twice gives the revision that is already there.
    """
    complete = scenario is not None
    if (
        previous is not None
        and previous.complete == complete
        and dict(previous.answers) == dict(answers)
    ):
        return previous
    org_id = _ensure_personal_org(store, subject)
    now = _now()
    scenario_id = previous.scenario_id if previous else f"proj-{uuid.uuid4().hex}"
    if previous is None:
        store.create_project(
            Project(
                project_id=scenario_id,
                org_id=org_id,
                name=answers.get("site_name") or "Scenario without a name",
                country_code=form.jurisdiction,
                technology=form.technology,  # type: ignore[arg-type]
                created_by=subject,
                created_at=now,
            )
        )
    held = with_answers(
        scenario or {},
        form,
        answers,
        complete=complete,
        revision=previous.revision + 1 if previous else 1,
    )
    canonical_json, digest = canonical_config_digest(held)
    revision = CaseRevision(
        revision_id=f"rev-{uuid.uuid4().hex}",
        org_id=org_id,
        project_id=scenario_id,
        config_sha256=digest,
        engine_version=engine_version(),
        canonical_config_json=canonical_json,
        created_by=subject,
        created_at=now,
    )
    try:
        store.record_case_revision(revision)
    except WorkspaceConflictError:
        # The same answers were saved from another tab at the same moment.
        held_already = store.get_case_revision_by_sha256(org_id, scenario_id, digest)
        if held_already is None:
            raise
        revision = held_already
    saved = _saved(revision)
    assert saved is not None  # nosec B101 - it was built just above
    return saved
