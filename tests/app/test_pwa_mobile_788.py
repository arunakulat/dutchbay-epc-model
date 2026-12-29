"""Tests for Phase 2 Slice P2-1 installable PWA foundation & mobile-first layout (#788, #925)."""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.auth import hash_password, reset_revocation_store
from app.api.main import app

_SECRET = "pwa-v17-test-signing-secret-0123456789abcdef"
_USERNAME = "pwa_analyst"
_PASSWORD = "correct horse battery staple"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXTERNAL_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_RETIRED_F5_RE = re.compile(r"\bF-5\b", re.IGNORECASE)


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """TestClient fixture configured with dev auth credentials."""
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"{_USERNAME}:{hash_password(_PASSWORD)}")
    reset_revocation_store()
    with TestClient(app) as tc:
        yield tc
    reset_revocation_store()


def test_webmanifest_public_schema_icons_and_shortcuts(client: TestClient) -> None:
    """GET /manifest.webmanifest serves valid W3C manifest JSON and self-hosted icons without auth."""
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/manifest+json")
    assert resp.headers.get("cache-control") == "public, max-age=3600"
    assert "set-cookie" not in resp.headers

    manifest = resp.json()
    assert manifest["name"] == "DutchBay Renewable Energy Platform"
    assert manifest["short_name"] == "DutchBay"
    assert manifest["description"] == (
        "Sovereign open-data screening, measurement QA/QC, and project finance workspace."
    )
    assert manifest["start_url"] == "/screening?source=pwa"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["orientation"] == "any"
    assert manifest["theme_color"] == "#1f3a5f"
    assert manifest["background_color"] == "#f4f5f7"

    icons = manifest["icons"]
    assert len(icons) == 3
    by_src = {icon["src"]: icon for icon in icons}
    assert by_src["/static/icons/icon.svg"]["purpose"] == "any maskable"
    assert by_src["/static/icons/icon-192.png"]["sizes"] == "192x192"
    assert by_src["/static/icons/icon-512.png"]["sizes"] == "512x512"

    # Fetch each self-hosted icon and verify exact SVG / PNG magic bytes & IHDR dimensions.
    svg_resp = client.get("/static/icons/icon.svg")
    assert svg_resp.status_code == 200
    assert "<svg" in svg_resp.text and "#1f3a5f" in svg_resp.text
    assert not _EXTERNAL_URL_RE.search(
        svg_resp.text.replace("http://www.w3.org/2000/svg", "")
    )

    for expected_dim in (192, 512):
        png_resp = client.get(f"/static/icons/icon-{expected_dim}.png")
        assert png_resp.status_code == 200
        raw = png_resp.content
        assert raw.startswith(_PNG_MAGIC)
        assert raw[12:16] == b"IHDR"
        width, height = struct.unpack(">II", raw[16:24])
        assert (width, height) == (expected_dim, expected_dim)

    shortcuts = manifest["shortcuts"]
    assert [(s["name"], s["url"]) for s in shortcuts] == [
        ("Site Screening", "/screening"),
        ("Finance Wizard", "/"),
    ]


def test_service_worker_headers_static_only_allowlist_and_data01_bypass(
    client: TestClient,
) -> None:
    """GET /sw.js serves root-scoped static-only Service Worker that never caches /v1/* or auth pages."""
    resp = client.get("/sw.js")
    assert resp.status_code == 200
    assert "application/javascript" in resp.headers["content-type"]
    assert resp.headers.get("service-worker-allowed") == "/"
    assert resp.headers.get("cache-control") == "no-cache, no-store, must-revalidate"
    assert "set-cookie" not in resp.headers

    sw = resp.text
    assert not _EXTERNAL_URL_RE.search(sw)
    assert not _RETIRED_F5_RE.search(sw)

    # 1. Explicit static-only precache & runtime allowlist
    assert 'const OFFLINE_URL = "/offline";' in sw
    assert 'pathname === OFFLINE_URL || pathname.startsWith("/static/")' in sw
    for asset in (
        "/static/app.css",
        "/static/vendor/htmx.min.js",
        "/static/icons/icon.svg",
        "/static/icons/icon-192.png",
        "/static/icons/icon-512.png",
    ):
        assert asset in sw

    # 2. Explicit DATA-01 & auth bypass guards (never cache non-GET, API, auth, Set-Cookie, no-store)
    assert 'request.method !== "GET"' in sw
    assert 'request.headers.has("Authorization")' in sw
    assert 'cacheControl.includes("no-store")' in sw
    assert 'response.headers.has("Set-Cookie")' in sw
    for bypassed in (
        '"/v1/"',
        '"/login"',
        '"/logout"',
        '"/run"',
        '"/cases"',
        '"/screening/badges"',
        '"/screening/qc"',
    ):
        assert bypassed in sw

    # 3. Navigation handler is network-first -> /offline fallback only (never cache.put on navigate)
    nav_section = sw.split('if (request.mode === "navigate")', 1)[1].split(
        "// Static shell assets", 1
    )[0]
    assert "fetch(request)" in nav_section
    assert "caches.match(OFFLINE_URL)" in nav_section
    assert "cache.put" not in nav_section

    # 4. Activate event purges stale cache versions
    assert 'self.addEventListener("activate"' in sw
    assert "caches.delete(staleKey)" in sw


