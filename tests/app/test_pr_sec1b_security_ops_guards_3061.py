"""Adversarial & positive-control security verification suite for PR-SEC-1B (#3061).

Covers all 6 non-overlapping security & ops guard hardening items:
1. A2-B01 (`app/ops/steward_endpoint_guard.py`):
   - `evaluate_steward_endpoint_qualification` enforces registered repository evidence via
     `analytics.audit_evidence_admission.check_evidence_record(gate="#2268", ...)`, refusing
     placeholder digests (`"a" * 64`), paths outside the repo, missing files, unregistered
     files, contradicted claims, and inconsistent `endpoint_identity` across submissions.
   - `StewardEndpointQualificationAssessment.__post_init__` calls `refuse_lifted_hold` and
     `refuse_unbound`, rejecting forged `production_activated=True`, `holds_preserved=()`,
     non-bool flags, or unbound evidence.
2. A2-B02 & W4-6-M02 (`app/ops/cleanup_custody.py`):
   - Canonicalizes hex SHAs to `.lower()` before `superseded_writer_subject` hashing and every
     equality/inequality comparison in `evaluate_superseded_writer_retirement`, while strictly
     refusing uppercase 40-char Git SHAs and uppercase 64-char SHA-256 receipt/archive digests
     and allowing case-variant live `current_main_sha` comparisons cleanly.
   - Refuses protected-ref aliases (`heads/main`, `HEADS/MASTER`, `remotes/origin/main`,
     `refs/remotes/origin/HEAD`, `HEAD`, `FETCH_HEAD`, `ORIG_HEAD`, `MERGE_HEAD`, trailing/repeated
     slashes) across both cleanup routes.
3. A2-B04 (`app/jobs/store.py`, `app/jobs/runner.py`, `app/jobs/analysis_runner.py`, `app/api/main.py`):
   - `InMemoryJobStore._evict_if_full` NEVER evicts live non-terminal (`QUEUED`/`RUNNING`) jobs,
     raising `JobStoreCapacityError` (translated by FastAPI to HTTP `503 Service Unavailable`
     with `Retry-After`) when all `max_retained` slots hold active jobs.
   - `run_wind_job` (both `_CaseRefused` and general `Exception` handlers) and `run_analysis_job`
     guard terminal `store.update(..., state=JobState.FAILED)` against `KeyError` when a record
     has disappeared or expired, logging a warning instead of crashing the background thread.
4. Grok 4.7 Follow-Up 1 (`scripts/verify_deployment.py` `--env` / `verify_deployment_posture`):
   - Enforces non-empty `DUTCHBAY_JWT_ISSUER` and `DUTCHBAY_JWT_AUDIENCE` in production posture
     and aligns `cookie_secure_enabled` with `DUTCHBAY_ENV=production` (`app/web/auth_cookie.py:106`).
5. Grok 4.7 Follow-Up 2 (`app/web/auth_cookie.py`):
   - `require_same_origin` docstring accurately documents production `403` refusal when both
     `Origin` and `Referer` are omitted vs non-production headerless allowance.
6. Grok 4.7 Follow-Up 3 (`app/workspace/billing.py`):
   - `PostgresBillingStore.revoke_api_key` and `delete_webhook` acquire
     `SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE` prior to reading/updating
     key or webhook rows.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.api.jobs_router as jobs_router_mod
import app.jobs.runner as runner_mod
from analytics.run_identity import HOLD_UNION
from analytics.schema_guard import ConfigValidationError
from app.api.auth import create_access_token, hash_password
from app.api.main import app as web_app
from app.jobs import InMemoryJobStore, JobStoreCapacityError
from app.jobs.analysis_runner import ANALYSIS_TOTAL_STEPS, run_analysis_job
from app.jobs.models import (
    AnalysisJobRequest,
    JobProgress,
    JobRecord,
    JobState,
    WindJobRequest,
)
from app.jobs.runner import new_queued_record, run_wind_job
from app.models.inputs import WindFarmInputs
from app.ops.cleanup_custody import (
    ArchiveVerification,
    RetirementAcceptance,
    SupersededWriterEvidence,
    WorktreeCustodyRecord,
    evaluate_cleanup_retirement,
    evaluate_superseded_writer_retirement,
    superseded_writer_subject,
)
from app.ops.steward_endpoint_guard import (
    GATE_ID,
    REQUIRED_STEWARD_ENDPOINT_CATEGORIES,
    StewardEndpointEvidenceSubmission,
    StewardEndpointQualificationAssessment,
    evaluate_steward_endpoint_qualification,
)
from app.web.auth_cookie import require_same_origin
from app.workspace.billing import PostgresBillingStore
from scripts.verify_deployment import verify_deployment_posture
from tests._audit_evidence import EvidenceRepository, use_evidence_repository

# =============================================================================
# 1. A2-B01: steward_endpoint_guard Registered Admission & Sealed Assessment
# =============================================================================


def _steward_sub(
    category: str,
    *,
    endpoint_identity: str = "role-c-claude-local-v1",
    path: str = "evidence/2268/role_c_live.json",
    sha256: str = "a" * 64,
) -> StewardEndpointEvidenceSubmission:
    return StewardEndpointEvidenceSubmission(
        category=category,  # type: ignore[arg-type]
        endpoint_identity=endpoint_identity,
        verification_summary=f"Verified {category} against live endpoint",
        path=path,
        locator=f"loc_{category}",
        sha256=sha256,
        authenticated=True,
        owner_approved=True,
    )


def _bound_steward_sub(
    repo: EvidenceRepository,
    category: str,
    *,
    endpoint_identity: str = "role-c-claude-local-v1",
) -> StewardEndpointEvidenceSubmission:
    sub = _steward_sub(category, endpoint_identity=endpoint_identity)
    rel_path, digest = repo.add_record(
        gate=GATE_ID,
        evidence_key=category,
        claims={
            "endpoint_identity": sub.endpoint_identity,
            "verification_summary": sub.verification_summary,
            "locator": sub.locator,
        },
    )
    return replace(sub, path=rel_path, sha256=digest)


def test_a2_b01_steward_endpoint_guard_refuses_unregistered_and_seals_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unregistered/placeholder/outside-repo paths never activate; __post_init__ seals HOLDs."""
    real_readme = Path(__file__).resolve().parents[2] / "AGENTS.md"
    real_sha = hashlib.sha256(real_readme.read_bytes()).hexdigest()
    non_placeholder_sha = hashlib.sha256(b"missing-steward-record").hexdigest()

    negative_cases: list[tuple[str, str, str]] = [
        ("evidence_digest_is_placeholder", "evidence/2268/role_c_live.json", "a" * 64),
        (
            "evidence_path_not_in_repository",
            "/nonexistent/outside_repo/fake.json",
            non_placeholder_sha,
        ),
        (
            "evidence_record_missing",
            "evidence/2268/does_not_exist.json",
            non_placeholder_sha,
        ),
        (
            "evidence_record_not_registered",
            "AGENTS.md",
            real_sha,
        ),
    ]
    for expected_reason, cand_path, cand_sha in negative_cases:
        subs = [
            _steward_sub(cat, path=cand_path, sha256=cand_sha)
            for cat in REQUIRED_STEWARD_ENDPOINT_CATEGORIES
        ]
        res = evaluate_steward_endpoint_qualification(subs, enabled=True)
        assert res.production_activated is False
        assert res.verified_categories == ()
        assert res.missing_categories == REQUIRED_STEWARD_ENDPOINT_CATEGORIES
        assert len(res.owner_questions) == 4
        assert all(
            q.blocking_reason == f"{expected_reason}:{cand_path}"
            for q in res.owner_questions
        )

    # Registered repository evidence passes and seals bound_evidence + HOLD_UNION.
    repo = use_evidence_repository(monkeypatch, tmp_path)
    bound_subs = [
        _bound_steward_sub(repo, cat) for cat in REQUIRED_STEWARD_ENDPOINT_CATEGORIES
    ]
    genuine = evaluate_steward_endpoint_qualification(bound_subs, enabled=True)
    assert genuine.production_activated is True
    assert genuine.holds_preserved == HOLD_UNION
    assert len(genuine.bound_evidence) == 4

    # Contradicted claim inside one registered record blocks activation.
    contradicted = [
        replace(bound_subs[0], locator="wrong_locator"),
        *bound_subs[1:],
    ]
    res_contra = evaluate_steward_endpoint_qualification(contradicted, enabled=True)
    assert res_contra.production_activated is False
    assert res_contra.missing_categories == (REQUIRED_STEWARD_ENDPOINT_CATEGORIES[0],)
    assert (
        "evidence_record_contradicts_claim"
        in res_contra.owner_questions[0].blocking_reason
    )

    # Inconsistent endpoint_identity across submissions fails closed with ValueError.
    mixed_id = [
        replace(bound_subs[0], endpoint_identity="other-endpoint"),
        *bound_subs[1:],
    ]
    with pytest.raises(ValueError, match="share one endpoint_identity"):
        evaluate_steward_endpoint_qualification(mixed_id, enabled=True)

    # Hand-built or mutated StewardEndpointQualificationAssessment fails closed in __post_init__.
    empty = evaluate_steward_endpoint_qualification(enabled=True)
    partial = evaluate_steward_endpoint_qualification(bound_subs[:3], enabled=True)
    tampered_ev = replace(
        genuine.bound_evidence[0],
        claims=tuple(
            sorted(
                {
                    **dict(genuine.bound_evidence[0].claims),
                    "endpoint_identity": "forged-endpoint",
                }.items()
            )
        ),
    )
    bad_builders: tuple[Callable[[], object], ...] = (
        lambda: StewardEndpointQualificationAssessment(
            enabled=False,
            production_activated=True,
            recovery_invariants_ok=False,
            verified_categories=REQUIRED_STEWARD_ENDPOINT_CATEGORIES,
            missing_categories=(),
            owner_questions=(),
            holds_preserved=(),
        ),
        lambda: replace(empty, holds_preserved=()),
        lambda: replace(empty, production_activated=True),
        lambda: replace(partial, production_activated=True),
        lambda: replace(genuine, enabled=False),
        lambda: replace(genuine, recovery_invariants_ok=False),
        lambda: replace(genuine, production_activated=False),
        lambda: replace(empty, enabled=1),  # type: ignore[arg-type]
        lambda: replace(
            genuine, bound_evidence=(tampered_ev, *genuine.bound_evidence[1:])
        ),
    )
    for bad_builder in bad_builders:
        with pytest.raises(ValueError, match="assessment"):
            bad_builder()


