"""Comprehensive tests for multi-tenant workspace & immutable case-revision store (#3048)."""

from __future__ import annotations

import builtins
import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.workspace import (
    SCHEMA_VERSION,
    CaseRevision,
    Organization,
    PostgresWorkspaceStore,
    Project,
    RevokedToken,
    Site,
    SqliteWorkspaceStore,
    TenantIsolationError,
    UploadedEvidenceArtifact,
    WorkspaceConflictError,
    WorkspaceMembership,
    WorkspaceNotFoundError,
    WorkspaceRole,
    WorkspaceStore,
    WorkspaceUser,
    canonical_config_digest,
    connect_postgres,
    role_allows,
)

TS = "2026-12-29T09:50:00+00:00"
TS_LATER = "2026-12-29T09:55:00+00:00"


def _seed_two_orgs(store: WorkspaceStore) -> None:
    store.create_organization(
        Organization(
            org_id="org-a", slug="alpha-energy", name="Alpha Energy", created_at=TS
        )
    )
    store.create_organization(
        Organization(
            org_id="org-b", slug="beta-power", name="Beta Power", created_at=TS
        )
    )
    store.upsert_user(
        WorkspaceUser(
            user_id="usr-1",
            subject="oidc|alice",
            display_name="Alice",
            email="alice@alpha.example",
            created_at=TS,
        )
    )
    store.upsert_user(
        WorkspaceUser(
            user_id="usr-2",
            subject="oidc|bob",
            display_name="Bob",
            email=None,
            created_at=TS,
        )
    )
    store.set_membership(
        WorkspaceMembership(
            org_id="org-a", user_id="usr-1", role=WorkspaceRole.OWNER, created_at=TS
        )
    )
    store.set_membership(
        WorkspaceMembership(
            org_id="org-b", user_id="usr-2", role=WorkspaceRole.ANALYST, created_at=TS
        )
    )
    store.create_project(
        Project(
            project_id="proj-a",
            org_id="org-a",
            name="Mannar Wind",
            country_code="LK",
            technology="wind",
            created_by="oidc|alice",
            created_at=TS,
        )
    )
    store.create_project(
        Project(
            project_id="proj-b",
            org_id="org-b",
            name="Pokhara Hydro",
            country_code="NP",
            technology="mini_hydro",
            created_by="oidc|bob",
            created_at=TS,
        )
    )


def test_role_hierarchy() -> None:
    assert role_allows(WorkspaceRole.OWNER, WorkspaceRole.VIEWER)
    assert role_allows(WorkspaceRole.ADMIN, WorkspaceRole.ANALYST)
    assert role_allows(WorkspaceRole.ANALYST, WorkspaceRole.ANALYST)
    assert not role_allows(WorkspaceRole.VIEWER, WorkspaceRole.ANALYST)
    assert not role_allows(WorkspaceRole.ADMIN, WorkspaceRole.OWNER)


