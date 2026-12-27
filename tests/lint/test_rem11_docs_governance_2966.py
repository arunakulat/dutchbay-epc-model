"""Regression guards for REM-11 (#2966) cross-cutting docs, governance, and coverage alignment."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from analytics.dfi_workbook.foundation import DFI_WORKBOOK_F5_CAVEAT
from analytics.p01_completion_guard import MANDATORY_HOLD_GATES
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _rules_by_id() -> dict[str, dict[str, str]]:
    with (REPO_ROOT / "go_with_the_flow_rules_v3_0_clean.csv").open(
        encoding="utf-8", newline=""
    ) as handle:
        return {row["rule_id"]: row for row in csv.DictReader(handle)}


def test_b08_05_coverage_surface_and_module_map_aligned() -> None:
    """FIND-B08-05: 7-package surface alignment and clarified .coveragerc omits."""
    coveragerc = _read(".coveragerc")
    assert "analytics/dashboard/streamlit_app.py" in coveragerc
    assert "analysis_tools/" in coveragerc

    import scripts.module_coverage_map as mcm

    assert set(mcm.MAPPED_PACKAGES) == {
        "analytics",
        "finance",
        "api",
        "app",
        "wind_resource",
        "solar_resource",
        "hydro_resource",
    }
    cov_map = _read("docs/MODULE_COVERAGE_MAP.md")
    assert "`api.pipeline_api`" in cov_map
    assert "`api.sensitivity_api`" in cov_map
    assert "`api.path_safety`" in cov_map
    assert "| unreached |" not in cov_map


def test_b09_01_stale_f5_active_claims_scrubbed_preserving_surviving_holds() -> None:
    """FIND-B09-01: F-5 lift wording reconciled while #1110 and v15.6.1 remain active."""
    assert HOLD_UNION == ("#1110", "v15.6.1")
    assert "F-5" not in MANDATORY_HOLD_GATES
    assert set(MANDATORY_HOLD_GATES) >= {"HOLD-79-80", "HOLD-1110", "TEST-02"}

    p01_doc = _read("docs/governance/p01_completion_guard.md")
    p01_doc_norm = " ".join(p01_doc.split())
    assert "HOLD_UNION` (`F-5`, `#1110`" not in p01_doc_norm
    assert "retains `F-5`" not in p01_doc_norm
    assert (
        'MANDATORY_HOLD_GATES = ("HOLD-79-80", "HOLD-1110", "TEST-02")' in p01_doc_norm
    )
    assert "#1110" in p01_doc and "v15.6.1" in p01_doc
    assert "F-5` was lifted" in p01_doc

    within_year = _read(
        "docs/finance/WITHIN_YEAR_ROWS_ALLOCATED_VERSUS_COMPUTED_1395.md"
    )
    assert "**F-5:** in force" not in within_year
    assert "While F-5 stands" not in within_year
    assert "**lifted**" in within_year
    assert "`#1110` and `v15.6.1` remain in force" in within_year

    versions_doc = _read("docs/VERSIONS_AND_ENTRYPOINTS.md")
    assert "and the F-5 bar" not in versions_doc
    assert "`F-5` was lifted" in versions_doc

    watch_doc = _read("docs/STANDARDS_WATCH.md")
    assert "F-5, #1110 and v15.6.1 stand" not in watch_doc
    assert "F-5` was subsequently lifted" in watch_doc

    roles_text = " ".join(_read("config/module_roles.yaml").split())
    assert "without lifting F-5" not in roles_text
    assert "F-5 lifted 2026-12-21" in roles_text

    site_blocks = _read("analytics/site_analysis_blocks.py")
    assert "under the F-5 HOLD" not in site_blocks
    assert "HOLD_UNION (#1110, v15.6.1; F-5 lifted 2026-12-21)" in site_blocks


@pytest.mark.parametrize(
    "rel_path",
    [
        "docs/policies/DISCOUNT_RATE_POLICY.md",
        "docs/policy/discount_rate_policy.md",
    ],
)
def test_b09_02_conflicting_discount_rate_drafts_archived(rel_path: str) -> None:
    """FIND-B09-02: Both conflicting Sprint-18 discount rate drafts carry archive banners."""
    head = "\n".join(_read(rel_path).splitlines()[:20])
    assert "SUPERSEDED / ARCHIVED" in head
    assert "finance/wacc_v14.py" in head
    assert "finance/irr.py" in head
    assert "30%" in head


def test_b09_03_doc02_adr_1565_carries_supersession_banner() -> None:
    """FIND-B09-03: ADR #1565 states supersession by #1826 Option B."""
    head = "\n".join(
        _read(
            "docs/governance/DOC02_VERSION_CHANGELOG_RECONCILIATION_1565.md"
        ).splitlines()[:15]
    )
    assert "SUPERSEDED (2026-11-21 by #1826 Option B)" in head
    assert "Status**: Superseded on 2026-11-21 by #1826 Option B" in head


