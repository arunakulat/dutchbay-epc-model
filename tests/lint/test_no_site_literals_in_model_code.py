"""Nothing outside a scenario is tied to one project (#1759, #1775, #2698).

The model is universal: a site's name, its scenario and config files, its equipment IDs and
its coordinates come from the scenario YAML or other configuration. The owner ruled on
2026-11-16 that all code must be available to any scenario, so the scripts, the feasibility
reproduction kit and the analysis tools are held to the same rule as the model (#1775). This
lint reads every string and number literal in that code, skipping docstrings and the text of
raised exceptions and log calls, and refuses:

- ``site-name``: an unambiguous site or place name (Blue Whale, Kalpitiya, Mannar, Puttalam,
  Norochcholai, Mullikulam, Kolonnawa, Sri Jayewardenepura Kotte, Battaramulla, Colombo, or
  "Dutch Bay" spelled as two words);
- ``site-path``: a path to a scenario file, other than the ``scenarios/example`` placeholder
  used in usage strings, or any YAML file named for a site;
- ``site-location``: the bare location value ``"dutchbay"``;
- ``site-equipment``: the met-mast ID ``617725``;
- ``coordinate``: a float that looks like a coordinate in the region (a longitude between
  79.5 and 82.0 with three or more decimals, or a latitude between 5.8 and 10.0 with four or
  more), or a "lat, lon" pair in a string.

The product's own name is not a site: ``dutchbay.*`` schema IDs, ``DUTCHBAY_*`` environment
variables, ``dutchbay_*`` file prefixes and "DutchBay" titles stay. ``ALLOWED`` lists the
literals that remain, each with the work item that removes it or the reason it stays. An
entry that no longer matches anything fails the test, so the list only shrinks.
``ALLOWED_FILES`` waives a file whole, with its exact count of site literals pinned, so a
new literal in a waived file fails as well.

**Beyond Python (#2698).** The owner asked on 24 December 2026 for the check "to cover all,
not just the python code". The second half of this file reads every tracked text file:
settings, templates, workflows, shell scripts and data. Documentation, tests, change notes
and the ``legacy*`` folders are left out, and comments are skipped as they are in Python.
The rules above apply to each line, and four more apply to Python files as well:

- ``site-file``: a file named after a project;
- ``project-figure``: a tariff, capacity, capacity factor, exchange rate, capex or opex that
  equals a committed scenario's own value, beside a word that says which quantity it is;
- ``scenario-name``: a committed project scenario named without its ``.yaml`` ending;
- ``other-scenario``: a scenario file that points to a different scenario's file. A
  scenario's own facts are never reported.

``site_literals_baseline.json`` lists the ties that existed when this landed, each file with
the item that removes it. A new tie fails, and so does an entry that no longer matches, so
the list only shrinks. After removing a tie, run this file as a script to lower the list. It
never raises a count over all files, but when a file is renamed it moves the entry to the
file that now holds the tie. A tie that must stay is not added there; it goes in
``ALLOWED_TEXT`` with its reason, or in ``RUN_LISTS`` for a file whose job is to say which
scenarios to run or offer.

It cannot see a tie that carries no name, path or figure, such as a risk described in
words, or a setting that only some scenarios declare. It cannot tell "DutchBay" the project
from the product's own name, and it misses a rounded figure or one written like ``1.5e6``.
Those need a test that runs every scenario.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Set, Tuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIRS = (
    "analytics",
    "finance",
    "solar_resource",
    "wind_resource",
    "hydro_resource",
    "app",
    "api",
    # #1775: the code that runs the model is held to the same rule.
    "monte_carlo",
    "scripts",
    "analysis_tools",
    "feasibility_reproduce",
)
MODEL_FILES = ("run_full_pipeline_v14.py", "run_scenario_analytics_v14.py")

_SITE_NAME = re.compile(
    r"blue[ _-]?whale|kalpitiya|mannar|puttalam|norochcholai|mullikulam|dutch bay"
    r"|kolonnawa|kotte|jayewardenepura|battaramulla|colombo",
    re.IGNORECASE,
)
_SITE_YAML = re.compile(r"(dutchbay|kalpitiya|mannar|blue_whale)[\w.-]*\.ya?ml", re.I)
_SCENARIO_PATH = re.compile(r"(^|[\s'\"=/])scenarios/(?!example)[\w./-]+\.ya?ml")
_LAT_LON = re.compile(r"\b(?:[5-9]|10)\.\d{3,}\s*,\s*(?:79|8[01])\.\d{3,}")
_LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}

#: (repository-relative path, rule, the literal's opening text) -> why it stays.
ALLOWED: Dict[Tuple[str, str, str], str] = {
    (
        "analytics/wind/wind_bess_options.py",
        "site-name",
        "blue_whale_wind_bess_options_v1",
    ): (
        "default schema_version, used by no scenario; kept because the committed Blue "
        "Whale storage_options.json pins this file's digest and can only be rerun with "
        "the private mast record and power curve (#1799, #2698 item 12)"
    ),
    (
        "analytics/grid/curtailment_qsts.py",
        "site-name",
        "Not the CEB Kalpitiya/Puttalam feeder and not site-representative.",
    ): "synthetic QSTS disclaimer",
    (
        "app/reports/grid_screening_emit.py",
        "site-name",
        "SYNTHETIC COUNTERFACTUAL — NOT SITE-REPRESENTATIVE EVIDENCE.",
    ): "synthetic QSTS disclaimer naming the real feeder it is not",
    # #1775: the scripts and tools.
    (
        "scripts/01_github_repo_scanner.py",
        "site-location",
        "dutchbay",
    ): "the product's own package name in an import classifier, not a site",
    (
        "scripts/dutchbay_cleanup_analyzer.py",
        "site-path",
        "dutchbay_lendercase_2025Q3.yaml",
    ): "repository-maintenance list of retired file names it looks for",
    (
        "scripts/validate_f5_02_lender_return.py",
        "site-path",
        "DUTCHBAY_F5_02_LENDER_CONFIRMATION_TEMPLATE_v1.yaml",
    ): "the product's lender-confirmation template file, not a site",
    (
        "analysis_tools/f5_02_lender_return.py",
        "site-path",
        "DUTCHBAY_F5_02_LENDER_CONFIRMATION_TEMPLATE_v1.yaml",
    ): "the product's lender-confirmation template file, not a site",
    (
        "feasibility_reproduce/lib/mc_run.py",
        "site-path",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): "the reproduction kit re-runs one published study, on that study's own case",
    (
        "feasibility_reproduce/lib/run_global_sa.py",
        "site-path",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): "the reproduction kit re-runs one published study, on that study's own case",
    (
        "feasibility_reproduce/lib/wind_provenance.py",
        "site-path",
        "dutchbay_lendercase_2025Q4.yaml",
    ): "the reproduction kit re-runs one published study, on that study's own case",
    (
        "app/web/routes.py",
        "site-location",
        "DutchBay",
    ): "the product's own W3C PWA short_name title (#788), not a site location",
}

#: Files waived whole, each with its pinned count of site literals and the reason they stay.
#: The count is exact, so a new site literal in a waived file fails and a removed one must
#: lower the pin: the waiver only shrinks.
ALLOWED_FILES: Dict[str, Tuple[int, str]] = {
    "analytics/grid/synthetic_feeder_placeholder.py": (
        8,
        "labelled synthetic grid oracle, frozen under #1429 G04: its disclaimers name the "
        "real feeder it is not, and its frozen inputs cite their source files",
    ),
    "analytics/scenario_builder.py": (
        6,
        "new-project isolation deny-list (#2030): the historical site names are refused if "
        "they leak into an unrelated new-project namespace, never used as model values",
    ),
}


def _allowed(rel: str, rule: str, literal: str) -> bool:
    return any(
        rel == a_rel and rule == a_rule and literal.startswith(a_text)
        for a_rel, a_rule, a_text in ALLOWED
    )


def _model_files() -> List[Path]:
    files = [p for d in MODEL_DIRS for p in sorted((REPO_ROOT / d).rglob("*.py"))]
    files += [REPO_ROOT / f for f in MODEL_FILES]
    return [p for p in files if "tests" not in p.relative_to(REPO_ROOT).parts]


def _skipped_nodes(tree: ast.AST) -> Set[int]:
    skipped: Set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            skipped.add(id(node.value))  # a docstring or a bare string comment
        body = getattr(node, "body", None)
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and isinstance(body, list):
            first = body[0] if body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                skipped.add(id(first.value))
        if isinstance(node, ast.Raise) and node.exc is not None:
            skipped.update(id(sub) for sub in ast.walk(node.exc))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _LOG_METHODS
        ):
            skipped.update(id(sub) for sub in ast.walk(node))
    return skipped


def _string_rules(value: str) -> Iterator[str]:
    if _SITE_NAME.search(value):
        yield "site-name"
    if _SITE_YAML.search(value) or _SCENARIO_PATH.search(value):
        yield "site-path"
    if value.strip().lower() == "dutchbay":
        yield "site-location"
    if "617725" in value:
        yield "site-equipment"
    if _LAT_LON.search(value):
        yield "coordinate"


def _float_is_coordinate(source: str, value: float) -> bool:
    decimals = len(source.split(".", 1)[1]) if "." in source else 0
    if 79.5 <= value <= 82.0 and decimals >= 3:
        return True
    return 5.8 <= value <= 10.0 and decimals >= 4


def find_site_literals(path: Path) -> List[Tuple[str, str, str, int]]:
    """Return ``(relative path, rule, literal, line)`` for each site literal in ``path``."""
    rel = path.relative_to(REPO_ROOT).as_posix()
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    skipped = _skipped_nodes(tree)
    found: List[Tuple[str, str, str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or id(node) in skipped:
            continue
        if isinstance(node.value, str):
            for rule in _string_rules(node.value):
                found.append((rel, rule, node.value, node.lineno))
        elif isinstance(node.value, float):
            source = ast.get_source_segment(text, node) or ""
            if _float_is_coordinate(source, node.value):
                found.append((rel, "coordinate", source, node.lineno))
    return found


@lru_cache(maxsize=1)
def _all_findings() -> Tuple[Tuple[str, str, str, int], ...]:
    return tuple(hit for path in _model_files() for hit in find_site_literals(path))


def test_model_code_holds_no_site_literal() -> None:
    offenders = [
        f"{rel}:{line} [{rule}] {literal[:80]!r}"
        for rel, rule, literal, line in _all_findings()
        if rel not in ALLOWED_FILES and not _allowed(rel, rule, literal)
    ]
    assert not offenders, (
        "site-specific literals in model code (take them from the scenario or "
        "configuration, #1759):\n" + "\n".join(offenders)
    )


def test_allow_list_has_no_stale_entry() -> None:
    findings = _all_findings()
    stale = sorted(
        str(key)
        for key in ALLOWED
        if not any(
            rel == key[0] and rule == key[1] and literal.startswith(key[2])
            for rel, rule, literal, _ in findings
        )
    )
    assert not stale, "remove allow-list entries that no longer match:\n" + "\n".join(
        stale
    )


def test_waived_files_hold_exactly_their_pinned_count() -> None:
    counts = Counter(rel for rel, *_ in _all_findings())
    drift = sorted(
        f"{rel}: pinned {pinned}, found {counts[rel]}"
        for rel, (pinned, _) in ALLOWED_FILES.items()
        if counts[rel] != pinned
    )
    assert not drift, (
        "a waived file's site literals changed: a new one must come from configuration, "
        "and a removed one lowers the pin (remove the entry at 0):\n" + "\n".join(drift)
    )


def test_rules_catch_each_kind_of_site_literal(tmp_path: Path) -> None:
    """Negative control: each rule fires on a planted literal and spares the product."""
    probe = REPO_ROOT / "analytics" / "_site_literal_probe_1759.py"
    probe.write_text(
        "\n".join(
            [
                '"""Docstring naming Kalpitiya is fine."""',
                'A = "Kalpitiya"',
                'B = "scenarios/some_site_case.yaml"',
                'C = "dutchbay"',
                'D = "mast 617725"',
                "E = 79.8312",
                'F = "8.0612, 79.8312"',
                'G = "dutchbay.feasibility_report_package.v1"',
                'H = "DUTCHBAY_JWT_SECRET"',
                'I = "scenarios/example.yaml"',
                'J = "Colombo"',
                'K = "kolonnawa"',
                'L = "Kotte"',
                'M = "Jayewardenepura"',
                'N = "Battaramulla"',
                "def f() -> None:",
                '    raise ValueError("Mannar in a message is fine")',
                "",
            ]
        ),
        encoding="utf-8",
    )
    try:
        rules = sorted(rule for _, rule, _, _ in find_site_literals(probe))
    finally:
        probe.unlink()
    assert rules == sorted(
        ["site-name"] * 6
        + [
            "site-path",
            "site-location",
            "site-equipment",
            "coordinate",
            "coordinate",
        ]
    )


# ---------------------------------------------------------------------------
# Every other tracked file, project figures and file names (#2698)
# ---------------------------------------------------------------------------

BASELINE_PATH = Path(__file__).with_name("site_literals_baseline.json")

#: Left out: words about the project, tests, retired code, the ruleset (prose held in a
#: CSV), and generated lists (test timings, and file paths under ARCH-01).
_SKIPPED_TOP = re.compile(r"^(docs|tests|changelog\.d|legacy\w*)/")
_SKIPPED_NAMES = frozenset(
    {
        ".test_durations",
        ".hosted_test_timing.json",
        "go_with_the_flow_rules_v3_0_clean.csv",
        "config/arch01/baseline.json",
    }
)
_PROSE_SUFFIXES = frozenset({".md", ".rst"})

#: (repository-relative path, rule, token) -> why a tie outside Python literals stays.
ALLOWED_TEXT: Dict[Tuple[str, str, str], str] = {
    (".env.example", "site-location", "dutchbay"): "the product's own name",
    ("fly.toml", "site-location", "dutchbay"): "the product's own name",
    ("fly.staging.toml", "site-location", "dutchbay"): "the product's own name",
    (
        "scripts/dutchbay_thread_migration_package.txt",
        "site-path",
        "scenarios/scenario.yaml",
    ): "a made-up file name in a usage example",
    (
        "scripts/dutchbay_thread_migration_package.txt",
        "site-file",
        "dutchbay_thread_migration_package.txt",
    ): "historical thread onboarding package named for the project (#2698)",
    (
        "scripts/sprint_16_test_suite.sh",
        "site-path",
        "scenarios/test.yaml",
    ): "a made-up file name in a usage example",
    (
        "scripts/ci/quick_test_set.txt",
        "site-name",
        "blue_whale",
    ): "the names of tests, which this check does not cover",
    (
        "conf/pysam_energy_crosscheck_1888.yaml",
        "site-path",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): (
        "pinned #1888 PySAM energy cross-check study target whose config SHA-256 is "
        "verified against docs/wind/pysam_energy_crosscheck_1888.json "
        "(test_method_unchanged)"
    ),
    (
        "config/defaults.yaml",
        "project-figure",
        "fx=333.79",
    ): (
        "shared 2026-Q2 CBSL / open_er_api spot FX reference (pinned 2026-06-20T00:02:31Z), "
        "not a single-project tie (#2698 item 8)"
    ),
    (
        "scenarios/what_if/developer_funded_connection.yaml",
        "other-scenario",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): (
        "#1403 scenario-bound what-if overlay in scenarios/what_if/; general "
        "every_scenario overlays live in conf/what_if/ (#2772)"
    ),
    (
        "scenarios/what_if/grid_connection_delay.yaml",
        "other-scenario",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): (
        "#1403 scenario-bound what-if overlay in scenarios/what_if/; general "
        "every_scenario overlays live in conf/what_if/ (#2772)"
    ),
    (
        "scenarios/what_if/tariff_reference.yaml",
        "other-scenario",
        "scenarios/dutchbay_lendercase_2025Q4.yaml",
    ): (
        "#1403 scenario-bound what-if overlay in scenarios/what_if/; general "
        "every_scenario overlays live in conf/what_if/ (#2772)"
    ),
    (
        "scenarios/what_if/dutchbay_wind_bess_2026_developer_funded_connection.yaml",
        "other-scenario",
        "scenarios/dutchbay_wind_bess_2026.yaml",
    ): (
        "#1403 scenario-bound what-if overlay in scenarios/what_if/; general "
        "every_scenario overlays live in conf/what_if/ (#2772, #3040)"
    ),
    (
        "scenarios/what_if/dutchbay_wind_bess_2026_tariff_reference.yaml",
        "other-scenario",
        "scenarios/dutchbay_wind_bess_2026.yaml",
    ): (
        "#1403 scenario-bound what-if overlay in scenarios/what_if/; general "
        "every_scenario overlays live in conf/what_if/ (#2772, #3040)"
    ),
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "capacity factor=0.164771",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "capacity factor=0.48756",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "capacity=14.5",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "capacity=148.9",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "tariff=20.3",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "tariff=20.72",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "tariff=24.9734",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "tariff=25.73",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "project-figure",
        "tariff=29.38",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "site-name",
        "blue_whale",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "conf/tariff_legal_status.yaml",
        "site-path",
        "blue_whale_pucsl_fit_2026.yaml",
    ): "PUCSL tariff/capacity legal comparison register across committed scenarios (#2698)",
    (
        "feasibility_reproduce/run_all_NOV26.sh",
        "site-equipment",
        "617725",
    ): "historical November 2026 reproduction runner invoking met-mast transfer (#2698)",
    (
        "feasibility_reproduce/run_all_NOV26.sh",
        "site-name",
        "blue whale",
    ): "historical November 2026 reproduction runner (#2698)",
    (
        "feasibility_reproduce/run_all_NOV26.sh",
        "site-name",
        "blue-whale",
    ): "historical November 2026 reproduction runner (#2698)",
    (
        "feasibility_reproduce/run_all_NOV26.sh",
        "site-name",
        "blue_whale",
    ): "historical November 2026 reproduction runner (#2698)",
    (
        "feasibility_reproduce/run_all_NOV26.sh",
        "site-path",
        "dutchbay_wake_14_turbines.yaml",
    ): "historical November 2026 reproduction runner invoking 14-turbine wake layout (#2698)",
}

#: Files whose job is to say which committed scenarios to run or offer, with the reason. The
#: name of a scenario is an input there and not a tie; every other rule still applies.
RUN_LISTS: Dict[str, str] = {
    "conf/f5_exit_evidence_1893.yaml": (
        "audited F-5 exit evidence benchmark scenario list (#1893)"
    ),
    "feasibility_reproduce/run_all_NOV26.sh": (
        "the November 2026 reproduction run: it passes each scenario to the general scripts"
    ),
    "conf/tariff_legal_status.yaml": (
        "the register of what each scenario's tariff legally rests on: naming every "
        "scenario is its job"
    ),
    "conf/tech_comparison/wind_vs_bess_2032.yaml": (
        "run-level multi-technology comparison preset listing committed scenarios "
        "across projects (#2881)"
    ),
    "conf/web_base_scenarios.yaml": "the list of scenarios the web form offers",
    "config/scenario_runs.yaml": "the list of scenarios the build workflows run",
}

#: Byte-pinned scenario dependencies referenced by the three KPI-pinned scenarios
#: (`scenarios/dutchbay_lendercase_2025Q4.yaml`, `scenarios/blue_whale_wind_lot5b_2026.yaml`,
#: `scenarios/blue_whale_solar_bess_lot5b_2026.yaml`). Their site names, coordinates and
#: figures are site-specific source records locked against KPI drift (#2698).
BYTE_PINNED_SITE_CONFIGS: Dict[str, str] = {
    "conf/blue_whale_capex_solar_resource.yaml": (
        "Lot 5B CAPEX blend and solar resource input referenced by "
        "blue_whale_{wind,solar_bess}_lot5b_2026.yaml"
    ),
    "conf/blue_whale_met_mast_transfer.yaml": (
        "Met-mast 617725 MCP transfer config referenced by "
        "blue_whale_wind_lot5b_2026.yaml"
    ),
    "conf/blue_whale_pucsl_fit_2026.yaml": (
        "PUCSL 2026 FIT DATA-01 regulatory basis referenced by "
        "blue_whale_{wind,solar_bess}_lot5b_2026.yaml"
    ),
    "conf/blue_whale_pv_bess_pricing.yaml": (
        "PV and BESS pricing basis referenced by "
        "blue_whale_{wind,solar_bess}_lot5b_2026.yaml"
    ),
    "conf/blue_whale_pv_bess_sizing.yaml": (
        "PV + BESS sizing basis referenced by blue_whale_solar_bess_lot5b_2026.yaml"
    ),
    "conf/blue_whale_solar_bess.yaml": (
        "Solar + BESS unit config referenced by blue_whale_solar_bess_lot5b_2026.yaml"
    ),
    "conf/blue_whale_wind_siting.yaml": (
        "Wind turbine siting config referenced by blue_whale_wind_lot5b_2026.yaml"
    ),
    "conf/dutchbay_wake_14_turbines.yaml": (
        "14-turbine layout and frozen wake basis referenced by "
        "dutchbay_lendercase_2025Q4.yaml"
    ),
    "conf/dutchbay_wariyapola_grid_screen.yaml": (
        "Grid interconnection screening config referenced by "
        "dutchbay_lendercase_2025Q4.yaml"
    ),
    "wind_resource/config/power_curves.yaml": (
        "Wind turbine curve store referenced by dutchbay_lendercase_2025Q4.yaml "
        "(Kalpitiya curve metadata)"
    ),
}

#: Immutable historical offline reproduction kit artifacts under
#: `feasibility_reproduce/cache/` and `feasibility_reproduce/report/` (August/November 2026
#: reproduction evidence kept read-only, #2698).
HISTORICAL_FROZEN: Dict[str, str] = {
    "feasibility_reproduce/cache/era5_arco_result.json": (
        "frozen historical ERA5 ARCO cache for offline reproduction"
    ),
    "feasibility_reproduce/cache/expected/era5_result.json": (
        "frozen historical ERA5 expected output for offline reproduction"
    ),
    "feasibility_reproduce/cache/expected/global_sa_combined.json": (
        "frozen historical global sensitivity output for offline reproduction"
    ),
    "feasibility_reproduce/cache/expected/grid_screen_model_fixed.json": (
        "frozen historical grid-screen output for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_coarse_aep_per_turbine.tif": (
        "frozen historical coarse AEP GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_coarse_capacity_factor.tif": (
        "frozen historical coarse CF GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_coarse_ws150_mean.tif": (
        "frozen historical coarse 150 m wind-speed GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_fine_aep_per_turbine.tif": (
        "frozen historical fine AEP GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_fine_capacity_factor.tif": (
        "frozen historical fine CF GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/gis/dutchbay_fine_ws150_mean.tif": (
        "frozen historical fine 150 m wind-speed GIS raster for offline reproduction"
    ),
    "feasibility_reproduce/cache/lender_gridon.yaml": (
        "frozen historical grid-on reproduction config for offline kit step 7"
    ),
    "feasibility_reproduce/cache/micrositing_synthetic_site.yaml": (
        "frozen historical micrositing reproduction config for offline kit step 2"
    ),
    "feasibility_reproduce/cache/scenario_with_interaction_grid.yaml": (
        "frozen historical interaction-grid reproduction config for offline kit step 8"
    ),
    "feasibility_reproduce/report/DutchBay_Complete_Feasibility_Study.pdf": (
        "historical PDF deliverable shipped in feasibility_reproduce/report/"
    ),
    "feasibility_reproduce/report/DutchBay_Feasibility_Module_Coverage.pdf": (
        "historical module coverage PDF shipped in feasibility_reproduce/report/"
    ),
    "feasibility_reproduce/report/DutchBay_Module_Catalog.pdf": (
        "historical module catalog PDF shipped in feasibility_reproduce/report/"
    ),
}

#: Governed, test-pinned site-specific configurations, DATA-01 source registers,
#: qualification/SPV packs, and site meteorological/GIS inputs whose names or facts
#: are inherently project-bound (#2698).
SITE_SPECIFIC_GOVERNED_CONFIGS: Dict[str, str] = {
    "conf/aep_approved_sources.yaml": (
        "canonical AEP/ERA5/turbine site-source registry read by aep_loader"
    ),
    "conf/capex_blend_solar_resource_2026.yaml": (
        "site-specific CAPEX blend and solar resource DATA-01 config"
    ),
    "conf/dutchbay_wake_14_pads_150m.yaml": (
        "DutchBay 14-pad 150 m screening wake study input config (#2541, #2667)"
    ),
    "conf/dutchbay_wake_gap_1589.yaml": (
        "DutchBay wake-gap study sweep config pinned by test_wake_deficit_gap_1589.py (#1589)"
    ),
    "conf/met_mast_617725_transfer.yaml": (
        "Kalpitiya met-mast 617725 MCP transfer DATA-01 config"
    ),
    "conf/pucsl_fit_2026.yaml": ("PUCSL 2026 FIT regulatory DATA-01 basis config"),
    "conf/tier_a_qualification_pack.yaml": (
        "Tier-A qualification pack referencing project gate profile (#2663)"
    ),
    "conf/wind_solar_bess_pricing_2026.yaml": (
        "DATA-01 component pricing register referencing Blue Whale and NSO anchors"
    ),
    "config/feasibility_volume_plan.yaml": (
        "Owner DBPL-02 5-volume feasibility portfolio plan pinned by test_feasibility_volume_plan.py"
    ),
    "config/qualification/governance_default.yaml": (
        "default qualification governance profile pinned by test_governance_profile_2662.py"
    ),
    "config/qualification/project_gates/dutchbay_kalpitiya.yaml": (
        "Tier-A Kalpitiya project gate profile pinned by tier_a_qualification_manifest.yaml"
    ),
    "config/run_intake/bundles/dutchbay_blue_whale_integrated_wind_bess_2026.yaml": (
        "governed #924 integrated wind+BESS intake bundle definition"
    ),
    "config/run_intake/catalog.yaml": (
        "run-intake catalog declaring protected integrated bundle stem"
    ),
    "config/spv/land_ownership_lease_waterfall.yaml": (
        "SPV land lease waterfall pinned by test_spv_land_lease_waterfall_2541.py"
    ),
    "config/sri_lanka_grid_poi_catalog.yaml": (
        "Sri Lanka CEB 220 kV POI catalog referencing Kalpitiya/Puttalam/Wariyapola POIs"
    ),
    "inputs/solar_tmy/kalpitiya_pvgis_tmy_8.27N_79.75E.csv": (
        "site PVGIS TMY hourly irradiance dataset for 8.27N 79.75E"
    ),
    "scenarios/aep_summary_dutchbay_iea_10mw.json": (
        "IEA 10 MW AEP study summary artifact referencing dutchbay_lendercase_2025Q4.yaml"
    ),
    "scenarios/dutchbay_spv_blue_whale_basis_2026.yaml": (
        "DutchBay SPV Blue Whale Option A scenario citing blue_whale_wind_lot5b_2026.yaml (#2541)"
    ),
    "wind_resource/config/DutchBay_ProjectArea.geojson": (
        "Kalpitiya/DutchBay placeholder polygon for boundary_clip smoke tests (#825)"
    ),
    "wind_resource/config/era5_request_kalpitiya.yaml": (
        "Kalpitiya ERA5 reanalysis download request bounding box"
    ),
    "wind_resource/config/gis_export_dutchbay.yaml": (
        "DutchBay GIS raster export configuration"
    ),
}

_PINNED_SCENARIOS = (
    "scenarios/dutchbay_lendercase_2025Q4.yaml",
    "scenarios/blue_whale_wind_lot5b_2026.yaml",
    "scenarios/blue_whale_solar_bess_lot5b_2026.yaml",
)

_EXEMPT_SITE_FILES = frozenset(
    {
        *BYTE_PINNED_SITE_CONFIGS,
        *HISTORICAL_FROZEN,
        *SITE_SPECIFIC_GOVERNED_CONFIGS,
    }
)

#: Quantity -> (scenario keys that hold it, words that name it beside a number elsewhere).
_FIGURES: Dict[str, Tuple[re.Pattern[str], re.Pattern[str]]] = {
    name: (re.compile(keys, re.I), re.compile(words, re.I))
    for name, keys, words in (
        ("tariff", r"^(tariff_)?lkr_(per_)?kwh$", r"tariff|ppa|lkr_(per_)?kwh"),
        ("capacity", r"^(total_)?capacity(_mw)?$", r"capacity|_mw\b|\bmw\b"),
        ("capacity factor", r"^capacity_factor$", r"capacity.?factor|\bcf\b"),
        ("fx", r"^start_lkr_per_usd$", r"fx|exchange|lkr_(per_)?usd|usd_?lkr"),
        ("capex", r"^(usd_total|capex_total_usd|epc_usd)$", r"capex|usd_total|epc"),
        ("opex", r"^(usd_per_year|usd_annual)$", r"opex|o&m|usd_per_year"),
    )
}
_NUMBER = re.compile(r"(?<![\w.])\d[\d_,]*(?:\.\d+)?(?![\w.]*\w)")
#: Scenarios that belong to no project: examples and test inputs.
_GENERIC_SCENARIO = re.compile(r"example|test|^bad_|^edge_|edgecase")
_SCENARIO_FILE = re.compile(r"scenarios/[\w./-]+\.ya?ml")
#: How many lines above a number may name its quantity (an HTML attribute, a table row).
_CONTEXT_LINES = 3

Tie = Tuple[str, str, str, int]
Tally = Dict[str, Dict[str, Dict[str, int]]]


def _tracked_files() -> List[str]:
    """The tracked files this check covers. A new file counts once it is added to git."""
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(
        rel
        for rel in set(out.split("\0"))
        if rel
        and not _SKIPPED_TOP.match(rel)
        and rel not in _SKIPPED_NAMES
        and Path(rel).suffix.lower() not in _PROSE_SUFFIXES
        and (REPO_ROOT / rel).is_file()
    )


def _significant_digits(value: float) -> int:
    return len(f"{abs(value):f}".rstrip("0").replace(".", "").strip("0"))


def _numbers_by_key(node: Any, key: str = "") -> Iterator[Tuple[str, float]]:
    if isinstance(node, Mapping):
        for name, value in node.items():
            yield from _numbers_by_key(value, str(name))
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield key, float(node)


def _figures_in(document: Any) -> Dict[str, Set[float]]:
    """The distinctive figures (three or more significant digits) of one scenario."""
    figures: Dict[str, Set[float]] = {name: set() for name in _FIGURES}
    for key, value in _numbers_by_key(document):
        for name, (keys, _) in _FIGURES.items():
            if keys.search(key) and _significant_digits(value) >= 3:
                figures[name].add(value)
    return figures


@lru_cache(maxsize=1)
def _project_figures() -> Dict[str, Set[float]]:
    merged: Dict[str, Set[float]] = {name: set() for name in _FIGURES}
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            for name, values in _figures_in(document).items():
                merged[name] |= values
    return merged


def _strip_hash_comment(line: str) -> str:
    """``line`` without its ``#`` comment, leaving a ``#`` inside quotes alone."""
    quote = ""
    for i, char in enumerate(line):
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'" and (i == 0 or line[i - 1] in " \t=:,([{"):
            quote = char
        elif char == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _blank(match: re.Match[str]) -> str:
    return "\n" * match.group().count("\n")


