"""Tests for CAMP-06 separated report assembly provenance vs run identity (#2029)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict

import openpyxl
import pytest
from pydantic import ValidationError

from analytics.run_manifest import config_sha256
from app.api.responses import CaseResult
from app.reports import renderer
from app.reports.assembly_provenance import (
    AssemblyProvenance,
    ProvenanceMismatchError,
    RunIdentity,
    build_assembly_provenance,
    sha256_bytes,
    verify_surface_provenance_alignment,
    workbook_provenance_metadata,
)
from app.reports.renderer import render_report_html, render_report_pdf
from app.reports.report_model import ReportContext, build_report_context


def _scenario() -> Dict[str, Any]:
    return {
        "project": {"name": "Synthetic 50MW Wind + BESS", "capacity_mw": 50.0},
        "fx": {
            "mode": "deterministic",
            "start_lkr_per_usd": 300.0,
            "annual_depr": 0.04,
        },
        "tax": {"corporate_tax_rate": 0.30},
    }


def _case(scenario: Dict[str, Any], *, variant: str = "synthetic_50mw") -> CaseResult:
    sha = config_sha256(scenario)
    return CaseResult(
        scenario_variant=variant,
        status="ok",
        kpis={
            "project_irr": 0.040481,
            "equity_irr": 0.009479,
            "project_npv": -26_989_000.0,
            "min_dscr": 0.82849,
            "discount_rate_used": 0.085,
            "balloon_pct": 0.0,
        },
        run_manifest={
            "run_id": "run-20261130-orig",
            "computed_at": "2026-11-30T10:15:00Z",
            "config_sha256": sha,
            "model_version": "15.37.0",
        },
    )


def _orig_run(
    scenario: Dict[str, Any], *, variant: str = "synthetic_50mw"
) -> RunIdentity:
    return RunIdentity(
        run_id="run-20261130-orig",
        computed_at="2026-11-30T10:15:00Z",
        config_sha256=config_sha256(scenario),
        scenario_variant=variant,
        model_version="15.37.0",
        source_digest=sha256_bytes(b"source-snapshot-v1"),
    )


def test_same_case_replay_preserves_run_identity_and_aligns_surfaces(
    tmp_path: Path,
) -> None:
    """Same-case replay keeps original run metadata immutable, discloses replay time/method, and aligns HTML/PDF/workbook."""
    scenario = _scenario()
    case = _case(scenario)
    orig = _orig_run(scenario)
    summary_bytes = b'{"project_irr": 0.040481}'
    summary_sha = sha256_bytes(summary_bytes)

    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-replay-01",
        assembled_at="2026-12-01T14:22:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": summary_sha},
        annexure_manifests={
            "capital_risk": {
                "run_id": orig.run_id,
                "config_sha256": orig.config_sha256,
                "scenario_variant": orig.scenario_variant,
            }
        },
        artifact_bytes={"summary.json": summary_bytes},
    )

    ctx = build_report_context(
        case,
        generated_at="2026-12-01T14:22:00Z",
        scenario_config=scenario,
        assembly_provenance=prov,
    ).model_copy(
        update={"f5_notice": "F-5 HOLD active — non-reliance screening output."}
    )

    html = render_report_html(ctx)
    wb_meta = workbook_provenance_metadata(prov)

    # Write actual Excel workbook Provenance sheet and reload via openpyxl (no self-tautology).
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Provenance"
    ws.append(["Key", "Value"])
    for key, value in wb_meta.items():
        ws.append([key, value])
    xlsx_path = tmp_path / "provenance.xlsx"
    wb.save(xlsx_path)

    loaded_wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        reloaded_meta = {
            str(row[0]): str(row[1])
            for row in loaded_wb["Provenance"].iter_rows(min_row=2, values_only=True)
            if row[0] is not None
        }
    finally:
        loaded_wb.close()

    assert "run-20261130-orig" in html
    assert "2026-11-30T10:15:00Z" in html
    assert "asm-20261201-replay-01" in html
    assert "2026-12-01T14:22:00Z" in html
    assert "replay (replay)" in html
    assert summary_sha in html
    assert "F-5 HOLD active" in html

    # KPIs remain identical to the original computational run.
    kpi_map = {row.key: row.value for row in ctx.kpi_rows}
    assert kpi_map["project_irr"] == pytest.approx(0.040481)
    assert kpi_map["min_dscr"] == pytest.approx(0.82849)

    verify_surface_provenance_alignment(
        prov, html_text=html, workbook_meta=reloaded_meta
    )

    # Mutating a reloaded workbook cell must fail closed.
    tampered_meta = {**reloaded_meta, "run_id": "run-tampered"}
    with pytest.raises(ProvenanceMismatchError, match="workbook metadata 'run_id'"):
        verify_surface_provenance_alignment(prov, workbook_meta=tampered_meta)

    # Check PDF surface alignment if WeasyPrint + PyMuPDF are available.
    pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    pdf_bytes = render_report_pdf(ctx)
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert doc.embfile_names() == [_ATTACHMENT]
    verify_surface_provenance_alignment(
        prov, html_text=html, pdf_bytes=pdf_bytes, workbook_meta=reloaded_meta
    )


def test_stale_or_mixed_variant_rejected_fail_closed() -> None:
    """Mixing a scenario variant or mutated scenario config with another run's provenance fails closed."""
    scenario = _scenario()
    orig = _orig_run(scenario, variant="synthetic_50mw")
    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-replay-02",
        assembled_at="2026-12-01T14:25:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": sha256_bytes(b"ok")},
    )

    # Wrong variant name
    wrong_variant_case = _case(scenario, variant="other_project_100mw")
    with pytest.raises(ProvenanceMismatchError, match="scenario_variant"):
        build_report_context(
            wrong_variant_case,
            generated_at="2026-12-01T14:25:00Z",
            scenario_config=scenario,
            assembly_provenance=prov,
        )

    # Mutated scenario config (stale/mixed config SHA-256)
    mutated = _scenario()
    mutated["project"]["capacity_mw"] = 75.0
    with pytest.raises(ProvenanceMismatchError, match="scenario_config SHA-256"):
        build_report_context(
            _case(scenario),
            generated_at="2026-12-01T14:25:00Z",
            scenario_config=mutated,
            assembly_provenance=prov,
        )


