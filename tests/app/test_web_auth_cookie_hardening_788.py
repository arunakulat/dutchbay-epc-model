"""Negative-control and hardening tests for web require_same_origin (#788)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.web.auth_cookie import ALLOWED_ORIGINS_ENV, require_same_origin


def _make_request(
    *,
    scheme: str = "https",
    host: str = "app.dutchbay.local",
    origin: str | None = None,
    referer: str | None = None,
) -> Request:
    headers: list[tuple[bytes, bytes]] = [(b"host", host.encode("latin-1"))]
    if origin is not None:
        headers.append((b"origin", origin.encode("latin-1")))
    if referer is not None:
        headers.append((b"referer", referer.encode("latin-1")))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": scheme,
        "path": "/wizard/run",
        "raw_path": b"/wizard/run",
        "query_string": b"",
        "headers": headers,
        "server": (host.split(":")[0], 443 if scheme == "https" else 80),
    }
    return Request(scope)


def test_same_origin_allows_matching_scheme_and_default_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    require_same_origin(
        _make_request(
            scheme="https",
            host="app.dutchbay.local",
            origin="https://app.dutchbay.local",
        )
    )
    require_same_origin(
        _make_request(
            scheme="https",
            host="app.dutchbay.local",
            origin="https://app.dutchbay.local:443",
        )
    )
    require_same_origin(
        _make_request(scheme="http", host="localhost:80", origin="http://localhost")
    )
    require_same_origin(
        _make_request(
            scheme="https",
            host="app.dutchbay.local",
            referer="https://app.dutchbay.local/wizard?step=2",
        )
    )


def test_same_origin_rejects_scheme_downgrade_and_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    # Cross-scheme downgrade (http -> https) must be refused.
    with pytest.raises(HTTPException) as exc_info:
        require_same_origin(
            _make_request(
                scheme="https",
                host="app.dutchbay.local",
                origin="http://app.dutchbay.local",
            )
        )
    assert exc_info.value.status_code == 403

    # Cross-scheme upgrade (https -> http) must also be refused unless allowlisted.
    with pytest.raises(HTTPException) as exc_info_up:
        require_same_origin(
            _make_request(
                scheme="http",
                host="app.dutchbay.local",
                origin="https://app.dutchbay.local",
            )
        )
    assert exc_info_up.value.status_code == 403

    # Scheme downgrade via Referer must also be refused.
    with pytest.raises(HTTPException) as exc_ref:
        require_same_origin(
            _make_request(
                scheme="https",
                host="app.dutchbay.local",
                referer="http://app.dutchbay.local/wizard",
            )
        )
    assert exc_ref.value.status_code == 403


@pytest.mark.parametrize(
    "bad_origin",
    [
        "null",
        "https://user@app.dutchbay.local",
        "https://user:pass@app.dutchbay.local",
        "https://app.dutchbay.local/evil",
        "https://app.dutchbay.local?x=1",
        "https://app.dutchbay.local#frag",
        "https://app.dutchbay.local:8443",
        "javascript://app.dutchbay.local",
    ],
)
def test_same_origin_rejects_malformed_origin_headers(
    monkeypatch: pytest.MonkeyPatch, bad_origin: str
) -> None:
    monkeypatch.delenv(ALLOWED_ORIGINS_ENV, raising=False)
    with pytest.raises(HTTPException) as exc_info:
        require_same_origin(
            _make_request(scheme="https", host="app.dutchbay.local", origin=bad_origin)
        )
    assert exc_info.value.status_code == 403


def test_allowed_origins_env_permits_explicit_reverse_proxy_origin_and_ignores_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        ALLOWED_ORIGINS_ENV,
        "https://public.dutchbay.local:443, https://bad.local/path, https://u@bad2.local",
    )
    require_same_origin(
        _make_request(
            scheme="http",
            host="internal:8000",
            origin="https://public.dutchbay.local",
        )
    )
    with pytest.raises(HTTPException) as exc_info:
        require_same_origin(
            _make_request(
                scheme="http", host="internal:8000", origin="https://bad.local"
            )
        )
    assert exc_info.value.status_code == 403
