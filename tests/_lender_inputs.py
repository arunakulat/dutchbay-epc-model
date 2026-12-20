"""Committed lender-case inputs that tests derive expectations from (#2541).

Several tests used to restate inputs of ``scenarios/dutchbay_lendercase_2025Q4.yaml``
(the pre-levy capex, the levy-inclusive financed capex, the solved facility and its
gearing) as bare literals, so every lender re-pin had to hand-edit each copy. This module
reads them from the committed sources instead:

* the scenario YAML itself (raw ``yaml.safe_load``, no engine resolution); and
* the golden KPI fixture ``tests/fixtures/finance/lendercase_expected_kpis.json``, whose
  full-precision ``max_debt_usd`` and ``dscr_max`` are the canonical facility and the
  peak per-period DSCR of the lender run.

The levy-inclusive capex is an independent hand cascade of the YAML ``taxes_indirect``
block (TEST-01): duties on the imported share, plus capex VAT only when it is not
relieved. It deliberately does not call ``finance.import_levies``, whose own arithmetic is
hand-checked in ``tests/finance/test_import_levies.py``.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"
LENDER_EXPECTED_KPIS = (
    REPO_ROOT / "tests" / "fixtures" / "finance" / "lendercase_expected_kpis.json"
)


@lru_cache(maxsize=1)
def _lender_yaml_text() -> str:
    return LENDER_SCENARIO.read_text(encoding="utf-8")


def lender_yaml() -> Dict[str, Any]:
    """A fresh copy of the committed lender-case YAML, parsed without the engine."""
    data = yaml.safe_load(_lender_yaml_text())
    assert isinstance(data, dict), "lender-case scenario YAML is malformed"
    return data


def lender_expected_kpis() -> Dict[str, Any]:
    """The committed lender-case golden KPI fixture."""
    data = json.loads(LENDER_EXPECTED_KPIS.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "lender-case expected-KPIs fixture is malformed"
    return data


def lender_capex_usd() -> float:
    """The pre-levy capex base, ``capex.usd_total``."""
    return float(lender_yaml()["capex"]["usd_total"])


def lender_levy_inclusive_capex_usd() -> float:
    """The financed (levy-inclusive) capex: pre-levy base plus capitalized levies.

    Hand cascade of the YAML ``taxes_indirect`` block: CID, PAL and import SSCL on the
    imported share (zero under the bonded scheme), then capex VAT on the imported share
    (plus duties when ``vat_on_duties``, plus the domestic share when
    ``vat_on_full_capex``) unless ``relief.vat_capex_relieved``.
    """
    cfg = lender_yaml()
    base = float(cfg["capex"]["usd_total"])
    taxes = cfg["taxes_indirect"]
    relief = taxes.get("relief") or {}
    import_base = base * float(taxes["import_share_pct"])
    if relief.get("bonded_scheme"):
        duties = 0.0
    else:
        duties = import_base * (
            float(taxes["cid_pct"])
            + float(taxes["pal_pct"])
            + float(taxes["sscl_import_pct"])
        )
    vat = 0.0
    if not relief.get("vat_capex_relieved"):
        vat_base = import_base + duties if taxes.get("vat_on_duties") else import_base
        if taxes.get("vat_on_full_capex"):
            vat_base += base - import_base
        vat = vat_base * float(taxes["vat_capex_pct"])
    return base + duties + vat


def lender_max_debt_usd() -> float:
    """The canonical sized facility, from the golden KPI fixture."""
    return float(lender_expected_kpis()["max_debt_usd"])


def lender_solved_gearing() -> float:
    """The DSCR-solved gearing: canonical facility over the levy-inclusive capex."""
    return lender_max_debt_usd() / lender_levy_inclusive_capex_usd()
