"""Tests for V17-E4a commercial org quotas, pack credits, API keys, webhooks & batch exports (#3058)."""

from __future__ import annotations

import concurrent.futures
import hashlib
import sqlite3
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml
from fastapi.testclient import TestClient

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.api import auth, commercial_router, workspaces_router
from app.api.auth import create_access_token, hash_password
from app.api.main import app
from app.workspace.billing import (
    BatchExportManifest,
    InsufficientCreditsError,
    PlanTier,
    PostgresBillingStore,
    QuotaExceededError,
    SqliteBillingStore,
    _decrypt_webhook_secret,
    _encrypt_webhook_secret,
    attach_billing_store,
    load_commercial_plans_catalog,
    read_engine_version,
    sign_webhook_payload,
    validate_ssrf_safe_webhook_url,
    verify_webhook_signature,
)
from app.workspace.models import Organization, WorkspaceRole
from app.workspace.postgres_store import PostgresWorkspaceStore
from app.workspace.store import SqliteWorkspaceStore

_SECRET = "commercial-billing-test-signing-secret-0123456789abcdef"
client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean_commercial_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.delenv("DUTCHBAY_WORKSPACE_DB_PATH", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv(
        "DUTCHBAY_WEBHOOK_MASTER_KEY",
        "webhook-at-rest-master-key-0123456789abcdef",
    )
    monkeypatch.setenv(
        "DUTCHBAY_API_USERS",
        ",".join(
            [
                f"owner_u:{hash_password('pw-1')}",
                f"admin_u:{hash_password('pw-2')}",
                f"analyst_u:{hash_password('pw-3')}",
                f"viewer_u:{hash_password('pw-4')}",
                f"outsider_u:{hash_password('pw-5')}",
            ]
        ),
    )
    commercial_router.reset_billing_store()
    workspaces_router.reset_workspace_store()
    auth.reset_login_rate_limiter()
    yield
    commercial_router.reset_billing_store()
    workspaces_router.reset_workspace_store()
    auth.reset_login_rate_limiter()


def _hdr(subject: str, *, jti: str | None = None) -> dict[str, str]:
    tok = create_access_token(subject, secret=_SECRET, jti=jti)
    return {"Authorization": f"Bearer {tok}"}


def _seed_org_and_roles(db_path: Path) -> tuple[str, str, str, str]:
    """Create org_a (with owner/admin/analyst/viewer + 2 case revisions) and org_b (outsider)."""
    workspaces_router.configure_workspace_store(SqliteWorkspaceStore(db_path))

    r_org_a = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "mannar-ipp", "name": "Mannar IPP"},
        headers=_hdr("owner_u"),
    )
    assert r_org_a.status_code == 201
    org_a = r_org_a.json()["org_id"]

    for subj, role in (
        ("admin_u", WorkspaceRole.ADMIN.value),
        ("analyst_u", WorkspaceRole.ANALYST.value),
        ("viewer_u", WorkspaceRole.VIEWER.value),
    ):
        r_m = client.put(
            f"/v1/workspaces/organizations/{org_a}/members",
            json={"subject": subj, "role": role},
            headers=_hdr("owner_u"),
        )
        assert r_m.status_code == 200

    r_proj = client.post(
        f"/v1/workspaces/organizations/{org_a}/projects",
        json={"name": "Mannar Hybrid", "country_code": "LK", "technology": "hybrid"},
        headers=_hdr("analyst_u"),
    )
    assert r_proj.status_code == 201
    proj_a = r_proj.json()["project_id"]

    rev_ids: list[str] = []
    for cap_mw in (50, 100):
        r_rev = client.post(
            f"/v1/workspaces/organizations/{org_a}/projects/{proj_a}/revisions",
            json={
                "config": {"capacity_mw": cap_mw, "country": "LK"},
                "engine_version": read_engine_version(),
            },
            headers=_hdr("analyst_u"),
        )
        assert r_rev.status_code == 201
        rev_ids.append(r_rev.json()["revision_id"])

    r_org_b = client.post(
        "/v1/workspaces/organizations",
        json={"slug": "other-tenant", "name": "Other Tenant"},
        headers=_hdr("outsider_u"),
    )
    assert r_org_b.status_code == 201
    org_b = r_org_b.json()["org_id"]

    return org_a, rev_ids[0], rev_ids[1], org_b


# --------------------------------------------------------------------------- #
# 1. Config-First Plan Catalog & Fail-Closed Validation
# --------------------------------------------------------------------------- #


def test_commercial_plans_catalog_loads_and_rejects_malformed_configs(
    tmp_path: Path,
) -> None:
    catalog = load_commercial_plans_catalog()
    assert set(catalog.tiers) == {
        PlanTier.SCREENING_FREE,
        PlanTier.ENTERPRISE,
        PlanTier.INSTITUTIONAL,
    }
    free_spec = catalog.tier_spec("screening_free")
    ent_spec = catalog.tier_spec(PlanTier.ENTERPRISE)
    inst_spec = catalog.tier_spec("institutional")
    assert free_spec.monthly_pack_credit_quota < ent_spec.monthly_pack_credit_quota
    assert ent_spec.monthly_pack_credit_quota < inst_spec.monthly_pack_credit_quota
    assert free_spec.default_credit_grant >= 1

    with pytest.raises(ValueError, match="Unknown plan tier"):
        catalog.tier_spec("gold_plus")

    bad_schema = tmp_path / "bad_schema.yaml"
    bad_schema.write_text("schema: wrong.v1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="schema must equal"):
        load_commercial_plans_catalog(bad_schema)

    missing_sections = tmp_path / "missing_sections.yaml"
    missing_sections.write_text(
        "schema: dutchbay.commercial_plans.v1\napi_keys: {}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="must declare mappings"):
        load_commercial_plans_catalog(missing_sections)

    raw_ok = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2] / "conf" / "commercial_plans.yaml"
        ).read_text(encoding="utf-8")
    )
    odd_prefix = dict(raw_ok)
    odd_prefix["api_keys"] = {**raw_ok["api_keys"], "prefix_hex_chars": 7}
    odd_path = tmp_path / "odd_prefix.yaml"
    odd_path.write_text(yaml.safe_dump(odd_prefix), encoding="utf-8")
    with pytest.raises(ValueError, match="even integer"):
        load_commercial_plans_catalog(odd_path)

    bool_quota = dict(raw_ok)
    bool_quota["tiers"] = {
        **raw_ok["tiers"],
        "screening_free": {
            **raw_ok["tiers"]["screening_free"],
            "monthly_pack_credit_quota": True,
        },
    }
    bool_path = tmp_path / "bool_quota.yaml"
    bool_path.write_text(yaml.safe_dump(bool_quota), encoding="utf-8")
    with pytest.raises(ValueError, match="strict integer"):
        load_commercial_plans_catalog(bool_path)