def _lines_without_comments(rel: str, text: str) -> List[str]:
    name = Path(rel).name
    suffix = Path(name.removesuffix(".j2")).suffix.lower()
    if name.endswith(".j2") or suffix == ".html":
        text = re.sub(r"\{#.*?#\}|<!--.*?-->", _blank, text, flags=re.S)
    if suffix in {".js", ".css"}:
        text = re.sub(r"/\*.*?\*/", _blank, text, flags=re.S)
        text = re.sub(r"(?m)^\s*//.*$", "", text)
    lines = text.splitlines()
    if name.endswith(".j2") or suffix in {".html", ".js", ".css", ".json", ".csv"}:
        return lines
    return [_strip_hash_comment(line) for line in lines]


def _line_ties(line: str) -> Iterator[Tuple[str, str]]:
    """``(rule, matched text)`` for the name, path and coordinate rules on one line."""
    for match in _SITE_NAME.finditer(line):
        yield "site-name", match.group().lower()
    paths = [m.group().strip(" \t'\"=/") for m in _SCENARIO_PATH.finditer(line)]
    named = [m.group() for m in _SITE_YAML.finditer(line)]
    for token in paths + [n for n in named if not any(n in p for p in paths)]:
        yield "site-path", token
    for match in re.finditer(r"(?<![\w./-])dutchbay(?![\w./-])", line):
        yield "site-location", match.group()
    for match in re.finditer("617725", line):
        yield "site-equipment", match.group()
    for match in _LAT_LON.finditer(line):
        yield "coordinate", match.group()
    for match in _NUMBER.finditer(line):
        source = match.group()
        if "." in source and "," not in source:
            decimals = len(source.split(".", 1)[1])
            if 79.5 <= float(source) <= 82.0 and decimals >= 3:
                if not any(source in m.group() for m in _LAT_LON.finditer(line)):
                    yield "coordinate", source


