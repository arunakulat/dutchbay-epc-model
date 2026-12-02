"""The research pack cannot alter active scenario rules or silently become supported."""

import json
from pathlib import Path

import yaml

from analytics.feasibility_report_contract.vocabulary import PackStatus
from analytics.jurisdiction_packs import load_registered_pack

ROOT = Path(__file__).resolve().parents[2]


def test_research_candidate_preserves_comparison_values_and_is_unbound():
    prior = load_registered_pack("LK", "1.0.0")
    candidate = load_registered_pack("LK", "1.1.0")
    assert candidate.status is PackStatus.UNSUPPORTED
    assert {p.scenario_key: p.value for p in prior.parameters} == {
        p.scenario_key: p.value for p in candidate.parameters
    }
    binding = yaml.safe_load(
        (ROOT / "conf/jurisdiction_scenario_bindings.yaml").read_text()
    )
    assert all(b["pack_version"] != "1.1.0" for b in binding["jurisdictions"])
    manifest = json.loads(
        (
            ROOT / "docs/research/lk_statutory_2026_12_02/source_manifest.json"
        ).read_text()
    )
    pinned = {(s["url"], s["sha256"]) for s in manifest.values()}
    for p in candidate.parameters:
        assert any((s.official_url, s.document_sha256) in pinned for s in p.sources)
    wht = next(
        p
        for p in candidate.parameters
        if p.scenario_key == "tax.wht_on_interest_to_nonresidents"
    )
    assert wht.status.value == "unconfirmed"
