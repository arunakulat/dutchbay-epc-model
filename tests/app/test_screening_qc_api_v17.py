"""Tests for /v1/screening/*, /v1/measurements/qc, and /screening UI (#3056)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from api.request_limits import request_limits
from app.api.auth import (
    create_access_token,
    hash_password,
    reset_revocation_store,
)
from app.api.main import app
from app.api.screening_router import (
    _MAX_MEASUREMENT_CSV_BYTES,
    ScreeningSourcesResponse,
)

_SECRET = "screening-v17-test-signing-secret-0123456789"
_USERNAME = "alice"
_PASSWORD = "correct horse battery staple"
_RETIRED_F5_RE = re.compile(r"\bF-5\b")


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Authenticated TestClient fixture with clean revocation state."""
    monkeypatch.delenv("DUTCHBAY_ENV", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("DUTCHBAY_JWT_AUDIENCE", raising=False)
    monkeypatch.setenv("DUTCHBAY_JWT_SECRET", _SECRET)
    monkeypatch.setenv("DUTCHBAY_API_USERS", f"{_USERNAME}:{hash_password(_PASSWORD)}")
    reset_revocation_store()
    with TestClient(app) as tc:
        yield tc
    reset_revocation_store()


def _auth_header(subject: str = _USERNAME) -> dict[str, str]:
    token = create_access_token(subject, secret=_SECRET)
    return {"Authorization": f"Bearer {token}"}


def test_screening_sources_and_auth_and_revocation(client: TestClient) -> None:
    """All 3 /v1 screening routes enforce bearer auth and jti revocation."""
    assert client.get("/v1/screening/sources").status_code == 401
    assert (
        client.post(
            "/v1/screening/badges",
            json={"latitude": 8.16, "longitude": 79.82, "technology": "wind"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/measurements/qc",
            json={
                "filename": "mast.csv",
                "instrument": "met_mast",
                "csv_text": "timestamp_utc,value\n2026-01-01T00:00:00Z,7.5\n",
            },
        ).status_code
        == 401
    )

    headers = _auth_header()
    resp = client.get("/v1/screening/sources", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 5
    source_ids = {s["source_id"] for s in body["sources"]}
    assert source_ids == {
        "arco_era5_zarr",
        "pvgis_sarah",
        "nsrdb",
        "gwa_250m",
        "hydrosheds_glofas",
    }
    assert body["bankable"] is False
    assert body["release_authorized"] is False
    assert tuple(body["hold_union"]) == HOLD_UNION
    assert body["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert not _RETIRED_F5_RE.search(resp.text)

    # Revoke token via /v1/auth/revoke -> subsequent screening calls return 401.
    rev = client.post("/v1/auth/revoke", headers=headers)
    assert rev.status_code == 200
    assert client.get("/v1/screening/sources", headers=headers).status_code == 401
    assert (
        client.post(
            "/v1/screening/badges",
            headers=headers,
            json={"latitude": 8.16, "longitude": 79.82, "technology": "wind"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/measurements/qc",
            headers=headers,
            json={
                "filename": "mast.csv",
                "instrument": "met_mast",
                "csv_text": "timestamp_utc,value\n2026-01-01T00:00:00Z,7.5\n",
            },
        ).status_code
        == 401
    )


def test_screening_sources_model_rejects_bankable_override() -> None:
    """ScreeningSourcesResponse refuses bankable=True or release_authorized=True."""
    with pytest.raises(ValueError, match="HOLD_UNION"):
        ScreeningSourcesResponse(sources=(), count=0, bankable=True)
    with pytest.raises(ValueError, match="HOLD_UNION"):
        ScreeningSourcesResponse(sources=(), count=0, release_authorized=True)
    with pytest.raises(ValueError, match="hold_union"):
        ScreeningSourcesResponse(sources=(), count=0, hold_union=("other",))
    with pytest.raises(ValueError, match="F5_NON_RELIANCE_NOTICE"):
        ScreeningSourcesResponse(sources=(), count=0, non_reliance_notice="released")


def test_post_screening_badges_south_asia_americas_and_guards(
    client: TestClient,
) -> None:
    """Evaluates known/modelled/missing coverage masks and rejects hostile inputs."""
    headers = _auth_header()

    # Sri Lanka wind
    lk = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={"latitude": 8.16, "longitude": 79.82, "technology": "wind"},
    )
    assert lk.status_code == 200
    lk_body = lk.json()
    assert lk_body["known_count"] == 0
    assert lk_body["modelled_count"] >= 2
    assert lk_body["bankable"] is False
    assert lk_body["release_authorized"] is False
    assert tuple(lk_body["hold_union"]) == HOLD_UNION

    # Nepal mini_hydro
    np_resp = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={"latitude": 27.72, "longitude": 85.32, "technology": "mini_hydro"},
    )
    assert np_resp.status_code == 200
    np_ids = {b["source_id"] for b in np_resp.json()["badges"]}
    assert "hydrosheds_glofas" in np_ids

    # India hybrid with BYO met mast -> known_count == 1
    in_resp = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={
            "latitude": 23.02,
            "longitude": 72.57,
            "technology": "hybrid",
            "known_byo_sources": ["kutch_met_mast_01"],
        },
    )
    assert in_resp.status_code == 200
    assert in_resp.json()["known_count"] == 1

    # Americas solar (lon -100): pvgis_sarah missing, nsrdb modelled
    us_resp = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={"latitude": 35.0, "longitude": -100.0, "technology": "solar"},
    )
    assert us_resp.status_code == 200
    by_id = {b["source_id"]: b["coverage_status"] for b in us_resp.json()["badges"]}
    assert by_id["pvgis_sarah"] == "missing"
    assert by_id["nsrdb"] == "modelled"

    # Prohibited upstream names and invalid coordinates -> 422
    for bad_payload in (
        {
            "latitude": 23.0,
            "longitude": 72.0,
            "technology": "solar",
            "known_byo_sources": ["Solargis_TMY"],
        },
        {
            "latitude": 27.7,
            "longitude": 85.3,
            "technology": "mini_hydro",
            "known_byo_sources": ["GRDC_station"],
        },
        {"latitude": 95.0, "longitude": 79.82, "technology": "wind"},
        {"latitude": 8.0, "longitude": 200.0, "technology": "wind"},
        {"latitude": True, "longitude": 79.82, "technology": "wind"},
    ):
        bad = client.post("/v1/screening/badges", headers=headers, json=bad_payload)
        assert bad.status_code == 422


def test_post_measurements_qc_text_base64_and_guards(client: TestClient) -> None:
    """Runs QA/QC on csv_text and csv_base64 and enforces size/path/payload bounds."""
    headers = _auth_header()
    csv_text = (
        "timestamp_utc,value\n"
        "2026-01-01T00:00:00Z,7.2\n"
        "2026-01-01T01:00:00Z,7.5\n"
        "2026-01-01T02:00:00Z,7.8\n"
    )
    expected_sha = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()

    r_text = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "mannar_mast.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
        },
    )
    assert r_text.status_code == 200
    body = r_text.json()
    assert body["sha256"] == expected_sha
    assert body["completeness_ratio"] == pytest.approx(1.0)
    assert body["qc_status"] == "PASS_SCREENING"
    assert body["bankable"] is False
    assert body["release_authorized"] is False
    assert tuple(body["hold_union"]) == HOLD_UNION

    river_csv = (
        "timestamp_utc,value\n"
        "2026-01-01T00:00:00Z,12.4\n"
        "2026-01-01T01:00:00Z,\n"
        "2026-01-01T02:00:00Z,13.1\n"
    )
    river_b64 = base64.b64encode(river_csv.encode("utf-8")).decode("ascii")
    r_b64 = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "nepal_gauge.csv",
            "instrument": "river_gauge",
            "csv_base64": river_b64,
        },
    )
    assert r_b64.status_code == 200
    b64_body = r_b64.json()
    assert b64_body["sha256"] == hashlib.sha256(river_csv.encode("utf-8")).hexdigest()
    assert b64_body["qc_status"] == "FAIL_QC"
    assert any(f["category"] == "missing_value" for f in b64_body["findings"])

    # Invalid request combinations -> 422
    for invalid in (
        {"filename": "x.csv", "instrument": "met_mast"},
        {
            "filename": "x.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
            "csv_base64": river_b64,
        },
        {
            "filename": "x.csv",
            "instrument": "met_mast",
            "csv_base64": "not-valid-base64!!!",
        },
        {
            "filename": "../secret.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
        },
        {
            "filename": "empty.csv",
            "instrument": "met_mast",
            "csv_text": "",
        },
        {
            "filename": "bad_bool.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
            "expected_interval_seconds": True,
        },
    ):
        resp = client.post("/v1/measurements/qc", headers=headers, json=invalid)
        assert resp.status_code == 422

    # Oversized text -> 413
    oversized_text = "timestamp_utc,value\n" + ("a" * (_MAX_MEASUREMENT_CSV_BYTES + 10))
    resp_big_text = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "big.csv",
            "instrument": "met_mast",
            "csv_text": oversized_text,
        },
    )
    assert resp_big_text.status_code == 413
    file_limit = (
        f"The measurement file is larger than {_MAX_MEASUREMENT_CSV_BYTES} bytes."
    )
    assert resp_big_text.json() == {"detail": file_limit}

    # Oversized base64 -> 413 (the whole request, then the decoded file)
    huge_b64 = "A" * (_MAX_MEASUREMENT_CSV_BYTES * 2 + 4)
    resp_huge_b64 = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "huge_b64.csv",
            "instrument": "met_mast",
            "csv_base64": huge_b64,
        },
    )
    assert resp_huge_b64.status_code == 413
    request_limit = request_limits().max_measurement_request_bytes
    assert resp_huge_b64.json() == {
        "detail": f"The request is larger than {request_limit} bytes."
    }

    big_b64 = base64.b64encode(b"x" * (_MAX_MEASUREMENT_CSV_BYTES + 10)).decode("ascii")
    resp_big_b64 = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "big_b64.csv",
            "instrument": "met_mast",
            "csv_base64": big_b64,
        },
    )
    assert resp_big_b64.status_code == 413
    assert resp_big_b64.json() == {"detail": file_limit}


