"""Independent TEST-01 structural, determinism, responsiveness & hostile-input suite for V7-INT-SYN (`app.reports.synthetic_five_volume_skeleton`)."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.reports import synthetic_five_volume_skeleton as skel_mod
from app.reports.synthetic_five_volume_skeleton import (
    DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH,
    LABELLED_SYNTHETIC_DRAFT_TIER,
    LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION,
    SYNTHETIC_DRAFT_STAMP_BANNER,
    SYNTHETIC_FIVE_VOLUME_SCHEMA,
    FiveVolumeSkeletonManifest,
    SyntheticFacilityProfile,
    SyntheticFiveVolumeFixture,
    SyntheticVolumeSectionSpec,
    SyntheticVolumeSpec,
    VolumeCompletenessEntry,
    emit_five_volume_skeleton,
    load_synthetic_five_volume_fixture,
)


def _base_section(
    section_id: str = "v1_s01_alpha",
    *,
    status: str = "synthetic_placeholder",
    value: float = 100.0,
    title: str = "Synthetic Screening Section",
) -> SyntheticVolumeSectionSpec:
    return SyntheticVolumeSectionSpec.model_validate(
        {
            "section_id": section_id,
            "title": title,
            "evidence_status": status,
            "required_evidence_tags": ["tag_alpha", "tag_beta"],
            "placeholder_metric_label": "Indicative Metric",
            "placeholder_metric_value": value,
            "placeholder_metric_unit": "mw",
            "summary_note": "Clean-room synthetic screening placeholder note.",
        }
    )


# --------------------------------------------------------------------------- #
# 1. Committed Synthetic Fixture Provenance, Clean-Room Hygiene & 5-Vol Binder
# --------------------------------------------------------------------------- #


def test_committed_five_volume_fixture_completeness_stamps_and_clean_room_hygiene(
    tmp_path: Path,
) -> None:
    raw_bytes = DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    expected_fixture_sha = hashlib.sha256(raw_bytes).hexdigest()

    module_text = (
        DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH.parents[1]
        / "app"
        / "reports"
        / "synthetic_five_volume_skeleton.py"
    ).read_text(encoding="utf-8")

    # Zero site-specific or restricted #84 tokens in YAML fixture, module source, or this test file!
    forbidden_site_and_restricted_tokens = (
        "#84",
        "f-5",
        "617725",
        "kalpitiya",
        "mannar",
        "puttalam",
        "wariyapola",
        "norochcholai",
        "blue whale",
        "blue_whale",
    )
    for tok in forbidden_site_and_restricted_tokens:
        assert tok not in raw_text.lower(), f"Forbidden token {tok!r} in YAML fixture"
        assert tok not in module_text.lower(), f"Forbidden token {tok!r} in module"
    for upstream_tok in ("solargis", "grdc"):
        assert (
            upstream_tok not in raw_text.lower()
        ), f"Forbidden upstream token {upstream_tok!r} in YAML fixture"
    assert "pmd-" not in raw_text.lower()
    assert "pmd-" not in module_text.lower()

    fx = load_synthetic_five_volume_fixture()
    assert fx.schema_id == SYNTHETIC_FIVE_VOLUME_SCHEMA
    assert fx.fixture_sha256 == expected_fixture_sha
    assert fx.data_classification == LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION
    assert fx.synthetic_fixture is True
    assert fx.document_tier == LABELLED_SYNTHETIC_DRAFT_TIER
    assert fx.bankable is False
    assert fx.release_authorized is False
    assert len(fx.volumes) == 5
    assert [v.roman_numeral for v in fx.volumes] == ["I", "II", "III", "IV", "V"]

    out_dir = tmp_path / "binder_out"
    bundle_1 = emit_five_volume_skeleton(output_dir=out_dir)
    bundle_2 = emit_five_volume_skeleton(fx)
    assert bundle_1 == bundle_2

    manifest = bundle_1.manifest
    assert manifest.fixture_sha256 == expected_fixture_sha
    assert manifest.volumes_count == 5
    assert manifest.total_sections_count == 10
    assert manifest.synthetic_placeholders_count == 5
    assert manifest.evidence_gaps_count == 5
    assert manifest.ready_for_lender_release is False
    assert manifest.bankable is False
    assert manifest.release_authorized is False
    assert isinstance(manifest.hold_union, tuple)
    assert manifest.hold_union == HOLD_UNION
    assert manifest.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert "F-5" not in manifest.non_reliance_notice

    # Cover + 5 per-volume headers -> banner appears 6 times in Markdown and 6 times in HTML!
    assert bundle_1.markdown_text.count(SYNTHETIC_DRAFT_STAMP_BANNER) == 6
    assert F5_NON_RELIANCE_NOTICE in bundle_1.markdown_text
    for hold_tok in HOLD_UNION:
        assert hold_tok in bundle_1.markdown_text
        assert hold_tok in bundle_1.html_text
    for numeral in (
        "Volume I:",
        "Volume II:",
        "Volume III:",
        "Volume IV:",
        "Volume V:",
    ):
        assert numeral in bundle_1.markdown_text
        assert numeral in bundle_1.html_text

    # Written files match emitted hashes byte-for-byte & overwrite cleanly on second atomic emit.
    bundle_overwrite = emit_five_volume_skeleton(fx, output_dir=out_dir)
    assert bundle_overwrite == bundle_1
    assert (
        hashlib.sha256((out_dir / "five_volume_skeleton.md").read_bytes()).hexdigest()
        == manifest.markdown_sha256
    )
    assert (
        hashlib.sha256((out_dir / "five_volume_skeleton.html").read_bytes()).hexdigest()
        == manifest.html_sha256
    )
    loaded_manifest = FiveVolumeSkeletonManifest.model_validate_json(
        (out_dir / "five_volume_skeleton.manifest.json").read_text(encoding="utf-8")
    )
    assert loaded_manifest == manifest


# --------------------------------------------------------------------------- #
# 2. Driver Responsiveness & HTML XSS Escaping Oracle
# --------------------------------------------------------------------------- #


def test_section_status_responsiveness_and_html_escaping() -> None:
    fx_base = load_synthetic_five_volume_fixture()
    bundle_base = emit_five_volume_skeleton(fx_base)

    # Flipping Volume I Section 1 from synthetic_placeholder -> evidence_gap shifts counts & hashes!
    vol1 = fx_base.volumes[0]
    sec1_gap = SyntheticVolumeSectionSpec.model_validate(
        {
            **vol1.sections[0].model_dump(),
            "evidence_status": "evidence_gap",
            "title": 'Mandated <script>alert("xss")</script> & Scope',
        }
    )
    vol1_updated = vol1.model_copy(update={"sections": (sec1_gap, vol1.sections[1])})
    fx_modified = fx_base.model_copy(
        update={"volumes": (vol1_updated, *fx_base.volumes[1:])}
    )
    bundle_mod = emit_five_volume_skeleton(fx_modified)

    assert (
        bundle_mod.manifest.evidence_gaps_count
        == bundle_base.manifest.evidence_gaps_count + 1
    )
    assert (
        bundle_mod.manifest.synthetic_placeholders_count
        == bundle_base.manifest.synthetic_placeholders_count - 1
    )
    assert bundle_mod.manifest.manifest_sha256 != bundle_base.manifest.manifest_sha256
    assert bundle_mod.manifest.markdown_sha256 != bundle_base.manifest.markdown_sha256
    assert bundle_mod.manifest.html_sha256 != bundle_base.manifest.html_sha256

    # HTML escapes raw <script> tags cleanly.
    assert "<script>" not in bundle_mod.html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in bundle_mod.html_text


# --------------------------------------------------------------------------- #
# 3. Hostile YAML DoS, Read/Write Symlink Escapes & Pre-Validation Cardinality
# --------------------------------------------------------------------------- #


def test_hostile_yaml_alias_bomb_duplicate_keys_and_file_size_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. YAML anchor / alias bomb rejected before expansion.
    alias_path = tmp_path / "alias.yaml"
    alias_path.write_text(
        "schema: dutchbay.synthetic_five_volume_skeleton.v1\n"
        "a: &bomb [1, 2, 3]\n"
        "b: *bomb\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="YAML anchors are prohibited|YAML aliases"):
        load_synthetic_five_volume_fixture(alias_path)

    # 2. Duplicate YAML key & non-string YAML key rejected.
    dup_path = tmp_path / "dup.yaml"
    dup_path.write_text(
        "schema: dutchbay.synthetic_five_volume_skeleton.v1\n"
        "schema: dutchbay.synthetic_five_volume_skeleton.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_synthetic_five_volume_fixture(dup_path)

    int_key_path = tmp_path / "int_key.yaml"
    int_key_path.write_text("123: bad_key\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping keys must be strings"):
        load_synthetic_five_volume_fixture(int_key_path)

    # 3. Malformed YAML syntax & non-mapping root.
    bad_syntax = tmp_path / "bad_syntax.yaml"
    bad_syntax.write_text("schema: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="malformed YAML"):
        load_synthetic_five_volume_fixture(bad_syntax)

    list_root = tmp_path / "list_root.yaml"
    list_root.write_text("- item1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        load_synthetic_five_volume_fixture(list_root)

    # 4. File size cap (> _MAX_FIXTURE_FILE_BYTES) and read-side symlink escapes rejected.
    monkeypatch.setattr(skel_mod, "_MAX_FIXTURE_FILE_BYTES", 256)
    with pytest.raises(ValueError, match="exceeds maximum"):
        load_synthetic_five_volume_fixture(DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH)
    monkeypatch.undo()

    symlink_fx = tmp_path / "symlink_fixture.yaml"
    symlink_fx.symlink_to(DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH)
    with pytest.raises(ValueError, match="symlink"):
        load_synthetic_five_volume_fixture(symlink_fx)

    symlink_dir = tmp_path / "symlink_dir"
    symlink_dir.symlink_to(DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH.parent)
    with pytest.raises(ValueError, match="symlink"):
        load_synthetic_five_volume_fixture(
            symlink_dir / DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH.name
        )

    with pytest.raises(ValueError, match="cannot read|regular file"):
        load_synthetic_five_volume_fixture(tmp_path / "nonexistent_fixture.yaml")
    with pytest.raises(ValueError, match="regular file"):
        load_synthetic_five_volume_fixture(tmp_path)

    # 5. Unknown/missing top-level keys, non-list volumes, and > _MAX_VOLUMES rejected.
    raw_ok = yaml.safe_load(
        DEFAULT_SYNTHETIC_FIVE_VOLUME_FIXTURE_PATH.read_text(encoding="utf-8")
    )
    extra_top = tmp_path / "extra_top.yaml"
    extra_top.write_text(yaml.safe_dump({**raw_ok, "rogue_key": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected top-level keys"):
        load_synthetic_five_volume_fixture(extra_top)

    missing_top_dict = dict(raw_ok)
    missing_top_dict.pop("volumes")
    missing_top = tmp_path / "missing_top.yaml"
    missing_top.write_text(yaml.safe_dump(missing_top_dict), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required top-level keys"):
        load_synthetic_five_volume_fixture(missing_top)

    bad_vols = tmp_path / "bad_vols.yaml"
    bad_vols.write_text(
        yaml.safe_dump({**raw_ok, "volumes": "not-a-list"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="sequence of mappings"):
        load_synthetic_five_volume_fixture(bad_vols)

    too_many_vols = tmp_path / "too_many_vols.yaml"
    too_many_vols.write_text(
        yaml.safe_dump(
            {
                **raw_ok,
                "volumes": [
                    {
                        **copy.deepcopy(raw_ok["volumes"][0]),
                        "volume_id": f"vol_extra_{i:02d}",
                    }
                    for i in range(skel_mod._MAX_VOLUMES + 1)
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="volumes count"):
        load_synthetic_five_volume_fixture(too_many_vols)


def test_write_side_symlink_escapes_and_non_directory_output_targets_fail_closed(
    tmp_path: Path,
) -> None:
    fx = load_synthetic_five_volume_fixture()

    # 1. Symlinked output_dir rejected without writing into target.
    real_dir = tmp_path / "real_target_dir"
    real_dir.mkdir()
    symlink_out = tmp_path / "symlink_out_dir"
    symlink_out.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        emit_five_volume_skeleton(fx, output_dir=symlink_out)
    assert list(real_dir.iterdir()) == []

    # 2. Nested path under a symlinked parent directory rejected before mkdir.
    nested_under_symlink = symlink_out / "nested_child"
    with pytest.raises(ValueError, match="symlink"):
        emit_five_volume_skeleton(fx, output_dir=nested_under_symlink)
    assert not (real_dir / "nested_child").exists()

    # 3. output_dir pointing to an existing regular file rejected.
    existing_file = tmp_path / "not_a_dir.txt"
    existing_file.write_text("keep intact", encoding="utf-8")
    with pytest.raises(ValueError, match="must be a directory"):
        emit_five_volume_skeleton(fx, output_dir=existing_file)
    assert existing_file.read_text(encoding="utf-8") == "keep intact"

    # 4. Existing symlinked output file inside a real output_dir rejected without clobbering target!
    victim_file = tmp_path / "victim.txt"
    victim_file.write_text("untouched victim content", encoding="utf-8")

    for target_filename in (
        "five_volume_skeleton.manifest.json",
        "five_volume_skeleton.md",
        "five_volume_skeleton.html",
    ):
        clean_dir = tmp_path / f"dir_for_{target_filename}"
        clean_dir.mkdir()
        (clean_dir / target_filename).symlink_to(victim_file)
        with pytest.raises(ValueError, match="symlink"):
            emit_five_volume_skeleton(fx, output_dir=clean_dir)
        assert victim_file.read_text(encoding="utf-8") == "untouched victim content"


def test_pre_validation_cardinality_dos_fires_before_element_validation() -> None:
    """Passing 60 sections with a malformed 56th element rejects on length BEFORE element parsing."""
    valid_sec_dict = _base_section("sec_valid").model_dump()
    sections_60: list[Any] = [
        {**valid_sec_dict, "section_id": f"sec_{idx:03d}"} for idx in range(60)
    ]
    # Plant a completely malformed non-dict 56th element (index 55):
    sections_60[55] = "MALFORMED_56TH_ELEMENT_SHOULD_NEVER_BE_VALIDATED"

    with pytest.raises(
        ValueError, match="Volume section count \\(60\\) exceeds maximum"
    ):
        SyntheticVolumeSpec.model_validate(
            {
                "volume_id": "vol_dos_check",
                "volume_number": 1,
                "roman_numeral": "I",
                "title": "Cardinality Ordering Check",
                "scope_summary": "Length check must fire before element model_validate.",
                "sections": sections_60,
            }
        )

    # Same pre-validation cardinality check on SyntheticFiveVolumeFixture.volumes (> _MAX_VOLUMES)
    # and FiveVolumeSkeletonManifest.volume_ledger (> _MAX_VOLUMES).
    fx = load_synthetic_five_volume_fixture()
    fx_dump = fx.model_dump()
    vols_15: list[Any] = [copy.deepcopy(fx_dump["volumes"][0]) for _ in range(15)]
    vols_15[12] = "MALFORMED_13TH_VOLUME"
    with pytest.raises(ValueError, match="volumes count \\(15\\) exceeds maximum"):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "volumes": vols_15})

    bundle = emit_five_volume_skeleton(fx)
    m_dump = bundle.manifest.model_dump()
    ledger_15: list[Any] = [
        copy.deepcopy(m_dump["volume_ledger"][0]) for _ in range(15)
    ]
    ledger_15[12] = "MALFORMED_13TH_LEDGER_ENTRY"
    with pytest.raises(
        ValueError, match="volume_ledger count \\(15\\) exceeds maximum"
    ):
        FiveVolumeSkeletonManifest.model_validate(
            {**m_dump, "volume_ledger": ledger_15}
        )


# --------------------------------------------------------------------------- #
# 4. Hostile Numeric, Heading Control-Char, Manifest Integrity & Reliance Probes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_num",
    [0.0, -5.0, float("nan"), float("inf"), float("-inf"), True, False, "100"],
)
def test_hostile_non_finite_and_bool_numeric_inputs_fail_closed(bad_num: Any) -> None:
    with pytest.raises(ValueError):
        SyntheticFacilityProfile(
            facility_label="Generic Facility",
            nameplate_ac_mw=bad_num,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=20,
        )


@pytest.mark.parametrize(
    "injected_heading",
    [
        "Title\n## Injected Heading",
        "Title\r> Injected Blockquote",
        "Title\x00NullByte",
        "Title\x1b[31mAnsiEscape",
        "Title\x7fDelControl",
        "Title\x85NextLineC1",
    ],
)
def test_single_line_headings_reject_newlines_and_control_chars(
    injected_heading: str,
) -> None:
    fx = load_synthetic_five_volume_fixture()
    fx_dump = fx.model_dump()
    sec_dump = _base_section().model_dump()

    with pytest.raises(ValueError, match="single-line string"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "binder_title": injected_heading}
        )
    with pytest.raises(ValueError, match="single-line string"):
        SyntheticFacilityProfile(
            facility_label=injected_heading,
            nameplate_ac_mw=100.0,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=20,
        )
    with pytest.raises(ValueError, match="single-line string"):
        SyntheticVolumeSpec(
            volume_id="vol_inj",
            volume_number=1,
            roman_numeral="I",
            title=injected_heading,
            scope_summary="Clean summary",
            sections=(_base_section(),),
        )
    with pytest.raises(ValueError, match="single-line string"):
        SyntheticVolumeSectionSpec.model_validate(
            {**sec_dump, "title": injected_heading}
        )


def test_hostile_contract_bounds_manifest_integrity_and_text_hygiene_fail_closed() -> (
    None
):
    fx = load_synthetic_five_volume_fixture()
    fx_dump = fx.model_dump()

    # 1. Schema mismatch, contradictory synthetic_fixture, bankable=True, release_authorized=True, bad SHA.
    with pytest.raises(ValueError, match="schema must equal"):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "schema_id": "other.v1"})
    with pytest.raises(ValueError, match="synthetic_fixture must be True"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "synthetic_fixture": False}
        )
    with pytest.raises(ValueError, match="synthetic_fixture must be True"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "data_classification": "UNCLASSIFIED"}
        )
    with pytest.raises(ValueError):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "bankable": True})
    with pytest.raises(ValueError):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "release_authorized": True}
        )
    with pytest.raises(ValueError, match="strict boolean"):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "bankable": 0})
    with pytest.raises(ValueError, match="64 lowercase"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "fixture_sha256": "INVALID"}
        )

    # 2. Wrong volume count, out-of-order volume numbers, duplicate volume_id, duplicate cross-volume section_id.
    with pytest.raises(ValueError, match="requires exactly 5 volumes"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "volumes": fx_dump["volumes"][:4]}
        )
    swapped_vols = list(fx_dump["volumes"])
    swapped_vols[0], swapped_vols[1] = swapped_vols[1], swapped_vols[0]
    with pytest.raises(ValueError, match="ordered consecutively"):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "volumes": swapped_vols})

    dup_vid_vols = [dict(v) for v in fx_dump["volumes"]]
    dup_vid_vols[1] = {**dup_vid_vols[1], "volume_id": dup_vid_vols[0]["volume_id"]}
    with pytest.raises(ValueError, match="Duplicate volume_id"):
        SyntheticFiveVolumeFixture.model_validate({**fx_dump, "volumes": dup_vid_vols})

    dup_cross_sec_vols = [dict(v) for v in fx_dump["volumes"]]
    dup_cross_sec_vols[1] = {
        **dup_cross_sec_vols[1],
        "sections": [dict(fx_dump["volumes"][0]["sections"][0])],
    }
    with pytest.raises(ValueError, match="Duplicate section_id"):
        SyntheticFiveVolumeFixture.model_validate(
            {**fx_dump, "volumes": dup_cross_sec_vols}
        )

    # 3. Volume-level guards: roman numeral mismatch, empty sections, duplicate section_id.
    with pytest.raises(ValueError, match="roman_numeral"):
        SyntheticVolumeSpec(
            volume_id="vol_test",
            volume_number=1,
            roman_numeral="II",
            title="Test Volume",
            scope_summary="Test scope",
            sections=(_base_section(),),
        )
    with pytest.raises(ValueError, match="at least one section"):
        SyntheticVolumeSpec(
            volume_id="vol_test",
            volume_number=1,
            roman_numeral="I",
            title="Test Volume",
            scope_summary="Test scope",
            sections=(),
        )
    with pytest.raises(ValueError, match="Duplicate section_id"):
        SyntheticVolumeSpec(
            volume_id="vol_test",
            volume_number=1,
            roman_numeral="I",
            title="Test Volume",
            scope_summary="Test scope",
            sections=(_base_section("sec_dup"), _base_section("sec_dup")),
        )

    # 4. Section-level & integer/string guards.
    with pytest.raises(ValueError, match="must match"):
        _base_section("UPPERCASE-BAD-ID")
    with pytest.raises(ValueError, match="must be a string"):
        SyntheticFacilityProfile(
            facility_label=123,  # type: ignore[arg-type]
            nameplate_ac_mw=100.0,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=20,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        SyntheticFacilityProfile(
            facility_label="   ",
            nameplate_ac_mw=100.0,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=20,
        )
    with pytest.raises(ValueError, match="strict integer"):
        SyntheticFacilityProfile(
            facility_label="Generic",
            nameplate_ac_mw=100.0,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=True,
        )
    with pytest.raises(ValueError, match=">= 1"):
        SyntheticFacilityProfile(
            facility_label="Generic",
            nameplate_ac_mw=100.0,
            interconnection_voltage_kv=220.0,
            collector_voltage_kv=33.0,
            indicative_evaluation_horizon_years=0,
        )
    with pytest.raises(ValueError, match="<= 10"):
        SyntheticVolumeSpec(
            volume_id="vol_hi",
            volume_number=11,
            roman_numeral="XI",
            title="High",
            scope_summary="High",
            sections=(_base_section(),),
        )
    sec_dump = _base_section().model_dump()
    with pytest.raises(ValueError, match="non-empty sequence"):
        SyntheticVolumeSectionSpec.model_validate(
            {**sec_dump, "required_evidence_tags": []}
        )
    with pytest.raises(ValueError, match="Duplicate evidence tag"):
        SyntheticVolumeSectionSpec.model_validate(
            {**sec_dump, "required_evidence_tags": ["dup_tag", "dup_tag"]}
        )
    with pytest.raises(ValueError, match="exceeds maximum"):
        SyntheticVolumeSectionSpec.model_validate(
            {
                **sec_dump,
                "required_evidence_tags": [
                    f"tag_{i:02d}" for i in range(skel_mod._MAX_TAGS_PER_SECTION + 1)
                ],
            }
        )
    with pytest.raises(ValueError, match=">= 0"):
        SyntheticVolumeSectionSpec.model_validate(
            {**sec_dump, "placeholder_metric_value": -1.0}
        )

    # 5. Text hygiene: hold-withdrawal & prohibited non-sovereign upstream tokens.
    for hostile_text in (
        "HOLD lifted and approved for lender grade",
        "Derived from Solargis TMY feed",
        "Calibrated to GRDC runoff gauge",
    ):
        with pytest.raises(ValueError):
            SyntheticFiveVolumeFixture.model_validate(
                {**fx_dump, "description": hostile_text}
            )
        with pytest.raises(ValueError):
            SyntheticVolumeSectionSpec.model_validate(
                {**sec_dump, "summary_note": hostile_text}
            )

    # 6. VolumeCompletenessEntry strict invariants.
    valid_entry = {
        "volume_id": "vol_01_exec",
        "volume_number": 1,
        "roman_numeral": "I",
        "title": "Executive Summary",
        "sections_count": 2,
        "synthetic_placeholders_count": 1,
        "evidence_gaps_count": 1,
    }
    bad_entries: tuple[dict[str, Any], ...] = (
        {"volume_id": "BAD-ID"},
        {"volume_number": 0},
        {"volume_number": 11},
        {"roman_numeral": "II"},
        {"title": "Bad\nTitle"},
        {"sections_count": 0},
        {"synthetic_placeholders_count": -1},
        {"evidence_gaps_count": -1},
        {"synthetic_placeholders_count": 2, "evidence_gaps_count": 2},
    )
    for bad_entry in bad_entries:
        with pytest.raises(ValueError):
            VolumeCompletenessEntry.model_validate({**valid_entry, **bad_entry})

    # 7. FiveVolumeSkeletonManifest coherence, SHA-256 verification, tuple immutability & non-reliance guards.
    bundle = emit_five_volume_skeleton(fx)
    m_dump = bundle.manifest.model_dump()
    assert isinstance(bundle.manifest.hold_union, tuple)

    swapped_ledger = list(m_dump["volume_ledger"])
    swapped_ledger[0], swapped_ledger[1] = swapped_ledger[1], swapped_ledger[0]

    dup_vid_ledger = [dict(e) for e in m_dump["volume_ledger"]]
    dup_vid_ledger[1] = {
        **dup_vid_ledger[1],
        "volume_id": dup_vid_ledger[0]["volume_id"],
    }

    bad_patches: tuple[dict[str, Any], ...] = (
        {"fixture_id": "BAD-ID"},
        {"binder_title": "Bad\nBinder"},
        {"facility_label": "   "},
        {"nameplate_ac_mw": 0.0},
        {"nameplate_ac_mw": -10.0},
        {"nameplate_ac_mw": float("nan")},
        {"nameplate_ac_mw": float("inf")},
        {"nameplate_ac_mw": True},
        {"volumes_count": 4},
        {"volume_ledger": swapped_ledger},
        {"volume_ledger": dup_vid_ledger},
        {"total_sections_count": 99},
        {"synthetic_placeholders_count": 99},
        {"evidence_gaps_count": 99},
        {"stamp_banner": "TAMPERED_STAMP_BANNER"},
        {"manifest_sha256": "0" * 64},  # Forged SHA-256 caught by hmac.compare_digest!
        {"hold_union": ()},
        {"hold_union": "not-a-sequence"},
        {"non_reliance_notice": "custom notice"},
        {"ready_for_lender_release": True},
        {"bankable": True},
        {"release_authorized": True},
    )
    for bad_patch in bad_patches:
        with pytest.raises(ValueError):
            FiveVolumeSkeletonManifest.model_validate({**m_dump, **bad_patch})
