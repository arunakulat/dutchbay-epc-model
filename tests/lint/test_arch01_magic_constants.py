"""ARCH-01: no new hardcoded model parameters in production code (owner, 17 Dec 2026)."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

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
            middle = (low + high) * 0.5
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


def test_scanner_finds_argument_and_field_defaults(tmp_path: Path) -> None:
    """#2697: a caller that leaves the argument or field out runs on the number unseen."""
    found = _scan(
        tmp_path,
        """
        def run(n, seed=123, /, share: float = 0.25, *, year=2032, off=0, tol=3):
            pick = lambda x, step=4: x
        async def fetch(limit=-7): ...
        class Terms(BaseModel):
            equity: float = 1.0
            fee: float = field(default=0.02)
            tenor: int = Field(15, ge=1)
            made: list = field(default_factory=list)
            none: float | None = None
            width: int = 4
            label: str = "x"
        """,
    )
    # Each is reported once, under the name it is the default of.
    assert sorted(found) == sorted(
        [
            ("argument", "seed=123"),
            ("argument", "share=0.25"),
            ("argument", "year=2032"),
            ("argument", "step=4"),
            ("argument", "limit=-7"),
            ("field", "equity=1.0"),
            ("field", "fee=0.02"),
            ("field", "tenor=15"),
        ]
    )


def test_scanner_finds_plain_constants_of_any_size(tmp_path: Path) -> None:
    """#2697: covenants and tariffs are of ordinary size, so size cannot excuse one."""
    found = _scan(
        tmp_path,
        """
        DEFAULT_MIN_DSCR_COVENANT = 1.3
        TARIFF_LKR_KWH: Final[float] = 20.36
        CASH_SWEEP = 0.5
        if PRODUCTION:
            TENOR_YEARS = 15
        try:
            import fast
        except ImportError:
            LIMIT = -7
        """,
    )
    assert found == [
        ("constant", "DEFAULT_MIN_DSCR_COVENANT=1.3"),
        ("constant", "TARIFF_LKR_KWH=20.36"),
        ("constant", "CASH_SWEEP=0.5"),
        ("constant", "TENOR_YEARS=15"),
        ("constant", "LIMIT=-7"),
    ]


def test_scanner_skips_names_that_hold_no_parameter(tmp_path: Path) -> None:
    assert (
        _scan(
            tmp_path,
            """
            ZERO = 0
            KW_PER_MW = 1000
            HOURS = 8760
            TOLERANCE = 1e-9
            MASK = 0xFF
            width = 4
            ENABLED = True
            MONTHS = 12  # arch01: months in a year
            class Step(IntEnum):
                FIRST = 1
                SECOND = 2
            def f():
                count = 3
            """,
        )
        == []
    )


def test_scanner_finds_fields_without_a_type(tmp_path: Path) -> None:
    found = _scan(
        tmp_path,
        """
        class Terms:
            covenant = 1.3
            fee = Field(0.02)
            runs = count(3)
        """,
    )
    assert found == [("field", "covenant=1.3"), ("field", "fee=0.02")]


def test_scanner_finds_decimal_numbers_and_divisions(tmp_path: Path) -> None:
    found = _scan(
        tmp_path,
        """
        covenant = Decimal("1.3")
        cover = Fraction(1.25)
        margin = 13 / 10
        months = 24 / 12
        third = 1 / 3
        whole = Decimal("12")
        unknown = Decimal("NaN")
        """,
    )
    assert found == [("ratio", "1.3"), ("ratio", "1.25"), ("ratio", "13/10")]


def test_scanner_finds_every_way_to_fall_back_to_a_number(tmp_path: Path) -> None:
    found = _scan(
        tmp_path,
        """
        a = cfg.covenant or 1.3
        b = getattr(cfg, "tenor", 15)
        c = cfg.setdefault("fee", 0.02)
        d = cfg.pop("trials", 2000)
        e = cfg.get("percentiles", [10, 50])
        f = cfg.sweep or 0
        g = getattr(cfg, "sweep", 0)
        h = cfg.pop("sweep", None)
        i = names.pop(3)
        """,
    )
    assert found == [
        ("default", "or=1.3"),
        ("default", "tenor=15"),
        ("default", "fee=0.02"),
        ("default", "trials=2000"),
        ("default", "percentiles=[10, 50]"),
    ]


