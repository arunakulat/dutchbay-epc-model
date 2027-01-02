"""Verify a DEPLOYED instance from outside, using only its public health surface,
or verify local production environment posture prior to/during deployment (``--env``).

Why this exists
---------------
Confirming what a running deployment actually has installed previously needed ``flyctl`` access
to the machine. That put an ops credential in front of an engineering question, and it blocked
everyone who lacked one — CI, a reviewer checking a claim, a colleague during an incident.

This script asks the instance instead. It needs a URL and nothing else: no Fly token, no SSH, no
cloud console. Anything it reports came from the deployment's own ``/health`` and
``/health/readiness`` routes. In ``--env`` mode (and via :func:`verify_deployment_posture`), it
also verifies local environment variables for production deployment readiness (`H-05` / `#3061`)
without echoing secrets, hashes, or raw database URLs.

What it checks
--------------
1. Liveness, and that the contract version matches what this checkout expects.
2. Runtime-critical configuration is PRESENT (booleans only — the routes never echo a secret).
3. Every optional extra the image installs is present, satisfies its declared pin, and — with
   ``--deep`` — actually imports. The deep check is the one that catches WeasyPrint installed
   without the pango/cairo system libraries, which is a real and silent image-build failure.
4. With ``--env`` (or :func:`verify_deployment_posture`), fail-closed production environment
   readiness (`DUTCHBAY_ENV`, `DUTCHBAY_JWT_SECRET`, `DUTCHBAY_COOKIE_SECURE`,
   `DUTCHBAY_WEB_ALLOWED_ORIGINS`, durable workspace/revocation store, and `DUTCHBAY_API_USERS`),
   emitting JSON-first output ``{ok, checks, failed_checks}``.

Exit codes
----------
``0`` all checks passed · ``1`` a check failed · ``2`` the instance was unreachable or answered
something that is not this application. A non-zero exit is CI-usable as a post-deploy gate.

Usage
-----
    python scripts/verify_deployment.py https://dutchbay-epc-model.fly.dev
    python scripts/verify_deployment.py https://staging.example --deep --json
    python scripts/verify_deployment.py https://staging.example --expect-extra report
    python scripts/verify_deployment.py http://127.0.0.1:8000 --allow-dev-posture
    python scripts/verify_deployment.py --env [--pretty]

GWTF:
    - CLI-01: argparse is banned repo-wide, so this parses ``sys.argv`` directly. It is an ops
      utility outside the Hydra-configured application surface, not a pipeline entrypoint.
    - CESSPIT: no silent defaults. An unreachable host, a non-JSON body and a missing key are
      each reported distinctly rather than collapsing to a generic failure.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Any, Optional

#: Exit codes.
OK, FAILED, UNREACHABLE = 0, 1, 2

#: Seconds to wait per request. A deep probe imports real packages, so it needs headroom.
DEFAULT_TIMEOUT = 30.0  # arch01: HTTP deployment health-check request timeout (seconds)

_TICK, _CROSS, _WARN = "PASS", "FAIL", "WARN"

REQUIRED_SECURITY_POSTURE_KEYS: tuple[str, ...] = (
    "production_mode",
    "jwt_issuer_configured",
    "jwt_audience_configured",
    "jwt_secret_meets_prod_floor",
    "docs_disabled",
    "secure_cookies_enabled",
    "hsts_enabled",
)

_TRUE_TOKENS = frozenset({"1", "true", "yes", "on"})
_FALSE_TOKENS = frozenset({"0", "false", "no", "off"})
_ENV_PRODUCTION_VALUES = frozenset({"production", "prod"})
_MIN_JWT_SECRET_CHARS = 32  # arch01: minimum 256-bit HMAC secret character floor
_INSECURE_JWT_PLACEHOLDERS = frozenset(
    {
        "changeme",
        "change-me",
        "secret",
        "password",
        "default",
        "test",
        "dev",
        "development",
        "dutchbay-dev-secret",
        "insecure",
        "placeholder",
        "replace-me",
    }
)


def _env_check_row(name: str, passed: bool, message: str) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "message": message}


def _validate_allowed_origins(raw: str) -> tuple[bool, str]:
    stripped = raw.strip()
    if not stripped:
        return (
            False,
            "DUTCHBAY_WEB_ALLOWED_ORIGINS must declare at least one HTTPS/HTTP origin.",
        )
    if "*" in stripped:
        return False, "DUTCHBAY_WEB_ALLOWED_ORIGINS must not contain wildcard '*'."
    valid_count = 0
    for item in stripped.split(","):
        candidate = item.strip().rstrip("/")
        if not candidate:
            continue
        try:
            parts = urllib.parse.urlsplit(candidate)
        except ValueError:
            return (
                False,
                "DUTCHBAY_WEB_ALLOWED_ORIGINS contains a malformed origin URL.",
            )
        if (
            parts.scheme not in ("http", "https")
            or not parts.netloc
            or parts.username is not None
            or parts.password is not None
            or parts.path
            or parts.query
            or parts.fragment
        ):
            return (
                False,
                "DUTCHBAY_WEB_ALLOWED_ORIGINS entries must be strict RFC 6454 origins (scheme://host[:port]).",
            )
        valid_count += 1
    if valid_count == 0:
        return False, "DUTCHBAY_WEB_ALLOWED_ORIGINS contains no valid origin entries."
    return True, f"Validated {valid_count} explicit origin(s)."


def _validate_durable_store(source_env: Mapping[str, str]) -> tuple[bool, str]:
    db_url = source_env.get("DUTCHBAY_DATABASE_URL", "").strip()
    db_path = source_env.get("DUTCHBAY_WORKSPACE_DB_PATH", "").strip()
    if db_url:
        if ":memory:" in db_url.lower():
            return (
                False,
                "DUTCHBAY_DATABASE_URL must not point to an in-memory store.",
            )
        return True, "Durable database URL configured via DUTCHBAY_DATABASE_URL."
    if db_path:
        if db_path == ":memory:" or "mode=memory" in db_path.lower():
            return (
                False,
                "DUTCHBAY_WORKSPACE_DB_PATH must not use SQLite ':memory:'.",
            )
        return (
            True,
            "Durable workspace database path configured via DUTCHBAY_WORKSPACE_DB_PATH.",
        )
    return (
        False,
        "Configure DUTCHBAY_WORKSPACE_DB_PATH or DUTCHBAY_DATABASE_URL (not ':memory:') for durable revocation/workspace storage.",
    )


def _validate_api_users(raw: str) -> tuple[bool, str]:
    count = 0
    for entry in raw.split(","):
        cleaned = entry.strip()
        if not cleaned:
            continue
        username, sep, encoded = cleaned.partition(":")
        if not (sep and username.strip() and encoded.strip()):
            return False, "DUTCHBAY_API_USERS contains a malformed user:hash entry."
        count += 1
    if count == 0:
        return (
            False,
            "DUTCHBAY_API_USERS must declare at least one user:pbkdf2_hash entry.",
        )
    return True, f"Configured {count} API user credential entry/entries."


def verify_deployment_posture(
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Evaluate production environment posture from ``env`` (defaults to ``os.environ``).

    Never echoes secret values, credential hashes, or raw database DSNs into the returned report.
    """
    source_env: Mapping[str, str] = os.environ if env is None else env
    checks: list[dict[str, Any]] = []

    env_mode = source_env.get("DUTCHBAY_ENV", "").strip().lower()
    is_prod = env_mode in _ENV_PRODUCTION_VALUES
    checks.append(
        _env_check_row(
            "dutchbay_env_production",
            is_prod,
            (
                "DUTCHBAY_ENV is set to hardened production posture."
                if is_prod
                else "DUTCHBAY_ENV must be set to 'production' (or 'prod')."
            ),
        )
    )

    jwt_secret = source_env.get("DUTCHBAY_JWT_SECRET", "").strip()
    secret_ok = (
        bool(jwt_secret)
        and len(jwt_secret) >= _MIN_JWT_SECRET_CHARS
        and jwt_secret.lower() not in _INSECURE_JWT_PLACEHOLDERS
    )
    checks.append(
        _env_check_row(
            "jwt_secret_strength",
            secret_ok,
            (
                f"DUTCHBAY_JWT_SECRET meets >= {_MIN_JWT_SECRET_CHARS}-char floor and is non-placeholder."
                if secret_ok
                else f"DUTCHBAY_JWT_SECRET must be non-empty, >= {_MIN_JWT_SECRET_CHARS} chars, and not a known placeholder."
            ),
        )
    )

    jwt_issuer = source_env.get("DUTCHBAY_JWT_ISSUER", "").strip()
    issuer_ok = bool(jwt_issuer)
    checks.append(
        _env_check_row(
            "jwt_issuer_configured",
            issuer_ok,
            (
                "DUTCHBAY_JWT_ISSUER is configured (mandatory production iss claim binding)."
                if issuer_ok
                else "DUTCHBAY_JWT_ISSUER is required in production (non-empty iss binding)."
            ),
        )
    )

    jwt_audience = source_env.get("DUTCHBAY_JWT_AUDIENCE", "").strip()
    audience_ok = bool(jwt_audience)
    checks.append(
        _env_check_row(
            "jwt_audience_configured",
            audience_ok,
            (
                "DUTCHBAY_JWT_AUDIENCE is configured (mandatory production aud claim binding)."
                if audience_ok
                else "DUTCHBAY_JWT_AUDIENCE is required in production (non-empty aud binding)."
            ),
        )
    )

    raw_cookie_sec = source_env.get("DUTCHBAY_COOKIE_SECURE")
    if raw_cookie_sec is None or not raw_cookie_sec.strip():
        cookie_ok = is_prod
        cookie_msg = (
            "Session cookie Secure attribute active via DUTCHBAY_ENV=production."
            if cookie_ok
            else "Session cookie Secure attribute requires DUTCHBAY_ENV=production."
        )
    else:
        token = raw_cookie_sec.strip().lower()
        cookie_ok = is_prod and token in _TRUE_TOKENS and token not in _FALSE_TOKENS
        cookie_msg = (
            "Session cookie Secure attribute active via DUTCHBAY_ENV=production (DUTCHBAY_COOKIE_SECURE=true)."
            if cookie_ok
            else (
                "DUTCHBAY_COOKIE_SECURE must not be disabled/invalid; runtime derives cookie Secure from DUTCHBAY_ENV=production."
            )
        )
    checks.append(_env_check_row("cookie_secure_enabled", cookie_ok, cookie_msg))

    origins_ok, origins_msg = _validate_allowed_origins(
        source_env.get("DUTCHBAY_WEB_ALLOWED_ORIGINS", "")
    )
    checks.append(_env_check_row("web_allowed_origins", origins_ok, origins_msg))

    store_ok, store_msg = _validate_durable_store(source_env)
    checks.append(_env_check_row("durable_workspace_store", store_ok, store_msg))

    users_ok, users_msg = _validate_api_users(source_env.get("DUTCHBAY_API_USERS", ""))
    checks.append(_env_check_row("api_users_configured", users_ok, users_msg))

    failed_checks = [c["name"] for c in checks if not c["passed"]]
    return {
        "ok": len(failed_checks) == 0,
        "checks": checks,
        "failed_checks": failed_checks,
    }