def test_sqlite_full_crud_and_wal_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "workspace.sqlite3"
    cfg_json, cfg_sha = canonical_config_digest({"mw": 100, "country": "LK"})
    art_sha = hashlib.sha256(b"mast-data").hexdigest()

    with SqliteWorkspaceStore(db_path) as store:
        assert isinstance(store, WorkspaceStore)
        _seed_two_orgs(store)

        # User upsert updates display_name & email cleanly
        updated = store.upsert_user(
            WorkspaceUser(
                user_id="usr-1",
                subject="oidc|alice",
                display_name="Alice Updated",
                email="alice2@alpha.example",
                created_at=TS_LATER,
            )
        )
        assert updated.display_name == "Alice Updated"
        assert store.get_user_by_subject("oidc|alice") == updated

        # Membership update
        store.set_membership(
            WorkspaceMembership(
                org_id="org-a",
                user_id="usr-1",
                role=WorkspaceRole.ADMIN,
                created_at=TS_LATER,
            )
        )
        m = store.get_membership("org-a", "usr-1")
        assert m is not None and m.role == WorkspaceRole.ADMIN
        assert len(store.list_memberships("org-a")) == 1
        assert [
            o.org_id for o in store.list_organizations_for_subject("oidc|alice")
        ] == ["org-a"]
        assert store.get_organization("org-a") is not None
        assert store.get_organization_by_slug("alpha-energy") is not None

        site = store.create_site(
            Site(
                site_id="site-a1",
                org_id="org-a",
                project_id="proj-a",
                name="North Mast",
                latitude=8.98,
                longitude=79.91,
                elevation_m=4.5,
                created_at=TS,
            )
        )
        assert store.get_site("org-a", "site-a1") == site
        assert store.list_sites("org-a", "proj-a") == [site]
        assert store.list_sites("org-a") == [site]

        rev = store.record_case_revision(
            CaseRevision(
                revision_id="rev-1",
                org_id="org-a",
                project_id="proj-a",
                site_id="site-a1",
                config_sha256=cfg_sha,
                engine_version="16.0.0",
                canonical_config_json=cfg_json,
                kpi_summary_json=json.dumps({"min_dscr": 1.32}),
                created_by="oidc|alice",
                created_at=TS,
            )
        )
        assert not rev.bankable
        assert not rev.release_authorized
        assert rev.hold_union == HOLD_UNION
        assert rev.non_reliance_notice == F5_NON_RELIANCE_NOTICE

        artifact = store.register_evidence_artifact(
            UploadedEvidenceArtifact(
                artifact_id="art-1",
                org_id="org-a",
                project_id="proj-a",
                site_id="site-a1",
                artifact_kind="met_mast_csv",
                filename="mast_80m.csv",
                sha256=art_sha,
                size_bytes=1024,
                media_type="text/csv",
                uploaded_by="oidc|alice",
                uploaded_at=TS,
                metadata_json='{"height_m": 80}',
            )
        )
        assert store.get_evidence_artifact("org-a", "art-1") == artifact

    # Reopen from disk and verify WAL persistence & migration marker
    with SqliteWorkspaceStore(db_path) as reopened:
        assert reopened.get_project("org-a", "proj-a") is not None
        assert reopened.get_case_revision("org-a", "rev-1") is not None
        assert (
            reopened.get_case_revision_by_sha256("org-a", "proj-a", cfg_sha) is not None
        )
        assert len(reopened.list_case_revisions("org-a", "proj-a")) == 1
        assert len(reopened.list_case_revisions("org-a")) == 1
        assert len(reopened.list_evidence_artifacts("org-a", "proj-a")) == 1
        assert len(reopened.list_evidence_artifacts("org-a")) == 1
        assert reopened._conn.execute(
            "SELECT version FROM schema_migrations"
        ).fetchone() == (SCHEMA_VERSION,)


def test_strict_cross_tenant_isolation() -> None:
    cfg_json, cfg_sha = canonical_config_digest({"a": 1})
    art_sha = hashlib.sha256(b"csv").hexdigest()

    with SqliteWorkspaceStore(":memory:") as store:
        _seed_two_orgs(store)
        site_a = store.create_site(
            Site(
                site_id="site-a",
                org_id="org-a",
                project_id="proj-a",
                name="Site A",
                latitude=8.5,
                longitude=79.9,
                created_at=TS,
            )
        )

        # Reads across tenant boundaries return None / empty
        assert store.get_project("org-b", "proj-a") is None
        assert [p.project_id for p in store.list_projects("org-b")] == ["proj-b"]
        assert store.get_site("org-b", site_a.site_id) is None
        assert store.list_sites("org-b") == []

        # Attaching site/revision/artifact to foreign org's project fails closed
        with pytest.raises(TenantIsolationError):
            store.create_site(
                Site(
                    site_id="site-x",
                    org_id="org-b",
                    project_id="proj-a",
                    name="Cross Site",
                    latitude=8.0,
                    longitude=80.0,
                    created_at=TS,
                )
            )
        with pytest.raises(TenantIsolationError):
            store.record_case_revision(
                CaseRevision(
                    revision_id="rev-x",
                    org_id="org-b",
                    project_id="proj-a",
                    config_sha256=cfg_sha,
                    engine_version="16.0.0",
                    canonical_config_json=cfg_json,
                    created_by="oidc|bob",
                    created_at=TS,
                )
            )
        with pytest.raises(TenantIsolationError):
            store.record_case_revision(
                CaseRevision(
                    revision_id="rev-x2",
                    org_id="org-b",
                    project_id="proj-b",
                    site_id="site-a",
                    config_sha256=cfg_sha,
                    engine_version="16.0.0",
                    canonical_config_json=cfg_json,
                    created_by="oidc|bob",
                    created_at=TS,
                )
            )
        with pytest.raises(TenantIsolationError):
            store.register_evidence_artifact(
                UploadedEvidenceArtifact(
                    artifact_id="art-x",
                    org_id="org-b",
                    project_id="proj-a",
                    artifact_kind="other",
                    filename="doc.pdf",
                    sha256=art_sha,
                    size_bytes=42,
                    media_type="application/pdf",
                    uploaded_by="oidc|bob",
                    uploaded_at=TS,
                )
            )

        rev = store.record_case_revision(
            CaseRevision(
                revision_id="rev-a",
                org_id="org-a",
                project_id="proj-a",
                config_sha256=cfg_sha,
                engine_version="16.0.0",
                canonical_config_json=cfg_json,
                created_by="oidc|alice",
                created_at=TS,
            )
        )
        art = store.register_evidence_artifact(
            UploadedEvidenceArtifact(
                artifact_id="art-a",
                org_id="org-a",
                project_id="proj-a",
                artifact_kind="other",
                filename="notes.txt",
                sha256=art_sha,
                size_bytes=12,
                media_type="text/plain",
                uploaded_by="oidc|alice",
                uploaded_at=TS,
            )
        )
        assert store.get_case_revision("org-b", rev.revision_id) is None
        assert store.get_case_revision_by_sha256("org-b", "proj-a", cfg_sha) is None
        assert store.list_case_revisions("org-b") == []
        assert store.get_evidence_artifact("org-b", art.artifact_id) is None
        assert store.list_evidence_artifacts("org-b") == []