def _figure_ties(lines: List[str]) -> Iterator[Tuple[str, int]]:
    """``("<quantity>=<number>", line)`` for each committed project figure in ``lines``."""
    figures = _project_figures()
    for index, line in enumerate(lines):
        for match in _NUMBER.finditer(line):
            value = float(match.group().replace("_", "").replace(",", ""))
            for name, (_, words) in _FIGURES.items():
                if value not in figures[name]:
                    continue
                near = lines[max(0, index - _CONTEXT_LINES) : index + 1]
                if any(words.search(text) for text in near):
                    yield f"{name}={value:g}", index + 1


def _python_lines_without_comments(text: str) -> List[str]:
    """Source lines with docstrings and comments blanked."""
    lines = text.splitlines()
    for node in ast.walk(ast.parse(text)):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for number in range(node.lineno - 1, node.end_lineno or node.lineno):
                lines[number] = ""
    return [_strip_hash_comment(line) for line in lines]


@lru_cache(maxsize=1)
def _scenario_stems(with_ending: bool = False) -> re.Pattern[str]:
    """Matches a committed project scenario named without its ``.yaml`` ending.

    ``with_ending`` also matches the name when the ending is there.
    """
    stems = sorted(
        path.stem
        for path in (REPO_ROOT / "scenarios").glob("*.yaml")
        if not _GENERIC_SCENARIO.search(path.stem)
    )
    ending = "" if with_ending else r"(?!\.ya?ml\b)"
    names = "|".join(map(re.escape, stems))
    return re.compile(rf"(?<![\w-])(?:{names})(?![\w-]){ending}")