# --------------------------------------------------------------------------- #
# 2. Pack-Credit Metering: Overdraft (402), Monthly Quota (429), Idempotency & Concurrency
# --------------------------------------------------------------------------- #


def test_pack_credit_overdraft_402_monthly_quota_429_and_idempotency(
    tmp_path: Path,
) -> None:
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "billing.sqlite3")

    # GET summary is read-only: starts on screening_free with 0 credits.
    r_sum0 = client.get(
        f"/v1/workspaces/organizations/{org_a}/billing/summary",
        headers=_hdr("viewer_u"),
    )
    assert r_sum0.status_code == 200
    assert r_sum0.json()["tier"] == "screening_free"
    assert r_sum0.json()["credit_balance"] == 0

    # Debit on 0 balance -> HTTP 402 Payment Required.
    r_overdraft = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": 1, "reason": "pack_run"},
        headers=_hdr("analyst_u"),
    )
    assert r_overdraft.status_code == 402
    assert "Insufficient pack credits" in r_overdraft.json()["detail"]

    # Admin grants default tier credits (amount omitted -> 5) + explicit grant (10) with idempotency.
    r_g1 = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={"idempotency_key": "grant-default-1"},
        headers=_hdr("admin_u"),
    )
    assert r_g1.status_code == 201
    assert r_g1.json()["delta_credits"] == 5
    assert r_g1.json()["balance_after"] == 5

    # Idempotent retry returns exact same entry without double-granting.
    r_g1_retry = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={"idempotency_key": "grant-default-1"},
        headers=_hdr("admin_u"),
    )
    assert r_g1_retry.status_code == 201
    assert r_g1_retry.json()["entry_id"] == r_g1.json()["entry_id"]

    # Reusing idempotency key with different amount -> HTTP 409 Conflict.
    r_g1_conflict = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={"amount": 99, "idempotency_key": "grant-default-1"},
        headers=_hdr("admin_u"),
    )
    assert r_g1_conflict.status_code == 409

    r_g2 = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={
            "amount": 10,
            "idempotency_key": "grant-topup-2",
            "reason": "invoice_paid",
        },
        headers=_hdr("admin_u"),
    )
    assert r_g2.status_code == 201
    assert r_g2.json()["balance_after"] == 15

    # Strict bool/float rejection on amount (Pydantic StrictInt -> 422).
    r_bool_amt = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": True},
        headers=_hdr("analyst_u"),
    )
    assert r_bool_amt.status_code == 422

    # Analyst debits 4 credits idempotently -> balance 11, monthly usage 4 / 5.
    r_d1 = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": 4, "idempotency_key": "debit-1", "reason": "lender_pack"},
        headers=_hdr("analyst_u"),
    )
    assert r_d1.status_code == 201
    assert r_d1.json()["delta_credits"] == -4
    assert r_d1.json()["balance_after"] == 11

    r_d1_retry = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": 4, "idempotency_key": "debit-1", "reason": "lender_pack"},
        headers=_hdr("analyst_u"),
    )
    assert r_d1_retry.status_code == 201
    assert r_d1_retry.json()["entry_id"] == r_d1.json()["entry_id"]

    # Reusing debit idempotency key with different amount or on grant -> 409.
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
            json={"amount": 1, "idempotency_key": "debit-1"},
            headers=_hdr("analyst_u"),
        ).status_code
        == 409
    )

    # Next debit of 2 credits has plenty of balance (11 >= 2) but breaches screening_free monthly quota (4 + 2 > 5) -> 429!
    r_quota = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": 2, "reason": "exceeds_free_month_cap"},
        headers=_hdr("analyst_u"),
    )
    assert r_quota.status_code == 429
    assert "Monthly pack-credit quota exceeded" in r_quota.json()["detail"]

    # Upgrade to enterprise (with grant_default_credits=True -> +50) -> debit now succeeds!
    r_bad_tier = client.put(
        f"/v1/workspaces/organizations/{org_a}/billing/tier",
        json={"tier": "unknown_plan"},
        headers=_hdr("admin_u"),
    )
    assert r_bad_tier.status_code == 422

    r_upgrade = client.put(
        f"/v1/workspaces/organizations/{org_a}/billing/tier",
        json={
            "tier": "enterprise",
            "grant_default_credits": True,
            "idempotency_key": "tier-up-ent",
        },
        headers=_hdr("admin_u"),
    )
    assert r_upgrade.status_code == 200
    assert r_upgrade.json()["tier"] == "enterprise"
    assert r_upgrade.json()["credit_balance"] == 61

    r_d2 = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={"amount": 2, "reason": "enterprise_pack"},
        headers=_hdr("analyst_u"),
    )
    assert r_d2.status_code == 201
    assert r_d2.json()["balance_after"] == 59

    r_ledger = client.get(
        f"/v1/workspaces/organizations/{org_a}/billing/ledger?limit=10",
        headers=_hdr("viewer_u"),
    )
    assert r_ledger.status_code == 200
    entries = r_ledger.json()
    assert len(entries) == 5
    assert [e["seq_no"] for e in entries] == [1, 2, 3, 4, 5]


def test_multi_connection_sqlite_begin_immediate_prevents_overdraft_race(
    tmp_path: Path,
) -> None:
    """Concurrent debits across separate SQLite WAL connections serialize cleanly without overdraft."""
    db_file = tmp_path / "race.sqlite3"
    with SqliteWorkspaceStore(db_file) as ws:
        ws.create_organization(
            Organization(
                org_id="org-race",
                slug="race-org",
                name="Race Org",
                created_at="2026-12-29T00:00:00+00:00",
            )
        )
    with SqliteBillingStore(db_file) as seed_store:
        seed_store.set_plan_tier("org-race", PlanTier.ENTERPRISE, actor="admin")
        seed_store.grant_credits("org-race", amount=5, actor="admin")

    def _worker(idx: int) -> str:
        with SqliteBillingStore(db_file) as worker_store:
            try:
                worker_store.debit_credits(
                    "org-race",
                    amount=1,
                    actor=f"worker-{idx}",
                    reason="concurrent_trial",
                )
                return "ok"
            except InsufficientCreditsError:
                return "insufficient"

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_worker, range(10)))

    assert outcomes.count("ok") == 5
    assert outcomes.count("insufficient") == 5
    with SqliteBillingStore(db_file) as check_store:
        summary = check_store.get_billing_summary("org-race")
        assert summary.credit_balance == 0


# --------------------------------------------------------------------------- #
# 3. Scoped API Keys: Hashing, Non-Persistence of Plaintext, Quota & Revocation
# --------------------------------------------------------------------------- #