def test_wrong_assembly_identity_and_missing_evidence_rejected() -> None:
    """Replay reusing run_id, claiming canonical_cli, or missing artifact digests fails closed."""
    scenario = _scenario()
    orig = _orig_run(scenario)
    good_sha = sha256_bytes(b"payload")

    # Replay reusing computational run_id
    with pytest.raises(
        ProvenanceMismatchError, match="distinct from computational run_id"
    ):
        build_assembly_provenance(
            original_run=orig,
            assembly_id=orig.run_id,
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
        )

    # Replay masquerading as canonical_cli
    with pytest.raises(ProvenanceMismatchError, match="canonical_cli"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-method",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="canonical_cli",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
        )

    # Missing input artifact digests
    with pytest.raises(
        ProvenanceMismatchError, match="at least one verified input artifact"
    ):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-no-digests",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={},
        )

    # Mismatched annexure run_id
    with pytest.raises(ProvenanceMismatchError, match="annexure 'mc' run_id"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-annex",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            annexure_manifests={
                "mc": {
                    "run_id": "run-different",
                    "config_sha256": orig.config_sha256,
                }
            },
        )

    # Corrupted artifact bytes
    with pytest.raises(ProvenanceMismatchError, match="SHA-256 mismatch"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-bad-bytes",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            artifact_bytes={"summary.json": b"tampered"},
        )


def test_replay_flag_agreement_and_strict_manifest_binding_and_immutability() -> None:
    """Enforce is_replay/assembly_method agreement, strict run_manifest keys, and frozen digests."""
    scenario = _scenario()
    orig = _orig_run(scenario)
    good_sha = sha256_bytes(b"payload")

    # assembly_method='replay' with is_replay=False fails closed
    with pytest.raises(ProvenanceMismatchError, match="must agree"):
        build_assembly_provenance(
            original_run=orig,
            assembly_id="asm-20261201-disagree",
            assembled_at="2026-12-01T15:00:00Z",
            assembler_version="dbpl-replay-1.0",
            assembly_method="replay",
            is_replay=False,
            input_artifact_digests={"summary.json": good_sha},
        )

    prov = build_assembly_provenance(
        original_run=orig,
        assembly_id="asm-20261201-valid",
        assembled_at="2026-12-01T15:00:00Z",
        assembler_version="dbpl-replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": good_sha},
    )

    # input_artifact_digests is immutable and JSON-serializable
    with pytest.raises(TypeError):
        prov.input_artifact_digests["tamper"] = good_sha  # type: ignore[index]
    dumped = prov.model_dump(mode="json")
    assert dumped["input_artifact_digests"] == {"summary.json": good_sha}

    from app.reports.assembly_provenance import verify_scenario_and_manifest_binding

    # Empty/keyless run_manifest fails closed
    with pytest.raises(ProvenanceMismatchError, match="non-empty config_sha256"):
        verify_scenario_and_manifest_binding(
            prov, scenario_variant=orig.scenario_variant, run_manifest={}
        )

    # Mismatched engine_version fails closed
    with pytest.raises(ProvenanceMismatchError, match="engine_version"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant=orig.scenario_variant,
            run_manifest={
                "config_sha256": orig.config_sha256,
                "engine_version": "0.0.0-wrong",
            },
        )

    # Mismatched generated_at fails closed
    with pytest.raises(ProvenanceMismatchError, match="generated_at"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant=orig.scenario_variant,
            run_manifest={
                "config_sha256": orig.config_sha256,
                "generated_at": "1999-01-01T00:00:00Z",
            },
        )