def _without_committed_scenarios(line: str) -> str:
    """``line`` without the names of scenario files that exist, for ``RUN_LISTS``."""
    line = _SCENARIO_FILE.sub(
        lambda m: "" if (REPO_ROOT / m.group()).is_file() else m.group(), line
    )
    return _scenario_stems().sub("", line)


def _read_as_model_code(rel: str) -> bool:
    """Whether the literal-by-literal check above already covers this Python file."""
    return rel.endswith(".py") and (
        rel in MODEL_FILES or rel.split("/", 1)[0] in MODEL_DIRS
    )


def find_ties(rel: str, text: str) -> List[Tie]:
    """Return ``(path, rule, token, line)`` for each tie in one covered file."""
    found: List[Tie] = []
    if rel.startswith("scenarios/"):
        for number, line in enumerate(_lines_without_comments(rel, text), 1):
            for match in _SCENARIO_FILE.finditer(line):
                if match.group() != rel:
                    found.append((rel, "other-scenario", match.group(), number))
        return found
    name = Path(rel).name
    if (
        _SITE_NAME.search(name)
        or _SITE_YAML.search(name)
        or "dutchbay_" in name.lower()
    ):
        if not name.endswith(".py") or _SITE_NAME.search(name):
            found.append((rel, "site-file", name, 0))
    if rel.endswith(".py"):
        lines = _python_lines_without_comments(text)
    else:
        lines = _lines_without_comments(rel, text)
    if rel in RUN_LISTS:
        lines = [_without_committed_scenarios(line) for line in lines]
    if not _read_as_model_code(rel):
        found += [
            (rel, rule, token, number)
            for number, line in enumerate(lines, 1)
            for rule, token in _line_ties(line)
        ]
    found += [
        (rel, "scenario-name", match.group(), number)
        for number, line in enumerate(lines, 1)
        for match in _scenario_stems().finditer(line)
    ]
    found += [
        (rel, "project-figure", token, number) for token, number in _figure_ties(lines)
    ]
    return found


