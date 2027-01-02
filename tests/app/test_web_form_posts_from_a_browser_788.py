"""Form posts from the app's own pages must pass its own cross-site check (#788).

A browser decides the ``Origin`` header of a form post from the referrer policy of the
page. Under ``no-referrer`` it sends ``Origin: null`` even to the page's own site, which
``require_same_origin`` rightly refuses, so nobody could sign in. Test clients do not
apply that rule, so these tests apply it (Fetch standard, "append a request Origin
header") to the policy the pages really send.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

import app.web as web_package  # noqa: E402
from app.api.main import app  # noqa: E402
from app.web.routes import router  # noqa: E402

SITE = "http://127.0.0.1:8080"
TEMPLATES = Path(web_package.__file__).parent / "templates"
#: Policies under which another site gets neither the page's address nor its host name.
PRIVATE_POLICIES = {"no-referrer", "same-origin"}
FORM_POSTS = sorted(
    route.path  # type: ignore[attr-defined]
    for route in router.routes
    if "POST" in (getattr(route, "methods", None) or ())
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_WEB_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", "browser-form-post-test-value")
    monkeypatch.delenv("DUTCHBAY_API_USERS", raising=False)
    return TestClient(app, base_url=SITE, follow_redirects=False)


def _browser_origin(policy: str) -> str:
    """The ``Origin`` a browser sends when a page posts a form to its own site."""
    return "null" if policy == "no-referrer" else SITE


def _refused(reply: object) -> bool:
    return (
        reply.status_code == 403  # type: ignore[attr-defined]
        and "Cross-site request refused" in reply.text  # type: ignore[attr-defined]
    )


def test_every_posting_form_in_the_templates_is_covered() -> None:
    actions: set[str] = set()
    for page in TEMPLATES.iterdir():
        for form in re.findall(r"<form\b[^>]*>", page.read_text(encoding="utf-8")):
            if 'method="post"' in form:
                actions.update(re.findall(r'\baction="([^"]*)"', form))
            actions.update(re.findall(r'\bhx-post="([^"]*)"', form))
    assert actions == set(FORM_POSTS)


@pytest.mark.parametrize("path", FORM_POSTS)
def test_own_form_is_accepted_and_foreign_ones_refused(
    client: TestClient, path: str
) -> None:
    policy = client.get("/login").headers["referrer-policy"]
    own = client.post(path, headers={"Origin": _browser_origin(policy)})
    assert not _refused(own)
    for origin in ("null", "https://example.com", "http://127.0.0.1:9999"):
        assert _refused(client.post(path, headers={"Origin": origin})), origin


def test_pages_tell_other_sites_nothing(client: TestClient) -> None:
    for path in ("/login", "/offline", "/health"):
        assert client.get(path).headers["referrer-policy"] in PRIVATE_POLICIES
    # A page or a link could otherwise set its own policy and bring the fault back.
    for page in TEMPLATES.iterdir():
        text = page.read_text(encoding="utf-8").lower()
        assert not re.search(r'name="referrer"|referrerpolicy|noreferrer', text), page
