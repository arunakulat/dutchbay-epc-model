"""Authentication for the wizard-facing web surface (CASPER / CESSPIT).

The web service exposes client financials and full KPI results; ``RPT-3`` flagged
that ``/cases*`` and ``/jobs*`` had *no* authentication and no per-client
isolation. This module is the gate: an OAuth2 bearer flow backed by **stdlib-only**
primitives —

* **HMAC-SHA256 JWTs** (``HS256``), hand-rolled on :mod:`hmac`/:mod:`hashlib`, and
* **PBKDF2-HMAC-SHA256** password hashing (:func:`hashlib.pbkdf2_hmac`),

so the feature adds **no new dependency** and leaves the strict ``requirements.txt``
lock and the ``pip-audit`` security gate untouched (no JWT/passlib/multipart).

Configuration is read from the environment on **every** call and is **fail-closed**
(CESSPIT — config explicit, fail loud):

* ``DUTCHBAY_ENV`` — deployment posture selector. ``production`` / ``prod`` engages the
  hardened posture below; anything else (unset, ``development``, ``test``, …) keeps the
  permissive dev/backward-compatible behaviour. This is the single switch that turns the
  opt-in #842 defences into mandatory production ones (#858).
* ``DUTCHBAY_JWT_SECRET`` — HMAC signing secret. **Required**; a missing/empty value
  is a *server misconfiguration* and surfaces as a 500, never a baked-in default. In a
  **production** context a *known insecure placeholder* (e.g. ``changeme``, ``secret``,
  ``dev``) or a too-short secret is ALSO rejected 500 — no weak-secret fallback (#858).
* ``DUTCHBAY_API_USERS`` — ``"user:<pbkdf2-hash>,user2:<hash>"``. Absent ⇒ no user can
  authenticate (every login is rejected). Hashes are produced by :func:`hash_password`.
* ``DUTCHBAY_JWT_ISSUER`` / ``DUTCHBAY_JWT_AUDIENCE`` — ``iss`` / ``aud`` binding. When
  set, issued tokens carry the claim and validation *requires* an exact match (a token
  minted for a different issuer/audience is rejected 401). In a **development** context
  the binding is **opt-in** (unset ⇒ neither stamped nor enforced, backward-compatible
  with #842). In a **production** context BOTH are **mandatory**: an unset issuer or
  audience is a misconfiguration (500) so the surface can never accept an unbound token
  (CCCDIR — documented, config-driven; no baked-in default issuer/audience) (#858).

Token validation additionally enforces ``exp`` (expiry), the pinned ``HS256`` algorithm
(defeating ``alg: none`` / alg-confusion), and — when present — ``iat`` / ``nbf`` against
a small clock-skew tolerance so a token minted "in the future" (a mis-set issuer clock or
a forged forward-dated claim) is rejected rather than silently trusted (#858, closing the
``nbf`` / ``iat`` residual #842 flagged).

Every authentication failure is a 401 with a ``WWW-Authenticate: Bearer`` challenge;
the token *subject* is what the API binds each :class:`~app.jobs.models.JobRecord` to
for per-client isolation.

A sign-out records the token's ``jti`` in the active :class:`TokenRevocationStore`, which every
validation reads. With ``DUTCHBAY_WORKSPACE_DB_PATH`` set that store is the workspace database,
so a sign-out counts at once in every process that shares it and after a restart. If the
records cannot be read, no token is accepted (503). A store that starts empty cannot know of
earlier sign-outs, so tokens issued before it began are refused and their users sign in again.

Out of code scope (user-held ops, tracked on #858): key rotation, the secret store choice, and
transport (TLS) termination.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import (
    Any,
    Callable,
    Dict,
    Optional,
    Protocol,
    TypeGuard,
    runtime_checkable,
)

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

from app.api.config import load_serving_security_limits
from app.workspace.models import RevokedToken

# --------------------------------------------------------------------------- #
# Constants (CESSPIT: explicit, documented — not buried magic).
# --------------------------------------------------------------------------- #
#: PBKDF2 hash scheme tag stored as the first ``$``-delimited field.
_PBKDF2_SCHEME = "pbkdf2_sha256"
#: PBKDF2 iteration count for new hashes (OWASP 2023 floor for PBKDF2-HMAC-SHA256).
_PBKDF2_ITERATIONS = 600_000
#: Salt length in bytes for new password hashes.
_PBKDF2_SALT_BYTES = 16
#: The only JWT algorithm accepted — pinned to defeat ``alg: none`` / alg-confusion.
_JWT_ALG = "HS256"
#: Default access-token lifetime (seconds).
_DEFAULT_TOKEN_TTL_SECONDS = 3600
#: ``DUTCHBAY_ENV`` values that engage the hardened production posture (case-insensitive).
_PRODUCTION_ENV_VALUES = frozenset({"production", "prod"})
#: Minimum acceptable secret length (bytes) in a production context. A ~256-bit random
#: secret is ~43 base64url chars; 32 is a conservative floor that still rejects trivially
#: guessable short strings while not fighting a genuinely random operator-provided secret.
_MIN_PROD_SECRET_LEN = 32
#: Known insecure placeholder secrets refused outright in production (lower-cased compare).
#: These are the classic copy-paste-from-a-tutorial values; a real deployment must never
#: ship one. Not exhaustive — the length floor is the general guard; this is defence in
#: depth against the specific values that slip through review.
_INSECURE_SECRET_VALUES = frozenset(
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
#: Clock-skew tolerance (seconds) applied to ``iat`` / ``nbf`` so a token minted on a peer
#: whose clock is a few seconds fast is not spuriously rejected, while a wildly future-dated
#: (forged) token still is. Symmetric with typical JWT-library defaults.
_CLOCK_SKEW_SECONDS = 60
#: Maximum sign-outs the in-memory store holds at a time; past it, sign-outs are refused.
_DEFAULT_REVOCATION_MAX_ENTRIES = 10_000  # arch01: bounded LRU denylist capacity
#: When this process started, in epoch seconds.
_PROCESS_STARTED_AT = time.time()
#: Sub-millisecond tie window for microsecond-truncated DB timestamps vs time.time().
_SUBSECOND_CLOCK_TIE_SECONDS = (
    1e-3  # arch01: sub-millisecond wall-clock rounding tie window
)


def _is_finite_timestamp(value: Any) -> TypeGuard[int | float]:
    """Return ``True`` iff ``value`` is a finite ``int`` or ``float`` (excluding ``bool``)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _issued_after(recorded: Optional[float]) -> float:
    """Sample wall-clock issue time, breaking sub-millisecond ties after ``recorded``."""
    issued = time.time()
    if (
        recorded is not None
        and issued <= recorded <= issued + _SUBSECOND_CLOCK_TIE_SECONDS
    ):
        return math.nextafter(recorded, math.inf)
    return issued


