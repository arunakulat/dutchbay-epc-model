"""Versioned REST router for JWT revocation, org-scoped RBAC, and workspaces (#3049)."""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Callable, Literal, Optional, TypeVar

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api.request_limits import LimitedSettings
from app.api.auth import (
    TokenRevocationStore,
    configure_revocation_store,
    get_current_subject,
    get_current_token_claims,
    record_sign_out,
    reset_revocation_store,
    set_durable_store_provider,
)
from app.workspace.models import (
    CaseRevision,
    Organization,
    Project,
    RevokedToken,
    Site,
    UploadedEvidenceArtifact,
    WorkspaceMembership,
    WorkspaceRole,
    WorkspaceUser,
    canonical_config_digest,
    role_allows,
)
from app.workspace.store import (
    SqliteWorkspaceStore,
    TenantIsolationError,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceStore,
)

router = APIRouter(tags=["workspaces"])

_store_lock = threading.RLock()
_workspace_store: Optional[WorkspaceStore] = None
_workspace_store_configured: bool = False
_workspace_db_target: Optional[str] = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _configured_db_target() -> str:
    return os.environ.get("DUTCHBAY_WORKSPACE_DB_PATH", "").strip() or ":memory:"


def get_workspace_store() -> WorkspaceStore:
    """Return the active workspace store (lazily backed by SQLite if unconfigured)."""
    global _workspace_store, _workspace_db_target
    with _store_lock:
        if _workspace_store_configured and _workspace_store is not None:
            return _workspace_store
        target = _configured_db_target()
        if _workspace_store is None or _workspace_db_target != target:
            if _workspace_store is not None:
                _workspace_store.close()
            _workspace_store = SqliteWorkspaceStore(target)
            _workspace_db_target = target
        return _workspace_store


def _durable_sign_out_store() -> Optional[TokenRevocationStore]:
    """Return the workspace database as the sign-out store, or ``None`` when none is set."""
    with _store_lock:
        if _workspace_store_configured or _configured_db_target() != ":memory:":
            return get_workspace_store()
        return None


set_durable_store_provider(_durable_sign_out_store)


def configure_workspace_store(store: WorkspaceStore) -> None:
    """Inject a custom :class:`WorkspaceStore` and wire JWT revocation to it."""
    global _workspace_store, _workspace_store_configured, _workspace_db_target
    with _store_lock:
        _workspace_store = store
        _workspace_store_configured = True
        _workspace_db_target = None
        if isinstance(store, TokenRevocationStore):
            configure_revocation_store(store)


def reset_workspace_store() -> None:
    """Close any active default workspace store and reset JWT revocation state."""
    global _workspace_store, _workspace_store_configured, _workspace_db_target
    with _store_lock:
        if _workspace_store is not None and not _workspace_store_configured:
            _workspace_store.close()
        _workspace_store = None
        _workspace_store_configured = False
        _workspace_db_target = None
        reset_revocation_store()


class RevokeTokenRequest(BaseModel):
    """Optional reason payload for ``POST /v1/auth/revoke``."""

    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = None


class RevokeTokenResponse(BaseModel):
    """Confirmation payload returned when an access token is revoked."""

    model_config = ConfigDict(extra="forbid")

    revoked: bool
    jti: str
    subject: str
    expires_at: float


class CreateOrganizationRequest(BaseModel):
    """Request payload for creating a tenant organization."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str


class SetMembershipRequest(BaseModel):
    """Request payload for assigning or updating an organization member's role."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    role: WorkspaceRole
    display_name: Optional[str] = None
    email: Optional[str] = None


class CreateProjectRequest(BaseModel):
    """Request payload for creating a project inside an organization."""

    model_config = ConfigDict(extra="forbid")

    name: str
    country_code: str
    technology: Literal["wind", "solar", "bess", "mini_hydro", "hybrid"]


class CreateSiteRequest(BaseModel):
    """Request payload for creating a site under a project."""

    model_config = ConfigDict(extra="forbid")

    name: str
    latitude: float
    longitude: float
    elevation_m: Optional[float] = None


class CreateCaseRevisionRequest(BaseModel):
    """Request payload for recording an immutable ``config_sha256`` case revision."""

    model_config = ConfigDict(extra="forbid")

    config: LimitedSettings
    engine_version: str
    site_id: Optional[str] = None
    kpi_summary: Optional[LimitedSettings] = None