def test_direct_model_validation_unbound_manifest_and_html_escaping_f2077() -> None:
    """F-2077-01/02/03: direct model checks, unbound binding refusal, and HTML escaping."""
    from app.reports.assembly_provenance import verify_scenario_and_manifest_binding

    scenario = _scenario()
    cfg_sha = config_sha256(scenario)
    good_sha = "e" * 64
    orig = RunIdentity(
        run_id="run&id<1>",
        computed_at="2026-12-01T10:00:00Z",
        config_sha256=cfg_sha,
        scenario_variant="base",
        model_version="15.37.0",
    )

    # F-2077-01: direct AssemblyProvenance(...) enforces replay & digest invariants.
    with pytest.raises(
        (ProvenanceMismatchError, ValidationError), match="at least one verified"
    ):
        AssemblyProvenance(
            assembly_id="asm-1",
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="canonical_cli",
            is_replay=False,
            input_artifact_digests={},
            original_run=orig,
        )
    with pytest.raises(
        (ProvenanceMismatchError, ValidationError), match="canonical_cli"
    ):
        AssemblyProvenance(
            assembly_id="asm-1",
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="canonical_cli",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            original_run=orig,
        )
    with pytest.raises((ProvenanceMismatchError, ValidationError), match="distinct"):
        AssemblyProvenance(
            assembly_id=orig.run_id,
            assembled_at="2026-12-01T11:00:00Z",
            assembler_version="15.37.0",
            assembly_method="replay",
            is_replay=True,
            input_artifact_digests={"summary.json": good_sha},
            original_run=orig,
        )

    prov = AssemblyProvenance(
        assembly_id='asm"2"',
        assembled_at="2026-12-01T11:00:00Z",
        assembler_version="15.37.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"summary.json": good_sha},
        original_run=orig,
    )

    # F-2077-02: unbound (both run_manifest and scenario_config None) fails closed.
    with pytest.raises(ProvenanceMismatchError, match="at least one of"):
        verify_scenario_and_manifest_binding(prov, scenario_variant="base")

    # F-2077-02: model_version and computed_at mismatches fail closed.
    with pytest.raises(ProvenanceMismatchError, match="model_version"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant="base",
            run_manifest={"config_sha256": cfg_sha, "model_version": "0.0.1"},
        )
    with pytest.raises(ProvenanceMismatchError, match="computed_at"):
        verify_scenario_and_manifest_binding(
            prov,
            scenario_variant="base",
            run_manifest={"config_sha256": cfg_sha, "computed_at": "1999-01-01Z"},
        )

    # F-2077-03: HTML-escaped tokens in rendered HTML still verify cleanly.
    case = CaseResult(
        scenario_variant="base",
        status="success",
        kpis={"project_irr": 0.04, "min_dscr": 0.82},
        run_manifest={
            "config_sha256": cfg_sha,
            "engine_version": "15.37.0",
            "generated_at": "2026-12-01T10:00:00Z",
        },
    )
    ctx = build_report_context(
        case,
        scenario_config=scenario,
        generated_at="2026-12-01T11:00:00Z",
        assembly_provenance=prov,
    )
    html_text = render_report_html(ctx)
    assert "run&amp;id&lt;1&gt;" in html_text
    verify_surface_provenance_alignment(prov, html_text=html_text)


_CONTRACT = "dutchbay.report.assembly-provenance.v1"
_MARKER = "data-dutchbay-provenance-contract"
_DIGEST = "data-dutchbay-provenance-sha256"
_SCRIPT_ID = "dutchbay-assembly-provenance"
_ATTACHMENT = f"{_SCRIPT_ID}.json"


@pytest.fixture
def contract_context() -> ReportContext:
    """Build a report with two deliberately out-of-order artifact names."""
    scenario = _scenario()
    provenance = build_assembly_provenance(
        original_run=_orig_run(scenario),
        assembly_id="asm-contract-test",
        assembled_at="2026-12-01T14:22:00Z",
        assembler_version="replay-1.0",
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={"z.json": "a" * 64, "a.json": "b" * 64},
    )
    return build_report_context(
        _case(scenario),
        generated_at=provenance.assembled_at,
        scenario_config=scenario,
        assembly_provenance=provenance,
    )


@pytest.fixture
def contract_provenance(contract_context: ReportContext) -> AssemblyProvenance:
    assert contract_context.assembly_provenance is not None
    return contract_context.assembly_provenance


@pytest.fixture
def contract_payload(contract_provenance: AssemblyProvenance) -> dict[str, Any]:
    """Independent oracle for the v1 schema used in contract mutations."""
    return {
        "contract": _CONTRACT,
        "run_id": "run-20261130-orig",
        "computed_at": "2026-11-30T10:15:00Z",
        "config_sha256": config_sha256(_scenario()),
        "scenario_variant": "synthetic_50mw",
        "model_version": "15.37.0",
        "source_digest": contract_provenance.original_run.source_digest,
        "assembly_id": "asm-contract-test",
        "assembled_at": "2026-12-01T14:22:00Z",
        "assembler_version": "replay-1.0",
        "assembly_method": "replay",
        "is_replay": True,
        "input_artifact_digests": [
            {"name": "a.json", "sha256": "b" * 64},
            {"name": "z.json", "sha256": "a" * 64},
        ],
    }


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def _payload_script(payload: bytes) -> str:
    return f'<script type="application/json" id="{_SCRIPT_ID}">{payload.decode("ascii")}</script>'