def _own_text(path: Path) -> str:
    """The text a file holds itself; without it, only the file's name is checked."""
    if path.is_symlink():
        return ""  # its target is read under its own name
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ""  # fonts, images and PDFs


@lru_cache(maxsize=1)
def _all_ties() -> Tuple[Tie, ...]:
    found: List[Tie] = []
    for rel in _tracked_files():
        if rel in _EXEMPT_SITE_FILES:
            continue
        found += find_ties(rel, _own_text(REPO_ROOT / rel))
    return tuple(tie for tie in found if tie[:3] not in ALLOWED_TEXT)


def _tally(ties: Tuple[Tie, ...]) -> Tally:
    tally: Tally = {}
    for rel, rule, token, _ in ties:
        counts = tally.setdefault(rel, {}).setdefault(rule, {})
        counts[token] = counts.get(token, 0) + 1
    return tally


def _flat(tally: Tally) -> Counter[Tuple[str, str, str]]:
    return Counter(
        {
            (rel, rule, token): count
            for rel, rules in tally.items()
            for rule, tokens in rules.items()
            for token, count in tokens.items()
        }
    )


def _baseline_tally(document: Mapping[str, Any]) -> Tally:
    return {rel: entry["ties"] for rel, entry in document["files"].items()}


def _load_baseline() -> Dict[str, Any]:
    loaded: Dict[str, Any] = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return loaded