def test_a_tuple_default_counts_once(tmp_path: Path) -> None:
    found = _scan(
        tmp_path,
        """
        def solve(bounds=(0.0, 1.3), shape=(0, 0), names=("a", "b")): ...
        class Grid:
            steps: tuple[float, ...] = (0.25, 0.75)
        """,
    )
    assert found == [("argument", "bounds=(0.0, 1.3)"), ("field", "steps=(0.25, 0.75)")]


def test_a_marker_needs_a_reason(tmp_path: Path) -> None:
    assert _scan(tmp_path, "def f(seed=42): ...  # arch01: test seed") == []
    assert _scan(tmp_path, "def f(seed=42): ...  # arch01:") == [
        ("argument", "seed=42")
    ]


def test_every_production_folder_is_scanned() -> None:
    """A new top-level folder with Python in it must be scanned or listed here."""
    not_production = {
        ".devcontainer",
        "docs",
        "examples",
        "feasibility_reproduce",
        "legacy",
        "legacy_scripts",
        "legacy_tests",
        "tests",
    }
    listed = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=arch01.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    folders = {name.split("/")[0] for name in listed if "/" in name}
    assert folders == set(arch01.PACKAGES) | not_production
    scanned = {p.relative_to(arch01.ROOT).as_posix() for p in arch01.iter_sources()}
    assert {name for name in listed if "/" not in name} <= scanned


def _hit(path: str, literal: str, source: str) -> arch01.Hit:
    return arch01.Hit(path, 1, "rate", literal, source)


def test_new_since_ignores_the_baseline_and_allows_a_move() -> None:
    old = [_hit("finance/a.py", "0.08", "R = 0.08"), _hit("app/b.py", "0.2", "S = 0.2")]
    assert arch01.new_since(old, old) == []
    # A second copy, a changed copy in another file, and a new file are all new.
    assert arch01.new_since([*old, old[0]], old) == ["finance/a.py: rate:0.08 x1"]
    changed = _hit("finance/c.py", "0.08", "T = 0.08")
    assert arch01.new_since([changed, old[1]], old) == ["finance/c.py: rate:0.08 x1"]
    # The same line in another file has moved. Left in both, it is new in the second.
    moved = _hit("finance/c.py", "0.08", "R = 0.08")
    assert arch01.new_since([moved, old[1]], old) == []
    assert arch01.new_since([*old, moved], old) == ["finance/c.py: rate:0.08 x1"]
    # An edited line that keeps its literal is not new.
    edited = _hit("finance/a.py", "0.08", "R = 0.08  # percent")
    assert arch01.new_since([edited, old[1]], old) == []


def test_raising_the_baseline_does_not_pass_the_base_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    module = tmp_path / "finance" / "mod.py"
    module.parent.mkdir()
    module.write_text("RATE = 0.08\n", encoding="utf-8")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    baseline = tmp_path / "baseline.json"
    real_scan, real_ref = arch01.scan, arch01.scan_ref
    monkeypatch.setattr(arch01, "scan", lambda root=tmp_path: real_scan(root))
    monkeypatch.setattr(arch01, "scan_ref", lambda ref: real_ref(ref, tmp_path))
    real_load = arch01.load_baseline
    monkeypatch.setattr(arch01, "load_baseline", lambda: real_load(baseline))

    module.write_text("RATE = 0.08\nFEE = 0.07\n", encoding="utf-8")
    arch01.write_baseline(real_scan(tmp_path), baseline)
    assert arch01.main([]) == 0  # the raised baseline alone lets it through
    assert arch01.main(["--base", "HEAD"]) == 1
    assert "finance/mod.py: rate:0.07 x1" in capsys.readouterr().out
    assert arch01.main(["--base", "no-such-ref"]) == 1
    assert "cannot read 'no-such-ref'" in capsys.readouterr().out

    module.write_text("RATE = 0.08\nFEE = 0.07  # arch01: a test\n", encoding="utf-8")
    assert arch01.main(["--base", "HEAD"]) == 0


