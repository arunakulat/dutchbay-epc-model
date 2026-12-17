"""Governed synthetic ANN-C accounting terms from ``config/ann_c/accounting_terms.yaml``.

GWTF ARCH-01: the ANN-C accounting fixture, lifecycle, stress and impairment
modules read their calendar, FX, ownership, component life, tax-base and
default stress values from this one file instead of literals. The values
describe the committed synthetic fixture only and are never project facts.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from fractions import Fraction as F
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

TERMS_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "ann_c" / "accounting_terms.yaml"
)
SCHEMA = "dutchbay.ann_c.accounting_terms.v1"
_RATIONAL = re.compile(r"[0-9]+(?:\.[0-9]+|/[1-9][0-9]*)?")
_STRESS_INT = (
    "restoration_terminal_lkr",
    "revised_terminal_lkr",
    "revision_year",
    "annual_additional_lease_lkr",
    "debt_face_lkr",
)
_STRESS_RATIO = (
    "restoration_rate",
    "revised_rate",
    "lease_rate",
    "debt_coupon",
    "debt_eir",
    "cgu_viu_fraction",
    "cgu_fvlcd_fraction",
)
_FIXTURE_KEYS = {
    "build_year",
    "construction_settlement_fx_lkr_per_usd",
    "closing_fx_lkr_per_usd",
    "first_construction_year_share",
    "transmission_parent_share",
    "land_purchase_lkr",
    "tax_depreciation_rate",
    "transmission_life_years",
    "wind_life_years",
    "bess_life_years",
    "source_vat_total_draw_lkr",
    "source_vat_total_interest_lkr",
    "intercompany_service_cents",
}


def _rational(value: Any, name: str) -> F:
    if not isinstance(value, str) or not _RATIONAL.fullmatch(value):
        raise ValueError(f"ANN-C accounting term {name} must be a rational string")
    return F(value)


def _whole(value: Any, name: str) -> int:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    raise ValueError(f"ANN-C accounting term {name} must be a positive whole number")


@dataclass(frozen=True)
class AccountingTerms:
    """Synthetic fixture calendar, conversion and component terms."""

    build_year: int
    construction_fx: F
    closing_fx: tuple[F, F, F]
    first_construction_year_share: F
    transmission_parent_share: F
    land_purchase_lkr: int
    tax_depreciation_rate: F
    transmission_life_years: int
    wind_life_years: int
    bess_life_years: int
    source_vat_total_draw_lkr: int
    source_vat_total_interest_lkr: int
    intercompany_service_cents: int
    note_term_years: int
    stress_defaults: dict[str, Any]
    source_sha256: str

    @property
    def construction_years(self) -> int:
        """Return the number of construction years before the plant operates."""
        return self.plant_available_year - self.build_year

    @property
    def fixture_years(self) -> tuple[int, int, int]:
        """Return the three initial book years (build year and the next two)."""
        b = self.build_year
        return (b, b + 1, b + 2)

    @property
    def transmission_available_year(self) -> int:
        """Return the year transmission comes into use."""
        return self.build_year + 1

    @property
    def plant_available_year(self) -> int:
        """Return the plant's first operating year."""
        return self.build_year + 2

    @property
    def wind_end_year(self) -> int:
        """Return the year the wind component is fully depreciated (exclusive end)."""
        return self.plant_available_year + self.wind_life_years

    @property
    def bess_end_year(self) -> int:
        """Return the year the BESS components are fully depreciated."""
        return self.plant_available_year + self.bess_life_years

    @property
    def transmission_end_year(self) -> int:
        """Return the year transmission is fully depreciated."""
        return self.transmission_available_year + self.transmission_life_years

    @property
    def final_operating_year(self) -> int:
        """Return the last operating year of the synthetic lifecycle."""
        return self.wind_end_year - 1

    @property
    def note_maturity_year(self) -> int:
        """Return the stress note's final payment year."""
        return self.plant_available_year + self.note_term_years - 1

    def fx_for(self, year: int) -> F:
        """Return the declared closing FX for an initial book year.

        Args:
            year: One of :attr:`fixture_years`.

        Returns:
            LKR per USD closing rate.

        Raises:
            ValueError: If ``year`` is not an initial book year.
        """
        if year not in self.fixture_years:
            raise ValueError("closing FX is declared only for the initial book years")
        return self.closing_fx[year - self.build_year]