def run_env_posture_cli(argv: Sequence[str] | None = None) -> int:
    """JSON-first CLI entrypoint for local environment posture verification (``--env``)."""
    args = list(sys.argv[1:] if argv is None else argv)
    allowed_flags = {"--env", "--check-env", "--pretty", "--json"}
    unknown = [a for a in args if a not in allowed_flags]
    indent: int | None = 2 if "--pretty" in args else None
    if unknown:
        err_payload = {
            "ok": False,
            "checks": [
                _env_check_row(
                    "cli_arguments",
                    False,
                    f"Unsupported CLI argument(s): {', '.join(unknown)}",
                )
            ],
            "failed_checks": ["cli_arguments"],
        }
        print(json.dumps(err_payload, indent=indent, sort_keys=True))
        return UNREACHABLE
    report = verify_deployment_posture()
    print(json.dumps(report, indent=indent, sort_keys=True))
    return OK if report["ok"] else FAILED


class Reporter:
    """Collects results so the exit code reflects everything, not just the first failure."""

    def __init__(self, *, as_json: bool) -> None:
        self.as_json = as_json
        self.rows: list[dict[str, Any]] = []
        self.failed = False

    def record(
        self, check: str, ok: bool, detail: str, *, warn_only: bool = False
    ) -> None:
        status = _TICK if ok else (_WARN if warn_only else _CROSS)
        if not ok and not warn_only:
            self.failed = True
        self.rows.append({"check": check, "status": status, "detail": detail})
        if not self.as_json:
            print(f"  [{status}] {check}: {detail}")

    def finish(self) -> int:
        if self.as_json:
            failed_checks = [
                row["check"] for row in self.rows if row["status"] == _CROSS
            ]
            print(
                json.dumps(
                    {
                        "ok": not self.failed,
                        "checks": self.rows,
                        "failed_checks": failed_checks,
                    },
                    indent=2,
                )
            )
        elif self.failed:
            print("\nFAILED — one or more checks did not pass.")
        else:
            print("\nAll checks passed.")
        return FAILED if self.failed else OK