def _replace_html_payload(html_text: str, original: bytes, replacement: bytes) -> str:
    assert html_text.count(_payload_script(original)) == 1
    assert html_text.count(f'{_DIGEST}="{sha256_bytes(original)}"') == 1
    return html_text.replace(
        _payload_script(original), _payload_script(replacement)
    ).replace(
        f'{_DIGEST}="{sha256_bytes(original)}"',
        f'{_DIGEST}="{sha256_bytes(replacement)}"',
    )


def _pdf_with_attachments(html_text: str, *payloads: bytes) -> bytes:
    weasyprint = pytest.importorskip("weasyprint")
    pytest.importorskip("pymupdf")
    pdf: bytes = weasyprint.HTML(string=html_text).write_pdf(
        attachments=[
            weasyprint.Attachment(string=payload, name=_ATTACHMENT)
            for payload in payloads
        ]
    )
    return pdf


def test_surface_contract_requires_evidence(
    contract_provenance: AssemblyProvenance,
) -> None:
    with pytest.raises(ProvenanceMismatchError, match="at least one"):
        verify_surface_provenance_alignment(contract_provenance)


def test_artifact_names_must_be_unique_after_stripping(
    contract_provenance: AssemblyProvenance,
) -> None:
    with pytest.raises(
        ValidationError, match="duplicate artifact name after stripping"
    ) as error:
        AssemblyProvenance.model_validate(
            {
                **contract_provenance.model_dump(),
                "input_artifact_digests": {"a.json": "a" * 64, " a.json": "b" * 64},
            }
        )
    assert isinstance(error.value.errors()[0]["ctx"]["error"], ProvenanceMismatchError)


@pytest.mark.parametrize(
    ("control", "error"),
    [
        ("missing-marker", "exactly one.*marker"),
        ("two-markers", "exactly one.*marker"),
        ("two-payload-scripts", "exactly one.*script"),
        ("script-outside-marker", "inside"),
        ("wrong-contract-version", "contract version"),
        ("digest-mismatch", "SHA-256"),
    ],
)
def test_html_rejects_invalid_contract_structure(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
    control: str,
    error: str,
) -> None:
    payload = _json_bytes(contract_payload)
    contract = render_report_html(contract_context)
    assert _payload_script(payload) in contract
    if control == "missing-marker":
        contract = contract.replace(_MARKER, "data-unused-provenance-contract", 1)
    elif control == "two-markers":
        contract += f'<div {_MARKER}="{_CONTRACT}"></div>'
    elif control == "two-payload-scripts":
        contract += _payload_script(payload)
    elif control == "script-outside-marker":
        contract = contract.replace(_payload_script(payload), "") + _payload_script(
            payload
        )
    elif control == "wrong-contract-version":
        contract = contract.replace(_CONTRACT, _CONTRACT[:-1] + "2", 1)
    else:
        contract = contract.replace(sha256_bytes(payload), "0" * 64, 1)

    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(contract_provenance, html_text=contract)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("{marker}>{unclosed_script}", "exactly one complete provenance script"),
        ("{marker}>{wrong_type_script}</div>", "type application/json"),
        ("{marker} {contract_attribute}>{script}</div>", "duplicate attributes"),
        ("{marker}><template>{script}</template></div>", "inside the marked element"),
        ("{marker}><svg>{script}</svg></div>", "inside the marked element"),
        ("{marker}><math>{script}</math></div>", "inside the marked element"),
        ("{marker}/><div>{script}</div>", "must have closing tags"),
        ("{marker}></div><section>{script}</section>", "inside the marked element"),
        ("<noscript>{marker}>{script}</div></noscript>", "inside the marked element"),
        ("{marker}><noscript>{script}</noscript></div>", "inside the marked element"),
    ],
    ids=[
        "unclosed-script",
        "wrong-script-type",
        "duplicate-marker-attribute",
        "script-in-template",
        "script-in-svg",
        "script-in-math",
        "self-closing-marker",
        "script-after-marker-before-body-end",
        "marker-in-noscript",
        "script-in-noscript",
    ],
)
def test_html_requires_complete_script_within_live_marker(
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
    body: str,
    error: str,
) -> None:
    payload = _json_bytes(contract_payload)
    script = _payload_script(payload)
    contract_attribute = f'{_MARKER}="{_CONTRACT}"'
    marker = f'<div {contract_attribute} {_DIGEST}="{sha256_bytes(payload)}"'
    html = body.format(
        marker=marker,
        contract_attribute=contract_attribute,
        script=script,
        unclosed_script=script.removesuffix("</script>"),
        wrong_type_script=script.replace("application/json", "text/plain", 1),
    )
    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(
            contract_provenance, html_text=f"<html><body>{html}</body></html>"
        )