def test_scoped_api_key_hashing_plaintext_once_quota_and_revocation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "keys.sqlite3"
    org_a, _, _, _ = _seed_org_and_roles(db_path)

    # Reject unknown scope -> 422.
    r_bad_scope = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
        json={"label": "Bad Key", "scopes": ["root:superuser"]},
        headers=_hdr("admin_u"),
    )
    assert r_bad_scope.status_code == 422

    # Issue key on screening_free (max_active_api_keys == 1).
    r_create = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
        json={
            "label": "CI Runner Key",
            "scopes": ["cases:read", "exports:write"],
            "expires_at": "2030-01-01T00:00:00+00:00",
        },
        headers=_hdr("admin_u"),
    )
    assert r_create.status_code == 201
    created_body = r_create.json()
    plaintext_key = created_body["api_key"]
    key_id = created_body["key_id"]
    assert plaintext_key.startswith("dbay_live_")
    assert (
        created_body["key_hash_sha256"]
        == hashlib.sha256(plaintext_key.encode("utf-8")).hexdigest()
    )

    # 2nd key breaches screening_free max_active_api_keys (1) -> 429.
    r_second = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
        json={"label": "Second Key", "scopes": ["cases:read"]},
        headers=_hdr("admin_u"),
    )
    assert r_second.status_code == 429

    # GET list NEVER returns plaintext api_key, and SQLite disk bytes NEVER store plaintext secret.
    r_list = client.get(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
        headers=_hdr("admin_u"),
    )
    assert r_list.status_code == 200
    listed = r_list.json()
    assert len(listed) == 1
    assert "api_key" not in listed[0]
    secret_tail = plaintext_key.rsplit("_", 1)[-1]
    with sqlite3.connect(db_path) as raw_conn:
        dumped = repr(raw_conn.execute("SELECT * FROM billing_api_keys").fetchall())
    assert secret_tail not in dumped
    assert plaintext_key not in dumped

    # Constant-time verification helper checks secret, scope, expiry, and revocation.
    b_store = commercial_router.get_billing_store(
        workspaces_router.get_workspace_store()
    )
    assert (
        b_store.verify_api_key(plaintext_key, required_scope="cases:read") is not None
    )
    assert (
        b_store.verify_api_key(plaintext_key, required_scope="webhooks:manage") is None
    )
    assert b_store.verify_api_key(plaintext_key + "0") is None
    assert b_store.verify_api_key("invalid_format") is None
    assert (
        b_store.verify_api_key(plaintext_key, now_iso="2031-01-01T00:00:00+00:00")
        is None
    )

    # Instant revocation via DELETE frees quota slot and invalidates verify_api_key immediately.
    r_rev = client.delete(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys/{key_id}",
        headers=_hdr("admin_u"),
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["revoked_at"] is not None
    assert b_store.verify_api_key(plaintext_key) is None

    # Idempotent second DELETE returns already-revoked metadata; unknown key returns 404.
    assert (
        client.delete(
            f"/v1/workspaces/organizations/{org_a}/billing/api-keys/{key_id}",
            headers=_hdr("admin_u"),
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/v1/workspaces/organizations/{org_a}/billing/api-keys/key-missing",
            headers=_hdr("admin_u"),
        ).status_code
        == 404
    )

    # Slot freed -> new key creation succeeds; upgrade -> 2 keys -> downgrade blocked (409).
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
            json={"label": "Replacement Key", "scopes": ["cases:read"]},
            headers=_hdr("admin_u"),
        ).status_code
        == 201
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_a}/billing/tier",
            json={"tier": "enterprise"},
            headers=_hdr("admin_u"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
            json={"label": "Enterprise Key 2", "scopes": ["cases:read"]},
            headers=_hdr("admin_u"),
        ).status_code
        == 201
    )
    r_downgrade_blocked = client.put(
        f"/v1/workspaces/organizations/{org_a}/billing/tier",
        json={"tier": "screening_free"},
        headers=_hdr("admin_u"),
    )
    assert r_downgrade_blocked.status_code == 409


# --------------------------------------------------------------------------- #
# 4. SSRF-Safe HMAC-SHA256 Webhooks & At-Rest Secret Encryption
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "hostile_url",
    [
        "http://hooks.example.com/webhook",
        "ftp://hooks.example.com/webhook",
        "file:///etc/passwd",
        "https://user:secret@hooks.example.com/webhook",
        "https://token@hooks.example.com/webhook",
        "https://hooks.example.com:8443/webhook",
        "https://hooks.example.com:notaport/webhook",
        "https://hooks.example.com/webhook#frag",
        "https://hooks.example.com/web hook",
        "https:///no-host",
        "https://localhost/webhook",
        "https://api.localhost/webhook",
        "https://printer.local/webhook",
        "https://vault.internal/webhook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://redis/webhook",
        "https://2130706433/webhook",
        "https://0x7f000001/webhook",
        "https://0177.0.0.1/webhook",
        "https://127.1/webhook",
        "https://127.0.0.1/webhook",
        "https://10.0.0.5/webhook",
        "https://172.16.10.2/webhook",
        "https://192.168.1.50/webhook",
        "https://169.254.169.254/latest/meta-data/",
        "https://100.64.0.10/webhook",
        "https://0.0.0.0/webhook",
        "https://224.0.0.1/webhook",
        "https://[::1]/webhook",
        "https://[::]/webhook",
        "https://[fe80::1]/webhook",
        "https://[fe80::1%25lo0]/webhook",
        "https://[fc00::1]/webhook",
        "https://[::ffff:127.0.0.1]/webhook",
        "https://[::ffff:169.254.169.254]/webhook",
        "https://[64:ff9b::7f00:1]/webhook",
        "https://[2002:7f00:1::]/webhook",
    ],
)
def test_webhook_ssrf_bypass_matrix_rejected_422(
    tmp_path: Path, hostile_url: str
) -> None:
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "ssrf.sqlite3")
    with pytest.raises(ValueError):
        validate_ssrf_safe_webhook_url(hostile_url)

    resp = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={"target_url": hostile_url, "events": ["case.revision.recorded"]},
        headers=_hdr("admin_u"),
    )
    assert (
        resp.status_code == 422
    ), f"Expected 422 for {hostile_url}, got {resp.status_code}"