def _open_json_and_headers(url: str, timeout: float) -> tuple[Any, dict[str, str]]:
    """GET an http(s) URL and return ``(parsed_json, lowercased_headers)``."""
    parsed_url = urllib.parse.urlsplit(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        raise RuntimeError(f"unsupported or invalid URL scheme for {url!r}")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(  # noqa: S310  # nosec B310
            request, timeout=timeout
        ) as response:
            raw = response.read().decode("utf-8")
            headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"cannot reach {url}: {exc.reason}") from exc
    except OSError as exc:
        raise RuntimeError(f"cannot reach {url}: {exc}") from exc
    try:
        return json.loads(raw), headers
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{url} did not return JSON (first 120 chars: {raw[:120]!r})"
        ) from exc


def fetch(url: str, timeout: float) -> Any:
    """GET a URL and parse JSON, raising a plain RuntimeError with a usable message."""
    body, _ = _open_json_and_headers(url, timeout)
    return body


_DEFAULT_FETCH = fetch


def fetch_with_headers(url: str, timeout: float) -> tuple[Any, dict[str, str]]:
    """GET JSON plus lowercased HTTP headers, honoring direct ``fetch`` test stubs."""
    if fetch is not _DEFAULT_FETCH:
        return fetch(url, timeout), {}
    return _open_json_and_headers(url, timeout)


