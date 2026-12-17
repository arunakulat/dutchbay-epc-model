"""ARCH-01: no new hardcoded model parameters in production code (owner, 17 Dec 2026)."""

from __future__ import annotations

import textwrap
from pathlib import Path

from scripts.ci import check_magic_constants as arch01


def _scan(tmp_path: Path, source: str) -> list[tuple[str, str]]:
    pkg = tmp_path / "finance"
    pkg.mkdir(exist_ok=True)
    path = pkg / "mod.py"
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return [(h.kind, h.literal) for h in arch01.scan_file(path, tmp_path)]


def test_no_new_hardcoded_values_against_the_baseline() -> None:
    hits = arch01.scan()
    new, _stale = arch01.compare(arch01.tally(hits), arch01.load_baseline())
    assert not new, (
        "New hardcoded value(s) (GWTF ARCH-01). Move each to YAML config, or mark a "
        "technical constant with '# arch01: <reason>':\n  " + "\n  ".join(new)
    )


def test_inventory_matches_the_baseline_total() -> None:
    """The committed inventory and baseline describe the same burn-down state.

    Line numbers in the inventory drift as files change, so only the total is pinned;
    regenerate both with ``--write --inventory`` whenever literals are removed.
    """
    doc = arch01.ROOT / "docs" / "governance" / "arch01_inventory.md"
    total = sum(sum(v.values()) for v in arch01.load_baseline().values())
    assert f"Total: **{total}**" in doc.read_text(encoding="utf-8")


def test_scanner_finds_parameters(tmp_path: Path) -> None:
    found = _scan(
        tmp_path,
        """
        from fractions import Fraction as F
        TAX = F(3, 10)
        RATE = 0.08
        COD = 2032
        CAPEX = 150_000_000
        FEE = Decimal("0.0125")
        NEG = -0.25
        """,
    )
    assert found == [
        ("ratio", "3/10"),
        ("rate", "0.08"),
        ("year", "2032"),
        ("amount", "150000000"),
        ("ratio", "0.0125"),
        ("rate", "-0.25"),
    ]


def test_scanner_skips_technical_constants(tmp_path: Path) -> None:
    assert (
        _scan(
            tmp_path,
            """
            import math
            HOURS = 8760
            MW_TO_W = 1_000_000
            ok = math.isclose(a, b, rel_tol=1e-9, abs_tol=0.01)
            cents = x.quantize(Decimal("0.01"))
            plot(x, alpha=0.3, figsize=(8, 4.5))
            half = 0.5
            tiny = 1e-9
            MASK = 0xFFFF0
            row = data[20250]
            DISCOUNT = 0.07  # arch01: fixed by the RFP, documented in docs/x.md
            """,
        )
        == []
    )


def test_new_literal_fails_and_removed_literal_is_only_reported() -> None:
    baseline = {"finance/a.py": {"rate:0.08": 1}}
    new, stale = arch01.compare({"finance/a.py": {"rate:0.08": 2}}, baseline)
    assert new == ["finance/a.py: rate:0.08 x1"] and stale == []
    new, stale = arch01.compare({}, baseline)
    assert new == [] and stale == ["finance/a.py: rate:0.08 (baseline 1, now 0)"]


def test_scanner_finds_non_zero_config_defaults(tmp_path: Path) -> None:
    """A non-zero ``.get`` fallback silently becomes a model input (REAL-YAML-first)."""
    found = _scan(
        tmp_path,
        """
        cov = constraints.get("min_llcr_covenant", 1.25)
        tenor = debt.get("tenor_years", 15)
        rate = cfg.get("discount_rate", 0.08)
        drift = src.get("drift_tolerance_pct", -5.0)
        """,
    )
    # The rate is reported once, as a default, not also as a rate.
    assert found == [
        ("default", "min_llcr_covenant=1.25"),
        ("default", "tenor_years=15"),
        ("default", "discount_rate=0.08"),
        ("default", "drift_tolerance_pct=-5.0"),
    ]


def test_scanner_skips_neutral_or_non_config_lookups(tmp_path: Path) -> None:
    assert (
        _scan(
            tmp_path,
            """
            off = cfg.get("curtailment_pct", 0.0)
            none = cfg.get("tenor_years")
            text = cfg.get("mode", "fixed")
            dyn = cfg.get(key, 3)
            kw = cfg.get("x", default=4)
            seed = mc.get("seed", 42)  # arch01: reproducibility seed, not an input
            """,
        )
        == []
    )