def lowered_baseline(
    document: Mapping[str, Any], found: Tally, gone: Set[str]
) -> Dict[str, Any]:
    """``document`` with each count lowered to what is found.

    When a file is in ``gone``, its ties keep their entry under the file that now holds
    them, so a rename needs no hand edit. A file that still exists hands nothing on: a
    split needs a hand-edited line that a reviewer sees. The count of a tie over all files
    never rises.
    """
    now = _flat(found)
    files: Dict[str, Any] = {}
    for rel, entry in document["files"].items():
        ties: Dict[str, Dict[str, int]] = {}
        for rule, tokens in entry["ties"].items():
            kept = {t: min(n, now[(rel, rule, t)]) for t, n in tokens.items()}
            kept = {t: n for t, n in kept.items() if n}
            if kept:
                ties[rule] = kept
        if ties:
            files[rel] = {"removed_by": entry["removed_by"], "ties": ties}
    kept_now = _flat({rel: entry["ties"] for rel, entry in files.items()})
    unlisted = now - kept_now
    for old, rule, token in sorted(_flat(_baseline_tally(document)) - kept_now):
        if old not in gone:
            continue
        left = (
            document["files"][old]["ties"][rule][token] - kept_now[(old, rule, token)]
        )
        for new in sorted(r for r, *tie in unlisted if tie == [rule, token]):
            moved = min(left, unlisted[(new, rule, token)])
            if not moved:
                continue
            entry = files.setdefault(
                new,
                {"removed_by": document["files"][old]["removed_by"], "ties": {}},
            )
            counts = entry["ties"].setdefault(rule, {})
            counts[token] = counts.get(token, 0) + moved
            left -= moved
            unlisted[(new, rule, token)] -= moved
    return {**document, "files": dict(sorted(files.items()))}


