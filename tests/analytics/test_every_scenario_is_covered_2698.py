"""No committed scenario drops out of an analysis or a register without a word (#2698).

Every scenario either declares the inputs of an analysis, or is told why the analysis does
not run. Every register shows a scenario's gaps instead of leaving the scenario out. The
tariff register has its own test beside this one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.development_readiness import (
    build_readiness_report,
    load_readiness_taxonomy,
)
from analytics.emit_selection import STATUS_NOT_RUN, STATUS_RUN, plan_emitters
from analytics.evidence_register import build_evidence_report, load_taxonomy
from analytics.site_analysis_blocks import (
    SITE_ANALYSIS_BLOCKS,
    STATUS_NOT_APPLICABLE,
    plan_site_analyses,
)

ROOT = Path(__file__).resolve().parents[2]

#: The emitters that read their inputs from a block of the scenario.
SCENARIO_BLOCK_EMITTERS = {
    "emit_interaction_grid": "interaction_grid",
    "emit_grid_screen": "grid",
}


def _committed() -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        with open(path, encoding="utf-8") as handle:
            documents = list(yaml.safe_load_all(handle))
        if len(documents) == 1 and {"project", "epc"} & set(documents[0] or {}):
            found[path.stem] = documents[0]
    return found


COMMITTED = _committed()
every_scenario = pytest.mark.parametrize("name", sorted(COMMITTED))


def test_the_check_covers_more_than_one_project() -> None:
    assert {"blue_whale_wind_lot5b_2026", "mullikulam_2x50mw_mannar"} <= set(COMMITTED)
    assert {"kolonnawa_epc_100mw", "nso250_ltl_unit_base"} <= set(COMMITTED)


@every_scenario
def test_each_site_analysis_runs_or_says_why_not(name: str) -> None:
    plan = plan_site_analyses(COMMITTED[name])
    assert tuple(plan) == SITE_ANALYSIS_BLOCKS
    for block, entry in plan.items():
        declared = block in COMMITTED[name]
        assert (entry["status"] == STATUS_RUN) is declared
        if not declared:
            assert entry["status"] == STATUS_NOT_APPLICABLE
            assert block in entry["reason"]


@every_scenario
def test_each_scenario_block_emitter_runs_or_says_why_not(name: str) -> None:
    plan = plan_emitters({}, COMMITTED[name])
    for flag, block in SCENARIO_BLOCK_EMITTERS.items():
        decision = plan[flag]
        assert decision.status in (STATUS_RUN, STATUS_NOT_RUN)
        if decision.status == STATUS_NOT_RUN:
            assert decision.reason is not None and block in decision.reason


@every_scenario
def test_each_register_lists_every_item_as_given_or_missing(name: str) -> None:
    evidence = build_evidence_report(COMMITTED[name])
    assert {*evidence.covered, *evidence.missing} == set(load_taxonomy().assumptions)
    readiness = build_readiness_report(COMMITTED[name])
    assert {*readiness.covered, *readiness.missing} == set(
        load_readiness_taxonomy().workstreams
    )