def test_webhook_lifecycle_encrypted_secret_and_hmac_signature_verification(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "webhooks.sqlite3"
    org_a, _, _, _ = _seed_org_and_roles(db_path)

    # Unknown webhook event -> 422.
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/webhooks",
            json={
                "target_url": "https://hooks.example.com/dutchbay",
                "events": ["invoice.voided"],
            },
            headers=_hdr("admin_u"),
        ).status_code
        == 422
    )

    # Public HTTPS domain & global IP pass SSRF validation.
    assert (
        validate_ssrf_safe_webhook_url("https://93.184.216.34/hooks")
        == "https://93.184.216.34/hooks"
    )

    r_wh = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={
            "target_url": "https://hooks.example.com/dutchbay",
            "events": ["case.revision.recorded"],
            "description": "Primary IC pipeline hook",
        },
        headers=_hdr("admin_u"),
    )
    assert r_wh.status_code == 201
    wh_body = r_wh.json()
    webhook_id = wh_body["webhook_id"]
    signing_secret = wh_body["signing_secret"]
    assert signing_secret.startswith("whsec_")

    # 2nd webhook on screening_free (max_active_webhooks == 1) -> 429.
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/webhooks",
            json={
                "target_url": "https://hooks.example.com/second",
                "events": ["batch.export.completed"],
            },
            headers=_hdr("admin_u"),
        ).status_code
        == 429
    )

    # GET list NEVER exposes signing_secret, and SQLite disk row encrypts secret at rest.
    r_list = client.get(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        headers=_hdr("admin_u"),
    )
    assert r_list.status_code == 200
    items = r_list.json()
    assert len(items) == 1
    assert "signing_secret" not in items[0]
    assert items[0]["has_secret"] is True
    assert items[0]["secret_preview"].startswith("whsec_")
    with sqlite3.connect(db_path) as raw_conn:
        raw_rows = raw_conn.execute(
            "SELECT secret_ciphertext FROM billing_webhooks"
        ).fetchall()
    assert signing_secret not in repr(raw_rows)
    assert raw_rows[0][0].startswith("v1:")
    assert _decrypt_webhook_secret(raw_rows[0][0]) == signing_secret

    # Corrupted ciphertext tag is rejected fail-closed.
    tampered_env = raw_rows[0][0][:-2] + ("00" if raw_rows[0][0][-2:] != "00" else "ff")
    with pytest.raises(ValueError, match="tag mismatch"):
        _decrypt_webhook_secret(tampered_env)
    assert (
        _decrypt_webhook_secret(_encrypt_webhook_secret("whsec_roundtrip"))
        == "whsec_roundtrip"
    )

    # Local deterministic signature test endpoint (zero outbound HTTP).
    r_sig = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
        json={
            "event_type": "case.revision.recorded",
            "timestamp_unix": 1_800_000_000,
            "event_payload": {"revision_id": "rev-123"},
        },
        headers=_hdr("admin_u"),
    )
    assert r_sig.status_code == 200
    sig_body = r_sig.json()
    assert sig_body["verified"] is True
    expected_sig = sign_webhook_payload(
        signing_secret,
        1_800_000_000,
        sig_body["canonical_payload_json"].encode("utf-8"),
    )
    assert sig_body["signature"] == expected_sig
    assert verify_webhook_signature(
        signing_secret,
        1_800_000_000,
        sig_body["canonical_payload_json"].encode("utf-8"),
        expected_sig,
        tolerance_seconds=300,
        now_unix=1_800_000_120,
    )
    assert not verify_webhook_signature(
        signing_secret,
        1_800_000_000,
        sig_body["canonical_payload_json"].encode("utf-8"),
        expected_sig,
        tolerance_seconds=300,
        now_unix=1_800_001_000,
    )

    # Tampered candidate_signature returns verified=False; unsubscribed event returns 422.
    r_tampered = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
        json={
            "event_type": "case.revision.recorded",
            "timestamp_unix": 1_800_000_000,
            "event_payload": {"revision_id": "rev-123"},
            "candidate_signature": "v1=" + ("0" * 64),
        },
        headers=_hdr("admin_u"),
    )
    assert r_tampered.status_code == 200
    assert r_tampered.json()["verified"] is False

    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
            json={"event_type": "batch.export.completed"},
            headers=_hdr("admin_u"),
        ).status_code
        == 422
    )

    # Deactivate webhook -> test-signature returns 409; missing webhook returns 404.
    r_del = client.delete(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}",
        headers=_hdr("admin_u"),
    )
    assert r_del.status_code == 200
    assert r_del.json()["active"] is False

    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
            json={"event_type": "case.revision.recorded"},
            headers=_hdr("admin_u"),
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/v1/workspaces/organizations/{org_a}/webhooks/whk-missing",
            headers=_hdr("admin_u"),
        ).status_code
        == 404
    )


# --------------------------------------------------------------------------- #
# 5. Batch Export Manifests: Atomic Credit Debit, HOLD_UNION & VERSION Stamps
# --------------------------------------------------------------------------- #


def test_batch_export_manifest_atomic_debit_hold_union_and_rollback(
    tmp_path: Path,
) -> None:
    org_a, rev1, rev2, _ = _seed_org_and_roles(tmp_path / "exports.sqlite3")

    # Without credits -> 402 Payment Required and zero exports recorded.
    r_no_credits = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={"case_ids": [rev1], "export_format": "json"},
        headers=_hdr("analyst_u"),
    )
    assert r_no_credits.status_code == 402
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/exports",
            headers=_hdr("viewer_u"),
        ).json()
        == []
    )

    # Grant 5 credits on screening_free (monthly_export_job_quota == 3, monthly_pack_credit_quota == 5).
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
            json={"amount": 5},
            headers=_hdr("admin_u"),
        ).status_code
        == 201
    )

    # Missing revision rolls back atomically (404, balance remains 5!).
    r_missing_rev = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={"case_ids": [rev1, "rev-does-not-exist"], "export_format": "csv"},
        headers=_hdr("analyst_u"),
    )
    assert r_missing_rev.status_code == 404
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/billing/summary",
            headers=_hdr("viewer_u"),
        ).json()["credit_balance"]
        == 5
    )

    # Duplicate case_ids in one export rejected -> 422.
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/exports",
            json={"case_ids": [rev1, rev1], "export_format": "json"},
            headers=_hdr("analyst_u"),
        ).status_code
        == 422
    )

    # Valid 2-case export debits 2 credits atomically & stamps VERSION + HOLD_UNION.
    r_exp = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={
            "case_ids": [rev1, rev2],
            "export_format": "bundle_manifest",
            "idempotency_key": "exp-batch-1",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_exp.status_code == 201
    manifest = r_exp.json()
    assert manifest["case_ids"] == [rev1, rev2]
    assert len(manifest["config_sha256"]) == 2
    assert manifest["credits_debited"] == 2
    assert manifest["engine_version"] == read_engine_version()
    assert tuple(manifest["hold_union"]) == HOLD_UNION
    assert manifest["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert "F-5" not in manifest["non_reliance_notice"]
    assert manifest["bankable"] is False
    assert manifest["release_authorized"] is False

    # Idempotent retry returns same export without charging twice; mismatched retry -> 409.
    r_exp_retry = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={
            "case_ids": [rev1, rev2],
            "export_format": "bundle_manifest",
            "idempotency_key": "exp-batch-1",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_exp_retry.status_code == 201
    assert r_exp_retry.json()["export_id"] == manifest["export_id"]
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/exports",
            json={
                "case_ids": [rev1],
                "export_format": "json",
                "idempotency_key": "exp-batch-1",
            },
            headers=_hdr("analyst_u"),
        ).status_code
        == 409
    )

    # Run 2 more 1-case exports (reaching screening_free monthly_export_job_quota == 3), then 4th hits 429!
    for idx in (2, 3):
        r_next = client.post(
            f"/v1/workspaces/organizations/{org_a}/exports",
            json={
                "case_ids": [rev1],
                "export_format": "json",
                "idempotency_key": f"exp-{idx}",
            },
            headers=_hdr("analyst_u"),
        )
        assert r_next.status_code == 201

    r_job_quota = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={"case_ids": [rev1], "export_format": "csv"},
        headers=_hdr("analyst_u"),
    )
    assert r_job_quota.status_code == 429
    assert "Monthly batch export quota exceeded" in r_job_quota.json()["detail"]

    # GET list & GET by ID (404 on missing export_id).
    r_list = client.get(
        f"/v1/workspaces/organizations/{org_a}/exports",
        headers=_hdr("viewer_u"),
    )
    assert r_list.status_code == 200
    assert len(r_list.json()) == 3
    r_one = client.get(
        f"/v1/workspaces/organizations/{org_a}/exports/{manifest['export_id']}",
        headers=_hdr("viewer_u"),
    )
    assert r_one.status_code == 200
    assert r_one.json()["export_id"] == manifest["export_id"]
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/exports/exp-missing",
            headers=_hdr("viewer_u"),
        ).status_code
        == 404
    )

    # BatchExportManifest domain model directly refuses HOLD withdrawal or bankable=True.
    with pytest.raises(ValueError, match="bankable=True is forbidden"):
        BatchExportManifest(
            **{
                **manifest,
                "case_ids": tuple(manifest["case_ids"]),
                "config_sha256": tuple(manifest["config_sha256"]),
                "hold_union": HOLD_UNION,
                "bankable": True,
            }
        )
    with pytest.raises(ValueError, match="release_authorized=True is forbidden"):
        BatchExportManifest(
            **{
                **manifest,
                "case_ids": tuple(manifest["case_ids"]),
                "config_sha256": tuple(manifest["config_sha256"]),
                "hold_union": HOLD_UNION,
                "release_authorized": True,
            }
        )


