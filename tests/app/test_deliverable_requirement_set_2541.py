"""Committed deliverable requirement set: validation and an end-to-end census."""

import copy
import json
import subprocess
from dataclasses import replace
from datetime import date
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from analytics.feasibility_report_contract.taxonomy_identity import (
    FEASIBILITY_SECTION_IDS,
)
from scripts.deliverable_requirement_set import (
    DEFAULT_PATH,
    load_requirement_set,
    parse_requirement_set,
)

REPO = Path(__file__).resolve().parents[2]


def _raw():
    return yaml.safe_load(DEFAULT_PATH.read_text())


def test_committed_set_loads_and_covers_every_section():
    rs = load_requirement_set()
    assert [s.section_id for s in rs.sections] == list(FEASIBILITY_SECTION_IDS)
    assert set(rs.registers) == {"ann_c_joint", "ann_c_lifecycle", "independent_entity"}
    linked = {s.section_id for s in rs.sections if s.references}
    # Sections the ANN-C families cannot serve stay explicitly empty.
    assert "monte_carlo_risk_distribution" in linked
    assert "resource_and_energy_yield" not in linked
    reqs = rs.standalone("ann_c_joint")
    assert [r.deliverable_id for r in reqs] == [
        "ann-c-joint-report",
        "ann-c-joint-workbook",
    ]


def _mutate(fn):
    data = copy.deepcopy(_raw())
    fn(data)
    return data


@pytest.mark.parametrize(
    "mutation, match",
    [
        (lambda d: d.update(schema="other"), "schema"),
        (lambda d: d.update(extra=1), "top-level"),
        (lambda d: d["registers"].update(lender={"x": {}}), "unknown register"),
        (
            lambda d: d["registers"]["ann_c_joint"]["ann-c-joint-report"][
                "artifacts"
            ].append("nope.pdf"),
            "not native",
        ),
        (
            lambda d: d["registers"]["ann_c_joint"].pop("ann-c-joint-workbook"),
            "no deliverable",
        ),
        (
            lambda d: d["registers"]["ann_c_joint"]["ann-c-joint-report"].update(
                purpose=" "
            ),
            "purpose",
        ),
        (lambda d: d["sections"].pop("executive_investment_thesis"), "all 20"),
        (
            lambda d: d["sections"]["executive_investment_thesis"].append(
                "ann_c_joint/unknown"
            ),
            "undeclared link",
        ),
        (
            lambda d: d["sections"].update(
                {k: [] for k in d["sections"]}  # leaves every deliverable unlinked
            ),
            "linked to no section",
        ),
    ],
)
def test_invalid_sets_refused(mutation, match):
    with pytest.raises(ValueError, match=match):
        parse_requirement_set(_mutate(mutation))


def test_duplicate_yaml_keys_refused(tmp_path):
    text = DEFAULT_PATH.read_text().replace(
        "  executive_investment_thesis: []",
        "  executive_investment_thesis: []\n  executive_investment_thesis: []",
    )
    path = tmp_path / "dup.yaml"
    path.write_text(text)
    with pytest.raises(ValueError, match="duplicate key"):
        load_requirement_set(path)


def test_census_from_fresh_native_output(tmp_path):
    from app.reports import (
        ann_c_joint_emit,
        ann_c_lifecycle_emit,
        independent_entity_accounting_emit,
    )
    from finance.ann_c_accounting_risk import SyntheticAccountingStress
    from scripts.deliverable_code_register import (
        SourceBinding,
        build_entity_deliverable_register,
        build_joint_deliverable_register,
        build_lifecycle_deliverable_register,
        build_section_requirement_census,
    )
    from tests.analytics.test_ann_c_joint_mc_2249 import case
    from tests.finance.test_independent_entity_accounting_2249 import (
        case as entity_case,
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(REPO), *args], text=True
        ).strip()

    rs = load_requirement_set()
    base = git("rev-parse", "HEAD")
    cfg, plan = case()
    j, life, entity = (tmp_path / n for n in ("joint", "life", "entity"))
    jr = ann_c_joint_emit.emit_joint_ann_report(cfg, plan, j, n_trials=2, seed=2249)
    lr = ann_c_lifecycle_emit.emit_lifecycle_accounting(
        cfg,
        replace(plan, accounting_stress=SyntheticAccountingStress()),
        life,
        trials=2,
        seed=2249,
    )
    ep = entity_case()
    draws = (("a", Fraction(0)), ("b", Fraction(1, 100)))
    er = independent_entity_accounting_emit.emit_independent_accounts(
        ep, draws, entity, issue_date=date(2026, 12, 14)
    )
    families = (
        (
            "ann_c_joint",
            ann_c_joint_emit,
            j,
            jr,
            build_joint_deliverable_register,
            {
                "expected_binding": jr["input_binding_sha256"],
                "expected_cohort": jr["canonical_cohort_content_id"],
            },
            jr["run_manifest"]["git_sha"],
        ),
        (
            "ann_c_lifecycle",
            ann_c_lifecycle_emit,
            life,
            lr,
            build_lifecycle_deliverable_register,
            {
                "expected_binding": lr["source_binding_sha256"],
                "expected_cohort": lr["cohort"],
            },
            lr["source_run_manifest"]["git_sha"],
        ),
        (
            "independent_entity",
            independent_entity_accounting_emit,
            entity,
            er,
            build_entity_deliverable_register,
            {"plan": ep, "draws": draws},
            base,
        ),
    )
    register_bytes = {}
    for rid, module, root, r, build, params, commit in families:
        path = module.__name__.replace(".", "/") + ".py"
        producer = SourceBinding(path, commit, git("rev-parse", f"{commit}:{path}"))
        register = build(
            REPO,
            root,
            **params,
            trusted_receipt_sha256=r["receipt_sha256"],
            producer=producer,
            base_commit=base,
            requirements=rs.standalone(rid),
        )
        assert all(
            d["artifact_evidence"] == "VERIFIED_ASSIGNED_ARTIFACTS"
            for d in register["deliverables"]
        )
        register_bytes[rid] = json.dumps(register, sort_keys=True).encode()
    census = build_section_requirement_census(
        declarations=rs.sections,
        register_bytes=register_bytes,
        trusted_register_sha256={
            k: sha256(v).hexdigest() for k, v in register_bytes.items()
        },
    )
    statuses = {s["section_id"]: s["census_status"] for s in census["sections"]}
    assert set(statuses.values()) == {"DECLARED_LINKS_OBSERVED", "DECLARED_EMPTY"}
    for section in rs.sections:
        expected = "DECLARED_LINKS_OBSERVED" if section.references else "DECLARED_EMPTY"
        assert statuses[section.section_id] == expected
    assert census["unmapped_observations"] == []
    assert census["finance_eligible"] is False
    assert census["common_execution_authority"] == "NOT_ESTABLISHED"