@runtime_checkable
class TokenRevocationStore(Protocol):
    """Protocol for JWT ``jti`` denylist stores (satisfied by WorkspaceStore)."""

    def revoke_token(self, token: RevokedToken) -> Any: ...
    def is_token_revoked(self, jti: str) -> bool: ...
    def recorded_since(self) -> float: ...


class SignOutRecordsUnavailable(HTTPException):
    """The sign-out records cannot be read or written, so no login can be trusted (503)."""

    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "The sign-in records cannot be reached, so nobody can be let in or signed "
                "out right now. Please try again in a few minutes."
            ),
        )


class InMemoryRevocationStore:
    """Thread-safe, expiry-pruned, bounded in-memory JWT ``jti`` denylist.

    It is lost when the process stops, so it is for one process without a database.
    """

    def __init__(
        self,
        *,
        max_entries: int = _DEFAULT_REVOCATION_MAX_ENTRIES,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._clock = clock
        self._lock = threading.RLock()
        self._revoked: "OrderedDict[str, float]" = OrderedDict()

    def recorded_since(self) -> float:
        """The records begin with the process."""
        return _PROCESS_STARTED_AT

    def _prune_locked(self, now_epoch: float) -> int:
        expired = [jti for jti, exp in self._revoked.items() if exp <= now_epoch]
        for jti in expired:
            del self._revoked[jti]
        return len(expired)

    def revoke_token(self, token: RevokedToken) -> RevokedToken:
        with self._lock:
            now_epoch = self._clock()
            self._prune_locked(now_epoch)
            if (
                token.jti not in self._revoked
                and len(self._revoked) >= self._max_entries
            ):
                # Dropping a live entry would let a signed-out login back in.
                raise RuntimeError("the in-memory sign-out records are full")
            self._revoked[token.jti] = float(token.expires_at)
            self._revoked.move_to_end(token.jti)
        return token

    def is_token_revoked(self, jti: str) -> bool:
        with self._lock:
            self._prune_locked(self._clock())
            return jti in self._revoked

    def purge_expired_revocations(self, *, now_epoch: Optional[float] = None) -> int:
        cutoff = self._clock() if now_epoch is None else float(now_epoch)
        with self._lock:
            return self._prune_locked(cutoff)

    def reset(self) -> None:
        with self._lock:
            self._revoked.clear()


_default_revocation_store = InMemoryRevocationStore()
_active_revocation_store: TokenRevocationStore = _default_revocation_store
_revocation_lock = threading.RLock()
_durable_store_provider: Optional[Callable[[], Optional[TokenRevocationStore]]] = None


def set_durable_store_provider(
    provider: Callable[[], Optional[TokenRevocationStore]],
) -> None:
    """Name the function that returns the database store, or ``None`` when none is set.

    The workspace router registers it on import, so the first request of a new process
    already reads the database.
    """
    global _durable_store_provider
    _durable_store_provider = provider


def get_revocation_store() -> TokenRevocationStore:
    """Return the JWT revocation store in force: injected, database, or in-memory.

    Raises:
        SignOutRecordsUnavailable: If a database is set but cannot be opened.
    """
    with _revocation_lock:
        if _active_revocation_store is not _default_revocation_store:
            return _active_revocation_store
    try:
        durable = _durable_store_provider() if _durable_store_provider else None
    except Exception as exc:  # noqa: BLE001 - whatever fails, nobody is let in
        raise SignOutRecordsUnavailable() from exc
    return durable if durable is not None else _default_revocation_store


def ensure_revocation_store_ready() -> float:
    """Open the active revocation store and return its validated ``recorded_since`` epoch.

    Raises:
        SignOutRecordsUnavailable: If the store cannot be opened or reports an invalid
            ``recorded_since`` timestamp.
    """
    store = get_revocation_store()
    try:
        recorded = store.recorded_since()
    except Exception as exc:  # noqa: BLE001 - whatever fails, nobody is let in
        raise SignOutRecordsUnavailable() from exc
    if not _is_finite_timestamp(recorded):
        raise SignOutRecordsUnavailable()
    return float(recorded)


def record_sign_out(token: RevokedToken) -> None:
    """Record a sign-out in the store in force.

    Raises:
        SignOutRecordsUnavailable: If the sign-out could not be recorded.
    """
    store = get_revocation_store()
    try:
        store.revoke_token(token)
    except (
        Exception
    ) as exc:  # noqa: BLE001 - never report a sign-out that did not happen
        raise SignOutRecordsUnavailable() from exc


def _refuse_signed_out(
    payload: Dict[str, Any], store: TokenRevocationStore, *, check_age: bool
) -> None:
    """Refuse a token that was signed out, or that is older than the sign-out records."""
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        return
    issued = payload.get("iat")
    try:
        revoked = store.is_token_revoked(jti)
        recorded = store.recorded_since()
    except Exception as exc:  # noqa: BLE001 - whatever fails, nobody is let in
        raise SignOutRecordsUnavailable() from exc
    if not _is_finite_timestamp(recorded):
        raise SignOutRecordsUnavailable()
    if revoked:
        raise AuthError("token revoked")
    if check_age:
        if not _is_finite_timestamp(issued):
            raise AuthError("token is older than the sign-out records")
        # Whole-second integer iat claims cannot prove ordering within the second the
        # records began, so they must postdate math.floor(recorded); sub-second float
        # iat claims are compared directly against the store's recorded_since instant.
        since: int | float = (
            math.floor(recorded) if isinstance(issued, int) else float(recorded)
        )
        if issued <= since:
            raise AuthError("token is older than the sign-out records")


def configure_revocation_store(store: TokenRevocationStore) -> None:
    """Replace the active process-wide JWT revocation store."""
    global _active_revocation_store
    with _revocation_lock:
        _active_revocation_store = store


def reset_revocation_store() -> None:
    """Clear and restore the default in-memory JWT revocation store."""
    global _active_revocation_store
    with _revocation_lock:
        _default_revocation_store.reset()
        _active_revocation_store = _default_revocation_store


#: Bearer-token extractor. ``auto_error=False`` so *this* module owns the 401 shape
#: (consistent ``WWW-Authenticate`` challenge) rather than FastAPI's default.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token", auto_error=False)


class AuthError(Exception):
    """Internal token-validation failure, translated to a 401 at the dependency.

    Raised by :func:`decode_token` for any malformed/forged/expired token. Callers
    that face the network (the FastAPI dependency) convert it to an
    :class:`fastapi.HTTPException` 401; the distinction keeps the pure crypto layer
    framework-agnostic and unit-testable (CASPER).
    """


# --------------------------------------------------------------------------- #
# base64url helpers (JWT + hash field encoding, no padding).
# --------------------------------------------------------------------------- #
def _b64url_encode(raw: bytes) -> str:
    """Encode bytes as unpadded base64url (the JWT/PBKDF2 field encoding)."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    """Decode unpadded base64url back to bytes (re-adding the stripped padding)."""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


# --------------------------------------------------------------------------- #
# Password hashing (PBKDF2-HMAC-SHA256).
# --------------------------------------------------------------------------- #
def hash_password(
    password: str,
    *,
    iterations: int = _PBKDF2_ITERATIONS,
    salt: Optional[bytes] = None,
) -> str:
    """Hash a password as ``pbkdf2_sha256$<iters>$<salt>$<hash>`` (base64url fields).

    Args:
        password: The plaintext password to hash.
        iterations: PBKDF2 iteration count (defaults to the module floor).
        salt: Optional explicit salt (for deterministic tests); a fresh
            cryptographically-random salt is generated when omitted.

    Returns:
        The self-describing encoded hash, safe to store in ``DUTCHBAY_API_USERS``
        (no ``:`` or ``,`` in any field, so the env parsing stays unambiguous).
    """
    if salt is None:
        salt = os.urandom(_PBKDF2_SALT_BYTES)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return (
        f"{_PBKDF2_SCHEME}${iterations}$"
        f"{_b64url_encode(salt)}${_b64url_encode(derived)}"
    )


def verify_password(password: str, encoded: str) -> bool:
    """Verify a plaintext password against an encoded PBKDF2 hash (constant-time).

    Args:
        password: The candidate plaintext.
        encoded: A hash previously produced by :func:`hash_password`.

    Returns:
        ``True`` iff the password matches. Any malformed ``encoded`` string returns
        ``False`` (never raises) — a bad stored hash must not 500 a login attempt.
    """
    try:
        scheme, iter_str, salt_str, hash_str = encoded.split("$")
        if scheme != _PBKDF2_SCHEME:
            return False
        iterations = int(iter_str)
        salt = _b64url_decode(salt_str)
        expected = _b64url_decode(hash_str)
    except (ValueError, binascii.Error):
        return False
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(derived, expected)


# --------------------------------------------------------------------------- #
# JWT (HS256) — hand-rolled on stdlib hmac/hashlib.
# --------------------------------------------------------------------------- #
def _reject_jwt_json_constant(token: str) -> Any:
    """Refuse non-finite JSON constants (NaN, Infinity, -Infinity) in JWT segments."""
    raise AuthError(f"non-finite JSON constant in token: {token!r}")


def create_access_token(
    sub: str,
    *,
    secret: str,
    expires_in: int | float = _DEFAULT_TOKEN_TTL_SECONDS,
    now: Optional[int | float] = None,
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
    jti: Optional[str] = None,
) -> str:
    """Mint a signed ``HS256`` JWT for ``sub`` with ``exp`` and ``jti`` claims.

    Args:
        sub: The token subject (the authenticated username / client id).
        secret: The HMAC signing secret.
        expires_in: Token lifetime in seconds from ``now`` (must be finite and > 0).
        now: Optional issue time (epoch seconds) for deterministic tests; defaults
            to the current wall-clock timestamp after warming any configured store.
        issuer: Optional ``iss`` claim to stamp (omitted from the payload when
            ``None`` so tokens stay backward-compatible with issuer-agnostic
            deployments).
        audience: Optional ``aud`` claim to stamp (omitted when ``None``).
        jti: Optional JWT ID. When ``None`` a fresh UUID4 hex is generated; when
            ``""`` the ``jti`` claim is omitted (for legacy-token testing).

    Returns:
        The compact ``header.payload.signature`` JWT string.
    """
    if not _is_finite_timestamp(expires_in) or expires_in <= 0:
        raise ValueError("expires_in must be a positive finite number")
    if now is not None and not _is_finite_timestamp(now):
        raise ValueError("now must be a finite numeric timestamp")
    if now is None:
        try:
            recorded: Optional[float] = ensure_revocation_store_ready()
        except SignOutRecordsUnavailable:
            recorded = None
        issued: int | float = _issued_after(recorded)
    else:
        issued = now
    exp_val = issued + expires_in
    if not math.isfinite(float(exp_val)):
        raise ValueError("computed token exp timestamp must be finite")
    header = {"alg": _JWT_ALG, "typ": "JWT"}
    payload: Dict[str, Any] = {"sub": sub, "iat": issued, "exp": exp_val}
    token_jti = uuid.uuid4().hex if jti is None else (jti or None)
    if token_jti is not None:
        payload["jti"] = token_jti
    if issuer is not None:
        payload["iss"] = issuer
    if audience is not None:
        payload["aud"] = audience
    segments = [
        _b64url_encode(
            json.dumps(header, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ),
        _b64url_encode(
            json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ),
    ]
    signing_input = ".".join(segments).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    segments.append(_b64url_encode(signature))
    return ".".join(segments)


def decode_token_claims(
    token: str,
    *,
    secret: str,
    now: Optional[int | float] = None,
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
    check_revocation: bool = True,
    revocation_store: Optional[TokenRevocationStore] = None,
) -> dict[str, Any]:
    """Validate a JWT and return its decoded claims dict, or raise :class:`AuthError`."""
    if now is not None and not _is_finite_timestamp(now):
        raise AuthError("invalid current timestamp")
    current: int | float = time.time() if now is None else now
    try:
        header_seg, payload_seg, sig_seg = token.split(".")
        signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    except (ValueError, UnicodeEncodeError) as exc:
        raise AuthError("malformed token") from exc

    expected_sig = hmac.new(
        secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    try:
        actual_sig = _b64url_decode(sig_seg)
        header = json.loads(
            _b64url_decode(header_seg), parse_constant=_reject_jwt_json_constant
        )
        payload = json.loads(
            _b64url_decode(payload_seg), parse_constant=_reject_jwt_json_constant
        )
    except AuthError:
        raise
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise AuthError("malformed token") from exc

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise AuthError("bad signature")
    if not isinstance(header, dict) or header.get("alg") != _JWT_ALG:
        raise AuthError("unexpected algorithm")
    if not isinstance(payload, dict):
        raise AuthError("malformed payload")

    exp = payload.get("exp")
    if not _is_finite_timestamp(exp) or current >= exp:
        raise AuthError("token expired")
    if "nbf" in payload and payload["nbf"] is not None:
        nbf = payload["nbf"]
        if not _is_finite_timestamp(nbf):
            raise AuthError("malformed nbf claim")
        if current + _CLOCK_SKEW_SECONDS < nbf:
            raise AuthError("token not yet valid")
    if "iat" in payload and payload["iat"] is not None:
        iat = payload["iat"]
        if not _is_finite_timestamp(iat):
            raise AuthError("malformed iat claim")
        if current + _CLOCK_SKEW_SECONDS < iat:
            raise AuthError("token issued in the future")
    if "jti" in payload and payload["jti"] is not None:
        jti_claim = payload["jti"]
        if not isinstance(jti_claim, str) or not jti_claim.strip():
            raise AuthError("malformed jti claim")
    if issuer is not None and payload.get("iss") != issuer:
        raise AuthError("issuer mismatch")
    if audience is not None and payload.get("aud") != audience:
        raise AuthError("audience mismatch")
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        raise AuthError("missing subject")
    if check_revocation:
        # A caller that passes its own ``now`` is not on the wall clock the records use.
        _refuse_signed_out(
            payload,
            (
                revocation_store
                if revocation_store is not None
                else get_revocation_store()
            ),
            check_age=now is None,
        )
    return dict(payload)


def decode_token(
    token: str,
    *,
    secret: str,
    now: Optional[int | float] = None,
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
) -> str:
    """Validate a JWT and return its subject, or raise :class:`AuthError`."""
    claims = decode_token_claims(
        token,
        secret=secret,
        now=now,
        issuer=issuer,
        audience=audience,
    )
    return str(claims["sub"])


# --------------------------------------------------------------------------- #
# Environment-backed configuration (read every call; fail-closed — CESSPIT).
# --------------------------------------------------------------------------- #
def _is_production() -> bool:
    """Return ``True`` when ``DUTCHBAY_ENV`` selects the hardened production posture.

    The switch is deliberately explicit and opt-*in*: an unset/unknown value stays in
    the permissive dev posture, so a developer running the app locally never has to
    provision a mandatory issuer/audience. Only ``production`` / ``prod`` (case- and
    whitespace-insensitive) engages the mandatory posture (#858).
    """
    return os.environ.get("DUTCHBAY_ENV", "").strip().lower() in _PRODUCTION_ENV_VALUES


def jwt_secret_meets_prod_floor() -> bool:
    """Return ``True`` iff ``DUTCHBAY_JWT_SECRET`` satisfies the production floor (#2909)."""
    stripped = os.environ.get("DUTCHBAY_JWT_SECRET", "").strip()
    if not stripped:
        return False
    if stripped.lower() in _INSECURE_SECRET_VALUES:
        return False
    return len(stripped) >= _MIN_PROD_SECRET_LEN


def security_posture_booleans(*, app_docs_disabled: bool = False) -> Dict[str, bool]:
    """Return strictly boolean-only security posture indicators (#2909).

    Safe for ``/health/readiness``: reports boolean posture facts only and never
    echoes secrets, issuer/audience strings, or raw environment variable values.
    """
    production = _is_production()
    return {
        "production_mode": bool(production),
        "jwt_issuer_configured": bool(
            os.environ.get("DUTCHBAY_JWT_ISSUER", "").strip()
        ),
        "jwt_audience_configured": bool(
            os.environ.get("DUTCHBAY_JWT_AUDIENCE", "").strip()
        ),
        "jwt_secret_meets_prod_floor": bool(jwt_secret_meets_prod_floor()),
        "docs_disabled": bool(production or app_docs_disabled),
        "secure_cookies_enabled": bool(production),
        "hsts_enabled": bool(production),
    }


def _misconfigured(detail: str) -> HTTPException:
    """Build the canonical 500 for a server-side auth misconfiguration (fail-closed)."""
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=detail,
    )


def _jwt_secret() -> str:
    """Return the configured JWT secret, or 500 if the server is unconfigured.

    A missing secret is an operator error, not a client error: failing closed with
    a 500 (and never a hard-coded fallback secret) is the only safe behaviour. In a
    **production** context (:func:`_is_production`) a *known insecure placeholder*
    (``changeme``, ``secret``, ``dev``, …) or a secret shorter than
    :data:`_MIN_PROD_SECRET_LEN` is *also* rejected 500 — there is no silent weak-secret
    fallback, so a deployment cannot accidentally ship a guessable signing key (#858).
    The weak-secret rules are relaxed off-production so tests and local dev may use a
    short literal secret without provisioning a 32-byte one.
    """
    secret = os.environ.get("DUTCHBAY_JWT_SECRET", "")
    if not secret:
        raise _misconfigured(
            "authentication is not configured (DUTCHBAY_JWT_SECRET unset)"
        )
    if _is_production():
        stripped = secret.strip()
        if stripped.lower() in _INSECURE_SECRET_VALUES:
            raise _misconfigured(
                "DUTCHBAY_JWT_SECRET is a known insecure default; "
                "set a strong random secret in production"
            )
        if len(stripped) < _MIN_PROD_SECRET_LEN:
            raise _misconfigured(
                "DUTCHBAY_JWT_SECRET is too short for production "
                f"(need >= {_MIN_PROD_SECRET_LEN} chars)"
            )
    return secret


def _jwt_issuer() -> Optional[str]:
    """Return the configured ``iss`` binding — mandatory in production, opt-in in dev.

    An empty/whitespace value is treated as unset so a blank env var never becomes a
    token-rejecting ``iss=""`` requirement by accident. In a **production** context an
    unset issuer is a misconfiguration (500): a production surface must not accept an
    unbound token (#858). Off-production the binding stays opt-in (unset ⇒ ``None`` ⇒
    not enforced), backward-compatible with #842.
    """
    issuer = os.environ.get("DUTCHBAY_JWT_ISSUER", "").strip() or None
    if issuer is None and _is_production():
        raise _misconfigured(
            "DUTCHBAY_JWT_ISSUER is required in production "
            "(issuer/audience binding is mandatory)"
        )
    return issuer


def _jwt_audience() -> Optional[str]:
    """Return the configured ``aud`` binding — mandatory in production, opt-in in dev.

    Mirror of :func:`_jwt_issuer`: an unset audience is a 500 in a production context so
    no unbound token is accepted, and stays opt-in off-production (#858 / #842).
    """
    audience = os.environ.get("DUTCHBAY_JWT_AUDIENCE", "").strip() or None
    if audience is None and _is_production():
        raise _misconfigured(
            "DUTCHBAY_JWT_AUDIENCE is required in production "
            "(issuer/audience binding is mandatory)"
        )
    return audience


def _api_users() -> Dict[str, str]:
    """Parse ``DUTCHBAY_API_USERS`` into a ``{username: encoded_hash}`` map.

    Entries are comma-separated ``username:hash`` pairs. Blank or malformed entries
    are skipped (a single bad entry must not lock everyone out, nor crash a login).
    An absent variable yields an empty map ⇒ every login is rejected (fail-closed).
    """
    raw = os.environ.get("DUTCHBAY_API_USERS", "")
    users: Dict[str, str] = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        username, sep, encoded = entry.partition(":")
        if sep and username and encoded:
            users[username] = encoded
    return users


# A fixed dummy PBKDF2 hash (random password + salt, computed once at import) used to
# equalize the cost of an unknown-username login with a known-username-wrong-password login.
# Without it, authenticate_user short-circuits on an unknown username and never runs the
# ~600k-iteration PBKDF2, so the 401 returns in microseconds while a real username pays the
# full hashing cost -- a measurable timing side channel that lets an unauthenticated caller
# enumerate valid usernames on the public /token route (CWE-208 / CWE-204, round-2 audit).
_DUMMY_PASSWORD_HASH = hash_password(os.urandom(32).hex())


def authenticate_user(username: str, password: str) -> Optional[str]:
    """Return the username if the credentials are valid, else ``None``.

    Runs a PBKDF2 verification on both the known- and unknown-username paths so the
    response time does not reveal whether ``username`` exists (constant-time w.r.t.
    username existence; the identical 401 body already closes the message channel).

    Args:
        username: The submitted username.
        password: The submitted plaintext password.

    Returns:
        The authenticated subject (``username``) on success, ``None`` otherwise.
    """
    encoded = _api_users().get(username)
    if encoded is None:
        # Unknown user: still pay the PBKDF2 cost against a dummy hash and discard it, so
        # this path is indistinguishable by timing from a wrong password for a real user.
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, encoded):
        return None
    return username


def login_for_access_token(username: str, password: str) -> str:
    """Authenticate credentials and mint an access token, or raise 401/500/503.

    Args:
        username: The submitted username.
        password: The submitted plaintext password.

    Returns:
        A freshly-minted ``HS256`` access token for the authenticated subject.

    Raises:
        HTTPException: 401 if the credentials are invalid; 500 (via
            :func:`_jwt_secret`) if the signing secret is unconfigured; 503
            (:class:`SignOutRecordsUnavailable`) if a configured durable sign-out
            store cannot be opened or queried.
    """
    subject = authenticate_user(username, password)
    if subject is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    secret = _jwt_secret()
    issuer = _jwt_issuer()
    audience = _jwt_audience()
    recorded = ensure_revocation_store_ready()
    return create_access_token(
        subject,
        secret=secret,
        now=_issued_after(recorded),
        issuer=issuer,
        audience=audience,
    )


class SlidingWindowLoginRateLimiter:
    """Thread-safe, bounded-memory two-tier CWE-307 sliding-window failed-login rate limiter.

    Tracks failed login timestamps BOTH per ``(client_ip, normalized_username)`` AND
    aggregate per ``client_ip`` in separate LRU-ordered dictionaries capped at
    ``max_tracked_keys`` from ``config/serving/security_and_compute_limits.yaml``.
    Flooding distinct bogus usernames from one ``client_ip`` therefore trips the
    aggregate per-IP lockout ceiling (``max_failed_attempts_per_ip``) instead of
    evicting ``(client_ip, "admin")`` to bypass brute-force throttling.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: "OrderedDict[tuple[str, str], deque[float]]" = OrderedDict()
        self._ip_failures: "OrderedDict[str, deque[float]]" = OrderedDict()

    @staticmethod
    def _normalize_key(client_ip: str, username: str) -> tuple[str, str]:
        ip_norm = (client_ip or "").strip() or "unknown"
        user_norm = (username or "").strip().lower()
        return (ip_norm, user_norm)

    @staticmethod
    def _prune_bucket(
        table: "OrderedDict[Any, deque[float]]",
        key: Any,
        *,
        cutoff: float,
    ) -> Optional[deque[float]]:
        dq = table.get(key)
        if dq is None:
            return None
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            del table[key]
            return None
        return dq

    @staticmethod
    def _record_in_bounded_table(
        table: "OrderedDict[Any, deque[float]]",
        key: Any,
        *,
        now: float,
        cutoff: float,
        max_keys: int,
    ) -> None:
        dq = SlidingWindowLoginRateLimiter._prune_bucket(table, key, cutoff=cutoff)
        if dq is None:
            if len(table) >= max_keys:
                expired_keys = [
                    k
                    for k, timestamps in table.items()
                    if not timestamps or timestamps[-1] <= cutoff
                ]
                for k in expired_keys:
                    del table[k]
                while len(table) >= max_keys:
                    table.popitem(last=False)
            dq = deque()
            table[key] = dq
        dq.append(now)
        table.move_to_end(key)

    def check_retry_after(self, client_ip: str, username: str) -> Optional[int]:
        """Return ``Retry-After`` seconds if ``(client_ip, username)`` or ``client_ip`` is throttled."""
        limits = load_serving_security_limits()
        key = self._normalize_key(client_ip, username)
        ip_norm = key[0]
        with self._lock:
            now = self._clock()
            cutoff = now - limits.login_window_seconds
            retry_candidates: list[int] = []

            dq = self._prune_bucket(self._failures, key, cutoff=cutoff)
            if dq is not None and len(dq) >= limits.login_max_failed_attempts:
                self._failures.move_to_end(key)
                remaining = (dq[0] + limits.login_window_seconds) - now
                retry_candidates.append(max(1, int(math.ceil(remaining))))

            ip_dq = self._prune_bucket(self._ip_failures, ip_norm, cutoff=cutoff)
            if (
                ip_dq is not None
                and len(ip_dq) >= limits.login_max_failed_attempts_per_ip
            ):
                self._ip_failures.move_to_end(ip_norm)
                ip_remaining = (ip_dq[0] + limits.login_window_seconds) - now
                retry_candidates.append(max(1, int(math.ceil(ip_remaining))))

            return max(retry_candidates) if retry_candidates else None

    def record_failure(self, client_ip: str, username: str) -> None:
        """Record a failed credential attempt in both per-(IP, user) and per-IP bounded tables."""
        limits = load_serving_security_limits()
        key = self._normalize_key(client_ip, username)
        ip_norm = key[0]
        with self._lock:
            now = self._clock()
            cutoff = now - limits.login_window_seconds
            self._record_in_bounded_table(
                self._failures,
                key,
                now=now,
                cutoff=cutoff,
                max_keys=limits.login_max_tracked_keys,
            )
            self._record_in_bounded_table(
                self._ip_failures,
                ip_norm,
                now=now,
                cutoff=cutoff,
                max_keys=limits.login_max_tracked_keys,
            )

    def record_success(self, client_ip: str, username: str) -> None:
        """Clear prior below-threshold failures for ``(client_ip, username)`` on success."""
        key = self._normalize_key(client_ip, username)
        with self._lock:
            self._failures.pop(key, None)

    def tracked_key_count(self) -> int:
        """Return current tracked ``(client_ip, username)`` failure-bucket count."""
        with self._lock:
            return len(self._failures)

    def tracked_ip_count(self) -> int:
        """Return current tracked aggregate ``client_ip`` failure-bucket count."""
        with self._lock:
            return len(self._ip_failures)

    def reset(self) -> None:
        """Clear all recorded login failure buckets."""
        with self._lock:
            self._failures.clear()
            self._ip_failures.clear()


_login_rate_limiter = SlidingWindowLoginRateLimiter()


def get_login_rate_limiter() -> SlidingWindowLoginRateLimiter:
    """Return the process-wide login rate limiter instance."""
    return _login_rate_limiter


def reset_login_rate_limiter() -> None:
    """Reset the process-wide login rate limiter (used for deterministic test isolation)."""
    _login_rate_limiter.reset()


def extract_client_ip(request: Optional[Request]) -> str:
    """Extract peer socket IP without trusting unverified client-supplied forwarding headers."""
    if request is not None and request.client is not None and request.client.host:
        return str(request.client.host)
    return "unknown"


def rate_limited_login_for_access_token(
    username: str,
    password: str,
    *,
    client_ip: str = "unknown",
    limiter: Optional[SlidingWindowLoginRateLimiter] = None,
) -> str:
    """Enforce CWE-307 sliding-window rate limiting around :func:`login_for_access_token`.

    Raises HTTP 429 with a ``Retry-After`` header when ``(client_ip, username)``
    has reached ``login_max_failed_attempts`` within ``login_window_seconds``.
    Server misconfigurations (HTTP 500) propagate without incrementing failure counts.
    """
    active_limiter = limiter if limiter is not None else _login_rate_limiter
    retry_after = active_limiter.check_retry_after(client_ip, username)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts; please retry later.",
            headers={"Retry-After": str(retry_after)},
        )
    try:
        token = login_for_access_token(username, password)
    except AuthError:
        active_limiter.record_failure(client_ip, username)
        raise
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            active_limiter.record_failure(client_ip, username)
        raise
    active_limiter.record_success(client_ip, username)
    return token


def _unauthorized() -> HTTPException:
    """Build the canonical 401 for a missing/invalid bearer token."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_token_claims(
    token: Optional[str] = Depends(oauth2_scheme),
) -> dict[str, Any]:
    """FastAPI dependency: validate bearer token and return decoded claims, or 401."""
    if not token:
        raise _unauthorized()
    secret = _jwt_secret()
    try:
        return decode_token_claims(
            token,
            secret=secret,
            issuer=_jwt_issuer(),
            audience=_jwt_audience(),
        )
    except AuthError as exc:
        raise _unauthorized() from exc


def get_current_subject(token: Optional[str] = Depends(oauth2_scheme)) -> str:
    """FastAPI dependency: resolve the bearer token to its subject, or 401.

    Args:
        token: The bearer token extracted from the ``Authorization`` header
            (``None`` when the header is absent).

    Returns:
        The authenticated subject (the token's ``sub`` claim) — bound by the API to
        each job for per-client isolation.

    Raises:
        HTTPException: 401 when the token is missing, malformed, forged, or expired;
            500 when the signing secret is unconfigured.
    """
    if not token:
        raise _unauthorized()
    secret = _jwt_secret()
    try:
        return decode_token(
            token,
            secret=secret,
            issuer=_jwt_issuer(),
            audience=_jwt_audience(),
        )
    except AuthError as exc:
        raise _unauthorized() from exc