class RegisterEvidenceArtifactRequest(BaseModel):
    """Request payload for registering an uploaded site/diligence artifact."""

    model_config = ConfigDict(extra="forbid")

    artifact_kind: Literal[
        "met_mast_csv",
        "lidar_csv",
        "pyranometer_csv",
        "river_gauge_csv",
        "grid_study",
        "lender_term_sheet",
        "other",
    ]
    filename: str
    sha256: str
    size_bytes: int
    media_type: str
    site_id: Optional[str] = None
    metadata: LimitedSettings = Field(default_factory=dict)


def _translate_workspace_error(exc: WorkspaceError) -> HTTPException:
    if isinstance(exc, TenantIsolationError):
        return HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    if isinstance(exc, WorkspaceNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        )
    if isinstance(exc, WorkspaceConflictError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Workspace operation failed",
    )


def _validation_error(exc: BaseException) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=str(exc),
    )


_T = TypeVar("_T")


def _run_store_op(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except (ValidationError, ValueError, TypeError) as exc:
        raise _validation_error(exc) from exc
    except WorkspaceError as exc:
        raise _translate_workspace_error(exc) from exc


def _require_membership(
    store: WorkspaceStore,
    org_id: str,
    subject: str,
    minimum_role: WorkspaceRole,
) -> WorkspaceMembership:
    user = store.get_user_by_subject(subject)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient workspace permissions",
        )
    membership = store.get_membership(org_id, user.user_id)
    if membership is None or not role_allows(membership.role, minimum_role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient workspace permissions",
        )
    return membership