# --------------------------------------------------------------------------- #
# 6. RBAC Matrix, Cross-Org Tenant Isolation, JWT jti Revocation & Postgres Seam
# --------------------------------------------------------------------------- #


def test_rbac_matrix_cross_org_isolation_and_revoked_jti_401(
    tmp_path: Path,
) -> None:
    org_a, rev1, _, _ = _seed_org_and_roles(tmp_path / "rbac.sqlite3")

    # Unauthenticated -> 401 on commercial surface.
    assert (
        client.get(f"/v1/workspaces/organizations/{org_a}/billing/summary").status_code
        == 401
    )

    # Viewer cannot debit, export, change tier, grant, or manage keys/webhooks (all 403).
    viewer_h = _hdr("viewer_u")
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
            json={"amount": 1},
            headers=viewer_h,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/workspaces/organizations/{org_a}/exports",
            json={"case_ids": [rev1]},
            headers=viewer_h,
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/v1/workspaces/organizations/{org_a}/billing/tier",
            json={"tier": "enterprise"},
            headers=viewer_h,
        ).status_code
        == 403
    )

    # Analyst cannot grant, change tier, or manage keys/webhooks (all 403).
    analyst_h = _hdr("analyst_u")
    for method, suffix, body in (
        ("PUT", "billing/tier", {"tier": "enterprise"}),
        ("POST", "billing/credits/grant", {"amount": 5}),
        ("POST", "billing/api-keys", {"label": "k", "scopes": ["cases:read"]}),
        ("GET", "billing/api-keys", None),
        (
            "POST",
            "webhooks",
            {
                "target_url": "https://hooks.example.com/cb",
                "events": ["case.revision.recorded"],
            },
        ),
        ("GET", "webhooks", None),
    ):
        resp = client.request(
            method,
            f"/v1/workspaces/organizations/{org_a}/{suffix}",
            json=body,
            headers=analyst_h,
        )
        assert resp.status_code == 403, (method, suffix, resp.status_code)

    # Cross-org outsider gets identical 403 Forbidden across all org_a routes (never 404/200 leak).
    outsider_h = _hdr("outsider_u")
    for method, suffix, body in (
        ("GET", "billing/summary", None),
        ("GET", "billing/ledger", None),
        ("GET", "exports", None),
        ("GET", "exports/exp-any", None),
        ("DELETE", "billing/api-keys/key-any", None),
        ("DELETE", "webhooks/whk-any", None),
    ):
        resp = client.request(
            method,
            f"/v1/workspaces/organizations/{org_a}/{suffix}",
            json=body,
            headers=outsider_h,
        )
        assert resp.status_code == 403, (method, suffix, resp.status_code)

    # Revoked JWT jti is immediately rejected 401 across commercial routes.
    revocable_h = _hdr("admin_u", jti="jti-commercial-revoke-1")
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/billing/summary",
            headers=revocable_h,
        ).status_code
        == 200
    )
    r_revoke = client.post(
        "/v1/auth/revoke", json={"reason": "logout"}, headers=revocable_h
    )
    assert r_revoke.status_code == 200
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/billing/summary",
            headers=revocable_h,
        ).status_code
        == 401
    )


def test_postgres_billing_store_adapter_parity_on_dbapi2_seam(
    tmp_path: Path,
) -> None:
    """Verify ``PostgresBillingStore`` ``%s`` placeholder translation and transaction seam."""

    class _PgCursorAdapter:
        def __init__(self, inner: sqlite3.Cursor) -> None:
            self._inner = inner

        @property
        def rowcount(self) -> int:
            return self._inner.rowcount

        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
            translated = sql.replace("%s", "?")
            if translated.rstrip().upper().endswith(" FOR UPDATE"):
                translated = translated.rstrip()[: -len(" FOR UPDATE")]
            return self._inner.execute(translated, params)

        def fetchone(self) -> Any:
            return self._inner.fetchone()

        def fetchall(self) -> list[Any]:
            return self._inner.fetchall()

        def close(self) -> None:
            self._inner.close()

    class _PgConnAdapter:
        def __init__(self, db_file: Path) -> None:
            self._raw = sqlite3.connect(str(db_file), check_same_thread=False)
            self._raw.execute("PRAGMA foreign_keys = ON")

        def cursor(self) -> _PgCursorAdapter:
            return _PgCursorAdapter(self._raw.cursor())

        def commit(self) -> None:
            self._raw.commit()

        def rollback(self) -> None:
            self._raw.rollback()

        def close(self) -> None:
            self._raw.close()

    pg_db = tmp_path / "pg_seam.sqlite3"
    with PostgresWorkspaceStore(
        connection_factory=lambda: _PgConnAdapter(pg_db)
    ) as pg_ws:
        pg_ws.create_organization(
            Organization(
                org_id="org-pg",
                slug="pg-org",
                name="PG Org",
                created_at="2026-12-29T00:00:00+00:00",
            )
        )
        attached = attach_billing_store(pg_ws)
        assert isinstance(attached, PostgresBillingStore)
        attached.grant_credits("org-pg", amount=4, actor="pg_admin")
        attached.debit_credits("org-pg", amount=3, actor="pg_analyst")
        with pytest.raises(InsufficientCreditsError):
            attached.debit_credits("org-pg", amount=2, actor="pg_analyst")
        assert attached.get_billing_summary("org-pg").credit_balance == 1

    with PostgresBillingStore(
        connection_factory=lambda: _PgConnAdapter(pg_db)
    ) as standalone_pg:
        assert standalone_pg.get_billing_summary("org-pg").credit_balance == 1
        with pytest.raises(QuotaExceededError):
            standalone_pg.grant_credits("org-pg", amount=10, actor="pg_admin")
            standalone_pg.debit_credits("org-pg", amount=5, actor="pg_analyst")


