"""Versioned REST router for commercial org quotas, pack credits, API keys, webhooks & batch exports (#3058)."""

from __future__ import annotations

import json
import threading
from typing import Annotated, Callable, Optional, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    model_validator,
)

from api.request_limits import LimitedSettings
from app.api.auth import get_current_subject
from app.api.workspaces_router import _require_membership, get_workspace_store
from app.workspace.billing import (
    BatchExportManifest,
    BillingStore,
    BillingSummary,
    CreatedApiKey,
    CreatedWebhookSubscription,
    CreditLedgerEntry,
    ExportFormat,
    InsufficientCreditsError,
    QuotaExceededError,
    ScopedApiKey,
    WebhookSignatureTestResponse,
    WebhookSubscription,
    attach_billing_store,
    load_commercial_plans_catalog,
)
from app.workspace.models import WorkspaceRole
from app.workspace.store import (
    TenantIsolationError,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    WorkspaceStore,
)

router = APIRouter(tags=["commercial"])

_CATALOG = load_commercial_plans_catalog()
_MAX_ID_PARAM_LEN: int = 128  # arch01: API path identifier maximum string length
_MAX_SIGNATURE_HEADER_LEN: int = 256  # arch01: HMAC signature string maximum length
_MAX_SCOPE_TOKEN_LEN: int = 64  # arch01: API key scope identifier maximum length
_MAX_EVENT_NAME_LEN: int = 64  # arch01: webhook event identifier maximum length
_MAX_TIER_NAME_LEN: int = 64  # arch01: plan tier identifier maximum length

_billing_lock = threading.RLock()
_configured_billing_store: Optional[BillingStore] = None
_attached_workspace_store: Optional[WorkspaceStore] = None
_attached_billing_store: Optional[BillingStore] = None


def get_billing_store(
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
) -> BillingStore:
    """Return the active :class:`BillingStore` sharing ``ws_store``'s DB seam."""
    global _attached_workspace_store, _attached_billing_store
    with _billing_lock:
        if _configured_billing_store is not None:
            return _configured_billing_store
        if _attached_billing_store is None or _attached_workspace_store is not ws_store:
            _attached_billing_store = attach_billing_store(ws_store)
            _attached_workspace_store = ws_store
        return _attached_billing_store


def configure_billing_store(store: BillingStore) -> None:
    """Inject an explicit :class:`BillingStore` override (primarily for unit tests)."""
    global _configured_billing_store
    with _billing_lock:
        _configured_billing_store = store


def reset_billing_store() -> None:
    """Clear any cached or explicitly configured :class:`BillingStore`."""
    global _configured_billing_store, _attached_workspace_store, _attached_billing_store
    with _billing_lock:
        _configured_billing_store = None
        _attached_workspace_store = None
        _attached_billing_store = None


OrgIdPath = Annotated[str, Path(min_length=1, max_length=_MAX_ID_PARAM_LEN)]
ResourceIdPath = Annotated[str, Path(min_length=1, max_length=_MAX_ID_PARAM_LEN)]


class UpdatePlanTierRequest(BaseModel):
    """Request payload for ``PUT .../billing/tier``."""

    model_config = ConfigDict(extra="forbid")

    tier: str = Field(min_length=1, max_length=_MAX_TIER_NAME_LEN)
    grant_default_credits: StrictBool = False
    idempotency_key: Optional[str] = Field(
        default=None, min_length=1, max_length=_CATALOG.max_idempotency_key_length
    )


class GrantCreditsRequest(BaseModel):
    """Request payload for ``POST .../billing/credits/grant``."""

    model_config = ConfigDict(extra="forbid")

    amount: Optional[StrictInt] = Field(
        default=None, ge=1, le=_CATALOG.max_credit_delta
    )
    idempotency_key: Optional[str] = Field(
        default=None, min_length=1, max_length=_CATALOG.max_idempotency_key_length
    )
    reason: str = Field(
        default="manual_grant", min_length=1, max_length=_CATALOG.max_reason_length
    )


class DebitCreditsRequest(BaseModel):
    """Request payload for ``POST .../billing/credits/debit``."""

    model_config = ConfigDict(extra="forbid")

    amount: StrictInt = Field(ge=1, le=_CATALOG.max_credit_delta)
    idempotency_key: Optional[str] = Field(
        default=None, min_length=1, max_length=_CATALOG.max_idempotency_key_length
    )
    reason: str = Field(
        default="pack_debit", min_length=1, max_length=_CATALOG.max_reason_length
    )
    reference_id: Optional[str] = Field(
        default=None, min_length=1, max_length=_MAX_ID_PARAM_LEN
    )


