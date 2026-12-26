"""Tests for the external deployment verifier.

The script is a post-deploy gate, so the property that matters is that its EXIT CODE is right:
a broken deployment must not exit 0. Network access is mocked throughout — these tests never
reach out.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

# #2041: deferred web-publication qualification; no default suite deselection.
pytestmark = pytest.mark.web_publication

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_deployment.py"
_spec = importlib.util.spec_from_file_location("verify_deployment", _SCRIPT)
assert _spec and _spec.loader
verify = importlib.util.module_from_spec(_spec)
sys.modules["verify_deployment"] = verify
_spec.loader.exec_module(verify)


HEALTH = {"status": "ok", "contract_version": "1.2"}
DEFAULT_HEADERS = {
    "strict-transport-security": "max-age=63072000; includeSubDomains",
}


def _healthy_posture(**over: Any) -> dict[str, Any]:
    posture: dict[str, Any] = {
        "production_mode": True,
        "jwt_issuer_configured": True,
        "jwt_audience_configured": True,
        "jwt_secret_meets_prod_floor": True,
        "docs_disabled": True,
        "secure_cookies_enabled": True,
        "hsts_enabled": True,
    }
    posture.update(over)
    return posture


def _readiness(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "ok",
        "contract_version": "1.2",
        "ready": True,
        "checks": {"cdsapi_url": True, "cdsapi_key": True},
        "security_posture": _healthy_posture(),
        "extras_error": None,
        "runtime": {
            "python": "3.12.13",
            "platform": "linux",
            "distribution": "dutchbay-epc-model",
            "version": "15.4.0",
        },
        "extras": {
            "report": {
                "available": True,
                "deep_probed": False,
                "missing": [],
                "broken": [],
                "packages": [
                    {
                        "distribution": "weasyprint",
                        "declared_spec": "<70,>=69",
                        "installed_version": "69.0",
                        "installed": True,
                        "importable": None,
                        "import_error": None,
                        "satisfies_spec": True,
                    }
                ],
            }
        },
    }
    body.update(over)
    return body


@pytest.fixture()
def stub(monkeypatch: pytest.MonkeyPatch):
    """Route _open_json_and_headers() to canned bodies and headers keyed by URL suffix."""

    def install(
        health: Any = HEALTH,
        readiness: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        ready = _readiness() if readiness is None else readiness
        hdrs = dict(DEFAULT_HEADERS) if headers is None else dict(headers)

        def fake_open(url: str, timeout: float) -> tuple[Any, dict[str, str]]:
            if "readiness" in url:
                if isinstance(ready, Exception):
                    raise ready
                return ready, hdrs
            if isinstance(health, Exception):
                raise health
            return health, hdrs

        monkeypatch.setattr(verify, "_open_json_and_headers", fake_open)
        monkeypatch.setattr(verify, "expected_contract_version", lambda: "1.2")

    return install


def _run(*argv: str) -> int:
    return verify.main(["verify_deployment.py", *argv])


# ── Exit codes ───────────────────────────────────────────────────────────────


def test_healthy_deployment_exits_zero(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    stub()
    assert _run("https://example.test") == verify.OK
    assert "All checks passed" in capsys.readouterr().out


def test_missing_config_fails(stub) -> None:
    stub(readiness=_readiness(checks={"cdsapi_url": True, "cdsapi_key": False}))
    assert _run("https://example.test") == verify.FAILED


def test_unreachable_host_exits_two(stub) -> None:
    stub(health=RuntimeError("cannot reach https://example.test/health: refused"))
    assert _run("https://example.test") == verify.UNREACHABLE


def test_non_json_body_exits_two(stub) -> None:
    stub(health=RuntimeError("did not return JSON"))
    assert _run("https://example.test") == verify.UNREACHABLE


def test_contract_version_mismatch_fails(stub) -> None:
    stub(health={"status": "ok", "contract_version": "9.9"})
    assert _run("https://example.test") == verify.FAILED


def test_no_args_is_a_usage_failure() -> None:
    assert _run() == verify.FAILED


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run("--help") == verify.OK
    assert "Verify a DEPLOYED instance" in capsys.readouterr().out


# ── The failures this exists to catch ────────────────────────────────────────


def test_broken_native_dependency_fails_the_gate(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    """WeasyPrint installed but pango/cairo missing — must not pass."""
    body = _readiness()
    report = body["extras"]["report"]
    report.update(available=False, deep_probed=True, broken=["weasyprint"])
    report["packages"][0].update(
        importable=False,
        import_error="OSError: cannot load library 'libpango-1.0.so.0'",
    )
    stub(readiness=body)
    assert _run("https://example.test", "--deep") == verify.FAILED
    out = capsys.readouterr().out
    assert "libpango" in out


def test_missing_package_fails_the_gate(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    body = _readiness()
    body["extras"]["report"].update(available=False, missing=["contextily"])
    stub(readiness=body)
    assert _run("https://example.test") == verify.FAILED
    assert "missing=contextily" in capsys.readouterr().out


def test_pin_violation_fails_the_gate(stub, capsys: pytest.CaptureFixture[str]) -> None:
    body = _readiness()
    report = body["extras"]["report"]
    report.update(available=False, broken=["weasyprint"])
    report["packages"][0].update(satisfies_spec=False, installed_version="71.0")
    stub(readiness=body)
    assert _run("https://example.test") == verify.FAILED
    assert "violates" in capsys.readouterr().out


def test_probe_error_on_the_instance_fails(stub) -> None:
    stub(readiness=_readiness(extras={}, extras_error="RuntimeError: unreadable"))
    assert _run("https://example.test") == verify.FAILED


def test_instance_predating_the_diagnostic_fails_loudly(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    """An old image with no extras block must not silently pass as healthy."""
    body = _readiness()
    del body["extras"]
    stub(readiness=body)
    assert _run("https://example.test") == verify.FAILED
    assert "predates" in capsys.readouterr().out


def test_deep_requested_but_not_performed_fails(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    stub()  # deep_probed is False in the canned body
    assert _run("https://example.test", "--deep") == verify.FAILED
    assert "did not perform" in capsys.readouterr().out


def test_expected_extra_absent_fails(stub, capsys: pytest.CaptureFixture[str]) -> None:
    stub()
    assert _run("https://example.test", "--expect-extra=grid") == verify.FAILED
    assert "not reported by the instance" in capsys.readouterr().out


# ── Output modes ─────────────────────────────────────────────────────────────


def test_json_mode_emits_parseable_output(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    stub()
    assert _run("https://example.test", "--json") == verify.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert any(row["check"] == "liveness" for row in payload["checks"])


def test_json_mode_reports_unreachable_as_json(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    stub(health=RuntimeError("refused"))
    assert _run("https://example.test", "--json") == verify.UNREACHABLE
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_bare_hostname_gets_https(stub, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def spy(url: str, timeout: float) -> Any:
        seen.append(url)
        return HEALTH if "readiness" not in url else _readiness()

    stub()
    monkeypatch.setattr(verify, "fetch", spy)
    _run("example.test")
    assert all(u.startswith("https://") for u in seen)


def test_all_checks_run_even_after_one_fails(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exit code must reflect everything, so a later check is not skipped by an earlier one."""
    stub(readiness=_readiness(checks={"cdsapi_url": False, "cdsapi_key": False}))
    assert _run("https://example.test") == verify.FAILED
    out = capsys.readouterr().out
    assert "cdsapi_url" in out and "cdsapi_key" in out and "extra: report" in out


