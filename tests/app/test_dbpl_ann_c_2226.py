"""Default-off A01 annex, actual canonical DBPL print edge, synthetic only."""

from dataclasses import replace

import pytest

from analytics.contracts.ann_c_cost import (
    CostStatus,
    EvidenceKind,
    EvidenceRef,
    validate_ann_c_register,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from app.reports.dbpl_ann_c import ANNEX_HEADING, AnnCDbplInput
from app.reports.lender_report_emit import DbplFurniture, to_dbpl_print_html
from tests.contracts.test_ann_c_cost_2226 import RAW, SHA, approvals, line, register

BODY = "<html><body><h1>Base</h1><h2>Existing section</h2><table><tr><td>42</td></tr></table></body></html>"
FURNITURE = DbplFurniture(
    document_id="fixture-dbpl",
    version="v1",
    issue_date="2030-01-01",
    status="Draft",
    banner="Internal",
    title="Base report",
    caveat=F5_NON_RELIANCE_NOTICE,
    control=(),
    revisions=(),
    table_source="Canonical base fixture",
)


@pytest.fixture
def request_input():
    synthetic = line()
    held = replace(
        synthetic,
        line_id="private-held-identifier",
        component_id="held-component",
        event_id="held-event",
        coverage_ids=("held-coverage",),
        status=CostStatus.HELD,
        amount_native=None,
        native_wbs=None,
        owner_allocations=(),
        evidence=EvidenceRef(EvidenceKind.MISSING, None, None, None),
    )
    reg = register(synthetic, held)
    approved = approvals(synthetic, held)
    digest = validate_ann_c_register(
        reg, source_bytes={SHA: RAW}, approvals=approved
    ).manifest_sha256
    return AnnCDbplInput(reg, {SHA: RAW}, approved, digest)


def test_default_off_is_byte_identical():
    assert to_dbpl_print_html(BODY, FURNITURE) == to_dbpl_print_html(
        BODY, FURNITURE, ann_c_annex=None
    )
    assert ANNEX_HEADING not in to_dbpl_print_html(BODY, FURNITURE)


def test_opt_in_real_print_edge_and_separate_source(request_input):
    result = to_dbpl_print_html(BODY, FURNITURE, ann_c_annex=request_input)
    assert ANNEX_HEADING in result
    assert "SYNTHETIC ONLY" in result
    assert "UNPRICED" in result
    assert "2.5</td>" in result
    assert "USD</td>" in result
    assert "TEST-02 readiness" in result
    assert request_input.expected_manifest_sha256 in result
    assert "Canonical base fixture; section: Existing section" in result
    assert (
        "A01 synthetic register manifest SHA-256 "
        + request_input.expected_manifest_sha256
        + "; section:"
        in result
    )
    assert "Canonical base fixture; section: " + ANNEX_HEADING not in result
    assert "fixture-row" not in result
    assert "fixture-approval" not in result
    assert "private-held-identifier" not in result
    assert RAW.decode() not in result
    assert "F-5, #1110, v15.6.1" in result


@pytest.mark.parametrize("kind", ["manifest", "source", "approval", "type"])
def test_bad_input_refused_at_print_edge(request_input, kind):
    bad = {
        "manifest": replace(request_input, expected_manifest_sha256="0" * 64),
        "source": replace(request_input, source_bytes={SHA: b"tampered"}),
        "approval": replace(request_input, approvals={}),
        "type": True,
    }[kind]
    with pytest.raises(ValueError):
        to_dbpl_print_html(BODY, FURNITURE, ann_c_annex=bad)


def test_untrusted_identifiers_are_not_rendered(request_input):
    old, held = request_input.register.lines
    new = replace(old, line_id="<script>private</script>")
    reg = register(new, held)
    approved = approvals(new, held)
    digest = validate_ann_c_register(
        reg, source_bytes={SHA: RAW}, approvals=approved
    ).manifest_sha256
    html = to_dbpl_print_html(
        BODY, FURNITURE, ann_c_annex=AnnCDbplInput(reg, {SHA: RAW}, approved, digest)
    )
    assert "<script>private</script>" not in html
    assert "&lt;script&gt;private" not in html
