"""Each project gets its own readiness gates, and every one keeps the holds (#2698 item 1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.bankability_readiness import (
    build_bankability_readiness_summary,
    load_external_gates_config,
    verify_bankability_readiness_summary,
)
from analytics.governance_profile import (
    DEFAULT_GOVERNANCE_PROFILE_ID,
    DEFAULT_PROFILES_DIR,
    OTHER_PROJECTS_PROFILE_ID,
    REPO_ROOT,
    GovernanceProfileError,
    list_available_governance_profiles,
    load_governance_profile,
    resolve_scenario_governance_profile,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from app.reports.bankability_pack_emit import (
    BankabilityPackError,
    _verify_nested_sections,
    build_bankability_pack,
    verify_bankability_pack_receipt,
)

SCENARIOS = REPO_ROOT / "scenarios"
#: Files of the DutchBay project whose names do not start with "dutchbay".
OWN_FILES = {
    "bad_missing_tax",
    "dscr_sensitivity_example",
    "edge_extreme_stress",
    "example_fx_structured_blocks",
    "kalpitiya_lendercase_160m_fitted",
}


def _scenarios() -> list[tuple[str, dict[str, Any]]]:
    found = []
    for path in sorted(SCENARIOS.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:  # an example file with several documents
            continue
        found.append((path.stem, data))
    return found


def test_every_committed_scenario_gets_its_own_projects_gates() -> None:
    chosen = {
        name: resolve_scenario_governance_profile(data).profile_id
        for name, data in _scenarios()
    }
    assert len(chosen) > 40
    for name, profile_id in chosen.items():
        own = name.startswith("dutchbay_") or name in OWN_FILES
        expected = DEFAULT_GOVERNANCE_PROFILE_ID if own else OTHER_PROJECTS_PROFILE_ID
        assert profile_id == expected, name


@pytest.mark.parametrize(
    "name", ["dutchbay_lendercase_2025Q4", "blue_whale_wind_lot5b_2026", "example_a"]
)
def test_the_pack_reports_the_gates_of_its_scenario(name: str) -> None:
    scenario = dict(_scenarios())[name]
    pack = verify_bankability_pack_receipt(
        build_bankability_pack(scenario_config=scenario)
    )
    readiness = pack.sections["bankability_readiness"]
    profile = resolve_scenario_governance_profile(scenario)
    assert readiness["governance_profile_id"] == profile.profile_id
    assert {gate["gate_id"] for gate in readiness["external_gates"]} == {
        *profile.platform_gate_ids,
        *profile.site_specific_gate_ids,
    }
    assert tuple(readiness["hold_union"]) == HOLD_UNION
    assert readiness["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
    assert readiness["release_authorized"] is False


def test_other_projects_keep_the_platform_gates_and_none_of_dutchbays_site_gates() -> (
    None
):
    own = load_governance_profile(DEFAULT_GOVERNANCE_PROFILE_ID)
    other = load_governance_profile(OTHER_PROJECTS_PROFILE_ID)
    assert not set(own.site_specific_gate_ids) & set(other.site_specific_gate_ids)
    rows = {
        profile.profile_id: {
            gate["gate_id"]: gate
            for gate in load_external_gates_config(
                REPO_ROOT / profile.gates_manifest_path
            )["gates"]
        }
        for profile in (own, other)
    }
    for gate_id in own.platform_gate_ids:
        assert rows[own.profile_id][gate_id] == rows[other.profile_id][gate_id]
    # Every kind of site evidence that DutchBay must show is asked of the others too.
    count = {
        profile.profile_id: len(profile.site_specific_gate_ids)
        for profile in (own, other)
    }
    assert count[other.profile_id] >= count[own.profile_id]


@pytest.mark.parametrize("profile_id", list_available_governance_profiles())
@pytest.mark.parametrize("name", ["dutchbay_lendercase_2025Q4", "example_a"])
def test_no_profile_that_a_scenario_names_takes_a_hold_out_of_the_pack(
    name: str, profile_id: str
) -> None:
    """Each committed profile either keeps the programme's holds or is refused."""
    scenario = {**dict(_scenarios())[name], "governance_profile": profile_id}
    profile = load_governance_profile(profile_id)
    if set(HOLD_UNION) <= set(profile.hold_union):
        readiness = build_bankability_pack(scenario_config=scenario).sections[
            "bankability_readiness"
        ]
        assert set(HOLD_UNION) <= set(readiness["hold_union"])
        return
    with pytest.raises(BankabilityPackError, match="programme's holds"):
        build_bankability_pack(scenario_config=scenario)


def test_a_sealed_pack_with_a_screening_readiness_section_is_refused() -> None:
    pack = build_bankability_pack(scenario_config=dict(_scenarios())["example_a"])
    screening = build_bankability_readiness_summary(
        governance_profile="global_scenario_default"
    )
    raw = pack.model_dump(mode="json")
    raw["sections"]["bankability_readiness"] = screening.model_dump(mode="json")
    with pytest.raises(BankabilityPackError, match="programme's holds"):
        _verify_nested_sections(raw["sections"])


def test_a_scenarios_own_choice_comes_first_and_is_sealed() -> None:
    scenario = {
        "project": {"name": "Blue Whale Wind"},
        "governance_profile": DEFAULT_GOVERNANCE_PROFILE_ID,
    }
    summary = build_bankability_readiness_summary(scenario=scenario)
    assert (
        verify_bankability_readiness_summary(summary).governance_profile_id
        == DEFAULT_GOVERNANCE_PROFILE_ID
    )


@pytest.mark.parametrize("project", [None, "text", {"name": 7}, {}])
def test_a_scenario_without_a_usable_name_is_another_project(project: Any) -> None:
    chosen = resolve_scenario_governance_profile({"project": project})
    assert chosen.profile_id == OTHER_PROJECTS_PROFILE_ID


def _copied_profiles(tmp_path: Path) -> Path:
    for path in DEFAULT_PROFILES_DIR.glob("*.yaml"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    return tmp_path


def test_a_name_that_two_projects_claim_is_refused(tmp_path: Path) -> None:
    profiles = _copied_profiles(tmp_path)
    second = yaml.safe_load((profiles / "any_project.yaml").read_text("utf-8"))
    second |= {"profile_id": "second", "project_name_prefixes": ["dutchbay wind"]}
    (profiles / "second.yaml").write_text(yaml.safe_dump(second), "utf-8")
    scenario = {"project": {"name": "DutchBay Wind Farm"}}
    with pytest.raises(GovernanceProfileError, match="more than one"):
        resolve_scenario_governance_profile(scenario, profiles_dir=profiles)


@pytest.mark.parametrize("field", ["hold_union", "non_reliance_notice"])
def test_the_profile_for_other_projects_cannot_lose_a_hold(
    field: str, tmp_path: Path
) -> None:
    profiles = _copied_profiles(tmp_path)
    path = profiles / f"{OTHER_PROJECTS_PROFILE_ID}.yaml"
    data = yaml.safe_load(path.read_text("utf-8"))
    data[field] = (
        ["v15.6.1"] if field == "hold_union" else data[field] + " Another sentence."
    )
    path.write_text(yaml.safe_dump(data), "utf-8")
    with pytest.raises(GovernanceProfileError, match=OTHER_PROJECTS_PROFILE_ID):
        load_governance_profile(OTHER_PROJECTS_PROFILE_ID, profiles_dir=profiles)