def test_domain_model_and_store_defensive_validation_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover defensive fail-closed validators across domain models, SSRF/HMAC, and router seams."""
    from app.workspace.billing import (
        BillingSummary,
        CreditLedgerEntry,
        ScopedApiKey,
        WebhookSubscription,
    )

    # Empty VERSION file guard.
    empty_ver = tmp_path / "EMPTY_VERSION"
    empty_ver.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        read_engine_version(empty_ver)

    # Ephemeral webhook master key fallback + malformed envelope guard.
    monkeypatch.delenv("DUTCHBAY_WEBHOOK_MASTER_KEY", raising=False)
    ct = _encrypt_webhook_secret("whsec_ephemeral_test")
    assert _decrypt_webhook_secret(ct) == "whsec_ephemeral_test"
    with pytest.raises(ValueError, match="Corrupted"):
        _decrypt_webhook_secret("bad:envelope")

    # HMAC & SSRF edge branches (public mapped IPv6, Teredo, oversized URL, non-str, bad DNS label).
    assert (
        validate_ssrf_safe_webhook_url("https://[::ffff:93.184.216.34]/cb")
        == "https://[::ffff:93.184.216.34]/cb"
    )
    assert (
        validate_ssrf_safe_webhook_url("https://[64:ff9b::5db8:d822]/cb")
        == "https://[64:ff9b::5db8:d822]/cb"
    )
    assert (
        validate_ssrf_safe_webhook_url("https://[2002:5db8:d822::1]/cb")
        == "https://[2002:5db8:d822::1]/cb"
    )
    with pytest.raises(ValueError):
        validate_ssrf_safe_webhook_url(
            "https://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/cb"
        )
    with pytest.raises(ValueError, match="string"):
        validate_ssrf_safe_webhook_url(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-empty"):
        validate_ssrf_safe_webhook_url("   ")
    with pytest.raises(ValueError, match="maximum length"):
        validate_ssrf_safe_webhook_url("https://hooks.example.com/" + ("a" * 600))
    with pytest.raises(ValueError, match="invalid DNS label"):
        validate_ssrf_safe_webhook_url("https://bad_label.example.com/cb")
    with pytest.raises(TypeError, match="bytes-like"):
        sign_webhook_payload("sec", 10, "not-bytes")  # type: ignore[arg-type]
    assert verify_webhook_signature("sec", 10, b"{}", 123) is False  # type: ignore[arg-type]

    # Pydantic model invariant guards.
    cat = load_commercial_plans_catalog()
    free_spec = cat.tier_spec(PlanTier.SCREENING_FREE)
    with pytest.raises(ValueError, match="YYYY-MM"):
        BillingSummary(
            org_id="org-1",
            tier=PlanTier.SCREENING_FREE,
            tier_spec=free_spec,
            credit_balance=0,
            billing_month="2026-13",
            month_credits_debited=0,
            month_credits_remaining=5,
            month_exports_used=0,
            month_exports_remaining=3,
            active_api_keys=0,
            active_webhooks=0,
            updated_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="YYYY-MM"):
        CreditLedgerEntry(
            entry_id="led-1",
            org_id="org-1",
            seq_no=1,
            entry_kind="grant",
            delta_credits=5,
            balance_after=5,
            billing_month="bad",
            idempotency_key="k1",
            reason="r",
            actor="a",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="delta_credits > 0"):
        CreditLedgerEntry(
            entry_id="led-1",
            org_id="org-1",
            seq_no=1,
            entry_kind="grant",
            delta_credits=-5,
            balance_after=0,
            billing_month="2026-12",
            idempotency_key="k1",
            reason="r",
            actor="a",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="delta_credits < 0"):
        CreditLedgerEntry(
            entry_id="led-1",
            org_id="org-1",
            seq_no=1,
            entry_kind="debit",
            delta_credits=5,
            balance_after=5,
            billing_month="2026-12",
            idempotency_key="k1",
            reason="r",
            actor="a",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="64 lowercase"):
        ScopedApiKey(
            key_id="k1",
            org_id="o1",
            label="L",
            key_prefix="dbay_live_12345678",
            key_hash_sha256="short",
            scopes=("cases:read",),
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="at least one scope"):
        ScopedApiKey(
            key_id="k1",
            org_id="o1",
            label="L",
            key_prefix="dbay_live_12345678",
            key_hash_sha256="a" * 64,
            scopes=(),
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="64 lowercase"):
        WebhookSubscription(
            webhook_id="w1",
            org_id="o1",
            target_url="https://hooks.example.com/cb",
            events=("case.revision.recorded",),
            secret_preview="whsec_123456...",
            secret_sha256="bad",
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="at least one webhook event"):
        WebhookSubscription(
            webhook_id="w1",
            org_id="o1",
            target_url="https://hooks.example.com/cb",
            events=(),
            secret_preview="whsec_123456...",
            secret_sha256="b" * 64,
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="at least one case revision"):
        BatchExportManifest(
            export_id="e1",
            org_id="o1",
            case_ids=(),
            export_format="json",
            config_sha256=(),
            credits_debited=1,
            ledger_entry_id="led-1",
            idempotency_key="id-1",
            engine_version="16.1.0",
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="count must match"):
        BatchExportManifest(
            export_id="e1",
            org_id="o1",
            case_ids=("rev-1",),
            export_format="json",
            config_sha256=(),
            credits_debited=1,
            ledger_entry_id="led-1",
            idempotency_key="id-1",
            engine_version="16.1.0",
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="64 lowercase hex"):
        BatchExportManifest(
            export_id="e1",
            org_id="o1",
            case_ids=("rev-1",),
            export_format="json",
            config_sha256=("bad",),
            credits_debited=1,
            ledger_entry_id="led-1",
            idempotency_key="id-1",
            engine_version="16.1.0",
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )
    with pytest.raises(ValueError, match="HOLD_UNION"):
        BatchExportManifest(
            export_id="e1",
            org_id="o1",
            case_ids=("rev-1",),
            export_format="json",
            config_sha256=("c" * 64,),
            credits_debited=1,
            ledger_entry_id="led-1",
            idempotency_key="id-1",
            engine_version="16.1.0",
            hold_union=(),
            created_by="u",
            created_at="2026-12-29T00:00:00+00:00",
        )

    # Store & router explicit configure / error branches.
    with pytest.raises(TypeError, match="unsupported WorkspaceStore"):
        attach_billing_store(object())

    db_file = tmp_path / "defensive.sqlite3"
    ws = SqliteWorkspaceStore(db_file)
    ws.create_organization(
        Organization(
            org_id="org-def",
            slug="def-org",
            name="Def Org",
            created_at="2026-12-29T00:00:00",
        )
    )
    bs = SqliteBillingStore.from_workspace_store(ws)
    assert bs.catalog.default_tier == PlanTier.SCREENING_FREE
    commercial_router.configure_billing_store(bs)
    assert commercial_router.get_billing_store(ws) is bs

    with pytest.raises(ValueError, match="strictly in the future"):
        bs.create_api_key(
            "org-def",
            label="Expired",
            scopes=["cases:read"],
            created_by="u",
            expires_at="2020-01-01T00:00:00",
            now_iso="2026-12-29T00:00:00",
        )
    with pytest.raises(ValueError, match="limit exceeds maximum"):
        bs.list_credit_ledger("org-def", limit=999999)

    bs.set_plan_tier(
        "org-def", PlanTier.ENTERPRISE, actor="u", now_iso="2026-12-29T00:00:00"
    )
    bs.create_webhook(
        "org-def",
        target_url="https://hooks.example.com/1",
        events=["case.revision.recorded"],
        created_by="u",
    )
    bs.create_webhook(
        "org-def",
        target_url="https://hooks.example.com/2",
        events=["batch.export.completed"],
        created_by="u",
    )
    from app.workspace.store import WorkspaceConflictError, WorkspaceNotFoundError

    with pytest.raises(WorkspaceConflictError, match="active webhooks"):
        bs.set_plan_tier("org-def", PlanTier.SCREENING_FREE, actor="u")
    with pytest.raises(WorkspaceNotFoundError):
        bs.get_billing_summary("org-missing")
    ws.close()


# --------------------------------------------------------------------------- #
# 7. Cycle 2 Security & Metering Hardening Regressions (#3058 / PR #3066)
# --------------------------------------------------------------------------- #


def test_export_idempotency_cannot_reuse_manual_debit_and_reason_replay_conflicts_409(
    tmp_path: Path,
) -> None:
    """Manual `export:<idem>` debit cannot bypass batch export metering; replay checks `reason`."""
    db_path = tmp_path / "cycle2_metering.sqlite3"
    org_a, rev1, _, _ = _seed_org_and_roles(db_path)

    # Seed 5 credits.
    r_grant = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={"amount": 5, "idempotency_key": "seed-5", "reason": "manual_grant"},
        headers=_hdr("admin_u"),
    )
    assert r_grant.status_code == 201
    assert r_grant.json()["balance_after"] == 5

    # Manual debit with idempotency_key="export:steal-1" deducts 1 credit (balance: 5 -> 4).
    r_manual_debit = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={
            "amount": 1,
            "idempotency_key": "export:steal-1",
            "reason": "manual_pack_run",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_manual_debit.status_code == 201
    assert r_manual_debit.json()["balance_after"] == 4
    manual_entry_id = r_manual_debit.json()["entry_id"]

    # Replaying manual debit with same key/amount but DIFFERENT reason -> 409 Conflict.
    r_debit_reason_conflict = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/debit",
        json={
            "amount": 1,
            "idempotency_key": "export:steal-1",
            "reason": "different_reason",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_debit_reason_conflict.status_code == 409

    # Batch export with idempotency_key="steal-1" MUST mint a fresh distinct debit (balance: 4 -> 3)!
    r_export = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={
            "case_ids": [rev1],
            "export_format": "json",
            "idempotency_key": "steal-1",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_export.status_code == 201
    export_body = r_export.json()
    assert export_body["ledger_entry_id"] != manual_entry_id
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/billing/summary",
            headers=_hdr("viewer_u"),
        ).json()["credit_balance"]
        == 3
    )

    # Repeating batch export with idempotency_key="steal-1" replays idempotently (balance stays 3).
    r_export_replay = client.post(
        f"/v1/workspaces/organizations/{org_a}/exports",
        json={
            "case_ids": [rev1],
            "export_format": "json",
            "idempotency_key": "steal-1",
        },
        headers=_hdr("analyst_u"),
    )
    assert r_export_replay.status_code == 201
    assert r_export_replay.json()["export_id"] == export_body["export_id"]
    assert r_export_replay.json()["ledger_entry_id"] == export_body["ledger_entry_id"]
    assert (
        client.get(
            f"/v1/workspaces/organizations/{org_a}/billing/summary",
            headers=_hdr("viewer_u"),
        ).json()["credit_balance"]
        == 3
    )

    # Direct SQL UNIQUE(ledger_entry_id) constraint on billing_batch_exports blocks double-backing.
    with sqlite3.connect(db_path) as raw_conn:
        with pytest.raises(sqlite3.IntegrityError):
            raw_conn.execute(
                "INSERT INTO billing_batch_exports ("
                "export_id, org_id, case_ids_json, export_format, config_sha256_json, "
                "credits_debited, ledger_entry_id, idempotency_key, billing_month, "
                "engine_version, hold_union_json, non_reliance_notice, bankable, "
                "release_authorized, created_by, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "exp-dup-ledger",
                    org_a,
                    '["rev-1"]',
                    "json",
                    f'["{"a" * 64}"]',
                    1,
                    export_body["ledger_entry_id"],
                    "distinct-idem-key",
                    "2026-12",
                    read_engine_version(),
                    "[]",
                    "notice",
                    0,
                    0,
                    "analyst_u",
                    "2026-12-29T00:00:00+00:00",
                ),
            )

    # Manual grant vs PUT /billing/tier grant_default_credits sharing idempotency_key -> 409 on reason mismatch!
    r_manual_50 = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/credits/grant",
        json={
            "amount": 50,
            "idempotency_key": "shared-tier-grant-k",
            "reason": "manual_grant",
        },
        headers=_hdr("admin_u"),
    )
    assert r_manual_50.status_code == 201
    r_tier_conflict = client.put(
        f"/v1/workspaces/organizations/{org_a}/billing/tier",
        json={
            "tier": "enterprise",
            "grant_default_credits": True,
            "idempotency_key": "shared-tier-grant-k",
        },
        headers=_hdr("admin_u"),
    )
    assert r_tier_conflict.status_code == 409


@pytest.mark.parametrize(
    "boundary_offset_ts",
    [
        "9999-12-31T23:59:59-14:00",
        "0001-01-01T00:00:00+14:00",
    ],
)
def test_api_key_expires_at_boundary_utc_overflow_returns_422(
    tmp_path: Path, boundary_offset_ts: str
) -> None:
    """Extreme ISO-8601 timezone offsets overflowing UTC datetime bounds fail closed with HTTP 422."""
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "overflow_ts.sqlite3")
    resp = client.post(
        f"/v1/workspaces/organizations/{org_a}/billing/api-keys",
        json={
            "label": "Boundary Offset Key",
            "scopes": ["cases:read"],
            "expires_at": boundary_offset_ts,
        },
        headers=_hdr("admin_u"),
    )
    assert resp.status_code == 422
    assert "out of supported UTC range" in resp.json()["detail"]


def test_production_webhook_master_key_fails_closed_when_unset_short_or_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In production posture, unset/short/placeholder DUTCHBAY_WEBHOOK_MASTER_KEY raises RuntimeError."""
    prod_client = TestClient(app, raise_server_exceptions=False)
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "prod_wh_key.sqlite3")

    monkeypatch.setenv("DUTCHBAY_ENV", "production")
    monkeypatch.setenv("DUTCHBAY_JWT_ISSUER", "https://auth.dutchbay.example")
    monkeypatch.setenv("DUTCHBAY_JWT_AUDIENCE", "dutchbay-api")
    prod_token = create_access_token(
        "admin_u",
        secret=_SECRET,
        issuer="https://auth.dutchbay.example",
        audience="dutchbay-api",
    )
    prod_headers = {"Authorization": f"Bearer {prod_token}"}

    # 1. Unset master key -> RuntimeError (HTTP 500 via API, never silent ephemeral key or 422).
    monkeypatch.delenv("DUTCHBAY_WEBHOOK_MASTER_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DUTCHBAY_WEBHOOK_MASTER_KEY"):
        _encrypt_webhook_secret("whsec_prod_check")
    r_unset = prod_client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={
            "target_url": "https://hooks.example.com/prod-cb",
            "events": ["case.revision.recorded"],
        },
        headers=prod_headers,
    )
    assert r_unset.status_code == 500

    # 2. Known insecure placeholder -> RuntimeError.
    monkeypatch.setenv("DUTCHBAY_WEBHOOK_MASTER_KEY", "changeme")
    with pytest.raises(RuntimeError, match="insecure"):
        _encrypt_webhook_secret("whsec_prod_check")

    # 3. Short master key (< 32 chars) -> RuntimeError.
    monkeypatch.setenv("DUTCHBAY_WEBHOOK_MASTER_KEY", "short-prod-master-key-12345")
    with pytest.raises(RuntimeError, match="too short"):
        _encrypt_webhook_secret("whsec_prod_check")
    r_short = prod_client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={
            "target_url": "https://hooks.example.com/prod-cb",
            "events": ["case.revision.recorded"],
        },
        headers=prod_headers,
    )
    assert r_short.status_code == 500

    # 4. Strong >= 32-char master key succeeds in production.
    monkeypatch.setenv(
        "DUTCHBAY_WEBHOOK_MASTER_KEY",
        "strong-production-webhook-master-key-0123456789abcdef",
    )
    r_ok = prod_client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={
            "target_url": "https://hooks.example.com/prod-cb",
            "events": ["case.revision.recorded"],
        },
        headers=prod_headers,
    )
    assert r_ok.status_code == 201
    wh_id = r_ok.json()["webhook_id"]
    r_sig = prod_client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{wh_id}/test-signature",
        json={"event_type": "case.revision.recorded", "timestamp_unix": 1_800_000_000},
        headers=prod_headers,
    )
    assert r_sig.status_code == 200
    assert r_sig.json()["verified"] is True