# ── Security posture & HSTS (#2909) ──────────────────────────────────────────


@pytest.mark.parametrize(
    "posture_key",
    [
        "production_mode",
        "jwt_issuer_configured",
        "jwt_audience_configured",
        "jwt_secret_meets_prod_floor",
        "docs_disabled",
        "secure_cookies_enabled",
        "hsts_enabled",
    ],
)
def test_false_or_non_bool_security_posture_fails_closed(
    stub, capsys: pytest.CaptureFixture[str], posture_key: str
) -> None:
    stub(
        readiness=_readiness(security_posture=_healthy_posture(**{posture_key: False}))
    )
    assert _run("https://example.test") == verify.FAILED
    assert f"posture: {posture_key}" in capsys.readouterr().out

    # Truthy string ("true") must NOT spoof strict bool True.
    stub(
        readiness=_readiness(security_posture=_healthy_posture(**{posture_key: "true"}))
    )
    assert _run("https://example.test") == verify.FAILED


def test_missing_security_posture_block_fails_closed(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    body = _readiness()
    del body["security_posture"]
    stub(readiness=body)
    assert _run("https://example.test") == verify.FAILED
    assert "security_posture" in capsys.readouterr().out


@pytest.mark.parametrize(
    "bad_headers",
    [
        {},
        {"strict-transport-security": ""},
        {"strict-transport-security": "includeSubDomains"},
        {"strict-transport-security": "max-age=0; includeSubDomains"},
        {"strict-transport-security": "max-age=-10"},
        {"strict-transport-security": "max-age=not-an-int"},
        {"strict-transport-security": "max-age=\u00b2"},
        {"strict-transport-security": "max-age=\u0661\u0662\u0663"},
        {"strict-transport-security": "max-age=100; max-age=200"},
    ],
)
def test_missing_or_invalid_hsts_on_https_fails_closed(
    stub, bad_headers: dict[str, str]
) -> None:
    stub(headers=bad_headers)
    assert _run("https://example.test") == verify.FAILED


def test_cleartext_http_fails_unless_allow_dev_posture_opted_in(
    stub, capsys: pytest.CaptureFixture[str]
) -> None:
    dev_readiness = _readiness(
        security_posture={k: False for k in verify.REQUIRED_SECURITY_POSTURE_KEYS}
    )
    stub(readiness=dev_readiness, headers={})
    assert _run("http://127.0.0.1:8000") == verify.FAILED

    assert _run("http://127.0.0.1:8000", "--allow-dev-posture") == verify.OK
    assert _run("http://127.0.0.1:8000", "allow_dev_posture=true") == verify.OK
    assert _run("http://127.0.0.1:8000", "allow_dev_posture=maybe") == verify.FAILED
    assert (
        _run(
            "http://127.0.0.1:8000",
            "--allow-dev-posture=true",
            "--allow-dev-posture=false",
        )
        == verify.FAILED
    )
    capsys.readouterr()


def test_non_http_schemes_are_refused() -> None:
    assert _run("file:///etc/passwd") == verify.FAILED
    assert _run("ftp://example.test") == verify.FAILED
    with pytest.raises(RuntimeError, match="scheme"):
        verify._open_json_and_headers("file:///etc/passwd", 1.0)