def test_immutability_conflicts_and_not_found_errors() -> None:
    cfg_json, cfg_sha = canonical_config_digest({"a": 1, "b": 2})
    with SqliteWorkspaceStore(":memory:") as store:
        _seed_two_orgs(store)

        with pytest.raises(WorkspaceConflictError):
            store.create_organization(
                Organization(
                    org_id="org-dup", slug="alpha-energy", name="Dup", created_at=TS
                )
            )
        with pytest.raises(WorkspaceConflictError):
            store.upsert_user(
                WorkspaceUser(
                    user_id="usr-1",
                    subject="oidc|impostor",
                    display_name="Impostor",
                    created_at=TS,
                )
            )
        with pytest.raises(WorkspaceNotFoundError):
            store.set_membership(
                WorkspaceMembership(
                    org_id="missing-org",
                    user_id="usr-1",
                    role=WorkspaceRole.VIEWER,
                    created_at=TS,
                )
            )
        with pytest.raises(WorkspaceNotFoundError):
            store.set_membership(
                WorkspaceMembership(
                    org_id="org-a",
                    user_id="missing-usr",
                    role=WorkspaceRole.VIEWER,
                    created_at=TS,
                )
            )
        with pytest.raises(WorkspaceNotFoundError):
            store.create_project(
                Project(
                    project_id="proj-missing",
                    org_id="missing-org",
                    name="Missing",
                    country_code="LK",
                    technology="wind",
                    created_by="oidc|alice",
                    created_at=TS,
                )
            )
        with pytest.raises(WorkspaceConflictError):
            store.create_project(
                Project(
                    project_id="proj-a",
                    org_id="org-a",
                    name="Dup",
                    country_code="LK",
                    technology="wind",
                    created_by="oidc|alice",
                    created_at=TS,
                )
            )
        with pytest.raises(WorkspaceNotFoundError):
            store.create_site(
                Site(
                    site_id="s-missing",
                    org_id="org-a",
                    project_id="missing-proj",
                    name="Missing",
                    latitude=1.0,
                    longitude=1.0,
                    created_at=TS,
                )
            )

        store.record_case_revision(
            CaseRevision(
                revision_id="rev-1",
                org_id="org-a",
                project_id="proj-a",
                config_sha256=cfg_sha,
                engine_version="16.0.0",
                canonical_config_json=cfg_json,
                created_by="oidc|alice",
                created_at=TS,
            )
        )
        # Same (org_id, project_id, config_sha256) with different revision_id conflicts
        with pytest.raises(WorkspaceConflictError):
            store.record_case_revision(
                CaseRevision(
                    revision_id="rev-2",
                    org_id="org-a",
                    project_id="proj-a",
                    config_sha256=cfg_sha,
                    engine_version="16.0.0",
                    canonical_config_json=cfg_json,
                    created_by="oidc|alice",
                    created_at=TS_LATER,
                )
            )