def parse_hsts_max_age(header_value: Optional[str]) -> Optional[int]:
    """Extract a positive single ``max-age`` value from ``Strict-Transport-Security``."""
    if not isinstance(header_value, str) or not header_value.strip():
        return None
    max_ages: list[int] = []
    for raw_part in header_value.split(";"):
        part = raw_part.strip()
        if not part or "=" not in part:
            continue
        name, val = part.split("=", 1)
        if name.strip().lower() != "max-age":
            continue
        cleaned = val.strip()
        if cleaned.startswith('"') and cleaned.endswith('"') and len(cleaned) > 1:
            cleaned = cleaned[1:-1].strip()
        if not (cleaned.isascii() and cleaned.isdigit()):
            return None
        parsed = int(cleaned)
        if parsed <= 0:
            return None
        max_ages.append(parsed)
    return max_ages[0] if len(max_ages) == 1 else None


def expected_contract_version() -> Optional[str]:
    """The contract version this checkout expects, or ``None`` if it cannot be imported.

    Running ``python scripts/verify_deployment.py`` puts ``scripts/`` on ``sys.path``, not the
    repository root, so the project package is added explicitly. Running detached from the source
    tree entirely — e.g. the script copied onto a bastion — is legitimate and degrades to
    ``None`` (reported as a warning, not a failure).
    """
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from app.api.responses import API_CONTRACT_VERSION

        return str(API_CONTRACT_VERSION)
    except (
        Exception
    ):  # noqa: BLE001 - running detached from the source tree is legitimate
        return None