class CreateApiKeyRequest(BaseModel):
    """Request payload for ``POST .../billing/api-keys``."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=_CATALOG.max_key_label_length)
    scopes: list[
        Annotated[str, Field(min_length=1, max_length=_MAX_SCOPE_TOKEN_LEN)]
    ] = Field(min_length=1, max_length=_CATALOG.max_scopes_per_key)
    expires_at: Optional[str] = Field(
        default=None, min_length=1, max_length=_MAX_ID_PARAM_LEN
    )


class CreateWebhookRequest(BaseModel):
    """Request payload for ``POST .../webhooks``."""

    model_config = ConfigDict(extra="forbid")

    target_url: str = Field(min_length=1, max_length=_CATALOG.max_webhook_url_length)
    events: list[
        Annotated[str, Field(min_length=1, max_length=_MAX_EVENT_NAME_LEN)]
    ] = Field(min_length=1, max_length=_CATALOG.max_events_per_webhook)
    description: Optional[str] = Field(
        default=None, min_length=1, max_length=_CATALOG.max_webhook_description_length
    )


class TestWebhookSignatureRequest(BaseModel):
    """Request payload for ``POST .../webhooks/{webhook_id}/test-signature``."""

    model_config = ConfigDict(extra="forbid")

    event_type: str = Field(
        default="case.revision.recorded",
        min_length=1,
        max_length=_MAX_EVENT_NAME_LEN,
    )
    timestamp_unix: Optional[StrictInt] = Field(
        default=None, ge=0, le=_CATALOG.max_webhook_timestamp_unix
    )
    event_payload: LimitedSettings = Field(default_factory=dict)
    candidate_signature: Optional[str] = Field(
        default=None, min_length=1, max_length=_MAX_SIGNATURE_HEADER_LEN
    )

    @model_validator(mode="after")
    def _validate_event_payload_size(self) -> "TestWebhookSignatureRequest":
        encoded = json.dumps(
            self.event_payload,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > _CATALOG.max_webhook_test_payload_bytes:
            raise ValueError(
                f"event_payload exceeds maximum serialized size ({_CATALOG.max_webhook_test_payload_bytes} bytes)"
            )
        return self


class CreateBatchExportRequest(BaseModel):
    """Request payload for ``POST .../exports``."""

    model_config = ConfigDict(extra="forbid")

    case_ids: list[
        Annotated[str, Field(min_length=1, max_length=_MAX_ID_PARAM_LEN)]
    ] = Field(min_length=1, max_length=_CATALOG.max_cases_per_export)
    export_format: ExportFormat = "bundle_manifest"
    idempotency_key: Optional[str] = Field(
        default=None, min_length=1, max_length=_CATALOG.max_idempotency_key_length
    )


_T = TypeVar("_T")


def _run_billing_op(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except InsufficientCreditsError as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=str(exc),
        ) from exc
    except QuotaExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except TenantIsolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except WorkspaceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except WorkspaceConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except (ValidationError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except WorkspaceError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Commercial billing operation failed",
        ) from exc


# --------------------------------------------------------------------------- #
# Billing Summary, Plan Tier & Atomic Pack-Credit Ledger Endpoints
# --------------------------------------------------------------------------- #


@router.get(
    "/workspaces/organizations/{org_id}/billing/summary",
    response_model=BillingSummary,
    operation_id="get_workspace_billing_summary",
)
def get_workspace_billing_summary(
    org_id: OrgIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> BillingSummary:
    """Return tier, quotas, credit balance, and active counts for ``org_id`` (``viewer``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.VIEWER)
    return _run_billing_op(lambda: billing_store.get_billing_summary(org_id))