def test_case_revision_hold_and_digest_fail_closed() -> None:
    cfg_json, cfg_sha = canonical_config_digest({"turbine_count": 14})
    bad_sha = "0" * 64

    with pytest.raises(ValueError):
        canonical_config_digest({"x": float("nan")})
    with pytest.raises(TypeError):
        canonical_config_digest(["not-a-mapping"])  # type: ignore[arg-type]

    # Tampered SHA rejected
    with pytest.raises(ValidationError):
        CaseRevision(
            revision_id="r1",
            org_id="org-a",
            project_id="proj-a",
            config_sha256=bad_sha,
            engine_version="16.0.0",
            canonical_config_json=cfg_json,
            created_by="oidc|alice",
            created_at=TS,
        )

    # bankable=True and release_authorized=True rejected while HOLD_UNION active
    for bad_kwargs in (
        {"bankable": True},
        {"release_authorized": True},
        {"hold_union": ()},
        {"non_reliance_notice": "Bankable release approved."},
        {"non_reliance_notice": "No lender reliance (#1110, v15.6.1)."},
    ):
        with pytest.raises(ValidationError):
            CaseRevision(
                revision_id="r1",
                org_id="org-a",
                project_id="proj-a",
                config_sha256=cfg_sha,
                engine_version="16.0.0",
                canonical_config_json=cfg_json,
                created_by="oidc|alice",
                created_at=TS,
                **bad_kwargs,
            )


