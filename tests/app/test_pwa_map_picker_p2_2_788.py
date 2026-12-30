"""Phase 2 P2-2 tests: interactive map picker, GPS pin, BYO QC & 1-tap scenario creation (#788).

Covers:
1. Self-hosted ``GET /screening`` PWA UI (interactive SVG map picker, South Asia + Southeast Asia
   + Global-1a regional pins, browser GPS geolocation button & fallback banner, 1-tap open-data
   screening trigger, 1-tap local CSV file-picker/dropzone & sample template trigger, zero external
   CDNs, zero retired ``F-5`` wording, zero Solargis/GRDC references, active ``HOLD_UNION`` and
   ``F5_NON_RELIANCE_NOTICE`` disclosures).
2. ``POST /screening/create-scenario`` happy path across both URL-encoded HTMX forms and strict
   JSON payloads: persists immutable ``Organization``, ``Project``, ``Site``, and ``CaseRevision``
   in ``WorkspaceStore`` stamped ``SCREENING_ONLY`` / ``bankable=False`` /
   ``release_authorized=False``, returns direct ``/wizard`` prefill URL, and opens cleanly in
   ``GET /wizard``.
3. ``TEST-01`` driver responsiveness (distinct coordinates, jurisdictions, technologies, and
   capacities produce distinct persisted ``Site`` records and ``config_sha256`` digests) and
   idempotent replay on identical `(org_id, project_id, config_sha256)`.
4. Hostile & security boundary probes: unauthenticated ``401`` (with ``HX-Redirect: /login``),
   cross-origin CSRF ``403``, cross-tenant workspace IDOR ``403`` (non-member and ``VIEWER``-only
   role), missing project ``404``, ``NaN``/``Inf``/``bool`` rejection, out-of-range coordinates
   and capacities, ``extra="forbid"`` unknown keys, XSS escaping & control-character/newline/C1
   NEL ``\\x85`` rejection, prohibited ``solargis``/``grdc``/hold-withdrawal token rejection,
   invalid ``Content-Length`` / UTF-8 ``400``, oversized ``> 1 MiB`` payload ``413``, and
   ``/sw.js`` ``NEVER_CACHE_PREFIXES`` enforcement for ``/screening/create-scenario`` and
   ``/static/sw.js``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterator

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION  # noqa: E402
from app.api import auth, workspaces_router  # noqa: E402
from app.api.auth import create_access_token, hash_password  # noqa: E402
from app.api.main import app  # noqa: E402
from app.web.auth_cookie import COOKIE_NAME  # noqa: E402
from app.workspace.models import (  # noqa: E402
    Organization,
    WorkspaceMembership,
    WorkspaceRole,
    WorkspaceUser,
)
from app.workspace.store import SqliteWorkspaceStore  # noqa: E402

_SECRET = "pwa-p2-2-map-picker-test-secret-0123456789abcdef"
_ALICE = "alice_screener"
_ALICE_PW = "pw-alice-788"
_BOB = "bob_tenant"
_BOB_PW = "pw-bob-788"
_VIEWER = "carol_viewer"
_VIEWER_PW = "pw-carol-788"


@pytest.fixture()
def workspace_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SqliteWorkspaceStore]:
    """Configure isolated auth users and a fresh SQLite WorkspaceStore per test."""
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS",
        ",".join(
            [
                f"{_ALICE}:{hash_password(_ALICE_PW)}",
                f"{_BOB}:{hash_password(_BOB_PW)}",
                f"{_VIEWER}:{hash_password(_VIEWER_PW)}",
            ]
        ),
    )
    auth.reset_login_rate_limiter()
    workspaces_router.reset_workspace_store()
    store = SqliteWorkspaceStore(tmp_path / "p2_2_workspace.sqlite3")
    workspaces_router.configure_workspace_store(store)
    yield store
    workspaces_router.reset_workspace_store()
    auth.reset_login_rate_limiter()


def _authed_client(subject: str = _ALICE) -> TestClient:
    """Return a TestClient pre-seeded with a valid ``dutchbay_session`` cookie."""
    token = create_access_token(subject, secret=_SECRET)
    tc = TestClient(app)
    tc.cookies.set(COOKIE_NAME, token)
    return tc


def test_screening_pwa_ui_renders_self_hosted_map_gps_presets_and_byo_qc_controls(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)
    resp = tc.get("/screening")
    assert resp.status_code == 200
    html = resp.text

    # Zero external CDN scripts, stylesheets, or map tile URLs.
    assert not re.search(r"https?://", html, flags=re.IGNORECASE)

    # Interactive map, GPS geolocation button, and 1-tap open-data screening button.
    assert 'id="screening-map"' in html
    assert 'id="site-pin"' in html
    assert 'id="use-gps-btn"' in html
    assert "Use My GPS Location" in html
    assert "navigator.geolocation" in html
    assert 'id="gps-status-banner"' in html
    assert 'id="one-tap-screen-btn"' in html
    assert "Run Open-Data Screening" in html

    # South Asia + Southeast Asia / Global-1a presets.
    for expected_preset in (
        "Sri Lanka (LK)",
        "India (IN)",
        "Bangladesh (BD)",
        "Nepal (NP)",
        "Pakistan (PK)",
        "Bhutan (BT)",
        "Maldives (MV)",
        "Vietnam (VN)",
        "Indonesia (ID)",
        "Philippines (PH)",
        "Global Custom (GLOBAL)",
    ):
        assert expected_preset in html

    # 1-tap BYO measurement QA/QC dropzone, local CSV file input, and sample loader.
    assert 'id="qc-dropzone"' in html
    assert 'id="qc-file-picker"' in html
    assert 'id="load-sample-qc-btn"' in html
    assert "Load Sample Measurement CSV" in html

    # 1-tap create workspace scenario form.
    assert 'id="create-scenario-form"' in html
    assert 'hx-post="/screening/create-scenario"' in html
    assert "Create Workspace Scenario from Pin" in html

    # Governance & clean-room invariants: active HOLDs, SCREENING_ONLY, zero retired F-5.
    assert "SCREENING_ONLY" in html
    assert "Screening Only" in html
    for hold_id in HOLD_UNION:
        assert hold_id in html
    assert "F-5" not in html
    lowered = html.casefold()
    assert "solargis" not in lowered
    assert "grdc" not in lowered or "zero grdc" in lowered


def test_sw_js_never_caches_create_scenario_or_service_worker_itself(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    del workspace_store
    tc = TestClient(app)
    resp = tc.get("/sw.js")
    assert resp.status_code == 200
    body = resp.text
    for required_never_cache in (
        '"/screening/create-scenario"',
        '"/sw.js"',
        '"/static/sw.js"',
        '"/screening/badges"',
        '"/screening/qc"',
        '"/v1/"',
    ):
        assert required_never_cache in body
    assert 'pathname === "/static/sw.js"' in body


def test_create_scenario_from_pin_form_persists_workspace_draft_and_prefills_wizard(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    tc = _authed_client(_ALICE)
    resp = tc.post(
        "/screening/create-scenario",
        data={
            "latitude_deg": "11.56",
            "longitude_deg": "108.99",
            "jurisdiction": "VN",
            "technology": "solar",
            "capacity_mw": "75.5",
            "scenario_name": "Ninh Thuan Coastal PV Draft",
            "screening_summary": "ERA5 and PVGIS open-data screening check",
        },
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 201
    html = resp.text
    assert 'data-testid="screening-scenario-created"' in html
    assert "Ninh Thuan Coastal PV Draft" in html
    assert "SCREENING_ONLY" in html
    assert "11.5600" in html
    assert "108.9900" in html
    assert "75.50 MW" in html
    for hold_id in HOLD_UNION:
        assert hold_id in html
    assert "F-5" not in html

    # Verify persistence in WorkspaceStore.
    orgs = workspace_store.list_organizations_for_subject(_ALICE)
    assert len(orgs) == 1
    org = orgs[0]
    projects = workspace_store.list_projects(org.org_id)
    assert len(projects) == 1
    proj = projects[0]
    assert proj.country_code == "VN"
    assert proj.technology == "solar"
    assert proj.name == "Ninh Thuan Coastal PV Draft"

    sites = workspace_store.list_sites(org.org_id, proj.project_id)
    assert len(sites) == 1
    assert sites[0].latitude == pytest.approx(11.56)
    assert sites[0].longitude == pytest.approx(108.99)

    revisions = workspace_store.list_case_revisions(org.org_id, proj.project_id)
    assert len(revisions) == 1
    rev = revisions[0]
    assert rev.bankable is False
    assert rev.release_authorized is False
    assert rev.hold_union == HOLD_UNION
    assert rev.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    cfg = json.loads(rev.canonical_config_json)
    assert cfg["screening_tier"] == "SCREENING_ONLY"
    assert cfg["bankable"] is False
    assert cfg["release_authorized"] is False
    assert cfg["jurisdiction"] == "VN"
    assert cfg["capacity_mw"] == pytest.approx(75.5)
    assert cfg["coordinates"] == {"latitude_deg": 11.56, "longitude_deg": 108.99}

    # Follow the generated /wizard link and confirm prefill renders cleanly (200 OK).
    match = re.search(r'href="(/wizard\?[^"]+)"', html)
    assert match is not None
    wizard_url = match.group(1).replace("&amp;", "&")
    wiz_resp = tc.get(wizard_url)
    assert wiz_resp.status_code == 200
    assert "Ninh Thuan Coastal PV Draft" in wiz_resp.text
    assert 'value="75.5"' in wiz_resp.text


def test_create_scenario_json_contract_driver_responsiveness_and_idempotent_replay(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    tc = _authed_client(_ALICE)

    first = tc.post(
        "/screening/create-scenario",
        json={
            "latitude_deg": 23.02,
            "longitude_deg": 72.57,
            "jurisdiction": "IN",
            "technology": "wind",
            "capacity_mw": 100.0,
            "scenario_name": "Gujarat Wind Pin A",
        },
    )
    assert first.status_code == 201
    body_a = first.json()
    assert body_a["bankable"] is False
    assert body_a["release_authorized"] is False
    assert body_a["screening_tier"] == "SCREENING_ONLY"
    assert tuple(body_a["hold_union"]) == HOLD_UNION
    assert "jurisdiction=IN" in body_a["wizard_url"]
    assert "technology=wind" in body_a["wizard_url"]

    # Idempotent replay on the exact same org_id + project_id + payload returns same revision.
    replay = tc.post(
        "/screening/create-scenario",
        json={
            "org_id": body_a["org_id"],
            "project_id": body_a["project_id"],
            "latitude_deg": 23.02,
            "longitude_deg": 72.57,
            "jurisdiction": "IN",
            "technology": "wind",
            "capacity_mw": 100.0,
            "scenario_name": "Gujarat Wind Pin A",
        },
    )
    assert replay.status_code == 201
    body_replay = replay.json()
    assert body_replay["revision_id"] == body_a["revision_id"]
    assert body_replay["config_sha256"] == body_a["config_sha256"]
    assert body_replay["site_id"] == body_a["site_id"]

    # Driver responsiveness: changing coordinates or capacity produces distinct site & SHA-256.
    second = tc.post(
        "/screening/create-scenario",
        json={
            "org_id": body_a["org_id"],
            "project_id": body_a["project_id"],
            "latitude_deg": 24.50,
            "longitude_deg": 73.10,
            "jurisdiction": "GLOBAL",
            "technology": "hybrid",
            "capacity_mw": 150.0,
            "scenario_name": "Global Hybrid Pin B",
        },
    )
    assert second.status_code == 201
    body_b = second.json()
    assert body_b["revision_id"] != body_a["revision_id"]
    assert body_b["config_sha256"] != body_a["config_sha256"]
    assert body_b["site_id"] != body_a["site_id"]
    assert "jurisdiction=" not in body_b["wizard_url"]

    revisions = workspace_store.list_case_revisions(
        body_a["org_id"], body_a["project_id"]
    )
    assert len(revisions) == 2


def test_create_scenario_escapes_html_special_chars_in_fragment(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)
    resp = tc.post(
        "/screening/create-scenario",
        data={
            "latitude_deg": "27.72",
            "longitude_deg": "85.32",
            "jurisdiction": "NP",
            "technology": "mini_hydro",
            "capacity_mw": "18.0",
            "scenario_name": "<script>alert('xss')</script> Basin Pin",
        },
    )
    assert resp.status_code == 201
    assert "<script>alert" not in resp.text
    assert "&lt;script&gt;alert" in resp.text


def test_create_scenario_security_auth_csrf_and_cross_tenant_idor_guards(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    # 1. Unauthenticated caller -> 401 fail-closed (both plain POST and HTMX POST).
    anon = TestClient(app)
    unauth_json = anon.post(
        "/screening/create-scenario",
        json={
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "Anon Attempt",
        },
    )
    assert unauth_json.status_code == 401
    assert unauth_json.headers.get("hx-redirect") == "/login"

    unauth_form = anon.post(
        "/screening/create-scenario",
        data={
            "latitude_deg": "8.16",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Anon Form Attempt",
        },
    )
    assert unauth_form.status_code == 401

    # 2. Cross-origin CSRF attempt -> 403 Forbidden.
    alice_tc = _authed_client(_ALICE)
    csrf_resp = alice_tc.post(
        "/screening/create-scenario",
        json={
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "CSRF Attempt",
        },
        headers={"Origin": "https://evil.attacker.example"},
    )
    assert csrf_resp.status_code == 403

    # 3. Cross-tenant workspace IDOR: Bob owns an org; Alice (non-member) & Carol (VIEWER) -> 403.
    now = "2026-12-30T05:00:00+00:00"
    bob_org = workspace_store.create_organization(
        Organization(
            org_id="org-bob-private",
            slug="bob-private",
            name="Bob Private Org",
            created_at=now,
        )
    )
    bob_user = workspace_store.upsert_user(
        WorkspaceUser(
            user_id="usr-bob",
            subject=_BOB,
            display_name="Bob",
            created_at=now,
        )
    )
    workspace_store.set_membership(
        WorkspaceMembership(
            org_id=bob_org.org_id,
            user_id=bob_user.user_id,
            role=WorkspaceRole.OWNER,
            created_at=now,
        )
    )
    viewer_user = workspace_store.upsert_user(
        WorkspaceUser(
            user_id="usr-carol",
            subject=_VIEWER,
            display_name="Carol Viewer",
            created_at=now,
        )
    )
    workspace_store.set_membership(
        WorkspaceMembership(
            org_id=bob_org.org_id,
            user_id=viewer_user.user_id,
            role=WorkspaceRole.VIEWER,
            created_at=now,
        )
    )

    idor_alice = alice_tc.post(
        "/screening/create-scenario",
        json={
            "org_id": bob_org.org_id,
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "Cross Tenant Injection",
        },
    )
    assert idor_alice.status_code == 403

    viewer_tc = _authed_client(_VIEWER)
    viewer_denied = viewer_tc.post(
        "/screening/create-scenario",
        json={
            "org_id": bob_org.org_id,
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "Viewer Write Attempt",
        },
    )
    assert viewer_denied.status_code == 403

    # Form-mode IDOR also fails closed with 403 error fragment (never 500).
    viewer_form_denied = viewer_tc.post(
        "/screening/create-scenario",
        data={
            "org_id": bob_org.org_id,
            "latitude_deg": "8.16",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Viewer Form Write Attempt",
        },
    )
    assert viewer_form_denied.status_code == 403

    # 4. Authorized org owner targeting a nonexistent project_id -> 404 Not Found.
    bob_tc = _authed_client(_BOB)
    missing_proj = bob_tc.post(
        "/screening/create-scenario",
        json={
            "org_id": bob_org.org_id,
            "project_id": "prj-does-not-exist",
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "Missing Project Check",
        },
    )
    assert missing_proj.status_code == 404


@pytest.mark.parametrize(
    ("bad_payload", "description"),
    [
        (
            {
                "latitude_deg": True,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Bool Lat",
            },
            "bool_latitude",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": False,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Bool Lon",
            },
            "bool_longitude",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": True,
                "scenario_name": "Bool Capacity",
            },
            "bool_capacity",
        ),
        (
            {
                "latitude_deg": 90.001,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Lat > 90",
            },
            "lat_above_90",
        ),
        (
            {
                "latitude_deg": -90.5,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Lat < -90",
            },
            "lat_below_minus_90",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 180.01,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Lon > 180",
            },
            "lon_above_180",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": -181.0,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Lon < -180",
            },
            "lon_below_minus_180",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 0.0,
                "scenario_name": "Zero Capacity",
            },
            "zero_capacity",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 10000.01,
                "scenario_name": "Excessive Capacity",
            },
            "capacity_above_10000",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Unknown Extra Key",
                "unexpected_field": "forbid-me",
            },
            "extra_forbid_json",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "US",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Disallowed Jurisdiction",
            },
            "invalid_jurisdiction",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "nuclear",
                "capacity_mw": 50.0,
                "scenario_name": "Disallowed Tech",
            },
            "invalid_technology",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Line1\nLine2",
            },
            "newline_in_name",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Trailing C1 NEL\x85",
            },
            "c1_nel_in_name",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "ASCII DEL\x7fName",
            },
            "ascii_del_in_name",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "solar",
                "capacity_mw": 50.0,
                "scenario_name": "Solargis Imported Series",
            },
            "prohibited_solargis_in_name",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "mini_hydro",
                "capacity_mw": 25.0,
                "scenario_name": "Clean Basin Pin",
                "screening_summary": "Calibrated against GRDC station archive",
            },
            "prohibited_grdc_in_summary",
        ),
        (
            {
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Fully bankable lender-grade release",
            },
            "hold_withdrawal_claim_in_name",
        ),
        (
            {
                "project_id": "prj-orphan",
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Project Without Org",
            },
            "project_id_without_org_id",
        ),
        (
            {
                "org_id": "org/../traversal",
                "latitude_deg": 8.16,
                "longitude_deg": 79.82,
                "jurisdiction": "LK",
                "technology": "wind",
                "capacity_mw": 50.0,
                "scenario_name": "Traversal Org ID",
            },
            "invalid_org_id_format",
        ),
    ],
)
def test_create_scenario_rejects_hostile_json_payloads_with_422(
    workspace_store: SqliteWorkspaceStore,
    bad_payload: dict[str, object],
    description: str,
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)
    resp = tc.post("/screening/create-scenario", json=bad_payload)
    assert (
        resp.status_code == 422
    ), f"Expected 422 for {description}, got {resp.status_code}"


@pytest.mark.parametrize(
    "raw_json",
    [
        '{"latitude_deg": NaN, "longitude_deg": 79.82, "jurisdiction": "LK", "technology": "wind", "capacity_mw": 50.0, "scenario_name": "NaN Pin"}',
        '{"latitude_deg": 8.16, "longitude_deg": Infinity, "jurisdiction": "LK", "technology": "wind", "capacity_mw": 50.0, "scenario_name": "Inf Pin"}',
        '{"latitude_deg": 8.16, "longitude_deg": 79.82, "jurisdiction": "LK", "technology": "wind", "capacity_mw": -Infinity, "scenario_name": "NegInf Pin"}',
        '["not", "an", "object"]',
        '{"broken_json": ',
    ],
)
def test_create_scenario_rejects_non_finite_and_malformed_raw_json_with_422(
    workspace_store: SqliteWorkspaceStore,
    raw_json: str,
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)
    resp = tc.post(
        "/screening/create-scenario",
        content=raw_json.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "bad_form",
    [
        {
            "latitude_deg": "NaN",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Form NaN",
        },
        {
            "latitude_deg": "true",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Form Bool",
        },
        {
            "latitude_deg": "1e309",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Form Overflow Inf",
        },
        {
            "latitude_deg": "8.16",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Form Unknown Key",
            "rogue_extra": "boom",
        },
        {
            "latitude_deg": "8.16",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "   ",
        },
    ],
)
def test_create_scenario_rejects_hostile_urlencoded_forms_with_422_error_fragment(
    workspace_store: SqliteWorkspaceStore,
    bad_form: dict[str, str],
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)
    resp = tc.post("/screening/create-scenario", data=bad_form)
    assert resp.status_code == 422
    assert "results-panel--error" in resp.text


def test_create_scenario_enforces_payload_size_cap_413_and_utf8_400(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    del workspace_store
    tc = _authed_client(_ALICE)

    oversized = b"scenario_name=" + (b"A" * (1024 * 1024 + 32))
    resp_413 = tc.post(
        "/screening/create-scenario",
        content=oversized,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp_413.status_code == 413

    oversized_json = b'{"scenario_name":"' + (b"A" * (1024 * 1024 + 32)) + b'"}'
    resp_413_json = tc.post(
        "/screening/create-scenario",
        content=oversized_json,
        headers={"Content-Type": "application/json"},
    )
    assert resp_413_json.status_code == 413

    bad_utf8 = tc.post(
        "/screening/create-scenario",
        content=b"\xff\xfe\xfd",
        headers={"Content-Type": "application/json"},
    )
    assert bad_utf8.status_code == 400

    bad_utf8_form = tc.post(
        "/screening/create-scenario",
        content=b"\xff\xfe\xfd",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert bad_utf8_form.status_code == 400
    assert "results-panel--error" in bad_utf8_form.text


def test_create_scenario_reuses_existing_personal_org_and_handles_slug_collision(
    workspace_store: SqliteWorkspaceStore,
) -> None:
    tc = _authed_client(_ALICE)

    # First call provisions Alice's personal workspace org.
    r1 = tc.post(
        "/screening/create-scenario",
        json={
            "latitude_deg": 8.16,
            "longitude_deg": 79.82,
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": 50.0,
            "scenario_name": "First Personal Pin",
        },
    )
    assert r1.status_code == 201
    org_id_1 = r1.json()["org_id"]

    # Second call without org_id reuses Alice's existing personal org cleanly.
    r2 = tc.post(
        "/screening/create-scenario",
        json={
            "latitude_deg": -6.97,
            "longitude_deg": 110.42,
            "jurisdiction": "ID",
            "technology": "solar",
            "capacity_mw": 40.0,
            "scenario_name": "Second Personal Pin",
        },
    )
    assert r2.status_code == 201
    assert r2.json()["org_id"] == org_id_1

    # Pre-occupy Bob's deterministic personal-<sha256[:12]> slug under another owner
    # and verify Bob still gets a clean non-colliding personal workspace provisioned!
    import hashlib

    bob_prefix = hashlib.sha256(_BOB.encode("utf-8")).hexdigest()[:12]
    workspace_store.create_organization(
        Organization(
            org_id="org-preoccupied-slug",
            slug=f"personal-{bob_prefix}",
            name="Preoccupied Slug Org",
            created_at="2026-12-30T05:00:00+00:00",
        )
    )
    bob_tc = _authed_client(_BOB)
    r_bob = bob_tc.post(
        "/screening/create-scenario",
        data={
            "latitude_deg": "18.51",
            "longitude_deg": "120.75",
            "jurisdiction": "PH",
            "technology": "wind",
            "capacity_mw": "60.0",
            "scenario_name": "Bob Fallback Slug Pin",
            "screening_summary": "",
        },
    )
    assert r_bob.status_code == 201
    bob_orgs = workspace_store.list_organizations_for_subject(_BOB)
    assert len(bob_orgs) == 1
    assert bob_orgs[0].org_id != "org-preoccupied-slug"

    # Control char in form numeric field fails closed 422.
    bad_ctrl_num = bob_tc.post(
        "/screening/create-scenario",
        data={
            "latitude_deg": "8.16\x00",
            "longitude_deg": "79.82",
            "jurisdiction": "LK",
            "technology": "wind",
            "capacity_mw": "50.0",
            "scenario_name": "Ctrl In Number",
        },
    )
    assert bad_ctrl_num.status_code == 422

    # Invalid wizard capacity_mw query param is safely ignored (200 OK).
    wiz_bad_cap = bob_tc.get(
        "/wizard?technology=wind&jurisdiction=LK&capacity_mw=not-a-float"
    )
    assert wiz_bad_cap.status_code == 200
