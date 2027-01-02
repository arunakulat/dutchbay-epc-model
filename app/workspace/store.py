"""Tenant-scoped workspace & immutable case-revision store (#3048)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Protocol, Sequence, Union, runtime_checkable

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
)

SCHEMA_VERSION: int = 1  # arch01: workspace schema migration version

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS organizations (
        org_id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_users (
        user_id TEXT PRIMARY KEY,
        subject TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        email TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS workspace_memberships (
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES workspace_users(user_id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (org_id, user_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS projects (
        project_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        country_code TEXT NOT NULL,
        technology TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sites (
        site_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        latitude DOUBLE PRECISION NOT NULL,
        longitude DOUBLE PRECISION NOT NULL,
        elevation_m DOUBLE PRECISION,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS case_revisions (
        revision_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        site_id TEXT REFERENCES sites(site_id) ON DELETE SET NULL,
        config_sha256 TEXT NOT NULL,
        engine_version TEXT NOT NULL,
        canonical_config_json TEXT NOT NULL,
        kpi_summary_json TEXT,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        hold_union_json TEXT NOT NULL,
        non_reliance_notice TEXT NOT NULL,
        bankable INTEGER NOT NULL,
        release_authorized INTEGER NOT NULL,
        UNIQUE (org_id, project_id, config_sha256)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS uploaded_evidence_artifacts (
        artifact_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
        site_id TEXT REFERENCES sites(site_id) ON DELETE SET NULL,
        artifact_kind TEXT NOT NULL,
        filename TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        size_bytes BIGINT NOT NULL,
        media_type TEXT NOT NULL,
        uploaded_by TEXT NOT NULL,
        uploaded_at TEXT NOT NULL,
        metadata_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS revoked_tokens (
        jti TEXT PRIMARY KEY,
        subject TEXT NOT NULL,
        revoked_at TEXT NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        reason TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_projects_org ON projects(org_id)",
    "CREATE INDEX IF NOT EXISTS idx_sites_org_proj ON sites(org_id, project_id)",
    "CREATE INDEX IF NOT EXISTS idx_revisions_org_proj ON case_revisions(org_id, project_id)",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_org_proj ON uploaded_evidence_artifacts(org_id, project_id)",
    "CREATE INDEX IF NOT EXISTS idx_revoked_exp ON revoked_tokens(expires_at)",
)


class WorkspaceError(RuntimeError):
    """Base error for workspace store operations."""


class WorkspaceNotFoundError(WorkspaceError):
    """Raised when a referenced organization, user, project, or site is missing."""


class WorkspaceConflictError(WorkspaceError):
    """Raised when a unique constraint or immutability check is violated."""


class TenantIsolationError(WorkspaceError):
    """Raised when an operation attempts to cross organization boundaries."""


@runtime_checkable
class WorkspaceStore(Protocol):
    """Abstract storage protocol for multi-tenant workspaces and case revisions."""

    def create_organization(self, org: Organization) -> Organization: ...
    def get_organization(self, org_id: str) -> Optional[Organization]: ...
    def get_organization_by_slug(self, slug: str) -> Optional[Organization]: ...
    def list_organizations_for_subject(self, subject: str) -> list[Organization]: ...

    def upsert_user(self, user: WorkspaceUser) -> WorkspaceUser: ...
    def get_user_by_subject(self, subject: str) -> Optional[WorkspaceUser]: ...
    def set_membership(
        self, membership: WorkspaceMembership
    ) -> WorkspaceMembership: ...
    def get_membership(
        self, org_id: str, user_id: str
    ) -> Optional[WorkspaceMembership]: ...
    def list_memberships(self, org_id: str) -> list[WorkspaceMembership]: ...

    def create_project(self, project: Project) -> Project: ...
    def get_project(self, org_id: str, project_id: str) -> Optional[Project]: ...
    def list_projects(self, org_id: str) -> list[Project]: ...

    def create_site(self, site: Site) -> Site: ...
    def get_site(self, org_id: str, site_id: str) -> Optional[Site]: ...
    def list_sites(
        self, org_id: str, project_id: Optional[str] = None
    ) -> list[Site]: ...

    def record_case_revision(self, revision: CaseRevision) -> CaseRevision: ...
    def get_case_revision(
        self, org_id: str, revision_id: str
    ) -> Optional[CaseRevision]: ...
    def get_case_revision_by_sha256(
        self, org_id: str, project_id: str, config_sha256: str
    ) -> Optional[CaseRevision]: ...
    def list_case_revisions(
        self, org_id: str, project_id: Optional[str] = None
    ) -> list[CaseRevision]: ...

    def register_evidence_artifact(
        self, artifact: UploadedEvidenceArtifact
    ) -> UploadedEvidenceArtifact: ...
    def get_evidence_artifact(
        self, org_id: str, artifact_id: str
    ) -> Optional[UploadedEvidenceArtifact]: ...
    def list_evidence_artifacts(
        self, org_id: str, project_id: Optional[str] = None
    ) -> list[UploadedEvidenceArtifact]: ...

    def revoke_token(self, token: RevokedToken) -> RevokedToken: ...
    def is_token_revoked(self, jti: str) -> bool: ...
    def recorded_since(self) -> float: ...
    def purge_expired_revocations(
        self, *, now_epoch: Optional[float] = None
    ) -> int: ...

    def close(self) -> None: ...


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_integrity_error(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.IntegrityError) or type(exc).__name__ in {
        "IntegrityError",
        "UniqueViolation",
        "ForeignKeyViolation",
    }


def _row_to_org(row: Sequence[Any]) -> Organization:
    return Organization(org_id=row[0], slug=row[1], name=row[2], created_at=row[3])


def _row_to_user(row: Sequence[Any]) -> WorkspaceUser:
    return WorkspaceUser(
        user_id=row[0],
        subject=row[1],
        display_name=row[2],
        email=row[3],
        created_at=row[4],
    )


def _row_to_membership(row: Sequence[Any]) -> WorkspaceMembership:
    return WorkspaceMembership(
        org_id=row[0],
        user_id=row[1],
        role=WorkspaceRole(row[2]),
        created_at=row[3],
    )


def _row_to_project(row: Sequence[Any]) -> Project:
    return Project(
        project_id=row[0],
        org_id=row[1],
        name=row[2],
        country_code=row[3],
        technology=row[4],
        created_by=row[5],
        created_at=row[6],
    )


def _row_to_site(row: Sequence[Any]) -> Site:
    return Site(
        site_id=row[0],
        org_id=row[1],
        project_id=row[2],
        name=row[3],
        latitude=float(row[4]),
        longitude=float(row[5]),
        elevation_m=float(row[6]) if row[6] is not None else None,
        created_at=row[7],
    )


def _row_to_revision(row: Sequence[Any]) -> CaseRevision:
    return CaseRevision(
        revision_id=row[0],
        org_id=row[1],
        project_id=row[2],
        site_id=row[3],
        config_sha256=row[4],
        engine_version=row[5],
        canonical_config_json=row[6],
        kpi_summary_json=row[7],
        created_by=row[8],
        created_at=row[9],
        hold_union=tuple(json.loads(row[10])),
        non_reliance_notice=row[11],
        bankable=bool(row[12]),
        release_authorized=bool(row[13]),
    )


def _row_to_artifact(row: Sequence[Any]) -> UploadedEvidenceArtifact:
    return UploadedEvidenceArtifact(
        artifact_id=row[0],
        org_id=row[1],
        project_id=row[2],
        site_id=row[3],
        artifact_kind=row[4],
        filename=row[5],
        sha256=row[6],
        size_bytes=int(row[7]),
        media_type=row[8],
        uploaded_by=row[9],
        uploaded_at=row[10],
        metadata_json=row[11],
    )


class _SqlWorkspaceStoreBase:
    """Shared SQL implementation for SQLite and PostgreSQL workspace backends."""

    _placeholder: str = "?"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._recorded_since: Optional[float] = None

    def _prepare_sql(self, sql: str) -> str:
        if self._placeholder == "?":
            return sql
        return sql.replace("?", self._placeholder)

    @contextmanager
    def _transaction(self) -> Iterator[Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    @contextmanager
    def _read_cursor(self) -> Iterator[Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _run_migrations(self) -> None:
        with self._transaction() as cur:
            for ddl in DDL_STATEMENTS:
                cur.execute(self._prepare_sql(ddl))
            cur.execute(
                self._prepare_sql(
                    "SELECT version FROM schema_migrations WHERE version = ?"
                ),
                (SCHEMA_VERSION,),
            )
            if cur.fetchone() is None:
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)"
                    ),
                    (SCHEMA_VERSION, _utc_now_iso()),
                )

    def _require_org(self, cur: Any, org_id: str) -> None:
        cur.execute(
            self._prepare_sql("SELECT 1 FROM organizations WHERE org_id = ?"),
            (org_id,),
        )
        if cur.fetchone() is None:
            raise WorkspaceNotFoundError(f"Organization {org_id!r} not found")

    def _require_project_in_org(self, cur: Any, org_id: str, project_id: str) -> None:
        cur.execute(
            self._prepare_sql("SELECT org_id FROM projects WHERE project_id = ?"),
            (project_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise WorkspaceNotFoundError(f"Project {project_id!r} not found")
        if row[0] != org_id:
            raise TenantIsolationError(
                f"Project {project_id!r} does not belong to organization {org_id!r}"
            )

    def _require_site_in_project(
        self, cur: Any, org_id: str, project_id: str, site_id: str
    ) -> None:
        cur.execute(
            self._prepare_sql("SELECT org_id, project_id FROM sites WHERE site_id = ?"),
            (site_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise WorkspaceNotFoundError(f"Site {site_id!r} not found")
        if row[0] != org_id or row[1] != project_id:
            raise TenantIsolationError(
                f"Site {site_id!r} does not belong to project {project_id!r} in organization {org_id!r}"
            )

    # -- Organizations -----------------------------------------------------

    def create_organization(self, org: Organization) -> Organization:
        try:
            with self._transaction() as cur:
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO organizations (org_id, slug, name, created_at) "
                        "VALUES (?, ?, ?, ?)"
                    ),
                    (org.org_id, org.slug, org.name, org.created_at),
                )
        except Exception as exc:
            if _is_integrity_error(exc):
                raise WorkspaceConflictError(
                    f"Organization {org.org_id!r} or slug {org.slug!r} already exists"
                ) from exc
            raise
        return org

    def get_organization(self, org_id: str) -> Optional[Organization]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT org_id, slug, name, created_at FROM organizations WHERE org_id = ?"
                ),
                (org_id,),
            )
            row = cur.fetchone()
            return _row_to_org(row) if row is not None else None

    def get_organization_by_slug(self, slug: str) -> Optional[Organization]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT org_id, slug, name, created_at FROM organizations WHERE slug = ?"
                ),
                (slug,),
            )
            row = cur.fetchone()
            return _row_to_org(row) if row is not None else None

    def list_organizations_for_subject(self, subject: str) -> list[Organization]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT o.org_id, o.slug, o.name, o.created_at "
                    "FROM organizations o "
                    "JOIN workspace_memberships m ON m.org_id = o.org_id "
                    "JOIN workspace_users u ON u.user_id = m.user_id "
                    "WHERE u.subject = ? ORDER BY o.created_at, o.org_id"
                ),
                (subject,),
            )
            return [_row_to_org(r) for r in cur.fetchall()]

    # -- Users & Memberships -----------------------------------------------

    def upsert_user(self, user: WorkspaceUser) -> WorkspaceUser:
        with self._transaction() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT user_id, subject FROM workspace_users WHERE user_id = ?"
                ),
                (user.user_id,),
            )
            by_id = cur.fetchone()
            if by_id is not None and by_id[1] != user.subject:
                raise WorkspaceConflictError(
                    f"user_id {user.user_id!r} already belongs to another subject"
                )
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO workspace_users (user_id, subject, display_name, email, created_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(subject) DO UPDATE SET "
                    "display_name = excluded.display_name, email = excluded.email"
                ),
                (
                    user.user_id,
                    user.subject,
                    user.display_name,
                    user.email,
                    user.created_at,
                ),
            )
            cur.execute(
                self._prepare_sql(
                    "SELECT user_id, subject, display_name, email, created_at "
                    "FROM workspace_users WHERE subject = ?"
                ),
                (user.subject,),
            )
            return _row_to_user(cur.fetchone())

    def get_user_by_subject(self, subject: str) -> Optional[WorkspaceUser]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT user_id, subject, display_name, email, created_at "
                    "FROM workspace_users WHERE subject = ?"
                ),
                (subject,),
            )
            row = cur.fetchone()
            return _row_to_user(row) if row is not None else None

    def set_membership(self, membership: WorkspaceMembership) -> WorkspaceMembership:
        with self._transaction() as cur:
            self._require_org(cur, membership.org_id)
            cur.execute(
                self._prepare_sql("SELECT 1 FROM workspace_users WHERE user_id = ?"),
                (membership.user_id,),
            )
            if cur.fetchone() is None:
                raise WorkspaceNotFoundError(f"User {membership.user_id!r} not found")
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO workspace_memberships (org_id, user_id, role, created_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(org_id, user_id) DO UPDATE SET role = excluded.role"
                ),
                (
                    membership.org_id,
                    membership.user_id,
                    membership.role.value,
                    membership.created_at,
                ),
            )
        return membership

    def get_membership(
        self, org_id: str, user_id: str
    ) -> Optional[WorkspaceMembership]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT org_id, user_id, role, created_at "
                    "FROM workspace_memberships WHERE org_id = ? AND user_id = ?"
                ),
                (org_id, user_id),
            )
            row = cur.fetchone()
            return _row_to_membership(row) if row is not None else None

    def list_memberships(self, org_id: str) -> list[WorkspaceMembership]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT org_id, user_id, role, created_at "
                    "FROM workspace_memberships WHERE org_id = ? "
                    "ORDER BY created_at, user_id"
                ),
                (org_id,),
            )
            return [_row_to_membership(r) for r in cur.fetchall()]

    # -- Projects & Sites --------------------------------------------------

    def create_project(self, project: Project) -> Project:
        try:
            with self._transaction() as cur:
                self._require_org(cur, project.org_id)
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO projects "
                        "(project_id, org_id, name, country_code, technology, created_by, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        project.project_id,
                        project.org_id,
                        project.name,
                        project.country_code,
                        project.technology,
                        project.created_by,
                        project.created_at,
                    ),
                )
        except Exception as exc:
            if _is_integrity_error(exc):
                raise WorkspaceConflictError(
                    f"Project {project.project_id!r} already exists"
                ) from exc
            raise
        return project

    def get_project(self, org_id: str, project_id: str) -> Optional[Project]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT project_id, org_id, name, country_code, technology, created_by, created_at "
                    "FROM projects WHERE org_id = ? AND project_id = ?"
                ),
                (org_id, project_id),
            )
            row = cur.fetchone()
            return _row_to_project(row) if row is not None else None

    def list_projects(self, org_id: str) -> list[Project]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT project_id, org_id, name, country_code, technology, created_by, created_at "
                    "FROM projects WHERE org_id = ? ORDER BY created_at, project_id"
                ),
                (org_id,),
            )
            return [_row_to_project(r) for r in cur.fetchall()]

    def create_site(self, site: Site) -> Site:
        try:
            with self._transaction() as cur:
                self._require_project_in_org(cur, site.org_id, site.project_id)
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO sites "
                        "(site_id, org_id, project_id, name, latitude, longitude, elevation_m, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        site.site_id,
                        site.org_id,
                        site.project_id,
                        site.name,
                        site.latitude,
                        site.longitude,
                        site.elevation_m,
                        site.created_at,
                    ),
                )
        except Exception as exc:
            if _is_integrity_error(exc):
                raise WorkspaceConflictError(
                    f"Site {site.site_id!r} already exists"
                ) from exc
            raise
        return site

    def get_site(self, org_id: str, site_id: str) -> Optional[Site]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT site_id, org_id, project_id, name, latitude, longitude, elevation_m, created_at "
                    "FROM sites WHERE org_id = ? AND site_id = ?"
                ),
                (org_id, site_id),
            )
            row = cur.fetchone()
            return _row_to_site(row) if row is not None else None

    def list_sites(self, org_id: str, project_id: Optional[str] = None) -> list[Site]:
        with self._read_cursor() as cur:
            if project_id is None:
                cur.execute(
                    self._prepare_sql(
                        "SELECT site_id, org_id, project_id, name, latitude, longitude, elevation_m, created_at "
                        "FROM sites WHERE org_id = ? ORDER BY created_at, site_id"
                    ),
                    (org_id,),
                )
            else:
                cur.execute(
                    self._prepare_sql(
                        "SELECT site_id, org_id, project_id, name, latitude, longitude, elevation_m, created_at "
                        "FROM sites WHERE org_id = ? AND project_id = ? ORDER BY created_at, site_id"
                    ),
                    (org_id, project_id),
                )
            return [_row_to_site(r) for r in cur.fetchall()]

    # -- Immutable Case Revisions ------------------------------------------

    def record_case_revision(self, revision: CaseRevision) -> CaseRevision:
        try:
            with self._transaction() as cur:
                self._require_project_in_org(cur, revision.org_id, revision.project_id)
                if revision.site_id is not None:
                    self._require_site_in_project(
                        cur,
                        revision.org_id,
                        revision.project_id,
                        revision.site_id,
                    )
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO case_revisions ("
                        "revision_id, org_id, project_id, site_id, config_sha256, "
                        "engine_version, canonical_config_json, kpi_summary_json, "
                        "created_by, created_at, hold_union_json, non_reliance_notice, "
                        "bankable, release_authorized"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        revision.revision_id,
                        revision.org_id,
                        revision.project_id,
                        revision.site_id,
                        revision.config_sha256,
                        revision.engine_version,
                        revision.canonical_config_json,
                        revision.kpi_summary_json,
                        revision.created_by,
                        revision.created_at,
                        json.dumps(list(revision.hold_union)),
                        revision.non_reliance_notice,
                        int(revision.bankable),
                        int(revision.release_authorized),
                    ),
                )
        except Exception as exc:
            if _is_integrity_error(exc):
                raise WorkspaceConflictError(
                    f"CaseRevision {revision.revision_id!r} or config_sha256 {revision.config_sha256!r} already exists for project {revision.project_id!r}"
                ) from exc
            raise
        return revision

    def get_case_revision(
        self, org_id: str, revision_id: str
    ) -> Optional[CaseRevision]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT revision_id, org_id, project_id, site_id, config_sha256, "
                    "engine_version, canonical_config_json, kpi_summary_json, "
                    "created_by, created_at, hold_union_json, non_reliance_notice, "
                    "bankable, release_authorized "
                    "FROM case_revisions WHERE org_id = ? AND revision_id = ?"
                ),
                (org_id, revision_id),
            )
            row = cur.fetchone()
            return _row_to_revision(row) if row is not None else None

    def get_case_revision_by_sha256(
        self, org_id: str, project_id: str, config_sha256: str
    ) -> Optional[CaseRevision]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT revision_id, org_id, project_id, site_id, config_sha256, "
                    "engine_version, canonical_config_json, kpi_summary_json, "
                    "created_by, created_at, hold_union_json, non_reliance_notice, "
                    "bankable, release_authorized "
                    "FROM case_revisions "
                    "WHERE org_id = ? AND project_id = ? AND config_sha256 = ?"
                ),
                (org_id, project_id, config_sha256),
            )
            row = cur.fetchone()
            return _row_to_revision(row) if row is not None else None

    def list_case_revisions(
        self, org_id: str, project_id: Optional[str] = None
    ) -> list[CaseRevision]:
        with self._read_cursor() as cur:
            cols = (
                "revision_id, org_id, project_id, site_id, config_sha256, "
                "engine_version, canonical_config_json, kpi_summary_json, "
                "created_by, created_at, hold_union_json, non_reliance_notice, "
                "bankable, release_authorized "
            )
            if project_id is None:
                cur.execute(
                    self._prepare_sql(
                        f"SELECT {cols} FROM case_revisions "
                        "WHERE org_id = ? ORDER BY created_at, revision_id"
                    ),
                    (org_id,),
                )
            else:
                cur.execute(
                    self._prepare_sql(
                        f"SELECT {cols} FROM case_revisions "
                        "WHERE org_id = ? AND project_id = ? ORDER BY created_at, revision_id"
                    ),
                    (org_id, project_id),
                )
            return [_row_to_revision(r) for r in cur.fetchall()]

    # -- Evidence Artifacts ------------------------------------------------

    def register_evidence_artifact(
        self, artifact: UploadedEvidenceArtifact
    ) -> UploadedEvidenceArtifact:
        try:
            with self._transaction() as cur:
                self._require_project_in_org(cur, artifact.org_id, artifact.project_id)
                if artifact.site_id is not None:
                    self._require_site_in_project(
                        cur,
                        artifact.org_id,
                        artifact.project_id,
                        artifact.site_id,
                    )
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO uploaded_evidence_artifacts ("
                        "artifact_id, org_id, project_id, site_id, artifact_kind, "
                        "filename, sha256, size_bytes, media_type, uploaded_by, "
                        "uploaded_at, metadata_json"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        artifact.artifact_id,
                        artifact.org_id,
                        artifact.project_id,
                        artifact.site_id,
                        artifact.artifact_kind,
                        artifact.filename,
                        artifact.sha256,
                        artifact.size_bytes,
                        artifact.media_type,
                        artifact.uploaded_by,
                        artifact.uploaded_at,
                        artifact.metadata_json,
                    ),
                )
        except Exception as exc:
            if _is_integrity_error(exc):
                raise WorkspaceConflictError(
                    f"Evidence artifact {artifact.artifact_id!r} already exists"
                ) from exc
            raise
        return artifact

    def get_evidence_artifact(
        self, org_id: str, artifact_id: str
    ) -> Optional[UploadedEvidenceArtifact]:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT artifact_id, org_id, project_id, site_id, artifact_kind, "
                    "filename, sha256, size_bytes, media_type, uploaded_by, "
                    "uploaded_at, metadata_json "
                    "FROM uploaded_evidence_artifacts WHERE org_id = ? AND artifact_id = ?"
                ),
                (org_id, artifact_id),
            )
            row = cur.fetchone()
            return _row_to_artifact(row) if row is not None else None

    def list_evidence_artifacts(
        self, org_id: str, project_id: Optional[str] = None
    ) -> list[UploadedEvidenceArtifact]:
        with self._read_cursor() as cur:
            cols = (
                "artifact_id, org_id, project_id, site_id, artifact_kind, "
                "filename, sha256, size_bytes, media_type, uploaded_by, "
                "uploaded_at, metadata_json "
            )
            if project_id is None:
                cur.execute(
                    self._prepare_sql(
                        f"SELECT {cols} FROM uploaded_evidence_artifacts "
                        "WHERE org_id = ? ORDER BY uploaded_at, artifact_id"
                    ),
                    (org_id,),
                )
            else:
                cur.execute(
                    self._prepare_sql(
                        f"SELECT {cols} FROM uploaded_evidence_artifacts "
                        "WHERE org_id = ? AND project_id = ? ORDER BY uploaded_at, artifact_id"
                    ),
                    (org_id, project_id),
                )
            return [_row_to_artifact(r) for r in cur.fetchall()]

    # -- Token Revocation --------------------------------------------------

    def revoke_token(self, token: RevokedToken) -> RevokedToken:
        with self._transaction() as cur:
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO revoked_tokens (jti, subject, revoked_at, expires_at, reason) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(jti) DO UPDATE SET "
                    "expires_at = excluded.expires_at, reason = excluded.reason"
                ),
                (
                    token.jti,
                    token.subject,
                    token.revoked_at,
                    token.expires_at,
                    token.reason,
                ),
            )
        return token

    def is_token_revoked(self, jti: str) -> bool:
        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql("SELECT 1 FROM revoked_tokens WHERE jti = ?"),
                (jti,),
            )
            return cur.fetchone() is not None

    def recorded_since(self) -> float:
        """Epoch seconds at which this database began, so its first possible sign-out."""
        with self._lock:
            if self._recorded_since is None:
                with self._read_cursor() as cur:
                    cur.execute("SELECT MIN(applied_at) FROM schema_migrations")
                    row = cur.fetchone()
                if row is None or row[0] is None:
                    raise WorkspaceError(
                        "schema_migrations is empty; cannot determine recorded_since"
                    )
                self._recorded_since = datetime.fromisoformat(str(row[0])).timestamp()
            return self._recorded_since

    def purge_expired_revocations(self, *, now_epoch: Optional[float] = None) -> int:
        cutoff = time.time() if now_epoch is None else float(now_epoch)
        with self._transaction() as cur:
            cur.execute(
                self._prepare_sql("DELETE FROM revoked_tokens WHERE expires_at <= ?"),
                (cutoff,),
            )
            return max(int(cur.rowcount or 0), 0)


class SqliteWorkspaceStore(_SqlWorkspaceStoreBase):
    """Thread-safe SQLite implementation of :class:`WorkspaceStore`."""

    _placeholder = "?"

    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        super().__init__()
        self._is_memory = str(path) == ":memory:"
        db_target = ":memory:" if self._is_memory else str(Path(path))
        if not self._is_memory:
            Path(db_target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_target, check_same_thread=False)
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            if not self._is_memory:
                self._conn.execute("PRAGMA journal_mode = WAL")
        self._run_migrations()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            with self._conn:
                cur = self._conn.cursor()
                try:
                    yield cur
                finally:
                    cur.close()

    @contextmanager
    def _read_cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SqliteWorkspaceStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