@pytest.mark.parametrize(
    ("control", "error"),
    [
        ("run-id", "disagrees"),
        ("config-sha256", "disagrees"),
        ("artifact-digest", "disagrees"),
        ("extra-artifact", "disagrees"),
        ("missing-artifact", "disagrees"),
        ("extra-key", "key set"),
        ("duplicate-json-key", "duplicate JSON key"),
        ("non-canonical-json", "canonical"),
    ],
)
def test_html_rejects_payload_mutations_with_matching_digest(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
    control: str,
    error: str,
) -> None:
    unmodified = _json_bytes(contract_payload)
    manifest = contract_payload
    artifacts = manifest["input_artifact_digests"]
    if control == "run-id":
        manifest["run_id"] = "run-tampered"
    elif control == "config-sha256":
        manifest["config_sha256"] = "0" * 64
    elif control == "artifact-digest":
        artifacts[0]["sha256"] = "0" * 64
    elif control == "extra-artifact":
        artifacts.append({"name": "zz.json", "sha256": "0" * 64})
    elif control == "missing-artifact":
        artifacts.pop()
    elif control == "extra-key":
        manifest["unexpected"] = "unexpected"

    payload = _json_bytes(manifest)
    if control == "duplicate-json-key":
        payload = b'{"run_id":"duplicate",' + payload[1:]
    elif control == "non-canonical-json":
        payload = b"{ " + payload[1:]

    html_text = _replace_html_payload(
        render_report_html(contract_context), unmodified, payload
    )
    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(contract_provenance, html_text=html_text)


@pytest.mark.parametrize(
    ("control", "error"),
    [
        ("missing-attachment", "exactly one.*attachment"),
        ("two-attachments", "exactly one.*attachment"),
        ("tampered-attachment", "disagrees"),
    ],
)
def test_pdf_rejects_invalid_attachment(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
    control: str,
    error: str,
) -> None:
    payload = _json_bytes(contract_payload)
    attachments: tuple[bytes, ...]
    if control == "missing-attachment":
        attachments = ()
    elif control == "two-attachments":
        attachments = (payload, payload)
    else:
        attachments = (_json_bytes({**contract_payload, "run_id": "run-tampered"}),)

    pdf = _pdf_with_attachments(render_report_html(contract_context), *attachments)
    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=pdf)


def test_extracted_pdf_text_is_rejected_with_migration_message(
    contract_provenance: AssemblyProvenance, contract_payload: dict[str, Any]
) -> None:
    # Include all the old verifier's tokens, so a token failure cannot mask this check.
    with pytest.raises(ProvenanceMismatchError, match="Extracted.*text.*pdf_bytes"):
        verify_surface_provenance_alignment(
            contract_provenance, pdf_text=_json_bytes(contract_payload).decode("ascii")
        )


@pytest.mark.parametrize(
    "placement",
    ["other-key", "page-annotation"],
)
def test_pdf_rejects_second_file_with_contract_name(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
    placement: str,
) -> None:
    pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    pdf = render_report_pdf(contract_context)
    verify_surface_provenance_alignment(contract_provenance, pdf_bytes=pdf)
    wrong_payload = _json_bytes({**contract_payload, "run_id": "run-tampered"})
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        if placement == "other-key":
            document.embfile_add(
                "other-key", wrong_payload, filename=_ATTACHMENT, ufilename=_ATTACHMENT
            )
        else:
            document[-1].add_file_annot((40, 40), wrong_payload, filename=_ATTACHMENT)
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.fixture
def contract_pdf(
    contract_context: ReportContext, contract_provenance: AssemblyProvenance
) -> bytes:
    """Render a valid PDF as the starting point for low-level fixture edits."""
    pytest.importorskip("weasyprint")
    pytest.importorskip("pymupdf")
    pdf = render_report_pdf(contract_context)
    verify_surface_provenance_alignment(contract_provenance, pdf_bytes=pdf)
    return pdf


def _pdf_name_tree_xref(document: Any) -> int:
    kind, value = document.xref_get_key(document.pdf_catalog(), "Names/EmbeddedFiles")
    assert kind == "xref"
    return int(value.split()[0])


def _pdf_contract_filespec_xref(document: Any, tree: int) -> int:
    kind, names = document.xref_get_key(tree, "Names")
    assert kind == "array"
    (filespec,) = re.findall(r"(\d+)\s+0\s+R", names)
    return int(filespec)