@router.put(
    "/workspaces/organizations/{org_id}/billing/tier",
    response_model=BillingSummary,
    operation_id="set_workspace_billing_tier",
)
def set_workspace_billing_tier(
    org_id: OrgIdPath,
    payload: UpdatePlanTierRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> BillingSummary:
    """Update ``org_id``'s commercial plan tier (requires ``admin``+ role)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(
        lambda: billing_store.set_plan_tier(
            org_id,
            payload.tier,
            actor=subject,
            grant_default_credits=payload.grant_default_credits,
            idempotency_key=payload.idempotency_key,
        )
    )


@router.post(
    "/workspaces/organizations/{org_id}/billing/credits/grant",
    response_model=CreditLedgerEntry,
    status_code=status.HTTP_201_CREATED,
    operation_id="grant_workspace_pack_credits",
)
def grant_workspace_pack_credits(
    org_id: OrgIdPath,
    payload: GrantCreditsRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> CreditLedgerEntry:
    """Grant pack credits to ``org_id`` idempotently (requires ``admin``+ role)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(
        lambda: billing_store.grant_credits(
            org_id,
            amount=payload.amount,
            actor=subject,
            reason=payload.reason,
            idempotency_key=payload.idempotency_key,
        )
    )


@router.post(
    "/workspaces/organizations/{org_id}/billing/credits/debit",
    response_model=CreditLedgerEntry,
    status_code=status.HTTP_201_CREATED,
    operation_id="debit_workspace_pack_credits",
)
def debit_workspace_pack_credits(
    org_id: OrgIdPath,
    payload: DebitCreditsRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> CreditLedgerEntry:
    """Atomically debit pack credits from ``org_id`` (``analyst``+; 402 overdraft, 429 quota)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ANALYST)
    return _run_billing_op(
        lambda: billing_store.debit_credits(
            org_id,
            amount=payload.amount,
            actor=subject,
            reason=payload.reason,
            idempotency_key=payload.idempotency_key,
            reference_id=payload.reference_id,
        )
    )


@router.get(
    "/workspaces/organizations/{org_id}/billing/ledger",
    response_model=list[CreditLedgerEntry],
    operation_id="list_workspace_credit_ledger",
)
def list_workspace_credit_ledger(
    org_id: OrgIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
    limit: Annotated[Optional[int], Query(ge=1, le=_CATALOG.max_list_limit)] = None,
) -> list[CreditLedgerEntry]:
    """List append-only pack-credit ledger entries for ``org_id`` (``viewer``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.VIEWER)
    return _run_billing_op(
        lambda: billing_store.list_credit_ledger(org_id, limit=limit)
    )


# --------------------------------------------------------------------------- #
# Scoped API Keys (SHA-256 hashed; plaintext returned once on creation)
# --------------------------------------------------------------------------- #


@router.post(
    "/workspaces/organizations/{org_id}/billing/api-keys",
    response_model=CreatedApiKey,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_api_key",
)
def create_workspace_api_key(
    org_id: OrgIdPath,
    payload: CreateApiKeyRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> CreatedApiKey:
    """Issue a scoped ``dbay_live_<prefix>_<secret>`` API key (``admin``+; one-time secret)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(
        lambda: billing_store.create_api_key(
            org_id,
            label=payload.label,
            scopes=payload.scopes,
            created_by=subject,
            expires_at=payload.expires_at,
        )
    )


@router.get(
    "/workspaces/organizations/{org_id}/billing/api-keys",
    response_model=list[ScopedApiKey],
    operation_id="list_workspace_api_keys",
)
def list_workspace_api_keys(
    org_id: OrgIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> list[ScopedApiKey]:
    """List scoped API keys for ``org_id`` without plaintext secrets (``admin``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(lambda: billing_store.list_api_keys(org_id))


@router.delete(
    "/workspaces/organizations/{org_id}/billing/api-keys/{key_id}",
    response_model=ScopedApiKey,
    operation_id="revoke_workspace_api_key",
)
def revoke_workspace_api_key(
    org_id: OrgIdPath,
    key_id: ResourceIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> ScopedApiKey:
    """Revoke ``key_id`` in ``org_id`` immediately (requires ``admin``+ role)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(lambda: billing_store.revoke_api_key(org_id, key_id))


# --------------------------------------------------------------------------- #
# SSRF-Safe HMAC-SHA256 Webhook Subscriptions
# --------------------------------------------------------------------------- #


@router.post(
    "/workspaces/organizations/{org_id}/webhooks",
    response_model=CreatedWebhookSubscription,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_webhook",
)
def create_workspace_webhook(
    org_id: OrgIdPath,
    payload: CreateWebhookRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> CreatedWebhookSubscription:
    """Register an SSRF-validated HTTPS HMAC-SHA256 webhook subscription (``admin``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(
        lambda: billing_store.create_webhook(
            org_id,
            target_url=payload.target_url,
            events=payload.events,
            created_by=subject,
            description=payload.description,
        )
    )


@router.get(
    "/workspaces/organizations/{org_id}/webhooks",
    response_model=list[WebhookSubscription],
    operation_id="list_workspace_webhooks",
)
def list_workspace_webhooks(
    org_id: OrgIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> list[WebhookSubscription]:
    """List webhook subscriptions for ``org_id`` without plaintext signing secrets (``admin``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(lambda: billing_store.list_webhooks(org_id))


@router.delete(
    "/workspaces/organizations/{org_id}/webhooks/{webhook_id}",
    response_model=WebhookSubscription,
    operation_id="delete_workspace_webhook",
)
def delete_workspace_webhook(
    org_id: OrgIdPath,
    webhook_id: ResourceIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> WebhookSubscription:
    """Deactivate ``webhook_id`` in ``org_id`` (requires ``admin``+ role)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(lambda: billing_store.delete_webhook(org_id, webhook_id))


@router.post(
    "/workspaces/organizations/{org_id}/webhooks/{webhook_id}/test-signature",
    response_model=WebhookSignatureTestResponse,
    operation_id="test_workspace_webhook_signature",
)
def test_workspace_webhook_signature(
    org_id: OrgIdPath,
    webhook_id: ResourceIdPath,
    payload: TestWebhookSignatureRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> WebhookSignatureTestResponse:
    """Run deterministic local HMAC-SHA256 signature verification (``admin``+; zero outbound HTTP)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ADMIN)
    return _run_billing_op(
        lambda: billing_store.test_webhook_signature(
            org_id,
            webhook_id,
            event_type=payload.event_type,
            event_payload=payload.event_payload,
            timestamp_unix=payload.timestamp_unix,
            candidate_signature=payload.candidate_signature,
        )
    )


# --------------------------------------------------------------------------- #
# Batch Export Job Manifests (atomic credit debit + HOLD_UNION / VERSION stamp)
# --------------------------------------------------------------------------- #


@router.post(
    "/workspaces/organizations/{org_id}/exports",
    response_model=BatchExportManifest,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_workspace_batch_export",
)
def create_workspace_batch_export(
    org_id: OrgIdPath,
    payload: CreateBatchExportRequest,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> BatchExportManifest:
    """Atomically debit pack credits and record an immutable batch export manifest (``analyst``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.ANALYST)
    return _run_billing_op(
        lambda: billing_store.create_batch_export(
            org_id,
            case_ids=payload.case_ids,
            export_format=payload.export_format,
            created_by=subject,
            idempotency_key=payload.idempotency_key,
        )
    )


@router.get(
    "/workspaces/organizations/{org_id}/exports",
    response_model=list[BatchExportManifest],
    operation_id="list_workspace_batch_exports",
)
def list_workspace_batch_exports(
    org_id: OrgIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> list[BatchExportManifest]:
    """List immutable batch export manifests for ``org_id`` (``viewer``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.VIEWER)
    return _run_billing_op(lambda: billing_store.list_batch_exports(org_id))


@router.get(
    "/workspaces/organizations/{org_id}/exports/{export_id}",
    response_model=BatchExportManifest,
    operation_id="get_workspace_batch_export",
)
def get_workspace_batch_export(
    org_id: OrgIdPath,
    export_id: ResourceIdPath,
    subject: Annotated[str, Depends(get_current_subject)],
    ws_store: Annotated[WorkspaceStore, Depends(get_workspace_store)],
    billing_store: Annotated[BillingStore, Depends(get_billing_store)],
) -> BatchExportManifest:
    """Fetch a single batch export manifest scoped to ``org_id`` (``viewer``+)."""
    _require_membership(ws_store, org_id, subject, WorkspaceRole.VIEWER)
    manifest = _run_billing_op(
        lambda: billing_store.get_batch_export(org_id, export_id)
    )
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"BatchExportManifest {export_id!r} not found",
        )
    return manifest


__all__ = [
    "CreateApiKeyRequest",
    "CreateBatchExportRequest",
    "CreateWebhookRequest",
    "DebitCreditsRequest",
    "GrantCreditsRequest",
    "TestWebhookSignatureRequest",
    "UpdatePlanTierRequest",
    "configure_billing_store",
    "create_workspace_api_key",
    "create_workspace_batch_export",
    "create_workspace_webhook",
    "debit_workspace_pack_credits",
    "delete_workspace_webhook",
    "get_billing_store",
    "get_workspace_batch_export",
    "get_workspace_billing_summary",
    "grant_workspace_pack_credits",
    "list_workspace_api_keys",
    "list_workspace_batch_exports",
    "list_workspace_credit_ledger",
    "list_workspace_webhooks",
    "reset_billing_store",
    "revoke_workspace_api_key",
    "router",
    "set_workspace_billing_tier",
    "test_workspace_webhook_signature",
]