@router.post(
    "/auth/revoke",
    response_model=RevokeTokenResponse,
    operation_id="revoke_access_token",
)
def revoke_access_token(
    claims: Annotated[dict[str, Any], Depends(get_current_token_claims)],
    payload: Annotated[Optional[RevokeTokenRequest], Body()] = None,
) -> RevokeTokenResponse:
    """Revoke the caller's current bearer token by its ``jti`` claim."""
    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token has no jti claim and cannot be revoked",
        )
    try:
        revoked = RevokedToken(
            jti=jti,
            subject=str(claims["sub"]),
            revoked_at=_utc_now_iso(),
            expires_at=float(claims["exp"]),
            reason=payload.reason if payload is not None else None,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise _validation_error(exc) from exc

    record_sign_out(revoked)
    return RevokeTokenResponse(
        revoked=True,
        jti=revoked.jti,
        subject=revoked.subject,
        expires_at=revoked.expires_at,
    )


@router.post(
    "/workspaces/organizations",
    response_model=Organization,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_organization",
)
def create_workspace_organization(
    payload: CreateOrganizationRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> Organization:
    """Create a multi-tenant organization and bind the caller as its owner."""
    now = _utc_now_iso()
    try:
        org = Organization(
            org_id=f"org-{uuid.uuid4().hex}",
            slug=payload.slug,
            name=payload.name,
            created_at=now,
        )
    except (ValidationError, ValueError) as exc:
        raise _validation_error(exc) from exc

    try:
        created = store.create_organization(org)
        existing_user = store.get_user_by_subject(subject)
        user_id = (
            existing_user.user_id
            if existing_user is not None
            else f"usr-{uuid.uuid4().hex}"
        )
        user = store.upsert_user(
            WorkspaceUser(
                user_id=user_id,
                subject=subject,
                display_name=(
                    existing_user.display_name if existing_user is not None else subject
                ),
                email=existing_user.email if existing_user is not None else None,
                created_at=(
                    existing_user.created_at if existing_user is not None else now
                ),
            )
        )
        store.set_membership(
            WorkspaceMembership(
                org_id=created.org_id,
                user_id=user.user_id,
                role=WorkspaceRole.OWNER,
                created_at=now,
            )
        )
    except WorkspaceError as exc:
        raise _translate_workspace_error(exc) from exc
    return created


@router.get(
    "/workspaces/organizations",
    response_model=list[Organization],
    operation_id="list_workspace_organizations",
)
def list_workspace_organizations(
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[Organization]:
    """List organizations the authenticated caller belongs to."""
    return store.list_organizations_for_subject(subject)


@router.get(
    "/workspaces/organizations/{org_id}/members",
    response_model=list[WorkspaceMembership],
    operation_id="list_workspace_members",
)
def list_workspace_members(
    org_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[WorkspaceMembership]:
    """List memberships for ``org_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    return store.list_memberships(org_id)


@router.put(
    "/workspaces/organizations/{org_id}/members",
    response_model=WorkspaceMembership,
    operation_id="set_workspace_member",
)
def set_workspace_member(
    org_id: str,
    payload: SetMembershipRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> WorkspaceMembership:
    """Assign or update a user's RBAC role in ``org_id`` (``admin``+; owner-only for owner)."""
    caller = _require_membership(store, org_id, subject, WorkspaceRole.ADMIN)
    if payload.role == WorkspaceRole.OWNER and caller.role != WorkspaceRole.OWNER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an organization owner may assign the owner role",
        )
    now = _utc_now_iso()
    existing_target = store.get_user_by_subject(payload.subject)
    if existing_target is not None:
        target_membership = store.get_membership(org_id, existing_target.user_id)
        if (
            target_membership is not None
            and target_membership.role == WorkspaceRole.OWNER
            and caller.role != WorkspaceRole.OWNER
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only an organization owner may modify an owner membership",
            )

    def _op() -> WorkspaceMembership:
        user_id = (
            existing_target.user_id
            if existing_target is not None
            else f"usr-{uuid.uuid4().hex}"
        )
        display_name = (
            payload.display_name
            if payload.display_name is not None
            else (
                existing_target.display_name
                if existing_target is not None
                else payload.subject
            )
        )
        email = (
            payload.email
            if payload.email is not None
            else (existing_target.email if existing_target is not None else None)
        )
        user = store.upsert_user(
            WorkspaceUser(
                user_id=user_id,
                subject=payload.subject,
                display_name=display_name,
                email=email,
                created_at=(
                    existing_target.created_at if existing_target is not None else now
                ),
            )
        )
        membership = WorkspaceMembership(
            org_id=org_id,
            user_id=user.user_id,
            role=payload.role,
            created_at=now,
        )
        return store.set_membership(membership)

    return _run_store_op(_op)


@router.post(
    "/workspaces/organizations/{org_id}/projects",
    response_model=Project,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_project",
)
def create_workspace_project(
    org_id: str,
    payload: CreateProjectRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> Project:
    """Create a renewable project inside ``org_id`` (requires ``analyst``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.ANALYST)

    def _op() -> Project:
        project = Project(
            project_id=f"proj-{uuid.uuid4().hex}",
            org_id=org_id,
            name=payload.name,
            country_code=payload.country_code,
            technology=payload.technology,
            created_by=subject,
            created_at=_utc_now_iso(),
        )
        return store.create_project(project)

    return _run_store_op(_op)


@router.get(
    "/workspaces/organizations/{org_id}/projects",
    response_model=list[Project],
    operation_id="list_workspace_projects",
)
def list_workspace_projects(
    org_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[Project]:
    """List projects in ``org_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    return store.list_projects(org_id)


@router.get(
    "/workspaces/organizations/{org_id}/projects/{project_id}",
    response_model=Project,
    operation_id="get_workspace_project",
)
def get_workspace_project(
    org_id: str,
    project_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> Project:
    """Fetch a single project scoped to ``org_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    project = store.get_project(org_id, project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found",
        )
    return project


@router.post(
    "/workspaces/organizations/{org_id}/projects/{project_id}/sites",
    response_model=Site,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_site",
)
def create_workspace_site(
    org_id: str,
    project_id: str,
    payload: CreateSiteRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> Site:
    """Create a physical site under ``project_id`` (requires ``analyst``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.ANALYST)

    def _op() -> Site:
        site = Site(
            site_id=f"site-{uuid.uuid4().hex}",
            org_id=org_id,
            project_id=project_id,
            name=payload.name,
            latitude=payload.latitude,
            longitude=payload.longitude,
            elevation_m=payload.elevation_m,
            created_at=_utc_now_iso(),
        )
        return store.create_site(site)

    return _run_store_op(_op)


@router.get(
    "/workspaces/organizations/{org_id}/projects/{project_id}/sites",
    response_model=list[Site],
    operation_id="list_workspace_sites",
)
def list_workspace_sites(
    org_id: str,
    project_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[Site]:
    """List sites for ``project_id`` inside ``org_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    if store.get_project(org_id, project_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found",
        )
    return store.list_sites(org_id, project_id)


@router.post(
    "/workspaces/organizations/{org_id}/projects/{project_id}/revisions",
    response_model=CaseRevision,
    status_code=status.HTTP_201_CREATED,
    operation_id="record_workspace_case_revision",
)
def record_workspace_case_revision(
    org_id: str,
    project_id: str,
    payload: CreateCaseRevisionRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> CaseRevision:
    """Record an immutable ``config_sha256`` case revision (requires ``analyst``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.ANALYST)

    def _op() -> CaseRevision:
        canonical_json, config_sha256 = canonical_config_digest(payload.config)
        kpi_summary_json = (
            json.dumps(
                payload.kpi_summary,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            if payload.kpi_summary is not None
            else None
        )
        revision = CaseRevision(
            revision_id=f"rev-{uuid.uuid4().hex}",
            org_id=org_id,
            project_id=project_id,
            site_id=payload.site_id,
            config_sha256=config_sha256,
            engine_version=payload.engine_version,
            canonical_config_json=canonical_json,
            kpi_summary_json=kpi_summary_json,
            created_by=subject,
            created_at=_utc_now_iso(),
            hold_union=HOLD_UNION,
            non_reliance_notice=F5_NON_RELIANCE_NOTICE,
            bankable=False,
            release_authorized=False,
        )
        return store.record_case_revision(revision)

    return _run_store_op(_op)


@router.get(
    "/workspaces/organizations/{org_id}/projects/{project_id}/revisions",
    response_model=list[CaseRevision],
    operation_id="list_workspace_case_revisions",
)
def list_workspace_case_revisions(
    org_id: str,
    project_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[CaseRevision]:
    """List immutable case revisions for ``project_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    if store.get_project(org_id, project_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found",
        )
    return store.list_case_revisions(org_id, project_id)


@router.get(
    "/workspaces/organizations/{org_id}/projects/{project_id}/revisions/{revision_id}",
    response_model=CaseRevision,
    operation_id="get_workspace_case_revision",
)
def get_workspace_case_revision(
    org_id: str,
    project_id: str,
    revision_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> CaseRevision:
    """Fetch a single immutable case revision scoped to ``org_id`` and ``project_id``."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    revision = store.get_case_revision(org_id, revision_id)
    if revision is None or revision.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"CaseRevision {revision_id!r} not found",
        )
    return revision


@router.post(
    "/workspaces/organizations/{org_id}/projects/{project_id}/artifacts",
    response_model=UploadedEvidenceArtifact,
    status_code=status.HTTP_201_CREATED,
    operation_id="register_workspace_evidence_artifact",
)
def register_workspace_evidence_artifact(
    org_id: str,
    project_id: str,
    payload: RegisterEvidenceArtifactRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> UploadedEvidenceArtifact:
    """Register metadata for an uploaded evidence artifact (requires ``analyst``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.ANALYST)

    def _op() -> UploadedEvidenceArtifact:
        metadata_json = json.dumps(
            payload.metadata,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        artifact = UploadedEvidenceArtifact(
            artifact_id=f"art-{uuid.uuid4().hex}",
            org_id=org_id,
            project_id=project_id,
            site_id=payload.site_id,
            artifact_kind=payload.artifact_kind,
            filename=payload.filename,
            sha256=payload.sha256,
            size_bytes=payload.size_bytes,
            media_type=payload.media_type,
            uploaded_by=subject,
            uploaded_at=_utc_now_iso(),
            metadata_json=metadata_json,
        )
        return store.register_evidence_artifact(artifact)

    return _run_store_op(_op)


@router.get(
    "/workspaces/organizations/{org_id}/projects/{project_id}/artifacts",
    response_model=list[UploadedEvidenceArtifact],
    operation_id="list_workspace_evidence_artifacts",
)
def list_workspace_evidence_artifacts(
    org_id: str,
    project_id: str,
    subject: Annotated[str, Depends(get_current_subject)],
    store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> list[UploadedEvidenceArtifact]:
    """List uploaded evidence artifacts for ``project_id`` (requires ``viewer``+ role)."""
    _require_membership(store, org_id, subject, WorkspaceRole.VIEWER)
    if store.get_project(org_id, project_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found",
        )
    return store.list_evidence_artifacts(org_id, project_id)