def check_liveness(
    base: str,
    rep: Reporter,
    timeout: float,
    *,
    allow_dev_posture: bool = False,
) -> None:
    body, headers = fetch_with_headers(f"{base}/health", timeout)
    rep.record(
        "liveness", body.get("status") == "ok", f"/health -> {body.get('status')!r}"
    )
    if base.startswith("https://"):
        hsts_raw = headers.get("strict-transport-security")
        max_age = parse_hsts_max_age(hsts_raw)
        rep.record(
            "hsts header",
            max_age is not None,
            (
                f"max-age={max_age}"
                if max_age is not None
                else f"missing or invalid Strict-Transport-Security ({hsts_raw!r})"
            ),
            warn_only=allow_dev_posture,
        )
    else:
        rep.record(
            "https transport",
            False,
            "cleartext http:// target lacks TLS/HSTS (pass --allow-dev-posture for local dev)",
            warn_only=allow_dev_posture,
        )
    served = body.get("contract_version")
    expected = expected_contract_version()
    if expected is None:
        rep.record(
            "contract version",
            True,
            f"instance reports {served!r}; not comparable (source tree unavailable)",
            warn_only=True,
        )
    else:
        rep.record(
            "contract version",
            served == expected,
            f"instance {served!r} vs this checkout {expected!r}",
        )


def check_readiness(
    base: str,
    rep: Reporter,
    timeout: float,
    *,
    deep: bool,
    expect: tuple[str, ...],
    allow_dev_posture: bool = False,
) -> None:
    url = f"{base}/health/readiness" + ("?deep=true" if deep else "")
    body, _ = fetch_with_headers(url, timeout)

    runtime = body.get("runtime") or {}
    if runtime:
        rep.record(
            "runtime identity",
            True,
            f"{runtime.get('distribution')} {runtime.get('version')} on Python "
            f"{runtime.get('python')} / {runtime.get('platform')}",
        )

    checks = body.get("checks") or {}
    for key, present in sorted(checks.items()):
        rep.record(f"config: {key}", bool(present), "present" if present else "MISSING")

    posture = body.get("security_posture")
    if not isinstance(posture, dict) or not posture:
        rep.record(
            "security posture",
            False,
            "instance reported no security_posture block — it predates the #2909 readiness posture diagnostic",
            warn_only=allow_dev_posture,
        )
    else:
        for key in REQUIRED_SECURITY_POSTURE_KEYS:
            val = posture.get(key)
            ok = type(val) is bool and val is True
            rep.record(
                f"posture: {key}",
                ok,
                "true" if ok else f"{val!r}",
                warn_only=allow_dev_posture,
            )

    if body.get("extras_error"):
        rep.record("extras probe", False, f"probe failed: {body['extras_error']}")
        return

    extras = body.get("extras") or {}
    if not extras:
        rep.record(
            "extras probe",
            False,
            "instance reported no extras block — it predates the readiness extras diagnostic",
        )
        return

    for name in expect:
        if name not in extras:
            rep.record(f"extra: {name}", False, "not reported by the instance")

    for name, status in sorted(extras.items()):
        detail = []
        if status.get("missing"):
            detail.append(f"missing={','.join(status['missing'])}")
        if status.get("broken"):
            detail.append(f"broken={','.join(status['broken'])}")
        if not detail:
            versions = ", ".join(
                f"{p['distribution']}=={p['installed_version']}"
                for p in status.get("packages", ())
                if p.get("installed_version")
            )
            detail.append(versions or "no packages declared")
        if deep and status.get("deep_probed") and status.get("available"):
            detail.append("all imported")
        rep.record(f"extra: {name}", bool(status.get("available")), "; ".join(detail))

        if deep and not status.get("deep_probed"):
            rep.record(
                f"extra: {name} (deep)",
                False,
                "deep probe requested but the instance did not perform one",
            )
        for pkg in status.get("packages", ()):
            if pkg.get("importable") is False:
                rep.record(
                    f"import: {pkg['distribution']}",
                    False,
                    pkg.get("import_error") or "import failed",
                )
            if pkg.get("satisfies_spec") is False:
                rep.record(
                    f"pin: {pkg['distribution']}",
                    False,
                    f"installed {pkg['installed_version']} violates {pkg['declared_spec']}",
                )