def _year_of_ten_minute_values() -> str:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = [
        f"{start + timedelta(minutes=10 * i):%Y-%m-%dT%H:%M:%SZ},{5 + i % 7}.{i % 10}"
        for i in range(365 * 24 * 6)
    ]
    return "\n".join(["timestamp_utc,value", *rows]) + "\n"


@pytest.mark.parametrize("sent_as", ["csv_text", "csv_base64"])
def test_a_year_of_ten_minute_values_is_checked(
    client: TestClient, sent_as: str
) -> None:
    text = _year_of_ten_minute_values()
    assert len(text) > request_limits().max_request_bytes
    sent = text if sent_as == "csv_text" else base64.b64encode(text.encode()).decode()
    answer = client.post(
        "/v1/measurements/qc",
        headers=_auth_header(),
        json={"filename": "mast.csv", "instrument": "met_mast", sent_as: sent},
    )
    assert answer.status_code == 200
    assert hashlib.sha256(text.encode()).hexdigest() in answer.text


def test_the_largest_file_fits_in_its_request() -> None:
    limits = request_limits()
    file = b'"\n' + b"a" * (limits.max_measurement_file_bytes - 2)
    as_text = json.dumps({"csv_text": file.decode()})
    as_base64 = json.dumps({"csv_base64": base64.b64encode(file).decode()})
    room = limits.max_measurement_request_bytes
    assert max(len(as_text), len(as_base64)) < room * 3 / 4