def _gone_files(document: Mapping[str, Any]) -> Set[str]:
    """Listed files that no longer hold text of their own: removed, or now a link."""
    paths = {rel: REPO_ROOT / rel for rel in document["files"]}
    return {rel for rel, p in paths.items() if p.is_symlink() or not p.is_file()}


def test_no_new_tie_to_one_project_in_any_file() -> None:
    allowed = _flat(_baseline_tally(_load_baseline()))
    excess = _flat(_tally(_all_ties())) - allowed
    lines = {
        key: [n for *tie, n in _all_ties() if tuple(tie) == key and n] for key in excess
    }
    assert not excess, (
        "new tie(s) to one project outside its scenario. Take the value from the "
        "scenario, or name the file for what it does (#2698):\n"
        + "\n".join(
            f"{rel}: [{rule}] {token!r}, {count} more than allowed, lines "
            f"{lines[(rel, rule, token)]}"
            for (rel, rule, token), count in sorted(excess.items())
        )
    )


def test_baseline_has_no_stale_tie() -> None:
    stale = _flat(_baseline_tally(_load_baseline())) - _flat(_tally(_all_ties()))
    assert not stale, (
        "ties were removed; lower the baseline by running "
        "'python tests/lint/test_no_site_literals_in_model_code.py':\n"
        + "\n".join(map(str, sorted(stale)))
    )


def test_every_baseline_file_names_what_removes_it() -> None:
    files = _load_baseline()["files"]
    assert not [rel for rel, entry in files.items() if "#" not in entry["removed_by"]]


def test_allowed_text_has_no_stale_entry() -> None:
    present = {
        tie[:3]
        for rel in {key[0] for key in ALLOWED_TEXT}
        for tie in find_ties(rel, _own_text(REPO_ROOT / rel))
    }
    assert set(ALLOWED_TEXT) <= present


def test_exempt_file_registries_have_no_stale_entry() -> None:
    groups = (
        BYTE_PINNED_SITE_CONFIGS,
        HISTORICAL_FROZEN,
        SITE_SPECIFIC_GOVERNED_CONFIGS,
        RUN_LISTS,
    )
    seen: Set[str] = set()
    for group in groups:
        overlap = seen & set(group)
        assert not overlap, f"duplicate file classification entries: {sorted(overlap)}"
        seen |= set(group)

    tracked = set(_tracked_files())
    for rel in sorted(_EXEMPT_SITE_FILES):
        assert rel in tracked, f"exempt file missing from tracked files: {rel}"
        ties = find_ties(rel, _own_text(REPO_ROOT / rel))
        assert ties, f"exempt file no longer has any ties (remove from registry): {rel}"


def test_byte_pinned_site_configs_are_referenced_by_pinned_scenarios() -> None:
    pinned_text = "\n".join(
        (REPO_ROOT / rel).read_text(encoding="utf-8") for rel in _PINNED_SCENARIOS
    )
    missing = [
        rel
        for rel in sorted(BYTE_PINNED_SITE_CONFIGS)
        if Path(rel).name not in pinned_text
    ]
    assert not missing, (
        "BYTE_PINNED_SITE_CONFIGS entries not cited by any byte-pinned scenario: "
        f"{missing}"
    )


def test_baseline_is_not_raised_above_the_base_branch() -> None:
    """The list may only shrink.

    CI names the base commit in ``SITE_TIES_BASE`` and must be able to read it. Elsewhere
    ``origin/main`` is used, and the test is skipped when the checkout does not have it.
    """
    named = os.environ.get("SITE_TIES_BASE")
    base = named or "origin/main"
    rel = BASELINE_PATH.relative_to(REPO_ROOT).as_posix()

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
        )

    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        assert not named, f"SITE_TIES_BASE={named} is not in this checkout"
        pytest.skip("origin/main is not in this checkout")
    shown = git("show", f"{base}:{rel}")
    if shown.returncode != 0:
        checker = Path(__file__).resolve().relative_to(REPO_ROOT).as_posix()
        reads_one = BASELINE_PATH.name in git("show", f"{base}:{checker}").stdout
        assert not reads_one, f"{base} keeps its baseline somewhere other than {rel}"
        pytest.skip(f"{base} has no baseline yet")

    def by_token(document: Mapping[str, Any]) -> Counter[Tuple[str, str]]:
        totals: Counter[Tuple[str, str]] = Counter()
        for (_, rule, token), count in _flat(_baseline_tally(document)).items():
            totals[(rule, token)] += count
        return totals  # by token, so a renamed file can keep its entry

    raised = by_token(_load_baseline()) - by_token(json.loads(shown.stdout))
    assert not raised, f"the baseline was raised above {base}: {dict(raised)}"