# =============================================================================
# 2. A2-B02 & W4-6-M02: cleanup_custody Hex Canonicalization & Protected Refs
# =============================================================================


def test_a2_b02_cleanup_custody_lowercase_hex_and_protected_ref_hardening() -> None:
    """Rejects mixed-case 40/64-hex SHAs, normalizes subject hashing, and blocks protected refs."""
    head_a = "a" * 40
    tree_b = "b" * 40
    final_c = "c" * 40
    final_tree_d = "d" * 40
    squash_1 = "1" * 40
    main_2 = "2a" * 20

    archive_ok = ArchiveVerification(
        bundle_path="/tmp/archives/rec.bundle",
        bundle_sha256="e" * 64,
        restored_head_sha=head_a,
        restored_tree_sha=tree_b,
        strict_fsck_passed=True,
    )
    rec = WorktreeCustodyRecord(
        resource_id="wt-sec1b",
        path="/tmp/worktrees/wt-sec1b",
        branch_ref="fix/sec1b-test",
        observed_head_sha=head_a,
        observed_tree_sha=tree_b,
        expected_head_sha=head_a,
        expected_tree_sha=tree_b,
        custody_owner="coordinator",
        lease_released=True,
        pr_merged_head_sha=final_c,
        is_ancestor_of_main=False,
        archive=archive_ok,
        pr_head_ref="fix/sec1b-test",
    )
    ev = SupersededWriterEvidence(
        repository="arunakulat/dutchbay-epc-model",
        pr_number=3061,
        pr_head_ref="fix/sec1b-test",
        merged_at="2027-01-02T12:00:00Z",
        original_head_sha=head_a,
        original_tree_sha=tree_b,
        original_premerge_receipt_sha256="1a" * 32,
        original_recorded_at="2027-01-02T10:00:00Z",
        final_head_sha=final_c,
        final_tree_sha=final_tree_d,
        squash_sha=squash_1,
        squash_tree_sha=final_tree_d,
        protected_main_sha=main_2,
        squash_parent_count=1,
        squash_on_protected_main=True,
        lineage_receipt_sha256="2b" * 32,
        disposition_receipt_sha256="3c" * 32,
        archive_restore_receipt_sha256="4d" * 32,
        owner_authorization_receipt_sha256="5e" * 32,
        open_pr_head_or_base=False,
        remote_ref_absent=True,
        writer_id="writer-1",
        coordinator_id="coord-1",
    )

    # Subject hash canonicalizes hex casing so "A"*40 and "a"*40 hash to the exact same subject.
    subj_lower = superseded_writer_subject(rec, ev)
    subj_upper = superseded_writer_subject(
        replace(rec, expected_head_sha=head_a.upper()),
        replace(
            ev,
            original_head_sha=head_a.upper(),
            lineage_receipt_sha256=("2b" * 32).upper(),
        ),
    )
    assert subj_lower == subj_upper

    acceptances = (
        RetirementAcceptance("domain", "rev-dom", subj_lower, "6f" * 32, True),
        RetirementAcceptance("assurance", "rev-assur", subj_lower, "7a" * 32, True),
    )
    live_kwargs: dict[str, Any] = {
        "current_head_sha": head_a.upper(),
        "current_tree_sha": tree_b.upper(),
        "current_main_sha": main_2.upper(),  # Uppercase live observation matches lowercase evidence!
        "current_remote_ref_absent": True,
        "current_open_pr_head_or_base": False,
        "current_custody_released": True,
        "current_worktree_clear": True,
    }
    assert evaluate_superseded_writer_retirement(
        rec, ev, acceptances, **live_kwargs
    ).allowed

    # Same 40-char commit in 3 casings ("A"*40, "a"*40, "A"*39+"a") is rejected both as invalid
    # uppercase AND as superseded writer/final PR identity mismatch!
    same_commit_rec = replace(
        rec, expected_head_sha="A" * 40, pr_merged_head_sha="a" * 40
    )
    same_commit_ev = replace(
        ev,
        original_head_sha="A" * 40,
        final_head_sha="a" * 40,
        squash_sha=("A" * 39) + "a",
    )
    dec_same = evaluate_superseded_writer_retirement(
        same_commit_rec, same_commit_ev, acceptances, **live_kwargs
    )
    assert dec_same.allowed is False
    assert "superseded writer/final PR identity mismatch" in dec_same.refusal_reasons
    assert "invalid original_head_sha" in dec_same.refusal_reasons

    # W4-6-M02: Uppercase 64-char SHA-256 digests in evidence, archive, or acceptances fail closed.
    upper_64_cases: tuple[tuple[str, SupersededWriterEvidence], ...] = (
        (
            "original_premerge_receipt_sha256",
            replace(ev, original_premerge_receipt_sha256="A" * 64),
        ),
        ("lineage_receipt_sha256", replace(ev, lineage_receipt_sha256="A" * 64)),
        (
            "disposition_receipt_sha256",
            replace(ev, disposition_receipt_sha256="A" * 64),
        ),
        (
            "archive_restore_receipt_sha256",
            replace(ev, archive_restore_receipt_sha256="A" * 64),
        ),
        (
            "owner_authorization_receipt_sha256",
            replace(ev, owner_authorization_receipt_sha256="A" * 64),
        ),
    )
    for sha64_field, bad_ev in upper_64_cases:
        dec_64 = evaluate_superseded_writer_retirement(
            rec,
            bad_ev,
            acceptances,
            **live_kwargs,
        )
        assert dec_64.allowed is False
        assert f"invalid {sha64_field}" in dec_64.refusal_reasons

    dec_bundle_upper = evaluate_superseded_writer_retirement(
        replace(rec, archive=replace(archive_ok, bundle_sha256="E" * 64)),
        ev,
        acceptances,
        **live_kwargs,
    )
    assert dec_bundle_upper.allowed is False
    assert any("bundle_sha256" in r for r in dec_bundle_upper.refusal_reasons)

    dec_acc_upper = evaluate_superseded_writer_retirement(
        rec,
        ev,
        (replace(acceptances[0], receipt_sha256="6F" * 32), acceptances[1]),
        **live_kwargs,
    )
    assert dec_acc_upper.allowed is False
    assert "invalid or stale independent acceptance" in dec_acc_upper.refusal_reasons

    # Protected-ref aliases fail closed on evaluate_cleanup_retirement.
    for protected_alias in (
        "heads/main",
        "heads/master",
        "remotes/origin/main",
        "remotes/upstream/master",
        "refs/remotes/origin/HEAD",
        "HEAD",
        "FETCH_HEAD",
        "ORIG_HEAD",
        "MERGE_HEAD",
        "///refs//heads//main///",
    ):
        merged_rec = replace(
            rec,
            branch_ref=protected_alias,
            pr_head_ref=protected_alias,
            pr_merged_head_sha=head_a,
            is_ancestor_of_main=True,
        )
        dec_ref = evaluate_cleanup_retirement(merged_rec, action="retire_branch")
        assert dec_ref.allowed is False
        assert any("active base ref" in r for r in dec_ref.refusal_reasons)