def test_screening_web_ui_auth_svg_map_htmx_and_xss_safety(
    client: TestClient,
) -> None:
    """/screening requires auth, renders SVG map + HOLD banner, and swaps HTML cleanly."""
    anon = client.get("/screening", follow_redirects=False)
    assert anon.status_code == 303
    assert anon.headers["location"] == "/login"

    login = client.post(
        "/login",
        data={"username": _USERNAME, "password": _PASSWORD},
        follow_redirects=False,
    )
    assert login.status_code == 303

    page = client.get("/screening")
    assert page.status_code == 200
    html = page.text
    assert 'id="screening-map"' in html
    assert "Sri Lanka (LK)" in html
    assert "Nepal (NP)" in html
    assert "Screening Only" in html
    for token in HOLD_UNION:
        assert token in html
    assert not _RETIRED_F5_RE.search(html)

    # Cross-origin POST blocked with 403
    cross = client.post(
        "/screening/badges",
        data={"latitude": "23.02", "longitude": "72.57", "technology": "hybrid"},
        headers={"Origin": "https://evil.example"},
    )
    assert cross.status_code == 403

    # Valid HTMX badges submit + XSS neutralization
    badges_ok = client.post(
        "/screening/badges",
        data={
            "latitude": "23.02",
            "longitude": "72.57",
            "technology": "hybrid",
            "known_byo_sources": "site_mast_01, <script>alert(1)</script>",
        },
    )
    assert badges_ok.status_code == 200
    assert "Known:</strong> 2" in badges_ok.text
    assert "<script>alert(1)</script>" not in badges_ok.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in badges_ok.text
    assert not _RETIRED_F5_RE.search(badges_ok.text)

    # Bad coordinates / prohibited source -> 422 HTML fragment (never 500)
    badges_bad = client.post(
        "/screening/badges",
        data={"latitude": "95.0", "longitude": "79.82", "technology": "wind"},
    )
    assert badges_bad.status_code == 422
    assert "latitude" in badges_bad.text

    badges_solargis = client.post(
        "/screening/badges",
        data={
            "latitude": "23.0",
            "longitude": "72.0",
            "technology": "solar",
            "known_byo_sources": "solargis",
        },
    )
    assert badges_solargis.status_code == 422

    # Valid HTMX measurement QC submit
    csv_text = (
        "timestamp_utc,value\n"
        "2026-01-01T00:00:00Z,8.1\n"
        "2026-01-01T01:00:00Z,8.3\n"
    )
    qc_ok = client.post(
        "/screening/qc",
        data={
            "filename": "mast.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
        },
    )
    assert qc_ok.status_code == 200
    assert hashlib.sha256(csv_text.encode("utf-8")).hexdigest() in qc_ok.text
    assert "PASS_SCREENING" in qc_ok.text
    assert not _RETIRED_F5_RE.search(qc_ok.text)

    # Bad filename traversal -> 422 error fragment
    qc_bad = client.post(
        "/screening/qc",
        data={
            "filename": "../bad.csv",
            "instrument": "met_mast",
            "csv_text": csv_text,
        },
    )
    assert qc_bad.status_code == 422

    # Invalid instrument -> 422 ValidationError fragment
    qc_bad_inst = client.post(
        "/screening/qc",
        data={
            "filename": "mast.csv",
            "instrument": "invalid_sensor",
            "csv_text": csv_text,
        },
    )
    assert qc_bad_inst.status_code == 422

    # Findings + explicit expected_interval_seconds rendered cleanly
    qc_findings = client.post(
        "/screening/qc",
        data={
            "filename": "mast_gap.csv",
            "instrument": "met_mast",
            "csv_text": (
                "timestamp_utc,value\n"
                "2026-01-01T00:00:00Z,8.1\n"
                "2026-01-01T01:00:00Z,\n"
                "2026-01-01T02:00:00Z,8.3\n"
            ),
            "expected_interval_seconds": "3600",
        },
    )
    assert qc_findings.status_code == 200
    assert "missing_value" in qc_findings.text

    # Non-UTF-8 form body -> 400 error fragment; oversized form body -> 413 error fragment
    bad_utf8 = client.post(
        "/screening/badges",
        content=b"\xff\xfe",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert bad_utf8.status_code == 400

    body = b"filename=huge.csv&instrument=met_mast&csv_text=" + b"x" * (
        request_limits().max_request_bytes + 50
    )
    for content in (body, (body[i : i + 65536] for i in range(0, len(body), 65536))):
        oversized_form = client.post(
            "/screening/qc",
            content=content,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert oversized_form.status_code == 413
        assert oversized_form.headers["content-type"].startswith("text/html")
        assert "detail" not in oversized_form.text
        assert "larger than" in oversized_form.text or "maximum" in oversized_form.text
    assert "status === 400 || status === 413 || status === 422" in html


def test_cycle2_csv_field_limit_overflow_and_byo_cardinality_guards(
    client: TestClient,
) -> None:
    """Cycle 2 regressions: oversized CSV cell, subnormal interval, boundary offsets, and BYO caps return 422 (never 500)."""
    headers = _auth_header()
    oversized_cell_csv = f"timestamp_utc,value\n2026-01-01T00:00:00Z,{'9' * 140000}\n"
    subnormal_interval_csv = (
        "timestamp_utc,value\n"
        "2020-01-01T00:00:00Z,7.2\n"
        "2026-01-01T00:00:00Z,7.5\n"
    )
    min_boundary_offset_csv = "timestamp_utc,value\n0001-01-01T00:00:00+14:00,7.2\n"
    max_boundary_offset_csv = "timestamp_utc,value\n9999-12-31T23:59:59-14:00,7.2\n"

    # 1. API POST /v1/measurements/qc -> 422 (never 500)
    for api_payload in (
        {
            "filename": "wide_cell.csv",
            "instrument": "met_mast",
            "csv_text": oversized_cell_csv,
        },
        {
            "filename": "subnormal.csv",
            "instrument": "met_mast",
            "csv_text": subnormal_interval_csv,
            "expected_interval_seconds": 1e-308,
        },
        {
            "filename": "non_finite.csv",
            "instrument": "met_mast",
            "csv_text": subnormal_interval_csv,
            "expected_interval_seconds": "inf",
        },
        {
            "filename": "min_tz.csv",
            "instrument": "met_mast",
            "csv_text": min_boundary_offset_csv,
        },
        {
            "filename": "max_tz.csv",
            "instrument": "met_mast",
            "csv_text": max_boundary_offset_csv,
        },
    ):
        api_resp = client.post(
            "/v1/measurements/qc",
            headers=headers,
            json=api_payload,
        )
        assert api_resp.status_code == 422
        assert "Traceback" not in api_resp.text

    # 2. API & Web known_byo_sources cardinality and entry-length caps -> 422
    too_many_byo = [f"mast_{idx}" for idx in range(65)]
    resp_many = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={
            "latitude": 8.16,
            "longitude": 79.82,
            "technology": "wind",
            "known_byo_sources": too_many_byo,
        },
    )
    assert resp_many.status_code == 422

    resp_long_entry = client.post(
        "/v1/screening/badges",
        headers=headers,
        json={
            "latitude": 8.16,
            "longitude": 79.82,
            "technology": "wind",
            "known_byo_sources": ["m" * 129],
        },
    )
    assert resp_long_entry.status_code == 422

    # 3. Web POST /screening/qc and /screening/badges -> 422 HTML fragment (never 500)
    login = client.post(
        "/login",
        data={"username": _USERNAME, "password": _PASSWORD},
        follow_redirects=False,
    )
    assert login.status_code == 303

    for web_form in (
        {
            "filename": "wide_cell.csv",
            "instrument": "met_mast",
            "csv_text": oversized_cell_csv,
        },
        {
            "filename": "subnormal.csv",
            "instrument": "met_mast",
            "csv_text": subnormal_interval_csv,
            "expected_interval_seconds": "1e-308",
        },
        {
            "filename": "min_tz.csv",
            "instrument": "met_mast",
            "csv_text": min_boundary_offset_csv,
        },
        {
            "filename": "max_tz.csv",
            "instrument": "met_mast",
            "csv_text": max_boundary_offset_csv,
        },
    ):
        web_resp = client.post("/screening/qc", data=web_form)
        assert web_resp.status_code == 422
        assert "Traceback" not in web_resp.text

    # Valid sub-second interval >= 1e-3 succeeds cleanly
    sub_sec_resp = client.post(
        "/v1/measurements/qc",
        headers=headers,
        json={
            "filename": "fast_mast.csv",
            "instrument": "met_mast",
            "csv_text": (
                "timestamp_utc,value\n"
                "2026-01-01T00:00:00.000Z,7.2\n"
                "2026-01-01T00:00:00.100Z,7.5\n"
            ),
            "expected_interval_seconds": 0.1,
        },
    )
    assert sub_sec_resp.status_code == 200

    # Non-UTF-8 form body on /screening/qc -> 400 error fragment
    bad_qc_utf8 = client.post(
        "/screening/qc",
        content=b"\xff\xfe",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert bad_qc_utf8.status_code == 400

    web_many_byo = client.post(
        "/screening/badges",
        data={
            "latitude": "8.16",
            "longitude": "79.82",
            "technology": "wind",
            "known_byo_sources": ", ".join(too_many_byo),
        },
    )
    assert web_many_byo.status_code == 422