@pytest.mark.parametrize(
    ("rel", "text", "expected"),
    [
        ("conf/x.yaml", "site: Kalpitiya", ("site-name", "kalpitiya")),
        (
            "app/web/templates/x.html.j2",
            '<b title="Dutch Bay">',
            ("site-name", "dutch bay"),
        ),
        (".github/workflows/x.yml", "run: x Mannar", ("site-name", "mannar")),
        ("scripts/x.sh", "RUN=scenarios/a.yaml", ("site-path", "scenarios/a.yaml")),
        ("conf/x.yaml", "location: dutchbay", ("site-location", "dutchbay")),
        ("conf/x.yaml", "mast: 617725", ("site-equipment", "617725")),
        ("conf/x.yaml", "longitude: 79.8312", ("coordinate", "79.8312")),
        ("inputs/x.csv", "a,8.0612,79.8312", ("coordinate", "8.0612,79.8312")),
        ("conf/blue_whale_x.yaml", "a: 1", ("site-file", "blue_whale_x.yaml")),
        ("analytics/blue_whale_x.py", "A = 1", ("site-file", "blue_whale_x.py")),
        ("examples/x.py", 'A = "scenarios/a.yaml"', ("site-path", "scenarios/a.yaml")),
        (
            "conf/x.yaml",
            "- dutchbay_lendercase_2025Q4",
            ("scenario-name", "dutchbay_lendercase_2025Q4"),
        ),
        (
            "conf/x.yaml",
            "out: dutchbay_lendercase_2025Q4.json",
            ("scenario-name", "dutchbay_lendercase_2025Q4"),
        ),
        ("conf/x.yaml", 'a: "x # y Mannar"', ("site-name", "mannar")),
        ("conf/x.yaml", "tariff_lkr: 20.3", ("project-figure", "tariff=20.3")),
        ("finance/x.py", "def f(fx_rate=333.79): ...", ("project-figure", "fx=333.79")),
        (
            "app/web/templates/x.html.j2",
            '<input name="capacity_mw"\n  value="148.9">',
            ("project-figure", "capacity=148.9"),
        ),
        (
            "scenarios/x.yaml",
            "source: scenarios/y.yaml",
            ("other-scenario", "scenarios/y.yaml"),
        ),
    ],
)
def test_each_kind_of_tie_is_caught(
    rel: str, text: str, expected: Tuple[str, str]
) -> None:
    assert [(rule, token) for _, rule, token, _ in find_ties(rel, text)] == [expected]


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("conf/x.yaml", "a: 1  # measured at Kalpitiya"),
        ("app/web/templates/x.html.j2", "{# Kalpitiya\n148.9 MW capacity #}<p></p>"),
        ("conf/x.yaml", "schema: dutchbay.report.v1\nsecret: DUTCHBAY_JWT_SECRET"),
        ("conf/x.yaml", "config: scenarios/example_a.yaml"),
        ("conf/x.yaml", "- example_a"),
        ("app/web/static/x.css", "/* Kalpitiya\n */ p {}"),
        ("app/web/static/x.js", "// Kalpitiya\nlet a = 1;"),
        ("conf/x.yaml", "tolerance: 20.3"),
        ("conf/x.yaml", "capacity_mw: 10"),
        ("scenarios/x.yaml", "location: Kalpitiya\ncapacity_mw: 148.9"),
        ("scenarios/x.yaml", "self: scenarios/x.yaml"),
        ("finance/x.py", '"""The tariff was 20.3."""\nA = 1  # tariff 20.3'),
    ],
)
def test_what_is_not_a_tie_is_spared(rel: str, text: str) -> None:
    assert find_ties(rel, text) == []


def test_the_baseline_can_only_be_lowered() -> None:
    before = {
        "files": {
            "a.yaml": {"removed_by": "#1", "ties": {"site-name": {"x": 2, "y": 1}}},
            "b.yaml": {"removed_by": "#1", "ties": {"site-name": {"x": 1}}},
        }
    }
    found: Tally = {
        "a.yaml": {"site-name": {"x": 1, "y": 5, "z": 1}},
    }
    assert lowered_baseline(before, found, set())["files"] == {
        "a.yaml": {"removed_by": "#1", "ties": {"site-name": {"x": 1, "y": 1}}}
    }


def test_a_renamed_file_keeps_its_entry_and_gains_nothing() -> None:
    before = {
        "files": {
            "old.yaml": {"removed_by": "#7", "ties": {"site-name": {"x": 3}}},
            "same.yaml": {"removed_by": "#1", "ties": {"site-name": {"x": 1}}},
        }
    }
    found: Tally = {
        "new.yaml": {"site-name": {"x": 5, "z": 1}},
        "same.yaml": {"site-name": {"x": 1}},
    }
    same = {"same.yaml": before["files"]["same.yaml"]}
    assert lowered_baseline(before, found, {"old.yaml"})["files"] == {
        "new.yaml": {"removed_by": "#7", "ties": {"site-name": {"x": 3}}},
        **same,
    }
    # The old file is still there, so the new file's ties are new.
    assert lowered_baseline(before, found, set())["files"] == same


def test_a_link_is_not_read_twice(tmp_path: Path) -> None:
    (tmp_path / "real.yaml").write_text("site: Mannar", encoding="utf-8")
    (tmp_path / "link.yaml").symlink_to("real.yaml")
    assert _own_text(tmp_path / "real.yaml") == "site: Mannar"
    assert _own_text(tmp_path / "link.yaml") == ""


def test_a_run_list_may_name_committed_scenarios_only() -> None:
    rel = next(iter(RUN_LISTS))
    named = "scenarios/dutchbay_lendercase_2025Q4.yaml"
    assert find_ties(rel, f"run {named}") == []
    assert find_ties("scripts/x.sh", f"run {named}")
    assert [t[1:3] for t in find_ties(rel, "run scenarios/no_such.yaml at Mannar")] == [
        ("site-name", "mannar"),
        ("site-path", "scenarios/no_such.yaml"),
    ]


@pytest.mark.parametrize("rel", sorted(RUN_LISTS))
def test_a_run_list_names_scenarios_of_two_projects(rel: str) -> None:
    """A file that names one project's scenario holds a default and is not a list."""
    text = "\n".join(_lines_without_comments(rel, _own_text(REPO_ROOT / rel)))
    named = _scenario_stems(with_ending=True).findall(text)
    assert len({stem.split("_")[0] for stem in named}) >= 2, (rel, sorted(set(named)))


if __name__ == "__main__":
    listed = _load_baseline()
    lowered = lowered_baseline(listed, _tally(_all_ties()), _gone_files(listed))
    BASELINE_PATH.write_text(json.dumps(lowered, indent=1) + "\n", encoding="utf-8")
