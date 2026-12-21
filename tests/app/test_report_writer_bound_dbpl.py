"""No actual project data or model invocation: held same-run binding controls."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from PIL import Image

from analytics.run_identity import F5_NON_RELIANCE_NOTICE
from analytics.run_manifest import config_sha256
from app.reports.assembly_provenance import ASSEMBLY_PROVENANCE_ATTACHMENT, sha256_bytes
from scripts import report_writer_bound_dbpl as binder


def _bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True).encode()


def _inputs(*, register: bool = True) -> dict[str, Any]:
    config = {"project": {"name": "Synthetic binder fixture only"}}
    manifest = {
        "config_sha256": config_sha256(config),
        "engine_version": "synthetic-fixture",
        "git_sha": "fixture-source",
        "generated_at": "2026-01-01T00:00:00Z",
        "manifest_schema_version": "fixture",
        "validation_mode": "strict",
        "seed": 7,
    }
    native = _bytes(
        {
            "status": "success",
            "run_manifest": manifest,
            "scenario_result": {"config": config},
        }
    )
    source = _bytes({"synthetic": True, "git_sha": manifest["git_sha"]})
    figure = BytesIO()
    Image.new("RGB", (80, 40), (30, 120, 160)).save(figure, format="PNG")
    kinds = [(f"V{i}", "volume") for i in range(1, 6)]
    kinds.extend((f"ANN{i}", "annex") for i in range(1, 5))
    if register:
        kinds.append(("REG", "register"))
    parts: dict[str, bytes] = {}
    plans = []
    for part_id, kind in kinds:
        title = f"Synthetic {part_id}"
        part: dict[str, Any] = {
            "schema_id": "dutchbay.rw.held-bound-component.v1",
            "part_id": part_id,
            "title": title,
            "kind": kind,
            "native_summary_sha256": sha256_bytes(native),
            "manifest": manifest,
            "blocks": [
                {
                    "kind": "heading",
                    "text": f"Detail {part_id}",
                    "source": "synthetic:heading",
                },
                {
                    "kind": "paragraph",
                    "text": f"Fixture narrative {part_id}; <literal>.",
                    "source": "synthetic:text",
                },
                {
                    "kind": "table",
                    "caption": f"Fixture values {part_id}",
                    "units": "fixture units",
                    "columns": ["Alpha", "Beta"],
                    "rows": [["3", "4"]],
                    "source": "synthetic:table",
                },
            ],
        }
        if part_id == "V1":
            part["blocks"].append(
                {
                    "kind": "figure",
                    "caption": "Fixture chart",
                    "alt": "Synthetic image",
                    "png_base64": base64.b64encode(figure.getvalue()).decode(),
                    "source": "synthetic:figure",
                }
            )
        raw = _bytes(part)
        parts[part_id] = raw
        plans.append(
            {
                "part_id": part_id,
                "title": title,
                "kind": kind,
                "sha256": sha256_bytes(raw),
            }
        )
    spec = _bytes(
        {
            "schema_id": "dutchbay.rw.held-bound-expectation.v1",
            "title": "Synthetic held DBPL test only",
            "document_id": "synthetic-document",
            "scenario_name": config["project"]["name"],
            "native_summary_sha256": sha256_bytes(native),
            "source_manifest_sha256": sha256_bytes(source),
            "manifest": manifest,
            "assembly_id": "fixture-assembly",
            "assembled_at": "2026-01-01T01:00:00Z",
            "assembler_version": "synthetic-binder",
            "components": plans,
        }
    )
    return {
        "expectation": spec,
        "expectation_sha256": sha256_bytes(spec),
        "native_summary": native,
        "source_manifest": source,
        "components": parts,
    }


def _edit_spec(inputs: dict[str, Any], spec: dict[str, Any]) -> None:
    inputs["expectation"] = _bytes(spec)
    inputs["expectation_sha256"] = sha256_bytes(inputs["expectation"])


def _edit_part(inputs: dict[str, Any], part_id: str, value: dict[str, Any]) -> None:
    data = _bytes(value)
    inputs["components"][part_id] = data
    spec = json.loads(inputs["expectation"])
    for item in spec["components"]:
        if item["part_id"] == part_id:
            item["sha256"] = sha256_bytes(data)
    _edit_spec(inputs, spec)


@pytest.mark.parametrize("register", [True, False])
def test_single_print_binds_all_expected_parts(register: bool) -> None:
    inputs = _inputs(register=register)
    result = binder.bind_held_dbpl(**inputs)
    assert result.receipt["pdf_sha256"] == sha256_bytes(result.pdf)
    assert result.receipt["report_go"] is False
    assert result.receipt["release_authorized"] is False
    assert result.receipt["semantic_parity"] == "not_evaluated"
    with pymupdf.open(stream=result.pdf, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        assert doc.embfile_names() == [ASSEMBLY_PROVENANCE_ATTACHMENT]
        assert len(result.receipt["parts"]) == (10 if register else 9)
        assert result.receipt["parts"][-1]["end_page"] == len(doc)
        text = " ".join(" ".join(page.get_text().split()) for page in doc)
        assert "Fixture narrative V1; <literal>." in text
        assert "Fixture chart" in text
        assert " ".join(F5_NON_RELIANCE_NOTICE.split()) in text
        assert any(page.get_images() for page in doc)
        for part, row in zip(
            inputs["components"], result.receipt["parts"], strict=True
        ):
            assert row["part_id"] == part
            assert f"Fixture narrative {part};" in " ".join(
                doc[row["start_page"] - 1].get_text().split()
            )
        attachment = json.loads(doc.embfile_get(ASSEMBLY_PROVENANCE_ATTACHMENT))
        artifacts = {
            x["name"]: x["sha256"] for x in attachment["input_artifact_digests"]
        }
        assert artifacts["artifact:native-summary"] == sha256_bytes(
            inputs["native_summary"]
        )
        for part_id, raw in inputs["components"].items():
            assert artifacts[f"artifact:part-{part_id}"] == sha256_bytes(raw)


@pytest.mark.parametrize(
    "fault",
    [
        "pin",
        "missing",
        "extra",
        "tampered",
        "mixed",
        "bad_table",
        "bad_png",
        "bad_order",
        "wrong_native",
        "failed_run",
        "duplicate_json",
    ],
)
def test_refuses_invalid_bundle(fault: str) -> None:
    inputs = _inputs()
    if fault == "pin":
        inputs["expectation_sha256"] = "0" * 64
    elif fault == "missing":
        inputs["components"].pop("ANN4")
    elif fault == "extra":
        inputs["components"]["UNKNOWN"] = b"{}"
    elif fault == "tampered":
        inputs["components"]["V1"] += b" "
    elif fault in {"mixed", "bad_table", "bad_png"}:
        part = json.loads(inputs["components"]["V1"])
        if fault == "mixed":
            part["manifest"]["seed"] = 8
        elif fault == "bad_table":
            part["blocks"][2]["rows"] = [["ragged"]]
        else:
            part["blocks"][3]["png_base64"] = "not-an-image"
        _edit_part(inputs, "V1", part)
    elif fault == "bad_order":
        spec = json.loads(inputs["expectation"])
        spec["components"].reverse()
        _edit_spec(inputs, spec)
    elif fault == "wrong_native":
        inputs["native_summary"] += b" "
    elif fault == "failed_run":
        summary = json.loads(inputs["native_summary"])
        summary["status"] = "failure"
        inputs["native_summary"] = _bytes(summary)
        spec = json.loads(inputs["expectation"])
        spec["native_summary_sha256"] = sha256_bytes(inputs["native_summary"])
        _edit_spec(inputs, spec)
    elif fault == "duplicate_json":
        inputs["expectation"] = b'{"x":1,"x":2}'
        inputs["expectation_sha256"] = sha256_bytes(inputs["expectation"])
    with pytest.raises(ValueError):
        binder.bind_held_dbpl(**inputs)


def test_cli_exclusive_output(tmp_path: Path) -> None:
    inputs = _inputs()
    for key in ("expectation", "native_summary", "source_manifest"):
        (tmp_path / f"{key}.json").write_bytes(inputs[key])
    parts = tmp_path / "parts"
    parts.mkdir()
    for name, raw in inputs["components"].items():
        (parts / f"{name}.json").write_bytes(raw)
    output = tmp_path / "held-fixture.pdf"
    command = [
        sys.executable,
        "-m",
        "scripts.report_writer_bound_dbpl",
        "--expectation",
        str(tmp_path / "expectation.json"),
        "--expectation-sha256",
        inputs["expectation_sha256"],
        "--native-summary",
        str(tmp_path / "native_summary.json"),
        "--source-manifest",
        str(tmp_path / "source_manifest.json"),
        "--components-dir",
        str(parts),
        "--output",
        str(output),
    ]
    first = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=90
    )
    assert first.returncode == 0, first.stdout + first.stderr
    before = output.read_bytes()
    assert json.loads(first.stdout)["pdf_sha256"] == sha256_bytes(before)
    repeat = subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=90
    )
    assert repeat.returncode != 0
    assert output.read_bytes() == before


@pytest.mark.parametrize("fault", ["link", "printed_page"])
def test_real_print_index_mutation_refused(fault: str) -> None:
    inputs = _inputs()
    spec, parts, provenance = binder._validate(**inputs)
    html = binder._html(spec, parts)
    css = binder._CSS
    if fault == "link":
        html = html.replace('href="#part-V1"', 'href="#part-V2"', 1)
    else:
        css = css.replace("target-counter(attr(href), page)", "'999'")
    pdf = binder.render_dbpl_pdf(
        html, extra_css=css, assembly_provenance=provenance
    ).pdf
    with pytest.raises(binder.BoundDbplError, match="contents"):
        binder._verify_pdf(pdf, spec, provenance)


def test_multipage_component_range() -> None:
    inputs = _inputs(register=False)
    component = json.loads(inputs["components"]["V2"])
    component["blocks"].extend(
        {
            "kind": "paragraph",
            "text": f"Fixture paragraph {i}. " + "Synthetic narrative only. " * 16,
            "source": "synthetic:long",
        }
        for i in range(28)
    )
    _edit_part(inputs, "V2", component)
    result = binder.bind_held_dbpl(**inputs)
    parts = result.receipt["parts"]
    assert parts[1]["end_page"] > parts[1]["start_page"]
    assert all(
        left["end_page"] + 1 == right["start_page"]
        for left, right in zip(parts[:-1], parts[1:], strict=True)
    )
    with pymupdf.open(stream=result.pdf, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        text = " ".join(
            " ".join(doc[i].get_text().split())
            for i in range(parts[1]["start_page"] - 1, parts[1]["end_page"])
        )
        assert "Fixture paragraph 0." in text
        assert "Fixture paragraph 27." in text


@pytest.mark.parametrize("bad", [b"[]", b'{"value":NaN}', b'{"value":1e999}'])
def test_json_invalid_shapes_and_nonfinite(bad: bytes) -> None:
    inputs = _inputs()
    inputs["expectation"] = bad
    inputs["expectation_sha256"] = sha256_bytes(bad)
    with pytest.raises(binder.BoundDbplError):
        binder.bind_held_dbpl(**inputs)


@pytest.mark.parametrize("bad", ["result", "config"])
def test_missing_native_resolved_config_refused(bad: str) -> None:
    inputs = _inputs()
    native = json.loads(inputs["native_summary"])
    if bad == "result":
        native.pop("scenario_result")
    else:
        native["scenario_result"].pop("config")
    inputs["native_summary"] = _bytes(native)
    spec = json.loads(inputs["expectation"])
    spec["native_summary_sha256"] = sha256_bytes(inputs["native_summary"])
    _edit_spec(inputs, spec)
    with pytest.raises(binder.BoundDbplError, match="native"):
        binder.bind_held_dbpl(**inputs)


def test_cli_in_process_refuses_changes_and_existing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = _inputs(register=False)
    for key in ("expectation", "native_summary", "source_manifest"):
        (tmp_path / f"{key}.json").write_bytes(inputs[key])
    parts = tmp_path / "parts"
    parts.mkdir()
    for name, raw in inputs["components"].items():
        (parts / f"{name}.json").write_bytes(raw)
    output = tmp_path / "held-fixture.pdf"
    argv = [
        "report_writer_bound_dbpl",
        "--expectation",
        str(tmp_path / "expectation.json"),
        "--expectation-sha256",
        inputs["expectation_sha256"],
        "--native-summary",
        str(tmp_path / "native_summary.json"),
        "--source-manifest",
        str(tmp_path / "source_manifest.json"),
        "--components-dir",
        str(parts),
        "--output",
        str(output),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    original = binder.bind_held_dbpl

    def changed(**kwargs: Any) -> binder.BoundDbpl:
        result = original(**kwargs)
        path = parts / "V1.json"
        path.write_bytes(path.read_bytes() + b" ")
        return result

    monkeypatch.setattr(binder, "bind_held_dbpl", changed)
    assert binder.main() == 2 and not output.exists()
    assert "input changed during assembly" in capsys.readouterr().out
    (parts / "V1.json").write_bytes(inputs["components"]["V1"])
    monkeypatch.setattr(binder, "bind_held_dbpl", original)
    junk = parts / "unexpected.txt"
    junk.write_text("fixture")
    assert binder.main() == 2 and not output.exists()
    junk.unlink()
    capsys.readouterr()
    assert binder.main() == 0
    original_bytes = output.read_bytes()
    assert json.loads(capsys.readouterr().out)["pdf_sha256"] == sha256_bytes(
        original_bytes
    )
    assert binder.main() == 2 and output.read_bytes() == original_bytes


def _clean_inputs(
    *,
    exec_summary_end_block_index: int | None = None,
    include_1_1_heading: bool = True,
    page_break_on_1_1: bool = False,
) -> dict[str, Any]:
    inputs = _inputs(register=False)
    v1 = json.loads(inputs["components"]["V1"])
    blocks: list[dict[str, Any]] = [
        {
            "kind": "heading",
            "text": "Executive Summary",
            "source": "internal:exec-heading",
        },
        {
            "kind": "paragraph",
            "text": "Executive summary narrative for institutional lenders.",
            "source": "internal:exec-body",
        },
    ]
    if include_1_1_heading:
        blocks.append(
            {
                "kind": "heading",
                "text": "1.1 Project Overview",
                "source": "internal:sec-1-1",
                "page_break_before": page_break_on_1_1,
            }
        )
    blocks.append(
        {
            "kind": "paragraph",
            "text": (
                "Final recommendation remains on formal hold pending satisfaction "
                "of all conditions precedent prior to financial close."
            ),
            "source": "internal:exec-hold",
        }
    )
    v1["blocks"] = blocks
    _edit_part(inputs, "V1", v1)
    spec = json.loads(inputs["expectation"])
    spec["presentation_profile"] = "institutional_clean"
    spec["checked_reviewed_approved"] = "Independent Review Pending"
    if exec_summary_end_block_index is not None:
        spec["exec_summary_end_block_index"] = exec_summary_end_block_index
    _edit_spec(inputs, spec)
    return inputs


def test_institutional_clean_profile_renders_clean_pdf_and_control_box() -> None:
    inputs = _clean_inputs(include_1_1_heading=True, page_break_on_1_1=False)
    figure = BytesIO()
    Image.new("RGB", (80, 40), (20, 90, 140)).save(figure, format="PNG")
    v1 = json.loads(inputs["components"]["V1"])
    v1["blocks"].insert(
        len(v1["blocks"]) - 1,
        {
            "kind": "figure",
            "caption": "Clean single-panel chart",
            "alt": "Synthetic clean chart",
            "png_base64": base64.b64encode(figure.getvalue()).decode(),
            "source": "internal:fig",
        },
    )
    _edit_part(inputs, "V1", v1)
    result = binder.bind_held_dbpl(**inputs)
    assert result.receipt["presentation_profile"] == "institutional_clean"
    assert result.receipt["report_go"] is False
    assert result.receipt["release_authorized"] is False
    with pymupdf.open(stream=result.pdf, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        assert doc.embfile_names() == [ASSEMBLY_PROVENANCE_ATTACHMENT]
        full_text = " ".join(" ".join(p.get_text().split()) for p in doc)
        assert "HOLD - NO RELIANCE" not in full_text
        assert "Source locator:" not in full_text
        assert "Bound component-byte" not in full_text
        assert "Document Control" in full_text
        assert "Document Name" in full_text
        assert "Checked / Reviewed / Approved" in full_text
        assert "Independent Review Pending" in full_text
        assert "fixture-assembly" in full_text
        assert "conditions precedent" in full_text
        # Page 1 has Title + Contents (clean opening without 13-row table)
        page1 = " ".join(doc[0].get_text().split())
        assert "Contents" in page1
        assert "Pipeline source commit" not in page1
        # Control box forces structural break-after: page before Section 1.1
        v1_start = result.receipt["parts"][0]["start_page"] - 1
        assert "Document Control" in " ".join(doc[v1_start].get_text().split())
        assert "1.1 Project Overview" in " ".join(doc[v1_start + 1].get_text().split())
        # Verify figure caption renders at ~9.0 pt (--dbpl-size-caption)
        caption_sizes = [
            span["size"]
            for page in doc
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", [])
            for span in line.get("spans", [])
            if "Clean single-panel chart" in span["text"]
        ]
        assert caption_sizes and caption_sizes[0] == pytest.approx(9.0, abs=0.2)


def test_institutional_clean_explicit_and_fallback_control_box_placement() -> None:
    explicit = _clean_inputs(exec_summary_end_block_index=1, include_1_1_heading=False)
    spec_e, parts_e, _ = binder._validate(**explicit)
    html_e = binder._html(spec_e, parts_e)
    assert html_e.index("Executive summary narrative") < html_e.index(
        "rw-exec-control-box rw-page-break-after"
    )
    assert html_e.index("rw-exec-control-box") < html_e.index(
        "Final recommendation remains"
    )
    assert 'class="dbpl-institutional"' in html_e
    assert "Source locator:" not in html_e
    assert "dbpl-caveat" not in html_e

    fallback = _clean_inputs(include_1_1_heading=False)
    spec_f, parts_f, _ = binder._validate(**fallback)
    html_f = binder._html(spec_f, parts_f)
    assert html_f.index("Final recommendation remains") < html_f.index(
        "rw-exec-control-box"
    )
    assert "rw-page-break-after" not in html_f


@pytest.mark.parametrize(
    ("target", "leak_text"),
    [
        ("title", "Report v14"),
        ("document_id", "DOC-DBPL-02"),
        ("assembly_id", "ASM-" + "b" * 40),
        ("part_id", "ANN-C"),
        ("scenario", "Scenario #2642"),
        ("approver", "Reviewed PR #2642"),
        ("part_title", "Volume with config.yaml"),
        ("paragraph", "See Source locator: x"),
        ("paragraph", "Uses scripts/run.py"),
        ("paragraph", "Engine v15 output"),
        ("paragraph", "Engine v15.37.9 output"),
        ("paragraph", "Release 15.37.9 note"),
        ("paragraph", "Rule DBPL-01 text"),
        ("paragraph", "Rule DBPL-02 text"),
        ("paragraph", "Annex ANN-C reference"),
        ("paragraph", "Annex ANN-C-SYN reference"),
        ("paragraph", "Rule DATA-01 reference"),
        ("paragraph", "Gate HOLD-79-80 note"),
        ("paragraph", "Hold F-5 note"),
        ("paragraph", "Rule TEST-02 note"),
        ("paragraph", "Flag f5_exit_lifted false"),
        ("paragraph", "Commit " + "a" * 40),
        ("paragraph", "Digest " + "A" * 40),
        ("paragraph", "Workbook model.xlsm"),
        ("paragraph", "Config secrets.env"),
        ("paragraph", "Path /Volumes/Data backup/file"),
        ("paragraph", "Path /Users/analyst/report"),
        ("paragraph", "Parcel Lot 5B turbine"),
        ("heading", "Heading notes.md"),
        ("table_caption", "Table data.csv"),
        ("table_units", "units.json"),
        ("table_col", "col.toml"),
        ("table_cell", "book.xlsx"),
        ("figure_caption", "chart.sh"),
        ("figure_alt", "panel.yml"),
    ],
)
def test_institutional_clean_rejects_internal_leaks(
    target: str, leak_text: str
) -> None:
    inputs = _clean_inputs()
    spec = json.loads(inputs["expectation"])
    v1 = json.loads(inputs["components"]["V1"])
    v2 = json.loads(inputs["components"]["V2"])
    figure = BytesIO()
    Image.new("RGB", (40, 20), (10, 80, 120)).save(figure, format="PNG")
    if target == "title":
        spec["title"] = leak_text
        _edit_spec(inputs, spec)
    elif target == "document_id":
        spec["document_id"] = leak_text
        _edit_spec(inputs, spec)
    elif target == "assembly_id":
        spec["assembly_id"] = leak_text
        _edit_spec(inputs, spec)
    elif target == "part_id":
        ann4 = json.loads(inputs["components"].pop("ANN4"))
        ann4["part_id"] = leak_text
        raw_p = _bytes(ann4)
        inputs["components"][leak_text] = raw_p
        for item in spec["components"]:
            if item["part_id"] == "ANN4":
                item["part_id"] = leak_text
                item["sha256"] = sha256_bytes(raw_p)
        _edit_spec(inputs, spec)
    elif target == "scenario":
        native = json.loads(inputs["native_summary"])
        native["scenario_result"]["config"]["project"]["name"] = leak_text
        native["run_manifest"]["config_sha256"] = config_sha256(
            native["scenario_result"]["config"]
        )
        inputs["native_summary"] = _bytes(native)
        spec["scenario_name"] = leak_text
        spec["native_summary_sha256"] = sha256_bytes(inputs["native_summary"])
        spec["manifest"] = native["run_manifest"]
        for item in spec["components"]:
            part_obj = json.loads(inputs["components"][item["part_id"]])
            part_obj["native_summary_sha256"] = spec["native_summary_sha256"]
            part_obj["manifest"] = native["run_manifest"]
            raw_p = _bytes(part_obj)
            inputs["components"][item["part_id"]] = raw_p
            item["sha256"] = sha256_bytes(raw_p)
        _edit_spec(inputs, spec)
    elif target == "approver":
        spec["checked_reviewed_approved"] = leak_text
        _edit_spec(inputs, spec)
    elif target == "part_title":
        v2["title"] = leak_text
        _edit_part(inputs, "V2", v2)
        spec = json.loads(inputs["expectation"])
        spec["components"][1]["title"] = leak_text
        _edit_spec(inputs, spec)
    elif target == "paragraph":
        v2["blocks"][1]["text"] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "heading":
        v2["blocks"][0]["text"] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "table_caption":
        v2["blocks"][2]["caption"] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "table_units":
        v2["blocks"][2]["units"] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "table_col":
        v2["blocks"][2]["columns"][0] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "table_cell":
        v2["blocks"][2]["rows"][0][0] = leak_text
        _edit_part(inputs, "V2", v2)
    elif target == "figure_caption":
        v1["blocks"].insert(
            0,
            {
                "kind": "figure",
                "caption": leak_text,
                "alt": "Clean alt",
                "png_base64": base64.b64encode(figure.getvalue()).decode(),
                "source": "internal:fig",
            },
        )
        _edit_part(inputs, "V1", v1)
    else:
        v1["blocks"].insert(
            0,
            {
                "kind": "figure",
                "caption": "Clean caption",
                "alt": leak_text,
                "png_base64": base64.b64encode(figure.getvalue()).decode(),
                "source": "internal:fig",
            },
        )
        _edit_part(inputs, "V1", v1)
    with pytest.raises(binder.BoundDbplError, match="institutional_clean forbids"):
        binder._validate(**inputs)


def test_institutional_clean_structure_guards() -> None:
    # ALL-CAPS run-in paragraph prefix forbidden (including leading whitespace)
    caps = _clean_inputs()
    v2 = json.loads(caps["components"]["V2"])
    v2["blocks"][1]["text"] = "  KEY FINDINGS SUMMARY. Details follow."
    _edit_part(caps, "V2", v2)
    with pytest.raises(binder.BoundDbplError, match="ALL-CAPS run-in"):
        binder._validate(**caps)

    # Trailing non-paragraph block after HOLD paragraph refused
    trailing_fig = _clean_inputs()
    v1_tf = json.loads(trailing_fig["components"]["V1"])
    figure = BytesIO()
    Image.new("RGB", (40, 20), (10, 80, 120)).save(figure, format="PNG")
    v1_tf["blocks"].append(
        {
            "kind": "figure",
            "caption": "Trailing chart",
            "alt": "Trailing alt",
            "png_base64": base64.b64encode(figure.getvalue()).decode(),
            "source": "internal:fig",
        }
    )
    _edit_part(trailing_fig, "V1", v1_tf)
    with pytest.raises(binder.BoundDbplError, match="final block of first volume"):
        binder._validate(**trailing_fig)

    # Final V1 paragraph missing HOLD / conditions precedent disclosure
    no_hold = _clean_inputs()
    v1 = json.loads(no_hold["components"]["V1"])
    v1["blocks"][-1]["text"] = "Purely optimistic conclusion with no caveat."
    _edit_part(no_hold, "V1", v1)
    with pytest.raises(binder.BoundDbplError, match="final paragraph of first volume"):
        binder._validate(**no_hold)

    # First volume with no paragraph blocks at all
    no_para = _clean_inputs()
    v1p = json.loads(no_para["components"]["V1"])
    v1p["blocks"] = [
        {"kind": "heading", "text": "Only heading", "source": "internal:h"}
    ]
    _edit_part(no_para, "V1", v1p)
    with pytest.raises(binder.BoundDbplError, match="final disclosure paragraph"):
        binder._validate(**no_para)

    # Out-of-bounds and negative exec_summary_end_block_index
    oob = _clean_inputs(exec_summary_end_block_index=99)
    with pytest.raises(binder.BoundDbplError, match="out of bounds"):
        binder._validate(**oob)
    neg = _clean_inputs(exec_summary_end_block_index=-1)
    with pytest.raises(ValueError, match="non-negative"):
        binder._validate(**neg)