def _parse_allow_dev_posture_override(token: str) -> bool:
    """Parse ``allow_dev_posture=<bool>`` or ``--allow-dev-posture=<bool>``."""
    _, raw_val = token.split("=", 1)
    norm = raw_val.strip().lower()
    if norm in ("true", "1", "yes"):
        return True
    if norm in ("false", "0", "no"):
        return False
    raise ValueError(f"invalid boolean value for allow_dev_posture: {raw_val!r}")


def main(argv: list[str]) -> int:
    raw_tokens = argv[1:]
    if "--env" in raw_tokens or "--check-env" in raw_tokens:
        return run_env_posture_cli(raw_tokens)
    flag_list = [a for a in raw_tokens if a.startswith("-")]
    flags = set(flag_list)
    args = [
        a
        for a in raw_tokens
        if not a.startswith("-") and not a.startswith("allow_dev_posture=")
    ]

    if not args or "-h" in flags or "--help" in flags:
        print(__doc__)
        return OK if ("-h" in flags or "--help" in flags) else FAILED

    posture_choices: list[bool] = []
    try:
        for token in raw_tokens:
            if token == "--allow-dev-posture":
                posture_choices.append(True)
            elif token.startswith("--allow-dev-posture=") or token.startswith(
                "allow_dev_posture="
            ):
                posture_choices.append(_parse_allow_dev_posture_override(token))
        if len(set(posture_choices)) > 1:
            raise ValueError("conflicting allow_dev_posture flags supplied")
    except ValueError as exc:
        if "--json" in flags:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"  [{_CROSS}] argument error: {exc}")
        return FAILED
    allow_dev_posture = posture_choices[-1] if posture_choices else False

    base = args[0].rstrip("/")
    if "://" in base and not base.startswith(("http://", "https://")):
        if "--json" in flags:
            print(
                json.dumps(
                    {"ok": False, "error": f"unsupported URL scheme in {base!r}"},
                    indent=2,
                )
            )
        else:
            print(f"  [{_CROSS}] argument error: unsupported URL scheme in {base!r}")
        return FAILED
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    deep = "--deep" in flags
    as_json = "--json" in flags
    expect = tuple(a for a in args[1:]) or ()
    for flag in flag_list:
        if flag.startswith("--expect-extra="):
            expect += (flag.split("=", 1)[1],)

    rep = Reporter(as_json=as_json)
    if not as_json:
        print(f"Verifying {base}{' (deep)' if deep else ''}\n")
    try:
        check_liveness(base, rep, DEFAULT_TIMEOUT, allow_dev_posture=allow_dev_posture)
        check_readiness(
            base,
            rep,
            DEFAULT_TIMEOUT,
            deep=deep,
            expect=expect,
            allow_dev_posture=allow_dev_posture,
        )
    except RuntimeError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"  [{_CROSS}] unreachable: {exc}")
        return UNREACHABLE
    return rep.finish()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
