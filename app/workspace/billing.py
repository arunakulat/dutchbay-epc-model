"""Commercial org quotas, atomic pack-credit ledger, API keys, webhooks & batch exports (#3058)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import (
    Any,
    Callable,
    Iterator,
    Literal,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Union,
    runtime_checkable,
)

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)
from app.workspace.postgres_store import PostgresWorkspaceStore, connect_postgres
from app.workspace.store import (
    DDL_STATEMENTS,
    SqliteWorkspaceStore,
    WorkspaceConflictError,
    WorkspaceError,
    WorkspaceNotFoundError,
    _is_integrity_error,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_COMMERCIAL_PLANS_PATH = _REPO_ROOT / "conf" / "commercial_plans.yaml"
_VERSION_FILE_PATH = _REPO_ROOT / "VERSION"
COMMERCIAL_PLANS_SCHEMA = "dutchbay.commercial_plans.v1"

BILLING_SCHEMA_VERSION: int = 1  # arch01: commercial billing schema migration version
_SHA256_DIGEST_BYTES: int = 32  # arch01: SHA-256 digest width in bytes
_AEAD_NONCE_BYTES: int = 16  # arch01: 128-bit random nonce width in bytes
_COUNTER_WIDTH_BYTES: int = 8  # arch01: 64-bit big-endian stream block counter width
_IPV4_OCTET_BYTES: int = 4  # arch01: IPv4 packed address width in octets
_BITS_PER_HEX_CHAR: int = 4  # arch01: 4 bits per hexadecimal character
_BITS_PER_BYTE: int = 8  # arch01: 8 bits per byte
_ASCII_PRINTABLE_MIN: int = (
    0x21  # arch01: ASCII printable bounds (minimum non-whitespace codepoint)
)
_ASCII_PRINTABLE_MAX: int = (
    0x7E  # arch01: ASCII printable bounds (maximum printable codepoint)
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BILLING_MONTH_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HEX_LITERAL_RE = re.compile(r"^0x[0-9a-f]+$")
_API_KEY_TOKEN_RE = re.compile(r"^([a-z0-9]+_[a-z0-9]+)_([0-9a-f]+)_([0-9a-f]+)$")
_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")
_CGNAT_SHARED_NET = ipaddress.IPv4Network("100.64.0.0/10")

_BLOCKED_EXACT_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)
_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
    ".arpa",
    ".intranet",
    ".corp",
    ".lan",
)

_EPHEMERAL_WEBHOOK_KEY: bytes = secrets.token_bytes(_SHA256_DIGEST_BYTES)
_PRODUCTION_ENV_VALUES = frozenset({"production", "prod"})
_INSECURE_WEBHOOK_KEY_VALUES = frozenset(
    {
        "changeme",
        "change-me",
        "changethis",
        "secret",
        "secretkey",
        "secret-key",
        "password",
        "dev",
        "development",
        "test",
        "testing",
        "default",
        "insecure",
        "please-change",
        "your-secret-here",
        "your-256-bit-secret",
    }
)


def _is_production_env() -> bool:
    """Return ``True`` when ``DUTCHBAY_ENV`` selects hardened production posture (#858)."""
    return os.environ.get("DUTCHBAY_ENV", "").strip().lower() in _PRODUCTION_ENV_VALUES


class InsufficientCreditsError(WorkspaceError):
    """Raised when an atomic pack-credit debit exceeds the organization's balance (HTTP 402)."""


class QuotaExceededError(WorkspaceError):
    """Raised when an operation breaches the organization's active plan-tier quota (HTTP 429)."""


class PlanTier(str, Enum):
    """Supported commercial subscription tiers loaded from ``conf/commercial_plans.yaml``."""

    SCREENING_FREE = "screening_free"
    ENTERPRISE = "enterprise"
    INSTITUTIONAL = "institutional"


ExportFormat = Literal["json", "csv", "bundle_manifest"]
LedgerEntryKind = Literal["grant", "debit"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_utc_datetime(timestamp_iso: str, field_name: str) -> datetime:
    stripped = _require_non_empty(timestamp_iso, field_name)
    dt = datetime.fromisoformat(stripped)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError(f"{field_name} timestamp out of supported UTC range") from exc


def _billing_month_from_iso(timestamp_iso: str) -> str:
    return _parse_utc_datetime(timestamp_iso, "timestamp_iso").strftime("%Y-%m")


def _require_non_empty(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must be a non-empty string")
    return stripped


def _require_iso_timestamp(value: str, field_name: str) -> str:
    stripped = _require_non_empty(value, field_name)
    _parse_utc_datetime(stripped, field_name)
    return stripped


def _require_strict_int(
    value: Any, field_name: str, *, minimum: Optional[int] = None
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"{field_name} must be a strict integer, not {type(value).__name__}"
        )
    if minimum is not None and value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum} (got {value})")
    return int(value)


def _require_strict_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(
            f"{field_name} must be a strict bool, not {type(value).__name__}"
        )
    return value


def read_engine_version(version_path: Path = _VERSION_FILE_PATH) -> str:
    """Read the canonical repository ``VERSION`` string fail-closed."""
    raw = version_path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Engine VERSION file {version_path} is empty")
    return raw


class PlanTierSpec(BaseModel):
    """Quota and default-grant specification for one commercial plan tier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tier: PlanTier
    display_name: str
    default_credit_grant: int
    monthly_pack_credit_quota: int
    monthly_export_job_quota: int
    max_active_api_keys: int
    max_active_webhooks: int

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return _require_non_empty(value, "display_name")

    @field_validator(
        "default_credit_grant",
        "monthly_pack_credit_quota",
        "monthly_export_job_quota",
        "max_active_api_keys",
        "max_active_webhooks",
        mode="before",
    )
    @classmethod
    def _validate_non_negative_ints(cls, value: Any, info: Any) -> int:
        return _require_strict_int(value, str(info.field_name), minimum=0)


class CommercialPlansCatalog(BaseModel):
    """Validated config-first commercial plan catalog loaded from ``conf/commercial_plans.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: str
    default_tier: PlanTier
    sqlite_busy_timeout_ms: int
    key_namespace: str
    key_prefix_hex_chars: int
    key_secret_token_bytes: int
    max_scopes_per_key: int
    max_key_label_length: int
    allowed_scopes: tuple[str, ...]
    webhook_secret_prefix: str
    webhook_secret_token_bytes: int
    webhook_secret_preview_chars: int
    webhook_signature_version: str
    min_webhook_master_key_length: int
    max_webhook_timestamp_unix: int
    max_webhook_test_payload_bytes: int
    allowed_https_ports: tuple[int, ...]
    max_webhook_url_length: int
    max_webhook_description_length: int
    max_events_per_webhook: int
    allowed_webhook_events: tuple[str, ...]
    credits_per_exported_case: int
    max_cases_per_export: int
    allowed_export_formats: tuple[str, ...]
    max_credit_delta: int
    max_reason_length: int
    max_idempotency_key_length: int
    default_list_limit: int
    max_list_limit: int
    tiers: dict[PlanTier, PlanTierSpec]

    def tier_spec(self, tier: Union[PlanTier, str]) -> PlanTierSpec:
        """Resolve ``tier`` strictly against configured plan tiers."""
        try:
            resolved = tier if isinstance(tier, PlanTier) else PlanTier(str(tier))
        except ValueError as exc:
            allowed = ", ".join(t.value for t in self.tiers)
            raise ValueError(f"Unknown plan tier {tier!r}; allowed: {allowed}") from exc
        spec = self.tiers.get(resolved)
        if spec is None:
            raise ValueError(
                f"Plan tier {resolved.value!r} is not configured in catalog"
            )
        return spec


_catalog_lock = threading.RLock()
_catalog_cache: dict[tuple[str, int], CommercialPlansCatalog] = {}


def load_commercial_plans_catalog(
    path: Path = DEFAULT_COMMERCIAL_PLANS_PATH,
) -> CommercialPlansCatalog:
    """Load and strictly validate ``conf/commercial_plans.yaml`` (cached by path + mtime)."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    cache_key = (str(resolved), int(stat.st_mtime_ns))
    with _catalog_lock:
        cached = _catalog_cache.get(cache_key)
        if cached is not None:
            return cached

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != COMMERCIAL_PLANS_SCHEMA:
        raise ValueError(f"{resolved}: schema must equal {COMMERCIAL_PLANS_SCHEMA!r}")

    api_keys = raw.get("api_keys")
    webhooks = raw.get("webhooks")
    exports = raw.get("exports")
    ledger = raw.get("ledger")
    tiers_raw = raw.get("tiers")
    if (
        not isinstance(api_keys, Mapping)
        or not isinstance(webhooks, Mapping)
        or not isinstance(exports, Mapping)
        or not isinstance(ledger, Mapping)
        or not isinstance(tiers_raw, Mapping)
    ):
        raise ValueError(
            f"{resolved}: must declare mappings for api_keys, webhooks, exports, ledger, and tiers"
        )

    tiers: dict[PlanTier, PlanTierSpec] = {}
    for tier_key, tier_val in tiers_raw.items():
        if not isinstance(tier_val, Mapping):
            raise ValueError(f"{resolved}: tier {tier_key!r} must be a mapping")
        tier_enum = PlanTier(str(tier_key))
        tiers[tier_enum] = PlanTierSpec(tier=tier_enum, **dict(tier_val))

    default_tier = PlanTier(str(raw.get("default_tier")))
    if default_tier not in tiers:
        raise ValueError(
            f"{resolved}: default_tier {default_tier.value!r} missing from tiers"
        )

    prefix_hex_chars = _require_strict_int(
        api_keys.get("prefix_hex_chars"), "api_keys.prefix_hex_chars", minimum=2
    )
    if (prefix_hex_chars * _BITS_PER_HEX_CHAR) % _BITS_PER_BYTE != 0:
        raise ValueError("api_keys.prefix_hex_chars must be an even integer")

    ports_raw = webhooks.get("allowed_https_ports")
    if (
        not isinstance(ports_raw, Sequence)
        or isinstance(ports_raw, (str, bytes))
        or not ports_raw
    ):
        raise ValueError(
            "webhooks.allowed_https_ports must be a non-empty list of ports"
        )
    allowed_ports = tuple(
        _require_strict_int(p, "webhooks.allowed_https_ports[]", minimum=1)
        for p in ports_raw
    )

    scopes_raw = api_keys.get("allowed_scopes")
    if (
        not isinstance(scopes_raw, Sequence)
        or isinstance(scopes_raw, (str, bytes))
        or not scopes_raw
    ):
        raise ValueError("api_keys.allowed_scopes must be a non-empty list")

    events_raw = webhooks.get("allowed_events")
    if (
        not isinstance(events_raw, Sequence)
        or isinstance(events_raw, (str, bytes))
        or not events_raw
    ):
        raise ValueError("webhooks.allowed_events must be a non-empty list")

    formats_raw = exports.get("allowed_formats")
    if (
        not isinstance(formats_raw, Sequence)
        or isinstance(formats_raw, (str, bytes))
        or not formats_raw
    ):
        raise ValueError("exports.allowed_formats must be a non-empty list")

    catalog = CommercialPlansCatalog(
        schema_id=str(raw["schema"]),
        default_tier=default_tier,
        sqlite_busy_timeout_ms=_require_strict_int(
            raw.get("sqlite_busy_timeout_ms"), "sqlite_busy_timeout_ms", minimum=1
        ),
        key_namespace=_require_non_empty(
            str(api_keys.get("key_namespace", "")), "api_keys.key_namespace"
        ),
        key_prefix_hex_chars=prefix_hex_chars,
        key_secret_token_bytes=_require_strict_int(
            api_keys.get("secret_token_bytes"),
            "api_keys.secret_token_bytes",
            minimum=16,
        ),
        max_scopes_per_key=_require_strict_int(
            api_keys.get("max_scopes_per_key"), "api_keys.max_scopes_per_key", minimum=1
        ),
        max_key_label_length=_require_strict_int(
            api_keys.get("max_label_length"), "api_keys.max_label_length", minimum=1
        ),
        allowed_scopes=tuple(_require_non_empty(str(s), "scope") for s in scopes_raw),
        webhook_secret_prefix=_require_non_empty(
            str(webhooks.get("secret_prefix", "")), "webhooks.secret_prefix"
        ),
        webhook_secret_token_bytes=_require_strict_int(
            webhooks.get("secret_token_bytes"),
            "webhooks.secret_token_bytes",
            minimum=16,
        ),
        webhook_secret_preview_chars=_require_strict_int(
            webhooks.get("secret_preview_chars"),
            "webhooks.secret_preview_chars",
            minimum=2,
        ),
        webhook_signature_version=_require_non_empty(
            str(webhooks.get("signature_version", "")), "webhooks.signature_version"
        ),
        min_webhook_master_key_length=_require_strict_int(
            webhooks.get("min_production_master_key_length"),
            "webhooks.min_production_master_key_length",
            minimum=16,
        ),
        max_webhook_timestamp_unix=_require_strict_int(
            webhooks.get("max_timestamp_unix"),
            "webhooks.max_timestamp_unix",
            minimum=1,
        ),
        max_webhook_test_payload_bytes=_require_strict_int(
            webhooks.get("max_test_payload_bytes"),
            "webhooks.max_test_payload_bytes",
            minimum=64,
        ),
        allowed_https_ports=allowed_ports,
        max_webhook_url_length=_require_strict_int(
            webhooks.get("max_url_length"), "webhooks.max_url_length", minimum=16
        ),
        max_webhook_description_length=_require_strict_int(
            webhooks.get("max_description_length"),
            "webhooks.max_description_length",
            minimum=1,
        ),
        max_events_per_webhook=_require_strict_int(
            webhooks.get("max_events_per_webhook"),
            "webhooks.max_events_per_webhook",
            minimum=1,
        ),
        allowed_webhook_events=tuple(
            _require_non_empty(str(e), "event") for e in events_raw
        ),
        credits_per_exported_case=_require_strict_int(
            exports.get("credits_per_case"), "exports.credits_per_case", minimum=1
        ),
        max_cases_per_export=_require_strict_int(
            exports.get("max_cases_per_export"),
            "exports.max_cases_per_export",
            minimum=1,
        ),
        allowed_export_formats=tuple(
            _require_non_empty(str(f), "export_format") for f in formats_raw
        ),
        max_credit_delta=_require_strict_int(
            ledger.get("max_credit_delta"), "ledger.max_credit_delta", minimum=1
        ),
        max_reason_length=_require_strict_int(
            ledger.get("max_reason_length"), "ledger.max_reason_length", minimum=1
        ),
        max_idempotency_key_length=_require_strict_int(
            ledger.get("max_idempotency_key_length"),
            "ledger.max_idempotency_key_length",
            minimum=1,
        ),
        default_list_limit=_require_strict_int(
            ledger.get("default_list_limit"), "ledger.default_list_limit", minimum=1
        ),
        max_list_limit=_require_strict_int(
            ledger.get("max_list_limit"), "ledger.max_list_limit", minimum=1
        ),
        tiers=tiers,
    )
    with _catalog_lock:
        _catalog_cache[cache_key] = catalog
    return catalog


# --------------------------------------------------------------------------- #
# SSRF-Safe Webhook URL Validation & HMAC-SHA256 Signing
# --------------------------------------------------------------------------- #


def _require_public_ip(ip: Union[ipaddress.IPv4Address, ipaddress.IPv6Address]) -> None:
    """Reject loopback, private, link-local, CGNAT, multicast, reserved, or mapped non-global IPs."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            _require_public_ip(ip.ipv4_mapped)
            return
        if ip.sixtofour is not None:
            _require_public_ip(ip.sixtofour)
            return
        if ip.teredo is not None:
            server_ip, client_ip = ip.teredo
            _require_public_ip(server_ip)
            _require_public_ip(client_ip)
            return
        if ip in _NAT64_WELL_KNOWN_NET:
            embedded_v4 = ipaddress.IPv4Address(ip.packed[-_IPV4_OCTET_BYTES:])
            _require_public_ip(embedded_v4)
            return

    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_SHARED_NET:
        raise ValueError(
            f"Webhook URL IP {ip} is in restricted shared/CGNAT address space"
        )

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        raise ValueError(
            f"Webhook URL IP {ip} is non-public (loopback/private/link-local/reserved)"
        )


def validate_ssrf_safe_webhook_url(
    url: str,
    *,
    catalog: Optional[CommercialPlansCatalog] = None,
) -> str:
    """Validate that ``url`` is an SSRF-safe public ``https://`` webhook endpoint.

    Rejects non-HTTPS schemes, credentials in URL, fragments, non-standard ports,
    ``localhost`` / ``*.localhost`` / ``*.local`` / ``*.internal``, single-label internal
    hosts, numeric/hex/octal IPv4 obfuscations, and all non-global IPv4/IPv6 literals
    (including ``::ffff:127.0.0.1`` IPv4-mapped IPv6 addresses).
    """
    cfg = catalog or load_commercial_plans_catalog()
    if not isinstance(url, str):
        raise ValueError("Webhook target_url must be a string")
    stripped = url.strip(" ")
    if not stripped:
        raise ValueError("Webhook target_url must be non-empty")
    if len(stripped) > cfg.max_webhook_url_length:
        raise ValueError(
            f"Webhook target_url exceeds maximum length ({cfg.max_webhook_url_length} chars)"
        )
    if any(
        ord(ch) < _ASCII_PRINTABLE_MIN or ord(ch) > _ASCII_PRINTABLE_MAX
        for ch in stripped
    ):
        raise ValueError(
            "Webhook target_url must contain only printable non-whitespace ASCII characters"
        )

    parsed = urllib.parse.urlsplit(stripped)
    if parsed.scheme.lower() != "https" or not stripped.lower().startswith("https://"):
        raise ValueError("Webhook target_url must use strict 'https://' scheme")
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        raise ValueError("Webhook target_url must not include userinfo credentials")
    if "#" in stripped or parsed.fragment:
        raise ValueError("Webhook target_url must not contain a URL fragment")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Webhook target_url contains an invalid port: {exc}") from exc
    if port is not None and port not in cfg.allowed_https_ports:
        raise ValueError(
            f"Webhook target_url port {port} is not permitted; allowed: {list(cfg.allowed_https_ports)}"
        )

    raw_host = parsed.hostname
    if not raw_host:
        raise ValueError("Webhook target_url must include a valid hostname")
    if "%" in raw_host:
        raise ValueError(
            "Webhook target_url host must not contain an IPv6 zone identifier"
        )

    host_clean = raw_host.rstrip(".").lower()
    if not host_clean:
        raise ValueError("Webhook target_url must include a non-empty hostname")
    if host_clean in _BLOCKED_EXACT_HOSTS or host_clean.endswith(
        _BLOCKED_HOST_SUFFIXES
    ):
        raise ValueError(
            f"Webhook target_url host {raw_host!r} is restricted (SSRF guard)"
        )

    try:
        ip_obj = ipaddress.ip_address(host_clean)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        _require_public_ip(ip_obj)
    else:
        labels = host_clean.split(".")
        if len(labels) < 2:
            raise ValueError(
                f"Webhook target_url host {raw_host!r} must be a fully-qualified public domain"
            )
        for label in labels:
            if not _DNS_LABEL_RE.fullmatch(label):
                raise ValueError(
                    f"Webhook target_url host {raw_host!r} contains invalid DNS label {label!r}"
                )
        tld = labels[-1]
        if not any(ch.isalpha() for ch in tld) or _HEX_LITERAL_RE.fullmatch(tld):
            raise ValueError(
                f"Webhook target_url host {raw_host!r} has non-DNS numeric/hex TLD (SSRF guard)"
            )

    return stripped


def sign_webhook_payload(
    secret: str,
    timestamp_unix: int,
    payload_bytes: bytes,
    *,
    version: str = "v1",
) -> str:
    """Compute deterministic HMAC-SHA256 webhook signature ``<version>=<hmac_hex>``."""
    clean_secret = _require_non_empty(secret, "secret")
    ts = _require_strict_int(timestamp_unix, "timestamp_unix", minimum=0)
    ver = _require_non_empty(version, "version")
    if not isinstance(payload_bytes, (bytes, bytearray, memoryview)):
        raise TypeError("payload_bytes must be bytes-like")
    signing_input = f"{ts}.".encode("ascii") + bytes(payload_bytes)
    digest = hmac.new(
        clean_secret.encode("utf-8"), signing_input, hashlib.sha256
    ).hexdigest()
    return f"{ver}={digest}"


def verify_webhook_signature(
    secret: str,
    timestamp_unix: int,
    payload_bytes: bytes,
    signature: str,
    *,
    version: str = "v1",
    tolerance_seconds: Optional[int] = None,
    now_unix: Optional[int] = None,
) -> bool:
    """Verify ``signature`` in constant time via :func:`hmac.compare_digest`."""
    expected = sign_webhook_payload(
        secret, timestamp_unix, payload_bytes, version=version
    )
    if not isinstance(signature, str):
        return False
    sig_ok = hmac.compare_digest(expected.encode("utf-8"), signature.encode("utf-8"))
    if tolerance_seconds is not None:
        tol = _require_strict_int(tolerance_seconds, "tolerance_seconds", minimum=0)
        ref_now = (
            int(time.time())
            if now_unix is None
            else _require_strict_int(now_unix, "now_unix", minimum=0)
        )
        within_window = abs(ref_now - timestamp_unix) <= tol
        return bool(sig_ok and within_window)
    return sig_ok


def _webhook_master_key(*, catalog: Optional[CommercialPlansCatalog] = None) -> bytes:
    configured = os.environ.get("DUTCHBAY_WEBHOOK_MASTER_KEY", "").strip()
    if _is_production_env():
        if not configured:
            raise RuntimeError(
                "DUTCHBAY_WEBHOOK_MASTER_KEY must be explicitly configured in production"
            )
        if configured.lower() in _INSECURE_WEBHOOK_KEY_VALUES:
            raise RuntimeError(
                "DUTCHBAY_WEBHOOK_MASTER_KEY is a known insecure placeholder; "
                "set a strong random master key in production"
            )
        cfg = catalog or load_commercial_plans_catalog()
        min_len = cfg.min_webhook_master_key_length
        if len(configured) < min_len:
            raise RuntimeError(
                f"DUTCHBAY_WEBHOOK_MASTER_KEY is too short for production (need >= {min_len} chars)"
            )
        return hashlib.sha256(configured.encode("utf-8")).digest()
    if configured:
        return hashlib.sha256(configured.encode("utf-8")).digest()
    return _EPHEMERAL_WEBHOOK_KEY


def _hmac_keystream(subkey: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    produced = 0
    while produced < length:
        ctr_bytes = counter.to_bytes(_COUNTER_WIDTH_BYTES, "big")
        block = hmac.new(subkey, nonce + ctr_bytes, hashlib.sha256).digest()
        blocks.append(block)
        produced += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def _encrypt_webhook_secret(
    plaintext_secret: str, *, catalog: Optional[CommercialPlansCatalog] = None
) -> str:
    master = _webhook_master_key(catalog=catalog)
    enc_key = hmac.new(master, b"dutchbay.webhook.enc.v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"dutchbay.webhook.mac.v1", hashlib.sha256).digest()
    nonce = secrets.token_bytes(_AEAD_NONCE_BYTES)
    pt_bytes = plaintext_secret.encode("utf-8")
    stream = _hmac_keystream(enc_key, nonce, len(pt_bytes))
    ciphertext = bytes(a ^ b for a, b in zip(pt_bytes, stream, strict=True))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).hexdigest()
    return f"v1:{nonce.hex()}:{ciphertext.hex()}:{tag}"


def _decrypt_webhook_secret(
    envelope: str, *, catalog: Optional[CommercialPlansCatalog] = None
) -> str:
    parts = envelope.split(":")
    if len(parts) != _IPV4_OCTET_BYTES or parts[0] != "v1":
        raise ValueError("Corrupted webhook secret ciphertext envelope")
    _, nonce_hex, ct_hex, tag_hex = parts
    nonce = bytes.fromhex(nonce_hex)
    ciphertext = bytes.fromhex(ct_hex)
    master = _webhook_master_key(catalog=catalog)
    enc_key = hmac.new(master, b"dutchbay.webhook.enc.v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"dutchbay.webhook.mac.v1", hashlib.sha256).digest()
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_tag.encode("ascii"), tag_hex.encode("ascii")):
        raise ValueError("Webhook secret ciphertext authentication tag mismatch")
    stream = _hmac_keystream(enc_key, nonce, len(ciphertext))
    pt_bytes = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    return pt_bytes.decode("utf-8")


# --------------------------------------------------------------------------- #
# Strict Frozen Pydantic v2 Domain Models
# --------------------------------------------------------------------------- #


class BillingSummary(BaseModel):
    """Organization billing tier, credit balance, and active monthly quota usage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    org_id: str
    tier: PlanTier
    tier_spec: PlanTierSpec
    credit_balance: int
    billing_month: str
    month_credits_debited: int
    month_credits_remaining: int
    month_exports_used: int
    month_exports_remaining: int
    active_api_keys: int
    active_webhooks: int
    updated_at: str

    @field_validator("org_id")
    @classmethod
    def _validate_org_id(cls, value: str) -> str:
        return _require_non_empty(value, "org_id")

    @field_validator("billing_month")
    @classmethod
    def _validate_month(cls, value: str) -> str:
        if not _BILLING_MONTH_RE.fullmatch(value):
            raise ValueError("billing_month must match YYYY-MM")
        return value

    @field_validator("updated_at")
    @classmethod
    def _validate_updated_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "updated_at")


class CreditLedgerEntry(BaseModel):
    """Immutable append-only pack-credit ledger entry (``grant`` or ``debit``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    entry_id: str
    org_id: str
    seq_no: int
    entry_kind: LedgerEntryKind
    delta_credits: int
    balance_after: int
    billing_month: str
    idempotency_key: str
    reason: str
    reference_id: Optional[str] = None
    actor: str
    created_at: str

    @field_validator("entry_id", "org_id", "idempotency_key", "reason", "actor")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("seq_no", mode="before")
    @classmethod
    def _validate_seq_no(cls, value: Any) -> int:
        return _require_strict_int(value, "seq_no", minimum=1)

    @field_validator("delta_credits", mode="before")
    @classmethod
    def _validate_delta(cls, value: Any) -> int:
        return _require_strict_int(value, "delta_credits")

    @field_validator("balance_after", mode="before")
    @classmethod
    def _validate_balance(cls, value: Any) -> int:
        return _require_strict_int(value, "balance_after", minimum=0)

    @field_validator("billing_month")
    @classmethod
    def _validate_month(cls, value: str) -> str:
        if not _BILLING_MONTH_RE.fullmatch(value):
            raise ValueError("billing_month must match YYYY-MM")
        return value

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")

    @model_validator(mode="after")
    def _validate_sign(self) -> "CreditLedgerEntry":
        if self.entry_kind == "grant" and self.delta_credits <= 0:
            raise ValueError("grant ledger entry must have delta_credits > 0")
        if self.entry_kind == "debit" and self.delta_credits >= 0:
            raise ValueError("debit ledger entry must have delta_credits < 0")
        return self


class ScopedApiKey(BaseModel):
    """Persisted metadata for a scoped workspace billing API key (plaintext secret NEVER stored).

    NOTE (M-08): Workspace billing API keys are tenant-record, audit, and commercial-quota
    identifiers managed under an organization's billing account; they are **NOT** bearer
    authentication credentials for ``/v1/*`` API routes (which authenticate exclusively via
    signed HS256 JWT bearer tokens or ``httpOnly`` session cookies).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    key_id: str
    org_id: str
    label: str
    key_prefix: str
    key_hash_sha256: str
    scopes: tuple[str, ...]
    created_by: str
    created_at: str
    expires_at: Optional[str] = None
    revoked_at: Optional[str] = None

    @field_validator("key_id", "org_id", "label", "key_prefix", "created_by")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("key_hash_sha256")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("key_hash_sha256 must be 64 lowercase hexadecimal chars")
        return value

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")

    @field_validator("expires_at", "revoked_at")
    @classmethod
    def _validate_optional_ts(cls, value: Optional[str], info: Any) -> Optional[str]:
        if value is None:
            return None
        return _require_iso_timestamp(value, str(info.field_name))

    @model_validator(mode="after")
    def _validate_scopes(self) -> "ScopedApiKey":
        if not self.scopes:
            raise ValueError("scopes must contain at least one scope")
        return self


class CreatedApiKey(ScopedApiKey):
    """One-time API key creation response including plaintext ``api_key``.

    NOTE (M-08): ``api_key`` is a workspace tenant-record / quota identifier verified via
    :meth:`BillingStore.verify_api_key`; it is **NOT** a bearer credential for ``/v1/*``
    route authentication (which requires JWT / session-cookie auth).
    """

    api_key: str

    @field_validator("api_key")
    @classmethod
    def _validate_api_key(cls, value: str) -> str:
        return _require_non_empty(value, "api_key")


class WebhookSubscription(BaseModel):
    """Persisted webhook subscription metadata (plaintext signing secret NEVER exposed)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    webhook_id: str
    org_id: str
    target_url: str
    events: tuple[str, ...]
    description: Optional[str] = None
    secret_preview: str
    secret_sha256: str
    has_secret: bool = True
    active: bool = True
    created_by: str
    created_at: str
    revoked_at: Optional[str] = None

    @field_validator(
        "webhook_id", "org_id", "target_url", "secret_preview", "created_by"
    )
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("secret_sha256")
    @classmethod
    def _validate_secret_hash(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("secret_sha256 must be 64 lowercase hexadecimal chars")
        return value

    @field_validator("has_secret", "active", mode="before")
    @classmethod
    def _validate_bools(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")

    @field_validator("revoked_at")
    @classmethod
    def _validate_revoked_at(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_iso_timestamp(value, "revoked_at")

    @model_validator(mode="after")
    def _validate_events(self) -> "WebhookSubscription":
        if not self.events:
            raise ValueError("events must contain at least one webhook event type")
        return self


class CreatedWebhookSubscription(WebhookSubscription):
    """One-time webhook creation response including plaintext ``signing_secret``."""

    signing_secret: str

    @field_validator("signing_secret")
    @classmethod
    def _validate_signing_secret(cls, value: str) -> str:
        return _require_non_empty(value, "signing_secret")


class WebhookSignatureTestResponse(BaseModel):
    """Deterministic local HMAC-SHA256 signature verification receipt (zero outbound HTTP)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    webhook_id: str
    org_id: str
    event_type: str
    timestamp_unix: int
    canonical_payload_json: str
    payload_sha256: str
    signature: str
    verified: bool


class BatchExportManifest(BaseModel):
    """Immutable batch export job manifest stamped with ``VERSION`` and ``HOLD_UNION``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    export_id: str
    org_id: str
    case_ids: tuple[str, ...]
    export_format: ExportFormat
    config_sha256: tuple[str, ...]
    credits_debited: int
    ledger_entry_id: str
    idempotency_key: str
    engine_version: str
    hold_union: tuple[str, ...] = HOLD_UNION
    non_reliance_notice: str = F5_NON_RELIANCE_NOTICE
    bankable: bool = False
    release_authorized: bool = False
    created_by: str
    created_at: str

    @field_validator(
        "export_id",
        "org_id",
        "ledger_entry_id",
        "idempotency_key",
        "engine_version",
        "created_by",
    )
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _require_non_empty(value, str(info.field_name))

    @field_validator("credits_debited", mode="before")
    @classmethod
    def _validate_credits(cls, value: Any) -> int:
        return _require_strict_int(value, "credits_debited", minimum=1)

    @field_validator("bankable", "release_authorized", mode="before")
    @classmethod
    def _validate_strict_bools(cls, value: Any, info: Any) -> bool:
        return _require_strict_bool(value, str(info.field_name))

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: str) -> str:
        return _require_iso_timestamp(value, "created_at")

    @model_validator(mode="after")
    def _enforce_holds_and_digests(self) -> "BatchExportManifest":
        if not self.case_ids:
            raise ValueError("case_ids must contain at least one case revision ID")
        if len(self.case_ids) != len(self.config_sha256):
            raise ValueError("config_sha256 count must match case_ids count")
        for digest in self.config_sha256:
            if not _SHA256_RE.fullmatch(digest):
                raise ValueError(
                    "Every config_sha256 entry must be 64 lowercase hex chars"
                )
        if self.hold_union != HOLD_UNION:
            raise ValueError(f"hold_union must match active HOLD_UNION {HOLD_UNION!r}")
        check_no_hold_withdrawal(
            self.non_reliance_notice, "BatchExportManifest.non_reliance_notice"
        )
        if self.non_reliance_notice != F5_NON_RELIANCE_NOTICE:
            raise ValueError(
                "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
            )
        if HOLD_UNION:
            if self.bankable:
                raise ValueError(
                    f"bankable=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
            if self.release_authorized:
                raise ValueError(
                    f"release_authorized=True is forbidden while HOLD_UNION {HOLD_UNION!r} is active"
                )
        return self


# --------------------------------------------------------------------------- #
# SQL DDL & Persistence Stores (SQLite BEGIN IMMEDIATE + PostgreSQL DBAPI-2)
# --------------------------------------------------------------------------- #

BILLING_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS billing_schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS org_billing_accounts (
        org_id TEXT PRIMARY KEY REFERENCES organizations(org_id) ON DELETE CASCADE,
        tier TEXT NOT NULL,
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_credit_ledger (
        entry_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        seq_no BIGINT NOT NULL,
        entry_kind TEXT NOT NULL,
        delta_credits BIGINT NOT NULL,
        balance_after BIGINT NOT NULL,
        billing_month TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        reason TEXT NOT NULL,
        reference_id TEXT,
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (org_id, idempotency_key),
        UNIQUE (org_id, seq_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_api_keys (
        key_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        label TEXT NOT NULL,
        key_prefix TEXT NOT NULL,
        key_hash_sha256 TEXT NOT NULL UNIQUE,
        scopes_json TEXT NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT,
        revoked_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_webhooks (
        webhook_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        target_url TEXT NOT NULL,
        events_json TEXT NOT NULL,
        description TEXT,
        secret_preview TEXT NOT NULL,
        secret_sha256 TEXT NOT NULL,
        secret_ciphertext TEXT NOT NULL,
        active INTEGER NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        revoked_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS billing_batch_exports (
        export_id TEXT PRIMARY KEY,
        org_id TEXT NOT NULL REFERENCES organizations(org_id) ON DELETE CASCADE,
        case_ids_json TEXT NOT NULL,
        export_format TEXT NOT NULL,
        config_sha256_json TEXT NOT NULL,
        credits_debited BIGINT NOT NULL,
        ledger_entry_id TEXT NOT NULL UNIQUE REFERENCES billing_credit_ledger(entry_id),
        idempotency_key TEXT NOT NULL,
        billing_month TEXT NOT NULL,
        engine_version TEXT NOT NULL,
        hold_union_json TEXT NOT NULL,
        non_reliance_notice TEXT NOT NULL,
        bankable INTEGER NOT NULL,
        release_authorized INTEGER NOT NULL,
        created_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (org_id, idempotency_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_billing_ledger_org_month ON billing_credit_ledger(org_id, billing_month)",
    "CREATE INDEX IF NOT EXISTS idx_billing_keys_org ON billing_api_keys(org_id)",
    "CREATE INDEX IF NOT EXISTS idx_billing_keys_prefix ON billing_api_keys(key_prefix)",
    "CREATE INDEX IF NOT EXISTS idx_billing_webhooks_org ON billing_webhooks(org_id)",
    "CREATE INDEX IF NOT EXISTS idx_billing_exports_org_month ON billing_batch_exports(org_id, billing_month)",
)


@runtime_checkable
class BillingStore(Protocol):
    """Abstract storage protocol for commercial billing, API keys, webhooks & batch exports."""

    @property
    def catalog(self) -> CommercialPlansCatalog: ...

    def get_billing_summary(
        self, org_id: str, *, now_iso: Optional[str] = None
    ) -> BillingSummary: ...

    def set_plan_tier(
        self,
        org_id: str,
        tier: Union[PlanTier, str],
        *,
        actor: str,
        grant_default_credits: bool = False,
        idempotency_key: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> BillingSummary: ...

    def grant_credits(
        self,
        org_id: str,
        *,
        amount: Optional[int] = None,
        actor: str,
        reason: str = "manual_grant",
        idempotency_key: Optional[str] = None,
        reference_id: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreditLedgerEntry: ...

    def debit_credits(
        self,
        org_id: str,
        *,
        amount: int,
        actor: str,
        reason: str = "pack_debit",
        idempotency_key: Optional[str] = None,
        reference_id: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreditLedgerEntry: ...

    def list_credit_ledger(
        self, org_id: str, *, limit: Optional[int] = None
    ) -> list[CreditLedgerEntry]: ...

    def create_api_key(
        self,
        org_id: str,
        *,
        label: str,
        scopes: Sequence[str],
        created_by: str,
        expires_at: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreatedApiKey: ...

    def list_api_keys(self, org_id: str) -> list[ScopedApiKey]: ...

    def revoke_api_key(
        self, org_id: str, key_id: str, *, now_iso: Optional[str] = None
    ) -> ScopedApiKey: ...

    def verify_api_key(
        self,
        plaintext_key: str,
        *,
        required_scope: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> Optional[ScopedApiKey]: ...

    def create_webhook(
        self,
        org_id: str,
        *,
        target_url: str,
        events: Sequence[str],
        created_by: str,
        description: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreatedWebhookSubscription: ...

    def list_webhooks(self, org_id: str) -> list[WebhookSubscription]: ...

    def delete_webhook(
        self, org_id: str, webhook_id: str, *, now_iso: Optional[str] = None
    ) -> WebhookSubscription: ...

    def test_webhook_signature(
        self,
        org_id: str,
        webhook_id: str,
        *,
        event_type: str,
        event_payload: Mapping[str, Any],
        timestamp_unix: Optional[int] = None,
        candidate_signature: Optional[str] = None,
    ) -> WebhookSignatureTestResponse: ...

    def create_batch_export(
        self,
        org_id: str,
        *,
        case_ids: Sequence[str],
        export_format: ExportFormat,
        created_by: str,
        idempotency_key: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> BatchExportManifest: ...

    def list_batch_exports(self, org_id: str) -> list[BatchExportManifest]: ...

    def get_batch_export(
        self, org_id: str, export_id: str
    ) -> Optional[BatchExportManifest]: ...

    def close(self) -> None: ...


def _row_to_ledger_entry(row: Sequence[Any]) -> CreditLedgerEntry:
    return CreditLedgerEntry(
        entry_id=row[0],
        org_id=row[1],
        seq_no=int(row[2]),
        entry_kind=row[3],
        delta_credits=int(row[4]),
        balance_after=int(row[5]),
        billing_month=row[6],
        idempotency_key=row[7],
        reason=row[8],
        reference_id=row[9],
        actor=row[10],
        created_at=row[11],
    )


def _row_to_api_key(row: Sequence[Any]) -> ScopedApiKey:
    return ScopedApiKey(
        key_id=row[0],
        org_id=row[1],
        label=row[2],
        key_prefix=row[3],
        key_hash_sha256=row[4],
        scopes=tuple(json.loads(row[5])),
        created_by=row[6],
        created_at=row[7],
        expires_at=row[8],
        revoked_at=row[9],
    )


def _row_to_webhook(row: Sequence[Any]) -> WebhookSubscription:
    return WebhookSubscription(
        webhook_id=row[0],
        org_id=row[1],
        target_url=row[2],
        events=tuple(json.loads(row[3])),
        description=row[4],
        secret_preview=row[5],
        secret_sha256=row[6],
        has_secret=True,
        active=bool(row[7]),
        created_by=row[8],
        created_at=row[9],
        revoked_at=row[10],
    )


def _row_to_batch_export(row: Sequence[Any]) -> BatchExportManifest:
    return BatchExportManifest(
        export_id=row[0],
        org_id=row[1],
        case_ids=tuple(json.loads(row[2])),
        export_format=row[3],
        config_sha256=tuple(json.loads(row[4])),
        credits_debited=int(row[5]),
        ledger_entry_id=row[6],
        idempotency_key=row[7],
        engine_version=row[8],
        hold_union=tuple(json.loads(row[9])),
        non_reliance_notice=row[10],
        bankable=bool(row[11]),
        release_authorized=bool(row[12]),
        created_by=row[13],
        created_at=row[14],
    )


def _is_key_active(
    row_expires_at: Optional[str], row_revoked_at: Optional[str], now_dt: datetime
) -> bool:
    if row_revoked_at is not None:
        return False
    if row_expires_at is None:
        return True
    exp_dt = _parse_utc_datetime(row_expires_at, "expires_at")
    return exp_dt > now_dt


class _SqlBillingStoreBase:
    """Shared transactional SQL implementation for SQLite and PostgreSQL billing backends."""

    _placeholder: str = "?"

    def __init__(
        self,
        *,
        catalog: Optional[CommercialPlansCatalog] = None,
        lock: Optional[threading.RLock] = None,
    ) -> None:
        self._catalog = catalog or load_commercial_plans_catalog()
        self._lock = lock if lock is not None else threading.RLock()

    @property
    def catalog(self) -> CommercialPlansCatalog:
        return self._catalog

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

    def _run_migrations(self, *, include_workspace_ddl: bool = True) -> None:
        with self._transaction() as cur:
            if include_workspace_ddl:
                for ddl in DDL_STATEMENTS:
                    cur.execute(self._prepare_sql(ddl))
            for ddl in BILLING_DDL_STATEMENTS:
                cur.execute(self._prepare_sql(ddl))
            cur.execute(
                self._prepare_sql(
                    "SELECT version FROM billing_schema_migrations WHERE version = ?"
                ),
                (BILLING_SCHEMA_VERSION,),
            )
            if cur.fetchone() is None:
                cur.execute(
                    self._prepare_sql(
                        "INSERT INTO billing_schema_migrations (version, applied_at) VALUES (?, ?)"
                    ),
                    (BILLING_SCHEMA_VERSION, _utc_now_iso()),
                )

    def _lock_org_row(self, cur: Any, org_id: str) -> Optional[str]:
        """Acquire a row-level write lock on ``organizations(org_id)`` when required by the backend.

        No-op on SQLite (which serializes write transactions at transaction start via
        ``BEGIN IMMEDIATE``); overridden by :class:`PostgresBillingStore` to issue
        ``SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE`` so concurrent
        mutating transactions on the same organization serialize cleanly without TOCTOU
        quota, balance, or ``seq_no`` races.
        """
        del cur, org_id
        return None

    def _require_org_row(
        self, cur: Any, org_id: str, *, for_update: bool = False
    ) -> str:
        if for_update:
            locked_created_at = self._lock_org_row(cur, org_id)
            if locked_created_at is not None:
                return locked_created_at
        cur.execute(
            self._prepare_sql("SELECT created_at FROM organizations WHERE org_id = ?"),
            (org_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise WorkspaceNotFoundError(f"Organization {org_id!r} not found")
        return str(row[0])

    def _current_tier_in_cur(
        self, cur: Any, org_id: str, org_created_at: str
    ) -> tuple[PlanTier, str]:
        cur.execute(
            self._prepare_sql(
                "SELECT tier, updated_at FROM org_billing_accounts WHERE org_id = ?"
            ),
            (org_id,),
        )
        row = cur.fetchone()
        if row is None:
            return self._catalog.default_tier, org_created_at
        return PlanTier(str(row[0])), str(row[1])

    def _credit_balance_in_cur(self, cur: Any, org_id: str) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT COALESCE(SUM(delta_credits), 0) FROM billing_credit_ledger WHERE org_id = ?"
            ),
            (org_id,),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _next_seq_no_in_cur(self, cur: Any, org_id: str) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT COALESCE(MAX(seq_no), 0) FROM billing_credit_ledger WHERE org_id = ?"
            ),
            (org_id,),
        )
        row = cur.fetchone()
        current_max = int(row[0]) if row is not None and row[0] is not None else 0
        return current_max + 1

    def _month_debited_in_cur(self, cur: Any, org_id: str, billing_month: str) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT COALESCE(SUM(-delta_credits), 0) FROM billing_credit_ledger "
                "WHERE org_id = ? AND billing_month = ? AND entry_kind = 'debit'"
            ),
            (org_id, billing_month),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _month_exports_in_cur(self, cur: Any, org_id: str, billing_month: str) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT COUNT(*) FROM billing_batch_exports WHERE org_id = ? AND billing_month = ?"
            ),
            (org_id, billing_month),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _active_api_keys_in_cur(self, cur: Any, org_id: str, now_dt: datetime) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT expires_at, revoked_at FROM billing_api_keys WHERE org_id = ?"
            ),
            (org_id,),
        )
        return sum(1 for exp, rev in cur.fetchall() if _is_key_active(exp, rev, now_dt))

    def _active_webhooks_in_cur(self, cur: Any, org_id: str) -> int:
        cur.execute(
            self._prepare_sql(
                "SELECT COUNT(*) FROM billing_webhooks WHERE org_id = ? AND active = 1"
            ),
            (org_id,),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _build_summary_in_cur(
        self, cur: Any, org_id: str, now_iso: str
    ) -> BillingSummary:
        org_created_at = self._require_org_row(cur, org_id)
        tier, updated_at = self._current_tier_in_cur(cur, org_id, org_created_at)
        spec = self._catalog.tier_spec(tier)
        billing_month = _billing_month_from_iso(now_iso)
        now_dt = _parse_utc_datetime(now_iso, "now_iso")

        balance = self._credit_balance_in_cur(cur, org_id)
        debited = self._month_debited_in_cur(cur, org_id, billing_month)
        exports_used = self._month_exports_in_cur(cur, org_id, billing_month)
        active_keys = self._active_api_keys_in_cur(cur, org_id, now_dt)
        active_hooks = self._active_webhooks_in_cur(cur, org_id)

        return BillingSummary(
            org_id=org_id,
            tier=tier,
            tier_spec=spec,
            credit_balance=balance,
            billing_month=billing_month,
            month_credits_debited=debited,
            month_credits_remaining=max(0, spec.monthly_pack_credit_quota - debited),
            month_exports_used=exports_used,
            month_exports_remaining=max(
                0, spec.monthly_export_job_quota - exports_used
            ),
            active_api_keys=active_keys,
            active_webhooks=active_hooks,
            updated_at=updated_at,
        )

    def _lookup_ledger_by_idempotency(
        self, cur: Any, org_id: str, idempotency_key: str
    ) -> Optional[CreditLedgerEntry]:
        cur.execute(
            self._prepare_sql(
                "SELECT entry_id, org_id, seq_no, entry_kind, delta_credits, balance_after, "
                "billing_month, idempotency_key, reason, reference_id, actor, created_at "
                "FROM billing_credit_ledger WHERE org_id = ? AND idempotency_key = ?"
            ),
            (org_id, idempotency_key),
        )
        row = cur.fetchone()
        return _row_to_ledger_entry(row) if row is not None else None

    def _validate_idempotency_key(self, idempotency_key: Optional[str]) -> str:
        if idempotency_key is None:
            return f"auto-{uuid.uuid4().hex}"
        cleaned = _require_non_empty(idempotency_key, "idempotency_key")
        if len(cleaned) > self._catalog.max_idempotency_key_length:
            raise ValueError(
                f"idempotency_key exceeds maximum length ({self._catalog.max_idempotency_key_length})"
            )
        return cleaned

    def _validate_reason(self, reason: str) -> str:
        cleaned = _require_non_empty(reason, "reason")
        if len(cleaned) > self._catalog.max_reason_length:
            raise ValueError(
                f"reason exceeds maximum length ({self._catalog.max_reason_length})"
            )
        return cleaned

    def _insert_grant_in_cur(
        self,
        cur: Any,
        *,
        org_id: str,
        amount: int,
        actor: str,
        reason: str,
        idem_key: str,
        reference_id: Optional[str],
        ts_iso: str,
    ) -> CreditLedgerEntry:
        existing = self._lookup_ledger_by_idempotency(cur, org_id, idem_key)
        if existing is not None:
            if (
                existing.entry_kind != "grant"
                or existing.delta_credits != amount
                or existing.reason != reason
            ):
                raise WorkspaceConflictError(
                    f"Idempotency key {idem_key!r} already used with different ledger parameters"
                )
            return existing

        current_balance = self._credit_balance_in_cur(cur, org_id)
        seq_no = self._next_seq_no_in_cur(cur, org_id)
        new_balance = current_balance + amount
        billing_month = _billing_month_from_iso(ts_iso)
        entry = CreditLedgerEntry(
            entry_id=f"led-{uuid.uuid4().hex}",
            org_id=org_id,
            seq_no=seq_no,
            entry_kind="grant",
            delta_credits=amount,
            balance_after=new_balance,
            billing_month=billing_month,
            idempotency_key=idem_key,
            reason=reason,
            reference_id=reference_id,
            actor=actor,
            created_at=ts_iso,
        )
        cur.execute(
            self._prepare_sql(
                "INSERT INTO billing_credit_ledger ("
                "entry_id, org_id, seq_no, entry_kind, delta_credits, balance_after, "
                "billing_month, idempotency_key, reason, reference_id, actor, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                entry.entry_id,
                entry.org_id,
                entry.seq_no,
                entry.entry_kind,
                entry.delta_credits,
                entry.balance_after,
                entry.billing_month,
                entry.idempotency_key,
                entry.reason,
                entry.reference_id,
                entry.actor,
                entry.created_at,
            ),
        )
        return entry

    def _insert_debit_in_cur(
        self,
        cur: Any,
        *,
        org_id: str,
        org_created_at: str,
        amount: int,
        actor: str,
        reason: str,
        idem_key: str,
        reference_id: Optional[str],
        ts_iso: str,
        require_fresh: bool = False,
    ) -> CreditLedgerEntry:
        existing = self._lookup_ledger_by_idempotency(cur, org_id, idem_key)
        if existing is not None:
            if (
                require_fresh
                or existing.entry_kind != "debit"
                or existing.delta_credits != -amount
                or existing.reason != reason
            ):
                raise WorkspaceConflictError(
                    f"Idempotency key {idem_key!r} already used with different ledger parameters"
                )
            return existing

        tier, _ = self._current_tier_in_cur(cur, org_id, org_created_at)
        spec = self._catalog.tier_spec(tier)
        current_balance = self._credit_balance_in_cur(cur, org_id)
        if current_balance < amount:
            raise InsufficientCreditsError(
                f"Insufficient pack credits for organization {org_id!r}: "
                f"required {amount}, available {current_balance}"
            )

        billing_month = _billing_month_from_iso(ts_iso)
        month_debited = self._month_debited_in_cur(cur, org_id, billing_month)
        if month_debited + amount > spec.monthly_pack_credit_quota:
            raise QuotaExceededError(
                f"Monthly pack-credit quota exceeded for tier {tier.value!r} in {billing_month}: "
                f"used {month_debited} + requested {amount} > ceiling {spec.monthly_pack_credit_quota}"
            )

        seq_no = self._next_seq_no_in_cur(cur, org_id)
        new_balance = current_balance - amount
        entry = CreditLedgerEntry(
            entry_id=f"led-{uuid.uuid4().hex}",
            org_id=org_id,
            seq_no=seq_no,
            entry_kind="debit",
            delta_credits=-amount,
            balance_after=new_balance,
            billing_month=billing_month,
            idempotency_key=idem_key,
            reason=reason,
            reference_id=reference_id,
            actor=actor,
            created_at=ts_iso,
        )
        cur.execute(
            self._prepare_sql(
                "INSERT INTO billing_credit_ledger ("
                "entry_id, org_id, seq_no, entry_kind, delta_credits, balance_after, "
                "billing_month, idempotency_key, reason, reference_id, actor, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                entry.entry_id,
                entry.org_id,
                entry.seq_no,
                entry.entry_kind,
                entry.delta_credits,
                entry.balance_after,
                entry.billing_month,
                entry.idempotency_key,
                entry.reason,
                entry.reference_id,
                entry.actor,
                entry.created_at,
            ),
        )
        return entry

    # -- Summary & Plan Tiers ----------------------------------------------

    def get_billing_summary(
        self, org_id: str, *, now_iso: Optional[str] = None
    ) -> BillingSummary:
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        with self._read_cursor() as cur:
            return self._build_summary_in_cur(cur, org_id, ts_iso)

    def set_plan_tier(
        self,
        org_id: str,
        tier: Union[PlanTier, str],
        *,
        actor: str,
        grant_default_credits: bool = False,
        idempotency_key: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> BillingSummary:
        _require_strict_bool(grant_default_credits, "grant_default_credits")
        clean_actor = _require_non_empty(actor, "actor")
        target_spec = self._catalog.tier_spec(tier)
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        now_dt = _parse_utc_datetime(ts_iso, "now_iso")

        with self._transaction() as cur:
            self._require_org_row(cur, org_id, for_update=True)
            active_keys = self._active_api_keys_in_cur(cur, org_id, now_dt)
            if active_keys > target_spec.max_active_api_keys:
                raise WorkspaceConflictError(
                    f"Cannot switch to tier {target_spec.tier.value!r}: active API keys "
                    f"({active_keys}) exceed target tier limit ({target_spec.max_active_api_keys})"
                )
            active_hooks = self._active_webhooks_in_cur(cur, org_id)
            if active_hooks > target_spec.max_active_webhooks:
                raise WorkspaceConflictError(
                    f"Cannot switch to tier {target_spec.tier.value!r}: active webhooks "
                    f"({active_hooks}) exceed target tier limit ({target_spec.max_active_webhooks})"
                )

            cur.execute(
                self._prepare_sql(
                    "INSERT INTO org_billing_accounts (org_id, tier, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(org_id) DO UPDATE SET "
                    "tier = excluded.tier, updated_by = excluded.updated_by, updated_at = excluded.updated_at"
                ),
                (org_id, target_spec.tier.value, clean_actor, ts_iso),
            )
            if grant_default_credits and target_spec.default_credit_grant > 0:
                idem = self._validate_idempotency_key(idempotency_key)
                self._insert_grant_in_cur(
                    cur,
                    org_id=org_id,
                    amount=target_spec.default_credit_grant,
                    actor=clean_actor,
                    reason=f"tier_default_grant:{target_spec.tier.value}",
                    idem_key=idem,
                    reference_id=None,
                    ts_iso=ts_iso,
                )
            return self._build_summary_in_cur(cur, org_id, ts_iso)

    # -- Pack-Credit Ledger ------------------------------------------------

    def grant_credits(
        self,
        org_id: str,
        *,
        amount: Optional[int] = None,
        actor: str,
        reason: str = "manual_grant",
        idempotency_key: Optional[str] = None,
        reference_id: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreditLedgerEntry:
        clean_actor = _require_non_empty(actor, "actor")
        clean_reason = self._validate_reason(reason)
        idem = self._validate_idempotency_key(idempotency_key)
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        if amount is not None:
            checked_amount = _require_strict_int(amount, "amount", minimum=1)
            if checked_amount > self._catalog.max_credit_delta:
                raise ValueError(
                    f"amount exceeds maximum single grant ({self._catalog.max_credit_delta})"
                )
        else:
            checked_amount = None

        with self._transaction() as cur:
            org_created_at = self._require_org_row(cur, org_id, for_update=True)
            if checked_amount is None:
                tier, _ = self._current_tier_in_cur(cur, org_id, org_created_at)
                checked_amount = self._catalog.tier_spec(tier).default_credit_grant
                if checked_amount < 1:
                    raise ValueError(
                        f"Tier {tier.value!r} has no positive default_credit_grant; specify amount explicitly"
                    )
            return self._insert_grant_in_cur(
                cur,
                org_id=org_id,
                amount=checked_amount,
                actor=clean_actor,
                reason=clean_reason,
                idem_key=idem,
                reference_id=reference_id,
                ts_iso=ts_iso,
            )

    def debit_credits(
        self,
        org_id: str,
        *,
        amount: int,
        actor: str,
        reason: str = "pack_debit",
        idempotency_key: Optional[str] = None,
        reference_id: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreditLedgerEntry:
        checked_amount = _require_strict_int(amount, "amount", minimum=1)
        if checked_amount > self._catalog.max_credit_delta:
            raise ValueError(
                f"amount exceeds maximum single debit ({self._catalog.max_credit_delta})"
            )
        clean_actor = _require_non_empty(actor, "actor")
        clean_reason = self._validate_reason(reason)
        idem = self._validate_idempotency_key(idempotency_key)
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )

        with self._transaction() as cur:
            org_created_at = self._require_org_row(cur, org_id, for_update=True)
            return self._insert_debit_in_cur(
                cur,
                org_id=org_id,
                org_created_at=org_created_at,
                amount=checked_amount,
                actor=clean_actor,
                reason=clean_reason,
                idem_key=idem,
                reference_id=reference_id,
                ts_iso=ts_iso,
            )

    def list_credit_ledger(
        self, org_id: str, *, limit: Optional[int] = None
    ) -> list[CreditLedgerEntry]:
        if limit is None:
            eff_limit = self._catalog.default_list_limit
        else:
            eff_limit = _require_strict_int(limit, "limit", minimum=1)
            if eff_limit > self._catalog.max_list_limit:
                raise ValueError(
                    f"limit exceeds maximum ({self._catalog.max_list_limit})"
                )

        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT entry_id, org_id, seq_no, entry_kind, delta_credits, balance_after, "
                    "billing_month, idempotency_key, reason, reference_id, actor, created_at "
                    "FROM billing_credit_ledger WHERE org_id = ? "
                    "ORDER BY seq_no ASC LIMIT ?"
                ),
                (org_id, eff_limit),
            )
            return [_row_to_ledger_entry(r) for r in cur.fetchall()]

    # -- Scoped API Keys ---------------------------------------------------

    def create_api_key(
        self,
        org_id: str,
        *,
        label: str,
        scopes: Sequence[str],
        created_by: str,
        expires_at: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreatedApiKey:
        """Issue a scoped tenant-record / quota API key under ``org_id``'s plan ceiling.

        NOTE (M-08): Workspace billing API keys are tenant-record and quota identifiers
        verified via :meth:`verify_api_key`; they are **NOT** bearer authentication
        credentials for ``/v1/*`` HTTP routes (which authenticate via JWT / cookie auth).
        """
        clean_label = _require_non_empty(label, "label")
        if len(clean_label) > self._catalog.max_key_label_length:
            raise ValueError(
                f"label exceeds maximum length ({self._catalog.max_key_label_length})"
            )
        clean_actor = _require_non_empty(created_by, "created_by")
        if isinstance(scopes, (str, bytes)) or not scopes:
            raise ValueError("scopes must be a non-empty list of scope strings")
        if len(scopes) > self._catalog.max_scopes_per_key:
            raise ValueError(
                f"scopes exceeds maximum count ({self._catalog.max_scopes_per_key})"
            )
        normalized_scopes: list[str] = []
        allowed_scope_set = set(self._catalog.allowed_scopes)
        for raw_scope in scopes:
            sc = _require_non_empty(raw_scope, "scope")
            if sc not in allowed_scope_set:
                raise ValueError(
                    f"Unsupported API key scope {sc!r}; allowed: {list(self._catalog.allowed_scopes)}"
                )
            if sc not in normalized_scopes:
                normalized_scopes.append(sc)

        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        now_dt = _parse_utc_datetime(ts_iso, "now_iso")

        checked_expires: Optional[str] = None
        if expires_at is not None:
            checked_expires = _require_iso_timestamp(expires_at, "expires_at")
            exp_dt = _parse_utc_datetime(checked_expires, "expires_at")
            if exp_dt <= now_dt:
                raise ValueError("expires_at must be strictly in the future")

        prefix_bytes = (
            self._catalog.key_prefix_hex_chars * _BITS_PER_HEX_CHAR
        ) // _BITS_PER_BYTE
        short_prefix = secrets.token_hex(prefix_bytes)
        secret_hex = secrets.token_hex(self._catalog.key_secret_token_bytes)
        key_prefix = f"{self._catalog.key_namespace}_{short_prefix}"
        plaintext_key = f"{key_prefix}_{secret_hex}"
        key_hash = hashlib.sha256(plaintext_key.encode("utf-8")).hexdigest()

        with self._transaction() as cur:
            org_created_at = self._require_org_row(cur, org_id, for_update=True)
            tier, _ = self._current_tier_in_cur(cur, org_id, org_created_at)
            spec = self._catalog.tier_spec(tier)
            active_keys = self._active_api_keys_in_cur(cur, org_id, now_dt)
            if active_keys >= spec.max_active_api_keys:
                raise QuotaExceededError(
                    f"Active API key limit reached for tier {tier.value!r}: "
                    f"{active_keys} active (ceiling {spec.max_active_api_keys})"
                )

            key_id = f"key-{uuid.uuid4().hex}"
            scopes_tuple = tuple(normalized_scopes)
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO billing_api_keys ("
                    "key_id, org_id, label, key_prefix, key_hash_sha256, scopes_json, "
                    "created_by, created_at, expires_at, revoked_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    key_id,
                    org_id,
                    clean_label,
                    key_prefix,
                    key_hash,
                    json.dumps(list(scopes_tuple)),
                    clean_actor,
                    ts_iso,
                    checked_expires,
                    None,
                ),
            )
            return CreatedApiKey(
                key_id=key_id,
                org_id=org_id,
                label=clean_label,
                key_prefix=key_prefix,
                key_hash_sha256=key_hash,
                scopes=scopes_tuple,
                created_by=clean_actor,
                created_at=ts_iso,
                expires_at=checked_expires,
                revoked_at=None,
                api_key=plaintext_key,
            )

    def list_api_keys(self, org_id: str) -> list[ScopedApiKey]:
        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT key_id, org_id, label, key_prefix, key_hash_sha256, scopes_json, "
                    "created_by, created_at, expires_at, revoked_at "
                    "FROM billing_api_keys WHERE org_id = ? ORDER BY created_at ASC, key_id ASC"
                ),
                (org_id,),
            )
            return [_row_to_api_key(r) for r in cur.fetchall()]

    def revoke_api_key(
        self, org_id: str, key_id: str, *, now_iso: Optional[str] = None
    ) -> ScopedApiKey:
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        with self._transaction() as cur:
            self._require_org_row(cur, org_id, for_update=True)
            cur.execute(
                self._prepare_sql(
                    "SELECT key_id, org_id, label, key_prefix, key_hash_sha256, scopes_json, "
                    "created_by, created_at, expires_at, revoked_at "
                    "FROM billing_api_keys WHERE org_id = ? AND key_id = ?"
                ),
                (org_id, key_id),
            )
            row = cur.fetchone()
            if row is None:
                raise WorkspaceNotFoundError(f"API key {key_id!r} not found")
            existing = _row_to_api_key(row)
            if existing.revoked_at is not None:
                return existing
            cur.execute(
                self._prepare_sql(
                    "UPDATE billing_api_keys SET revoked_at = ? WHERE org_id = ? AND key_id = ?"
                ),
                (ts_iso, org_id, key_id),
            )
            return existing.model_copy(update={"revoked_at": ts_iso})

    def verify_api_key(
        self,
        plaintext_key: str,
        *,
        required_scope: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> Optional[ScopedApiKey]:
        """Verify ``plaintext_key`` in constant time and enforce revocation/expiry/scope."""
        if not isinstance(plaintext_key, str):
            return None
        match = _API_KEY_TOKEN_RE.fullmatch(plaintext_key.strip())
        if match is None:
            return None
        namespace, short_prefix, _ = match.groups()
        if namespace != self._catalog.key_namespace:
            return None
        key_prefix = f"{namespace}_{short_prefix}"
        candidate_hash = hashlib.sha256(
            plaintext_key.strip().encode("utf-8")
        ).hexdigest()

        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        now_dt = _parse_utc_datetime(ts_iso, "now_iso")

        with self._read_cursor() as cur:
            cur.execute(
                self._prepare_sql(
                    "SELECT key_id, org_id, label, key_prefix, key_hash_sha256, scopes_json, "
                    "created_by, created_at, expires_at, revoked_at "
                    "FROM billing_api_keys WHERE key_prefix = ?"
                ),
                (key_prefix,),
            )
            rows = cur.fetchall()

        matched_key: Optional[ScopedApiKey] = None
        for row in rows:
            record = _row_to_api_key(row)
            if hmac.compare_digest(
                record.key_hash_sha256.encode("ascii"),
                candidate_hash.encode("ascii"),
            ):
                matched_key = record

        if matched_key is None:
            return None
        if not _is_key_active(matched_key.expires_at, matched_key.revoked_at, now_dt):
            return None
        if required_scope is not None and required_scope not in matched_key.scopes:
            return None
        return matched_key

    # -- SSRF-Safe HMAC Webhooks -------------------------------------------

    def create_webhook(
        self,
        org_id: str,
        *,
        target_url: str,
        events: Sequence[str],
        created_by: str,
        description: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> CreatedWebhookSubscription:
        validated_url = validate_ssrf_safe_webhook_url(
            target_url, catalog=self._catalog
        )
        clean_actor = _require_non_empty(created_by, "created_by")
        clean_desc: Optional[str] = None
        if description is not None:
            clean_desc = _require_non_empty(description, "description")
            if len(clean_desc) > self._catalog.max_webhook_description_length:
                raise ValueError(
                    f"description exceeds maximum length ({self._catalog.max_webhook_description_length})"
                )

        if isinstance(events, (str, bytes)) or not events:
            raise ValueError("events must be a non-empty list of webhook event names")
        if len(events) > self._catalog.max_events_per_webhook:
            raise ValueError(
                f"events exceeds maximum count ({self._catalog.max_events_per_webhook})"
            )
        allowed_events = set(self._catalog.allowed_webhook_events)
        normalized_events: list[str] = []
        for raw_ev in events:
            ev = _require_non_empty(raw_ev, "event")
            if ev not in allowed_events:
                raise ValueError(
                    f"Unsupported webhook event {ev!r}; allowed: {list(self._catalog.allowed_webhook_events)}"
                )
            if ev not in normalized_events:
                normalized_events.append(ev)

        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        raw_secret_hex = secrets.token_hex(self._catalog.webhook_secret_token_bytes)
        signing_secret = f"{self._catalog.webhook_secret_prefix}_{raw_secret_hex}"
        preview_hex = raw_secret_hex[: self._catalog.webhook_secret_preview_chars]
        secret_preview = f"{self._catalog.webhook_secret_prefix}_{preview_hex}..."
        secret_sha256 = hashlib.sha256(signing_secret.encode("utf-8")).hexdigest()
        secret_ciphertext = _encrypt_webhook_secret(
            signing_secret, catalog=self._catalog
        )

        with self._transaction() as cur:
            org_created_at = self._require_org_row(cur, org_id, for_update=True)
            tier, _ = self._current_tier_in_cur(cur, org_id, org_created_at)
            spec = self._catalog.tier_spec(tier)
            active_hooks = self._active_webhooks_in_cur(cur, org_id)
            if active_hooks >= spec.max_active_webhooks:
                raise QuotaExceededError(
                    f"Active webhook limit reached for tier {tier.value!r}: "
                    f"{active_hooks} active (ceiling {spec.max_active_webhooks})"
                )

            webhook_id = f"whk-{uuid.uuid4().hex}"
            events_tuple = tuple(normalized_events)
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO billing_webhooks ("
                    "webhook_id, org_id, target_url, events_json, description, "
                    "secret_preview, secret_sha256, secret_ciphertext, active, "
                    "created_by, created_at, revoked_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    webhook_id,
                    org_id,
                    validated_url,
                    json.dumps(list(events_tuple)),
                    clean_desc,
                    secret_preview,
                    secret_sha256,
                    secret_ciphertext,
                    1,
                    clean_actor,
                    ts_iso,
                    None,
                ),
            )
            return CreatedWebhookSubscription(
                webhook_id=webhook_id,
                org_id=org_id,
                target_url=validated_url,
                events=events_tuple,
                description=clean_desc,
                secret_preview=secret_preview,
                secret_sha256=secret_sha256,
                has_secret=True,
                active=True,
                created_by=clean_actor,
                created_at=ts_iso,
                revoked_at=None,
                signing_secret=signing_secret,
            )

    def list_webhooks(self, org_id: str) -> list[WebhookSubscription]:
        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT webhook_id, org_id, target_url, events_json, description, "
                    "secret_preview, secret_sha256, active, created_by, created_at, revoked_at "
                    "FROM billing_webhooks WHERE org_id = ? ORDER BY created_at ASC, webhook_id ASC"
                ),
                (org_id,),
            )
            return [_row_to_webhook(r) for r in cur.fetchall()]

    def delete_webhook(
        self, org_id: str, webhook_id: str, *, now_iso: Optional[str] = None
    ) -> WebhookSubscription:
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        with self._transaction() as cur:
            self._require_org_row(cur, org_id, for_update=True)
            cur.execute(
                self._prepare_sql(
                    "SELECT webhook_id, org_id, target_url, events_json, description, "
                    "secret_preview, secret_sha256, active, created_by, created_at, revoked_at "
                    "FROM billing_webhooks WHERE org_id = ? AND webhook_id = ?"
                ),
                (org_id, webhook_id),
            )
            row = cur.fetchone()
            if row is None:
                raise WorkspaceNotFoundError(f"Webhook {webhook_id!r} not found")
            existing = _row_to_webhook(row)
            if not existing.active:
                return existing
            cur.execute(
                self._prepare_sql(
                    "UPDATE billing_webhooks SET active = 0, revoked_at = ? "
                    "WHERE org_id = ? AND webhook_id = ?"
                ),
                (ts_iso, org_id, webhook_id),
            )
            return existing.model_copy(update={"active": False, "revoked_at": ts_iso})

    def test_webhook_signature(
        self,
        org_id: str,
        webhook_id: str,
        *,
        event_type: str,
        event_payload: Mapping[str, Any],
        timestamp_unix: Optional[int] = None,
        candidate_signature: Optional[str] = None,
    ) -> WebhookSignatureTestResponse:
        clean_event = _require_non_empty(event_type, "event_type")
        if clean_event not in self._catalog.allowed_webhook_events:
            raise ValueError(
                f"Unsupported webhook event {clean_event!r}; allowed: {list(self._catalog.allowed_webhook_events)}"
            )
        if not isinstance(event_payload, Mapping):
            raise TypeError("event_payload must be a mapping")
        ts = (
            int(time.time())
            if timestamp_unix is None
            else _require_strict_int(timestamp_unix, "timestamp_unix", minimum=0)
        )
        if ts > self._catalog.max_webhook_timestamp_unix:
            raise ValueError(
                f"timestamp_unix exceeds maximum ({self._catalog.max_webhook_timestamp_unix})"
            )
        raw_event_payload_bytes = json.dumps(
            dict(event_payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if len(raw_event_payload_bytes) > self._catalog.max_webhook_test_payload_bytes:
            raise ValueError(
                f"event_payload exceeds maximum serialized size ({self._catalog.max_webhook_test_payload_bytes} bytes)"
            )

        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT events_json, secret_ciphertext, active "
                    "FROM billing_webhooks WHERE org_id = ? AND webhook_id = ?"
                ),
                (org_id, webhook_id),
            )
            row = cur.fetchone()
            if row is None:
                raise WorkspaceNotFoundError(f"Webhook {webhook_id!r} not found")
            subscribed_events = tuple(json.loads(row[0]))
            secret_ciphertext = str(row[1])
            is_active = bool(row[2])

        if not is_active:
            raise WorkspaceConflictError(
                f"Webhook {webhook_id!r} is deactivated and cannot sign events"
            )
        if clean_event not in subscribed_events:
            raise ValueError(
                f"Webhook {webhook_id!r} is not subscribed to event {clean_event!r}"
            )

        envelope_obj = {
            "event": clean_event,
            "org_id": org_id,
            "webhook_id": webhook_id,
            "timestamp_unix": ts,
            "data": dict(event_payload),
        }
        canonical_json = json.dumps(
            envelope_obj,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        payload_bytes = canonical_json.encode("utf-8")
        payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()

        signing_secret = _decrypt_webhook_secret(
            secret_ciphertext, catalog=self._catalog
        )
        signature = sign_webhook_payload(
            signing_secret,
            ts,
            payload_bytes,
            version=self._catalog.webhook_signature_version,
        )
        sig_to_check = signature if candidate_signature is None else candidate_signature
        verified = verify_webhook_signature(
            signing_secret,
            ts,
            payload_bytes,
            sig_to_check,
            version=self._catalog.webhook_signature_version,
        )
        return WebhookSignatureTestResponse(
            webhook_id=webhook_id,
            org_id=org_id,
            event_type=clean_event,
            timestamp_unix=ts,
            canonical_payload_json=canonical_json,
            payload_sha256=payload_sha256,
            signature=signature,
            verified=verified,
        )

    # -- Batch Export Job Manifests ----------------------------------------

    def create_batch_export(
        self,
        org_id: str,
        *,
        case_ids: Sequence[str],
        export_format: ExportFormat,
        created_by: str,
        idempotency_key: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> BatchExportManifest:
        clean_actor = _require_non_empty(created_by, "created_by")
        if export_format not in self._catalog.allowed_export_formats:
            raise ValueError(
                f"Unsupported export_format {export_format!r}; allowed: {list(self._catalog.allowed_export_formats)}"
            )
        if isinstance(case_ids, (str, bytes)) or not case_ids:
            raise ValueError("case_ids must be a non-empty list of case revision IDs")
        if len(case_ids) > self._catalog.max_cases_per_export:
            raise ValueError(
                f"case_ids count ({len(case_ids)}) exceeds maximum ({self._catalog.max_cases_per_export})"
            )
        cleaned_cases = tuple(_require_non_empty(cid, "case_id") for cid in case_ids)
        if len(set(cleaned_cases)) != len(cleaned_cases):
            raise ValueError("case_ids must not contain duplicate case revision IDs")

        idem = self._validate_idempotency_key(idempotency_key)
        ts_iso = (
            _utc_now_iso()
            if now_iso is None
            else _require_iso_timestamp(now_iso, "now_iso")
        )
        billing_month = _billing_month_from_iso(ts_iso)
        engine_ver = read_engine_version()

        with self._transaction() as cur:
            org_created_at = self._require_org_row(cur, org_id, for_update=True)

            # Check idempotent replay before charging or counting quota again.
            cur.execute(
                self._prepare_sql(
                    "SELECT export_id, org_id, case_ids_json, export_format, config_sha256_json, "
                    "credits_debited, ledger_entry_id, idempotency_key, engine_version, "
                    "hold_union_json, non_reliance_notice, bankable, release_authorized, "
                    "created_by, created_at "
                    "FROM billing_batch_exports WHERE org_id = ? AND idempotency_key = ?"
                ),
                (org_id, idem),
            )
            existing_row = cur.fetchone()
            if existing_row is not None:
                existing_export = _row_to_batch_export(existing_row)
                if (
                    existing_export.case_ids != cleaned_cases
                    or existing_export.export_format != export_format
                ):
                    raise WorkspaceConflictError(
                        f"Idempotency key {idem!r} already used for a different batch export request"
                    )
                return existing_export

            # Resolve every case_id inside org_id fail-closed (never leaking cross-org existence).
            resolved_shas: list[str] = []
            for cid in cleaned_cases:
                cur.execute(
                    self._prepare_sql(
                        "SELECT config_sha256 FROM case_revisions WHERE org_id = ? AND revision_id = ?"
                    ),
                    (org_id, cid),
                )
                rev_row = cur.fetchone()
                if rev_row is None:
                    raise WorkspaceNotFoundError(f"CaseRevision {cid!r} not found")
                resolved_shas.append(str(rev_row[0]))

            tier, _ = self._current_tier_in_cur(cur, org_id, org_created_at)
            spec = self._catalog.tier_spec(tier)
            total_cost = len(cleaned_cases) * self._catalog.credits_per_exported_case

            # Balance check (402) before monthly throughput quotas (429).
            current_balance = self._credit_balance_in_cur(cur, org_id)
            if current_balance < total_cost:
                raise InsufficientCreditsError(
                    f"Insufficient pack credits for batch export in {org_id!r}: "
                    f"required {total_cost}, available {current_balance}"
                )

            exports_used = self._month_exports_in_cur(cur, org_id, billing_month)
            if exports_used + 1 > spec.monthly_export_job_quota:
                raise QuotaExceededError(
                    f"Monthly batch export quota exceeded for tier {tier.value!r} in {billing_month}: "
                    f"{exports_used} used (ceiling {spec.monthly_export_job_quota})"
                )

            export_id = f"exp-{uuid.uuid4().hex}"
            debit_entry = self._insert_debit_in_cur(
                cur,
                org_id=org_id,
                org_created_at=org_created_at,
                amount=total_cost,
                actor=clean_actor,
                reason=f"batch_export:{export_format}",
                idem_key=f"export-ledger:{export_id}",
                reference_id=export_id,
                ts_iso=ts_iso,
                require_fresh=True,
            )

            manifest = BatchExportManifest(
                export_id=export_id,
                org_id=org_id,
                case_ids=cleaned_cases,
                export_format=export_format,
                config_sha256=tuple(resolved_shas),
                credits_debited=total_cost,
                ledger_entry_id=debit_entry.entry_id,
                idempotency_key=idem,
                engine_version=engine_ver,
                hold_union=HOLD_UNION,
                non_reliance_notice=F5_NON_RELIANCE_NOTICE,
                bankable=False,
                release_authorized=False,
                created_by=clean_actor,
                created_at=ts_iso,
            )
            cur.execute(
                self._prepare_sql(
                    "INSERT INTO billing_batch_exports ("
                    "export_id, org_id, case_ids_json, export_format, config_sha256_json, "
                    "credits_debited, ledger_entry_id, idempotency_key, billing_month, "
                    "engine_version, hold_union_json, non_reliance_notice, bankable, "
                    "release_authorized, created_by, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    manifest.export_id,
                    manifest.org_id,
                    json.dumps(list(manifest.case_ids)),
                    manifest.export_format,
                    json.dumps(list(manifest.config_sha256)),
                    manifest.credits_debited,
                    manifest.ledger_entry_id,
                    manifest.idempotency_key,
                    billing_month,
                    manifest.engine_version,
                    json.dumps(list(manifest.hold_union)),
                    manifest.non_reliance_notice,
                    int(manifest.bankable),
                    int(manifest.release_authorized),
                    manifest.created_by,
                    manifest.created_at,
                ),
            )
            return manifest

    def list_batch_exports(self, org_id: str) -> list[BatchExportManifest]:
        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT export_id, org_id, case_ids_json, export_format, config_sha256_json, "
                    "credits_debited, ledger_entry_id, idempotency_key, engine_version, "
                    "hold_union_json, non_reliance_notice, bankable, release_authorized, "
                    "created_by, created_at "
                    "FROM billing_batch_exports WHERE org_id = ? "
                    "ORDER BY created_at ASC, export_id ASC"
                ),
                (org_id,),
            )
            return [_row_to_batch_export(r) for r in cur.fetchall()]

    def get_batch_export(
        self, org_id: str, export_id: str
    ) -> Optional[BatchExportManifest]:
        with self._read_cursor() as cur:
            self._require_org_row(cur, org_id)
            cur.execute(
                self._prepare_sql(
                    "SELECT export_id, org_id, case_ids_json, export_format, config_sha256_json, "
                    "credits_debited, ledger_entry_id, idempotency_key, engine_version, "
                    "hold_union_json, non_reliance_notice, bankable, release_authorized, "
                    "created_by, created_at "
                    "FROM billing_batch_exports WHERE org_id = ? AND export_id = ?"
                ),
                (org_id, export_id),
            )
            row = cur.fetchone()
            return _row_to_batch_export(row) if row is not None else None


class SqliteBillingStore(_SqlBillingStoreBase):
    """Thread-safe SQLite ``BEGIN IMMEDIATE`` implementation of :class:`BillingStore`."""

    _placeholder = "?"

    def __init__(
        self,
        path: Union[str, Path] = ":memory:",
        *,
        catalog: Optional[CommercialPlansCatalog] = None,
        _shared_conn: Optional[sqlite3.Connection] = None,
        _shared_lock: Optional[threading.RLock] = None,
    ) -> None:
        super().__init__(catalog=catalog, lock=_shared_lock)
        if _shared_conn is not None:
            self._conn = _shared_conn
            self._owns_conn = False
            with self._lock:
                self._conn.execute(
                    f"PRAGMA busy_timeout = {self._catalog.sqlite_busy_timeout_ms}"
                )
            self._run_migrations(include_workspace_ddl=False)
        else:
            self._owns_conn = True
            is_memory = str(path) == ":memory:"
            db_target = ":memory:" if is_memory else str(Path(path))
            if not is_memory:
                Path(db_target).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                db_target,
                isolation_level=None,
                check_same_thread=False,
            )
            with self._lock:
                self._conn.execute("PRAGMA foreign_keys = ON")
                self._conn.execute(
                    f"PRAGMA busy_timeout = {self._catalog.sqlite_busy_timeout_ms}"
                )
                if not is_memory:
                    self._conn.execute("PRAGMA journal_mode = WAL")
            self._run_migrations(include_workspace_ddl=True)

    @classmethod
    def from_workspace_store(
        cls,
        workspace_store: SqliteWorkspaceStore,
        *,
        catalog: Optional[CommercialPlansCatalog] = None,
    ) -> "SqliteBillingStore":
        """Attach directly to an active :class:`SqliteWorkspaceStore` connection & lock."""
        return cls(
            catalog=catalog,
            _shared_conn=workspace_store._conn,
            _shared_lock=workspace_store._lock,
        )

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            started_here = False
            try:
                if not self._conn.in_transaction:
                    cur.execute("BEGIN IMMEDIATE")
                    started_here = True
                yield cur
                if started_here:
                    self._conn.commit()
            except BaseException as exc:
                if started_here and self._conn.in_transaction:
                    self._conn.rollback()
                if _is_integrity_error(exc) and not isinstance(exc, WorkspaceError):
                    raise WorkspaceConflictError(str(exc)) from exc
                raise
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
        if self._owns_conn:
            with self._lock:
                self._conn.close()

    def __enter__(self) -> "SqliteBillingStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class PostgresBillingStore(_SqlBillingStoreBase):
    """Optional, call-time import-safe PostgreSQL DBAPI-2 adapter for :class:`BillingStore`."""

    _placeholder = "%s"

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        connection_factory: Optional[Callable[[], Any]] = None,
        catalog: Optional[CommercialPlansCatalog] = None,
        init_schema: bool = True,
        _shared_conn: Optional[Any] = None,
        _shared_lock: Optional[threading.RLock] = None,
    ) -> None:
        super().__init__(catalog=catalog, lock=_shared_lock)
        if _shared_conn is not None:
            self._conn = _shared_conn
            self._owns_conn = False
        elif connection_factory is not None:
            self._conn = connection_factory()
            self._owns_conn = True
        elif dsn is not None:
            self._conn = connect_postgres(dsn)
            self._owns_conn = True
        else:
            raise ValueError("Provide either 'dsn' or 'connection_factory'")
        if init_schema:
            self._run_migrations(include_workspace_ddl=(_shared_conn is None))

    @classmethod
    def from_workspace_store(
        cls,
        workspace_store: PostgresWorkspaceStore,
        *,
        catalog: Optional[CommercialPlansCatalog] = None,
    ) -> "PostgresBillingStore":
        """Attach directly to an active :class:`PostgresWorkspaceStore` connection & lock."""
        return cls(
            catalog=catalog,
            _shared_conn=workspace_store._conn,
            _shared_lock=workspace_store._lock,
        )

    def _lock_org_row(self, cur: Any, org_id: str) -> Optional[str]:
        cur.execute(
            "SELECT created_at FROM organizations WHERE org_id = %s FOR UPDATE",
            (org_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise WorkspaceNotFoundError(f"Organization {org_id!r} not found")
        return str(row[0])

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except BaseException as exc:
                self._conn.rollback()
                if _is_integrity_error(exc) and not isinstance(exc, WorkspaceError):
                    raise WorkspaceConflictError(str(exc)) from exc
                raise
            finally:
                cur.close()

    @contextmanager
    def _read_cursor(self) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    def close(self) -> None:
        if self._owns_conn:
            with self._lock:
                self._conn.close()

    def __enter__(self) -> "PostgresBillingStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def attach_billing_store(
    workspace_store: Any,
    *,
    catalog: Optional[CommercialPlansCatalog] = None,
) -> BillingStore:
    """Create a companion :class:`BillingStore` sharing ``workspace_store``'s DB connection."""
    if isinstance(workspace_store, SqliteWorkspaceStore):
        return SqliteBillingStore.from_workspace_store(workspace_store, catalog=catalog)
    if isinstance(workspace_store, PostgresWorkspaceStore):
        return PostgresBillingStore.from_workspace_store(
            workspace_store, catalog=catalog
        )
    raise TypeError(
        f"Cannot auto-attach BillingStore to unsupported WorkspaceStore {type(workspace_store).__name__}"
    )


__all__ = [
    "BILLING_DDL_STATEMENTS",
    "BILLING_SCHEMA_VERSION",
    "BatchExportManifest",
    "BillingStore",
    "BillingSummary",
    "COMMERCIAL_PLANS_SCHEMA",
    "CommercialPlansCatalog",
    "CreatedApiKey",
    "CreatedWebhookSubscription",
    "CreditLedgerEntry",
    "DEFAULT_COMMERCIAL_PLANS_PATH",
    "ExportFormat",
    "InsufficientCreditsError",
    "LedgerEntryKind",
    "PlanTier",
    "PlanTierSpec",
    "PostgresBillingStore",
    "QuotaExceededError",
    "ScopedApiKey",
    "SqliteBillingStore",
    "WebhookSignatureTestResponse",
    "WebhookSubscription",
    "attach_billing_store",
    "load_commercial_plans_catalog",
    "read_engine_version",
    "sign_webhook_payload",
    "validate_ssrf_safe_webhook_url",
    "verify_webhook_signature",
]
