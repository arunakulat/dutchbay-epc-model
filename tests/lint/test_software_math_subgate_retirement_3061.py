"""Fail-closed lint guard for the 2027-01-02 software & mathematical sub-gate retirement overlay (#3061).

Enforces that ``docs/governance/software_math_subgate_retirement_2027_01_02.{yaml,md}``:
1. Parses strictly with duplicate-key rejection (``load_unique_yaml``) and exact schema version;
2. Preserves ``holds_lifted == []``, ``report_go is False``, ``bankable is False``,
   ``board_release_ready is False``, ``release_authorized is False``, and all 6 surviving holds
   (``#1110``, ``v15.6.1``, ``HOLD-79-80``, ``TEST-02 NOT_READY``, ``#924``, ``Met Mast 617725``);
3. Verifies every cited ``module_path``, Python AST ``verified_symbols`` entry, and ``test_path``
   actually exists in the repository, and per-family ``passed_count`` sums reconcile cleanly;
4. Passes ``analytics.run_identity.check_no_hold_withdrawal(...)`` on BOTH the YAML overlay and
   the Markdown summary (zero hold-withdrawal or false bankability/reliance claims); and
5. Confirms live repository hold invariants remain untouched (``HOLD_UNION``,
   ``scripts/camp_ops_observability.py`` ``NOT_READY``, empty ``audit_evidence_admissions.yaml``,
   and ``programme_gate_ledger.v1.json`` ``release_status == "HOLD"`` / ``pending_count == 23``).
"""

from __future__ import annotations

