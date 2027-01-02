"""Tests for JWT jti revocation, org-scoped RBAC, and /v1/workspaces API (#3049)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api.path_safety import scenario_file_names
from app.api import auth, jobs_router, workspaces_router
from app.api.auth import (
    AuthError,
    InMemoryRevocationStore,
    create_access_token,
    decode_token,
    decode_token_claims,
    hash_password,
)
from app.api.main import app
from app.jobs.store import InMemoryJobStore
from app.workspace.models import RevokedToken, WorkspaceRole
from app.workspace.store import SqliteWorkspaceStore

_SECRET = "workspace-api-test-signing-secret-0123456789abcdef"
client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean_auth_and_workspace_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS",
        ",".join(
            [
                f"alice:{hash_password('pw-a')}",
                f"bob:{hash_password('pw-b')}",
                f"carol:{hash_password('pw-c')}",
                f"dave:{hash_password('pw-d')}",
            ]
        ),
    )
    workspaces_router.reset_workspace_store()
    auth.reset_login_rate_limiter()
    yield
    workspaces_router.reset_workspace_store()
    auth.reset_login_rate_limiter()
    app.dependency_overrides.pop(jobs_router.get_store, None)


def _auth_header(subject: str, *, jti: str | None = None) -> dict[str, str]:
    tok = create_access_token(subject, secret=_SECRET, jti=jti)
    return {"Authorization": f"Bearer {tok}"}


def test_full_workspace_lifecycle_and_hold_invariants(tmp_path: Path) -> None:
    db_path = tmp_path / "ws.sqlite3"
    workspaces_router.configure_workspace_store(SqliteWorkspaceStore(db_path))

    alice_hdr = _auth_header("alice")
    org_resp = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "lanka-wind", "name": "Lanka Wind"},
        headers=alice_hdr,
    )
    assert org_resp.status_code == 201
    org_id = org_resp.json()["org_id"]

    orgs = client.get("/v1/workspaces/organizations", headers=alice_hdr)
    assert orgs.status_code == 200
    assert [o["org_id"] for o in orgs.json()] == [org_id]

    members = client.get(
        f"/v1/workspaces/organizations/{org_id}/members", headers=alice_hdr
    )
    assert members.status_code == 200
    assert members.json()[0]["role"] == WorkspaceRole.OWNER.value

    proj_resp = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects",
        json={"name": "Mannar 100MW", "country_code": "LK", "technology": "wind"},
        headers=alice_hdr,
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["project_id"]

    proj_list = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects", headers=alice_hdr
    )
    assert proj_list.status_code == 200
    assert [p["project_id"] for p in proj_list.json()] == [project_id]

    proj_get = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}",
        headers=alice_hdr,
    )
    assert proj_get.status_code == 200
    assert proj_get.json()["name"] == "Mannar 100MW"

    site_resp = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/sites",
        json={"name": "Kalpitiya North", "latitude": 8.98, "longitude": 79.91},
        headers=alice_hdr,
    )
    assert site_resp.status_code == 201
    site_id = site_resp.json()["site_id"]

    sites = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/sites",
        headers=alice_hdr,
    )
    assert sites.status_code == 200
    assert [s["site_id"] for s in sites.json()] == [site_id]

    # A saved scenario adds no file name to those that a web run may open (#3061).
    named_before = scenario_file_names.__wrapped__()
    rev_resp = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/revisions",
        json={
            "config": {
                "capacity_mw": 100,
                "turbine_count": 14,
                "summary_path": "docs/new/x.json",
            },
            "engine_version": "16.0.0",
            "site_id": site_id,
            "kpi_summary": {"min_dscr": 1.31},
        },
        headers=alice_hdr,
    )
    assert rev_resp.status_code == 201
    assert scenario_file_names.__wrapped__() == named_before
    rev = rev_resp.json()
    assert rev["bankable"] is False
    assert rev["release_authorized"] is False
    assert tuple(rev["hold_union"]) == HOLD_UNION
    assert rev["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert "F-5" not in rev["non_reliance_notice"]

    revs = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/revisions",
        headers=alice_hdr,
    )
    assert revs.status_code == 200
    assert len(revs.json()) == 1

    rev_get = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/revisions/{rev['revision_id']}",
        headers=alice_hdr,
    )
    assert rev_get.status_code == 200
    assert rev_get.json()["config_sha256"] == rev["config_sha256"]

    art_sha = hashlib.sha256(b"wind-mast-csv").hexdigest()
    art_resp = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/artifacts",
        json={
            "artifact_kind": "met_mast_csv",
            "filename": "mast_80m.csv",
            "sha256": art_sha,
            "size_bytes": 512,
            "media_type": "text/csv",
            "site_id": site_id,
            "metadata": {"height_m": 80},
        },
        headers=alice_hdr,
    )
    assert art_resp.status_code == 201
    assert art_resp.json()["sha256"] == art_sha

    arts = client.get(
        f"/v1/workspaces/organizations/{org_id}/projects/{project_id}/artifacts",
        headers=alice_hdr,
    )
    assert arts.status_code == 200
    assert len(arts.json()) == 1


def test_cross_tenant_isolation_and_rbac_matrix() -> None:
    alice_hdr = _auth_header("alice")
    bob_hdr = _auth_header("bob")
    carol_hdr = _auth_header("carol")
    dave_hdr = _auth_header("dave")

    org_id = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "alpha-org", "name": "Alpha Org"},
        headers=alice_hdr,
    ).json()["org_id"]
    proj_id = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects",
        json={"name": "Alpha Wind", "country_code": "LK", "technology": "wind"},
        headers=alice_hdr,
    ).json()["project_id"]

    # Non-member (bob) gets empty org list and 403 on all routes in alice's org
    assert client.get("/v1/workspaces/organizations", headers=bob_hdr).json() == []
    for method, path, body in (
        ("GET", f"/v1/workspaces/organizations/{org_id}/members", None),
        (
            "PUT",
            f"/v1/workspaces/organizations/{org_id}/members",
            {"subject": "bob", "role": "owner"},
        ),
        ("GET", f"/v1/workspaces/organizations/{org_id}/projects", None),
        ("GET", f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}", None),
        (
            "POST",
            f"/v1/workspaces/organizations/{org_id}/projects",
            {"name": "X", "country_code": "LK", "technology": "wind"},
        ),
        (
            "POST",
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/sites",
            {"name": "S", "latitude": 8.0, "longitude": 80.0},
        ),
        (
            "POST",
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions",
            {"config": {"x": 1}, "engine_version": "16.0.0"},
        ),
        (
            "POST",
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/artifacts",
            {
                "artifact_kind": "other",
                "filename": "a.csv",
                "sha256": "a" * 64,
                "size_bytes": 10,
                "media_type": "text/csv",
            },
        ),
    ):
        resp = client.request(method, path, json=body, headers=bob_hdr)
        assert resp.status_code == 403, f"{method} {path} -> {resp.status_code}"

    # Assign bob=viewer, carol=analyst, dave=admin
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "bob", "role": "viewer"},
            headers=alice_hdr,
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "carol", "role": "analyst"},
            headers=alice_hdr,
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "dave", "role": "admin"},
            headers=alice_hdr,
        ).status_code
        == 200
    )

    # Viewer can read (200) but cannot write (403)
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects", headers=bob_hdr
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_id}/projects",
            json={"name": "Denied", "country_code": "LK", "technology": "wind"},
            headers=bob_hdr,
        ).status_code
        == 403
    )

    # Analyst can create project/site/revision/artifact (201) but cannot manage members (403)
    carol_proj = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects",
        json={"name": "Carol Solar", "country_code": "IN", "technology": "solar"},
        headers=carol_hdr,
    )
    assert carol_proj.status_code == 201
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "bob", "role": "admin"},
            headers=carol_hdr,
        ).status_code
        == 403
    )

    # Admin can assign viewer/analyst/admin (200), but CANNOT escalate to owner or modify owner (403)
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "bob", "role": "analyst"},
            headers=dave_hdr,
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "dave", "role": "owner"},
            headers=dave_hdr,
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "alice", "role": "viewer"},
            headers=dave_hdr,
        ).status_code
        == 403
    )

    # Owner CAN promote another user to owner
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_id}/members",
            json={"subject": "dave", "role": "owner"},
            headers=alice_hdr,
        ).status_code
        == 200
    )


def test_conflicts_validation_and_not_found_mappings() -> None:
    alice_hdr = _auth_header("alice")
    org_id = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "dup-slug", "name": "Org One"},
        headers=alice_hdr,
    ).json()["org_id"]

    # Duplicate slug -> 409
    assert (
        client.post(
            "/v1/workspaces/organizations",
            json={"slug": "dup-slug", "name": "Org Two"},
            headers=alice_hdr,
        ).status_code
        == 409
    )

    proj_id = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects",
        json={"name": "P1", "country_code": "NP", "technology": "mini_hydro"},
        headers=alice_hdr,
    ).json()["project_id"]

    # Duplicate config_sha256 revision -> 409
    rev_payload = {"config": {"head_m": 45, "flow": 12}, "engine_version": "16.0.0"}
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions",
            json=rev_payload,
            headers=alice_hdr,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions",
            json=rev_payload,
            headers=alice_hdr,
        ).status_code
        == 409
    )

    # NaN in revision config -> 422
    nan_resp = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions",
        content=b'{"config":{"x":NaN},"engine_version":"16.0.0"}',
        headers={**alice_hdr, "Content-Type": "application/json"},
    )
    assert nan_resp.status_code == 422

    # Path traversal in artifact filename -> 422
    bad_art = client.post(
        f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/artifacts",
        json={
            "artifact_kind": "other",
            "filename": "../etc/passwd",
            "sha256": "b" * 64,
            "size_bytes": 128,
            "media_type": "text/plain",
        },
        headers=alice_hdr,
    )
    assert bad_art.status_code == 422

    # Missing project / revision / site -> 404
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects/nonexistent",
            headers=alice_hdr,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects/nonexistent/sites",
            headers=alice_hdr,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects/nonexistent/revisions",
            headers=alice_hdr,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects/nonexistent/artifacts",
            headers=alice_hdr,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_id}/projects/nonexistent/sites",
            json={"name": "S", "latitude": 8.0, "longitude": 80.0},
            headers=alice_hdr,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions/missing",
            headers=alice_hdr,
        ).status_code
        == 404
    )

    # Cross-tenant site attachment on revision -> 403
    bob_hdr = _auth_header("bob")
    org_b = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "org-b-iso", "name": "Org B"},
        headers=bob_hdr,
    ).json()["org_id"]
    proj_b = client.post(
        f"/v1/workspaces/organizations/{org_b}/projects",
        json={"name": "P2", "country_code": "LK", "technology": "wind"},
        headers=bob_hdr,
    ).json()["project_id"]
    site_b = client.post(
        f"/v1/workspaces/organizations/{org_b}/projects/{proj_b}/sites",
        json={"name": "Site B", "latitude": 7.0, "longitude": 80.0},
        headers=bob_hdr,
    ).json()["site_id"]
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_id}/projects/{proj_id}/revisions",
            json={
                "config": {"cross_site": 1},
                "engine_version": "16.0.0",
                "site_id": site_b,
            },
            headers=alice_hdr,
        ).status_code
        == 403
    )


def test_jwt_jti_revocation_across_workspaces_and_jobs_and_legacy_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.dependency_overrides[jobs_router.get_store] = lambda: InMemoryJobStore()

    tok1 = create_access_token("alice", secret=_SECRET)
    tok2 = create_access_token("alice", secret=_SECRET)
    claims1 = decode_token_claims(tok1, secret=_SECRET)
    claims2 = decode_token_claims(tok2, secret=_SECRET)
    assert isinstance(claims1["jti"], str) and claims1["jti"] != claims2["jti"]

    hdr1 = {"Authorization": f"Bearer {tok1}"}
    hdr2 = {"Authorization": f"Bearer {tok2}"}

    # Both tokens work before revocation
    assert client.get("/v1/workspaces/organizations", headers=hdr1).status_code == 200
    assert client.get("/v1/jobs/nonexistent-job", headers=hdr1).status_code == 404

    # Revoke tok1
    rev_resp = client.post(
        "/v1/auth/revoke",
        json={"reason": "user logout"},
        headers=hdr1,
    )
    assert rev_resp.status_code == 200
    assert rev_resp.json()["revoked"] is True
    assert rev_resp.json()["jti"] == claims1["jti"]

    # tok1 is now rejected 401 on BOTH /v1/workspaces/* and /v1/jobs/*
    ws_after = client.get("/v1/workspaces/organizations", headers=hdr1)
    assert ws_after.status_code == 401
    assert ws_after.headers["www-authenticate"] == "Bearer"

    jobs_after = client.get("/v1/jobs/nonexistent-job", headers=hdr1)
    assert jobs_after.status_code == 401
    assert jobs_after.headers["www-authenticate"] == "Bearer"

    # tok2 for the same subject stays valid
    assert client.get("/v1/workspaces/organizations", headers=hdr2).status_code == 200

    # Unauthenticated / malformed token on revoke -> 401
    assert client.post("/v1/auth/revoke").status_code == 401
    assert (
        client.post(
            "/v1/auth/revoke", headers={"Authorization": "Bearer bad.token.here"}
        ).status_code
        == 401
    )

    # Legacy token without jti stays accepted on normal routes, returns 400 on revoke
    legacy_tok = create_access_token("alice", secret=_SECRET, jti="")
    legacy_claims = decode_token_claims(legacy_tok, secret=_SECRET)
    assert "jti" not in legacy_claims
    legacy_hdr = {"Authorization": f"Bearer {legacy_tok}"}
    assert (
        client.get("/v1/workspaces/organizations", headers=legacy_hdr).status_code
        == 200
    )
    assert client.post("/v1/auth/revoke", headers=legacy_hdr).status_code == 400

    # Env-configured SQLite DB path loads cleanly
    monkeypatch.setenv("DUTCHBAY_WORKSPACE_DB_PATH", "")
    assert decode_token(tok2, secret=_SECRET) == "alice"
    with pytest.raises(AuthError, match="revoked"):
        decode_token(tok1, secret=_SECRET)


def test_in_memory_revocation_store_bound_and_expiry() -> None:
    now = [1000.0]
    store = InMemoryRevocationStore(max_entries=2, clock=lambda: now[0])
    store.revoke_token(
        RevokedToken(
            jti="j1", subject="a", revoked_at="2026-12-29T00:00:00Z", expires_at=1100.0
        )
    )
    store.revoke_token(
        RevokedToken(
            jti="j2", subject="a", revoked_at="2026-12-29T00:00:00Z", expires_at=1200.0
        )
    )
    third = RevokedToken(
        jti="j3", subject="a", revoked_at="2026-12-29T00:00:00Z", expires_at=1300.0
    )
    # A full store never forgets a sign-out that still matters: it refuses the new one.
    with pytest.raises(RuntimeError, match="full"):
        store.revoke_token(third)
    assert store.is_token_revoked("j1")
    now[0] = 1150.0  # j1 has expired, so its place is free
    store.revoke_token(third)
    assert not store.is_token_revoked("j1")
    assert store.is_token_revoked("j2")
    assert store.is_token_revoked("j3")

    # Advance clock past j2 expiry
    now[0] = 1250.0
    assert store.purge_expired_revocations() == 1
    assert not store.is_token_revoked("j2")
    assert store.is_token_revoked("j3")