def test_offline_fallback_page_is_public_self_contained_and_zero_pii(
    client: TestClient,
) -> None:
    """GET /offline renders unauthenticated server-calculation notice with zero PII or external CDNs."""
    resp = client.get("/offline")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "set-cookie" not in resp.headers

    html = resp.text
    assert 'data-testid="offline-shell"' in html
    assert "Connection Required" in html
    assert "Zero financial or resource model logic runs on-device" in html
    assert "Retry Connection" in html
    assert not _EXTERNAL_URL_RE.search(html)
    assert not _RETIRED_F5_RE.search(html)
    assert _USERNAME not in html


def test_html_pages_include_ios_android_pwa_meta_tags_and_sw_registration(
    client: TestClient,
) -> None:
    """/login, /wizard, and /screening emit PWA meta tags, manifest/icon links, and SW registration."""
    login_page = client.get("/login")
    assert login_page.status_code == 200

    auth = client.post(
        "/login",
        data={"username": _USERNAME, "password": _PASSWORD},
        follow_redirects=False,
    )
    assert auth.status_code == 303

    wizard_page = client.get("/wizard")
    assert wizard_page.status_code == 200
    screening_page = client.get("/screening")
    assert screening_page.status_code == 200

    for label, html in (
        ("login", login_page.text),
        ("wizard", wizard_page.text),
        ("screening", screening_page.text),
    ):
        assert "viewport-fit=cover" in html, label
        assert '<meta name="theme-color" content="#1f3a5f"' in html, label
        assert '<meta name="apple-mobile-web-app-capable" content="yes"' in html, label
        assert 'content="black-translucent"' in html, label
        assert (
            '<meta name="apple-mobile-web-app-title" content="DutchBay"' in html
        ), label
        assert '<link rel="manifest" href="/manifest.webmanifest"' in html, label
        assert '<link rel="icon" href="/static/icons/icon.svg"' in html, label
        assert (
            '<link rel="apple-touch-icon" href="/static/icons/icon-192.png"' in html
        ), label
        assert "navigator.serviceWorker" in html and 'register("/sw.js"' in html, label
        assert 'class="mobile-bottom-nav"' in html, label
        assert not _EXTERNAL_URL_RE.search(html), label
        assert not _RETIRED_F5_RE.search(html), label

    # Desktop header cross-links between Wizard and Screening
    assert 'href="/screening"' in wizard_page.text
    assert 'href="/wizard"' in screening_page.text


def test_mobile_first_responsive_css_safe_areas_and_touch_targets(
    client: TestClient,
) -> None:
    """app.css enforces safe-area insets, >= 44px mobile touch targets, and 768px breakpoint."""
    css_resp = client.get("/static/app.css")
    assert css_resp.status_code == 200
    css = css_resp.text
    assert "@media (max-width: 768px)" in css
    assert "env(safe-area-inset-top" in css
    assert "env(safe-area-inset-bottom" in css
    assert "min-height: 44px;" in css
    assert ".mobile-bottom-nav" in css
    assert ".screening__hold-banner" in css
    assert not _EXTERNAL_URL_RE.search(css)

    # Confirm template environment keeps autoescape=True and zero `| safe` in new/edited templates
    for rel in (
        "app/web/templates/base.html.j2",
        "app/web/templates/offline.html.j2",
        "app/web/templates/wizard.html.j2",
    ):
        src = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "| safe" not in src and "|safe" not in src