import ast
import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from analytics.loader.unique_keys import DuplicateKeyError, load_unique_yaml
from analytics.run_identity import (
    F5_NON_RELIANCE_NOTICE,
    HOLD_UNION,
    check_no_hold_withdrawal,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERLAY_YAML_PATH = (
    REPO_ROOT / "docs/governance/software_math_subgate_retirement_2027_01_02.yaml"
)
OVERLAY_MD_PATH = (
    REPO_ROOT / "docs/governance/software_math_subgate_retirement_2027_01_02.md"
)
CAMP_OBSERVABILITY_PATH = REPO_ROOT / "scripts/camp_ops_observability.py"
ADMISSIONS_YAML_PATH = REPO_ROOT / "config/qualification/audit_evidence_admissions.yaml"
PROGRAMME_GATE_LEDGER_PATH = (
    REPO_ROOT
    / "docs/audit/2026-08-controlled-successor/registers/programme_gate_ledger.v1.json"
)

EXPECTED_SCHEMA_VERSION = "dutchbay_software_math_subgate_retirement_v1"
REQUIRED_SURVIVING_HOLDS: tuple[str, ...] = (
    "#1110",
    "v15.6.1",
    "HOLD-79-80",
    "TEST-02 NOT_READY",
    "#924",
    "Met Mast 617725",
)
EXPECTED_FAMILY_IDS: tuple[str, ...] = (
    "TEST-02-CAMP-SOFTWARE-LOTS",
    "ISSUE-1110-ENGINE-CONTROL-GUARD-SUBGATES",
    "ISSUE-924-1991-CFADS-COMPLETENESS-MATH-SUBGATES",
    "ISSUE-1629-NATIVE-CAPEX-FX-FEE-SOFTWARE-SUBGATES",
)
REQUIRED_1629_BOUNDARY_MARKERS: tuple[str, ...] = (
    "OPEX",
    "Dolphin 3B/3C",
    "Enhanced returns",
    "headline battery",
    "ANN-C",
    "price_basis",
    "solve_for_min_capex_given_irr_floor",
    "optimize_capex_contingency",
    "run_multi_tech_tornado",
    "native LKR CAPEX",
)


def _extract_python_symbols(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    defined: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
    return defined


def _check_yaml_strings_no_hold_withdrawal(value: object, surface: str) -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():
            if isinstance(k, str) and not (k == "bankable" and v is False):
                check_no_hold_withdrawal(k, f"{surface}.{k}")
            _check_yaml_strings_no_hold_withdrawal(v, f"{surface}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _check_yaml_strings_no_hold_withdrawal(item, f"{surface}[{idx}]")
    elif isinstance(value, str):
        check_no_hold_withdrawal(value, surface)


def validate_subgate_retirement_overlay(
    payload: Mapping[str, Any],
    *,
    repo_root: Path = REPO_ROOT,
) -> None:
    """Validate the parsed software/math sub-gate retirement overlay fail-closed."""
    if not isinstance(payload, Mapping):
        raise ValueError("Overlay root must be a mapping")
    if payload.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        raise ValueError(
            f"schema_version must equal {EXPECTED_SCHEMA_VERSION!r}, got {payload.get('schema_version')!r}"
        )

    expected_product_version = (
        (repo_root / "VERSION").read_text(encoding="utf-8").strip()
    )
    if payload.get("product_version") != expected_product_version:
        raise ValueError(
            f"product_version must match VERSION ({expected_product_version!r}), got {payload.get('product_version')!r}"
        )

    holds_lifted = payload.get("holds_lifted")
    if not isinstance(holds_lifted, list) or len(holds_lifted) != 0:
        raise ValueError(f"holds_lifted must be an empty list [], got {holds_lifted!r}")

    surviving = payload.get("surviving_holds_preserved")
    if not isinstance(surviving, list):
        raise ValueError("surviving_holds_preserved must be a list")
    missing_holds = [h for h in REQUIRED_SURVIVING_HOLDS if h not in surviving]
    if missing_holds:
        raise ValueError(
            f"surviving_holds_preserved is missing required active HOLD(s): {missing_holds}"
        )

    for bool_flag in (
        "report_go",
        "bankable",
        "board_release_ready",
        "release_authorized",
    ):
        val = payload.get(bool_flag)
        if not isinstance(val, bool) or val is not False:
            raise ValueError(f"{bool_flag} must be strict boolean False, got {val!r}")

    notice = payload.get("non_reliance_notice")
    if not isinstance(notice, str) or notice.strip() != F5_NON_RELIANCE_NOTICE:
        raise ValueError(
            "non_reliance_notice must match canonical F5_NON_RELIANCE_NOTICE"
        )

    _check_yaml_strings_no_hold_withdrawal(payload, "overlay_yaml")

    families = payload.get("subgate_families")
    if not isinstance(families, list) or len(families) != len(EXPECTED_FAMILY_IDS):
        raise ValueError(
            f"subgate_families must list exactly {len(EXPECTED_FAMILY_IDS)} families"
        )

    actual_family_ids = tuple(f.get("family_id") for f in families)
    if actual_family_ids != EXPECTED_FAMILY_IDS:
        raise ValueError(
            f"subgate_families IDs mismatch: expected {EXPECTED_FAMILY_IDS}, got {actual_family_ids}"
        )

    total_tests_sum = 0
    unique_test_paths: set[str] = set()
    for fam in families:
        fam_id = str(fam["family_id"])
        if fam.get("programme_hold_disposition") != "HELD_OPEN":
            raise ValueError(
                f"{fam_id}: programme_hold_disposition must remain 'HELD_OPEN'"
            )
        held_gates = fam.get("remaining_external_and_operational_gates_held")
        if not isinstance(held_gates, list) or not held_gates:
            raise ValueError(
                f"{fam_id}: must declare non-empty remaining_external_and_operational_gates_held"
            )
        sw_boundaries = fam.get("remaining_software_boundaries")
        if not isinstance(sw_boundaries, list) or not all(
            isinstance(item, str) and item.strip() for item in sw_boundaries
        ):
            raise ValueError(
                f"{fam_id}: remaining_software_boundaries must be a list of non-empty strings"
            )
        if fam_id == "ISSUE-1629-NATIVE-CAPEX-FX-FEE-SOFTWARE-SUBGATES":
            if not sw_boundaries:
                raise ValueError(
                    f"{fam_id}: remaining_software_boundaries must be non-empty"
                )
            joined_boundaries = "\n".join(sw_boundaries)
            missing_markers = [
                m for m in REQUIRED_1629_BOUNDARY_MARKERS if m not in joined_boundaries
            ]
            if missing_markers:
                raise ValueError(
                    f"{fam_id}: remaining_software_boundaries is missing required live #1629 boundary marker(s): {missing_markers}"
                )

        modules = fam.get("verified_modules")
        if not isinstance(modules, list) or not modules:
            raise ValueError(f"{fam_id}: verified_modules must be non-empty")
        for mod_entry in modules:
            rel_mod = mod_entry.get("module_path")
            if not isinstance(rel_mod, str) or not rel_mod:
                raise ValueError(f"{fam_id}: invalid module_path {rel_mod!r}")
            mod_file = repo_root / rel_mod
            if not mod_file.is_file():
                raise ValueError(f"{fam_id}: cited module does not exist: {rel_mod}")
            symbols = mod_entry.get("verified_symbols", [])
            if not isinstance(symbols, list):
                raise ValueError(
                    f"{fam_id}: verified_symbols must be a list for {rel_mod}"
                )
            if symbols:
                defined_syms = _extract_python_symbols(mod_file)
                missing_syms = [s for s in symbols if s not in defined_syms]
                if missing_syms:
                    raise ValueError(
                        f"{fam_id}: missing verified_symbols {missing_syms} in {rel_mod}"
                    )

        tests = fam.get("verified_tests")
        if not isinstance(tests, list) or not tests:
            raise ValueError(f"{fam_id}: verified_tests must be non-empty")
        fam_sum = 0
        for test_entry in tests:
            rel_test = test_entry.get("test_path")
            if not isinstance(rel_test, str) or not rel_test:
                raise ValueError(f"{fam_id}: invalid test_path {rel_test!r}")
            test_file = repo_root / rel_test
            if not test_file.is_file():
                raise ValueError(f"{fam_id}: cited test does not exist: {rel_test}")
            count = test_entry.get("passed_count")
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ValueError(
                    f"{fam_id}: passed_count for {rel_test} must be positive int, got {count!r}"
                )
            fam_sum += count
            unique_test_paths.add(rel_test)

        declared_fam_total = fam.get("live_pytest_passed_count")
        if isinstance(declared_fam_total, bool) or declared_fam_total != fam_sum:
            raise ValueError(
                f"{fam_id}: live_pytest_passed_count ({declared_fam_total}) != sum of test counts ({fam_sum})"
            )
        total_tests_sum += fam_sum

    totals = payload.get("live_verification_totals")
    if not isinstance(totals, Mapping):
        raise ValueError("live_verification_totals must be a mapping")
    if totals.get("total_tests_failed") != 0:
        raise ValueError("live_verification_totals.total_tests_failed must equal 0")
    if totals.get("total_tests_passed") != total_tests_sum:
        raise ValueError(
            f"total_tests_passed ({totals.get('total_tests_passed')}) != sum across families ({total_tests_sum})"
        )
    if totals.get("test_files_count") != len(unique_test_paths):
        raise ValueError(
            f"test_files_count ({totals.get('test_files_count')}) != unique test paths ({len(unique_test_paths)})"
        )


def test_software_math_subgate_retirement_overlay_is_valid_and_preserves_all_holds() -> (
    None
):
    """Canonical YAML and Markdown overlays parse cleanly, exist on disk, and lift zero HOLDs."""
    assert HOLD_UNION == ("#1110", "v15.6.1")
    assert OVERLAY_YAML_PATH.is_file()
    assert OVERLAY_MD_PATH.is_file()

    raw_yaml = OVERLAY_YAML_PATH.read_text(encoding="utf-8")
    raw_md = OVERLAY_MD_PATH.read_text(encoding="utf-8")

    payload = load_unique_yaml(raw_yaml)
    assert isinstance(payload, dict)
    validate_subgate_retirement_overlay(payload)

    # Check raw text of both YAML (with `bankable: false` syntax normalized to `bankable=false`) and Markdown
    check_no_hold_withdrawal(
        raw_yaml.replace("\nbankable: false\n", "\nbankable=false\n"),
        "software_math_subgate_retirement_2027_01_02.yaml",
    )
    check_no_hold_withdrawal(
        raw_md,
        "software_math_subgate_retirement_2027_01_02.md",
    )

    for fam_id in EXPECTED_FAMILY_IDS:
        assert fam_id in raw_md
    for hold_tok in REQUIRED_SURVIVING_HOLDS:
        assert hold_tok in raw_md
    for marker in REQUIRED_1629_BOUNDARY_MARKERS:
        assert (
            marker in raw_md
        ), f"Markdown summary missing #1629 boundary marker {marker!r}"


def test_live_repository_programme_hold_invariants_remain_untouched() -> None:
    """Verify immutable audit registers and CAMP TEST-02 NOT_READY remain strictly HELD."""
    camp_src = CAMP_OBSERVABILITY_PATH.read_text(encoding="utf-8")
    assert '"test_02_status": "NOT_READY"' in camp_src
    assert '"original_ten_certified": False' in camp_src

    admissions = load_unique_yaml(ADMISSIONS_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(admissions, dict)
    assert admissions["schema_id"] == "dutchbay.audit_evidence_admissions.v1"
    assert admissions["admissions"] == []

    ledger = json.loads(PROGRAMME_GATE_LEDGER_PATH.read_text(encoding="utf-8"))
    assert ledger["release_status"] == "HOLD"
    assert ledger["coverage"]["record_count"] == 23
    assert ledger["coverage"]["pending_count"] == 23
    assert ledger["coverage"]["hold_blocking_count"] == 23


def test_negative_controls_reject_tampered_overlay_or_duplicate_yaml_keys() -> None:
    """Tampering holds_lifted, surviving holds, boolean flags, paths, or YAML keys fails closed."""
    base_payload = load_unique_yaml(OVERLAY_YAML_PATH.read_text(encoding="utf-8"))
    assert isinstance(base_payload, dict)

    # 1. Duplicate YAML key rejected by load_unique_yaml
    with pytest.raises(DuplicateKeyError):
        load_unique_yaml("holds_lifted: []\nholds_lifted: ['#1110']\n")

    # 2. Non-empty holds_lifted rejected
    tampered_lifted = copy.deepcopy(base_payload)
    tampered_lifted["holds_lifted"] = ["#1110"]
    with pytest.raises(ValueError, match="holds_lifted must be an empty list"):
        validate_subgate_retirement_overlay(tampered_lifted)

    # 3. Missing surviving HOLD rejected
    tampered_surviving = copy.deepcopy(base_payload)
    tampered_surviving["surviving_holds_preserved"] = ["#1110", "v15.6.1"]
    with pytest.raises(ValueError, match="missing required active HOLD"):
        validate_subgate_retirement_overlay(tampered_surviving)

    # 4. Flipping report_go or bankable to True rejected
    for flag in ("report_go", "bankable", "board_release_ready", "release_authorized"):
        tampered_flag = copy.deepcopy(base_payload)
        tampered_flag[flag] = True
        with pytest.raises(ValueError, match=f"{flag} must be strict boolean False"):
            validate_subgate_retirement_overlay(tampered_flag)

    # 5. Non-existent module path rejected
    tampered_mod = copy.deepcopy(base_payload)
    tampered_mod["subgate_families"][0]["verified_modules"][0][
        "module_path"
    ] = "analytics/does_not_exist_3061.py"
    with pytest.raises(ValueError, match="cited module does not exist"):
        validate_subgate_retirement_overlay(tampered_mod)

    # 6. Forbidden hold-withdrawal claim inside overlay text rejected
    tampered_text = copy.deepcopy(base_payload)
    tampered_text["authority"] = "Hold lifted and approved for lender reliance"
    with pytest.raises(ValueError, match="contradicting the active HOLD union"):
        validate_subgate_retirement_overlay(tampered_text)

    # 7. Mismatched product_version vs VERSION rejected
    tampered_ver = copy.deepcopy(base_payload)
    tampered_ver["product_version"] = "16.0.0"
    with pytest.raises(ValueError, match="product_version must match VERSION"):
        validate_subgate_retirement_overlay(tampered_ver)

    # 8. Omitting live #1629 remaining_software_boundaries markers rejected
    tampered_1629_bounds = copy.deepcopy(base_payload)
    tampered_1629_bounds["subgate_families"][3]["remaining_software_boundaries"] = [
        "Only partial boundary listed."
    ]
    with pytest.raises(
        ValueError,
        match="missing required live #1629 boundary marker",
    ):
        validate_subgate_retirement_overlay(tampered_1629_bounds)
