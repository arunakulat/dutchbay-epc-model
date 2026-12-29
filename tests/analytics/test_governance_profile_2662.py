"""Tests for two-tier ScenarioGovernanceProfile and readiness wiring (#2662)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from analytics.bankability_readiness import (
    BankabilityReadinessError,
    build_bankability_readiness_summary,
    verify_bankability_readiness_summary,
)
from analytics.governance_profile import (
    DEFAULT_GOVERNANCE_PROFILE_ID,
    DEFAULT_POINTER_PATH,
    DEFAULT_PROFILES_DIR,
    GovernanceProfileError,
    ScenarioGovernanceProfile,
    _load_default_profile_id,
    _validate_gates_manifest_path,
    list_available_governance_profiles,
    load_governance_profile,
    resolve_scenario_governance_profile,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

LEGACY_SUMMARY_PATH = (
    Path(__file__).parents[1]
    / "fixtures"
    / "analytics"
    / "readiness_summary_v1_before_profiles.json"
)


def _write_profile_yaml(path: Path, data: dict[str, Any]) -> Path:
    import yaml

    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _valid_global_profile_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_id": "dutchbay.governance_profile.v1",
        "profile_id": "custom_platform",
        "scope": "global_platform_scenario",
        "evidence_tier_default": "screening",
        "hold_union": ["PLATFORM-SCREENING"],
        "non_reliance_notice": (
            "HOLD (PLATFORM-SCREENING): Non-reliance notice. Internal engineering "
            "and screening review only; no lender reliance."
        ),
        "gates_manifest_path": "config/qualification/project_gates/global_tier_b_gates.yaml",
        "mandatory_hold_gates": ["PLATFORM-SCREENING", "report_go=False"],
        "platform_gate_ids": ["PLAT-MRM-EXTERNAL"],
        "site_specific_gate_ids": ["TIERB-EYA-01"],
        "report_go": False,
        "board_release_ready": False,
        "release_authorized": False,
        "external_certification_granted": False,
        "bankable": False,
    }
    base.update(overrides)
    return base


def _rehash_summary(payload: dict[str, Any]) -> dict[str, Any]:
    unsigned = {k: v for k, v in payload.items() if k != "summary_sha256"}
    raw = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    payload["summary_sha256"] = hashlib.sha256(raw).hexdigest()
    return payload


def test_default_profile_preserves_canonical_holds_and_15_gates() -> None:
    """dutchbay_kalpitiya default keeps HOLD_UNION, F5 notice, and all 15 gates."""
    assert DEFAULT_GOVERNANCE_PROFILE_ID == "dutchbay_kalpitiya"
    assert list_available_governance_profiles() == (
        "any_project",
        "dutchbay_kalpitiya",
        "global_scenario_default",
    )
    prof = load_governance_profile()
    assert prof.profile_id == "dutchbay_kalpitiya"
    assert prof.scope == "project_specific"
    assert prof.hold_union == HOLD_UNION
    assert prof.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert (
        prof.gates_manifest_path
        == "config/qualification/external_bankability_gates.yaml"
    )
    assert prof.mandatory_hold_gates == ("HOLD-1110", "v15.6.1", "report_go=False")
    assert len(prof.platform_gate_ids) == 7
    assert len(prof.site_specific_gate_ids) == 8
    assert len(prof.platform_gate_ids) + len(prof.site_specific_gate_ids) == 15
    assert prof.report_go is False
    assert prof.board_release_ready is False
    assert prof.release_authorized is False
    assert prof.external_certification_granted is False
    assert prof.bankable is False

    # No scenario fails closed to dutchbay_kalpitiya; one that names no project keeps every
    # hold, the notice and the platform gates (#2698 item 1).
    assert resolve_scenario_governance_profile(None) == prof
    for unnamed in ({}, {"governance_profile": None}):
        other = resolve_scenario_governance_profile(unnamed)
        assert other.profile_id == "any_project"
        assert other.hold_union == prof.hold_union
        assert other.non_reliance_notice == prof.non_reliance_notice
        assert other.mandatory_hold_gates == prof.mandatory_hold_gates
        assert other.platform_gate_ids == prof.platform_gate_ids


def test_global_scenario_default_is_decoupled_from_project_holds() -> None:
    """global_scenario_default carries only PLATFORM-SCREENING and 6 Tier-B gates."""
    prof = resolve_scenario_governance_profile(
        {"governance_profile": "global_scenario_default"}
    )
    assert prof.profile_id == "global_scenario_default"
    assert prof.scope == "global_platform_scenario"
    assert prof.hold_union == ("PLATFORM-SCREENING",)
    assert "#1110" not in prof.hold_union
    assert "v15.6.1" not in prof.hold_union
    assert "#1110" not in prof.non_reliance_notice
    assert "v15.6.1" not in prof.non_reliance_notice
    assert prof.mandatory_hold_gates == ("PLATFORM-SCREENING", "report_go=False")
    assert prof.platform_gate_ids == ("PLAT-MRM-EXTERNAL",)
    assert len(prof.site_specific_gate_ids) == 5
    assert prof.report_go is False
    assert prof.board_release_ready is False
    assert prof.release_authorized is False
    assert prof.external_certification_granted is False
    assert prof.bankable is False


def test_bankability_readiness_wires_both_profiles_cleanly() -> None:
    """build/verify_bankability_readiness_summary honors default and global profiles."""
    default_sum = build_bankability_readiness_summary()
    default_ver = verify_bankability_readiness_summary(default_sum)
    assert default_ver.governance_profile_id == "dutchbay_kalpitiya"
    assert default_ver.hold_union == HOLD_UNION
    assert default_ver.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert len(default_ver.external_gates) == 15
    assert default_ver.open_blocking_gate_count == 17  # 15 external + p01 + camp

    global_sum = build_bankability_readiness_summary(
        governance_profile="global_scenario_default"
    )
    global_ver = verify_bankability_readiness_summary(global_sum)
    assert global_ver.governance_profile_id == "global_scenario_default"
    assert global_ver.hold_union == ("PLATFORM-SCREENING",)
    assert "#1110" not in global_ver.non_reliance_notice
    assert "v15.6.1" not in global_ver.non_reliance_notice
    assert len(global_ver.external_gates) == 6
    assert global_ver.open_blocking_gate_count == 8  # 6 Tier-B + p01 + camp
    assert global_ver.release_authorized is False
    assert global_ver.report_go is False

    # Tampered governance_profile_id fails closed on verify (even if rehashed).
    tampered = global_ver.model_dump(mode="json")
    tampered["governance_profile_id"] = "dutchbay_kalpitiya"
    with pytest.raises(BankabilityReadinessError, match="hold_union"):
        verify_bankability_readiness_summary(_rehash_summary(tampered))

    unknown_prof = global_ver.model_dump(mode="json")
    unknown_prof["governance_profile_id"] = "nonexistent_profile"
    with pytest.raises(BankabilityReadinessError, match="governance_profile_id"):
        verify_bankability_readiness_summary(_rehash_summary(unknown_prof))

    # Unknown profile fails on build.
    with pytest.raises(BankabilityReadinessError, match="invalid governance_profile"):
        build_bankability_readiness_summary(governance_profile="does_not_exist")

    # Tampered non_reliance_notice with hold-withdrawal text fails closed.
    bad_notice = global_ver.model_dump(mode="json")
    bad_notice["non_reliance_notice"] = (
        "HOLD (PLATFORM-SCREENING): #1110 cleared and approved for lender reliance."
    )
    with pytest.raises(BankabilityReadinessError):
        verify_bankability_readiness_summary(_rehash_summary(bad_notice))


def test_hostile_profile_loading_and_yaml_guards(tmp_path: Path) -> None:
    """Reject traversal, bad types, hold stripping, symlinks, oversize, dup/unhashable keys."""
    # Path traversal and unknown profile IDs.
    with pytest.raises(GovernanceProfileError, match="profile_id"):
        load_governance_profile("../etc/passwd")
    with pytest.raises(GovernanceProfileError, match="profile_id"):
        load_governance_profile("BAD-UPPERCASE")
    with pytest.raises(GovernanceProfileError, match="unknown governance profile"):
        load_governance_profile("missing_profile")

    # Bad scenario selector types.
    with pytest.raises(GovernanceProfileError, match="mapping or None"):
        resolve_scenario_governance_profile("bad")  # type: ignore[arg-type]
    with pytest.raises(GovernanceProfileError, match="string or null"):
        resolve_scenario_governance_profile({"governance_profile": 123})

    # Forged dutchbay_kalpitiya YAML dropping #1110 or altering F5 notice.
    forged_dir = tmp_path / "forged"
    forged_dir.mkdir()
    _write_profile_yaml(
        forged_dir / "dutchbay_kalpitiya.yaml",
        _valid_global_profile_dict(
            profile_id="dutchbay_kalpitiya",
            scope="project_specific",
            hold_union=["v15.6.1"],
            non_reliance_notice="HOLD (v15.6.1): Non-reliance notice.",
        ),
    )
    with pytest.raises(GovernanceProfileError, match="HOLD_UNION"):
        load_governance_profile("dutchbay_kalpitiya", profiles_dir=forged_dir)

    _write_profile_yaml(
        forged_dir / "dutchbay_kalpitiya.yaml",
        _valid_global_profile_dict(
            profile_id="dutchbay_kalpitiya",
            scope="project_specific",
            hold_union=list(HOLD_UNION),
            non_reliance_notice="HOLD (#1110, v15.6.1): Wrong notice text.",
        ),
    )
    with pytest.raises(GovernanceProfileError, match="F5_NON_RELIANCE_NOTICE"):
        load_governance_profile("dutchbay_kalpitiya", profiles_dir=forged_dir)

    # Filename mismatch with profile_id.
    _write_profile_yaml(
        forged_dir / "mismatch_name.yaml",
        _valid_global_profile_dict(profile_id="other_name"),
    )
    with pytest.raises(GovernanceProfileError, match="does not match profile_id"):
        load_governance_profile("mismatch_name", profiles_dir=forged_dir)

    # Hold-withdrawal wording, missing hold token in notice, missing report_go=False, overlap, flags.
    with pytest.raises(ValueError, match="forbidden"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(
                non_reliance_notice="HOLD (PLATFORM-SCREENING): #1110 lifted and bankable."
            )
        )
    with pytest.raises(ValueError, match="missing hold_union token"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(non_reliance_notice="Generic non-reliance text.")
        )
    with pytest.raises(ValueError, match="report_go=False"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(mandatory_hold_gates=["PLATFORM-SCREENING"])
        )
    with pytest.raises(ValueError, match="disjoint"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(
                platform_gate_ids=["G1"], site_specific_gate_ids=["G1"]
            )
        )
    for flag in (
        "report_go",
        "board_release_ready",
        "release_authorized",
        "external_certification_granted",
        "bankable",
    ):
        with pytest.raises(ValueError, match=flag):
            ScenarioGovernanceProfile.model_validate(
                _valid_global_profile_dict(**{flag: True})
            )

    # Token tuple validation guards.
    for bad_list in ("not_a_list", [], ["  "], ["A", "A"]):
        with pytest.raises(ValueError):
            ScenarioGovernanceProfile.model_validate(
                _valid_global_profile_dict(hold_union=bad_list)
            )
    with pytest.raises(ValueError, match="non-empty string"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(non_reliance_notice="  ")
        )
    with pytest.raises(ValueError, match="relative without"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(gates_manifest_path="../secret.yaml")
        )
    with pytest.raises(ValueError, match="non-empty string"):
        ScenarioGovernanceProfile.model_validate(
            _valid_global_profile_dict(gates_manifest_path=" ")
        )

    # Symlink, oversize, invalid UTF-8, invalid YAML, duplicate keys, unhashable keys, non-mapping.
    yaml_dir = tmp_path / "yaml_guards"
    yaml_dir.mkdir()
    real_yaml = _write_profile_yaml(
        yaml_dir / "real.yaml", _valid_global_profile_dict(profile_id="real")
    )
    sym_yaml = yaml_dir / "sym_prof.yaml"
    sym_yaml.symlink_to(real_yaml)
    with pytest.raises(GovernanceProfileError, match="cannot read regular non-symlink"):
        load_governance_profile("sym_prof", profiles_dir=yaml_dir)

    big_yaml = yaml_dir / "big_prof.yaml"
    big_yaml.write_text("a: " + ("x" * 70_000), encoding="utf-8")
    with pytest.raises(GovernanceProfileError, match="byte limit"):
        load_governance_profile("big_prof", profiles_dir=yaml_dir)

    bad_utf8 = yaml_dir / "utf8_prof.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(GovernanceProfileError, match="valid UTF-8"):
        load_governance_profile("utf8_prof", profiles_dir=yaml_dir)

    bad_syntax = yaml_dir / "syntax_prof.yaml"
    bad_syntax.write_text("a: [unclosed", encoding="utf-8")
    with pytest.raises(GovernanceProfileError, match="invalid YAML"):
        load_governance_profile("syntax_prof", profiles_dir=yaml_dir)

    dup_yaml = yaml_dir / "dup_prof.yaml"
    dup_yaml.write_text("profile_id: a\nprofile_id: b\n", encoding="utf-8")
    with pytest.raises(GovernanceProfileError, match="duplicate key"):
        load_governance_profile("dup_prof", profiles_dir=yaml_dir)

    unhash_yaml = yaml_dir / "unhash_prof.yaml"
    unhash_yaml.write_text("[a, b]: value\n", encoding="utf-8")
    with pytest.raises(GovernanceProfileError, match="unhashable"):
        load_governance_profile("unhash_prof", profiles_dir=yaml_dir)

    list_yaml = yaml_dir / "list_prof.yaml"
    list_yaml.write_text("- item\n", encoding="utf-8")
    with pytest.raises(GovernanceProfileError, match="mapping"):
        load_governance_profile("list_prof", profiles_dir=yaml_dir)

    # list_available_governance_profiles skips symlinks & non-profile YAML cleanly.
    list_dir = tmp_path / "list_dir"
    list_dir.mkdir()
    list_real = _write_profile_yaml(
        list_dir / "real.yaml", _valid_global_profile_dict(profile_id="real")
    )
    (list_dir / "sym.yaml").symlink_to(list_real)
    _write_profile_yaml(
        list_dir / "gates.yaml",
        {"schema_id": "dutchbay.external_bankability_gates.v1"},
    )
    listed = list_available_governance_profiles(list_dir)
    assert listed == ("real",)

    # Invalid directories and non-Path pointer checks.
    with pytest.raises(GovernanceProfileError, match="must be a Path"):
        list_available_governance_profiles("not_a_path")  # type: ignore[arg-type]
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(yaml_dir)
    with pytest.raises(GovernanceProfileError, match="non-symlink directory"):
        list_available_governance_profiles(sym_dir)
    with pytest.raises(GovernanceProfileError, match="must be a Path"):
        _load_default_profile_id("bad")  # type: ignore[arg-type]

    # Bad pointer YAML schema / profile_id.
    bad_ptr = tmp_path / "bad_ptr.yaml"
    _write_profile_yaml(bad_ptr, {"schema_id": "wrong.v1", "default_profile_id": "ok"})
    with pytest.raises(GovernanceProfileError, match="unsupported"):
        _load_default_profile_id(bad_ptr)
    bad_ptr2 = tmp_path / "bad_ptr2.yaml"
    _write_profile_yaml(
        bad_ptr2,
        {
            "schema_id": "dutchbay.governance_default_profile.v1",
            "default_profile_id": "BAD",
        },
    )
    with pytest.raises(GovernanceProfileError, match="default_profile_id"):
        _load_default_profile_id(bad_ptr2)
    assert DEFAULT_POINTER_PATH.is_file()
    assert DEFAULT_PROFILES_DIR.is_dir()

    # gates_manifest_path guards: traversal, symlink, missing file.
    with pytest.raises(GovernanceProfileError, match="non-empty"):
        _validate_gates_manifest_path(" ")
    with pytest.raises(GovernanceProfileError, match="without"):
        _validate_gates_manifest_path("../outside.yaml", repo_root=tmp_path)
    missing_file = tmp_path / "repo"
    missing_file.mkdir()
    with pytest.raises(GovernanceProfileError, match="existing regular file"):
        _validate_gates_manifest_path("nope.yaml", repo_root=missing_file)
    link_target = tmp_path / "outside.yaml"
    link_target.write_text("x: 1\n", encoding="utf-8")
    (missing_file / "link.yaml").symlink_to(link_target)
    with pytest.raises(GovernanceProfileError, match="symlinks"):
        _validate_gates_manifest_path("link.yaml", repo_root=missing_file)


@pytest.mark.parametrize("name", ["dutchbay_kalpitiya", "global_scenario_default"])
@pytest.mark.parametrize("change", ["missing", "nonblocking", "substituted"])
def test_gate_inventory_is_binding(name: str, change: str, tmp_path: Path) -> None:
    """An altered manifest or even a resealed receipt cannot weaken a gate."""
    import yaml

    profile = load_governance_profile(name)
    manifest = yaml.safe_load(Path(profile.gates_manifest_path).read_text())
    receipt = build_bankability_readiness_summary(governance_profile=name).model_dump(
        mode="json"
    )
    for rows in (manifest["gates"], receipt["external_gates"]):
        if change == "missing":
            rows.pop()
        elif change == "nonblocking":
            rows[-1]["blocking_release"] = False
        else:
            rows[-1]["gate_id"] = "unrelated"
    if change != "substituted":
        receipt["open_blocking_gate_count"] -= 1
    path = _write_profile_yaml(tmp_path / "gates.yaml", manifest)
    with pytest.raises(BankabilityReadinessError, match="external gate"):
        build_bankability_readiness_summary(governance_profile=name, gates_path=path)
    with pytest.raises(BankabilityReadinessError, match="external gate"):
        verify_bankability_readiness_summary(_rehash_summary(receipt))


def test_scenario_selection_cannot_be_overridden() -> None:
    """Only an explicit scenario opt-in can select global screening."""
    name = "global_scenario_default"
    assert build_bankability_readiness_summary(scenario={}).hold_union == HOLD_UNION
    summary = build_bankability_readiness_summary(scenario={"governance_profile": name})
    assert verify_bankability_readiness_summary(summary).governance_profile_id == name
    with pytest.raises(BankabilityReadinessError, match="conflicting"):
        build_bankability_readiness_summary(scenario={}, governance_profile=name)
    raw = summary.model_dump(mode="json")
    raw["hold_union"].append("#1110")
    with pytest.raises(BankabilityReadinessError, match="hold_union"):
        verify_bankability_readiness_summary(_rehash_summary(raw))


@pytest.mark.parametrize("name", ["dutchbay_kalpitiya", "global_scenario_default"])
@pytest.mark.parametrize(
    "extra", ["report_go=True", "approved for lender reliance", "#1110"]
)
def test_no_additional_holds(name: str, extra: str, tmp_path: Path) -> None:
    """Contradictory additions are invalid even when all mandatory entries remain."""
    import yaml

    manifest = yaml.safe_load(
        Path(load_governance_profile(name).gates_manifest_path).read_text()
    )
    manifest["mandatory_hold_gates"].append(extra)
    path = _write_profile_yaml(tmp_path / "gates.yaml", manifest)
    with pytest.raises(BankabilityReadinessError, match="mandatory_hold_gates"):
        build_bankability_readiness_summary(governance_profile=name, gates_path=path)
    raw = build_bankability_readiness_summary(governance_profile=name).model_dump(
        mode="json"
    )
    raw["mandatory_hold_gates"].append(extra)
    with pytest.raises(BankabilityReadinessError, match="mandatory_hold_gates"):
        verify_bankability_readiness_summary(_rehash_summary(raw))


def test_only_authentic_legacy_default_can_be_normalized() -> None:
    """Preserve the original v1 receipt contract across profile introduction."""
    default = build_bankability_readiness_summary()
    legacy = default.model_dump(mode="json")
    del legacy["governance_profile_id"]
    with pytest.raises(BankabilityReadinessError, match="legacy summary_sha256"):
        verify_bankability_readiness_summary(legacy)
    # A real summary from before profile support (origin/main 1e10e129), kept as a
    # record: today's summary changes whenever a guard's receipt changes.
    record = json.loads(LEGACY_SUMMARY_PATH.read_text(encoding="utf-8"))
    verified = verify_bankability_readiness_summary(record).model_dump(mode="json")
    assert verified.pop("governance_profile_id") == DEFAULT_GOVERNANCE_PROFILE_ID
    assert verified.pop("summary_sha256") != record["summary_sha256"]
    assert verified.pop("non_reliance_notice") == F5_NON_RELIANCE_NOTICE
    assert verified == {
        k: v
        for k, v in record.items()
        if k not in ("summary_sha256", "non_reliance_notice")
    }
    bad_notice_legacy = json.loads(json.dumps(record))
    bad_notice_legacy["non_reliance_notice"] = "HOLD (#1110, v15.6.1): custom notice."
    with pytest.raises(BankabilityReadinessError, match="non_reliance_notice"):
        verify_bankability_readiness_summary(_rehash_summary(bad_notice_legacy))
    altered = json.loads(json.dumps(record))
    altered["camp_clean_room_state"]["guard_sha256"] = "0" * 64
    with pytest.raises(BankabilityReadinessError, match="legacy summary_sha256"):
        verify_bankability_readiness_summary(altered)
    global_raw = build_bankability_readiness_summary(
        governance_profile="global_scenario_default"
    ).model_dump(mode="json")
    del global_raw["governance_profile_id"]
    with pytest.raises(BankabilityReadinessError, match="hold_union"):
        verify_bankability_readiness_summary(_rehash_summary(global_raw))