def load_accounting_terms(path: Path | str = TERMS_PATH) -> AccountingTerms:
    """Load and validate the governed synthetic ANN-C accounting terms.

    Args:
        path: YAML file in the ``dutchbay.ann_c.accounting_terms.v1`` schema.

    Returns:
        The validated terms with the file's SHA-256.

    Raises:
        ValueError: On a wrong schema, missing or extra key, or invalid value.
    """
    raw = Path(path).read_bytes()
    doc = yaml.safe_load(raw)
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != SCHEMA
        or doc.get("synthetic_only") is not True
        or set(doc) != {"schema", "synthetic_only", "fixture", "stress"}
    ):
        raise ValueError(f"ANN-C accounting terms must use schema {SCHEMA}")
    fx, st = doc["fixture"], doc["stress"]
    if not isinstance(fx, dict) or set(fx) != _FIXTURE_KEYS:
        raise ValueError("exact ANN-C fixture terms required")
    if (
        not isinstance(st, dict)
        or set(st) != {"note_term_years", "defaults"}
        or not isinstance(st["defaults"], dict)
        or set(st["defaults"]) != set(_STRESS_INT) | set(_STRESS_RATIO)
    ):
        raise ValueError("exact ANN-C stress default terms required")
    closing = fx["closing_fx_lkr_per_usd"]
    if not isinstance(closing, list) or len(closing) != 3:
        raise ValueError("three closing FX rates required")
    shares = {
        k: _rational(fx[k], k)
        for k in (
            "first_construction_year_share",
            "transmission_parent_share",
            "tax_depreciation_rate",
        )
    }
    if any(not 0 < v < 1 for v in shares.values()):
        raise ValueError("ANN-C shares and fractions must lie in (0, 1)")
    defaults: dict[str, Any] = {
        k: _whole(st["defaults"][k], k) for k in _STRESS_INT
    } | {k: _rational(st["defaults"][k], k) for k in _STRESS_RATIO}
    if any(not 0 < defaults[k] < 1 for k in _STRESS_RATIO):
        raise ValueError("ANN-C stress default rates must lie in (0, 1)")
    return AccountingTerms(
        build_year=_whole(fx["build_year"], "build_year"),
        construction_fx=_rational(
            fx["construction_settlement_fx_lkr_per_usd"], "construction FX"
        ),
        closing_fx=tuple(_rational(v, "closing FX") for v in closing),  # type: ignore[arg-type]
        first_construction_year_share=shares["first_construction_year_share"],
        transmission_parent_share=shares["transmission_parent_share"],
        land_purchase_lkr=_whole(fx["land_purchase_lkr"], "land_purchase_lkr"),
        tax_depreciation_rate=shares["tax_depreciation_rate"],
        transmission_life_years=_whole(fx["transmission_life_years"], "tx life"),
        wind_life_years=_whole(fx["wind_life_years"], "wind life"),
        bess_life_years=_whole(fx["bess_life_years"], "bess life"),
        source_vat_total_draw_lkr=_whole(fx["source_vat_total_draw_lkr"], "vat draw"),
        source_vat_total_interest_lkr=_whole(
            fx["source_vat_total_interest_lkr"], "vat interest"
        ),
        intercompany_service_cents=_whole(
            fx["intercompany_service_cents"], "intercompany_service_cents"
        ),
        note_term_years=_whole(st["note_term_years"], "note_term_years"),
        stress_defaults=defaults,
        source_sha256=hashlib.sha256(raw).hexdigest(),
    )


@lru_cache(maxsize=1)
def accounting_terms() -> AccountingTerms:
    """Return the governed terms, loaded once per process.

    Returns:
        Terms read from ``config/ann_c/accounting_terms.yaml``.
    """
    return load_accounting_terms()