def test_hostile_model_inputs_rejected() -> None:
    art_sha = hashlib.sha256(b"x").hexdigest()

    with pytest.raises(ValidationError):
        Organization(
            org_id="o1",
            slug="Upper_Bad",
            name="Bad",
            created_at=TS,
            extra="forbidden",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        Organization(org_id="   ", slug="ok-slug", name="Ok", created_at=TS)
    with pytest.raises(ValidationError):
        Project(
            project_id="p1",
            org_id="o1",
            name="Proj",
            country_code="lka",
            technology="wind",
            created_by="u1",
            created_at=TS,
        )
    for bad_coord in ({"latitude": 91.0}, {"longitude": -181.0}, {"latitude": True}):
        with pytest.raises(ValidationError):
            Site(
                site_id="s1",
                org_id="o1",
                project_id="p1",
                name="S",
                latitude=bad_coord.get("latitude", 0.0),
                longitude=bad_coord.get("longitude", 0.0),
                created_at=TS,
            )
    for bad_name in ("../secret.csv", "dir/file.csv", r"dir\file.csv", "..", "a\x00b"):
        with pytest.raises(ValidationError):
            UploadedEvidenceArtifact(
                artifact_id="a1",
                org_id="o1",
                project_id="p1",
                artifact_kind="other",
                filename=bad_name,
                sha256=art_sha,
                size_bytes=10,
                media_type="text/plain",
                uploaded_by="u1",
                uploaded_at=TS,
            )
    with pytest.raises(ValidationError):
        UploadedEvidenceArtifact(
            artifact_id="a1",
            org_id="o1",
            project_id="p1",
            artifact_kind="other",
            filename="ok.csv",
            sha256=art_sha,
            size_bytes=0,
            media_type="text/csv",
            uploaded_by="u1",
            uploaded_at=TS,
        )
    with pytest.raises(ValidationError):
        UploadedEvidenceArtifact(
            artifact_id="a1",
            org_id="o1",
            project_id="p1",
            artifact_kind="other",
            filename="ok.csv",
            sha256=art_sha,
            size_bytes=True,
            media_type="text/csv",
            uploaded_by="u1",
            uploaded_at=TS,
        )
    with pytest.raises(ValidationError):
        UploadedEvidenceArtifact(
            artifact_id="a1",
            org_id="o1",
            project_id="p1",
            artifact_kind="other",
            filename="ok.csv",
            sha256=art_sha,
            size_bytes=10,
            media_type="text/csv",
            uploaded_by="u1",
            uploaded_at=TS,
            metadata_json="[1, 2]",
        )
    with pytest.raises(ValidationError):
        RevokedToken(
            jti="j1",
            subject="s1",
            revoked_at=TS,
            expires_at=float("inf"),
        )


def test_revoked_token_lifecycle() -> None:
    with SqliteWorkspaceStore(":memory:") as store:
        store.revoke_token(
            RevokedToken(
                jti="jti-expired",
                subject="oidc|alice",
                revoked_at=TS,
                expires_at=1000.0,
                reason="logout",
            )
        )
        store.revoke_token(
            RevokedToken(
                jti="jti-live",
                subject="oidc|alice",
                revoked_at=TS,
                expires_at=2000.0,
                reason=None,
            )
        )
        assert store.is_token_revoked("jti-expired")
        assert store.is_token_revoked("jti-live")
        assert not store.is_token_revoked("jti-unknown")

        purged = store.purge_expired_revocations(now_epoch=1500.0)
        assert purged == 1
        assert not store.is_token_revoked("jti-expired")
        assert store.is_token_revoked("jti-live")


def test_postgres_store_import_safety_and_dbapi_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Simulate absent psycopg even if installed in an environment
    real_import = builtins.__import__

    def _missing_psycopg(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "psycopg" or name.startswith("psycopg."):
            raise ImportError("No module named 'psycopg'")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "psycopg", raising=False)
    monkeypatch.setattr(builtins, "__import__", _missing_psycopg)
    with pytest.raises(ImportError, match="psycopg"):
        connect_postgres("postgresql://localhost/dutchbay")
    with pytest.raises(ImportError, match="psycopg"):
        PostgresWorkspaceStore("postgresql://localhost/dutchbay")
    with pytest.raises(ValueError, match="dsn"):
        PostgresWorkspaceStore()

    # Exercise PostgresWorkspaceStore SQL translation & transaction handling via mock DBAPI
    class _PgCompatCursor:
        def __init__(self, inner: sqlite3.Cursor) -> None:
            self._inner = inner

        def execute(self, sql: str, params: Any = ()) -> Any:
            assert "?" not in sql
            return self._inner.execute(sql.replace("%s", "?"), params)

        def fetchone(self) -> Any:
            return self._inner.fetchone()

        def fetchall(self) -> list[Any]:
            return self._inner.fetchall()

        @property
        def rowcount(self) -> int:
            return self._inner.rowcount

        def close(self) -> None:
            self._inner.close()

    class _PgCompatConnection:
        def __init__(self) -> None:
            self._db = sqlite3.connect(":memory:")
            self._db.execute("PRAGMA foreign_keys = ON")

        def cursor(self) -> _PgCompatCursor:
            return _PgCompatCursor(self._db.cursor())

        def commit(self) -> None:
            self._db.commit()

        def rollback(self) -> None:
            self._db.rollback()

        def close(self) -> None:
            self._db.close()

    with PostgresWorkspaceStore(connection_factory=_PgCompatConnection) as pg:
        assert isinstance(pg, WorkspaceStore)
        _seed_two_orgs(pg)
        cfg_json, cfg_sha = canonical_config_digest({"pg": True})
        rev = pg.record_case_revision(
            CaseRevision(
                revision_id="pg-rev-1",
                org_id="org-a",
                project_id="proj-a",
                config_sha256=cfg_sha,
                engine_version="16.0.0",
                canonical_config_json=cfg_json,
                created_by="oidc|alice",
                created_at=TS,
            )
        )
        assert pg.get_case_revision_by_sha256("org-a", "proj-a", cfg_sha) == rev
        with pytest.raises(WorkspaceConflictError):
            pg.create_organization(
                Organization(
                    org_id="org-dup", slug="alpha-energy", name="Dup", created_at=TS
                )
            )


def test_sqlite_thread_safety(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.sqlite3"
    with SqliteWorkspaceStore(db_path) as store:
        _seed_two_orgs(store)

        def _insert_revision(idx: int) -> str:
            cfg_json, cfg_sha = canonical_config_digest({"worker_idx": idx})
            rev = store.record_case_revision(
                CaseRevision(
                    revision_id=f"rev-{idx}",
                    org_id="org-a",
                    project_id="proj-a",
                    config_sha256=cfg_sha,
                    engine_version="16.0.0",
                    canonical_config_json=cfg_json,
                    created_by="oidc|alice",
                    created_at=TS,
                )
            )
            return rev.revision_id

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(_insert_revision, range(20)))
        assert len(ids) == 20
        assert len(store.list_case_revisions("org-a", "proj-a")) == 20