@pytest.mark.parametrize("placement", ["alternate-stream", "catalog-af", "page-af"])
def test_pdf_rejects_conflicting_provenance_attachment_routes(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance, placement: str
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        filespec = _pdf_contract_filespec_xref(document, _pdf_name_tree_xref(document))
        alternate = document.get_new_xref()
        document.update_object(alternate, "<< /Type /EmbeddedFile >>")
        document.update_stream(alternate, b'{"synthetic":"conflicting payload"}')
        if placement == "alternate-stream":
            document.xref_set_key(filespec, "EF/UF", f"{alternate} 0 R")
        else:
            second_spec = document.get_new_xref()
            document.update_object(
                second_spec,
                f"<< /Type /Filespec /F ({_ATTACHMENT}) /UF ({_ATTACHMENT}) "
                f"/EF << /F {alternate} 0 R >> >>",
            )
            owner = (
                document.pdf_catalog()
                if placement == "catalog-af"
                else document[0].xref
            )
            document.xref_set_key(owner, "AF", f"[{second_spec} 0 R]")
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


def test_pdf_accepts_same_association_and_stream_alias_but_dbpl_refuses_other_files(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        filespec = _pdf_contract_filespec_xref(document, _pdf_name_tree_xref(document))
        kind, stream = document.xref_get_key(filespec, "EF/F")
        assert kind == "xref"
        document.xref_set_key(filespec, "EF/UF", stream)
        catalog = document.pdf_catalog()
        document.xref_set_key(catalog, "AF", f"[{filespec} 0 R]")
        canonical = document.tobytes()

        unrelated = document.get_new_xref()
        document.update_object(
            unrelated, f"<< /Type /Filespec /F (other.json) /EF << /F {stream} >> >>"
        )
        document.xref_set_key(catalog, "AF", f"[{filespec} 0 R {unrelated} 0 R]")
        other = document.tobytes()

    verify_surface_provenance_alignment(
        contract_provenance, pdf_bytes=canonical, exclusive_pdf_attachment=True
    )
    verify_surface_provenance_alignment(contract_provenance, pdf_bytes=other)
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(
            contract_provenance, pdf_bytes=other, exclusive_pdf_attachment=True
        )


@pytest.mark.parametrize(
    "asset_kind", ["filespec", "untyped-filespec", "stream", "trailer-stream"]
)
def test_exclusive_pdf_rejects_files_reachable_outside_the_name_tree(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance, asset_kind: str
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        stream = document.get_new_xref()
        document.update_object(stream, "<< /Type /EmbeddedFile >>")
        document.update_stream(stream, b"synthetic additional file")
        if asset_kind == "trailer-stream":
            info = document.get_new_xref()
            document.update_object(info, f"<< /Extra {stream} 0 R >>")
            document.xref_set_key(-1, "Info", f"{info} 0 R")
        elif asset_kind == "stream":
            asset = f"{stream} 0 R"
        elif asset_kind == "untyped-filespec":
            asset = f"<< /F (asset.bin) /EF << /F {stream} 0 R >> >>"
        else:
            spec = document.get_new_xref()
            document.update_object(
                spec, f"<< /Type /Filespec /F (asset.bin) /EF << /F {stream} 0 R >> >>"
            )
            asset = f"{spec} 0 R"
        if asset_kind != "trailer-stream":
            annot = document.get_new_xref()
            document.update_object(
                annot,
                "<< /Type /Annot /Subtype /RichMedia /Rect [10 10 20 20] "
                f"/RichMediaContent << /Assets << /Names [(asset.bin) {asset}] >> >> >>",
            )
            document.xref_set_key(document[0].xref, "Annots", f"[{annot} 0 R]")
        modified = document.tobytes()
    verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(
            contract_provenance, pdf_bytes=modified, exclusive_pdf_attachment=True
        )


@pytest.mark.parametrize(
    "damage",
    ["ef-f-integer", "ef-f-self-reference", "ef-deleted", "missing-page-object"],
)
def test_pdf_wraps_malformed_structure_errors(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance, damage: str
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        filespec = _pdf_contract_filespec_xref(document, _pdf_name_tree_xref(document))
        if damage == "ef-f-integer":
            document.xref_set_key(filespec, "EF", "<< /F 42 >>")
        elif damage == "ef-f-self-reference":
            ref = document.get_new_xref()
            document.update_object(ref, f"{ref} 0 R")
            document.xref_set_key(filespec, "EF", f"<< /F {ref} 0 R >>")
        elif damage == "ef-deleted":
            document.xref_set_key(filespec, "EF", "null")
        else:
            pages = int(
                document.xref_get_key(document.pdf_catalog(), "Pages")[1].split()[0]
            )
            document.xref_set_key(pages, "Kids", f"[{document.xref_length()} 0 R]")
        modified = document.tobytes()
    with pytest.raises(
        ProvenanceMismatchError, match="Cannot read the PDF provenance attachment"
    ):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        ("second-entry-in-kids", "exactly one.*attachment"),
        ("cyclic-kids", "name tree repeats a node"),
        ("unpaired-names", "name tree has an unpaired entry"),
    ],
)
def test_pdf_rejects_invalid_embedded_file_name_tree(
    contract_pdf: bytes,
    contract_provenance: AssemblyProvenance,
    damage: str,
    error: str,
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        tree = _pdf_name_tree_xref(document)
        filespec = _pdf_contract_filespec_xref(document, tree)
        if damage == "second-entry-in-kids":
            second = document.get_new_xref()
            document.update_object(second, document.xref_object(filespec))
            leaf = document.get_new_xref()
            document.update_object(leaf, f"<< /Names [({_ATTACHMENT}) {second} 0 R] >>")
            # Keep the canonical entry at the root so skipping Kids looks valid.
            document.xref_set_key(tree, "Kids", f"[{leaf} 0 R]")
        elif damage == "cyclic-kids":
            document.xref_set_key(tree, "Kids", f"[{tree} 0 R]")
        else:
            document.xref_set_key(
                tree, "Names", f"[({_ATTACHMENT}) {filespec} 0 R (dangling)]"
            )
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.mark.parametrize(
    ("filename", "unicode_filename"),
    [(_ATTACHMENT, "other.json"), ("other.json", _ATTACHMENT)],
    ids=["f-only", "uf-only"],
)
def test_pdf_rejects_alias_matching_one_embedded_filename(
    contract_pdf: bytes,
    contract_provenance: AssemblyProvenance,
    filename: str,
    unicode_filename: str,
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        document.embfile_add(
            "other-key", b"{}", filename=filename, ufilename=unicode_filename
        )
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.mark.parametrize("name_field", ["F", "UF"])
def test_pdf_rejects_canonical_entry_with_mismatched_filename(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance, name_field: str
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        filespec = _pdf_contract_filespec_xref(document, _pdf_name_tree_xref(document))
        document.xref_set_key(filespec, name_field, "(other.json)")
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.mark.parametrize("other_name_field", ["F", "UF"], ids=["uf-only", "f-only"])
def test_pdf_rejects_annotation_matching_one_embedded_filename(
    contract_pdf: bytes, contract_provenance: AssemblyProvenance, other_name_field: str
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    with pymupdf.open(stream=contract_pdf, filetype="pdf") as document:
        page = document[-1]
        annotation = page.add_file_annot((40, 40), b"{}", filename=_ATTACHMENT)
        document.xref_set_key(annotation.xref, f"FS/{other_name_field}", "(other.json)")
        modified = document.tobytes()
    with pytest.raises(ProvenanceMismatchError, match="exactly one.*attachment"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=modified)


@pytest.mark.parametrize("pdf_bytes", ["not PDF bytes", bytearray(b"not PDF bytes")])
def test_pdf_requires_bytes(
    contract_provenance: AssemblyProvenance, pdf_bytes: Any
) -> None:
    with pytest.raises(ProvenanceMismatchError, match="pdf_bytes must be bytes"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=pdf_bytes)


@pytest.mark.parametrize(
    ("control", "error"),
    [
        ("extra-key", "key set"),
        ("missing-key", "key set"),
        ("non-string-key", "string keys"),
        ("changed-digest", "workbook metadata.*artifact"),
    ],
)
def test_workbook_rejects_open_or_mismatched_mapping(
    contract_provenance: AssemblyProvenance, control: str, error: str
) -> None:
    metadata: dict[Any, Any] = dict(workbook_provenance_metadata(contract_provenance))
    if control == "extra-key":
        metadata["irrelevant"] = "ignored?"
    elif control == "missing-key":
        metadata.pop("assembly_method")
    elif control == "non-string-key":
        metadata[5] = "ignored?"
    else:
        metadata["input_artifact_sha256:a.json"] = "0" * 64

    with pytest.raises(ProvenanceMismatchError, match=error):
        verify_surface_provenance_alignment(contract_provenance, workbook_meta=metadata)


def test_workbook_requires_string_values(
    contract_provenance: AssemblyProvenance,
) -> None:
    provenance = contract_provenance.model_copy(
        update={
            "original_run": contract_provenance.original_run.model_copy(
                update={"run_id": "1"}
            )
        }
    )
    metadata = {**workbook_provenance_metadata(provenance), "run_id": 1}
    with pytest.raises(ProvenanceMismatchError, match="workbook metadata 'run_id'"):
        verify_surface_provenance_alignment(provenance, workbook_meta=metadata)


def test_native_html_and_pdf_embed_identical_canonical_payload(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
) -> None:
    pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    expected = _json_bytes(contract_payload)
    rendered_html = render_report_html(contract_context)
    assert _payload_script(expected) in rendered_html
    assert f'{_DIGEST}="{sha256_bytes(expected)}"' in rendered_html
    pdf = render_report_pdf(contract_context)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        assert document.embfile_names() == [_ATTACHMENT]
        assert document.embfile_get(_ATTACHMENT) == expected
    verify_surface_provenance_alignment(
        contract_provenance, html_text=rendered_html, pdf_bytes=pdf
    )


def test_native_html_script_escaping_round_trips_raw_values(
    contract_context: ReportContext, contract_provenance: AssemblyProvenance
) -> None:
    artifact_name = 'résumé & </ScRiPt><script id="spill"> literal \\u003c\tfile'
    provenance = build_assembly_provenance(
        original_run=contract_provenance.original_run.model_copy(
            update={"source_digest": None}
        ),
        assembly_id=contract_provenance.assembly_id,
        assembled_at=contract_provenance.assembled_at,
        assembler_version=contract_provenance.assembler_version,
        assembly_method="replay",
        is_replay=True,
        input_artifact_digests={artifact_name: "a" * 64},
    )
    context = contract_context.model_copy(update={"assembly_provenance": provenance})
    rendered_html = render_report_html(context)
    script_open = f'<script type="application/json" id="{_SCRIPT_ID}">'
    assert rendered_html.count(script_open) == 1
    script = rendered_html.split(script_open, 1)[1].split("</script>", 1)[0]
    parsed = json.loads(script)
    assert parsed["input_artifact_digests"] == [
        {"name": artifact_name, "sha256": "a" * 64}
    ]
    assert parsed["source_digest"] is None
    assert "<" not in script
    assert 'id="spill"' not in rendered_html
    assert f'{_DIGEST}="{sha256_bytes(_json_bytes(parsed))}"' in rendered_html
    verify_surface_provenance_alignment(provenance, html_text=rendered_html)


def _with_outside_prose(html_text: str) -> str:
    return html_text.replace(
        f"<div {_MARKER}=",
        "<p><strong>Computational</strong> run<br>ID run-from-ordinary-prose. "
        f"This paragraph discusses another run.</p><div {_MARKER}=",
        1,
    )


def test_native_multipage_pdf_with_wrapped_label_and_custom_footer(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    provenance = contract_provenance.model_copy(
        update={
            "input_artifact_digests": {
                f"lender-pack/2026-12/long-capital-risk-summary-{index:02d}.json": sha256_bytes(
                    str(index).encode()
                )
                for index in range(55)
            }
        }
    )
    ctx = contract_context.model_copy(update={"assembly_provenance": provenance})
    html_with_prose = _with_outside_prose(render_report_html(ctx)).replace(
        "</head>",
        '<style>@page { @bottom-center { content: "Custom confidentiality footer"; } }</style></head>',
        1,
    )
    assert "run-from-ordinary-prose" in html_with_prose
    monkeypatch.setattr(renderer, "render_report_html", lambda context: html_with_prose)
    pdf = renderer.render_report_pdf(ctx)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page_texts = [page.get_text() for page in document]
    assert sum("Input artifact" in text for text in page_texts) > 1
    assert any("Custom confidentiality footer" in text for text in page_texts)
    assert any(
        "Computational run\nID run-from-ordinary-prose" in text for text in page_texts
    )
    verify_surface_provenance_alignment(
        provenance, html_text=html_with_prose, pdf_bytes=pdf
    )


def test_outside_inline_label_cannot_rescue_wrong_html_payload(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
) -> None:
    base_html = render_report_html(contract_context)
    html_text = _with_outside_prose(base_html)
    verify_surface_provenance_alignment(contract_provenance, html_text=html_text)
    edited = _replace_html_payload(
        html_text,
        _json_bytes(contract_payload),
        _json_bytes({**contract_payload, "run_id": "run-from-ordinary-prose"}),
    )
    with pytest.raises(ProvenanceMismatchError, match="disagrees"):
        verify_surface_provenance_alignment(contract_provenance, html_text=edited)


def test_outside_wrapped_label_cannot_rescue_wrong_pdf_attachment(
    contract_context: ReportContext,
    contract_provenance: AssemblyProvenance,
    contract_payload: dict[str, Any],
) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    html_text = _with_outside_prose(render_report_html(contract_context))
    pdf = _pdf_with_attachments(
        html_text,
        _json_bytes({**contract_payload, "run_id": "run-from-ordinary-prose"}),
    )
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        assert any(
            "Computational run\nID run-from-ordinary-prose" in page.get_text()
            for page in document
        )
    with pytest.raises(ProvenanceMismatchError, match="disagrees"):
        verify_surface_provenance_alignment(contract_provenance, pdf_bytes=pdf)


def test_report_without_provenance_preserves_legacy_render_bytes(
    contract_context: ReportContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pin the clock both renders see. Without HarfBuzz-Subset, WeasyPrint subsets
    # fonts with fontTools, which stamps head.modified with the current time, so
    # two renders straddling a second boundary differ in bytes (A2191-F1).
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    context = contract_context.model_copy(update={"assembly_provenance": None})
    native_html = render_report_html(context)
    env = renderer._environment()
    assert env.loader is not None
    template, _, _ = env.loader.get_source(env, "report.html.j2")
    start = template.index("{%- if ctx.assembly_provenance %}")
    end_tag = "{%- endif %}"
    end = template.index(end_tag, start) + len(end_tag)
    legacy_template = template[:start] + "{%- if false %}" + end_tag + template[end:]
    legacy_html = env.from_string(legacy_template).render(
        ctx=context, visual_anchors=False
    )
    assert native_html.encode() == legacy_html.encode()
    assert _MARKER not in native_html
    assert _SCRIPT_ID not in native_html

    weasyprint = pytest.importorskip("weasyprint")
    pymupdf = pytest.importorskip("pymupdf")
    native_pdf = render_report_pdf(context)
    assert native_pdf == weasyprint.HTML(string=legacy_html).write_pdf()
    with pymupdf.open(stream=native_pdf, filetype="pdf") as document:
        assert document.embfile_names() == []