def test_ci_compares_every_pull_request_with_its_base() -> None:
    path = arch01.ROOT / ".github" / "workflows" / "test-suite.yml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    steps = [s for s in jobs["lint"]["steps"] if "ARCH-01" in s.get("name", "")]
    assert len(steps) == 1
    assert steps[0]["if"] == "github.event_name == 'pull_request'"
    assert '--base "$GITHUB_SHA^1"' in steps[0]["run"]
    assert "lint" in jobs["summary"]["needs"]


def test_scanner_ignores_gitignored_and_local_excluded_files_but_catches_tracked_and_new(
    tmp_path: Path,
) -> None:
    """#2697: gitignored / .git/info/exclude files (e.g. camp_mqm.py) are skipped."""

    def git(*args: str, cwd: Path = tmp_path) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    repo = tmp_path / "repo"
    (repo / "analytics").mkdir(parents=True)
    tracked = repo / "analytics" / "tracked.py"
    tracked.write_text("TRACKED_RATE = 0.12\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        "ignored_local.py\nanalytics/scratch/\n", encoding="utf-8"
    )

    git("init", "-q", cwd=repo)
    git("add", "analytics/tracked.py", ".gitignore", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)

    # Local untracked gitignored and .git/info/exclude files carrying magic constants.
    (repo / "ignored_local.py").write_text("LOCAL_MAGIC = 0.77\n", encoding="utf-8")
    (repo / "analytics" / "scratch").mkdir()
    (repo / "analytics" / "scratch" / "helper.py").write_text(
        "SCRATCH_RATE = 0.88\n", encoding="utf-8"
    )
    info_exclude = repo / ".git" / "info" / "exclude"
    info_exclude.parent.mkdir(parents=True, exist_ok=True)
    info_exclude.write_text("camp_mqm.py\n", encoding="utf-8")
    (repo / "camp_mqm.py").write_text("UNTRACKED_MQM_CONST = 0.42\n", encoding="utf-8")

    # Untracked non-ignored production file should still be scanned.
    untracked_prod = repo / "analytics" / "new_prod.py"
    untracked_prod.write_text("NEW_PROD_RATE = 0.33\n", encoding="utf-8")

    hits = arch01.scan(repo)
    hit_paths = {h.path for h in hits}
    assert hit_paths == {"analytics/tracked.py", "analytics/new_prod.py"}
    assert "ignored_local.py" not in hit_paths
    assert "analytics/scratch/helper.py" not in hit_paths
    assert "camp_mqm.py" not in hit_paths

    # Linked worktree (.git is a file, not a directory) behaves identically.
    wt = tmp_path / "wt"
    git("worktree", "add", "-q", "-b", "wt-branch", str(wt), "HEAD", cwd=repo)
    (wt / "ignored_local.py").write_text("LOCAL_MAGIC = 0.77\n", encoding="utf-8")
    (wt / "camp_mqm.py").write_text("UNTRACKED_MQM_CONST = 0.42\n", encoding="utf-8")
    wt_hits = arch01.scan(wt)
    assert {h.path for h in wt_hits} == {"analytics/tracked.py"}


def test_baseline_total_and_inventory_table_match_exactly() -> None:
    """Committed baseline.json and arch01_inventory.md agree on total and every file count."""
    import json
    import re

    raw = json.loads(arch01.BASELINE.read_text(encoding="utf-8"))
    entries = arch01.load_baseline()
    per_file_expected = {path: sum(counts.values()) for path, counts in entries.items()}
    assert raw["total"] == sum(per_file_expected.values())
    for path in entries:
        assert (arch01.ROOT / path).is_file(), f"baselined path missing on disk: {path}"

    inv_text = (arch01.ROOT / "docs" / "governance" / "arch01_inventory.md").read_text(
        encoding="utf-8"
    )
    table_rows = dict(
        (m.group(1), int(m.group(2)))
        for m in re.finditer(r"^\| `([^`]+)` \| (\d+) \|$", inv_text, re.MULTILINE)
    )
    assert table_rows == per_file_expected