def test_b09_04_nso_corpus_readmes_reflect_27_aug_reversal() -> None:
    """FIND-B09-04: NSO corpus READMEs fix typos and record the 27 Aug 2026 tranche commit."""
    top_readme = _read("docs/source_materials/nso_bess_250mw_2026/README.md")
    assert "a the independent test house" not in top_readme
    assert "14 certification-body certificate PDFs/reports" in top_readme
    assert "11 compiled PSS(R)E and PSCAD/EMTDC model deliverables" in top_readme
    assert "NSO250MW_oem_supply_2026-08-27.MANIFEST.sha256" in top_readme

    comp_readme = _read(
        "docs/source_materials/nso_bess_250mw_2026/oem/envision/compliance_evidence/README.md"
    )
    assert "the the bidder dossier" not in comp_readme


def test_b09_05_gwtf_csv_and_rules_to_follow_reconciled() -> None:
    """FIND-B09-05: Governance CSV and Rules to follow.md align on TEST-02, #2541, R21, Sprint 16."""
    rules = _rules_by_id()
    assert "TEST-05 coverage gate" not in rules["MERGE-01"]["description"]
    assert "TEST-02 coverage gate" in rules["MERGE-01"]["description"]

    for rule_id in ("INTAKE-01", "CLEANUP-01"):
        joined = " ".join(
            (rules[rule_id]["description"], rules[rule_id]["enforcement"])
        )
        assert "config/trackers.json" in joined
        assert "#2541" in joined

    r21_desc = rules["R21"]["description"]
    assert "DUTCHBAY_VENV" in r21_desc
    assert "check_venv.sh" in r21_desc

    for sprint16_id in ("SPRINT16_DOC_MGMT_R1", "SPRINT_BOOTSTRAP_PROC_R1"):
        assert "HISTORICAL / SUPERSEDED" in rules[sprint16_id]["description"]

    rtf = _read("Rules to follow.md")
    assert 'calls the coverage gate "the TEST-05 coverage gate"' not in rtf
    assert "config/trackers.json" in rtf
    assert "#2541" in rtf


def test_b09_06_core_docs_aligned_without_touching_readme() -> None:
    """FIND-B09-06: DEVELOPMENT, ARCHITECTURE, MODULE_REFERENCE, DEPRECATIONS aligned."""
    dev = _read("docs/DEVELOPMENT.md")
    assert "Host-neutral project association and persistent environment" in dev
    assert (
        "Codex remains a supported host, not a mandatory operational dependency" in dev
    )

    arch = _read("docs/ARCHITECTURE.md")
    assert "seven engine/service packages" in arch
    assert "hydro_resource" in arch

    mod_ref = _read("docs/MODULE_REFERENCE.md")
    assert "updated 2026-12-27" in mod_ref
    assert "legacy `api/` package" not in mod_ref
    assert "Legacy thin routers:" not in mod_ref
    assert "## Hydro Resource Producer (`hydro_resource/`)" in mod_ref

    dep = _read("docs/DEPRECATIONS.md")
    assert "**active** package" in dep


@pytest.mark.parametrize(
    ("rel_path", "expected_marker"),
    [
        ("docs/sprint18/DEBT_BRIDGE_PERIOD_TREATMENT.md", "#1845"),
        ("docs/tax_mechanics_fix_v2.md", "finance/cashflow_v14_tax.py"),
    ],
)
def test_b09_07_bridge_and_tax_docs_superseded(
    rel_path: str, expected_marker: str
) -> None:
    """FIND-B09-07: Legacy bridge and tax mechanics docs carry supersession banners."""
    head = "\n".join(_read(rel_path).splitlines()[:15])
    assert "SUPERSEDED / HISTORICAL" in head
    assert expected_marker in head


@pytest.mark.parametrize(
    ("rel_path", "expected_banner"),
    [
        ("PYDANTIC_V2_RUNTIME_RISKS.md", "HISTORICAL / ARCHIVED SNAPSHOT"),
        (
            "docs/SPRINT_16_BOOTSTRAP/README_SPRINT_16_BOOTSTRAP.md",
            "HISTORICAL / ARCHIVED SNAPSHOT",
        ),
        (
            "docs/sprints/SPRINT_18_COMPLETION_SUMMARY.md",
            "HISTORICAL / ARCHIVED SNAPSHOT",
        ),
        ("docs/dependencies/netcdf_abi_2086.md", "HISTORICAL PR-DRAFT RECORD"),
    ],
)
def test_b09_08_historical_snapshots_bannered(
    rel_path: str, expected_banner: str
) -> None:
    """FIND-B09-08: Un-archived snapshots carry explicit historical/archived banners."""
    head = "\n".join(_read(rel_path).splitlines()[:15])
    assert expected_banner in head


@pytest.mark.parametrize(
    "gate_yaml",
    [
        "config/qualification/project_gates/any_project.yaml",
        "config/qualification/project_gates/dutchbay_kalpitiya.yaml",
    ],
)
def test_b09_08_f5_non_reliance_notice_exact_parity(gate_yaml: str) -> None:
    """FIND-B09-08: DFI workbook caveat and qualification gate YAMLs match run_identity."""
    assert DFI_WORKBOOK_F5_CAVEAT is F5_NON_RELIANCE_NOTICE
    loaded = yaml.safe_load(_read(gate_yaml))
    assert loaded["non_reliance_notice"] == F5_NON_RELIANCE_NOTICE
