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