@pytest.mark.parametrize(
    "bad_hygiene_url",
    [
        "https://example.com/hook#",
        "https://example.com/hook\x7f",
        "https://example.com/hook\x85",
        "https://example.com/h\u00f3ok",
    ],
)
def test_webhook_url_hygiene_rejects_empty_fragment_del_c1_and_non_ascii_422(
    tmp_path: Path, bad_hygiene_url: str
) -> None:
    """Reject trailing '#', ASCII DEL (0x7F), C1 controls (0x85), and non-ASCII URLs with 422."""
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "url_hygiene.sqlite3")
    with pytest.raises(ValueError):
        validate_ssrf_safe_webhook_url(bad_hygiene_url)

    resp = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={"target_url": bad_hygiene_url, "events": ["case.revision.recorded"]},
        headers=_hdr("admin_u"),
    )
    assert resp.status_code == 422


def test_webhook_test_signature_rejects_excessive_timestamp_and_oversized_payload_422(
    tmp_path: Path,
) -> None:
    """Bound test-signature timestamp_unix ceiling and serialized event_payload byte size (422)."""
    org_a, _, _, _ = _seed_org_and_roles(tmp_path / "sig_bounds.sqlite3")
    catalog = load_commercial_plans_catalog()

    r_wh = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks",
        json={
            "target_url": "https://hooks.example.com/bounds",
            "events": ["case.revision.recorded"],
        },
        headers=_hdr("admin_u"),
    )
    assert r_wh.status_code == 201
    webhook_id = r_wh.json()["webhook_id"]

    # 1. timestamp_unix > max_webhook_timestamp_unix -> 422 (API & direct store).
    over_ts = catalog.max_webhook_timestamp_unix + 1
    r_bad_ts = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
        json={
            "event_type": "case.revision.recorded",
            "timestamp_unix": over_ts,
            "event_payload": {"ok": True},
        },
        headers=_hdr("admin_u"),
    )
    assert r_bad_ts.status_code == 422

    b_store = commercial_router.get_billing_store(
        workspaces_router.get_workspace_store()
    )
    with pytest.raises(ValueError, match="timestamp_unix exceeds maximum"):
        b_store.test_webhook_signature(
            org_a,
            webhook_id,
            event_type="case.revision.recorded",
            event_payload={"ok": True},
            timestamp_unix=over_ts,
        )

    # 2. Serialized event_payload > max_webhook_test_payload_bytes -> 422 (API & direct store).
    oversized_payload = {"blob": "x" * (catalog.max_webhook_test_payload_bytes + 32)}
    r_big_payload = client.post(
        f"/v1/workspaces/organizations/{org_a}/webhooks/{webhook_id}/test-signature",
        json={
            "event_type": "case.revision.recorded",
            "timestamp_unix": 1_800_000_000,
            "event_payload": oversized_payload,
        },
        headers=_hdr("admin_u"),
    )
    assert r_big_payload.status_code == 422

    with pytest.raises(ValueError, match="event_payload exceeds maximum"):
        b_store.test_webhook_signature(
            org_a,
            webhook_id,
            event_type="case.revision.recorded",
            event_payload=oversized_payload,
            timestamp_unix=1_800_000_000,
        )