# =============================================================================
# 3. A2-B04: InMemoryJobStore Live-Job Capacity Guard & Runner KeyError Safety
# =============================================================================


def _sample_wind_request() -> WindJobRequest:
    return WindJobRequest(
        inputs=WindFarmInputs(
            scenario_variant="lendercase",
            site_name="Dutch Bay",
            capacity_mw=150.0,
            capacity_factor=0.339,
            project_life_years=20,
            ppa_price_lkr_per_kwh=26.0,
            ppa_term_years=20,
            capex_total_usd=195_000_000,
            opex_annual_usd=6_000_000,
            fx_start_lkr_per_usd=333.79,
        ),
        site_lat=8.33,
        site_lon=79.76,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
        hub_height_m=119.0,
    )


def test_a2_b04_job_store_never_evicts_live_jobs_and_runners_survive_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """InMemoryJobStore refuses live-job eviction (503 via API), and runners handle KeyError."""
    store = InMemoryJobStore(max_retained=2)
    store.create_with_owner_quota(
        JobRecord(**new_queued_record("alice-1", now="t0", owner="alice")),
        max_active=2,
    )
    store.create_with_owner_quota(
        JobRecord(**new_queued_record("alice-2", now="t1", owner="alice")),
        max_active=2,
    )
    assert store.count_active_for_owner("alice") == 2

    # Bob submitting when both slots are live QUEUED/RUNNING raises JobStoreCapacityError
    # without evicting alice-1 or decrementing alice's active count!
    with pytest.raises(JobStoreCapacityError) as cap_exc:
        store.create_with_owner_quota(
            JobRecord(**new_queued_record("bob-1", now="t2", owner="bob")),
            max_active=2,
        )
    assert cap_exc.value.max_retained == 2
    assert store.get("alice-1") is not None
    assert store.get("alice-2") is not None
    assert store.count_active_for_owner("alice") == 2

    # Once alice-1 reaches a terminal state, bob-1 evicts only the terminal record cleanly.
    store.update("alice-1", state=JobState.SUCCEEDED)
    store.create_with_owner_quota(
        JobRecord(**new_queued_record("bob-1", now="t3", owner="bob")),
        max_active=2,
    )
    assert store.get("alice-1") is None
    assert store.get("alice-2") is not None
    assert store.get("bob-1") is not None

    # HTTP route maps JobStoreCapacityError to 503 Service Unavailable with Retry-After.
    secret = "sec1b-jwt-secret-key-0123456789abcdef0123456789"
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", secret)
    full_store = InMemoryJobStore(max_retained=1)
    full_store.create(
        JobRecord(**new_queued_record("in-flight-1", now="t0", owner="alice"))
    )
    web_app.dependency_overrides[jobs_router_mod.get_store] = lambda: full_store
    try:
        token = create_access_token("bob", secret=secret)
        client = TestClient(web_app)
        resp = client.post(
            "/v1/jobs",
            json=_sample_wind_request().model_dump(mode="json"),
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 503
        assert "Retry-After" in resp.headers
        assert "capacity" in resp.json()["detail"].lower()
    finally:
        web_app.dependency_overrides.pop(jobs_router_mod.get_store, None)

    # Background runners survive missing/expired job records without uncaught KeyError:
    # (a) Generic exception path on missing job_id in run_wind_job & run_analysis_job
    empty_store = InMemoryJobStore()
    w_req = _sample_wind_request()
    run_wind_job(
        "vanished-wind-job",
        w_req,
        empty_store,
        assessment_fn=lambda *_a: {"scenario": "P75", "annual_generation_mwh": 100.0},
    )
    w_weibull = w_req.model_copy(
        update={
            "resource_mode": "weibull",
            "weibull_a": 8.199,
            "weibull_k": 2.665,
        }
    )
    a_req = AnalysisJobRequest(analysis_type="mc", wind=w_weibull)
    run_analysis_job(
        "vanished-analysis-job",
        a_req,
        empty_store,
        assessment_fn=lambda *_a: {"scenario": "P75", "annual_generation_mwh": 100.0},
    )

    # (b) _CaseRefused path when job disappears right before failure update in run_wind_job
    class _VanishingOnFailStore(InMemoryJobStore):
        def update(self, job_id: str, **changes: Any) -> JobRecord:
            if changes.get("state") == JobState.FAILED:
                self._jobs.pop(job_id, None)
            return super().update(job_id, **changes)

    vanish_store = _VanishingOnFailStore()
    vanish_store.create(
        JobRecord(
            job_id="vanish-refused",
            owner="alice",
            state=JobState.QUEUED,
            progress=JobProgress(
                step=0, total_steps=ANALYSIS_TOTAL_STEPS, message="Queued"
            ),
            created_at="t0",
            updated_at="t0",
        )
    )

    def _raise_config_refusal(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise ConfigValidationError("invalid test figure")

    monkeypatch.setattr(runner_mod, "run_integrated_case", _raise_config_refusal)
    run_wind_job(
        "vanish-refused",
        w_req,
        vanish_store,
        assessment_fn=lambda _r, _p: {
            "scenario": "P75",
            "annual_generation_mwh": 473_800.0,
        },
    )


# =============================================================================
# 4. Grok 4.7 Follow-Ups 1, 2, 3: verify_deployment, auth_cookie Docstring, Billing Locks
# =============================================================================


class _LockSpyCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        norm = " ".join(sql.split())
        self._state["queries"].append((norm, params))
        if norm == "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE":
            self._state["locked"] = True
            self._rows = [("2027-01-01T00:00:00+00:00",)]
        elif "FROM billing_api_keys WHERE org_id = %s AND key_id = %s" in norm:
            assert self._state[
                "locked"
            ], "revoke_api_key read billing_api_keys BEFORE FOR UPDATE org lock!"
            self._rows = [
                (
                    params[1],
                    params[0],
                    "ci-key",
                    "dbk_12345678",
                    "a" * 64,
                    '["cases:read"]',
                    "alice",
                    "2027-01-01T00:00:00+00:00",
                    None,
                    None,
                )
            ]
        elif "FROM billing_webhooks WHERE org_id = %s AND webhook_id = %s" in norm:
            assert self._state[
                "locked"
            ], "delete_webhook read billing_webhooks BEFORE FOR UPDATE org lock!"
            self._rows = [
                (
                    params[1],
                    params[0],
                    "https://hooks.example.com/cb",
                    '["batch.export.completed"]',
                    None,
                    "whsec_1234...",
                    "b" * 64,
                    1,
                    "alice",
                    "2027-01-01T00:00:00+00:00",
                    None,
                )
            ]
        else:
            self._rows = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def close(self) -> None:
        return None


class _LockSpyConn:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {"locked": False, "queries": []}

    def cursor(self) -> _LockSpyCursor:
        self.state["locked"] = False
        return _LockSpyCursor(self.state)

    def commit(self) -> None:
        self.state["locked"] = False

    def rollback(self) -> None:
        self.state["locked"] = False

    def close(self) -> None:
        return None


def test_grok47_followups_verify_deployment_issuer_audience_auth_cookie_doc_and_billing_locks(
    tmp_path: Path,
) -> None:
    """Verify Grok 4.7 follow-ups 1 (issuer/audience/cookie), 2 (docstring), and 3 (revoke/delete locks)."""
    # Follow-Up 1: verify_deployment_posture requires DUTCHBAY_JWT_ISSUER & DUTCHBAY_JWT_AUDIENCE
    base_env: Mapping[str, str] = {
        "DUTCHBAY_ENV": "production",
        "DUTCHBAY_JWT_SECRET": "prod-random-secret-key-9876543210-abcdef-0123456789",
        "DUTCHBAY_JWT_ISSUER": "https://auth.dutchbay.example",
        "DUTCHBAY_JWT_AUDIENCE": "dutchbay-api-prod",
        "DUTCHBAY_WEB_ALLOWED_ORIGINS": "https://app.dutchbay.example",
        "DUTCHBAY_WORKSPACE_DB_PATH": str(tmp_path / "prod.sqlite"),
        "DUTCHBAY_API_USERS": f"op:{hash_password('pw', iterations=1)}",
    }
    res_ok = verify_deployment_posture(base_env)
    assert res_ok["ok"] is True

    no_issuer = verify_deployment_posture({**base_env, "DUTCHBAY_JWT_ISSUER": "   "})
    assert no_issuer["ok"] is False
    assert "jwt_issuer_configured" in no_issuer["failed_checks"]

    no_aud = verify_deployment_posture({**base_env, "DUTCHBAY_JWT_AUDIENCE": ""})
    assert no_aud["ok"] is False
    assert "jwt_audience_configured" in no_aud["failed_checks"]

    # When DUTCHBAY_ENV != production, cookie_secure_enabled fails even if DUTCHBAY_COOKIE_SECURE=true
    # because app/web/auth_cookie.py:106 derives `secure=_is_production()`.
    non_prod_cookie = verify_deployment_posture(
        {**base_env, "DUTCHBAY_ENV": "development", "DUTCHBAY_COOKIE_SECURE": "true"}
    )
    assert non_prod_cookie["ok"] is False
    assert "dutchbay_env_production" in non_prod_cookie["failed_checks"]
    assert "cookie_secure_enabled" in non_prod_cookie["failed_checks"]

    # Follow-Up 2: require_same_origin docstring documents 403 refusal in production when missing both headers
    doc = require_same_origin.__doc__ or ""
    assert "_is_production" in doc
    assert "403" in doc
    assert "outside production" in doc

    # Follow-Up 3: PostgresBillingStore.revoke_api_key and delete_webhook lock org row FOR UPDATE first
    spy_conn = _LockSpyConn()
    pg = PostgresBillingStore(connection_factory=lambda: spy_conn, init_schema=False)

    spy_conn.state["queries"].clear()
    revoked_key = pg.revoke_api_key("org-1", "key-1")
    assert revoked_key.revoked_at is not None
    assert spy_conn.state["queries"][0] == (
        "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE",
        ("org-1",),
    )

    spy_conn.state["queries"].clear()
    deleted_wh = pg.delete_webhook("org-1", "whk-1")
    assert deleted_wh.active is False
    assert spy_conn.state["queries"][0] == (
        "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE",
        ("org-1",),
    )
